"""The Creditors Reports Auto Mailer: five creditors reports in one mail, the first three built by the Unaccounted
mail builder, the other two from one read of the payables. No ERP and no mail here."""

from __future__ import annotations

import datetime as dt
import shutil
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import openpyxl

from app import jobs, permissions
from app.services import mail_schedules, mapping_alerts
from app.services import scheduled_report_mail as mail
from app.services.creditors_mailer import ageing_workbook, auto_mail
from app.services.rdc_payables import auto_mail as loans_mail
from app.services.rdc_payables import erp_fetch
from app.services.unaccounted import auto_mail as expense_mail

TODAY = dt.date(2026, 12, 17)
APP = auto_mail.APP_KEY


def payable(number="1", site="SITE-A", amount=-100.5, outstanding=-90.25, days=45):
    """One row as the ERP fetch hands it over, by column name."""
    values = {name: None for name in erp_fetch.EXPORT_HEADERS}
    values.update({
        "Vendor Name": "ACME", "Vendor Number": "00101", "Invoice Number": number,
        "Invoice Date": dt.datetime(2026, 11, 5), "Header GL Date": dt.datetime(2026, 11, 10),
        "Due Date": dt.datetime(2026, 12, 5), "Invoice Type": "Standard", "Vendor Site Code": site,
        "Distribution Account": "01.01.111.0000", "Accounted Currency Invoice Amount": amount,
        "Accounted Outstanding Amount": outstanding, "Days Past Due": days, "0-60 Days": outstanding,
    })
    return [values[name] for name in erp_fetch.EXPORT_HEADERS]


class AgeingWorkbookTests(unittest.TestCase):
    def test_real_dates_numbers_and_text_under_the_erps_headings(self):
        folder = auto_mail.SCRATCH_DIR / "test-ageing-book"
        folder.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        early = payable("=1+1")
        early[erp_fetch.EXPORT_HEADERS.index("Due Date")] = dt.datetime(202, 3, 1)
        ageing_workbook.write(folder / "a.xlsx", [payable("INV-1"), early])
        sheet = openpyxl.load_workbook(folder / "a.xlsx")["Payables Ageing"]
        self.assertEqual([cell.value for cell in sheet[1]], erp_fetch.EXPORT_HEADERS)
        row = dict(zip(erp_fetch.EXPORT_HEADERS, sheet[2]))
        self.assertEqual(row["Vendor Number"].value, "00101")          # text keeps its zeros
        self.assertEqual(row["Invoice Date"].value, dt.datetime(2026, 11, 5))
        self.assertTrue(row["Invoice Date"].is_date)
        self.assertEqual(row["Accounted Outstanding Amount"].value, -90.25)
        self.assertEqual(row["Days Past Due"].value, 45)
        self.assertIsNone(row["Doc No"].value)
        odd = dict(zip(erp_fetch.EXPORT_HEADERS, sheet[3]))
        self.assertEqual(odd["Invoice Number"].value, "=1+1")
        self.assertEqual(odd["Invoice Number"].data_type, "s")          # text, never a formula
        self.assertEqual(odd["Due Date"].value, "0202-03-01")
        self.assertEqual(sheet.freeze_panes, "A2")
        self.assertGreater(sheet.column_dimensions["A"].width, 9)

    def test_the_typed_rows_say_what_the_erp_file_says(self):
        names = ["VENDOR_NAME", "MSME_REG_NUM", "MSME_TYPE", "SUPPLIER_NUMBER", "EMPLOYEE_NUMBER", "INVOICE_NUM",
                 "DATE", "GL_DATE", "DUE_DATE", "CURRENCY_CODE", "C_INVOICE_TYPE", "VENDOR_SITE_CODE",
                 "LIABILITY_ACC", "DISTRIBUTION_ACCOUNT", "ACCOUNTED_INV_AMOUNT", "OUTSTANDING",
                 "C_DAYS_PAST_DUE1"]
        when = dt.datetime(2026, 11, 5)
        rows = [
            ("ACME", None, None, "101", None, "A/1", when, when, when, "INR", "Standard", "S1", "L", "D",
             -1500.4, -1234.56, days)
            for days in (None, -3, 0, 60, 61, 91, 181, 366)
        ]
        typed = erp_fetch.typed_rows(names, rows)
        text = erp_fetch.export_rows(names, rows)
        self.assertEqual(len(typed), len(text))
        for values, shown in zip(typed, text):
            self.assertEqual(len(values), len(shown))
            for column, (value, cell) in enumerate(zip(values, shown)):
                name = erp_fetch.EXPORT_HEADERS[column]
                if value is None:
                    self.assertEqual(cell, "", name)
                elif isinstance(value, dt.datetime):
                    self.assertEqual(cell, f"{value:%d-%b-%y}".upper(), name)
                elif isinstance(value, str):
                    self.assertEqual(cell, value, name)
                else:
                    self.assertAlmostEqual(value, float(cell.replace(",", "")), places=2, msg=name)


class WordingTests(unittest.TestCase):
    def test_every_report_is_listed_with_how_far_it_goes(self):
        values = auto_mail.wording(list(auto_mail.ALL_REPORTS), TODAY, "2026-12")
        self.assertEqual(values["report_list"].split("\n"), [
            "1. Unaccounted transactions till Dec-26",
            "2. Pending MRN till Nov-26",
            "3. Uninvoiced Expenses till Dec-26",
            "4. Loans & Advance, IOCL, TDS and Other summary till Nov-26",
            "5. Payables Ageing Report as on 17-Dec-2026",
        ])
        self.assertIn("Loans & Advance and Payables Ageing", values["reports"])
        self.assertEqual(values["po_note"], expense_mail.PO_NOTE)

    def test_one_report_is_not_numbered(self):
        values = auto_mail.wording(["ageing"], TODAY, "2026-12")
        self.assertEqual(values["report_list"], "Payables Ageing Report as on 17-Dec-2026")
        self.assertEqual((values["reports"], values["po_note"]), ("Payables Ageing", ""))

    def test_one_warning_list_for_the_two_builders(self):
        merged = auto_mail.merge_warnings(
            [{"category": expense_mail.NO_LOCATION, "items": ["Site-A", "SITE-B"]},
             {"category": expense_mail.NO_INCHARGE, "items": ["West"]}],
            [{"category": loans_mail.NO_REGION, "items": ["SITE-A", "SITE-C"]},
             {"category": loans_mail.NO_INCHARGE, "items": ["WEST", "North"]}],
        )
        self.assertEqual(merged, [
            {"category": auto_mail.NO_LOCATION, "items": ["SITE-B", "SITE-C", "Site-A"]},
            {"category": auto_mail.NO_INCHARGE, "items": ["North", "West"]},
        ])


class BuildTests(unittest.TestCase):
    """The two builders and the ERP are stand-ins; what is tested is how their results become one mail."""

    def setUp(self):
        self.calls: dict = {"fetches": 0}
        self.expense_labels = ["unaccounted", "mrn", "po"]      # the ones with rows
        self.expense_unmapped: list = []
        self.payable_rows = [payable("1"), payable("2")]
        self.before = set(auto_mail.SCRATCH_DIR.glob("mail-*"))

    def fake_expense(self, snapshot, progress_cb=None, cancel_event=None, titled=False):
        self.calls["expense"] = snapshot
        self.assertTrue(titled)
        folder = auto_mail.SCRATCH_DIR / "mail-unaccounted-test"
        folder.mkdir(parents=True, exist_ok=True)
        payload = mail.MailPayload(values={}, cleanup=[str(folder)])
        keys = [key for key in snapshot["reports"] if key in self.expense_labels]
        for key in keys:
            path = folder / f"{key} report.xlsx"
            openpyxl.Workbook().save(path)
            payload.downloads.append((expense_mail.LABELS[key], str(path)))
            payload.sections.append((f"{key} summary", f"<table><tr><td>{key}</td></tr></table>"))
        payload.notes = [f"{expense_mail.LABELS[key]}: nothing up to Dec-26."
                         for key in snapshot["reports"] if key not in keys]
        if self.expense_unmapped:
            payload.detail["unmapped"] = self.expense_unmapped
        if progress_cb:
            progress_cb(1.0, "done")
        return payload

    def fake_loans(self, snapshot, progress_cb=None, cancel_event=None, fetched=None):
        self.calls["loans_rows"] = len(fetched[1])
        folder = auto_mail.SCRATCH_DIR / "mail-payables-test"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "Loans.xlsx"
        openpyxl.Workbook().save(path)
        return mail.MailPayload(values={},
            sections=[("", "<table><tr><td>loans</td></tr></table>")], css=[".x{}"],
            downloads=[(loans_mail.LABEL, str(path))], cleanup=[str(folder)],
            detail={"unmapped": [{"category": loans_mail.NO_REGION, "items": ["NEW-SITE"]}]})

    def fake_fetch(self, today, cancel_event=None, progress_cb=None):
        self.calls["fetches"] += 1
        return ["names"], self.payable_rows

    def build(self, **snapshot):
        with (patch.object(auto_mail, "today_ist", return_value=TODAY),
              patch.object(auto_mail.expense_mail, "build", self.fake_expense),
              patch.object(auto_mail.loans_mail, "build", self.fake_loans),
              patch.object(auto_mail.payables_fetch, "configured", return_value=True),
              patch.object(auto_mail.payables_fetch, "fetch", self.fake_fetch),
              patch.object(auto_mail.payables_fetch, "typed_rows", side_effect=lambda names, rows: rows)):
            payload = auto_mail.build({"month": "2026-12", **snapshot})
        self.addCleanup(lambda: [shutil.rmtree(p, ignore_errors=True) for p in payload.cleanup])
        return payload

    def attached(self, payload):
        return [Path(path).name for group in payload.attachment_groups for path in group]

    def test_all_five_in_one_mail_from_one_read_of_the_payables(self):
        payload = self.build()
        self.assertIsNone(payload.hold_reason)
        self.assertEqual((self.calls["fetches"], self.calls["loans_rows"]), (1, 2))
        self.assertEqual(self.calls["expense"]["reports"], ["unaccounted", "mrn", "po"])
        self.assertEqual(self.calls["expense"]["month"], "2026-12")
        self.assertEqual(self.attached(payload), [
            "unaccounted report.xlsx", "mrn report.xlsx", "po report.xlsx", "Loans.xlsx",
            "RDC Payables Ageing Report as on 17.12.2026.xlsx"])
        self.assertEqual([heading for heading, _ in payload.sections], [
            "1. unaccounted summary:", "2. mrn summary:", "3. po summary:",
            "4. Loans & Advance, IOCL, TDS and Other:"])
        self.assertEqual([label for label, _ in payload.downloads], list(auto_mail.LABELS.values()))
        self.assertEqual(payload.css, [".x{}"])
        self.assertEqual(payload.detail["ageing_rows"], 2)
        self.assertEqual(payload.detail["unmapped"], [{"category": auto_mail.NO_LOCATION, "items": ["NEW-SITE"]}])
        self.assertIn("5. Payables Ageing Report as on 17-Dec-2026", payload.values["report_list"])

    def test_only_the_reports_the_schedule_picks_are_read(self):
        payload = self.build(reports=("mrn",))
        self.assertEqual(self.calls["fetches"], 0)
        self.assertEqual(self.attached(payload), ["mrn report.xlsx"])
        self.assertEqual(payload.sections[0][0], "")

        self.calls = {"fetches": 0}
        payload = self.build(reports=("ageing",))
        self.assertNotIn("expense", self.calls)
        self.assertNotIn("loans_rows", self.calls)
        self.assertEqual(self.attached(payload), ["RDC Payables Ageing Report as on 17.12.2026.xlsx"])
        self.assertEqual(payload.sections, [])

    def test_a_report_with_no_rows_is_left_out_and_noted(self):
        self.expense_labels = ["unaccounted"]
        payload = self.build(reports=("unaccounted", "mrn"))
        self.assertEqual(self.attached(payload), ["unaccounted report.xlsx"])
        self.assertEqual(payload.values["report_list"], "Unaccounted transactions till Dec-26")
        self.assertEqual(payload.notes, ["Pending MRN: nothing up to Dec-26."])

    def test_nothing_at_all_holds_the_mail(self):
        self.expense_labels, self.payable_rows = [], []
        payload = self.build()
        self.assertIn("Nothing to send", payload.hold_reason)
        self.assertEqual(payload.attachment_groups, [])

    def test_missing_mappings_hold_the_mail_when_asked(self):
        self.expense_unmapped = [{"category": expense_mail.NO_LOCATION, "items": ["new-site", "OTHER"]}]
        payload = self.build(send_when_unmapped=False)
        self.assertEqual(payload.hold_reason, f"Not sent: {auto_mail.NO_LOCATION}: 2.")
        self.assertEqual(payload.attachment_groups, [])
        self.assertTrue(self.calls["expense"]["send_when_unmapped"])      # the hold is decided once, here

    def test_a_failure_leaves_no_folder_behind(self):
        def broken(*_, **__):
            raise auto_mail.oracledb.DatabaseError("ORA-12170")

        self.fake_fetch = broken
        with self.assertRaisesRegex(jobs.JobUserError, "ORA-12170"):
            self.build()
        self.assertEqual(set(auto_mail.SCRATCH_DIR.glob("mail-creditors-*")),
                         {p for p in self.before if p.name.startswith("mail-creditors-")})

    def test_cancel_stops_the_build(self):
        cancel = threading.Event()
        cancel.set()
        with (patch.object(auto_mail.expense_mail, "build", self.fake_expense),
              patch.object(auto_mail.payables_fetch, "configured", return_value=True),
              patch.object(auto_mail.payables_fetch, "fetch", return_value=(["n"], []))):
            with self.assertRaises(jobs.JobCancelled):
                auto_mail.build({"reports": ("mrn", "ageing")}, cancel_event=cancel)


class RegistrationTests(unittest.TestCase):
    def test_the_application_is_one_that_can_be_granted(self):
        self.assertIn(APP, permissions.APP_KEYS)
        self.assertEqual(permissions.APP_LABELS[APP], "Creditors Reports Auto Mailer")

    def test_the_queue_accepts_the_mail_jobs_and_the_scheduler_starts_them(self):
        for job in (auto_mail.run_auto_mail_job, auto_mail.run_preview_job):
            self.assertIn(jobs._task_name(job), jobs._ALLOWED_TASKS)
        self.assertIs(mail._job_for(APP), auto_mail.run_auto_mail_job)

    def test_schedules_offer_the_five_reports_and_a_cut_off_month(self):
        spec = mail.SPECS[APP]
        self.assertTrue(spec.per_schedule and spec.fixed_sender and spec.month and spec.month_cutoff)
        self.assertEqual(tuple(key for key, _ in spec.report_choices), auto_mail.ALL_REPORTS)
        row = SimpleNamespace(app_key=APP, ageing=False, unapplied=True, untagged=False, report_4=False,
                              report_5=True)
        self.assertEqual(mail_schedules.reports_selected(row), ("mrn", "ageing"))
        self.assertIn(APP, mapping_alerts.APPS)


if __name__ == "__main__":
    unittest.main()
