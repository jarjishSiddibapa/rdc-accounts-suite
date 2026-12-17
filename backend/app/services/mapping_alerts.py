"""The missing-mapping alert: when a SCHEDULED mail finds values with no mapping, the people named here are mailed
the same day, told which application it is and what is missing, so they can add the mappings.

Only a scheduled run does this (see scheduled_report_mail.run_mail_job). A person who builds or sends a mail by hand
is shown the missing mappings on the page and fixes them there; nobody is mailed.

Who is mailed: one To / Cc list for the whole suite, and an application can have its own instead (Admin -> Email
administration). With nobody set up, nothing is sent. The same missing values are mailed once a day per
application, however often its schedules run that day; anything new is mailed again at once.
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import re
from datetime import UTC, datetime, time as dtime

from sqlalchemy.orm import Session

from app import config
from app.models import MailSchedule, MappingAlertRecipients, ScheduledReportMailLog
from app.regional import now_ist
from app.permissions import APP_LABELS
from app.services.customer_region import REGION_NOT_MAPPED
from app.validation import normalize_email

logger = logging.getLogger(__name__)

DEFAULT_KEY = "*"       # the suite-wide list
MAX_PEOPLE = 20         # in each of To and Cc
MAX_ITEMS = 300         # values listed per kind, so a mail never grows past what Gmail shows in full
MAX_ITEM_CHARS = 200

# the applications whose scheduled mail can find a value with no mapping
APPS: dict[str, str] = {
    key: APP_LABELS[key]
    for key in ("debtors-reports-auto-mailer", "untagged-invoices-report", "ultrafine-cashflow", "unaccounted",
                "rdc-payables", "creditors-reports-auto-mailer")
}

# where an application's page is, when its address is not its key
_PAGES: dict[str, str] = {"unaccounted": "unaccounted-transactions"}

_WHERE: dict[str, str] = {
    "debtors-reports-auto-mailer": "the Mapping tables at the bottom of the Debtors Reports Auto Mailer",
    "untagged-invoices-report": "the Mappings of the Untagged Invoices Report",
    "ultrafine-cashflow": "Mappings, or Review lines, in the Ultrafine Cashflow Generator",
    "unaccounted": "the Mappings tab of Unaccounted Transactions",
    "rdc-payables": "the Mapping tables of the Loans & Advance, IOCL, TDS Report Generator",
    "creditors-reports-auto-mailer": "the Mapping tables at the bottom of the Creditors Reports Auto Mailer",
}


# ── who is mailed ────────────────────────────────────────────────────────────

def _loads(raw: str | None) -> list[str]:
    try:
        value = json.loads(raw) if raw else []
    except ValueError:
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def _row(db: Session, key: str) -> MappingAlertRecipients | None:
    return db.query(MappingAlertRecipients).filter(MappingAlertRecipients.app_key == key).first()


def _people(row: MappingAlertRecipients | None) -> dict:
    if row is None or row.is_deleted:
        return {"to": [], "cc": []}
    return {"to": _loads(row.to_list), "cc": _loads(row.cc_list)}


def recipients_for(db: Session, app_key: str) -> dict:
    """The application's own list when it has one, else the suite-wide one."""
    own = _people(_row(db, app_key))
    return own if own["to"] else _people(_row(db, DEFAULT_KEY))


def view(db: Session) -> dict:
    """The settings page: the suite-wide list and each application's own (None: it uses the suite-wide one)."""
    applications = []
    for key, label in APPS.items():
        own = _people(_row(db, key))
        applications.append({
            "key": key,
            "label": label,
            "own": own if own["to"] else None,
            "schedules_on": db.query(MailSchedule).filter(
                MailSchedule.app_key == key, MailSchedule.is_deleted.is_(False),
                MailSchedule.enabled.is_(True)).count(),
        })
    return {"default": _people(_row(db, DEFAULT_KEY)), "applications": applications, "sender": _sender_view(db)}


def _clean(people: dict, what: str) -> tuple[list[str], list[str]]:
    """Valid addresses, each once, none in both To and Cc; ValueError with a message for the person."""
    lists = []
    for field in ("to", "cc"):
        out: list[str] = []
        for raw in people.get(field) or []:
            if not str(raw).strip():
                continue
            try:
                email = normalize_email(str(raw))
            except ValueError as exc:
                raise ValueError(f"{what}: \"{str(raw).strip()[:80]}\" is not a valid email address.") from exc
            if email not in out:
                out.append(email)
        if len(out) > MAX_PEOPLE:
            raise ValueError(f"{what}: at most {MAX_PEOPLE} addresses in {field.title()}.")
        lists.append(out)
    to, cc = lists
    both = sorted(set(to) & set(cc))
    if both:
        raise ValueError(f"{what}: {both[0]} is in both To and Cc. An address can be in one of them.")
    if cc and not to:
        raise ValueError(f"{what}: add at least one address in To, not only Cc.")
    return to, cc


def save(db: Session, default: dict, applications: dict[str, dict | None], updated_by: str | None) -> dict:
    """``applications``: key -> {to, cc} for one with its own people, or None for the suite-wide list. A key that
    is left out is not touched. Everything is checked before anything is stored."""
    unknown = sorted(set(applications) - set(APPS))
    if unknown:
        raise ValueError(f"Unknown application: {unknown[0]}.")
    wanted = {DEFAULT_KEY: _clean(default or {}, "Everyone's list")}
    for key, people in applications.items():
        if people is None:
            wanted[key] = ([], [])
            continue
        to, cc = _clean(people, APPS[key])
        if not to:
            raise ValueError(f"{APPS[key]}: add at least one address in To, or use everyone's list.")
        wanted[key] = (to, cc)
    for key, (to, cc) in wanted.items():
        row = _row(db, key)
        if row is None:
            row = MappingAlertRecipients(app_key=key)
            db.add(row)
        row.to_list, row.cc_list = json.dumps(to), json.dumps(cc)
        row.is_deleted = False
        row.updated_at, row.updated_by = datetime.utcnow(), updated_by
    db.commit()
    return view(db)


# ── sending ──────────────────────────────────────────────────────────────────

def _sender(db: Session) -> dict:
    """The system email; the no-reply address when the system email is not set up."""
    from app.services import scheduled_report_mail as mail

    sender = mail.resolve_sender(db, None)
    if sender["configured"]:
        return sender
    fallback = mail.resolve_sender(db, mail.NO_REPLY_SENDER)
    return fallback if fallback["configured"] else sender


def _sender_view(db: Session) -> dict:
    sender = _sender(db)
    return {"configured": bool(sender["configured"]), "email": sender.get("email"), "problem": sender.get("problem")}


def clean_warnings(warnings) -> list[dict]:
    """[{category, items}] with at least one item each, whatever an application handed over."""
    out = []
    for warning in warnings or []:
        if not isinstance(warning, dict):
            continue
        items = [str(item) for item in warning.get("items") or [] if str(item).strip()]
        if items:
            out.append({"category": str(warning.get("category") or "Not mapped"), "items": items})
    return out


def fingerprint(app_key: str, warnings: list[dict], people: dict) -> str:
    """What makes two alerts the same one: the application, what is missing and who is told. A count after a name
    ("ACME (3)") is left out, so another bank line of the same unmapped party is not news."""
    parts = sorted(
        f"{w['category']}|{re.sub(r' [(][0-9]+[)]$', '', item).strip().upper()}"
        for w in warnings for item in w["items"])
    who = sorted(people["to"]) + ["/"] + sorted(people["cc"])
    return hashlib.sha256("\n".join([app_key, *parts, *who]).encode("utf-8")).hexdigest()[:32]


def _sent_today(db: Session, app_key: str, mark: str, log_id: int | None) -> bool:
    now = now_ist()
    day_start = datetime.combine(now.date(), dtime.min, tzinfo=now.tzinfo).astimezone(UTC).replace(tzinfo=None)
    rows = (db.query(ScheduledReportMailLog.id, ScheduledReportMailLog.detail)
            .filter(ScheduledReportMailLog.app_key == app_key, ScheduledReportMailLog.started_at >= day_start,
                    ScheduledReportMailLog.detail.like(f"%{mark}%")).all())
    for row_id, raw in rows:
        if row_id == log_id:
            continue
        try:
            alert = json.loads(raw).get("alert") or {}
        except (ValueError, AttributeError):
            continue
        if alert.get("fingerprint") == mark and alert.get("status") == "sent":
            return True
    return False


def _how_to_fix(app_key: str, category: str) -> str:
    if category == REGION_NOT_MAPPED:
        return "Set the region of each of these customers in the ERP."
    return f"Add these under {_WHERE[app_key]}."


def _outcome_line(app_key: str, status: str, error: str | None) -> str:
    if status == "sent":
        if app_key == "ultrafine-cashflow":
            return ("The report mail was sent. The unmapped bank lines are left out of its table and highlighted "
                    "in the workbook.")
        if app_key == "unaccounted":
            return "The report mail was sent. Rows with these values show a blank Location or Accounts Incharge."
        if app_key == "rdc-payables":
            return "The report mail was sent. Rows with these values show a blank Region or Accounts Incharge."
        return "The report mail was sent, with these values shown as \"-\"."
    if status == "held":
        return ("The report mail has NOT been sent. After adding the mappings, open the schedule and use Send now "
                "to send it.")
    return "The report mail was not sent." + (f" It also failed with: {error}" if error else "")


def compose(app_key: str, schedule_name: str, status: str, error: str | None,
            warnings: list[dict]) -> tuple[str, str]:
    """(subject, HTML body) of the alert."""
    label = APPS[app_key]
    now = now_ist()
    total = sum(len(w["items"]) for w in warnings)
    subject = f"Action needed: {total} missing mapping(s) in {label} - {now:%d-%b-%Y}"
    cell = "border:1px solid #b7c4cc;padding:3px 10px;text-align:left"
    esc = html.escape
    blocks = []
    for warning in warnings:
        items = warning["items"]
        rows = "".join(f"<tr><td style='{cell}'>{esc(item[:MAX_ITEM_CHARS])}</td></tr>" for item in items[:MAX_ITEMS])
        more = (f"<p style='margin:4px 0'>and {len(items) - MAX_ITEMS:,} more - the application shows all of them.</p>"
                if len(items) > MAX_ITEMS else "")
        blocks.append(
            f"<h3 style='margin:18px 0 4px;font-size:12pt'>{esc(warning['category'])} ({len(items):,})</h3>"
            f"<p style='margin:0 0 6px'>{esc(_how_to_fix(app_key, warning['category']))}</p>"
            f"<table style='border-collapse:collapse;font-size:10.5pt'>{rows}</table>{more}"
        )
    link = ""
    if config.APP_BASE_URL:
        url = f"{config.APP_BASE_URL}/tools/{_PAGES.get(app_key, app_key)}"
        link = f"<p><a href='{esc(url)}'>Open {esc(label)}</a></p>"
    body = (
        "<div style='font-family:Arial,Helvetica,sans-serif;font-size:11pt;color:#1f2933'>"
        "<p>Hello,</p>"
        f"<p>The scheduled mail <b>{esc(schedule_name)}</b> of <b>{esc(label)}</b> ran on "
        f"{now:%d-%b-%Y at %I:%M %p} (IST) and found values that have no mapping.</p>"
        f"<p><b>{esc(_outcome_line(app_key, status, error))}</b></p>"
        "<p>Please add the mappings today.</p>"
        f"{''.join(blocks)}{link}"
        "<p style='color:#5b6b75;font-size:9.5pt;margin-top:20px'>Sent automatically by RDC Accounts Suite. You get "
        "this because you are set up for missing-mapping alerts; an administrator can change that under Email "
        "administration.</p></div>"
    )
    return subject, body


def alert_for_run(app_key: str, schedule_id: int | None, status: str, error: str | None, warnings,
                  log_id: int | None) -> dict | None:
    """Mail the alert of one SCHEDULED run, when there is something missing. Returns what happened, to be kept with
    the run, or None when there was nothing to tell. Never raises: the report mail's own outcome must not depend on
    the alert."""
    from app.database import SessionLocal
    from app.services import scheduled_report_mail as mail

    warnings = clean_warnings(warnings)
    if app_key not in APPS or not warnings:
        return None
    db = SessionLocal()
    try:
        people = recipients_for(db, app_key)
        if not people["to"]:
            return {"status": "not_set_up"}
        mark = fingerprint(app_key, warnings, people)
        base = {"to": people["to"], "cc": people["cc"], "fingerprint": mark}
        if _sent_today(db, app_key, mark, log_id):
            return {**base, "status": "already_sent_today"}
        sender = _sender(db)
        if not sender["configured"]:
            return {**base, "status": "failed", "problem": sender.get("problem") or "The system email is not set up."}
        schedule = db.get(MailSchedule, schedule_id) if schedule_id is not None else None
        subject, body = compose(app_key, schedule.name if schedule else APPS[app_key], status, error, warnings)
        mail.send_mail(sender["email"], sender["app_password"], people["to"], people["cc"], subject, body, [])
        return {**base, "status": "sent"}
    except Exception as exc:  # noqa: BLE001 - recorded with the run
        logger.exception("Missing-mapping alert failed (%s)", app_key)
        return {"status": "failed", "problem": str(exc)[:500]}
    finally:
        db.close()
