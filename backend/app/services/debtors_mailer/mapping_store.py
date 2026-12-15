"""The AR applications' one set of mappings (the debtors_mailer_* tables).

The Debtors Reports Auto Mailer, the Untagged Invoices report and the Unapplied Receipts report all read and save
here, so a mapping entered in any of them counts in all three (see app.services.shared_mappings).

Internal in-memory formats
────────────────────────────────────────────────────────────────────────────
location_map  : { raw_location_name_upper: location }
incharge_map  : { location: accounts_incharge }
"""

from sqlalchemy.orm import Session

from app.services import shared_mappings
from app.soft_delete import delete_keyed_row, upsert_keyed_row

from .models import AccountsInchargeMap, LocationMap


def _maybe_seed(db: Session) -> None:
    if db.query(LocationMap.id).first() is None:
        shared_mappings.join_old_copies(db)


def load_all(db: Session) -> tuple[dict[str, str], dict[str, str]]:
    """(location_map, incharge_map) from the shared MySQL tables."""
    _maybe_seed(db)

    location_map = {
        row.location_name: row.location or ""
        for row in db.query(LocationMap).filter(LocationMap.is_deleted == False).all()  # noqa: E712
    }
    incharge_map = {
        row.location: row.accounts_incharge or ""
        for row in db.query(AccountsInchargeMap).filter(AccountsInchargeMap.is_deleted == False).all()  # noqa: E712
    }
    return location_map, incharge_map


# ── Single-row CRUD (safe under concurrent edits — see app/soft_delete.py) ──

def upsert_location(db: Session, location_name: str, location: str) -> None:
    upsert_keyed_row(db, LocationMap, ("location_name",), location_name.strip().upper(), {
        "location": location.strip(),
    })
    db.commit()


def delete_location(db: Session, location_name: str) -> bool:
    result = delete_keyed_row(db, LocationMap, ("location_name",), location_name.strip().upper())
    db.commit()
    return result


def upsert_accounts_incharge(db: Session, location: str, accounts_incharge: str) -> None:
    upsert_keyed_row(db, AccountsInchargeMap, ("location",), location.strip(), {
        "accounts_incharge": accounts_incharge.strip(),
    })
    db.commit()


def delete_accounts_incharge(db: Session, location: str) -> bool:
    result = delete_keyed_row(db, AccountsInchargeMap, ("location",), location.strip())
    db.commit()
    return result
