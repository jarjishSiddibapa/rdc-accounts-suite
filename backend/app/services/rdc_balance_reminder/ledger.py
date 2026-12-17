"""The customer ledger sent with a balance reminder: every entry of the customer's account from the start of the
financial year to the as-on date, with the balance after each.

It is laid out like the customer ledger workbook kept for the finance team: a Summary sheet (one row per customer,
the code opens its sheet) and one sheet per customer code. The columns that only reconcile the ledger to the ERP
(open balance today, difference, notes) are left out: the workbook goes to the customer.

Entries are by GL date, in rupees, debit = what increases the customer's balance:
invoices / debit memos, credit memos / receipts (receivables payment schedules), adjustments, receipt reversals and
receipt write-off / refund activity. The opening balance is the net of everything dated before the period.

Real dates and numbers. Every balance, total, closing and Summary figure is an Excel formula that also carries the
figure the program worked out, so the file reads the same before Excel recalculates it.
"""

from __future__ import annotations

import datetime as _dt
import re
from pathlib import Path

import xlsxwriter

from app.services.rdc_balance_reminder.erp import _chunks, _query, _run_parallel
from app.services.xlsx_autofit import autofit_xlsx

ENTRIES = """SELECT x.CUSTOMER_ID, x.ENTRY_DATE, x.KIND, x.SUB_TYPE, x.DOC_NO, x.DOC_DATE, x.GST_NO, x.REFERENCE, x.REMARKS, x.AMT FROM (
SELECT ps.CUSTOMER_ID, ps.GL_DATE ENTRY_DATE, ps.CLASS KIND, NVL(MAX(tt.NAME), MAX(rm.NAME)) SUB_TYPE,
       NVL(MAX(cr.RECEIPT_NUMBER), MAX(ps.TRX_NUMBER)) DOC_NO, MAX(NVL(cr.RECEIPT_DATE, ps.TRX_DATE)) DOC_DATE,
       (SELECT MAX(j.TAX_INVOICE_NUM) FROM apps.JAI_TAX_DET_FACTORS j WHERE j.TRX_ID = ps.CUSTOMER_TRX_ID AND j.ENTITY_CODE = 'TRANSACTIONS') GST_NO,
       CASE WHEN MAX(t.INTERFACE_HEADER_ATTRIBUTE1) IS NULL AND MAX(t.CT_REFERENCE) IS NULL THEN NULL
            ELSE MAX(t.INTERFACE_HEADER_ATTRIBUTE1) || ' / ' || MAX(t.CT_REFERENCE) END REFERENCE,
       SUBSTR(NVL(MAX(t.COMMENTS), MAX(cr.COMMENTS)), 1, 1000) REMARKS, SUM(ps.AMOUNT_DUE_ORIGINAL) AMT
  FROM apps.AR_PAYMENT_SCHEDULES_ALL ps
  LEFT JOIN apps.RA_CUSTOMER_TRX_ALL t ON t.CUSTOMER_TRX_ID = ps.CUSTOMER_TRX_ID
  LEFT JOIN apps.RA_CUST_TRX_TYPES_ALL tt ON tt.CUST_TRX_TYPE_ID = ps.CUST_TRX_TYPE_ID AND tt.ORG_ID = ps.ORG_ID
  LEFT JOIN apps.AR_CASH_RECEIPTS_ALL cr ON cr.CASH_RECEIPT_ID = ps.CASH_RECEIPT_ID
  LEFT JOIN apps.AR_RECEIPT_METHODS rm ON rm.RECEIPT_METHOD_ID = cr.RECEIPT_METHOD_ID
 WHERE ps.CUSTOMER_ID IN ({ids})
 GROUP BY ps.CUSTOMER_ID, ps.GL_DATE, ps.CLASS, ps.CUSTOMER_TRX_ID, ps.CASH_RECEIPT_ID
UNION ALL
SELECT ps.CUSTOMER_ID, a.GL_DATE, 'ADJ', rt.NAME, TO_CHAR(a.ADJUSTMENT_NUMBER), a.APPLY_DATE, NULL, ps.TRX_NUMBER,
       SUBSTR(a.COMMENTS, 1, 1000), a.AMOUNT
  FROM apps.AR_ADJUSTMENTS_ALL a
  JOIN apps.AR_PAYMENT_SCHEDULES_ALL ps ON ps.PAYMENT_SCHEDULE_ID = a.PAYMENT_SCHEDULE_ID
  LEFT JOIN apps.AR_RECEIVABLES_TRX_ALL rt ON rt.RECEIVABLES_TRX_ID = a.RECEIVABLES_TRX_ID AND rt.ORG_ID = a.ORG_ID
 WHERE ps.CUSTOMER_ID IN ({ids}) AND a.STATUS = 'A'
UNION ALL
SELECT cr.PAY_FROM_CUSTOMER, h.GL_DATE, 'REV', cr.REVERSAL_CATEGORY, cr.RECEIPT_NUMBER, cr.RECEIPT_DATE, NULL,
       cr.REVERSAL_REASON_CODE, SUBSTR(cr.REVERSAL_COMMENTS, 1, 1000), h.AMOUNT
  FROM apps.AR_CASH_RECEIPT_HISTORY_ALL h
  JOIN apps.AR_CASH_RECEIPTS_ALL cr ON cr.CASH_RECEIPT_ID = h.CASH_RECEIPT_ID
 WHERE cr.PAY_FROM_CUSTOMER IN ({ids}) AND h.STATUS = 'REVERSED'
UNION ALL
SELECT cr.PAY_FROM_CUSTOMER, ra.GL_DATE, 'ACT', rt.NAME, cr.RECEIPT_NUMBER, ra.APPLY_DATE, NULL, NULL, NULL, ra.AMOUNT_APPLIED
  FROM apps.AR_RECEIVABLE_APPLICATIONS_ALL ra
  JOIN apps.AR_CASH_RECEIPTS_ALL cr ON cr.CASH_RECEIPT_ID = ra.CASH_RECEIPT_ID
  LEFT JOIN apps.AR_RECEIVABLES_TRX_ALL rt ON rt.RECEIVABLES_TRX_ID = ra.RECEIVABLES_TRX_ID AND rt.ORG_ID = ra.ORG_ID
 WHERE cr.PAY_FROM_CUSTOMER IN ({ids}) AND ra.STATUS = 'ACTIVITY'
UNION ALL
SELECT t.BILL_TO_CUSTOMER_ID, MAX(g.GL_DATE), tt.TYPE, tt.NAME, t.TRX_NUMBER, t.TRX_DATE,
       (SELECT MAX(j.TAX_INVOICE_NUM) FROM apps.JAI_TAX_DET_FACTORS j WHERE j.TRX_ID = t.CUSTOMER_TRX_ID AND j.ENTITY_CODE = 'TRANSACTIONS'),
       CASE WHEN t.INTERFACE_HEADER_ATTRIBUTE1 IS NULL AND t.CT_REFERENCE IS NULL THEN NULL
            ELSE t.INTERFACE_HEADER_ATTRIBUTE1 || ' / ' || t.CT_REFERENCE END,
       SUBSTR(t.COMMENTS, 1, 1000), SUM(g.AMOUNT)
  FROM apps.RA_CUSTOMER_TRX_ALL t
  JOIN apps.RA_CUST_TRX_TYPES_ALL tt ON tt.CUST_TRX_TYPE_ID = t.CUST_TRX_TYPE_ID AND tt.ORG_ID = t.ORG_ID
  JOIN apps.RA_CUST_TRX_LINE_GL_DIST_ALL g ON g.CUSTOMER_TRX_ID = t.CUSTOMER_TRX_ID AND g.ACCOUNT_CLASS = 'REC' AND g.LATEST_REC_FLAG = 'Y'
 WHERE t.BILL_TO_CUSTOMER_ID IN ({ids}) AND t.COMPLETE_FLAG = 'Y'
   AND NOT EXISTS (SELECT 1 FROM apps.AR_PAYMENT_SCHEDULES_ALL p WHERE p.CUSTOMER_TRX_ID = t.CUSTOMER_TRX_ID)
 GROUP BY t.BILL_TO_CUSTOMER_ID, tt.TYPE, tt.NAME, t.TRX_NUMBER, t.TRX_DATE, t.CUSTOMER_TRX_ID, t.INTERFACE_HEADER_ATTRIBUTE1, t.CT_REFERENCE, t.COMMENTS
) x"""

PERIOD_SQL = ENTRIES + " WHERE x.ENTRY_DATE >= :p_start AND x.ENTRY_DATE < :p_end + 1"
OPENING_SQL = ("SELECT y.CUSTOMER_ID, SUM(y.AMT) FROM (" + ENTRIES +
               " WHERE x.ENTRY_DATE < :p_start) y GROUP BY y.CUSTOMER_ID")
ACCOUNT_SQL = ("SELECT a.CUST_ACCOUNT_ID, a.STATUS, p.PARTY_NAME FROM apps.HZ_CUST_ACCOUNTS a "
               "JOIN apps.HZ_PARTIES p ON p.PARTY_ID = a.PARTY_ID WHERE a.CUST_ACCOUNT_ID IN ({ids})")
ORG_SQL = ("SELECT DISTINCT ps.CUSTOMER_ID, ou.NAME FROM apps.AR_PAYMENT_SCHEDULES_ALL ps "
           "JOIN apps.HR_OPERATING_UNITS ou ON ou.ORGANIZATION_ID = ps.ORG_ID WHERE ps.CUSTOMER_ID IN ({ids})")

ENTRY_COLUMNS = ["account_id", "gl_date", "kind", "sub_type", "doc_no", "doc_date", "gst_no", "reference", "remarks", "amount"]
# what the entries of one day are listed in: sales first, then the money going the other way
_ORDER = {"INV": 0, "DM": 1, "REV": 2, "ACT": 3, "CM": 4, "PMT": 5, "ADJ": 6}
KIND_NAME = {"INV": "Invoice", "DM": "Debit Memo", "CM": "Credit Memo", "PMT": "Receipt", "ADJ": "Adjustment",
             "REV": "Receipt Reversal", "ACT": "Receipt Activity"}


def period_for(as_on: _dt.date) -> tuple[_dt.date, _dt.date]:
    """The ledger's period: from 1 April of the financial year the as-on date is in, to the as-on date."""
    year = as_on.year if as_on.month >= 4 else as_on.year - 1
    return _dt.date(year, 4, 1), as_on


def _day(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, _dt.datetime):
        return value.date().isoformat()
    if isinstance(value, _dt.date):
        return value.isoformat()
    return str(value)[:10]


def _money(value) -> float:
    return round(float(value or 0), 2)


def _text(value) -> str:
    return " ".join(str(value).split()) if value not in (None, "") else ""


def fetch(account_ids: list[int], start: _dt.date, end: _dt.date, cancel_event=None, progress_cb=None) -> dict[int, dict]:
    """The ledger of each account from the ERP (read only): account_id -> {name, status, org, opening, entries}.
    ``entries`` are lists in ENTRY_COLUMNS order (without the account) with ISO dates, within the period."""
    account_ids = sorted({int(a) for a in account_ids})
    if not account_ids:
        return {}
    first, last = _dt.datetime.combine(start, _dt.time()), _dt.datetime.combine(end, _dt.time())
    chunks = _chunks(account_ids)
    # the ERP refuses a bind variable the query does not use, so each query gets only its own dates
    tasks = ([_query(ACCOUNT_SQL, c) for c in chunks] + [_query(ORG_SQL, c) for c in chunks]
             + [_query(OPENING_SQL, c, {"p_start": first}) for c in chunks]
             + [_query(PERIOD_SQL, c, {"p_start": first, "p_end": last}) for c in chunks])

    def report(done: int, total: int) -> None:
        if progress_cb:
            progress_cb(done, total)

    results = _run_parallel(tasks, cancel_event, report)
    n = len(chunks)
    accounts, orgs, openings, entries = (
        [row for part in results[i * n:(i + 1) * n] for row in part] for i in range(4))

    out = {a: {"name": "", "status": "", "org": "", "opening": 0.0, "entries": []} for a in account_ids}
    for account, status, name in accounts:
        if int(account) in out:
            out[int(account)].update(name=_text(name), status="Active" if status == "A" else "Inactive")
    for account, name in orgs:
        if int(account) in out and not out[int(account)]["org"]:
            out[int(account)]["org"] = _text(name)
    for account, amount in openings:
        if int(account) in out:
            out[int(account)]["opening"] = _money(amount)
    for row in entries:
        account = int(row[0])
        if account in out:
            out[account]["entries"].append([
                _day(row[1]), row[2], _text(row[3]), _text(row[4]), _day(row[5]), _text(row[6]), _text(row[7]),
                _text(row[8]), _money(row[9])])
    for item in out.values():
        item["entries"].sort(key=lambda e: (e[0] or "", _ORDER.get(e[1], 9), e[3]))
    return out


# ── the workbook ─────────────────────────────────────────────────────────────────────────────────────────────────

# the logo's green and black; links in a darker green so they stay readable on white
_GREEN, _BLACK, _LINK = "#00B51A", "#1A1A1A", "#00700F"
_NUM = "#,##0.00;[Red]-#,##0.00"
_DATE = "dd-mmm-yyyy"
_OPEN_ROW, _FIRST_ENTRY_ROW = 6, 7          # Excel rows of a customer sheet


def _fmt(day: _dt.date) -> str:
    return day.strftime("%d-%b-%Y")


def sheet_name(code: str, used: set[str]) -> str:
    name = re.sub(r"[\[\]:*?/\\]", " ", str(code)).strip()[:31] or "Customer"
    base, number = name, 1
    while name.casefold() in used:
        number += 1
        name = f"{base[:28]}_{number}"
    used.add(name.casefold())
    return name


def write(path: Path, customers: list[dict], start: _dt.date, end: _dt.date) -> None:
    """The ledger workbook of ``customers`` (each {code, name, status, org, opening, entries})."""
    book = xlsxwriter.Workbook(str(path))

    def fmt(**kw):
        return book.add_format({"font_name": "Calibri", "font_size": 10, **kw})

    title, label, bold, text = fmt(bold=True, font_size=13, font_color=_BLACK), fmt(bold=True, font_color="#555555"), fmt(bold=True), fmt()
    head = fmt(bold=True, font_color=_BLACK, bg_color=_GREEN, border=1, align="center", valign="vcenter", text_wrap=True)
    link = fmt(underline=1, font_color=_LINK)
    note = fmt(italic=True, font_color="#555555")
    money, date = fmt(num_format=_NUM), fmt(num_format=_DATE, align="left")
    bands = {kind: (fmt(bold=True, bg_color=fill, border=1), fmt(bold=True, bg_color=fill, border=1, num_format=_NUM))
             for kind, fill in (("open", "#E3F7E6"), ("total", "#E8E8E8"), ("close", "#B8EAC0"))}
    period = f"{_fmt(start)} to {_fmt(end)}"

    summary = book.add_worksheet("Summary")
    used = {"summary"}
    names = [sheet_name(c["code"], used) for c in customers]
    summary.write("A1", f"CUSTOMER LEDGER SUMMARY  -  {len(customers)} customer{'s' if len(customers) != 1 else ''}  |  GL Date {period}", title)
    summary.write("A2", "Entries: invoices, debit/credit memos, receipts, receipt reversals, adjustments, receipt write-off/refund "
                        "activity. Amounts in INR. Click a customer code to open its sheet.", note)
    for i, h in enumerate(["S.No", "Customer Code", "Customer Name", "Status", "Opening Balance (Rs)", "Debit (Rs)",
                           "Credit (Rs)", "Closing Balance (Rs)", "Dr/Cr", "Entries in Period"]):
        summary.write(3, i, h, head)
    summary.set_row(3, 32)
    for i, w in enumerate([6.7, 12.7, 55.7, 9.7, 17.7, 17.7, 17.7, 18.7, 6.7, 10.7]):
        summary.set_column(i, i, w)
    summary.freeze_panes(4, 3)

    totals = {"open": 0.0, "dr": 0.0, "cr": 0.0, "close": 0.0, "n": 0}
    for number, (customer, name) in enumerate(zip(customers, names), 1):
        sheet = book.add_worksheet(name)
        ref = f"'{name}'"
        sheet.write("A1", f"CUSTOMER LEDGER  -  {customer['name']}", title)
        for row, (a, b, c, d) in enumerate([("Customer Code", customer["code"], "Status", customer["status"]),
                                            ("Period (GL Date)", period, "Operating Unit", customer["org"])], 2):
            sheet.write(row - 1, 0, a, label)
            sheet.write_string(row - 1, 3, b, bold)
            sheet.write(row - 1, 5, c, label)
            sheet.write(row - 1, 6, d, bold)
        sheet.write_url("K3", "internal:'Summary'!A1", link, "<< Summary")
        for i, h in enumerate(["S.No", "GL Date", "Document Date", "Entry Type", "Sub Type / Transaction Type", "Document No",
                               "GST Invoice No", "Reference", "Remarks", "Debit (Rs)", "Credit (Rs)", "Balance (Rs)", "Dr/Cr"]):
            sheet.write(4, i, h, head)
        sheet.set_row(4, 30)
        for i, w in enumerate([6.7, 12.7, 12.7, 16.7, 26.7, 14.7, 18.7, 18.7, 50.7, 15.7, 15.7, 16.7, 6.7]):
            sheet.set_column(i, i, w)
        sheet.freeze_panes(5, 0)

        def band(row: int, kind: str, words: str, values: dict):
            """A boxed, filled row (Excel row ``row``); ``values`` = {column letter: number | (formula, number) | text}."""
            plain, number_fmt = bands[kind]
            for col in range(13):
                sheet.write_blank(row - 1, col, None, plain)
            sheet.write_string(row - 1, 3, words, plain)
            for col, value in values.items():
                cell = f"{col}{row}"
                if isinstance(value, tuple):
                    sheet.write_formula(cell, value[0], number_fmt, value[1])
                elif isinstance(value, str):
                    sheet.write_string(cell, value, plain)
                else:
                    sheet.write_number(cell, value, number_fmt)

        opening = _money(customer["opening"])
        dr_cr = lambda v: "Dr" if v >= 0 else "Cr"      # noqa: E731
        band(_OPEN_ROW, "open", f"Opening Balance as on {_fmt(start)}",
             {"J": max(opening, 0.0), "K": max(-opening, 0.0), "L": opening, "M": dr_cr(opening)})
        balance, dr, cr = opening, 0.0, 0.0
        row = _FIRST_ENTRY_ROW
        for index, e in enumerate(customer["entries"], 1):
            gl, kind, sub, doc, doc_date, gst, reference, remarks, amount = e
            debit, credit = (amount, None) if amount >= 0 else (None, -amount)
            dr += debit or 0.0
            cr += credit or 0.0
            balance = round(balance + amount, 2)
            sheet.write_number(row - 1, 0, index, text)
            for col, day in ((1, gl), (2, doc_date)):
                if day:
                    sheet.write_datetime(row - 1, col, _dt.datetime.fromisoformat(day), date)
            for col, value in ((3, KIND_NAME.get(kind, kind)), (4, sub), (5, doc), (6, gst), (7, reference), (8, remarks)):
                if value:
                    sheet.write_string(row - 1, col, value, text)
            if debit is not None:
                sheet.write_number(row - 1, 9, debit, money)
            if credit is not None:
                sheet.write_number(row - 1, 10, credit, money)
            sheet.write_formula(row - 1, 11, f"=ROUND(L{row - 1}+J{row}-K{row},2)", money, balance)
            sheet.write_formula(row - 1, 12, f'=IF(L{row}>=0,"Dr","Cr")', text, dr_cr(balance))
            row += 1
        count = len(customer["entries"])
        last = row - 1
        close = round(balance, 2)
        total_row, close_row = row, row + 1
        band(total_row, "total", f"Total for the period ({count} entries)",
             {"J": (f"=ROUND(SUM(J{_FIRST_ENTRY_ROW}:J{last}),2)" if count else "=0", round(dr, 2)),
              "K": (f"=ROUND(SUM(K{_FIRST_ENTRY_ROW}:K{last}),2)" if count else "=0", round(cr, 2))})
        band(close_row, "close", f"Closing Balance as on {_fmt(end)}",
             {"J": (f"=MAX(L{close_row},0)", max(close, 0.0)), "K": (f"=MAX(-L{close_row},0)", max(-close, 0.0)),
              "L": (f"=ROUND(L{_OPEN_ROW}+J{total_row}-K{total_row},2)", close)})
        sheet.write_formula(close_row - 1, 12, f'=IF(L{close_row}>=0,"Dr","Cr")', bands["close"][0], dr_cr(close))
        if count:
            sheet.autofilter(4, 0, last - 1, 12)

        r = number + 4                                   # the Summary row (Excel numbering) of this customer
        summary.write_number(r - 1, 0, number, text)
        summary.write_url(r - 1, 1, f"internal:{ref}!A1", link, customer["code"])
        summary.write_string(r - 1, 2, customer["name"], text)
        summary.write_string(r - 1, 3, customer["status"], text)
        summary.write_formula(r - 1, 4, f"={ref}!L{_OPEN_ROW}", money, opening)
        summary.write_formula(r - 1, 5, f"={ref}!J{total_row}", money, round(dr, 2))
        summary.write_formula(r - 1, 6, f"={ref}!K{total_row}", money, round(cr, 2))
        summary.write_formula(r - 1, 7, f"={ref}!L{close_row}", money, close)
        summary.write_formula(r - 1, 8, f'=IF(H{r}>=0,"Dr","Cr")', text, dr_cr(close))
        summary.write_formula(r - 1, 9, f"=COUNT({ref}!A{_FIRST_ENTRY_ROW}:A{max(last, _FIRST_ENTRY_ROW)})", text, count)
        totals["open"] += opening
        totals["dr"] += dr
        totals["cr"] += cr
        totals["close"] += close
        totals["n"] += count

    if customers:
        first, last_row, total = 5, len(customers) + 4, len(customers) + 5
        plain, number_fmt = bands["total"]
        for col in range(10):
            summary.write_blank(total - 1, col, None, plain)
        summary.write_string(total - 1, 2, "TOTAL", plain)
        for col, key in (("E", "open"), ("F", "dr"), ("G", "cr"), ("H", "close")):
            summary.write_formula(f"{col}{total}", f"=ROUND(SUM({col}{first}:{col}{last_row}),2)", number_fmt, round(totals[key], 2))
        summary.write_formula(f"J{total}", f"=SUM(J{first}:J{last_row})", plain, totals["n"])
        summary.autofilter(3, 0, last_row - 1, 9)
    book.close()
    autofit_xlsx(path)
