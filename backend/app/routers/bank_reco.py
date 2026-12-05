"""RDC Bank Reco Application routes (stable app key: bank-reco).

A port of manish-sir-reco's reco.py (RDC General Ledger Reconciliation with Manish sir's rules):
same inputs (bank account number, cut-off date, bank statement closing balance), same workbook.

  GET  /accounts           bank account suggestions (number, name, bank) from the ERP; kept for 10 minutes
  POST /run                {account, cutoff (YYYY-MM-DD), closing} -> {job_id}
  GET  /jobs/{job_id}      progress; when done, the result holds the totals and the sheet counts
  POST /jobs/{job_id}/cancel
  GET  /download/{job_id}  the reconciliation workbook (.xlsx)

The ERP work is in app.services.bank_reco (engine.py: the run; sql.py: the SQL; rules.py; workbook.py).
"""

from __future__ import annotations

import math
import re
import threading
import time
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.auth import get_current_user
from app.config import (
    DATA_DIR,
    ORACLE_HOST,
    ORACLE_INSTANT_CLIENT_DIR,
    ORACLE_PASSWORD,
    ORACLE_PORT,
    ORACLE_SERVICE_NAME,
    ORACLE_USER,
    SCRATCH_DIR,
)
from app.jobs import JobUserError, cancel_job, get_job, submit_job
from app.models import User
from app.permissions import require_app_access
from app.services.bank_reco import engine
from app.services.unapplied_receipts import processor

router = APIRouter(
    prefix="/api/tools/bank-reco", tags=["bank-reco"],
    dependencies=[Depends(require_app_access("bank-reco"))],
)

_ORACLE_CFG = processor.OracleConfig(
    host=ORACLE_HOST, port=ORACLE_PORT, service_name=ORACLE_SERVICE_NAME,
    user=ORACLE_USER, password=ORACLE_PASSWORD, instant_client_dir=ORACLE_INSTANT_CLIENT_DIR,
)
_OUT_DIR = SCRATCH_DIR / "bank-reco"
_TIMINGS = DATA_DIR / "bank_reco_timings.json"
_KEEP_HOURS = 24
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_ACCOUNTS_TTL = 600
_accounts_lock = threading.Lock()
_accounts_cache: dict = {"at": 0.0, "rows": None}


def _clean_old_outputs() -> None:
    cutoff = time.time() - _KEEP_HOURS * 3600
    try:
        for item in _OUT_DIR.iterdir():
            if item.is_file() and item.stat().st_mtime < cutoff:
                item.unlink(missing_ok=True)
    except OSError:
        pass


@router.get("/accounts")
def accounts(user: User = Depends(get_current_user)):
    """Bank accounts for the suggestions. Read from the ERP once every 10 minutes at most."""
    with _accounts_lock:
        if _accounts_cache["rows"] is not None and time.monotonic() - _accounts_cache["at"] < _ACCOUNTS_TTL:
            return {"accounts": _accounts_cache["rows"]}
        try:
            rows = engine.list_accounts(_ORACLE_CFG)
        except JobUserError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        _accounts_cache.update(at=time.monotonic(), rows=rows)
        return {"accounts": rows}


class RunBody(BaseModel):
    account: str
    cutoff: str
    closing: str | float


def parse_closing(value) -> float:
    """'-12,345,678.90', '-12345678.90', ' 1 234.50 ' -> float; anything else -> ValueError."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
    else:
        text = re.sub(r"[\s,]", "", str(value or ""))
        if not re.fullmatch(r"[+-]?(\d+(\.\d*)?|\.\d+)", text):
            raise ValueError(value)
        number = float(text)
    if not math.isfinite(number):
        raise ValueError(value)
    return number


def _run_job(account: str, cutoff: str, closing: float, progress_cb=None, cancel_event=None) -> dict:
    _OUT_DIR.mkdir(parents=True, exist_ok=True)
    _clean_old_outputs()
    return engine.run_reco(_ORACLE_CFG, account, date.fromisoformat(cutoff), closing, _OUT_DIR,
                           progress_cb=progress_cb, cancel_event=cancel_event, timings_path=_TIMINGS)


@router.post("/run")
def run(body: RunBody, user: User = Depends(get_current_user)):
    account = (body.account or "").strip()
    if not account:
        raise HTTPException(status_code=400, detail="Choose the bank account.")
    if len(account) > 80:
        raise HTTPException(status_code=400, detail="That bank account number is too long.")
    try:
        cutoff = date.fromisoformat((body.cutoff or "").strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="Choose the cut-off date.")
    if cutoff > date.today():
        raise HTTPException(status_code=400, detail="The cut-off date cannot be after today.")
    try:
        closing = parse_closing(body.closing)
    except ValueError:
        raise HTTPException(status_code=400,
                            detail="Enter the closing balance as a number, e.g. -12345678.90 or -1,23,45,678.90.")
    job_id = submit_job(_run_job, account, cutoff.isoformat(), closing, owner_id=user.id)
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


@router.get("/download/{job_id}")
def download(job_id: str, user: User = Depends(get_current_user)):
    job = get_job(job_id, owner_id=user.id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job["status"] != "done":
        raise HTTPException(status_code=409, detail="The workbook is not ready yet.")
    result = job.get("result") or {}
    path = Path(result.get("output_path", ""))
    if not path.is_file() or path.parent.resolve() != _OUT_DIR.resolve():
        raise HTTPException(status_code=404, detail="This workbook is no longer available. Run the reconciliation again.")
    return FileResponse(str(path), filename=result.get("download_filename") or "RDC GL Reconciliation.xlsx",
                        media_type=_XLSX)
