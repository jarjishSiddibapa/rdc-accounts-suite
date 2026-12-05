"""RDC HUNDI number & Party Name Separator (app key: hundi-party-separator).

The bank statement (HDFC's download, always the same layout) is filled in: on every NEFT and FT row the party name
goes into "Bank Party Name" and the HUNDI number into "ERP Doc No" (statement.py). Both are read from the row's
"Transaction Description", whose fields are separated by " - ":

  NEFT - <IFSC> - <bank ref> - <HUNDI> - <account> - <party name>
  FT   <IFSC> - <10-digit ref> - <HUNDI> - <account> - <party name>

The HUNDI is the 4th field of a NEFT line and the 3rd of an FT line (the 13-digit number after the bank reference,
as the accounts team decided on 4 Dec 2026). The party name is everything after the account number, so a name that
itself holds " - " (for example "... LIMITED - CHN") is kept whole. Every other row is left as it was.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

HEADING = "Transaction Description"
MAX_ROWS = 200_000

_SEP = re.compile(r"\s+-\s+")
_NEFT_HEAD = re.compile(r"^NEFT$", re.IGNORECASE)
_FT_HEAD = re.compile(r"^FT\s+[A-Z]{4}0[A-Z0-9]{6}$", re.IGNORECASE)

# why a NEFT/FT row has no HUNDI number (shown on the page only; the statement gets no remarks column)
REMARK_SHORT_NEFT = "NEFT entry without a HUNDI number - only the party name was taken"
REMARK_SHORT = "Too few parts between ' - ' to find the HUNDI number"
REMARK_NOT_NUMBER = "HUNDI number is not all digits - please check"


@dataclass
class Split:
    description: str
    hundi: str = ""
    party: str = ""
    kind: str = ""          # "NEFT", "FT", "other" or "" (blank row)
    remark: str = ""


def _clean_party(parts: list[str]) -> str:
    return " - ".join(parts).strip().strip("-").strip()


def split_description(text) -> Split:
    """Split one Transaction Description."""
    description = "" if text is None or (isinstance(text, float) and math.isnan(text)) else str(text)
    stripped = description.strip()
    if not stripped:
        return Split(description="", kind="")
    parts = [p.strip() for p in _SEP.split(stripped)]
    head = parts[0]

    if _NEFT_HEAD.match(head):
        if len(parts) >= 6:
            return _with_hundi(Split(description, parts[3], _clean_party(parts[5:]), "NEFT"))
        if len(parts) == 5:
            # NEFT - IFSC - ref - account - name (a refund or a direct credit): there is no HUNDI field
            return Split(description, "", _clean_party(parts[4:]), "NEFT", REMARK_SHORT_NEFT)
        return Split(description, kind="NEFT", remark=REMARK_SHORT)

    if _FT_HEAD.match(head):
        if len(parts) >= 5:
            return _with_hundi(Split(description, parts[2], _clean_party(parts[4:]), "FT"))
        return Split(description, kind="FT", remark=REMARK_SHORT)

    return Split(description, kind="other")


def _with_hundi(row: Split) -> Split:
    if not row.hundi.isdigit():
        row.remark = REMARK_NOT_NUMBER
    return row


def counts(rows: list[Split]) -> dict:
    out = {"rows": len(rows), "neft": 0, "ft": 0, "other": 0, "blank": 0, "split": 0, "check": 0}
    for row in rows:
        out[{"NEFT": "neft", "FT": "ft", "other": "other", "": "blank"}[row.kind]] += 1
        if row.hundi:
            out["split"] += 1
        if row.remark:
            out["check"] += 1
    return out


# ── the input format: the bank statement's layout, with made-up rows ───────────────────────────────────────────────

TEMPLATE_HEADINGS = (
    "Reference No.", "Reference No.", "Transaction Date", "Remark", "Debit / Credit", "Transaction Description",
    "PAYMENT", "RECEIPT", "Reference No.", "Value Date", "Transaction Branch", "Bank Party Name", "ERP Party Name",
    "ERP Doc No",
)
TEMPLATE_SAMPLES = (
    # made-up entries in the two layouts (never real bank data)
    ("CX00000000AB12CD", date(2026, 12, 1), "C",
     "NEFT - ABCD0001234 - CX00000000AB12CD - 1001260000123 - 123456789012 -  SAMPLE TRADERS", 125000.0),
    ("2100000001", date(2026, 12, 1), "C",
     "FT   ABCD0004321 - 2100000001 - 1001260000124 - 50200000000001 -  M/S SAMPLE CONSTRUCTIONS", 98500.5),
    ("DEMOR22026120100000001", date(2026, 12, 2), "C",
     "RTGS Cr-ABCD0001234-DEMO INFRA LIMITED-RDC-DEMOR22026120100000001", 250000.0),
)


def write_template(path: str | Path) -> None:
    import xlsxwriter

    book = xlsxwriter.Workbook(str(path))
    try:
        sheet = book.add_worksheet("Statement")
        grey = {"bg_color": "#D9D9D9", "pattern": 1, "border": 1, "font_name": "Arial", "font_size": 10}
        head = book.add_format(grey)
        plain = book.add_format({"font_name": "Arial", "font_size": 10})
        money = book.add_format({"font_name": "Arial", "font_size": 10, "num_format": "0.00"})
        day = book.add_format({"font_name": "Arial", "font_size": 10, "num_format": "dd-mm-yyyy"})
        fill = book.add_format({"font_name": "Arial", "font_size": 10, "bg_color": "#FFF2CC", "pattern": 1})
        sheet.write_string(0, 0, "Opening Balance", head)
        sheet.write_number(0, 1, 0, money)
        sheet.write_string(1, 0, "Closing Balance", head)
        sheet.write_number(1, 1, 0, money)
        for col, title in enumerate(TEMPLATE_HEADINGS):
            sheet.write_string(2, col, title, head)
        for r, (ref, when, dc, text, amount) in enumerate(TEMPLATE_SAMPLES, start=3):
            sheet.write_string(r, 0, ref, plain)
            sheet.write_string(r, 1, ref, plain)
            sheet.write_datetime(r, 2, when, day)
            sheet.write_string(r, 4, dc, plain)
            sheet.write_string(r, 5, text, plain)
            sheet.write_number(r, 6, amount, money)
            sheet.write_number(r, 7, amount, money)
            sheet.write_string(r, 8, ref, plain)
            sheet.write_datetime(r, 9, when, day)
            sheet.write_string(r, 10, "DEMO BRANCH", plain)
            for col in (11, 13):
                sheet.write_blank(r, col, None, fill)
        widths = (18, 18, 12, 8, 8, 95, 12, 12, 18, 12, 18, 30, 24, 16)
        for col, width in enumerate(widths):
            sheet.set_column(col, col, width)
        sheet.freeze_panes(3, 0)

        info = book.add_worksheet("How to fill")
        bold = book.add_format({"bold": True})
        lines = [
            ("RDC HUNDI number & Party Name Separator - input format", bold), ("", None),
            ("Upload the bank statement exactly as it is (HDFC .xls, or .xlsx). This sheet shows its layout with", None),
            ("made-up rows. Only these columns matter, found by their headings:", None),
            ("  Transaction Description   read", None),
            ("  Bank Party Name           filled with the party name (yellow here)", None),
            ("  ERP Doc No                filled with the HUNDI number (yellow here)", None), ("", None),
            ("Two layouts are filled (fields separated by ' - '):", bold),
            ("NEFT - IFSC - bank ref - HUNDI - account - party name   (the HUNDI is the 4th field)", None),
            ("FT   IFSC - bank ref - HUNDI - account - party name     (the HUNDI is the 3rd field)", None),
            ("The party name is everything after the account number.", None), ("", None),
            ("Every other row (RTGS, IMPS, cheques, ...) and every other cell is left as it was.", None),
        ]
        for r, (line, fmt) in enumerate(lines):
            if line:
                info.write_string(r, 0, line, fmt)
        info.set_column(0, 0, 100)
    finally:
        book.close()
