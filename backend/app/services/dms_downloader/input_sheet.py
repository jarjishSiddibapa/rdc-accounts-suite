"""The Excel list: the blank input format, and reading a filled one (.xlsx, .xlsm, .xlsb or .csv).

Each row asks for one thing, and a list may mix them:

* an invoice number alone: that invoice;
* an invoice number with a vendor name and/or GSTIN: that vendor's invoice of that number;
* a vendor name and/or GSTIN with no invoice number: that vendor's invoices ("All invoices", or "Sample invoices 5 for
  each F.Year"), for the financial years written on the sheet (cells such as 21-22), else every year.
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
GSTIN = "GSTIN"
REQUIRED = "Invoices required"
# name, other headings accepted, width, what to type, example
COLUMNS = [
    (INVOICE, ("Invoice No", "Invoice", "Invoice Num", "Inv No", "Invoice Needed", "Bill No", "Bill Number"), 28,
     "The vendor's invoice number, exactly as on the invoice. Leave it blank to ask for the vendor's invoices.",
     "KM/2026/72"),
    (VENDOR, ("Vendor", "Party", "Party Name", "Supplier", "Supplier Name", "Vendor Code", "Supplier's Legal Name",
              "Supplier Legal Name", "Legal Name", "Vendor Legal Name", "Trade Name"), 40,
     "With an invoice number: only this vendor's document is taken. Without one: this vendor's invoices.",
     "Alpha Traders"),
    (GSTIN, ("Supplier's GSTIN", "Supplier GSTIN", "Vendor GSTIN", "GST No", "GST Number", "GSTIN/UIN"), 22,
     "The vendor's GSTIN, if you have it. Works like the vendor name, alone or together with it.", "27ABCDE1234F1Z5"),
    (REQUIRED, ("Invoice required", "Required", "What to download", "Download"), 36,
     "Only for rows without an invoice number. 'All invoices' (also when blank) or 'Sample invoices 5 for each F.Year'.",
     "Sample invoices 5 for each F.Year"),
]
MAX_ROWS = 1000
SAMPLE_DEFAULT = 5
ALL, SAMPLE = "all", "sample"


class InputError(Exception):
    """A problem with the list that the user can fix."""


def key(heading) -> str:
    return re.sub(r"[^a-z0-9]", "", str(heading or "").lower())


NAMES = {key(h): name for name, others, *_ in COLUMNS for h in (name,) + others}
_FY = re.compile(r"^(?:FY\s*)?(?:20)?(\d{2})\s*[-/–]\s*(?:20)?(\d{2})$", re.IGNORECASE)


def template_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET
    edge = Side(style="thin", color="FFBFBFBF")
    for c, (name, _, width, _, _) in enumerate(COLUMNS, 1):
        cell = ws.cell(1, c, name)
        cell.font = Font(bold=True, color="FFFFFFFF")
        cell.fill = PatternFill("solid", fgColor="FFC00000" if name != REQUIRED else "FF1F3864")
        cell.alignment = Alignment(vertical="center")
        cell.border = Border(left=edge, right=edge, top=edge, bottom=edge)
        ws.column_dimensions[cell.column_letter].width = width
        ws.column_dimensions[cell.column_letter].number_format = "@"     # 0001245 stays 0001245
    ws.freeze_panes = "A2"
    how = wb.create_sheet("How to fill")
    how.append(["Column", "What to type", "Example"])
    for c in how[1]:
        c.font, c.fill = Font(bold=True, color="FFFFFFFF"), PatternFill("solid", fgColor="FF1F3864")
    for name, _, _, text_, example in COLUMNS:
        how.append([name, text_, example])
    how.append([])
    for line in (f"Type on sheet '{SHEET}', from row 2, one request per row. Keep the headings.",
                 "Every row needs at least one of: Invoice Number, Vendor Name, GSTIN (the red headings).",
                 "Rows of different kinds can be mixed in one list.",
                 "To keep only some financial years for vendor rows, write them in spare cells to the right, e.g. 21-22.",
                 f"Up to {MAX_ROWS:,} rows in one file."):
        how.append([line])
    for letter, width in zip("ABC", (20, 100, 34)):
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
        if INVOICE in found or GSTIN in found or VENDOR in found:
            return i, found
    return None, None


def fy_start(value) -> int | None:
    """'21-22', '2021-22', 'FY 21-22' -> 2021 (the year the financial year starts in April); else None."""
    m = _FY.match(text(value))
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    return 2000 + a if (a + 1) % 100 == b else None


def wanted(value) -> tuple[str, int]:
    """What to download for a vendor: ('all', 0) or ('sample', how many per financial year)."""
    words = text(value).lower()
    if "sample" in words:
        m = re.search(r"\d+", words)
        return SAMPLE, max(1, min(int(m.group()), 100)) if m else SAMPLE_DEFAULT
    return ALL, 0


_GSTIN = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]{3}$")


def _without_headings(values: list[tuple]) -> dict[str, int]:
    """What the first column of a list without headings holds: GSTINs, vendor names (no figure anywhere in them) or,
    as usual, invoice numbers."""
    cells = [text(line[0]) for line in values if line and text(line[0])]
    if all(_GSTIN.match(c.upper().replace(" ", "")) for c in cells):
        return {GSTIN: 0}
    return {INVOICE: 0} if any(ch.isdigit() for c in cells for ch in c) else {VENDOR: 0}


def read_list(data: bytes, filename: str) -> dict:
    """-> {mode: 'invoice' | 'vendor' | 'mixed', sheet, rows, repeats, years}.

    Invoice rows: {row, invoice, vendor[, gstin]}. Vendor rows: {row, vendor, gstin, wanted, per_year, required}.
    years: the financial years named on the sheet (cells such as 21-22), as start years, for the vendor rows; empty
    means every year."""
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
        values, top = sheets[sheet], -1
        col = _without_headings(values)

    def cell(line, name):
        j = col.get(name)
        return text(line[j]) if j is not None and j < len(line) else ""

    rows, repeats, seen = [], [], set()
    for number, line in enumerate(values[top + 1:], top + 2):
        line = line or ()
        invoice, vendor = cell(line, INVOICE), cell(line, VENDOR)
        gstin = cell(line, GSTIN).upper().replace(" ", "")
        if not invoice and not vendor and not gstin:
            continue
        marker = (invoice.upper(), vendor.upper(), gstin) if invoice else ("", gstin or vendor.upper())
        if marker in seen:
            repeats.append({"row": number, "invoice": invoice or vendor or gstin})
            continue
        seen.add(marker)
        if invoice:
            rows.append({"row": number, "invoice": invoice, "vendor": vendor, **({"gstin": gstin} if gstin else {})})
        else:
            mode, per_year = wanted(cell(line, REQUIRED))
            rows.append({"row": number, "vendor": vendor, "gstin": gstin, "wanted": mode, "per_year": per_year,
                         "required": cell(line, REQUIRED)})
        if len(rows) > MAX_ROWS:
            raise InputError(f"The list has more than {MAX_ROWS:,} rows. Split it into smaller lists.")
    if not rows:
        raise InputError("The list has nothing to download. Each row needs an invoice number, a vendor name or a GSTIN. "
                         "Use 'Download input format' for the layout.")
    kinds = {"invoice" if r.get("invoice") else "vendor" for r in rows}
    mode = "mixed" if len(kinds) == 2 else kinds.pop()
    years: list[int] = []
    if mode != "invoice":
        own = {col.get(n) for n in (INVOICE, VENDOR, GSTIN)}
        years = sorted({y for line in values[max(top, 0):] for j, v in enumerate(line or ()) if j not in own
                        and (y := fy_start(v))})
    return {"mode": mode, "sheet": sheet, "rows": rows, "repeats": repeats, "years": years}


def read_input(data: bytes, filename: str) -> tuple[str, list[dict], list[dict]]:
    """The invoice-number rows of a list -> (sheet used, rows, repeats)."""
    found = read_list(data, filename)
    rows = [r for r in found["rows"] if r.get("invoice")]
    if not rows:
        raise InputError("The list has no invoice numbers. Use 'Download input format' for the layout.")
    return found["sheet"], rows, found["repeats"]
