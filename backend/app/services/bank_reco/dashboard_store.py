"""Every reconciliation that was run, kept: its Dashboard rows and open items in the database, its workbooks (each
bank's, the Dashboard, the company-wide one, the zip of all) in a folder of its own. Nothing is replaced or pruned by
a later run: the page lists them all by period, newest first."""

from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.services.bank_reco import dashboard as dashboard_mod
from app.services.bank_reco.models import BankRecoDashboard, BankRecoDashboardDetail
from app.services.bank_reco.statement_store import user_names

RUNS_DIR = DATA_DIR / "bank_reco_runs"  # one folder per kept run: <dashboard id>/ with its workbooks + manifest.json
MANIFEST = "manifest.json"


def run_dir(dashboard_id: int) -> Path:
    return RUNS_DIR / str(int(dashboard_id))


def save(db: Session, cutoff: dt.date, from_date: dt.date | None, banks: list[dict], user_id: int | None,
         details: dict | None = None, files: list[dict] | None = None) -> int:
    """Keep a run: its Dashboard rows (JSON-safe bank rows as runner.run_banks returns them), the open items behind
    them (for the company-wide workbook) and copies of its workbooks. -> the id it is kept under."""
    rec = BankRecoDashboard(cutoff=cutoff, from_date=from_date, rows_json=json.dumps(banks), created_by=user_id,
                            created_at=dt.datetime.utcnow())
    db.add(rec)
    db.flush()
    if details is not None:
        db.add(BankRecoDashboardDetail(dashboard_id=rec.id, details_json=json.dumps(details)))
    db.commit()
    if files:
        keep_files(rec.id, files)
    return rec.id


def keep_files(dashboard_id: int, files: list[dict]) -> list[dict]:
    """Copy a run's workbooks into its own folder (they would otherwise be cleared from scratch after a day)."""
    folder = run_dir(dashboard_id)
    folder.mkdir(parents=True, exist_ok=True)
    kept = []
    for f in files:
        src = Path(f["path"])
        if not src.is_file():
            continue
        stored = f"{len(kept) + 1:02d}{src.suffix.lower()}"
        shutil.copy2(src, folder / stored)
        kept.append({"name": f["name"], "kind": f["kind"], "bank": f.get("bank") or "",
                     "bank_id": f.get("bank_id"), "file": stored})
    (folder / MANIFEST).write_text(json.dumps(kept, indent=1), encoding="utf-8")
    return kept


def kept_files(dashboard_id: int) -> list[dict]:
    """The workbooks kept with a run ([] for runs made before they were kept)."""
    path = run_dir(dashboard_id) / MANIFEST
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in rows if (run_dir(dashboard_id) / r["file"]).is_file()]


def kept_file(dashboard_id: int, which: str) -> tuple[Path, str] | None:
    """One kept workbook: which = dashboard | company | zip | bank-<bank id>. -> (path, download name) or None."""
    for r in kept_files(dashboard_id):
        if (r["kind"] == which) or (which.startswith("bank-") and r["kind"] == "bank"
                                    and str(r.get("bank_id")) == which[5:]):
            return run_dir(dashboard_id) / r["file"], r["name"]
    return None


def _summary(db: Session, rec: BankRecoDashboard, names: dict[int, str], with_rows: bool) -> dict:
    banks = json.loads(rec.rows_json)
    files = kept_files(rec.id)
    out = {"id": rec.id, "cutoff": rec.cutoff.isoformat(),
           "from_date": rec.from_date.isoformat() if rec.from_date else None,
           "created_at": rec.created_at.isoformat(timespec="seconds"),
           "created_by_name": names.get(rec.created_by, "") if rec.created_by else "",
           "bank_count": len(banks),
           "control_total": round(sum((b.get("figures") or {}).get("control") or 0.0 for b in banks), 2),
           "has_company": db.query(BankRecoDashboardDetail.dashboard_id).filter(
               BankRecoDashboardDetail.dashboard_id == rec.id).first() is not None,
           "files": [{"kind": f["kind"], "bank": f["bank"], "bank_id": f.get("bank_id"), "name": f["name"]}
                     for f in files]}
    if with_rows:
        out["banks"] = banks
    return out


def list_all(db: Session) -> list[dict]:
    """Every kept run, newest first, without its bank rows."""
    recs = db.query(BankRecoDashboard).order_by(BankRecoDashboard.created_at.desc(), BankRecoDashboard.id.desc()).all()
    names = user_names(db, {r.created_by for r in recs if r.created_by})
    return [_summary(db, r, names, False) for r in recs]


def get(db: Session, dashboard_id: int) -> dict | None:
    """One kept run with its bank rows: {id, cutoff, from_date, created_at, created_by_name, banks, files, ...}."""
    rec = db.query(BankRecoDashboard).filter(BankRecoDashboard.id == dashboard_id).first()
    return None if rec is None else _summary(db, rec, user_names(db, [rec.created_by]), True)


def last(db: Session) -> dict | None:
    """The newest kept run, or None."""
    rec = db.query(BankRecoDashboard.id).order_by(BankRecoDashboard.created_at.desc(), BankRecoDashboard.id.desc()).first()
    return None if rec is None else get(db, rec[0])


def details(db: Session, dashboard_id: int) -> dict | None:
    """The open items stored with a Dashboard (bank id -> bank_details), or None for one saved without them."""
    rec = db.query(BankRecoDashboardDetail).filter(BankRecoDashboardDetail.dashboard_id == dashboard_id).first()
    return None if rec is None else json.loads(rec.details_json)


def filename(cutoff: dt.date) -> str:
    return f"RDC Bank Reco Dashboard - cut-off {cutoff:%d-%b-%Y}.xlsx"


def _rows(saved: dict) -> list[dict]:
    cutoff = dt.date.fromisoformat(saved["cutoff"])
    rows = []
    for b in saved["banks"]:
        st = b.get("statement")
        if st:  # the stored rows hold dates as text; the workbook needs real dates
            st = {**st, **{k: dt.date.fromisoformat(st[k][:10]) if st.get(k) else None for k in ("first", "last")}}
        rows.append({**b, "as_of": cutoff, "statement": st})
    return rows


def write_excel(path: Path, saved: dict) -> None:
    """The Dashboard workbook of a stored dashboard (the same sheet a run writes)."""
    dashboard_mod.write_dashboard_file(path, _rows(saved), dt.date.fromisoformat(saved["cutoff"]))


def write_company_excel(path: Path, saved: dict, items: dict) -> None:
    """The company-wide reconciliation workbook of a stored dashboard."""
    dashboard_mod.write_company_file(path, _rows(saved), dt.date.fromisoformat(saved["cutoff"]), items)
