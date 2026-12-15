"""Fill the bank statement itself: the party name goes into "Bank Party Name" and the HUNDI number into
"ERP Doc No" on every NEFT and FT row; every other row and cell is left as it was.

The HDFC statement comes as an old binary .xls. It is copied cell by cell, with its formatting (fonts, fills,
borders, number formats, column widths, row heights, frozen panes, merged cells) and every sheet, into an .xlsx
with xlsxwriter - no Excel or other installed software, and no library beyond those the suite already uses. An
.xlsx/.xlsm statement is filled in place with openpyxl. A CSV / HTML / .xlsb list is written plainly.

The two columns are found by their headings on the "Transaction Description" heading row; when a heading is
missing it is added after the last heading. A misspelt party heading (HDFC's sheet says "Bank Pafrty Name") is
written correctly as "Bank Party Name".
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.jobs import JobUserError
from app.services import tabular_input
from app.services.xlsx_autofit import autofit_xlsx

from . import HEADING, MAX_ROWS, Split, split_description

PARTY_HEADING = "Bank Party Name"
DOC_HEADING = "ERP Doc No"
_SEARCH_ROWS = 40


def _norm(value) -> str:
    return re.sub(r"[^a-z]", "", str(value or "").lower())


def _is_description(value) -> bool:
    return _norm(value) == "transactiondescription"


def _is_party(value) -> bool:
    # the bank's sheet spells it "Bank Pafrty Name"
    text = _norm(value)
    return text.startswith("bankp") and text.endswith("name") and "rty" in text


def _is_doc(value) -> bool:
    return _norm(value) in {"erpdocno", "erpdocnumber", "erpdocumentno", "erpdocumentnumber"}


@dataclass
class Layout:
    heading_row: int          # 0-based
    desc_col: int
    party_col: int | None
    doc_col: int | None
    last_heading_col: int


def _layout(rows) -> Layout | None:
    """rows: the first rows of a sheet, each a list of cell values (0-based)."""
    for r, values in enumerate(rows):
        desc = next((c for c, v in enumerate(values) if _is_description(v)), None)
        if desc is None:
            continue
        party = next((c for c, v in enumerate(values) if _is_party(v)), None)
        doc = next((c for c, v in enumerate(values) if _is_doc(v)), None)
        last = max((c for c, v in enumerate(values) if str(v if v is not None else "").strip()), default=desc)
        return Layout(r, desc, party, doc, last)
    return None


def _place(layout: Layout) -> tuple[int, int, list[tuple[int, str]]]:
    """The party and doc columns, and the headings that must be added."""
    added = []
    nxt = layout.last_heading_col + 1
    party, doc = layout.party_col, layout.doc_col
    if party is None:
        party, nxt = nxt, nxt + 1
        added.append((party, PARTY_HEADING))
    if doc is None:
        doc = nxt
        added.append((doc, DOC_HEADING))
    return party, doc, added


def doc_value(hundi: str):
    """A plain number when it is one (no leading zero, at most 15 digits, so nothing is lost); else the text."""
    if hundi.isdigit() and len(hundi) <= 15 and not hundi.startswith("0"):
        return int(hundi)
    return hundi


@dataclass
class Filled:
    sheet: str
    heading_row: int                       # 1-based, as Excel shows it
    sheets_with_column: list[str]
    rows: list[Split] = field(default_factory=list)            # every data row, in order
    filled: list[tuple[int, Split]] = field(default_factory=list)   # (Excel row number, split) of NEFT/FT rows
    added_headings: list[str] = field(default_factory=list)


def _cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        if value != value:
            return ""
        if value.is_integer():
            return str(int(value))
    return str(value)


def _pick(found: dict[str, Layout], names: list[str], sheet: str | None, shown: str) -> str:
    if sheet:
        if sheet not in names:
            raise JobUserError(f"'{shown}' has no sheet named '{sheet}'.")
        if sheet not in found:
            raise JobUserError(f"The sheet '{sheet}' of '{shown}' has no column headed '{HEADING}'.")
        return sheet
    for name in names:
        if name in found:
            return name
    raise JobUserError(
        f"No column headed '{HEADING}' was found in '{shown}'. Upload the bank statement as it came from the bank "
        "(download the input format to see the layout)."
    )


def _split_rows(values: list, first_excel_row: int, result: Filled) -> None:
    texts = [_cell_text(v) for v in values]
    end = len(texts)
    while end and not texts[end - 1].strip():
        end -= 1
    if end > MAX_ROWS:
        raise JobUserError(f"The statement has {end:,} rows; up to {MAX_ROWS:,} can be filled at a time.")
    for i, text in enumerate(texts[:end]):
        row = split_description(text)
        result.rows.append(row)
        if row.kind in ("NEFT", "FT"):
            result.filled.append((first_excel_row + i, row))


# ── .xls: copy with formatting into .xlsx ──────────────────────────────────────────────────────────────────────────

_H_ALIGN = {1: "left", 2: "center", 3: "right", 4: "fill", 5: "justify", 6: "center_across", 7: "distributed"}
_V_ALIGN = {0: "top", 1: "vcenter", 2: "bottom", 3: "vjustify", 4: "vdistributed"}


def _rgb(book, index) -> str | None:
    rgb = book.colour_map.get(index)
    return "#%02X%02X%02X" % rgb if rgb else None


def _xf_format(book, xf, cache: dict, workbook, xf_index: int):
    if xf_index in cache:
        return cache[xf_index]
    props: dict = {}
    font = book.font_list[xf.font_index]
    props.update(font_name=font.name, font_size=font.height / 20)
    if font.bold:
        props["bold"] = True
    if font.italic:
        props["italic"] = True
    if font.underline_type:
        props["underline"] = {1: 1, 2: 2, 0x21: 33, 0x22: 34}.get(font.underline_type, 1)
    if font.struck_out:
        props["font_strikeout"] = True
    colour = _rgb(book, font.colour_index)
    if colour and colour != "#000000":
        props["font_color"] = colour
    fmt = book.format_map.get(xf.format_key)
    if fmt and fmt.format_str and fmt.format_str != "General":
        props["num_format"] = fmt.format_str
    background = xf.background
    if background.fill_pattern:
        fill = _rgb(book, background.pattern_colour_index)
        if fill:
            props.update(pattern=1, bg_color=fill)
    border = xf.border
    for side in ("left", "right", "top", "bottom"):
        style = getattr(border, f"{side}_line_style")
        if style:
            props[side] = style
            side_colour = _rgb(book, getattr(border, f"{side}_colour_index"))
            if side_colour and side_colour != "#000000":
                props[f"{side}_color"] = side_colour
    align = xf.alignment
    if align.hor_align in _H_ALIGN:
        props["align"] = _H_ALIGN[align.hor_align]
    if align.vert_align in _V_ALIGN and align.vert_align != 2:
        props["valign"] = _V_ALIGN[align.vert_align]
    if align.text_wrapped:
        props["text_wrap"] = True
    if align.indent_level:
        props["indent"] = align.indent_level
    cache[xf_index] = workbook.add_format(props)
    return cache[xf_index]


def _fill_xls(src: str, out: str, sheet: str | None, shown: str, progress) -> Filled:
    import xlrd
    import xlsxwriter

    progress(0.05, "Opening the statement...")
    try:
        book = xlrd.open_workbook(src, formatting_info=True)
    except Exception as exc:  # noqa: BLE001
        raise JobUserError(f"'{shown}' could not be opened as an Excel 97-2003 (.xls) file: {exc}") from exc
    names = book.sheet_names()
    found = {}
    for sh in book.sheets():
        layout = _layout([sh.row_values(r) for r in range(min(_SEARCH_ROWS, sh.nrows))])
        if layout:
            found[sh.name] = layout
    chosen = _pick(found, names, sheet, shown)
    layout = found[chosen]
    target = book.sheet_by_name(chosen)
    party_col, doc_col, added = _place(layout)
    result = Filled(chosen, layout.heading_row + 1, list(found), added_headings=[h for _, h in added])
    progress(0.15, "Splitting the transaction descriptions...")
    _split_rows(target.col_values(layout.desc_col, layout.heading_row + 1), layout.heading_row + 2, result)

    workbook = xlsxwriter.Workbook(out, {"strings_to_numbers": False, "strings_to_formulas": False,
                                         "strings_to_urls": False})
    total_rows = max(1, sum(sh.nrows for sh in book.sheets()))
    written = 0
    try:
        cache: dict = {}
        for sh in book.sheets():
            ws = workbook.add_worksheet(sh.name[:31])
            for c, info in sh.colinfo_map.items():
                ws.set_column(c, c, info.width / 256, None, {"hidden": bool(info.hidden)})
            for r, info in sh.rowinfo_map.items():
                if info.height_mismatch or info.hidden:
                    ws.set_row(r, info.height / 20, None, {"hidden": bool(info.hidden)})
            merged_top_left = {(rlo, clo): (rhi - 1, chi - 1) for rlo, rhi, clo, chi in sh.merged_cells}
            merged_inside = {(r, c) for rlo, rhi, clo, chi in sh.merged_cells
                             for r in range(rlo, rhi) for c in range(clo, chi) if (r, c) != (rlo, clo)}
            for r in range(sh.nrows):
                written += 1
                progress(0.2 + 0.7 * written / total_rows,
                         f"Writing the filled statement: row {written:,} of {total_rows:,}...")
                for c in range(sh.ncols):
                    if (r, c) in merged_inside:
                        continue
                    kind = sh.cell_type(r, c)
                    value = sh.cell_value(r, c)
                    xf_index = sh.cell_xf_index(r, c)
                    fmt = _xf_format(book, book.xf_list[xf_index], cache, workbook, xf_index)
                    if (r, c) in merged_top_left:
                        lr, lc = merged_top_left[(r, c)]
                        ws.merge_range(r, c, lr, lc, "" if kind in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK) else value, fmt)
                        continue
                    if kind == xlrd.XL_CELL_TEXT:
                        ws.write_string(r, c, value, fmt)
                    elif kind == xlrd.XL_CELL_NUMBER:
                        ws.write_number(r, c, value, fmt)
                    elif kind == xlrd.XL_CELL_DATE:
                        try:
                            when = xlrd.xldate.xldate_as_datetime(value, book.datemode)
                        except Exception:  # noqa: BLE001 - a number Excel shows as a date but is out of range
                            ws.write_number(r, c, value, fmt)
                            continue
                        ws.write_datetime(r, c, when, fmt)
                    elif kind == xlrd.XL_CELL_BOOLEAN:
                        ws.write_boolean(r, c, bool(value), fmt)
                    elif kind == xlrd.XL_CELL_ERROR:
                        ws.write_string(r, c, xlrd.error_text_from_code.get(value, "#N/A"), fmt)
                    elif xf_index != 15 and xf_index != 0:   # a styled empty cell (fill, border) keeps its look
                        ws.write_blank(r, c, None, fmt)
            if sh.panes_are_frozen and (sh.horz_split_pos or sh.vert_split_pos):
                ws.freeze_panes(sh.horz_split_pos, sh.vert_split_pos)
            if sh.name != chosen:
                continue
            heading_fmt = _xf_format(book, book.xf_list[sh.cell_xf_index(layout.heading_row, layout.desc_col)],
                                     cache, workbook, sh.cell_xf_index(layout.heading_row, layout.desc_col))
            for col, title in added:
                ws.write_string(layout.heading_row, col, title, heading_fmt)
                ws.set_column(col, col, 18)
            if layout.party_col is not None and sh.cell_value(layout.heading_row, party_col) != PARTY_HEADING:
                own = sh.cell_xf_index(layout.heading_row, party_col)
                ws.write_string(layout.heading_row, party_col, PARTY_HEADING,
                                _xf_format(book, book.xf_list[own], cache, workbook, own))
            for excel_row, row in result.filled:
                r = excel_row - 1
                # an empty target cell takes the look of the row's description cell (the sheet's font)
                like = sh.cell_xf_index(r, layout.desc_col)
                party_fmt = _cell_format(sh, book, cache, workbook, r, party_col) or                     _xf_format(book, book.xf_list[like], cache, workbook, like)
                doc_fmt = _number_format(sh, book, cache, workbook, r, doc_col, like)
                if row.party:
                    ws.write_string(r, party_col, row.party, party_fmt)
                else:
                    ws.write_blank(r, party_col, None, party_fmt)
                value = doc_value(row.hundi)
                if isinstance(value, int):
                    ws.write_number(r, doc_col, value, doc_fmt)
                elif value:
                    ws.write_string(r, doc_col, value, doc_fmt)
                else:
                    ws.write_blank(r, doc_col, None, doc_fmt)
        progress(0.95, "Saving the filled statement...")
    finally:
        workbook.close()
        autofit_xlsx(out)
    return result


def _number_format(sh, book, cache, workbook, r, c, like):
    """The target cell's own look (or the row's description cell's), showing a whole number in full."""
    xf_index = sh.cell_xf_index(r, c) if r < sh.nrows and c < sh.ncols else 0
    if xf_index in (0, 15):
        xf_index = like
    key = ("whole", xf_index)
    if key not in cache:
        cache[key] = _with_whole_numbers(book, book.xf_list[xf_index], workbook)
    return cache[key]


def _with_whole_numbers(book, xf, workbook):
    holder: dict = {}
    fmt = _xf_format(book, xf, holder, workbook, -1)
    fmt.set_num_format("0")
    return fmt


def _cell_format(sh, book, cache, workbook, r, c):
    if r < sh.nrows and c < sh.ncols:
        xf_index = sh.cell_xf_index(r, c)
        if xf_index not in (0, 15):
            return _xf_format(book, book.xf_list[xf_index], cache, workbook, xf_index)
    return None


# ── .xlsx / .xlsm: fill in place ───────────────────────────────────────────────────────────────────────────────────

def _fill_xlsx(src: str, out: str, sheet: str | None, shown: str, progress) -> Filled:
    from copy import copy

    from openpyxl import load_workbook

    progress(0.05, "Opening the statement...")
    try:
        book = load_workbook(src)
    except Exception as exc:  # noqa: BLE001
        raise JobUserError(f"'{shown}' could not be opened as an Excel workbook: {exc}") from exc
    found = {}
    for ws in book.worksheets:
        rows = [[cell for cell in row] for row in
                ws.iter_rows(min_row=1, max_row=min(_SEARCH_ROWS, ws.max_row), min_col=1, values_only=True)]
        layout = _layout(rows)
        if layout:
            found[ws.title] = layout
    chosen = _pick(found, book.sheetnames, sheet, shown)
    layout = found[chosen]
    ws = book[chosen]
    party_col, doc_col, added = _place(layout)
    result = Filled(chosen, layout.heading_row + 1, list(found), added_headings=[h for _, h in added])
    first = layout.heading_row + 2
    values = [row[0] for row in ws.iter_rows(min_row=first, max_row=max(ws.max_row, first), min_col=layout.desc_col + 1,
                                             max_col=layout.desc_col + 1, values_only=True)]
    progress(0.45, "Splitting the transaction descriptions...")
    _split_rows(values, first, result)

    progress(0.55, "Filling in Bank Party Name and ERP Doc No...")
    heading = ws.cell(row=layout.heading_row + 1, column=layout.desc_col + 1)
    for col, title in added:
        cell = ws.cell(row=layout.heading_row + 1, column=col + 1, value=title)
        cell._style = copy(heading._style)
        ws.column_dimensions[cell.column_letter].width = 18
    party_heading = ws.cell(row=layout.heading_row + 1, column=party_col + 1)
    if layout.party_col is not None and party_heading.value != PARTY_HEADING:
        party_heading.value = PARTY_HEADING
    for excel_row, row in result.filled:
        ws.cell(row=excel_row, column=party_col + 1, value=row.party or None)
        doc = ws.cell(row=excel_row, column=doc_col + 1, value=doc_value(row.hundi) if row.hundi else None)
        if isinstance(doc.value, int):
            doc.number_format = "0"
    progress(0.7, "Saving the filled statement...")
    book.save(out)
    autofit_xlsx(out)
    return result


# ── anything else (CSV, HTML, .xlsb, a one-column list): written plainly ───────────────────────────────────────────

def _fill_plain(src: str, out: str, sheet: str | None, shown: str, progress) -> Filled:
    import xlsxwriter

    progress(0.05, "Reading the file...")
    grid = tabular_input.read_grid(src, sheet=sheet or None)
    rows = grid.where(grid.notna(), None).values.tolist()
    layout = _layout(rows[:_SEARCH_ROWS])
    name = sheet or "Statement"
    if layout is None:
        filled_cols = grid.dropna(how="all", axis=1)
        if filled_cols.shape[1] != 1:
            _pick({}, [name], None, shown)            # raises the "no column" message
        # a one-column list: give it a heading row
        col = list(grid.columns).index(filled_cols.columns[0])
        rows = [[None] * len(grid.columns)] + rows
        first_text = _norm(rows[1][col]) if len(rows) > 1 else ""
        if first_text in {"transactiondescription", "description", "narration", "particulars"}:
            rows.pop(0)
        rows[0][col] = HEADING
        layout = _layout(rows[:1])
    party_col, doc_col, added = _place(layout)
    result = Filled(name, layout.heading_row + 1, [], added_headings=[h for _, h in added])
    _split_rows([r[layout.desc_col] if layout.desc_col < len(r) else None for r in rows[layout.heading_row + 1:]],
                layout.heading_row + 2, result)

    workbook = xlsxwriter.Workbook(out, {"strings_to_numbers": False, "strings_to_formulas": False,
                                         "strings_to_urls": False})
    try:
        ws = workbook.add_worksheet(name[:31])
        bold = workbook.add_format({"bold": True})
        number = workbook.add_format({"num_format": "0"})
        from datetime import date, datetime

        dated = workbook.add_format({"num_format": "dd-mm-yyyy"})
        for r, values in enumerate(rows):
            progress(0.2 + 0.7 * (r + 1) / len(rows), f"Writing the filled statement: row {r + 1:,} of {len(rows):,}...")
            for c, value in enumerate(values):
                if value is None or value == "":
                    continue
                fmt = bold if r == layout.heading_row else None
                if isinstance(value, (datetime, date)):
                    ws.write_datetime(r, c, value, dated)
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    ws.write_number(r, c, value, fmt)
                else:
                    ws.write_string(r, c, str(value), fmt)
        for col, title in added:
            ws.write_string(layout.heading_row, col, title, bold)
        ws.write_string(layout.heading_row, party_col, PARTY_HEADING, bold)
        for excel_row, row in result.filled:
            if row.party:
                ws.write_string(excel_row - 1, party_col, row.party)
            value = doc_value(row.hundi)
            if isinstance(value, int):
                ws.write_number(excel_row - 1, doc_col, value, number)
            elif value:
                ws.write_string(excel_row - 1, doc_col, value)
        ws.set_column(layout.desc_col, layout.desc_col, 70)
        ws.set_column(min(party_col, doc_col), max(party_col, doc_col), 24)
    finally:
        workbook.close()
        autofit_xlsx(out)
    return result


class _Progress:
    """progress(frac, phase) passed on at most every quarter second (each report is a database write), and
    always for a new step. Without a callback it does nothing."""

    def __init__(self, callback, every: float = 0.25):
        self.callback, self.every, self.last, self.step = callback, every, 0.0, None

    def __call__(self, frac: float, phase: str) -> None:
        if self.callback is None:
            return
        step = phase.split(":")[0]
        now = time.monotonic()
        if step == self.step and now - self.last < self.every:
            return
        self.step, self.last = step, now
        self.callback(min(frac, 0.99), phase)


def fill_statement(src: str | Path, out: str | Path, sheet: str | None = None, shown_name: str = "",
                   progress_cb=None) -> Filled:
    """progress_cb(frac 0-1, phase), when given, is told how far the fill is."""
    src, out = str(src), str(out)
    shown = shown_name or Path(src).name
    progress = _Progress(progress_cb)
    kind = tabular_input.detect_format(src)
    if kind == "xls":
        return _fill_xls(src, out, sheet, shown, progress)
    if kind == "xlsx":
        return _fill_xlsx(src, out, sheet, shown, progress)
    return _fill_plain(src, out, sheet, shown, progress)
