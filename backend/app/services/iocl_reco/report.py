"""The IOCL reconciliation workbook.

Summary  opening and closing balance (statement, books left empty, difference), then sum of amount by location and
         vendor with a subtotal per location and the total: all formulas over the Data sheet.
Pivot    a real Excel PivotTable (Location, Vendor Name; Sum of Amount) over the Data sheet.
Data     the statement's Sale rows with Vendor Name, Location and Vehicle Type added from the card mapping.
"""

from __future__ import annotations

import collections
import datetime as _dt

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.services.xlsx_autofit import autofit_xlsx
from app.services.xlsx_formula_cache import cache_formula_values, inject_cached_values
from app.services.xlsx_formulas import column_ref, set_formula, sum_ifs

from . import pivot
from .statement import CARD_HEADING, Statement, card_of

UNMAPPED = "Unmapped"
ADDED = ("Vendor Name", "Location", "Vehicle Type")          # the order of the working file
MONEY = '_ * #,##0.00_ ;_ * \\-#,##0.00_ ;_ * "-"??_ ;_ @_ '
_HEAD_FILL = PatternFill("solid", fgColor="B3EBF2")
_BOLD = Font(bold=True)
_EDGE = Side(style="thin", color="7F9BA3")
_BOX = Border(left=_EDGE, right=_EDGE, top=_EDGE, bottom=_EDGE)


def unmapped_cards(statement: Statement, cards: dict[str, dict]) -> list[dict]:
    """The cards of the statement that have no location or vendor yet, largest amount first."""
    found: dict[str, dict] = {}
    for row in statement.sales:
        card = card_of(row[CARD_HEADING])
        mapping = cards.get(card)
        if mapping and mapping["location"] and mapping["vendor_name"]:
            continue
        item = found.setdefault(card, {
            "card_no": card, "vehicle_no": str(row.get("Vehicle No. (Card)", "")), "count": 0, "amount": 0.0,
            "state": str(row.get("State", "")), "place": str(row.get("Location", "")),
            "pump": str(row.get("Merchant Name", "")),
        })
        item["count"] += 1
        item["amount"] = round(item["amount"] + row["Amount"], 2)
    return sorted(found.values(), key=lambda c: (-c["amount"], c["card_no"]))


def _spellings(values) -> dict[str, str]:
    """One spelling per name: "northtown" and "Northtown" are one location; the most used way of writing it wins, and on a tie
    the one with more capitals."""
    counts: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for value in values:
        counts[value.casefold()][value] += 1
    return {key: max(counter, key=lambda v: (counter[v], sum(c.isupper() for c in v), v))
            for key, counter in counts.items()}


def mapped_rows(statement: Statement, cards: dict[str, dict]) -> list[dict]:
    """The Sale rows with the three added columns."""
    empty = {"location": "", "vendor_name": "", "vehicle_type": ""}
    added = []
    for row in statement.sales:
        mapping = cards.get(card_of(row[CARD_HEADING]), empty)
        added.append((mapping["vendor_name"] or UNMAPPED, mapping["location"] or UNMAPPED, mapping["vehicle_type"]))
    vendors, places = _spellings(a[0] for a in added), _spellings(a[1] for a in added)
    return [{"row": row, "Vendor Name": vendors[v.casefold()], "Location": places[p.casefold()], "Vehicle Type": k}
            for row, (v, p, k) in zip(statement.sales, added)]


def summarise(rows: list[dict]) -> list[dict]:
    """Location -> vendors, both in alphabetical order (capitals ignored), as the pivot lists them."""
    totals: dict[str, dict[str, float]] = collections.defaultdict(lambda: collections.defaultdict(float))
    for item in rows:
        totals[item["Location"]][item["Vendor Name"]] += item["row"]["Amount"]
    return [{"location": place,
             "total": round(sum(totals[place].values()), 2),
             "vendors": [{"vendor": v, "amount": round(totals[place][v], 2)}
                         for v in sorted(totals[place], key=str.casefold)]}
            for place in sorted(totals, key=str.casefold)]


def _write_text(cell, value: str) -> None:
    cell.value = value
    if value.startswith("="):
        cell.data_type = "s"                                 # text from the statement, never a formula


def _data_sheet(sheet, statement: Statement, rows: list[dict]) -> list[str]:
    headings = list(statement.columns) + list(ADDED)
    sheet.append(headings)
    for cell in sheet[1]:
        cell.font, cell.fill, cell.border = _BOLD, _HEAD_FILL, _BOX
        cell.alignment = Alignment(vertical="center")
    for r, item in enumerate(rows, start=2):
        values = [item["row"].get(name, "") for name in statement.columns] + [item[name] for name in ADDED]
        for c, value in enumerate(values, start=1):
            cell = sheet.cell(row=r, column=c)
            if isinstance(value, str):
                _write_text(cell, value)
            else:
                cell.value = value
                if isinstance(value, _dt.datetime):
                    cell.number_format = "dd-mmm-yyyy hh:mm:ss"
                elif isinstance(value, float):
                    cell.number_format = "#,##0.00"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(headings))}{len(rows) + 1}"
    return headings


def _summary_sheet(sheet, statement: Statement, tree: list[dict], rows: list[dict], headings: list[str]) -> None:
    last = len(rows) + 1
    # the added columns come last: the statement has a "Location" column of its own (the petrol pump's)
    vendor_area = column_ref("Data", len(headings) - 2, 2, last)
    place_area = column_ref("Data", len(headings) - 1, 2, last)
    amount_area = column_ref("Data", headings.index("Amount") + 1, 2, last)

    def box(cell, bold=False, fill=False, money=False):
        cell.border = _BOX
        if bold:
            cell.font = _BOLD
        if fill:
            cell.fill = _HEAD_FILL
        if money:
            cell.number_format = MONEY

    for column, title in zip("BCDE", (None, "As Per Statement", "As Per Books", "Difference")):
        sheet[f"{column}2"] = title
        box(sheet[f"{column}2"], bold=True, fill=True)
    for r, label, value in ((3, "Op Balance", statement.opening), (4, "Cl Balance", statement.closing)):
        sheet[f"B{r}"] = label
        box(sheet[f"B{r}"], bold=True)
        sheet[f"C{r}"] = value
        box(sheet[f"C{r}"], money=True)
        box(sheet[f"D{r}"], money=True)                       # "As Per Books" is typed in by the accounts team
        set_formula(sheet[f"E{r}"], f'=IF(D{r}="","",C{r}-D{r})', "")
        box(sheet[f"E{r}"], money=True)

    r = 6
    for column, title in zip("BCD", ("Location", "Vendor Name", "Sum of Amount")):
        sheet[f"{column}{r}"] = title
        box(sheet[f"{column}{r}"], bold=True, fill=True)
    subtotals = []
    for place in tree:
        r += 1
        _write_text(sheet[f"B{r}"], place["location"])
        sheet[f"B{r}"].font = _BOLD
        for column in "BCD":
            sheet[f"{column}{r}"].border = _BOX
        first = r + 1
        for vendor in place["vendors"]:
            r += 1
            _write_text(sheet[f"C{r}"], vendor["vendor"])
            set_formula(sheet[f"D{r}"],
                        sum_ifs(amount_area, [(place_area, place["location"]), (vendor_area, vendor["vendor"])]),
                        vendor["amount"])
            box(sheet[f"D{r}"], money=True)
            sheet[f"B{r}"].border = sheet[f"C{r}"].border = _BOX
        r += 1
        set_formula(sheet[f"D{r}"], f"=SUM(D{first}:D{r - 1})", place["total"])
        box(sheet[f"D{r}"], bold=True, money=True)
        sheet[f"B{r}"].border = sheet[f"C{r}"].border = _BOX
        subtotals.append(f"D{r}")
    r += 1
    sheet[f"C{r}"] = "TOTAL"
    # written as additions: SUM() takes at most 255 arguments
    set_formula(sheet[f"D{r}"], "=" + "+".join(subtotals), round(sum(p["total"] for p in tree), 2))
    box(sheet[f"B{r}"], fill=True)
    box(sheet[f"C{r}"], bold=True, fill=True)
    box(sheet[f"D{r}"], bold=True, fill=True, money=True)


def build(statement: Statement, cards: dict[str, dict], path) -> dict:
    """Write the workbook to ``path``. Returns {"tree": [...], "total": ...} for the page."""
    rows = mapped_rows(statement, cards)
    tree = summarise(rows)

    book = openpyxl.Workbook()
    summary = book.active
    summary.title = "Summary"
    pivot_sheet = book.create_sheet("Pivot")
    data = book.create_sheet("Data")

    headings = _data_sheet(data, statement, rows)
    _summary_sheet(summary, statement, tree, rows, headings)
    pivot.write_cells(pivot_sheet, tree)

    cached = cache_formula_values(book)
    book.save(path)
    inject_cached_values(str(path), cached)
    autofit_xlsx(path)
    pivot.attach(path, headings, rows, tree)
    return {"tree": tree, "total": round(sum(p["total"] for p in tree), 2)}
