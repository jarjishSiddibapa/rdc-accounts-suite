"""v1 Bank Reco (port of manish-sir-reco's reco.py).

Every row here is made up; no real bank, supplier or customer data is used. The ERP is not touched.
"""

import datetime as dt
import re
import shutil
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from openpyxl import load_workbook

from app.jobs import JobCancelled
from app.services.bank_reco_v1 import engine, rules, workbook
from app.services.bank_reco_v1 import sql as q

D = dt.datetime


def _pay(no, amount, status, **extra):
    row = {"C_AP_PAYMENT_NUMBER": no, "C_AP_GL_DATE": D(2026, 11, 3), "C_AP_PAYMENT_DATE": D(2026, 11, 3),
           "C_AP_SUPPLIER_NAME": "SAMPLE SUPPLIER", "C_AP_PAYMENT_METHOD": "Check", "C_AP_CURRENCY": "INR",
           "C_AP_TRANS_AMOUNT": amount, "C_AP_AMOUNT": amount, "ERP_STATUS_CODE": status, "ERP_STATUS": status.title(),
           "NOW_STATUS": "Negotiable"}
    row.update(extra)
    return row


def _rec(no, amount, status, ar_status="CLEARED"):
    return {"C_AR_RECEIPT_NUMBER": no, "C_AR_GL_DATE": D(2026, 11, 5), "C_AR_REMIT_DATE": D(2026, 11, 5),
            "C_AR_CUSTOMER_NAME": "DEMO CUSTOMER", "C_AR_PAYMENT_METHOD": "Cheque", "C_AR_CURRENCY": "INR",
            "C_AR_TRANS_AMOUNT": amount, "C_AR_AMOUNT": amount, "C_AR_STATUS": ar_status,
            "ERP_STATUS_CODE": status, "ERP_STATUS": status.title()}


def _je(name, line, amount, when=D(2026, 11, 10)):
    return {"C_JE_JOURNAL_ENTRY_NAME": name, "C_JE_LINE_NUMBER": line, "C_JE_EFFECTIVE_DATE": when,
            "C_JE_POSTED_DATE": when, "C_JE_LINE_TYPE": "Debit" if amount > 0 else "Credit", "C_JE_CURRENCY": "INR",
            "C_JE_TRANS_AMOUNT": amount, "C_JE_AMOUNT": amount}


def _info(header, name, line, when=D(2026, 11, 10), **extra):
    info = {"JE_HEADER_ID": header, "REVERSED_JE_HEADER_ID": None, "JE_SOURCE": "Manual", "JE_CATEGORY": "Adjustment",
            "REVERSED_JE_NAME": None, "TRANSFER_INFO": None}
    info.update(extra)
    return (name, line, when), info


def _data():
    pay = [_pay("P1", 1000.0, "NEGOTIABLE"), _pay("P2", 0.0, "NEGOTIABLE"), _pay("P3", 250.5, "VOIDED"),
           _pay("P4", 99.0, "SETTLED"), _pay("P5", 10.0, "NEGOTIABLE", ADDED=True)]
    rec = [_rec("R1", 500.0, "REMITTED"), _rec("R2", 70.0, "REMITTED", ar_status="REVERSED"),
           _rec("R2", -70.0, "REVERSED"), _rec("R3", 30.0, "CLEARED")]
    je = [_je("Adjustment Nov", 1, 400.0), _je("Adjustment Nov", 2, -400.0),
          _je('Reverses "Adjustment Nov" 3491367', 1, -400.0, D(2026, 11, 12)),
          _je('Reverses "Adjustment Nov" 3491367', 2, 400.0, D(2026, 11, 12)),
          _je("Bank charges", 1, -15.0), _je("Fund transfer 77", 1, 2000.0), _je("Fund transfer 78", 1, 300.0)]
    info = dict([_info(1, "Adjustment Nov", 1), _info(1, "Adjustment Nov", 2),
                 _info(2, 'Reverses "Adjustment Nov" 3491367', 1, D(2026, 11, 12), REVERSED_JE_HEADER_ID=1),
                 _info(2, 'Reverses "Adjustment Nov" 3491367', 2, D(2026, 11, 12), REVERSED_JE_HEADER_ID=1),
                 _info(3, "Bank charges", 1),
                 _info(4, "Fund transfer 77", 1, TRANSFER_INFO="SETTLED|SETTLED|77"),
                 _info(5, "Fund transfer 78", 1, JE_SOURCE="Cash Management", JE_CATEGORY="Bank Transfers")])
    return {q.AP_ID: pay, rules.REC: rec, q.JE_ID: je, q.ERR_ID: []}, info


class Rules(unittest.TestCase):
    def test_each_rule_keeps_and_removes_what_the_script_does(self):
        data, info = _data()
        kept, removed = rules.apply_rules(data, info)
        self.assertEqual([r["C_AP_PAYMENT_NUMBER"] for r in kept["negotiable"]], ["P1", "P5"])
        self.assertEqual([r["C_AR_RECEIPT_NUMBER"] for r in kept["remitted"]], ["R1"])
        self.assertEqual([r["C_JE_JOURNAL_ENTRY_NAME"] for r in kept["journals"]], ["Bank charges"])
        self.assertEqual([(r["C_JE_JOURNAL_ENTRY_NAME"], r["TRANSFER_NO"]) for r in kept["transfers"]],
                         [("Fund transfer 78", None)])
        got = {(rule, what.split(" (")[0]): (n, amount) for rule, what, n, amount in removed}
        self.assertEqual(got[("3", "Payments with status Settled on the cut-off date")], (1, 99.0))
        self.assertEqual(got[("1", "Payments Negotiable with zero amount")], (1, 0.0))
        self.assertEqual(got[("1", "Payments Voided on the cut-off date")], (1, 250.5))
        self.assertEqual(got[("5", "Receipts reversed by the cut-off date, with their original remitted entry")], (2, 0.0))
        self.assertEqual(got[("4", "Receipts Cleared on the cut-off date, not reconciled")], (1, 30.0))
        self.assertEqual(got[("3", "Journal lines of CMS fund transfers")], (1, 2000.0))
        self.assertEqual(got[("2", "Reversal journal lines with the original lines they reverse")], (4, 0.0))
        self.assertEqual(kept["lone_reversals"], 0)

    def test_a_reversal_without_its_original_stays_with_a_note(self):
        lines = [dict(_je('Reverses "Gone journal" 12', 1, 50.0), JE_HEADER_ID=9, REVERSED_JE_HEADER_ID=None,
                      REVERSED_JE_NAME=None)]
        pairs, removed, kept_rev, _how = rules.rule2_pairs(lines)
        self.assertEqual((pairs, removed, kept_rev), (0, [], 1))
        self.assertIn("is not among the unreconciled lines", lines[0]["NOTE"])

    def test_reversed_name_handles_cut_names_and_dates(self):
        self.assertEqual(rules.reversed_name('Reverses "Purchase 12"01-JUN-12 16:30:18'), "Purchase 12")
        self.assertEqual(rules.reversed_name('Reverses "Purchase 12" 3491367'), "Purchase 12")
        self.assertEqual(rules.reversed_name('Reverses "Long name 31-Dec-2022-FEB-2022 19:03:24'), "Long name 31-Dec-20")
        self.assertIsNone(rules.reversed_name("Purchase 12"))

    def test_payment_status_on_the_cut_off_date(self):
        self.assertEqual(rules.pay_status_at(None)[0], "NOT ACCOUNTED")
        self.assertEqual(rules.pay_status_at("PAYMENT CANCELLED")[0], "VOIDED")
        self.assertEqual(rules.pay_status_at("PAYMENT CLEARING")[0], "CLEARED")
        self.assertEqual(rules.pay_status_at("PAYMENT UNCLEARING")[0], "NEGOTIABLE")
        self.assertEqual(rules.pay_status_at("PAYMENT CREATED")[0], "NEGOTIABLE")


class FastPayments(unittest.TestCase):
    def test_the_captured_payments_sql_is_rewritten_with_the_same_binds(self):
        captured = q.captured()[q.AP_ID]
        fast = q.fast_payments(captured)
        self.assertTrue(fast.startswith("-- RDC Bank Reco Application"))
        self.assertEqual(fast.count("application_id = 200") >= 2, True)
        names = ["P_BANK_ACCOUNT_ID", "C_AS_OF_DATE", "C_CASHBOOK_BEGIN_DATE", "C_BANK_CURR_DSP", "C_GL_CURRENCY_CODE",
                 "P_PERIOD_START"]
        binds = {k: 1 for k in names}
        self.assertEqual(q.used_binds(fast, binds), q.used_binds(captured, binds))
        # every column the report selects is still selected, in the same order
        select = lambda s: re.findall(r"^\s+\S.*?\s(C_AP_[A-Z_]+),?$", s, re.M)  # noqa: E731
        self.assertEqual(select(fast), select(captured))

    def test_a_different_statement_is_refused(self):
        with self.assertRaises(ValueError):
            q.fast_payments("SELECT 1 FROM DUAL")


class Workbook(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.head = {"num": "DEMO-0001", "name": "Demo current account", "bank": "Demo Bank", "branch": "Demo Branch",
                     "account": "001.000.0000", "period": "Nov-26", "start": D(2026, 11, 1),
                     "period_end": D(2026, 11, 30), "as_of": D(2026, 11, 30), "gl": -1234.5}

    def _write(self):
        data, info = _data()
        kept, removed = rules.apply_rules(data, info)
        data["recon_pay"] = [{"CHECK_NUMBER": "000123", "CHECK_DATE": D(2026, 11, 2), "VENDOR_NAME": "=SUM(A1)",
                              "PAYMENT_METHOD": "Check", "CURRENCY_CODE": "INR", "AMOUNT": 0.1, "ACCOUNTED_AMOUNT": 0.1,
                              "STATUS": "Reconciled", "CLEARED_DATE": D(2026, 11, 4), "STATEMENT_NUMBER": "S1",
                              "STATEMENT_DATE": D(2026, 11, 4), "STATEMENT_LINE": 3}] * 3
        data["cleared_rec"] = []
        path = self.dir / "out.xlsx"
        totals = workbook.write(path, self.head, kept, removed, data, -500.0,
                                [(workbook.S_SETUP, "Bank account", "P_ACCOUNT = 'DEMO-0001'", 1, "SELECT 1 FROM DUAL")])
        return path, totals

    def test_sheets_dates_numbers_and_totals(self):
        path, totals = self._write()
        wb = load_workbook(path)
        self.assertEqual(wb.sheetnames, [workbook.S_NEG, workbook.S_REC, workbook.S_JE, workbook.S_BT,
                                         workbook.S_RECON_P, workbook.S_CLEARED_R, workbook.S_SQL])
        ws = wb[workbook.S_NEG]
        self.assertEqual(ws["A5"].value, "Payment Number")
        self.assertEqual(ws["A6"].value, "P1")
        self.assertIsInstance(ws["B6"].value, dt.datetime)  # a real Excel date
        self.assertEqual(ws["B6"].number_format, workbook.DATE)
        self.assertEqual(ws["I6"].value, 1000)
        self.assertEqual(ws["A8"].value, "Total (2 lines)")
        self.assertEqual(ws["I8"].value, 1010)
        self.assertEqual(ws["L7"].value, "Not in the ERP report: reconciled or voided after the cut-off date")
        rp = wb[workbook.S_RECON_P]
        self.assertEqual(rp["B6"].value, "000123")  # text stays text
        self.assertEqual(rp["D6"].value, "=SUM(A1)")
        self.assertEqual(rp["D6"].data_type, "s")  # never a formula
        self.assertEqual(rp["H9"].value, float("%.16g" % sum([0.1] * 3)))  # the total as the script stores it
        # same totals arithmetic as the script
        self.assertEqual(totals["negotiable"], 1010.0)
        self.assertEqual(totals["received"], 500.0)
        self.assertEqual(totals["journals"], -15.0 + 300.0)
        self.assertEqual(totals["adjusted"], -500.0 + 500.0 - 1010.0 + 285.0)
        self.assertEqual(totals["difference"], -1234.5 - totals["adjusted"])

    def test_numbers_and_widths_are_stored_as_the_script_stores_them(self):
        path, _ = self._write()
        xml = zipfile.ZipFile(path).read("xl/worksheets/sheet1.xml").decode()
        self.assertIn("<v>1000</v>", xml)  # openpyxl's '%.16g': 1000, not 1000.0
        self.assertNotIn("<v>1000.0</v>", xml)
        self.assertRegex(xml, r'<col min="8" max="9" width="18" customWidth="1"/>')  # 18 exactly, no padding


class Closing(unittest.TestCase):
    def test_parse_closing(self):
        from app.routers.bank_reco_v1 import parse_closing

        self.assertEqual(parse_closing("-12345678.90"), -12345678.90)
        self.assertEqual(parse_closing("-1,23,45,678.90"), -12345678.90)
        self.assertEqual(parse_closing(" 1 234.50 "), 1234.5)
        self.assertEqual(parse_closing(12), 12.0)
        for bad in ("", "abc", "1.2.3", "1e5", "nan", "inf", None, True):
            with self.assertRaises(ValueError, msg=repr(bad)):
                parse_closing(bad)


class Routes(unittest.TestCase):
    def setUp(self):
        from app.models import User
        from app.routers import bank_reco_v1 as routes

        self.routes = routes
        self.user = User(id=7, email="a@rdc.in", password_hash="x", role="user")
        self.submit = mock.Mock(return_value="job-1")
        for name, replacement in (("submit_job", self.submit), ("current_tab_id", lambda: "tab-v1")):
            patcher = mock.patch.object(routes, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run(self, **body):
        body = {"account": "DEMO-0001", "cutoff": "2026-11-30", "closing": "-100.5", **body}
        return self.routes.run(self.routes.RunBody(**body), self.user)

    def test_registered_under_its_app_key(self):
        from app import jobs, main, permissions

        self.assertIn("bank-reco-v1", permissions.APP_KEYS)
        self.assertEqual(permissions.APP_LABELS["bank-reco-v1"], "v1 Bank Reco")
        self.assertIs(main.bank_reco_v1.router, self.routes.router)
        self.assertIn("app.routers.bank_reco_v1:_run_job", jobs._ALLOWED_TASKS)
        self.assertEqual(jobs._RESOURCE_BY_TASK["app.routers.bank_reco_v1:_run_job"], "oracle-gst")
        paths = {getattr(r, "path", "") for r in self.routes.router.routes}
        for tail in ("/accounts", "/run", "/jobs/{job_id}", "/jobs/{job_id}/cancel", "/download/{job_id}"):
            self.assertIn("/api/tools/bank-reco-v1" + tail, paths)

    def test_run_submits_a_job_with_the_three_parameters(self):
        self.assertEqual(self._run(account="  DEMO-0001 ", closing="-1,00.50"), {"job_id": "job-1"})
        self.submit.assert_called_once_with(
            self.routes._run_job, "DEMO-0001", "2026-11-30", -100.5, owner_id=7, client_tab_id="tab-v1"
        )

    def test_account_lookup_has_a_shared_oracle_slot_and_tab_lease(self):
        from app import jobs

        self.assertIn(self.routes._ACCOUNTS_TASK, jobs._ALLOWED_TASKS)
        self.assertEqual(jobs._RESOURCE_BY_TASK[self.routes._ACCOUNTS_TASK], "oracle-gst")
        self.assertEqual(self.routes.accounts(self.user), {"job_id": "job-1"})
        self.submit.assert_called_once_with(self.routes._accounts_job, owner_id=7, client_tab_id="tab-v1")

    def test_submission_requires_a_tab(self):
        with mock.patch.object(self.routes, "current_tab_id", return_value=None):
            with self.assertRaises(HTTPException) as err:
                self._run()
        self.assertEqual(err.exception.status_code, 400)
        self.submit.assert_not_called()

    def test_bad_parameters_are_refused_with_a_plain_message(self):
        future = (dt.date.today() + dt.timedelta(days=1)).isoformat()
        for body, text in (({"account": " "}, "Choose the bank account."),
                           ({"account": "X" * 81}, "too long"),
                           ({"cutoff": "30-11-2026"}, "Choose the cut-off date."),
                           ({"cutoff": future}, "cannot be after today"),
                           ({"closing": "abc"}, "closing balance as a number")):
            with self.assertRaises(HTTPException, msg=str(body)) as ctx:
                self._run(**body)
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertIn(text, ctx.exception.detail)
        self.submit.assert_not_called()

    def test_download_only_serves_the_reco_folder(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "x.xlsx").write_bytes(b"x")
        job = {"status": "done", "result": {"output_path": str(outside / "x.xlsx")}}
        with mock.patch.object(self.routes, "get_job", return_value=job):
            with self.assertRaises(HTTPException) as ctx:
                self.routes.download("job-1", self.user)
        self.assertEqual(ctx.exception.status_code, 404)
        with mock.patch.object(self.routes, "get_job", return_value={"status": "running", "result": None}):
            with self.assertRaises(HTTPException) as ctx:
                self.routes.download("job-1", self.user)
        self.assertEqual(ctx.exception.status_code, 409)


class JobScope(unittest.TestCase):
    def test_status_and_cancellation_are_scoped_to_owner_tab_and_task(self):
        from sqlalchemy import MetaData, Text, create_engine
        from sqlalchemy.dialects.mysql import LONGTEXT
        from sqlalchemy.orm import sessionmaker

        from app import jobs
        from app.models import BackgroundJob
        from app.routers import bank_reco_v1 as routes

        database = create_engine("sqlite://")
        self.addCleanup(database.dispose)
        table = BackgroundJob.__table__.to_metadata(MetaData())
        for column in table.columns:
            if isinstance(column.type, LONGTEXT):
                column.type = Text()
        table.create(database)
        with mock.patch.object(jobs, "SessionLocal", sessionmaker(bind=database)):
            job_id = jobs.submit_job(
                routes._run_job, "DEMO-0001", "2026-11-30", 100, owner_id=7, client_tab_id="tab-v1"
            )
            for tab, owner, task in (
                (None, 7, routes._RECO_TASK),
                ("other-tab", 7, routes._RECO_TASK),
                ("tab-v1", 8, routes._RECO_TASK),
                ("tab-v1", 7, routes._ACCOUNTS_TASK),
                ("tab-v1", 7, None),
            ):
                with self.subTest(tab=tab, owner=owner, task=task):
                    with mock.patch.object(jobs, "current_tab_id", return_value=tab):
                        self.assertIsNone(jobs.get_job(job_id, owner_id=owner, tab_task=task))
                        self.assertIsNone(jobs.cancel_job(job_id, owner_id=owner, tab_task=task))
            with mock.patch.object(jobs, "current_tab_id", return_value="tab-v1"):
                self.assertEqual(jobs.get_job(job_id, owner_id=7, tab_task=routes._RECO_TASK)["phase"], "Queued")
                self.assertEqual(jobs.cancel_job(job_id, owner_id=7, tab_task=routes._RECO_TASK)["status"], "cancelled")


class ProgressEstimate(unittest.TestCase):
    def test_time_left_runs_the_report_queries_side_by_side(self):
        prog = engine.Progress(None, threading.Event(), None)
        total = prog.remaining(prog.t0)
        est = prog.est
        par = max(est[s] for s in engine.PARALLEL)
        chain = max(est[q.AP_ID], est["pay_extra"]) + est["status_payments"]
        self.assertAlmostEqual(total, est["setup"] + max(par, chain) + est["rules"] + est["workbook"])
        prog.start("setup")
        prog.finish("setup")
        self.assertLess(prog.remaining(), total)

    def test_progress_never_goes_back_and_stays_below_done(self):
        seen = []
        prog = engine.Progress(lambda f, p: seen.append((f, p)), threading.Event(), None)
        prog.start("setup")
        for _ in range(3):
            prog.report()
        fracs = [f for f, _p in seen]
        self.assertEqual(fracs, sorted(fracs))
        self.assertTrue(all(0 <= f <= 0.99 for f in fracs))
        self.assertIn("left", seen[-1][1])

    def test_a_cancel_seen_by_the_progress_stops_the_run(self):
        stop = threading.Event()

        def cb(_f, _p):
            raise JobCancelled()

        engine.Progress(cb, stop, None).report()
        self.assertTrue(stop.is_set())

    def test_past_timings_are_used_for_the_estimate(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        path = folder / "t.json"
        path.write_text('{"receipts": 123}', encoding="utf-8")
        self.assertEqual(engine.Progress(None, threading.Event(), path).est["receipts"], 123.0)


if __name__ == "__main__":
    unittest.main()
