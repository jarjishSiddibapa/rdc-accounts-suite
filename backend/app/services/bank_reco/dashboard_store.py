"""The last Dashboard that was generated, kept in the database: shown on the page and downloadable as Excel."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from sqlalchemy.orm import Session

from app.services.bank_reco import dashboard as dashboard_mod
from app.services.bank_reco.models import BankRecoDashboard, BankRecoDashboardDetail
from app.services.bank_reco.statement_store import user_names

KEEP = 10  # the newest dashboards kept


def save(db: Session, cutoff: dt.date, from_date: dt.date | None, banks: list[dict], user_id: int | None,
         details: dict | None = None) -> int:
    """Keep the Dashboard rows of a run (JSON-safe bank rows as runner.run_banks returns them) and the open items behind
    them (for the company-wide workbook); older ones are pruned."""
    rec = BankRecoDashboard(cutoff=cutoff, from_date=from_date, rows_json=json.dumps(banks), created_by=user_id,
                            created_at=dt.datetime.utcnow())
    db.add(rec)
    db.flush()
    if details is not None:
        db.add(BankRecoDashboardDetail(dashboard_id=rec.id, details_json=json.dumps(details)))
    old = (db.query(BankRecoDashboard.id).order_by(BankRecoDashboard.created_at.desc(), BankRecoDashboard.id.desc())
           .offset(KEEP).all())
    if old:
        ids = [r[0] for r in old]
        db.query(BankRecoDashboardDetail).filter(BankRecoDashboardDetail.dashboard_id.in_(ids)).delete(
            synchronize_session=False)
        db.query(BankRecoDashboard).filter(BankRecoDashboard.id.in_(ids)).delete(synchronize_session=False)
    db.commit()
    return rec.id


def last(db: Session) -> dict | None:
    """The newest Dashboard: {id, cutoff, from_date, created_at, created_by_name, banks} or None."""
    rec = db.query(BankRecoDashboard).order_by(BankRecoDashboard.created_at.desc(), BankRecoDashboard.id.desc()).first()
    if rec is None:
        return None
    return {"id": rec.id, "cutoff": rec.cutoff.isoformat(),
            "from_date": rec.from_date.isoformat() if rec.from_date else None,
            "created_at": rec.created_at.isoformat(timespec="seconds"),
            "created_by_name": user_names(db, [rec.created_by]).get(rec.created_by, "") if rec.created_by else "",
            "has_company": db.query(BankRecoDashboardDetail.dashboard_id).filter(
                BankRecoDashboardDetail.dashboard_id == rec.id).first() is not None,
            "banks": json.loads(rec.rows_json)}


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
