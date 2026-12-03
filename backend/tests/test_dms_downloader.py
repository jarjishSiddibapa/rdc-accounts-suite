"""DMS Invoice Downloader: the input list, reading the DMS search page, matching, the run, and a stand-in DMS portal
(sign-in, search, download, sign-out) driven through the real headless browser. Made-up data only."""

from __future__ import annotations

import io
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlparse

import openpyxl

from app.services.dms_downloader import engine, input_sheet
from app.services.dms_downloader.portal import Hit, Portal, PortalError, PortalGone, parse_search, unpack


def workbook(rows, headings=("Invoice Number", "Vendor Name")) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    if headings:
        ws.append(list(headings))
    for r in rows:
        ws.append(list(r))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# documents in the stand-in DMS: id -> (invoice number, vendor, file name)
DOCS = {
    "101": ("KM/2026/72", "Kalpataru Metals", "KM Invoice - 72.pdf"),
    "102": ("001293", "Swara Trading Company", "Swara 1293.pdf"),
    "103": ("001", "Alpha Traders", "Alpha 001.pdf"),
    "104": ("001", "Beta Infra", "Beta 001.pdf"),
    "105": ("001", "Gamma Steel", "Gamma 001.pdf"),
    "106": ("2630200252", "Exalt", "Exalt_2630200252.pdf"),
    "107": ("REF-2630200252-X", "Other", "Mentions 2630200252.pdf"),
}


def search_page(query: str) -> str:
    q = query.upper().replace(" ", "")
    found = [(i, d) for i, d in DOCS.items() if q.lstrip("0") in d[0].upper().lstrip("0") or q in d[2].upper()]
    rows = "".join(
        f"<tr><td><input type='checkbox' name='chkDocumentId' value='{i}'></td><td>{n}</td><td>{d[2]}</td>"
        f"<td>{d[1]}</td><td>{d[0]}</td></tr>" for n, (i, d) in enumerate(found, 1))
    return (f"<html><body><div>{len(found)} document(s) found</div>"
            "<form action='/console/bulkdownload' method='post'>"
            "<input type='hidden' name='classid' value='77'><input type='hidden' name='_CSRF_' value='tok-1'>"
            "<table><thead><tr><th></th><th>#</th><th>File Name</th><th>Vendor Name:</th><th>Invoice Number:</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></form></body></html>")


class InputList(unittest.TestCase):
    def test_the_input_format_reads_back(self):
        data = input_sheet.template_bytes()
        wb = openpyxl.load_workbook(io.BytesIO(data))
        self.assertEqual([c.value for c in wb["Invoices"][1]], ["Invoice Number", "Vendor Name"])
        with self.assertRaises(input_sheet.InputError):           # the blank format has no invoices yet
            input_sheet.read_input(data, "x.xlsx")

    def test_rows_with_headings_vendor_repeats_and_blank_lines(self):
        data = workbook([("KM/2026/72", ""), (None, None), ("001", "Beta"), ("KM/2026/72", ""), (2630200252, None)])
        sheet, rows, repeats = input_sheet.read_input(data, "list.xlsx")
        self.assertEqual([r["invoice"] for r in rows], ["KM/2026/72", "001", "2630200252"])
        self.assertEqual(rows[1]["vendor"], "Beta")
        self.assertEqual(repeats, [{"row": 5, "invoice": "KM/2026/72"}])

    def test_other_headings_and_a_list_without_headings(self):
        _, rows, _ = input_sheet.read_input(workbook([("A1",)], headings=("Sr", "Invoice needed")[1:]), "x.xlsx")
        self.assertEqual(rows[0]["invoice"], "A1")
        _, rows, _ = input_sheet.read_input(workbook([("X/1",), ("X/2",)], headings=None), "x.xlsx")
        self.assertEqual([r["invoice"] for r in rows], ["X/1", "X/2"])

    def test_csv_and_wrong_files(self):
        _, rows, _ = input_sheet.read_input(b"Invoice Number\nAB/1\nAB/2\n", "x.csv")
        self.assertEqual(len(rows), 2)
        with self.assertRaises(input_sheet.InputError):
            input_sheet.read_input(b"hello", "x.pdf")
        with self.assertRaises(input_sheet.InputError):
            input_sheet.read_input(b"not a workbook", "x.xlsx")

    def test_too_many_rows(self):
        old = input_sheet.MAX_ROWS
        input_sheet.MAX_ROWS = 3
        try:
            with self.assertRaises(input_sheet.InputError):
                input_sheet.read_input(workbook([(f"I{i}",) for i in range(5)]), "x.xlsx")
        finally:
            input_sheet.MAX_ROWS = old


class SearchPage(unittest.TestCase):
    def test_rows_their_invoice_numbers_and_the_form_values(self):
        count, hits = parse_search(search_page("001"))
        self.assertEqual(count, 4)                    # 001, 001293 and the three 001s
        hit = next(h for h in hits if h.doc_id == "104")
        self.assertEqual((hit.class_id, hit.csrf, hit.file_name, hit.invoice_no), ("77", "tok-1", "Beta 001.pdf", "001"))
        self.assertEqual(hit.fields["Vendor Name"], "Beta Infra")

    def test_a_page_without_results(self):
        self.assertEqual(parse_search("<html><body>0 document(s) found</body></html>"), (0, []))

    def test_unpacking_a_zip_a_pdf_and_a_login_page(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("folder/a.pdf", b"%PDF-1.4 a")
        self.assertEqual(unpack(buf.getvalue(), "application/zip", "x"), [("a.pdf", b"%PDF-1.4 a")])
        self.assertEqual(unpack(b"%PDF-1.7", "application/pdf", "b"), [("b.pdf", b"%PDF-1.7")])
        with self.assertRaises(PortalError):
            unpack(b"<html><body>Login</body></html>", "text/html", "c")


def hits_for(query):
    return parse_search(search_page(query))[1]


class Matching(unittest.TestCase):
    def test_exact_number_only(self):
        status, chosen, _ = engine.choose("2630200252", "", hits_for("2630200252"), 5)
        self.assertEqual((status, [h.doc_id for h in chosen]), (engine.DOWNLOADED, ["106"]))

    def test_double_slash_spaces_and_leading_zeros(self):
        status, chosen, remark = engine.choose("KM/2026//72", "", hits_for("KM/2026/72"), 5)
        self.assertEqual(status, engine.DOWNLOADED)
        status, chosen, remark = engine.choose("1293", "", hits_for("1293"), 5)
        self.assertEqual([h.doc_id for h in chosen], ["102"])
        self.assertIn("001293", remark)                # said plainly when the DMS writes it differently

    def test_several_vendors_need_a_decision_or_a_vendor_name(self):
        status, chosen, remark = engine.choose("001", "", hits_for("001"), 2)
        self.assertEqual((status, chosen), (engine.SEVERAL, []))
        self.assertIn("3 documents", remark)
        status, chosen, _ = engine.choose("001", "beta", hits_for("001"), 2)
        self.assertEqual([h.doc_id for h in chosen], ["104"])
        status, chosen, remark = engine.choose("001", "", hits_for("001"), 5)
        self.assertEqual((status, len(chosen)), (engine.DOWNLOADED, 3))
        self.assertIn("all downloaded", remark)

    def test_not_found_and_mentioned_elsewhere(self):
        status, _, remark = engine.choose("MC-13/26-27", "", [], 5)
        self.assertEqual(status, engine.NOT_FOUND)
        doc = Hit("9", "1", "t", "Note.pdf", "REF-77", {})
        status, _, remark = engine.choose("77", "", [doc], 5)
        self.assertEqual(status, engine.NOT_FOUND)
        self.assertIn("REF-77", remark)


class FakePortal:
    """Portal stand-in for the run: no browser."""
    signed_out = False

    def __init__(self, url, user_id, password):
        if password != "right":
            raise PortalError("The DMS did not accept the sign-in. Check the DMS ID and password.")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        FakePortal.signed_out = True

    def search(self, text):
        return parse_search(search_page(text))

    def download(self, hit):
        if hit.doc_id == "105":
            raise PortalError("the DMS answered HTTP 500")
        return [(DOCS[hit.doc_id][2], b"%PDF-1.4 " + hit.doc_id.encode())]


class WholeRun(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        old = engine.PAUSE
        engine.PAUSE = 0
        self.addCleanup(setattr, engine, "PAUSE", old)
        FakePortal.signed_out = False

    def spec(self, invoices):
        return {"url": "https://dms.example/", "user_id": "TESTER", "input_name": "list.xlsx", "max_docs": 5,
                "rows": [{"row": i + 2, "invoice": inv, "vendor": v} for i, (inv, v) in enumerate(invoices)]}

    def test_files_report_and_remarks(self):
        out, rep = self.root / "o.zip", self.root / "r.xlsx"
        result = engine.run(self.spec([("KM/2026/72", ""), ("MC-13/26-27", ""), ("001", ""), ("2630200252", "")]),
                            "right", str(out), str(rep), portal_factory=FakePortal)
        self.assertTrue(FakePortal.signed_out)
        self.assertEqual(result["counts"], {engine.DOWNLOADED: 3, engine.NOT_FOUND: 1})
        with zipfile.ZipFile(out) as zf:
            names = sorted(zf.namelist())
        self.assertIn("KM_2026_72 - KM Invoice - 72.pdf", names)
        self.assertIn(engine.REPORT_NAME, names)
        ws = openpyxl.load_workbook(rep)["Report"]
        rows = {r[2]: r for r in ws.iter_rows(min_row=2, values_only=True)}
        self.assertEqual(rows["MC-13/26-27"][4], engine.NOT_FOUND)
        self.assertIn("Could not download", rows["001"][8])               # one of the three failed, two came
        self.assertEqual(rows["001"][4], engine.DOWNLOADED)
        made = openpyxl.load_workbook(rep)["Summary"]
        dates = [r[1] for r in made.iter_rows(values_only=True) if r[0] == "Made on"]
        self.assertEqual(type(dates[0]).__name__, "datetime")                # a real Excel date

    def test_a_wrong_password_stops_before_anything(self):
        with self.assertRaises(PortalError):
            engine.run(self.spec([("KM/2026/72", "")]), "wrong", str(self.root / "o.zip"), str(self.root / "r.xlsx"),
                       portal_factory=FakePortal)

    def test_cancel_signs_out(self):
        from app.jobs import JobCancelled

        with self.assertRaises(JobCancelled):
            engine.run(self.spec([("KM/2026/72", ""), ("001", "")]), "right", str(self.root / "o.zip"),
                       str(self.root / "r.xlsx"), cancelled=lambda: True, portal_factory=FakePortal)
        self.assertTrue(FakePortal.signed_out)

    def test_a_browser_that_dies_mid_run_stops_it_and_keeps_the_rows_done(self):
        class DiesOnSecond(FakePortal):
            searches = 0

            def search(self, text):
                DiesOnSecond.searches += 1
                if DiesOnSecond.searches == 2:
                    raise PortalGone("The browser on the server stopped while searching (TargetClosedError).")
                return super().search(text)

        FakePortal.signed_out = False
        out, rep = self.root / "o.zip", self.root / "r.xlsx"
        result = engine.run(self.spec([("KM/2026/72", ""), ("MC-13/26-27", ""), ("2630200252", "")]), "right",
                            str(out), str(rep), portal_factory=DiesOnSecond)
        self.assertTrue(FakePortal.signed_out)
        self.assertEqual(DiesOnSecond.searches, 2)                          # it did not go on searching
        self.assertEqual(result["counts"], {engine.DOWNLOADED: 1, engine.NOT_RUN: 2})
        self.assertIn("browser on the server stopped", result["stopped"])
        with zipfile.ZipFile(out) as zf:
            self.assertIn("KM_2026_72 - KM Invoice - 72.pdf", zf.namelist())


class _Dms(BaseHTTPRequestHandler):
    sessions: dict = {}
    events: list = []

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="text/html", headers=()):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _signed_in(self):
        return "sid=ok" in (self.headers.get("Cookie") or "")

    def do_GET(self):
        path = urlparse(self.path)
        if path.path == "/logout":
            _Dms.events.append("logout")
            return self._send(200, "<html><body>Signed out</body></html>", headers=[("Set-Cookie", "sid=; Max-Age=0; Path=/")])
        if path.path.startswith("/console"):
            if not self._signed_in():
                return self._send(302, "", headers=[("Location", "/")])
            if path.path == "/console/search":
                query = parse_qs(path.query).get("txtSearch", [""])[0]
                _Dms.events.append(("search", query))
                return self._send(200, search_page(query))
            return self._send(200, "<html><body>Console <a href='/logout'>Logout</a></body></html>")
        busy = "busy" in _Dms.events
        notice = "<div class='alert'>Same user name is already logged in</div>" if busy and "tried" in _Dms.events else ""
        return self._send(200, "<html><body><form method='post' action='/login'>"
                               "<input name='txtUserName' type='text'><input name='txtPassword' type='password'>"
                               f"<button type='submit'>Login</button></form>{notice}</body></html>")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode())
        if self.path == "/login":
            if "busy" in _Dms.events:
                _Dms.events.append("tried")
                return self._send(302, "", headers=[("Location", "/")])
            if form.get("txtUserName") == ["TESTER"] and form.get("txtPassword") == ["right"]:
                return self._send(302, "", headers=[("Location", "/console"), ("Set-Cookie", "sid=ok; Path=/")])
            return self._send(302, "", headers=[("Location", "/")])
        if self.path == "/console/bulkdownload" and self._signed_in():
            doc = form.get("chkDocumentId", [""])[0]
            if form.get("_CSRF_") != ["tok-1"] or doc not in DOCS:
                return self._send(403, "no")
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr(DOCS[doc][2], b"%PDF-1.4 " + doc.encode())
            return self._send(200, buf.getvalue(), "application/zip")
        return self._send(404, "no")


class RealBrowserAgainstAStandInDms(unittest.TestCase):
    """The Portal class through Playwright: the tracker's sign-in, search, download, and the sign-out that frees the ID."""

    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("Playwright is not installed")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Dms)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        _Dms.events = []

    def test_sign_in_search_download_sign_out(self):
        with Portal(self.url, "TESTER", "right", login_timeout=15) as portal:
            count, hits = portal.search("KM/2026/72")
            self.assertEqual((count, [h.doc_id for h in hits]), (1, ["101"]))
            files = portal.download(hits[0])
        self.assertEqual(files, [("KM Invoice - 72.pdf", b"%PDF-1.4 101")])
        self.assertIn(("search", "KM/2026/72"), _Dms.events)
        self.assertIn("logout", _Dms.events)

    def test_a_wrong_password_is_reported_plainly(self):
        with self.assertRaises(PortalError) as caught:
            with Portal(self.url, "TESTER", "wrong", login_timeout=4):
                pass
        self.assertIn("did not accept the sign-in", str(caught.exception))

    def test_an_id_signed_in_elsewhere_is_reported_plainly(self):
        _Dms.events = ["busy"]
        with self.assertRaises(PortalError) as caught:
            with Portal(self.url, "TESTER", "right", login_timeout=8):
                pass
        self.assertIn("already signed in somewhere else", str(caught.exception))

    def test_a_browser_that_stops_answering_is_ended_by_the_watchdog(self):
        import psutil
        from unittest import mock

        from app.services.dms_downloader import portal as portal_mod
        from app.services.invoice_booking_tracker import monitor

        real_login, seen = monitor._login, {}

        def login_then_hang(page, *args):
            real_login(page, *args)
            seen["driver"] = page.context.browser and portal_holder[0]._driver_pid()
            page.wait_for_timeout(10_000_000)    # like the dead Chromium seen on the dev PC: the call never returns

        portal_holder = []
        real_enter = Portal.__enter__

        def remember_enter(self):
            portal_holder.append(self)
            return real_enter(self)

        started = __import__("time").monotonic()
        with mock.patch.object(monitor, "_login", login_then_hang), mock.patch.object(portal_mod, "SIGN_IN_LIMIT", 30),                 mock.patch.object(Portal, "__enter__", remember_enter):
            with self.assertRaises(PortalGone) as caught:
                with Portal(self.url, "TESTER", "right", login_timeout=15):
                    pass
        self.assertIn("stopped answering while signing in", str(caught.exception))
        self.assertLess(__import__("time").monotonic() - started, 120)
        self.assertTrue(seen.get("driver"))
        self.assertFalse(psutil.pid_exists(seen["driver"]) and psutil.Process(seen["driver"]).is_running()
                         and psutil.Process(seen["driver"]).status() != psutil.STATUS_ZOMBIE)

    def test_a_page_that_crashes_while_signing_in_is_reported_and_still_signs_out(self):
        from unittest import mock

        from app.services.invoice_booking_tracker import monitor

        real_login = monitor._login

        def login_then_crash(page, *args):
            real_login(page, *args)
            page.close()                        # the page is gone after a good sign-in, like the crash seen on the server
            page.wait_for_timeout(500)          # raises TargetClosedError, as "Page.wait_for_timeout: Page crashed" did

        with mock.patch.object(monitor, "_login", login_then_crash):
            with self.assertRaises(PortalError) as caught:
                with Portal(self.url, "TESTER", "right", login_timeout=15):
                    pass
        self.assertIn("the browser on the server stopped", str(caught.exception))
        self.assertIn("logout", _Dms.events)     # a fresh page carries the session and frees the ID


class Registration(unittest.TestCase):
    def test_the_app_the_job_and_its_one_at_a_time_slot(self):
        from app import jobs
        from app.permissions import APP_KEYS, APP_LABELS
        from app.routers import dms_downloader as routes

        self.assertIn("dms-invoice-downloader", APP_KEYS)
        self.assertEqual(APP_LABELS["dms-invoice-downloader"], "DMS Invoice Downloader")
        self.assertEqual(jobs._RESOURCE_BY_TASK[jobs._task_name(routes._run_job)], "dms-portal")
        paths = {route.path for route in routes.router.routes}
        for tail in ("/status", "/login", "/template", "/list", "/run", "/jobs/{job_id}", "/jobs/{job_id}/cancel",
                     "/download/{job_id}", "/download/{job_id}/report"):
            self.assertIn("/api/tools/dms-invoice-downloader" + tail, paths)

    def test_the_password_goes_to_the_job_encrypted(self):
        from app import security
        token = security.encrypt("s3cret")
        self.assertNotIn("s3cret", token)
        self.assertEqual(security.decrypt(token), "s3cret")


if __name__ == "__main__":
    unittest.main()


class SavedSignInAndFixedAddress(unittest.TestCase):
    """Each suite user may keep their own DMS ID and password (encrypted, never sent back); the address is fixed."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from app.database import Base
        from app.models import DmsDownloaderLogin, User
        from app.routers import dms_downloader as routes

        self.routes, self.Login = routes, DmsDownloaderLogin
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine, tables=[User.__table__, DmsDownloaderLogin.__table__])
        self.db = sessionmaker(bind=engine, expire_on_commit=False)()
        self.user = User(email="a@rdc.in", password_hash="x", role="user")
        self.other = User(email="b@rdc.in", password_hash="x", role="user")
        self.db.add_all([self.user, self.other])
        self.db.commit()
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        self.token = "a" * 32
        (folder / f"{self.token}.csv").write_text("Invoice Number\nKM/2026/72\n", encoding="utf-8")
        self.jobs = []
        for target, value in ((routes, "_ROOT"), (routes, "SCRATCH_DIR")):
            patcher = mock.patch.object(target, value, folder)
            patcher.start(); self.addCleanup(patcher.stop)
        patcher = mock.patch.object(routes, "submit_job", lambda fn, spec, secret, *a, **k: self.jobs.append((spec, secret)) or "job1")
        patcher.start(); self.addCleanup(patcher.stop)
        patcher = mock.patch.dict("os.environ", {"DMS_DOWNLOADER_URL": ""})
        patcher.start(); self.addCleanup(patcher.stop)

    def _run(self, user_id="HITU", password="", remember=True, user=None):
        return self.routes.run(self.routes.RunIn(token=self.token, user_id=user_id, password=password, remember=remember),
                               user or self.user, self.db)

    def _password_used(self):
        from app import security
        return security.decrypt(self.jobs[-1][1])

    def test_the_address_is_always_the_real_dms_and_cannot_be_sent(self):
        self.assertNotIn("url", self.routes.RunIn.model_fields)
        self._run(password="pw1")
        self.assertEqual(self.jobs[-1][0]["url"], "https://dms.rdc.in/")
        self.assertEqual(self.routes.status(self.user, self.db)["dms_url"], "https://dms.rdc.in/")

    def test_a_run_remembers_and_the_next_run_needs_no_password(self):
        self._run(password="pw1")
        row = self.db.get(self.Login, self.user.id)
        self.assertEqual(row.dms_user_id, "HITU")
        self.assertNotIn("pw1", row.password_encrypted)
        status = self.routes.status(self.user, self.db)
        self.assertEqual(status["saved_user_id"], "HITU")
        self.assertNotIn("pw1", repr(status))
        self._run(user_id="hitu")                          # blank password, same ID (any case): the saved one is used
        self.assertEqual(self._password_used(), "pw1")

    def test_saved_sign_ins_belong_to_one_suite_user(self):
        self._run(password="pw1")
        self.assertIsNone(self.routes.status(self.other, self.db)["saved_user_id"])
        with self.assertRaises(self.routes.HTTPException):
            self._run(user=self.other)                    # another user cannot use it

    def test_another_dms_id_needs_its_password(self):
        self._run(password="pw1")
        with self.assertRaises(self.routes.HTTPException) as caught:
            self._run(user_id="SOMEONE")
        self.assertIn("password", caught.exception.detail)

    def test_unticking_remember_forgets_and_save_and_forget_buttons_work(self):
        self._run(password="pw1", remember=False)
        self.assertIsNone(self.db.get(self.Login, self.user.id))
        self.routes.save_login(self.routes.LoginIn(user_id="HITU", password="pw2"), self.user, self.db)
        self._run()
        self.assertEqual(self._password_used(), "pw2")
        self._run(password="pw3")                         # a typed password replaces the saved one
        self._run()
        self.assertEqual(self._password_used(), "pw3")
        self.routes.forget_login(self.user, self.db)
        self.assertIsNone(self.db.get(self.Login, self.user.id))
        with self.assertRaises(self.routes.HTTPException):
            self._run()

    def test_a_saved_password_the_server_can_no_longer_read_asks_for_it_again(self):
        self._run(password="pw1")
        row = self.db.get(self.Login, self.user.id)
        row.password_encrypted = "made-with-another-key"
        self.db.commit()
        with self.assertRaises(self.routes.HTTPException) as caught:
            self._run()
        self.assertIn("Type it again", caught.exception.detail)
        self.assertIsNone(self.db.get(self.Login, self.user.id))

    def test_saving_without_a_password_needs_one_already_saved_for_that_id(self):
        with self.assertRaises(self.routes.HTTPException):
            self.routes.save_login(self.routes.LoginIn(user_id="HITU", password=""), self.user, self.db)
