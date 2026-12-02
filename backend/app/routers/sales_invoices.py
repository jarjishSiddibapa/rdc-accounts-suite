"""RDC Sales Invoice Generator routes (stable app key: sales-invoices).

Makes GST sales invoice PDFs and a status report. The invoices are chosen by tax invoice numbers (typed, pasted or an
Excel list), by customer codes, or by customer names (with suggestions and * wildcards): any of them, any mix, always
inside the From / To dates (the ERP invoice date).

  GET  /status                 pictures set up?, customer list state, limits, today
  GET  /template               the blank Excel list
  POST /list                   an Excel list of invoice numbers: read, kept for the run (token)
  POST /assets/import          (administrators) the pictures of the invoice, read from the desktop template file
  GET  /customers/suggest      customers whose name / code contains what is typed
  POST /customers/refresh      copy the customer list from the ERP now (it also happens once a day)
  POST /preview                who the names match and how many invoices a run would make
  POST /run                    make the invoices (background job)
  GET  /jobs/{id}, POST /jobs/{id}/cancel, GET /download/{id}, GET /download/{id}/report
"""

from __future__ import annotations

import calendar
import re
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
from app.config import SCRATCH_DIR
from app.database import SessionLocal, get_db
from app.jobs import JobUserError, cancel_job, get_job, submit_job
from app.models import User
from app.permissions import require_app_access
from app.regional import today_ist
from app.services.sales_invoices import assets, customers, engine, input_sheet, word_render
from app.services.sales_invoices.models import SalesInvoiceCustomer  # noqa: F401  (table creation)

router = APIRouter(
    prefix="/api/tools/sales-invoices", tags=["sales-invoices"],
    dependencies=[Depends(require_app_access("sales-invoices"))],
)

_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_ROOT = SCRATCH_DIR / "sales-invoices"
_TOKEN = re.compile(r"^[0-9a-f]{32}$")
_LIST_LIMIT_MB = 20
_TEMPLATE_LIMIT_MB = 40
MAX_PERIOD_MONTHS = 6          # the From - To window: at most six months (1 Jan to 30 Jun is the longest from 1 Jan)


def last_allowed_end(start: date) -> date:
    """The latest To date for this From date: six calendar months later, minus a day."""
    month_index = start.month - 1 + MAX_PERIOD_MONTHS
    year, month = start.year + month_index // 12, month_index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day) - timedelta(days=1)
_LIST_SUFFIXES = (".xlsx", ".xlsm", ".xlsb")


# ── bodies ──────────────────────────────────────────────────────────────────────────────────────────────────────────

class SelectionIn(BaseModel):
    numbers: list[str] = Field(default_factory=list, max_length=20000)
    codes: list[str] = Field(default_factory=list, max_length=5000)
    names: list[str] = Field(default_factory=list, max_length=300)
    list_token: str | None = Field(None, max_length=40)
    sheet: str | None = Field(None, max_length=120)
    pdf_maker: Literal["drawn", "word"] = "drawn"     # drawn by this program (no Word needed) or made by Microsoft Word
    start: date
    end: date

    @model_validator(mode="after")
    def _check(self):
        if self.end < self.start:
            raise ValueError("The To date is before the From date.")
        if self.end > last_allowed_end(self.start):
            raise ValueError(f"The dates can be at most {MAX_PERIOD_MONTHS} months apart: from {self.start:%d-%m-%Y} the "
                             f"latest To date is {last_allowed_end(self.start):%d-%m-%Y}.")
        return self


# ── helpers ─────────────────────────────────────────────────────────────────────────────────────────────────────────

def _clean(values: list[str], limit: int = 120) -> list[str]:
    seen, out = set(), []
    for value in values:
        for part in input_sheet.lines_from_text(str(value)):
            if len(part) <= limit and part.lower() not in seen:
                seen.add(part.lower())
                out.append(part)
    return out


def _clean_names(values: list[str]) -> list[str]:
    seen, out = set(), []
    for value in values:
        for part in input_sheet.lines_from_text(str(value), commas=False):
            if len(part) <= 200 and part.lower() not in seen:
                seen.add(part.lower())
                out.append(part)
    return out


def _list_path(token: str | None) -> tuple[Path | None, str]:
    if not token:
        return None, ""
    if not _TOKEN.match(token):
        raise HTTPException(status_code=400, detail="The list is not recognised. Choose the file again.")
    for path in sorted(_ROOT.glob(f"{token}.*")):
        if path.suffix.lower() in _LIST_SUFFIXES:           # not the small file that remembers the name
            meta = path.with_suffix(".name")
            return path, (meta.read_text(encoding="utf-8") if meta.exists() else path.name)
    raise HTTPException(status_code=410, detail="The uploaded list has expired. Choose the file again.")


def _spec(body: SelectionIn) -> dict:
    path, name = _list_path(body.list_token)
    spec = {
        "numbers": _clean(body.numbers), "codes": _clean(body.codes), "names": _clean_names(body.names),
        "input": str(path) if path else None, "input_name": name, "sheet": body.sheet,
        "start": body.start.isoformat(), "end": body.end.isoformat(), "pdf_maker": body.pdf_maker,
    }
    if not (spec["numbers"] or spec["codes"] or spec["names"] or spec["input"]):
        raise HTTPException(status_code=422, detail="Give at least one tax invoice number, customer code or customer name.")
    return spec


# ── routes ──────────────────────────────────────────────────────────────────────────────────────────────────────────

@router.get("/status")
def status(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    info = assets.status()
    today = today_ist()
    sync = customers.status(db)
    if sync["count"] == 0 and sync["due"] and not sync["running"]:
        customers.enqueue_due_refresh(owner_id=user.id)     # the very first list is fetched as soon as the page is opened
    return {
        "assets": info,
        "assets_ready": not assets.missing_required(),
        "is_admin": user.role == "admin",
        "customers": sync,
        "max_invoices": engine.MAX_INVOICES,
        "max_invoices_word": engine.MAX_INVOICES_WORD,
        "word": word_render.status(),
        "max_matches": customers.MAX_MATCHES,
        "today": today.isoformat(),
        "max_period_months": MAX_PERIOD_MONTHS,
        "month_start": today.replace(day=1).isoformat(),
        "default_start": (today - timedelta(days=30)).isoformat(),
    }


@router.get("/template")
def template():
    return Response(
        content=input_sheet.template_bytes(), media_type=_XLSX,
        headers={"Content-Disposition": 'attachment; filename="Invoice list - input format.xlsx"', "Cache-Control": "no-store"},
    )


@router.post("/list")
def upload_list(file: UploadFile = File(...)):
    data = file.file.read(_LIST_LIMIT_MB * 1024 * 1024 + 1)
    if len(data) > _LIST_LIMIT_MB * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"The file is over {_LIST_LIMIT_MB} MB.")
    name = re.sub(r"[^\w .()-]", "_", Path(file.filename or "list.xlsx").name)[-80:]
    try:
        sheet, sheets, rows, repeats = input_sheet.read_input(data, name)
    except input_sheet.InputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not rows:
        raise HTTPException(status_code=400, detail="The list has no rows with a GST invoice number.")
    _ROOT.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    suffix = Path(name).suffix.lower()
    if suffix not in _LIST_SUFFIXES:
        raise HTTPException(status_code=400, detail="Choose an Excel file (.xlsx, .xlsm or .xlsb).")
    (_ROOT / f"{token}{suffix}").write_bytes(data)
    (_ROOT / f"{token}.name").write_text(name, encoding="utf-8")
    return {"token": token, "name": name, "sheet": sheet, "sheets": sheets, "count": len(rows),
            "repeats": [{"row": r[0], "gst": r[1], "why": r[3]} for r in repeats[:20]], "repeat_count": len(repeats)}


@router.post("/assets/import")
def import_assets(file: UploadFile = File(...), admin: User = Depends(require_admin)):
    data = file.file.read(_TEMPLATE_LIMIT_MB * 1024 * 1024 + 1)
    if len(data) > _TEMPLATE_LIMIT_MB * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"The file is over {_TEMPLATE_LIMIT_MB} MB.")
    try:
        stored = assets.import_from_template(data)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"stored": stored, "assets": assets.status(), "assets_ready": not assets.missing_required()}


@router.get("/customers/suggest")
def suggest(q: str = Query("", max_length=120), db: Session = Depends(get_db)):
    return {"items": customers.suggest(db, q)}


@router.post("/customers/refresh")
def refresh_customers(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    state = customers.status(db)
    if state["running"]:
        return {"started": False, "customers": state}
    job_id = submit_job(customers.refresh_job, owner_id=user.id, cancel_on_disconnect=False)
    return {"started": True, "job_id": job_id, "customers": state}


@router.post("/preview")
def preview(body: SelectionIn, db: Session = Depends(get_db)):
    try:
        return engine.preview(_spec(body), db)
    except JobUserError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _run_job(spec: dict, output_path: str, download_name: str, progress_cb=None, cancel_event=None) -> dict:
    db = SessionLocal()
    try:
        return engine.run(spec, output_path, download_name, db, progress_cb=progress_cb, cancel_event=cancel_event)
    finally:
        db.close()


@router.post("/run")
def run(body: SelectionIn, user: User = Depends(get_current_user)):
    if body.pdf_maker == "word":
        word = word_render.status()
        if not word["available"]:
            raise HTTPException(status_code=409, detail="Microsoft Word cannot be used: " + word["reason"])
    elif assets.missing_required():
        raise HTTPException(status_code=409, detail="The invoice pictures are not set up yet. An administrator imports "
                                                    "them once on this page.")
    spec = _spec(body)
    # directly in the scratch folder (not under _ROOT): the sweeper judges a folder by when something was last added to
    # it, so a run's own folder must be a top-level entry that the run keeps fresh
    output = SCRATCH_DIR / f"sales-invoices-{uuid.uuid4().hex}.zip"
    name = f"Sales Invoices {body.start:%d-%m-%Y} to {body.end:%d-%m-%Y}.zip"
    job_id = submit_job(_run_job, spec, str(output), name, owner_id=user.id)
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
