"""The status workbook: one row per chosen invoice, the delivery invoices, the rows left out, and the exact SQL.

Every date is a real Excel date (standing rule of the suite).
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from app.services.xlsx_autofit import autofit_xlsx

HEADS = ["Customer Code", "Customer ERP Name", "Invoice No", "GST Invoice No", "Invoice Date", "Outstanding Amount",
         "ERP Invoice Amount", "PDF Generated", "PDF File", "Invoice No found in PDF", "Invoice Amount found in PDF",
         "e-Invoice (IRN) in ERP", "Remarks", "PDF Source", "Selected by"]
WIDTHS = (14, 50, 12, 18, 13, 17, 17, 24, 55, 13, 13, 13, 110, 16, 34)
DELIVERY_HEADS = ["Customer Code", "Customer ERP Name", "Invoice No", "Listed GST Invoice No", "GST Invoice No",
                  "e-Invoice Amount", "PDF File", "Invoice No found in PDF", "Amount found in PDF", "Combined File"]
CELL_LIMIT = 32000          # an Excel cell holds 32,767 characters


def _head(ws, values, fill="FF1F3864"):
    ws.append(values)
    for c in ws[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFFFF"), PatternFill("solid", fgColor=fill)
        c.alignment = Alignment(wrap_text=True, vertical="center")


def _link(cell, target: str):
    if target:
        cell.hyperlink = target.replace("\\", "/")
        cell.style = "Hyperlink"


def _split(sql: str) -> list[str]:
    parts, cur = [], ""
    for line in sql.split("\n"):
        if cur and len(cur) + len(line) + 1 > CELL_LIMIT:
            parts.append(cur)
            cur = line
        else:
            cur = cur + "\n" + line if cur else line
    parts.append(cur)
    return parts


def period_note(spec: dict, ctx) -> str:
    start, end = (dt.date.fromisoformat(spec[k]) for k in ("start", "end"))
    chosen = []
    if spec.get("numbers") or spec.get("input"):
        chosen.append("the listed GST invoice numbers")
    if spec.get("codes"):
        chosen.append("every sales invoice of the listed customer codes")
    if spec.get("names"):
        chosen.append("every sales invoice of the customers matching the listed names")
    return (f"Invoices = {', '.join(chosen) or 'none chosen'} whose ERP invoice date is from {start:%d-%b-%Y} to "
            f"{end:%d-%b-%Y}. The period is a filter inside the queries (:p_start, :p_end). {len(ctx.rows)} invoices were "
            f"chosen; every other listed entry is on sheet 'Not generated' with the reason. Customer-wide choices take "
            "invoices of type INV that are complete; credit and debit memos are not invoices here. Blank Invoice No, "
            "Customer Code, Customer ERP Name and Invoice Date are taken from ERP.")


def write(ctx, path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Status"
    _head(ws, HEADS)
    for r in ctx.rows:
        s = ctx.status[r["gst"]]
        ws.append([s.get(h) for h in HEADS])
        n = ws.max_row
        ws.cell(n, 5).number_format = "dd-mmm-yyyy"
        ws.cell(n, 6).number_format = ws.cell(n, 7).number_format = "#,##0.00"
        _link(ws.cell(n, 9), s.get("PDF File") or "")
    for col, w in zip("ABCDEFGHIJKLMNO", WIDTHS):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{openpyxl.utils.get_column_letter(len(HEADS))}{max(ws.max_row, 1)}"

    if ctx.deliveries:
        wd = wb.create_sheet("Delivery invoices")
        _head(wd, DELIVERY_HEADS)
        for d in ctx.deliveries:
            wd.append([d.get(h) for h in DELIVERY_HEADS])
            k = wd.max_row
            wd.cell(k, 6).number_format = "#,##0.00"
            _link(wd.cell(k, 7), d.get("PDF File") or "")
            _link(wd.cell(k, 10), d.get("Combined File") or "")
        for c, w in zip("ABCDEFGHIJ", (14, 55, 12, 20, 18, 17, 45, 13, 13, 80)):
            wd.column_dimensions[c].width = w
        wd.freeze_panes = "A2"
        wd.auto_filter.ref = f"A1:J{wd.max_row}"

    if ctx.left_out:
        wl = wb.create_sheet("Not generated")
        _head(wl, ["Row in list", "GST Invoice No", "Invoice No", "Why no PDF was made"])
        for row in sorted(ctx.left_out, key=lambda x: (x[0] is None, x[0] or 0, str(x[1]))):
            wl.append(list(row))
        for c, w in zip("ABCD", (12, 22, 16, 100)):
            wl.column_dimensions[c].width = w
        wl.freeze_panes = "A2"
        wl.auto_filter.ref = f"A1:D{wl.max_row}"

    sq = wb.create_sheet("SQL queries")
    sq.cell(1, 1, "SQL queries used to prepare this workbook (Oracle EBS R12.2, schema APPS)").font = Font(bold=True, size=13)
    counts = {k: sum(1 for s in ctx.status.values() if s["PDF Generated"] == k) for k in
              ("Yes", "No", "Incomplete - do not send")}
    notes = [period_note(ctx.spec, ctx)] + ctx.notes + [
        "The PDFs are GENERATED from ERP data with the RDC GST invoice layout. They are not scanned copies and carry no "
        "customer signature or stamp. Files attached in ERP are not copied.",
        "A batch-record PDF needs a batch record for the same sales order; invoices without one are made from the "
        "standard AR tables (RA_CUSTOMER_TRX_ALL / LINES, JAI tax, e-invoice). Fields held only on a batch record "
        "(vehicle no., batch no., mix details, time, order / cumulative quantity) are blank there.",
        f"{counts['Yes']} rows are marked 'Yes', {counts['Incomplete - do not send']} 'Incomplete - do not send' (kept in "
        f"'incomplete-pdfs (do not send)'), {counts['No']} 'No' (see Remarks).",
        "After-run checks (title, printed IRN, signed e-invoice QR, number and amount): " + (
            "; ".join(f"{ctx_kind} {n}" for ctx_kind, n in ctx.final_counts.items()) or "no findings") + ".",
    ]
    r = 1
    for note in notes:
        r += 1
        sq.cell(r, 1, note)
    r += 2
    for c, h in enumerate(["Sr", "Worksheet it feeds", "Used for", "Bind variables (first run)", "Times run", "Exact SQL"], 1):
        cell = sq.cell(r, c, h)
        cell.font, cell.fill = Font(bold=True, color="FFFFFFFF"), PatternFill("solid", fgColor="FF7030A0")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    serial = 0
    for entry in ctx.erp.log.entries.values():
        parts = _split(entry["sql"])
        for i, part in enumerate(parts, 1):
            serial += 1
            r += 1
            purpose = entry["purpose"] + (f" - PART {i} of {len(parts)} (join the parts in order)" if len(parts) > 1 else "")
            for c, v in enumerate([serial, entry["sheet"], purpose, entry["binds"], entry["n"], part], 1):
                sq.cell(r, c, v).alignment = Alignment(wrap_text=True, vertical="top")
            sq.cell(r, 6).font = Font(name="Consolas", size=10)
    for col, w in zip("ABCDEF", [6, 28, 48, 38, 10, 120]):
        sq.column_dimensions[col].width = w
    wb.save(path)
    autofit_xlsx(path)
