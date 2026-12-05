"""RDC HUNDI number & Party Name Separator routes (stable app key: hundi-party-separator).

  GET  /template          the input format (the bank statement's layout, with made-up rows)
  POST /process           upload the bank statement; it is filled at once (a statement is a few thousand rows, so
                          no background job) and a preview comes back
  GET  /download/{token}  the statement as .xlsx with "Bank Party Name" and "ERP Doc No" filled on every NEFT and
                          FT row; every other row and cell as it was

The splitting rules are in app.services.hundi_separator, the filling in its statement.py. Uploads are deleted as
soon as they are read; outputs are kept per user for a day.
"""

from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from app.auth import get_current_user
from app.config import SCRATCH_DIR
from app.jobs import JobUserError
from app.models import User
from app.permissions import require_app_access
from app.services import hundi_separator, tabular_input
from app.services.hundi_separator import statement
from app.uploads import save_upload

router = APIRouter(
    prefix="/api/tools/hundi-party-separator", tags=["hundi-party-separator"],
    dependencies=[Depends(require_app_access("hundi-party-separator"))],
)

_ROOT = SCRATCH_DIR / "hundi-separator"
_TOKEN = re.compile(r"^[0-9a-f]{32}$")
_KEEP_HOURS = 24
_PREVIEW_ROWS = 200
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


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


def _output_name(upload_name: str) -> str:
    stem = Path(upload_name or "").stem.strip() or "Transactions"
    stem = re.sub(r'[\\/:*?"<>|]+', " ", stem).strip()[:80] or "Transactions"
    return f"{stem} - HUNDI filled.xlsx"


@router.get("/template")
def template(user: User = Depends(get_current_user)):
    path = _user_dir(user) / f"template_{uuid.uuid4().hex}.xlsx"
    hundi_separator.write_template(path)
    return FileResponse(str(path), filename="HUNDI_Party_Separator_Input_Format.xlsx", media_type=_XLSX)


def _process(source_path: Path, upload_name: str, sheet: Optional[str], out_dir: Path) -> dict:
    token = uuid.uuid4().hex
    out_path = out_dir / f"{token}.xlsx"
    try:
        filled = statement.fill_statement(source_path, out_path, sheet=sheet or None, shown_name=upload_name)
    except Exception:
        out_path.unlink(missing_ok=True)
        raise
    if not filled.filled:
        out_path.unlink(missing_ok=True)
        raise JobUserError(f"No NEFT or FT rows were found in the Transaction Description column of "
                           f"'{upload_name}' (sheet '{filled.sheet}'), so there is nothing to fill.")
    download_name = _output_name(upload_name)
    (out_dir / f"{token}.json").write_text(json.dumps({"download_name": download_name}), encoding="utf-8")
    return {
        "token": token,
        "file_name": upload_name,
        "download_name": download_name,
        "sheet": filled.sheet,
        "heading_row": filled.heading_row,
        "sheets_with_column": filled.sheets_with_column,
        "added_headings": filled.added_headings,
        "counts": hundi_separator.counts(filled.rows),
        "preview": [
            {"row": excel_row, "description": r.description, "hundi": r.hundi, "party": r.party, "kind": r.kind,
             "remark": r.remark}
            for excel_row, r in filled.filled[:_PREVIEW_ROWS]
        ],
        "preview_limit": _PREVIEW_ROWS,
    }


@router.post("/process")
async def process(file: UploadFile = File(...), sheet: Optional[str] = Form(None),
                  user: User = Depends(get_current_user)):
    name = Path(file.filename or "").name
    if not name.lower().endswith(tabular_input.SUPPORTED_EXTENSIONS):
        raise HTTPException(status_code=400, detail=f"'{name or 'The file'}' is not a supported file. "
                                                    f"Upload {tabular_input.SUPPORTED_TEXT}.")
    out_dir = _user_dir(user)
    incoming = out_dir / f"in_{uuid.uuid4().hex}"
    incoming.mkdir()
    try:
        saved = await save_upload(file, incoming)
        return await run_in_threadpool(_process, saved, name, (sheet or "").strip() or None, out_dir)
    except JobUserError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        shutil.rmtree(incoming, ignore_errors=True)


@router.get("/download/{token}")
def download(token: str, user: User = Depends(get_current_user)):
    if not _TOKEN.match(token or ""):
        raise HTTPException(status_code=404, detail="Not found")
    out_dir = _ROOT / str(user.id)
    path = out_dir / f"{token}.xlsx"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="This result is no longer available. Upload the file again.")
    try:
        name = json.loads((out_dir / f"{token}.json").read_text(encoding="utf-8"))["download_name"]
    except (OSError, ValueError, KeyError):
        name = "HUNDI and Party.xlsx"
    return FileResponse(str(path), filename=name, media_type=_XLSX)
