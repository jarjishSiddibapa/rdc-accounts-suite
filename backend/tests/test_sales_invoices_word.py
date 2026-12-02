"""RDC Sales Invoice Generator, the 'Microsoft Word' way of making the pages: what goes into the template fields, the QR
codes and fonts of the exported page, and - with a stand-in worker program - the supervision that must keep a hung Word
from ever stopping the web app (time limit, restart with a new template copy, cancel, one run at a time).

Nothing here needs Word. One test at the end drives the real Word and the real template when the machine has them and
SALES_INVOICE_REAL_WORD=1 is set (it starts a hidden Word for about 15 seconds)."""

import io
import os
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pymupdf
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.services.sales_invoices import engine as inv_engine
from app.services.sales_invoices import word_render
from app.services.sales_invoices.models import SalesInvoiceCustomer, SalesInvoiceCustomerSync
from test_sales_invoices import ASSETS, IRN, RunErp, q1_row, q2_row, signed_payload, text_of


def fake_tags() -> tuple:
    """97 made-up template fields; the ones the rules look at are put where the real template has them."""
    tags = [("", f"<?NOT_USED_{n}?>") for n in range(1, 98)]
    special = {
        16: "<?ORG_ADDR1?>", 28: "<?xdofx:if CSTMR_GST_NUMBER1 is null then 'x' else CSTMR_GST_NUMBER1?>", 31: "<?ORDER_NO?>",
        33: "<?TICKET_DAT?>", 47: "<?for-each:IRN_ROW?>", 49: "<?xdofx:if CSTMR_GST_NUMBER!='' then IRN?>",
        62: '<?xdofo:foreign-object  select=".//I"?>', 63: "<?position()?>", 64: "<?DESCRI?>",
        67: "<?PROD_QTY?>", 68: "<?UNITPRICE?>", 69: "<?(PROD_QTY)*(UNITPRICE)?>", 81: "<?INV_TOTAL?>",
        82: "<?xdoxslt:toWordsAmt(INV_TOTAL)?>", 92: '<?xdofo:foreign-object select=".//B"?>',
    }
    for n, tag in special.items():
        tags[n - 1] = ("", tag)
    return tuple(tags)


class Plan(unittest.TestCase):
    def setUp(self):
        self._tags = word_render.tags
        word_render.tags = fake_tags
        self.addCleanup(setattr, word_render, "tags", self._tags)

    def test_a_plain_invoice_cuts_the_certification_blocks_and_keeps_the_tax_invoice_branch(self):
        plan = word_render.plan(q1_row(), q2_row())
        # no KFC / OCI / BG / BG2 / BG3 flags and TRUCKWISE_FLAG 'YES': pairs 12-13 (challan title) and the five logo blocks go
        self.assertEqual(set(plan["remove_pairs"]), {(2, 3), (4, 5), (6, 7), (8, 9), (10, 11), (12, 13)})
        self.assertEqual(plan["remove_pairs"], sorted(plan["remove_pairs"], reverse=True))   # reverse document order
        self.assertEqual(len(plan["kept"]), 97 - 12)
        self.assertEqual(len(plan["results"]), len(plan["kept"]))

    def test_a_plant_with_a_certification_keeps_its_block_and_a_challan_swaps_the_title(self):
        plan = word_render.plan(q1_row(OCI_CIRT="Y", TRUCKWISE_FLAG="NO"), None)
        self.assertNotIn((4, 5), plan["remove_pairs"])
        self.assertIn((14, 15), plan["remove_pairs"])
        self.assertNotIn((12, 13), plan["remove_pairs"])

    def test_every_field_gets_the_text_the_desktop_app_would_put_there(self):
        plan = word_render.plan(q1_row(), q2_row())
        by_field = dict(zip(plan["kept"], plan["results"]))
        self.assertEqual(by_field[16], "Plot 1, Test Industrial Area, Dist-Pune")
        self.assertEqual(by_field[28], "Not Applicable")                    # no second GST number
        self.assertEqual(by_field[31], "5XY26ARS1001")
        self.assertEqual(by_field[33], "2026-11-05")                         # the ERP's date text goes in as it is
        self.assertEqual(by_field[47], "")                                   # template logic: nothing printed
        self.assertEqual(by_field[49], "")                                   # the repeat of the IRN
        self.assertEqual(by_field[62], "")                                   # the QR pictures are placed afterwards
        self.assertEqual(by_field[63], "1")
        self.assertEqual(by_field[67], "6.00")                               # amounts: two decimals with thousands commas
        self.assertEqual(by_field[68], "4,402.66")
        self.assertEqual(by_field[69], "26,415.96")                          # quantity x unit price
        self.assertEqual(by_field[81], "31,170.84")
        self.assertEqual(by_field[82], "Thirty One Thousand One Hundred Seventy and Eighty Four Paise Only")

    def test_fixed_texts_extra_item_rows_and_one_line_fields_travel_with_the_plan(self):
        row = q1_row(_FIELD_VALUES={69: "123.00"}, _FIT_FIELDS=[67, 69], _EXTRA_ITEM_ROWS=[{64: "second line", 67: "1.00"}])
        plan = word_render.plan(row, None)
        self.assertEqual(dict(zip(plan["kept"], plan["results"]))[69], "123.00")
        self.assertEqual(plan["fit"], [67, 69])
        self.assertEqual(plan["extra_rows"], [{64: "second line", 67: "1.00"}])

    def test_a_template_with_the_wrong_number_of_fields_is_refused(self):
        word_render.tags = lambda: fake_tags()[:90]
        with self.assertRaises(word_render.WordFailed):
            word_render.plan(q1_row(), None)


def blank_page(extra_text: str = "") -> bytes:
    """A stand-in for what Word exports: a page whose signature row says 'For RDC Concrete' where the template has it."""
    doc = pymupdf.open()
    page = doc.new_page(width=595.32, height=841.92)
    page.insert_text((30, 590), "For RDC Concrete (INDIA) Limited", fontsize=8)
    page.insert_text((30, 100), "Tax Invoice 5XY26ARS1001 Rs 31170.84", fontsize=8)
    if extra_text:
        page.insert_text((470, 70), extra_text, fontsize=8)
    return doc.tobytes()


class ExportedPage(unittest.TestCase):
    def test_both_qr_codes_are_placed_and_scan_back_to_what_they_carry(self):
        import zxingcpp
        from PIL import Image

        payload = signed_payload("5XY26ARS1001", 31170.84)
        pdf = word_render.finish_page(blank_page(), "5XY26ARS1001", payload)
        doc = pymupdf.open(stream=pdf, filetype="pdf")
        self.assertEqual(len(doc[0].get_images()), 2)
        pix = doc[0].get_pixmap(dpi=300)
        image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples).convert("L")
        found = {code.text for code in zxingcpp.read_barcodes(image)}
        self.assertEqual(found, {"5XY26ARS1001", payload})

    def test_an_invoice_without_e_invoice_gets_only_the_order_number_code(self):
        pdf = word_render.finish_page(blank_page(), "5XY26ARS1001", None)
        self.assertEqual(len(pymupdf.open(stream=pdf, filetype="pdf")[0].get_images()), 1)

    def test_text_in_the_place_of_a_qr_code_is_refused_not_covered(self):
        with self.assertRaises(word_render.WordFailed):
            word_render.finish_page(blank_page("covered"), "5XY26ARS1001", None)

    def test_a_page_without_the_signature_row_is_refused(self):
        doc = pymupdf.open()
        doc.new_page().insert_text((30, 100), "something else")
        with self.assertRaises(word_render.WordFailed):
            word_render.finish_page(doc.tobytes(), None, "text")

    def test_the_text_survives_the_cutting_down_of_the_fonts(self):
        pdf = word_render.finish_page(blank_page(), "5XY26ARS1001", signed_payload("5XY26ARS1001", 1.0))
        self.assertIn("Tax Invoice 5XY26ARS1001 Rs 31170.84", text_of(pdf))
        self.assertIn("For RDC Concrete", text_of(pdf))


# A stand-in for word_worker.py: the same conversation, with behaviours chosen by the template copy's folder, so a
# restart (a new folder) can behave differently from the first start.
FAKE_WORKER = textwrap.dedent('''
    import os, pickle, struct, sys, time
    template, folder, parent = sys.argv[1], sys.argv[2], int(sys.argv[3])
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    mode = open(os.path.join(os.environ["FAKE_STATE"], "mode.txt")).read().strip()
    def send(obj):
        data = pickle.dumps(obj, protocol=4); out.write(struct.pack("<I", len(data)) + data); out.flush()
    def recv():
        head = inp.read(4)
        if len(head) < 4: return None
        (n,) = struct.unpack("<I", head); return pickle.loads(inp.read(n))
    seen = os.path.join(os.environ["FAKE_STATE"], "starts.txt")
    with open(seen, "a") as fh: fh.write(os.path.basename(template) + "\\n")
    starts = len(open(seen).read().split())
    if mode == "never_ready": time.sleep(600)
    if mode == "slow_ready": time.sleep(2); send(("ready", 4242)); time.sleep(600)
    send(("ready", None))
    while True:
        message = recv()
        if message is None or message[0] == "quit": break
        if mode == "hang" or (mode == "hang_first" and starts == 1): time.sleep(600)
        if mode == "die_first" and starts == 1: os._exit(3)
        if mode == "error": send(("error", "no such field", True)); continue
        send(("pdf", open(os.path.join(os.environ["FAKE_STATE"], "page.pdf"), "rb").read()))
''')


class Supervision(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.folder.name)
        self.addCleanup(self.folder.cleanup)
        (self.root / "page.pdf").write_bytes(blank_page())
        (self.root / "fake_worker.py").write_text(FAKE_WORKER)
        (self.root / "template.rtf.doc").write_text("not a template: the stand-in worker never reads it")
        os.environ["FAKE_STATE"] = str(self.root)
        self.addCleanup(os.environ.pop, "FAKE_STATE", None)
        patches = {"TEMPLATE_FILE": self.root / "template.rtf.doc", "LOCK_FILE": self.root / "word.lock", "tags": fake_tags}
        for name, value in patches.items():
            old = getattr(word_render, name)
            setattr(word_render, name, value)
            self.addCleanup(setattr, word_render, name, old)

    def mode(self, mode: str):
        (self.root / "mode.txt").write_text(mode)
        starts = self.root / "starts.txt"
        if starts.exists():
            starts.unlink()

    def maker(self, **kw) -> word_render.WordMaker:
        kw = {"start_timeout": 10, "call_timeout": 2, **kw}
        maker = word_render.WordMaker(self.root / "run", worker_command=[sys.executable, "-I", str(self.root / "fake_worker.py")], **kw)
        self.addCleanup(maker.close)
        return maker

    def starts(self) -> list[str]:
        return (self.root / "starts.txt").read_text().split()

    def render(self, maker):
        return maker.render(q1_row(), q2_row(), q2_row()["QR_CODE_PAYLOAD"])

    def test_invoices_come_back_with_their_qr_codes_from_one_worker(self):
        self.mode("ok")
        maker = self.maker()
        for _ in range(3):
            pdf, qr_text = self.render(maker)
            self.assertEqual(len(pymupdf.open(stream=pdf, filetype="pdf")[0].get_images()), 2)
            self.assertEqual(qr_text, q2_row()["QR_CODE_PAYLOAD"])
        self.assertEqual(len(self.starts()), 1)

    def test_a_worker_that_never_answers_is_ended_and_the_invoice_is_made_by_a_new_one_with_a_new_template_copy(self):
        self.mode("hang_first")
        maker = self.maker()
        began = time.monotonic()
        pdf, _ = self.render(maker)
        self.assertLess(time.monotonic() - began, 15)
        self.assertTrue(pdf.startswith(b"%PDF-"))
        names = self.starts()
        self.assertEqual(len(names), 2)
        self.assertNotEqual(names[0], names[1])        # Word remembers a file that crashed it by its name
        self.assertEqual(maker.hangs_in_a_row, 0)

    def test_a_worker_that_dies_is_replaced_and_the_invoice_still_comes(self):
        self.mode("die_first")
        pdf, _ = self.render(self.maker())
        self.assertTrue(pdf.startswith(b"%PDF-"))

    def test_word_that_keeps_hanging_stops_the_run_with_a_clear_message_and_does_not_wait_again(self):
        self.mode("hang")
        maker = self.maker(call_timeout=1)
        with self.assertRaises(word_render.WordFailed) as caught:
            self.render(maker)
        self.assertIn("keeps hanging", str(caught.exception))
        began = time.monotonic()
        with self.assertRaises(word_render.WordFailed):
            self.render(maker)                          # the next invoices fail at once instead of waiting 3 x the limit
        self.assertLess(time.monotonic() - began, 1)

    def test_a_word_that_cannot_start_is_reported_once(self):
        self.mode("never_ready")
        maker = self.maker(start_timeout=1)
        with self.assertRaises(word_render.WordFailed) as caught:
            self.render(maker)
        self.assertIn("could not be started", str(caught.exception))

    def test_an_invoice_word_cannot_fill_is_reported_without_stopping_the_others(self):
        self.mode("error")
        maker = self.maker()
        with self.assertRaises(word_render.WordFailed) as caught:
            self.render(maker)
        self.assertIn("no such field", str(caught.exception))
        self.assertEqual(maker.broken, "")

    def test_cancel_ends_a_waiting_worker_at_once(self):
        self.mode("hang")
        stop = threading.Event()
        maker = self.maker(call_timeout=60, cancelled=stop.is_set)
        threading.Timer(1.0, stop.set).start()
        began = time.monotonic()
        with self.assertRaises(InterruptedError):
            self.render(maker)
        self.assertLess(time.monotonic() - began, 10)
        self.assertIsNone(maker.proc)

    def test_cancel_while_word_is_still_starting_still_ends_that_word(self):
        """The worker had not yet said which Word is its own: cancel waits for it, so no Word is left behind."""
        self.mode("slow_ready")
        stop = threading.Event()
        maker = self.maker(cancelled=stop.is_set)
        ended = []
        old = word_render._kill_word
        word_render._kill_word = ended.append
        self.addCleanup(setattr, word_render, "_kill_word", old)
        threading.Timer(0.5, stop.set).start()
        with self.assertRaises(InterruptedError):
            self.render(maker)
        self.assertEqual(ended, [4242])
        self.assertIsNone(maker.proc)

    def test_only_one_run_uses_word_at_a_time(self):
        first, second = word_render._MachineLock(), word_render._MachineLock()
        first.acquire(lambda: False, lambda text: None)
        told = []
        try:
            with self.assertRaises(InterruptedError):
                second.acquire(lambda: True, told.append)
            second2 = word_render._MachineLock()
            threading.Timer(1.0, first.release).start()
            second2.acquire(lambda: False, told.append)         # gets it as soon as the first run lets go
            second2.release()
        finally:
            first.release()
        self.assertTrue(told)

    def test_closing_removes_the_work_folder(self):
        self.mode("ok")
        maker = self.maker()
        self.render(maker)
        self.assertTrue((self.root / "run" / "word").exists())
        maker.close()
        self.assertFalse((self.root / "run" / "word").exists())


class Status(unittest.TestCase):
    def test_word_is_offered_only_with_a_stored_template_of_97_fields(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            old = word_render.TEMPLATE_FILE
            word_render.TEMPLATE_FILE = Path(folder) / "none.rtf.doc"
            try:
                state = word_render.status()
                self.assertFalse(state["available"])
                self.assertTrue(state["reason"])
            finally:
                word_render.TEMPLATE_FILE = old


class InTheEngine(unittest.TestCase):
    """A whole run with the Word way chosen, the Word maker replaced by one that returns the drawn page."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.folder.name)
        self.sql = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.sql, tables=[SalesInvoiceCustomer.__table__, SalesInvoiceCustomerSync.__table__])
        self.db = sessionmaker(bind=self.sql)()
        self.addCleanup(self.folder.cleanup)
        self.addCleanup(self.sql.dispose)
        self.addCleanup(self.db.close)

    def run_it(self, maker_class, **spec):
        spec = {"numbers": ["5XY26ARS1001", "5XY26ARS1002"], "codes": [], "names": [], "input": None, "sheet": None,
                "start": "2026-11-01", "end": "2026-11-30", "pdf_maker": "word", **spec}
        saved = inv_engine.Erp, inv_engine.load_assets, inv_engine.word_render.WordMaker
        inv_engine.Erp = lambda cancelled=None: RunErp()
        inv_engine.load_assets = lambda: self.fail("the pictures are not needed when Word makes the pages")
        inv_engine.word_render.WordMaker = maker_class
        try:
            result = inv_engine.run(spec, str(self.root / "out.zip"), "T.zip", self.db)
        finally:
            inv_engine.Erp, inv_engine.load_assets, inv_engine.word_render.WordMaker = saved
        archive = zipfile.ZipFile(result["output_path"])
        self.addCleanup(archive.close)
        return result, archive

    def test_the_pages_come_from_the_word_maker_and_it_is_closed_when_the_run_ends(self):
        from app.services.sales_invoices import render

        made = []

        class FakeMaker:
            def __init__(self, work_dir, cancelled=None, notify=None):
                self.closed = False
                made.append(self)
                self.calls = 0

            def render(self, q1, q2, payload):
                self.calls += 1
                return render.render_invoice(q1, q2, payload, ASSETS)

            def close(self):
                self.closed = True

        result, zf = self.run_it(FakeMaker)
        self.assertEqual(result["pdf_maker"], "word")
        self.assertEqual(result["counts"], {"Yes": 1, "Check - see remarks": 1})
        self.assertEqual(len(made), 1)
        self.assertEqual(made[0].calls, 2)
        self.assertTrue(made[0].closed)
        self.assertEqual(sum(n.endswith(".pdf") for n in zf.namelist()), 2)
        self.assertFalse([n for n in zf.namelist() if "word" in n.split("/")[0]])
        book = openpyxl.load_workbook(io.BytesIO(zf.read("Invoice PDF status.xlsx")))
        self.assertTrue(any("Microsoft Word" in str(c.value) for sheet in book for row in sheet.iter_rows() for c in row if c.value))

    def test_an_invoice_word_cannot_make_is_reported_as_not_made_and_the_rest_go_on(self):
        from app.services.sales_invoices import render

        class FlakyMaker:
            def __init__(self, work_dir, cancelled=None, notify=None):
                self.n = 0

            def render(self, q1, q2, payload):
                self.n += 1
                if q1["ORDER_NO"] == "5XY26ARS1002":
                    raise word_render.WordFailed("Word stopped answering")
                return render.render_invoice(q1, q2, payload, ASSETS)

            def close(self):
                pass

        result, zf = self.run_it(FlakyMaker)
        self.assertEqual(result["counts"], {"Yes": 1, "No": 1})
        ws = openpyxl.load_workbook(io.BytesIO(zf.read("Invoice PDF status.xlsx")))["Status"]
        head = [c.value for c in ws[1]]
        rows = {r[3]: dict(zip(head, r)) for r in ws.iter_rows(min_row=2, values_only=True)}
        self.assertEqual(rows["5XY26ARS1002"]["PDF Generated"], "No")
        self.assertIn("Not made", rows["5XY26ARS1002"]["Remarks"])      # (the fake ERP has no AR rows to fall back on)
        self.assertEqual(rows["5XY26ARS1001"]["PDF Generated"], "Yes")

    def test_the_word_way_takes_fewer_invoices_than_the_drawn_way(self):
        self.assertLess(inv_engine.max_invoices({"pdf_maker": "word"}), inv_engine.max_invoices({"pdf_maker": "drawn"}))
        self.assertEqual(inv_engine.max_invoices({}), inv_engine.MAX_INVOICES)


class Routes(unittest.TestCase):
    def test_choosing_word_where_it_cannot_run_is_refused_with_the_reason(self):
        from fastapi import HTTPException

        from app.routers import sales_invoices as routes

        body = routes.SelectionIn(numbers=["5XY26ARS1001"], start="2026-11-01", end="2026-11-30", pdf_maker="word")
        saved = word_render.status
        word_render.status = lambda: {"available": False, "reason": "Microsoft Word is not installed on this server."}
        try:
            with self.assertRaises(HTTPException) as caught:
                routes.run(body, user=SimpleNamespace(id=1))
        finally:
            word_render.status = saved
        self.assertEqual(caught.exception.status_code, 409)
        self.assertIn("not installed", caught.exception.detail)

    def test_the_choice_is_part_of_the_spec_and_defaults_to_drawn(self):
        from app.routers import sales_invoices as routes

        base = dict(numbers=["5XY26ARS1001"], start="2026-11-01", end="2026-11-30")
        self.assertEqual(routes._spec(routes.SelectionIn(**base))["pdf_maker"], "drawn")
        self.assertEqual(routes._spec(routes.SelectionIn(**base, pdf_maker="word"))["pdf_maker"], "word")
        with self.assertRaises(ValueError):
            routes.SelectionIn(**base, pdf_maker="printer")


@unittest.skipUnless(os.environ.get("SALES_INVOICE_REAL_WORD") == "1" and word_render.status()["available"],
                     "needs Microsoft Word, the stored invoice template and SALES_INVOICE_REAL_WORD=1 (starts a hidden Word)")
class RealWord(unittest.TestCase):
    def test_word_makes_the_page_and_the_checks_read_it(self):
        from app.services.sales_invoices import checks

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, word_render.WordMaker(Path(folder)) as maker:
            payload = signed_payload("5XY26ARS1001", 31170.84)
            pdf, qr_text = maker.render(q1_row(), q2_row(QR_CODE_PAYLOAD=payload), payload)
        text = text_of(pdf)
        self.assertIn("5XY26ARS1001", text)
        self.assertIn("31170.84", text)
        self.assertIn("Tax Invoice", text.title().replace("TAX INVOICE", "Tax Invoice"))
        info = checks.read_pdf(pdf, qr_text)
        pages, has_number, has_amount = checks.number_and_amount(info, "5XY26ARS1001", 31170.84)
        self.assertEqual((pages, has_number, has_amount), (1, True, True))
        self.assertGreaterEqual(len(pymupdf.open(stream=pdf, filetype="pdf")[0].get_images()), 2)   # the two QR codes at least


if __name__ == "__main__":
    unittest.main()
