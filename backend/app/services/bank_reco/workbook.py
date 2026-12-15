"""The reconciliation workbook (same sheets and columns as manish-sir-reco's reco.py), written with xlsxwriter.

Sheets: Negotiable · Received, not credited by bank · Journal entries · Bank Transfer ·
(Lines marked as errors, only when there are any) · Reconciled payments · Cleared receipts.
No summary sheet and no SQL queries sheet (neither wanted); the page shows what the rules removed.
Dates are real Excel dates; amounts are numbers; every total is a live Excel SUM of the lines above it.
"""

from __future__ import annotations

import datetime as dt

import xlsxwriter
import xlsxwriter.utility
from xlsxwriter.worksheet import Worksheet

from app.services.bank_reco.rules import num
from app.services.xlsx_autofit import autofit_xlsx

S_NEG = "Negotiable"
S_REC = "Received, not credited by bank"  # Excel allows 31 characters for a sheet name
S_JE = "Journal entries"
S_BT = "Bank Transfer"
S_ERR = "Lines marked as errors"
S_RECON_P = "Reconciled payments"
S_CLEARED_R = "Cleared receipts"

NEG_TEXT = "Cheque issued by us, but not clear in bank"
REC_TEXT = "Payment received, but not credited by bank"

NUM = "#,##0.00;[Red]-#,##0.00"
DATE = "dd-mmm-yyyy"


class _Styles:
    def __init__(self, wb):
        self.title = wb.add_format({"bold": True, "font_size": 13})
        self.bold = wb.add_format({"bold": True})
        self.head = wb.add_format({"bold": True, "font_color": "#FFFFFF", "bg_color": "#1F4E78",
                                   "text_wrap": True, "valign": "vcenter"})
        self.num = wb.add_format({"num_format": NUM})
        self.date = wb.add_format({"num_format": DATE})
        self.total = wb.add_format({"bg_color": "#DDEBF7"})
        self.total_label = wb.add_format({"bg_color": "#DDEBF7", "bold": True})
        self.total_num = wb.add_format({"bg_color": "#DDEBF7", "bold": True, "num_format": NUM})


def _put(ws, row, col, value, fmt=None):
    """One cell: text as text (never a formula or a link), numbers as numbers, dates as real dates."""
    if value is None or value == "":
        if fmt is not None:
            ws.write_blank(row, col, None, fmt)
    elif isinstance(value, bool):
        ws.write_boolean(row, col, value, fmt)
    elif isinstance(value, (int, float)):
        ws.write_number(row, col, value, fmt)
    elif isinstance(value, (dt.datetime, dt.date)):
        ws.write_datetime(row, col, value, fmt)
    else:
        ws.write_string(row, col, str(value), fmt)


def _sheet_top(ws, st, title, head):
    ws.write_string(0, 0, title, st.title)
    ws.write_string(1, 0, f"Bank account: {head['num']} - {head['name']} ({head['bank']}, {head['branch']})   "
                          f"GL cash account: {head['account']}")
    # a from date narrows the listing: say so on every sheet (without one the line is the script's, word for word)
    from_text = f"   From date: {head['from_date']:%d-%b-%Y}" if head.get("from_date") else ""
    ws.write_string(2, 0, f"Period: {head['period']} ({head['start']:%d-%b-%Y} to {head['period_end']:%d-%b-%Y})   "
                          f"Cut-off date: {head['as_of']:%d-%b-%Y}{from_text}", st.bold)


class _ExactNumbers(Worksheet):
    """Numbers written as openpyxl (and so the script) writes them, '%.16g' (54194325, not 54194325.0; 1e-05, not
    1E-05), so every number cell holds the very text of the script's cell."""

    def _xml_number_element(self, number, attributes=[]) -> None:  # noqa: B006 (xlsxwriter's signature)
        attr = "".join(f' {key}="{self._escape_attributes(value)}"' for key, value in attributes)
        self.fh.write(f"<c{attr}><v>{number:.16g}</v></c>")


def _table(ws, st, cols, rows, total_label="Total"):
    """cols = [(heading, key or function, width, kind)], kind: text / date / num. Headings on row 5."""
    row = 4
    for c, (h, _k, w, _t) in enumerate(cols):
        ws.write_string(row, c, h, st.head)
        ws.set_column_pixels(c, c, round(w * 7))  # stored as width w exactly, as openpyxl (the script) stores it
    ws.freeze_panes(row + 1, 0)
    first = row
    sums = [[] for _ in cols]
    for r in rows:
        row += 1
        for c, (_h, k, _w, t) in enumerate(cols):
            v = k(r) if callable(k) else r.get(k)
            if t == "num":
                _put(ws, row, c, v, st.num)
                sums[c].append(num(v))
            elif t == "date":
                _put(ws, row, c, v, st.date)
            else:
                _put(ws, row, c, v)
    if rows:
        ws.autofilter(first, 0, row, len(cols) - 1)
    row += 1
    for c, (_h, _k, _w, t) in enumerate(cols):
        if c == 0:
            ws.write_string(row, 0, f"{total_label} ({len(rows)} lines)", st.total_label)
        elif t == "num" and not rows:
            ws.write_number(row, c, 0, st.total_num)
        elif t == "num":  # a live SUM of the column; its saved value is the script's (compensated) sum()
            letter = xlsxwriter.utility.xl_col_to_name(c)
            ws.write_formula(row, c, f"=SUM({letter}{first + 2}:{letter}{row})", st.total_num, float("%.16g" % sum(sums[c])))
        else:
            ws.write_blank(row, c, None, st.total)


def _bt_how(x) -> str:
    """How a journal line was recognised as a bank account transfer."""
    how = x.get("TRANSFER_MATCH")
    if how == "ERP transfer number":
        return "Transfer number (ERP register)"
    if how == "Amount + date":
        return "Amount + date (ERP register)"
    if how == "Cash Management":
        return "Cash Management journal"
    return "Journal category Bank Transfers"


def totals(head, kept, closing):
    neg_t = sum(num(r["C_AP_AMOUNT"]) for r in kept["negotiable"])
    rec_t = sum(num(r["C_AR_AMOUNT"]) for r in kept["remitted"])
    je_t = sum(num(r["C_JE_AMOUNT"]) for r in kept["journals"] + kept["transfers"])
    err_t = sum(num(r["C_ERROR_AMOUNT"]) for r in kept["errors"])
    adjusted = closing + rec_t - neg_t + je_t + err_t
    return dict(gl=head["gl"], closing=closing, received=rec_t, negotiable=neg_t, journals=je_t, errors=err_t,
                adjusted=adjusted, difference=head["gl"] - adjusted)


def write(path, head, kept, data, closing, front=None, back=None):
    """Saves the workbook. -> the totals. ``front(wb)`` adds sheets before the ERP sheets (the Dashboard and the bank
    summary), ``back(wb)`` after them (the statement sheets)."""
    wb = xlsxwriter.Workbook(str(path), {"strings_to_numbers": False, "strings_to_formulas": False,
                                         "strings_to_urls": False})
    if front is not None:
        front(wb)
    st = _Styles(wb)
    status_on = (f"Status on {head['as_of']:%d-%b-%Y}", "ERP_STATUS", 16, "text")
    now = ("Status in ERP today", "NOW_STATUS", 16, "text")
    note = ("Note", lambda x: "Not in the ERP report: reconciled or voided after the cut-off date"
            if x.get("ADDED") else None, 40, "text")

    ws = wb.add_worksheet(S_NEG, _ExactNumbers)
    _sheet_top(ws, st, f"Negotiable - {NEG_TEXT}", head)
    _table(ws, st, [("Payment Number", "C_AP_PAYMENT_NUMBER", 16, "text"), ("GL Date", "C_AP_GL_DATE", 13, "date"),
                    ("Payment Date", "C_AP_PAYMENT_DATE", 13, "date"), ("Supplier Name", "C_AP_SUPPLIER_NAME", 40, "text"),
                    ("Payment Method", "C_AP_PAYMENT_METHOD", 16, "text"), status_on,
                    ("Currency", "C_AP_CURRENCY", 9, "text"),
                    ("Transaction Amount", "C_AP_TRANS_AMOUNT", 18, "num"), ("Accounted Amount", "C_AP_AMOUNT", 18, "num"),
                    ("Status", lambda _r: NEG_TEXT, 42, "text"), now, note], kept["negotiable"])

    ws = wb.add_worksheet(S_REC, _ExactNumbers)
    _sheet_top(ws, st, REC_TEXT, head)
    _table(ws, st, [("Receipt Number", "C_AR_RECEIPT_NUMBER", 22, "text"), ("GL Date", "C_AR_GL_DATE", 13, "date"),
                    ("Remit Date", "C_AR_REMIT_DATE", 13, "date"), ("Customer Name", "C_AR_CUSTOMER_NAME", 40, "text"),
                    ("Payment Method", "C_AR_PAYMENT_METHOD", 30, "text"), status_on,
                    ("Currency", "C_AR_CURRENCY", 9, "text"),
                    ("Transaction Amount", "C_AR_TRANS_AMOUNT", 18, "num"), ("Accounted Amount", "C_AR_AMOUNT", 18, "num"),
                    now], kept["remitted"])

    je_cols = [("Line Number", "C_JE_LINE_NUMBER", 8, "text"), ("Effective Date", "C_JE_EFFECTIVE_DATE", 13, "date"),
               ("Posted Date", "C_JE_POSTED_DATE", 13, "date"),
               ("Journal Entry Name", "C_JE_JOURNAL_ENTRY_NAME", 60, "text"),
               ("Line Type", "C_JE_LINE_TYPE", 9, "text"), status_on, ("Currency", "C_JE_CURRENCY", 9, "text"),
               ("Transaction Amount", "C_JE_TRANS_AMOUNT", 18, "num"), ("Accounted Amount", "C_JE_AMOUNT", 18, "num")]
    ws = wb.add_worksheet(S_JE, _ExactNumbers)
    _sheet_top(ws, st, f"Unreconciled journal entries (Settled fund transfers and reversal pairs removed; bank "
                       f"transfers on '{S_BT}')", head)
    _table(ws, st, je_cols + [("Note", "NOTE", 70, "text")], kept["journals"])

    ws = wb.add_worksheet(S_BT, _ExactNumbers)
    _sheet_top(ws, st, "Unreconciled bank transfer journals (Cash Management bank account transfers; Settled ones "
                       "removed)", head)
    _table(ws, st, je_cols + [("Transfer Number", "TRANSFER_NO", 16, "text"),
                              ("Transfer Date", "TRANSFER_DATE", 13, "date"),
                              ("Direction", "TRANSFER_DIRECTION", 10, "text"),
                              ("From bank account", "TRANSFER_FROM", 44, "text"),
                              ("To bank account", "TRANSFER_TO", 44, "text"),
                              ("Transfer narration", "TRANSFER_NARRATION", 34, "text"),
                              ("Transfer status in ERP", "TRANSFER_STATUS", 16, "text"),
                              ("Identified by", lambda x: _bt_how(x), 30, "text")], kept["transfers"])

    if kept["errors"]:
        ws = wb.add_worksheet(S_ERR, _ExactNumbers)
        _sheet_top(ws, st, "Bank statement lines marked as errors", head)
        _table(ws, st, [("Line Number", "C_ERR_LINE_NUMBER", 8, "text"),
                        ("Statement Date", "C_ERR_STATEMENT_DATE", 13, "date"),
                        ("Transaction Date", "C_ERR_TRANSACTION_DATE", 13, "date"),
                        ("Statement Number", "C_ERR_STMT_NUMBER", 22, "text"),
                        ("Transaction Type", "C_ERR_TRX_TYPE", 14, "text"), status_on,
                        ("Currency", "C_ERR_CURRENCY", 9, "text"),
                        ("Transaction Amount", "C_ERR_TRANS_AMOUNT", 18, "num"),
                        ("Accounted Amount", "C_ERROR_AMOUNT", 18, "num")], kept["errors"])

    period = ("Period", lambda _r: head["period"], 9, "text")
    frm = f"{head['from_date']:%d-%b-%Y}" if head.get("from_date") else "the period start"
    stmt = [("Status in ERP today", "STATUS", 14, "text"), ("Cleared Date", "CLEARED_DATE", 13, "date"),
            ("Statement Number", "STATEMENT_NUMBER", 24, "text"), ("Statement Date", "STATEMENT_DATE", 13, "date"),
            ("Statement Line", "STATEMENT_LINE", 9, "text")]
    ws = wb.add_worksheet(S_RECON_P, _ExactNumbers)
    _sheet_top(ws, st, f"Payments reconciled to bank statements dated from {frm} to the cut-off date", head)
    _table(ws, st, [period, ("Payment Number", "CHECK_NUMBER", 16, "text"), ("Payment Date", "CHECK_DATE", 13, "date"),
                    ("Supplier Name", "VENDOR_NAME", 40, "text"), ("Payment Method", "PAYMENT_METHOD", 16, "text"),
                    ("Currency", "CURRENCY_CODE", 9, "text"), ("Amount", "AMOUNT", 18, "num"),
                    ("Accounted Amount", "ACCOUNTED_AMOUNT", 18, "num")] + stmt, data["recon_pay"])
    ws = wb.add_worksheet(S_CLEARED_R, _ExactNumbers)
    _sheet_top(ws, st, f"Receipts cleared against bank statements dated from {frm} to the cut-off date", head)
    _table(ws, st, [period, ("Receipt Number", "RECEIPT_NUMBER", 22, "text"), ("Receipt Date", "RECEIPT_DATE", 13, "date"),
                    ("Customer Name", "CUSTOMER_NAME", 40, "text"), ("Payment Method", "PAYMENT_METHOD", 30, "text"),
                    ("Currency", "CURRENCY_CODE", 9, "text"), ("Amount", "AMOUNT", 18, "num"),
                    ("Accounted Amount", "ACCOUNTED_AMOUNT", 18, "num")] + stmt, data["cleared_rec"])

    if back is not None:
        back(wb)
    wb.close()
    autofit_xlsx(path, skip=("Dashboard",))
    return totals(head, kept, closing)
