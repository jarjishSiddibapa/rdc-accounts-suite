"""DMS Invoice Downloader, every kind of list: invoice numbers, vendors, both in one row, and rows of each kind mixed in
one list. A row that names a vendor never gets another vendor's document. Made-up data only."""

from __future__ import annotations

import io
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

import openpyxl

from app.services.dms_downloader import engine, input_sheet, invoice_match, vendor_run
from app.services.dms_downloader.portal import Hit, PortalError

ALPHA, BETA = "27AAAAA0000A1Z5", "29BBBBB1111B1Z6"
# id -> (invoice number, vendor name as the DMS has it, GSTIN, invoice date)
DOCS = {
    "1": ("A-100", "Alpha Traders Pvt Ltd", ALPHA, "05-04-2025"),
    "2": ("A-101", "Alpha Traders Pvt Ltd", ALPHA, "06-04-2025"),
    "3": ("AT/0007/25-26", "Alpha Traders Pvt Ltd", ALPHA, "07-04-2025"),
    "4": ("501", "Beta Infra Ltd", BETA, "08-04-2025"),
    "5": ("777", "Somebody Else Stores", "", "09-04-2025"),
    "6": ("888", "", "", "10-04-2025"),
    "7": ("900", "Gamma Steel", "", "11-04-2025"),
    "8": ("900", "Beta Infra Ltd", BETA, "12-04-2025"),
}


def hit(i: str) -> Hit:
    number, vendor, gstin, day = DOCS[i]
    return Hit(i, "9", "t", f"doc{i}.pdf", number, {"Vendor Name": vendor, "GSTIN": gstin, "Invoice Date": day})


class Portal:
    """The DMS finds the documents whose text holds what was typed."""
    signed_out = False
    searches: list = []

    def __init__(self, url, user_id, password):
        if password != "right":
            raise PortalError("The DMS did not accept the sign-in.")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        Portal.signed_out = True

    @staticmethod
    def _found(text):
        q = text.strip('"').upper().replace(" ", "")
        return [hit(i) for i, d in DOCS.items() if any(q in part.upper().replace(" ", "") for part in d[:3] if part)]

    def search(self, text):
        Portal.searches.append(text)
        hits = self._found(text)
        return len(hits), hits

    def search_all(self, text, limit=5000, pause=0):
        count, hits = self.search(text)
        return count, hits, 1

    def download(self, found):
        return [(found.file_name, b"%PDF-1.4 " + found.doc_id.encode())]


def workbook(rows) -> bytes:
    wb = openpyxl.Workbook()
    for r in rows:
        wb.active.append(list(r))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


HEADS = ("Invoice Number", "Vendor Name", "GSTIN", "Invoices required")


class Quiet(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        old = engine.PAUSE
        engine.PAUSE = 0
        self.addCleanup(setattr, engine, "PAUSE", old)
        Portal.signed_out, Portal.searches = False, []


class ReadingEveryKind(unittest.TestCase):
    def read(self, rows):
        return input_sheet.read_list(workbook(rows), "x.xlsx")

    def test_one_list_holds_all_kinds_of_row(self):
        found = self.read([HEADS, ("A-100",), ("501", "Beta Infra"), (None, "Gamma Steel", None, "Sample invoices 2"),
                           (None, None, BETA.lower()), ("A-101", None, ALPHA)])
        self.assertEqual(found["mode"], "mixed")
        rows = found["rows"]
        self.assertEqual([r.get("invoice") for r in rows], ["A-100", "501", None, None, "A-101"])
        self.assertEqual((rows[2]["wanted"], rows[2]["per_year"]), ("sample", 2))
        self.assertEqual(rows[3]["gstin"], BETA)
        self.assertEqual(rows[4]["gstin"], ALPHA)

    def test_names_only_with_or_without_a_heading(self):
        self.assertEqual(self.read([("Vendor Name",), ("Alpha Traders",)])["mode"], "vendor")
        found = self.read([("Alpha Traders",), ("Beta Infra",)])
        self.assertEqual((found["mode"], [r["vendor"] for r in found["rows"]]), ("vendor", ["Alpha Traders", "Beta Infra"]))
        found = self.read([(ALPHA,), (BETA,)])
        self.assertEqual((found["mode"], [r["gstin"] for r in found["rows"]]), ("vendor", [ALPHA, BETA]))
        self.assertEqual(self.read([("A-100",), ("A-101",)])["mode"], "invoice")

    def test_an_invoice_number_is_never_taken_for_a_financial_year(self):
        found = self.read([HEADS + ("Years",), ("21-22",), (None, "Gamma Steel", None, None, "24-25")])
        self.assertEqual(found["years"], [2024])
        self.assertEqual(self.read([("Invoice Number",), ("21-22",)])["years"], [])

    def test_a_list_with_nothing_to_download(self):
        with self.assertRaises(input_sheet.InputError):
            self.read([HEADS, (None, None, None, "All invoices")])


class InvoiceWithItsVendor(Quiet):
    def find(self, invoice, vendor="", gstin="", max_docs=5, rows=None):
        r = {"row": 2, "invoice": invoice, "vendor": vendor, "gstin": gstin}
        portal = Portal("u", "u", "right")
        status, chosen, remark = invoice_match.find(portal, r, max_docs, invoice_match.Vendors(rows or [r]))
        return status, [h.doc_id for h in chosen], remark

    def test_the_vendors_own_document_only(self):
        self.assertEqual(self.find("900", "Beta Infra Limited")[:2], (engine.DOWNLOADED, ["8"]))
        self.assertEqual(self.find("900", gstin=BETA)[:2], (engine.DOWNLOADED, ["8"]))

    def test_another_vendors_document_is_never_passed_off(self):
        status, chosen, remark = self.find("777", "Alpha Traders")
        self.assertEqual((status, chosen), (engine.OTHERS, []))
        self.assertIn("Somebody Else Stores", remark)

    def test_a_document_without_a_vendor_name_is_kept_apart_to_check(self):
        status, chosen, remark = self.find("888", "Alpha Traders")
        self.assertEqual((status, chosen), (engine.CHECK, ["6"]))
        self.assertIn("(no Vendor Name)", remark)

    def test_a_number_the_dms_writes_differently_is_found_in_the_vendors_documents(self):
        status, chosen, remark = self.find("AT/7/25-26", "Alpha Traders")
        self.assertEqual((status, chosen), (engine.DOWNLOADED, ["3"]))
        self.assertIn("AT/0007/25-26", remark)

    def test_not_found_and_too_many(self):
        self.assertEqual(self.find("ZZZ-1", "Alpha Traders")[0], engine.NOT_FOUND)
        self.assertEqual(self.find("900", "Gamma Steel", max_docs=0)[:2], (engine.SEVERAL, []))

    def test_a_vendor_with_many_rows_is_read_from_the_dms_once(self):
        rows = [{"row": i, "invoice": n, "vendor": "Alpha Traders"} for i, n in
                enumerate(("A-100", "A-101", "A-100", "A-101"), 2)]
        portal, vendors = Portal("u", "u", "right"), invoice_match.Vendors(rows)
        for r in rows:
            self.assertEqual(invoice_match.find(portal, r, 5, vendors)[0], engine.DOWNLOADED)
        self.assertEqual(Portal.searches, ['"ALPHA TRADERS"', "ALPHA"])      # the name searches only, once, for all rows


class MixedRun(Quiet):
    def test_both_kinds_of_row_in_one_run_one_zip_one_report(self):
        data = workbook([HEADS, ("A-100",), ("777", "Alpha Traders"), ("888", "Alpha Traders"),
                         (None, "Beta Infra Ltd", None, "All invoices")])
        found = input_sheet.read_list(data, "x.xlsx")
        spec = {"url": "https://dms.example/", "user_id": "TESTER", "input_name": "x.xlsx", "mode": found["mode"],
                "rows": found["rows"], "years": found["years"], "max_docs": 5}
        out, rep = self.root / "o.zip", self.root / "r.xlsx"
        result = vendor_run.run(spec, "right", str(out), str(rep), portal_factory=Portal)
        self.assertTrue(Portal.signed_out)
        self.assertEqual((result["mode"], result["total"], result["files"]), ("mixed", 4, 4))
        with zipfile.ZipFile(out) as zf:
            names = set(zf.namelist())
        self.assertEqual(names, {"Invoice numbers/A-100 - doc1.pdf", "Invoice numbers/_please check/888 - doc6.pdf",
                                 "Beta Infra Ltd/501 - doc4.pdf", "Beta Infra Ltd/900 - doc8.pdf", engine.REPORT_NAME})
        self.assertEqual([r["status"] for r in result["rows"]],
                         [engine.DOWNLOADED, engine.OTHERS, engine.CHECK, vendor_run.DOWNLOADED])
        wb = openpyxl.load_workbook(rep)
        self.assertEqual(wb.sheetnames, ["Invoice numbers", "Vendors", "Documents", "Summary"])
        self.assertEqual(wb["Invoice numbers"].max_row, 4)
        self.assertEqual(wb["Vendors"].max_row, 2)
        summary = {r[0]: r[1] for r in wb["Summary"].iter_rows(values_only=True) if r[0]}
        self.assertEqual((summary["Invoice numbers in the list"], summary["Vendors in the list"]), (3, 1))
        self.assertEqual(summary[engine.OTHERS], 1)

    def test_an_invoice_list_with_vendors_keeps_its_own_report_and_check_folder(self):
        found = input_sheet.read_list(workbook([HEADS, ("A-100", "Alpha Traders"), ("888", "Alpha Traders")]), "x.xlsx")
        spec = {"url": "https://dms.example/", "user_id": "TESTER", "input_name": "x.xlsx", "rows": found["rows"],
                "max_docs": 5}
        out, rep = self.root / "o.zip", self.root / "r.xlsx"
        engine.run(spec, "right", str(out), str(rep), portal_factory=Portal)
        with zipfile.ZipFile(out) as zf:
            self.assertEqual(set(zf.namelist()), {"A-100 - doc1.pdf", "_please check/888 - doc6.pdf", engine.REPORT_NAME})
        self.assertEqual(openpyxl.load_workbook(rep).sheetnames, ["Report", "Summary"])


class Upload(unittest.TestCase):
    def test_the_page_is_told_what_kinds_of_row_the_list_has(self):
        from starlette.datastructures import UploadFile

        from app.routers import dms_downloader as routes

        with TemporaryDirectory() as tmp:
            old, routes._ROOT = routes._ROOT, Path(tmp)
            try:
                data = workbook([HEADS, ("A-100", "Alpha Traders"), (None, "Gamma Steel")])
                got = routes.upload_list(UploadFile(io.BytesIO(data), filename="x.xlsx"))
            finally:
                routes._ROOT = old
        self.assertEqual((got["mode"], got["count"], got["invoice_count"], got["vendor_count"], got["with_vendor"]),
                         ("mixed", 2, 1, 1, 1))
        self.assertEqual(got["first"], ["A-100", "Gamma Steel"])


if __name__ == "__main__":
    unittest.main()
