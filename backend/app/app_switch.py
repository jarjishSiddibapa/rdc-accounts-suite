"""Applications an administrator has switched off.

A switched-off application is off for everyone, administrators included: its pages are hidden, its API refuses
(``permissions.require_app_access``), its automatic mails and portal checks do not start, and its queued jobs are
cancelled. Nothing it holds is removed, so switching it on again brings it back as it was.
"""

from sqlalchemy.orm import Session

from app.models import Application

OFF_MESSAGE = "This application has been switched off by the administrator."

# Every background task lives in app.routers.<module> or app.services.<module>; the module says which application
# the job belongs to.
_TASK_MODULE_APPS = {
    "bank_reco": "bank-reco",
    "closing_period": "closing-period-report",
    "creditors_ageing": "creditors-ageing-report",
    "creditors_mailer": "creditors-reports-auto-mailer",
    "debtors_mailer": "debtors-reports-auto-mailer",
    "dms_downloader": "dms-invoice-downloader",
    "erp_converter": "erp-to-excel",
    "gst_invoice_adder": "gst-invoice-adder",
    "gstr2b": "gstr2b-combinator",
    "hundi_separator": "hundi-party-separator",
    "invoice_booking_tracker": "invoice-booking-tracker",
    "iocl_balance": "iocl-balance-monitor",
    "iocl_reco": "ultrafine-iocl-reco",
    "lc_stamper": "lc-stamper",
    "rdc_balance_reminder": "rdc-balance-reminder",
    "rdc_payables": "rdc-payables",
    "sales_invoices": "sales-invoices",
    "sales_register": "rdc-sales-register-report",
    "trial_balance": "trial-balance",
    "trial_balance_formatter": "trial-balance-formatter",
    "ultrafine_balance_confirmation": "ultrafine-balance-confirmation",
    "ultrafine_cashflow": "ultrafine-cashflow",
    "ultrafine_fse_reminder": "ultrafine-fse-reminder",
    "ultrafine_payment_reminder": "ultrafine-payment-reminder",
    "unaccounted": "unaccounted",
    "unaccounted_txn": "unaccounted",
    "unapplied_receipts": "unapplied-receipts",
    "unidentified_entries": "unidentified-entries",
    "untagged_invoices": "untagged-invoices-report",
    "untagged_invoices_report": "untagged-invoices-report",
}


def app_of_task(task_name: str) -> str | None:
    """The application a background task ("app.routers.x:function") belongs to."""
    parts = task_name.split(":", 1)[0].split(".")
    return _TASK_MODULE_APPS.get(parts[2]) if len(parts) > 2 else None


def is_active(db: Session, app_key: str | None) -> bool:
    """False only for an application that has been switched off (one with no row yet is on)."""
    row = db.query(Application.is_active).filter(Application.key == app_key).first()
    return row is None or row[0] is not False


def inactive_app_keys(db: Session) -> list[str]:
    return sorted(
        key for (key,) in db.query(Application.key).filter(
            Application.is_active.is_(False), Application.is_deleted.is_(False)).all()
    )
