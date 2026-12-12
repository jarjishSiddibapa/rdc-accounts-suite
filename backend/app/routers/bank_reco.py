"""RDC Bank Reco Application routes (stable app key: bank-reco).

A reconciliation of the bank GL accounts against the ERP (port of manish-sir-reco's reco.py) and, with each bank's own
statement, against the bank: the Dashboard, a bank-wise summary and every statement line tagged.

  GET  /banks                 the banks (active ones; ?all=1 for admins: every bank, inactive too) + statement layouts
  POST /banks                 (admin) add a bank
  PUT  /banks/{id}            (admin) edit a bank / activate / deactivate
  GET  /erp-banks             (admin) ERP bank accounts that are not on the list yet
  POST /banks/add-erp         (admin) add ERP bank accounts to the list, inactive
  GET  /accounts              bank account suggestions (number, name, bank) from the ERP; kept for 10 minutes
  POST /banks/{id}/statements upload a bank statement (multipart: file) whenever you have it: its lines are stored
                              for good and used by every report of their period
  GET  /banks/{id}/statements the uploads of a bank (with who uploaded each)
  GET  /banks/{id}/statement-lines  the stored lines, one page (?upload_id=&from_date=&to_date=&q=&offset=&limit=)
  GET  /statements/coverage   what is stored per bank (?cutoff=&from_date= for the period of a report) and where lines
                              seem to be missing
  DELETE /statements/{id}     (admin) forget an upload and the lines it still holds
  POST /run                   multipart: cutoff, from_date (optional) and, optionally, a statement_<bank id> file per
                              bank (stored like an upload) and a closing_<bank id> (the bank's closing balance typed in;
                              used only for a bank with no statement in the period) -> {job_id}. Every run takes every
                              active bank, and every run is kept: a later run never replaces an earlier one.
  GET  /dashboards            every kept run, newest first (period, who, when, its workbooks)
  GET  /dashboards/{id}       one kept run with its Dashboard rows
  GET  /dashboards/{id}/download?file=company | dashboard | zip | bank-<bank id>   one of its workbooks
  GET  /dashboard/last        the newest kept run (as /dashboards/{id})
  GET  /dashboard/last/download, /dashboard/last/company   its Dashboard / company-wide workbook
  GET  /jobs/{job_id}         progress; when done, the result holds each bank's Dashboard row, control totals, files
  POST /jobs/{job_id}/cancel
  GET  /download/{job_id}     the report: the bank's workbook, or the zip of all; ?file=dashboard the Dashboard
                              workbook; ?file=<n> the n-th file of the run

The work is in app.services.bank_reco (runner.py: the run; engine.py: the ERP side; matcher.py: the statement matching;
statements.py: the bank statement readers; dashboard.py: the Dashboard sheets).
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
import uuid
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin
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
from app.database import SessionLocal, get_db
from app.jobs import JobUserError, cancel_job, get_job, submit_job
from app.models import User
from app.permissions import require_app_access
from app.services import tabular_input
from app.services.bank_reco import banks as banks_mod, dashboard_store, engine, runner, statement_store, statements as stm
from app.services.bank_reco.models import BankRecoBank, BankRecoStatement
from app.services.unapplied_receipts import processor
from app.uploads import save_upload

router = APIRouter(
    prefix="/api/tools/bank-reco", tags=["bank-reco"],
    dependencies=[Depends(require_app_access("bank-reco"))],
)

_ORACLE_CFG = processor.OracleConfig(
    host=ORACLE_HOST, port=ORACLE_PORT, service_name=ORACLE_SERVICE_NAME,
    user=ORACLE_USER, password=ORACLE_PASSWORD, instant_client_dir=ORACLE_INSTANT_CLIENT_DIR,
)
_OUT_DIR = SCRATCH_DIR / "bank-reco"
_IN_DIR = SCRATCH_DIR / "bank-reco-in"
_TIMINGS = DATA_DIR / "bank_reco_timings.json"
_KEEP_HOURS = 24
_MEDIA = {".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".zip": "application/zip"}
_STATEMENT_EXTENSIONS = tuple(sorted(set(tabular_input.SUPPORTED_EXTENSIONS) | {".csv", ".txt"}))

_ACCOUNTS_TTL = 600
_accounts_lock = threading.Lock()
_accounts_cache: dict = {"at": 0.0, "rows": None}


def _clean_old(folder: Path) -> None:
    cutoff = time.time() - _KEEP_HOURS * 3600
    try:
        for item in folder.iterdir():
            if item.stat().st_mtime < cutoff:
                shutil.rmtree(item, ignore_errors=True) if item.is_dir() else item.unlink(missing_ok=True)
    except OSError:
        pass


def _erp_accounts() -> list[dict]:
    """The ERP's bank accounts (number, name, bank, GL code), read from the ERP at most every 10 minutes."""
    with _accounts_lock:
        if _accounts_cache["rows"] is not None and time.monotonic() - _accounts_cache["at"] < _ACCOUNTS_TTL:
            return _accounts_cache["rows"]
        try:
            rows = engine.list_accounts(_ORACLE_CFG)
        except JobUserError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        _accounts_cache.update(at=time.monotonic(), rows=rows)
        return rows


@router.get("/accounts")
def accounts(user: User = Depends(get_current_user)):
    return {"accounts": _erp_accounts()}


# ---- the banks -------------------------------------------------------------------------------------------------
def _layouts() -> list[dict]:
    return [{"key": k, "name": v} for k, v in stm.LAYOUTS.items()]


@router.get("/banks")
def list_banks(all_banks: bool = Query(False, alias="all"), user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    banks_mod.seed_missing(db)
    q = db.query(BankRecoBank).filter(BankRecoBank.is_deleted.is_(False))
    if not (all_banks and (user.role == "admin")):
        q = q.filter(BankRecoBank.is_active.is_(True))
    rows = q.order_by(BankRecoBank.sort_order, BankRecoBank.id).all()
    return {"banks": [banks_mod.serialise(b) for b in rows], "layouts": _layouts(),
            "can_manage": bool((user.role == "admin"))}


class BankBody(BaseModel):
    name: str
    gl_code: str | None = None
    erp_account: str | None = None
    layout: str = "generic"
    is_active: bool = True
    notes: str | None = None


def _apply(bank: BankRecoBank, body: BankBody, db: Session) -> None:
    try:
        name, gl, layout = banks_mod.validate(body.name, body.gl_code, body.layout)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    clash = db.query(BankRecoBank).filter(BankRecoBank.name == name, BankRecoBank.id != (bank.id or 0)).first()
    if clash is not None:
        raise HTTPException(status_code=409, detail=f"There is already a bank called '{name}'.")
    bank.name, bank.gl_code, bank.layout = name, gl, layout
    bank.erp_account = (body.erp_account or "").strip()[:80] or None
    bank.is_active = bool(body.is_active)
    bank.notes = (body.notes or "").strip()[:2000] or None


@router.post("/banks")
def add_bank(body: BankBody, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    banks_mod.seed_missing(db)
    last = db.query(BankRecoBank).order_by(BankRecoBank.sort_order.desc()).first()
    bank = BankRecoBank(sort_order=(last.sort_order + 1) if last else 0)
    _apply(bank, body, db)
    db.add(bank)
    db.commit()
    return banks_mod.serialise(bank)


@router.put("/banks/{bank_id}")
def edit_bank(bank_id: int, body: BankBody, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    bank = db.query(BankRecoBank).filter(BankRecoBank.id == bank_id, BankRecoBank.is_deleted.is_(False)).first()
    if bank is None:
        raise HTTPException(status_code=404, detail="Bank not found.")
    _apply(bank, body, db)
    db.commit()
    return banks_mod.serialise(bank)


@router.get("/erp-banks")
def erp_banks(user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """ERP bank accounts that are not on the list yet (for 'Add other ERP bank accounts')."""
    existing = db.query(BankRecoBank).filter(BankRecoBank.is_deleted.is_(False)).all()
    erp = engine.Erp(_ORACLE_CFG, threading.Event())
    try:
        conn = erp.connect()
        rows = erp.fetch(conn, banks_mod.ERP_BANKS_SQL, {}, "the bank accounts")
    except JobUserError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    finally:
        erp.close()
    return {"accounts": banks_mod.addable_erp_banks(banks_mod.erp_bank_rows(rows), existing)}


class AddErpBody(BaseModel):
    gl_codes: list[str]
    activate: bool = False  # True: the banks join the reports at once; False: as inactive banks to set up first


@router.post("/banks/add-erp")
def add_erp_banks(body: AddErpBody, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    """The chosen ERP bank accounts join the list (layout: generic): active at once when asked, else inactive."""
    existing = db.query(BankRecoBank).filter(BankRecoBank.is_deleted.is_(False)).all()
    erp = engine.Erp(_ORACLE_CFG, threading.Event())
    try:
        conn = erp.connect()
        rows = banks_mod.erp_bank_rows(erp.fetch(conn, banks_mod.ERP_BANKS_SQL, {}, "the bank accounts"))
    except JobUserError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    finally:
        erp.close()
    want = {banks_mod.clean_gl(g) for g in body.gl_codes}
    added = []
    last = max([b.sort_order for b in existing] + [0])
    taken = {b.name for b in existing}
    for r in banks_mod.addable_erp_banks(rows, existing):
        if r["gl_code"] not in want:
            continue
        name = (r["bank"] or r["name"] or r["num"]).strip()[:100] or r["num"]
        if name in taken:
            name = f"{name} {r['gl_code']}"
        taken.add(name)
        last += 1
        db.add(BankRecoBank(name=name, gl_code=r["gl_code"], erp_account=r["num"], layout=stm.GENERIC, is_active=body.activate,
                            sort_order=last))
        added.append(name)
    db.commit()
    return {"added": added}


# ---- statements ------------------------------------------------------------------------------------------------
def _statement_name(upload: UploadFile) -> str:
    name = Path(upload.filename or "").name
    if not name.lower().endswith(_STATEMENT_EXTENSIONS):
        raise HTTPException(status_code=400, detail=f"'{name or 'The file'}' is not a supported bank statement file. "
                                                    f"Upload {tabular_input.SUPPORTED_TEXT}.")
    return name


def _json_safe(value):
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, date):
        return value.isoformat()
    return value


def _bank_or_404(db: Session, bank_id: int) -> BankRecoBank:
    bank = db.query(BankRecoBank).filter(BankRecoBank.id == bank_id, BankRecoBank.is_deleted.is_(False)).first()
    if bank is None:
        raise HTTPException(status_code=404, detail="Bank not found.")
    return bank


def _ingest(db: Session, bank: BankRecoBank, saved: Path, name: str, user_id: int) -> dict:
    """Read an uploaded statement and keep its lines. -> what was kept."""
    try:
        st = stm.read_statement(saved, bank.layout)
    except JobUserError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=f"'{name}' could not be read as a bank statement: {exc}") from exc
    if not st.lines:
        raise HTTPException(status_code=400, detail=f"'{name}' has no statement lines.")
    earlier = db.query(BankRecoStatement.account_number).filter(BankRecoStatement.bank_id == bank.id).order_by(
        BankRecoStatement.id.desc()).first()
    old = "".join(c for c in str(earlier[0] if earlier else "") if c.isdigit())
    new = "".join(c for c in (st.account_number or "") if c.isdigit())
    if old and new and old[-6:] != new[-6:]:
        st.warnings.append(f"This statement is of account {st.account_number}; the earlier uploads of {bank.name} "
                           "were of a different account: check that it is the right bank.")
    try:
        return statement_store.store(db, bank.id, st, name, user_id)
    except JobUserError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/banks/{bank_id}/statements")
async def upload_statement(bank_id: int, file: UploadFile = File(...), user: User = Depends(get_current_user),
                           db: Session = Depends(get_db)):
    """Keeps a bank statement: its lines are stored whether or not a report is run, and used by the reports of their
    period."""
    bank = _bank_or_404(db, bank_id)
    name = _statement_name(file)
    _IN_DIR.mkdir(parents=True, exist_ok=True)
    _clean_old(_IN_DIR)
    folder = _IN_DIR / f"up_{uuid.uuid4().hex}"
    folder.mkdir()
    try:
        saved = await save_upload(file, folder)
        kept = await run_in_threadpool(_ingest, db, bank, saved, name, user.id)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return _json_safe({"upload": kept, "coverage": statement_store.coverage(db, [bank.id]).get(bank.id)})


@router.get("/banks/{bank_id}/statements")
def bank_statements(bank_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _bank_or_404(db, bank_id)
    return _json_safe({"uploads": statement_store.uploads(db, bank_id),
                       "coverage": statement_store.coverage(db, [bank_id]).get(bank_id)})


@router.get("/banks/{bank_id}/statement-lines")
def bank_statement_lines(bank_id: int, upload_id: int | None = Query(None), from_date: str | None = Query(None),
                         to_date: str | None = Query(None), q: str | None = Query(None),
                         offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=500),
                         user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The stored lines of a bank, one page: all of them, those of one upload, a date range, or those whose narration /
    reference holds the text asked for. ``total`` / ``credits`` / ``debits`` are of everything found, not of the page."""
    bank = _bank_or_404(db, bank_id)
    if upload_id is not None:
        up = db.query(BankRecoStatement).filter(BankRecoStatement.id == upload_id,
                                                BankRecoStatement.bank_id == bank.id).first()
        if up is None:
            raise HTTPException(status_code=404, detail="That upload no longer exists.")
    out = statement_store.lines(db, bank.id, upload_id, _opt_date(from_date, "from date"), _opt_date(to_date, "to date"),
                                q, offset, limit)
    return _json_safe({"bank": bank.name, **out})


def _opt_date(text: str | None, what: str) -> date | None:
    if not (text or "").strip():
        return None
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Choose the {what} again.")


@router.get("/statements/coverage")
def statement_coverage(cutoff: str | None = Query(None), from_date: str | None = Query(None),
                       user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """What is stored per bank: in all, and in the period of a report (from_date .. cutoff)."""
    cut, frm = _opt_date(cutoff, "cut-off date"), _opt_date(from_date, "from date")
    total = statement_store.coverage(db)
    period = statement_store.coverage(db, None, cut, frm) if (cut or frm) else total
    return _json_safe({"total": {str(k): v for k, v in total.items()}, "period": {str(k): v for k, v in period.items()}})


@router.delete("/statements/{upload_id}")
def delete_statement(upload_id: int, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    bank_id = statement_store.delete_upload(db, upload_id)
    if bank_id is None:
        raise HTTPException(status_code=404, detail="That upload no longer exists.")
    return {"ok": True, "bank_id": bank_id}


# ---- the run ---------------------------------------------------------------------------------------------------
def _run_job(cutoff: str, from_date: str | None, banks: list, user_id: int | None = None, progress_cb=None,
             cancel_event=None) -> dict:
    """The background job: each bank's stored statement lines of the period are read from the database."""
    cut, frm = date.fromisoformat(cutoff), date.fromisoformat(from_date) if from_date else None
    db = SessionLocal()
    try:
        statements = {}
        for b in banks:
            st = statement_store.load(db, b["id"], b.get("layout"), cut, frm)
            if st is not None:
                statements[b["id"]] = {"statement": st, "name": "Stored statement lines"}
    finally:
        db.close()
    _OUT_DIR.mkdir(parents=True, exist_ok=True)
    _clean_old(_OUT_DIR)
    result = runner.run_banks(_ORACLE_CFG, banks, statements, cut, _OUT_DIR, from_date=frm, progress_cb=progress_cb,
                              cancel_event=cancel_event, timings_path=_TIMINGS)
    items = result.pop("details", None)  # large: stored with the Dashboard, not in the job's result
    db = SessionLocal()
    try:  # keep this run alongside every earlier one: the run itself is fine even if keeping it fails
        result["dashboard_id"] = dashboard_store.save(db, cut, frm, result["banks"], user_id, items, result["files"])
    except Exception:  # noqa: BLE001
        db.rollback()
        logging.getLogger(__name__).exception("The Bank Reco dashboard could not be stored")
    finally:
        db.close()
    return result


def _saved_or_404(db: Session, dashboard_id: int | None) -> dict:
    saved = dashboard_store.last(db) if dashboard_id is None else dashboard_store.get(db, dashboard_id)
    if saved is None:
        raise HTTPException(status_code=404, detail="No reconciliation has been run yet." if dashboard_id is None
                            else "This reconciliation is not kept any more.")
    return saved


def _dashboard_file(saved: dict) -> FileResponse:
    _OUT_DIR.mkdir(parents=True, exist_ok=True)
    _clean_old(_OUT_DIR)
    path = _OUT_DIR / f"{uuid.uuid4().hex[:10]}_saved_dashboard.xlsx"
    dashboard_store.write_excel(path, saved)
    name = dashboard_store.filename(date.fromisoformat(saved["cutoff"]))
    return FileResponse(str(path), filename=name, media_type=_MEDIA[".xlsx"])


def _company_file(db: Session, saved: dict) -> FileResponse:
    items = dashboard_store.details(db, saved["id"])
    if items is None:
        raise HTTPException(status_code=404, detail="This Dashboard was made before the company-wide workbook existed. "
                                                    "Run the reconciliation again to get it.")
    _OUT_DIR.mkdir(parents=True, exist_ok=True)
    _clean_old(_OUT_DIR)
    path = _OUT_DIR / f"{uuid.uuid4().hex[:10]}_saved_company.xlsx"
    dashboard_store.write_company_excel(path, saved, items)
    name = runner.company_filename(date.fromisoformat(saved["cutoff"]), len(saved["banks"]))
    return FileResponse(str(path), filename=name, media_type=_MEDIA[".xlsx"])


@router.get("/dashboards")
def list_dashboards(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Every kept reconciliation, newest first: {dashboards: [...]}."""
    return {"dashboards": _json_safe(dashboard_store.list_all(db))}


@router.get("/dashboards/{dashboard_id}")
def one_dashboard(dashboard_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"dashboard": _json_safe(_saved_or_404(db, dashboard_id))}


@router.get("/dashboards/{dashboard_id}/download")
def dashboard_download(dashboard_id: int, file: str = Query("company"), user: User = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    """One workbook of a kept run: company (the company-wide reco), dashboard, zip (every workbook of the run) or
    bank-<bank id> (that bank's own workbook)."""
    saved = _saved_or_404(db, dashboard_id)
    hit = dashboard_store.kept_file(dashboard_id, file)
    if hit is not None:
        path, name = hit
        return FileResponse(str(path), filename=name, media_type=_MEDIA.get(path.suffix.lower(), "application/octet-stream"))
    if file == "company":  # a run kept before its workbooks were: written again from its stored rows and items
        return _company_file(db, saved)
    if file == "dashboard":
        return _dashboard_file(saved)
    raise HTTPException(status_code=404, detail="This workbook was not kept with this reconciliation (runs made "
                                                "before 11-Dec-2026 kept only the Dashboard and the company-wide reco).")


@router.get("/dashboard/last")
def last_dashboard(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The newest kept run, whoever ran it: {dashboard: {...} | null}."""
    return {"dashboard": _json_safe(dashboard_store.last(db))}


@router.get("/dashboard/last/download")
def last_dashboard_download(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _dashboard_file(_saved_or_404(db, None))


@router.get("/dashboard/last/company")
def last_company_download(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The company-wide reconciliation workbook of the newest run: every bank's open items behind its figures."""
    return _company_file(db, _saved_or_404(db, None))


@router.post("/run")
async def run(request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    form = await request.form()
    try:
        cutoff = date.fromisoformat(str(form.get("cutoff") or "").strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="Choose the cut-off date.")
    if cutoff > date.today():
        raise HTTPException(status_code=400, detail="The cut-off date cannot be after today.")
    from_date = None
    if str(form.get("from_date") or "").strip():
        try:
            from_date = date.fromisoformat(str(form.get("from_date")).strip())
        except ValueError:
            raise HTTPException(status_code=400, detail="Choose the from date again, or clear it.")
        if from_date > cutoff:
            raise HTTPException(status_code=400, detail="The from date cannot be after the cut-off date.")

    banks_mod.seed_missing(db)
    # the period is reconciled for every active bank, so each run is the whole company's reco for that period
    chosen = (db.query(BankRecoBank).filter(BankRecoBank.is_deleted.is_(False), BankRecoBank.is_active.is_(True))
              .order_by(BankRecoBank.sort_order, BankRecoBank.id).all())
    if not chosen:
        raise HTTPException(status_code=400, detail="There is no active bank to reconcile. An admin can activate banks "
                                                    "under Manage banks.")

    typed: dict[int, float] = {}
    for b in chosen:  # the optional closing balance typed in for a bank
        raw = str(form.get(f"closing_{b.id}") or "").strip().replace(",", "").replace("₹", "").replace(" ", "")
        if not raw:
            continue
        try:
            value = float(raw)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"The closing balance of {b.name} is not a number.")
        if value != value or abs(value) >= 1e13:
            raise HTTPException(status_code=400, detail=f"The closing balance of {b.name} is not a usable number.")
        typed[b.id] = round(value, 2)

    attached = [(b, form.get(f"statement_{b.id}")) for b in chosen]
    attached = [(b, u) for b, u in attached if u is not None and not isinstance(u, str) and getattr(u, "filename", "")]
    if attached:  # a statement sent with the run is stored like any upload
        _IN_DIR.mkdir(parents=True, exist_ok=True)
        _clean_old(_IN_DIR)
        folder = _IN_DIR / f"run_{uuid.uuid4().hex}"
        folder.mkdir()
        try:
            for b, upload in attached:
                name = _statement_name(upload)
                saved = await save_upload(upload, folder)
                await run_in_threadpool(_ingest, db, b, saved, name, user.id)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    banks = [{"id": b.id, "name": b.name, "gl_code": b.gl_code or "", "erp_account": b.erp_account or "",
              "layout": b.layout, "manual_closing": typed.get(b.id)} for b in chosen]
    job_id = submit_job(_run_job, cutoff.isoformat(), from_date.isoformat() if from_date else None, banks, user.id,
                        owner_id=user.id)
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
def download(job_id: str, file: str | None = Query(None), user: User = Depends(get_current_user)):
    job = get_job(job_id, owner_id=user.id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job["status"] != "done":
        raise HTTPException(status_code=409, detail="The report is not ready yet.")
    result = job.get("result") or {}
    files = result.get("files") or []
    if file in (None, ""):
        path, name = Path(result.get("output_path", "")), result.get("download_filename") or "RDC Bank Reco.xlsx"
    elif file == "dashboard":
        hit = next((f for f in files if f.get("kind") == "dashboard"), None)
        if hit is None:
            raise HTTPException(status_code=404, detail="This run has no Dashboard file.")
        path, name = Path(hit["path"]), hit["name"]
    else:
        try:
            hit = files[int(file)]
        except (ValueError, IndexError):
            raise HTTPException(status_code=404, detail="File not found.")
        path, name = Path(hit["path"]), hit["name"]
    if not path.is_file() or path.parent.resolve() != _OUT_DIR.resolve():
        raise HTTPException(status_code=404, detail="This report is no longer available. Run the reconciliation again.")
    return FileResponse(str(path), filename=name, media_type=_MEDIA.get(path.suffix.lower(), "application/octet-stream"))
