"""Durable DMS invoice-booking scans, workbook generation, and scheduled mail."""

from __future__ import annotations

import html
import json
import logging
import re
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from string import Formatter
from typing import Any
from urllib.parse import parse_qs, quote, urljoin, urlparse

from sqlalchemy.orm import Session

from app import app_switch, audit_middleware, dev_mode, security
from app.database import SessionLocal
from app.models import (
    InvoiceBookingTrackerCheck,
    InvoiceBookingTrackerMapping,
    InvoiceBookingTrackerNotification,
    InvoiceBookingTrackerSettings,
)
from app.regional import IST, now_ist
from app.services.mailer_shared import send_mail

logger = logging.getLogger(__name__)

APP_KEY = "invoice-booking-tracker"
DEFAULT_LOGIN_URL = "https://dms.rdc.in/"
DEFAULT_SUBJECT = "Ultrafine Pending Invoice Booking Tracker as on {date}"
DEFAULT_BODY = """Dear All,

Kindly proceed with booking of the pending invoices listed below. If any of these have already been booked, please update their status in the DMS system accordingly.

{tracker_table}"""
TEMPLATE_FIELDS = frozenset({"date", "total_pending", "location_count", "tracker_table"})
CHECK_MAX_ATTEMPTS = 3
ACCOUNT_IN_USE_ERROR_PREFIX = "DMS_ACCOUNT_IN_USE:"
ACCOUNT_IN_USE_PUBLIC_MESSAGE = (
    "The DMS account is already logged in. Please update the tracker after the current DMS user signs out."
)

# These rows are transcribed from the supplied, proven manual tracker. Seeds
# add missing natural keys only: an administrator's edits and archived rows
# always win over bundled defaults.
DEFAULT_MAPPINGS = (
    ("CAPEX", "Khushi", "Accounts payment ultrafine CAPEX invoices", "ACCOUNTS_PAYMENT_ULTRAFINE_CAPEX_INVOICES"),
    ("ANDHRA/Nellore", "Jaysukh", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_ANDHRA", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_ANDHRA"),
    ("BANGALORE", "Hitanshi", "Accounts payment ultrafine invoices BANGALORE", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_BANGALORE"),
    ("FlyAsh", "Hitanshi", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_FLYASH_TRADING", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_FLYASH_TRADING"),
    ("GOA", "Rakesh", "Accounts payment ultrafine invoices GOA", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_GOA"),
    ("HO", "Hitanshi", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_HEAD_OFFICE", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_HEAD_OFFICE"),
    ("NAGPUR", "Vishal", "Accounts payment ultrafine invoices NAGPUR", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_NAGPUR"),
    ("ODISHA", "Hitanshi", "Accounts payment ultrafine invoices ODISHA", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_ODISHA"),
    ("RAIPUR", "Hitanshi", "Accounts payment ultrafine invoices RAIPUR", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_RAIPUR"),
    ("SURAT", "Jaysukh", "Accounts payment ultrafine invoices SURAT", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_SURAT"),
    ("TAMIL NADU", "Hitanshi", "Accounts payment ultrafine invoices TAMILNADU", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_TAMILNADU"),
    ("TELANGANA", "Hitanshi", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_TELENGANA", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_TELENGANA"),
    ("VIZAG/VISAKHAPATNAM", "Jaysukh", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_VISAKHAPATNAM", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_VISAKHAPATNAM"),
    ("WADA", "Vishal", "Accounts payment ultrafine invoices WADA", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_WADA"),
    ("West Bengal (Aggregate, Microsilica & Howrah)", "Ashutosh", "Accounts payment ultrafine invoices West Bengal (Aggregate, Microsilica & Howrah)", "ACCOUNTS_PAYMENT_ULTRAFINE_INVOICES_WEST_BENGAL"),
)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def normalize_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.strip().casefold()).strip("-")


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", value.casefold())).strip()


def parse_recipients(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        values = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [str(value).strip() for value in values if str(value).strip()] if isinstance(values, list) else []


def validate_template(template: str, *, allow_table: bool = True) -> None:
    try:
        fields = {
            name.split(".", 1)[0].split("[", 1)[0]
            for _, name, _, _ in Formatter().parse(template)
            if name
        }
    except ValueError as exc:
        raise ValueError("Template contains unmatched braces") from exc
    allowed = TEMPLATE_FIELDS if allow_table else TEMPLATE_FIELDS - {"tracker_table"}
    unsupported = fields - allowed
    if unsupported:
        raise ValueError(f"Unsupported template placeholder: {sorted(unsupported)[0]}")


def seed_settings(db: Session) -> None:
    if db.query(InvoiceBookingTrackerSettings).filter_by(id=1).first() is None:
        db.add(InvoiceBookingTrackerSettings(
            id=1,
            enabled=False,
            login_url=DEFAULT_LOGIN_URL,
            login_timeout_seconds=90,
            scheduled_email_enabled=True,
            scheduled_email_time="08:00",
            mail_to="[]",
            mail_cc="[]",
            subject_template=DEFAULT_SUBJECT,
            body_template=DEFAULT_BODY,
            version=1,
            is_deleted=False,
        ))
    existing = {
        row.location_key
        for row in db.query(InvoiceBookingTrackerMapping).all()
    }
    for order, (location, owner, queue_label, queue_key) in enumerate(DEFAULT_MAPPINGS, 1):
        key = normalize_key(location)
        if key not in existing:
            db.add(InvoiceBookingTrackerMapping(
                location_key=key,
                location=location,
                responsible_person=owner,
                queue_label=queue_label,
                queue_key=queue_key,
                sort_order=order,
                is_active=True,
                is_deleted=False,
            ))
    db.commit()


def get_or_create_settings(db: Session) -> InvoiceBookingTrackerSettings:
    row = db.query(InvoiceBookingTrackerSettings).filter_by(id=1).first()
    if row is None:
        seed_settings(db)
        row = db.query(InvoiceBookingTrackerSettings).filter_by(id=1).one()
    elif row.is_deleted:
        row.is_deleted = False
        db.commit()
    return row


def _business_date(value: date | None = None) -> str:
    current = value or now_ist().date()
    suffix = "th" if 10 < current.day % 100 < 14 else {1: "st", 2: "nd", 3: "rd"}.get(current.day % 10, "th")
    return f"{current.day}{suffix} {current.strftime('%B %Y')}"


PRIOR_WORKING_DAYS = 3
PRIOR_COLUMN_LABEL = "Total Pending 3 days ago"


def prior_working_day(from_date: date, days: int = PRIOR_WORKING_DAYS) -> date:
    """The date `days` working days (Monday-Saturday) before `from_date`;
    Sundays are never counted. From a Wednesday, 3 days back is Saturday."""
    current = from_date
    remaining = days
    while remaining:
        current -= timedelta(days=1)
        if current.weekday() != 6:
            remaining -= 1
    return current


def previous_pending(db: Session, on_date: date | None = None) -> tuple[date, dict[str, int] | None]:
    """(date, {location key: pending}) from the last complete successful check
    made on the working day 3 days before `on_date` (IST). The map is None when
    no check was stored that day, so callers can show N/A rather than guess."""
    target = prior_working_day(on_date or now_ist().date())
    day_start = datetime.combine(target, datetime.min.time(), tzinfo=IST)
    start_utc = day_start.astimezone(UTC).replace(tzinfo=None)
    end_utc = (day_start + timedelta(days=1)).astimezone(UTC).replace(tzinfo=None)
    candidates = (
        db.query(InvoiceBookingTrackerCheck)
        .filter(
            InvoiceBookingTrackerCheck.is_deleted.is_(False),
            InvoiceBookingTrackerCheck.status == "success",
            InvoiceBookingTrackerCheck.result_json.isnot(None),
            InvoiceBookingTrackerCheck.checked_at >= start_utc,
            InvoiceBookingTrackerCheck.checked_at < end_utc,
        )
        .order_by(InvoiceBookingTrackerCheck.checked_at.desc(), InvoiceBookingTrackerCheck.id.desc())
    )
    for candidate in candidates:
        try:
            parsed = json.loads(candidate.result_json or "")
        except (TypeError, ValueError):
            continue
        if isinstance(parsed, list) and parsed and all(
            isinstance(r, dict) and isinstance(r.get("pending"), int) and isinstance(r.get("location"), str)
            for r in parsed
        ):
            return target, {normalize_key(r["location"]): r["pending"] for r in parsed}
    return target, None


def _prior_for(row: dict[str, Any], previous: tuple[date, dict[str, int] | None] | None) -> int | None:
    if previous is None or previous[1] is None:
        return None
    return previous[1].get(normalize_key(str(row["location"])))


def _table_html(rows: list[dict[str, Any]], on_date: date | None = None, previous: tuple[date, dict[str, int] | None] | None = None) -> str:
    """Reproduce the original, proven manual tracker's exact look: a salmon
    title banner, white header row, black grid lines, "-" for zero, and a
    peach grand-total row - the same palette as the Excel workbook used to
    use. No explicit font-family is set so it inherits the mail client's
    default serif font, matching the reference exactly.

    With `previous` (see previous_pending) a "Total Pending 3 days ago (date)"
    column is added; "N/A" marks a location/day with no stored check."""
    current = on_date or now_ist().date()
    header_date = current.strftime("%d-%m-%Y")
    title = f"UF PENDING INVOICE BOOKING TRACKER AS ON {header_date}"
    cell = "padding:6px 10px;border:1px solid #000000;text-align:center;color:#000000"

    def prior_cell(row: dict[str, Any]) -> str:
        value = _prior_for(row, previous)
        return f"<td style='{cell}'>{'N/A' if value is None else (value or '-')}</td>"

    body = "".join(
        "<tr>"
        f"<td style='padding:6px 10px;border:1px solid #000000;color:#203864'>{html.escape(str(row['location']))}</td>"
        f"<td style='padding:6px 10px;border:1px solid #000000;color:#203864'>{html.escape(str(row['responsible_person']))}</td>"
        f"<td style='{cell}'>{row['pending'] or '-'}</td>"
        + (prior_cell(row) if previous is not None else "")
        + "</tr>"
        for row in rows
    )
    total = sum(int(row["pending"]) for row in rows)
    columns = 4 if previous is not None else 3
    prior_header = prior_total = ""
    if previous is not None:
        prior_header = f"<th style='padding:6px 10px;border:1px solid #000000;text-align:center'>{PRIOR_COLUMN_LABEL} ({previous[0].strftime('%d-%m-%Y')})</th>"
        prior_sum = "N/A" if previous[1] is None else sum(_prior_for(row, previous) or 0 for row in rows)
        prior_total = f"<td style='padding:6px 10px;border:1px solid #000000;text-align:center'>{prior_sum}</td>"
    return (
        "<table style='border-collapse:collapse;font-size:13px'>"
        f"<tr><td colspan='{columns}' style='padding:10px;border:1px solid #c98a5e;background:#F4B183;color:#000000;font-weight:bold;text-align:center'>{html.escape(title)}</td></tr>"
        "<tr style='background:#ffffff'>"
        "<th style='padding:6px 10px;border:1px solid #000000;text-align:left'>Locations</th>"
        "<th style='padding:6px 10px;border:1px solid #000000;text-align:left'>Responsible Person</th>"
        "<th style='padding:6px 10px;border:1px solid #000000;text-align:center'>Total Pending</th>"
        f"{prior_header}</tr>{body}"
        "<tr style='background:#FBE5D6;font-weight:bold'><td colspan='2' style='padding:6px 10px;border:1px solid #000000;text-align:center'>Grand Total</td>"
        f"<td style='padding:6px 10px;border:1px solid #000000;text-align:center'>{total}</td>{prior_total}</tr>"
        "</table>"
    )


def _signature_html(signature: str | None) -> str:
    if not signature or not signature.strip():
        return ""
    escaped = html.escape(signature.strip())
    lines = escaped.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return (
        '<p style="margin-top:24px;font-size:13px;color:#000000;line-height:1.6;">'
        + "<br>".join(lines)
        + "</p>"
    )


def render_templates(subject_template: str, body_template: str, rows: list[dict[str, Any]], on_date: date | None = None, signature: str | None = None, previous: tuple[date, dict[str, int] | None] | None = None) -> tuple[str, str]:
    values = {
        "date": _business_date(on_date),
        "total_pending": str(sum(int(row["pending"]) for row in rows)),
        "location_count": str(len(rows)),
        "tracker_table": _table_html(rows, on_date, previous),
    }
    subject = subject_template.format_map({**values, "tracker_table": ""})
    marker = "__TRACKER_TABLE__"
    escaped_body = html.escape(body_template.replace("{tracker_table}", marker)).replace("\n", "<br>\n")
    for key in ("date", "total_pending", "location_count"):
        escaped_body = escaped_body.replace("{" + key + "}", html.escape(values[key]))
    return subject, escaped_body.replace(marker, values["tracker_table"]) + _signature_html(signature)


STATUS_PENDING_FOR_APPROVAL = "pending for approval"
STATUS_SUBMITTED_TO_ACCOUNTS = "submitted to accounts"


def classify_statuses(statuses: list[str], locked: list[bool] | None = None) -> tuple[int, int, int]:
    """Count only the two DMS statuses the tracker reports on.

    A work queue carries many statuses (Booked, Rejected, On Hold, ...).
    Only "Pending for approval" and "Submitted to accounts" represent
    invoices genuinely awaiting action; every other status - including
    Booked - is intentionally excluded from both counts.

    A row DMS marks locked (the "bi-lock" icon - someone else currently has
    that record open) is excluded from both buckets regardless of its
    Accounting Status text, and counted separately instead. A locked row can
    genuinely show Pending for approval or Submitted to accounts while
    someone else is working on it; it is not safely actionable in that state,
    so it must never inflate what this tracker asks people to book.
    """
    pending_for_approval = submitted_to_accounts = locked_count = 0
    for index, status in enumerate(statuses):
        if locked is not None and index < len(locked) and locked[index]:
            locked_count += 1
            continue
        normalized = status.strip().casefold()
        if normalized == STATUS_PENDING_FOR_APPROVAL:
            pending_for_approval += 1
        elif normalized == STATUS_SUBMITTED_TO_ACCOUNTS:
            submitted_to_accounts += 1
    return pending_for_approval, submitted_to_accounts, locked_count


def _find_login_fields(page):
    password = page.locator("input[type=password]:visible").first
    if password.count() == 0:
        return None, None
    username = page.locator('input[type=email]:visible, input[name*="user" i]:visible, input[type=text]:visible').first
    return (username if username.count() else None), password


def _login(page, username: str, password: str, timeout_seconds: int) -> None:
    username_field = password_field = None
    detection_deadline = time.monotonic() + min(12, timeout_seconds)
    while time.monotonic() < detection_deadline:
        if "/console" in page.url.casefold():
            return
        username_field, password_field = _find_login_fields(page)
        if password_field is not None:
            break
        page.wait_for_timeout(250)
    if password_field is None:
        raise RuntimeError("The DMS login form did not become available")
    if username_field is None:
        raise RuntimeError("The DMS username field could not be detected")
    username_field.fill(username)
    password_field.fill(password)
    buttons = page.locator("button:visible, input[type=submit]:visible")
    clicked = False
    for index in range(buttons.count()):
        candidate = buttons.nth(index)
        label = ((candidate.inner_text() or candidate.get_attribute("value") or "").strip().casefold())
        if any(word in label for word in ("login", "log in", "sign in")):
            candidate.click()
            clicked = True
            break
    if not clicked:
        password_field.press("Enter")
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        page.wait_for_timeout(500)
        notices = page.locator(".alert:visible, .error:visible, .toast-message:visible").all_inner_texts()
        if any("same user name is already logged" in notice.casefold() for notice in notices):
            raise RuntimeError(
                f"{ACCOUNT_IN_USE_ERROR_PREFIX} The DMS portal reports that this username already has an active session."
            )
        if "/console" in page.url.casefold():
            return
        _, current_password = _find_login_fields(page)
        if current_password is None and "/login" not in page.url.casefold():
            return
    raise RuntimeError("DMS login timed out; verify the saved credentials or session")


def _signed_out(page, base: str) -> bool:
    """The DMS no longer knows this browser: opening its console lands on the sign-in form."""
    try:
        page.goto(urljoin(base, "/console"), wait_until="domcontentloaded", timeout=15_000)
    except Exception:
        return False
    if "/console" in page.url.casefold():
        _, password_field = _find_login_fields(page)
        return password_field is not None
    return True


def _logout(page) -> bool:
    """Release DMS's single-login server session before closing Chromium, and make sure it is released.

    The live portal keeps an account marked logged-in after a browser process merely closes, and then refuses
    every sign-in with the same ID for about 15 minutes. Its Logout link asks "Are you sure, you want to logout?"
    and only on Yes opens /logout, so a click on the link alone signs nothing out. This opens /logout itself,
    then checks that the console now asks for a sign-in; if not, it clicks Logout and answers Yes, and checks
    again. -> True only when the sign-out is confirmed. Best-effort: it must never replace the real result/error.
    """
    url = page.url or ""
    if not url.startswith("http"):
        return False
    base = urljoin(url, "/")
    try:
        page.goto(urljoin(base, "/logout"), wait_until="domcontentloaded", timeout=15_000)
    except Exception:
        pass
    if _signed_out(page, base):
        return True
    try:                                            # still signed in: the DMS's own Logout, answering Yes
        link = page.locator("a[href$='/logout']").first
        link.evaluate("a => a.click()")              # it sits in a closed menu: click it from the page itself
        page.get_by_role("button", name=re.compile(r"^\s*(yes|ok)\s*$", re.IGNORECASE)).first.click(timeout=5000)
        page.wait_for_load_state("domcontentloaded", timeout=15_000)
    except Exception:
        pass
    return _signed_out(page, base)


def _discover_queue_url(page, login_url: str, label: str, queue_key: str | None) -> str:
    console_url = urljoin(login_url, "/console")
    page.goto(console_url, wait_until="domcontentloaded", timeout=60_000)
    target = normalize_text(label)
    deadline = time.monotonic() + 15
    best_seen: str | None = None
    while True:
        links = page.locator("a[href]:visible")
        best: str | None = None
        for index in range(links.count()):
            link = links.nth(index)
            text = normalize_text(link.inner_text() or "")
            href = link.get_attribute("href") or ""
            if "workflowcases" not in href.casefold():
                continue
            href_key = (parse_qs(urlparse(href).query).get("Q") or parse_qs(urlparse(href).query).get("q") or [""])[0]
            if queue_key and href_key.casefold() == queue_key.casefold():
                return urljoin(page.url, href)
            if text == target:
                return urljoin(page.url, href)
            # DMS appends a live numeric badge to the link text, so an exact
            # text comparison is uncommon even for the right work queue.
            if target in text or text in target:
                best = best or urljoin(page.url, href)
        best_seen = best_seen or best
        # Angular may insert a similar queue before the exact configured one.
        # Keep polling for the stable Q key whenever one is available.
        if best and not queue_key:
            return best
        if time.monotonic() >= deadline:
            break
        page.wait_for_timeout(250)
    if best_seen:
        return best_seen
    if queue_key:
        return urljoin(login_url, f"/console/workflowcases?Q={quote(queue_key)}")
    raise RuntimeError(f"The DMS work queue '{label}' could not be found")


def _find_status_table(page):
    """Locate the results grid and its Accounting Status column.

    DMS's work-queue table carries two distinct status-like columns: a
    generic "Status" (a coarse Approved/Booked workflow stage) and
    "Accounting Status" (the finer-grained Pending for Approval / Submitted
    to Accounts / Booked / Rejected state the tracker reports on). Only the
    latter carries the values the tracker classifies.
    """
    tables = page.locator("table:visible")
    for index in range(tables.count()):
        table = tables.nth(index)
        headers = [normalize_text(value) for value in table.locator("thead th").all_inner_texts()]
        if "accounting status" in headers:
            return table, headers.index("accounting status")
    return None


def _queue_has_no_results(page) -> bool:
    try:
        body_text = page.locator("body").inner_text(timeout=1000)
    except Exception:
        return False
    return re.search(r"\b0\s+workflow\s+cases?\s+found\b", body_text, re.IGNORECASE) is not None


def _status_table(page, timeout_seconds: float = 30):
    """Wait for DMS's asynchronously rendered DataTables result grid.

    The workflow-cases route returns its page shell before Angular/DataTables
    inserts the table header. A fixed post-navigation delay is inherently
    racy: the live portal frequently needs several seconds under load. Poll for
    the structural readiness condition we actually require instead.
    """
    deadline = time.monotonic() + max(0, timeout_seconds)
    while True:
        found = _find_status_table(page)
        if found is not None:
            return found
        if _queue_has_no_results(page):
            return None
        if time.monotonic() >= deadline:
            break
        page.wait_for_timeout(250)
    raise RuntimeError("The DMS results table does not contain a visible Accounting Status column")


def _maximize_page_size(page) -> bool:
    """Use DMS's largest finite page size to reduce portal requests and load."""
    selectors = page.locator(".dataTables_length select:visible, select[name$='_length']:visible")
    if selectors.count() == 0:
        return False
    select = selectors.first
    choices: list[tuple[int, str]] = []
    options = select.locator("option")
    for index in range(options.count()):
        option = options.nth(index)
        raw = (option.get_attribute("value") or option.inner_text() or "").strip()
        try:
            numeric = int(raw)
        except ValueError:
            continue
        if numeric > 0:
            choices.append((numeric, raw))
    if not choices:
        return False
    _, value = max(choices)
    if (select.input_value() or "").strip() == value:
        return False
    select.select_option(value=value)
    deadline = time.monotonic() + 20
    while True:
        info = page.locator(".dataTables_info:visible, [id$=_info]:visible")
        if info.count():
            match = re.search(
                r"showing\s+(\d+)\s+to\s+([\d,]+)\s+of\s+([\d,]+)\s+entries",
                info.first.inner_text(),
                re.IGNORECASE,
            )
            if match:
                start, end, total = (int(part.replace(",", "")) for part in match.groups())
                expected = min(int(value), total)
                found = _find_status_table(page)
                visible_rows = found[0].locator("tbody tr:visible").count() if found else 0
                if start == 1 and end == expected and visible_rows == expected:
                    return True
        if time.monotonic() >= deadline:
            raise RuntimeError("DMS did not finish applying the larger results page size")
        page.wait_for_timeout(250)


def _scan_queue(page, queue_url: str, heartbeat=None) -> tuple[int, int, int, int, int]:
    page.goto(queue_url, wait_until="domcontentloaded", timeout=60_000)
    statuses: list[str] = []
    locked: list[bool] = []
    pages = 0
    seen: set[str] = set()
    expected_total: int | None = None
    status_table = _status_table(page)
    if status_table is None:
        return 0, 0, 0, 0, 1
    if _maximize_page_size(page):
        status_table = _status_table(page)
    while True:
        if heartbeat:
            heartbeat()
        status_table = status_table or _status_table(page)
        if status_table is None:
            return 0, 0, 0, 0, 1
        table, status_index = status_table
        rows = table.locator("tbody tr:visible")
        page_rows: list[list[str]] = []
        page_locked: list[bool] = []
        for index in range(rows.count()):
            row = rows.nth(index)
            cells = row.locator("td").all_inner_texts()
            if cells and status_index < len(cells) and not (len(cells) == 1 and "no data" in cells[0].casefold()):
                page_rows.append(cells)
                page_locked.append(row.locator("i.bi-lock").count() > 0)
        fingerprint = json.dumps(page_rows, ensure_ascii=False)
        if fingerprint in seen:
            raise RuntimeError("DMS pagination repeated a page before reaching the final page")
        seen.add(fingerprint)
        pages += 1
        statuses.extend(cells[status_index] for cells in page_rows)
        locked.extend(page_locked)

        info = page.locator(".dataTables_info:visible, [id$=_info]:visible")
        if info.count():
            match = re.search(r"of\s+([\d,]+)\s+entries", info.first.inner_text(), re.IGNORECASE)
            if match:
                expected_total = int(match.group(1).replace(",", ""))

        next_buttons = page.locator("a.paginate_button.next:visible, button:has-text('Next'):visible, a:has-text('Next'):visible")
        next_button = next_buttons.first if next_buttons.count() else None
        disabled = next_button is None
        if next_button is not None:
            classes = (next_button.get_attribute("class") or "").casefold()
            aria_disabled = (next_button.get_attribute("aria-disabled") or "").casefold()
            disabled = "disabled" in classes or aria_disabled == "true"
        if disabled:
            break
        previous = fingerprint
        status_table = None
        next_button.click()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            page.wait_for_timeout(250)
            try:
                status_table = _status_table(page, timeout_seconds=0)
                if status_table is None:
                    continue
                candidate, _ = status_table
                candidate_rows = [candidate.locator("tbody tr:visible").nth(i).locator("td").all_inner_texts() for i in range(candidate.locator("tbody tr:visible").count())]
                if json.dumps(candidate_rows, ensure_ascii=False) != previous:
                    break
            except Exception:
                pass
        else:
            raise RuntimeError("DMS did not load the next results page")
        if pages >= 10_000:
            raise RuntimeError("DMS pagination exceeded the safety limit")
    if expected_total is not None and len(statuses) != expected_total:
        raise RuntimeError(f"DMS pagination was incomplete: scanned {len(statuses)} of {expected_total} records")
    pending_for_approval, submitted_to_accounts, locked_count = classify_statuses(statuses, locked)
    return pending_for_approval, submitted_to_accounts, locked_count, len(statuses), pages


def fetch_tracker(snapshot: dict[str, Any], mappings: list[dict[str, Any]], heartbeat=None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from app.jobs import JobCancelled

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("Playwright is not installed on the server") from exc
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = None
        try:
            context = browser.new_context(viewport={"width": 1440, "height": 1000}, storage_state=snapshot.get("saved_session"))
            page = context.new_page()
            page.goto(snapshot["login_url"], wait_until="domcontentloaded", timeout=60_000)
            _login(page, snapshot["username"], snapshot["password"], snapshot["login_timeout_seconds"])
            results = []
            for mapping in mappings:
                if heartbeat:
                    heartbeat()
                try:
                    queue_url = _discover_queue_url(page, snapshot["login_url"], mapping["queue_label"], mapping.get("queue_key"))
                    pending_for_approval, submitted_to_accounts, locked, records, pages = _scan_queue(page, queue_url, heartbeat=heartbeat)
                except JobCancelled:
                    raise
                except Exception as exc:
                    raise RuntimeError(f"{mapping['location']}: {exc}") from exc
                results.append({
                    **mapping,
                    "pending_for_approval": pending_for_approval,
                    "submitted_to_accounts": submitted_to_accounts,
                    "locked": locked,
                    "pending": pending_for_approval + submitted_to_accounts,
                    "records_scanned": records,
                    "pages_scanned": pages,
                })
            # A saved login is useful only to enter this run. Explicit logout
            # is required so the 08:00 automation never blocks the employee
            # who uses the same DMS ID after arriving at the office.
            return results, context.storage_state()
        finally:
            if context is not None:
                for current_page in reversed(context.pages):
                    if _logout(current_page):
                        break
            browser.close()


def fetch_tracker_with_retries(snapshot: dict[str, Any], mappings: list[dict[str, Any]], progress_cb=None, heartbeat=None):
    from app.jobs import JobCancelled

    last_error: Exception | None = None
    for attempt in range(1, CHECK_MAX_ATTEMPTS + 1):
        if progress_cb:
            progress_cb(0.05 + ((attempt - 1) * 0.12), f"Checking every DMS page (attempt {attempt} of {CHECK_MAX_ATTEMPTS})")
        if heartbeat:
            heartbeat()
        current = dict(snapshot)
        if attempt > 1:
            current["saved_session"] = None
        try:
            rows, session = fetch_tracker(current, mappings, heartbeat=heartbeat)
            return rows, session, attempt
        except JobCancelled:
            raise  # the user stopped the check: not a portal failure, so no further attempt
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            logger.warning("Invoice tracker portal attempt %s/%s failed: %s", attempt, CHECK_MAX_ATTEMPTS, str(exc)[:500])
    raise RuntimeError(f"DMS tracker check failed after {CHECK_MAX_ATTEMPTS} attempts. Last error: {last_error}") from last_error


def system_sender(db: Session) -> dict:
    """The DMS tracker mail always goes from the system email (no-reply@rdc.in): {configured, email,
    app_password, problem}."""
    from app.services import scheduled_report_mail as mail    # imported here: that module is heavy

    return mail.resolve_sender(db, None)


def _deliver_notification(notification_id: int) -> dict[str, Any]:
    """Send the daily tracker mail. The rendered HTML table in the body is
    the sole deliverable - no Excel attachment is generated or sent."""
    db = SessionLocal()
    try:
        notification = db.query(InvoiceBookingTrackerNotification).filter_by(id=notification_id).with_for_update().first()
        if notification is None or notification.is_deleted or notification.status not in {"pending", "failed"}:
            return {"id": notification_id, "status": "skipped"}
        settings = get_or_create_settings(db)
        notification.status = "sending"
        notification.attempted_at = _utcnow()
        notification.error_message = None
        db.commit()
        sender = system_sender(db)
        if not sender["configured"]:
            raise RuntimeError(sender["problem"] or "The system email is not set up yet")
        send_mail(
            from_email=sender["email"],
            app_password=sender["app_password"],
            to_addresses=parse_recipients(notification.to_recipients),
            cc_addresses=parse_recipients(notification.cc_recipients),
            subject=notification.subject,
            html_body=notification.body,
            attachments=[],
        )
        notification = db.query(InvoiceBookingTrackerNotification).filter_by(id=notification_id).one()
        notification.status = "sent"
        notification.sent_at = _utcnow()
        if notification.notification_key.startswith("scheduled:"):
            # only the day's scheduled mail counts as "sent today"; a mail sent by hand does not
            settings = get_or_create_settings(db)
            settings.last_scheduled_sent_date = now_ist().date()
        db.commit()
        audit_middleware.log_event("invoice_booking_tracker.notification.sent", details={"notification_id": notification_id})
        return {"id": notification_id, "status": "sent"}
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        notification = db.query(InvoiceBookingTrackerNotification).filter_by(id=notification_id).first()
        if notification:
            notification.status = "failed"
            notification.error_message = str(exc)[:2000]
            db.commit()
        audit_middleware.log_event("invoice_booking_tracker.notification.failed", details={"notification_id": notification_id, "error": type(exc).__name__})
        return {"id": notification_id, "status": "failed", "message": str(exc)}
    finally:
        db.close()


MANUAL_SUBJECT_MAX = 300


def render_manual_mail(db: Session, settings: InvoiceBookingTrackerSettings, check: InvoiceBookingTrackerCheck,
                       rows: list[dict[str, Any]]) -> tuple[str, str]:
    """The tracker mail for a stored check, dated the day that check was made."""
    from app.regional import to_ist

    on_date = to_ist(check.checked_at).date()
    return render_templates(
        settings.subject_template, settings.body_template, rows, on_date, settings.signature,
        previous_pending(db, on_date),
    )


def send_manual_mail(db: Session, check: InvoiceBookingTrackerCheck, rows: list[dict[str, Any]],
                     to: list[str], cc: list[str], subject: str) -> dict[str, Any]:
    """Send the tracker mail for a stored check to the given people. Recorded in the notification history like
    the scheduled mail, but it never counts as the day's scheduled mail."""
    subject = (subject or "").strip()
    if not to:
        raise ValueError("Add at least one recipient in To")
    if not subject or len(subject) > MANUAL_SUBJECT_MAX or "\n" in subject or "\r" in subject:
        raise ValueError("The subject must be one line of 1 to 300 characters")
    settings = get_or_create_settings(db)
    sender = system_sender(db)
    if not sender["configured"]:
        raise ValueError(sender["problem"] or "The system email is not set up yet")
    _, body = render_manual_mail(db, settings, check, rows)
    from app.regional import to_ist

    on_date = to_ist(check.checked_at)
    row =InvoiceBookingTrackerNotification(
        notification_key=f"manual:{uuid.uuid4().hex}",
        check_id=check.id,
        subject=subject,
        body=body,
        to_recipients=json.dumps(to),
        cc_recipients=json.dumps(cc),
        result_json=json.dumps(rows, ensure_ascii=False),
        attachment_filename=f"Ultrafine Pending Invoice Booking Tracker as on {on_date.strftime('%d.%m.%Y')}.xlsx",
        status="pending",
    )
    db.add(row)
    db.commit()
    return _deliver_notification(row.id)


_LOCK_HEARTBEAT_WINDOW_SECONDS = 240


def _release_lock(token: str) -> None:
    db = SessionLocal()
    try:
        row = get_or_create_settings(db)
        if row.check_lock_token == token:
            row.check_lock_token = None
            row.check_lock_expires_at = None
            db.commit()
    finally:
        db.close()


def _renew_lock(token: str) -> None:
    """Keep a running check's lock alive in short renewals instead of one
    long upfront reservation.

    A worker process can die outright mid-scan (crash, OOM, service
    restart) - nothing can run its `finally` cleanup at that point, DMS
    session logout included. Reserving the lock for the whole worst-case
    run duration up front (as this used to) meant a dead process left
    every other check "skipped" for up to ~72 minutes with no real work
    behind it, and no visible reason. Renewing little and often shrinks
    that orphaned window to ~4 minutes regardless of total run length.
    """
    db = SessionLocal()
    try:
        row = get_or_create_settings(db)
        if row.check_lock_token == token:
            row.check_lock_expires_at = _utcnow() + timedelta(seconds=_LOCK_HEARTBEAT_WINDOW_SECONDS)
            db.commit()
    finally:
        db.close()


def run_check_job(trigger: str = "scheduled", progress_cb=None) -> dict[str, Any]:
    from app.jobs import JobCancelled, cancel_requested

    started = time.monotonic()
    token = str(uuid.uuid4())
    db = SessionLocal()
    try:
        settings = db.query(InvoiceBookingTrackerSettings).filter_by(id=1).with_for_update().first()
        if settings is None:
            seed_settings(db)
            settings = db.query(InvoiceBookingTrackerSettings).filter_by(id=1).with_for_update().one()
        now = _utcnow()
        if settings.check_lock_token and settings.check_lock_expires_at and settings.check_lock_expires_at > now:
            skip_message = (
                "A tracker check is already running (started by you or the daily schedule). "
                "This is this application's own progress lock, not a DMS account conflict - "
                "please wait a few minutes for it to finish, then try again."
            )
            db.add(InvoiceBookingTrackerCheck(trigger=trigger, status="skipped", error_message=skip_message, checked_at=now, duration_seconds=round(time.monotonic() - started, 3)))
            db.commit()
            return {"skipped": True, "message": skip_message}
        username = (settings.username or "").strip()
        password = security.decrypt(settings.password_encrypted or "")
        if not username or not password:
            from app.jobs import JobUserError
            raise JobUserError("Configure the DMS username and password before checking the tracker")
        try:
            saved_session = json.loads(security.decrypt(settings.session_state_encrypted or "")) if settings.session_state_encrypted else None
        except (TypeError, ValueError):
            saved_session = None
        mappings = [{"id": row.id, "location": row.location, "responsible_person": row.responsible_person, "queue_label": row.queue_label, "queue_key": row.queue_key} for row in db.query(InvoiceBookingTrackerMapping).filter(InvoiceBookingTrackerMapping.is_deleted.is_(False), InvoiceBookingTrackerMapping.is_active.is_(True)).order_by(InvoiceBookingTrackerMapping.sort_order, InvoiceBookingTrackerMapping.id).all()]
        if not mappings:
            from app.jobs import JobUserError
            raise JobUserError("Configure at least one active tracker mapping before checking DMS")
        snapshot = {"login_url": settings.login_url, "username": username, "password": password, "saved_session": saved_session, "login_timeout_seconds": settings.login_timeout_seconds}
        settings.check_lock_token = token
        settings.check_lock_expires_at = now + timedelta(seconds=max(_LOCK_HEARTBEAT_WINDOW_SECONDS, settings.login_timeout_seconds + 60))
        db.commit()
    finally:
        db.close()

    def keep_alive() -> None:
        # Called between DMS queues and pages: stop there after a Cancel (the browser still signs out).
        if cancel_requested():
            raise JobCancelled("Job cancelled by user")
        _renew_lock(token)

    try:
        rows, session, attempts = fetch_tracker_with_retries(snapshot, mappings, progress_cb, heartbeat=keep_alive)
        total_pending = sum(row["pending"] for row in rows)
        total_records = sum(row["records_scanned"] for row in rows)
        total_pages = sum(row["pages_scanned"] for row in rows)
        db = SessionLocal()
        try:
            settings = db.query(InvoiceBookingTrackerSettings).filter_by(id=1).with_for_update().one()
            check = InvoiceBookingTrackerCheck(trigger=trigger, status="success", total_pending=total_pending, total_records_scanned=total_records, total_pages_scanned=total_pages, result_json=json.dumps(rows, ensure_ascii=False), checked_at=_utcnow(), duration_seconds=round(time.monotonic() - started, 3))
            db.add(check)
            db.flush()
            # fetch_tracker explicitly logs out to release DMS's single-login
            # session, so its captured pre-logout state must not be reused.
            settings.session_state_encrypted = None
            settings.last_total_pending = total_pending
            settings.last_checked_at = check.checked_at
            settings.last_check_status = "success"
            settings.last_error = None
            settings.updated_at = _utcnow()
            notification_id = None
            # Dev mode: the day's tracker mail is neither made nor sent.
            if trigger == "scheduled" and settings.scheduled_email_enabled and not dev_mode.is_on():
                today = now_ist().date()
                key = f"scheduled:{today.isoformat()}"
                notification = db.query(InvoiceBookingTrackerNotification).filter_by(notification_key=key).first()
                previous = previous_pending(db, today)
                subject, body = render_templates(settings.subject_template, settings.body_template, rows, today, settings.signature, previous)
                filename = f"Ultrafine Pending Invoice Booking Tracker as on {today.strftime('%d.%m.%Y')}.xlsx"
                if notification is None:
                    notification = InvoiceBookingTrackerNotification(notification_key=key, check_id=check.id, subject=subject, body=body, to_recipients=settings.mail_to or "[]", cc_recipients=settings.mail_cc or "[]", result_json=json.dumps(rows, ensure_ascii=False), attachment_filename=filename, status="pending")
                    db.add(notification)
                    db.flush()
                elif notification.status == "failed":
                    notification.check_id = check.id
                    notification.subject = subject
                    notification.body = body
                    notification.to_recipients = settings.mail_to or "[]"
                    notification.cc_recipients = settings.mail_cc or "[]"
                    notification.result_json = json.dumps(rows, ensure_ascii=False)
                    notification.attachment_filename = filename
                    notification.status = "pending"
                    notification.error_message = None
                notification_id = notification.id
            db.commit()
            check_id = check.id
        finally:
            db.close()
        delivery = _deliver_notification(notification_id) if notification_id else None
        if progress_cb:
            progress_cb(1.0, "Every configured DMS page has been checked")
        audit_middleware.log_event("invoice_booking_tracker.checked", details={"trigger": trigger, "check_id": check_id, "attempts": attempts, "total_pending": total_pending})
        return {"check_id": check_id, "total_pending": total_pending, "total_records_scanned": total_records, "total_pages_scanned": total_pages, "rows": rows, "attempts": attempts, "notification": delivery}
    except JobCancelled:
        # Nothing is recorded: the last real result stays. The lock is still released below.
        audit_middleware.log_event("invoice_booking_tracker.cancelled", details={"trigger": trigger})
        raise
    except Exception as exc:
        logger.exception("Invoice Booking Tracker check failed")
        db = SessionLocal()
        try:
            settings = get_or_create_settings(db)
            check = InvoiceBookingTrackerCheck(trigger=trigger, status="error", error_message=str(exc)[:2000], checked_at=_utcnow(), duration_seconds=round(time.monotonic() - started, 3))
            db.add(check)
            settings.last_checked_at = check.checked_at
            settings.last_check_status = "error"
            settings.last_error = str(exc)[:2000]
            # A failed browser run may have invalidated or logged out an
            # imported state; never keep retrying a known-stale session.
            settings.session_state_encrypted = None
            settings.updated_at = _utcnow()
            db.commit()
        finally:
            db.close()
        audit_middleware.log_event("invoice_booking_tracker.failed", details={"trigger": trigger, "error": type(exc).__name__})
        from app.jobs import JobUserError
        raise JobUserError(str(exc)) from exc
    finally:
        _release_lock(token)


def enqueue_due_check() -> str | None:
    db = SessionLocal()
    try:
        if not app_switch.is_active(db, "invoice-booking-tracker"):
            return None
        settings = db.query(InvoiceBookingTrackerSettings).filter(InvoiceBookingTrackerSettings.id == 1, InvoiceBookingTrackerSettings.is_deleted.is_(False)).with_for_update().first()
        if settings is None or not settings.enabled or not settings.scheduled_email_enabled or not settings.username or not settings.password_encrypted:
            return None
        current = now_ist()
        if current.strftime("%H:%M") < settings.scheduled_email_time or settings.last_scheduled_attempt_date == current.date():
            return None
        settings.last_scheduled_attempt_date = current.date()
        db.commit()
    finally:
        db.close()
    from app.jobs import submit_job
    return submit_job(run_check_job, "scheduled", owner_id=0, cancel_on_disconnect=False)
