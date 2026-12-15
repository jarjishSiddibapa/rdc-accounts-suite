"""RDC Bank Reco Application (port of manish-sir-reco's reco.py).

Every row here is made up; no real bank, supplier or customer data is used. The ERP is not touched.
"""

import datetime as dt
import io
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
from app.services.bank_reco import banks as banks_mod, engine, rules, workbook
from app.services.bank_reco import sql as q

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
        kept, _removed = rules.apply_rules(data, info)
        data["recon_pay"] = [{"CHECK_NUMBER": "000123", "CHECK_DATE": D(2026, 11, 2), "VENDOR_NAME": "=SUM(A1)",
                              "PAYMENT_METHOD": "Check", "CURRENCY_CODE": "INR", "AMOUNT": 0.1, "ACCOUNTED_AMOUNT": 0.1,
                              "STATUS": "Reconciled", "CLEARED_DATE": D(2026, 11, 4), "STATEMENT_NUMBER": "S1",
                              "STATEMENT_DATE": D(2026, 11, 4), "STATEMENT_LINE": 3}] * 3
        data["cleared_rec"] = []
        path = self.dir / "out.xlsx"
        totals = workbook.write(path, self.head, kept, data, -500.0)
        return path, totals

    def test_sheets_dates_numbers_and_totals(self):
        path, totals = self._write()
        wb = load_workbook(path)
        self.assertEqual(wb.sheetnames, [workbook.S_NEG, workbook.S_REC, workbook.S_JE, workbook.S_BT,
                                         workbook.S_RECON_P, workbook.S_CLEARED_R])  # no SQL queries sheet
        ws = wb[workbook.S_NEG]
        self.assertEqual(ws["A5"].value, "Payment Number")
        self.assertEqual(ws["A6"].value, "P1")
        self.assertIsInstance(ws["B6"].value, dt.datetime)  # a real Excel date
        self.assertEqual(ws["B6"].number_format, workbook.DATE)
        self.assertEqual(ws["I6"].value, 1000)
        self.assertEqual(ws["A8"].value, "Total (2 lines)")
        self.assertEqual(ws["I8"].value, "=SUM(I6:I7)")  # a live total
        self.assertEqual(load_workbook(path, data_only=True)[workbook.S_NEG]["I8"].value, 1010)  # its saved result
        self.assertEqual(ws["L7"].value, "Not in the ERP report: reconciled or voided after the cut-off date")
        rp = wb[workbook.S_RECON_P]
        self.assertEqual(rp["B6"].value, "000123")  # text stays text
        self.assertEqual(rp["D6"].value, "=SUM(A1)")
        self.assertEqual(rp["D6"].data_type, "s")  # never a formula
        self.assertEqual(rp["H9"].value, "=SUM(H6:H8)")
        self.assertEqual(load_workbook(path, data_only=True)[workbook.S_RECON_P]["H9"].value,
                         float("%.16g" % sum([0.1] * 3)))  # the saved result: the script's total
        # same totals arithmetic as the script
        self.assertEqual(totals["negotiable"], 1010.0)
        self.assertEqual(totals["received"], 500.0)
        self.assertEqual(totals["journals"], -15.0 + 300.0)
        self.assertEqual(totals["adjusted"], -500.0 + 500.0 - 1010.0 + 285.0)
        self.assertEqual(totals["difference"], -1234.5 - totals["adjusted"])

    def test_a_from_date_is_named_on_every_sheet_and_without_one_the_header_is_the_scripts(self):
        path, _ = self._write()
        wb = load_workbook(path)
        for name in wb.sheetnames:
            self.assertEqual(wb[name]["A3"].value,
                             "Period: Nov-26 (01-Nov-2026 to 30-Nov-2026)   Cut-off date: 30-Nov-2026", name)
        self.assertIn("dated from the period start to the cut-off date", wb[workbook.S_RECON_P]["A1"].value)
        self.head["from_date"] = D(2026, 11, 10)
        path, _ = self._write()
        wb = load_workbook(path)
        for name in wb.sheetnames:
            self.assertEqual(wb[name]["A3"].value,
                             "Period: Nov-26 (01-Nov-2026 to 30-Nov-2026)   Cut-off date: 30-Nov-2026   "
                             "From date: 10-Nov-2026", name)
        self.assertIn("dated from 10-Nov-2026 to the cut-off date", wb[workbook.S_RECON_P]["A1"].value)
        self.assertIn("dated from 10-Nov-2026 to the cut-off date", wb[workbook.S_CLEARED_R]["A1"].value)

    def test_output_file_name_with_and_without_a_from_date(self):
        self.assertEqual(engine.output_filename("A/1", D(2026, 11, 30)),
                         "RDC GL Reconciliation - A_1 - cut-off 30-Nov-2026.xlsx")
        self.assertEqual(engine.output_filename("A/1", D(2026, 11, 30), D(2026, 11, 10)),
                         "RDC GL Reconciliation - A_1 - from 10-Nov-2026 to cut-off 30-Nov-2026.xlsx")

    def test_numbers_are_stored_as_the_script_stores_them_and_widths_are_fitted(self):
        path, _ = self._write()
        xml = zipfile.ZipFile(path).read("xl/worksheets/sheet1.xml").decode()
        self.assertIn("<v>1000</v>", xml)  # openpyxl's '%.16g': 1000, not 1000.0
        self.assertNotIn("<v>1000.0</v>", xml)
        self.assertRegex(xml, r'<col min="8" max="8" width="[0-9.]+" customWidth="1" bestFit="1"/>')


class Routes(unittest.TestCase):
    def setUp(self):
        import asyncio

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from app.database import Base
        from app.models import User
        from app.routers import bank_reco as routes
        from app.services.bank_reco.models import BankRecoBank, BankRecoStatement, BankRecoStatementLine

        self.asyncio, self.routes = asyncio, routes
        self.user = User(id=7, email="a@rdc.in", password_hash="x", role="user")
        self.admin = User(id=1, email="boss@rdc.in", password_hash="x", role="admin")
        from sqlalchemy.pool import StaticPool

        eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(eng, tables=[User.__table__, BankRecoBank.__table__, BankRecoStatement.__table__,
                                              BankRecoStatementLine.__table__])
        self.db = sessionmaker(bind=eng, expire_on_commit=False)()
        self.user.first_name, self.user.last_name = "Asha", "Rao"
        self.db.add_all([self.user, self.admin])
        self.db.commit()
        self.addCleanup(self.db.close)
        self.in_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.in_dir, True)
        self.jobs = []
        for patcher in (mock.patch.object(routes, "submit_job", lambda fn, *a, owner_id: self.jobs.append((fn, a, owner_id))
                                          or "job-1"),
                        mock.patch.object(routes, "_IN_DIR", self.in_dir)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _form(self, **fields):
        data = {"cutoff": "2026-11-30", **fields}

        class Req:
            async def form(self_inner):
                return data

        return Req()

    def _run(self, **fields):
        return self.asyncio.run(self.routes.run(self._form(**fields), self.user, self.db))

    def test_registered_under_its_app_key(self):
        from app import jobs, main, permissions

        self.assertIn("bank-reco", permissions.APP_KEYS)
        self.assertEqual(permissions.APP_LABELS["bank-reco"], "RDC Bank Reco Application")
        self.assertIs(main.bank_reco.router, self.routes.router)
        self.assertIn("app.routers.bank_reco:_run_job", jobs._ALLOWED_TASKS)
        self.assertEqual(jobs._RESOURCE_BY_TASK["app.routers.bank_reco:_run_job"], "oracle-gst")
        paths = {getattr(r, "path", "") for r in self.routes.router.routes}
        for tail in ("/accounts", "/banks", "/banks/{bank_id}", "/banks/add-erp", "/erp-banks", "/banks/{bank_id}/statements",
                     "/statements/coverage", "/statements/{upload_id}", "/run", "/dashboard/last", "/dashboard/last/download",
                     "/dashboards", "/dashboards/{dashboard_id}", "/dashboards/{dashboard_id}/download",
                     "/jobs/{job_id}", "/jobs/{job_id}/cancel", "/download/{job_id}"):
            self.assertIn("/api/tools/bank-reco" + tail, paths)

    def test_only_the_dashboard_banks_are_active_and_the_rest_can_be_added_inactive(self):
        listed = self.routes.list_banks(False, self.user, self.db)
        self.assertEqual([b["name"] for b in listed["banks"]], [b[0] for b in banks_mod.DASHBOARD_BANKS])
        self.assertFalse(listed["can_manage"])
        added = self.routes.add_bank(self.routes.BankBody(name="Some Other Bank", gl_code="999999", is_active=False),
                                     self.admin, self.db)
        self.assertFalse(added["is_active"])
        self.assertNotIn("Some Other Bank", [b["name"] for b in self.routes.list_banks(False, self.user, self.db)["banks"]])
        everything = self.routes.list_banks(True, self.admin, self.db)
        self.assertIn("Some Other Bank", [b["name"] for b in everything["banks"]])
        self.assertTrue(everything["can_manage"])
        # a non-admin cannot see the inactive ones even when asking for all
        self.assertNotIn("Some Other Bank", [b["name"] for b in self.routes.list_banks(True, self.user, self.db)["banks"]])

    def test_adding_erp_banks_can_switch_them_on_at_once(self):
        class FakeErp:
            def __init__(self, *a, **k): pass
            def connect(self): return None
            def fetch(self, *a, **k):
                seg = lambda gl: f"01.000.000.000.{gl}.0000.000"
                return [{"BANK_ACCOUNT_ID": 1, "BANK_ACCOUNT_NUM": "AC-1", "BANK_ACCOUNT_NAME": "", "BANK_NAME": "Kotak Test Bank",
                         "END_DATE": None, "CONCATENATED_SEGMENTS": seg("777001")},
                        {"BANK_ACCOUNT_ID": 2, "BANK_ACCOUNT_NUM": "AC-2", "BANK_ACCOUNT_NAME": "", "BANK_NAME": "Canara Test Bank",
                         "END_DATE": None, "CONCATENATED_SEGMENTS": seg("777002")}]
            def close(self): pass
        original = self.routes.engine.Erp
        self.routes.engine.Erp = FakeErp
        try:
            listed = self.routes.erp_banks(self.admin, self.db)["accounts"]
            self.assertEqual({r["gl_code"] for r in listed}, {"777001", "777002"})
            on = self.routes.add_erp_banks(self.routes.AddErpBody(gl_codes=["777001"], activate=True), self.admin, self.db)
            off = self.routes.add_erp_banks(self.routes.AddErpBody(gl_codes=["777002"]), self.admin, self.db)
        finally:
            self.routes.engine.Erp = original
        self.assertEqual(on["added"], ["Kotak Test Bank"])
        self.assertEqual(off["added"], ["Canara Test Bank"])
        active = {b["name"]: b["is_active"] for b in self.routes.list_banks(True, self.admin, self.db)["banks"]}
        self.assertTrue(active["Kotak Test Bank"])
        self.assertFalse(active["Canara Test Bank"])  # the old behaviour stays the default

    def test_edit_activate_deactivate_and_refuse_bad_banks(self):
        first = self.routes.list_banks(False, self.user, self.db)["banks"][0]
        body = self.routes.BankBody(name=first["name"], gl_code=first["gl_code"], layout=first["layout"], is_active=False)
        self.assertFalse(self.routes.edit_bank(first["id"], body, self.admin, self.db)["is_active"])
        self.assertNotIn(first["name"], [b["name"] for b in self.routes.list_banks(False, self.user, self.db)["banks"]])
        body.is_active = True
        self.assertTrue(self.routes.edit_bank(first["id"], body, self.admin, self.db)["is_active"])
        for bad, text in ((dict(name=" "), "Enter the bank's name"), (dict(name="X", layout="nope"), "layout"),
                          (dict(name="X", gl_code="1 2;3"), "GL code"),
                          (dict(name=first["name"]), "already a bank called")):
            with self.assertRaises(HTTPException, msg=str(bad)) as ctx:
                self.routes.add_bank(self.routes.BankBody(**bad), self.admin, self.db)
            self.assertIn(text, ctx.exception.detail)
        with self.assertRaises(HTTPException) as ctx:
            self.routes.edit_bank(9999, body, self.admin, self.db)
        self.assertEqual(ctx.exception.status_code, 404)

    def test_managing_banks_is_for_admins(self):
        from app.auth import require_admin

        with self.assertRaises(HTTPException) as ctx:
            require_admin(self.user)
        self.assertEqual(ctx.exception.status_code, 403)
        for route in self.routes.router.routes:
            if getattr(route, "path", "").endswith(("/banks", "/banks/{bank_id}", "/banks/add-erp", "/erp-banks")) \
                    and set(route.methods) & {"POST", "PUT"} or getattr(route, "path", "").endswith("/erp-banks"):
                deps = [d.call for d in route.dependant.dependencies]
                self.assertIn(require_admin, deps, route.path)

    def test_company_wide_run_takes_every_active_bank_in_dashboard_order(self):
        self.assertEqual(self._run(), {"job_id": "job-1"})
        fn, args, owner = self.jobs[0]
        self.assertIs(fn, self.routes._run_job)
        cutoff, from_date, banks, who = args
        self.assertEqual((cutoff, from_date, owner, who), ("2026-11-30", None, 7, 7))
        self.assertEqual([b["name"] for b in banks], [b[0] for b in banks_mod.DASHBOARD_BANKS])
        self.assertEqual(banks[0]["gl_code"], "120104")

    def test_a_closing_balance_can_be_typed_for_a_bank(self):
        banks = self.routes.list_banks(False, self.user, self.db)["banks"]
        a, b = banks[0], banks[1]
        self._run(**{f"closing_{a['id']}": "₹ 12,34,567.50", f"closing_{b['id']}": "  "})
        sent = {x["id"]: x["manual_closing"] for x in self.jobs[-1][1][2]}
        self.assertEqual((sent[a["id"]], sent[b["id"]]), (1234567.5, None))
        for bad in ("abc", "nan", "1e99"):
            with self.assertRaises(HTTPException, msg=bad) as ctx:
                self._run(**{f"closing_{a['id']}": bad})
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertIn(a["name"], ctx.exception.detail)

    def test_the_last_dashboard_is_kept_shown_and_downloadable(self):
        import datetime as dt

        from app.services.bank_reco import dashboard_store
        from app.services.bank_reco.models import BankRecoDashboard, BankRecoDashboardDetail

        BankRecoDashboard.__table__.create(self.db.get_bind(), checkfirst=True)
        BankRecoDashboardDetail.__table__.create(self.db.get_bind(), checkfirst=True)
        self.assertIsNone(self.routes.last_dashboard(self.user, self.db)["dashboard"])
        with self.assertRaises(HTTPException) as ctx:
            self.routes.last_dashboard_download(self.user, self.db)
        self.assertEqual(ctx.exception.status_code, 404)
        row = {"id": 1, "name": "Bank One", "gl_code": "120104", "note": "", "statement_closing": None,
               "figures": {"erp": 10.0, "negotiable": 1.0, "remitted": 2.0, "bank_receipts": None, "bank_payments": None,
                           "closing": 9.0, "statement": 9.0, "control": 0.0}}
        row["statement"] = {"file": "s.csv", "layout": "generic", "first": "2026-11-02", "last": "2026-11-12", "opening": 1.0,
                            "closing": 9.0, "credits": 8.0, "debits": 0.0, "proves": True, "proof_difference": 0.0, "lines": 3}
        row["control"] = None
        items = {"1": {"cheques": [["2026-11-20", "Payment", "CHQ 1", "A Supplier", "Payments", 1.0]],
                       "remitted": [["2026-11-28", "Receipt", "R-9", "A Customer", "Receipts", 2.0]],
                       "bank_in": [], "bank_out": []}}
        dashboard_store.save(self.db, dt.date(2026, 10, 31), None, [row], 7, items)
        self.assertTrue(self.routes.last_dashboard(self.user, self.db)["dashboard"]["has_company"])
        dashboard_store.save(self.db, dt.date(2026, 11, 30), None, [row], 7)  # one saved without its items
        self.assertFalse(self.routes.last_dashboard(self.user, self.db)["dashboard"]["has_company"])
        with self.assertRaises(HTTPException) as ctx:
            self.routes.last_company_download(self.user, self.db)
        self.assertIn("Run the reconciliation again", ctx.exception.detail)
        for k in range(12):  # every run is kept: a later one never replaces or prunes an earlier one
            dashboard_store.save(self.db, dt.date(2026, 11, 30), dt.date(2026, 11, 1), [row], 1, items)
        self.assertEqual(self.db.query(BankRecoDashboard).count(), 14)
        self.assertEqual(self.db.query(BankRecoDashboardDetail).count(), 13)
        listed = self.routes.list_dashboards(self.user, self.db)["dashboards"]
        self.assertEqual(len(listed), 14)
        self.assertEqual(listed[-1]["cutoff"], "2026-10-31")  # the first run is still there
        self.assertNotIn("banks", listed[0])
        first = self.routes.one_dashboard(listed[-1]["id"], self.user, self.db)["dashboard"]
        self.assertEqual((first["cutoff"], first["banks"][0]["name"]), ("2026-10-31", "Bank One"))
        company = self.routes.last_company_download(self.user, self.db)
        self.addCleanup(lambda: Path(company.path).unlink(missing_ok=True))
        self.assertEqual(company.filename, "RDC Bank Reco - Company-wide - 1 bank - cut-off 30-Nov-2026.xlsx")
        import openpyxl

        cwb = openpyxl.load_workbook(company.path)
        self.assertEqual(cwb.sheetnames[:2], ["Dashboard", "Bank status"])
        chq = [r for r in cwb["Chq issued not clear"].iter_rows(min_row=5, values_only=True) if r[0]]
        self.assertEqual(chq[0][:2], ("Bank One", "120104"))
        self.assertIsInstance(chq[0][2], dt.datetime)
        self.assertEqual((chq[0][4], chq[0][7]), ("CHQ 1", 1.0))
        self.assertEqual(chq[1][0], "Total Bank One (1 item)")
        got = self.routes.last_dashboard(self.user, self.db)["dashboard"]
        self.assertEqual((got["cutoff"], got["from_date"], got["created_by_name"]), ("2026-11-30", "2026-11-01", "boss@rdc.in"))
        self.assertEqual(got["banks"][0]["figures"]["control"], 0.0)
        resp = self.routes.last_dashboard_download(self.user, self.db)
        self.addCleanup(lambda: Path(resp.path).unlink(missing_ok=True))
        self.assertTrue(resp.filename.endswith("30-Nov-2026.xlsx"))
        import openpyxl

        ws = openpyxl.load_workbook(resp.path)["Dashboard"]
        self.assertEqual((ws["B3"].value, ws["E3"].value, ws["K3"].value), ("Bank One", 10.0, 9.0))
        self.assertIsInstance(ws["D3"].value, dt.datetime)

    def test_every_run_takes_every_active_bank_whatever_the_form_asks(self):
        every = [b["name"] for b in self.routes.list_banks(False, self.user, self.db)["banks"] if b["is_active"]]
        banks = self.routes.list_banks(False, self.user, self.db)["banks"]
        for fields in (dict(scope="one", bank_ids=str(banks[1]["id"])), dict(scope="selected", bank_ids="abc"), {}):
            self._run(**fields)
            self.assertEqual([b["name"] for b in self.jobs[-1][1][2]], every, fields)

    def test_a_kept_run_offers_each_banks_workbook_the_company_wide_one_and_the_zip(self):
        import datetime as dt

        from app.services.bank_reco import dashboard_store
        from app.services.bank_reco.models import BankRecoDashboard, BankRecoDashboardDetail
        BankRecoDashboard.__table__.create(self.db.get_bind(), checkfirst=True)
        BankRecoDashboardDetail.__table__.create(self.db.get_bind(), checkfirst=True)
        runs, scratch = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, runs, True)
        self.addCleanup(shutil.rmtree, scratch, True)
        patcher = mock.patch.object(dashboard_store, "RUNS_DIR", runs)
        patcher.start()
        self.addCleanup(patcher.stop)
        files = []
        for i, (kind, bank, bank_id) in enumerate((("bank", "Bank One", 1), ("bank", "Bank Two", 2),
                                                   ("company", "", None), ("dashboard", "", None), ("zip", "", None))):
            p = scratch / f"f{i}.{'zip' if kind == 'zip' else 'xlsx'}"
            p.write_bytes(f"{kind} {bank}".strip().encode())
            files.append({"name": f"{kind} {bank}".strip() + p.suffix, "path": str(p), "kind": kind, "bank": bank,
                          "bank_id": bank_id})
        did = dashboard_store.save(self.db, dt.date(2026, 12, 9), dt.date(2026, 12, 1), [], 7, {}, files)
        for p in scratch.iterdir():  # the scratch copies go after a day: the kept ones stay
            p.unlink()
        got = self.routes.one_dashboard(did, self.user, self.db)["dashboard"]
        self.assertEqual([(f["kind"], f["bank_id"]) for f in got["files"]],
                         [("bank", 1), ("bank", 2), ("company", None), ("dashboard", None), ("zip", None)])
        for which, body, name in (("bank-2", b"bank Bank Two", "bank Bank Two.xlsx"), ("company", b"company", "company.xlsx"),
                                  ("zip", b"zip", "zip.zip")):
            resp = self.routes.dashboard_download(did, which, self.user, self.db)
            self.assertEqual((Path(resp.path).read_bytes(), resp.filename), (body, name), which)
        with self.assertRaises(HTTPException) as ctx:
            self.routes.dashboard_download(did, "bank-99", self.user, self.db)
        self.assertEqual(ctx.exception.status_code, 404)
        with self.assertRaises(HTTPException) as ctx:
            self.routes.one_dashboard(did + 1, self.user, self.db)
        self.assertEqual(ctx.exception.status_code, 404)

    def test_an_inactive_bank_is_left_out_of_a_company_wide_run(self):
        first = self.routes.list_banks(False, self.user, self.db)["banks"][0]
        self.routes.edit_bank(first["id"], self.routes.BankBody(name=first["name"], gl_code=first["gl_code"],
                                                                layout=first["layout"], is_active=False), self.admin, self.db)
        self._run()
        self.assertNotIn(first["name"], [b["name"] for b in self.jobs[-1][1][2]])

    def test_a_statement_sent_with_the_run_is_stored_not_only_used_once(self):
        from starlette.datastructures import UploadFile

        bank = next(b for b in self.routes.list_banks(False, self.user, self.db)["banks"] if b["name"] == "BOB")
        csv = b"Date,Narration,Debit,Credit,Balance\n02/11/2026,NEFT CR 123456,,500.00,1500.00\n"
        upload = UploadFile(io.BytesIO(csv), filename="my statement.csv")
        self._run(**{f"statement_{bank['id']}": upload})
        held = self.routes.bank_statements(bank["id"], self.user, self.db)
        self.assertEqual([u["filename"] for u in held["uploads"]], ["my statement.csv"])
        self.assertEqual(held["coverage"]["lines"], 1)
        # a wrong kind of file is refused before anything is queued
        before = len(self.jobs)
        bad = UploadFile(io.BytesIO(b"x"), filename="statement.pdf")
        with self.assertRaises(HTTPException) as ctx:
            self._run(**{f"statement_{bank['id']}": bad})
        self.assertIn("not a supported", ctx.exception.detail)
        self.assertEqual(len(self.jobs), before)

    def test_a_statement_can_be_uploaded_any_time_and_is_kept(self):
        from starlette.datastructures import UploadFile

        bank = next(b for b in self.routes.list_banks(False, self.user, self.db)["banks"] if b["name"] == "BOB")
        csv = (b"Date,Narration,Debit,Credit,Balance\n02/11/2026,NEFT CR 123456,,500.00,1500.00\n"
               b"03/12/2026,CHQ,200.00,,1300.00\n")
        out = self.asyncio.run(self.routes.upload_statement(bank["id"], UploadFile(io.BytesIO(csv), filename="s.csv"),
                                                            self.user, self.db))
        self.assertEqual(out["upload"]["lines"], 2)
        self.assertEqual(out["coverage"]["first"], "2026-11-02")
        self.assertEqual(out["coverage"]["last"], "2026-12-03")
        self.assertEqual(out["coverage"]["closing"], 1300.0)
        # the period of a report sees only its own lines; the later one stays stored
        cov = self.routes.statement_coverage("2026-11-30", None, self.user, self.db)
        self.assertEqual(cov["period"][str(bank["id"])]["lines"], 1)
        self.assertEqual(cov["total"][str(bank["id"])]["lines"], 2)
        with self.assertRaises(HTTPException) as ctx:
            self.asyncio.run(self.routes.upload_statement(bank["id"], UploadFile(io.BytesIO(b"nothing,useful\n1,2\n"),
                                                                                  filename="bad.csv"), self.user, self.db))
        self.assertEqual(ctx.exception.status_code, 400)
        with self.assertRaises(HTTPException) as ctx:
            self.asyncio.run(self.routes.upload_statement(9999, UploadFile(io.BytesIO(csv), filename="s.csv"),
                                                          self.user, self.db))
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(self.routes.delete_statement(out["upload"]["id"], self.admin, self.db)["bank_id"], bank["id"])
        self.assertEqual(self.routes.bank_statements(bank["id"], self.user, self.db)["coverage"], None)
        from app.auth import require_admin

        for route in self.routes.router.routes:
            if getattr(route, "path", "").endswith("/statements/{upload_id}"):
                self.assertIn(require_admin, [d.call for d in route.dependant.dependencies])

    def test_the_job_reads_the_stored_lines_of_the_period_and_runs_the_banks(self):
        from app.services.bank_reco import statement_store, statements as stm

        bank = next(b for b in self.routes.list_banks(False, self.user, self.db)["banks"] if b["name"] == "BOB")
        st = stm.Statement(stm.GENERIC)
        st.lines = [stm.Line(1, dt.date(2026, 11, 2), "A", "", 0.0, 500.0, 1500.0),
                    stm.Line(2, dt.date(2026, 12, 3), "B", "", 200.0, 0.0, 1300.0)]
        st.opening, st.closing = 1000.0, 1300.0
        statement_store.store(self.db, bank["id"], st, "s.csv", 1)
        with mock.patch.object(self.routes.runner, "run_banks", return_value={}) as run_banks, \
                mock.patch.object(self.routes, "SessionLocal", lambda: self.db), \
                mock.patch.object(self.routes, "_OUT_DIR", self.in_dir / "out"):
            self.routes._run_job("2026-11-30", "2026-11-01", [{"id": bank["id"], "layout": "generic"}, {"id": 99999}])
        args, kwargs = run_banks.call_args
        stmts = args[2]
        self.assertEqual(list(stmts), [bank["id"]])  # a bank with nothing stored has no statement
        self.assertEqual([x.date for x in stmts[bank["id"]]["statement"].lines], [dt.date(2026, 11, 2)])
        self.assertEqual(args[3], dt.date(2026, 11, 30))
        self.assertEqual(kwargs["from_date"], dt.date(2026, 11, 1))

    def test_the_period_is_checked(self):
        future = (dt.date.today() + dt.timedelta(days=1)).isoformat()
        self._run(from_date="2026-11-10")
        self.assertEqual(self.jobs[-1][1][1], "2026-11-10")
        self._run(from_date="  ")  # cleared: not narrowed
        self.assertIsNone(self.jobs[-1][1][1])
        self._run(from_date="2026-11-30")  # one day: the same date twice is a valid period
        before = len(self.jobs)
        for fields, text in (({"from_date": "2026-12-01"}, "cannot be after the cut-off"),
                             ({"from_date": "10-11-2026"}, "from date again"),
                             ({"cutoff": "30-11-2026"}, "Choose the cut-off date."),
                             ({"cutoff": future}, "cannot be after today")):
            with self.assertRaises(HTTPException, msg=str(fields)) as ctx:
                self._run(**fields)
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertIn(text, ctx.exception.detail)
        self.assertEqual(len(self.jobs), before)

    def test_download_serves_the_run_files_and_only_from_the_reco_folder(self):
        out = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, out, True)
        (out / "a.xlsx").write_bytes(b"a")
        (out / "d.xlsx").write_bytes(b"d")
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "x.xlsx").write_bytes(b"x")
        files = [{"name": "A.xlsx", "path": str(out / "a.xlsx"), "kind": "bank"},
                 {"name": "Dash.xlsx", "path": str(out / "d.xlsx"), "kind": "dashboard"},
                 {"name": "X.xlsx", "path": str(outside / "x.xlsx"), "kind": "bank"}]
        job = {"status": "done", "result": {"output_path": str(out / "a.xlsx"), "download_filename": "A.xlsx", "files": files}}
        with mock.patch.object(self.routes, "get_job", return_value=job), mock.patch.object(self.routes, "_OUT_DIR", out):
            self.assertEqual(self.routes.download("job-1", None, self.user).filename, "A.xlsx")
            self.assertEqual(self.routes.download("job-1", "dashboard", self.user).filename, "Dash.xlsx")
            self.assertEqual(self.routes.download("job-1", "1", self.user).filename, "Dash.xlsx")
            for bad in ("2", "9", "abc"):  # outside the folder, no such file, not a number
                with self.assertRaises(HTTPException, msg=bad) as ctx:
                    self.routes.download("job-1", bad, self.user)
                self.assertEqual(ctx.exception.status_code, 404)
        with mock.patch.object(self.routes, "get_job", return_value={"status": "running", "result": None}):
            with self.assertRaises(HTTPException) as ctx:
                self.routes.download("job-1", None, self.user)
        self.assertEqual(ctx.exception.status_code, 409)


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


class LastEventOnceTest(unittest.TestCase):
    """A run of many banks reads the latest ERP event up to the cut-off once and gives it to every bank's payments
    statement; that changes only that one sub-query, and nothing at all when the number is not given."""

    def test_only_the_latest_event_subquery_changes(self):
        from app.services.bank_reco import sql as q
        base = q.captured()[q.AP_ID]
        plain, bound = q.fast_payments(base), q.fast_payments(base, True)
        self.assertEqual(plain, q.fast_payments(base, False))
        self.assertEqual(plain.count(q._LAST_EVENT_SUBQUERY), 1)
        self.assertNotIn(":P_LAST_EVENT", plain)
        self.assertEqual(bound, plain.replace(q._LAST_EVENT_SUBQUERY, q._LAST_EVENT_BIND))
        # the statement read once is the very expression it stands for
        self.assertIn(q.LAST_EVENT_SQL.split("FROM", 1)[1].strip(), q._LAST_EVENT_SUBQUERY.replace("\n              ", "\n "))
