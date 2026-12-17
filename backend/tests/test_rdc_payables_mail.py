"""The automatic mail of the Loans & Advance, IOCL, TDS Report: always last month's cut-off and the fixed file name,
built from the ERP like the page's own report, with missing mappings held or alerted. No ERP and no mail here."""

import asyncio
import io
import re
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import openpyxl

from app import jobs
from app.routers import rdc_payables
from app.services import mail_schedules, mapping_alerts
from app.services import scheduled_report_mail as mail
from app.services.rdc_payables import auto_mail, report

TODAY = date(2026, 12, 16)
HEADERS = ["Vendor Name", "Vendor Number", "Invoice Number", "Invoice Date", "Header GL Date", "Invoice Type",
           "Vendor Site Code", "Distribution Account", "Accounted Outstanding Amount"]


def bill(number, site, amount, gl="10-Nov-2026"):
    return ["ACME", "101", number, "05-Nov-2026", gl, "Standard", site, "01.01.111.0000", amount]


MAPPINGS = ({"SITE-A": {"Region": "West", "Accounts Incharge": "Asha"},
             "SITE-B": {"Region": "North", "Accounts Incharge": ""}}, {}, set(), {}, {}, {})


class CutoffAndNameTests(unittest.TestCase):
    def test_the_cut_off_is_always_the_month_before_the_run(self):
        self.assertEqual(report.last_month(date(2026, 12, 16)), (2026, 11))
        self.assertEqual(report.last_month(date(2027, 1, 1)), (2026, 12))
        self.assertEqual(report.last_month(date(2028, 3, 31)), (2028, 2))

    def test_the_file_name(self):
        self.assertEqual(report.filename(2026, 11, TODAY),
                         "Loans and Advance, IOCL, TDS, Other till Nov-26 as on 16.12.2026.xlsx")

    def test_the_page_is_told_both_and_the_upload_takes_neither(self):
        with patch.object(rdc_payables, "now_ist", return_value=datetime(2026, 12, 16, 10, 0)):
            self.assertEqual(rdc_payables.report_info(), {
                "cutoff_month": "2026-11", "cutoff_label": "November 2026",
                "filename": "Loans and Advance, IOCL, TDS, Other till Nov-26 as on 16.12.2026.xlsx"})
        parameters = rdc_payables.submit_process.__code__.co_varnames[:rdc_payables.submit_process.__code__.co_argcount]
        self.assertEqual(parameters, ("file", "allow_unmapped", "user"))

    def test_an_upload_is_queued_with_last_month_and_the_fixed_name(self):
        queued = {}

        async def saved(*_):
            return Path("x.xls")

        def submit(function, *args, **kwargs):
            queued["args"] = args
            return "job"

        with (patch.object(rdc_payables, "now_ist", return_value=datetime(2026, 12, 16, 10, 0)),
              patch.object(rdc_payables, "save_upload", saved), patch.object(rdc_payables, "submit_job", submit)):
            asyncio.run(rdc_payables.submit_process(file=None, allow_unmapped=False, user=SimpleNamespace(id=1)))
        self.assertEqual(queued["args"][2:], (
            2026, 11, "Loans and Advance, IOCL, TDS, Other till Nov-26 as on 16.12.2026.xlsx"))


class BuildTests(unittest.TestCase):
    def build(self, rows, send_when_unmapped=True, mappings=MAPPINGS):
        with (patch.object(auto_mail, "today_ist", return_value=TODAY),
              patch.object(auto_mail.erp_fetch, "configured", return_value=True),
              patch.object(auto_mail.erp_fetch, "fetch", return_value=(HEADERS, rows)),
              patch.object(auto_mail.erp_fetch, "export_rows", side_effect=lambda names, data: data),
              patch.object(auto_mail.erp_fetch, "write_export",
                           side_effect=lambda path, data: Path(path).write_text("x", encoding="utf-8")),
              patch.object(auto_mail.processor, "parse_html_report", return_value=(HEADERS, rows)),
              patch.object(auto_mail.mapping_store, "load_all", return_value=mappings),
              patch.object(auto_mail, "SessionLocal", return_value=SimpleNamespace(close=lambda: None))):
            payload = auto_mail.build({"send_when_unmapped": send_when_unmapped})
        self.addCleanup(lambda: [__import__("shutil").rmtree(p, ignore_errors=True) for p in payload.cleanup])
        return payload

    def test_the_workbook_the_table_and_the_placeholders(self):
        payload = self.build([bill("IOC-1", "SITE-A", "-1234.60"), bill("LATER", "SITE-A", "-9", gl="02-Dec-2026")])
        self.assertIsNone(payload.hold_reason)
        self.assertEqual(payload.values, {"month": "Nov-26", "date": "16-Dec-2026", "rows": "1"})
        (path,), = payload.attachment_groups
        self.assertEqual(Path(path).name, "Loans and Advance, IOCL, TDS, Other till Nov-26 as on 16.12.2026.xlsx")
        self.assertEqual(openpyxl.load_workbook(path, read_only=True).sheetnames[:2], ["Main", "Summary"])
        table = payload.sections[0][1]
        for text in ("Locationwise Summary", "West", "Asha", "GRAND TOTAL", "-1,235"):
            self.assertIn(text, table)
        self.assertNotIn("=SUMIFS", table)
        self.assertNotIn("-1,234.6", table)        # whole rupees, as the sheet shows them
        self.assertNotIn("unmapped", payload.detail)

    def test_the_headings_span_their_columns_and_an_unmapped_row_is_named(self):
        payload = self.build([bill("1", "SITE-A", "-10"), bill("2", "NEW-SITE", "-20")])
        table = payload.sections[0][1]
        self.assertRegex(table, r'colspan="2">IOCL</td>')
        self.assertRegex(table, r'colspan="3">Locationwise Summary</td>')
        self.assertNotIn("border:none", table)
        self.assertIn("Less than or<br>equal to 30 Days", table)
        self.assertIn("More than<br>30 Days", table)
        self.assertEqual(table.count(">Not Mapped<"), 1)
        # every row is as wide as the sheet, once the spans are counted
        for row in table.split("<tr>")[2:]:
            cells = row.split("</tr>")[0].count("<td ")
            spanned = sum(int(n) - 1 for n in re.findall(r'colspan="(\d+)"', row))
            self.assertEqual(cells + spanned, 15)

    def test_missing_mappings_are_reported_and_the_mail_still_goes(self):
        payload = self.build([bill("1", "NEW-SITE", "-10"), bill("2", "SITE-B", "-20")])
        self.assertIsNone(payload.hold_reason)
        self.assertEqual(payload.detail["unmapped"], [
            {"category": auto_mail.NO_REGION, "items": ["NEW-SITE"]},
            {"category": auto_mail.NO_INCHARGE, "items": ["North"]}])

    def test_missing_mappings_hold_the_mail_when_asked(self):
        payload = self.build([bill("1", "NEW-SITE", "-10")], send_when_unmapped=False)
        self.assertEqual(payload.hold_reason, f"Not sent: {auto_mail.NO_REGION}: 1.")
        self.assertEqual(payload.attachment_groups, [])

    def test_nothing_to_send(self):
        self.assertIn("no open supplier bills", self.build([]).hold_reason)
        self.assertIn("no rows up to Nov-26", self.build([bill("1", "SITE-A", "-9", gl="02-Dec-2026")]).hold_reason)

    def test_a_failed_erp_read_leaves_no_folder_behind(self):
        before = set(auto_mail.SCRATCH_DIR.glob("mail-payables-*"))
        with (patch.object(auto_mail.erp_fetch, "configured", return_value=True),
              patch.object(auto_mail.erp_fetch, "fetch", side_effect=auto_mail.oracledb.DatabaseError("ORA-12170"))):
            with self.assertRaisesRegex(jobs.JobUserError, "ORA-12170"):
                auto_mail.build({})
        self.assertEqual(set(auto_mail.SCRATCH_DIR.glob("mail-payables-*")), before)


class RegistrationTests(unittest.TestCase):
    def test_the_queue_accepts_the_mail_jobs(self):
        for job in (auto_mail.run_auto_mail_job, auto_mail.run_preview_job):
            self.assertIn(jobs._task_name(job), jobs._ALLOWED_TASKS)

    def test_the_scheduler_starts_this_applications_job(self):
        self.assertIs(mail._job_for("rdc-payables"), auto_mail.run_auto_mail_job)

    def test_schedules_and_the_alert_know_the_application(self):
        spec = mail.SPECS["rdc-payables"]
        self.assertTrue(spec.per_schedule and spec.fixed_sender and spec.scheduled)
        self.assertFalse(spec.month)               # the cut-off month cannot be chosen
        self.assertIn("rdc-payables", mapping_alerts.APPS)
        subject, body = mapping_alerts.compose(
            "rdc-payables", "Morning", "sent", None, [{"category": auto_mail.NO_REGION, "items": ["X"]}])
        self.assertIn("Loans & Advance", subject)
        self.assertIn("Mapping tables of the Loans &amp; Advance", body)
        self.assertIn("blank Region or Accounts Incharge", body)


if __name__ == "__main__":
    unittest.main()
