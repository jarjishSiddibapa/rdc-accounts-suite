"""The cut-off month: a report includes periods / months up to it and none after.

The three reports label their months differently ("Jul-26" for Unaccounted and the Expense PO, "Jul-2026" for
Pending MRN), and a cut-off is written "2026-07" everywhere it is chosen.
"""

from __future__ import annotations

import re
from datetime import date, datetime

_CUTOFF_RE = re.compile(r"\d{4}-(0[1-9]|1[0-2])")


def parse(value: str | None) -> str | None:
    """The cut-off as "YYYY-MM", or None for no cut-off; ValueError for anything else."""
    text = str(value or "").strip()
    if not text:
        return None
    if not _CUTOFF_RE.fullmatch(text):
        raise ValueError("Pick the cut-off month.")
    return text


def month_of(label) -> str | None:
    """"Jul-26" or "Jul-2026" as "2026-07"; None for a label that is not a month."""
    text = str(label).strip()
    for pattern in ("%b-%y", "%b-%Y"):
        try:
            return datetime.strptime(text, pattern).strftime("%Y-%m")
        except ValueError:
            continue
    return None


def is_after(label, cutoff: str | None) -> bool:
    """Whether a month label is later than the cut-off. A label that cannot be read is never cut off."""
    month = month_of(label)
    return bool(cutoff and month and month > cutoff)


def after(labels, cutoff: str | None) -> set[str]:
    """The labels among ``labels`` that the cut-off leaves out."""
    return {str(label) for label in labels if is_after(label, cutoff)}


def label(cutoff: str) -> str:
    """"2026-07" as "Jul-26"."""
    return date(int(cutoff[:4]), int(cutoff[5:]), 1).strftime("%b-%y")


def previous_quarter_start(day: date) -> date:
    """The first day of the calendar quarter before ``day``'s: how far back the ERP is read by default."""
    index = (day.year * 12 + day.month - 1) // 3 * 3 - 3
    return date(index // 12, index % 12 + 1, 1)
