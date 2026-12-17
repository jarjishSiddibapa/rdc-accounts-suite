"""Per-user application access and canonical application metadata.

Regular users have no application access by default. Their ``allowed_apps``
column contains the JSON list of keys an admin explicitly granted; missing,
legacy NULL, malformed, and non-list values all fail closed to an empty list.
Admins always have full access regardless of this field.
"""

import json

from fastapi import Depends, HTTPException

from app import app_switch
from app.auth import get_current_user
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Application, User

APP_KEYS = [
    "erp-to-excel", "rdc-payables", "unaccounted", "trial-balance", "gstr2b-combinator",
    "unapplied-receipts", "ultrafine-balance-confirmation", "ultrafine-payment-reminder",
    "ultrafine-fse-reminder", "ultrafine-cashflow",
    "gst-invoice-adder", "closing-period-report",
    "iocl-balance-monitor", "invoice-booking-tracker", "creditors-ageing-report", "trial-balance-formatter",
    "untagged-invoices-report", "debtors-reports-auto-mailer", "rdc-sales-register-report",
    "creditors-reports-auto-mailer",
    "unidentified-entries", "lc-stamper", "hsbc-tradepay", "sales-invoices", "dms-invoice-downloader",
    "hundi-party-separator", "bank-reco", "rdc-balance-reminder",
    "ultrafine-iocl-reco",
]
# "meeting-debtors-reports-auto-mailer" was folded into the Debtors Reports Auto Mailer (a mail plan with its own
# as-on date does what it did)
RETIRED_APP_KEYS = {"dms", "it-po-lookup", "meeting-debtors-reports-auto-mailer"}

APP_LABELS = {
    "erp-to-excel": "ERP to Excel Converter",
    "rdc-payables": "Loans & Advance, IOCL, TDS Report Generator",
    "unaccounted": "Unaccounted Transactions, Pending MRN & Uninvoiced Expense POs Report Generator",
    "trial-balance": "Trial Balance Location Wise Report Generator",
    "gstr2b-combinator": "Ultrafine GSTR-2B Report Generator",
    "unapplied-receipts": "Unapplied Receipts Report Generator",
    "ultrafine-balance-confirmation": "Ultrafine Balance Confirmation Bulk Sender",
    "ultrafine-payment-reminder": "Ultrafine Bulk Payment Reminder Sender",
    "ultrafine-fse-reminder": "Ultrafine FSE Bulk Reminder",
    "ultrafine-cashflow": "Ultrafine Cashflow Generator",
    "gst-invoice-adder": "GST Invoice Number Adder",
    "closing-period-report": "Closing Period Report Generator",
    "iocl-balance-monitor": "Ultrafine IOCL Balance Monitor",
    "invoice-booking-tracker": "Ultrafine Invoice Booking Tracker",
    "creditors-ageing-report": "Ultrafine Creditors Ageing Report Generator",
    "trial-balance-formatter": "Ultrafine Trial Balance Formatter",
    "untagged-invoices-report": "Untagged Invoices Report Generator",
    "debtors-reports-auto-mailer": "Debtors Reports Auto Mailer",
    "creditors-reports-auto-mailer": "Creditors Reports Auto Mailer",
    "rdc-sales-register-report": "RDC Sales Register Report",
    "unidentified-entries": "Unidentified Receipt Entries Report",
    "lc-stamper": "RDC LC Stamper Application",
    "hsbc-tradepay": "RDC HSBC Tradepay CSV Generation",
    "sales-invoices": "RDC Sales Invoice Generator",
    "dms-invoice-downloader": "DMS Invoice Downloader",
    "hundi-party-separator": "RDC HUNDI number & Party Name Separator",
    "bank-reco": "RDC Bank Reco Application",
    "rdc-balance-reminder": "RDC Customer Balance Reminder",
    "ultrafine-iocl-reco": "Ultrafine IOCL Reco",
}

APP_COMPANIES = ("RDC", "Ultrafine")
DEFAULT_APP_COMPANY = "RDC"
# Apps whose default company classification is Ultrafine rather than the
# suite-wide RDC default (see seed_applications below).
_ULTRAFINE_APP_KEYS = {
    "ultrafine-balance-confirmation",
    "ultrafine-payment-reminder",
    "ultrafine-fse-reminder",
    "ultrafine-cashflow",
    "iocl-balance-monitor",
    "invoice-booking-tracker",
    "creditors-ageing-report",
    "trial-balance-formatter",
    "gstr2b-combinator",
    "ultrafine-iocl-reco",
}

# An app that was renamed because it belongs to a company: (the old label, the company). Applied once, on the
# start-up where the stored label still is the old one, so an administrator's later change of company is kept.
_RECLASSIFIED_WITH_LABEL = {"gstr2b-combinator": ("GSTR 2B File Combinator", "Ultrafine")}

# Apps that actually send mail using an admin-managed, application-wide
# default To/Cc (see ApplicationEmailRecipient / mailer_shared's
# get_report_recipient_defaults). That includes the report generators that
# can email a finished report (routers/finished_report_mail.py). The rest are
# bulk per-customer senders whose To/Cc always comes from that customer's own
# saved mapping/upload, not a shared default (ultrafine-balance-confirmation,
# ultrafine-payment-reminder, ultrafine-fse-reminder), or monitors with their
# own saved recipient lists (iocl-balance-monitor, invoice-booking-tracker) -
# so the admin "default recipients" concept doesn't apply to them and they
# must NOT be offered in that picker. The applications with MAIL SCHEDULES (untagged-invoices-report,
# gst-invoice-adder, debtors-reports-auto-mailer, rdc-sales-register-report, unidentified-entries) are not here
# either: each schedule keeps its own recipients.
REPORT_RECIPIENT_APP_KEYS = {
    "unaccounted", "ultrafine-cashflow",
    "erp-to-excel", "rdc-payables", "trial-balance", "gstr2b-combinator", "unapplied-receipts",
    "closing-period-report", "creditors-ageing-report", "trial-balance-formatter",
}



def parse_allowed_apps(user: User) -> list[str]:
    """Return explicitly granted app keys, failing closed for invalid data."""
    if not user.allowed_apps:
        return []
    try:
        value = json.loads(user.allowed_apps)
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [key for key in value if isinstance(key, str) and key in APP_KEYS]


def user_has_app_access(user: User, app_key: str) -> bool:
    if user.role == "admin":
        return True
    return app_key in parse_allowed_apps(user)


def seed_applications(db: Session) -> None:
    """Ensure routed apps are active and retired apps are soft-deleted."""
    managed_keys = [*APP_KEYS, *RETIRED_APP_KEYS]
    existing = {
        row.key: row
        for row in db.query(Application).filter(Application.key.in_(managed_keys)).all()
    }
    changed = False
    for key in APP_KEYS:
        row = existing.get(key)
        if row is None:
            company = "Ultrafine" if key in _ULTRAFINE_APP_KEYS else DEFAULT_APP_COMPANY
            db.add(
                Application(
                    key=key,
                    label=APP_LABELS[key],
                    company=company,
                )
            )
            changed = True
        else:
            if row.label != APP_LABELS[key]:
                if key in _RECLASSIFIED_WITH_LABEL and row.label == _RECLASSIFIED_WITH_LABEL[key][0]:
                    row.company = _RECLASSIFIED_WITH_LABEL[key][1]   # once: this start-up is when the label changes
                row.label = APP_LABELS[key]
                changed = True
            if row.is_deleted:
                row.is_deleted = False
                changed = True
    for key in RETIRED_APP_KEYS:
        row = existing.get(key)
        if row is not None and not row.is_deleted:
            row.is_deleted = True
            changed = True
    if changed:
        db.commit()


def require_app_access(app_key: str):
    """FastAPI dependency factory: use as
    `APIRouter(..., dependencies=[Depends(require_app_access("rdc-payables"))])`
    to gate every route in a tool's router behind that app's permission."""

    def _dependency(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> User:
        if not app_switch.is_active(db, app_key):
            raise HTTPException(status_code=403, detail=app_switch.OFF_MESSAGE)
        if not user_has_app_access(user, app_key):
            raise HTTPException(
                status_code=403,
                detail="You don't have access to this application. Contact your admin.",
            )
        return user

    return _dependency
