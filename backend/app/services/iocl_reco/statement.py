"""Read IOCL's "Customer Transaction Details Report" (CSV as downloaded, or saved as Excel).

The report has a few lines of summary on top, then one row per transaction, newest first. Only ``Sale`` rows go
into the reconciliation. The report prints no opening or closing balance, so both come from the running ``Balance``
column of the card account (CCMS) rows: the opening balance is the balance before the first transaction, the closing
balance the balance after the last one. They are then checked against the sale and recharge totals IOCL prints on top.
"""

from __future__ import annotations

import collections
import datetime as _dt
import re
from dataclasses import dataclass, field

from app.jobs import JobUserError
from app.services import tabular_input

CARD_HEADING = "Customer ID/Card PAN"
_REQUIRED = ("Txn ID", "Txn Date", "Txn Type", "Amount", "Balance", CARD_HEADING)

_DATE_HEADINGS = {"txn date", "settlement date", "fueltimestamp", "incentive approved date", "incentive award date"}
_NUMBER_HEADINGS = {"sno.", "rsp", "quantity", "deduction", "amount", "balance", "odometer (user entry)"}
_DATE_FORMATS = ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y",
                 "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d-%b-%Y %H:%M:%S", "%d-%b-%Y")
_NUMBER = re.compile(r"^-?(\d+|\d{1,3}(,\d{2,3})+)(\.\d+)?$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


@dataclass
class Statement:
    columns: list[str]
    sales: list[dict]                       # one dict per Sale row, in the statement's order
    opening: float
    closing: float
    period_from: _dt.date
    period_to: _dt.date
    customer_id: str = ""
    money_in: float = 0.0                   # recharges and other credits in the file
    money_out: float = 0.0                  # sales and recharge reversals in the file
    balance_check: str = ""                 # "iocl": agrees with IOCL's totals; "rows": every row follows; "": unproven
    warnings: list[str] = field(default_factory=list)

    @property
    def total(self) -> float:
        return round(sum(row["Amount"] for row in self.sales), 2)


def clean(value) -> str:
    """A cell as text: IOCL puts apostrophes around some values to keep Excel from reading them as numbers."""
    if value is None or value != value:                                          # None or NaN
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return _CONTROL.sub("", str(value)).strip().strip("'").strip()


def card_of(value) -> str:
    """The card number (digits only), or "" when the cell is not one."""
    text = clean(value).replace(" ", "")
    return text if text.isdigit() and len(text) >= 10 else ""


def as_date(value):
    if isinstance(value, _dt.datetime):
        return value
    if isinstance(value, _dt.date):
        return _dt.datetime(value.year, value.month, value.day)
    text = clean(value)
    for form in _DATE_FORMATS:
        try:
            return _dt.datetime.strptime(text, form)
        except ValueError:
            continue
    return None


def as_number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return None if value != value else float(value)
    text = clean(value)
    return float(text.replace(",", "")) if _NUMBER.match(text) else None


def _typed(heading: str, value):
    name = heading.casefold()
    if name in _DATE_HEADINGS:
        return as_date(value) or clean(value)
    if name in _NUMBER_HEADINGS:
        number = as_number(value)
        if number is None:
            return clean(value)
        return int(number) if name == "sno." else number
    return clean(value)


def _is_debit(txn_type: str) -> bool:
    """Whether a row takes money off the card account: a sale, or a recharge being reversed."""
    kind = txn_type.casefold()
    reversed_ = "revers" in kind
    return ("sale" in kind and not reversed_) or ("recharge" in kind and reversed_)


def _wrong_file(name: str) -> JobUserError:
    return JobUserError(
        f"'{name}' does not look like the IOCL statement (Customer Transaction Details Report): no heading row with "
        f"{', '.join(_REQUIRED)} was found. Download the statement from IOCL as CSV and upload it as it is."
    )


def read(path, shown_name: str) -> Statement:
    grid = tabular_input.read_grid(path)
    rows = [[None if (v is None or v != v) else v for v in row] for row in grid.values.tolist()]

    head_at, columns = None, []
    for index, row in enumerate(rows[:200]):
        cells = [clean(v) for v in row]
        if all(name in cells for name in _REQUIRED):
            head_at, columns = index, cells
            break
    if head_at is None:
        raise _wrong_file(shown_name)
    while columns and not columns[-1]:
        columns.pop()

    preamble = [[clean(v) for v in row] for row in rows[:head_at]]        # empty cells kept: columns line up
    records = []
    for row in rows[head_at + 1:]:
        record = {name: _typed(name, row[i] if i < len(row) else None) for i, name in enumerate(columns) if name}
        if record.get("Txn Type"):
            records.append(record)

    sales = [r for r in records if r["Txn Type"].casefold() == "sale"]
    if not sales:
        raise JobUserError(f"'{shown_name}' has no Sale rows, so there is nothing to reconcile.")
    repaired = 0
    for record in sales:
        # A CSV that was saved from Excel can hold a card number as 7.13E+15. A card sale also carries the full
        # number under "Txn Mode Value".
        if not card_of(record[CARD_HEADING]) and str(record.get("Txn Mode", "")).upper() == "CARD":
            other = card_of(record.get("Txn Mode Value"))
            if len(other) == 16:
                record[CARD_HEADING] = other
                repaired += 1
    for record in sales:
        label = f"Txn ID {record.get('Txn ID') or '(blank)'}"
        if not isinstance(record["Amount"], float):
            raise JobUserError(f"'{shown_name}': the Amount of {label} is not a number.")
        if not card_of(record[CARD_HEADING]):
            raise JobUserError(f"'{shown_name}': {label} has no card number in '{CARD_HEADING}'. Excel turns long "
                               "card numbers into rounded figures: upload the CSV as downloaded from IOCL.")

    # The card account's own rows (loyalty points run on a balance of their own)
    account = [r for r in records
               if clean(r.get("Currency", "CCMS")).upper() in ("", "CCMS")
               and isinstance(r["Amount"], float) and isinstance(r["Balance"], float)]
    if not account:
        raise JobUserError(f"'{shown_name}' has no running balance to take the opening and closing balance from.")
    first, last = as_date(account[0]["Txn Date"]), as_date(account[-1]["Txn Date"])
    if first and last and first < last:
        account.reverse()                                                        # keep newest first
    ends = _chain_ends(account)
    breaks = 0
    for newer, older in zip(account, account[1:]):
        if abs(older["Balance"] + _signed(newer) - newer["Balance"]) > 0.011:
            breaks += 1
    if ends:                                    # every row is there, in whatever order rows of one second are listed
        opening, closing = ends
    else:
        opening = account[-1]["Balance"] - _signed(account[-1])
        closing = account[0]["Balance"]
    money_out = round(-sum(_signed(r) for r in account if _signed(r) < 0), 2)
    money_in = round(sum(_signed(r) for r in account if _signed(r) > 0), 2)

    dates = sorted(d for d in (as_date(r["Txn Date"]) for r in records) if d)
    if not dates:
        raise JobUserError(f"'{shown_name}': the Txn Date column has no dates that could be read.")
    period_from, period_to = dates[0].date(), dates[-1].date()
    customer_id = ""
    for line in preamble:
        match = re.search(r"Period\s*:\s*(\d{2}/\d{2}/\d{4})\s*To\s*(\d{2}/\d{2}/\d{4})", " ".join(line), re.I)
        if match:
            period_from, period_to = (as_date(g).date() for g in match.groups())
        match = re.search(r"Customer ID\s*:\s*(\d+)", " ".join(line), re.I)
        if match:
            customer_id = match.group(1)

    statement = Statement(columns=[c for c in columns if c], sales=sales, opening=round(opening, 2),
                          closing=round(closing, 2), period_from=period_from, period_to=period_to,
                          customer_id=customer_id, money_in=money_in, money_out=money_out)
    if repaired:
        statement.warnings.append(
            f"{repaired} Sale row(s) had a damaged card number (saved from Excel as 7.13E+15). The number was taken "
            "from Txn Mode Value. It is safer to upload the CSV as downloaded."
        )

    complete = bool(ends) or not breaks
    if not complete:
        statement.warnings.append(
            f"This file does not have every transaction: the running balance jumps in {breaks} place(s), as when "
            "recharges are left out. The opening balance is worked out from the first row in it and the closing balance "
            "from the last, so a recharge before the first or after the last row would be missed. Upload the statement "
            "as downloaded from IOCL."
        )
    totals = _stated_totals(preamble)
    if totals:
        sale, credit, reversed_ = totals
        if abs(sale - statement.total) > 0.5:
            statement.warnings.append(
                f"The statement's own summary says CCMS sales of {sale:,.2f}, but its Sale rows add up to "
                f"{statement.total:,.2f}."
            )
        expected = statement.opening + credit - sale - reversed_
        if abs(expected - statement.closing) <= 0.5:
            statement.balance_check = "iocl"
        else:
            statement.warnings.append(
                f"Check the balances: the opening balance with IOCL's recharge and sale totals gives a closing balance "
                f"of {expected:,.2f}, but the rows end at {statement.closing:,.2f}."
            )
    elif complete:
        statement.balance_check = "rows"
    failed = sum(1 for r in sales if clean(r.get("Status", "")) not in ("", "PT"))
    if failed:
        statement.warnings.append(f"{failed} Sale row(s) have a Status other than PT. They are included; check them.")
    return statement


def _signed(row: dict) -> float:
    return -row["Amount"] if _is_debit(row["Txn Type"]) else row["Amount"]


def _chain_ends(account: list[dict]) -> tuple[float, float] | None:
    """(opening, closing) found from the balances alone: the one balance no transaction leads to, and the one no
    transaction starts from. None when rows are missing (more than one of each) or the two are equal."""
    after = collections.Counter(round(r["Balance"] * 100) for r in account)
    before = collections.Counter(round((r["Balance"] - _signed(r)) * 100) for r in account)
    starts, ends = list((before - after).elements()), list((after - before).elements())
    if len(starts) == 1 and len(ends) == 1:
        return starts[0] / 100, ends[0] / 100
    return None


def _stated_totals(preamble: list[list[str]]) -> tuple[float, float, float] | None:
    """(sales, recharges, recharge reversals) from the "Transaction Summary (CCMS)" block at the top of the report.
    None when there is no such block, or it has figures (sale authorisations) this check cannot place."""
    for index, line in enumerate(preamble):
        names = [" ".join(cell.split()).casefold() for cell in line]
        if CARD_HEADING.casefold() not in names or "sale" not in names:
            continue
        values = next((row for row in preamble[index + 1:] if any(row)), [])

        def figure(matches) -> float:
            return sum(as_number(values[i]) or 0.0 for i, name in enumerate(names) if matches(name) and i < len(values))

        if figure(lambda n: n.startswith("ccms sale")):
            return None
        return (figure(lambda n: n == "sale"),
                figure(lambda n: n == "ccms recharge" or n.startswith("reload")),
                figure(lambda n: n == "recharge reverse"))
    return None
