"""Automatic mail of the Unaccounted Transactions, Pending MRN and Uninvoiced Expense PO reports.

Each mail schedule says which of the three it sends, the cut-off month (this month, last month or a picked one),
how far back the ERP is read and, for the Expense PO, the organization. A run reads the ERP as it is at that
moment, writes the same export files the page's "Fetch from the ERP" writes, and builds the reports and the mail's
tables with the code the page's own mail uses. See app.services.scheduled_report_mail for timing, recipients and
sending.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from pathlib import Path

import oracledb

from app.config import SCRATCH_DIR
from app.database import SessionLocal
from app.jobs import JobUserError
from app.regional import today_ist
from app.services import attachment_fit, mail_schedules, mailer_shared, report_mail_preview
from app.services import scheduled_report_mail as mail
from app.services.unaccounted import cutoff as cutoff_month
from app.services.unaccounted import erp_fetch, mappings, processing, report_build

APP_KEY = "unaccounted"
UA, MRN, PO = "unaccounted", "mrn", "po"
ALL_REPORTS = (UA, MRN, PO)
LABELS = {UA: "Unaccounted Transactions", MRN: "Pending MRN", PO: "Uninvoiced Expense PO"}

# the wording of the mail's subject and numbered list, as on the page
_SUBJECT_NAMES = {UA: "Unaccounted Transactions", MRN: "Pending MRN", PO: "Uninvoiced Expense"}
_LIST_NAMES = {UA: "Unaccounted transactions", MRN: "Pending MRN", PO: "Uninvoiced Expenses"}
PO_NOTE = ("**Also note that Rent and Land Lease have been excluded from the Uninvoiced Expense Report. "
           "Accordingly, the remaining expenses are required to be booked.**")

NO_LOCATION = "Supplier sites with no Location"
NO_INCHARGE = "Locations with no Accounts Incharge"


def data_window(cutoff: str, erp_from: date | None, today: date) -> tuple[date, list[str]]:
    """``(the first day read from the ERP, the accounting periods)`` for a cut-off month "YYYY-MM". Without a
    picked first day it is the start of the calendar quarter before the cut-off month's."""
    year, month = int(cutoff[:4]), int(cutoff[5:])
    month_start = date(year, month, 1)
    first = erp_from or cutoff_month.previous_quarter_start(month_start)
    month_end = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    if first > min(month_end, today):
        raise JobUserError(
            f"The data starts on {first:%d-%b-%Y}, after the cut-off month ({cutoff_month.label(cutoff)}). "
            "Pick an earlier start date or a later cut-off month.")
    periods = []
    index, last = first.year * 12 + first.month - 1, year * 12 + month - 1
    while index <= last:
        periods.append(date(index // 12, index % 12 + 1, 1).strftime("%b-%y"))
        index += 1
    return first, periods


def mrn_window(cutoff: str, erp_from: date | None, today: date) -> tuple[date, date]:
    """``(the first, the last receipt day)`` of Pending MRN. Its current month is never in the report, so the last day
    is the end of last month, or of the cut-off month if that is earlier. Bookings are counted up to today."""
    year, month = int(cutoff[:4]), int(cutoff[5:])
    month_end = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    last = min(month_end, today.replace(day=1) - timedelta(days=1))
    return erp_from or cutoff_month.previous_quarter_start(last), last


def wording(reports: list[str], month: str, today: date, mrn_month: str | None = None) -> dict[str, str]:
    """The placeholder values of the subject and the mail text for the reports that are in the mail. Pending MRN can
    end a month before the others (``mrn_month``)."""
    lines = [f"{_LIST_NAMES[key]} till {mrn_month if key == MRN and mrn_month else month}" for key in reports]
    if len(lines) > 1:
        lines = [f"{number}. {line}" for number, line in enumerate(lines, 1)]
    return {
        "month": month,
        "date": today.strftime("%d-%b-%Y"),
        "reports": mailer_shared._join_with_and([_SUBJECT_NAMES[key] for key in reports]),
        "report_list": "\n".join(lines),
        "po_note": PO_NOTE if PO in reports else "",
    }


class _Log(list):
    def put(self, entry) -> None:
        self.append(entry)


def _fetch(selected, first: date, periods: list[str], today: date, organization: str | None, work_dir: Path,
           progress_cb, cancel_event, mrn_days: tuple[date, date]) -> dict[str, list[Path]]:
    """The export files of the chosen reports, straight from the ERP. A report with no rows has no file."""
    files: dict[str, list[Path]] = {}

    def step(fraction: float, message: str) -> None:
        if progress_cb:
            progress_cb(fraction, message)

    def save(key: str, name: str, headers: list, rows: list, period: str | None = None) -> None:
        path = work_dir / name
        erp_fetch.write_export(path, headers, rows, period=period)
        files.setdefault(key, []).append(path)

    try:
        if UA in selected:
            step(0.05, "Reading Unaccounted Transactions from the ERP...")
            for period, rows in erp_fetch.fetch_unaccounted(periods, cancel_event):
                if rows:
                    save(UA, f"ERP Unaccounted {period}.xls", erp_fetch.UNACCOUNTED_HEADERS, rows, period)
        if MRN in selected:
            step(0.3, "Reading Pending MRN from the ERP...")
            rows = erp_fetch.fetch_mrn(*mrn_days, cancel_event, booked_until=today)
            if rows:
                save(MRN, "ERP Pending MRN.xls", erp_fetch.MRN_HEADERS, rows)
        if PO in selected:
            step(0.45, "Reading Uninvoiced Expense PO from the ERP...")
            rows = erp_fetch.fetch_po(first, today, cancel_event, organization=organization)
            if rows:
                save(PO, "ERP Expense PO.xls", erp_fetch.PO_HEADERS, rows)
    except oracledb.Error as exc:
        raise JobUserError(f"Could not reach the ERP ({str(exc).splitlines()[0]}).") from exc
    return files


def build(snapshot: dict, progress_cb=None, cancel_event=None, titled: bool = False) -> mail.MailPayload:
    """``titled``: the sections are (title, table) without numbers, for a mail that has other reports too."""
    today = today_ist()
    selected = [key for key in ALL_REPORTS if key in (snapshot.get("reports") or ALL_REPORTS)]
    cutoff = snapshot.get("month") or f"{today:%Y-%m}"
    month = cutoff_month.label(cutoff)
    organization = snapshot.get("po_organization")
    first, periods = data_window(cutoff, snapshot.get("erp_from"), today)
    mrn_days = mrn_window(cutoff, snapshot.get("erp_from"), today)
    mrn_month = cutoff_month.label(f"{mrn_days[1]:%Y-%m}")

    work_dir = SCRATCH_DIR / f"mail-unacc-{uuid.uuid4().hex}"
    work_dir.mkdir(parents=True, exist_ok=True)
    payload = mail.MailPayload(values=wording(selected, month, today, mrn_month), cleanup=[str(work_dir)])
    payload.detail = {"cutoff_month": month, "data_from": first.isoformat(), "reports": selected}
    if organization and PO in selected:
        payload.detail["po_organization"] = organization

    files = _fetch(selected, first, periods, today, organization, work_dir, progress_cb, cancel_event, mrn_days)

    # a month report that has rows only after the cut-off month has nothing to show
    for key, detect in ((MRN, processing.detect_mrn_periods), (PO, processing.detect_po_periods)):
        if key in files:
            months = detect(str(files[key][0]))
            if months and set(months) <= cutoff_month.after(months, cutoff):
                del files[key]

    included = [key for key in selected if key in files]
    nothing = [f"{LABELS[key]}: nothing up to {mrn_month if key == MRN else month}."
               for key in selected if key not in files]
    if not included:
        payload.hold_reason = f"Nothing to send: the ERP has no rows up to {month} for the chosen reports."
        return payload
    payload.values = wording(included, month, today, mrn_month)
    payload.notes = nothing

    if progress_cb:
        progress_cb(0.6, "Building the reports...")
    log_q = _Log()
    db = SessionLocal()
    try:
        keywords = mappings._load_po_keywords(db)
        threshold = mappings._load_po_threshold(db)
    finally:
        db.close()
    try:
        built = report_build.build_reports(
            output_dir=work_dir, safe_date=today.strftime("%d.%m.%Y"), log_q=log_q,
            ua_paths=[str(path) for path in files.get(UA, [])] or None,
            mrn_path=str(files[MRN][0]) if MRN in files else None,
            po_path=str(files[PO][0]) if PO in files else None,
            keywords=keywords, fuzzy_threshold=threshold,
            month_ua=month, month_mrn=mrn_month, month_po=month, cutoff=cutoff,
        )
    except ValueError as exc:
        raise JobUserError(str(exc)) from exc

    warnings = []
    for category, found in ((NO_LOCATION, built.unmapped), (NO_INCHARGE, built.no_incharge)):
        items = sorted({str(item) for values in found.values() for item in values})
        if items:
            warnings.append({"category": category, "items": items})
    if warnings:
        payload.detail["unmapped"] = warnings
        if not snapshot.get("send_when_unmapped", True):
            payload.hold_reason = "Not sent: " + "; ".join(
                f"{warning['category']}: {len(warning['items'])}" for warning in warnings) + "."
            return payload

    paths = [Path(path) for path in (built.ua_out, built.mrn_out, built.po_out) if path]
    outputs = (built.ua_out, built.mrn_out, built.po_out)
    payload.sections = (mailer_shared.report_table_list(*outputs, css_sink=payload.css) if titled
                        else [("", table) for table in mailer_shared.report_tables(*outputs)])
    groups, how, finals = attachment_fit.fit_together(paths, progress_cb)
    payload.attachment_groups = groups
    payload.detail["attachment"] = how
    payload.downloads = [(LABELS[key], str(path)) for key, path in zip(
        [key for key in ALL_REPORTS if built.paths[key]], finals)]
    return payload


def run_auto_mail_job(trigger: str = "scheduled", requested_by: str | None = None,
                      schedule_id: int | None = None, progress_cb=None, cancel_event=None) -> dict:
    """Build and send the mail of one mail schedule (the scheduler's job)."""
    if schedule_id is None:
        raise JobUserError("Choose the mail schedule to send.")
    return mail.run_mail_job(
        APP_KEY, trigger, mail_schedules.scheduled_build(build, schedule_id), progress_cb=progress_cb,
        cancel_event=cancel_event, requested_by=requested_by, schedule_id=schedule_id,
    )


def run_preview_job(user_id: int, to: list, cc: list, subject: str, intro: str,
                    allow_unmapped: bool = False, sender: str | None = None, schedule_id: int | None = None,
                    overrides: dict | None = None, progress_cb=None, cancel_event=None) -> dict:
    """Build the reports and the exact mail of one mail schedule for review. Sends nothing. ``overrides``: what was
    changed for this one send."""
    if schedule_id is None:
        raise JobUserError("Choose the mail schedule to preview.")
    return report_mail_preview.build_preview(
        APP_KEY, mail_schedules.scheduled_build(build, schedule_id, overrides), user_id, to, cc, subject, intro,
        allow_unmapped, sender=sender, progress_cb=progress_cb, cancel_event=cancel_event,
    )
