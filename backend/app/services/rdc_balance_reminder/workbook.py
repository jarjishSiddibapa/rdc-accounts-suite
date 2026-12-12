"""The run's Excel file: the mails, every customer's ageing, every open invoice and every unapplied receipt.

Real dates and numbers (never text), written by xlsxwriter in constant memory, so a run of thousands of
customers stays small and quick.
"""

from __future__ import annotations

import datetime as _dt
from pathlib import Path

import xlsxwriter

from app.services.rdc_balance_reminder.build import BUCKETS, BUCKET_KEYS

_AMOUNT = "#,##0.00;[Red]-#,##0.00"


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
            if kind == "date":
                day = value if isinstance(value, _dt.date) else _dt.date.fromisoformat(str(value)[:10])
                self.sheet.write_datetime(self.row, i, _dt.datetime(day.year, day.month, day.day), self.formats["date"])
            elif kind in ("money", "int"):
                self.sheet.write_number(self.row, i, value, self.formats[kind])
            else:
                self.sheet.write_string(self.row, i, str(value))
        self.row += 1

    def close(self) -> None:
        self.sheet.autofilter(0, 0, max(self.row - 1, 1), self.last_column)


def write(path: Path, groups: list[dict], no_dues: list[dict], as_on: _dt.date) -> None:
    book = xlsxwriter.Workbook(str(path), {"constant_memory": True})
    head = book.add_format({"bold": True, "font_color": "#FFFFFF", "bg_color": "#0E3B22", "text_wrap": True,
                            "valign": "vcenter", "align": "center", "border": 1, "border_color": "#D5DEE6"})
    formats = {"date": book.add_format({"num_format": "dd-mm-yyyy"}), "money": book.add_format({"num_format": _AMOUNT}),
               "int": book.add_format({"num_format": "0"})}
    ages = [(f"{label} days", 14, "money") for _, label, _, _ in BUCKETS]

    mails = _Sheet(book, "Mails", [
        ("Mail for", 46, "text"), ("Customers", 11, "int"), ("Outstanding", 17, "money"),
        ("Unapplied receipts", 17, "money"), ("Net outstanding", 17, "money"), ("Overdue", 17, "money"),
        ("Oldest overdue (days)", 13, "int"), ("To", 50, "text"), ("Cc", 50, "text"), ("Please check", 70, "text"),
    ], head, formats)
    for g in groups:
        t = g["totals"]
        mails.add([g["name"], t["customers"], t["os"], -t["unapplied"] if t["unapplied"] else 0, t["net_os"],
                   t["overdue"], t["oldest_overdue_days"], ", ".join(g["to"]), ", ".join(g["cc"]),
                   " | ".join(g["warnings"])])
    mails.close()

    customers = _Sheet(book, "Customer ageing", [
        ("Customer code", 13, "text"), ("Customer name", 46, "text"), ("Mail for", 32, "text"),
        ("Sales person", 24, "text"), ("Payment term (days)", 12, "int"), ("Net outstanding", 17, "money"),
        ("Unapplied receipts", 17, "money"), ("Outstanding", 17, "money"), *ages, ("Overdue", 17, "money"),
        ("As on", 12, "date"),
    ], head, formats)
    for g in groups:
        for c in g["customers"]:
            customers.add([c["code"], c["name"], g["name"], c["salesperson"], c["term"], c["net_os"],
                           -c["unapplied"] if c["unapplied"] else 0, c["os"],
                           *[c["buckets"][k] for k in BUCKET_KEYS], c["overdue"], as_on])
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
    labels = dict(zip(BUCKET_KEYS, (label for _, label, _, _ in BUCKETS)))
    for g in groups:
        for c in g["customers"]:
            for i in c["invoices"]:
                invoices.add([c["code"], c["name"], i["number"], i["date"], i["gst_number"], i["type"], i["value"],
                              i["days"], labels[i["bucket"]], i["amount"], i["amount"] if i["overdue"] else 0])
            for r in c["receipts"]:
                receipts.add([c["code"], c["name"], r["number"], r["date"], r["days"], r["amount"]])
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
