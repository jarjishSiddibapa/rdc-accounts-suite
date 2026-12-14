"""The multi-bank run (runner.py) with a fake ERP and made-up statements: the Dashboard, the bank summaries, the
statement sheets and the zip. No real bank data is used anywhere in these tests."""

from __future__ import annotations

import datetime as dt
import tempfile
import unittest
import zipfile
from pathlib import Path

import openpyxl

from app.jobs import JobUserError
from app.services.bank_reco import analysis as analysis_mod, banks as banks_mod, engine, runner
from app.services.bank_reco import statements as stm

CUTOFF = dt.date(2026, 11, 30)


def _d(day):
    return dt.datetime(2026, 11, day)


class FakeErp:
    def __init__(self, cfg, stop, cancel_event=None):
        self.stop = stop

    def connect(self):
        return object()

    def release(self, conn):
        pass

    def close(self):
        pass

    def check(self):
        pass

    def fetch(self, conn, sql_text, binds, what="the ERP"):
        return [
            {"BANK_ACCOUNT_ID": 1, "BANK_ACCOUNT_NUM": "ACC-ONE-0001", "BANK_ACCOUNT_NAME": "One", "BANK_NAME": "Bank One",
             "END_DATE": None, "CONCATENATED_SEGMENTS": "01.0001.000.00.120104.000.000"},
            {"BANK_ACCOUNT_ID": 2, "BANK_ACCOUNT_NUM": "ACC-TWO-0002", "BANK_ACCOUNT_NAME": "Two", "BANK_NAME": "Bank Two",
             "END_DATE": None, "CONCATENATED_SEGMENTS": "01.0001.000.00.120108.000.000"},
        ]


def fake_gather(erp, prog, account, cutoff, from_date=None, statement=None, account_row=None, last_event=None):
    """What engine.gather returns for the made-up ERP of the tests (see the scenario in the test)."""
    pay = lambda n, day, amt: {"C_AP_PAYMENT_NUMBER": n, "C_AP_PAYMENT_DATE": _d(day), "C_AP_GL_DATE": _d(day),
                               "C_AP_AMOUNT": amt, "C_AP_SUPPLIER_NAME": "Supplier"}
    rec = lambda n, day, amt: {"C_AR_RECEIPT_NUMBER": n, "C_AR_REMIT_DATE": _d(day), "C_AR_GL_DATE": _d(day),
                               "C_AR_AMOUNT": amt, "C_AR_CUSTOMER_NAME": "Customer"}
    kept = {"negotiable": [pay("PAY-900001", 5, 20000.0), pay("PAY-900002", 25, 7000.0)],
            "remitted": [rec("RC/123456", 2, 50000.0), rec("RC/654321", 28, 9000.0)],
            "journals": [], "transfers": [], "errors": [], "lone_reversals": 0,
            "settled": {"payments": [], "receipts": [], "journals": []}}
    data = {"recon_pay": [], "cleared_rec": []}
    head = dict(period="Nov-26", start=dt.datetime(2026, 11, 1), from_date=from_date, as_of=cutoff,
                period_end=dt.datetime(2026, 11, 30), bank_id=1, bank="Bank", branch="Branch", name="Account",
                num=account, curr="INR", account="01.0001.000.00.120104.000.000", gl=1032000.0)
    analysis = None
    if statement is not None:
        items = analysis_mod.erp_items(kept, data, [])
        analysis = analysis_mod.analyse(statement, items, head["gl"])
        analysis["items"] = items
    return {"head": head, "kept": kept, "data": data, "removed": [], "from_date": from_date, "prog": prog,
            "statement": statement, "analysis": analysis, "t_start": 0.0, "account": account}


STATEMENT = """Date,Narration,Debit,Credit,Balance
02/11/2026,NEFT CR 123456 CUSTOMER A,,"50,000.00","1,050,000.00"
05/11/2026,CHQ PAID PAYEE,"20,000.00",,"1,030,000.00"
10/11/2026,INTEREST CREDITED,,"INR 3,000.00","1,033,000.00"
12/11/2026,BANK CHARGES,500.00,,"1,032,500.00"
"""


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self._erp, self._gather, self._last = engine.Erp, engine.gather, engine.read_last_event
        engine.Erp, engine.gather, engine.read_last_event = FakeErp, fake_gather, lambda erp, cutoff: 4242
        self.addCleanup(lambda: (setattr(engine, "Erp", self._erp), setattr(engine, "gather", self._gather),
                                 setattr(engine, "read_last_event", self._last)))
        self.stmt = self.dir / "one.csv"
        self.stmt.write_text(STATEMENT, encoding="utf-8")
        self.banks = [
            {"id": 1, "name": "Bank One", "gl_code": "120104", "erp_account": "", "layout": stm.GENERIC},
            {"id": 2, "name": "Bank Two", "gl_code": "120108", "erp_account": "", "layout": stm.GENERIC},
            {"id": 3, "name": "Wallet", "gl_code": "", "erp_account": "", "layout": stm.GENERIC},
        ]

    def run_it(self, banks, statements):
        return runner.run_banks(None, banks, statements, CUTOFF, self.dir / "out")

    def test_one_bank_with_its_statement(self):
        res = self.run_it(self.banks[:1], {1: {"path": self.stmt, "name": "one.csv"}})
        f = res["banks"][0]["figures"]
        # F and G are the ERP's own figures: every item open in the ERP, also the two the bank has already cleared
        self.assertEqual((f["erp"], f["negotiable"], f["remitted"]), (1032000.0, 27000.0, 59000.0))
        self.assertEqual((f["bank_receipts"], f["bank_payments"]), (3000.0, 500.0))
        # 1,032,000 + 27,000 + 3,000 - 59,000 - 500; the 30,000 left is the cleared receipt 50,000 - cleared cheque 20,000
        self.assertEqual((f["closing"], f["statement"], f["control"]), (1002500.0, 1032500.0, 30000.0))
        self.assertTrue(res["banks"][0]["control"]["ok"])  # every statement line is still accounted for
        self.assertTrue(any("2 items still open in the ERP are already cleared" in w and "30,000.00" in w
                            for w in res["banks"][0]["warnings"]))
        self.assertEqual(res["banks"][0]["unmatched"][0][1:], (2, 27000.0))
        # one bank: its own workbook is the download, with the Dashboard as its first sheet
        self.assertTrue(res["download_filename"].endswith(".xlsx"))
        wb = openpyxl.load_workbook(res["output_path"])
        self.assertEqual(wb.sheetnames[:2], ["Dashboard", "Bank summary"])
        self.assertIn("Statement lines", wb.sheetnames)
        self.assertIn("In bank not in ERP", wb.sheetnames)
        ws = wb["Dashboard"]
        self.assertEqual(ws["B2"].value, "Bank Name")
        self.assertEqual(ws["B3"].value, "Bank One")
        self.assertEqual(ws["J3"].value, "=E3+F3+H3-G3-I3")
        self.assertEqual(ws["L3"].value, "=K3-J3")
        self.assertIsInstance(ws["D3"].value, dt.datetime)  # a real date, never text

    def test_the_bank_summary_adds_up_the_other_sheets_with_formulas(self):
        res = self.run_it(self.banks[:1], {1: {"path": self.stmt, "name": "one.csv"}})
        ws = openpyxl.load_workbook(res["output_path"])["Bank summary"]
        held = openpyxl.load_workbook(res["output_path"], data_only=True)["Bank summary"]
        rows = {ws.cell(r, 1).value: r for r in range(1, ws.max_row + 1)}

        def figure(label, column=2):
            return ws.cell(rows[label], column).value, held.cell(rows[label], column).value

        formula, value = figure("Total credits")
        self.assertIn("SUM('Statement lines'!$F$4:$F$7)", formula)
        self.assertEqual(value, 53000)
        formula, value = figure("Receipts Remitted (open in the ERP)")
        self.assertIn("SUM('Received, not credited by bank'!$I$6:$I$7)", formula)
        self.assertEqual(value, 59000)
        formula, value = figure("Receipts In Bank not in ERP")
        self.assertIn('"Receipt in bank not in ERP"', formula)
        self.assertEqual(value, 3000)
        formula, value = figure("Credits (money in)", column=4)           # cleared in bank, still open in the ERP
        self.assertIn('"Open in ERP: cleared by the bank"', formula)
        self.assertEqual(value, 50000)

    def test_statement_lines_are_all_tagged(self):
        res = self.run_it(self.banks[:1], {1: {"path": self.stmt, "name": "one.csv"}})
        wb = openpyxl.load_workbook(res["output_path"])
        rows = list(wb["Statement lines"].iter_rows(min_row=4, values_only=True))
        tags = [r[7] for r in rows if r[0]]
        self.assertEqual(tags, ["Matched to ERP", "Matched to ERP", "Receipt in bank not in ERP",
                                "Payment in bank not in ERP"])

    def test_company_wide_run_gives_a_zip_with_every_bank_and_the_dashboard(self):
        res = self.run_it(self.banks, {1: {"path": self.stmt, "name": "one.csv"}})
        names = [f["name"] for f in res["files"]]
        self.assertEqual(sum(1 for f in res["files"] if f["kind"] == "bank"), 2)  # the wallet has no ERP account
        self.assertTrue(res["download_filename"].endswith(".zip"))
        with zipfile.ZipFile(res["output_path"]) as z:
            self.assertEqual(sorted(z.namelist()), sorted(n for n in names if not n.endswith(".zip")))
        wallet = res["banks"][2]
        self.assertIsNone(wallet["figures"])
        self.assertIn("not linked", wallet["note"].lower())
        # every bank workbook has the same Dashboard rows
        for f in res["files"]:
            if f["kind"] == "bank":
                ws = openpyxl.load_workbook(f["path"])["Dashboard"]
                self.assertEqual([ws.cell(r, 2).value for r in (3, 4, 5)], ["Bank One", "Bank Two", "Wallet"])

    def test_the_company_wide_workbook_lists_every_open_item_and_ties_to_the_dashboard(self):
        res = self.run_it(self.banks, {1: {"path": self.stmt, "name": "one.csv"}})
        company = next(f for f in res["files"] if f["kind"] == "company")
        self.assertEqual(company["name"], res["company_filename"])
        self.assertIn("Company-wide - 3 banks", company["name"])
        with zipfile.ZipFile(res["output_path"]) as z:
            self.assertIn(company["name"], z.namelist())
        self.assertEqual(set(res["details"]), {"1", "2"})  # the wallet has no ERP side
        wb = openpyxl.load_workbook(company["path"])
        self.assertEqual(wb.sheetnames, ["Dashboard", "Bank status", "Chq issued not clear", "Receipts remitted",
                                         "Receipts in bank not in ERP", "Payments in bank not in ERP", "Bank summaries"])
        figures = {b["name"]: b["figures"] for b in res["banks"] if b["figures"]}
        for sheet, key, amount_col in (("Chq issued not clear", "negotiable", 7), ("Receipts remitted", "remitted", 7),
                                       ("Receipts in bank not in ERP", "bank_receipts", 5),
                                       ("Payments in bank not in ERP", "bank_payments", 5)):
            rows = [r for r in wb[sheet].iter_rows(min_row=5, values_only=True) if r[0]]
            for name, f in figures.items():
                items = [r[amount_col] for r in rows if r[0] == name]
                self.assertAlmostEqual(round(sum(items), 2), round(f[key] or 0.0, 2), msg=f"{sheet} / {name}")
        # the bank's own items are listed one by one (the statement's unmatched credit is there)
        bank_in = [r for r in wb["Receipts in bank not in ERP"].iter_rows(min_row=5, values_only=True)
                   if r[0] == "Bank One"]
        self.assertTrue(bank_in and bank_in[0][3])
        # an item open in the ERP that the bank has cleared is listed, with the day the bank cleared it
        cheques = {r[4]: r for r in wb["Chq issued not clear"].iter_rows(min_row=5, values_only=True)
                   if r[0] == "Bank One"}
        self.assertEqual(wb["Chq issued not clear"].cell(4, 9).value, "Cleared in bank on")
        self.assertEqual(cheques["PAY-900001"][8], dt.datetime(2026, 11, 5))
        self.assertIsNone(cheques["PAY-900002"][8])

    def test_a_bank_without_a_statement_has_only_the_erp_side(self):
        res = self.run_it(self.banks[:2], {1: {"path": self.stmt, "name": "one.csv"}})
        two = res["banks"][1]["figures"]
        self.assertEqual((two["erp"], two["negotiable"] + 0, two["remitted"]), (1032000.0, 27000.0, 59000.0))
        self.assertIsNone(two["bank_receipts"])
        self.assertIsNone(two["statement"])
        self.assertIsNone(two["control"])

    def test_a_typed_closing_balance_stands_in_for_a_missing_statement(self):
        banks = [dict(self.banks[0]), {**self.banks[1], "manual_closing": 1_050_000.0}]
        res = self.run_it(banks, {})
        f = res["banks"][1]["figures"]  # Bank Two: ERP 1,032,000 + 27,000 - 59,000 = 1,000,000
        self.assertEqual((f["closing"], f["statement"], f["control"]), (1000000.0, 1050000.0, 50000.0))
        self.assertIsNone(f["bank_receipts"])
        self.assertEqual(res["banks"][1]["manual_closing"], 1050000.0)
        self.assertIn("typed in", res["banks"][1]["status"])
        self.assertTrue(any("Control total is 50,000.00" in w for w in res["banks"][1]["warnings"]))
        self.assertIsNone(res["banks"][0]["figures"]["statement"])  # no typed figure, no statement: nothing to compare
        ws = openpyxl.load_workbook(next(x["path"] for x in res["files"] if x["bank"] == "Bank Two"))["Dashboard"]
        self.assertEqual((ws["K4"].value, ws["L4"].value), (1050000.0, "=K4-J4"))

    def test_the_statement_wins_over_a_typed_closing_balance(self):
        res = self.run_it([{**self.banks[0], "manual_closing": 1.0}], {1: {"path": self.stmt, "name": "one.csv"}})
        self.assertEqual(res["banks"][0]["figures"]["statement"], 1032500.0)
        self.assertTrue(any("statement's closing balance is used" in w for w in res["banks"][0]["warnings"]))

    def test_a_typed_closing_balance_shows_for_a_bank_not_linked_to_the_erp(self):
        res = self.run_it([{**self.banks[2], "manual_closing": 777.5}], {})
        self.assertEqual(res["banks"][0]["statement_closing"], 777.5)

    def test_the_cutoff_cuts_the_statement_and_takes_the_closing_of_that_day(self):
        late = self.dir / "late.csv"
        late.write_text(STATEMENT + "03/12/2026,AFTER THE CUTOFF,,\"9,999.00\",\"1,042,499.00\"\n", encoding="utf-8")
        res = self.run_it(self.banks[:1], {1: {"path": late, "name": "late.csv"}})
        self.assertEqual(res["banks"][0]["figures"]["statement"], 1032500.0)
        self.assertTrue(any("after the cut-off" in w for w in res["banks"][0]["warnings"]))

    def test_an_unreadable_statement_is_a_warning_not_a_failure(self):
        bad = self.dir / "bad.csv"
        bad.write_text("nothing,useful\n1,2\n", encoding="utf-8")
        res = self.run_it(self.banks[:1], {1: {"path": bad, "name": "bad.csv"}})
        self.assertTrue(any("could not be read" in w for w in res["banks"][0]["warnings"]))
        self.assertIsNone(res["banks"][0]["figures"]["statement"])

    def test_the_standalone_dashboard_workbook(self):
        res = self.run_it(self.banks, {1: {"path": self.stmt, "name": "one.csv"}})
        dash = next(f for f in res["files"] if f["kind"] == "dashboard")
        wb = openpyxl.load_workbook(dash["path"])
        self.assertEqual(wb.sheetnames, ["Dashboard", "Bank summaries"])

    def test_banks_run_side_by_side_keep_their_order_and_a_failed_bank_does_not_stop_the_others(self):
        import threading
        import time
        seen, lock = [], threading.Lock()
        running = {"now": 0, "most": 0}

        def gather(erp, prog, account, cutoff, from_date=None, statement=None, account_row=None, last_event=None):
            with lock:
                running["now"] += 1
                running["most"] = max(running["most"], running["now"])
            try:
                seen.append(last_event.result())
                time.sleep(0.15 if account.endswith("0001") else 0.05)  # the first bank finishes last
                if account.endswith("0002"):
                    raise runner.JobUserError("No single GL period was found.")
                return fake_gather(erp, prog, account, cutoff, from_date, statement, account_row)
            finally:
                with lock:
                    running["now"] -= 1

        engine.gather = gather
        out = self.run_it(self.banks[:2], {1: {"path": self.stmt, "name": "one.csv"}})
        self.assertEqual([b["name"] for b in out["banks"]], ["Bank One", "Bank Two"])
        self.assertEqual(out["banks"][0]["status"], "Reconciled with the statement")
        self.assertEqual((out["banks"][1]["status"], out["banks"][1]["note"]), ("Failed", "No single GL period was found."))
        self.assertEqual(seen, [4242, 4242])  # the latest ERP event is read once and shared
        self.assertEqual(running["most"], 2)  # the two banks ran at the same time
        self.assertEqual([f["kind"] for f in out["files"]], ["bank", "dashboard", "company"])

    def test_nothing_chosen_and_a_wrong_period_are_refused(self):
        with self.assertRaises(JobUserError):
            self.run_it([], {})
        with self.assertRaises(JobUserError):
            runner.run_banks(None, self.banks[:1], {}, CUTOFF, self.dir / "o", from_date=dt.date(2026, 12, 1))


class FiguresTest(unittest.TestCase):
    def test_dashboard_formula(self):
        f = analysis_mod.figures(100.0, 10.0, 4.0, 3.0, 2.0, 107.0)
        self.assertEqual(f["closing"], 107.0)  # 100 + 10 + 3 - 4 - 2
        self.assertEqual(f["control"], 0.0)


class BankListTest(unittest.TestCase):
    def test_the_dashboard_banks_are_the_active_ones_to_seed(self):
        names = [b[0] for b in banks_mod.DASHBOARD_BANKS]
        self.assertIn("HDFC CC", names)
        self.assertEqual(len(names), len(set(names)))


if __name__ == "__main__":
    unittest.main()
