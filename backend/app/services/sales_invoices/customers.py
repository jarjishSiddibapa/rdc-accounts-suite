"""The ERP customer list kept in the suite's own database, for name suggestions and name patterns.

* ``refresh`` copies the list from the ERP (account number + name). It runs once a day by itself (the scheduler asks
  ``refresh_if_due``), when an administrator or anyone with the app presses Refresh, and when the list is empty.
* ``suggest`` answers the page while someone types: customers whose name (or code) contains the typed words.
* ``match`` turns the names typed for a run into customer codes. A name with ``*`` or ``%`` (any text) or ``?`` (one
  letter) is a pattern the whole name must fit (``ABC*``, ``*cement*``); a name without them selects every customer
  whose name contains all of its words. The page shows who was matched before anything is made.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from sqlalchemy import func, or_, update
from sqlalchemy.orm import Session

from .models import SalesInvoiceCustomer, SalesInvoiceCustomerSync

logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(hours=24)
RUNNING_LOCK = timedelta(minutes=20)     # a refresh that has not ended after this is taken to have died
MAX_SUGGESTIONS = 12
MAX_MATCHES = 2000            # customers one typed name may select; more means the name is too wide


def _norm(text: str) -> str:
    return " ".join(str(text or "").split()).upper()


def _like(pattern: str) -> str:
    """Wildcards of the page -> SQL LIKE (literal % and _ of the text are escaped first)."""
    escaped = pattern.replace("\\", "\\\\").replace("%", "\u0000").replace("_", "\\_")
    return escaped.replace("*", "%").replace("\u0000", "%").replace("?", "_")


def _name_like(pattern: str):
    """party_name LIKE pattern, ignoring capitals even when the database was created with a case-sensitive collation."""
    return func.lower(SalesInvoiceCustomer.party_name).like(_like(pattern).lower(), escape="\\")


def has_wildcard(text: str) -> bool:
    return any(ch in text for ch in "*%?")


def sync_row(db: Session) -> SalesInvoiceCustomerSync:
    row = db.get(SalesInvoiceCustomerSync, 1)
    if row is None:
        row = SalesInvoiceCustomerSync(id=1, customer_count=0)
        db.add(row)
        db.flush()
    return row


def status(db: Session) -> dict:
    row = sync_row(db)
    db.commit()         # a first-ever row must not stay uncommitted: enqueue_due_refresh() inserts it from another session
    running = bool(row.running_since and datetime.utcnow() - row.running_since < RUNNING_LOCK)
    return {
        "count": db.query(SalesInvoiceCustomer).filter(SalesInvoiceCustomer.is_deleted.is_(False)).count(),
        "last_success_at": row.last_success_at.isoformat() + "Z" if row.last_success_at else None,
        "last_error": row.last_error,
        "running": running,
        "due": is_due(row),
    }


def is_due(row: SalesInvoiceCustomerSync) -> bool:
    return row.last_success_at is None or datetime.utcnow() - row.last_success_at > STALE_AFTER


def begin_refresh(db: Session) -> bool:
    """Take the 'refresh running' mark. False if another refresh holds it (so two never run together)."""
    row = sync_row(db)
    if row.running_since and datetime.utcnow() - row.running_since < RUNNING_LOCK:
        return False
    row.running_since, row.last_attempt_at = datetime.utcnow(), datetime.utcnow()
    db.commit()
    return True


def store(db: Session, customers: list[dict]) -> int:
    """Replace the list by the ERP's (rows that vanished are soft deleted). -> number of customers kept."""
    now = datetime.utcnow()
    existing = {c.account_number: c for c in db.query(SalesInvoiceCustomer).all()}
    seen: set[str] = set()
    for item in customers:
        code = str(item["ACCOUNT_NUMBER"]).strip()
        name = " ".join(str(item["PARTY_NAME"] or "").split())[:360]
        if not code or not name:
            continue
        seen.add(code)
        row = existing.get(code)
        if row is None:
            db.add(SalesInvoiceCustomer(account_number=code, party_name=name, status=item.get("STATUS"), synced_at=now,
                                        is_deleted=False))
        else:
            row.party_name, row.status, row.synced_at, row.is_deleted = name, item.get("STATUS"), now, False
    gone = [code for code in existing if code not in seen and not existing[code].is_deleted]
    for i in range(0, len(gone), 500):
        db.execute(update(SalesInvoiceCustomer).where(SalesInvoiceCustomer.account_number.in_(gone[i:i + 500]))
                   .values(is_deleted=True))
    row = sync_row(db)
    row.last_success_at, row.last_error, row.customer_count, row.running_since = now, None, len(seen), None
    db.commit()
    return len(seen)


def fail(db: Session, message: str) -> None:
    row = sync_row(db)
    row.last_error, row.running_since = message[:1000], None
    db.commit()


def refresh(db: Session, erp=None) -> dict:
    """Copy the customer list from the ERP now. -> the new status."""
    from .erp import Erp, ErpUnavailable

    if not begin_refresh(db):
        return status(db)
    try:
        customers = (erp or Erp()).customers()
        stored = store(db, customers)
        logger.info("Sales Invoices: %d customers copied from the ERP", stored)
    except ErpUnavailable as exc:
        db.rollback()
        fail(db, str(exc))
    except Exception:
        db.rollback()
        logger.exception("Sales Invoices: customer refresh failed")
        fail(db, "The customer list could not be refreshed. Try again later.")
    return status(db)


def refresh_if_due(db: Session) -> bool:
    row = sync_row(db)
    db.commit()
    if not is_due(row):
        return False
    refresh(db)
    return True


# ── searching the copy ───────────────────────────────────────────────────────────────────────────────────────────────

def suggest(db: Session, typed: str, limit: int = MAX_SUGGESTIONS) -> list[dict]:
    """Customers whose name contains every word typed (a typed ``*`` or ``%`` works as in a pattern), or whose code
    starts with the typed digits. Active customers first, then by name."""
    typed = " ".join((typed or "").split())
    if len(typed) < 2:
        return []
    query = db.query(SalesInvoiceCustomer).filter(SalesInvoiceCustomer.is_deleted.is_(False))
    if has_wildcard(typed):
        query = query.filter(_name_like(typed))
    else:
        for word in typed.split(" "):
            query = query.filter(or_(_name_like(f"*{word}*"),
                                     SalesInvoiceCustomer.account_number.like(f"{_like(word)}%", escape="\\")))
    rows = query.order_by((SalesInvoiceCustomer.status == "A").desc(), SalesInvoiceCustomer.party_name).limit(limit).all()
    return [{"code": r.account_number, "name": r.party_name, "active": r.status == "A"} for r in rows]


def match(db: Session, names: list[str]) -> tuple[dict[str, list[dict]], list[str]]:
    """{typed name: [{code, name}]} and the typed names that match no customer."""
    found: dict[str, list[dict]] = {}
    nothing: list[str] = []
    for typed in names:
        text = " ".join(typed.split())
        query = db.query(SalesInvoiceCustomer).filter(SalesInvoiceCustomer.is_deleted.is_(False))
        if has_wildcard(text):      # a pattern: the whole name must fit it
            query = query.filter(_name_like(text))
        else:                       # plain words: every word must be somewhere in the name
            for word in text.split(" "):
                query = query.filter(_name_like(f"*{word}*"))
        rows = query.order_by(SalesInvoiceCustomer.party_name).limit(MAX_MATCHES + 1).all() if text else []
        if rows:
            found[typed] = [{"code": r.account_number, "name": r.party_name} for r in rows]
        else:
            nothing.append(typed)
    return found, nothing


def by_codes(db: Session, codes: list[str]) -> dict[str, str]:
    """{code: name} for the codes the copy knows."""
    out: dict[str, str] = {}
    for i in range(0, len(codes), 500):
        for r in db.query(SalesInvoiceCustomer).filter(SalesInvoiceCustomer.account_number.in_(codes[i:i + 500])).all():
            out[r.account_number] = r.party_name
    return out


# ── background work (the job queue and the scheduler call these) ─────────────────────────────────────────────────────

def refresh_job() -> dict:
    """Job body: copy the customer list from the ERP. Run by the queue (manual Refresh) and by the scheduler (daily)."""
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        return refresh(db)
    finally:
        db.close()


def enqueue_due_refresh(owner_id: int = 0) -> str | None:
    """Called by the scheduler every few seconds: queue a refresh when the list is older than a day. A failed
    attempt is retried after half an hour, not at once."""
    from app import app_switch
    from app.database import SessionLocal
    from app.jobs import submit_job

    db = SessionLocal()
    try:
        if not app_switch.is_active(db, "sales-invoices"):
            return None
        row = sync_row(db)
        now = datetime.utcnow()
        running = bool(row.running_since and now - row.running_since < RUNNING_LOCK)
        if running or not is_due(row) or (row.last_attempt_at and now - row.last_attempt_at < timedelta(minutes=30)):
            db.commit()
            return None
        row.last_attempt_at = now
        db.commit()
    finally:
        db.close()
    return submit_job(refresh_job, owner_id=owner_id, cancel_on_disconnect=False)
