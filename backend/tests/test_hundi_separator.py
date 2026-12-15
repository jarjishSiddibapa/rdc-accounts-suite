"""RDC HUNDI number & Party Name Separator.

All descriptions here are made up in the bank's layouts; no real statement data is used.
"""

import asyncio
import io
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from app.jobs import JobUserError
from app.services import hundi_separator as hs
from app.services.hundi_separator import statement as st

NEFT = "NEFT - ABCD0001234 - CX00000000AB12CD - 1001260000123 - 123456789012 -  SAMPLE TRADERS"
FT = "FT   ABCD0004321 - 2100000001 - 1001260000124 - 50200000000001 -  M/S SAMPLE CONSTRUCTIONS"
REFUND = "NEFT  - ABCD0001234 - 26000000001 - 10200000001 - Some Person"
RTGS = "RTGS Cr-ABCD0001234-DEMO INFRA LIMITED-RDC-DEMOR22026120100000001"
FIXTURES = Path(__file__).parent / "fixtures"


class SplittingRules(unittest.TestCase):
    def test_neft_hundi_is_the_fourth_field_and_the_party_the_rest(self):
        row = hs.split_description(NEFT)
        self.assertEqual((row.kind, row.hundi, row.party, row.remark), ("NEFT", "1001260000123", "SAMPLE TRADERS", ""))

    def test_ft_hundi_is_the_thirteen_digit_number_after_the_bank_reference(self):
        row = hs.split_description(FT)
        self.assertEqual((row.kind, row.hundi, row.party, row.remark),
                         ("FT", "1001260000124", "M/S SAMPLE CONSTRUCTIONS", ""))

    def test_a_party_name_holding_a_dash_is_kept_whole(self):
        row = hs.split_description("FT   WXYZ0000999 - 2100000002 - 2002260000001 - 50200000000002 -  ACME CHEMICALS PVT LTD - CHN")
        self.assertEqual(row.party, "ACME CHEMICALS PVT LTD - CHN")
        row = hs.split_description("NEFT - WXYZ0000999 - CX0000000000ZZ11 - 2002260000002 - 99887766 -  DEMO ENTERPRISE - GUW")
        self.assertEqual((row.hundi, row.party), ("2002260000002", "DEMO ENTERPRISE - GUW"))

    def test_spacing_and_case_do_not_matter(self):
        row = hs.split_description("  neft  -  ABCD0001234  -  CX1  -  3003260000005  -  42  -   Lower Case Co  ")
        self.assertEqual((row.kind, row.hundi, row.party), ("NEFT", "3003260000005", "Lower Case Co"))
        row = hs.split_description("ft ABCD0R12345 - 2100000003 - 3003260000006 - 5020 - Mixed Co")
        self.assertEqual((row.kind, row.hundi), ("FT", "3003260000006"))

    def test_a_neft_line_with_five_parts_has_no_hundi_but_keeps_the_party(self):
        row = hs.split_description(REFUND)
        self.assertEqual((row.hundi, row.party, row.remark), ("", "Some Person", hs.REMARK_SHORT_NEFT))

    def test_other_layouts_are_not_split(self):
        for text in ("FT-FT BNG TO CC10000000000001 - DEMO CONCRETE LIMITED",
                     "FT - C00000000000000001 -  - 50200000000003 - DEMO PVT LTD",
                     "ACH D- TP ACH DEMO BANK-1234567890", RTGS, "CHQ DEP - - CTS CLG2 - DEMO BRANCH"):
            row = hs.split_description(text)
            self.assertEqual((row.kind, row.hundi, row.party, row.remark), ("other", "", "", ""), text)

    def test_too_few_parts_and_a_hundi_that_is_not_a_number_are_flagged(self):
        self.assertEqual(hs.split_description("NEFT - ABCD0001234 - X").remark, hs.REMARK_SHORT)
        self.assertEqual(hs.split_description("FT   ABCD0001234 - 2100000001 - 100126").remark, hs.REMARK_SHORT)
        row = hs.split_description("NEFT - ABCD0001234 - CX1 - AB1234 - 42 - Name Co")
        self.assertEqual((row.hundi, row.remark), ("AB1234", hs.REMARK_NOT_NUMBER))

    def test_blank_and_numeric_cells(self):
        self.assertEqual(hs.split_description(None).kind, "")
        self.assertEqual(hs.split_description(float("nan")).description, "")
        self.assertEqual(hs.split_description("   ").kind, "")
        self.assertEqual(hs.split_description(12345).kind, "other")

    def test_the_whole_number_rule(self):
        self.assertEqual(st.doc_value("1001260000123"), 1001260000123)
        self.assertEqual(st.doc_value("0012"), "0012")
        self.assertEqual(st.doc_value("1234567890123456"), "1234567890123456")
        self.assertEqual(st.doc_value("AB12"), "AB12")

    def test_the_party_heading_is_found_even_misspelt(self):
        for text in ("Bank Party Name", "Bank Pafrty Name", "BANK PARTY NAME"):
            self.assertTrue(st._is_party(text), text)
        for text in ("ERP Party Name", "Bank Name", "Party Name"):
            self.assertFalse(st._is_party(text), text)


def _statement(path: Path, party_heading="Bank Pafrty Name", with_doc=True):
    """A statement in the bank's layout: two balance rows, headings on row 3, then entries; plus a raw sheet."""
    wb = Workbook()
    ws = wb.active
    ws.title = "01-04.12.2026"
    ws.append(["Opening Balance", "-100.00"])
    ws.append(["Closing Balance", 250.5])
    headings = ["Reference No.", "Transaction Date", "Transaction Description", "RECEIPT", party_heading, "ERP Party Name"]
    if with_doc:
        headings.append("ERP Doc No")
    ws.append(headings)
    for cell in ws[3]:
        cell.fill = PatternFill("solid", fgColor="D9D9D9")
        cell.font = Font(name="Arial", size=10)
    ws.append(["R1", datetime(2026, 12, 1), NEFT, 100.0])
    ws.append(["R2", datetime(2026, 12, 1), RTGS, 200.0, "kept as typed", "MY ERP NAME", "MY DOC"])
    ws.append(["R3", datetime(2026, 12, 2), None, 0])
    ws.append(["R4", datetime(2026, 12, 2), FT, 300.0, "old text-to-columns", "x"])
    ws.append(["R5", datetime(2026, 12, 3), REFUND, 50.0])
    ws.column_dimensions["C"].width = 90
    raw = wb.create_sheet("01-04.12.2026 (2)")
    raw.append(["Account Number"])
    raw.append(["Transaction Date", "Transaction Description"])
    raw.append([datetime(2026, 12, 1), NEFT])
    wb.save(path)
    return path


class FillingTheStatement(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def _fill(self, src, **kw):
        out = self.dir / "out.xlsx"
        return st.fill_statement(src, out, **kw), load_workbook(out)

    def test_party_and_hundi_go_into_their_columns_and_nothing_else_changes(self):
        result, wb = self._fill(_statement(self.dir / "s.xlsx"))
        self.assertEqual((result.sheet, result.heading_row), ("01-04.12.2026", 3))
        self.assertEqual(result.sheets_with_column, ["01-04.12.2026", "01-04.12.2026 (2)"])
        self.assertEqual([r for r, _ in result.filled], [4, 7, 8])
        self.assertEqual(result.added_headings, [])
        self.assertEqual(wb.sheetnames, ["01-04.12.2026", "01-04.12.2026 (2)"])
        ws = wb["01-04.12.2026"]
        self.assertEqual([c.value for c in ws[3]],
                         ["Reference No.", "Transaction Date", "Transaction Description", "RECEIPT", "Bank Party Name",
                          "ERP Party Name", "ERP Doc No"])   # the misspelt heading is written correctly
        self.assertEqual((ws["E4"].value, ws["G4"].value, ws["G4"].number_format), ("SAMPLE TRADERS", 1001260000123, "0"))
        self.assertEqual((ws["E7"].value, ws["F7"].value, ws["G7"].value),
                         ("M/S SAMPLE CONSTRUCTIONS", "x", 1001260000124))            # other cells untouched
        self.assertEqual((ws["E8"].value, ws["G8"].value), ("Some Person", None))     # a refund: no HUNDI number
        self.assertEqual([c.value for c in ws[5]][4:], ["kept as typed", "MY ERP NAME", "MY DOC"])  # RTGS row as it was
        self.assertEqual((ws["A1"].value, ws["B1"].value, ws["B2"].value), ("Opening Balance", "-100.00", 250.5))
        self.assertIsInstance(ws["B4"].value, datetime)                                # real dates stay dates
        self.assertEqual(ws["C3"].fill.fgColor.rgb, "00D9D9D9")
        self.assertLess(ws.column_dimensions["C"].width, 90)      # widths are fitted, like every output
        self.assertEqual(hs.counts(result.rows), {"rows": 5, "neft": 2, "ft": 1, "other": 1, "blank": 1,
                                                  "split": 2, "check": 1})

    def test_a_chosen_sheet_is_used(self):
        result, wb = self._fill(_statement(self.dir / "s.xlsx"), sheet="01-04.12.2026 (2)")
        ws = wb["01-04.12.2026 (2)"]
        self.assertEqual(result.added_headings, ["Bank Party Name", "ERP Doc No"])
        self.assertEqual([c.value for c in ws[2]], ["Transaction Date", "Transaction Description", "Bank Party Name",
                                                    "ERP Doc No"])
        self.assertEqual((ws["C3"].value, ws["D3"].value), ("SAMPLE TRADERS", 1001260000123))
        self.assertEqual(wb["01-04.12.2026"]["E3"].value, "Bank Pafrty Name")   # the other sheet is not touched
        with self.assertRaises(JobUserError):
            self._fill(_statement(self.dir / "s.xlsx"), sheet="Nope")

    def test_a_missing_column_is_added_after_the_last_heading(self):
        result, wb = self._fill(_statement(self.dir / "s.xlsx", with_doc=False))
        ws = wb.active
        self.assertEqual(result.added_headings, ["ERP Doc No"])
        self.assertEqual((ws["G3"].value, ws["G4"].value), ("ERP Doc No", 1001260000123))
        self.assertEqual(ws["G3"].fill.fgColor.rgb, "00D9D9D9")                          # styled like the headings

    def test_a_csv_or_a_plain_list_gets_the_two_columns(self):
        csv = self.dir / "list.csv"
        csv.write_text(f"Transaction Description\n{NEFT}\n{RTGS}\n{FT}\n", encoding="utf-8")
        result, wb = self._fill(csv)
        ws = wb.active
        self.assertEqual([c.value for c in ws[1]], ["Transaction Description", "Bank Party Name", "ERP Doc No"])
        self.assertEqual([c.value for c in ws[4]], [FT, "M/S SAMPLE CONSTRUCTIONS", 1001260000124])
        self.assertIsNone(ws["B3"].value)
        csv.write_text(f"{NEFT}\n{FT}\n", encoding="utf-8")                   # no heading at all
        result, wb = self._fill(csv)
        self.assertEqual([c.value for c in wb.active[1]], ["Transaction Description", "Bank Party Name", "ERP Doc No"])
        self.assertEqual(wb.active["C2"].value, 1001260000123)

    def test_a_file_without_the_column_is_refused_with_a_clear_message(self):
        wb = Workbook()
        wb.active.append(["Date", "Narration", "Amount"])
        wb.active.append(["x", NEFT, 1])
        path = self.dir / "wrong.xlsx"
        wb.save(path)
        with self.assertRaises(JobUserError) as caught:
            st.fill_statement(path, self.dir / "o.xlsx", shown_name="wrong.xlsx")
        self.assertIn("Transaction Description", str(caught.exception))
        self.assertIn("wrong.xlsx", str(caught.exception))

    def test_an_old_xls_without_the_column_is_refused(self):
        with self.assertRaises(JobUserError) as caught:
            st.fill_statement(FIXTURES / "tally_export.xls", self.dir / "o.xlsx", shown_name="tally.xls")
        self.assertIn("Transaction Description", str(caught.exception))

    def test_an_old_xls_is_copied_with_every_sheet_value_and_date(self):
        import xlrd

        src = FIXTURES / "aging_sample.xls"
        book = xlrd.open_workbook(str(src), formatting_info=True)
        sheet = book.sheet_by_index(0)
        # treat column A of the first sheet as the description column, so the copy path runs on a real .xls
        layout = st.Layout(heading_row=0, desc_col=0, party_col=None, doc_col=None, last_heading_col=sheet.ncols - 1)
        out = self.dir / "copy.xlsx"
        with mock.patch.object(st, "_layout", side_effect=lambda rows: layout):
            result = st.fill_statement(src, out)
        self.assertEqual(result.added_headings, ["Bank Party Name", "ERP Doc No"])
        copy = load_workbook(out)
        self.assertEqual(copy.sheetnames, book.sheet_names())
        for index, sh in enumerate(book.sheets()):
            ws = copy.worksheets[index]
            for r in range(sh.nrows):
                for c in range(sh.ncols):
                    kind, value = sh.cell_type(r, c), sh.cell_value(r, c)
                    got = ws.cell(row=r + 1, column=c + 1).value
                    if kind == xlrd.XL_CELL_DATE:
                        self.assertEqual(got, xlrd.xldate.xldate_as_datetime(value, book.datemode), (r, c))
                    elif kind in (xlrd.XL_CELL_TEXT, xlrd.XL_CELL_NUMBER):
                        self.assertEqual(got, value, (sh.name, r, c))
        self.assertEqual(copy.worksheets[0].cell(row=1, column=sheet.ncols + 1).value, "Bank Party Name")

    def test_the_input_format_is_the_statement_layout_and_fills(self):
        path = self.dir / "format.xlsx"
        hs.write_template(path)
        wb = load_workbook(path)
        self.assertEqual(wb.sheetnames, ["Statement", "How to fill"])
        self.assertEqual([c.value for c in wb["Statement"][3]], list(hs.TEMPLATE_HEADINGS))
        self.assertIsInstance(wb["Statement"]["C4"].value, datetime)
        result, filled = self._fill(path)
        ws = filled["Statement"]
        self.assertEqual([(ws.cell(r, 12).value, ws.cell(r, 14).value) for r in (4, 5, 6)],
                         [("SAMPLE TRADERS", 1001260000123), ("M/S SAMPLE CONSTRUCTIONS", 1001260000124), (None, None)])


class Routes(unittest.TestCase):
    def setUp(self):
        from fastapi import UploadFile

        from app.models import User
        from app.routers import hundi_separator as routes

        self.routes, self.UploadFile = routes, UploadFile
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        patcher = mock.patch.object(routes, "_ROOT", self.dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = User(id=7, email="a@rdc.in", password_hash="x", role="user")
        self.other = User(id=8, email="b@rdc.in", password_hash="x", role="user")
        self.progress = []
        self.jobs = []

        def submit(fn, *args, owner_id):  # the job runs at once here, as the worker would run it
            self.jobs.append((fn.__name__, owner_id))
            try:
                return {"result": fn(*args, progress_cb=lambda f, p: self.progress.append((f, p)))}
            except self.routes.JobUserError as exc:
                return {"error": str(exc)}

        patcher = mock.patch.object(routes, "submit_job", submit)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _upload(self, name, data: bytes, sheet=None, user=None):
        """-> the finished job's result; a job error is raised as JobUserError."""
        upload = self.UploadFile(filename=name, file=io.BytesIO(data))
        job = asyncio.run(self.routes.process(upload, sheet, user or self.user))["job_id"]
        if "error" in job:
            raise self.routes.JobUserError(job["error"])
        return job["result"]

    def test_registered_under_its_app_key(self):
        from app import main, permissions

        self.assertIn("hundi-party-separator", permissions.APP_KEYS)
        self.assertEqual(permissions.APP_LABELS["hundi-party-separator"], "RDC HUNDI number & Party Name Separator")
        self.assertIs(main.hundi_separator.router, self.routes.router)
        paths = {getattr(r, "path", "") for r in self.routes.router.routes}
        for tail in ("/template", "/process", "/jobs/{job_id}", "/jobs/{job_id}/cancel", "/download/{token}"):
            self.assertIn("/api/tools/hundi-party-separator" + tail, paths)

    def test_process_then_download(self):
        data = _statement(self.dir / "made.xlsx").read_bytes()
        result = self._upload("HDFC Bank Dec.xlsx", data)
        self.assertEqual(result["counts"]["split"], 2)
        self.assertEqual(result["download_name"], "HDFC Bank Dec - HUNDI filled.xlsx")
        self.assertEqual((result["sheet"], result["heading_row"]), ("01-04.12.2026", 3))
        self.assertEqual([(r["row"], r["hundi"], r["party"]) for r in result["preview"]],
                         [(4, "1001260000123", "SAMPLE TRADERS"), (7, "1001260000124", "M/S SAMPLE CONSTRUCTIONS"),
                          (8, "", "Some Person")])
        response = self.routes.download(result["token"], self.user)
        self.assertEqual(response.filename, "HDFC Bank Dec - HUNDI filled.xlsx")
        ws = load_workbook(response.path).active
        self.assertEqual((ws["E3"].value, ws["E4"].value, ws["G4"].value, ws.max_row),
                         ("Bank Party Name", "SAMPLE TRADERS", 1001260000123, 8))
        self.assertEqual([p.name for p in (self.dir / "7").iterdir() if p.name.startswith("in_")], [])  # upload removed
        # it ran as a background job of this user, and the progress went up to 100%
        self.assertEqual(self.jobs, [("_run_job", 7)])
        fractions = [f for f, _p in self.progress]
        self.assertEqual(fractions, sorted(fractions))
        self.assertEqual(self.progress[-1], (1.0, "The statement is filled"))
        self.assertTrue(any(p.startswith("Saving the filled statement") for _f, p in self.progress))

    def test_an_xls_reports_its_rows_as_it_writes_them(self):
        import xlrd

        from app.services.hundi_separator import statement as st

        src = FIXTURES / "aging_sample.xls"
        sheet = xlrd.open_workbook(str(src), formatting_info=True).sheet_by_index(0)
        layout = st.Layout(heading_row=0, desc_col=0, party_col=None, doc_col=None, last_heading_col=sheet.ncols - 1)
        progress = []
        with mock.patch.object(st, "_layout", side_effect=lambda rows: layout), \
                mock.patch.object(st.time, "monotonic", side_effect=range(10**6)):  # every report goes through
            st.fill_statement(src, self.dir / "aging.xlsx", progress_cb=lambda f, p: progress.append((f, p)))
        phases = [p for _f, p in progress]
        self.assertEqual(phases[0], "Opening the statement...")
        self.assertIn(f"Writing the filled statement: row 1 of", " ".join(phases))
        self.assertEqual(phases[-1], "Saving the filled statement...")
        self.assertEqual([f for f, _p in progress], sorted(f for f, _p in progress))
        self.assertLess(max(f for f, _p in progress), 1.0)

    def test_progress_reports_are_thinned_out(self):
        from app.services.hundi_separator import statement as st

        seen = []
        with mock.patch.object(st.time, "monotonic", side_effect=[0.0, 0.1, 0.2, 0.3, 0.4]):
            p = st._Progress(lambda f, ph: seen.append(ph))
            p(0.1, "Writing: row 1")
            p(0.2, "Writing: row 2")        # 0.1 s later, same step: skipped
            p(0.3, "Saving...")             # a new step always goes through
            p(0.4, "Saving...")             # 0.1 s later: skipped
            p(0.5, "Writing: row 3")        # a new step again
        self.assertEqual(seen, ["Writing: row 1", "Saving...", "Writing: row 3"])
        st._Progress(None)(0.5, "nothing happens without a callback")

    def test_another_user_cannot_download_it(self):
        result = self._upload("a.csv", f"Transaction Description\n{NEFT}\n".encode())
        with self.assertRaises(self.routes.HTTPException) as caught:
            self.routes.download(result["token"], self.other)
        self.assertEqual(caught.exception.status_code, 404)
        with self.assertRaises(self.routes.HTTPException):
            self.routes.download("../../etc", self.user)

    def test_errors_come_back_as_messages(self):
        with self.assertRaises(self.routes.HTTPException) as caught:
            self._upload("notes.pdf", b"%PDF-1.4")
        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(self.jobs, [])  # refused before any job starts
        with self.assertRaises(self.routes.JobUserError) as caught:
            self._upload("two.csv", f"Date,Narration\n1,{NEFT}\n".encode())
        self.assertIn("Transaction Description", str(caught.exception))
        self.assertEqual([p.name for p in (self.dir / "7").iterdir() if p.name.startswith("in_")], [])  # upload removed

    def test_a_statement_without_neft_or_ft_rows_is_explained(self):
        with self.assertRaises(self.routes.JobUserError) as caught:
            self._upload("other.csv", f"Transaction Description\nCASH DEPOSIT\n{RTGS}\n".encode())
        self.assertIn("No NEFT or FT rows", str(caught.exception))
        self.assertEqual([p.name for p in (self.dir / "7").iterdir() if p.suffix in (".xlsx", ".json")], [])

    def test_a_cancel_stops_the_fill_and_leaves_nothing_behind(self):
        from app.jobs import JobCancelled

        data = _statement(self.dir / "made.xlsx").read_bytes()
        upload = self.UploadFile(filename="s.xlsx", file=io.BytesIO(data))

        def cancelled(fn, *args, owner_id):
            def cb(f, p):
                if f > 0.1:
                    raise JobCancelled("Job cancelled by user")
            return fn(*args, progress_cb=cb)

        with mock.patch.object(self.routes, "submit_job", cancelled), self.assertRaises(JobCancelled):
            asyncio.run(self.routes.process(upload, None, self.user))
        self.assertEqual(sorted(p.name for p in (self.dir / "7").iterdir()), [])

    def test_the_template_downloads(self):
        response = self.routes.template(self.user)
        self.assertEqual(response.filename, "HUNDI_Party_Separator_Input_Format.xlsx")
        self.assertEqual(load_workbook(response.path)["Statement"]["F3"].value, "Transaction Description")


if __name__ == "__main__":
    unittest.main()
