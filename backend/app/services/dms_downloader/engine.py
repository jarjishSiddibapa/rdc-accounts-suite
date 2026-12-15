"""One run: every listed invoice number is searched in the DMS, matched on the document's Invoice Number field,
downloaded, and reported (found / not found / several vendors / failed) in an Excel sheet that goes into the zip."""

from __future__ import annotations

import datetime as dt
import io
import logging
import re
import time
import zipfile
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from .portal import Hit, Portal, PortalError, PortalGone, Session
from app.services.xlsx_autofit import autofit_xlsx

logger = logging.getLogger(__name__)

DOWNLOADED = "Downloaded"
NOT_FOUND = "Not found in DMS"
SEVERAL = "Not downloaded - several documents"
CHECK = "Downloaded - please check"                              # only rows that name a vendor
OTHERS = "Not downloaded - other vendors have this number"       # only rows that name a vendor
CHECK_FOLDER = "_please check/"
FAILED = "Download failed"
NOT_RUN = "Not checked"
COLORS = {DOWNLOADED: "FFE2F0D9", CHECK: "FFFFD966", OTHERS: "FFFCE4D6", NOT_FOUND: "FFF8CBAD", SEVERAL: "FFFFE699", FAILED: "FFF4B084", NOT_RUN: "FFD9D9D9"}
REPORT_NAME = "DMS download report.xlsx"
PAUSE = 0.25                                    # between portal requests: one person's pace, not a flood


def norm(value: str | None) -> str:
    """Invoice numbers compared as the DMS user means them: no case, no spaces, one slash, no leading zeros."""
    text = re.sub(r"\s+", "", (value or "").upper())
    text = re.sub(r"/+", "/", text)
    return re.sub(r"^0+(?=\d)", "", text)


def search_text(invoice: str) -> str:
    """What is typed into the DMS search box: the number with spaces trimmed and doubled slashes made single."""
    return re.sub(r"/+", "/", re.sub(r"\s+", " ", invoice).strip())


def choose(invoice: str, hits: list[Hit], max_docs: int) -> tuple[str, list[Hit], str]:
    """-> (status, documents to download, remark) for one listed invoice with no vendor named."""
    want = norm(invoice)
    exact = [h for h in hits if h.invoice_no is not None and norm(h.invoice_no) == want]
    if not exact:
        if hits:
            names = ", ".join(sorted({h.invoice_no or h.file_name for h in hits})[:5])
            return NOT_FOUND, [], (f"No document has this as its Invoice Number. The search found {len(hits)} other "
                                   f"document(s) mentioning it (e.g. {names}).")
        return NOT_FOUND, [], "The DMS search for this number found no documents."
    notes = []
    differing = sorted({h.invoice_no for h in exact if h.invoice_no and h.invoice_no.strip().upper() != invoice.strip().upper()})
    if differing:
        notes.append("Written in the DMS as " + ", ".join(differing) + ".")
    if len(exact) > max_docs:
        parties = "; ".join(h.details(120) or h.file_name for h in exact[:8])
        return SEVERAL, [], (f"{len(exact)} documents have this invoice number (more than {max_docs}). Add the vendor "
                             f"name or GSTIN in its row to pick one, or raise the limit. First ones: {parties}" + (" " + " ".join(notes) if notes else ""))
    if len(exact) > 1:
        notes.append(f"{len(exact)} documents have this invoice number: all downloaded.")
    return DOWNLOADED, exact, " ".join(notes)


def _safe(name: str, limit: int = 120) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(" .") or "document"
    return name[:limit]


STATUSES = (DOWNLOADED, CHECK, OTHERS, NOT_FOUND, SEVERAL, FAILED, NOT_RUN)
HOW_NUMBERS = ("A number on its own was searched in the DMS; a document was kept only when its Invoice Number field is "
               "that number (capitals, spaces, doubled slashes and leading zeros ignored). A number with a vendor name "
               "or GSTIN keeps only that vendor's document: the number is also looked for among all of the vendor's "
               "documents, where it may be written a little differently. 'Please check' documents are in the folder "
               "'_please check'.")


def report_sheet(ws, rows: list[dict]) -> None:
    heads = ["#", "Row in your list", "Invoice number", "Vendor (from your list)", "Status", "Files", "DMS invoice number",
             "Details in the DMS", "Remarks"]
    ws.append(heads)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFFFF")
        c.fill = PatternFill("solid", fgColor="FF305496")
        c.alignment = Alignment(vertical="center", wrap_text=True)
    for n, r in enumerate(rows, 1):
        ws.append([n, r["row"], r["invoice"], r.get("vendor") or r.get("gstin") or "", r["status"], "\n".join(r.get("files") or []),
                   ", ".join(r.get("dms_numbers") or []), r.get("details") or "", r.get("remark") or ""])
        line = ws[ws.max_row]
        line[4].fill = PatternFill("solid", fgColor=COLORS.get(r["status"], "FFFFFFFF"))
        line[2].number_format = "@"
        for c in line:
            c.alignment = Alignment(vertical="top", wrap_text=True)
    for letter, width in zip("ABCDEFGHI", (5, 9, 24, 24, 26, 60, 22, 60, 70)):
        ws.column_dimensions[letter].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def write_report(rows: list[dict], meta: dict) -> bytes:
    wb = openpyxl.Workbook()
    wb.active.title = "Report"
    report_sheet(wb.active, rows)

    s = wb.create_sheet("Summary")
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    s.append(["Invoices in the list", len(rows)])
    for status in STATUSES:
        if counts.get(status):
            s.append([status, counts[status]])
    s.append(["Files downloaded", meta["files"]])
    s.append([])
    s.append(["Made on", meta["made_at"]])
    s["B" + str(s.max_row)].number_format = "dd-mm-yyyy hh:mm"
    s.append(["DMS", meta["url"]])
    s.append(["DMS ID used", meta["user_id"]])
    s.append(["Input file", meta["input_name"]])
    s.append(["How it matched", HOW_NUMBERS])
    s.column_dimensions["A"].width = 26
    s.column_dimensions["B"].width = 100
    for c in s["A"]:
        c.font = Font(bold=True)
    out = io.BytesIO()
    wb.save(out)
    autofit_xlsx(out)
    return out.getvalue()


def take_invoice(portal, r: dict, max_docs: int, zf: zipfile.ZipFile, used_names: set[str], vendors,
                 folder: str = "") -> int:
    """One invoice row: search, decide, download into the zip, fill in the row. -> files saved. A lost DMS session or
    browser is raised (the run stops); anything else is noted against the row."""
    saved = 0
    try:
        if r.get("vendor") or r.get("gstin"):
            from . import invoice_match

            status, chosen, remark = invoice_match.find(portal, r, max_docs, vendors)
        else:
            count, hits = portal.search(search_text(r["invoice"]))
            time.sleep(PAUSE)
            status, chosen, remark = choose(r["invoice"], hits, max_docs)
            if status == NOT_FOUND and count and count > len(hits):
                remark += f" The DMS said {count} document(s) found but showed {len(hits)}."
        r.update(status=status, remark=remark, dms_numbers=sorted({h.invoice_no for h in chosen if h.invoice_no}),
                 details=" | ".join(h.details() for h in chosen))
        where = folder + (CHECK_FOLDER if status == CHECK else "")
        failed = []
        for hit in chosen:
            try:
                for name, data in portal.download(hit):
                    target = _safe(f"{_safe(r['invoice'], 60)} - {name}")
                    stem, dot, ext = target.rpartition(".")
                    k = 2
                    while (where + target).lower() in used_names:
                        target = f"{stem} ({k}).{ext}" if dot else f"{target} ({k})"
                        k += 1
                    used_names.add((where + target).lower())
                    zf.writestr(where + target, data)
                    r["files"].append(where + target)
                    saved += 1
            except PortalGone:
                raise
            except PortalError as exc:
                failed.append(f"{hit.file_name or hit.doc_id}: {exc}")
            time.sleep(PAUSE)
        if failed:
            r["status"] = status if r["files"] else FAILED
            r["remark"] = (r["remark"] + " Could not download " + "; ".join(failed)).strip()
    except PortalError as exc:
        if isinstance(exc, PortalGone) or "ended the session" in str(exc):
            raise
        r.update(status=FAILED, remark=str(exc))
    return saved


def run(spec: dict, password: str, output_path: str, report_path: str, progress=lambda f, p: None,
        cancelled=lambda: False, portal_factory=Portal) -> dict:
    """spec: {url, user_id, rows, input_name, max_docs}. -> result for the page."""
    rows = [dict(r, status=NOT_RUN, files=[], remark="") for r in spec["rows"]]
    files_total = 0
    used_names: set[str] = set()
    from .invoice_match import Vendors

    vendors = Vendors(rows)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    stopped = ""
    progress(0.02, "Signing in to the DMS")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        try:
            with Session(spec["url"], spec["user_id"], password, factory=portal_factory) as portal:
                for i, r in enumerate(rows):
                    if cancelled():
                        from app.jobs import JobCancelled
                        raise JobCancelled("Job cancelled by user")      # leaving the with-block signs out first
                    progress(0.05 + 0.9 * i / max(1, len(rows)), f"Invoice {i + 1} of {len(rows)}: {r['invoice']}")
                    files_total += take_invoice(portal, r, spec["max_docs"], zf, used_names, vendors)
        except PortalError as exc:
            if not any(r["status"] != NOT_RUN for r in rows):
                raise                                     # nothing done: the page shows why (bad password, ID in use...)
            stopped = f"Stopped: {exc}"
        for r in rows:
            if r["status"] == NOT_RUN and stopped:
                r["remark"] = stopped
        meta = {"files": files_total, "made_at": dt.datetime.now().replace(microsecond=0), "url": spec["url"],
                "user_id": spec["user_id"], "input_name": spec.get("input_name") or ""}
        report = write_report(rows, meta)
        zf.writestr(REPORT_NAME, report)
    Path(report_path).write_bytes(report)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    progress(1.0, "Done")
    return {"counts": counts, "files": files_total, "total": len(rows), "stopped": stopped,
            "rows": [{k: r.get(k) for k in ("row", "invoice", "vendor", "status", "files", "remark")} for r in rows[:2000]]}
