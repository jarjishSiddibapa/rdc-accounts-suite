"""DMS Invoice Downloader, vendor mode: reading a vendor list, following result pages, keeping a vendor's own
documents, all vs samples per financial year, and the folder-per-vendor zip. Made-up data only."""

from __future__ import annotations

import datetime as dt
import io
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

import openpyxl

from app.services.dms_downloader import engine, input_sheet, vendor_run
from app.services.dms_downloader.portal import Hit, PortalError, next_page, parse_search


def vendor_workbook() -> bytes:
    """The layout of an audit request: a title, a blank row, headings, and the financial years in column E."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Suppliers"
    ws.append(["Suppliers - Invoices required for Audit"])
    ws.append([])
    ws.append(["S.No", "Supplier's GSTIN", "Supplier's Legal Name", "Invoices required", "21-22"])
    ws.append([1, "27AAAAA0000A1Z5", "ALPHA TRADERS PRIVATE LIMITED", "Samples invoices 2 for each F.Year", "22-23"])
    ws.append([2, "29BBBBB1111B1Z6", "BETA INFRA LIMITED", "All invoices", None])
    ws.append([3, "", "Gamma Steel", None, None])
    ws.append([4, "07CCCCC2222C1Z7", "NOBODY & CO", "All invoices", None])
    ws.append([5, "27AAAAA0000A1Z5", "ALPHA TRADERS PRIVATE LIMITED", "All invoices", None])     # a repeat
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# documents in the stand-in DMS: id -> (vendor, gstin, invoice number, invoice date)
DOCS = {
    "a1": ("Alpha Traders Pvt Ltd", "27AAAAA0000A1Z5", "A-1", "05-04-2021"),
    "a2": ("Alpha Traders Pvt Ltd", "27AAAAA0000A1Z5", "A-2", "10-09-2021"),
    "a3": ("Alpha Traders Pvt Ltd", "27AAAAA0000A1Z5", "A-3", "20-03-2022"),
    "a4": ("Alpha Traders Pvt Ltd", "27AAAAA0000A1Z5", "A-4", "01-06-2022"),
    "a5": ("Alpha Traders Pvt Ltd", "", "A-5", "15-01-2023"),
    "a6": ("Alpha Traders Pvt Ltd", "27AAAAA0000A1Z5", "A-6", "15-01-2020"),        # FY 19-20: not asked
    "b1": ("Beta Infra Ltd", "29BBBBB1111B1Z6", "B-1", "02-05-2021"),
    "b2": ("Beta Infra Ltd", "29BBBBB1111B1Z6", "B-2", ""),
    "x1": ("Alphabet Infra Beta", "", "X-1", "02-05-2021"),                       # mentions the words, not the vendor
    "g1": ("Gamma Steel", "", "G-1", "03-03-2025"),
}
PAGE_SIZE = 3


def page(query: str, start: int) -> str:
    q = query.lower().strip('"')
    found = [(i, d) for i, d in DOCS.items() if q in " ".join(d).lower() or any(w in d[0].lower() for w in q.split()[:1])]
    shown = found[start:start + PAGE_SIZE]
    rows = "".join(f"<tr><td><input type='checkbox' name='chkDocumentId' value='{i}'></td><td>{i}.pdf</td><td>{i}.pdf</td>"
                   f"<td>{d[0]}</td><td>{d[1]}</td><td>{d[2]}</td><td>{d[3]}</td></tr>" for i, d in shown)
    nxt = (f"<ul class='pagination'><li><a href='search?txtSearch={query}&start={start + PAGE_SIZE}'>Next</a></li></ul>"
           if start + PAGE_SIZE < len(found) else "<ul class='pagination'><li class='disabled'><a href='#'>Next</a></li></ul>")
    return (f"<html><body><div>{len(found)} document(s) found</div><form action='/console/bulkdownload' method='post'>"
            "<input type='hidden' name='classid' value='9'><input type='hidden' name='_CSRF_' value='t'><table><thead><tr>"
            "<th></th><th>File Name</th><th>File Name</th><th>Vendor Name:</th><th>GSTIN:</th><th>Invoice Number:</th>"
            f"<th>Invoice Date:</th></tr></thead><tbody>{rows}</tbody></table></form>{nxt}</body></html>")


class FakePortal:
    signed_out = False
    downloads: list = []

    def __init__(self, url, user_id, password):
        if password != "right":
            raise PortalError("The DMS did not accept the sign-in.")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        FakePortal.signed_out = True

    def search_all(self, text, limit=5000, pause=0):
        count, hits, start = None, [], 0
        while True:
            c, more = parse_search(page(text, start))
            count = c if count is None else count
            hits.extend(more)
            if not next_page(page(text, start)):
                return count, hits, start // PAGE_SIZE + 1
            start += PAGE_SIZE

    def download(self, hit):
        FakePortal.downloads.append(hit.doc_id)
        if hit.doc_id == "b2":
            raise PortalError("the DMS answered HTTP 500")
        return [(f"{hit.doc_id}.pdf", b"%PDF-1.4 " + hit.doc_id.encode())]


class ReadingAVendorList(unittest.TestCase):
    def test_vendors_requirements_and_years(self):
        found = input_sheet.read_list(vendor_workbook(), "audit.xlsx")
        self.assertEqual(found["mode"], "vendor")
        self.assertEqual(found["years"], [2021, 2022])
        rows = found["rows"]
        self.assertEqual([r["vendor"] for r in rows], ["ALPHA TRADERS PRIVATE LIMITED", "BETA INFRA LIMITED", "Gamma Steel", "NOBODY & CO"])
        self.assertEqual((rows[0]["wanted"], rows[0]["per_year"]), ("sample", 2))
        self.assertEqual((rows[1]["wanted"], rows[2]["wanted"]), ("all", "all"))       # blank means all
        self.assertEqual(rows[0]["row"], 4)
        self.assertEqual(len(found["repeats"]), 1)

    def test_an_invoice_list_still_reads_as_one(self):
        wb = openpyxl.Workbook()
        wb.active.append(["Invoice Number", "Vendor Name"])
        wb.active.append(["KM/2026/72", "Omega Traders"])
        out = io.BytesIO()
        wb.save(out)
        found = input_sheet.read_list(out.getvalue(), "list.xlsx")
        self.assertEqual(found["mode"], "invoice")
        self.assertEqual(found["rows"][0]["invoice"], "KM/2026/72")

    def test_requirement_words(self):
        self.assertEqual(input_sheet.wanted("Samples invoices 5 for each F.Year"), ("sample", 5))
        self.assertEqual(input_sheet.wanted("Samples invoices"), ("sample", 5))
        self.assertEqual(input_sheet.wanted("All invoices"), ("all", 0))
        self.assertEqual(input_sheet.fy_start("2024-25"), 2024)
        self.assertIsNone(input_sheet.fy_start("24-26"))


class Pieces(unittest.TestCase):
    def test_next_page_link(self):
        self.assertEqual(next_page(page("alpha", 0)), "search?txtSearch=alpha&start=3")
        self.assertIsNone(next_page("<a href='#'>Next</a><li class='disabled'><a href='x?p=2'>Next</a></li>"))

    def test_a_document_belongs_by_gstin_or_every_name_word(self):
        hit = lambda i: Hit(i, "9", "t", f"{i}.pdf", DOCS[i][2], {"Vendor Name": DOCS[i][0], "GSTIN": DOCS[i][1]})
        self.assertTrue(vendor_run.belongs(hit("a1"), "ALPHA TRADERS PRIVATE LIMITED"))
        self.assertTrue(vendor_run.belongs(hit("a5"), "ALPHA TRADERS PRIVATE LIMITED"))
        self.assertFalse(vendor_run.belongs(hit("x1"), "BETA INFRA LIMITED"))
        self.assertFalse(vendor_run.belongs(hit("x1"), "ALPHA TRADERS PRIVATE LIMITED"))

    def test_the_ways_the_dms_writes_one_vendor(self):
        fits = vendor_run.name_fits
        for written in ("RDC CONCRETE(INDIA)", "RDC Concrete (India) Ltd", "RDC CONCRETE INDIA PVT LTD",
                        "RDC Concrete India Pvt Ltd(Raipur)", "RDC CONCRETE", "RDC CONCRETE (INDIA) PRIVATE LIMITED"):
            self.assertTrue(fits(written, "RDC CONCRETE (INDIA) LIMITED"), written)
        for written in ("RDC", "RDC INFRA", "ABCO ENGINEERING", "CONCRETE INDIA WORKS"):
            self.assertFalse(fits(written, "RDC CONCRETE (INDIA) LIMITED"), written)
        self.assertFalse(fits("ABCO ENGINEERING", "ABC LIMITED"))
        self.assertEqual(vendor_run.name_queries("XYZ LOGISTICS LIMITED"), ['"XYZ LOGISTICS"'])
        self.assertEqual(vendor_run.name_queries("M/s Sample Council for Cement Pvt. Ltd."),
                         ['"SAMPLE COUNCIL FOR CEMENT"', '"SAMPLE COUNCIL"', "SAMPLE"])

    def test_fuzzy_names(self):
        fits = vendor_run.name_fits
        for written, listed in (("ABC Engg Works Pvt. Ltd.", "ABC ENGINEERING WORKS PRIVATE LIMITED"),
                                ("XYZ Logistcs Ltd", "XYZ LOGISTICS LIMITED"),
                                ("M/s Shree Demo Inds", "SHREE DEMO INDUSTRIES"),
                                ("SUN MOON TRADERS & CO.", "Sun Moon Traders"),
                                ("Omega Projects Intl Ltd", "OMEGA PROJECTS INTERNATIONAL LIMITED"),
                                ("NOVASHAKTI ENTERPRISES", "NOVASHAKTI ENTERPRISE")):
            self.assertTrue(fits(written, listed), written)
        for written, listed in (("SAMPLE ROAD CARRIERS (P) LTD", "XYZ LOGISTICS LIMITED"),
                                ("Shri Demo Traders", "SHREE DEMO INDUSTRIES"),
                                ("CJ Demo Logistics Limited", "XYZ LOGISTICS LIMITED"),
                                ("Sun Traders", "Sun Moon Traders")):
            self.assertFalse(fits(written, listed), written)

    def test_dates(self):
        self.assertEqual(vendor_run.parse_date("05-04-2021"), dt.date(2021, 4, 5))
        self.assertEqual(vendor_run.parse_date("05-Apr-2021 10:30 AM"), dt.date(2021, 4, 5))
        self.assertEqual(vendor_run.parse_date("52603060020-Sep-2023"), dt.date(2023, 9, 20))       # the DMS sort code
        self.assertEqual(vendor_run.parse_date("2023-09-21T14:3121-Sep-2023 14:31"), dt.date(2023, 9, 21))
        self.assertIsNone(vendor_run.parse_date(""))
        self.assertEqual(vendor_run.fy_of(dt.date(2022, 3, 31)), 2021)
        self.assertEqual(vendor_run.spread(list(range(10)), 3), [0, 4, 9])


class WholeVendorRun(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        old = engine.PAUSE
        engine.PAUSE = 0
        self.addCleanup(setattr, engine, "PAUSE", old)
        FakePortal.signed_out, FakePortal.downloads = False, []

    def test_folders_samples_all_and_report(self):
        found = input_sheet.read_list(vendor_workbook(), "audit.xlsx")
        spec = {"url": "https://dms.example/", "user_id": "TESTER", "input_name": "audit.xlsx", "mode": "vendor",
                "rows": found["rows"], "years": found["years"]}
        out, rep = self.root / "o.zip", self.root / "r.xlsx"
        result = vendor_run.run(spec, "right", str(out), str(rep), portal_factory=FakePortal)
        self.assertTrue(FakePortal.signed_out)
        with zipfile.ZipFile(out) as zf:
            names = set(zf.namelist())
        alpha = "ALPHA TRADERS PRIVATE LIMITED - 27AAAAA0000A1Z5/"
        # samples, 2 per year: FY 21-22 has a1 a2 a3 (first and last kept), FY 22-23 has a4 a5; a6 (FY 19-20) left out
        self.assertEqual({n for n in names if n.startswith(alpha)},
                         {alpha + "A-1 - a1.pdf", alpha + "A-3 - a3.pdf", alpha + "A-4 - a4.pdf", alpha + "A-5 - a5.pdf"})
        self.assertIn("BETA INFRA LIMITED - 29BBBBB1111B1Z6/B-1 - b1.pdf", names)
        self.assertFalse(any(n.startswith("Gamma Steel/") for n in names))   # g1 is FY 24-25: outside the years asked
        self.assertNotIn("x1", " ".join(FakePortal.downloads))                 # another vendor's document never fetched
        self.assertIn(engine.REPORT_NAME, names)
        statuses = {r["invoice"]: r["status"] for r in result["rows"]}
        self.assertEqual(statuses["ALPHA TRADERS PRIVATE LIMITED"], vendor_run.DOWNLOADED)
        self.assertEqual(statuses["BETA INFRA LIMITED"], vendor_run.PARTLY)      # b2 failed to download
        self.assertEqual(statuses["Gamma Steel"], vendor_run.NONE_IN_YEARS)
        self.assertEqual(statuses["NOBODY & CO"], vendor_run.NOT_FOUND)
        wb = openpyxl.load_workbook(rep)
        docs = list(wb["Documents"].iter_rows(min_row=2, values_only=True))
        self.assertEqual(len(docs), 5)
        self.assertIsInstance(docs[0][5], dt.datetime)                            # a real Excel date
        self.assertEqual((docs[0][6], docs[0][7]), ("Invoice Date", "21-22"))
        self.assertEqual((docs[0][8], docs[0][9]), ("Alpha Traders Pvt Ltd", vendor_run.SAME_NAME))
        heads = [c.value for c in wb["Vendors"][1]]
        alpha_row = dict(zip(heads, next(wb["Vendors"].iter_rows(min_row=2, values_only=True))))
        self.assertEqual(alpha_row["Vendor's documents in DMS"], 6)
        self.assertEqual(alpha_row["Names it is under in the DMS (documents)"], "Alpha Traders Pvt Ltd (6)")
        self.assertEqual(alpha_row["Vendor's documents by year"], "19-20: 1 (not asked), 21-22: 3, 22-23: 2")
        self.assertEqual(alpha_row["Downloaded by year"], "21-22: 2, 22-23: 2")
        self.assertIn("6 document(s) of this vendor found in the DMS, 6 under the same name as your list", alpha_row["Notes"])
        self.assertIn("Downloaded 4 document(s) (4 file(s)): 21-22: 2, 22-23: 2.", alpha_row["Notes"])

    def test_names_written_another_way_are_noted(self):
        self.assertEqual(vendor_run.name_kind("Alpha Traders Pvt. Ltd.", "ALPHA TRADERS PRIVATE LIMITED"), vendor_run.SAME_NAME)
        self.assertEqual(vendor_run.name_kind("ALPHA TRADERS (MUMBAI)", "ALPHA TRADERS PRIVATE LIMITED"), vendor_run.OTHER_NAME)
        r = {"vendor": "ALPHA TRADERS PRIVATE LIMITED"}
        mk = lambda i, name: Hit(i, "9", "t", f"{i}.pdf", "", {"Vendor Name": name, "Invoice Date": "05-04-2021"})
        vendor_run._describe(r, [mk("1", "Alpha Traders Ltd"), mk("2", "Alpha Tradrs Pvt Ltd"), mk("3", "")], [2021])
        self.assertIn("1 under the same name as your list", r["summary"])
        self.assertIn("1 under other names: 'Alpha Tradrs Pvt Ltd' (1)", r["summary"])
        self.assertIn("1 with no Vendor Name in the DMS", r["summary"])


class _Found:
    def __init__(self, n, on_click=None):
        self.n, self.on_click = n, on_click
        self.first = self

    def count(self):
        return self.n

    def evaluate(self, _js):
        if self.on_click:
            self.on_click()

    def click(self, timeout=None):
        if self.on_click:
            self.on_click()


class FakeDmsPage:
    """The DMS's single sign-in: /logout ends the session only when `logout_works`; otherwise only the Logout link
    followed by Yes on "Are you sure?" does."""

    def __init__(self, logout_works=True):
        self.url, self.session, self.logout_works, self.asked = "https://dms.example/console", True, logout_works, False

    def goto(self, address, **kw):
        if address.endswith("/logout") and self.logout_works:
            self.session = False
        self.url = address if self.session or not address.endswith("/console") else "https://dms.example/login"

    def locator(self, css):
        if "password" in css:
            return _Found(0 if self.session else 1)
        if "logout" in css:
            return _Found(1, on_click=lambda: setattr(self, "asked", True))
        return _Found(1)

    def get_by_role(self, role, name=None):
        def yes():
            if self.asked:
                self.session = False
        return _Found(1, on_click=yes)

    def wait_for_load_state(self, *a, **kw):
        pass


class SigningOut(unittest.TestCase):
    def test_sign_out_is_confirmed_by_the_dms(self):
        from app.services.invoice_booking_tracker import monitor
        page = FakeDmsPage()
        self.assertTrue(monitor._logout(page))
        self.assertFalse(page.session)

    def test_the_logout_link_needs_yes(self):
        from app.services.invoice_booking_tracker import monitor
        page = FakeDmsPage(logout_works=False)
        self.assertTrue(monitor._logout(page))          # /logout alone did not do it: Logout, then Yes
        self.assertTrue(page.asked)
        self.assertFalse(page.session)

    def test_not_signed_in_is_not_called_a_sign_out(self):
        from app.services.invoice_booking_tracker import monitor
        page = FakeDmsPage(logout_works=False)
        page.get_by_role = lambda *a, **k: _Found(0)       # no Yes button: the session stays
        self.assertFalse(monitor._logout(page))


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class OneSessionDms:
    """Stand-in DMS: every page carries a new _CSRF_ value and a download works only with the newest one; a new
    sign-in has none until it reads a page."""
    opened: list = []
    closed = 0
    current = ""
    pages = 0
    end_next = False

    def __init__(self, url, user_id, password):
        self.csrf = ""

    def __enter__(self):
        OneSessionDms.opened.append(self)
        OneSessionDms.current = ""
        self.signed_out = None
        return self

    def __exit__(self, *exc):
        OneSessionDms.closed += 1
        self.signed_out = True

    def search(self, text):
        if OneSessionDms.end_next:
            OneSessionDms.end_next = False
            raise PortalError("The DMS ended the session (signed out) during the run")
        OneSessionDms.pages += 1
        OneSessionDms.current = f"token{OneSessionDms.pages}"
        if text == "NOTHING":                      # a page with no results carries no value, yet is the newest
            self.csrf = ""
            return 0, []
        self.csrf = OneSessionDms.current
        return 1, [Hit(f"d{text}", "9", self.csrf, "d1.pdf", "", {})]

    def search_all(self, text, limit=5000, pause=0):
        c, h = self.search(text)
        return c, h, 1

    def download(self, hit):
        if (self.csrf or hit.csrf) != OneSessionDms.current:
            raise PortalError("the DMS answered HTTP 401")
        return [("d1.pdf", b"%PDF")]


class RenewingTheSession(unittest.TestCase):
    def setUp(self):
        OneSessionDms.opened, OneSessionDms.closed, OneSessionDms.end_next = [], 0, False

    def test_signs_out_and_in_again_before_the_dms_limit(self):
        from app.services.dms_downloader.portal import Session
        clock = _Clock()
        with Session("u", "id", "pw", factory=OneSessionDms, renew_after=720, clock=clock) as s:
            _, hits, _ = s.search_all("ALPHA")
            clock.now = 700
            s.download(hits[0])
            self.assertEqual(s.sign_ins, 1)
            clock.now = 730                                  # past 12 minutes: renewed before the next step
            self.assertEqual(s.download(hits[0]), [("d1.pdf", b"%PDF")])   # old document, new session's token
            self.assertEqual(s.sign_ins, 2)
            self.assertEqual(OneSessionDms.closed, 1)
        self.assertEqual(OneSessionDms.closed, 2)
        self.assertTrue(s.signed_out)

    def test_a_document_from_an_earlier_search_downloads_with_the_newest_page_value(self):
        from app.services.dms_downloader.portal import Session
        with Session("u", "id", "pw", factory=OneSessionDms, clock=_Clock()) as s:
            _, by_gstin, _ = s.search_all("GSTIN")
            s.search_all("NAME")                             # a newer page: the GSTIN hit's own value is stale
            self.assertEqual(s.download(by_gstin[0]), [("d1.pdf", b"%PDF")])

    def test_downloads_after_a_search_that_found_nothing(self):
        from app.services.dms_downloader.portal import Session
        with Session("u", "id", "pw", factory=OneSessionDms, clock=_Clock()) as s:
            _, by_gstin, _ = s.search_all("GSTIN")
            self.assertEqual(s.search_all("NOTHING")[1], [])  # the name search finds nothing
            self.assertEqual(s.download(by_gstin[0]), [("d1.pdf", b"%PDF")])

    def test_a_stale_value_is_refreshed_once_when_the_dms_refuses(self):
        from app.services.dms_downloader.portal import Session
        with Session("u", "id", "pw", factory=OneSessionDms, clock=_Clock()) as s:
            _, hits, _ = s.search_all("GSTIN")
            OneSessionDms.current = "changed-elsewhere"    # the held value went stale without a page read
            self.assertEqual(s.download(hits[0]), [("d1.pdf", b"%PDF")])

    def test_page_csrf(self):
        from app.services.dms_downloader.portal import page_csrf
        self.assertEqual(page_csrf("<input type='hidden' name='_CSRF_' value='AB12'>"), "AB12")
        self.assertEqual(page_csrf('<input value="ZZ9" type="hidden" name="_CSRF_">'), "ZZ9")
        self.assertEqual(page_csrf("<p>none</p>"), "")

    def test_signs_in_again_when_the_dms_ends_the_session_early(self):
        from app.services.dms_downloader.portal import Session
        with Session("u", "id", "pw", factory=OneSessionDms, clock=_Clock()) as s:
            OneSessionDms.end_next = True
            count, hits, _ = s.search_all("ALPHA")
            self.assertEqual((count, s.sign_ins), (1, 2))


if __name__ == "__main__":
    unittest.main()
