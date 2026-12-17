"""Ultrafine IOCL Reco routes (stable app key: ultrafine-iocl-reco).

  POST /statement           upload the IOCL statement; the reconciliation is built in a background job
  POST /build/{token}       build again from the same upload (after the missing cards are mapped, or without them)
  GET  /jobs/{job_id}       the job's progress; its result is either the cards that need mapping, or the figures
  POST /jobs/{job_id}/cancel
  GET  /download/{token}    the reconciliation workbook
  GET  /cards               the card mappings
  PUT  /cards/{card_no}     add or change one
  DELETE /cards/{card_no}   archive one
  POST /cards/import        take mappings from earlier working files (or an exported list)
  GET  /cards/export        the mappings as a workbook

The card mappings are the company's data: they live in the database only. Uploaded statements and finished
workbooks are kept per user for a day.
"""

from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import List

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.config import SCRATCH_DIR
from app.database import SessionLocal, get_db
from app.jobs import JobUserError, cancel_job, get_job, submit_job
from app.models import User
from app.permissions import require_app_access
from app.services import tabular_input
from app.services.iocl_reco import mappings, report, statement
from app.uploads import save_upload

router = APIRouter(
    prefix="/api/tools/iocl-reco", tags=["iocl-reco"],
    dependencies=[Depends(require_app_access("ultrafine-iocl-reco"))],
)

_ROOT = SCRATCH_DIR / "iocl-reco"
_TOKEN = re.compile(r"^[0-9a-f]{32}$")
_CARD = re.compile(r"^\d{10,24}$")
_KEEP_HOURS = 24
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_STATEMENT_TYPES = (".csv", ".xlsx", ".xlsm", ".xlsb", ".xls")


class CardBody(BaseModel):
    location: str = Field(max_length=120)
    vendor_name: str = Field(max_length=180)
    vehicle_type: str = Field(default="", max_length=80)
    vehicle_no: str = Field(default="", max_length=64)


class BuildBody(BaseModel):
    allow_unmapped: bool = False


def _user_dir(user: User) -> Path:
    path = _ROOT / str(user.id)
    path.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - _KEEP_HOURS * 3600
    try:
        for item in path.iterdir():
            if item.stat().st_mtime < cutoff:
                shutil.rmtree(item, ignore_errors=True) if item.is_dir() else item.unlink(missing_ok=True)
    except OSError:
        pass
    return path


def _run_job(folder: str, allow_unmapped: bool = False, progress_cb=None) -> dict:
    """The background job. ``folder`` holds one upload: the statement and upload.json (its name)."""
    progress = progress_cb or (lambda *_: None)
    folder_path = Path(folder)
    info = json.loads((folder_path / "upload.json").read_text(encoding="utf-8"))
    progress(0.1, "Reading the statement...")
    data = statement.read(folder_path / info["stored"], info["name"])

    progress(0.45, "Matching the cards...")
    db = SessionLocal()
    try:
        cards = mappings.load(db)
    finally:
        db.close()

    result = {
        "token": folder_path.name,
        "file_name": info["name"],
        "period_from": data.period_from.isoformat(),
        "period_to": data.period_to.isoformat(),
        "customer_id": data.customer_id,
        "opening": data.opening,
        "closing": data.closing,
        "money_in": data.money_in,
        "money_out": data.money_out,
        "balance_check": data.balance_check,
        "sales_count": len(data.sales),
        "sales_total": data.total,
        "warnings": data.warnings,
        "unmapped": report.unmapped_cards(data, cards),
        "built": False,
    }
    if result["unmapped"] and not allow_unmapped:
        progress(1.0, "Some cards need mapping")
        return result

    progress(0.6, "Writing the workbook...")
    name = f"IOCL Working {data.period_to:%B %Y}.xlsx"
    built = report.build(data, cards, folder_path / "reco.xlsx")
    (folder_path / "download.json").write_text(json.dumps({"download_name": name}), encoding="utf-8")
    result.update(built=True, download_name=name, tree=built["tree"])
    progress(1.0, "The reconciliation is ready")
    return result


def _folder(user: User, token: str) -> Path:
    if not _TOKEN.match(token or ""):
        raise HTTPException(status_code=404, detail="Not found")
    folder = _ROOT / str(user.id) / token
    if not (folder / "upload.json").is_file():
        raise HTTPException(status_code=404, detail="This statement is no longer available. Upload it again.")
    return folder


@router.post("/statement")
async def upload_statement(file: UploadFile = File(...), user: User = Depends(get_current_user)):
    name = Path(file.filename or "").name
    if not name.lower().endswith(_STATEMENT_TYPES):
        raise HTTPException(status_code=400, detail=f"'{name or 'The file'}' is not a supported file. Upload the IOCL "
                                                    "statement as CSV (or Excel). The PDF cannot be used.")
    folder = _user_dir(user) / uuid.uuid4().hex
    folder.mkdir()
    try:
        saved = await save_upload(file, folder)
        (folder / "upload.json").write_text(json.dumps({"name": name, "stored": saved.name}), encoding="utf-8")
        job_id = submit_job(_run_job, str(folder), False, owner_id=user.id)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return {"job_id": job_id}


@router.post("/build/{token}")
def build_again(token: str, body: BuildBody, user: User = Depends(get_current_user)):
    folder = _folder(user, token)
    return {"job_id": submit_job(_run_job, str(folder), body.allow_unmapped, owner_id=user.id)}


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


@router.get("/download/{token}")
def download(token: str, user: User = Depends(get_current_user)):
    folder = _folder(user, token)
    path = folder / "reco.xlsx"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="The workbook has not been built yet.")
    name = json.loads((folder / "download.json").read_text(encoding="utf-8"))["download_name"]
    return FileResponse(str(path), filename=name, media_type=_XLSX)


# ── card mappings ──────────────────────────────────────────────────────────

@router.get("/cards")
def list_cards(db: Session = Depends(get_db)):
    cards = sorted(mappings.load(db).values(),
                   key=lambda c: (c["location"].casefold(), c["vendor_name"].casefold(), c["card_no"]))
    return {"cards": cards}


@router.put("/cards/{card_no}")
def put_card(card_no: str, body: CardBody, db: Session = Depends(get_db)):
    if not _CARD.match(card_no):
        raise HTTPException(status_code=400, detail="A card number is digits only (10 to 24 of them).")
    if not mappings.tidy(body.location) or not mappings.tidy(body.vendor_name):
        raise HTTPException(status_code=400, detail="Location and Vendor Name are both needed.")
    mappings.save(db, card_no, body.model_dump())
    return {"card": mappings.load(db)[card_no]}


@router.delete("/cards/{card_no}")
def delete_card(card_no: str, db: Session = Depends(get_db)):
    if not mappings.delete(db, card_no):
        raise HTTPException(status_code=404, detail="That card has no mapping.")
    return {"removed": card_no}


def _import(files: list[tuple[str, str]]) -> dict:
    found, empty = mappings.read_working_files(files)
    if not found:
        raise JobUserError("No card mappings were found. A working file needs the columns Customer ID/Card PAN, "
                           "Location and Vendor Name on its data sheet.")
    db = SessionLocal()
    try:
        result = mappings.apply_import(db, found)
    finally:
        db.close()
    result["files_without_mappings"] = empty
    return result


@router.post("/cards/import")
async def import_cards(files: List[UploadFile] = File(...), user: User = Depends(get_current_user)):
    if len(files) > 24:
        raise HTTPException(status_code=400, detail="Import at most 24 files at a time.")
    folder = _user_dir(user) / f"import_{uuid.uuid4().hex}"
    folder.mkdir()
    try:
        saved = []
        for upload in files:
            name = Path(upload.filename or "").name
            if not name.lower().endswith((".xlsx", ".xlsm")):
                raise HTTPException(status_code=400, detail=f"'{name}' is not an .xlsx working file.")
            saved.append((name, str(await save_upload(upload, folder))))
        try:
            return await run_in_threadpool(_import, saved)
        except JobUserError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@router.get("/cards/export")
def export_cards(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    path = _user_dir(user) / f"cards_{uuid.uuid4().hex}.xlsx"
    mappings.export(db, path)
    return FileResponse(str(path), filename="IOCL card mappings.xlsx", media_type=_XLSX)
