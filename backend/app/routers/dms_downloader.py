"""DMS Invoice Downloader (``/tools/dms-invoice-downloader``).

  GET  /status                 limits and the default DMS address
  GET  /template               the blank Excel input format
  POST /list                   read an uploaded list -> token, count, repeats
  POST /run                    DMS address, DMS ID, password, list token -> background job
  GET  /jobs/{id}, POST /jobs/{id}/cancel, GET /download/{id} (zip), GET /download/{id}/report (xlsx)

The password is used only to sign in for that run: it travels to the job encrypted with the server key and is
never written to a settings table or a log.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator

from app import security
from app.auth import get_current_user
from app.config import SCRATCH_DIR
from app.jobs import JobUserError, cancel_job, get_job, submit_job
from app.models import User
from app.permissions import require_app_access
from app.regional import today_ist
from app.services.dms_downloader import engine, input_sheet
from app.services.dms_downloader.portal import DEFAULT_URL, PortalError

router = APIRouter(
    prefix="/api/tools/dms-invoice-downloader", tags=["dms-invoice-downloader"],
    dependencies=[Depends(require_app_access("dms-invoice-downloader"))],
)

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_ROOT = SCRATCH_DIR / "dms-invoice-downloader"
_TOKEN = re.compile(r"^[0-9a-f]{32}$")
_LIST_LIMIT_MB = 10
_SUFFIXES = {".xlsx", ".xlsm", ".xlsb", ".csv"}
MAX_DOCS_LIMIT = 50


@router.get("/status")
def status():
    return {"default_url": DEFAULT_URL, "max_rows": input_sheet.MAX_ROWS, "max_docs_limit": MAX_DOCS_LIMIT}


@router.get("/template")
def template():
    return Response(content=input_sheet.template_bytes(), media_type=_XLSX,
                    headers={"Content-Disposition": 'attachment; filename="DMS invoice list - input format.xlsx"',
                             "Cache-Control": "no-store"})


@router.post("/list")
def upload_list(file: UploadFile = File(...)):
    data = file.file.read(_LIST_LIMIT_MB * 1024 * 1024 + 1)
    if len(data) > _LIST_LIMIT_MB * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"The file is over {_LIST_LIMIT_MB} MB.")
    name = Path(file.filename or "list.xlsx").name
    suffix = Path(name).suffix.lower()
    if suffix not in _SUFFIXES:
        raise HTTPException(status_code=400, detail="Choose an Excel file (.xlsx, .xlsm, .xlsb) or a .csv file.")
    try:
        sheet, rows, repeats = input_sheet.read_input(data, name)
    except input_sheet.InputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _ROOT.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    (_ROOT / f"{token}{suffix}").write_bytes(data)
    (_ROOT / f"{token}.name").write_text(name, encoding="utf-8")
    return {"token": token, "name": name, "sheet": sheet, "count": len(rows),
            "with_vendor": sum(1 for r in rows if r["vendor"]),
            "first": [r["invoice"] for r in rows[:5]],
            "repeats": repeats[:20], "repeat_count": len(repeats)}


class RunIn(BaseModel):
    token: str = Field(..., max_length=40)
    url: str = Field(DEFAULT_URL, max_length=300)
    user_id: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=1, max_length=300)
    max_docs: int = Field(5, ge=1, le=MAX_DOCS_LIMIT)

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        value = value.strip()
        if not re.match(r"^https?://[^\s/]+", value, re.IGNORECASE):
            raise ValueError("The DMS address must start with https:// (for example https://dms.rdc.in/).")
        return value if value.endswith("/") else value + "/"

    @field_validator("user_id")
    @classmethod
    def _user(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Type the DMS ID.")
        return value


def _list_file(token: str) -> tuple[Path, str]:
    if not _TOKEN.match(token or ""):
        raise HTTPException(status_code=400, detail="Choose the Excel list again.")
    found = [p for p in _ROOT.glob(f"{token}.*") if p.suffix.lower() in _SUFFIXES]
    if not found:
        raise HTTPException(status_code=410, detail="The uploaded list has expired. Choose it again.")
    name_file = _ROOT / f"{token}.name"
    return found[0], (name_file.read_text(encoding="utf-8") if name_file.exists() else found[0].name)


def _run_job(spec: dict, secret: str, output_path: str, report_path: str, progress_cb=None, cancel_event=None) -> dict:
    try:
        result = engine.run(
            spec, security.decrypt(secret), output_path, report_path,
            progress=progress_cb or (lambda f, p: None),
            cancelled=lambda: bool(cancel_event is not None and cancel_event.is_set()),
        )
    except PortalError as exc:
        for path in (output_path, report_path):
            Path(path).unlink(missing_ok=True)
        raise JobUserError(str(exc)) from exc
    except BaseException:
        for path in (output_path, report_path):
            Path(path).unlink(missing_ok=True)
        raise
    stem = Path(spec.get("input_name") or "invoices").stem
    stamp = today_ist().strftime("%d-%m-%Y")
    return {**result, "output_path": output_path, "report_path": report_path,
            "download_name": f"DMS invoices - {stem} - {stamp}.zip", "report_name": f"DMS download report - {stem} - {stamp}.xlsx"}


@router.post("/run")
def run(body: RunIn, user: User = Depends(get_current_user)):
    path, name = _list_file(body.token)
    try:
        _, rows, _ = input_sheet.read_input(path.read_bytes(), name)
    except input_sheet.InputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    spec = {"url": body.url, "user_id": body.user_id, "rows": rows, "input_name": name, "max_docs": body.max_docs}
    # directly in the scratch folder: the sweeper judges a folder by its newest entry, and a run's files are their own
    token = uuid.uuid4().hex
    output = SCRATCH_DIR / f"dms-invoices-{token}.zip"
    report = SCRATCH_DIR / f"dms-invoices-{token}.xlsx"
    job_id = submit_job(_run_job, spec, security.encrypt(body.password), str(output), str(report), owner_id=user.id)
    return {"job_id": job_id}


@router.get("/jobs/{job_id}")
def job_status(job_id: str, user: User = Depends(get_current_user)):
    job = get_job(job_id, owner_id=user.id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/jobs/{job_id}/cancel")
def cancel(job_id: str, user: User = Depends(get_current_user)):
    job = cancel_job(job_id, owner_id=user.id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


def _result_file(job_id: str, user: User, key: str, name_key: str, media: str) -> FileResponse:
    job = get_job(job_id, owner_id=user.id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job["status"] != "done":
        raise HTTPException(status_code=409, detail="Job is not finished yet")
    result = job.get("result") or {}
    path = Path(result.get(key) or "")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="The file is no longer available. Run it again.")
    return FileResponse(path=str(path), filename=result.get(name_key) or path.name, media_type=media)


@router.get("/download/{job_id}")
def download(job_id: str, user: User = Depends(get_current_user)):
    return _result_file(job_id, user, "output_path", "download_name", "application/zip")


@router.get("/download/{job_id}/report")
def download_report(job_id: str, user: User = Depends(get_current_user)):
    return _result_file(job_id, user, "report_path", "report_name", _XLSX)
