"""The Excel invoice list: writing the blank input format and reading a filled one (.xlsx, .xlsm or .xlsb).

Port of app_input.py of the desktop app. A binary .xlsb list is read with ``pyxlsb`` (the desktop app asked Excel to
open it; the web version needs no Excel).
"""

from __future__ import annotations

import datetime as dt
import io
import re

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

SHEET = "Invoices"
# name, required, other headings accepted (earlier list layouts), width, what to type, example
COLUMNS = [
    ("GST Invoice No", True, ("GST_TAX_INVOICE_NUM", "GST Invoice Number", "GST Tax Invoice No", "Tax Invoice No",
                             "Tax Invoice Number"), 22, "GST tax invoice number. One invoice per row.", "14CH26ARS1630"),
    ("Invoice No", False, ("INVOICE_NUMBER", "Invoice Number", "AR Invoice No"), 16,
     "AR invoice number. Taken from ERP if left blank.", "411429"),
    ("Customer Code", False, ("ACCOUNT_NUMBER", "Account Number"), 16,
     "Names the sub-folder of the PDF. Taken from ERP if left blank.", "149752"),
    ("Customer ERP Name", False, ("CUSTOMER_NAME", "Customer Name"), 40,
     "Shown in the report. Taken from ERP if left blank.", "ABC CONSTRUCTIONS"),
    ("Invoice Date", False, ("INVOICE_DATE",), 15,
     "Shown in the report. The period filter always uses the invoice date held in ERP.", "15-11-2026"),
    ("Outstanding Amount", False, ("OUTSTANDING_AMOUNT",), 20,
     "Shown in the report. Stays blank if left blank.", "125000.00"),
]
MAX_ROWS = 20000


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
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = Border(left=edge, right=edge, top=edge, bottom=edge)
        letter = cell.column_letter
        ws.column_dimensions[letter].width = width
        # numbers typed in these columns must stay exactly as typed
        ws.column_dimensions[letter].number_format = ("dd-mm-yyyy" if name == "Invoice Date"
                                                       else "#,##0.00" if name == "Outstanding Amount" else "@")
    ws.row_dimensions[1].height = 22
    ws.freeze_panes = "A2"
    how = wb.create_sheet("How to fill")
    how.append(["Column", "Required?", "What to type", "Example"])
    for c in how[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFFFF"), PatternFill("solid", fgColor="FF1F3864")
    for name, required, _, _, text, example in COLUMNS:
        how.append([name, "Required" if required else "Optional", text, example])
    how.append([])
    how.append([f"Type the invoices on sheet '{SHEET}', from row 2. Keep the headings. The red heading is required."])
    how.append(["On the page, choose the From and To dates: only invoices dated in that period are made."])
    for letter, width in zip("ABCD", (22, 12, 82, 22)):
        how.column_dimensions[letter].width = width
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def text(v) -> str:
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return "" if v is None else str(v).strip()


def date(v):
    if isinstance(v, (dt.datetime, dt.date)):
        return dt.datetime(v.year, v.month, v.day)
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y", "%d %b %Y", "%Y-%m-%d", "%d-%m-%y", "%d-%b-%y"):
        try:
            return dt.datetime.strptime(text(v), fmt)
        except ValueError:
            pass
    return None


def amount(v):
    try:
        return float(str(v).replace(",", "")) if text(v) else None
    except ValueError:
        return None


def _xlsb(data: bytes) -> dict[str, list[tuple]]:
    from pyxlsb import open_workbook

    out: dict[str, list[tuple]] = {}
    try:
        with open_workbook(io.BytesIO(data)) as wb:
            for name in wb.sheets:
                with wb.get_sheet(name) as sheet:
                    rows = []
                    for row in sheet.rows():
                        values = [cell.v for cell in row]
                        while values and values[-1] is None:
                            values.pop()
                        rows.append(tuple(values))
                    out[name] = rows
    except Exception:
        raise InputError("The file could not be read as an Excel binary workbook (.xlsb).")
    return out


def _sheets(data: bytes, filename: str) -> dict[str, list[tuple]]:
    extension = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if extension == "xlsb":
        return _xlsb(data)
    if extension not in ("xlsx", "xlsm"):
        raise InputError("Choose an Excel file (.xlsx, .xlsm or .xlsb).")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    except Exception:
        raise InputError("The file could not be read as an Excel workbook.")
    try:
        return {ws.title: list(ws.iter_rows(values_only=True, max_row=MAX_ROWS + 20)) for ws in wb.worksheets}
    finally:
        wb.close()


def _header(rows):
    """(index of the heading row, {column name: position}) - looked for in the first 10 rows."""
    for i, row in enumerate(rows[:10]):
        found: dict[str, int] = {}
        for j, h in enumerate(row):
            name = NAMES.get(key(h))
            if name and name not in found:
                found[name] = j
        if "GST Invoice No" in found:
            return i, found
    return None, None


def read_input(data: bytes, filename: str, sheet: str | None = None):
    """-> (sheet used, sheets that have the heading, rows, repeats). rows: dicts with the six columns, 'gst', 'row'."""
    sheets = _sheets(data, filename)
    usable = [name for name, rows in sheets.items() if _header(rows)[0] is not None]
    if not usable:
        raise InputError("No sheet has a 'GST Invoice No' heading. Use 'Download input format' to get the layout.")
    if sheet not in usable:
        sheet = SHEET if SHEET in usable else usable[0]
    values = sheets[sheet]
    top, col = _header(values)
    rows, repeats, seen = [], [], set()
    for number, line in enumerate(values[top + 1:], top + 2):
        raw = {name: (line[j] if j < len(line) else None) for name, j in col.items()}
        gst = text(raw.get("GST Invoice No"))
        if not gst:
            if text(raw.get("Invoice No")):
                repeats.append((number, "", text(raw.get("Invoice No")), "The row has no GST invoice number"))
            continue
        r = {"gst": gst, "GST Invoice No": gst, "row": number,
             "Invoice No": text(raw.get("Invoice No")), "Customer Code": text(raw.get("Customer Code")),
             "Customer ERP Name": text(raw.get("Customer ERP Name")), "Invoice Date": date(raw.get("Invoice Date")),
             "Outstanding Amount": amount(raw.get("Outstanding Amount")), "Selected by": "Invoice number"}
        if gst in seen:
            repeats.append((number, gst, r["Invoice No"], "Listed more than once: made once, from its first row"))
            continue
        seen.add(gst)
        rows.append(r)
        if len(rows) > MAX_ROWS:
            raise InputError(f"The list has more than {MAX_ROWS:,} invoices. Split it into smaller lists.")
    return sheet, usable, rows, repeats


def lines_from_text(raw: str, commas: bool = True) -> list[str]:
    """Typed or pasted entries: one per line, or separated by commas, semicolons or tabs. Blank entries and repeats go.
    Customer names may hold commas, so for names ``commas=False`` splits at line ends, semicolons and tabs only."""
    seen, out = set(), []
    for part in re.split(r"[\n\r,;\t]+" if commas else r"[\n\r;\t]+", raw or ""):
        part = part.strip()
        if part and part.lower() not in seen:
            seen.add(part.lower())
            out.append(part)
    return out
