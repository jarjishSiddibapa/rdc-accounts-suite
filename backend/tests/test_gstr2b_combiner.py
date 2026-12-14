"""Progress-reporting coverage for GSTR2B's _write_sheet: same gap class
as the ERP converter before its fix - the per-tab row-write loop had no
progress feedback at all, so a tab with many rows would go completely
silent between the "Writing output workbook..." and "Saved" log lines
(the only two messages logged around the entire multi-tab write). The
router's _LogQueue nudges the job's progress fraction on every log_q.put
call, so periodic writes from inside the row loop are enough to keep it
moving without any new plumbing.
"""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import pandas as pd
from openpyxl import Workbook

from app.jobs import JobUserError
from app.services.gstr2b.combiner import _dedupe_uploads, _write_sheet, run_combine


def _gstr_workbook(path):
    """Smallest file that still counts as a GSTR-2B export: it has the B2B sheet."""
    wb = Workbook()
    wb.active.title = "B2B"
    wb.active["A1"] = "Goods and Services Tax - GSTR-2B"
    wb.save(path)


class _LogQueue:
    def __init__(self):
        self.messages = []

    def put(self, item):
        self.messages.append(item)


class WriteSheetProgressTests(unittest.TestCase):
    def test_logs_periodic_progress_during_a_large_write(self):
        df = pd.DataFrame({"A": range(500), "B": [f"row-{i}" for i in range(500)]})
        wb = Workbook()
        ws = wb.active
        ws.title = "B2B"
        log_q = _LogQueue()

        _write_sheet(ws, df, log_q=log_q)

        progress_messages = [m for tag, m in log_q.messages if "writing row" in m]
        self.assertGreater(len(progress_messages), 1, "expected more than one progress update")
        self.assertIn("B2B", progress_messages[0])
        self.assertIn("500/500", progress_messages[-1])

    def test_without_log_q_is_unaffected(self):
        df = pd.DataFrame({"A": range(5)})
        wb = Workbook()
        ws = wb.active
        _write_sheet(ws, df)
        self.assertEqual(ws.cell(row=2, column=1).value, 0)

    def test_empty_dataframe_writes_only_the_header(self):
        df = pd.DataFrame(columns=["A", "B"])
        wb = Workbook()
        ws = wb.active
        log_q = _LogQueue()
        _write_sheet(ws, df, log_q=log_q)
        self.assertEqual(ws.cell(row=1, column=1).value, "A")
        self.assertEqual(log_q.messages, [])


class DedupeUploadsTests(unittest.TestCase):
    def test_drops_byte_identical_uploads_regardless_of_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "a.xlsx"
            b = Path(tmp) / "differently-named.xlsx"
            c = Path(tmp) / "c.xlsx"
            a.write_bytes(b"same content")
            b.write_bytes(b"same content")
            c.write_bytes(b"different content")
            log_q = _LogQueue()

            kept = _dedupe_uploads(
                [("a.xlsx", str(a)), ("differently-named.xlsx", str(b)), ("c.xlsx", str(c))],
                log_q,
            )

            self.assertEqual([name for name, _ in kept], ["a.xlsx", "c.xlsx"])
            warnings = [msg for tag, msg in log_q.messages if tag == "warn"]
            self.assertEqual(len(warnings), 1)
            self.assertIn("differently-named.xlsx", warnings[0])
            self.assertIn("duplicate content of a.xlsx", warnings[0])

    def test_drops_same_filename_uploads_even_with_different_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "a.xlsx"
            b = Path(tmp) / "b.xlsx"
            a.write_bytes(b"content one")
            b.write_bytes(b"content two")
            log_q = _LogQueue()

            kept = _dedupe_uploads([("same.xlsx", str(a)), ("SAME.xlsx", str(b))], log_q)

            self.assertEqual(len(kept), 1)
            warnings = [msg for tag, msg in log_q.messages if tag == "warn"]
            self.assertEqual(len(warnings), 1)
            self.assertIn("SAME.xlsx", warnings[0])
            self.assertIn("duplicate filename", warnings[0])

    def test_distinct_filenames_and_content_are_both_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "a.xlsx"
            b = Path(tmp) / "b.xlsx"
            a.write_bytes(b"content one")
            b.write_bytes(b"content two")
            log_q = _LogQueue()

            kept = _dedupe_uploads([("a.xlsx", str(a)), ("b.xlsx", str(b))], log_q)

            self.assertEqual(len(kept), 2)
            self.assertEqual(log_q.messages, [])


class RunCombinePreflightMappingCheckTests(unittest.TestCase):
    def test_returns_early_without_writing_when_a_state_code_is_unresolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "092026_27ABCDE1234F1Z5_GSTR2B_28092026.xlsx"
            _gstr_workbook(src)
            output_path = Path(tmp) / "combined.xlsx"
            log_q = _LogQueue()

            result = run_combine([(src.name, str(src))], output_path, {}, log_q)

        self.assertTrue(result["needs_mapping_fix"])
        self.assertEqual(result["unresolved_state_codes"], [27])
        self.assertEqual(result["files"], 1)
        self.assertNotIn("output_path", result)
        self.assertFalse(output_path.exists())

    def test_unresolved_state_codes_are_written_anyway_when_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "092026_27ABCDE1234F1Z5_GSTR2B_28092026.xlsx"
            _gstr_workbook(src)
            output_path = Path(tmp) / "combined.xlsx"

            result = run_combine([(src.name, str(src))], output_path, {}, _LogQueue(), allow_unresolved=True)

            self.assertFalse(result["needs_mapping_fix"])
            self.assertEqual(result["unresolved_state_codes"], [27])
            self.assertTrue(result["allowed_unmapped"])
            self.assertTrue(output_path.exists())

    def test_writes_the_workbook_when_every_state_code_is_known(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "092026_27ABCDE1234F1Z5_GSTR2B_28092026.xlsx"
            _gstr_workbook(src)
            output_path = Path(tmp) / "combined.xlsx"
            log_q = _LogQueue()

            result = run_combine([(src.name, str(src))], output_path, {27: "Maharashtra"}, log_q)

            self.assertFalse(result["needs_mapping_fix"])
            self.assertEqual(result["unresolved_state_codes"], [])
            self.assertEqual(result["output_path"], str(output_path))
            self.assertTrue(output_path.exists())

            from openpyxl import load_workbook
            written = load_workbook(output_path)
            self.assertEqual(written.sheetnames[0], "Summary")
            # the uploaded file's state gets a Summary row even though it has no data rows
            self.assertEqual(written["Summary"]["B4"].value, "Maharashtra")


class RunCombineBadInputTests(unittest.TestCase):
    def _run(self, name, writer):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / name
            writer(src)
            log_q = _LogQueue()
            try:
                run_combine([(src.name, str(src))], Path(tmp) / "combined.xlsx", {27: "Maharashtra"}, log_q)
            except JobUserError as exc:
                return str(exc), log_q.messages
            return None, log_q.messages

    def test_damaged_file_is_skipped_with_the_reason(self):
        _, messages = self._run("092026_27ABCDE1234F1Z5_GSTR2B_28092026.xlsx",
                                lambda p: p.write_bytes(b"PK truncated"))
        self.assertTrue(any(tag == "error" and "looks damaged" in m for tag, m in messages))

    def test_workbook_without_gstr_sheets_is_rejected_naming_its_sheets(self):
        def other(p):
            wb = Workbook()
            wb.active.title = "Sales"
            wb.save(p)
        error, messages = self._run("092026_27ABCDE1234F1Z5_GSTR2B_28092026.xlsx", other)
        self.assertIsNotNone(error)
        self.assertTrue(any("none of the GSTR-2B sheets" in m and "Sales" in m for _, m in messages))

    def test_csv_is_not_a_gstr_workbook(self):
        _, messages = self._run("092026_27ABCDE1234F1Z5_GSTR2B_28092026.xlsx",
                                lambda p: p.write_text("a,b\n1,2\n"))
        self.assertTrue(any("not a GSTR-2B workbook" in m for _, m in messages))

    def test_badly_named_file_explains_the_expected_name(self):
        _, messages = self._run("my gst file.xlsx", _gstr_workbook)
        self.assertTrue(any("MMYYYY_SSGSTIN_GSTR2B_DDMMYYYY" in m for _, m in messages))

    def test_other_excel_flavours_are_accepted(self):
        import shutil
        fixtures = Path(__file__).parent / "fixtures"
        for ext in ("xls", "xlsb"):
            with tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / f"092026_27ABCDE1234F1Z5_GSTR2B_28092026.{ext}"
                shutil.copyfile(fixtures / f"gstr_sample.{ext}", src)
                result = run_combine([(src.name, str(src))], Path(tmp) / "c.xlsx", {27: "Maharashtra"}, _LogQueue())
                self.assertFalse(result["needs_mapping_fix"])
                self.assertEqual(result["files"], 1)


if __name__ == "__main__":
    unittest.main()


class DateColumnsAreRealDatesTests(unittest.TestCase):
    """The portal's date columns are read as text; the combined workbook holds them as Excel dates."""

    def _portal_file(self, path, invoice_dates, filing_dates):
        wb = Workbook()
        ws = wb.active
        ws.title = "B2B"
        ws["A1"] = "Goods and Services Tax - GSTR-2B"
        headers = ["GSTIN of supplier", "Invoice number", "Invoice date", "Invoice Value(₹)", "GSTR-1 Filing Date"]
        for column, header in enumerate(headers, start=1):
            ws.cell(6, column, header)                      # the leaf header row (grid row 5)
        for offset, (invoice_date, filing_date) in enumerate(zip(invoice_dates, filing_dates)):
            for column, value in enumerate(["27AAAAA0000A1Z5", f"INV/{offset}", invoice_date, 100 + offset, filing_date], start=1):
                ws.cell(8 + offset, column, value)          # data from grid row 7
        wb.save(path)

    def _combine(self, directory, invoice_dates, filing_dates):
        import openpyxl
        source = Path(directory) / "082026_27ABCDE1234F1Z5_GSTR2B_14092026.xlsx"
        self._portal_file(source, invoice_dates, filing_dates)
        output = Path(directory) / "combined.xlsx"
        run_combine([(source.name, str(source))], output, {27: "Maharashtra"}, _LogQueue())
        ws = openpyxl.load_workbook(output)["B2B"]
        headers = [c.value for c in ws[1]]
        return ws, headers

    def test_text_dates_become_real_excel_dates(self):
        import datetime as dt
        with tempfile.TemporaryDirectory() as directory:
            ws, headers = self._combine(directory, ["17-10-2025", "01-11-2025"], ["14-11-2025", None])
            invoice, filing = headers.index("Invoice date") + 1, headers.index("GSTR-1 Filing Date") + 1
            self.assertEqual([ws.cell(r, invoice).value for r in (2, 3)], [dt.datetime(2025, 10, 17), dt.datetime(2025, 11, 1)])
            self.assertEqual(ws.cell(2, invoice).number_format, "dd-mmm-yyyy")
            self.assertEqual(ws.cell(2, filing).value, dt.datetime(2025, 11, 14))
            self.assertIsNone(ws.cell(3, filing).value)
            self.assertEqual(ws.cell(2, headers.index("Invoice number") + 1).value, "INV/0")   # other text untouched

    def test_a_value_that_is_no_date_stays_as_it_came_and_the_others_are_dates(self):
        with tempfile.TemporaryDirectory() as directory:
            ws, headers = self._combine(directory, ["17-10-2025", "TBD"], ["14-11-2025", "14-11-2025"])
            invoice = headers.index("Invoice date") + 1
            self.assertEqual([ws.cell(r, invoice).value for r in (2, 3)], [datetime(2025, 10, 17), "TBD"])
