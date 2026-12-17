"""Ultrafine IOCL Reco.

Every card number, vehicle, place and name here is made up, in the layout of IOCL's statement.
"""

import csv
import datetime as dt
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import openpyxl
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.jobs import JobUserError
from app.routers import iocl_reco as router
from app.services.iocl_reco import mappings, report, statement
from app.services.iocl_reco.models import IoclRecoCard

HEADINGS = ["SNo.", "Merchant Name", "State", "Location", "Customer ID/Card PAN", "Vehicle No. (Card)", "Txn ID",
            "Txn Date", "Txn Type", "Txn Mode", "Txn Mode Value", "Currency", "Amount", "Balance", "Status"]
CARD_A, CARD_B, CARD_C = "7000000000000001", "7000000000000002", "7000000000000003"


def row(number, card, txn_type, amount, balance, day, **extra):
    values = {"SNo.": number, "Merchant Name": "DEMO PUMP", "State": "DEMO STATE", "Location": "DEMO HIGHWAY",
              "Customer ID/Card PAN": f"'{card}", "Vehicle No. (Card)": f"DEMO{card[-4:]}", "Txn ID": f"900{number}",
              "Txn Date": f"{day:02d}/11/2026 10:00:00'", "Txn Type": txn_type, "Txn Mode": "CARD",
              "Txn Mode Value": f"'{card}", "Currency": "CCMS", "Amount": amount, "Balance": balance, "Status": "PT"}
    values.update(extra)
    return [values[name] for name in HEADINGS]


def standard_rows():
    """Newest first. Opening 1000; sale 100 -> 900; recharge 500 -> 1400; sale 250.50 -> 1149.50; sale 49.50 -> 1100."""
    return [
        row(1, CARD_C, "Sale", 49.5, 1100, 20),
        row(2, CARD_B, "Sale", 250.5, 1149.5, 12),
        row(3, CARD_A, "Recharge", 500, 1400, 8),
        row(4, CARD_A, "Sale", 100, 900, 2),
    ]


CARDS = {
    CARD_A: {"card_no": CARD_A, "location": "Northtown", "vendor_name": "Alpha Carriers", "vehicle_type": "Mixer",
             "vehicle_no": "", "as_of": ""},
    CARD_B: {"card_no": CARD_B, "location": "northtown", "vendor_name": "Beta Movers", "vehicle_type": "Tipper",
             "vehicle_no": "", "as_of": ""},
    CARD_C: {"card_no": CARD_C, "location": "Eastport", "vendor_name": "Alpha Carriers", "vehicle_type": "Mixer",
             "vehicle_no": "", "as_of": ""},
}


class Scratch(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)

    def write(self, rows, preamble=(), name="statement.csv"):
        path = self.folder / name
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerows(list(preamble) + [HEADINGS] + rows)
        return path


class ReadingTheStatement(Scratch):
    def test_sales_only_and_balances_from_the_running_balance(self):
        data = statement.read(self.write(standard_rows()), "statement.csv")
        self.assertEqual([r["Amount"] for r in data.sales], [49.5, 250.5, 100.0])
        self.assertEqual((data.opening, data.closing, data.total), (1000.0, 1100.0, 400.0))
        self.assertEqual((data.period_from, data.period_to), (dt.date(2026, 11, 2), dt.date(2026, 11, 20)))
        self.assertEqual(data.warnings, [])
        self.assertEqual(data.sales[0]["Customer ID/Card PAN"], CARD_C)          # IOCL's apostrophe is taken off
        self.assertEqual(data.sales[0]["Txn Date"], dt.datetime(2026, 11, 20, 10, 0))

    def test_balances_agreeing_with_iocls_own_totals_are_marked_checked(self):
        summary = [["Customer ID/Card PAN", "Sale", " CCMS Recharge", "CCMS Sale Auth", "CCMS Sale Complete",
                    "Recharge Reverse"], ["'1000000001", "400", "500", "", "", ""]]
        data = statement.read(self.write(standard_rows(), preamble=summary), "statement.csv")
        self.assertEqual((data.balance_check, data.money_in, data.money_out, data.warnings), ("iocl", 500.0, 400.0, []))
        summary[1][2] = "900"
        data = statement.read(self.write(standard_rows(), preamble=summary), "statement.csv")
        self.assertEqual(data.balance_check, "")
        self.assertIn("Check the balances", data.warnings[0])

    def test_without_a_summary_the_rows_themselves_are_the_check(self):
        self.assertEqual(statement.read(self.write(standard_rows()), "statement.csv").balance_check, "rows")

    def test_rows_listed_out_of_order_do_not_move_the_balances(self):
        rows = standard_rows()
        for order in ((1, 0, 2, 3), (0, 1, 3, 2), (3, 0, 2, 1)):
            data = statement.read(self.write([rows[i] for i in order]), "statement.csv")
            self.assertEqual((data.opening, data.closing, data.warnings), (1000.0, 1100.0, []), order)

    def test_an_oldest_first_file_gives_the_same_balances(self):
        data = statement.read(self.write(standard_rows()[::-1]), "statement.csv")
        self.assertEqual((data.opening, data.closing), (1000.0, 1100.0))

    def test_the_period_and_the_customer_come_from_the_lines_on_top(self):
        data = statement.read(self.write(standard_rows(), preamble=[
            ["Customer ID : 1000000001"], ["Period : 01/11/2026 To 30/11/2026"]]), "statement.csv")
        self.assertEqual((data.period_from, data.period_to), (dt.date(2026, 11, 1), dt.date(2026, 11, 30)))
        self.assertEqual(data.customer_id, "1000000001")

    def test_a_card_number_damaged_by_excel_is_taken_from_the_txn_mode_value(self):
        rows = standard_rows()
        rows[0][HEADINGS.index("Customer ID/Card PAN")] = "7.0E+15"
        data = statement.read(self.write(rows), "statement.csv")
        self.assertEqual(data.sales[0]["Customer ID/Card PAN"], CARD_C)
        self.assertIn("damaged card number", data.warnings[0])

    def test_a_sale_with_no_usable_card_number_is_refused(self):
        rows = standard_rows()
        rows[0][HEADINGS.index("Customer ID/Card PAN")] = "7.0E+15"
        rows[0][HEADINGS.index("Txn Mode Value")] = "7.0E+15"
        with self.assertRaisesRegex(JobUserError, "has no card number"):
            statement.read(self.write(rows), "statement.csv")

    def test_left_out_rows_are_pointed_out(self):
        rows = [r for r in standard_rows() if r[HEADINGS.index("Txn Type")] == "Sale"]
        data = statement.read(self.write(rows), "statement.csv")
        self.assertIn("does not have every transaction", data.warnings[0])
        self.assertEqual(data.balance_check, "")

    def test_another_file_is_refused_in_plain_words(self):
        path = self.folder / "other.csv"
        path.write_text("Location,Vendor Name,Amount\nX,Y,1\n", encoding="utf-8")
        with self.assertRaisesRegex(JobUserError, "does not look like the IOCL statement"):
            statement.read(path, "other.csv")

    def test_a_file_without_sales_is_refused(self):
        with self.assertRaisesRegex(JobUserError, "no Sale rows"):
            statement.read(self.write([row(1, CARD_A, "Recharge", 5, 5, 1)]), "statement.csv")


class TheWorkbook(Scratch):
    def build(self, cards=CARDS, rows=None):
        data = statement.read(self.write(rows or standard_rows()), "statement.csv")
        path = self.folder / "reco.xlsx"
        return data, report.build(data, cards, path), path

    def test_totals_by_location_and_vendor(self):
        _, built, _ = self.build()
        self.assertEqual(built["total"], 400.0)
        self.assertEqual([(p["location"], p["total"], [(v["vendor"], v["amount"]) for v in p["vendors"]])
                          for p in built["tree"]],
                         [("Eastport", 49.5, [("Alpha Carriers", 49.5)]),
                          ("Northtown", 350.5, [("Alpha Carriers", 100.0), ("Beta Movers", 250.5)])])

    def test_summary_has_formulas_balances_and_empty_books_figures(self):
        _, _, path = self.build()
        formulas = openpyxl.load_workbook(path)
        values = openpyxl.load_workbook(path, data_only=True)
        self.assertEqual(formulas.sheetnames, ["Summary", "Pivot", "Data"])
        summary, shown = formulas["Summary"], values["Summary"]
        self.assertEqual((summary["C3"].value, summary["C4"].value), (1000, 1100))
        self.assertEqual((summary["D3"].value, summary["D4"].value), (None, None))
        self.assertEqual(summary["E3"].value, '=IF(D3="","",C3-D3)')
        amounts = [c for c in (summary.cell(r, 4).value for r in range(7, summary.max_row + 1)) if c is not None]
        self.assertTrue(all(str(a).startswith("=") for a in amounts))
        self.assertIn("SUMIFS", amounts[0])
        self.assertEqual(shown.cell(summary.max_row, 3).value, "TOTAL")
        self.assertEqual(shown.cell(summary.max_row, 4).value, 400)

    def test_data_sheet_is_the_sales_with_three_columns_added(self):
        _, _, path = self.build()
        data = openpyxl.load_workbook(path)["Data"]
        self.assertEqual([c.value for c in data[1]], HEADINGS + ["Vendor Name", "Location", "Vehicle Type"])
        self.assertEqual(data.max_row, 4)
        self.assertEqual([c.value for c in data[2]][-3:], ["Alpha Carriers", "Eastport", "Mixer"])
        self.assertIsInstance(data.cell(2, HEADINGS.index("Txn Date") + 1).value, dt.datetime)
        self.assertEqual(data.cell(2, HEADINGS.index("Customer ID/Card PAN") + 1).value, CARD_C)

    def test_there_is_a_real_pivot_table(self):
        _, _, path = self.build()
        with zipfile.ZipFile(path) as parts:
            names = parts.namelist()
            table = parts.read("xl/pivotTables/pivotTable1.xml").decode()
        self.assertIn("xl/pivotCache/pivotCacheDefinition1.xml", names)
        self.assertIn('name="Sum of Amount"', table)
        openpyxl.load_workbook(path)                                  # and the file still reads back

    def test_text_from_the_statement_never_becomes_a_formula(self):
        rows = standard_rows()
        rows[0][HEADINGS.index("Merchant Name")] = "=HYPERLINK(1)"
        cards = {**CARDS, CARD_C: {**CARDS[CARD_C], "vendor_name": "=cmd", "location": "=calc"}}
        _, _, path = self.build(cards=cards, rows=rows)
        book = openpyxl.load_workbook(path)
        data = book["Data"]
        for column in (HEADINGS.index("Merchant Name") + 1, len(HEADINGS) + 1, len(HEADINGS) + 2):
            self.assertEqual(data.cell(2, column).data_type, "s")

    def test_cards_without_a_mapping_are_listed_and_can_be_left_unmapped(self):
        data, built, _ = self.build(cards={CARD_A: CARDS[CARD_A]})
        missing = report.unmapped_cards(data, {CARD_A: CARDS[CARD_A]})
        self.assertEqual([(c["card_no"], c["count"], c["amount"]) for c in missing],
                         [(CARD_B, 1, 250.5), (CARD_C, 1, 49.5)])
        self.assertEqual([p["location"] for p in built["tree"]], ["Northtown", "Unmapped"])
        self.assertEqual(built["total"], 400.0)


class Mappings(Scratch):
    def setUp(self):
        super().setUp()
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(bind=engine, tables=[IoclRecoCard.__table__])
        self.Session = sessionmaker(bind=engine, expire_on_commit=False)
        self.db = self.Session()
        self.addCleanup(engine.dispose)
        self.addCleanup(self.db.close)

    def working_file(self, name, entries):
        """A month's working file: the statement's columns, then Vendor Name, Location, Vehicle Type."""
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.append(["Location", "Customer ID/Card PAN", "Vehicle No. (Card)", "Txn ID", "Txn Date",
                      "Vendor Name", "Location", "Vehicle Type"])
        for i, (card, when, vendor, place) in enumerate(entries):
            sheet.append(["DEMO HIGHWAY", f"'{card}", "DEMO1", i, when, vendor, place, "Mixer"])
        path = self.folder / name
        book.save(path)
        return name, str(path)

    def test_the_latest_month_wins_and_the_pump_location_is_not_taken(self):
        files = [
            self.working_file("new.xlsx", [(CARD_A, dt.datetime(2026, 11, 3), "New Vendor", "Northtown")]),
            self.working_file("old.xlsx", [(CARD_A, dt.datetime(2026, 8, day), "Old Vendor", "Eastport")
                                           for day in (1, 2, 3)]),
        ]
        cards, without = mappings.read_working_files(files)
        self.assertEqual(without, [])
        self.assertEqual((cards[CARD_A]["vendor_name"], cards[CARD_A]["location"]), ("New Vendor", "Northtown"))

    def test_broken_lookups_are_skipped_and_a_file_without_mappings_is_named(self):
        files = [self.working_file("broken.xlsx", [(CARD_A, dt.datetime(2026, 9, 1), "#REF!", "#N/A")])]
        self.assertEqual(mappings.read_working_files(files), ({}, ["broken.xlsx"]))

    def test_import_never_replaces_newer_data_with_older(self):
        newer = {"location": "Northtown", "vendor_name": "New Vendor", "vehicle_type": "Mixer", "vehicle_no": "",
                 "as_of": dt.date(2026, 11, 3)}
        older = {**newer, "vendor_name": "Old Vendor", "as_of": dt.date(2026, 8, 3)}
        self.assertEqual(mappings.apply_import(self.db, {CARD_A: newer})["added"], [CARD_A])
        result = mappings.apply_import(self.db, {CARD_A: older})
        self.assertEqual((result["changed"], result["kept_newer"]), ([], [CARD_A]))
        self.assertEqual(mappings.load(self.db)[CARD_A]["vendor_name"], "New Vendor")
        self.assertEqual(mappings.apply_import(self.db, {CARD_A: newer})["unchanged"], 1)

    def test_an_edit_is_saved_deleted_and_can_be_added_again(self):
        values = {"location": "  Northtown ", "vendor_name": "Alpha   Carriers"}
        mappings.save(self.db, CARD_A, values)
        self.assertEqual(mappings.load(self.db)[CARD_A]["vendor_name"], "Alpha Carriers")
        self.assertTrue(mappings.delete(self.db, CARD_A))
        self.assertNotIn(CARD_A, mappings.load(self.db))
        mappings.save(self.db, CARD_A, values)
        self.assertIn(CARD_A, mappings.load(self.db))

    def test_the_export_imports_back_the_same(self):
        mappings.save(self.db, CARD_A, {"location": "Northtown", "vendor_name": "=Odd Name", "vehicle_type": "Mixer",
                                        "vehicle_no": "DEMO1"}, dt.date(2026, 11, 3))
        path = self.folder / "export.xlsx"
        mappings.export(self.db, path)
        cards, without = mappings.read_working_files([("export.xlsx", str(path))])
        self.assertEqual(without, [])
        self.assertEqual(cards[CARD_A], {"location": "Northtown", "vendor_name": "=Odd Name", "vehicle_type": "Mixer",
                                         "vehicle_no": "DEMO1", "as_of": dt.date(2026, 11, 3)})

    def test_the_job_asks_for_mappings_first_and_then_builds(self):
        folder = self.folder / ("a" * 32)
        folder.mkdir()
        shutil.copy(self.write(standard_rows()), folder / "statement.csv")
        (folder / "upload.json").write_text(json.dumps({"name": "statement.csv", "stored": "statement.csv"}),
                                            encoding="utf-8")
        with mock.patch.object(router, "SessionLocal", self.Session):
            first = router._run_job(str(folder))
            self.assertFalse(first["built"])
            self.assertEqual(len(first["unmapped"]), 3)
            self.assertFalse((folder / "reco.xlsx").exists())
            for card, values in CARDS.items():
                mappings.save(self.db, card, values)
            second = router._run_job(str(folder))
        self.assertTrue(second["built"])
        self.assertEqual(second["unmapped"], [])
        self.assertEqual(second["download_name"], "IOCL Working November 2026.xlsx")
        self.assertTrue((folder / "reco.xlsx").is_file())
        json.dumps(second)                                            # the job queue stores it as JSON


if __name__ == "__main__":
    unittest.main()
