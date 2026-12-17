"""Automatic mail of the Loans & Advance, IOCL, TDS Report.

A run reads the RDC Payables Ageing Report from the ERP as it is at that moment, puts it through the same steps as
the page's "Fetch from the ERP" then "Generate report" (cut-off month: last month), and mails the workbook with its
"Main" sheet as the table in the mail. Vendor sites with no Region and Regions with no Accounts Incharge are handed
to the shared sender, which alerts the people set up for missing mappings. See app.services.scheduled_report_mail
for timing, recipients and sending.
"""

from __future__ import annotations

import re
import shutil
import uuid
from datetime import date

import oracledb

from app.config import SCRATCH_DIR
from app.database import SessionLocal
from app.jobs import JobUserError
from app.regional import format_indian_number, today_ist
from app.services import attachment_fit, mail_schedules, mailer_shared, report_mail_preview
from app.services import scheduled_report_mail as mail
from app.services.rdc_payables import erp_fetch, mapping_store, processor, report

APP_KEY = "rdc-payables"
LABEL = "Loans & Advance, IOCL, TDS Report"

NO_REGION = "Vendor sites with no Region"
NO_INCHARGE = "Regions with no Accounts Incharge"


def mail_table(path, css: list) -> str:
    """The "Main" sheet as the table in the mail, its long headings on two even lines and the row of vendor sites
    with no Region named as such."""
    table = mailer_shared.sheet_to_html(str(path), "Main", css_sink=css, as_shown=True)
    for first, second in (("Less than or", "equal to 30 Days"), ("More than", "30 Days")):
        table = table.replace(f">{first} {second}<", f">{first}<br>{second}<")
    # Region and Accounts Incharge both empty: the sites that are not mapped yet
    return re.sub(r"(<tr>\n<td [^>]*>)(</td>\n<td [^>]*></td>)", r"\1Not Mapped\2", table)


def build(snapshot: dict, progress_cb=None, cancel_event=None, fetched=None) -> mail.MailPayload:
    """``fetched``: ``(columns, rows)`` already read from the ERP (the Creditors Reports mail reads them once for this
    report and the Payables Ageing); without it they are read here."""
    today = today_ist()
    year, month = report.last_month(today)
    label = report.month_label(year, month)
    if not erp_fetch.configured():
        raise JobUserError("The ERP connection is not set up on this server.")

    work_dir = SCRATCH_DIR / f"mail-payables-{uuid.uuid4().hex}"
    work_dir.mkdir(parents=True, exist_ok=True)
    payload = mail.MailPayload(
        values={"month": label, "date": f"{today:%d-%b-%Y}", "rows": "0"}, cleanup=[str(work_dir)])
    payload.detail = {"cutoff_month": label, "as_on": today.isoformat()}
    try:
        _build_into(payload, snapshot, today, year, month, work_dir, progress_cb, cancel_event, fetched)
    except BaseException:
        # nothing is handed back, so nobody else would delete the files
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    return payload


def _build_into(payload: mail.MailPayload, snapshot: dict, today: date, year: int, month: int, work_dir,
                progress_cb, cancel_event, fetched=None) -> None:
    def step(fraction: float, message: str) -> None:
        if progress_cb:
            progress_cb(fraction, message)

    def on_slice(done: int, total: int) -> None:
        step(0.02 + 0.6 * done / total, f"Reading the payables from the ERP... {done} of {total} parts")

    step(0.02, "Reading the payables from the ERP...")
    try:
        names, rows = fetched or erp_fetch.fetch(today, cancel_event, progress_cb=on_slice)
    except oracledb.Error as exc:
        raise JobUserError(f"Could not reach the ERP ({str(exc).splitlines()[0]}).") from exc
    if not rows:
        payload.hold_reason = f"Nothing to send: the ERP has no open supplier bills as on {today:%d-%b-%Y}."
        return

    # the same file the page's fetch writes, read the same way, so both reports are built from the same values
    step(0.64, "Preparing the rows...")
    export = work_dir / "payables.xls"
    erp_fetch.write_export(export, erp_fetch.export_rows(names, rows))
    del rows
    columns, data_rows = processor.parse_html_report(str(export))
    export.unlink(missing_ok=True)

    step(0.72, "Applying filters and mappings...")
    db = SessionLocal()
    try:
        (mapping, loc_code_map, exclusions, invoice_overrides,
         region_incharge_map, txn_type_overrides) = mapping_store.load_all(db)
    finally:
        db.close()
    df, reporting_ref_date = processor.process_report(
        columns, data_rows, year, month, mapping,
        loc_code_map=loc_code_map, exclusions=exclusions, invoice_overrides=invoice_overrides,
        region_incharge_map=region_incharge_map, txn_type_overrides=txn_type_overrides,
    )
    if df.empty:
        payload.hold_reason = f"Nothing to send: the report has no rows up to {report.month_label(year, month)}."
        return
    payload.values["rows"] = format_indian_number(len(df))
    payload.detail["rows"] = len(df)

    sites, regions = report.missing_mappings(df)
    warnings = [{"category": category, "items": sorted(str(item) for item in items)}
                for category, items in ((NO_REGION, sites), (NO_INCHARGE, regions)) if items]
    if warnings:
        payload.detail["unmapped"] = warnings
        if not snapshot.get("send_when_unmapped", True):
            payload.hold_reason = "Not sent: " + "; ".join(
                f"{warning['category']}: {len(warning['items'])}" for warning in warnings) + "."
            return

    step(0.78, "Building the report...")
    path = work_dir / report.filename(year, month, today)
    path.write_bytes(processor.to_excel_bytes(
        df, sites or None, progress_cb=None, reporting_ref_date=reporting_ref_date))

    step(0.88, "Preparing the mail...")
    css: list[str] = []
    payload.sections = [("", mail_table(path, css))]
    payload.css = css
    groups, how, finals = attachment_fit.fit_together([path], progress_cb)
    payload.attachment_groups = groups
    payload.detail["attachment"] = how
    payload.downloads = [(LABEL, str(finals[0]))]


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
    """Build the report and the exact mail for review, for a schedule or (``schedule_id`` None) by hand. Sends
    nothing."""
    return report_mail_preview.build_preview(
        APP_KEY, mail_schedules.scheduled_build(build, schedule_id, overrides, app_key=APP_KEY), user_id, to, cc,
        subject, intro, allow_unmapped, sender=sender, progress_cb=progress_cb, cancel_event=cancel_event,
    )
