"""Trial Balance — Location-wise Report Automation tool routes.

Ports the desktop app's flow (see the sibling source repo's main.py /
processor.py / mapping_store.py) onto the shared FastAPI backend:

  1. POST /accounts          – upload the Detail Trial Balance HTML/XLS
                               export, parse it just enough to return the
                               distinct (Account Code, Description) pairs
                               for the frontend's account-picker step
                               (mirrors the desktop app's blocking
                               _AccountPickerDialog, now a two-step API).
                               The parsed rows are stashed server-side keyed
                               by a short-lived durable token so
                               /process doesn't need the file re-uploaded
                               or re-parsed.
  2. POST /process           – takes that token + the user's selected
                               Account Codes, runs process_report/
                               to_excel_bytes as a background job.
  3. GET  /jobs/{job_id}     – poll job status/progress.
  4. GET  /download/{job_id} – download the finished .xlsx once done.
  5. POST /mappings/fix      – the REST equivalent of the desktop app's
                               "Mapping Not Found" popup's "Update Mapping"
                               dialog: set Location Name + Region for one
                               Location Code (both fields required, exactly
                               like the original _EntryDialog).
  6. Four CRUD route groups, one per mapping table (location-codes,
     location-region, region-incharge, account-ho) — all backed by the
     shared MySQL database (see services/trial_balance/models.py), not an
     xlsx file.

No bulk mapping import/export routes: rdc_payables.py (the sibling tool
already ported onto this suite) has none either, and its
services/rdc_payables/mapping_store.py explicitly documents that the
bundled workbook is a one-way deployment seed only — "there is no
user-facing import/export" — confirming this was a deliberate suite-wide
removal, not an oversight. This tool follows the same rule.

This tool has no email feature in the original desktop app, so none is
added here.
"""

import gzip
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.config import SCRATCH_DIR
from app.database import SessionLocal, get_db
from app import jobs
from app.jobs import cancel_job, get_job, loads_value, run_cpu_phase, submit_job, dumps_value
from app.models import TrialBalanceUploadToken, User
from app.permissions import require_app_access
from app.routers.finished_report_mail import make_finished_report_mail_router
from app.regional import format_indian_number, now_ist
from app.services.trial_balance import mapping_store, processor
from app.uploads import save_upload

router = APIRouter(
    prefix="/api/tools/trial-balance", tags=["trial-balance"],
    dependencies=[Depends(require_app_access("trial-balance"))],
)

router.include_router(make_finished_report_mail_router("trial-balance", "Trial Balance Location Wise Report"))

_XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# ── durable token stash for the upload -> account-picker -> process flow ──
# Metadata is stored in MySQL. Parsed rows live in a gzip-compressed, UUID
# scratch file shared by every process on this server, avoiding an enormous
# database payload while remaining safe across API workers and restarts.
_ACCOUNTS_TTL_SECONDS = 30 * 60


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _prune_stash(db: Session) -> None:
    now = _utcnow()
    expired = (
        db.query(TrialBalanceUploadToken)
        .filter(
            TrialBalanceUploadToken.expires_at < now,
            TrialBalanceUploadToken.is_deleted.is_(False),
        )
        .all()
    )
    for entry in expired:
        entry.is_deleted = True
        Path(entry.input_path).unlink(missing_ok=True)
        Path(entry.parsed_path).unlink(missing_ok=True)
    if expired:
        db.commit()


# ── request bodies ─────────────────────────────────────────────────────────

class ProcessRequest(BaseModel):
    token: str
    account_codes: list[str] = Field(default_factory=list)
    allow_unmapped: bool = False


class MappingFixRequest(BaseModel):
    location_code: str
    location_name: str
    region: str


class LocationCodeBody(BaseModel):
    location_code: str
    location_name: str = ""


class LocationRegionBody(BaseModel):
    location_name: str
    region: str = ""


class RegionInchargeBody(BaseModel):
    region: str
    accounts_incharge: str = ""


class AccountHoBody(BaseModel):
    account_code: str
    ho_person: str = ""


# ── 1. Upload + account picker (POST /accounts) ─────────────────────────────

@router.post("/accounts")
async def parse_accounts(
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Parse the uploaded Detail Trial Balance export and return every
    distinct (Account Code, Description) pair found, for the frontend's
    account-picker step. The parsed rows are kept server-side under a
    token so POST /process can reuse them without re-uploading."""
    input_path = await save_upload(file, SCRATCH_DIR)
    try:
        # CPU-bound (regex parse over the whole file) - runs on the CPU
        # process pool via the awaitable variant so it doesn't block this
        # process's event loop (and every other request it's serving)
        # while parsing a large export.
        columns, rows = await jobs.run_cpu_phase_async(processor.parse_html_report, str(input_path))
    except Exception:
        input_path.unlink(missing_ok=True)
        raise

    pairs = processor.distinct_account_descriptions(columns, rows)
    token = str(uuid.uuid4())
    parsed_path = SCRATCH_DIR / f"{token}_trial_balance_rows.json.gz"
    try:
        with gzip.open(parsed_path, "wt", encoding="utf-8") as output:
            output.write(dumps_value({"columns": columns, "rows": rows}))
        _prune_stash(db)
        db.add(
            TrialBalanceUploadToken(
                token=token,
                owner_id=user.id,
                input_path=str(input_path),
                parsed_path=str(parsed_path),
                download_filename=(
                    f"{Path(file.filename or 'Trial_Balance').stem}_Location_Report.xlsx"
                ),
                created_at=_utcnow(),
                expires_at=_utcnow() + timedelta(seconds=_ACCOUNTS_TTL_SECONDS),
                is_deleted=False,
            )
        )
        db.commit()
    except Exception:
        input_path.unlink(missing_ok=True)
        parsed_path.unlink(missing_ok=True)
        raise

    return {
        "token": token,
        "raw_row_count": len(rows),
        "accounts": [{"account_code": code, "description": desc} for code, desc in pairs],
    }


# ── 2. /process job pipeline ────────────────────────────────────────────────

def _run_process_job(input_path: str, columns: list, rows: list,
                      pivot_accounts: list, output_path: str,
                      download_filename: str,
                      allow_unmapped: bool = False,
                      progress_cb=None) -> dict:
    """Runs in the background job pool — mirrors the desktop app's
    _worker() in main.py, including how the "Mapping Not Found" /
    missing-codes list is computed.

    Opens its own short-lived DB session via SessionLocal() rather than
    reusing a FastAPI-injected one: by the time this function actually
    runs, the request that queued the job has already returned and its
    Depends(get_db) session has been closed."""
    log: list[str] = []

    def add_log(level: str, message: str) -> None:
        stamp = now_ist().strftime("%H:%M:%S")
        log.append(f"[{level}] [{stamp}] {message}")

    if progress_cb:
        progress_cb(0.05, "Loading centralized mappings...")
    add_log("INFO", f"Starting: {Path(input_path).name}")

    try:
        db = SessionLocal()
        try:
            loc_name_map, region_incharge_map, name_region_map, account_ho_map = mapping_store.load_all(db)
        finally:
            db.close()

        raw_row_count = len(rows)
        add_log("OK", f"Parsed {format_indian_number(raw_row_count)} rows")

        if progress_cb:
            progress_cb(0.35, "Deriving Location Code and cascading mappings...")
        # CPU-bound (pandas transform) - real multi-core throughput via the
        # process pool instead of a GIL-bound thread.
        df, missing_codes, missing_account_ho = run_cpu_phase(
            processor.process_report,
            columns, rows, loc_name_map, region_incharge_map, name_region_map, account_ho_map,
        )
        add_log("OK", f"Output rows: {format_indian_number(len(df))}")

        # a row with a Region but no Accounts Incharge for it would be written with a blank incharge
        regions_without_incharge = []
        if "Region" in df.columns and "Accounts Incharge" in df.columns:
            region_col = df["Region"].fillna("").astype(str).str.strip()
            incharge_col = df["Accounts Incharge"].fillna("").astype(str).str.strip()
            regions_without_incharge = sorted(region_col[(region_col != "") & (incharge_col == "")].unique().tolist())

        if missing_codes:
            add_log("WARN", f"Unmapped location codes: {format_indian_number(len(missing_codes))}")
        if missing_account_ho:
            add_log("WARN", f"Unmapped account HO codes: {format_indian_number(len(missing_account_ho))}")
        if regions_without_incharge:
            add_log("WARN", "Region not mapped to an Accounts Incharge: " + ", ".join(regions_without_incharge))

        has_unmapped = bool(missing_codes or missing_account_ho or regions_without_incharge)
        if has_unmapped and not allow_unmapped:
            add_log("WARN", "Fix the mappings above and regenerate - report was not written yet.")
            return {
                "needs_mapping_fix": True,
                "missing_codes": sorted(missing_codes, key=lambda c: (len(c), c)),
                "missing_account_ho": sorted(missing_account_ho, key=lambda c: (len(c), c)),
                "regions_without_incharge": regions_without_incharge,
                "raw_row_count": raw_row_count,
                "log": log,
            }
        if has_unmapped:
            add_log("WARN", "Writing the report anyway - unmapped values stay blank.")

        matched_count = int((df["Region"] != "").sum())
        unmatched_count = len(df) - matched_count

        if progress_cb:
            progress_cb(0.7, "Generating Excel output...")
        add_log("INFO", "Generating Excel output...")
        xlsx_bytes = run_cpu_phase(
            processor.to_excel_bytes, df, pivot_accounts if pivot_accounts else None,
            progress_cb=progress_cb,
        )
        Path(output_path).write_bytes(xlsx_bytes)
    finally:
        Path(input_path).unlink(missing_ok=True)

    add_log(
        "OK",
        f"Done - {download_filename} ({format_indian_number(len(xlsx_bytes) // 1024)} KB)",
    )
    if progress_cb:
        progress_cb(1.0, "Report ready")

    return {
        "needs_mapping_fix": False,
        "allowed_unmapped": has_unmapped,
        "output_path": str(output_path),
        "download_filename": download_filename,
        "missing_codes": sorted(missing_codes, key=lambda c: (len(c), c)),
        "missing_account_ho": sorted(missing_account_ho, key=lambda c: (len(c), c)),
        "regions_without_incharge": regions_without_incharge,
        "row_count": len(df),
        "raw_row_count": raw_row_count,
        "matched_count": matched_count,
        "unmatched_count": unmatched_count,
        "log": log,
    }


def _run_process_job_from_stash(
    input_path: str,
    parsed_path: str,
    pivot_accounts: list,
    output_path: str,
    download_filename: str,
    allow_unmapped: bool = False,
    progress_cb=None,
) -> dict:
    """Worker entry point that rehydrates the durable parsed-row scratch file."""
    with gzip.open(parsed_path, "rt", encoding="utf-8") as source:
        parsed = loads_value(source.read())
    return _run_process_job(
        input_path,
        parsed["columns"],
        parsed["rows"],
        pivot_accounts,
        output_path,
        download_filename,
        allow_unmapped=allow_unmapped,
        progress_cb=progress_cb,
    )


@router.post("/process")
def submit_process(
    body: ProcessRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _prune_stash(db)
    entry = (
        db.query(TrialBalanceUploadToken)
        .filter(
            TrialBalanceUploadToken.token == body.token,
            TrialBalanceUploadToken.owner_id == user.id,
            TrialBalanceUploadToken.expires_at >= _utcnow(),
            TrialBalanceUploadToken.is_deleted.is_(False),
        )
        .first()
    )
    if entry is None:
        raise HTTPException(status_code=404, detail="Upload token not found or expired — please re-upload the file")

    parsed_path = Path(entry.parsed_path)
    if not parsed_path.is_file():
        entry.is_deleted = True
        db.commit()
        raise HTTPException(status_code=404, detail="Upload token not found or expired — please re-upload the file")
    with gzip.open(parsed_path, "rt", encoding="utf-8") as source:
        parsed = loads_value(source.read())
    selected = set(body.account_codes or [])
    pairs = processor.distinct_account_descriptions(parsed["columns"], parsed["rows"])
    pivot_accounts = [(code, desc) for code, desc in pairs if code in selected]

    output_path = SCRATCH_DIR / f"{uuid.uuid4()}_Location_Report.xlsx"

    job_id = submit_job(
        _run_process_job_from_stash,
        entry.input_path,
        entry.parsed_path,
        pivot_accounts,
        str(output_path),
        entry.download_filename,
        allow_unmapped=body.allow_unmapped,
        owner_id=user.id,
    )

    # Deliberately NOT popped here: the desktop app's "Mapping Not Found"
    # flow re-runs the exact same parsed file against freshly-reloaded
    # mappings when the user clicks "Regenerate Report" after fixing a
    # mapping, without re-uploading. Keeping the token alive (until its TTL
    # or the next /accounts call for a new file) lets the frontend call
    # /process again with the same token instead of forcing a re-upload.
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
def download_report(job_id: str, user: User = Depends(get_current_user)):
    job = get_job(job_id, owner_id=user.id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job["status"] != "done":
        raise HTTPException(status_code=409, detail="Job is not finished yet")

    result = job.get("result") or {}
    output_path = Path(result.get("output_path", ""))
    if not output_path.is_file():
        raise HTTPException(status_code=404, detail="Output file not found")

    filename = result.get("download_filename") or "Location_Report.xlsx"
    return FileResponse(path=str(output_path), filename=filename, media_type=_XLSX_MEDIA_TYPE)


# ── missing-mapping fix-up (mirrors _MissingPopup's "Update Mapping" dialog) ─

@router.post("/mappings/fix")
def fix_mapping(payload: MappingFixRequest, db: Session = Depends(get_db),
                 user: User = Depends(get_current_user)):
    """Sets Location Name (Location Code Map) and Region (Location Region
    Map) together for one Location Code — exactly like the desktop app's
    _MissingPopup._resolve_selected, which required both fields non-empty.
    Accounts Incharge is deliberately not settable here: it always derives
    from the Region Incharge Map at report-generation time."""
    code = payload.location_code.strip()
    name = payload.location_name.strip()
    region = payload.region.strip()
    if not code or not name or not region:
        raise HTTPException(status_code=400, detail="location_code, location_name and region are all required")

    mapping_store.upsert_location_code(db, code, name)
    mapping_store.upsert_location_region(db, name, region)
    return {"ok": True, "location_code": code, "location_name": name, "region": region}


# ── 1. Location Code Map  (key = location_code) ─────────────────────────────

@router.get("/mappings/location-codes")
def list_location_codes(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    loc_name_map, *_ = mapping_store.load_all(db)
    return [
        {"location_code": code, "location_name": name}
        for code, name in sorted(loc_name_map.items(), key=lambda kv: (len(kv[0]), kv[0]))
    ]


@router.post("/mappings/location-codes")
def add_location_code(body: LocationCodeBody, db: Session = Depends(get_db),
                       user: User = Depends(get_current_user)):
    code = body.location_code.strip()
    if not code:
        raise HTTPException(status_code=400, detail="location_code is required")
    name = body.location_name.strip()
    mapping_store.upsert_location_code(db, code, name)
    return {"ok": True, "location_code": code, "location_name": name}


@router.put("/mappings/location-codes/{code}")
def edit_location_code(code: str, body: LocationCodeBody, db: Session = Depends(get_db),
                        user: User = Depends(get_current_user)):
    new_code = body.location_code.strip()
    name = body.location_name.strip()

    if new_code != code:
        if not mapping_store.delete_location_code(db, code):
            raise HTTPException(status_code=404, detail="Location code not found")
    mapping_store.upsert_location_code(db, new_code, name)
    return {"ok": True, "location_code": new_code, "location_name": name}


@router.delete("/mappings/location-codes/{code}")
def delete_location_code(code: str, db: Session = Depends(get_db),
                          user: User = Depends(get_current_user)):
    if not mapping_store.delete_location_code(db, code):
        raise HTTPException(status_code=404, detail="Location code not found")
    return {"ok": True}


# ── 2. Location Region Map  (key = location_name) ───────────────────────────

@router.get("/mappings/location-region")
def list_location_region(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _, _, name_region_map, _ = mapping_store.load_all(db)
    return [
        {"location_name": name, "region": region}
        for name, region in sorted(name_region_map.items(), key=lambda kv: kv[0].lower())
    ]


@router.post("/mappings/location-region")
def add_location_region(body: LocationRegionBody, db: Session = Depends(get_db),
                         user: User = Depends(get_current_user)):
    name = body.location_name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="location_name is required")
    region = body.region.strip()
    mapping_store.upsert_location_region(db, name, region)
    return {"ok": True, "location_name": name, "region": region}


@router.put("/mappings/location-region/{location_name}")
def edit_location_region(location_name: str, body: LocationRegionBody, db: Session = Depends(get_db),
                          user: User = Depends(get_current_user)):
    new_name = body.location_name.strip()
    region = body.region.strip()

    if new_name != location_name:
        if not mapping_store.delete_location_region(db, location_name):
            raise HTTPException(status_code=404, detail="Location name not found")
    mapping_store.upsert_location_region(db, new_name, region)
    return {"ok": True, "location_name": new_name, "region": region}


@router.delete("/mappings/location-region/{location_name}")
def delete_location_region(location_name: str, db: Session = Depends(get_db),
                            user: User = Depends(get_current_user)):
    if not mapping_store.delete_location_region(db, location_name):
        raise HTTPException(status_code=404, detail="Location name not found")
    return {"ok": True}


# ── 3. Region Incharge Map  (key = region) ──────────────────────────────────

@router.get("/mappings/region-incharge")
def list_region_incharge(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _, region_incharge_map, _, _ = mapping_store.load_all(db)
    return [
        {"region": region, "accounts_incharge": incharge}
        for region, incharge in sorted(region_incharge_map.items(), key=lambda kv: kv[0].lower())
    ]


@router.post("/mappings/region-incharge")
def add_region_incharge(body: RegionInchargeBody, db: Session = Depends(get_db),
                         user: User = Depends(get_current_user)):
    region = body.region.strip()
    if not region:
        raise HTTPException(status_code=400, detail="region is required")
    incharge = body.accounts_incharge.strip()
    mapping_store.upsert_region_incharge(db, region, incharge)
    return {"ok": True, "region": region, "accounts_incharge": incharge}


@router.put("/mappings/region-incharge/{region}")
def edit_region_incharge(region: str, body: RegionInchargeBody, db: Session = Depends(get_db),
                          user: User = Depends(get_current_user)):
    new_region = body.region.strip()
    incharge = body.accounts_incharge.strip()

    if new_region != region:
        if not mapping_store.delete_region_incharge(db, region):
            raise HTTPException(status_code=404, detail="Region not found")
    mapping_store.upsert_region_incharge(db, new_region, incharge)
    return {"ok": True, "region": new_region, "accounts_incharge": incharge}


@router.delete("/mappings/region-incharge/{region}")
def delete_region_incharge(region: str, db: Session = Depends(get_db),
                            user: User = Depends(get_current_user)):
    if not mapping_store.delete_region_incharge(db, region):
        raise HTTPException(status_code=404, detail="Region not found")
    return {"ok": True}


# ── 4. Account HO Map  (key = account_code) ─────────────────────────────────

@router.get("/mappings/account-ho")
def list_account_ho(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _, _, _, account_ho_map = mapping_store.load_all(db)
    return [
        {"account_code": code, "ho_person": person}
        for code, person in sorted(account_ho_map.items(), key=lambda kv: (len(kv[0]), kv[0]))
    ]


@router.post("/mappings/account-ho")
def add_account_ho(body: AccountHoBody, db: Session = Depends(get_db),
                    user: User = Depends(get_current_user)):
    code = body.account_code.strip()
    if not code:
        raise HTTPException(status_code=400, detail="account_code is required")
    person = body.ho_person.strip()
    mapping_store.upsert_account_ho(db, code, person)
    return {"ok": True, "account_code": code, "ho_person": person}


@router.put("/mappings/account-ho/{account_code}")
def edit_account_ho(account_code: str, body: AccountHoBody, db: Session = Depends(get_db),
                     user: User = Depends(get_current_user)):
    new_code = body.account_code.strip()
    person = body.ho_person.strip()

    if new_code != account_code:
        if not mapping_store.delete_account_ho(db, account_code):
            raise HTTPException(status_code=404, detail="Account code not found")
    mapping_store.upsert_account_ho(db, new_code, person)
    return {"ok": True, "account_code": new_code, "ho_person": person}


@router.delete("/mappings/account-ho/{account_code}")
def delete_account_ho(account_code: str, db: Session = Depends(get_db),
                       user: User = Depends(get_current_user)):
    if not mapping_store.delete_account_ho(db, account_code):
        raise HTTPException(status_code=404, detail="Account code not found")
    return {"ok": True}
