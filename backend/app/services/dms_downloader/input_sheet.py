"""The Excel invoice list: the blank input format, and reading a filled one (.xlsx, .xlsm, .xlsb or .csv).

One invoice number per row. A second column may name the vendor: it is used only when the DMS holds several
documents with the same invoice number (for example 001), to keep the vendor's own.
"""

from __future__ import annotations

import csv
import io
import re

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

SHEET = "Invoices"
INVOICE = "Invoice Number"
VENDOR = "Vendor Name"
# name, required, other headings accepted, width, what to type, example
COLUMNS = [
    (INVOICE, True, ("Invoice No", "Invoice", "Invoice Num", "Inv No", "Invoice Needed", "Bill No", "Bill Number"), 28,
     "The vendor's invoice number, exactly as on the invoice. One per row.", "KM/2026/72"),
    (VENDOR, False, ("Vendor", "Party", "Party Name", "Supplier", "Supplier Name", "Vendor Code"), 40,
     "Optional. Used only when several vendors have the same invoice number: the document whose details "
     "contain these words is kept.", "Kalpataru"),
]
MAX_ROWS = 1000


class InputError(Exception):
    """A problem with the list that the user can fix."""


def key(heading) -> str:
    return re.sub(r"[^a-z0-9]", "", str(heading or "").lower())


NAMES = {key(h): name for name, _, others, *_ in COLUMNS for h in (name,) + others}


def template_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET
    edge = Side(style="thin", color="FFBFBFBF")
    for c, (name, required, _, width, _, _) in enumerate(COLUMNS, 1):
        cell = ws.cell(1, c, name)
        cell.font = Font(bold=True, color="FFFFFFFF")
        cell.fill = PatternFill("solid", fgColor="FFC00000" if required else "FF1F3864")
        cell.alignment = Alignment(vertical="center")
        cell.border = Border(left=edge, right=edge, top=edge, bottom=edge)
        ws.column_dimensions[cell.column_letter].width = width
        ws.column_dimensions[cell.column_letter].number_format = "@"     # 0001245 stays 0001245
    ws.freeze_panes = "A2"
    how = wb.create_sheet("How to fill")
    how.append(["Column", "Required?", "What to type", "Example"])
    for c in how[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFFFF"), PatternFill("solid", fgColor="FF1F3864")
    for name, required, _, _, text_, example in COLUMNS:
        how.append([name, "Required" if required else "Optional", text_, example])
    how.append([])
    how.append([f"Type the invoice numbers on sheet '{SHEET}', from row 2, one per row. Keep the headings."])
    how.append([f"Up to {MAX_ROWS:,} invoices in one file. A list without headings also works: the first column is read."])
    for letter, width in zip("ABCD", (18, 12, 90, 16)):
        how.column_dimensions[letter].width = width
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def text(v) -> str:
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return "" if v is None else str(v).strip()


def _sheets(data: bytes, filename: str) -> dict[str, list[tuple]]:
    extension = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if extension == "csv":
        raw = data.decode("utf-8-sig", errors="replace")
        return {"CSV": [tuple(r) for r in csv.reader(io.StringIO(raw))][: MAX_ROWS + 20]}
    if extension == "xlsb":
        from app.services.sales_invoices.input_sheet import InputError as SalesInputError, _xlsb
        try:
            return _xlsb(data)
        except SalesInputError as exc:
            raise InputError(str(exc)) from exc
    if extension not in ("xlsx", "xlsm"):
        raise InputError("Choose an Excel file (.xlsx, .xlsm, .xlsb) or a .csv file.")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    except Exception:
        raise InputError("The file could not be read as an Excel workbook.")
    try:
        return {ws.title: list(ws.iter_rows(values_only=True, max_row=MAX_ROWS + 20)) for ws in wb.worksheets}
    finally:
        wb.close()


def _header(rows):
    """(index of the heading row, {column name: position}) looked for in the first 10 rows, or (None, None)."""
    for i, row in enumerate(rows[:10]):
        found: dict[str, int] = {}
        for j, h in enumerate(row or ()):
            name = NAMES.get(key(h))
            if name and name not in found:
                found[name] = j
        if INVOICE in found:
            return i, found
    return None, None


def read_input(data: bytes, filename: str) -> tuple[str, list[dict], list[dict]]:
    """-> (sheet used, rows, repeats). rows: {row, invoice, vendor}. A sheet without the heading: its first column."""
    sheets = _sheets(data, filename)
    if not any(any(text(v) for v in r or ()) for rows in sheets.values() for r in rows):
        raise InputError("The file is empty.")
    usable = [name for name, rows in sheets.items() if _header(rows)[0] is not None]
    if usable:
        sheet = SHEET if SHEET in usable else usable[0]
        values = sheets[sheet]
        top, col = _header(values)
    else:                                       # no headings: the first sheet with something in it, its first column
        sheet = next(name for name, rows in sheets.items() if any(any(text(v) for v in r or ()) for r in rows))
        values, top, col = sheets[sheet], -1, {INVOICE: 0}
    rows, repeats, seen = [], [], set()
    for number, line in enumerate(values[top + 1:], top + 2):
        line = line or ()
        invoice = text(line[col[INVOICE]] if col[INVOICE] < len(line) else None)
        vendor = text(line[col[VENDOR]] if VENDOR in col and col[VENDOR] < len(line) else None)
        if not invoice:
            continue
        marker = (invoice.upper(), vendor.upper())
        if marker in seen:
            repeats.append({"row": number, "invoice": invoice})
            continue
        seen.add(marker)
        rows.append({"row": number, "invoice": invoice, "vendor": vendor})
        if len(rows) > MAX_ROWS:
            raise InputError(f"The list has more than {MAX_ROWS:,} invoices. Split it into smaller lists.")
    if not rows:
        raise InputError("The list has no invoice numbers. Use 'Download input format' for the layout.")
    return sheet, rows, repeats
