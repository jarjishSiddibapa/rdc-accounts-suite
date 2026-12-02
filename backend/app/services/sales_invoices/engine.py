"""Choose invoices (by tax invoice number, customer code or customer name, inside a period) -> PDFs + status report.

The steps and the rules are those of the desktop app "RDC Sales Invoices Bulk Generator" (app_engine.py and the three
builders it runs); only the plumbing is new: no Word, the work happens in this process, the result is one zip.

  1. choose the invoices          2. look them up in the ERP (batch record or AR tables)
  3. draw the PDFs of invoices with a batch record
  4. complete multi-delivery invoices (one file for all deliveries)
  5. draw the PDFs of invoices without a batch record, from the AR tables
  6. final checks, the status workbook and the zip
"""

from __future__ import annotations

import collections
import datetime as dt
import logging
import os
import re
import shutil
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pymupdf

from app.jobs import JobCancelled, JobUserError

from . import ar_build, checks, customers, input_sheet, report, word_render
from .assets import AssetsMissing, load as load_assets
from .erp import BULK_MAX, DB_WORKERS, Erp, ErpUnavailable, chunks
from .render import InvoiceTooLong, qr_payload_to_text, render_invoice

logger = logging.getLogger(__name__)

STEPS = ["Choosing the invoices", "Looking up the invoices in ERP", "Making PDFs from batch records",
         "Checking the PDFs", "Completing multi-delivery invoices", "Making PDFs for invoices without a batch record",
         "Final checks before sending", "Writing the report"]
MAX_INVOICES = 3000
MAX_INVOICES_WORD = 600          # Word makes about 40 invoices a minute, one at a time: 600 take a quarter of an hour
PDF_MAKERS = ("drawn", "word")
STATUS_NAME = "Invoice PDF status.xlsx"
FOLDER_BATCH = "invoice-pdfs"
FOLDER_AR = "invoice-pdfs (from AR data)"
FOLDER_FULL = "full-copies (multi-delivery)"
FOLDER_PARTIAL = "incomplete-pdfs (do not send)"


def uses_word(spec: dict) -> bool:
    """True when the PDFs are to be made by Microsoft Word (the desktop app's way) and not drawn by this program."""
    return spec.get("pdf_maker") == "word"


def max_invoices(spec: dict) -> int:
    return MAX_INVOICES_WORD if uses_word(spec) else MAX_INVOICES


def safe_name(gst: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", gst)


def safe_folder(code: str) -> str:
    return re.sub(r'[<>:"/\\|?*]+', "_", str(code or "")).strip(". ") or "unknown"


class Context:
    """One run: where it writes, how it reports progress, and what it has learned so far."""

    def __init__(self, spec: dict, out: Path | None, progress_cb=None, cancel_event=None, need_assets: bool = True):
        self.spec, self.out = spec, out
        self.progress_cb, self.cancel_event = progress_cb, cancel_event
        self.erp = Erp(cancelled=self.cancelled)
        self.assets = load_assets() if need_assets and not uses_word(spec) else None   # Word has them in its template
        self.maker: word_render.WordMaker | None = None
        self._fraction = 0.0
        self.matched: dict[str, list[dict]] = {}     # typed customer name -> customers it matched
        self.no_match: list[str] = []                # typed names that matched nobody
        self.rows: list[dict] = []
        self.left_out: list[tuple] = []
        self.info: dict[str, dict] = {}
        self.status: dict[str, dict] = {}            # GST number -> row of the Status sheet
        self.problems: dict[str, str] = {}           # GST number -> why no PDF was made
        self.pdfinfo: dict[str, dict | None] = {}    # file path -> what the page says (for the checks)
        self.deliveries: list[dict] = []             # rows of the "Delivery invoices" sheet
        self.notes: list[str] = []
        self.step_no = 0
        self._step_started = time.monotonic()
        self._touched = 0.0
        self.fam_problems: dict[str, str] = {}
        self.family_rows: list[dict] = []
        self.final_counts: collections.Counter = collections.Counter()

    def cancelled(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())

    def check_cancel(self) -> None:
        if self.cancelled():
            raise JobCancelled("Job cancelled by user")

    def step(self, i: int) -> None:
        now = time.monotonic()
        if i > 0:
            logger.info("Sales Invoices: step '%s' took %.1f s", STEPS[self.step_no], now - self._step_started)
        self._step_started = now
        self.step_no = i
        self.check_cancel()
        self.progress(0.0)

    def progress(self, within: float) -> None:
        """Progress inside the current step (0..1): the steps weigh what they cost."""
        weights = [0.04, 0.10, 0.40, 0.04, 0.12, 0.14, 0.12, 0.04]
        done = sum(weights[:self.step_no])
        now = time.monotonic()
        if self.out is not None and now - self._touched > 60:     # the scratch sweeper must not reap a run in progress
            self._touched = now
            try:
                os.utime(self.out)
            except OSError:
                pass
        self._fraction = min(0.99, done + weights[self.step_no] * max(0.0, min(1.0, within)))
        if self.progress_cb:
            self.progress_cb(self._fraction, f"{self.step_no + 1}/{len(STEPS)}  {STEPS[self.step_no]}")

    def say(self, text: str) -> None:
        """A word on the progress line (Word being started, or waited for)."""
        logger.info("Sales Invoices: %s", text)
        if self.progress_cb:
            self.progress_cb(self._fraction, f"{self.step_no + 1}/{len(STEPS)}  {STEPS[self.step_no]} - {text}")

    def word(self) -> word_render.WordMaker:
        if self.maker is None:
            self.maker = word_render.WordMaker(self.out, cancelled=self.cancelled, notify=self.say)
        return self.maker

    def close(self) -> None:
        if self.maker is not None:
            self.maker.close()
            self.maker = None

    # -- paths ---------------------------------------------------------------------------------------------------
    def path(self, folder: str, r: dict, name: str | None = None) -> Path:
        return self.out / folder / safe_folder(r["Customer Code"]) / ((name or safe_name(r["gst"])) + ".pdf")

    def write(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        part.write_bytes(data)
        os.replace(part, path)


# ───────────────────────────────────────────────── 1. choose the invoices

def choose(ctx: Context, db) -> None:
    """The listed invoice numbers, the customers' invoices and the named customers' invoices inside the period."""
    spec = ctx.spec
    start, end = spec["start"], spec["end"]
    found: dict[str, dict] = {}          # gst -> row (first reason wins)
    left_out = ctx.left_out

    numbers = list(spec.get("numbers") or [])
    sheet_rows: list[dict] = []
    if spec.get("input"):
        path = Path(spec["input"])
        sheet, _, sheet_rows, repeats = input_sheet.read_input(path.read_bytes(), spec.get("input_name") or path.name,
                                                               spec.get("sheet"))
        left_out += [(r[0], r[1], r[2], r[3]) for r in repeats]
        ctx.notes.append(f"Invoice numbers listed in '{spec.get('input_name')}', sheet '{sheet}': {len(sheet_rows)}.")
    typed = [{"gst": n, "GST Invoice No": n, "row": None, "Invoice No": "", "Customer Code": "",
              "Customer ERP Name": "", "Invoice Date": None, "Outstanding Amount": None, "Selected by": "Invoice number"}
             for n in numbers]
    listed = {r["gst"]: r for r in sheet_rows}
    for r in typed:
        listed.setdefault(r["gst"], r)
    listed_rows = list(listed.values())

    if listed_rows:
        chosen, skipped = _select_listed(ctx, listed_rows, start, end)
        for r in chosen:
            found.setdefault(r["gst"], r)
        left_out += skipped

    # customers: typed or picked codes, and names (patterns) turned into codes through the cached list
    codes: dict[str, str] = {}           # code -> why it was chosen
    for code in spec.get("codes") or []:
        codes.setdefault(str(code).strip(), "Customer code")
    names = [n for n in spec.get("names") or [] if n.strip()]
    if names:
        matched, nothing = customers.match(db, names)
        ctx.matched, ctx.no_match = matched, nothing
        for typed_name, rows in matched.items():
            if len(rows) > customers.MAX_MATCHES:
                raise JobUserError(f"The customer name '{typed_name}' matches more than {customers.MAX_MATCHES:,} "
                                   "customers. Make the name more specific.")
            for item in rows:
                codes.setdefault(item["code"], f"Customer name '{typed_name}'")
        for typed_name in nothing:
            left_out.append((None, "", "", f"No customer in the ERP list matches the name '{typed_name}'"))
    if codes:
        ctx.check_cancel()
        rows = ctx.erp.by_customers(sorted(codes), start, end)
        by_gst: dict[str, list[dict]] = collections.defaultdict(list)
        for x in rows:
            by_gst[x["TAX_INVOICE_NUM"]].append(x)
        have_codes = {str(x["ACCOUNT_NUMBER"]) for x in rows}
        for code, why in codes.items():
            if code not in have_codes:
                left_out.append((None, "", "", f"Customer {code}: no sales invoice dated {start} to {end} in ERP"
                                 f" ({why})"))
        for gst, items in by_gst.items():
            numbers_ = sorted({str(x["TRX_NUMBER"]) for x in items})
            if len(numbers_) > 1:
                left_out.append((None, gst, "", f"This GST number is on invoices {', '.join(numbers_)}: list it by "
                                 "number with its 'Invoice No'"))
                continue
            x = items[0]
            found.setdefault(gst, {
                "gst": gst, "GST Invoice No": gst, "row": None, "Invoice No": str(x["TRX_NUMBER"]),
                "Customer Code": safe_folder(str(x["ACCOUNT_NUMBER"] or "unknown")),
                "Customer ERP Name": str(x["PARTY_NAME"] or ""), "Invoice Date": x["TRX_DATE"],
                "Outstanding Amount": None, "Selected by": codes.get(str(x["ACCOUNT_NUMBER"]), "Customer code")})
    ctx.rows = sorted(found.values(), key=lambda r: (str(r["Customer Code"]), r["gst"]))
    limit = max_invoices(spec)
    if len(ctx.rows) > limit:
        raise JobUserError(f"{len(ctx.rows):,} invoices were chosen; one run takes at most {limit:,}"
                           f"{' with Microsoft Word' if uses_word(spec) else ''}. Narrow the period or the customers.")


def _select_listed(ctx: Context, rows: list[dict], start: str, end: str):
    """Split the listed invoices into those to make and those left out (with the reason). The period is applied in SQL."""
    erp = ctx.erp
    numbers = [r["gst"] for r in rows]
    found: dict[str, list[dict]] = collections.defaultdict(list)
    for x in erp.by_numbers(numbers):
        found[x["TAX_INVOICE_NUM"]].append(x)
    inside = {(x["TAX_INVOICE_NUM"], str(x["TRX_NUMBER"])) for x in erp.in_period(numbers, start, end)}
    chosen, left_out = [], []

    def skip(r, why):
        left_out.append((r["row"], r["gst"], r["Invoice No"], why))

    for r in rows:
        every = found.get(r["gst"], [])
        mine = [x for x in every if not r["Invoice No"] or str(x["TRX_NUMBER"]) == r["Invoice No"]]
        if not mine:
            skip(r, "Not found in ERP" if not every else
                 f"In ERP this GST number is on invoice {', '.join(sorted({str(x['TRX_NUMBER']) for x in every}))}, "
                 f"not {r['Invoice No']}")
            continue
        numbers_ = sorted({str(x["TRX_NUMBER"]) for x in mine})
        within = [x for x in mine if (r["gst"], str(x["TRX_NUMBER"])) in inside]
        if not within:
            dates = ", ".join(sorted({f"{x['TRX_DATE']:%d-%b-%Y}" for x in mine}))
            skip(r, f"Invoice date {dates} is outside the chosen period")
            continue
        if len({str(x["TRX_NUMBER"]) for x in within}) > 1:
            skip(r, f"This GST number is on invoices {', '.join(numbers_)}: fill 'Invoice No' in the list")
            continue
        x = within[0]
        r = dict(r)
        r["Invoice No"] = r["Invoice No"] or str(x["TRX_NUMBER"])
        r["Customer Code"] = safe_folder(r["Customer Code"] or str(x["ACCOUNT_NUMBER"] or "unknown"))
        r["Customer ERP Name"] = r["Customer ERP Name"] or str(x["PARTY_NAME"] or "")
        r["Invoice Date"] = r["Invoice Date"] or x["TRX_DATE"]
        chosen.append(r)
    return chosen, left_out


# ───────────────────────────────────────────────── 2. look up: batch record or not

def resolve(ctx: Context) -> None:
    ar, batch, irn = ctx.erp.ar_batch_irn([r["gst"] for r in ctx.rows])
    for r in ctx.rows:
        n = r["gst"]
        cands = [a for a in ar.get(n, []) if str(a["TRX_NUMBER"]) == str(r["Invoice No"])]
        i = ctx.info[n] = {"ar": cands[0] if cands else None, "batch": None, "irn": n in irn, "reason": ""}
        if not cands:
            i["reason"] = "No AR invoice with this invoice number and GST invoice number in ERP"
            continue
        b = batch.get(n, [])
        so = str(cands[0]["SALES_ORDER"] or "")
        same = [x for x in b if str(x["SALESORDER"]) == so]
        if same and same[0]["ORGANIZATION_ID"]:
            i["batch"] = same[0]
        elif b:
            i["reason"] = f"Batch record belongs to another sales order than the AR invoice ({so})"
        elif "ARS" in n:
            i["reason"] = ("No batch record for this invoice in ERP (RDC_BATCH_TRX_HEADERS), so the invoice cannot be "
                           "generated")
        else:
            i["reason"] = "Manual AR invoice (no batch record), so the invoice cannot be generated"


# ───────────────────────────────────────────────── 3. batch-record invoices

def fetch_and_render(ctx: Context, wanted: list[dict], folder: str) -> dict[str, str]:
    """Read the invoices of the listed rows (per sales order, side by side) and draw each one as it arrives.
    -> {gst: error} for those that could not be made."""
    errors: dict[str, str] = {}
    groups: dict[tuple, list[tuple[str, str]]] = {}
    for r in wanted:
        x = ctx.info[r["gst"]]["batch"]
        groups.setdefault((x["SALESORDER"], x["ORGANIZATION_ID"]), []).append((r["gst"], x["LINENUMBER"]))
    batches = [(so, org, items[i:i + BULK_MAX]) for (so, org), items in groups.items()
               for i in range(0, len(items), BULK_MAX)]
    by_gst = {r["gst"]: r for r in wanted}
    total, done = len(wanted), 0
    with ThreadPoolExecutor(max_workers=DB_WORKERS) as pool:
        futures = [pool.submit(ctx.erp.fetch_group, so, org, items) for so, org, items in batches]
        for future in as_completed(futures):
            ctx.check_cancel()
            for gst, (data, err) in future.result().items():
                r = by_gst[gst]
                if not data:
                    errors[gst] = err or "no data"
                else:
                    try:
                        draw(ctx, r, data[0], data[1], ctx.path(folder, r))
                    except InvoiceTooLong as exc:
                        errors[gst] = str(exc)
                    except Exception as exc:
                        logger.exception("Sales Invoices: drawing %s failed", gst)
                        errors[gst] = f"{type(exc).__name__}: {exc}"
                done += 1
                ctx.progress(done / max(total, 1))
    return errors


def draw(ctx: Context, r: dict, q1: dict, q2: dict | None, path: Path) -> None:
    """Make one invoice PDF: Microsoft Word (the desktop app's way) when chosen, else drawn by this program."""
    if uses_word(ctx.spec):
        pdf, qr_text = ctx.word().render(q1, q2, (q2 or {}).get("QR_CODE_PAYLOAD"))
    else:
        pdf, qr_text = render_invoice(q1, q2, (q2 or {}).get("QR_CODE_PAYLOAD"), ctx.assets)
    ctx.write(path, pdf)
    ctx.pdfinfo[str(path)] = checks.read_pdf(pdf, qr_text)


def check_batch_pdfs(ctx: Context, errors: dict[str, str]) -> None:
    """Number and amount must show on every PDF; one that does not is kept apart: it must not be sent."""
    for r in ctx.rows:
        n, i = r["gst"], ctx.info[r["gst"]]
        s = ctx.status[n]
        path = ctx.path(FOLDER_BATCH, r)
        if not (i["batch"] and path.exists()):
            if i["batch"] and n in errors:
                ctx.problems[n] = errors[n]
            continue
        amount = float(i["ar"]["INVOICE_AMOUNT"]) if i["ar"] and i["ar"]["INVOICE_AMOUNT"] is not None else None
        pages, has_no, has_amt = checks.number_and_amount(ctx.pdfinfo.get(str(path)), n, amount or 0.0)
        s["Invoice No found in PDF"], s["Invoice Amount found in PDF"] = ("Yes" if has_no else "No"), ("Yes" if has_amt else "No")
        s["_pages"] = pages
        if has_no and has_amt:
            s["PDF Generated"], s["_path"] = "Yes", path
            s["PDF Source"] = "Batch record"
        else:
            target = ctx.path(FOLDER_PARTIAL, r)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(path, target)
            ctx.pdfinfo[str(target)] = ctx.pdfinfo.pop(str(path), None)
            missing = " and ".join(w for w, ok in (("the GST invoice number", has_no),
                                                   (f"the ERP invoice amount Rs {amount:,.2f}", has_amt)) if not ok)
            s["PDF Generated"], s["_path"] = "Incomplete - do not send", target
            s["Remarks"] = (f"Not verified: the generated PDF does not show {missing} (the ERP invoice has "
                            f"{i['ar']['LINE_COUNT']} delivery lines).")
            s["PDF Source"] = "Batch record"


# ───────────────────────────────────────────────── 4. multi-delivery invoices

def complete_multi_delivery(ctx: Context) -> None:
    """ERP invoices that hold several GST invoices (one per delivery): draw every one of them, join them into one file
    per ERP invoice and update the status."""
    erp = ctx.erp
    erp.sheet = "Delivery invoices"
    by_listed = {r["gst"]: r for r in ctx.rows}
    fam: dict[str, set[str]] = {}
    for x in ctx.family_rows:
        a = ctx.info[x["LISTED_NUM"]]["ar"]
        if a and x["CUSTOMER_TRX_ID"] == a["CUSTOMER_TRX_ID"] and x["GST_NUM"]:
            fam.setdefault(x["LISTED_NUM"], set()).add(x["GST_NUM"])
    fam = {k: sorted(v, key=lambda n: (len(n), n)) for k, v in fam.items() if len(v) > 1}
    if not fam:
        return
    nums = [n for v in fam.values() for n in v]
    unknown = [n for n in nums if n not in erp.einv_ids]
    if unknown:
        erp.find_einvoices(unknown)
    _, batch, _ = erp.ar_batch_irn(nums)
    einv = erp.einvoice_totals(nums)
    path: dict[str, Path] = {}
    moved: dict[str, Path] = {}            # listed GST number -> where its incomplete copy was kept before
    groups: dict[tuple, list[tuple[str, str]]] = {}
    problems: dict[str, str] = {}
    for listed, members in fam.items():
        r, ar = by_listed[listed], ctx.info[listed]["ar"]
        for n in members:
            path[n] = ctx.out / FOLDER_BATCH / safe_folder(r["Customer Code"]) / (n + ".pdf")
            partial = ctx.path(FOLDER_PARTIAL, r)
            if n == listed and partial.exists():       # the listed delivery was made earlier and kept apart
                path[n].parent.mkdir(parents=True, exist_ok=True)
                os.replace(partial, path[n])
                ctx.pdfinfo[str(path[n])] = ctx.pdfinfo.pop(str(partial), None)
                moved[listed] = partial
            b = [x for x in batch.get(n, []) if str(x["SALESORDER"]) == str(ar["SALES_ORDER"])]
            if not b or n not in einv:
                problems[n] = "no batch record or e-invoice"
            elif not path[n].exists():
                groups.setdefault((b[0]["SALESORDER"], b[0]["ORGANIZATION_ID"]), []).append((n, b[0]["LINENUMBER"]))
    todo = sum(map(len, groups.values()))
    done = 0
    with ThreadPoolExecutor(max_workers=DB_WORKERS) as pool:
        futures = [pool.submit(erp.fetch_group, so, org, items) for (so, org), items in groups.items()]
        for future in as_completed(futures):
            ctx.check_cancel()
            for n, (data, err) in future.result().items():
                if not data:
                    problems[n] = err
                    continue
                owner = next(r for listed, members in fam.items() for r in [by_listed[listed]] if n in members)
                try:
                    draw(ctx, owner, data[0], data[1], path[n])
                except Exception as exc:
                    logger.exception("Sales Invoices: drawing delivery %s failed", n)
                    problems[n] = f"{type(exc).__name__}: {exc}"
                done += 1
                ctx.progress(done / max(todo, 1))
    parts: dict[str, tuple] = {}
    for n in nums:
        if n in einv and path[n].exists():
            parts[n] = checks.number_and_amount(ctx.pdfinfo.get(str(path[n])), n, einv[n])
    for listed, members in sorted(fam.items(), key=lambda kv: (by_listed[kv[0]]["Customer Code"], kv[0])):
        r, ar = by_listed[listed], ctx.info[listed]["ar"]
        s = ctx.status[listed]
        amount = float(ar["INVOICE_AMOUNT"])
        total = sum(einv.get(n, 0) for n in members)
        ok = all(n in parts and parts[n][1] and parts[n][2] for n in members) and abs(total - amount) <= len(members)
        combined = ""
        if ok:
            target = ctx.out / FOLDER_FULL / safe_folder(r["Customer Code"]) / f"{listed} - all {len(members)} delivery invoices.pdf"
            target.parent.mkdir(parents=True, exist_ok=True)
            doc = pymupdf.open()
            for n in members:
                part = pymupdf.open(str(path[n]))
                doc.insert_pdf(part)
                part.close()
            assert doc.page_count == sum(parts[n][0] for n in members)
            doc.save(str(target), garbage=4, deflate=True)
            doc.close()
            combined = str(target.relative_to(ctx.out)).replace("\\", "/")
            ctx.pdfinfo[str(target)] = None
            s["PDF Generated"], s["_path"], s["PDF File"] = "Yes", target, combined
            s["Invoice Amount found in PDF"] = "Yes"
            s["PDF Source"] = "Batch record"
            s["Remarks"] = (f"ERP invoice is made of {len(members)} GST invoices (one per delivery) totalling Rs {total:,.2f} "
                            f"(ERP amount Rs {amount:,.2f}). The linked file holds all of them; the listed number is one of "
                            "them - see sheet 'Delivery invoices'.")
        keep_apart = moved.get(listed) if not ok else None
        if keep_apart is not None and path[listed].exists():       # still not complete: it must not be sent
            keep_apart.parent.mkdir(parents=True, exist_ok=True)
            os.replace(path[listed], keep_apart)
            ctx.pdfinfo[str(keep_apart)] = ctx.pdfinfo.pop(str(path[listed]), None)
            path[listed] = keep_apart
        for n in members:
            exists = path[n].exists()
            p = parts.get(n)
            ctx.deliveries.append({
                "Customer Code": r["Customer Code"], "Customer ERP Name": r["Customer ERP Name"],
                "Invoice No": r["Invoice No"], "Listed GST Invoice No": listed, "GST Invoice No": n,
                "e-Invoice Amount": einv.get(n),
                "PDF File": str(path[n].relative_to(ctx.out)).replace("\\", "/") if exists else "",
                "Invoice No found in PDF": ("Yes" if p[1] else "No") if p else "",
                "Amount found in PDF": ("Yes" if p[2] else "No") if p else "", "Combined File": combined,
                "_members": members, "_ok": ok})
    erp.sheet = "Status"
    ctx.notes.append(f"{sum(1 for d in ctx.deliveries if d['Combined File'] and d['GST Invoice No'] == d['Listed GST Invoice No'])}"
                     f" of {len(fam)} ERP invoices made of several GST invoices are complete.")
    ctx.fam_problems = problems


# ───────────────────────────────────────────────── 5. invoices without a batch record

def ar_fallback(ctx: Context) -> None:
    erp = ctx.erp
    missing = [r for r in ctx.rows if ctx.status[r["gst"]]["PDF Generated"] == "No"]
    if not missing:
        return
    data = erp.ar_data([r["gst"] for r in missing])
    done = 0
    for r in missing:
        ctx.check_cancel()
        n = r["gst"]
        row, einv, items, problems = ar_build.build(n, data[n], r["Invoice No"])
        s = ctx.status[n]
        if problems:
            ctx.problems[n] = "; ".join(problems)
        else:
            path = ctx.path(FOLDER_AR, r)
            try:
                draw(ctx, r, ar_build.with_lines(row, einv, items), einv or {}, path)
            except Exception as exc:
                logger.exception("Sales Invoices: drawing %s from AR data failed", n)
                ctx.problems[n] = f"{type(exc).__name__}: {exc}"
                path = None
            if path is not None:
                qr = qr_payload_to_text(einv["QR_CODE_PAYLOAD"]) if einv else None
                lines = [(str(i["ln"]["DESCRIPTION"]), [float(i["ln"]["QUANTITY"]), float(i["ln"]["UNIT_SELLING_PRICE"]),
                          i["basic"], i["gross"]] + [t for t in i["tax"].values() if t]) for i in items]
                bad = checks.line_problems(ctx.pdfinfo.get(str(path)), row["ORDER_NO"], row["INV_TOTAL"],
                                           einv["IRN"] if einv else None, qr, lines)
                kind = "Sales-order invoice" if row["SALESORDER1"] else "Manual AR invoice"
                remark = (f"{kind} with no batch record: generated from the standard AR tables ({len(items)} item line"
                          f"{'s' if len(items) > 1 else ''}). Vehicle no., batch no., mix details, time, order and "
                          "cumulative quantity are blank.")
                if not einv:
                    remark = "NO E-INVOICE (IRN) IN ERP - confirm before sending. " + remark
                if bad:
                    remark += " Check failed: " + "; ".join(bad)
                s.update({"PDF Generated": "Yes" if not bad else checks.CHECK, "_path": path,
                          "Invoice No found in PDF": "No" if "invoice number" in bad else "Yes",
                          "Invoice Amount found in PDF": "No" if "invoice amount" in bad else "Yes",
                          "Remarks": remark, "PDF Source": "AR tables"})
        done += 1
        ctx.progress(done / len(missing))


# ───────────────────────────────────────────────── 6. final checks

def final_checks(ctx: Context) -> collections.Counter:
    """Title, printed IRN, signed QR, number and amount of every PDF that counts as made; marks what fails."""
    erp = ctx.erp
    jobs: list[tuple] = []      # (listed, number, path, amount)
    deliveries = collections.defaultdict(list)
    for d in ctx.deliveries:
        deliveries[d["Listed GST Invoice No"]].append(d)
    for r in ctx.rows:
        s = ctx.status[r["gst"]]
        listed = r["gst"]
        if s["PDF Generated"] in ("No",) or str(s["PDF Generated"]).startswith("Incomplete") or not s.get("_path"):
            continue
        members = deliveries.get(listed, [])
        if members and any(d["Combined File"] and d["Combined File"] == s["PDF File"] for d in members):
            for d in members:
                if d["PDF File"]:
                    jobs.append((listed, str(d["GST Invoice No"]), ctx.out / d["PDF File"], d["e-Invoice Amount"]))
        else:
            amount = s["ERP Invoice Amount"]
            jobs.append((listed, listed, s["_path"], amount))
    numbers = sorted({j[1] for j in jobs})
    own = erp.irn_by_number([n.replace("_", "-") for n in numbers]) if numbers else {}
    pdfs = {}
    for _, num, path, _ in jobs:
        pdfs[str(path)] = ctx.pdfinfo.get(str(path)) or checks.read_pdf(path.read_bytes())
    foreign = sorted({irn for (listed, num, path, _) in jobs if pdfs[str(path)]
                      for irn in pdfs[str(path)]["irns"] - own.get(num.replace("_", "-"), set())})
    owner = erp.owner_of_irn(foreign) if foreign else {}
    found = collections.defaultdict(list)
    for listed, num, path, amount in jobs:
        key = num.replace("_", "-")
        for kind, text in checks.judge(key, amount, pdfs[str(path)], own.get(key, set()), owner):
            found[listed].append((kind, text if num == listed else f"GST invoice {num} (delivery): {text}"))
    counts = collections.Counter()
    for listed, items in found.items():
        s = ctx.status[listed]
        texts, flag = checks.new_marks({"Remarks": s["Remarks"], "PDF Generated": s["PDF Generated"]}, items)
        if flag:
            s["PDF Generated"] = checks.CHECK
        if texts:
            s["Remarks"] = " ".join(texts + [str(s["Remarks"] or "")]).strip()
        for kind in {k for k, _ in items}:
            counts[kind] += 1
    return counts


# ───────────────────────────────────────────────── the run

def new_status_row(r: dict, info: dict) -> dict:
    ar = info["ar"]
    amount = float(ar["INVOICE_AMOUNT"]) if ar and ar["INVOICE_AMOUNT"] is not None else None
    return {"Customer Code": r["Customer Code"], "Customer ERP Name": r["Customer ERP Name"],
            "Invoice No": r["Invoice No"], "GST Invoice No": r["gst"], "Invoice Date": r["Invoice Date"],
            "Outstanding Amount": r["Outstanding Amount"], "ERP Invoice Amount": amount, "PDF Generated": "No",
            "PDF File": "", "Invoice No found in PDF": "", "Invoice Amount found in PDF": "",
            "e-Invoice (IRN) in ERP": "Yes" if info["irn"] else "No", "Remarks": info["reason"], "PDF Source": "",
            "Selected by": r.get("Selected by", ""), "_path": None}


def run(spec: dict, output_zip: str, download_name: str, db, progress_cb=None, cancel_event=None) -> dict:
    """Make the invoices. -> {output_path, report_path, download_name, counts ...} for the job result."""
    out = Path(output_zip).with_suffix("")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    try:
        ctx = Context(spec, out, progress_cb, cancel_event)
    except AssetsMissing as exc:
        raise JobUserError(str(exc))
    try:
        ctx.step(0)
        if uses_word(spec):
            ctx.notes.append("The PDFs were made by Microsoft Word (the desktop app's way).")
        choose(ctx, db)
        if not ctx.rows:
            return finish(ctx, output_zip, download_name)

        ctx.step(1)
        listed = [r["gst"] for r in ctx.rows]
        ctx.erp.sheet = "Delivery invoices"
        ctx.family_rows = ctx.erp.family(listed)
        ctx.erp.sheet = "Status"
        # the other deliveries of a multi-delivery invoice are read too: one scan of the e-invoice table (about 15 s)
        # finds the keys of every record of this run
        ctx.erp.find_einvoices(sorted(set(listed) | {x["GST_NUM"] for x in ctx.family_rows if x["GST_NUM"]}))
        resolve(ctx)
        ctx.status = {r["gst"]: new_status_row(r, ctx.info[r["gst"]]) for r in ctx.rows}

        ctx.step(2)
        wanted = [r for r in ctx.rows if ctx.info[r["gst"]]["batch"]]
        errors = fetch_and_render(ctx, wanted, FOLDER_BATCH) if wanted else {}

        ctx.step(3)
        check_batch_pdfs(ctx, errors)

        ctx.step(4)
        complete_multi_delivery(ctx)

        ctx.step(5)
        ar_fallback(ctx)
        ctx.close()                 # Word (if used) is done: quit it and let the next run have it

        ctx.step(6)
        counts = final_checks(ctx)
        ctx.final_counts = counts

        ctx.step(7)
        return finish(ctx, output_zip, download_name)
    except InterruptedError:
        raise JobCancelled("Job cancelled by user")
    except ErpUnavailable as exc:
        raise JobUserError(str(exc))
    finally:
        ctx.close()
        shutil.rmtree(out, ignore_errors=True)


def finish(ctx: Context, output_zip: str, download_name: str) -> dict:
    status_path = ctx.out / STATUS_NAME
    for n, s in ctx.status.items():
        if s["PDF Generated"] == "No" and n in ctx.problems:
            old = str(s["Remarks"] or "").replace("Generation failed - see run log", "")
            s["Remarks"] = f"{old} Not made: {ctx.problems[n]}".strip()
        elif s["PDF Generated"] == "No" and not s["Remarks"]:
            s["Remarks"] = "Generation failed"
        if s.get("_path") and not s.get("PDF File"):
            s["PDF File"] = str(Path(s["_path"]).relative_to(ctx.out)).replace("\\", "/")
    report.write(ctx, status_path)
    counts = collections.Counter(str(s["PDF Generated"]) for s in ctx.status.values())
    zip_path = Path(output_zip)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(ctx.out.rglob("*")):
            if path.is_file() and path.suffix != ".part" and "word" not in path.relative_to(ctx.out).parts[:1]:
                zf.write(path, path.relative_to(ctx.out).as_posix())
    report_copy = zip_path.with_name(zip_path.stem + "_status.xlsx")
    shutil.copyfile(status_path, report_copy)
    result = {
        "output_path": str(zip_path), "report_path": str(report_copy), "download_name": download_name,
        "report_name": download_name.rsplit(".", 1)[0] + " - status.xlsx",
        "selected": len(ctx.rows), "left_out": len(ctx.left_out), "counts": dict(counts),
        "pdf_maker": "word" if uses_word(ctx.spec) else "drawn",
        "size_mb": round(zip_path.stat().st_size / 1048576, 1),
    }
    if ctx.progress_cb:
        ctx.progress_cb(1.0, "Done")
    return result


def preview(spec: dict, db) -> dict:
    """What a run would make, without making it: who the names match and how many invoices are in the period."""
    ctx = Context(spec, None, need_assets=False)
    try:
        choose(ctx, db)
    except InterruptedError:
        raise JobUserError("Cancelled")
    except ErpUnavailable as exc:
        raise JobUserError(str(exc))
    except JobUserError:
        if not ctx.rows:            # "too many invoices" still gets its counts shown; other problems are the answer
            raise
    per_customer = collections.Counter((str(r["Customer Code"]), r["Customer ERP Name"]) for r in ctx.rows)
    by_reason = collections.Counter(r["Selected by"].split(" '")[0] for r in ctx.rows)
    return {
        "selected": len(ctx.rows),
        "by_reason": dict(by_reason),
        "customers": [{"code": code, "name": name, "invoices": n} for (code, name), n in
                      sorted(per_customer.items(), key=lambda kv: (-kv[1], kv[0]))[:100]],
        "customer_count": len(per_customer),
        "names": {typed: len(rows) for typed, rows in ctx.matched.items()},
        "no_match": ctx.no_match,
        "left_out": [{"row": r[0], "gst": r[1], "invoice_no": r[2], "why": r[3]} for r in ctx.left_out[:50]],
        "left_out_count": len(ctx.left_out),
        "sample": [{"gst": r["gst"], "invoice_no": r["Invoice No"], "date": r["Invoice Date"].date().isoformat()
                    if hasattr(r["Invoice Date"], "date") and r["Invoice Date"] else None,
                    "customer": r["Customer ERP Name"], "selected_by": r["Selected by"]} for r in ctx.rows[:30]],
        "too_many": len(ctx.rows) > max_invoices(spec),
        "max_invoices": max_invoices(spec),
    }
