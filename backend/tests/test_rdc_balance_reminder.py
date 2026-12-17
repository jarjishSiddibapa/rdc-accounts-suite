"""RDC Customer Balance Reminder.

Every customer, figure and address here is made up (example.com). The ERP is never read and no mail is ever sent:
the ERP read, the mail function and (except where noted) the PDF drawing are replaced.
"""

import datetime as dt
import smtplib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd
from fastapi import HTTPException
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import jobs
from app.database import Base
from app.jobs import JobUserError
from app.permissions import APP_KEYS, APP_LABELS
from app.routers import rdc_balance_reminder as router
from app.services.rdc_balance_reminder import directory, erp, ledger, letter, render, runner
from app.services.rdc_balance_reminder.models import BalanceReminderList

AS_ON = dt.date(2026, 11, 30)
ALPHA = directory.Customer(1, "1001", "Alpha Test Traders", "Sample Group", "alpha@example.com", "Seller, One", True)
BETA = directory.Customer(2, "1002", "Beta Test Works", "Sample Group", "beta@example.com", "Seller, Two", True)
GAMMA = directory.Customer(3, "1003", "Gamma Demo Co", "", "", "Seller, One", True)
DELTA = directory.Customer(4, "1004", "Delta Demo Co", "", "delta@example.com", "", True)


def _erp_data(*_args, **_kwargs):
    rows = [
        # schedule, account, trx, class, number, date, amount
        (1, 1, 11, "INV", "INV-1", dt.date(2026, 9, 1), 1000.50),      # 90 days: overdue
        (2, 1, 12, "INV", "INV-2", dt.date(2026, 11, 25), 200.00),     # 5 days: not due
        (3, 1, 13, "PMT", "RCPT-1", dt.date(2026, 11, 1), -300.00),
        (4, 2, 14, "INV", "INV-3", dt.date(2026, 10, 1), 500.00),
        (5, 3, 15, "INV", "INV-4", dt.date(2026, 8, 1), 700.00),
    ]
    items = pd.DataFrame.from_records(rows, columns=erp.ITEM_COLUMNS)
    items["trx_date"] = pd.to_datetime(items["trx_date"])
    return {
        "items": items,
        "terms": pd.DataFrame.from_records([(1, 30), (2, 30), (3, 30)], columns=["account_id", "due_days"]),
        "salesperson": {"Seller, One": "one@example.com", "Seller, Two": "two@example.com"},
        "left": {"Seller, Two"},
        "gst": pd.DataFrame.from_records([(11, "GST/1", 1000.50)], columns=["customer_trx_id", "gst_number", "invoice_value"]),
    }


def _ledger_data(account_ids, start, end, *_args, **_kwargs):
    """The made-up ledgers: [GL date, kind, sub type, document, document date, GST no, reference, remarks, amount]."""
    every = {
        1: {"name": "ALPHA TEST TRADERS LTD", "status": "Active", "org": "TEST OP UNIT", "opening": 250.0, "entries": [
            ["2026-09-01", "INV", "Sales Invoice", "INV-1", "2026-09-01", "GST/1", "ref / 1", "", 1000.50],
            ["2026-11-01", "PMT", "Bank Receipt", "RCPT-1", "2026-11-01", "", "", "NEFT from Alpha", -300.00],
            ["2026-11-25", "INV", "Sales Invoice", "INV-2", "2026-11-25", "", "", "", 200.00]]},
        2: {"name": "BETA TEST WORKS", "status": "Inactive", "org": "TEST OP UNIT", "opening": -50.0, "entries": []},
        3: {"name": "GAMMA DEMO CO", "status": "Active", "org": "TEST OP UNIT", "opening": 0.0, "entries": [
            ["2026-08-01", "INV", "Sales Invoice", "INV-4", "2026-08-01", "", "", "", 700.00]]},
    }
    return {a: every[a] for a in account_ids if a in every}


def _fake_draw(jobs_, progress=None, concurrency=4):
    for number, (markup, path, _when) in enumerate(jobs_, start=1):
        path.write_bytes(b"%PDF-1.4 fake " + markup[:40].encode("utf-8", "ignore"))
        if progress:
            progress(number, len(jobs_))


SENDER = {"email": "me@example.com", "app_password": "not-a-real-password", "configured": True}


class _Run(unittest.TestCase):
    """A prepared run over the made-up data, with the drawing and the mail server replaced."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        directory.install_for_tests([ALPHA, BETA, GAMMA, DELTA], {1: (900.5, 3), 2: (500.0, 1)})
        self.addCleanup(directory.install_for_tests, [])
        self.draw = self._patch(render, "render_pdfs", side_effect=_fake_draw)
        self.mail = self._patch(runner.mailer_shared, "send_mail")
        self._patch(directory, "ensure_loaded")
        self._patch(erp, "fetch", side_effect=_erp_data)
        self.ledger_fetch = self._patch(ledger, "fetch", side_effect=_ledger_data)
        self.addresses = self._patch(erp, "fetch_addresses", return_value={1: "1 Made-up Road, Testville, 400001"})

    def _patch(self, target, name, **kwargs):
        patcher = mock.patch.object(target, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def prepare(self, **overrides):
        request = {"selection": [{"kind": "group", "key": "sample group", "cc": ""},
                                 {"kind": "customer", "code": "1003", "cc": ""},
                                 {"kind": "customer", "code": "1004", "cc": ""}],
                   "as_on": AS_ON.isoformat(), "fixed_cc": "boss@example.com", "split": "group", "attach": "both"}
        request.update(overrides)
        return runner.prepare(request, self.folder, "Regards\nAccounts", today=dt.date(2026, 12, 1))


class PrepareTest(_Run):
    def test_figures_recipients_and_warnings(self):
        result = self.prepare()
        by_name = {g["name"]: g for g in result["groups"]}
        self.assertEqual(sorted(by_name), ["Gamma Demo Co", "Sample Group"])
        group = by_name["Sample Group"]
        self.assertEqual((group["os"], group["net_os"], group["overdue"]), (1700.50, 1400.50, 1500.50))
        self.assertEqual(abs(group["unapplied"]), 300.0)
        self.assertEqual(group["to"], ["alpha@example.com", "beta@example.com"])
        self.assertEqual(group["cc"], ["one@example.com", "two@example.com", "boss@example.com"])
        self.assertTrue(any("no longer in HR service" in w for w in group["warnings"]))
        self.assertTrue(group["selected"])
        gamma = by_name["Gamma Demo Co"]
        self.assertEqual(gamma["to"], [])
        self.assertFalse(gamma["selected"])
        self.assertEqual([c["code"] for c in result["no_dues"]], ["1004"])
        self.assertEqual(result["totals"]["net_os"], 2100.50)

    def test_one_mail_per_customer(self):
        result = self.prepare(split="customer")
        self.assertEqual(sorted(g["name"] for g in result["groups"]),
                         ["Alpha Test Traders", "Beta Test Works", "Gamma Demo Co"])

    def test_the_excel_file_holds_real_dates_and_numbers(self):
        result = self.prepare()
        book = load_workbook(self.folder / result["excel"], data_only=True)
        self.assertEqual(book.sheetnames,
                         ["Mails", "Customer ageing", "Open invoices", "Unapplied receipts", "Nothing open"])
        cells = [c for row in book["Open invoices"].iter_rows(min_row=2) for c in row]
        self.assertTrue(any(isinstance(c.value, dt.datetime) and c.is_date for c in cells))
        self.assertFalse(any(isinstance(c.value, str) and c.value[:4] == "2026" for c in cells))
        self.assertTrue(any(c.value == 1000.5 for c in cells))

    def test_a_future_date_or_an_empty_pick_is_refused(self):
        with self.assertRaises(JobUserError):
            runner.prepare({"selection": [], "as_on": "2027-01-01"}, self.folder, "", today=dt.date(2026, 12, 1))
        with self.assertRaises(JobUserError):
            self.prepare(selection=[{"kind": "customer", "code": "999999"}])


class SendTest(_Run):
    def setUp(self):
        super().setUp()
        self.prepare()
        self.data = runner.load(self.folder)
        self.ids = {g["name"]: g["id"] for g in self.data["groups"]}

    def test_sends_what_was_checked(self):
        report = runner.send(self.folder, self.data, [{"id": self.ids["Sample Group"]}], SENDER)
        self.assertEqual([r["status"] for r in report], ["sent"])
        sender, password, to, cc, subject, body, attachments = self.mail.call_args.args
        self.assertEqual((sender, to), ("me@example.com", ["alpha@example.com", "beta@example.com"]))
        self.assertEqual(cc, ["one@example.com", "two@example.com", "boss@example.com"])
        self.assertIn("Sample Group", subject)
        self.assertIn("Regards", body)
        self.assertEqual(len(attachments), 4)      # the group statement, one for each of its two customers, the ledger
        self.assertEqual([a for a in attachments if a.endswith(".xlsx")], [str(runner.ledger_file(
            self.folder, next(g for g in self.data["groups"] if g["name"] == "Sample Group"), AS_ON))])
        self.assertIn("customer ledger", body)
        self.assertIn("1 Apr 2026", body)

    def test_edited_addresses_are_used_and_to_is_not_repeated_in_cc(self):
        runner.send(self.folder, self.data, [{"id": self.ids["Gamma Demo Co"], "to": ["g@example.com"],
                                              "cc": ["G@example.com", "x@example.com"]}], SENDER)
        self.assertEqual(self.mail.call_args.args[2:4], (["g@example.com"], ["x@example.com"]))

    def test_one_wrong_address_stops_everything_before_any_mail(self):
        for bad in ([{"id": self.ids["Sample Group"]}, {"id": self.ids["Gamma Demo Co"]}],           # no To
                    [{"id": self.ids["Sample Group"], "cc": ["not an address"]}],
                    [{"id": 99}], []):
            with self.assertRaises(ValueError):
                runner.send(self.folder, self.data, bad, SENDER)
        self.mail.assert_not_called()
        self.draw.assert_not_called()

    def test_a_test_run_writes_only_to_the_test_addresses(self):
        # the selection still carries customer addresses, and Gamma Demo Co has no address of its own
        report = runner.send(self.folder, self.data,
                             [{"id": self.ids["Sample Group"], "to": ["alpha@example.com"], "cc": ["boss@example.com"]},
                              {"id": self.ids["Gamma Demo Co"]}], SENDER,
                             test={"to": ["me@example.com", "two@example.com"], "cc": ["ME@example.com", "c@example.com"]})
        self.assertEqual([r["status"] for r in report], ["sent", "sent"])
        for call in self.mail.call_args_list:
            _, _, to, cc, subject, _, _ = call.args
            self.assertEqual((to, cc), (["me@example.com", "two@example.com"], ["c@example.com"]))
            self.assertTrue(subject.startswith("[TEST] "))

    def test_a_test_run_is_refused_without_good_addresses_or_when_too_long(self):
        one = [{"id": self.ids["Sample Group"]}]
        for test in ({"to": []}, {"to": ["nobody"]}, {"to": ["me@example.com"], "cc": ["bad address"]}):
            with self.assertRaises(ValueError):
                runner.send(self.folder, self.data, one, SENDER, test=test)
        with mock.patch.object(runner, "MAX_TEST_MAILS", 1), self.assertRaises(ValueError):
            runner.send(self.folder, self.data, [*one, {"id": self.ids["Gamma Demo Co"]}], SENDER,
                        test={"to": ["me@example.com"]})
        self.mail.assert_not_called()

    def test_a_failed_drawing_sends_nothing(self):
        self.draw.side_effect = RuntimeError("no browser")
        with self.assertRaises(RuntimeError):
            runner.send(self.folder, self.data, [{"id": self.ids["Sample Group"]}], SENDER)
        self.mail.assert_not_called()

    def test_a_refused_sign_in_stops_the_rest(self):
        self.mail.side_effect = smtplib.SMTPAuthenticationError(535, b"refused")
        chosen = [{"id": self.ids["Sample Group"]}, {"id": self.ids["Gamma Demo Co"], "to": ["g@example.com"]}]
        with mock.patch.object(runner, "SEND_AT_ONCE", 1):
            report = runner.send(self.folder, self.data, chosen, SENDER)
        self.assertEqual([r["status"] for r in report], ["failed", "skipped"])
        self.assertEqual(self.mail.call_count, 1)

    def test_one_failure_does_not_stop_the_others(self):
        self.mail.side_effect = [ConnectionError("dropped"), None]
        chosen = [{"id": self.ids["Sample Group"]}, {"id": self.ids["Gamma Demo Co"], "to": ["g@example.com"]}]
        with mock.patch.object(runner, "SEND_AT_ONCE", 1):
            report = runner.send(self.folder, self.data, chosen, SENDER)
        self.assertEqual([r["status"] for r in report], ["failed", "sent"])

    def test_the_zip_holds_the_excel_and_every_statement(self):
        import zipfile

        name = runner.bundle(self.folder, self.data, [])
        with zipfile.ZipFile(self.folder / name) as archive:
            names = archive.namelist()
        self.assertEqual(sum(n.endswith(".pdf") for n in names), 4)     # 3 for the group, 1 for Gamma
        self.assertEqual(sum(n.endswith(".xlsx") for n in names), 3)    # the run's Excel, and a ledger for each mail
        self.assertEqual(sum("Customer Ledger" in n for n in names), 2)


class SameNameTest(_Run):
    def test_two_customers_of_one_name_get_two_files_in_the_zip(self):
        import zipfile

        twin = directory.Customer(2, "1002", ALPHA.name, "Sample Group", "beta@example.com", "Seller, Two", True)
        directory.install_for_tests([ALPHA, twin], {})
        self.prepare(split="customer", selection=[{"kind": "group", "key": "sample group"}])
        name = runner.bundle(self.folder, runner.load(self.folder), [])
        with zipfile.ZipFile(self.folder / name) as archive:
            pdfs = [n for n in archive.namelist() if n.endswith(".pdf")]
        self.assertEqual(len(pdfs), 2)
        self.assertEqual(len(set(pdfs)), 2)


class AttachmentLimitTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.whole = Path(tmp.name) / "group.pdf"
        self.one = Path(tmp.name) / "one.pdf"
        self.whole.write_bytes(b"0" * 4000)
        self.one.write_bytes(b"0" * 3000)

    def test_everything_then_the_group_statement_then_a_zip(self):
        self.assertEqual(runner.attachments_for([self.whole, self.one], 10_000), ([self.whole, self.one], ""))
        files, note = runner.attachments_for([self.whole, self.one], 5_000)
        self.assertEqual(files, [self.whole])
        self.assertIn("group statement", note)
        files, _ = runner.attachments_for([self.whole, self.one], 1_000)
        self.assertEqual(files[0].suffix, ".zip")
        with self.assertRaises(JobUserError):
            runner.attachments_for([self.whole, self.one], 10)


class StatementPageTest(_Run):
    def test_the_first_page_is_cut_short_but_its_totals_are_not(self):
        self.prepare()
        data = runner.load(self.folder)
        group = next(g for g in data["groups"] if g["name"] == "Sample Group")
        with mock.patch.object(render, "FIRST_PAGE_ROWS", 1):
            first = render.statement_screen_html(group, AS_ON, first_page=True)
        whole = render.statement_screen_html(group, AS_ON, first_page=False)
        self.assertIn('<body class="first-page">', first)
        self.assertIn("Page 1", first)
        self.assertIn("INV-1", first)
        self.assertNotIn("INV-2", first)
        self.assertIn("1,700.50", first)        # the outstanding of both customers, though only one row is listed
        for number in ("INV-1", "INV-2", "INV-3", "RCPT-1"):
            self.assertIn(number, whole)
        self.assertNotIn("first-page\">", whole)
        self.assertNotIn("<script", whole)


class RouterTest(_Run):
    def setUp(self):
        super().setUp()
        self.prepare()
        self.user = mock.Mock(id=7)
        self._patch(router.mailer_shared, "get_email_settings", return_value=SENDER)
        self.job = {"status": "done", "result": {"status": "preview", "run": "x", "excel": "x.xlsx"}}
        self._patch(router, "get_job", return_value=self.job)
        self._patch(runner, "run_dir", return_value=self.folder)
        self.claim = self._patch(router, "claim_job_action", return_value=("claimed", None))
        self.finish = self._patch(router, "finish_job_action")
        self.submit = self._patch(router, "submit_job", return_value="job-2")
        ids = [g["id"] for g in runner.load(self.folder)["groups"] if g["name"] == "Sample Group"]
        self.body = router.SendBody(job_id="job-1", selections=[{"id": ids[0], "to": ["a@example.com"]}])

    def test_the_statement_page_of_this_users_preview(self):
        group_id = self.body.selections[0].id
        self.assertIn("Sample Group", router.statement_page("job-1", group_id, False, self.user)["html"])
        with self.assertRaises(HTTPException) as unknown:
            router.statement_page("job-1", 999, False, self.user)
        self.assertEqual(unknown.exception.status_code, 404)

    def test_send_claims_the_preview_once(self):
        self.assertEqual(router.send(self.body, self.user), {"job_id": "job-2"})
        self.assertIsNone(self.submit.call_args.args[4])          # not a test send
        self.claim.return_value = ("completed", None)
        with self.assertRaises(HTTPException) as refused:
            router.send(self.body, self.user)
        self.assertEqual(refused.exception.status_code, 409)
        self.assertEqual(self.submit.call_count, 1)

    def test_a_test_send_does_not_use_up_the_preview(self):
        body = router.TestSendBody(job_id="job-1", selections=self.body.selections, to=["me@example.com"])
        router.send_test(body, self.user)
        self.claim.assert_not_called()
        self.assertEqual(self.submit.call_args.args[4], {"to": ["me@example.com"], "cc": []})
        with self.assertRaises(HTTPException) as refused:
            router.send_test(router.TestSendBody(job_id="job-1", selections=self.body.selections), self.user)
        self.assertEqual(refused.exception.status_code, 400)

    def test_a_wrong_address_is_refused_before_the_claim(self):
        body = router.SendBody(job_id="job-1", selections=[{"id": self.body.selections[0].id, "to": ["nobody"]}])
        with self.assertRaises(HTTPException) as refused:
            router.send(body, self.user)
        self.assertEqual(refused.exception.status_code, 400)
        self.claim.assert_not_called()

    def test_saved_lists(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine, tables=[BalanceReminderList.__table__])
        db = sessionmaker(bind=engine)()
        self.addCleanup(db.close)
        body = router.ListBody(name="  Monday   list ", entries=[{"kind": "customer", "code": "1001"}])
        saved = router.save_list(body, db, self.user)
        self.assertEqual(saved["name"], "Monday list")
        with self.assertRaises(HTTPException) as again:
            router.save_list(body, db, self.user)
        self.assertEqual(again.exception.status_code, 409)
        router.delete_list(saved["id"], db)
        self.assertEqual(router.lists(db), [])
        self.assertEqual(router.save_list(body, db, self.user)["id"], saved["id"])     # the name comes back


WITHOUT_AGEING = {"include_ageing": False, "include_ledger": True, "include_letter": True}


class IncludeOptionsTest(_Run):
    """The three switches: ageing, customer GL and balance confirmation letter."""

    def sent(self, **options):
        self.prepare(**options)
        self.data = runner.load(self.folder)
        self.group = next(g for g in self.data["groups"] if g["name"] == "Sample Group")
        report = runner.send(self.folder, self.data, [{"id": self.group["id"]}], SENDER)
        self.assertEqual([r["status"] for r in report], ["sent"], report)
        _, _, _, _, subject, body, attachments = self.mail.call_args.args
        return subject, body, [Path(a).name for a in attachments]

    def test_without_the_ageing_only_the_ledger_and_the_letter_go(self):
        subject, body, files = self.sent(**WITHOUT_AGEING)
        self.assertEqual(self.group["totals"]["balance"], 1100.50)     # the ledgers' closing balances
        self.assertIn("Payment Reminder and Balance Confirmation - Sample Group", subject)
        self.assertNotIn("Overdue", subject)
        self.assertEqual(len(files), 2)
        self.assertTrue(files[0].endswith(".xlsx"))
        self.assertIn("Balance Confirmation as on 30-11-2026.pdf", files[1])
        for words in ("Ageing", "overdue", "statement lists", "181-365"):
            self.assertNotIn(words, body)
        for words in ("customer ledger (GL) from 1 Apr 2026", "balance confirmation letters", "1,100.50", "1,150.50"):
            self.assertIn(words, body)

    def test_the_letter_page_of_each_customer(self):
        self.prepare(**WITHOUT_AGEING)
        data = runner.load(self.folder)
        group = next(g for g in data["groups"] if g["name"] == "Sample Group")
        markup = letter.letters_html(group, AS_ON, dt.date(2026, 12, 1))
        self.assertEqual(markup.count('class="letter"'), 2)
        for words in ("1 Made-up Road", "debit Balance of Rs: 1,150.50", "credit Balance of Rs: 50.00",
                      "Rupees One Thousand One Hundred Fifty and Fifty Paise Only", "01-Dec-2026", "30-Nov-2026",
                      "Authorised Signatory"):
            self.assertIn(words, markup)

    def test_the_ledger_alone(self):
        subject, body, files = self.sent(include_ageing=False, include_ledger=True, include_letter=False)
        self.assertTrue(subject.startswith("Payment Reminder - Sample Group"), subject)
        self.assertEqual([f.rsplit(".", 1)[1] for f in files], ["xlsx"])
        self.assertNotIn("confirmation", body.lower())
        self.addresses.assert_not_called()

    def test_the_letter_alone(self):
        subject, body, files = self.sent(include_ageing=False, include_ledger=False, include_letter=True)
        self.assertEqual([f.rsplit(".", 1)[1] for f in files], ["pdf"])
        self.assertNotIn("ledger (GL)", body)
        self.assertEqual(self.ledger_fetch.call_count, 1)          # still read, for the balance

    def test_the_ageing_with_the_letter_says_when_the_balances_differ(self):
        subject, body, files = self.sent(include_ageing=True, include_ledger=True, include_letter=True)
        self.assertIn("Total Overdue", subject)
        self.assertEqual(len(files), 5)        # three statements, the ledger and the letters
        self.assertIn("Ageing Details", body)
        self.assertIn("balance as per our ledger", body)
        self.assertTrue(any("differs from the open items" in w for w in self.group["warnings"]))

    def test_nothing_switched_on_is_refused(self):
        off = {"include_ageing": False, "include_ledger": False, "include_letter": False}
        with self.assertRaises(JobUserError):
            self.prepare(**off)
        with self.assertRaises(HTTPException) as refused:
            router.preview(router.PreviewBody(selection=[{"kind": "customer", "code": "1001"}],
                                              as_on="2026-11-30", **off), mock.Mock(id=7))
        self.assertEqual(refused.exception.status_code, 400)

    def test_the_page_starts_with_the_ageing_off(self):
        body = router.PreviewBody(selection=[{"kind": "customer", "code": "1001"}], as_on="2026-11-30")
        self.assertEqual((body.include_ageing, body.include_ledger, body.include_letter), (False, True, True))


class LetterTextTest(unittest.TestCase):
    def test_amounts_in_words(self):
        for value, words in ((1, "One"), (100000, "One Lakh"), (12345678, "One Crore Twenty Three Lakh Forty Five "
                             "Thousand Six Hundred Seventy Eight"), (-50.25, "Fifty and Twenty Five Paise")):
            self.assertEqual(letter.amount_in_words(value), words)

    def test_an_address_is_joined_without_gaps_or_repeats(self):
        self.assertEqual(erp.address_text(["1 Road,", None, "  ", "Testville", "testville", "400001"]),
                         "1 Road, Testville, 400001")


class RegisteredTest(unittest.TestCase):
    def test_the_app_and_its_jobs_are_registered(self):
        self.assertIn("rdc-balance-reminder", APP_KEYS)
        self.assertEqual(APP_LABELS["rdc-balance-reminder"], "RDC Customer Balance Reminder")
        for name in ("_job_preview", "_job_statement", "_job_ledger", "_job_letter", "_job_zip", "_job_send"):
            self.assertIn(f"app.routers.rdc_balance_reminder:{name}", jobs._ALLOWED_TASKS)
        send = "app.routers.rdc_balance_reminder:_job_send"
        self.assertIn(send, jobs._DETACHED_TASKS)
        self.assertIn(send, jobs._NO_RERUN_AFTER_CRASH)


class LedgerTest(_Run):
    def setUp(self):
        super().setUp()
        self.prepare()
        self.data = runner.load(self.folder)
        self.group = next(g for g in self.data["groups"] if g["name"] == "Sample Group")

    def test_the_period_is_the_financial_year_up_to_the_as_on_date(self):
        self.assertEqual(ledger.period_for(dt.date(2026, 11, 30)), (dt.date(2026, 4, 1), dt.date(2026, 11, 30)))
        self.assertEqual(ledger.period_for(dt.date(2027, 3, 31)), (dt.date(2026, 4, 1), dt.date(2027, 3, 31)))
        self.assertEqual(ledger.period_for(dt.date(2026, 4, 1)), (dt.date(2026, 4, 1), dt.date(2026, 4, 1)))
        accounts, start, end = self.ledger_fetch.call_args.args[:3]
        self.assertEqual((sorted(accounts), start, end), ([1, 2, 3], dt.date(2026, 4, 1), AS_ON))

    def test_only_customers_that_get_a_mail_are_read(self):
        accounts = self.ledger_fetch.call_args.args[0]
        self.assertNotIn(4, accounts)        # Delta has nothing open: no mail, no ledger

    def test_the_workbook_is_laid_out_like_the_ledger_sample(self):
        path = runner.ledger_file(self.folder, self.group, AS_ON)
        self.assertEqual(path.name, "Sample Group - Customer Ledger 01-Apr-2026 to 30-Nov-2026.xlsx")
        book = load_workbook(path)
        self.assertEqual(book.sheetnames, ["Summary", "1001", "1002"])
        sheet = book["1001"]
        self.assertEqual(sheet["A1"].value, "CUSTOMER LEDGER  -  ALPHA TEST TRADERS LTD")
        self.assertEqual((sheet["D2"].value, sheet["G2"].value, sheet["G3"].value), ("1001", "Active", "TEST OP UNIT"))
        self.assertEqual([c.value for c in sheet[5]][:13], [
            "S.No", "GL Date", "Document Date", "Entry Type", "Sub Type / Transaction Type", "Document No",
            "GST Invoice No", "Reference", "Remarks", "Debit (Rs)", "Credit (Rs)", "Balance (Rs)", "Dr/Cr"])
        self.assertEqual(sheet["D6"].value, "Opening Balance as on 01-Apr-2026")
        self.assertEqual(sheet["L6"].value, 250.0)
        self.assertEqual((sheet["B7"].value, sheet["D7"].value, sheet["J7"].value), (dt.datetime(2026, 9, 1), "Invoice", 1000.5))
        self.assertEqual((sheet["D8"].value, sheet["K8"].value), ("Receipt", 300.0))
        self.assertEqual(sheet["L7"].value, "=ROUND(L6+J7-K7,2)")        # a real formula, not a typed number
        self.assertEqual(sheet["D10"].value, "Total for the period (3 entries)")
        self.assertEqual(sheet["D11"].value, "Closing Balance as on 30-Nov-2026")
        # no figure that only reconciles the ledger to the ERP goes to the customer
        summary = book["Summary"]
        heads = [c.value for c in summary[4]]
        self.assertEqual(heads, ["S.No", "Customer Code", "Customer Name", "Status", "Opening Balance (Rs)", "Debit (Rs)",
                                 "Credit (Rs)", "Closing Balance (Rs)", "Dr/Cr", "Entries in Period"])
        self.assertEqual(summary["B5"].hyperlink.location, "'1001'!A1")

    def test_the_figures_the_formulas_carry_are_right(self):
        book = load_workbook(runner.ledger_file(self.folder, self.group, AS_ON), data_only=True)
        sheet = book["1001"]
        self.assertEqual([sheet[f"L{r}"].value for r in (6, 7, 8, 9)], [250.0, 1250.5, 950.5, 1150.5])
        self.assertEqual((sheet["J10"].value, sheet["K10"].value), (1200.5, 300.0))
        self.assertEqual((sheet["L11"].value, sheet["M11"].value, sheet["J11"].value, sheet["K11"].value), (1150.5, "Dr", 1150.5, 0))
        summary = book["Summary"]
        self.assertEqual([c.value for c in summary[5]][4:], [250.0, 1200.5, 300.0, 1150.5, "Dr", 3])
        beta = [c.value for c in summary[6]]
        self.assertEqual((beta[4], beta[7], beta[8], beta[9]), (-50.0, -50.0, "Cr", 0))
        self.assertEqual((summary["E7"].value, summary["H7"].value), (200.0, 1100.5))       # the TOTAL band
        self.assertEqual(book["1002"]["K8"].value, 50.0)                 # a customer with no entry: the opening stands

    def test_the_ledger_is_made_from_what_was_read_and_used_again(self):
        first = runner.ledger_file(self.folder, self.group, AS_ON)
        calls = self.ledger_fetch.call_count
        again = runner.ledger_file(self.folder, self.group, AS_ON)
        self.assertEqual((first, self.ledger_fetch.call_count), (again, calls))      # the ERP is not read again

    def test_a_group_with_no_ledger_gets_none(self):
        (self.folder / runner.LEDGER_FILE).unlink()
        self.assertIsNone(runner.ledger_file(self.folder, self.group, AS_ON))

    def test_the_ledger_goes_with_the_statements_when_the_mail_is_too_big(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        whole, one, book = (Path(tmp.name) / n for n in ("group.pdf", "one.pdf", "ledger.xlsx"))
        whole.write_bytes(b"0" * 4000)
        one.write_bytes(b"0" * 3000)
        book.write_bytes(b"1" * 1000)
        self.assertEqual(runner.attachments_for([whole, one], 10_000, book), ([whole, one, book], ""))
        files, note = runner.attachments_for([whole, one], 6_000, book)
        self.assertEqual((files, "group statement" in note), ([whole, book], True))
        book.write_bytes(__import__("os").urandom(1000))             # does not pack small: only the statement fits
        files, note = runner.attachments_for([whole, one], 4_050, book)
        self.assertEqual(files, [whole])
        self.assertIn("without it", note)
        self.assertEqual(runner.attachments_for([whole, one], 10_000), ([whole, one], ""))      # no ledger: as before


if __name__ == "__main__":
    unittest.main()
