"""Write an .xlsx report as an .xlsb (Excel Binary Workbook), in pure Python.

.xlsb holds exactly the same sheets, values, formulas and formats as the .xlsx
in a much smaller file (the cells are binary records instead of XML), which is
what lets a report that is over the email limit go out as one attachment. No
Excel, no COM and no other software is involved: this reads the finished .xlsx
and writes the binary records itself ([MS-XLSB] / BIFF12).

It is made for the workbooks this application writes with openpyxl (text,
numbers, dates as numbers, plain formulas, fonts / fills / borders /
alignment / number formats, column widths, row heights, a frozen header row,
an autofilter, tab colours). Anything outside that raises ``Unsupported`` and
the caller falls back to something that loses nothing, so a workbook is never
converted into something different from what was built.

The sheets are processed as a stream, so memory stays small however many rows
there are; only the table of distinct strings is kept.
"""

from __future__ import annotations

import math
import re
import shutil
import struct
import tempfile
import zipfile
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"

_MAX_COLS = 16384
_MAX_ROWS = 1048576
_EVAL_CELL_LIMIT = 300_000          # cells remembered to work out formula results


class Unsupported(Exception):
    """The workbook uses something this writer does not convert."""


# ---------------------------------------------------------------------------
# record encoding
# ---------------------------------------------------------------------------

def _record(record_id: int, payload: bytes = b"") -> bytes:
    size = len(payload)
    if record_id < 0x80:
        head = bytes((record_id,))
    else:
        head = bytes(((record_id & 0x7F) | 0x80, record_id >> 7))
    sizes = bytearray()
    while True:
        low = size & 0x7F
        size >>= 7
        if size:
            sizes.append(low | 0x80)
        else:
            sizes.append(low)
            break
    return head + bytes(sizes) + payload


def _wide(text: str) -> bytes:
    """XLWideString: length in UTF-16 units, then the characters."""
    data = text.encode("utf-16-le", "surrogatepass")
    return struct.pack("<I", len(data) // 2) + data


_ESCAPED = re.compile(r"_x([0-9A-Fa-f]{4})_")


def _unescape(text: str) -> str:
    """xlsx writes control characters as _x000D_; the binary file holds them as is."""
    if "_x" not in text:
        return text
    return _ESCAPED.sub(lambda m: chr(int(m.group(1), 16)), text)


def _flag(element) -> bool:
    if element is None:
        return False
    return element.get("val", "1").lower() not in ("0", "false")


# ---------------------------------------------------------------------------
# styles.xml -> styles.bin
# ---------------------------------------------------------------------------

_AUTO_COLOR = bytes((0x01, 0x40, 0, 0, 0, 0, 0, 0))
_NO_COLOR = bytes((0x01, 0x00, 0, 0, 0, 0, 0, 0))
_FILL_FORE_DEFAULT = bytes((0x03, 0x40, 0, 0, 0, 0, 0, 0xFF))
_FILL_BACK_DEFAULT = bytes((0x03, 0x41, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF))

_PATTERNS = {
    "none": 0, "solid": 1, "mediumGray": 2, "darkGray": 3, "lightGray": 4,
    "darkHorizontal": 5, "darkVertical": 6, "darkDown": 7, "darkUp": 8,
    "darkGrid": 9, "darkTrellis": 10, "lightHorizontal": 11, "lightVertical": 12,
    "lightDown": 13, "lightUp": 14, "lightGrid": 15, "lightTrellis": 16,
    "gray125": 17, "gray0625": 18,
}
_BORDER_STYLES = {
    None: 0, "none": 0, "thin": 1, "medium": 2, "dashed": 3, "dotted": 4, "thick": 5,
    "double": 6, "hair": 7, "mediumDashed": 8, "dashDot": 9, "mediumDashDot": 10,
    "dashDotDot": 11, "mediumDashDotDot": 12, "slantDashDot": 13,
}
_HORIZONTAL = {
    None: 0, "general": 0, "left": 1, "center": 2, "right": 3, "fill": 4,
    "justify": 5, "centerContinuous": 6, "distributed": 7,
}
_VERTICAL = {None: 2, "bottom": 2, "top": 0, "center": 1, "justify": 3, "distributed": 4}
_UNDERLINE = {"single": 1, "double": 2, "singleAccounting": 0x21, "doubleAccounting": 0x22}


def _color(element, default: bytes) -> bytes:
    """BrtColor (8 bytes) from an xlsx colour element."""
    if element is None:
        return default
    tint = int(round(float(element.get("tint", "0")) * 32767))
    if element.get("rgb") is not None:
        argb = element.get("rgb")
        if len(argb) == 6:
            argb = "FF" + argb
        red, green, blue = int(argb[2:4], 16), int(argb[4:6], 16), int(argb[6:8], 16)
        return struct.pack("<BBhBBBB", 0x05, 0xFF, tint, red, green, blue, 0xFF)
    if element.get("theme") is not None:
        return struct.pack("<BBhBBBB", 0x07, int(element.get("theme")), tint, 0, 0, 0, 0xFF)
    if element.get("indexed") is not None:
        return struct.pack("<BBhBBBB", 0x03, int(element.get("indexed")), tint, 0xFF, 0xFF, 0xFF, 0xFF)
    if element.get("auto") is not None:
        return _AUTO_COLOR
    return default


def _font(font) -> bytes:
    if font.find(_MAIN + "outline") is not None or font.find(_MAIN + "shadow") is not None \
            or font.find(_MAIN + "condense") is not None or font.find(_MAIN + "extend") is not None:
        raise Unsupported("font effects")
    size = font.find(_MAIN + "sz")
    height = int(round(float(size.get("val")) * 20)) if size is not None else 220
    bold = _flag(font.find(_MAIN + "b"))
    grbit = (0x01 if bold else 0) | (0x02 if _flag(font.find(_MAIN + "i")) else 0) \
        | (0x08 if _flag(font.find(_MAIN + "strike")) else 0)
    underline = font.find(_MAIN + "u")
    uls = 0 if underline is None else _UNDERLINE.get(underline.get("val", "single"), 1)
    vertical = font.find(_MAIN + "vertAlign")
    sss = {"superscript": 1, "subscript": 2}.get(vertical.get("val") if vertical is not None else None, 0)
    family = font.find(_MAIN + "family")
    charset = font.find(_MAIN + "charset")
    scheme = font.find(_MAIN + "scheme")
    scheme_code = {"major": 1, "minor": 2}.get(scheme.get("val") if scheme is not None else None, 0)
    name = font.find(_MAIN + "name")
    return (
        struct.pack("<HHHHBBBB", height, grbit, 700 if bold else 400, sss, uls,
                    int(family.get("val")) if family is not None else 0,
                    int(charset.get("val")) if charset is not None else 0, 0)
        + _color(font.find(_MAIN + "color"), _AUTO_COLOR)
        + bytes((scheme_code,))
        + _wide(name.get("val") if name is not None else "Calibri")
    )


def _fill(fill) -> bytes:
    pattern = fill.find(_MAIN + "patternFill")
    if pattern is None:
        raise Unsupported("gradient fill")
    kind = _PATTERNS.get(pattern.get("patternType") or "none")
    if kind is None:
        raise Unsupported("fill pattern")
    return (
        struct.pack("<I", kind)
        + _color(pattern.find(_MAIN + "fgColor"), _FILL_FORE_DEFAULT)
        + _color(pattern.find(_MAIN + "bgColor"), _FILL_BACK_DEFAULT)
        + bytes(48)
    )


def _border(border) -> bytes:
    def side(name: str) -> bytes:
        element = border.find(_MAIN + name)
        style = element.get("style") if element is not None else None
        if style not in _BORDER_STYLES:
            raise Unsupported("border style")
        color = _color(element.find(_MAIN + "color") if element is not None else None, _NO_COLOR)
        if style and element.find(_MAIN + "color") is None:
            color = _AUTO_COLOR
        return struct.pack("<H", _BORDER_STYLES[style]) + color

    flags = (0x01 if border.get("diagonalDown") in ("1", "true") else 0) \
        | (0x02 if border.get("diagonalUp") in ("1", "true") else 0)
    return bytes((flags,)) + side("top") + side("bottom") + side("left") + side("right") + side("diagonal")


def _xf(xf, parent: int) -> bytes:
    alignment = xf.find(_MAIN + "alignment")
    protection = xf.find(_MAIN + "protection")
    horizontal = vertical = rotation = indent = 0
    wrap = shrink = False
    reading = 0
    if alignment is not None:
        horizontal = _HORIZONTAL.get(alignment.get("horizontal"))
        vertical = _VERTICAL.get(alignment.get("vertical"))
        if horizontal is None or vertical is None:
            raise Unsupported("alignment")
        rotation = int(alignment.get("textRotation", 0))
        indent = int(alignment.get("indent", 0))
        wrap = alignment.get("wrapText") in ("1", "true")
        shrink = alignment.get("shrinkToFit") in ("1", "true")
        reading = int(alignment.get("readingOrder", 0))
    else:
        vertical = 2
    locked = protection is None or protection.get("locked", "1") not in ("0", "false")
    hidden = protection is not None and protection.get("hidden") in ("1", "true")
    number, font, fill, border = (int(xf.get(k, 0)) for k in ("numFmtId", "fontId", "fillId", "borderId"))
    flags = (
        horizontal | (vertical << 3) | (0x40 if wrap else 0) | (0x100 if shrink else 0) | (reading << 10)
        | (0x1000 if locked else 0) | (0x2000 if hidden else 0)
        | (0x4000 if xf.get("pivotButton") in ("1", "true") else 0)
        | (0x8000 if xf.get("quotePrefix") in ("1", "true") else 0)
    )
    applies = (
        (0x01 if number else 0) | (0x02 if font else 0) | (0x04 if fill else 0) | (0x08 if border else 0)
        | (0x10 if alignment is not None else 0) | (0x20 if protection is not None else 0)
    )
    return struct.pack("<HHHHHBBHH", parent, number, font, fill, border, rotation, indent, flags, applies)


def _styles(styles_xml: bytes) -> tuple[bytes, int]:
    """styles.bin, and how many cell formats (xf) there are."""
    root = ET.fromstring(styles_xml)
    out = [_record(278)]

    formats = root.find(_MAIN + "numFmts")
    custom = [] if formats is None else list(formats)
    out.append(_record(615, struct.pack("<I", len(custom))))
    for item in custom:
        out.append(_record(44, struct.pack("<H", int(item.get("numFmtId"))) + _wide(item.get("formatCode"))))
    out.append(_record(616))

    fonts = list(root.find(_MAIN + "fonts"))
    out.append(_record(611, struct.pack("<I", len(fonts))))
    out.extend(_record(43, _font(font)) for font in fonts)
    out.append(_record(612))

    fills = list(root.find(_MAIN + "fills"))
    out.append(_record(603, struct.pack("<I", len(fills))))
    out.extend(_record(45, _fill(fill)) for fill in fills)
    out.append(_record(604))

    borders = list(root.find(_MAIN + "borders"))
    out.append(_record(613, struct.pack("<I", len(borders))))
    out.extend(_record(46, _border(border)) for border in borders)
    out.append(_record(614))

    style_xfs = list(root.find(_MAIN + "cellStyleXfs"))
    out.append(_record(626, struct.pack("<I", len(style_xfs))))
    out.extend(_record(47, _xf(xf, 0xFFFF)) for xf in style_xfs)
    out.append(_record(627))

    cell_xfs = list(root.find(_MAIN + "cellXfs"))
    out.append(_record(617, struct.pack("<I", len(cell_xfs))))
    out.extend(_record(47, _xf(xf, int(xf.get("xfId", 0)))) for xf in cell_xfs)
    out.append(_record(618))

    named = root.find(_MAIN + "cellStyles")
    named = [] if named is None else list(named)
    out.append(_record(619, struct.pack("<I", len(named))))
    for style in named:
        builtin = style.get("builtinId")
        out.append(_record(48, struct.pack(
            "<IHBB", int(style.get("xfId", 0)), 1 if builtin is not None else 0,
            int(builtin) if builtin is not None else 0, 0xFF if builtin is not None else 0,
        ) + _wide(style.get("name"))))
    out.append(_record(620))

    differential = root.find(_MAIN + "dxfs")
    if differential is not None and len(differential):
        raise Unsupported("conditional formatting styles")
    out.append(_record(505, struct.pack("<I", 0)))
    out.append(_record(506))
    out.append(_record(508, struct.pack("<I", 0) + _wide("TableStyleMedium9") + _wide("PivotStyleLight16")))
    out.append(_record(509))
    out.append(_record(279))
    return b"".join(out), len(cell_xfs)


# ---------------------------------------------------------------------------
# formulas: text -> binary tokens (ptg) and a value for the cached result
# ---------------------------------------------------------------------------

_TOKEN = re.compile(
    r"""\s*(?:(?P<num>\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+)"""
    r"""|(?P<str>"(?:[^"]|"")*")"""
    r"""|(?P<func>[A-Za-z][A-Za-z0-9_.]*)\s*\("""
    r"""|(?P<ref>(?:(?:'(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_.]*)!)?\$?[A-Za-z]{1,3}\$?\d+(?::\$?[A-Za-z]{1,3}\$?\d+)?)"""
    r"""|(?P<op><>|<=|>=|[-+*/(),<>=&]))"""
)
_CELL = re.compile(r"(\$?)([A-Za-z]{1,3})(\$?)(\d+)")

_BINARY = {"+": b"\x03", "-": b"\x04", "*": b"\x05", "/": b"\x06", "&": b"\x08",
           "<": b"\x09", "<=": b"\x0a", "=": b"\x0b", ">=": b"\x0c", ">": b"\x0d", "<>": b"\x0e"}
_COMPARISONS = ("<", "<=", "=", ">=", ">", "<>")

# name -> (function number, fewest args, most args, argument classes, fixed args)
# a class is "V" (value), "R" (reference) or "A" (array); the last one repeats. "|" starts a group that repeats as
# a whole: SUMIFS takes one range and then (range, criterion) pairs.
_FUNCTIONS = {
    "ROUND": (27, 2, 2, "VV", True),
    "ABS": (24, 1, 1, "V", True),
    "SUM": (4, 1, 255, "R", False),
    "SUBTOTAL": (344, 2, 255, "VR", False),
    "DATE": (65, 3, 3, "VVV", True),
    "IF": (1, 2, 3, "VRR", False),
    "ISNUMBER": (128, 1, 1, "V", True),
    "EXACT": (117, 2, 2, "VV", True),
    "SUMPRODUCT": (228, 1, 255, "A", False),
    "COUNTIFS": (481, 2, 254, "|RV", False),
    "SUMIFS": (482, 3, 255, "R|RV", False),
}


def _column_index(letters: str) -> int:
    number = 0
    for letter in letters.upper():
        number = number * 26 + (ord(letter) - 64)
    return number - 1


def _argument_class(classes: str, index: int) -> str:
    head, bar, group = classes.partition("|")
    if not bar:
        return head[min(index, len(head) - 1)]
    return head[index] if index < len(head) else group[(index - len(head)) % len(group)]


def _parse_formula(text: str, sheets: dict | None = None):
    """The formula as a tree. ``sheets`` is {sheet name in lower case: position} for references to other sheets."""
    tokens = []
    position = 0
    text = text.strip()
    while position < len(text):
        match = _TOKEN.match(text, position)
        if not match:
            raise Unsupported(f"formula {text!r}")
        position = match.end()
        for kind in ("num", "str", "func", "ref", "op"):
            if match.group(kind) is not None:
                tokens.append((kind, match.group(kind)))
                break
    index = 0

    def peek():
        return tokens[index] if index < len(tokens) else (None, None)

    def take():
        nonlocal index
        index += 1
        return tokens[index - 1]

    def chain(operators, part):
        node = part()
        while peek()[0] == "op" and peek()[1] in operators:
            node = ("bin", take()[1], node, part())
        return node

    def expression():
        return chain(_COMPARISONS, joined)

    def joined():
        return chain(("&",), added)

    def added():
        return chain(("+", "-"), term)

    def term():
        return chain(("*", "/"), unary)

    def unary():
        if peek() == ("op", "-"):
            take()
            return ("neg", unary())
        if peek() == ("op", "+"):
            take()
            return unary()
        return primary()

    def primary():
        kind, value = peek()
        if kind is None:
            raise Unsupported("formula ends early")
        take()
        if kind == "num":
            return ("num", float(value))
        if kind == "str":
            return ("str", value[1:-1].replace('""', '"'))
        if kind == "ref":
            return _reference(value, sheets)
        if kind == "func":
            name = value.upper()
            if name not in _FUNCTIONS:
                raise Unsupported(f"function {name}")
            args = []
            if peek() != ("op", ")"):
                args.append(expression())
                while peek() == ("op", ","):
                    take()
                    args.append(expression())
            if take() != ("op", ")"):
                raise Unsupported("formula brackets")
            low, high = _FUNCTIONS[name][1], _FUNCTIONS[name][2]
            if not low <= len(args) <= high:
                raise Unsupported(f"{name} arguments")
            return ("call", name, args)
        if (kind, value) == ("op", "("):
            node = expression()
            if take() != ("op", ")"):
                raise Unsupported("formula brackets")
            return ("paren", node)
        raise Unsupported("formula")

    tree = expression()
    if index != len(tokens):
        raise Unsupported("formula")
    return tree


def _reference(text: str, sheets: dict | None = None):
    sheet = None
    if "!" in text:
        name, _, text = text.rpartition("!")
        if name.startswith("'"):
            name = name[1:-1].replace("''", "'")
        sheet = (sheets or {}).get(name.casefold())
        if sheet is None:
            raise Unsupported("reference to an unknown sheet")
    cells = _CELL.findall(text)
    parts = []
    for col_abs, letters, row_abs, digits in cells:
        col, row = _column_index(letters), int(digits) - 1
        if not (0 <= col < _MAX_COLS and 0 <= row < _MAX_ROWS):
            raise Unsupported("reference out of range")
        parts.append((row, col, not col_abs, not row_abs))
    node = ("ref", *parts[0]) if len(parts) == 1 else ("area", parts[0], parts[1])
    return node if sheet is None else ("other", sheet, node)


def _colfield(col: int, col_relative: bool, row_relative: bool) -> int:
    return col | (0x4000 if col_relative else 0) | (0x8000 if row_relative else 0)


_CLASS_BITS = {"R": 0x20, "V": 0x40, "A": 0x60}


def _compile(node, klass: str) -> bytes:
    """The tree as tokens. ``klass`` is what the surrounding function wants: a value, a reference or an array.
    Everything inside an array argument (SUMPRODUCT) stays array, or Excel would take one cell of each range."""
    kind = node[0]
    inner = "A" if klass == "A" else "V"
    if kind == "num":
        value = node[1]
        if value == int(value) and 0 <= value <= 65535 and not (value == 0 and math.copysign(1, value) < 0):
            return b"\x1e" + struct.pack("<H", int(value))
        return b"\x1f" + struct.pack("<d", value)
    if kind == "str":
        encoded = node[1].encode("utf-16-le")
        if len(encoded) // 2 > 255:
            raise Unsupported("long text in a formula")
        return b"\x17" + struct.pack("<H", len(encoded) // 2) + encoded
    if kind in ("ref", "area", "other"):
        sheet = b""
        if kind == "other":
            sheet, node = struct.pack("<H", node[1]), node[2]
        base = _CLASS_BITS[klass]
        if node[0] == "ref":
            _, row, col, col_rel, row_rel = node
            return bytes((base + (0x1A if sheet else 0x04),)) + sheet + struct.pack("<IH", row, _colfield(col, col_rel, row_rel))
        (row1, col1, c1_rel, r1_rel), (row2, col2, c2_rel, r2_rel) = node[1], node[2]
        return bytes((base + (0x1B if sheet else 0x05),)) + sheet + struct.pack(
            "<IIHH", min(row1, row2), max(row1, row2),
            _colfield(min(col1, col2), c1_rel, r1_rel), _colfield(max(col1, col2), c2_rel, r2_rel),
        )
    if kind == "neg":
        return _compile(node[1], inner) + b"\x13"
    if kind == "paren":
        return _compile(node[1], klass) + b"\x15"
    if kind == "bin":
        return _compile(node[2], inner) + _compile(node[3], inner) + _BINARY[node[1]]
    if kind == "call":
        number, _, _, classes, fixed = _FUNCTIONS[node[1]]
        parts = []
        for i, arg in enumerate(node[2]):
            wanted = _argument_class(classes, i)
            parts.append(_compile(arg, "A" if klass == "A" and wanted == "V" else wanted))
        body = b"".join(parts)
        token = _CLASS_BITS["A" if klass == "A" else "V"]
        if fixed:
            return body + bytes((token + 0x01,)) + struct.pack("<H", number)
        return body + bytes((token + 0x02, len(node[2]))) + struct.pack("<H", number)
    raise Unsupported("formula")


_WORKED_OUT = ("ROUND", "ABS", "SUM", "SUBTOTAL")


def _can_work_out(node) -> bool:
    """Whether ``_evaluate`` knows everything in the formula; otherwise the .xlsx's own stored value is used."""
    kind = node[0]
    if kind in ("num", "ref", "area"):
        return True
    if kind in ("paren", "neg"):
        return _can_work_out(node[1])
    if kind == "bin":
        return node[1] in "+-*/" and _can_work_out(node[2]) and _can_work_out(node[3])
    if kind == "call":
        return node[1] in _WORKED_OUT and all(_can_work_out(arg) for arg in node[2])
    return False


class _Err:
    """An Excel error result (such as #VALUE!) while working out a cached value."""
    CODES = {"#NULL!": 0, "#DIV/0!": 7, "#VALUE!": 15, "#REF!": 23, "#NAME?": 29, "#NUM!": 36, "#N/A": 42}

    def __init__(self, name: str):
        self.name = name


def _number(value):
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, _Err):
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        return _Err("#VALUE!")


def _evaluate(node, cells: dict):
    kind = node[0]
    if kind == "num":
        return node[1]
    if kind == "ref":
        return _number(cells.get((node[1], node[2])))
    if kind == "paren":
        return _evaluate(node[1], cells)
    if kind == "neg":
        value = _evaluate(node[1], cells)
        return value if isinstance(value, _Err) else -value
    if kind == "bin":
        left, right = _evaluate(node[2], cells), _evaluate(node[3], cells)
        for side in (left, right):
            if isinstance(side, _Err):
                return side
        if node[1] == "+":
            return left + right
        if node[1] == "-":
            return left - right
        if node[1] == "*":
            return left * right
        return left / right if right else _Err("#DIV/0!")
    if kind == "call":
        name, args = node[1], node[2]
        if name in ("SUM", "SUBTOTAL"):
            total = 0.0
            for arg in args[1 if name == "SUBTOTAL" else 0:]:
                if arg[0] == "area":
                    (row1, col1, *_), (row2, col2, *_) = arg[1], arg[2]
                    for row in range(min(row1, row2), max(row1, row2) + 1):
                        for col in range(min(col1, col2), max(col1, col2) + 1):
                            value = cells.get((row, col))
                            if isinstance(value, _Err):
                                return value
                            if isinstance(value, (int, float)):
                                total += value
                else:
                    value = _evaluate(arg, cells)
                    if isinstance(value, _Err):
                        return value
                    total += value
            return total
        value = _evaluate(args[0], cells)
        if isinstance(value, _Err):
            return value
        if name == "ABS":
            return abs(value)
        digits = _evaluate(args[1], cells)
        if isinstance(digits, _Err):
            return digits
        quantum = Decimal(1).scaleb(-int(digits))
        return float(Decimal(repr(value)).quantize(quantum, rounding=ROUND_HALF_UP)) if value == value else value
    raise Unsupported("formula")


# ---------------------------------------------------------------------------
# worksheets
# ---------------------------------------------------------------------------

_WS_PROP_FLAGS = bytes.fromhex("c90402")
_WS_VIEW = bytearray.fromhex("980300000000000000000000000040000000640000000000000000000000")
_WS_FMT_INFO = bytes.fromhex("ffffffff08002c0100000000")
_MARGINS = struct.pack("<6d", 0.75, 0.75, 1.0, 1.0, 0.5, 0.5)
_ERRORS = _Err.CODES


class _Strings:
    """The workbook's table of distinct strings."""

    def __init__(self):
        self.index: dict[str, int] = {}
        self.total = 0

    def add(self, text: str) -> int:
        self.total += 1
        found = self.index.get(text)
        if found is None:
            found = self.index[text] = len(self.index)
        return found

    def records(self) -> bytes:
        parts = [_record(159, struct.pack("<II", self.total, len(self.index)))]
        parts.extend(_record(19, b"\x00" + _wide(text)) for text in self.index)
        parts.append(_record(160))
        return b"".join(parts)


class _Sheet:
    def __init__(self, name: str, state: str):
        self.name = name
        self.state = state
        self.tab_color = bytes((0x00, 0x40, 0, 0, 0, 0, 0, 0))
        self.show_grid = True
        self.frozen_rows = 0
        self.columns: list[bytes] = []
        self.filter: tuple[int, int, int, int] | None = None
        self.first_row = self.first_col = None
        self.last_row = self.last_col = 0
        self.selected = False


def _split_range(ref: str) -> tuple[int, int, int, int]:
    match = re.fullmatch(r"\$?([A-Z]{1,3})\$?(\d+)(?::\$?([A-Z]{1,3})\$?(\d+))?", ref)
    if not match:
        raise Unsupported("autofilter range")
    col1, row1 = _column_index(match.group(1)), int(match.group(2)) - 1
    col2 = _column_index(match.group(3)) if match.group(3) else col1
    row2 = int(match.group(4)) - 1 if match.group(4) else row1
    return row1, row2, col1, col2


def _cell_number(value: float, style: bytes, col: int) -> bytes:
    """A number as the smallest record that holds it exactly."""
    if not math.isfinite(value):
        raise Unsupported("number that is not finite")
    if value == 0:
        value = 0.0                                   # Excel does not keep a negative zero
    head = struct.pack("<I", col) + style
    if abs(value) < 2 ** 29 and value == int(value):
        return b"" + head + struct.pack("<I", ((int(value) << 2) | 2) & 0xFFFFFFFF)
    bits = struct.unpack("<Q", struct.pack("<d", value))[0]
    if bits & 0xFFFFFFFF == 0 and (bits >> 32) & 3 == 0:
        return b"" + head + struct.pack("<I", bits >> 32)
    return b"" + head + struct.pack("<d", value)


class _SheetReader:
    """Parser target for one worksheet's XML: turns each row into records
    while the XML streams past, and notes the sheet's layout."""

    _IGNORED = (
        "worksheet", "sheetPr", "outlinePr", "dimension", "sheetViews", "selection", "cols",
        "sheetData", "is",
    )

    def __init__(self, sheet: _Sheet, strings: _Strings, shared: list[str], style_count: int, body):
        self.sheet = sheet
        self.strings = strings
        self.shared = shared
        self.style_count = style_count
        self.body = body
        self.styles = [struct.pack("<I", i)[:3] + b"\x00" for i in range(style_count)]
        self.buffer = bytearray()
        self.known: dict[tuple[int, int], object] = {}
        self.remembering = True
        self.formulas: dict[str, tuple] = {}
        self.sheet_positions: dict[str, int] = {}          # for formulas that refer to another sheet
        self.margins = _MARGINS
        self.row = -1
        self.row_attrs: dict = {}
        self.cells: list[bytes] = []
        self.first_col = self.last_col = 0
        self.col = -1
        self.cell_attrs: dict = {}
        self.value = self.formula = None
        self.inline: list[str] = []
        self.capture: list[str] | None = None
        self.starts = {
            _MAIN + "row": self._start_row,
            _MAIN + "c": self._start_cell,
            _MAIN + "v": self._start_value,
            _MAIN + "f": self._start_formula,
            _MAIN + "t": self._start_text,
            _MAIN + "tabColor": self._start_tab_color,
            _MAIN + "sheetView": self._start_view,
            _MAIN + "pane": self._start_pane,
            _MAIN + "sheetFormatPr": self._start_format,
            _MAIN + "col": self._start_col,
            _MAIN + "autoFilter": self._start_filter,
            _MAIN + "pageMargins": self._start_margins,
            _MAIN + "pageSetUpPr": self._start_page_setup,
        }
        for name in self._IGNORED:
            self.starts[_MAIN + name] = self._nothing
        self.ends = {
            _MAIN + "row": self._end_row,
            _MAIN + "c": self._end_cell,
            _MAIN + "v": self._end_capture,
            _MAIN + "f": self._end_capture,
            _MAIN + "t": self._end_capture,
        }

    # -- expat target interface --------------------------------------------
    def start(self, tag, attrib):
        handler = self.starts.get(tag)
        if handler is None:
            raise Unsupported(f"worksheet element {tag.rsplit('}', 1)[-1]}")
        handler(attrib)

    def end(self, tag):
        handler = self.ends.get(tag)
        if handler is not None:
            handler()

    def data(self, text):
        if self.capture is not None:
            self.capture.append(text)

    def close(self):
        self._flush()

    # -- layout --------------------------------------------------------------
    def _nothing(self, attrib):
        pass

    def _start_tab_color(self, attrib):
        self.sheet.tab_color = _color(attrib, self.sheet.tab_color)

    def _start_view(self, attrib):
        extra = set(attrib) - {"showGridLines", "tabSelected", "workbookViewId", "zoomScale", "zoomScaleNormal"}
        if extra or attrib.get("zoomScale", "100") != "100":
            raise Unsupported("sheet view")
        self.sheet.show_grid = attrib.get("showGridLines", "1") not in ("0", "false")

    def _start_pane(self, attrib):
        split = float(attrib.get("ySplit", 0))
        if attrib.get("xSplit") not in (None, "0") or attrib.get("state") != "frozen" or split <= 0 \
                or split != int(split) or attrib.get("topLeftCell") != f"A{int(split) + 1}":
            raise Unsupported("pane")
        self.sheet.frozen_rows = int(split)

    def _start_format(self, attrib):
        if attrib.get("defaultColWidth") or float(attrib.get("defaultRowHeight", 15)) != 15 \
                or attrib.get("zeroHeight") in ("1", "true"):
            raise Unsupported("sheet format")

    def _start_col(self, attrib):
        if attrib.get("style") not in (None, "0"):
            raise Unsupported("column format")
        first, last = int(attrib["min"]) - 1, int(attrib["max"]) - 1
        if not (0 <= first <= last < _MAX_COLS):
            raise Unsupported("column range")
        flags = (0x01 if attrib.get("hidden") in ("1", "true") else 0) \
            | (0x02 if attrib.get("customWidth") in ("1", "true") else 0) \
            | (0x04 if attrib.get("bestFit") in ("1", "true") else 0) \
            | (int(attrib.get("outlineLevel", 0)) << 8) \
            | (0x1000 if attrib.get("collapsed") in ("1", "true") else 0)
        width = int(round(float(attrib.get("width", 0)) * 256))
        self.sheet.columns.append(_record(60, struct.pack("<IIIIH", first, last, width, 0, flags)))

    def _start_filter(self, attrib):
        self.sheet.filter = _split_range(attrib["ref"])

    def _start_margins(self, attrib):
        self.margins = struct.pack("<6d", *(float(attrib[k]) for k in ("left", "right", "top", "bottom", "header", "footer")))

    def _start_page_setup(self, attrib):
        if attrib:
            raise Unsupported("page setup")

    # -- rows and cells ------------------------------------------------------
    def _start_row(self, attrib):
        self.row = int(attrib["r"]) - 1 if attrib.get("r") else self.row + 1
        if not 0 <= self.row < _MAX_ROWS:
            raise Unsupported("row out of range")
        if attrib.get("customFormat") in ("1", "true") or attrib.get("s") not in (None, "0"):
            raise Unsupported("row format")
        self.row_attrs = attrib
        self.cells = []
        self.col = -1
        self.first_col = None

    def _end_row(self):
        attrs = self.row_attrs
        custom = attrs.get("customHeight") in ("1", "true") and attrs.get("ht") is not None
        hidden = attrs.get("hidden") in ("1", "true")
        outline = int(attrs.get("outlineLevel", 0))
        if not (self.cells or custom or hidden or outline):
            return
        height = int(round(float(attrs["ht"]) * 20)) if custom else 300
        flags = outline | (0x08 if attrs.get("collapsed") in ("1", "true") else 0) \
            | (0x10 if hidden else 0) | (0x20 if custom else 0)
        header = struct.pack("<IIH", self.row, 0, height) + bytes((0, flags, 0))
        if self.cells:
            header += struct.pack("<III", 1, self.first_col, self.last_col)
            sheet = self.sheet
            sheet.first_row = self.row if sheet.first_row is None else min(sheet.first_row, self.row)
            sheet.last_row = max(sheet.last_row, self.row)
            sheet.first_col = self.first_col if sheet.first_col is None else min(sheet.first_col, self.first_col)
            sheet.last_col = max(sheet.last_col, self.last_col)
        else:
            header += struct.pack("<I", 0)
        self.buffer += _record(0, header)
        self.buffer += b"".join(self.cells)
        if len(self.buffer) > 1 << 20:
            self._flush()

    def _flush(self):
        if self.buffer:
            self.body.write(bytes(self.buffer))
            self.buffer.clear()

    def _start_cell(self, attrib):
        reference = attrib.get("r")
        if reference:
            self.col = _column_index(reference.rstrip("0123456789"))
        else:
            self.col += 1
        if self.col >= _MAX_COLS:
            raise Unsupported("column out of range")
        self.cell_attrs = attrib
        self.value = self.formula = None
        self.inline = []

    def _start_value(self, attrib):
        self.capture = self.value = []

    def _start_formula(self, attrib):
        if attrib:
            raise Unsupported("shared or array formula")
        self.capture = self.formula = []

    def _start_text(self, attrib):
        self.capture = self.inline

    def _end_capture(self):
        self.capture = None

    def _end_cell(self):
        attrs = self.cell_attrs
        col = self.col
        style_index = int(attrs.get("s", 0))
        if style_index >= self.style_count:
            raise Unsupported("unknown cell format")
        style = self.styles[style_index]
        kind = attrs.get("t", "n")
        value_text = "".join(self.value) if self.value is not None else None
        head = struct.pack("<I", col) + style
        stored = None

        if self.formula is not None:
            key = "".join(self.formula)
            if not key:
                raise Unsupported("empty formula")
            entry = self.formulas.get(key)
            if entry is None:
                tree = _parse_formula(key, self.sheet_positions)
                entry = self.formulas[key] = (tree, _compile(tree, "V"), _can_work_out(tree))
            tree, tokens, can_work_out = entry
            if can_work_out and self.remembering:
                result = _evaluate(tree, self.known)
            elif kind == "n" and value_text:
                result = float(value_text)                      # the figure the .xlsx already holds
            elif kind == "e" and value_text in _ERRORS:
                result = _Err(value_text)
            elif kind == "str" and value_text is not None:
                result = _unescape(value_text)                  # a formula whose result is text
            elif can_work_out:
                result = 0.0
            else:
                raise Unsupported("formula without a stored result")
            formula = struct.pack("<I", len(tokens)) + tokens + struct.pack("<I", 0)
            if isinstance(result, _Err):
                self.cells.append(_record(11, head + bytes((_ERRORS[result.name],)) + b"\x00\x00" + formula))
            elif isinstance(result, str):
                self.cells.append(_record(8, head + _wide(result) + b"\x00\x00" + formula))
            else:
                self.cells.append(_record(9, head + struct.pack("<d", result) + b"\x00\x00" + formula))
            stored = result
        elif kind == "inlineStr" or kind == "s":
            if kind == "s":
                if not value_text:
                    raise Unsupported("string cell without a value")
                text = self.shared[int(value_text)]
            else:
                text = _unescape("".join(self.inline))
            if text == "":
                self.cells.append(b"\x01\x08" + head)
            else:
                self.cells.append(b"\x07\x0c" + head + struct.pack("<I", self.strings.add(text)))
                stored = text
        elif kind == "n":
            if not value_text:
                self.cells.append(b"\x01\x08" + head)
            else:
                stored = float(value_text)
                self.cells.append(_cell_number(stored, style, col))
        elif kind == "b":
            self.cells.append(b"\x04\x09" + head + (b"\x01" if value_text == "1" else b"\x00"))
            stored = 1.0 if value_text == "1" else 0.0
        elif kind == "e":
            code = _ERRORS.get(value_text)
            if code is None:
                raise Unsupported("error value")
            self.cells.append(b"\x03\x09" + head + bytes((code,)))
            stored = _Err(value_text)
        else:
            raise Unsupported(f"cell type {kind}")

        if self.first_col is None:
            self.first_col = col
        self.last_col = col
        if self.remembering and stored is not None:
            if len(self.known) >= _EVAL_CELL_LIMIT:
                self.remembering = False
                self.known.clear()
            else:
                self.known[(self.row, col)] = stored
        self.capture = None


def _shared_strings(archive: zipfile.ZipFile, name: str | None) -> list[str]:
    if name is None:
        return []
    items: list[str] = []
    with archive.open(name) as stream:
        for _, element in ET.iterparse(stream, events=("end",)):
            if element.tag == _MAIN + "si":
                if element.find(_MAIN + "r") is not None or element.find(_MAIN + "rPh") is not None:
                    raise Unsupported("formatted text in a cell")
                items.append(_unescape("".join(t.text or "" for t in element.iter(_MAIN + "t"))))
                element.clear()
    return items


def _target(base: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    parts = base.split("/")[:-1]
    for piece in target.split("/"):
        if piece == "..":
            parts.pop()
        elif piece and piece != ".":
            parts.append(piece)
    return "/".join(parts)


_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"


def _relationships(archive: zipfile.ZipFile, part: str) -> dict[str, tuple[str, str]]:
    folder, _, leaf = part.rpartition("/")
    rels = f"{folder}/_rels/{leaf}.rels" if folder else f"_rels/{leaf}.rels"
    found = {}
    for rel in ET.fromstring(archive.read(rels)):
        found[rel.get("Id")] = (rel.get("Type"), _target(part, rel.get("Target")))
    return found


def _sheet_records(sheet: _Sheet, margins: bytes) -> tuple[bytes, bytes]:
    """What goes before and after a sheet's rows."""
    frozen = sheet.frozen_rows
    view = bytearray(_WS_VIEW)
    flags = 0x0398 | (0x04 if sheet.show_grid else 0) | (0x40 if sheet.selected else 0)
    view[0:2] = struct.pack("<H", flags)
    head = [
        _record(129),
        _record(147, _WS_PROP_FLAGS + sheet.tab_color + struct.pack("<II", 0xFFFFFFFF, 0xFFFFFFFF) + struct.pack("<I", 0)),
        _record(148, struct.pack(
            "<IIII", sheet.first_row or 0, sheet.last_row, sheet.first_col or 0, sheet.last_col)),
        _record(133), _record(137, bytes(view)),
    ]
    selection = struct.pack("<IIIIIIIII", 3, 0, 0, 0, 1, 0, 0, 0, 0)
    if frozen:
        head.append(_record(151, struct.pack("<ddIIIB", 0.0, float(frozen), frozen, 0, 2, 3)))
        head.append(_record(152, selection))
        head.append(_record(152, struct.pack("<IIIIIIIII", 2, 0, 0, 0, 1, 0, 0, 0, 0)))
    else:
        head.append(_record(152, selection))
    head += [_record(138), _record(134), _record(485, _WS_FMT_INFO)]
    if sheet.columns:
        head += [_record(390), *sheet.columns, _record(391)]
    head.append(_record(145))
    tail = [_record(146)]
    if sheet.filter:
        tail += [_record(161, struct.pack("<IIII", *sheet.filter)), _record(162)]
    tail += [_record(476, margins), _record(130)]
    return b"".join(head), b"".join(tail)


# ---------------------------------------------------------------------------
# plain rows, converted without the XML parser
# ---------------------------------------------------------------------------
# A report is mostly millions of cells that are plain text, numbers or empty styled cells, and the XML
# parser calls Python for every element of them. Rows made only of such cells are converted straight from
# their text instead, into exactly the records the parser route produces; any other row (a formula, a
# boolean, an error, rich text, a row with attributes, an entity other than & < >) still goes through the
# parser, so unusual content is handled, and refused, exactly as before.

_FAST_ROWS = True

_CELL_FORMS = (
    r'<c(?: r="[A-Z]{1,3}[0-9]{1,7}")?(?: s="[0-9]+")?(?: t="inlineStr")?'
    r'(?:/>|>(?:<is><t(?: xml:space="preserve")?>[^<]*</t></is>|<v>[^<]*</v>)</c>)'
)
_PLAIN_BODY = re.compile(f"(?:{_CELL_FORMS})*")          # a row's cells, and nothing else
_PLAIN_CELL = re.compile(
    r'<c(?: r="([A-Z]{1,3})[0-9]{1,7}")?(?: s="([0-9]+)")?(?: (t)="inlineStr")?'
    r'(?:/>|>(?:<is><t(?: xml:space="preserve")?>([^<]*)</t></is>|<v>([^<]*)</v>)</c>)'
)
_OTHER_ENTITY = re.compile(r"&(?!amp;|lt;|gt;)")
_COLUMNS: dict[str, int] = {}
_COLUMN_HEADS = [struct.pack("<I", col) for col in range(_MAX_COLS)]
_NUMBERS: dict[str, tuple[bytes, bytes, float]] = {}      # a number's text -> (record start, record end, value)
_NUMBERS_LIMIT = 100_000


def _number_parts(value: float) -> tuple[bytes, bytes]:
    """_cell_number split around the column and style: what goes before them and what after."""
    if not math.isfinite(value):
        raise Unsupported("number that is not finite")
    if value == 0:
        value = 0.0                                   # Excel does not keep a negative zero
    if abs(value) < 2 ** 29 and value == int(value):
        return b"\x02\x0c", struct.pack("<I", ((int(value) << 2) | 2) & 0xFFFFFFFF)
    bits = struct.unpack("<Q", struct.pack("<d", value))[0]
    if bits & 0xFFFFFFFF == 0 and (bits >> 32) & 3 == 0:
        return b"\x02\x0c", struct.pack("<I", bits >> 32)
    return b"\x05\x10", struct.pack("<d", value)


def _plain_row(reader: "_SheetReader", number: int, body: str) -> bool:
    """Convert one ``<row r="N">...</row>`` of plain cells. False, with nothing changed, if the row holds
    anything else: the caller then hands the row to the XML parser."""
    if _PLAIN_BODY.fullmatch(body) is None:
        return False
    heads = reader.__dict__.setdefault("_plain_heads", {})        # (column, style) -> the record's column + style
    styles, style_count = reader.styles, reader.style_count
    items = []                          # (text, column, head, number text): checked before anything is changed
    col = -1
    for letters, style, is_text, text, value in _PLAIN_CELL.findall(body):
        if letters:
            col = _COLUMNS.get(letters)
            if col is None:
                col = _COLUMNS[letters] = _column_index(letters)
        else:
            col += 1
        key = (col, style)
        head = heads.get(key)
        if head is None:
            index = int(style) if style else 0
            if col >= _MAX_COLS or index >= style_count:
                return False
            head = heads[key] = _COLUMN_HEADS[col] + styles[index]
        if is_text:
            if "&" in text:
                if _OTHER_ENTITY.search(text):
                    return False
                text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
            if "\r" in text:            # the XML parser turns CRLF and a lone CR into LF
                text = text.replace("\r\n", "\n").replace("\r", "\n")
            if "_x" in text:
                text = _unescape(text)
            items.append((text, col, head, None))
        elif value:
            items.append((None, col, head, value))
        else:
            items.append(("", col, head, None))
    # nothing can fall back from here on: add to the string table and build the records
    cells: list[bytes] = []
    add = cells.append
    strings = reader.strings.add
    remember = reader.remembering
    remembered = []
    for text, column, head, number_text in items:
        if number_text is not None:
            entry = _NUMBERS.get(number_text)
            if entry is None:
                number_value = float(number_text)
                start, end = _number_parts(number_value)
                if len(_NUMBERS) >= _NUMBERS_LIMIT:
                    _NUMBERS.clear()
                entry = _NUMBERS[number_text] = (start, end, number_value)
            add(entry[0] + head + entry[1])
            if remember:
                remembered.append((column, entry[2]))
        elif text == "":
            add(b"\x01\x08" + head)
        else:
            add(b"\x07\x0c" + head + struct.pack("<I", strings(text)))
            if remember:
                remembered.append((column, text))
    # the reader's own state, as the parser route leaves it, then its own end-of-row
    reader._start_row({"r": str(number)})
    reader.cells = cells
    reader.first_col = items[0][1] if items else None
    if items:
        reader.last_col = items[-1][1]
    if remember:
        known, row = reader.known, reader.row
        for column, stored in remembered:
            if len(known) >= _EVAL_CELL_LIMIT:
                reader.remembering = False
                known.clear()
                break
            known[(row, column)] = stored
    reader._end_row()
    return True


def _feed_rows(text: str, reader: "_SheetReader", parser) -> None:
    """The rows between two cut points (each ends with </row>): plain ones directly, anything else through
    the parser."""
    pieces = text.split("</row>")
    last = pieces.pop()                 # what follows the final </row>: nothing, normally
    for piece in pieces:
        if piece.startswith('<row r="'):
            rest = piece[8:]
            quote = rest.find('">')
            if quote > 0 and rest[:quote].isdigit() and _plain_row(reader, int(rest[:quote]), rest[quote + 2:]):
                continue
        parser.feed((piece + "</row>").encode("utf-8"))
    if last:
        parser.feed(last.encode("utf-8"))


def _feed_sheet(stream, reader: "_SheetReader", parser) -> None:
    """Give a worksheet's XML to ``parser`` (the reader's), converting the plain rows directly."""
    pending = b""
    inside = False                      # past <sheetData>
    done = False                        # past </sheetData>: the rest is for the parser
    while True:
        block = stream.read(1 << 20)
        if block:
            pending += block
        if done or not _FAST_ROWS:
            if pending:
                parser.feed(pending)
                pending = b""
            if block:
                continue
            return
        if not inside:
            at = pending.find(b"<sheetData>")
            if at < 0:
                if block:
                    continue
                parser.feed(pending)
                return
            at += len(b"<sheetData>")
            parser.feed(pending[:at])
            pending = pending[at:]
            inside = True
        end = pending.find(b"</sheetData>")
        if end >= 0:
            rows, pending = pending[:end], pending[end:]
            done = True
        else:
            cut = pending.rfind(b"</row>")
            if cut < 0:
                if block:
                    continue
                parser.feed(pending)
                return
            cut += len(b"</row>")
            rows, pending = pending[:cut], pending[cut:]
        if rows:
            _feed_rows(rows.decode("utf-8"), reader, parser)
        if done:
            parser.feed(pending)
            pending = b""
            if block:
                continue
            return
        if not block:
            if pending:
                parser.feed(pending)
            return


_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="bin" ContentType="application/vnd.ms-excel.sheet.binary.macroEnabled.main"/>'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    "{sheets}"
    "{theme}"
    '<Override PartName="/xl/styles.bin" ContentType="application/vnd.ms-excel.styles"/>'
    '<Override PartName="/xl/sharedStrings.bin" ContentType="application/vnd.ms-excel.sharedStrings"/>'
    "</Types>"
)


def _convert(source: Path, destination: Path) -> None:
    with zipfile.ZipFile(source) as archive:
        names = set(archive.namelist())
        root_rels = ET.fromstring(archive.read("_rels/.rels"))
        book_part = next(
            _target("workbook-root", rel.get("Target")) for rel in root_rels
            if rel.get("Type", "").endswith("/officeDocument")
        )
        book = ET.fromstring(archive.read(book_part))
        rels = _relationships(archive, book_part)

        properties = book.find(_MAIN + "workbookPr")
        date_1904 = properties is not None and properties.get("date1904") in ("1", "true")
        sheets: list[tuple[_Sheet, str, int]] = []
        for item in book.find(_MAIN + "sheets"):
            kind, part = rels[item.get(_REL + "id")]
            if not kind.endswith("/worksheet"):
                raise Unsupported("chart sheet")
            sheets.append((_Sheet(item.get("name"), item.get("state", "visible")), part, int(item.get("sheetId"))))
        if not sheets:
            raise Unsupported("no sheets")
        for defined in book.findall(f"{_MAIN}definedNames/{_MAIN}definedName"):
            if defined.get("name") != "_xlnm._FilterDatabase":
                raise Unsupported("defined name")
        views = book.find(f"{_MAIN}bookViews/{_MAIN}workbookView")
        active = int(views.get("activeTab", 0)) if views is not None else 0
        if not 0 <= active < len(sheets):
            active = 0
        sheets[active][0].selected = True

        styles_part = next((p for k, p in rels.values() if k.endswith("/styles")), None)
        shared_part = next((p for k, p in rels.values() if k.endswith("/sharedStrings")), None)
        theme_part = next((p for k, p in rels.values() if k.endswith("/theme")), None)
        if styles_part is None:
            raise Unsupported("no styles")
        styles_bin, style_count = _styles(archive.read(styles_part))
        shared = _shared_strings(archive, shared_part)
        strings = _Strings()

        count = len(sheets)
        sheet_files = [f"xl/worksheets/sheet{i}.bin" for i in range(1, count + 1)]
        has_theme = theme_part in names
        content_types = _CONTENT_TYPES.format(
            sheets="".join(
                f'<Override PartName="/{path}" ContentType="application/vnd.ms-excel.worksheet"/>'
                for path in sheet_files
            ),
            theme=(
                '<Override PartName="/xl/theme/theme1.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
            ) if has_theme else "",
        )

        with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as out:
            out.writestr("[Content_Types].xml", content_types)
            out.writestr(
                "_rels/.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'<Relationship Id="rId1" Type="{_TYPE}officeDocument" Target="xl/workbook.bin"/>'
                "</Relationships>",
            )
            relationships = "".join(
                f'<Relationship Id="rId{i}" Type="{_TYPE}worksheet" Target="worksheets/sheet{i}.bin"/>'
                for i in range(1, count + 1)
            )
            relationships += f'<Relationship Id="rId{count + 1}" Type="{_TYPE}styles" Target="styles.bin"/>'
            relationships += f'<Relationship Id="rId{count + 2}" Type="{_TYPE}sharedStrings" Target="sharedStrings.bin"/>'
            if has_theme:
                relationships += f'<Relationship Id="rId{count + 3}" Type="{_TYPE}theme" Target="theme/theme1.xml"/>'
                out.writestr("xl/theme/theme1.xml", archive.read(theme_part))
            out.writestr(
                "xl/_rels/workbook.bin.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f"{relationships}</Relationships>",
            )
            out.writestr("xl/styles.bin", styles_bin)

            for (sheet, part, _), path in zip(sheets, sheet_files):
                with tempfile.TemporaryFile(dir=str(destination.parent)) as body:
                    reader = _SheetReader(sheet, strings, shared, style_count, body)
                    reader.sheet_positions = {other.name.casefold(): i for i, (other, _, _) in enumerate(sheets)}
                    parser = ET.XMLParser(target=reader)
                    with archive.open(part) as stream:
                        _feed_sheet(stream, reader, parser)
                    parser.close()
                    head, tail = _sheet_records(sheet, reader.margins)
                    with out.open(path, "w", force_zip64=True) as target:
                        target.write(head)
                        body.seek(0)
                        shutil.copyfileobj(body, target, 1 << 20)
                        target.write(tail)

            out.writestr("xl/sharedStrings.bin", strings.records())
            out.writestr("xl/workbook.bin", _workbook(sheets, active, date_1904))


def _workbook(sheets: list[tuple[_Sheet, str, int]], active: int, date_1904: bool) -> bytes:
    parts = [
        _record(131),
        _record(128, bytes(16) + _wide("xl") + _wide("5") + _wide("5") + _wide("9303")),
        _record(153, struct.pack("<III", 0x00010020 | (1 if date_1904 else 0), 0, 0)),
        _record(135),
        _record(158, struct.pack("<iiiiiIIB", 0x1FE, 0x267, 0x36E7, 0x14CD, 600, 0, active, 0x78)),
        _record(136),
        _record(143),
    ]
    for number, (sheet, _, sheet_id) in enumerate(sheets, 1):
        state = {"visible": 0, "hidden": 1, "veryHidden": 2}.get(sheet.state, 0)
        parts.append(_record(156, struct.pack("<II", state, sheet_id) + _wide(f"rId{number}") + _wide(sheet.name)))
    parts += [_record(144), _record(353), _record(357)]
    parts.append(_record(362, struct.pack("<I", len(sheets)) + b"".join(
        struct.pack("<III", 0, i, i) for i in range(len(sheets)))))
    parts.append(_record(354))
    for index, (sheet, _, _) in enumerate(sheets):
        if sheet.filter:
            row1, row2, col1, col2 = sheet.filter
            area = b"\x3b" + struct.pack("<HIIHH", index, row1, row2, col1, col2)
            parts.append(_record(39, struct.pack("<IBI", 0x21, 0, index) + _wide("_FilterDatabase")
                                 + struct.pack("<I", len(area)) + area + struct.pack("<I", 0) + struct.pack("<I", 0xFFFFFFFF)))
    parts.append(_record(157, struct.pack("<IIIdIH", 0x238D5, 1, 100, 0.001, 1, 0x6B)))
    parts += [_record(155, b"\x00"), _record(132)]
    return b"".join(parts)


def convert(source: str | Path, destination: str | Path) -> None:
    """Write ``source`` (.xlsx) as ``destination`` (.xlsb). Raises
    ``Unsupported`` for a workbook with something this does not convert, and
    never leaves a partly written ``destination``."""
    source, destination = Path(source), Path(destination)
    partial = destination.with_name(destination.name + ".partial")
    try:
        _convert(source, partial)
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)
