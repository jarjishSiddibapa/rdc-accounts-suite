"""The managed bank list: seeding, editing and finding a bank's ERP account."""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app.services.bank_reco import statements
from app.services.bank_reco.models import BankRecoBank

# The banks of the Dashboard file, in its order: (name, ERP GL code, statement layout). The last three have no GL
# code in the Dashboard; an administrator links them to their ERP account on the Manage banks screen.
DASHBOARD_BANKS = [
    ("HDFC CC", "120104", statements.HDFC),
    ("IDFC", "120108", statements.IDFC),
    ("HSBC", "120109", statements.HSBC),
    ("HSBC 002", "321078", statements.HSBC),
    ("Bandhan", "120107", statements.BANDHAN),
    ("SBI", "321045", statements.SBI),
    ("HDFC BNG", "321044", statements.HDFC),
    ("HDFC CHN", "321043", statements.HDFC),
    ("BOB", "321041", statements.GENERIC),
    ("Razorpay", "", statements.GENERIC),
    ("IOCL", "", statements.GENERIC),
    ("Happay Card", "", statements.GENERIC),
]

# ERP bank accounts that are not banks (cash boxes, virtual accounts used for postings) are not offered by "Add the
# other ERP bank accounts (inactive)".
_NOT_A_BANK = re.compile(r"\b(cash|virtual|opening balance|opening ar|rounding)\b", re.I)


def seed_missing(db: Session) -> int:
    """Add the Dashboard's banks, active, when the list is empty. Never touches an existing row: whatever an
    administrator changed (or archived) stays."""
    if db.query(BankRecoBank).count():
        return 0
    for i, (name, gl, layout) in enumerate(DASHBOARD_BANKS, 1):
        db.add(BankRecoBank(name=name, gl_code=gl or None, layout=layout, is_active=True, sort_order=i * 10))
    db.commit()
    return len(DASHBOARD_BANKS)


def clean_gl(value) -> str | None:
    text = re.sub(r"\s+", "", str(value or ""))
    return text or None


def serialise(b: BankRecoBank) -> dict:
    return {"id": b.id, "name": b.name, "gl_code": b.gl_code or "", "erp_account": b.erp_account or "",
            "layout": b.layout, "layout_name": statements.LAYOUTS.get(b.layout, b.layout),
            "is_active": bool(b.is_active), "sort_order": b.sort_order, "notes": b.notes or ""}


def validate(name, gl_code, layout) -> tuple[str, str | None, str]:
    name = re.sub(r"\s+", " ", str(name or "")).strip()
    if not name:
        raise ValueError("Enter the bank's name.")
    if len(name) > 120:
        raise ValueError("The bank's name is too long.")
    gl = clean_gl(gl_code)
    if gl and not re.fullmatch(r"[0-9A-Za-z.\-]{1,40}", gl):
        raise ValueError("The ERP GL code can have only letters, digits, '.' and '-'.")
    if layout not in statements.LAYOUTS:
        raise ValueError("Choose the bank's statement layout from the list.")
    return name, gl, layout


# ---- ERP accounts -----------------------------------------------------------------------------------------------
# The natural account (5th segment) of the bank account's cash GL combination is the ERP GL code of the Dashboard.
ERP_BANKS_SQL = """SELECT ABA.BANK_ACCOUNT_ID, ABA.BANK_ACCOUNT_NUM, ABA.BANK_ACCOUNT_NAME, ABB.BANK_NAME, ABA.END_DATE,
       KFV.CONCATENATED_SEGMENTS
  FROM CE_BANK_ACCOUNTS ABA, CE_BANK_BRANCHES_V ABB, GL_CODE_COMBINATIONS_KFV KFV
 WHERE ABB.BRANCH_PARTY_ID(+) = ABA.BANK_BRANCH_ID AND KFV.CODE_COMBINATION_ID(+) = ABA.ASSET_CODE_COMBINATION_ID
   AND EXISTS (SELECT 1 FROM CE_BANK_ACCT_USES_ALL CBU WHERE CBU.BANK_ACCOUNT_ID = ABA.BANK_ACCOUNT_ID)
 ORDER BY KFV.CONCATENATED_SEGMENTS, ABA.BANK_ACCOUNT_NUM"""


def natural_account(segments: str | None) -> str:
    parts = str(segments or "").split(".")
    return parts[4] if len(parts) >= 5 else ""


def erp_bank_rows(rows: list[dict], today=None) -> list[dict]:
    """ERP_BANKS_SQL rows -> {id, num, name, bank, gl_code, closed}."""
    import datetime as dt
    today = today or dt.datetime.now()
    return [{"id": r["BANK_ACCOUNT_ID"], "num": r["BANK_ACCOUNT_NUM"] or "", "name": r["BANK_ACCOUNT_NAME"] or "",
             "bank": r["BANK_NAME"] or "", "gl_code": natural_account(r["CONCATENATED_SEGMENTS"]),
             "closed": bool(r["END_DATE"] and r["END_DATE"] < today)} for r in rows]


def find_erp_account(bank: dict, erp_rows: list[dict]) -> tuple[dict | None, str]:
    """The ERP bank account of a bank row (dict with gl_code / erp_account) -> (account, problem text)."""
    num, gl = (bank.get("erp_account") or "").strip(), (bank.get("gl_code") or "").strip()
    if num:
        hit = [r for r in erp_rows if r["num"].upper() == num.upper()]
        if len(hit) == 1:
            return hit[0], ""
        return None, f"The ERP bank account '{num}' was not found." if not hit else f"'{num}' matches several ERP bank accounts."
    if not gl:
        return None, "This bank is not linked to an ERP GL account yet (set its ERP GL code on Manage banks)."
    hit = [r for r in erp_rows if r["gl_code"] == gl]
    open_ = [r for r in hit if not r["closed"]]
    if len(open_) == 1:
        return open_[0], ""
    if not hit:
        return None, f"No ERP bank account uses the GL account {gl}."
    pool = open_ or hit
    if len(pool) > 1:
        names = ", ".join(f"{r['num']} ({r['name']})" for r in pool)
        return None, f"GL account {gl} has several ERP bank accounts: {names}. Set the ERP bank account number on Manage banks."
    return pool[0], ""


def addable_erp_banks(erp_rows: list[dict], existing: list[BankRecoBank]) -> list[dict]:
    """ERP bank accounts that are real banks and not yet on the list (for "Add the other ERP bank accounts")."""
    have_gl = {(b.gl_code or "") for b in existing}
    have_acct = {(b.erp_account or "").upper() for b in existing}
    out = []
    seen = set()
    for r in erp_rows:
        if r["closed"] or not r["gl_code"] or _NOT_A_BANK.search(f"{r['bank']} {r['name']}"):
            continue
        if r["gl_code"] in have_gl or r["num"].upper() in have_acct or r["gl_code"] in seen:
            continue
        seen.add(r["gl_code"])
        out.append(r)
    return out
