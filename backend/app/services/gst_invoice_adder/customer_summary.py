"""The customer-wise sheet of the AR Ageing: one row per customer next to the invoice-wise "Invoice Wise Ageing" sheet.

Columns: Customer Name, Customer Group (when the ageing has it), Customer Account, Accounts Incharge (when the ageing has it), Sales Person Name,
Credit Limit, Payment Terms, Net Outstanding, Unapplied/Onaccount, Accounted / Gross Outstanding and the ageing
buckets.

    Net Outstanding = Accounted / Gross Outstanding - Unapplied/Onaccount

Gross is what the customer's invoices, debit memos and credit memos add up to; Unapplied/Onaccount is what its
open receipts add up to, shown as a positive amount. The buckets age the Gross items (a receipt has no due date to
age), so the buckets add up to the Gross column.

In the workbook every amount is an Excel formula over the invoice-wise sheet (SUMIFS by customer account), with
the same figures stored as its cached value, so the numbers show even before Excel has recalculated (Protected View).
"""

from __future__ import annotations

import pandas as pd

from app.services.erp_ageing import GROUP_COL, TYPE_COL
from app.services.report_dash import DASH, FMT_DEC

SHEET = "Customer Wise Ageing"
INVOICE_SHEET = "Invoice Wise Ageing"

NAME, ACCOUNT, INCHARGE, SALESPERSON = "Customer Name", "Customer Account", "Accounts Incharge", "Sales Person Name"
CREDIT, TERMS, AMOUNT = "Credit Limit", "Payment Terms", "Accounted Outstanding"
NET, UNAPPLIED, GROSS = "Net Outstanding", "Unapplied/Onaccount", "Accounted / Gross Outstanding"

_NEEDED = (NAME, ACCOUNT, TYPE_COL, AMOUNT)
_RECEIPTS = "Receipts"


def is_possible(df: pd.DataFrame) -> bool:
    """Only an ageing that has the customer, the type and the amount of each row can be summed by customer."""
    return all(column in df.columns for column in _NEEDED)


def _text(series: pd.Series) -> pd.Series:
    return series.where(series.notna(), "").astype(str).str.strip()


def _bucket_columns(df: pd.DataFrame) -> list[str]:
    from app.services.erp_ageing import _BUCKET_COLUMNS
    return [name for name in _BUCKET_COLUMNS.values() if name in df.columns]


def customer_rows(df: pd.DataFrame) -> tuple[list[str], list[dict]]:
    """(the bucket columns, one dict per customer, biggest Net Outstanding first). ``df`` holds only the rows
    that are written to the invoice-wise sheet."""
    buckets = _bucket_columns(df)
    key = _text(df[ACCOUNT]).replace("", DASH)
    is_receipt = _text(df[TYPE_COL]).str.lower().eq(_RECEIPTS.lower())
    amount = pd.to_numeric(df[AMOUNT], errors="coerce").fillna(0.0)

    frame = pd.DataFrame({"key": key, "gross": amount.where(~is_receipt, 0.0),
                          "unapplied": (-amount).where(is_receipt, 0.0)})
    for name in buckets:
        frame[name] = pd.to_numeric(df[name], errors="coerce").fillna(0.0).where(~is_receipt, 0.0)
    totals = frame.groupby("key", sort=False).sum()

    def first_text(column: str) -> pd.Series:
        if column not in df.columns:
            return pd.Series(dtype=object)
        text = pd.DataFrame({"key": key, "text": _text(df[column])})
        return text[text["text"] != ""].groupby("key", sort=False)["text"].first()

    names, sales, groups = first_text(NAME), first_text(SALESPERSON), first_text(GROUP_COL)

    incharges = pd.Series(dtype=object)
    if INCHARGE in df.columns:
        mine = pd.DataFrame({"key": key, "who": _text(df[INCHARGE]), "weight": amount.abs()})
        mine = mine[mine["who"] != ""].groupby(["key", "who"], sort=False)["weight"].sum().reset_index()
        mine = mine.sort_values(["key", "weight", "who"], ascending=[True, False, True])
        incharges = mine.groupby("key", sort=False)["who"].agg(", ".join)

    credit = pd.Series(dtype=float)
    if CREDIT in df.columns:
        credit = pd.to_numeric(df[CREDIT], errors="coerce").groupby(key, sort=False).max().dropna()

    terms = pd.Series(dtype=float)
    if TERMS in df.columns:
        days = pd.DataFrame({"key": key, "days": pd.to_numeric(df[TERMS], errors="coerce")}).dropna()
        if len(days):
            # the term most of the customer's rows carry (the longer one when they tie)
            counted = days.groupby(["key", "days"]).size().reset_index(name="rows")
            counted = counted.sort_values(["key", "rows", "days"], ascending=[True, False, False])
            terms = counted.drop_duplicates("key").set_index("key")["days"]

    rows = []
    for account, line in totals.iterrows():
        gross, unapplied = round(float(line["gross"]), 2), round(float(line["unapplied"]), 2)
        rows.append({
            "account": account,
            "name": names.get(account, ""),
            "group": groups.get(account, ""),
            "incharge": incharges.get(account, ""),
            "salesperson": sales.get(account, ""),
            "credit": float(credit[account]) if account in credit.index else None,
            "terms": int(terms[account]) if account in terms.index else None,
            "net": round(gross - unapplied, 2),
            "unapplied": unapplied,
            "gross": gross,
            "buckets": [round(float(line[name]), 2) for name in buckets],
        })
    rows.sort(key=lambda row: (-row["net"], row["name"].casefold(), row["account"]))
    return buckets, rows


def headings(df: pd.DataFrame, buckets: list[str]) -> list[str]:
    head = [NAME]
    if GROUP_COL in df.columns:
        head.append(GROUP_COL)
    head.append(ACCOUNT)
    if INCHARGE in df.columns:
        head.append(INCHARGE)
    return head + [SALESPERSON, CREDIT, TERMS, NET, UNAPPLIED, GROSS, *buckets]


def write_sheet(ws, df: pd.DataFrame, source_columns: list[str], last_detail_row: int, fmts: dict,
                buckets: list[str], rows: list[dict], formulas: bool) -> None:
    """Write the customer-wise sheet into ``ws`` (an xlsxwriter worksheet in constant-memory mode, so strictly row
    by row). ``source_columns`` are the invoice-wise sheet's columns in order, ``last_detail_row`` its last Excel
    row; ``fmts``: head, text, dec, whole (number formats of the invoice-wise sheet, so both look alike).
    ``formulas`` False writes the figures as plain numbers (a part of a split workbook has only some of the
    invoice rows, so its sums could not be formulas)."""
    from xlsxwriter.utility import xl_col_to_name, xl_rowcol_to_cell

    head = headings(df, buckets)
    column_of = {name: index for index, name in enumerate(head)}
    sums = [NET, UNAPPLIED, GROSS, *buckets]

    def detail_range(name: str) -> str:
        letter = xl_col_to_name(source_columns.index(name))
        return f"'{INVOICE_SHEET}'!${letter}$2:${letter}${last_detail_row}"

    account_range, type_range = detail_range(ACCOUNT), detail_range(TYPE_COL)
    amount_range = detail_range(AMOUNT)

    widths = {NAME: 42, GROUP_COL: 28, ACCOUNT: 14, INCHARGE: 22, SALESPERSON: 24, CREDIT: 16, TERMS: 10}
    for name, index in column_of.items():
        ws.set_column(index, index, widths.get(name, 18))
    ws.set_row(0, 30)
    ws.freeze_panes(1, column_of[ACCOUNT] + 1)
    for index, name in enumerate(head):
        ws.write_string(0, index, name, fmts["head"])
    if not rows:
        return
    ws.autofilter(0, 0, len(rows), len(head) - 1)

    for number, row in enumerate(rows, start=1):
        account = row["account"]
        ws.write_string(number, column_of[NAME], row["name"] or DASH, fmts["text"])
        if GROUP_COL in column_of:
            ws.write_string(number, column_of[GROUP_COL], row["group"] or DASH, fmts["text"])
        if account.isdigit() and not account.startswith("0"):
            ws.write_number(number, column_of[ACCOUNT], int(account), fmts["whole"])
        else:
            ws.write_string(number, column_of[ACCOUNT], account, fmts["text"])
        if INCHARGE in column_of:
            ws.write_string(number, column_of[INCHARGE], row["incharge"] or DASH, fmts["text"])
        ws.write_string(number, column_of[SALESPERSON], row["salesperson"] or DASH, fmts["text"])
        if row["credit"] is None:
            ws.write_string(number, column_of[CREDIT], DASH, fmts["text"])
        else:
            ws.write_number(number, column_of[CREDIT], row["credit"], fmts["dec"])
        if row["terms"] is None:
            ws.write_string(number, column_of[TERMS], DASH, fmts["text"])
        else:
            ws.write_number(number, column_of[TERMS], row["terms"], fmts["whole"])

        values = _figures(row, buckets)
        key = xl_rowcol_to_cell(number, column_of[ACCOUNT], col_abs=True)
        for name in sums:
            at = column_of[name]
            if not formulas:
                ws.write_number(number, at, values[name], fmts["dec"])
                continue
            if name == NET:
                gross = xl_rowcol_to_cell(number, column_of[GROSS])
                unapplied = xl_rowcol_to_cell(number, column_of[UNAPPLIED])
                formula = f"=ROUND({gross}-{unapplied},2)"
            elif name == UNAPPLIED:
                formula = f'=ROUND(-SUMIFS({amount_range},{account_range},{key},{type_range},"{_RECEIPTS}"),2)'
            elif name == GROSS:
                formula = f'=ROUND(SUMIFS({amount_range},{account_range},{key},{type_range},"<>{_RECEIPTS}"),2)'
            else:
                formula = (f'=ROUND(SUMIFS({detail_range(name)},{account_range},{key},'
                           f'{type_range},"<>{_RECEIPTS}"),2)')
            ws.write_formula(number, at, formula, fmts["dec"], values[name])

    # a total under the list (a blank row between), live over what the filter leaves showing
    total_row = len(rows) + 2
    ws.write_string(total_row, 0, "Grand Total", fmts["bold_text"])
    for index in range(1, len(head)):
        name = head[index]
        if name not in sums:
            ws.write_blank(total_row, index, None, fmts["bold_text"])
            continue
        top = xl_rowcol_to_cell(1, index)
        bottom = xl_rowcol_to_cell(len(rows), index)
        total = round(sum(_figures(row, buckets)[name] for row in rows), 2)
        ws.write_formula(total_row, index, f"=SUBTOTAL(9,{top}:{bottom})", fmts["bold_dec"], total)


def _figures(row: dict, buckets: list[str]) -> dict[str, float]:
    return {NET: row["net"], UNAPPLIED: row["unapplied"], GROSS: row["gross"], **dict(zip(buckets, row["buckets"]))}
