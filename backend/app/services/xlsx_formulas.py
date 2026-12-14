"""Excel formulas for the figures a report works out: pivot and summary cells.

Rule for every workbook the suite writes: a figure that is calculated from other rows is an Excel formula over
those rows, not a number pasted in; and a date is a real Excel date, never text.

``set_formula`` writes the formula and remembers the figure the program worked out. ``cache_formula_values``
(app.services.xlsx_formula_cache) stores it as the cell's cached value, so the file reads the same before Excel
recalculates it: in Protected View, in a preview pane, in the mail body.

Only functions Excel 2007 and later have (COUNTIFS, SUMIFS, SUMPRODUCT). COUNTIFS and SUMIFS ignore capitals, so
where two names differ only in capitals (``mixed_case``), or a name would be read as a pattern (holds * ? ~ or
starts with = < >), the same figure is written with SUMPRODUCT and EXACT instead.
"""

from __future__ import annotations

import datetime as _dt
from typing import NamedTuple

from openpyxl.utils import get_column_letter


def text(value) -> str:
    """A string literal inside a formula."""
    return '"' + str(value).replace('"', '""') + '"'


class Compare(NamedTuple):
    """A criterion other than "equals": ``Compare(">=", a_date)``, or ``Compare("<>", None)`` for not blank."""
    sign: str
    value: object


def _literal(value) -> str:
    if value is None:
        return '""'
    if isinstance(value, _dt.date):
        return f"DATE({value.year},{value.month},{value.day})"
    if isinstance(value, (int, float)):
        return str(value)
    return text(value)


def criterion(value) -> str:
    """The COUNTIFS / SUMIFS criterion for ``value``; a blank matches blank cells."""
    if isinstance(value, Compare):
        return text(value.sign) + ("" if value.value is None else "&" + _literal(value.value))
    return _literal(value)


def mixed_case(names) -> bool:
    """Whether two different names differ only in capitals, which COUNTIFS and SUMIFS would count together."""
    seen: dict = {}
    return any(seen.setdefault(str(name).casefold(), str(name)) != str(name) for name in names)


def reads_as_pattern(names) -> bool:
    """Whether a criterion taken straight from one of these cells would be read as a pattern or a comparison."""
    return any(any(mark in str(name) for mark in "*?~") or str(name)[:1] in ("=", "<", ">") for name in names)


def _needs_exact(pairs) -> bool:
    return reads_as_pattern(value for _, value in pairs if isinstance(value, str))


def _matching(pairs) -> str:
    """The pairs as one array of 0s and 1s, capitals and all, for SUMPRODUCT."""
    tests = []
    for area, value in pairs:
        if isinstance(value, Compare):
            tests.append(f"({area}{value.sign}{_literal(value.value)})")
        elif isinstance(value, _dt.date):
            tests.append(f"({area}={_literal(value)})")
        else:
            tests.append(f"EXACT({area},{_literal(value)})")
    return "*".join(tests) if len(tests) > 1 else "--" + tests[0]


def column_ref(sheet_name: str, column: int, first_row: int, last_row: int) -> str:
    """'Sheet name'!$C$2:$C$900 - one column of the data sheet."""
    letter = get_column_letter(column)
    quoted = sheet_name.replace("'", "''")
    return f"'{quoted}'!${letter}${first_row}:${letter}${max(last_row, first_row)}"


def count_ifs(pairs, exact: bool = False) -> str:
    """=COUNTIFS(...) for [(range, value), ...]."""
    if exact or _needs_exact(pairs):
        return f"=SUMPRODUCT({_matching(pairs)})"
    return "=COUNTIFS(" + ",".join(f"{area},{criterion(value)}" for area, value in pairs) + ")"


def sum_ifs(amounts: str, pairs, exact: bool = False) -> str:
    """=SUMIFS(amounts, range, value, ...)."""
    if exact or _needs_exact(pairs):
        return f"=SUMPRODUCT({_matching(pairs)},{amounts})"
    return f"=SUMIFS({amounts}," + ",".join(f"{area},{criterion(value)}" for area, value in pairs) + ")"


def columns_of(sheet, header_row: int = 1) -> dict:
    """{heading: column number} of a data sheet."""
    return {sheet.cell(header_row, n).value: n for n in range(1, sheet.max_column + 1)}


def set_formula(cell, formula: str, value) -> None:
    """Put ``formula`` in an openpyxl cell, remembering ``value`` as its result."""
    cell.value = formula
    sheet = cell.parent
    known = getattr(sheet, "_formula_values", None)
    if known is None:
        known = sheet._formula_values = {}
    known[cell.coordinate] = value
