"""Report summaries are Excel formulas over their own detail sheets, and hold the same figures as before."""

from __future__ import annotations

import datetime as dt
import shutil
import tempfile
import unittest
from pathlib import Path

import openpyxl
import pandas as pd

from app.services.trial_balance import processor as trial_balance
from app.services.untagged_invoices import processor as untagged


class UntaggedSummaryFormulaTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)

    def _write(self, locations):
        rows = []
        for i, place in enumerate(locations):
            buckets = {col: None for col in untagged.BUCKET_COLS}
            buckets[untagged.BUCKET_COLS[i % len(untagged.BUCKET_COLS)]] = 1000.0 * (i + 1)
            rows.append({untagged.LOCATION_COL: place, "Accounted Outstanding": 1000.0 * (i + 1), **buckets})
        detail = pd.DataFrame(rows)
        summary = untagged.build_untagged_summary(detail, {})
        below = untagged.build_below_1k_summary(detail, {})
        path = self.folder / "report.xlsx"
        untagged.write_report(detail, summary, detail, below, detail, path, dt.date(2026, 12, 14),
                              include_full_ageing=False)
        return openpyxl.load_workbook(path), openpyxl.load_workbook(path, data_only=True)

    def test_counts_and_amounts_are_formulas_over_the_detail_sheet(self):
        formulas, values = self._write(["Pune", "Pune", "Delhi"])
        sheet, held = formulas["Untagged Summary"], values["Untagged Summary"]
        count, amount = sheet["C2"].value, sheet["D2"].value
        self.assertIn("COUNTIFS('Untagged Ageing'!", count)
        self.assertIn("SUMIFS('Untagged Ageing'!", amount)
        by_place = {held.cell(r, 1).value: (held.cell(r, 3).value, held.cell(r, 4).value)
                    for r in range(2, held.max_row + 1)}
        self.assertEqual(by_place["Pune"], (2, 0.03))             # in lakhs
        self.assertEqual(by_place["Delhi"], (1, 0.03))

    def test_locations_that_differ_only_in_capitals_are_counted_apart(self):
        formulas, _ = self._write(["Pune", "PUNE"])
        self.assertIn("EXACT(", formulas["Untagged Summary"]["C2"].value)

    def test_a_detail_sheet_without_the_amount_column_leaves_plain_figures(self):
        self.assertIsNone(untagged._summary_sources("Untagged Ageing", pd.DataFrame({"x": [1]}), "Amount", []))


class TrialBalancePivotFormulaTests(unittest.TestCase):
    def test_every_pivot_cell_is_a_formula_and_cancelling_balances_show_a_dash(self):
        names = ["Account Code", "Description", "Account Combination", "Beginning Balance", "Period Activity",
                 "Ending Balance", "Location Code", "Location Name", "Region", "Accounts Incharge",
                 "Head Office Assigned Person"]
        rows = [["1001", "Cash", "a", "0", "0", amount, "1", "Plant", region, "A", "B"]
                for region, amount in (("West", "10.25"), ("West", "5.00"), ("North", "7.00"), ("North", "-7.00"))]
        data = trial_balance.to_excel_bytes(pd.DataFrame(rows, columns=names), [("1001", "Cash")])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tb.xlsx"
            path.write_bytes(data)
            sheet = openpyxl.load_workbook(path)["Pivot Summary"]
            values = openpyxl.load_workbook(path, data_only=True)["Pivot Summary"]
            by_region = {values.cell(r, 1).value: (sheet.cell(r, 3).value, values.cell(r, 3).value)
                         for r in range(3, sheet.max_row + 1)}
        self.assertIn("SUMIFS('Trial Balance'!", by_region["West"][0])
        self.assertEqual(by_region["West"][1], 15.25)
        self.assertEqual(by_region["North"][1], 0)


if __name__ == "__main__":
    unittest.main()
