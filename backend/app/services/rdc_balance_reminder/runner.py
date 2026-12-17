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
from app.services.rdc_balance_reminder import build, directory, erp, ledger, letter, render, workbook

logger = logging.getLogger(__name__)

APP_KEY = "rdc-balance-reminder"
RUN_PREFIX = "balance-reminder-"      # app/scheduler.py keeps these for a day, so a preview can be sent later
# Gmail takes a 25 MB message and attachments grow by about a third when encoded
MAIL_LIMIT_BYTES = 17 * 1024 * 1024
SEND_AT_ONCE = 4
MAX_CUSTOMERS = 3000
LEDGER_FILE = "ledger.json.gz"        # the customers' ledgers as read with the run, like run.json.gz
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


def options_of(data: dict) -> dict:
    """What goes with each reminder of this run: the ageing (statement PDF and mail table), the customer ledger and
    the balance confirmation letter."""
    return {**render.DEFAULT_OPTIONS, **(data.get("options") or {})}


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
        "selected": group["selected"], "balance": t.get("balance"),
    }


def _closing(item: dict | None) -> float:
    """The ledger's closing balance on the as-on date (debit is positive)."""
    if not item:
        return 0.0
    return round(item["opening"] + sum(entry[-1] for entry in item["entries"]), 2) + 0.0


def _add_balances(groups: list[dict], by_code: dict, addresses: dict, options: dict) -> None:
    """Give each customer its ledger balance and address. Without the ageing the balance also decides what is owed."""
    for group in groups:
        for customer in group["customers"]:
            customer["balance"] = _closing(by_code.get(customer["code"]))
            customer["address"] = addresses.get(customer["code"], "")
        totals = group["totals"]
        totals["balance"] = round(sum(c["balance"] for c in group["customers"]), 2) + 0.0
        difference = totals["balance"] - (totals["os"] - totals["unapplied"])
        if options["ageing"]:
            if options["letter"] and abs(difference) >= 1:
                group["warnings"].append(
                    f"The ledger balance (Rs.{render.inr(totals['balance'], blank_zero=False)}), which the confirmation "
                    f"letter shows, differs from the open items by Rs.{render.inr(difference)}.")
            continue
        owes = totals["balance"] > 0.005
        group["warnings"] = [w for w in group["warnings"] if not w.startswith("Nothing to collect")]
        if not owes:
            group["warnings"].append("The ledger shows nothing owed: not ticked to send.")
        group["owes"], group["selected"] = owes, owes and bool(group["to"])


def prepare(request: dict, folder: Path, signature: str, today: _dt.date, progress=None, cancel_event=None) -> dict:
    """Read the ERP for the picked customers and work out every reminder."""
    def step(fraction: float, label: str) -> None:
        if progress:
            progress(fraction, label)

    as_on = _dt.date.fromisoformat(request["as_on"])
    if as_on > today:
        raise JobUserError("The as-on date cannot be in the future.")
    options = {key: bool(request.get(f"include_{key}", default)) for key, default in render.DEFAULT_OPTIONS.items()}
    if not any(options.values()):
        raise JobUserError("Switch on at least one of Ageing, Customer GL or Balance confirmation.")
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
    mailed = {c["code"] for g in result["groups"] for c in g["customers"]}
    accounts = [c.customer.account_id for c in chosen if c.customer.code in mailed]
    start = ledger.period_for(as_on)[0]
    by_code = {}
    # the ledger is read when it is sent, and also when its closing balance is what the mail or the letter shows
    if options["ledger"] or options["letter"] or not options["ageing"]:
        step(0.7, "Reading the customer ledgers from the ERP...")
        read = ledger.fetch(accounts, start, as_on, cancel_event,
                            lambda done, total: step(0.7 + 0.1 * done / max(total, 1),
                                                     "Reading the customer ledgers from the ERP..."))
        by_code = {c.customer.code: read.get(c.customer.account_id) for c in chosen if c.customer.code in mailed}
        addresses = {}
        if options["letter"]:
            step(0.8, "Reading the customers' addresses from the ERP...")
            found = erp.fetch_addresses(accounts, cancel_event)
            addresses = {c.customer.code: found.get(c.customer.account_id, "") for c in chosen}
        _add_balances(result["groups"], by_code, addresses, options)
    for group in result["groups"]:
        group["subject"] = render.subject_for(group, as_on, options)

    stored = {"as_on": as_on.isoformat(), "attach": request.get("attach") or "both", "signature": signature,
              "options": options, "letter_date": today.isoformat(),
              "groups": result["groups"], "no_dues": result["no_dues"]}
    with gzip.open(folder / "run.json.gz", "wt", encoding="utf-8", compresslevel=3) as handle:
        json.dump(stored, handle)
    with gzip.open(folder / LEDGER_FILE, "wt", encoding="utf-8", compresslevel=3) as handle:
        json.dump({"start": start.isoformat(), "end": as_on.isoformat(),
                   "customers": {code: item for code, item in by_code.items() if item}}, handle)
    step(0.82, "Writing the Excel file...")
    workbook.write(folder / excel_name(as_on), result["groups"], result["no_dues"], as_on)
    step(0.97, "Preview ready")

    groups = result["groups"]
    return {
        "status": "preview", "run": folder.name, "as_on": as_on.isoformat(), "attach": stored["attach"],
        "options": options,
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


def _ledger_data(folder: Path) -> dict:
    path = folder / LEDGER_FILE
    if not path.is_file():
        return {}
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return json.load(handle)


def ledger_file(folder: Path, group: dict, as_on: _dt.date) -> Path | None:
    """The group's customer ledger workbook (Summary and one sheet per customer), made from the ledgers the run
    read; None when this run holds none of the group's customers. An earlier one is used again."""
    stored = _ledger_data(folder)
    customers = [{"code": c["code"], **stored["customers"][c["code"]],
                  "name": stored["customers"][c["code"]].get("name") or c["name"]}
                 for c in group["customers"] if c["code"] in stored.get("customers", {})]
    if not customers:
        return None
    start, end = _dt.date.fromisoformat(stored["start"]), _dt.date.fromisoformat(stored["end"])
    name = group["name"] if len(group["customers"]) > 1 else f"{safe_name(group['customers'][0]['code'], 20)} - {safe_name(group['name'], 60)}"
    path = folder / "ledger" / str(group["id"]) / (
        f"{safe_name(name)} - Customer Ledger {start:%d-%b-%Y} to {end:%d-%b-%Y}.xlsx")
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        ledger.write(path, customers, start, end)
    return path


def letter_file(folder: Path, group: dict, as_on: _dt.date) -> Path:
    name = group["name"] if len(group["customers"]) > 1 else (
        f"{safe_name(group['customers'][0]['code'], 20)} - {safe_name(group['name'], 60)}")
    return folder / "letters" / str(group["id"]) / f"{safe_name(name)} - Balance Confirmation as on {as_on:%d-%m-%Y}.pdf"


def statements(folder: Path, data: dict, groups: list[dict], per_customer: bool, progress=None,
               letters: bool = True) -> dict[int, list[Path]]:
    """Draw what these groups' reminders need: the statement PDFs when the run includes the ageing (the group
    statement first, then one per customer when asked and the group has more than one), which are returned, and
    the confirmation letters (see letter_file) when the run includes them. A file already drawn is used again."""
    as_on = as_on_of(data)
    options = options_of(data)
    logo = render.logo_data_uri()
    when = render.nice_date(as_on)
    files: dict[int, list[Path]] = {}
    jobs = []
    for group in groups:
        wanted = []
        if options["ageing"]:
            wanted.append((group, _group_file(folder, group, as_on)))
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
        if letters and options["letter"] and letter.customers_of(group):
            path = letter_file(folder, group, as_on)
            if not path.is_file():
                path.parent.mkdir(parents=True, exist_ok=True)
                sent_on = _dt.date.fromisoformat(data["letter_date"])
                jobs.append((letter.letters_html(group, as_on, sent_on, logo), path, None))
    render.render_pdfs(jobs, progress)
    return files


def documents(folder: Path, data: dict, group: dict, statement_files: list[Path]) -> tuple[list[Path], Path | None, Path | None]:
    """(statements, ledger workbook, confirmation letters) that go with this reminder, as the run's options say."""
    as_on = as_on_of(data)
    options = options_of(data)
    book = ledger_file(folder, group, as_on) if options["ledger"] else None
    letters = letter_file(folder, group, as_on) if options["letter"] else None
    return statement_files, book, letters if letters is not None and letters.is_file() else None


def attachments_for(paths: list[Path], limit: int = MAIL_LIMIT_BYTES, ledger_path: Path | None = None,
                    letters: Path | None = None) -> tuple[list[Path], str]:
    """What one mail can carry of these statements (the group statement is first) and the customer ledger:
    everything; else the group statement and the ledger; else the group statement alone (it holds every item);
    else that statement zipped. The ledger is dropped only when even the statement and it cannot go together
    (it is zipped first). The confirmation letters are small and always go. Returns (files, note)."""
    if letters:
        files, note = attachments_for(paths, limit - letters.stat().st_size, ledger_path)
        return files + [letters], note
    if not paths:                       # no ageing statement in this run
        if ledger_path is None or ledger_path.stat().st_size <= limit:
            return ([ledger_path] if ledger_path else []), ""
        packed = ledger_path.with_suffix(".zip")
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            archive.write(ledger_path, ledger_path.name)
        if packed.stat().st_size <= limit:
            return [packed], "The ledger is large, so it was attached zipped."
        raise JobUserError(f"{ledger_path.stem} is too big to e-mail. Send this group as one mail per customer.")
    extra = [ledger_path] if ledger_path else []
    if sum(p.stat().st_size for p in paths + extra) <= limit:
        return paths + extra, ""
    whole = paths[0]
    if sum(p.stat().st_size for p in [whole] + extra) <= limit:
        return [whole] + extra, "Too big for one mail with every customer's PDF: the group statement (every item) was attached."
    if extra:
        packed_ledger = ledger_path.with_suffix(".zip")
        with zipfile.ZipFile(packed_ledger, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            archive.write(ledger_path, ledger_path.name)
        if sum(p.stat().st_size for p in [whole, packed_ledger]) <= limit:
            return [whole, packed_ledger], "The ledger is large, so it was attached zipped, with the group statement only."
    if whole.stat().st_size <= limit:
        return [whole], ("Too big for one mail with the customer ledger: the group statement (every item) was attached "
                         "without it." if extra else
                         "Too big for one mail with every customer's PDF: the group statement (every item) was attached.")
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
            progress(0.05 + 0.85 * done / total, f"Drawn {done} of {total} PDFs...")

    files = statements(folder, data, groups, data["attach"] == "both", drawn)
    if progress:
        progress(0.92, "Packing the zip...")
    target = folder / f"Customer statements as on {as_on:%d-%m-%Y}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        excel = folder / excel_name(as_on)
        if excel.is_file() and not group_ids:
            archive.write(excel, excel.name)
        for group in groups:
            paths, book, letters = documents(folder, data, group, files[group["id"]])
            every = paths + [p for p in (book, letters) if p]
            prefix = f"{safe_name(group['name'], 60)}/" if len(every) > 1 else ""
            for path in every:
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
            progress(0.02 + 0.5 * done / total, f"Drawn {done} of {total} PDFs...")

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
            paths, book, letters = documents(folder, data, group, files[group["id"]])
            attach, note = attachments_for(paths, ledger_path=book, letters=letters)
            if not attach:
                row["detail"] = "Nothing to attach: the balance is nil, so there is no confirmation letter."
                return row
            subject = ("[TEST] " if testing else "") + group["subject"]
            mailer_shared.send_mail(sender["email"], sender["app_password"], to, cc, subject,
                                    render.mail_html(group, as_on, data.get("signature", ""), options_of(data)),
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
