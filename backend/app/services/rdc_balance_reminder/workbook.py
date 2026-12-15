"""The run's Excel file: the mails, every customer's ageing, every open invoice and every unapplied receipt.

Real dates and numbers (never text), written by xlsxwriter in constant memory, so a run of thousands of
customers stays small and quick.

Whatever is calculated is an Excel formula over the sheet it comes from: an invoice's days, ageing bucket and
overdue amount; a customer's buckets, outstanding, unapplied, net and overdue (SUMIFs over the open invoices and
receipts); a mail's totals (over the customer sheet). Each formula also carries the figure the
program worked out, so the file reads the same before Excel recalculates it. No function newer than Excel 2007.
"""

from __future__ import annotations

import datetime as _dt
from pathlib import Path

import xlsxwriter

from app.services.rdc_balance_reminder.build import BUCKETS, BUCKET_KEYS
from app.services.xlsx_autofit import autofit_xlsx

_AMOUNT = "#,##0.00;[Red]-#,##0.00"
_CUSTOMERS, _INVOICES, _RECEIPTS = "'Customer ageing'", "'Open invoices'", "'Unapplied receipts'"


class _F:
    """A formula cell: what Excel calculates, and the same figure as the program has it."""

    def __init__(self, formula: str, value):
        self.formula, self.value = formula, value


class _Sheet:
    def __init__(self, book, name: str, columns: list[tuple[str, int, str]], head, formats):
        self.sheet = book.add_worksheet(name)
        self.formats = formats
        self.kinds = [kind for _, _, kind in columns]
        for i, (title, width, _) in enumerate(columns):
            self.sheet.set_column(i, i, width)
            self.sheet.write_string(0, i, title, head)
        self.sheet.freeze_panes(1, 0)
        self.sheet.set_row(0, 30)
        self.row = 1
        self.last_column = len(columns) - 1

    def add(self, values: list) -> None:
        for i, (value, kind) in enumerate(zip(values, self.kinds)):
            if value is None or value == "":
                continue
            if isinstance(value, _F):
                self.sheet.write_formula(self.row, i, value.formula, self.formats.get(kind), value.value)
            elif kind == "date":
                day = value if isinstance(value, _dt.date) else _dt.date.fromisoformat(str(value)[:10])
                self.sheet.write_datetime(self.row, i, _dt.datetime(day.year, day.month, day.day), self.formats["date"])
            elif kind in ("money", "int"):
                self.sheet.write_number(self.row, i, value, self.formats[kind])
            else:
                self.sheet.write_string(self.row, i, str(value))
        self.row += 1

    def close(self) -> None:
        self.sheet.autofilter(0, 0, max(self.row - 1, 1), self.last_column)


def _ageing_formula(days: str) -> str:
    """The bucket label of an age in days, as nested IFs over the same limits the program uses."""
    formula = f'"{BUCKETS[-1][1]}"'
    for _, label, _, upper in reversed(BUCKETS[:-1]):
        formula = f'IF({days}<={upper},"{label}",{formula})'
    return "=" + formula


def write(path: Path, groups: list[dict], no_dues: list[dict], as_on: _dt.date) -> None:
    book = xlsxwriter.Workbook(str(path), {"constant_memory": True})
    head = book.add_format({"bold": True, "font_color": "#FFFFFF", "bg_color": "#0E3B22", "text_wrap": True,
                            "valign": "vcenter", "align": "center", "border": 1, "border_color": "#D5DEE6"})
    formats = {"date": book.add_format({"num_format": "dd-mm-yyyy"}), "money": book.add_format({"num_format": _AMOUNT}),
               "int": book.add_format({"num_format": "0"})}
    ages = [(f"{label} days", 14, "money") for _, label, _, _ in BUCKETS]

    # The rows of every sheet are written in one order (mail by mail, customer by customer), so each figure adds
    # up its own block of rows. A block formula first checks the block still holds only its own rows and, if a
    # sheet has been re-sorted, looks its rows up over the whole sheet instead: right either way, and quick as made.
    members = [(g, c) for g in groups for c in g["customers"]]
    invoice_count = sum(len(c["invoices"]) for _, c in members)
    receipt_count = sum(len(c["receipts"]) for _, c in members)
    last_customer, last_invoice, last_receipt = len(members) + 1, invoice_count + 1, receipt_count + 1
    as_on_formula = f"DATE({as_on.year},{as_on.month},{as_on.day})"
    labels = {key: label for key, label, _, _ in BUCKETS}

    def whole(sheet: str, column: str, last: int) -> str:
        return f"{sheet}!${column}$2:${column}${max(last, 2)}"

    def block(sheet: str, column: str, first: int, count: int) -> str:
        return f"{sheet}!{column}{first}:{column}{first + count - 1}"

    mails = _Sheet(book, "Mails", [
        ("Mail for", 46, "text"), ("Customers", 11, "int"), ("Outstanding", 17, "money"),
        ("Unapplied receipts", 17, "money"), ("Net outstanding", 17, "money"), ("Overdue", 17, "money"),
        ("Oldest overdue (days)", 13, "int"), ("To", 50, "text"), ("Cc", 50, "text"), ("Please check", 70, "text"),
    ], head, formats)
    first_customer = 2
    for g in groups:
        t = g["totals"]
        row, size = mails.row + 1, len(g["customers"])
        named = whole(_CUSTOMERS, "C", last_customer)
        own = f"COUNTIF({block(_CUSTOMERS, 'C', first_customer, max(size, 1))},A{row})={size}"

        def total(column: str, value):
            if not size:
                return value
            return _F(f"=ROUND(IF({own},SUM({block(_CUSTOMERS, column, first_customer, size)}),"
                      f"SUMIF({named},A{row},{whole(_CUSTOMERS, column, last_customer)})),2)", value)

        oldest = t["oldest_overdue_days"]
        if size:
            oldest = _F(f"=IF({own},MAX({block(_CUSTOMERS, 'R', first_customer, size)}),"
                        f"SUMPRODUCT(MAX(({named}=A{row})*{whole(_CUSTOMERS, 'R', last_customer)})))", oldest)
        count = _F(f"=IF({own},ROWS({block(_CUSTOMERS, 'C', first_customer, size)}),COUNTIF({named},A{row}))",
                   t["customers"]) if size else t["customers"]          # two mails can carry the same name
        mails.add([g["name"], count, total("H", t["os"]), total("G", -t["unapplied"] if t["unapplied"] else 0),
                   total("F", t["net_os"]), total("Q", t["overdue"]), oldest, ", ".join(g["to"]),
                   ", ".join(g["cc"]), " | ".join(g["warnings"])])
        first_customer += size                  # only now: total() reads where this mail's rows start
    mails.close()

    customers = _Sheet(book, "Customer ageing", [
        ("Customer code", 13, "text"), ("Customer name", 46, "text"), ("Mail for", 32, "text"),
        ("Sales person", 24, "text"), ("Payment term (days)", 12, "int"), ("Net outstanding", 17, "money"),
        ("Unapplied receipts", 17, "money"), ("Outstanding", 17, "money"), *ages, ("Overdue", 17, "money"),
        ("Oldest overdue (days)", 13, "int"), ("As on", 12, "date"),
    ], head, formats)
    first_invoice = first_receipt = 2
    for g, c in members:
        row = customers.row + 1
        n, m = len(c["invoices"]), len(c["receipts"])
        codes = whole(_INVOICES, "A", last_invoice)
        own = f"COUNTIF({block(_INVOICES, 'A', first_invoice, max(n, 1))},A{row})={n}"
        oldest = max((i["days"] for i in c["invoices"] if i["overdue"] and i["amount"] > 0), default=0)
        buckets, overdue = [c["buckets"][key] for key in BUCKET_KEYS], c["overdue"]
        if n:
            ages_of = block(_INVOICES, "I", first_invoice, n)
            amounts = block(_INVOICES, "J", first_invoice, n)
            buckets = [_F(f'=ROUND(IF({own},SUMIF({ages_of},"{labels[key]}",{amounts}),SUMIFS('
                          f'{whole(_INVOICES, "J", last_invoice)},{codes},A{row},'
                          f'{whole(_INVOICES, "I", last_invoice)},"{labels[key]}")),2)', c["buckets"][key])
                       for key in BUCKET_KEYS]
            overdue = _F(f"=ROUND(IF({own},SUM({block(_INVOICES, 'K', first_invoice, n)}),"
                         f"SUMIF({codes},A{row},{whole(_INVOICES, 'K', last_invoice)})),2)", c["overdue"])
            oldest = _F(f"=IF({own},SUMPRODUCT(MAX({block(_INVOICES, 'H', first_invoice, n)}*"
                        f"({block(_INVOICES, 'K', first_invoice, n)}>0))),SUMPRODUCT(MAX(({codes}=A{row})*"
                        f"({whole(_INVOICES, 'K', last_invoice)}>0)*{whole(_INVOICES, 'H', last_invoice)})))", oldest)
        unapplied = -c["unapplied"] if c["unapplied"] else 0
        if m:
            mine = f"COUNTIF({block(_RECEIPTS, 'A', first_receipt, m)},A{row})={m}"
            unapplied = _F(f"=-ABS(ROUND(IF({mine},SUM({block(_RECEIPTS, 'F', first_receipt, m)}),SUMIF("
                           f"{whole(_RECEIPTS, 'A', last_receipt)},A{row},{whole(_RECEIPTS, 'F', last_receipt)})),2))",
                           unapplied)
        first_invoice += n
        first_receipt += m
        customers.add([c["code"], c["name"], g["name"], c["salesperson"], c["term"],
                       _F(f"=ROUND(MAX(H{row}+G{row},0),2)", c["net_os"]), unapplied,
                       _F(f"=ROUND(SUM(I{row}:P{row}),2)", c["os"]), *buckets, overdue, oldest, as_on])
    customers.close()

    invoices = _Sheet(book, "Open invoices", [
        ("Customer code", 13, "text"), ("Customer name", 46, "text"), ("Invoice no.", 18, "text"),
        ("Date", 12, "date"), ("GST invoice no.", 26, "text"), ("Type", 13, "text"), ("Invoice value", 17, "money"),
        ("Days", 8, "int"), ("Ageing", 10, "text"), ("Outstanding", 17, "money"), ("Overdue", 17, "money"),
    ], head, formats)
    receipts = _Sheet(book, "Unapplied receipts", [
        ("Customer code", 13, "text"), ("Customer name", 46, "text"), ("Receipt no.", 24, "text"),
        ("Date", 12, "date"), ("Days", 8, "int"), ("Amount", 17, "money"),
    ], head, formats)
    terms = f"{whole(_CUSTOMERS, 'E', last_customer)}"
    codes_of_customers = whole(_CUSTOMERS, "A", last_customer)
    customer_row = 2
    for g, c in members:
        for i in c["invoices"]:
            row = invoices.row + 1
            days = _F(f"={as_on_formula}-D{row}", i["days"]) if i["date"] else i["days"]
            term = (f"IF({_CUSTOMERS}!A{customer_row}=A{row},{_CUSTOMERS}!E{customer_row},"
                    f"INDEX({terms},MATCH(A{row},{codes_of_customers},0)))")
            invoices.add([c["code"], c["name"], i["number"], i["date"], i["gst_number"], i["type"], i["value"],
                          days, _F(_ageing_formula(f"H{row}"), labels[i["bucket"]]), i["amount"],
                          _F(f"=IF(H{row}>{term},J{row},0)", i["amount"] if i["overdue"] else 0)])
        for r in c["receipts"]:
            row = receipts.row + 1
            days = _F(f"={as_on_formula}-D{row}", r["days"]) if r["date"] else r["days"]
            receipts.add([c["code"], c["name"], r["number"], r["date"], days, r["amount"]])
        customer_row += 1
    invoices.close()
    receipts.close()

    if no_dues:
        nothing = _Sheet(book, "Nothing open", [
            ("Customer code", 13, "text"), ("Customer name", 46, "text"), ("Group", 32, "text"),
        ], head, formats)
        for c in no_dues:
            nothing.add([c["code"], c["name"], c["group"]])
        nothing.close()
    book.close()
    autofit_xlsx(path)
