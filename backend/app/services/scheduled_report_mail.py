"""Automatic report mail, shared by the Untagged Invoices Report, the GST
Invoice Number Adder and the Debtors Reports Auto Mailer.

An administrator chooses, per application, whether the report is mailed
automatically, on which weekdays and at what time (IST), the wording, and
whether to hold the mail when mappings are missing. The To / Cc recipients are
the application's admin-managed defaults (the same list shown under Admin ->
Report recipients). "Send now" runs the very same job on demand.

The mail goes out through the system email identity (Admin -> Email
settings) unless the administrator picks a person: a scheduled run has no
signed-in user, so it is sent from that person's own email (Settings) instead.

The scheduler process calls ``enqueue_due_checks`` every ~45 seconds; the
report itself is built and mailed by a durable background job
(``run_mail_job``), so a restart or a closed browser never loses a run.
"""

from __future__ import annotations

import calendar
import html
import json
import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time as dtime, timedelta
from pathlib import Path
from string import Formatter

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import app_switch, audit_middleware, dev_mode, security
from app.database import SessionLocal
from app.jobs import JobCancelled, JobUserError
from app.models import EmailSettings, MailSchedule, ScheduledReportMail, ScheduledReportMailLog, User
from app.regional import now_ist
from app.services import mapping_alerts
from app.services.debtors_mailer import report_choice
from app.services.mailer_shared import (
    _plain_to_html,
    get_report_recipient_defaults,
    send_mail,
    set_report_recipient_defaults,
)
from app.system_mailer import (
    NO_REPLY_DEFAULT_ADDRESS, get_no_reply_email_settings, get_system_email_settings,
)
from app.validation import normalize_email

logger = logging.getLogger(__name__)

WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
DEFAULT_SEND_TIME = "08:30"
DEFAULT_SEND_DAYS = (0, 1, 2, 3, 4, 5)  # Monday to Saturday
_TIME_RE = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
# A run that has not finished after this long is treated as dead (a crashed
# worker), so it cannot block the next run forever.
_RUN_STALE_AFTER = timedelta(minutes=90)

# Gmail refuses a message over 25 MB, and base64 makes an attachment about a
# third larger, so a single attachment has to stay comfortably below ~18 MB.
MAX_ATTACHMENT_BYTES = 17 * 1024 * 1024


@dataclass(frozen=True)
class MailSpec:
    app_key: str
    label: str
    default_subject: str
    default_intro: str
    placeholders: tuple[str, ...]
    scheduled: bool = True      # False: only ever mailed by hand (preview, then confirm)
    allow_hourly: bool = True   # offers the every-N-hours schedule next to the days / times one
    fixed_sender: bool = False  # always sent from the system email; nobody can choose another sender
    per_schedule: bool = False  # has several mail schedules (each its own timing, recipients, wording), not one
    as_on: bool = False         # its report can be as on a date (a schedule picks: today, last month end, a date)
    report_choices: tuple = ()  # ((key, label), ...) when a schedule picks which of several reports it sends
    period: bool = False        # a schedule picks the days its report covers (automatic, last month, or a range)
    month: bool = False         # a schedule picks the month its report is of (this month, last month, or a month)
    month_cutoff: bool = False  # ... and that month is a cut-off: the report holds everything up to it
    erp_source: bool = False    # a schedule picks how far back the ERP is read and the Expense PO's organization
    send_unmapped_default: bool = True   # a new schedule sends even when mappings are missing (False: holds the mail)


SPECS: dict[str, MailSpec] = {
    "untagged-invoices-report": MailSpec(
        app_key="untagged-invoices-report",
        label="Untagged Invoices Report",
        default_subject="Untagged Invoices Report as on {date}",
        default_intro=(
            "Dear Team,\n\n"
            "Please find below the Untagged Summary and the Below 1k Summary as on {date}. "
            "The detailed report is attached."
        ),
        placeholders=("date",),
        per_schedule=True,
        as_on=True,
    ),
    "unaccounted": MailSpec(
        app_key="unaccounted",
        label="Unaccounted, Pending MRN and Expense PO",
        default_subject="{reports} till {month}",
        default_intro=(
            "Dear Team,\n\n"
            "Please find below:\n\n"
            "{report_list}\n\n"
            "Kindly clear the same on priority basis and confirm.\n\n"
            "{po_note}"
        ),
        placeholders=("month", "date", "reports", "report_list", "po_note"),
        fixed_sender=True,
        per_schedule=True,
        month=True,
        month_cutoff=True,
        erp_source=True,
        report_choices=(("unaccounted", "Unaccounted Transactions"), ("mrn", "Pending MRN"),
                        ("po", "Uninvoiced Expense PO")),
    ),
    "gst-invoice-adder": MailSpec(
        app_key="gst-invoice-adder",
        label="GST Invoice Number Report",
        default_subject="GST Invoice Number Report as on {date}",
        default_intro=(
            "Dear Team,\n\n"
            "Please find attached the receivable ageing as on {date} with the GST invoice numbers added."
        ),
        placeholders=("date", "total", "found", "blank"),
        per_schedule=True,
        as_on=True,
    ),
    "debtors-reports-auto-mailer": MailSpec(
        app_key="debtors-reports-auto-mailer",
        label="Debtors Reports",
        default_subject=(
            "AR Ageing, AR Unapplied Receipts, AR Untagged Invoices and Below 1k AR Invoices "
            "as on ({date})"
        ),
        default_intro=(
            "Dear Team,\n\n"
            "Please find below:\n\n"
            "1. AR Ageing as on {date}\n"
            "2. AR Unapplied Receipts as on {date}\n"
            "3. AR Untagged Invoices as on {date}\n"
            "4. Below 1k AR Invoices as on {date}\n\n"
            "AR Ageing, the AR Unapplied Receipts report and the AR Untagged Invoices report are attached."
        ),
        placeholders=("date", "total", "found", "blank"),
        fixed_sender=True,
        per_schedule=True,
        as_on=True,
        report_choices=tuple(report_choice.LABELS.items()),
    ),
    "rdc-sales-register-report": MailSpec(
        app_key="rdc-sales-register-report",
        label="RDC Sales Register Report",
        default_subject="RDC Sales Register Report: {from_date} to {to_date}",
        default_intro=(
            "Dear Team,\n\n"
            "Please find attached the {report} for {from_date} to {to_date} ({period}), "
            "{rows} rows."
        ),
        placeholders=("date", "report", "period", "from_date", "to_date", "rows"),
        fixed_sender=True,
        per_schedule=True,
        period=True,
    ),
    "unidentified-entries": MailSpec(
        app_key="unidentified-entries",
        label="Unidentified Receipt Entries Report",
        default_subject="Unidentified Receipt Entries Report as on {date}",
        default_intro=(
            "Dear Team,\n\n"
            "Please find attached the Unidentified Receipt Entries Report as on {date} ({rows} entries)."
        ),
        placeholders=("date", "rows"),
        fixed_sender=True,
        per_schedule=True,
        as_on=True,
    ),
    "ultrafine-cashflow": MailSpec(
        app_key="ultrafine-cashflow",
        label="Ultrafine Cashflow",
        default_subject="UF - Cash Flow as of {date}",
        default_intro=(
            "Dear All,\n\n"
            "Please find the cash flow details and summary as of {date_plain}."
        ),
        placeholders=("date", "date_plain", "month"),
        per_schedule=True,
        month=True,
        send_unmapped_default=False,     # figures that leave bank lines out are not mailed on their own
    ),
    "rdc-payables": MailSpec(
        app_key="rdc-payables",
        label="Loans & Advance, IOCL, TDS Report",
        default_subject="Loans & Advance, IOCL, TDS Report till {month} as on {date}",
        default_intro=(
            "Dear Team,\n\n"
            "Please find below the Loans & Advance, IOCL, TDS and Other summary till {month} as on {date}. "
            "The detailed report is attached.\n\n"
            "Kindly review and clear the same on priority basis."
        ),
        placeholders=("month", "date", "rows"),
        fixed_sender=True,
        per_schedule=True,
    ),
    "creditors-reports-auto-mailer": MailSpec(
        app_key="creditors-reports-auto-mailer",
        label="Creditors Reports",
        default_subject="{reports} as on {date}",
        default_intro=(
            "Dear Team,\n\n"
            "Please find below:\n\n"
            "{report_list}\n\n"
            "The detailed reports are attached. Kindly clear the same on priority basis and confirm.\n\n"
            "{po_note}"
        ),
        placeholders=("date", "month", "reports", "report_list", "po_note"),
        fixed_sender=True,
        per_schedule=True,
        month=True,
        month_cutoff=True,
        report_choices=(("unaccounted", "Unaccounted Transactions"), ("mrn", "Pending MRN"),
                        ("po", "Uninvoiced Expense POs"), ("loans", "Loans & Advance, IOCL, TDS Report"),
                        ("ageing", "Payables Ageing Report")),
    ),
}


@dataclass
class MailPayload:
    """What an application's builder hands back for the shared sender."""

    values: dict[str, str]                       # placeholder values for subject / intro
    sections: list[tuple[str, str]] = field(default_factory=list)   # (heading, html) shown under the intro
    css: list[str] = field(default_factory=list)  # class rules the section tables use (kept in <head>)
    downloads: list[tuple[str, str]] = field(default_factory=list)   # (label, path) of the full report, for the preview
    attachment_groups: list[list[str]] = field(default_factory=list)  # one mail per group
    notes: list[str] = field(default_factory=list)                    # shown after the sections
    sender_notes: list[str] = field(default_factory=list)             # for the person sending (preview panel), never in the mail
    intro_note: str = ""                         # a bold line straight after the mail text
    detail: dict = field(default_factory=dict)   # stored with the run
    hold_reason: str | None = None               # set: do not send, record why
    cleanup: list[str] = field(default_factory=list)
    reword: object = None                        # (subject, intro templates) -> the pair to render, when the wording follows what was built


# ── validation helpers ───────────────────────────────────────────────────────

def parse_days(raw: str | None) -> list[int]:
    days = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if part.isdigit() and 0 <= int(part) <= 6:
            days.add(int(part))
    return sorted(days)


def format_days(days) -> str:
    return ",".join(str(day) for day in sorted({int(day) for day in days}))


MAX_TIMES = 6
LAST_DAY = 0    # in a list of days of the month: the last day, whatever the month's length


def parse_month_days(raw: str | None) -> list[int]:
    """Days of the month, 1-31, and 0 for the last day."""
    days = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if part.isdigit() and 0 <= int(part) <= 31:
            days.add(int(part))
    return sorted(days)


def parse_times(row) -> list[str]:
    """The times of day (IST) the mail is due, earliest first."""
    found = {part.strip() for part in (row.send_times or "").split(",") if _TIME_RE.fullmatch(part.strip())}
    if not found and row.send_time and _TIME_RE.fullmatch(row.send_time):
        found = {row.send_time}
    return sorted(found)


def runs_on(row, day: date) -> bool:
    """Whether the schedule has the mail go out on ``day``."""
    if (row.send_mode or "weekly") == "monthly":
        days = parse_month_days(row.send_month_days)
        last = calendar.monthrange(day.year, day.month)[1]
        return day.day in days or (LAST_DAY in days and day.day == last)
    return day.weekday() in parse_days(row.send_days)


def _slot_key(day: date, time_of_day: str) -> str:
    return f"{day.isoformat()} {time_of_day}"


def _attempted_through(row) -> str:
    """The last slot ("YYYY-MM-DD HH:MM") already started; every slot up to it is done. A row that only
    knows the day of its last attempt counts the whole of that day as done."""
    if row.last_attempt_slot:
        return row.last_attempt_slot
    if row.last_attempt_date:
        return _slot_key(row.last_attempt_date, "23:59")
    return ""


MIN_EVERY_HOURS = 2
MAX_EVERY_HOURS = 23
_SLOT_FORMAT = "%Y-%m-%d %H:%M"


def every_hours(row) -> int | None:
    """The hours between the mails of the every-few-hours schedule (day and night, every day), or None
    when that schedule is off. It runs alongside the days / times schedule, not instead of it."""
    hours = getattr(row, "send_every_hours", None)
    ok = isinstance(hours, int) and not isinstance(hours, bool) and MIN_EVERY_HOURS <= hours <= MAX_EVERY_HOURS
    return hours if ok else None


def times_enabled(row) -> bool:
    """Whether the days / times schedule is on (it is off for a report that goes out only every few hours)."""
    return getattr(row, "send_times_enabled", True) is not False


def _every_start(row) -> str:
    start = getattr(row, "send_every_start", None)
    return start if start and _TIME_RE.fullmatch(start) else row.send_time


def hourly_anchor(start_time: str, hours: int, now: datetime) -> str:
    """The slot an every-few-hours schedule counts from when it is saved: the latest slot (the start time of
    today, then every ``hours`` hours) not after ``now``. If today's start time is still to come it is the slot
    before that, so the first mail is at the start time. Nothing goes out for it: it counts as done."""
    now = now.replace(tzinfo=None)
    hour, minute = (int(part) for part in start_time.split(":"))
    start = datetime.combine(now.date(), dtime(hour, minute))
    step = timedelta(hours=hours)
    slot = start - step if start > now else start + ((now - start) // step) * step
    return slot.strftime(_SLOT_FORMAT)


def _hourly_slots(row, hours: int, now: datetime) -> tuple[datetime, datetime, datetime]:
    """(the last slot started, the latest slot due at ``now`` or earlier, the first slot after that), counting
    in steps of ``hours`` from the last slot started. The row must have one (saving the schedule sets it)."""
    now = now.replace(tzinfo=None)
    last = datetime.strptime(row.last_every_slot, _SLOT_FORMAT)
    step = timedelta(hours=hours)
    latest = last + max((now - last) // step, 0) * step
    return last, latest, latest + step


def validate_template(template: str, allowed: tuple[str, ...]) -> None:
    try:
        fields = {
            name.split(".", 1)[0].split("[", 1)[0]
            for _, name, _, _ in Formatter().parse(template)
            if name is not None
        }
    except ValueError as exc:
        raise ValueError("The text has an unmatched { or }") from exc
    unsupported = sorted(fields - set(allowed))
    if unsupported:
        shown = ", ".join("{" + name + "}" for name in allowed)
        raise ValueError(f"{{{unsupported[0]}}} is not available here. You can use: {shown}")


def render_text(template: str, values: dict[str, str]) -> str:
    return template.format_map(values)


# ── settings ─────────────────────────────────────────────────────────────────

# Body texts an app shipped with earlier, saved as the settings when the row was first created. A row that
# still holds one word for word never had its text edited, so it moves to the current default (an edited
# text is left alone).
SUPERSEDED_INTROS: dict[str, tuple[str, ...]] = {
    "unidentified-entries": (
        "Dear Team,\n\n"
        "Please find attached the Unidentified Entries as on {date} ({rows} entries).",
    ),
    "rdc-sales-register-report": (
        "Dear Team,\n\n"
        "Please find attached the RDC Sales Register Report for {from_date} to {to_date} ({period}), "
        "{rows} rows.",
    ),
    "debtors-reports-auto-mailer": (
        # the wording before the reports were renamed AR Ageing / AR Unapplied Receipts / AR Untagged Invoices
        "Dear Team,\n\n"
        "Please find below:\n\n"
        "1. Ageing with GST invoice numbers as on {date}\n"
        "2. Unapplied Receipts as on {date}\n"
        "3. Untagged Invoices as on {date}\n"
        "4. Below 1k Invoices as on {date}\n\n"
        "The ageing with the GST invoice numbers, the Unapplied Receipts report and the Untagged Invoices "
        "report are attached.",
        "Dear Team,\n\n"
        "Please find below:\n\n"
        "1. Ageing with GST invoice numbers as on {date} ({found} of {total} rows have a GST number)\n"
        "2. Unapplied Receipts as on {date}\n"
        "3. Untagged Invoices as on {date}\n"
        "4. Below 1k Invoices as on {date}\n\n"
        "The ageing with the GST invoice numbers, the Unapplied Receipts report and the Untagged Invoices "
        "report are attached.\n\n"
        "Kindly clear the same on priority basis and confirm.",
    ),
}


# The same for subjects: a row that still holds an earlier default subject exactly never had it edited.
SUPERSEDED_SUBJECTS: dict[str, tuple[str, ...]] = {
    "debtors-reports-auto-mailer": (
        "Debtors Reports as on {date}",
        "Ageing with GST Invoice Numbers, Unapplied Receipts, Untagged Invoices and Below 1k Invoices "
        "as on ({date})",
    ),
    "unidentified-entries": ("Unidentified Entries as on {date}",),
}

# Names a schedule was given automatically after its application (the application's old label). A schedule that
# still has one was never renamed by a person, so it takes the application's new name.
SUPERSEDED_SCHEDULE_NAMES: dict[str, tuple[str, ...]] = {
    "unidentified-entries": ("Unidentified Entries",),
    "debtors-reports-auto-mailer": (),        # its schedules keep their names; the wording below is retired
}


def _retire_superseded_intro(db: Session, row: ScheduledReportMail) -> None:
    spec = SPECS[row.app_key]
    changed = False
    if (row.intro_template or "").replace("\r\n", "\n").strip() in SUPERSEDED_INTROS.get(row.app_key, ()):
        row.intro_template = spec.default_intro
        changed = True
    if (row.subject_template or "").strip() in SUPERSEDED_SUBJECTS.get(row.app_key, ()):
        row.subject_template = spec.default_subject
        changed = True
    if changed:
        db.commit()


def get_or_create_settings(db: Session, app_key: str) -> ScheduledReportMail:
    spec = SPECS[app_key]
    row = db.query(ScheduledReportMail).filter(ScheduledReportMail.app_key == app_key).first()
    if row is None:
        row = ScheduledReportMail(
            app_key=app_key,
            enabled=False,
            send_days=format_days(DEFAULT_SEND_DAYS),
            send_time=DEFAULT_SEND_TIME,
            subject_template=spec.default_subject,
            intro_template=spec.default_intro,
            signature="",
            send_when_unmapped=True,
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            # Another API worker created the row between our look-up and our insert (the first time an
            # app's settings are opened, two requests arrive together): use the row it made.
            db.rollback()
            row = db.query(ScheduledReportMail).filter(ScheduledReportMail.app_key == app_key).one()
        else:
            db.refresh(row)
    elif row.is_deleted:
        row.is_deleted = False
        db.commit()
    _retire_superseded_intro(db, row)
    if spec.fixed_sender and row.sender_user_id is not None:
        row.sender_user_id = None        # a sender chosen before it was fixed
        db.commit()
    return row


def _is_running(row: ScheduledReportMail, now_utc: datetime) -> bool:
    return bool(row.running_since and now_utc - row.running_since < _RUN_STALE_AFTER)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def next_run(row: ScheduledReportMail, now: datetime | None = None) -> datetime | None:
    """When the next automatic mail is due (IST) - the sooner of the days / times schedule and the
    every-few-hours one - or None when switched off."""
    if not row.enabled:
        return None
    now = now or now_ist()
    upcoming = [
        run for run in (_next_clock_run(row, now) if times_enabled(row) else None, _next_every_run(row, now))
        if run is not None
    ]
    return min(upcoming) if upcoming else None


def _next_every_run(row, now: datetime) -> datetime | None:
    hours = every_hours(row)
    if not hours:
        return None
    if not row.last_every_slot:
        return now                          # never anchored (saved before this schedule existed): due right away
    last, latest, after = _hourly_slots(row, hours, now)
    due = latest if latest > last else after
    return max(due.replace(tzinfo=now.tzinfo), now)


def _next_clock_run(row, now: datetime) -> datetime | None:
    times = parse_times(row)
    if not times:
        return None
    done = _attempted_through(row)
    for offset in range(0, 100):
        day = now.date() + timedelta(days=offset)
        if not runs_on(row, day):
            continue
        for time_of_day in times:
            if _slot_key(day, time_of_day) <= done:
                continue
            hour, minute = (int(part) for part in time_of_day.split(":"))
            due = datetime.combine(day, dtime(hour, minute), tzinfo=now.tzinfo)
            # a slot of today counts until it has been attempted; once its time
            # has passed it is due right now
            return max(due, now) if offset == 0 else due
    return None


# ── who sends it ─────────────────────────────────────────────────────────────

def _person_name(user: User) -> str:
    name = " ".join(part for part in (user.first_name, user.last_name) if part)
    return name or user.email


def sender_options(db: Session) -> list[dict]:
    """The people whose own email (Settings) can send the automatic mail: active
    users who have set one up."""
    rows = (
        db.query(User, EmailSettings)
        .join(EmailSettings, EmailSettings.user_id == User.id)
        .filter(
            User.is_deleted.is_(False), User.is_active.is_(True), EmailSettings.is_deleted.is_(False),
        )
        .all()
    )
    options = [
        {"user_id": user.id, "name": _person_name(user), "email": settings.sender_email}
        for user, settings in rows
        if settings.sender_email and settings.app_password_encrypted
    ]
    return sorted(options, key=lambda option: option["name"].lower())


# stored in sender_user_id (a real user id is always positive): send from the no-reply address
NO_REPLY_SENDER = -1


def _no_reply_address(db: Session) -> str:
    return get_no_reply_email_settings(db).get("sender_email") or NO_REPLY_DEFAULT_ADDRESS


def resolve_sender(db: Session, sender_user_id: int | None) -> dict:
    """{configured, email, app_password, problem} of whoever sends the automatic mail:
    the chosen person's own email, the no-reply address, or the system email when none is chosen."""
    if sender_user_id == NO_REPLY_SENDER:
        no_reply = get_no_reply_email_settings(db)
        return {
            "configured": bool(no_reply["configured"]),
            "email": no_reply.get("sender_email") or NO_REPLY_DEFAULT_ADDRESS,
            "app_password": no_reply.get("app_password"),
            "problem": None if no_reply["configured"] else (
                f"The no-reply email ({NO_REPLY_DEFAULT_ADDRESS}) has no app password yet. Ask an "
                "administrator to enter it under Email administration, then try again."
            ),
        }
    if sender_user_id is None:
        system = get_system_email_settings(db)
        return {
            "configured": bool(system["configured"]),
            "email": system.get("sender_email"),
            "app_password": system.get("app_password"),
            "problem": None if system["configured"] else (
                "The system email is not set up yet. Ask an administrator to configure it under "
                "Email administration, then try again."
            ),
        }
    row = (
        db.query(User, EmailSettings)
        .join(EmailSettings, EmailSettings.user_id == User.id)
        .filter(User.id == sender_user_id, User.is_deleted.is_(False), User.is_active.is_(True),
                EmailSettings.is_deleted.is_(False))
        .first()
    )
    if row is None or not row[1].sender_email or not row[1].app_password_encrypted:
        return {
            "configured": False, "email": None, "app_password": None,
            "problem": (
                "The person chosen to send this mail no longer has an email sender set up (or is no longer "
                "an active user). Choose who it is sent from again under the automatic mail settings."
            ),
        }
    return {
        "configured": True,
        "email": row[1].sender_email,
        "app_password": security.decrypt(row[1].app_password_encrypted),
        "problem": None,
    }


def manual_sender_options(db: Session, user: User) -> list[dict]:
    """Who a mail sent by hand can go from: the signed-in person's own email, the system email (for
    example no-reply@...), and every other person who has set up their own."""
    own = (
        db.query(EmailSettings)
        .filter(EmailSettings.user_id == user.id, EmailSettings.is_deleted.is_(False)).first()
    )
    own_email = own.sender_email if own and own.sender_email and own.app_password_encrypted else None
    system = get_system_email_settings(db)
    options = [
        {"value": "me", "label": "Me", "email": own_email, "configured": own_email is not None},
        {"value": "system", "label": "System email", "email": system.get("sender_email"),
         "configured": bool(system["configured"])},
        {"value": "noreply", "label": "No-reply email", "email": _no_reply_address(db),
         "configured": bool(get_no_reply_email_settings(db)["configured"])},
    ]
    options += [
        {"value": str(person["user_id"]), "label": person["name"], "email": person["email"], "configured": True}
        for person in sender_options(db) if person["user_id"] != user.id
    ]
    return options


def resolve_manual_sender(db: Session, choice: str | None, user_id: int) -> dict:
    """{email, app_password, signature, configured, problem} for a mail sent by hand. ``choice`` is "me"
    (or empty), "system", or the id of a person who has set up their own email."""
    choice = (choice or "me").strip()
    if choice == "me":
        own = (
            db.query(EmailSettings)
            .filter(EmailSettings.user_id == user_id, EmailSettings.is_deleted.is_(False)).first()
        )
        if own is None or not own.sender_email or not own.app_password_encrypted:
            return {"email": None, "app_password": None, "signature": "", "configured": False,
                    "problem": "You haven't set up your email sender yet - go to Settings."}
        return {"email": own.sender_email, "app_password": security.decrypt(own.app_password_encrypted),
                "signature": own.signature or "", "configured": True, "problem": None}
    if choice == "system":
        sender = resolve_sender(db, None)
    elif choice == "noreply":
        sender = resolve_sender(db, NO_REPLY_SENDER)
    elif choice.isdigit():
        sender = resolve_sender(db, int(choice))
    else:
        return {"email": None, "app_password": None, "signature": "", "configured": False,
                "problem": "Choose who the mail is sent from from the list."}
    return {"email": sender["email"], "app_password": sender["app_password"], "signature": "",
            "configured": sender["configured"], "problem": sender["problem"]}


def _schedule(db: Session, schedule_id: int) -> MailSchedule:
    """The mail schedule a run or a setting belongs to; ValueError when it is gone."""
    from app.services import mail_schedules    # imported here: that module imports this one

    return mail_schedules.require_id(db, schedule_id)


def schedule_settings_view(db: Session, row: MailSchedule) -> dict:
    from app.services import mail_schedules

    view = _settings_view(db, SPECS[row.app_key], row, mail_schedules.recipients(row))
    spec = SPECS[row.app_key]
    if spec.as_on:
        view["as_on"] = mail_schedules.as_on_view(row)
    if spec.period:
        view["period"] = mail_schedules.period_view(row)
    if spec.month:
        view["month"] = mail_schedules.month_view(row)
        view["month"]["cutoff"] = spec.month_cutoff
    if spec.erp_source:
        view["erp_source"] = mail_schedules.erp_source_view(row)
    if spec.report_choices:
        chosen = mail_schedules.reports_selected(row)
        view["reports"] = [{"key": key, "label": label, "selected": key in chosen} for key, label in spec.report_choices]
    view["name"] = row.name
    return view


def settings_view(db: Session, app_key: str, schedule_id: int | None = None) -> dict:
    """The automatic-mail settings of an application, or of one of its mail schedules (``schedule_id``)."""
    if schedule_id is not None:
        return schedule_settings_view(db, _schedule(db, schedule_id))
    return _settings_view(db, SPECS[app_key], get_or_create_settings(db, app_key),
                          get_report_recipient_defaults(db, app_key))


def _settings_view(db: Session, spec: MailSpec, row, recipients: dict) -> dict:
    upcoming = next_run(row)
    sender = resolve_sender(db, row.sender_user_id)
    try:
        detail = json.loads(row.last_detail) if row.last_detail else None
    except ValueError:
        detail = None
    return {
        "enabled": bool(row.enabled),
        "mode": row.send_mode or "weekly",
        "allow_hourly": spec.allow_hourly,
        "times_enabled": times_enabled(row),
        "every_hours": every_hours(row),
        "every_start": _every_start(row) if every_hours(row) else None,
        "days": parse_days(row.send_days),
        "month_days": parse_month_days(row.send_month_days),
        "time": row.send_time,
        "times": parse_times(row),
        "to": recipients["to"],
        "cc": recipients["cc"],
        "subject_template": row.subject_template,
        "intro_template": row.intro_template,
        "signature": row.signature or "",
        "send_when_unmapped": bool(row.send_when_unmapped),
        # who is told when a scheduled run finds a missing mapping; None: this mail has no mappings
        "mapping_alert": (mapping_alerts.recipients_for(db, spec.app_key)
                          if spec.app_key in mapping_alerts.APPS else None),
        "placeholders": list(spec.placeholders),
        "default_subject": spec.default_subject,
        "default_intro": spec.default_intro,
        "sender_fixed": spec.fixed_sender,
        "sender_user_id": row.sender_user_id,
        "sender_options": [] if spec.fixed_sender else sender_options(db),
        "sender_email": sender["email"],
        "sender_configured": sender["configured"],
        "sender_problem": sender["problem"],
        "system_sender_email": get_system_email_settings(db).get("sender_email"),
        "no_reply_sender_email": _no_reply_address(db),
        "no_reply_configured": bool(get_no_reply_email_settings(db)["configured"]),
        "next_run": upcoming.isoformat() if upcoming else None,
        "running": _is_running(row, _utcnow()),
        "last": {
            "at": row.last_run_at.replace(tzinfo=UTC).isoformat() if row.last_run_at else None,
            "trigger": row.last_trigger,
            "status": row.last_status,
            "error": row.last_error,
            "detail": detail,
        },
    }


def save_settings(db: Session, app_key: str, data: dict, schedule_id: int | None = None) -> dict:
    """Validate and store the admin's choices for an application, or for one of its mail schedules (``schedule_id``,
    whose recipients, date and reports are kept on the schedule too); ValueError carries a plain message."""
    from app.services import mail_schedules

    spec = SPECS[app_key]
    mode = str(data.get("mode") or "weekly")
    if mode not in ("weekly", "monthly"):
        raise ValueError("Choose whether the mail goes out weekly or monthly")
    # the days / times schedule and the every-few-hours one are independent: either, or both
    on_times = data.get("times_enabled", True) is not False
    hours = data.get("every_hours")
    every_start = None
    if hours is not None:
        if not spec.allow_hourly:
            raise ValueError("This report cannot be sent every few hours")
        if isinstance(hours, bool) or not isinstance(hours, int) or not MIN_EVERY_HOURS <= hours <= MAX_EVERY_HOURS:
            raise ValueError(f"Choose how often: every {MIN_EVERY_HOURS} to {MAX_EVERY_HOURS} hours")
        every_start = str(data.get("every_start") or "").strip()
        if not _TIME_RE.fullmatch(every_start):
            raise ValueError("Enter the time of the first mail as HH:MM, for example 08:30")
    days = sorted({int(day) for day in data.get("days", []) if isinstance(day, int) and 0 <= day <= 6})
    month_days = sorted({
        int(day) for day in data.get("month_days") or []
        if isinstance(day, int) and not isinstance(day, bool) and 0 <= day <= 31
    })
    raw_times = data.get("times") or [data.get("time", "")]
    times = sorted({str(value).strip() for value in raw_times})
    if not times or any(not _TIME_RE.fullmatch(value) for value in times):
        raise ValueError("Enter each time as HH:MM, for example 08:30")
    if len(times) > MAX_TIMES:
        raise ValueError(f"At most {MAX_TIMES} send times a day")
    send_time = times[0]
    enabled = bool(data.get("enabled"))
    if enabled and not on_times and hours is None:
        raise ValueError("Turn on the days and times, or every few hours, or switch automatic mail off")
    if enabled and on_times and mode == "weekly" and not days:
        raise ValueError("Pick at least one day of the week, or switch automatic mail off")
    if enabled and on_times and mode == "monthly" and not month_days:
        raise ValueError("Pick at least one day of the month, or switch automatic mail off")

    subject = str(data.get("subject_template", "")).strip()
    intro = str(data.get("intro_template", "")).strip()
    if not subject:
        raise ValueError("The subject cannot be empty")
    if len(subject) > 300:
        raise ValueError("The subject is too long")
    if "\n" in subject or "\r" in subject:
        raise ValueError("The subject must be a single line")
    if not intro:
        raise ValueError("The mail text cannot be empty")
    validate_template(subject, spec.placeholders)
    validate_template(intro, spec.placeholders)

    to_list = [normalize_email(value) for value in data.get("to", []) if str(value).strip()]
    cc_list = [normalize_email(value) for value in data.get("cc", []) if str(value).strip()]
    if enabled and not to_list:
        raise ValueError("Add at least one To recipient, or switch automatic mail off")

    # a report with a fixed sender always goes from the system email: whatever is sent here is ignored
    raw_sender = None if spec.fixed_sender else data.get("sender_user_id")
    sender_user_id = None
    if raw_sender not in (None, ""):
        if isinstance(raw_sender, bool) or not isinstance(raw_sender, int):
            raise ValueError("Choose who the mail is sent from from the list")
        if not resolve_sender(db, raw_sender)["configured"]:
            raise ValueError(
                f"The no-reply email ({NO_REPLY_DEFAULT_ADDRESS}) has no app password yet - an administrator "
                "enters it under Email administration"
                if raw_sender == NO_REPLY_SENDER else
                "That person has no email sender set up (Settings -> Email), so the mail cannot go out from them"
            )
        sender_user_id = raw_sender

    # the date and the reports the schedule's report is built with (checked before anything is touched)
    content = {}
    if schedule_id is not None:
        try:
            content = mail_schedules.checked_content(spec, data)
        except mail_schedules.ScheduleError as exc:
            raise ValueError(str(exc)) from exc

    # recipients first: it raises on a duplicate address before anything else is touched
    if schedule_id is None:
        row = get_or_create_settings(db, app_key)
        set_report_recipient_defaults(db, app_key, to_list, cc_list)
    else:
        row = _schedule(db, schedule_id)
        mail_schedules.set_recipients(row, to_list, cc_list)
        mail_schedules.apply_content(row, content)
    row.sender_user_id = sender_user_id
    row.enabled = enabled
    row.send_mode = mode
    row.send_days = format_days(days)
    row.send_month_days = ",".join(str(day) for day in month_days) or None
    row.send_time = send_time
    row.send_times = ",".join(times) if len(times) > 1 else None
    row.send_times_enabled = on_times
    row.send_every_hours = hours
    row.send_every_start = every_start
    row.subject_template = subject
    row.intro_template = intro
    row.signature = str(data.get("signature", "")).strip()
    row.send_when_unmapped = bool(data.get("send_when_unmapped", True))
    # Saving must never fire a surprise mail to everyone: if today's time has
    # already passed, the first automatic mail is the next slot, not "now".
    now = now_ist()
    passed = [value for value in times if value <= now.strftime("%H:%M")]
    if enabled and passed:
        row.last_attempt_date = now.date()
        row.last_attempt_slot = _slot_key(now.date(), max(passed))
    if enabled and hours:
        row.last_every_slot = hourly_anchor(every_start, hours, now)
    row.updated_at = datetime.utcnow()
    db.commit()
    audit_middleware.log_event("scheduled_mail.settings_saved", details={
        "app_key": app_key, "schedule_id": schedule_id, "enabled": enabled, "mode": mode, "days": days,
        "month_days": month_days, "times": times, "times_enabled": on_times, "every_hours": hours,
    })
    return settings_view(db, app_key, schedule_id)


# ── running ──────────────────────────────────────────────────────────────────

def _locked_row(db: Session, app_key: str, schedule_id: int | None):
    """The settings row a run belongs to - the application's own, or its mail schedule - locked for update."""
    if schedule_id is not None:
        row = db.query(MailSchedule).filter(MailSchedule.id == schedule_id).with_for_update().first()
        if row is None or row.is_deleted:
            raise JobUserError("This mail schedule does not exist (it may have been deleted).")
        return row
    row = (
        db.query(ScheduledReportMail)
        .filter(ScheduledReportMail.app_key == app_key)
        .with_for_update()
        .first()
    ) or get_or_create_settings(db, app_key)
    _retire_superseded_intro(db, row)
    return row


def _claim_run(app_key: str, trigger: str, requested_by: str | None, schedule_id: int | None = None) -> dict | None:
    """Mark the run as started and open its log entry; None (after logging a
    "skipped" entry) when another run is still in progress."""
    db = SessionLocal()
    try:
        row = _locked_row(db, app_key, schedule_id)
        now = _utcnow()
        if _is_running(row, now):
            db.add(ScheduledReportMailLog(
                app_key=app_key, schedule_id=schedule_id, trigger=trigger, requested_by=requested_by, status="skipped",
                started_at=now, finished_at=now,
                error_message="Not run: an earlier run of this mail was still in progress.",
            ))
            db.commit()
            return None
        row.running_since = now
        entry = ScheduledReportMailLog(
            app_key=app_key, schedule_id=schedule_id, trigger=trigger, requested_by=requested_by, status="running",
            started_at=now,
        )
        db.add(entry)
        db.commit()
        return {
            "subject_template": row.subject_template,
            "intro_template": row.intro_template,
            "signature": row.signature or "",
            "send_when_unmapped": bool(row.send_when_unmapped),
            "sender_user_id": None if SPECS[app_key].fixed_sender else row.sender_user_id,
            "log_id": entry.id,
        }
    finally:
        db.close()


def _finish_run(app_key: str, trigger: str, status: str, error: str | None, detail: dict,
                log_id: int, messages: list[dict], recipients: dict | None, schedule_id: int | None = None) -> None:
    db = SessionLocal()
    try:
        now = _utcnow()
        if schedule_id is not None:
            row = db.get(MailSchedule, schedule_id)
        else:
            row = get_or_create_settings(db, app_key)
        row.running_since = None
        row.last_run_at = now
        row.last_trigger = trigger
        row.last_status = status
        row.last_error = (error or None) and error[:2000]
        row.last_detail = json.dumps(detail, ensure_ascii=False, default=str)
        entry = db.get(ScheduledReportMailLog, log_id)
        if entry is not None:
            entry.status = status
            entry.finished_at = now
            entry.error_message = (error or None) and error[:2000]
            entry.detail = json.dumps(detail, ensure_ascii=False, default=str)
            entry.messages = json.dumps(messages, ensure_ascii=False)
            if recipients is not None:
                entry.to_recipients = json.dumps(recipients.get("to", []))
                entry.cc_recipients = json.dumps(recipients.get("cc", []))
        db.commit()
    finally:
        db.close()


def record_manual_send(app_key: str, requested_by: str | None, started_at: datetime, status: str,
                       error: str | None, recipients: dict, messages: list[dict], detail: dict,
                       schedule_id: int | None = None) -> None:
    """Log a mail that a person previewed and sent by hand (not through
    run_mail_job), so the history shows every mail whichever way it left."""
    db = SessionLocal()
    try:
        db.add(ScheduledReportMailLog(
            app_key=app_key, schedule_id=schedule_id, trigger="manual", requested_by=requested_by, status=status,
            started_at=started_at, finished_at=_utcnow(),
            to_recipients=json.dumps(recipients.get("to", [])), cc_recipients=json.dumps(recipients.get("cc", [])),
            messages=json.dumps(messages, ensure_ascii=False),
            detail=json.dumps(detail, ensure_ascii=False, default=str),
            error_message=(error or None) and error[:2000],
        ))
        db.commit()
    finally:
        db.close()


def _iso(value: datetime | None) -> str | None:
    return value.replace(tzinfo=UTC).isoformat() if value else None


def log_view(db: Session, app_key: str, limit: int = 20, offset: int = 0, schedule_id: int | None = None,
             manual_only: bool = False) -> dict:
    """The newest runs first. A run still marked "running" long after it can
    possibly have finished is shown as "interrupted" (its worker died)."""
    query = db.query(ScheduledReportMailLog).filter(
        ScheduledReportMailLog.app_key == app_key, ScheduledReportMailLog.is_deleted.is_(False),
    )
    if schedule_id is not None:
        query = query.filter(ScheduledReportMailLog.schedule_id == schedule_id)
    if manual_only:
        query = query.filter(ScheduledReportMailLog.trigger == "manual")
    total = query.count()
    rows = (
        query.order_by(ScheduledReportMailLog.started_at.desc(), ScheduledReportMailLog.id.desc())
        .offset(max(offset, 0)).limit(max(1, min(limit, 100))).all()
    )
    now = _utcnow()

    def loads(raw, default):
        try:
            return json.loads(raw) if raw else default
        except ValueError:
            return default

    items = []
    for row in rows:
        status = row.status
        if status == "running" and now - row.started_at >= _RUN_STALE_AFTER:
            status = "interrupted"
        items.append({
            "id": row.id,
            "trigger": row.trigger,
            "requested_by": row.requested_by,
            "status": status,
            "started_at": _iso(row.started_at),
            "finished_at": _iso(row.finished_at),
            "to": loads(row.to_recipients, []),
            "cc": loads(row.cc_recipients, []),
            "messages": loads(row.messages, []),
            "detail": loads(row.detail, {}),
            "error": row.error_message,
        })
    return {"total": total, "items": items}


def _wrap_html(intro_text: str, sections: list[tuple[str, str]], notes: list[str], signature: str,
               css: list[str] | None = None, intro_note: str = "") -> str:
    parts = [_plain_to_html(intro_text)]
    if intro_note:
        parts.append('<p style="margin:0 0 12px 0;"><b>' + html.escape(intro_note) + "</b></p>")
    for heading, table_html in sections:
        title = f'<p style="margin:14px 0 4px 0;"><b>{html.escape(heading)}</b></p>\n' if heading else ""
        parts.append(f"{title}{table_html}")
    for note in notes:
        parts.append(
            '<p style="margin:12px 0 0 0;color:#7a4b00;"><i>' + html.escape(note) + "</i></p>"
        )
    if signature.strip():
        escaped = html.escape(signature.strip()).replace("\r\n", "\n").replace("\r", "\n")
        parts.append(
            '<p style="margin-top:24px;">' + "<br>".join(escaped.split("\n")) + "</p>"
        )
    head = '<head><meta charset="utf-8">' + ("<style>" + "".join(css) + "</style>" if css else "") + "</head>\n"
    return (
        "<html>\n" + head + '<body style="font-family:Calibri,Arial,sans-serif;font-size:12pt;'
        'color:#1a1a1a;line-height:1.65;">\n\n' + "\n\n".join(parts) + "\n</body>\n</html>"
    )


def compose_messages(snapshot: dict, payload: MailPayload) -> list[dict]:
    """The mail(s) for a built report: [{subject, html_body, attachments}].
    One mail normally; one per attachment group when the report is split into
    parts (the tables go in the first only)."""
    groups = payload.attachment_groups or [[]]
    messages = []
    subject_template, intro_template = snapshot["subject_template"], snapshot["intro_template"]
    if payload.reword is not None:
        subject_template, intro_template = payload.reword(subject_template, intro_template)
    for index, group in enumerate(groups, 1):
        subject = render_text(subject_template, payload.values)
        if len(groups) > 1:
            subject = f"{subject} (Part {index} of {len(groups)})"
        notes = list(payload.notes)
        body = _wrap_html(
            render_text(intro_template, payload.values),
            payload.sections if index == 1 else [],
            notes,
            snapshot["signature"],
            payload.css if index == 1 else None,
            payload.intro_note,
        )
        messages.append({"subject": subject, "html_body": body, "attachments": list(group)})
    return messages


def _recipients_of(db: Session, app_key: str, schedule_id: int | None) -> dict:
    """Who a run's mail goes to: the application's recipients, or those of its mail schedule."""
    if schedule_id is None:
        return get_report_recipient_defaults(db, app_key)
    from app.services import mail_schedules

    return mail_schedules.recipients(_schedule(db, schedule_id))


def _deliver(db: Session, app_key: str, subject: str, html_body: str, attachments: list[str],
             sender_user_id: int | None = None, schedule_id: int | None = None) -> dict:
    sender = resolve_sender(db, sender_user_id)
    if not sender["configured"]:
        raise JobUserError(sender["problem"])
    recipients = _recipients_of(db, app_key, schedule_id)
    if not recipients["to"]:
        raise JobUserError("There is no To recipient. Add at least one under the automatic mail settings.")
    send_mail(
        from_email=sender["email"],
        app_password=sender["app_password"],
        to_addresses=recipients["to"],
        cc_addresses=recipients["cc"],
        subject=subject,
        html_body=html_body,
        attachments=attachments,
    )
    return recipients


def _recipients_snapshot(app_key: str, schedule_id: int | None = None) -> dict:
    db = SessionLocal()
    try:
        return _recipients_of(db, app_key, schedule_id)
    finally:
        db.close()


def attachment_info(paths: list[str]) -> list[dict]:
    info = []
    for path in paths:
        try:
            size = os.path.getsize(path)
        except OSError:
            size = None
        info.append({"name": os.path.basename(path), "bytes": size})
    return info


def run_mail_job(app_key: str, trigger: str, build, progress_cb=None, cancel_event=None,
                 requested_by: str | None = None, schedule_id: int | None = None) -> dict:
    """Build the report with ``build(snapshot, progress_cb, cancel_event) ->
    MailPayload``, mail it to the application's recipients, and record the
    outcome in the settings row and in the send log. ``trigger`` is
    "scheduled" or "manual" (``requested_by`` then names the admin). ``schedule_id``: the run of one mail schedule of the
    application (its settings row, recipients and log), not of the application itself."""
    snapshot = _claim_run(app_key, trigger, requested_by, schedule_id)
    if snapshot is None:
        raise JobUserError("An automatic mail run for this report is already in progress. Try again in a few minutes.")
    log_id = snapshot["log_id"]
    payload: MailPayload | None = None
    status, error, detail = "failed", None, {}
    cancelled = False
    sent_messages: list[dict] = []
    recipients_used: dict | None = None
    try:
        if trigger == "scheduled" and dev_mode.is_on():
            # Queued before dev mode was switched on: held, never sent.
            recipients_used = _recipients_snapshot(app_key, schedule_id)
            status, error = "held", dev_mode.HELD_MESSAGE
            return {"status": status, "message": error}
        payload = build(snapshot, progress_cb, cancel_event)
        detail = dict(payload.detail)
        if payload.hold_reason:
            recipients_used = _recipients_snapshot(app_key, schedule_id)
            status, error = "held", payload.hold_reason
            return {"status": status, "message": payload.hold_reason}

        if progress_cb:
            progress_cb(0.93, "Sending the mail...")
        db = SessionLocal()
        try:
            messages = compose_messages(snapshot, payload)
            for message in messages:
                recipients = recipients_used = _deliver(
                    db, app_key, message["subject"], message["html_body"], message["attachments"],
                    snapshot.get("sender_user_id"), schedule_id,
                )
                sent_messages.append({
                    "subject": message["subject"],
                    "sent_at": _iso(_utcnow()),
                    "attachments": attachment_info(message["attachments"]),
                })
            detail["recipients"] = recipients
            detail["sent_from"] = resolve_sender(db, snapshot.get("sender_user_id"))["email"]
            detail["mails_sent"] = len(messages)
        finally:
            db.close()
        status = "sent"
        audit_middleware.log_event("scheduled_mail.sent", details={"app_key": app_key, "schedule_id": schedule_id, "trigger": trigger})
        if progress_cb:
            progress_cb(1.0, "Mail sent")
        return {"status": status, "detail": detail}
    except JobCancelled:
        error, cancelled = "Cancelled before the mail was sent.", True
        raise
    except Exception as exc:  # noqa: BLE001 - recorded for the administrator below
        logger.exception("Scheduled report mail failed (%s, %s)", app_key, trigger)
        error = str(exc)
        audit_middleware.log_event("scheduled_mail.failed", details={"app_key": app_key, "trigger": trigger, "error": type(exc).__name__})
        if isinstance(exc, JobUserError):
            raise
        raise JobUserError(f"The automatic mail could not be sent: {exc}") from exc
    finally:
        # Missing mappings found by a run nobody is watching: tell the people who fix them. A run by hand shows
        # them on the page instead and mails nobody.
        if payload is not None and trigger == "scheduled" and not cancelled and payload.detail.get("unmapped"):
            alert = mapping_alerts.alert_for_run(
                app_key, schedule_id, status, error, payload.detail["unmapped"], log_id)
            if alert is not None:
                detail["alert"] = alert
        if payload is not None:
            for path in payload.cleanup:
                if Path(path).is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    Path(path).unlink(missing_ok=True)
        _finish_run(app_key, trigger, status, error, detail, log_id, sent_messages, recipients_used, schedule_id)


# ── scheduler hook ───────────────────────────────────────────────────────────

def _job_for(app_key: str):
    # imported here: these modules import this one
    if app_key == "untagged-invoices-report":
        from app.services.untagged_invoices.auto_mail import run_auto_mail_job
    elif app_key == "debtors-reports-auto-mailer":
        from app.services.debtors_mailer.auto_mail import run_auto_mail_job
    elif app_key == "rdc-sales-register-report":
        from app.services.sales_register.auto_mail import run_auto_mail_job
    elif app_key == "unidentified-entries":
        from app.services.unidentified_entries.auto_mail import run_auto_mail_job
    elif app_key == "ultrafine-cashflow":
        from app.services.ultrafine_cashflow.auto_mail import run_auto_mail_job
    elif app_key == "unaccounted":
        from app.services.unaccounted.auto_mail import run_auto_mail_job
    elif app_key == "rdc-payables":
        from app.services.rdc_payables.auto_mail import run_auto_mail_job
    elif app_key == "creditors-reports-auto-mailer":
        from app.services.creditors_mailer.auto_mail import run_auto_mail_job
    else:
        from app.services.gst_invoice_adder.auto_mail import run_auto_mail_job
    return run_auto_mail_job


def due_slot(row: ScheduledReportMail, now: datetime) -> str | None:
    """The latest slot of the days / times schedule due today and not yet started,
    or None. If the scheduler was down across several slots, the mail goes out once."""
    if not row.enabled or row.is_deleted or not times_enabled(row) or not runs_on(row, now.date()):
        return None
    done = _attempted_through(row)
    now_key = now.strftime("%Y-%m-%d %H:%M")
    due = [
        key for key in (_slot_key(now.date(), value) for value in parse_times(row))
        if done < key <= now_key
    ]
    return max(due) if due else None


def due_every_slot(row: ScheduledReportMail, now: datetime) -> str | None:
    """The latest slot of the every-few-hours schedule that is due and not yet started, or None. It has no
    days: it counts in steps of its hours from the last slot started, day and night."""
    hours = every_hours(row)
    if not row.enabled or row.is_deleted or not hours:
        return None
    if not row.last_every_slot:
        return hourly_anchor(_every_start(row), hours, now)
    last, latest, _ = _hourly_slots(row, hours, now)
    return latest.strftime(_SLOT_FORMAT) if latest > last else None


def due_now(row: ScheduledReportMail, now: datetime) -> bool:
    return due_slot(row, now) is not None or due_every_slot(row, now) is not None


def _start_if_due(row, now: datetime) -> bool:
    """If a slot of this settings row is due, count it as started (so it is not started twice) and say so. The
    caller holds the row locked and commits."""
    slot = due_slot(row, now)
    every_slot = due_every_slot(row, now)
    if slot is None and every_slot is None:
        return False
    # both schedules can be due at once: one mail, and both count as started
    if slot is not None:
        row.last_attempt_date = now.date()
        row.last_attempt_slot = slot
    if every_slot is not None:
        row.last_every_slot = every_slot
    return True


def skip_missed_runs(app_key: str) -> None:
    """Count the slots that are due now as done, without sending: switching an application on again must not send
    the mails it missed while it was off."""
    db = SessionLocal()
    try:
        rows = [
            *db.query(ScheduledReportMail).filter(ScheduledReportMail.app_key == app_key).with_for_update().all(),
            *db.query(MailSchedule).filter(
                MailSchedule.app_key == app_key, MailSchedule.is_deleted.is_(False)).with_for_update().all(),
        ]
        now = now_ist()
        for row in rows:
            _start_if_due(row, now)
        db.commit()
    finally:
        db.close()


def enqueue_due_checks() -> list[str]:
    """Called by the scheduler loop. Starts the background job for every
    application - and every mail schedule of an application that has them - whose mail is due, once per scheduled
    slot. The result names what was started: the application's key, or "key#schedule id" for a schedule."""
    from app.jobs import submit_job

    started: list[str] = []
    db = SessionLocal()
    try:
        switched_off = set(app_switch.inactive_app_keys(db))
    finally:
        db.close()
    for app_key, spec in SPECS.items():
        if not spec.scheduled or app_key in switched_off:
            continue
        if spec.per_schedule:
            started.extend(_enqueue_due_schedules(app_key, submit_job))
            continue
        db = SessionLocal()
        try:
            row = (
                db.query(ScheduledReportMail)
                .filter(ScheduledReportMail.app_key == app_key)
                .with_for_update()
                .first()
            )
            if row is None or not _start_if_due(row, now_ist()):
                continue
            db.commit()
        finally:
            db.close()
        submit_job(_job_for(app_key), "scheduled", owner_id=0, cancel_on_disconnect=False)
        started.append(app_key)
    return started


def _enqueue_due_schedules(app_key: str, submit_job) -> list[str]:
    """The mail schedules of an application whose mail is due now; each is its own job."""
    db = SessionLocal()
    try:
        ids = [schedule_id for (schedule_id,) in db.query(MailSchedule.id).filter(
            MailSchedule.app_key == app_key, MailSchedule.is_deleted.is_(False),
            MailSchedule.enabled.is_(True)).all()]
    finally:
        db.close()
    started: list[str] = []
    for schedule_id in ids:
        db = SessionLocal()
        try:
            row = db.query(MailSchedule).filter(MailSchedule.id == schedule_id).with_for_update().first()
            if row is None or row.is_deleted or not _start_if_due(row, now_ist()):
                continue
            db.commit()
        finally:
            db.close()
        submit_job(_job_for(app_key), "scheduled", None, schedule_id=schedule_id, owner_id=0,
                   cancel_on_disconnect=False)
        started.append(f"{app_key}#{schedule_id}")
    return started
