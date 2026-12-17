"""Creditors Reports Auto Mailer: the creditors reports, in a single mail.

A schedule picks which of the five it sends: Unaccounted Transactions, Pending MRN, Uninvoiced Expense POs, the
Loans & Advance, IOCL, TDS Report and the Payables Ageing Report.

Nothing is worked out a second way. The first three are built by the Unaccounted application's mail builder and the
fourth by the Loans & Advance one, so the figures are the same as those applications'. The payables are read from the
ERP once, for the Loans & Advance report and the Ageing, side by side with the other three reports' reads.
See app.services.scheduled_report_mail for timing, recipients and sending.
"""

from __future__ import annotations

import shutil
import threading
import uuid
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from datetime import date
from pathlib import Path

import oracledb

from app.config import SCRATCH_DIR
from app.jobs import JobCancelled, JobUserError
from app.regional import format_indian_number, today_ist
from app.services import attachment_fit, erp_ageing, mail_schedules, report_mail_preview
from app.services import scheduled_report_mail as mail
from app.services.creditors_mailer import ageing_workbook
from app.services.rdc_payables import auto_mail as loans_mail
from app.services.rdc_payables import erp_fetch as payables_fetch
from app.services.rdc_payables import report as loans_report
from app.services.unaccounted import auto_mail as expense_mail
from app.services.unaccounted import cutoff as cutoff_month

APP_KEY = "creditors-reports-auto-mailer"
UA, MRN, PO, LOANS, AGEING = "unaccounted", "mrn", "po", "loans", "ageing"
ALL_REPORTS = (UA, MRN, PO, LOANS, AGEING)
EXPENSE_REPORTS = (UA, MRN, PO)                  # the Unaccounted application's three
LABELS = {UA: "Unaccounted Transactions", MRN: "Pending MRN", PO: "Uninvoiced Expense POs",
          LOANS: loans_mail.LABEL, AGEING: "Payables Ageing Report"}
_SUBJECT_NAMES = {UA: "Unaccounted Transactions", MRN: "Pending MRN", PO: "Uninvoiced Expense",
                  LOANS: "Loans & Advance", AGEING: "Payables Ageing"}

NO_LOCATION = expense_mail.NO_LOCATION
NO_INCHARGE = expense_mail.NO_INCHARGE


def ageing_filename(day: date) -> str:
    return f"RDC Payables Ageing Report as on {day:%d.%m.%Y}.xlsx"


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def list_line(key: str, today: date, cutoff: str) -> str:
    """The report's line in the mail's list: what it is and how far it goes."""
    if key in (UA, PO):
        name = "Unaccounted transactions" if key == UA else "Uninvoiced Expenses"
        return f"{name} till {cutoff_month.label(cutoff)}"
    if key == MRN:
        last = expense_mail.mrn_window(cutoff, None, today)[1]
        return f"Pending MRN till {cutoff_month.label(f'{last:%Y-%m}')}"
    if key == LOANS:
        label = loans_report.month_label(*loans_report.last_month(today))
        return f"Loans & Advance, IOCL, TDS and Other summary till {label}"
    return f"Payables Ageing Report as on {today:%d-%b-%Y}"


def wording(included: list[str], today: date, cutoff: str) -> dict[str, str]:
    """The placeholder values of the subject and the mail text for the reports that are in the mail."""
    lines = [list_line(key, today, cutoff) for key in included]
    if len(lines) > 1:
        lines = [f"{number}. {line}" for number, line in enumerate(lines, 1)]
    return {
        "date": today.strftime("%d-%b-%Y"),
        "month": cutoff_month.label(cutoff),
        "reports": _join([_SUBJECT_NAMES[key] for key in included]) if included else "Creditors reports",
        "report_list": "\n".join(lines),
        "po_note": expense_mail.PO_NOTE if PO in included else "",
    }


def merge_warnings(*warning_lists) -> list[dict]:
    """One list of what is unmapped. The Loans & Advance report calls a supplier site a vendor site and its Location
    a Region; they are the same shared mapping tables, so each value is asked for once."""
    sites: dict[str, str] = {}
    locations: dict[str, str] = {}
    for warnings in warning_lists:
        for warning in warnings or []:
            wanted = sites if warning["category"] in (NO_LOCATION, loans_mail.NO_REGION) else locations
            for item in warning["items"]:
                wanted.setdefault(str(item).strip().upper(), str(item))
    return [{"category": category, "items": sorted(found.values())}
            for category, found in ((NO_LOCATION, sites), (NO_INCHARGE, locations)) if found]


def _payables(selected, today: date, work_dir: Path, snapshot: dict, progress_cb, cancel_event) -> dict:
    """The two reports of the payables data, from one read of the ERP."""

    def step(fraction: float, message: str) -> None:
        if progress_cb:
            progress_cb(fraction, message)

    def on_slice(done: int, total: int) -> None:
        step(0.02 + 0.6 * done / total, f"Reading the payables from the ERP... {done} of {total} parts")

    if not payables_fetch.configured():
        raise JobUserError("The ERP connection is not set up on this server.")
    step(0.02, "Reading the payables from the ERP...")
    try:
        names, rows = payables_fetch.fetch(today, cancel_event, progress_cb=on_slice)
    except oracledb.Error as exc:
        raise JobUserError(f"Could not reach the ERP ({str(exc).splitlines()[0]}).") from exc

    out: dict = {"rows": len(rows), "typed": None, "ageing": None, "loans": None}
    if not rows:
        return out
    if AGEING in selected:
        step(0.64, "Writing the Payables Ageing Report...")
        out["typed"] = payables_fetch.typed_rows(names, rows)
        out["ageing"] = work_dir / ageing_filename(today)
        ageing_workbook.write(out["ageing"], out["typed"])
    if LOANS in selected:
        out["loans"] = loans_mail.build(
            {**snapshot, "send_when_unmapped": True}, cancel_event=cancel_event, fetched=(names, rows),
            progress_cb=(lambda fraction, message: step(0.7 + 0.3 * min(fraction, 1.0), message)),
        )
    return out


def build(snapshot: dict, progress_cb=None, cancel_event=None) -> mail.MailPayload:
    """The mail of one schedule. ``snapshot["reports"]``: the reports to send (all five when not given);
    ``snapshot["month"]``: the cut-off month "YYYY-MM" of the first three. The Loans & Advance report is always cut off
    at last month, and the Ageing is as on the day of the run."""
    today = today_ist()
    selected = [key for key in ALL_REPORTS if key in (snapshot.get("reports") or ALL_REPORTS)]
    cutoff = snapshot.get("month") or f"{today:%Y-%m}"
    work_dir = SCRATCH_DIR / f"mail-creditors-{uuid.uuid4().hex}"
    work_dir.mkdir(parents=True, exist_ok=True)
    payload = mail.MailPayload(values=wording(selected, today, cutoff), cleanup=[str(work_dir)])
    payload.detail = {"cutoff_month": cutoff_month.label(cutoff), "as_on": today.isoformat(), "reports": selected}
    try:
        _build_into(payload, snapshot, selected, today, cutoff, work_dir, progress_cb, cancel_event)
    except BaseException:
        # nothing is handed back, so nobody else would delete the files
        for folder in payload.cleanup:
            shutil.rmtree(folder, ignore_errors=True)
        raise
    return payload


def _build_into(payload: mail.MailPayload, snapshot: dict, selected: list[str], today: date, cutoff: str,
                work_dir: Path, progress_cb, cancel_event) -> None:
    expense_keys = [key for key in selected if key in EXPENSE_REPORTS]
    payables_keys = [key for key in selected if key in (LOANS, AGEING)]

    # the two reads run side by side; the bar moves by how much of each is done
    weights = {name: weight for name, weight, wanted in
               (("expense", 0.35, expense_keys), ("payables", 0.65, payables_keys)) if wanted}
    fractions = dict.fromkeys(weights, 0.0)
    lock = threading.Lock()

    def reporter(name: str):
        def report(fraction, message):
            if progress_cb is None:
                return
            with lock:
                fractions[name] = max(fractions[name], min(float(fraction), 1.0))
                overall = 0.02 + 0.87 * sum(fractions[k] * weights[k] for k in weights) / sum(weights.values())
                progress_cb(overall, message)
        return report

    stop = threading.Event()
    cancel = erp_ageing.EitherEvent(cancel_event, stop)

    def build_expense():
        result = expense_mail.build(
            {**snapshot, "reports": expense_keys, "month": cutoff, "send_when_unmapped": True,
             "erp_from": None, "po_organization": None},
            reporter("expense"), cancel, titled=True)
        payload.cleanup.extend(result.cleanup)
        return result

    def build_payables():
        result = _payables(payables_keys, today, work_dir, snapshot, reporter("payables"), cancel)
        if result["loans"] is not None:
            payload.cleanup.extend(result["loans"].cleanup)
        return result

    jobs = {name: fn for name, fn in (("expense", build_expense), ("payables", build_payables)) if name in weights}
    first_error: list[BaseException] = []

    def guarded(fn):
        def run():
            try:
                return fn()
            except BaseException as exc:
                if not first_error:
                    first_error.append(exc)
                stop.set()          # the other is not needed any more
                raise
        return run

    with ThreadPoolExecutor(max_workers=len(jobs), thread_name_prefix="creditors-mail") as pool:
        futures = {name: pool.submit(guarded(fn)) for name, fn in jobs.items()}
        wait(list(futures.values()), return_when=FIRST_EXCEPTION)
    if cancel_event is not None and cancel_event.is_set():
        raise JobCancelled("Cancelled")
    if first_error:
        raise first_error[0]

    expense = futures["expense"].result() if "expense" in jobs else None
    payables = futures["payables"].result() if "payables" in jobs else None
    loans = payables["loans"] if payables else None
    ageing = payables["ageing"] if payables else None

    # ── what there is to send ────────────────────────────────────────────────
    # (key, title, table) in the mail's order; the Ageing has no table, it is only attached
    found: list[tuple[str, str, str]] = []
    paths: list[tuple[str, Path]] = []
    if expense is not None:
        keys = {label: key for key, label in expense_mail.LABELS.items()}
        for (label, path), (title, table) in zip(expense.downloads, expense.sections):
            found.append((keys[label], title, table))
            paths.append((keys[label], Path(path)))
        payload.notes = list(expense.notes)
    if loans is not None and loans.downloads:
        found.append((LOANS, "Loans & Advance, IOCL, TDS and Other", loans.sections[0][1]))
        paths.append((LOANS, Path(loans.downloads[0][1])))
    if ageing is not None:
        paths.append((AGEING, ageing))
        payload.detail["ageing_rows"] = len(payables["typed"])
    # compact table styles, kept in the mail's head: with every style inline Gmail would clip the last tables
    payload.css = [rule for part in (expense, loans) if part is not None for rule in part.css]
    included = [key for key in selected if key in {k for k, _ in paths}]

    month = cutoff_month.label(cutoff)
    missing = [key for key in selected if key not in included]
    for key in missing:
        note = f"{LABELS[key]}: nothing to report."
        if not any(existing.startswith(f"{expense_mail.LABELS.get(key, LABELS[key])}:") for existing in payload.notes):
            payload.notes.append(note)
    if not included:
        payload.hold_reason = f"Nothing to send: the ERP has no rows for the chosen reports (cut-off {month})."
        return
    payload.values = wording(included, today, cutoff)
    if payables:
        payload.detail["payables_rows"] = format_indian_number(payables["rows"])

    warnings = merge_warnings(*(part.detail.get("unmapped") for part in (expense, loans) if part is not None))
    if warnings:
        payload.detail["unmapped"] = warnings
        if not snapshot.get("send_when_unmapped", True):
            payload.hold_reason = "Not sent: " + "; ".join(
                f"{warning['category']}: {len(warning['items'])}" for warning in warnings) + "."
            return

    numbered = len(included) > 1
    payload.sections = [
        (f"{included.index(key) + 1}. {title}:" if numbered else "", table) for key, title, table in found
    ]

    # ── the attachments, in as few mails as the size limit allows ─────────────
    splitters = {}
    if ageing is not None:
        typed = payables["typed"]

        def write_slice(first: int, last: int, part_path: Path) -> None:
            ageing_workbook.write(part_path, typed[first:last])

        splitters[ageing] = attachment_fit.row_splitter(len(typed), write_slice, work_dir, ageing.stem)
    groups, how, finals = attachment_fit.fit_together([path for _, path in paths], progress_cb, splitters)
    payload.attachment_groups = groups
    payload.detail["attachment"] = how
    keys_of = {path.stem: key for key, path in paths}
    payload.downloads = [
        (LABELS[keys_of.get(path.stem.split("_Part_")[0], AGEING)], str(path)) for path in map(Path, finals)
    ]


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
    """Build the reports and the exact mail for review, of a schedule or (``schedule_id`` None) by hand. Sends
    nothing."""
    return report_mail_preview.build_preview(
        APP_KEY, mail_schedules.scheduled_build(build, schedule_id, overrides, app_key=APP_KEY), user_id, to, cc,
        subject, intro, allow_unmapped, sender=sender, progress_cb=progress_cb, cancel_event=cancel_event,
    )
