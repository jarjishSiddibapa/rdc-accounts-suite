"""DMS Invoice Downloader (``/tools/dms-invoice-downloader``).

  GET  /status                 limits, the DMS address, and the user's saved DMS ID (never the password)
  PUT  /login, DELETE /login   save or forget the user's own DMS ID and password
  GET  /template               the blank Excel input format
  POST /list                   read an uploaded list (invoice numbers, or vendors) -> token, mode, count, repeats
  POST /run                    DMS ID, password (or the saved one), list token -> background job
  GET  /jobs/{id}, POST /jobs/{id}/cancel, GET /download/{id} (zip), GET /download/{id}/report (xlsx)

The DMS address is fixed (https://dms.rdc.in/); only the environment variable DMS_DOWNLOADER_URL can point it
elsewhere, for tests. A saved password is kept per suite user, encrypted with the server key, and is never sent
back to a browser; the password reaches the job encrypted too and is never written to a log.
"""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app import security
from app.auth import get_current_user
from app.config import SCRATCH_DIR
from app.database import get_db
from app.jobs import JobUserError, cancel_job, get_job, submit_job
from app.models import DmsDownloaderLogin, User
from app.permissions import require_app_access
from app.regional import today_ist
from app.services.dms_downloader import engine, input_sheet, vendor_run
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


def dms_url() -> str:
    """The one DMS this app signs in to. Users cannot change it; DMS_DOWNLOADER_URL exists only for tests."""
    value = (os.environ.get("DMS_DOWNLOADER_URL") or "").strip() or DEFAULT_URL
    return value if value.endswith("/") else value + "/"


def _saved(db: Session, user: User) -> DmsDownloaderLogin | None:
    row = db.get(DmsDownloaderLogin, user.id)
    return row if row is not None and not row.is_deleted else None


def _clean_id(value: str) -> str:
    value = (value or "").strip()
    if not value:
        raise ValueError("Type the DMS ID.")
    return value


@router.get("/status")
def status(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    saved = _saved(db, user)
    return {"dms_url": dms_url(), "max_rows": input_sheet.MAX_ROWS, "max_docs_limit": MAX_DOCS_LIMIT,
            "saved_user_id": saved.dms_user_id if saved else None}


class LoginIn(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=120)
    password: str = Field("", max_length=300)        # blank keeps the saved password of the same DMS ID

    @field_validator("user_id")
    @classmethod
    def _user(cls, value: str) -> str:
        return _clean_id(value)


def _store(db: Session, user: User, dms_user_id: str, password: str) -> None:
    """Save the user's DMS ID and password; a blank password keeps the saved one when the DMS ID is the same."""
    row = db.get(DmsDownloaderLogin, user.id)
    if not password:
        if row is None or row.is_deleted or row.dms_user_id.casefold() != dms_user_id.casefold():
            raise HTTPException(status_code=400, detail="Type the DMS password to save it.")
        row.dms_user_id = dms_user_id
    elif row is None:
        db.add(DmsDownloaderLogin(owner_id=user.id, dms_user_id=dms_user_id, password_encrypted=security.encrypt(password)))
    else:
        row.dms_user_id, row.password_encrypted, row.is_deleted = dms_user_id, security.encrypt(password), False
    db.commit()


def _forget(db: Session, user: User) -> None:
    row = db.get(DmsDownloaderLogin, user.id)
    if row is not None:
        db.delete(row)                      # a forgotten password is really gone, not archived
        db.commit()


@router.put("/login")
def save_login(body: LoginIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _store(db, user, body.user_id, body.password)
    return {"saved_user_id": body.user_id}


@router.delete("/login")
def forget_login(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _forget(db, user)
    return {"saved_user_id": None}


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
        found = input_sheet.read_list(data, name)
    except input_sheet.InputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _ROOT.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    (_ROOT / f"{token}{suffix}").write_bytes(data)
    (_ROOT / f"{token}.name").write_text(name, encoding="utf-8")
    rows, repeats = found["rows"], found["repeats"]
    invoices = [r for r in rows if r.get("invoice")]
    return {"token": token, "name": name, "sheet": found["sheet"], "mode": found["mode"], "count": len(rows),
            "invoice_count": len(invoices), "vendor_count": len(rows) - len(invoices),
            "with_vendor": sum(1 for r in invoices if r["vendor"] or r.get("gstin")),
            "first": [r.get("invoice") or r["vendor"] or r["gstin"] for r in rows[:5]],
            "all_count": sum(1 for r in rows if r.get("wanted") == input_sheet.ALL),
            "sample_count": sum(1 for r in rows if r.get("wanted") == input_sheet.SAMPLE),
            "years": [vendor_run.fy_label(y) for y in found["years"]],
            "repeats": repeats[:20], "repeat_count": len(repeats)}


class RunIn(BaseModel):
    token: str = Field(..., max_length=40)
    user_id: str = Field(..., min_length=1, max_length=120)
    password: str = Field("", max_length=300)        # blank: use the saved password of this DMS ID
    remember: bool = True                            # save this DMS ID and password for next time (off: forget them)
    max_docs: int = Field(5, ge=1, le=MAX_DOCS_LIMIT)

    @field_validator("user_id")
    @classmethod
    def _user(cls, value: str) -> str:
        return _clean_id(value)


def _list_file(token: str) -> tuple[Path, str]:
    if not _TOKEN.match(token or ""):
        raise HTTPException(status_code=400, detail="Choose the Excel list again.")
    found = [p for p in _ROOT.glob(f"{token}.*") if p.suffix.lower() in _SUFFIXES]
    if not found:
        raise HTTPException(status_code=410, detail="The uploaded list has expired. Choose it again.")
    name_file = _ROOT / f"{token}.name"
    return found[0], (name_file.read_text(encoding="utf-8") if name_file.exists() else found[0].name)


def _run_job(spec: dict, secret: str, output_path: str, report_path: str, progress_cb=None, cancel_event=None) -> dict:
    runner = vendor_run.run if spec.get("mode") in ("vendor", "mixed") else engine.run
    try:
        result = runner(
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
    kind = "vendor-wise" if spec.get("mode") == "vendor" else "invoices"
    return {**result, "output_path": output_path, "report_path": report_path,
            "download_name": f"DMS {kind} - {stem} - {stamp}.zip", "report_name": f"DMS download report - {stem} - {stamp}.xlsx"}


@router.post("/run")
def run(body: RunIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    path, name = _list_file(body.token)
    try:
        found = input_sheet.read_list(path.read_bytes(), name)
    except input_sheet.InputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    saved = _saved(db, user)
    if body.password:
        secret = security.encrypt(body.password)
    elif saved is not None and saved.dms_user_id.casefold() == body.user_id.casefold():
        if not security.decrypt(saved.password_encrypted):        # the server key changed since it was saved
            _forget(db, user)
            raise HTTPException(status_code=400, detail="The saved DMS password can no longer be read. Type it again.")
        secret = saved.password_encrypted
    else:
        raise HTTPException(status_code=400, detail="Type the DMS password.")
    if body.remember:
        _store(db, user, body.user_id, body.password)
    elif saved is not None:
        _forget(db, user)
    spec = {"url": dms_url(), "user_id": body.user_id, "rows": found["rows"], "input_name": name, "max_docs": body.max_docs,
            "mode": found["mode"], "years": found["years"]}
    # directly in the scratch folder: the sweeper judges a folder by its newest entry, and a run's files are their own
    token = uuid.uuid4().hex
    output = SCRATCH_DIR / f"dms-invoices-{token}.zip"
    report = SCRATCH_DIR / f"dms-invoices-{token}.xlsx"
    job_id = submit_job(_run_job, spec, secret, str(output), str(report), owner_id=user.id)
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
