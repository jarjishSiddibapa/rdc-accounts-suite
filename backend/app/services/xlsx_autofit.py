"""Column widths of a finished .xlsx set to what its cells display - Excel's AutoFit Column Width (Alt+O, C, A),
done here so that every report opens already compact.

The workbook is changed only in its column widths. What is measured is what Excel would show: numbers and dates
through their number format, formulas by their stored result (never the formula's text), the header's filter
button. Deliberately unlike a bare AutoFit, so that a report's layout survives:

  * merged cells and single-cell title / note lines (they spill over the cells beside them) do not widen a column;
  * a column with nothing measurable keeps the width the report gave it (spacers, merged headings);
  * a sheet with charts or pictures is left as designed (their size follows the columns under them);
  * no column is wider than ``MAX_WIDTH``; wrapped text is not stretched onto one line.

No Excel is needed. A file that cannot be read is left exactly as it was: widths are never worth a failed report.
"""

from __future__ import annotations

import html
import io
import logging
import os
import re
import shutil
import tempfile
import zipfile
from datetime import datetime, timedelta
from functools import lru_cache
from itertools import repeat
from pathlib import Path
from xml.etree import ElementTree as ET

from app.services.xlsx_formula_cache import _sheet_name_to_xml_path

logger = logging.getLogger(__name__)

MIN_WIDTH = 8.71                # 8 characters on screen
MAX_WIDTH = 60.0
_WRAP_CAP_PX = 200          # wrapped text: as wide as its longest line, but not beyond this unless one word is
_UNKNOWN_FORMULA_WIDTH = 14.0
_DIGIT_PX = 7.0             # width of "0" in Calibri 11, the unit column widths are counted in
_PADDING_PX = 21.0          # cell margins and the gridline, as Excel's own AutoFit leaves
_FILTER_PX = 17.0           # the drop-down button of an autofilter heading

_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

# Calibri 11 advance widths in pixels at 96 dpi; anything not listed counts as a digit
_CHAR_PX = dict(zip(
    " abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.,:;'!|-()[]{}/\\\"*&@%+=<>_",
    [3, 7, 8, 6, 8, 7, 5, 7, 8, 3, 4, 7, 3, 12, 8, 8, 8, 8, 5, 6, 5, 8, 7, 11, 7, 7, 6,
     9, 8, 8, 9, 7, 7, 9, 9, 4, 5, 8, 6, 13, 10, 10, 8, 10, 8, 7, 7, 10, 9, 13, 8, 7, 7,
     4, 4, 4, 4, 3, 5, 7, 5, 5, 5, 5, 5, 5, 6, 6, 6, 7, 10, 13, 11, 7, 7, 7, 7, 7]))

_BUILTIN_FORMATS = {
    1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%", 11: "0.00E+00",
    14: "dd-mm-yyyy", 15: "d-mmm-yy", 16: "d-mmm", 17: "mmm-yy", 18: "h:mm AM/PM", 19: "h:mm:ss AM/PM",
    20: "h:mm", 21: "h:mm:ss", 22: "dd-mm-yyyy h:mm", 37: "#,##0 ;(#,##0)", 38: "#,##0 ;(#,##0)",
    39: "#,##0.00;(#,##0.00)", 40: "#,##0.00;(#,##0.00)", 41: '_ * #,##0_ ;_ * -#,##0_ ;_ * "-"_ ;_ @_ ',
    42: '_ "₹"* #,##0_ ;_ "₹"* -#,##0_ ;_ "₹"* "-"_ ;_ @_ ', 43: '_ * #,##0.00_ ;_ * -#,##0.00_ ;_ * "-"??_ ;_ @_ ',
    44: '_ "₹"* #,##0.00_ ;_ "₹"* -#,##0.00_ ;_ "₹"* "-"??_ ;_ @_ ', 45: "mm:ss", 46: "[h]:mm:ss", 47: "mm:ss.0",
}

_COL_LETTERS_RE = re.compile(r"([A-Z]+)(\d+)")
_COL_TAG_RE = re.compile(rb"<col\s([^>]*?)/>")
_ATTR_RE = re.compile(r'([\w:]+)="([^"]*)"')
_RANGE_RE = re.compile(rb'ref="([A-Z]+\d+)(?::([A-Z]+\d+))?"')
_DATE_TOKEN_RE = re.compile(r"yyyy|yy|mmmm|mmm|mm|m|dddd|ddd|dd|d|hh|h|ss|s|AM/PM", re.IGNORECASE)
_LITERAL_RE = re.compile(r'"[^"]*"|\\.|_.|\*.|\[[^\]]*\]')
_CONDITION_RE = re.compile(r"\[(>=|<=|<>|>|<|=)(-?\d+(?:\.\d+)?)\]")
# one cell: column letters, row number, the other attributes, and what is between its tags (None if self-closed)
_CELL_RE = re.compile(rb'<c r="([A-Z]+)(\d+)"([^>]*?)(?:/>|>(.*?)</c>)', re.S)
_STYLE_RE = re.compile(rb'\ss="(\d+)"')
_TYPE_RE = re.compile(rb'\st="(\w+)"')
_VALUE_RE = re.compile(rb"<v>(.*?)</v>", re.S)
_INLINE_TEXT_RE = re.compile(rb"<t(?:\s[^>]*)?>(.*?)</t>", re.S)
_LARGE_SHEET = 1_000_000_000    # bytes of one part; above this the zip needs its 64-bit form


# ── what a cell shows ────────────────────────────────────────────────────────

def _text_px(text: str, scale: float) -> float:
    if text.isascii():
        return sum(map(_CHAR_PX.get, text, repeat(7))) * scale
    return sum(_CHAR_PX.get(ch, 7 if ch < "⺀" else 12) for ch in text) * scale


def _sections(code: str) -> list[str]:
    out, part, quoted, skip = [], "", False, False
    for ch in code:
        if skip:
            skip = False
        elif ch == "\\":
            skip = True
        elif ch == '"':
            quoted = not quoted
        elif ch == ";" and not quoted:
            out.append(part)
            part = ""
            continue
        part += ch
    return out + [part]


def _literals(section: str) -> str:
    """The fixed characters a section prints around the digits."""
    out = []
    for token in re.findall(r'"[^"]*"|\\.|_.|\*.|\[[^\]]*\]|.', section):
        if token[0] == '"':
            out.append(token[1:-1])
        elif token[0] == "\\":
            out.append(token[1])
        elif token[0] == "_":
            out.append(" ")
        elif token[0] == "[":
            if token.startswith("[$"):
                out.append(token[2:-1].split("-")[0])
        elif token[0] != "*" and token not in "#0?.,%@":
            out.append(token)
    return "".join(out)


@lru_cache(maxsize=256)
def _is_date_format(code: str) -> bool:
    return bool(re.search("[ymdhs]", _LITERAL_RE.sub("", code), re.IGNORECASE))


def _show_date(serial: float, code: str) -> str:
    try:
        moment = datetime(1899, 12, 30) + timedelta(days=serial)
    except (OverflowError, ValueError):
        return str(serial)
    names = {"yyyy": "%Y", "yy": "%y", "mmmm": "%B", "mmm": "%b", "mm": "%m", "m": "%m", "dddd": "%A",
             "ddd": "%a", "dd": "%d", "d": "%d", "hh": "%H", "h": "%H", "ss": "%S", "s": "%S", "am/pm": "%p"}
    plain = _sections(code)[0].replace('"', "").replace("\\", "")
    plain = re.sub(r"\[[^\]]*\]", "", plain)
    return _DATE_TOKEN_RE.sub(lambda match: moment.strftime(names[match.group(0).lower()]), plain)


def _show_number(value: float, code: str) -> str:
    if code in ("General", "@", ""):
        text = str(int(value)) if value == int(value) and abs(value) < 1e11 else f"{value:.10g}"
        return text[:12]
    if _is_date_format(code):
        return _show_date(value, code)

    parts = _sections(code)
    conditions = [_CONDITION_RE.search(part) for part in parts]
    sign = ""
    if any(conditions):                                     # e.g. the Indian lakh / crore formats
        section = parts[-1]
        for part, found in zip(parts, conditions):
            if found:
                op, limit = found.group(1), float(found.group(2))
                if {">=": value >= limit, "<=": value <= limit, ">": value > limit, "<": value < limit,
                        "=": value == limit, "<>": value != limit}[op]:
                    section = part
                    break
        sign = "-" if value < 0 else ""
    elif value < 0 and len(parts) > 1:
        section = parts[1]
    elif value == 0 and len(parts) > 2:
        section = parts[2]
    else:
        section = parts[0]
        sign = "-" if value < 0 else ""

    bare = _LITERAL_RE.sub("", section)
    if not re.search("[0#]", bare):                         # a section of fixed text, e.g. "-" for zero
        return _literals(section)
    digits = re.search(r"[0#?][0#?,]*(\.[0#?]+)?(,*)", bare)
    decimals = len(digits.group(1)) - 1 if digits and digits.group(1) else 0
    number = abs(value)
    if "%" in bare:
        number *= 100
    if digits and digits.group(2):                          # trailing commas show thousands / millions
        number /= 1000.0 ** len(digits.group(2))
    grouped = "," in (digits.group(0).rstrip(",") if digits else "") or "\\," in section
    shown = f"{number:,.{decimals}f}" if grouped else f"{number:.{decimals}f}"
    if grouped and "\\," in section and number >= 100000:   # lakh grouping has more separators
        shown += ","
    return sign + shown + ("%" if "%" in bare else "") + _literals(section)


# ── the workbook's styles and strings ────────────────────────────────────────

def _styles(archive: zipfile.ZipFile) -> list[tuple[str, float, bool]]:
    """[(number format code, pixel scale of the font, wraps)] in the order cells refer to them."""
    try:
        root = ET.fromstring(archive.read("xl/styles.xml"))
    except KeyError:
        return []
    codes = dict(_BUILTIN_FORMATS)
    for fmt in root.iterfind(f"{_MAIN}numFmts/{_MAIN}numFmt"):
        codes[int(fmt.get("numFmtId"))] = fmt.get("formatCode", "General")
    fonts = []
    for font in root.iterfind(f"{_MAIN}fonts/{_MAIN}font"):
        size = font.find(f"{_MAIN}sz")
        name = font.find(f"{_MAIN}name")
        bold = font.find(f"{_MAIN}b")
        scale = (float(size.get("val")) if size is not None else 11.0) / 11.0
        if name is not None and name.get("val", "").lower() in ("arial", "verdana", "tahoma"):
            scale *= 1.1
        if bold is not None and bold.get("val") not in ("0", "false"):
            scale *= 1.07
        fonts.append(scale)
    out = []
    for xf in root.iterfind(f"{_MAIN}cellXfs/{_MAIN}xf"):
        alignment = xf.find(f"{_MAIN}alignment")
        wraps = alignment is not None and alignment.get("wrapText") in ("1", "true")
        font_id = int(xf.get("fontId", 0))
        out.append((codes.get(int(xf.get("numFmtId", 0)), "General"),
                    fonts[font_id] if font_id < len(fonts) else 1.0, wraps))
    return out


def _shared_strings(archive: zipfile.ZipFile) -> list[str]:
    try:
        stream = archive.open("xl/sharedStrings.xml")
    except KeyError:
        return []
    out = []
    with stream:
        for _, item in ET.iterparse(stream):
            if item.tag == f"{_MAIN}si":
                out.append("".join(t.text or "" for t in item.iter(f"{_MAIN}t")))
                item.clear()
    return out


# ── one sheet ────────────────────────────────────────────────────────────────

def _column_number(letters: str) -> int:
    number = 0
    for ch in letters:
        number = number * 26 + ord(ch) - 64
    return number


def _position(ref: str) -> tuple[int, int]:
    match = _COL_LETTERS_RE.match(ref)
    return int(match.group(2)), _column_number(match.group(1))


def _ranges(chunk: bytes, tag: bytes):
    for element in re.finditer(rb"<" + tag + rb"\b[^>]*>", chunk):
        found = _RANGE_RE.search(element.group(0))
        if found:
            first = _position(found.group(1).decode())
            yield first, _position(found.group(2).decode()) if found.group(2) else first


def _cell_px(attrs: bytes, raw: bytes, body_is_text: bool, styles: list, strings: list) -> tuple[float, bool]:
    """(pixels the cell's value takes, whether it is text) for one filled cell."""
    kind = found.group(1) if (found := _TYPE_RE.search(attrs)) else b"n"
    style = int(found.group(1)) if (found := _STYLE_RE.search(attrs)) else 0
    code, scale, wraps = styles[style] if style < len(styles) else ("General", 1.0, False)
    is_text = body_is_text or kind not in (b"n", b"b")
    if kind == b"s":
        text = strings[int(raw)]
    elif is_text:
        text = raw.decode("utf-8", "replace")
        if "&" in text:
            text = html.unescape(text)
    elif kind == b"b":
        text = "TRUE" if raw == b"1" else "FALSE"
    else:
        text = _show_number(float(raw), code)
    if wraps:
        lines = text.split("\n")
        longest = max(_text_px(line, scale) for line in lines)
        word = max((_text_px(w, scale) for line in lines for w in line.split()), default=0)
        return min(longest, max(_WRAP_CAP_PX, word)), is_text
    return _text_px(text, scale), is_text


def _shape(raw: bytes, code: str):
    """What the displayed width of a number depends on. All digits are equally wide, so under one format every
    number with as many whole digits, the same sign and zero-ness takes the same room: measured once."""
    if "%" in code or b"e" in raw or b"E" in raw:
        return raw
    point = raw.find(b".")
    if code in ("General", "@", ""):
        return len(raw), point >= 0, raw[:1] == b"-"
    if _is_date_format(code):
        return raw
    return len(raw) if point < 0 else point, raw[:1] == b"-", raw == b"0"


def _measure(xml: bytes, styles: list, strings: list) -> dict[int, float]:
    """{column number -> width} for every column of the sheet that has something to measure.

    The cells are scanned straight from the XML: a report can have millions of them."""
    end = xml.rfind(b"</sheetData>")
    tail = xml[end:] if end >= 0 else b""
    merged = set()
    for (top, left), (bottom, right) in _ranges(tail, b"mergeCell"):
        for row in range(top, bottom + 1):
            merged.update((row, column) for column in range(left, right + 1))
    filtered: dict[bytes, set[int]] = {}        # header row -> columns with a filter button
    for (top, left), (_, right) in _ranges(tail, b"autoFilter"):
        filtered[str(top).encode()] = set(range(left, right + 1))

    widest: dict[int, float] = {}       # pixels, from rows with more than one filled cell
    alone: dict[int, float] = {}        # pixels, from single-cell lines
    unknown: set[int] = set()           # columns holding a formula with no stored result
    columns: dict[bytes, int] = {}      # "AB" -> 28
    seen: dict = {}                     # (cell attributes, value or its shape) -> (pixels, is text)
    formats: dict[bytes, str] = {}      # cell attributes -> number format, for plain numbers only
    tables = False

    current, filled, first = None, 0, None      # the row being read; its first value waits until the row is known
    for match in _CELL_RE.finditer(xml, 0, end if end >= 0 else len(xml)):
        letters, number, attrs, body = match.groups()
        if number != current:
            if filled == 1:
                column, px, is_text = first
                into = alone if is_text else widest
                if px > into.get(column, 0):
                    into[column] = px
            current, filled = number, 0
        if not body:
            continue
        column = columns.get(letters)
        if column is None:
            column = columns[letters] = _column_number(letters.decode())
        inline = False
        if body[:3] == b"<v>" and body[-4:] == b"</v>":
            raw = body[3:-4]
        elif b"<is>" in body:
            raw, inline = b"".join(_INLINE_TEXT_RE.findall(body)), True
        else:
            value = _VALUE_RE.search(body)
            raw = value.group(1) if value else b""
            if not raw and b"<f" in body and not (merged and (int(number), column) in merged):
                unknown.add(column)
        if not raw or (merged and (int(number), column) in merged):
            continue

        code = formats.get(attrs)
        if code is None:
            kind = found.group(1) if (found := _TYPE_RE.search(attrs)) else b"n"
            style = int(found.group(1)) if (found := _STYLE_RE.search(attrs)) else 0
            code = formats[attrs] = (styles[style][0] if style < len(styles) else "General") if kind == b"n" else ""
            key = (attrs, raw if not code else _shape(raw, code))
        else:
            key = (attrs, raw if not code else _shape(raw, code))
        measured = seen.get(key)
        if measured is None:
            measured = _cell_px(attrs, raw, inline, styles, strings)
            if len(seen) < 200_000:
                seen[key] = measured
        px, is_text = measured

        button = bool(filtered) and column in filtered.get(number, ())
        if button:
            px += _FILTER_PX
        filled += 1
        if filled == 1:
            first = column, px, is_text and not button
            continue
        if filled == 2:                     # a table row after all: its first value counts too
            tables = True
            if first[1] > widest.get(first[0], 0):
                widest[first[0]] = first[1]
        if px > widest.get(column, 0):
            widest[column] = px
    if filled == 1:
        column, px, is_text = first
        into = alone if is_text else widest
        if px > into.get(column, 0):
            into[column] = px

    if not tables:                      # a plain one-column list: its single cells are the data
        for column, px in alone.items():
            widest[column] = max(px, widest.get(column, 0))
    widths = {column: min(max(round((px + _PADDING_PX) / _DIGIT_PX, 2), MIN_WIDTH), MAX_WIDTH)
              for column, px in widest.items()}
    for column in unknown:
        widths[column] = max(widths.get(column, 0), _UNKNOWN_FORMULA_WIDTH)
    return widths


def _with_widths(xml: bytes, widths: dict[int, float]) -> list:
    """The sheet with a <cols> block carrying ``widths``, as pieces (not joined: a sheet can be over 100 MB);
    hidden, grouping and column styles are kept."""
    start = re.search(rb"<cols[\s>]", xml[:xml.find(b"<sheetData")])
    columns: dict[int, dict] = {}
    rest = []                                               # ranges beyond every measured column
    last = max(widths)
    if start:
        end = xml.index(b"</cols>", start.start()) + len(b"</cols>")
        for tag in _COL_TAG_RE.findall(xml[start.start():end]):
            attrs = dict(_ATTR_RE.findall(tag.decode()))
            low, high = int(attrs.pop("min")), int(attrs.pop("max"))
            for number in range(low, min(high, last) + 1):
                columns[number] = dict(attrs)
            if high > last:
                rest.append((max(low, last + 1), high, attrs))
        head, resume = xml[:start.start()], end
    else:
        at = xml.find(b"<sheetData")
        head, resume = xml[:at], at
    for number, width in widths.items():
        attrs = columns.setdefault(number, {})
        if attrs.get("hidden") not in ("1", "true"):
            attrs.update(width=f"{width:g}", customWidth="1", bestFit="1")
    tags = [(number, number, attrs) for number, attrs in sorted(columns.items())] + rest
    block = "".join(
        f'<col min="{low}" max="{high}"' + "".join(f' {name}="{value}"' for name, value in attrs.items()) + "/>"
        for low, high, attrs in tags)
    return [head, b"<cols>" + block.encode() + b"</cols>", memoryview(xml)[resume:]]


# ── the file ─────────────────────────────────────────────────────────────────

def _rewrite(source, target, skip=(), level=6) -> bool:
    """Write ``source`` to ``target`` with fitted widths. False (nothing written) when no width changes."""
    with zipfile.ZipFile(source) as archive:
        styles = _styles(archive)
        strings = _shared_strings(archive)
        changed: dict[str, list] = {}
        left_alone = set()
        if skip:
            paths = _sheet_name_to_xml_path(archive.read("xl/workbook.xml").decode("utf-8"),
                                            archive.read("xl/_rels/workbook.xml.rels").decode("utf-8"))
            left_alone = {paths[sheet] for sheet in skip if sheet in paths}
        for name in archive.namelist():
            if not (name.startswith("xl/worksheets/") and name.endswith(".xml")) or name in left_alone:
                continue
            xml = archive.read(name)
            if b"<sheetData" not in xml or re.search(rb"<drawing\s", xml[-4000:]):
                continue
            widths = _measure(xml, styles, strings)
            if widths:
                changed[name] = _with_widths(xml, widths)
        if not changed:
            return False
        large = any(info.file_size > _LARGE_SHEET for info in archive.infolist())
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=level) as out:
            for item in archive.infolist():
                pieces = changed.get(item.filename)
                info = zipfile.ZipInfo(item.filename, item.date_time)
                info.compress_type = zipfile.ZIP_DEFLATED
                info._compresslevel = level      # ZipInfo carries its own; there is no public setter
                with out.open(info, "w", force_zip64=large) as part:
                    for piece in (pieces if pieces is not None else [archive.read(item.filename)]):
                        part.write(piece)
    return True


def autofit_xlsx(target, skip=(), level=6) -> None:
    """Fit the column widths of a saved workbook, in place: a path, or a BytesIO the workbook was saved into.
    Sheets named in ``skip`` (designed layouts) keep their widths; ``level`` is the zip compression to save with."""
    try:
        if isinstance(target, io.BytesIO):
            out = io.BytesIO()
            if _rewrite(io.BytesIO(target.getvalue()), out, skip, level):
                target.seek(0)
                target.truncate()
                target.write(out.getvalue())
            return
        path = Path(target)
        handle, temporary = tempfile.mkstemp(suffix=".xlsx", dir=str(path.parent))
        os.close(handle)
        try:
            if _rewrite(path, temporary, skip, level):
                from app.services.erp_converter.io_retry import with_retry
                with_retry(lambda: shutil.move(temporary, path), str(path), "replace")   # antivirus may hold it
        finally:
            Path(temporary).unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 - the report is good without this; say why in the server log
        logger.warning("Could not fit the column widths of %s", target, exc_info=True)
