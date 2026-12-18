"""The AR Ageing's customer-wise "Customer Wise Ageing" sheet, next to the invoice-wise "Invoice Wise Ageing" sheet.

Net Outstanding = Accounted / Gross Outstanding - Unapplied/Onaccount; every amount is a SUMIFS over the
invoice-wise sheet (checked here by working each formula out again from that sheet), with the same figure stored as
its cached value. No mail and no ERP are involved."""

import datetime as dt
import re
import tempfile
import unittest
from pathlib import Path

import openpyxl
import pandas as pd
from openpyxl.utils import get_column_letter

from app.services.erp_ageing import erp_frame, with_customer_group
from app.services.gst_invoice_adder import customer_summary as summary
from app.services.gst_invoice_adder import processor

_BUCKETS = ["0_TO_30_DAYS", "31_TO_60_DAYS", "61_TO_90_DAYS", "91_TO_120_DAYS", "121_TO_150_DAYS",
            "151_TO_180_DAYS", "181_TO_360_DAYS", "365_DAYS_AND_ABOVE"]
_LIMITS = [30, 60, 90, 120, 150, 180, 360]
_COLUMNS = ["CUSTOMER_NAME", "CUSTOMER_ACCOUNT", "LOCATION", "TRX_NUMBER", "INVOICE_RCPT_CLASS", "CREDITLIMIT",
            "PAYMENT_TERM", "OUTSTANDING_AMOUNT", "DUE_DATE", "OVER_DUE_DAYS", "SALESPERSON", *_BUCKETS]
_DAY = dt.datetime(2026, 12, 1)


def _row(name, account, place, number, kind, limit, term, amount, days, person):
    at = next((i for i, edge in enumerate(_LIMITS) if days <= edge), len(_LIMITS))
    buckets = [amount if i == at else None for i in range(8)]
    return (name, account, place, number, kind, limit, term, amount, _DAY, days, person, *buckets)


_ROWS = [
    _row("Acme Ltd", "1001", "Pune", "INV1", "Invoice", 800000, 45, 1000.5, 10, "Ravi"),
    _row("Acme Ltd", "1001", "Pune", "INV2", "Invoice", 800000, 45, 2000.25, 70, "Ravi"),
    _row("Acme Ltd", "1001", "Nagpur", "INV3", "Invoice", 800000, 30, 500, 400, "Ravi"),
    _row("Acme Ltd", "1001", "Pune", "RCT1", "Receipts", 800000, None, -700.75, 20, "Ravi"),
    _row("Beta Co", "1002", "Pune", "INV4", "Invoice", None, 30, 300, 40, None),
    _row("Beta Co", "1002", "Pune", "CM1", "Credit Memo", None, 30, -50, 40, None),
    _row("Only Receipt", "0045", "Nagpur", "RCT2", "Receipts", None, None, -250, 5, "Sita"),
    _row("No Account", "", "Pune", "INV5", "Invoice", None, 30, 10, 5, None),
]
# the customers, biggest net first: Acme 2800.00, Beta 250.00, No Account 10.00, Only Receipt -250.00


def _ageing(rows=_ROWS):
    df = erp_frame(_COLUMNS, rows)
    df.insert(df.columns.get_loc("Location Name") + 1, "Accounts Incharge",
              df["Location Name"].map({"Pune": "Pramod", "Nagpur": "Neha"}))
    return with_customer_group(df, {"1001": "Acme Group", "1002": "Acme Group"})


class _Log:
    def put(self, item):
        pass


def _build(df=None, **kw):
    df = _ageing() if df is None else df
    out = Path(tempfile.mkdtemp()) / "ageing.xlsx"
    gst = {(number, "01-Dec-26"): f"GST/{number}" for number in df["Transaction No / Receipt No"]}
    processor.build_gst_report_pure_python(
        df, processor.COL_INV_NO, processor.COL_INV_DATE, gst, str(out), _Log(), **kw)
    return out


def _sheet_rows(ws):
    return [[cell.value for cell in row] for row in ws.iter_rows()]


class TheSheetTests(unittest.TestCase):
    def setUp(self):
        self.path = _build()
        self.formulas = openpyxl.load_workbook(self.path)
        self.cached = openpyxl.load_workbook(self.path, data_only=True)

    def test_the_invoice_wise_sheet_stays_first_and_the_customer_wise_one_follows(self):
        self.assertEqual(self.formulas.sheetnames, ["Invoice Wise Ageing", "Customer Wise Ageing"])
        self.assertEqual(self.formulas.active.title, "Invoice Wise Ageing")

    def test_the_headings_are_those_of_the_picture_then_the_buckets(self):
        head = [c.value for c in self.cached["Customer Wise Ageing"][1]]
        self.assertEqual(head, [
            "Customer Name", "Customer Group", "Customer Account", "Accounts Incharge", "Sales Person Name",
            "Credit Limit", "Payment Terms", "Net Outstanding", "Unapplied/Onaccount", "Accounted / Gross Outstanding",
            "0-30 Days", "31-60 Days", "61-90 Days", "91-120 Days", "121-150 Days", "151-180 Days",
            "181-360 Days", "360+ Days"])

    def test_both_new_columns_have_the_same_blue_header_as_the_rest_not_orange(self):
        fills = {c.value: c.fill.fgColor.rgb for c in self.formulas["Customer Wise Ageing"][1]}
        self.assertEqual(len(set(fills.values())), 1)
        self.assertEqual(fills["Net Outstanding"], self.formulas["Invoice Wise Ageing"]["A1"].fill.fgColor.rgb)
        self.assertNotIn("FFC000", fills["Net Outstanding"].upper())

    def test_one_row_per_customer_biggest_net_first(self):
        rows = _sheet_rows(self.cached["Customer Wise Ageing"])
        self.assertEqual([r[0] for r in rows[1:5]], ["Acme Ltd", "Beta Co", "No Account", "Only Receipt"])

    def test_the_figures_of_each_customer(self):
        rows = {r[0]: r for r in _sheet_rows(self.cached["Customer Wise Ageing"])[1:5]}
        acme = rows["Acme Ltd"]
        # incharge: the one with the most outstanding first; term: the one most of its rows carry
        self.assertEqual(acme[:7], ["Acme Ltd", "Acme Group", 1001, "Pramod, Neha", "Ravi", 800000, 45])
        self.assertEqual(acme[7:10], [2800.0, 700.75, 3500.75])               # net, unapplied (positive), gross
        self.assertEqual(acme[10:], [1000.5, 0, 2000.25, 0, 0, 0, 0, 500])    # the Gross items by age
        self.assertEqual(rows["Beta Co"][7:10], [250, 0, 250])                # a credit memo is part of Gross
        self.assertEqual(rows["Beta Co"][1:2] + rows["Beta Co"][4:7], ["Acme Group", "-", "-", 30])
        only_receipt = rows["Only Receipt"]
        self.assertEqual(only_receipt[7:10], [-250, 250, 0])
        self.assertEqual(only_receipt[1], "-")                               # no group
        self.assertEqual(only_receipt[2], "0045")                            # a leading zero keeps it text
        self.assertEqual(rows["No Account"][2], "-")

    def test_net_is_gross_minus_unapplied_and_the_buckets_add_up_to_gross(self):
        for row in _sheet_rows(self.cached["Customer Wise Ageing"])[1:5]:
            self.assertAlmostEqual(row[7], row[9] - row[8], places=2)
            self.assertAlmostEqual(sum(row[10:]), row[9], places=2)

    def test_every_amount_is_a_formula_that_works_out_to_its_stored_value(self):
        detail = self.cached["Invoice Wise Ageing"]
        head = [c.value for c in detail[1]]
        rows = [dict(zip(head, r)) for r in _sheet_rows(detail)[1:]]
        last = len(rows) + 1
        letters = {get_column_letter(i + 1): name for i, name in enumerate(head)}
        ws, stored = self.formulas["Customer Wise Ageing"], self.cached["Customer Wise Ageing"]
        sheet = r"'Invoice Wise Ageing'!\$(\w+)\$2:\$\w+\$%d" % last
        pattern = re.compile(rf'^=ROUND\((-?)SUMIFS\({sheet},{sheet},\$C\d+,{sheet},"(<>)?Receipts"\),2\)$')
        checked = 0
        for r in range(2, 6):
            account = stored.cell(r, 3).value
            for c in range(8, 19):
                name, formula = ws.cell(1, c).value, ws.cell(r, c).value
                if name == "Net Outstanding":
                    self.assertEqual(formula, f"=ROUND(J{r}-I{r},2)")
                    continue
                match = pattern.match(formula)
                self.assertIsNotNone(match, formula)
                negate, amount_col, account_col, type_col, not_receipts = match.groups()
                wanted = "Accounted Outstanding" if name in ("Unapplied/Onaccount", "Accounted / Gross Outstanding") else name
                self.assertEqual(letters[amount_col], wanted, name)
                self.assertEqual(letters[account_col], "Customer Account")
                self.assertEqual(letters[type_col], "Type (Transaction/Receipt)")
                self.assertEqual(bool(negate), name == "Unapplied/Onaccount")
                self.assertEqual(bool(not_receipts), name != "Unapplied/Onaccount")
                total = sum(
                    row[letters[amount_col]] for row in rows
                    if isinstance(row[letters[amount_col]], (int, float))
                    and str(row["Customer Account"]) == str(account)
                    and ((row["Type (Transaction/Receipt)"] != "Receipts") if not_receipts
                         else row["Type (Transaction/Receipt)"] == "Receipts"))
                self.assertAlmostEqual(stored.cell(r, c).value, round(-total if negate else total, 2), places=2,
                                       msg=(account, name))
                checked += 1
        self.assertEqual(checked, 4 * 10)

    def test_the_grand_total_is_a_live_subtotal_under_the_list(self):
        ws, stored = self.formulas["Customer Wise Ageing"], self.cached["Customer Wise Ageing"]
        self.assertEqual(ws.cell(7, 1).value, "Grand Total")
        self.assertEqual(ws["H7"].value, "=SUBTOTAL(9,H2:H5)")
        for c in range(8, 19):
            self.assertAlmostEqual(stored.cell(7, c).value, sum(stored.cell(r, c).value for r in range(2, 6)), 2)
        self.assertEqual(ws.auto_filter.ref, "A1:R5")
        self.assertEqual(ws.freeze_panes, "D2")

    def test_the_invoice_wise_sheet_is_unchanged(self):
        detail = _sheet_rows(self.cached["Invoice Wise Ageing"])
        self.assertEqual(len(detail), 1 + len(_ROWS))
        self.assertEqual(detail[0][:5], ["Customer Name", "Customer Group", "Customer Account", "Location Name",
                                         "Accounts Incharge"])


class WithoutIncharge(unittest.TestCase):
    def test_the_incharge_column_is_only_there_when_the_ageing_has_it(self):
        wb = openpyxl.load_workbook(_build(_ageing().drop(columns=["Accounts Incharge"])), data_only=True)
        head = [c.value for c in wb["Customer Wise Ageing"][1]]
        self.assertNotIn("Accounts Incharge", head)
        self.assertEqual(head[:4], ["Customer Name", "Customer Group", "Customer Account", "Sales Person Name"])
        self.assertEqual(wb["Customer Wise Ageing"]["G2"].value, 2800.0)               # Net Outstanding of the biggest


class OtherWays(unittest.TestCase):
    def test_a_part_of_a_split_workbook_has_the_whole_figures_as_numbers_or_no_sheet(self):
        df = _ageing()
        wb = openpyxl.load_workbook(_build(df.iloc[:3].reset_index(drop=True), customer_sheet="values", summary_df=df))
        self.assertEqual(wb["Invoice Wise Ageing"].max_row, 4)                      # only its own rows
        self.assertEqual(wb["Customer Wise Ageing"]["H2"].value, 2800.0)               # a number, not a formula
        self.assertEqual(wb["Customer Wise Ageing"]["J2"].value, 3500.75)              # the customer's whole outstanding
        later = _build(df.iloc[3:].reset_index(drop=True), customer_sheet="none")
        self.assertEqual(openpyxl.load_workbook(later).sheetnames, ["Invoice Wise Ageing"])

    def test_an_ageing_without_the_customer_columns_has_no_sheet(self):
        df = pd.DataFrame({"Customer Name": ["A"], processor.COL_INV_NO: ["I1"],
                           processor.COL_INV_DATE: [dt.datetime(2026, 1, 1)], "Amount": [5.0]})
        self.assertFalse(summary.is_possible(df))
        self.assertEqual(openpyxl.load_workbook(_build(df)).sheetnames, ["Invoice Wise Ageing"])

    def test_nothing_to_write_means_no_empty_sheet(self):
        df = _ageing()
        df["Transaction No / Receipt No"] = ""
        self.assertEqual(openpyxl.load_workbook(_build(df)).sheetnames, ["Invoice Wise Ageing"])


if __name__ == "__main__":
    unittest.main()



class CustomerGroupTests(unittest.TestCase):
    def test_the_group_goes_right_after_the_customer_name_and_is_blank_when_there_is_none(self):
        df = with_customer_group(erp_frame(_COLUMNS, _ROWS), {"1001": "Acme Group"})
        columns = list(df.columns)
        self.assertEqual(columns[columns.index("Customer Name") + 1], "Customer Group")
        self.assertEqual(df["Customer Group"].tolist()[:5], ["Acme Group"] * 4 + [""])
        self.assertEqual(list(with_customer_group(df, {}).columns).count("Customer Group"), 1)   # never twice

    def test_the_gst_report_job_adds_it_to_the_ageing_it_writes(self):
        from app.services.gst_invoice_adder import report_job
        out = Path(tempfile.mkdtemp()) / "built.xlsx"
        built = report_job.build_report(
            str(out), "x.xlsx", ageing=lambda: erp_frame(_COLUMNS, _ROWS), gst_map=lambda: {},
            customer_groups=lambda: {"1001": "Acme Group"})
        wb = openpyxl.load_workbook(out, data_only=True)
        self.assertEqual(wb.sheetnames, ["Invoice Wise Ageing", "Customer Wise Ageing"])
        self.assertEqual([c.value for c in wb["Invoice Wise Ageing"][1]][:3], ["Customer Name", "Customer Group", "Customer Account"])
        self.assertEqual(wb["Invoice Wise Ageing"]["B2"].value, "Acme Group")
        self.assertEqual(wb["Customer Wise Ageing"]["B2"].value, "Acme Group")
        self.assertIn("Customer Group", built.df.columns)
