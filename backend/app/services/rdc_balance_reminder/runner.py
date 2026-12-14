"""One run of the Customer Balance Reminder: prepare (read the ERP and work everything out), then draw the
statements and send.

``prepare`` keeps what it read in the run's own folder (run.json.gz). The preview, the PDFs, the Excel file and the
mails are all made from that one copy, so what is sent is exactly what was checked.
"""

from __future__ import annotations

import datetime as _dt
import gzip
import json
import logging
import re
import smtplib
import threading
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from app.config import SCRATCH_DIR
from app.jobs import JobUserError
from app.services import mailer_shared
from app.services.rdc_balance_reminder import build, directory, erp, render, workbook

logger = logging.getLogger(__name__)

APP_KEY = "rdc-balance-reminder"
RUN_PREFIX = "balance-reminder-"      # app/scheduler.py keeps these for a day, so a preview can be sent later
# Gmail takes a 25 MB message and attachments grow by about a third when encoded
MAIL_LIMIT_BYTES = 17 * 1024 * 1024
SEND_AT_ONCE = 4
MAX_CUSTOMERS = 3000
# a test run goes to the testers' own inboxes: enough to check the layouts, never a flood
MAX_TEST_MAILS = 10


def new_run_dir() -> Path:
    path = SCRATCH_DIR / f"{RUN_PREFIX}{uuid.uuid4()}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def run_dir(name: str) -> Path:
    """The folder of an earlier run. Gone after a day: the preview then has to be made again."""
    path = SCRATCH_DIR / Path(name).name
    if not path.name.startswith(RUN_PREFIX) or not (path / "run.json.gz").is_file():
        raise JobUserError("This preview has expired. Build the preview again.")
    return path


def load(folder: Path) -> dict:
    with gzip.open(folder / "run.json.gz", "rt", encoding="utf-8") as handle:
        return json.load(handle)


def as_on_of(data: dict) -> _dt.date:
    return _dt.date.fromisoformat(data["as_on"])


def excel_name(as_on: _dt.date) -> str:
    return f"Customer Balance Reminder {as_on:%d-%m-%Y}.xlsx"


def _summary(group: dict) -> dict:
    t = group["totals"]
    return {
        "id": group["id"], "name": group["name"], "group": group["group"], "subject": group["subject"],
        "customers": t["customers"], "codes": [c["code"] for c in group["customers"]],
        "os": t["os"], "unapplied": t["unapplied"], "net_os": t["net_os"], "overdue": t["overdue"],
        "invoices": t["invoices"], "receipts": t["receipts"], "oldest_overdue_days": t["oldest_overdue_days"],
        "to": group["to"], "cc": group["cc"], "warnings": group["warnings"], "owes": group["owes"],
        "selected": group["selected"],
    }


def prepare(request: dict, folder: Path, signature: str, today: _dt.date, progress=None, cancel_event=None) -> dict:
    """Read the ERP for the picked customers and work out every reminder."""
    def step(fraction: float, label: str) -> None:
        if progress:
            progress(fraction, label)

    as_on = _dt.date.fromisoformat(request["as_on"])
    if as_on > today:
        raise JobUserError("The as-on date cannot be in the future.")
    step(0.02, "Reading the ERP customer list...")
    directory.ensure_loaded()
    chosen, problems = build.resolve_selection(request["selection"], directory.customer, directory.group_members)
    if not chosen:
        raise JobUserError(" ".join(problems) or "Pick at least one customer or group.")
    if len(chosen) > MAX_CUSTOMERS:
        raise JobUserError(f"{len(chosen):,} customers are picked. One run takes up to {MAX_CUSTOMERS:,}.")

    customers = [c.customer for c in chosen]
    data = erp.fetch([c.account_id for c in customers], [c.salesperson for c in customers], as_on, today,
                     cancel_event, progress)
    step(0.66, "Working out the ageing...")
    result = build.build_groups(chosen, data, as_on, build.split_emails(request.get("fixed_cc", "")),
                                per_customer_mail=request.get("split") == "customer")
    for group in result["groups"]:
        group["subject"] = render.subject_for(group, as_on)

    stored = {"as_on": as_on.isoformat(), "attach": request.get("attach") or "both", "signature": signature,
              "groups": result["groups"], "no_dues": result["no_dues"]}
    with gzip.open(folder / "run.json.gz", "wt", encoding="utf-8", compresslevel=3) as handle:
        json.dump(stored, handle)
    step(0.8, "Writing the Excel file...")
    workbook.write(folder / excel_name(as_on), result["groups"], result["no_dues"], as_on)
    step(0.97, "Preview ready")

    groups = result["groups"]
    return {
        "status": "preview", "run": folder.name, "as_on": as_on.isoformat(), "attach": stored["attach"],
        "groups": [_summary(g) for g in groups],
        "no_dues": result["no_dues"], "problems": problems, "fixed_cc_rejected": result["fixed_cc_rejected"],
        "excel": excel_name(as_on),
        "totals": {
            "mails": len(groups), "customers": sum(g["totals"]["customers"] for g in groups),
            **{k: round(sum(g["totals"][k] for g in groups), 2) for k in ("os", "unapplied", "net_os", "overdue")},
        },
    }


# ── statements ───────────────────────────────────────────────────────────────────────────────────────────────────

def safe_name(text: str, limit: int = 80) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(text))
    return " ".join(cleaned.split())[:limit].rstrip(". ") or "Statement"


def _group_file(folder: Path, group: dict, as_on: _dt.date) -> Path:
    # one customer's statement is named by its code too: two customers can have the very same name
    if len(group["customers"]) == 1:
        return _customer_file(folder, group, group["customers"][0], as_on)
    return folder / "pdf" / str(group["id"]) / (
        f"{safe_name(group['name'])} - Statement of Account as on {as_on:%d-%m-%Y}.pdf")


def _customer_file(folder: Path, group: dict, customer: dict, as_on: _dt.date) -> Path:
    return folder / "pdf" / str(group["id"]) / (
        f"{safe_name(customer['code'], 20)} - {safe_name(customer['name'], 60)} - Statement as on {as_on:%d-%m-%Y}.pdf")


def statements(folder: Path, data: dict, groups: list[dict], per_customer: bool, progress=None) -> dict[int, list[Path]]:
    """The PDFs of these groups (the group statement first, then one per customer when asked and the group has
    more than one). A statement already drawn for this run is used again."""
    as_on = as_on_of(data)
    logo = render.logo_data_uri()
    when = render.nice_date(as_on)
    files: dict[int, list[Path]] = {}
    jobs = []
    for group in groups:
        wanted = [(group, _group_file(folder, group, as_on))]
        if per_customer and len(group["customers"]) > 1:
            for customer in group["customers"]:
                one = {**group, "name": customer["name"], "customers": [customer],
                       "totals": build._totals([customer])}
                wanted.append((one, _customer_file(folder, group, customer, as_on)))
        files[group["id"]] = [path for _, path in wanted]
        for view, path in wanted:
            if not path.is_file():
                path.parent.mkdir(parents=True, exist_ok=True)
                jobs.append((render.statement_html(view, as_on, logo), path, when))
    render.render_pdfs(jobs, progress)
    return files


def attachments_for(paths: list[Path], limit: int = MAIL_LIMIT_BYTES) -> tuple[list[Path], str]:
    """What one mail can carry of these statements (the group statement is first): everything; else the group
    statement alone (it holds every item); else that statement zipped. Returns (files, note)."""
    if sum(p.stat().st_size for p in paths) <= limit:
        return paths, ""
    whole = paths[0]
    if whole.stat().st_size <= limit:
        return [whole], "Too big for one mail with every customer's PDF: the group statement (every item) was attached."
    packed = whole.with_suffix(".zip")
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        archive.write(whole, whole.name)
    if packed.stat().st_size <= limit:
        return [packed], "The group statement is large, so it was attached zipped."
    raise JobUserError(f"{whole.stem} is too big to e-mail. Send this group as one mail per customer.")


def bundle(folder: Path, data: dict, group_ids: list[int], progress=None) -> str:
    """A zip of the Excel file and the statements of these groups. Returns its file name."""
    groups = [g for g in data["groups"] if not group_ids or g["id"] in set(group_ids)]
    if not groups:
        raise JobUserError("Pick at least one reminder.")
    as_on = as_on_of(data)

    def drawn(done: int, total: int) -> None:
        if progress:
            progress(0.05 + 0.85 * done / total, f"Drawn {done} of {total} statements...")

    files = statements(folder, data, groups, data["attach"] == "both", drawn)
    if progress:
        progress(0.92, "Packing the zip...")
    target = folder / f"Customer statements as on {as_on:%d-%m-%Y}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        excel = folder / excel_name(as_on)
        if excel.is_file() and not group_ids:
            archive.write(excel, excel.name)
        for group in groups:
            paths = files[group["id"]]
            prefix = f"{safe_name(group['name'], 60)}/" if len(paths) > 1 else ""
            for path in paths:
                archive.write(path, prefix + path.name)
    return target.name


# ── sending ──────────────────────────────────────────────────────────────────────────────────────────────────────

def check_recipients(data: dict, selections: list[dict]) -> list[dict]:
    """The (group, to, cc) to send, from what the screen asks for. Raises ValueError with a message for the screen:
    nothing is sent when any address is wrong."""
    by_id = {g["id"]: g for g in data["groups"]}
    wanted, problems, seen = [], [], set()
    for selection in selections:
        group = by_id.get(selection.get("id"))
        if group is None:
            raise ValueError("The list has changed. Build the preview again.")
        if group["id"] in seen:
            continue
        seen.add(group["id"])
        to, to_bad = build.tidy_emails(selection.get("to", group["to"]))
        cc, cc_bad = build.tidy_emails(selection.get("cc", group["cc"]), drop=set(to))
        if to_bad or cc_bad:
            problems.append(f"{group['name']}: {', '.join(to_bad + cc_bad)} is not a valid e-mail address.")
        elif not to:
            problems.append(f"{group['name']}: there is no To address.")
        else:
            wanted.append({"group": group, "to": to, "cc": cc})
    if problems:
        raise ValueError(" ".join(problems[:8]) + (" ..." if len(problems) > 8 else ""))
    if not wanted:
        raise ValueError("Tick at least one reminder.")
    return wanted


def check_test_recipients(data: dict, selections: list[dict], test: dict) -> list[dict]:
    """The (group, to, cc) of a test run: every reminder goes to the typed test addresses. The customer's and the
    salesperson's addresses are not read at all, so a group with no address can be tested too."""
    to, to_bad = build.tidy_emails(test.get("to", []))
    cc, cc_bad = build.tidy_emails(test.get("cc", []), drop=set(to))
    if to_bad or cc_bad:
        raise ValueError(f"{', '.join(to_bad + cc_bad)} is not a valid e-mail address.")
    if not to:
        raise ValueError("Type a To address for the test.")
    by_id = {g["id"]: g for g in data["groups"]}
    ids = list(dict.fromkeys(selection.get("id") for selection in selections))
    if any(number not in by_id for number in ids):
        raise ValueError("The list has changed. Build the preview again.")
    if not ids:
        raise ValueError("Tick at least one reminder.")
    if len(ids) > MAX_TEST_MAILS:
        raise ValueError(f"A test takes up to {MAX_TEST_MAILS} reminders. Tick fewer.")
    return [{"group": by_id[number], "to": to, "cc": cc} for number in ids]


def send(folder: Path, data: dict, selections: list[dict], sender: dict, progress=None,
         test: dict | None = None) -> list[dict]:
    """Draw the statements, then send each reminder. With ``test`` ({"to": [...], "cc": [...]}) every mail goes to
    those addresses only, marked [TEST], and no customer or salesperson is written to."""
    testing = test is not None
    wanted = check_test_recipients(data, selections, test) if testing else check_recipients(data, selections)
    as_on = as_on_of(data)

    def drawn(done: int, total: int) -> None:
        if progress:
            progress(0.02 + 0.5 * done / total, f"Drawn {done} of {total} statements...")

    # every statement is drawn before the first mail goes, so a drawing problem stops the run with nothing sent
    files = statements(folder, data, [w["group"] for w in wanted], data["attach"] == "both", drawn)
    stop = threading.Event()      # a refused sign-in: trying the rest would only get the account locked

    def one(entry: dict) -> dict:
        group = entry["group"]
        to, cc = entry["to"], entry["cc"]
        code = group["customers"][0]["code"] if len(group["customers"]) == 1 else ""
        row = {"id": group["id"], "name": group["name"], "code": code, "to": to, "cc": cc, "net_os": group["totals"]["net_os"],
               "status": "skipped", "detail": "", "attachments": 0}
        if stop.is_set():
            row["detail"] = "Not tried: the mail server refused the sign-in."
            return row
        try:
            attach, note = attachments_for(files[group["id"]])
            subject = ("[TEST] " if testing else "") + group["subject"]
            mailer_shared.send_mail(sender["email"], sender["app_password"], to, cc, subject,
                                    render.mail_html(group, as_on, data.get("signature", "")),
                                    [str(p) for p in attach])
            row.update(status="sent", detail=note or "Sent", attachments=len(attach))
        except smtplib.SMTPAuthenticationError:
            stop.set()
            row.update(status="failed", detail="The mail server refused the sign-in. Check the app password in Settings.")
        except JobUserError as exc:
            row.update(status="failed", detail=str(exc))
        except Exception as exc:  # noqa: BLE001 - one mail's failure must not stop the others
            logger.exception("Could not send the balance reminder %s", group["id"])
            row.update(status="failed", detail=str(exc)[:300])
        return row

    report = []
    with ThreadPoolExecutor(max_workers=SEND_AT_ONCE) as pool:
        futures = [pool.submit(one, entry) for entry in wanted]
        for number, future in enumerate(as_completed(futures), start=1):
            report.append(future.result())
            if progress:
                progress(0.52 + 0.47 * number / len(wanted), f"Sent {number} of {len(wanted)} mails...")
    order = {w["group"]["id"]: i for i, w in enumerate(wanted)}
    return sorted(report, key=lambda r: order[r["id"]])
