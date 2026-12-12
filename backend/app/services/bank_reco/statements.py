"""Bank statement readers for the RDC Bank Reco Application.

One reader per statement layout; the layout is recognised from the file's content (never from its name or
extension), so a bank can also be told apart when the user picks the wrong bank. Each reader returns a
``Statement``: the account header, every line (date, narration, reference, debit, credit, running balance),
and the proof that the statement is complete - opening + credits - debits = closing.

Money in bank files is written in many ways; ``parse_amount`` copes with all of them:
  ``INR 5000000``, ``Rs. 1,25,000.50``, ``1,44,32,230.88 DR`` (Indian digit grouping, DR = minus),
  ``(1,200.00)``, ``-5000425``, ``_8099776.55``, ``12,345.00 Cr``, ``5.0E+6`` and plain numbers.

Sign convention everywhere (the bank's own, as the customer sees it): a credit is money IN, a debit money OUT, a
balance is negative when the account is overdrawn (a cash-credit / overdraft account shows ``... DR``).

No Excel / COM: ``.xls`` is read by xlrd, ``.xlsx`` by openpyxl, both through the suite's shared reader.
"""

from __future__ import annotations

import datetime as dt
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.jobs import JobUserError
from app.services import tabular_input

# layout keys (stored on the bank master)
SBI = "sbi"
HDFC = "hdfc"
HSBC = "hsbc"
IDFC = "idfc"
BANDHAN = "bandhan"
GENERIC = "generic"

LAYOUTS = {
    SBI: "State Bank of India statement (.xls text export)",
    HDFC: "HDFC Bank statement (Transaction Description / Debit-Credit flag)",
    HSBC: "HSBC statement (Credit amount / Debit amount)",
    IDFC: "IDFC FIRST Bank statement (Trans Date and Time)",
    BANDHAN: "Bandhan Bank statement (Detailed Statements)",
    GENERIC: "Any other bank (Date, Narration, Debit, Credit, Balance columns)",
}

TOLERANCE = 0.05  # rupees: rounding the bank's own balance chain


@dataclass
class Line:
    no: int  # 1-based position in the statement, oldest first
    date: dt.date
    narration: str
    reference: str
    debit: float  # money out, never negative
    credit: float  # money in, never negative
    balance: float | None = None  # running balance after the line, as the bank prints it
    time: str = ""

    @property
    def net(self) -> float:
        return round(self.credit - self.debit, 2)


@dataclass
class Statement:
    layout: str
    account_number: str = ""
    account_name: str = ""
    first_date: dt.date | None = None
    last_date: dt.date | None = None
    opening: float | None = None
    closing: float | None = None
    lines: list[Line] = field(default_factory=list)
    proof_difference: float = 0.0  # opening + credits - debits - closing
    warnings: list[str] = field(default_factory=list)

    @property
    def total_debits(self) -> float:
        return round(sum(x.debit for x in self.lines), 2)

    @property
    def total_credits(self) -> float:
        return round(sum(x.credit for x in self.lines), 2)

    @property
    def proves(self) -> bool:
        return abs(self.proof_difference) <= TOLERANCE

    def until(self, cutoff: dt.date) -> "Statement":
        """The statement as it stood at the end of ``cutoff``: later lines dropped, the closing balance that of the
        last line on or before it. A statement that ends before the cut-off is kept as it is (nothing happened later)."""
        keep = [x for x in self.lines if x.date <= cutoff]
        if len(keep) == len(self.lines):
            return self
        out = Statement(self.layout, self.account_number, self.account_name, warnings=list(self.warnings))
        out.lines = keep
        if not keep:
            out.opening = out.closing = self.opening
            out.warnings.append(f"The statement has no lines on or before the cut-off date {cutoff:%d-%b-%Y}.")
            return out
        out.first_date, out.last_date, out.opening = keep[0].date, keep[-1].date, self.opening
        later = sum(x.net for x in self.lines[len(keep):])
        out.closing = keep[-1].balance if keep[-1].balance is not None else round((self.closing or 0.0) - later, 2)
        out.proof_difference = round(out.opening + sum(x.net for x in keep) - out.closing, 2)
        out.warnings.append(f"{len(self.lines) - len(keep)} statement line(s) dated after the cut-off date "
                            f"{cutoff:%d-%b-%Y} are not part of this report (they stay stored for later periods); the "
                            f"closing balance is that of {out.last_date:%d-%b-%Y}.")
        return out


# ---- numbers and dates ----------------------------------------------------------------------------------------
_CCY = re.compile(r"(?:\b(?:INR|RS|RUPEES?)\b\.?|\b(?:INR|RS)\.?(?=[\d.])|₹)", re.I)  # 'INR 5,000', 'Rs.5,000', 'INR5000'
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")


def parse_amount(value) -> float | None:
    """Any way a bank writes an amount -> float (None for blank / not a number). DR / minus / brackets are negative,
    CR / plus are positive. ``INR`` / ``Rs`` and thousands separators (western or Indian) are ignored."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return None if v != v else v  # NaN
    text = str(value).strip().replace("\xa0", " ")
    if not text or text.lower() in ("nan", "none", "-", "--", "nil"):
        return None
    negative = False
    upper = text.upper()
    if upper.endswith("DR") or upper.endswith("DR."):
        negative, text = True, re.sub(r"DR\.?$", "", text, flags=re.I)
    elif upper.endswith("CR") or upper.endswith("CR."):
        text = re.sub(r"CR\.?$", "", text, flags=re.I)
    elif upper.startswith("DR ") or upper.startswith("DR."):
        negative, text = True, text[2:]
    elif upper.startswith("CR ") or upper.startswith("CR."):
        text = text[2:]
    text = _CCY.sub("", text).strip()
    if text.startswith("(") and text.endswith(")"):
        negative, text = not negative, text[1:-1]
    text = text.replace("_", "").replace(",", "").replace(" ", "")
    if text.endswith("-"):  # 1200.00-
        negative, text = not negative, text[:-1]
    if not text or not _NUMBER.fullmatch(text):
        return None
    v = float(text)
    return -abs(v) if negative else v


def money(value) -> float:
    """Like ``parse_amount`` but a blank is 0."""
    v = parse_amount(value)
    return 0.0 if v is None else v


_DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y", "%d %b %Y", "%d-%b-%Y", "%d-%b-%y", "%d %B %Y",
                 "%Y-%m-%d", "%Y/%m/%d", "%d.%m.%Y", "%d %b, %Y", "%b %d, %Y")


def parse_date(value) -> dt.date | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value != value:
            return None
        if 20_000 < float(value) < 80_000:  # an Excel serial date
            return (dt.datetime(1899, 12, 30) + dt.timedelta(days=float(value))).date()
        return None
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return None
    text = re.split(r"\s+(?=\d{1,2}:\d{2})", text)[0].strip()  # drop a time of day
    text = re.sub(r"\s+", " ", text)
    for fmt in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _time_of(value) -> str:
    m = re.search(r"(\d{1,2}:\d{2}(?::\d{2})?)", str(value or ""))
    return m.group(1) if m else ""


def _cell(grid, r, c):
    if c is None:  # the statement has no such column (e.g. no reference column)
        return None
    try:
        v = grid.iat[r, c]
    except IndexError:
        return None
    if v is None or (isinstance(v, float) and v != v):
        return None
    return v


def _text(v) -> str:
    return "" if v is None else re.sub(r"\s+", " ", str(v)).strip()


def _norm(v) -> str:
    return _text(v).lower()


# ---- content sniffing -----------------------------------------------------------------------------------------
def _read_text_file(path: Path) -> str | None:
    """SBI's ``.xls`` is really a tab separated text file."""
    try:
        head = path.read_bytes()[:4096]
    except OSError:
        return None
    if head[:2] == b"PK" or head[:8] == bytes.fromhex("D0CF11E0A1B11AE1") or b"<html" in head[:300].lower():
        return None
    try:
        return path.read_bytes().decode("utf-8", "ignore")
    except OSError:
        return None


def detect_layout(path) -> str | None:
    """Which bank's layout a file is, from its content; None when it matches none of them."""
    path = Path(path)
    raw = _read_text_file(path)
    if raw is not None:
        if re.search(r"^\s*Txn Date\s*\t\s*Value Date\s*\t\s*Description", raw, re.M | re.I) or "Account Name" in raw[:200]:
            return SBI
        return GENERIC if re.search(r"debit", raw, re.I) and re.search(r"credit", raw, re.I) else None
    grid = tabular_input.read_grid(path)
    top = [" | ".join(_norm(grid.iat[r, c]) for c in range(grid.shape[1])) for r in range(min(len(grid), 40))]
    blob = "\n".join(top)
    if "statement of account" in blob and "trans date and time" in blob:
        return IDFC
    if "detailed statements" in blob or ("cheque no./instrument no." in blob and "reference no." in blob):
        return BANDHAN
    if "transaction amount" in blob and "debit / credit" in blob:
        return HDFC
    if "credit amount" in blob and "debit amount" in blob and ("bank reference" in blob or "narrative" in blob):
        return HSBC
    return GENERIC if re.search(r"\bdebit", blob) and re.search(r"\bcredit", blob) else None


# ---- shared finishing -----------------------------------------------------------------------------------------
def _finish(st: Statement, newest_first: bool, closing_header: float | None, opening_header: float | None,
            label: str) -> Statement:
    """Order the lines oldest first, work out opening / closing, and prove the statement."""
    if not st.lines:
        raise JobUserError(f"No transactions were found in the {label}. Please upload the statement with its lines in it.")
    if newest_first:
        st.lines.reverse()
    for i, ln in enumerate(st.lines, 1):
        ln.no = i
    st.first_date = min(x.date for x in st.lines)
    st.last_date = max(x.date for x in st.lines)
    net = sum(x.net for x in st.lines)
    first, last = st.lines[0], st.lines[-1]
    st.opening = opening_header
    st.closing = closing_header
    if st.opening is None and first.balance is not None:
        st.opening = round(first.balance - first.net, 2)
    if st.closing is None and last.balance is not None:
        st.closing = round(last.balance, 2)
    if st.opening is None and st.closing is not None:
        st.opening = round(st.closing - net, 2)
        st.warnings.append("The statement does not show an opening balance; it was worked out from the closing "
                           "balance, so the completeness check is not independent.")
    if st.closing is None and st.opening is not None:
        st.closing = round(st.opening + net, 2)
        st.warnings.append("The statement does not show a closing balance; it was worked out from the opening balance.")
    if st.opening is None or st.closing is None:
        raise JobUserError(f"The {label} has no balance column or balance header, so its closing balance cannot be read.")
    st.proof_difference = round(st.opening + net - st.closing, 2)
    if not st.proves:
        st.warnings.append(
            f"The statement does not prove out: opening {st.opening:,.2f} + credits {st.total_credits:,.2f} - debits "
            f"{st.total_debits:,.2f} is {st.opening + net:,.2f}, but the closing balance is {st.closing:,.2f} "
            f"(difference {st.proof_difference:,.2f}). Lines may be missing from the file.")
    return st


def _newest_first(lines: list[Line]) -> bool:
    """True when the file lists the newest line first (by date, then time of day)."""
    keyed = [(x.date, x.time) for x in lines]
    if len(keyed) < 2:
        return False
    if keyed[0] != keyed[-1]:
        return keyed[0] > keyed[-1]
    return False


# ---- layouts --------------------------------------------------------------------------------------------------
def _find_row(grid, test, limit=80):
    for r in range(min(len(grid), limit)):
        cells = [_norm(grid.iat[r, c]) for c in range(grid.shape[1])]
        if test(cells):
            return r
    return None


def _col(cells, *patterns) -> int | None:
    for p in patterns:
        for i, c in enumerate(cells):
            if re.search(p, c):
                return i
    return None


def _header_value(grid, label_re, col_candidates=(1, 2, 3, 4)):
    for r in range(min(len(grid), 40)):
        if re.search(label_re, _norm(grid.iat[r, 0])):
            for c in col_candidates:
                v = _cell(grid, r, c)
                if v is not None and _text(v) != "":
                    return v
    return None


def _read_sbi(path: Path) -> Statement:
    raw = _read_text_file(path) or ""
    st = Statement(SBI)
    opening = closing = None
    rows = []
    in_table = False
    for line in raw.splitlines():
        parts = [p.strip() for p in line.split("\t")]
        key = parts[0].lower().rstrip(": ").strip() if parts else ""
        if not in_table:
            val = next((p for p in parts[1:] if p), "")
            if key.startswith("account name"):
                st.account_name = val
            elif key.startswith("account number"):
                st.account_number = val.lstrip("_")
            elif key.startswith("opening balance"):
                opening = parse_amount(val)
            elif key.startswith("book balance"):
                closing = parse_amount(val)
            elif parts[0].lower().startswith("txn date") and len(parts) > 5:
                in_table = True
            continue
        if len(parts) < 7 or parse_date(parts[0]) is None:
            continue
        rows.append(parts)
    for p in rows:
        d, v = parse_date(p[0]), parse_amount
        st.lines.append(Line(0, d, _text(p[2]), _text(p[3]), abs(money(p[5])), abs(money(p[6])),
                             v(p[7]) if len(p) > 7 else None))
    # SBI lists oldest first; its "Book Balance" is the balance now, which may be later than the statement end
    last_bal = st.lines[-1].balance if st.lines else None
    if closing is not None and last_bal is not None and abs(closing - last_bal) > TOLERANCE:
        closing = None  # the header balance is as of today, not of the statement end
    return _finish(st, False, closing, opening, "SBI statement")


def _read_hdfc(path: Path) -> Statement:
    grid = tabular_input.read_grid(path)
    st = Statement(HDFC, account_number=_text(_header_value(grid, r"^account number")),
                   account_name=_text(_header_value(grid, r"^customer name")))
    opening = parse_amount(_header_value(grid, r"^opening balance"))
    closing = parse_amount(_header_value(grid, r"^closing balance"))
    h = _find_row(grid, lambda c: any("transaction amount" in x for x in c) and any("debit / credit" in x for x in c))
    if h is None:
        raise JobUserError("This does not look like an HDFC statement (no 'Transaction Amount' / 'Debit / Credit' header).")
    cells = [_norm(grid.iat[h, c]) for c in range(grid.shape[1])]
    c_date, c_desc, c_amt = _col(cells, r"^transaction date"), _col(cells, r"description"), _col(cells, r"transaction amount")
    c_dc, c_ref, c_bal = _col(cells, r"debit / credit"), _col(cells, r"reference"), _col(cells, r"running balance|balance")
    for r in range(h + 1, len(grid)):
        d = parse_date(_cell(grid, r, c_date))
        amt = parse_amount(_cell(grid, r, c_amt))
        if d is None or amt is None:
            continue
        flag = _text(_cell(grid, r, c_dc)).upper()[:1]
        st.lines.append(Line(0, d, _text(_cell(grid, r, c_desc)), _text(_cell(grid, r, c_ref)),
                             abs(amt) if flag == "D" else 0.0, abs(amt) if flag == "C" else 0.0,
                             parse_amount(_cell(grid, r, c_bal)), _time_of(_cell(grid, r, c_date))))
    # HDFC's downloads differ: the "HDFC CC" export lists the newest line first, the "Accountstmt_..." export the
    # oldest first. The order is read from the lines' own dates and times; lines of one day are put in the bank's
    # booking order by their running balance when stored.
    return _finish(st, _newest_first(st.lines), closing, opening, "HDFC statement")


def _read_hsbc(path: Path) -> Statement:
    grid = tabular_input.read_grid(path)
    h = _find_row(grid, lambda c: any(x == "credit amount" for x in c) and any(x == "debit amount" for x in c), 10)
    if h is None:
        raise JobUserError("This does not look like an HSBC statement (no 'Credit amount' / 'Debit amount' header).")
    cells = [_norm(grid.iat[h, c]) for c in range(grid.shape[1])]
    c_cr, c_dr = _col(cells, r"^credit amount"), _col(cells, r"^debit amount")
    c_bal, c_nar, c_ref = _col(cells, r"^balance$"), _col(cells, r"^narrative"), _col(cells, r"^bank reference")
    c_cref, c_post, c_val = _col(cells, r"^customer reference"), _col(cells, r"^post date"), _col(cells, r"^value date")
    c_time = _col(cells, r"^time$")
    c_close = _col(cells, r"^closing ledger balance$")
    c_name, c_acct = _col(cells, r"^account name"), _col(cells, r"^account number")
    st = Statement(HSBC)
    closing = None
    for r in range(h + 1, len(grid)):
        d = parse_date(_cell(grid, r, c_post)) or parse_date(_cell(grid, r, c_val))
        cr, dr = parse_amount(_cell(grid, r, c_cr)), parse_amount(_cell(grid, r, c_dr))
        if d is None or (cr is None and dr is None):
            continue
        if not st.account_number:
            st.account_number, st.account_name = _text(_cell(grid, r, c_acct)), _text(_cell(grid, r, c_name))
            if c_close is not None:
                closing = parse_amount(_cell(grid, r, c_close))
        nar = " ".join(x for x in (_text(_cell(grid, r, c_nar)), _text(_cell(grid, r, c_cref))) if x and x != "NONREF")
        ref = _text(_cell(grid, r, c_ref))
        st.lines.append(Line(0, d, nar, "" if ref == "NONREF" else ref, abs(dr or 0.0), abs(cr or 0.0),
                             parse_amount(_cell(grid, r, c_bal)), _text(_cell(grid, r, c_time))))
    # the header's closing balance is the ledger balance after the newest line
    newest_first = _newest_first(st.lines)
    last_bal = st.lines[0 if newest_first else -1].balance if st.lines else None
    if closing is not None and last_bal is not None and abs(closing - last_bal) > TOLERANCE:
        closing = None
    return _finish(st, newest_first, closing, None, "HSBC statement")


def _read_idfc(path: Path) -> Statement:
    grid = tabular_input.read_grid(path)
    st = Statement(IDFC, account_number=_text(_header_value(grid, r"^account no")),
                   account_name=_text(_header_value(grid, r"^customer name")))
    top = _find_row(grid, lambda c: c[:4] == ["opening balance", "total debits", "total credits", "closing balance"], 40)
    opening = closing = None
    if top is not None:
        opening, closing = parse_amount(_cell(grid, top + 1, 0)), parse_amount(_cell(grid, top + 1, 3))
    h = _find_row(grid, lambda c: any("trans date" in x for x in c) and any(x == "debit" for x in c), 60)
    if h is None:
        raise JobUserError("This does not look like an IDFC FIRST statement (no 'Trans Date and Time' header).")
    cells = [_norm(grid.iat[h, c]) for c in range(grid.shape[1])]
    c_date, c_nar, c_ref = _col(cells, r"trans date"), _col(cells, r"transaction details"), _col(cells, r"ref")
    c_dr, c_cr, c_bal = _col(cells, r"^debit"), _col(cells, r"^credit"), _col(cells, r"^balance")
    for r in range(h + 1, len(grid)):
        d = parse_date(_cell(grid, r, c_date))
        if d is None:
            continue
        dr, cr = parse_amount(_cell(grid, r, c_dr)), parse_amount(_cell(grid, r, c_cr))
        if dr is None and cr is None:
            continue
        st.lines.append(Line(0, d, _text(_cell(grid, r, c_nar)), _text(_cell(grid, r, c_ref)), abs(dr or 0.0),
                             abs(cr or 0.0), parse_amount(_cell(grid, r, c_bal)), _time_of(_cell(grid, r, c_date))))
    return _finish(st, _newest_first(st.lines), closing, opening, "IDFC FIRST statement")


def _read_bandhan(path: Path) -> Statement:
    grid = tabular_input.read_grid(path)
    st = Statement(BANDHAN, account_number=_text(_header_value(grid, r"^account number")),
                   account_name=_text(_header_value(grid, r"^customer name")))
    h = _find_row(grid, lambda c: c[:1] == ["date"] and any(x == "debit" for x in c) and any(x == "credit" for x in c), 40)
    if h is None:
        raise JobUserError("This does not look like a Bandhan statement (no 'Date ... Credit / Debit / Balance' header).")
    cells = [_norm(grid.iat[h, c]) for c in range(grid.shape[1])]
    c_date, c_nar, c_ref = _col(cells, r"^date"), _col(cells, r"^description"), _col(cells, r"^reference")
    c_chq, c_dr, c_cr, c_bal = _col(cells, r"^cheque"), _col(cells, r"^debit"), _col(cells, r"^credit"), _col(cells, r"^balance")
    for r in range(h + 1, len(grid)):
        d = parse_date(_cell(grid, r, c_date))
        if d is None:
            continue
        dr, cr = parse_amount(_cell(grid, r, c_dr)), parse_amount(_cell(grid, r, c_cr))
        if dr is None and cr is None:
            continue
        ref = " ".join(x for x in (_text(_cell(grid, r, c_ref)), _text(_cell(grid, r, c_chq))) if x)
        st.lines.append(Line(0, d, _text(_cell(grid, r, c_nar)), ref, abs(dr or 0.0), abs(cr or 0.0),
                             parse_amount(_cell(grid, r, c_bal))))
    return _finish(st, _newest_first(st.lines), None, None, "Bandhan statement")


def _read_generic(path: Path) -> Statement:
    """Any other bank: a header row with Date, Narration/Description, Debit, Credit and (best) Balance."""
    raw = _read_text_file(path)
    if raw is not None:
        import csv
        import io

        import pandas as pd
        delimiter = "\t" if raw.count("\t") > raw.count(",") else ","
        grid = pd.DataFrame(list(csv.reader(io.StringIO(raw), delimiter=delimiter)))  # quoted "1,200.00" stays one cell
    else:
        grid = tabular_input.read_grid(path)
    h = _find_row(grid, lambda c: any(re.match(r"^(debit|withdrawal)", x) for x in c)
                  and any(re.match(r"^(credit|deposit)", x) for x in c), 80)
    if h is None:
        raise JobUserError("This file has no row with 'Debit' and 'Credit' columns, so it cannot be read as a statement.")
    cells = [_norm(grid.iat[h, c]) for c in range(grid.shape[1])]
    c_date = _col(cells, r"^(txn|transaction|post|trans)?\s*date", r"date")
    c_nar = _col(cells, r"narrat|description|particular|details|remarks")
    c_ref = _col(cells, r"ref|chq|cheque|instrument")
    c_dr, c_cr = _col(cells, r"^(debit|withdrawal)"), _col(cells, r"^(credit|deposit)")
    c_bal = _col(cells, r"^balance|closing balance|running")
    st = Statement(GENERIC)
    for r in range(h + 1, len(grid)):
        d = parse_date(_cell(grid, r, c_date))
        dr, cr = parse_amount(_cell(grid, r, c_dr)), parse_amount(_cell(grid, r, c_cr))
        if d is None or (dr is None and cr is None):
            continue
        st.lines.append(Line(0, d, _text(_cell(grid, r, c_nar)), _text(_cell(grid, r, c_ref)), abs(dr or 0.0),
                             abs(cr or 0.0), parse_amount(_cell(grid, r, c_bal)) if c_bal is not None else None))
    return _finish(st, _newest_first(st.lines), None, None, "statement")


_READERS = {SBI: _read_sbi, HDFC: _read_hdfc, HSBC: _read_hsbc, IDFC: _read_idfc, BANDHAN: _read_bandhan,
            GENERIC: _read_generic}


def read_statement(path, layout: str | None = None) -> Statement:
    """Read an uploaded bank statement. ``layout`` is the bank's configured layout; when the file is clearly another
    bank's, that is said plainly instead of reading wrong columns."""
    path = Path(path)
    found = detect_layout(path)
    if layout in (None, "", "auto"):
        layout = found
    elif found and found != layout and layout != GENERIC and found != GENERIC:
        raise JobUserError(f"This file looks like a {LAYOUTS[found]}, not a {LAYOUTS.get(layout, layout)}. "
                           "Please upload the statement of the bank you selected.")
    if layout is None:
        raise JobUserError("This file is not a bank statement the app can read (no Debit / Credit columns found).")
    return _READERS[layout](path)


def digits_of(text: str) -> str:
    return re.sub(r"\D", "", str(text or ""))
