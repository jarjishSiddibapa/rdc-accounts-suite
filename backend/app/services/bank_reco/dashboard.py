"""The Dashboard and the bank-specific sheets of the RDC Bank Reco Application workbooks (xlsxwriter).

The Dashboard has the layout of the accountant's Dashboard.xlsx (Bank Name, ERP GL code, As of Date, Balance as per ERP,
Chq Issued but not clear / Negotiable, Receipts Remitted, Receipts In Bank not in ERP, Payments in Bank not in ERP,
Closing Balance, Balance as per Bank Statement, Control total) with its two formulas as real Excel formulas:

    Closing Balance = E + F + H - G - I        Control total = K - J

It is the first sheet of every workbook the run writes (every bank's own workbook and the stand-alone dashboard file),
so each file carries the whole picture; the bank's own row is highlighted in its workbook.
"""

from __future__ import annotations

import datetime as dt

import xlsxwriter

from app.services.bank_reco import matcher as m
from app.services.bank_reco import workbook
from app.services.xlsx_autofit import autofit_xlsx

ACC = '_ * #,##0.00_ ;[Red]_ * \\-#,##0.00_ ;_ * "-"??_ ;_ @_ '
DATE = "dd-mmm-yyyy"

HEADERS = ["Bank Name", "ERP GL code", "As of Date", "Balance as per ERP", "Chq Issued but not clear/Negotiable",
           "Receipts Remitted", "Receipts In Bank not in ERP", "Payments in Bank not in ERP", "Closing Balance",
           "Balance as per Bank Statement", "Control total", "Note"]
WIDTHS = [18, 12, 13, 18, 34, 18, 26, 27, 18, 29, 15, 60]
# what the headings mean, for the note under the table
LEGEND = [
    "Balance as per ERP: the GL balance of the bank's cash account on the as-of date.",
    "Chq Issued but not clear / Negotiable: from the ERP - payments (and outgoing transfers) still open (not reconciled) "
    "in the ERP on the as-of date.",
    "Receipts Remitted: from the ERP - receipts (and incoming transfers) still open (Remitted, not reconciled) in the ERP "
    "on the as-of date. An open item the bank has already cleared is part of the Control total until it is reconciled "
    "in the ERP.",
    "Receipts In Bank not in ERP / Payments in Bank not in ERP: statement lines no ERP entry could be matched to. Lines of "
    "20 lakh or more dated in the first days of the month are the previous month's and are not counted as differences "
    "(see the Bank summary).",
    "Closing Balance = Balance as per ERP + Chq Issued + Receipts In Bank - Receipts Remitted - Payments in Bank. "
    "Control total = Balance as per Bank Statement - Closing Balance; 0.00 means everything is explained.",
]


class Styles:
    def __init__(self, wb):
        self.title = wb.add_format({"bold": True, "font_size": 13})
        self.bold = wb.add_format({"bold": True})
        self.head = wb.add_format({"bold": True, "font_color": "#FFFFFF", "bg_color": "#1F4E78", "text_wrap": True,
                                   "valign": "vcenter", "align": "center", "border": 1})
        self.text = wb.add_format({"border": 1})
        self.text_hi = wb.add_format({"border": 1, "bg_color": "#FFF2CC", "bold": True})
        self.wrap = wb.add_format({"border": 1, "text_wrap": True, "valign": "top"})
        self.date = wb.add_format({"num_format": DATE, "border": 1, "align": "center"})
        self.num = wb.add_format({"num_format": ACC, "border": 1})
        self.num_hi = wb.add_format({"num_format": ACC, "border": 1, "bg_color": "#FFF2CC"})
        self.ctl = wb.add_format({"num_format": "#,##0.00;[Red]-#,##0.00;0.00", "border": 1, "bold": True})
        self.ctl_ok = wb.add_format({"num_format": "#,##0.00;[Red]-#,##0.00;0.00", "border": 1, "bold": True,
                                     "bg_color": "#C6EFCE"})
        self.ctl_bad = wb.add_format({"num_format": "#,##0.00;[Red]-#,##0.00;0.00", "border": 1, "bold": True,
                                      "bg_color": "#FFC7CE"})
        self.total_t = wb.add_format({"bold": True, "bg_color": "#DDEBF7", "border": 1})
        self.total_n = wb.add_format({"bold": True, "bg_color": "#DDEBF7", "border": 1, "num_format": ACC})
        self.small = wb.add_format({"italic": True, "font_color": "#595959"})
        self.warn = wb.add_format({"font_color": "#9C0006"})
        self.good = wb.add_format({"font_color": "#006100", "bold": True})
        self.bad = wb.add_format({"font_color": "#9C0006", "bold": True})
        self.section = wb.add_format({"bold": True, "bg_color": "#DDEBF7", "border": 1})
        self.label = wb.add_format({"border": 1})
        self.int = wb.add_format({"num_format": "#,##0", "border": 1})


def _col(i: int) -> str:
    return xlsxwriter.utility.xl_col_to_name(i)


def write_dashboard(wb, st: Styles, rows: list[dict], cutoff: dt.date, *, highlight: str | None = None,
                    sheet_name: str = "Dashboard", links: dict | None = None) -> None:
    """rows: [{name, gl_code, as_of, figures: dict | None, note}]. links: (bank id, figure key) -> the cell that
    adds up the items behind that figure (in the company-wide workbook), written as a formula pointing at it."""
    links = links or {}
    ws = wb.add_worksheet(sheet_name)
    ws.write_string(0, 1, f"RDC Bank Reconciliation Dashboard - as of {cutoff:%d-%b-%Y}", st.title)
    for c, (h, w) in enumerate(zip(HEADERS, WIDTHS), start=1):
        ws.write_string(1, c, h, st.head)
        ws.set_column(c, c, w)
    ws.set_column(0, 0, 2)
    ws.set_row(1, 32)
    ws.freeze_panes(2, 2)
    first = 2
    for n, r in enumerate(rows):
        row = first + n
        hi = highlight is not None and r["name"] == highlight
        tx, nm = (st.text_hi if hi else st.text), (st.num_hi if hi else st.num)
        f = r.get("figures")
        ws.write_string(row, 1, r["name"], tx)
        ws.write_string(row, 2, str(r.get("gl_code") or ""), tx)
        if r.get("as_of"):
            ws.write_datetime(row, 3, dt.datetime.combine(r["as_of"], dt.time()), st.date)
        else:
            ws.write_blank(row, 3, None, st.date)
        x = row + 1  # the Excel row number
        if f is None:  # not linked to the ERP (or its ERP side failed): only the statement's closing, if there is one
            for c in range(4, 10):
                ws.write_blank(row, c, None, nm)
            if r.get("statement_closing") is None:
                ws.write_blank(row, 10, None, nm)
            else:
                ws.write_number(row, 10, r["statement_closing"], nm)
            ws.write_blank(row, 11, None, nm)
        else:
            ws.write_number(row, 4, f["erp"], nm)
            for c, key in ((5, "negotiable"), (6, "remitted"), (7, "bank_receipts"), (8, "bank_payments")):
                link = links.get((r.get("id"), key))
                if f.get(key) is None:
                    ws.write_blank(row, c, None, nm)
                elif link:
                    ws.write_formula(row, c, f"={link}", nm, f[key])
                else:
                    ws.write_number(row, c, f[key], nm)
            ws.write_formula(row, 9, f"=E{x}+F{x}+H{x}-G{x}-I{x}", nm, f["closing"])
            if f.get("statement") is None:
                ws.write_blank(row, 10, None, nm)
                ws.write_blank(row, 11, None, nm)
            else:
                ws.write_number(row, 10, f["statement"], nm)
                ctl = f["control"]
                ws.write_formula(row, 11, f"=K{x}-J{x}", st.ctl_ok if abs(ctl) < 0.005 else st.ctl_bad, ctl)
        ws.write_string(row, 12, r.get("note") or "", st.wrap)
    last = first + len(rows) - 1
    if rows:
        tot = last + 1
        ws.write_string(tot, 1, "Total", st.total_t)
        ws.write_blank(tot, 2, None, st.total_t)
        ws.write_blank(tot, 3, None, st.total_t)
        fl = [r["figures"] for r in rows if r.get("figures")]
        for c, key in ((4, "erp"), (5, "negotiable"), (6, "remitted"), (7, "bank_receipts"), (8, "bank_payments"),
                       (9, "closing"), (10, "statement"), (11, "control")):
            total = round(sum((f.get(key) or 0.0) for f in fl), 2)
            if c in (9, 11):
                continue
            ws.write_formula(tot, c, f"=SUM({_col(c)}{first + 1}:{_col(c)}{last + 1})", st.total_n, total)
        e, f_, g, h, i = (round(sum((f.get(k) or 0.0) for f in fl), 2) for k in
                          ("erp", "negotiable", "remitted", "bank_receipts", "bank_payments"))
        ws.write_formula(tot, 9, f"=E{tot + 1}+F{tot + 1}+H{tot + 1}-G{tot + 1}-I{tot + 1}", st.total_n,
                         round(e + f_ + h - g - i, 2))
        # only banks with a statement can be controlled: the total control is over those banks
        with_stmt = [r["figures"] for r in rows if r.get("figures") and r["figures"].get("statement") is not None]
        ctl = round(sum(f["control"] for f in with_stmt), 2)
        ws.write_formula(tot, 11, f"=SUM(L{first + 1}:L{last + 1})", st.ctl_ok if abs(ctl) < 0.005 else st.ctl_bad,
                         ctl)
        ws.write_blank(tot, 12, None, st.total_t)
        r0 = tot + 2
    else:
        r0 = first + 1
    for k, text in enumerate(LEGEND):
        ws.write_string(r0 + k, 1, text, st.small)


def write_control_sheet(wb, st: Styles, rows: list[dict]) -> None:
    """One line per bank: its statement and the control totals (every statement line is tagged; ERP receipts + other
    credits + previous-month = bank credits, likewise debits)."""
    ws = wb.add_worksheet("Bank summaries")
    ws.write_string(0, 0, "Bank-wise summary - statement proof and control totals", st.title)
    heads = ["Bank Name", "Statement file", "From", "To", "Opening balance", "Total credits", "Total debits", "Closing balance",
             "Statement proves out", "Lines", "Lines tagged", "Credits: ERP reconciled", "Credits: ERP cleared, not yet "
             "reconciled", "Credits: in bank not in ERP", "Credits: previous month", "Credits: difference",
             "Debits: ERP reconciled", "Debits: ERP cleared, not yet reconciled", "Debits: in bank not in ERP",
             "Debits: previous month", "Debits: difference"]
    for c, h in enumerate(heads):
        ws.write_string(2, c, h, st.head)
        ws.set_column(c, c, 16 if c else 18)
    ws.set_column(1, 1, 34)
    ws.set_row(2, 46)
    row = 2
    for r in rows:
        s, c = r.get("statement"), r.get("control")
        row += 1
        ws.write_string(row, 0, r["name"], st.text)
        if not s:
            ws.write_string(row, 1, r.get("note") or "No statement uploaded", st.text)
            continue
        ws.write_string(row, 1, s["file"], st.text)
        for col, key in ((2, "first"), (3, "last")):
            if s[key]:
                ws.write_datetime(row, col, dt.datetime.combine(s[key], dt.time()), st.date)
            else:
                ws.write_blank(row, col, None, st.date)
        for col, key in ((4, "opening"), (5, "credits"), (6, "debits"), (7, "closing")):
            ws.write_number(row, col, s[key], st.num)
        x = row + 1
        ws.write_formula(row, 8, f'=IF(ROUND(E{x}+F{x}-G{x}-H{x},2)=0,"Yes","No ("&TEXT(E{x}+F{x}-G{x}-H{x},"#,##0.00")&")")',
                         st.text, "Yes" if s["proves"] else f"No ({s['proof_difference']:,.2f})")
        if not c:
            continue
        ws.write_number(row, 9, c["lines"], st.int)
        ws.write_number(row, 10, c["tagged"], st.int)
        for base, side, total_col in ((11, "credits", "F"), (16, "debits", "G")):
            d = c[side]
            for k, key in enumerate(("erp_reconciled", "erp_outstanding", "not_in_erp", "previous_month")):
                ws.write_number(row, base + k, d[key], st.num)
            a, b = _col(base), _col(base + 3)
            if abs(d["bank_total"] - s[side]) < 0.005:  # the bank's total is this row's statement total
                ws.write_formula(row, base + 4, f"={total_col}{x}-SUM({a}{x}:{b}{x})", st.num, d["difference"])
            else:
                ws.write_number(row, base + 4, d["difference"], st.num)


def _summary_formulas(sources: dict | None) -> dict:
    """The Bank summary's figures as formulas over the other sheets of the same workbook (without the "=").
    ``sources``: {"lines": statement lines, "rows": {ERP sheet name: its rows}}. A figure with nothing to add up is
    left out and written as it is."""
    if not sources:
        return {}
    out = {}

    def erp(sheet, n):                     # "Accounted Amount" of an ERP sheet: column I, rows from 6
        return f"'{sheet}'!$I$6:$I${5 + n}"

    rows = sources["rows"]
    journals = [erp(name, rows[name]) for name in (workbook.S_JE, workbook.S_BT) if rows.get(name)]
    for key, sheet, journal_part in (("negotiable", workbook.S_NEG, '-SUMIF({},"<0")'),
                                     ("remitted", workbook.S_REC, '+SUMIF({},">0")')):
        text = (f"SUM({erp(sheet, rows[sheet])})" if rows.get(sheet) else "") + "".join(
            journal_part.format(area) for area in journals)
        if text:
            out[key] = f"ROUND({text.lstrip('+')},2)"

    if not sources["lines"]:
        return out

    def column(letter):
        return f"'Statement lines'!${letter}$4:${letter}${3 + sources['lines']}"

    for side, amount, missing in (("credits", column("F"), "Receipt in bank not in ERP"),
                                  ("debits", column("E"), "Payment in bank not in ERP")):
        def tagged(tag, amount=amount):
            return f'SUMIFS({amount},{column("H")},"{tag}")'
        matched = tagged("Matched to ERP*")
        still_open = f'SUMIFS({amount},{column("H")},"Matched to ERP*",{column("J")},"{_OPEN_IN_ERP}")'
        out[side] = f"ROUND(SUM({amount}),2)"
        out[side, "erp_reconciled"] = f"ROUND({matched}-{still_open},2)"
        out[side, "erp_outstanding"] = f"ROUND({still_open},2)"
        out[side, "not_in_erp"] = f"ROUND({tagged(missing)},2)"
        out[side, "previous_month"] = f"ROUND({tagged(_TAG_TEXT[m.T_PREV])},2)"
    out["bank_receipts"], out["bank_payments"] = out["credits", "not_in_erp"], out["debits", "not_in_erp"]
    return out


def write_bank_summary(wb, st: Styles, bank: dict, sources: dict | None = None) -> None:
    """The bank-specific summary sheet of the bank's own workbook."""
    ws = wb.add_worksheet("Bank summary")
    ws.set_column(0, 0, 52)
    ws.set_column(1, 6, 22)
    f, s, c = bank.get("figures"), bank.get("statement"), bank.get("control")
    ws.write_string(0, 0, f"Bank summary - {bank['name']}", st.title)
    ws.write_string(1, 0, f"ERP GL code {bank.get('gl_code') or '-'}   ERP bank account {bank.get('erp_account') or '-'}"
                          f"   As of {bank['as_of']:%d-%b-%Y}")
    row = 3
    work = _summary_formulas(sources)

    def over(key, value):
        """The formula of a figure, when there is one and the figure is a number."""
        return "=" + work[key] if key in work and isinstance(value, (int, float)) else None

    def section(title):
        nonlocal row
        ws.write_string(row, 0, title, st.section)
        for k in range(1, 7):
            ws.write_blank(row, k, None, st.section)
        row += 1

    def line(label, value=None, fmt=None, formula=None):
        """One labelled line; -> its Excel row number. formula: written instead of the value (which is then the
        formula's saved result)."""
        nonlocal row
        ws.write_string(row, 0, label, st.label)
        if formula is not None:
            ws.write_formula(row, 1, formula, fmt or st.num, value)
        elif value is not None:
            if isinstance(value, (int, float)):
                ws.write_number(row, 1, value, fmt or st.num)
            elif isinstance(value, (dt.date, dt.datetime)):
                ws.write_datetime(row, 1, dt.datetime.combine(value, dt.time()) if not isinstance(value, dt.datetime)
                                  else value, st.date)
            else:
                ws.write_string(row, 1, str(value), fmt or st.text)
        row += 1
        return row

    section("Dashboard row")
    if f:
        e = line("Balance as per ERP", f["erp"])
        f_ = line("Chq Issued but not clear / Negotiable (open in the ERP)", f["negotiable"],
                  formula=over("negotiable", f["negotiable"]))
        g = line("Receipts Remitted (open in the ERP)", f["remitted"], formula=over("remitted", f["remitted"]))
        h = line("Receipts In Bank not in ERP", f["bank_receipts"] if f["bank_receipts"] is not None else "no statement",
                 formula=over("bank_receipts", f["bank_receipts"]))
        i = line("Payments in Bank not in ERP", f["bank_payments"] if f["bank_payments"] is not None else "no statement",
                 formula=over("bank_payments", f["bank_payments"]))
        j = line("Closing Balance (= ERP + Chq Issued + Receipts in Bank - Receipts Remitted - Payments in Bank)",
                 f["closing"], formula=f"=B{e}+B{f_}+N(B{h})-B{g}-N(B{i})")
        k = line("Balance as per Bank Statement", f["statement"] if f["statement"] is not None else "no statement")
        if f["control"] is not None:
            line("Control total (Bank Statement - Closing Balance)", f["control"],
                 st.ctl_ok if abs(f["control"]) < 0.005 else st.ctl_bad, formula=f"=B{k}-B{j}")
    else:
        line(bank.get("note") or "Not linked to an ERP account")
    row += 1
    if s:
        section("Bank statement")
        line("File", s["file"])
        line("Layout", s["layout"])
        line("Account number on the statement", s.get("account_number") or "-")
        line("First line", s["first"] or "-")
        line("Last line", s["last"] or "-")
        o = line("Opening balance", s["opening"])
        cr = line("Total credits", s["credits"], formula=over("credits", s["credits"]))
        dr = line("Total debits", s["debits"], formula=over("debits", s["debits"]))
        cl = line("Closing balance", s["closing"])
        ws.write_string(row, 0, "Opening + credits - debits = closing", st.label)
        proof = f"B{o}+B{cr}-B{dr}-B{cl}"
        ws.write_formula(row, 1, f'=IF(ROUND({proof},2)=0,"Yes - the statement proves out",'
                                 f'"NO - difference "&TEXT({proof},"#,##0.00"))',
                         st.good if s["proves"] else st.bad,
                         "Yes - the statement proves out" if s["proves"] else f"NO - difference {s['proof_difference']:,.2f}")
        row += 2
    if c:
        section("Control totals - every statement line is tagged, every rupee is in one bucket")
        heads = ["", "Bank total", "ERP: already reconciled", "ERP: cleared in bank, still open in ERP", "Not in ERP",
                 "Previous month (20 lakh rule)", "Difference"]
        for k, h in enumerate(heads):
            ws.write_string(row, k, h, st.head)
        row += 1
        for label, side in (("Credits (money in)", "credits"), ("Debits (money out)", "debits")):
            d = c[side]
            ws.write_string(row, 0, label, st.label)
            for k, key in enumerate(("bank_total", "erp_reconciled", "erp_outstanding", "not_in_erp", "previous_month"),
                                    start=1):
                if (side, key) in work:
                    ws.write_formula(row, k, "=" + work[side, key], st.num, d[key])
                elif key == "bank_total" and side in work and abs(d[key] - s[side]) < 0.005:
                    ws.write_formula(row, k, f"=B{cr if side == 'credits' else dr}", st.num, d[key])
                else:
                    ws.write_number(row, k, d[key], st.num)
            ws.write_formula(row, 6, f"=B{row + 1}-SUM(C{row + 1}:F{row + 1})", st.num, d["difference"])
            row += 1
        line("Statement lines / lines tagged", f"{c['lines']} / {c['tagged']}")
        ws.write_string(row, 0, "Control", st.label)
        ws.write_string(row, 1, "OK - ERP receipts + other credits + previous month = bank credits (debits likewise)"
                        if c["ok"] else "NOT OK - see the difference columns", st.good if c["ok"] else st.bad)
        row += 2
    if bank.get("matching"):
        section("How the statement lines were matched")
        for how, n in bank["matching"].items():
            line(how, n, st.int)
        row += 1
    if bank.get("unmatched"):
        section("ERP entries open in the ERP on the as-of date (they are Chq Issued / Receipts Remitted)")
        for label, n, amt in bank["unmatched"]:
            ws.write_string(row, 0, label, st.label)
            ws.write_number(row, 1, n, st.int)
            ws.write_number(row, 2, amt, st.num)
            row += 1
        row += 1
    if bank.get("warnings"):
        section("Please check")
        for w in bank["warnings"]:
            ws.write_string(row, 0, w, st.warn)
            row += 1


_OPEN_IN_ERP = "Open in ERP: cleared by the bank"
_TAG_TEXT = {m.T_ERP: "Matched to ERP", m.T_PREV: "Previous month", m.T_BANK_IN: "Receipt in bank not in ERP",
             m.T_BANK_OUT: "Payment in bank not in ERP"}


def write_statement_sheets(wb, st: Styles, statement, analysis: dict, items_by_key: dict) -> None:
    """'Statement lines' (every line with its tag and what it was matched to) and 'In bank not in ERP'."""
    res = analysis["match"]
    ws = wb.add_worksheet("Statement lines")
    cols = [("No", 6), ("Date", 13), ("Narration", 70), ("Reference", 26), ("Debit", 16), ("Credit", 16), ("Balance", 18),
            ("Tag", 26), ("ERP entry", 40), ("ERP status", 26), ("How matched", 26), ("Group", 7)]
    ws.write_string(0, 0, "Bank statement lines and what each was matched to", st.title)
    for c, (h, w) in enumerate(cols):
        ws.write_string(2, c, h, st.head)
        ws.set_column(c, c, w)
    ws.freeze_panes(3, 0)
    miss = wb.add_worksheet("In bank not in ERP")
    ws2 = miss
    ws2.write_string(0, 0, "Statement lines with no ERP entry (receipts / payments in bank not in ERP) and the previous "
                           "month's large lines", st.title)
    for c, (h, w) in enumerate([("Date", 13), ("Narration", 70), ("Reference", 26), ("Debit", 16), ("Credit", 16),
                                ("Kind", 28), ("Note", 60)]):
        ws2.write_string(2, c, h, st.head)
        ws2.set_column(c, c, w)
    ws2.freeze_panes(3, 0)
    r1 = r2 = 2
    for ln in statement.lines:
        t = res.tags[ln.no]
        r1 += 1
        ws.write_number(r1, 0, ln.no, st.int)
        ws.write_datetime(r1, 1, dt.datetime.combine(ln.date, dt.time()), st.date)
        ws.write_string(r1, 2, ln.narration, st.text)
        ws.write_string(r1, 3, ln.reference, st.text)
        ws.write_number(r1, 4, ln.debit, st.num)
        ws.write_number(r1, 5, ln.credit, st.num)
        if ln.balance is None:
            ws.write_blank(r1, 6, None, st.num)
        else:
            ws.write_number(r1, 6, ln.balance, st.num)
        ws.write_string(r1, 7, "Matched to ERP bank transfer" if t.tag == m.T_ERP and t.how.startswith("Bank transfer")
                        else _TAG_TEXT[t.tag], st.text)
        names = ", ".join(sorted({items_by_key[k].number for k in t.items if k in items_by_key}))
        ws.write_string(r1, 8, names[:200], st.text)
        ws.write_string(r1, 9, ("Reconciled in ERP" if t.erp_state == m.RECONCILED else _OPEN_IN_ERP)
                        if t.tag == m.T_ERP and t.items else "", st.text)
        ws.write_string(r1, 10, t.how if not t.note else f"{t.how}. {t.note}", st.text)
        if t.group:
            ws.write_number(r1, 11, t.group, st.int)
        else:
            ws.write_blank(r1, 11, None, st.int)
        if t.tag in (m.T_BANK_IN, m.T_BANK_OUT, m.T_PREV):
            r2 += 1
            ws2.write_datetime(r2, 0, dt.datetime.combine(ln.date, dt.time()), st.date)
            ws2.write_string(r2, 1, ln.narration, st.text)
            ws2.write_string(r2, 2, ln.reference, st.text)
            ws2.write_number(r2, 3, ln.debit, st.num)
            ws2.write_number(r2, 4, ln.credit, st.num)
            ws2.write_string(r2, 5, _TAG_TEXT[t.tag] + (" (not a difference)" if t.tag == m.T_PREV else ""), st.text)
            ws2.write_string(r2, 6, t.note, st.text)
    if r1 > 2:
        ws.autofilter(2, 0, r1, len(cols) - 1)
    if r2 > 2:
        ws2.autofilter(2, 0, r2, 6)


def write_dashboard_file(path, rows: list[dict], cutoff: dt.date) -> None:
    """The stand-alone dashboard workbook: Dashboard + Bank summaries."""
    wb = xlsxwriter.Workbook(str(path), {"strings_to_numbers": False, "strings_to_formulas": False,
                                         "strings_to_urls": False})
    st = Styles(wb)
    write_dashboard(wb, st, rows, cutoff)
    write_control_sheet(wb, st, rows)
    wb.close()
    autofit_xlsx(path, skip=("Dashboard",))


# ---- the company-wide reconciliation workbook ------------------------------------------------------------------
# One workbook for the whole run: the Dashboard, every bank's status, and one sheet per Dashboard column listing the
# open items of every bank behind it, with a subtotal per bank that ties to that bank's Dashboard figure.
ITEM_SHEETS = [
    # (detail key, sheet name, Dashboard figure, Dashboard column heading)
    ("cheques", "Chq issued not clear", "negotiable", "Chq Issued but not clear/Negotiable"),
    ("remitted", "Receipts remitted", "remitted", "Receipts Remitted"),
    ("bank_in", "Receipts in bank not in ERP", "bank_receipts", "Receipts In Bank not in ERP"),
    ("bank_out", "Payments in bank not in ERP", "bank_payments", "Payments in Bank not in ERP"),
]
_KIND = {m.RECEIPT: "Receipt", m.PAYMENT: "Payment", m.TRANSFER: "Transfer / journal"}


def bank_details(analysis: dict, statement) -> dict:
    """The open items behind a bank's Dashboard figures, JSON-safe (dates as text):
    cheques / remitted: [date, type, number, party, ERP sheet, amount, cleared in bank on ('' if not)]; bank_in / bank_out: [date, narration, reference,
    amount, note]. Same split as analysis.analyse, so each list adds up to its Dashboard figure."""
    def day(d):
        return d.isoformat() if d else None

    out = {"cheques": [], "remitted": [], "bank_in": [], "bank_out": []}
    cleared = analysis.get("cleared_in_bank") or {}
    open_items = analysis.get("open_items")
    for it in open_items if open_items is not None else analysis.get("unmatched_items") or []:
        incoming = it.kind == m.RECEIPT or (it.kind == m.TRANSFER and it.amount > 0)
        row = [day(it.date), _KIND.get(it.kind, it.kind), str(it.number or ""), str(it.party or ""), it.sheet or "",
               round(it.amount if incoming else -it.amount, 2),
               (day(cleared[it.key]) or "yes") if it.key in cleared else ""]
        out["remitted" if incoming else "cheques"].append(row)
    if statement is not None and analysis.get("match") is not None:
        tags = analysis["match"].tags
        for x in statement.lines:
            t = tags.get(x.no)
            if t is None:
                continue
            if t.tag == m.T_BANK_IN:
                out["bank_in"].append([day(x.date), x.narration, x.reference, round(x.credit, 2), t.note])
            elif t.tag == m.T_BANK_OUT:
                out["bank_out"].append([day(x.date), x.narration, x.reference, round(x.debit, 2), t.note])
    for key in ("cheques", "remitted", "bank_in", "bank_out"):
        out[key].sort(key=lambda r: (r[0] or "", r[2] if key in ("cheques", "remitted") else r[1]))
    return out


def _write_items(wb, st: Styles, rows: list[dict], details: dict, key: str, name: str, fig: str, heading: str,
                 cutoff: dt.date) -> None:
    erp_side = key in ("cheques", "remitted")
    heads = (["Bank Name", "ERP GL code", "Date", "Type", "Number", "Party", "ERP sheet", "Amount", "Cleared in bank on"]
             if erp_side else ["Bank Name", "ERP GL code", "Date", "Narration", "Reference", "Amount", "Note"])
    widths = [18, 12, 13, 18, 24, 40, 22, 18, 16] if erp_side else [18, 12, 13, 60, 24, 18, 50]
    amt = heads.index("Amount")
    ws = wb.add_worksheet(name)
    ws.write_string(0, 0, f"{heading} - all banks - as of {cutoff:%d-%b-%Y}", st.title)
    ws.write_string(1, 0, f"Each bank's total equals its '{heading}' on the Dashboard.", st.small)
    for c, (h, w) in enumerate(zip(heads, widths)):
        ws.write_string(3, c, h, st.head)
        ws.set_column(c, c, w)
    ws.freeze_panes(4, 1)
    r = 4
    subtotals = []
    for b in rows:
        items = (details.get(str(b["id"])) or {}).get(key) or []
        if not items:
            continue
        top = r
        for it in items:
            ws.write_string(r, 0, b["name"], st.text)
            ws.write_string(r, 1, str(b.get("gl_code") or ""), st.text)
            if it[0]:
                ws.write_datetime(r, 2, dt.datetime.combine(dt.date.fromisoformat(it[0][:10]), dt.time()), st.date)
            else:
                ws.write_blank(r, 2, None, st.date)
            vals = it[1:]
            for c, v in enumerate(vals, start=3):
                if c >= len(heads):
                    break
                if c == amt:
                    ws.write_number(r, c, float(v or 0.0), st.num)
                elif erp_side and c == amt + 1:  # cleared in bank on: a real date (or blank)
                    if not v:
                        ws.write_blank(r, c, None, st.date)
                        continue
                    try:
                        ws.write_datetime(r, c, dt.datetime.combine(dt.date.fromisoformat(str(v)[:10]), dt.time()),
                                          st.date)
                    except ValueError:
                        ws.write_string(r, c, "Yes" if v else "", st.text)
                else:
                    ws.write_string(r, c, str(v or ""), st.wrap if c in (3, len(heads) - 1) and not erp_side else st.text)
            r += 1
        total = round(sum(float(it[amt - 2] or 0.0) for it in items), 2)
        ws.write_string(r, 0, f"Total {b['name']} ({len(items):,} item{'' if len(items) == 1 else 's'})", st.total_t)
        for c in range(1, len(heads)):
            if c != amt:
                ws.write_blank(r, c, None, st.total_t)
        col = _col(amt)
        ws.write_formula(r, amt, f"=SUM({col}{top + 1}:{col}{r})", st.total_n, total)
        subtotals.append((r, total))
        r += 2
    if not subtotals:
        ws.write_string(r, 0, "No items: nothing open in this column for any bank.", st.small)
        return
    ws.write_string(r, 0, "Total, all banks", st.total_t)
    for c in range(1, len(heads)):
        if c != amt:
            ws.write_blank(r, c, None, st.total_t)
    col = _col(amt)
    ws.write_formula(r, amt, "=" + "+".join(f"{col}{x + 1}" for x, _ in subtotals), st.total_n,
                     round(sum(t for _, t in subtotals), 2))


def _items_subtotals(rows: list[dict], details: dict, key: str) -> dict:
    """Where _write_items puts each bank's subtotal: bank id -> 0-based row (the same walk as _write_items)."""
    out, r = {}, 4
    for b in rows:
        items = (details.get(str(b["id"])) or {}).get(key) or []
        if items:
            r += len(items)
            out[b["id"]] = r
            r += 2
    return out


def _write_status(wb, st: Styles, rows: list[dict]) -> None:
    ws = wb.add_worksheet("Bank status")
    heads = ["Bank Name", "ERP GL code", "ERP bank account", "Status", "Control total", "ERP items open", "Note / warnings"]
    for c, (h, w) in enumerate(zip(heads, [18, 12, 20, 44, 16, 16, 90])):
        ws.write_string(0, c, h, st.head)
        ws.set_column(c, c, w)
    ws.freeze_panes(1, 1)
    for k, b in enumerate(rows, start=1):
        f = b.get("figures") or {}
        ws.write_string(k, 0, b["name"], st.text)
        ws.write_string(k, 1, str(b.get("gl_code") or ""), st.text)
        ws.write_string(k, 2, str(b.get("erp_account") or ""), st.text)
        ws.write_string(k, 3, b.get("status") or "", st.wrap)
        if f.get("control") is None:
            ws.write_blank(k, 4, None, st.num)
        else:  # the Dashboard's own control total of the bank (its rows are in the same order, from row 3)
            ws.write_formula(k, 4, f"=Dashboard!L{k + 2}", st.ctl_ok if abs(f["control"]) < 0.005 else st.ctl_bad,
                             f["control"])
        ws.write_number(k, 5, sum(n for _, n, _ in (b.get("unmatched") or [])), st.int)
        text = "; ".join([x for x in [b.get("note") or ""] + list(b.get("warnings") or []) if x])
        ws.write_string(k, 6, text, st.wrap)


def write_company_file(path, rows: list[dict], cutoff: dt.date, details: dict) -> None:
    """The company-wide reconciliation: Dashboard, Bank status, Statement check, then the open items of every bank
    behind each Dashboard column. details: bank id (text) -> bank_details(...)."""
    wb = xlsxwriter.Workbook(str(path), {"strings_to_numbers": False, "strings_to_formulas": False,
                                         "strings_to_urls": False})
    st = Styles(wb)
    links = {}
    for key, name, fig, _heading in ITEM_SHEETS:  # each Dashboard figure points at its bank's subtotal of the items
        amt = _col(7 if key in ("cheques", "remitted") else 5)  # the Amount column of _write_items' sheets
        for bank_id, r in _items_subtotals(rows, details, key).items():
            links[(bank_id, fig)] = f"'{name}'!{amt}{r + 1}"
    write_dashboard(wb, st, rows, cutoff, links=links)
    _write_status(wb, st, rows)
    for key, name, fig, heading in ITEM_SHEETS:
        _write_items(wb, st, rows, details, key, name, fig, heading, cutoff)
    write_control_sheet(wb, st, rows)
    wb.close()
    autofit_xlsx(path, skip=("Dashboard",))
