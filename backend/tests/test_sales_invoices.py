"""RDC Sales Invoice Generator: the invoice page, the amount in words, the input list, the customer-name cache and
the checks. Every name, number and amount here is made up; the pictures are plain test squares (the real logo, seal
and signature are never in the repository)."""

import base64
import io
import json
import re
import unittest
from datetime import date, datetime
from types import SimpleNamespace

import openpyxl
import pymupdf
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.permissions import APP_KEYS, APP_LABELS
from app.services.sales_invoices import checks, customers, input_sheet, render
from app.services.sales_invoices.assets import Assets
from app.services.sales_invoices.models import SalesInvoiceCustomer, SalesInvoiceCustomerSync


def _png(color, size=(40, 30)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return out.getvalue()


ASSETS = Assets({name: _png(color) for name, color in (
    ("logo", "green"), ("seal", "blue"), ("badge", "red"), ("signature", "black"), ("qci", "orange"), ("bv", "gray"),
    ("tuv", "purple"), ("iso", "navy"))})

IRN = "a" * 20 + "0123456789" * 4 + "abcd"          # 64 hex characters
IRN = "".join(c for c in IRN if c in "0123456789abcdef")[:64].ljust(64, "b")


def signed_payload(doc_no, total, buyer="29AAAAA0000A1Z5") -> str:
    """A made-up signed e-invoice QR text: header.payload.signature, the payload holding the invoice facts."""
    def part(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")
    data = json.dumps({"DocNo": doc_no, "TotInvVal": total, "BuyerGstin": buyer})
    return f"{part({'alg': 'RS256'})}.{part({'data': data})}.c2lnbmF0dXJl"


def q1_row(**changes) -> dict:
    row = {
        "ORG_ID": "XY1", "ORG_ADDR1": "Plot 1, Test Industrial Area, Dist-Pune", "ORG_ADDR2": "MH,PIN -411001",
        "PLANT_PHONE_NUMBER": None, "ORG_GSTNO": "27AAAAA0000A1Z5", "TAN": "ABCD12345E", "CUST_CODE": 100123,
        "CUST_NAME": "ACME BUILDERS PRIVATE LIMITED",
        "BILL_TO_ADD1": "1 Test Road\nNear Test Hotel, Testville\nPUNE,Maharashtra 411001",
        "SHIP_DEL_ADD": "Site 7, Test Estate\nPUNE,Maharashtra411002",
        "CSTMR_GST_NUMBER": "27AAAAB1111B1Z6", "CSTMR_GST_NUMBER1": None, "CSTMR_PAN_NUMBER": "AAAAB1111B",
        "CSTMR_PAN_NUMBER1": "AAAAB1111B", "ORDER_NO": "5XY26ARS1001", "PAYMENT_TERM": "30 Days",
        "TICKET_DAT": "2026-11-05", "PRODTIME": "14:55:15", "EXEMPTION_NUM": None, "BILL_TO_STATE": "Maharashtra",
        "SHIP_TO_STATE": "Maharashtra", "ORG_CODE": "27", "ORG_CODE_1": "27", "VEHICLENUMBER": "MH12AB1234",
        "PLACE_OF_SUPPLY": "Pune", "SALESORDER1": 200700000001, "CUST_PO_NUM": "PO/77/1", "DESCRI": "M25 Normal",
        "HSN_CODE": "38245010", "UOM": "CUM", "PROD_QTY": 6.0, "UNITPRICE": 4402.66, "CGST_RATE": 9, "CGST": 2377.44,
        "SGST_RATE": 9, "SGST": 2377.44, "IGST_RATE": None, "IGST": 0, "GROSS_AMT": 31170.84, "TCS_RATE": None,
        "TCS": None, "KFC_RATE": None, "KFC": 0, "INV_TOTAL": 31170.84, "CEMENT_TYPE": "PPC", "MAX_AGG_SIZE": "20mm",
        "ADMIXTURE_TYPE": "PCEA", "SLUMP": "Slump : 120 +/- 25 mm", "BATCHCODE": "XY1/BP1/2026/1",
        "TO_ORDQTY": 2000, "CUM_QTY": 1559.39, "TYPE_OF_WORK": "Without Pump", "TRUCKWISE_FLAG": "YES",
        "KFC_ORG": None, "OCI_CIRT": None, "BG_ORG": None, "BG2_ORG": None, "BG3_ORG": None,
    }
    row.update(changes)
    return row


def q2_row(**changes) -> dict:
    row = {"IRN": IRN, "ACK_NO": "112000000000001", "ACKDATE": "2026-11-05 14:58:00", "EWBNO": "152000000001",
           "EWBDT": "2026-11-05 14:58:00", "QR_CODE_PAYLOAD": signed_payload("5XY26ARS1001", 31170.84)}
    row.update(changes)
    return row


def text_of(pdf: bytes) -> str:
    doc = pymupdf.open("pdf", pdf)
    try:
        return "".join(page.get_text() for page in doc)
    finally:
        doc.close()


class AmountInWords(unittest.TestCase):
    def test_indian_grouping_and_paise(self):
        self.assertEqual(render.amount_in_words_inr(31170.84),
                         "Thirty One Thousand One Hundred Seventy and Eighty Four Paise Only")
        self.assertEqual(render.amount_in_words_inr(56994), "Fifty Six Thousand Nine Hundred Ninety Four Only")
        self.assertEqual(render.amount_in_words_inr(12345678), "One Crore Twenty Three Lakh Forty Five Thousand Six "
                                                              "Hundred Seventy Eight Only")
        self.assertEqual(render.amount_in_words_inr(0), "Zero Only")
        self.assertEqual(render.amount_in_words_inr(None), "")


class FieldValues(unittest.TestCase):
    def test_numbers_dates_and_defaults_print_like_the_template(self):
        v = render.field_values(q1_row())
        self.assertEqual(v[68], "4,402.66")            # unit price keeps thousands separators
        self.assertEqual(v[71], "2377.44")             # the amounts do not
        self.assertEqual(v[81], "31170.84")
        self.assertEqual(v[69], "26415.96")            # quantity x unit price
        self.assertEqual(v[88], "2,000.00")            # order quantity
        self.assertEqual(v[33], "05-11-2026")          # the ERP gives yyyy-mm-dd
        self.assertEqual(v[44], "05-11-2026 14:55:15")  # delivery date and time
        self.assertEqual(v[28], "Not Applicable")      # no ship-to GSTIN
        self.assertEqual(v[70], "9")                   # a rate is printed without decimals

    def test_a_line_break_in_an_address_is_a_space_that_cannot_break(self):
        v = render.field_values(q1_row())
        self.assertNotIn("\n", v[25])
        self.assertIn("Hotel, Testville" if False else "Road Near", v[25])

    def test_fixed_values_replace_template_fields(self):
        v = render.field_values(q1_row(_FIELD_VALUES={69: "123.00"}))
        self.assertEqual(v[69], "123.00")


class Wrapping(unittest.TestCase):
    def setUp(self):
        self.doc = pymupdf.open()
        self.sheet = render.Sheet(self.doc, render.fonts())

    def tearDown(self):
        self.doc.close()

    def test_words_wrap_inside_the_width(self):
        lines = self.sheet.wrap("alpha beta gamma delta epsilon zeta eta theta", 60, 8.04)
        self.assertGreater(len(lines), 1)
        self.assertTrue(all(self.sheet.width(line, 8.04) <= 60.01 for line in lines))
        self.assertEqual(" ".join(lines), "alpha beta gamma delta epsilon zeta eta theta")

    def test_a_hyphen_is_a_break_and_a_hard_space_is_not(self):
        wide = max(self.sheet.width("Dist-", 8.04), self.sheet.width("Pune", 8.04)) + 1
        self.assertLess(wide, self.sheet.width("Dist-Pune", 8.04))
        self.assertEqual(self.sheet.wrap("Dist-Pune", wide, 8.04), ["Dist-", "Pune"])
        hard = "Road" + chr(160) + "Near"
        room = self.sheet.width("Road Near", 8.04) + 1
        self.assertEqual(self.sheet.wrap("aaa " + hard, room, 8.04), ["aaa", hard])

    def test_an_unbroken_token_is_cut_by_characters(self):
        token = "0123456789abcdef" * 4
        lines = self.sheet.wrap(token, 100, 8.04)
        self.assertGreater(len(lines), 1)
        self.assertEqual("".join(lines), token)


class InvoicePage(unittest.TestCase):
    def test_one_page_with_the_number_amount_irn_and_ordinary_spaces(self):
        pdf = render.render_invoice_pdf(q1_row(ORDER_NO="5XY26BP1-2419"), q2_row(
            QR_CODE_PAYLOAD=signed_payload("5XY26BP1-2419", 31170.84)), signed_payload("5XY26BP1-2419", 31170.84), ASSETS)
        doc = pymupdf.open("pdf", pdf)
        self.assertEqual(doc.page_count, 1)
        text = text_of(pdf)
        doc.close()
        flat = "".join(text.split())
        self.assertIn("TAXINVOICE", flat)
        self.assertIn("5XY26BP1-2419", flat)                 # the hyphen is a real hyphen, so a search finds it
        self.assertIn("31170.84", flat)
        self.assertIn(IRN, flat)
        self.assertNotIn(" ", text)
        self.assertNotIn("‐", text)
        self.assertIn("ACMEBUILDERSPRIVATELIMITED", flat)
        self.assertIn("ThirtyOneThousandOneHundredSeventyandEightyFourPaiseOnly", flat)

    def test_a_delivery_challan_is_titled_so(self):
        flat = "".join(text_of(render.render_invoice_pdf(q1_row(TRUCKWISE_FLAG="NO"), {}, None, ASSETS)).split())
        self.assertIn("DELIVERYCHALLAN", flat)
        self.assertNotIn("TAXINVOICE", flat)

    def test_the_two_qr_codes_scan_back_to_what_they_carry(self):
        import zxingcpp

        payload = q2_row()["QR_CODE_PAYLOAD"]
        pdf = render.render_invoice_pdf(q1_row(), q2_row(), payload, ASSETS)
        page = pymupdf.open("pdf", pdf)[0]
        found = set()
        for dpi in (300, 600):
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
            found |= {c.text for c in zxingcpp.read_barcodes(Image.frombytes("L", (pix.width, pix.height), pix.samples))}
        self.assertIn("5XY26ARS1001", found)                 # the small code in the letterhead: the invoice number
        self.assertIn(payload, found)                         # the signed e-invoice code

    def test_a_bitmap_qr_is_turned_back_into_its_text(self):
        import qrcode

        out = io.BytesIO()
        qrcode.make("signed-text-of-the-e-invoice").save(out, "PNG")
        self.assertEqual(render.qr_payload_to_text(base64.b64encode(out.getvalue()).decode()),
                         "signed-text-of-the-e-invoice")
        self.assertEqual(render.qr_payload_to_text("plain.signed.text"), "plain.signed.text")

    def test_certification_logos_make_the_letterhead_taller(self):
        plain = pymupdf.open("pdf", render.render_invoice_pdf(q1_row(), q2_row(), None, ASSETS))[0]
        logos = pymupdf.open("pdf", render.render_invoice_pdf(q1_row(OCI_CIRT="Y", BG_ORG="Y"), q2_row(), None, ASSETS))[0]
        first_line = lambda page: min(w[1] for w in page.get_text("words") if w[4] == "Phone")  # noqa: E731
        self.assertGreater(first_line(logos), first_line(plain))

    def test_every_invoice_line_gets_a_row_and_too_many_do_not_fit(self):
        rows = [{n: str(n) for n in render.ITEM_FIELDS} | {64: f"Line {k}", 76: f"{k}00.00"} for k in range(2, 5)]
        text = "".join(text_of(render.render_invoice_pdf(q1_row(_EXTRA_ITEM_ROWS=rows), q2_row(), None, ASSETS)).split())
        for k in range(2, 5):
            self.assertIn(f"Line{k}", text)
        many = [{n: "x" for n in render.ITEM_FIELDS} for _ in range(60)]
        with self.assertRaises(render.InvoiceTooLong):
            render.render_invoice_pdf(q1_row(_EXTRA_ITEM_ROWS=many), q2_row(), None, ASSETS)


class InputList(unittest.TestCase):
    def test_the_blank_format_reads_back_with_its_example_headings(self):
        data = input_sheet.template_bytes()
        wb = openpyxl.load_workbook(io.BytesIO(data))
        self.assertEqual([c.value for c in wb["Invoices"][1]][:2], ["GST Invoice No", "Invoice No"])

    def test_a_filled_list_is_read_with_old_headings_dates_and_repeats(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Invoices"
        ws.append(["x"])
        ws.append(["GST_TAX_INVOICE_NUM", "INVOICE_NUMBER", "Customer Name", "Invoice Date", "Outstanding Amount"])
        ws.append(["14CH26ARS1630", 411429, "ABC", datetime(2026, 11, 15), "1,25,000.50"])
        ws.append(["14CH26ARS1630", 411429, "ABC", None, None])
        ws.append([None, 5, None, None, None])
        ws.append(["2TA26ARMN12", None, None, "15-11-2026", 10])
        out = io.BytesIO()
        wb.save(out)
        sheet, usable, rows, repeats = input_sheet.read_input(out.getvalue(), "list.xlsx")
        self.assertEqual((sheet, usable), ("Invoices", ["Invoices"]))
        self.assertEqual([r["gst"] for r in rows], ["14CH26ARS1630", "2TA26ARMN12"])
        self.assertEqual(rows[0]["Invoice No"], "411429")
        self.assertEqual(rows[0]["Invoice Date"], datetime(2026, 11, 15))
        self.assertEqual(rows[1]["Invoice Date"], datetime(2026, 11, 15))
        self.assertEqual(rows[0]["Outstanding Amount"], 125000.5)
        self.assertEqual(len(repeats), 2)

    def test_a_file_without_the_heading_or_of_the_wrong_kind_is_refused(self):
        wb = openpyxl.Workbook()
        wb.active.append(["Something", "Else"])
        out = io.BytesIO()
        wb.save(out)
        with self.assertRaises(input_sheet.InputError):
            input_sheet.read_input(out.getvalue(), "list.xlsx")
        with self.assertRaises(input_sheet.InputError):
            input_sheet.read_input(b"x", "list.csv")

    def test_typed_entries_split_on_lines_commas_and_semicolons(self):
        self.assertEqual(input_sheet.lines_from_text("a, b\nc;d\t a\n\n"), ["a", "b", "c", "d"])
        self.assertEqual(input_sheet.lines_from_text("ABC, Pune; XYZ", commas=False), ["ABC, Pune", "XYZ"])


class CustomerNames(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine, tables=[SalesInvoiceCustomer.__table__, SalesInvoiceCustomerSync.__table__])
        self.db = sessionmaker(bind=self.engine)()
        customers.store(self.db, [
            {"ACCOUNT_NUMBER": "101", "PARTY_NAME": "ACME BUILDERS PRIVATE LIMITED", "STATUS": "A"},
            {"ACCOUNT_NUMBER": "102", "PARTY_NAME": "Acme Cement (Pune) Ltd", "STATUS": "A"},
            {"ACCOUNT_NUMBER": "103", "PARTY_NAME": "OLD ACME TRADERS", "STATUS": "I"},
            {"ACCOUNT_NUMBER": "104", "PARTY_NAME": "Zeta Projects, Mumbai", "STATUS": "A"},
            {"ACCOUNT_NUMBER": "105", "PARTY_NAME": "100%_Sure Infra", "STATUS": "A"},
        ])

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def codes(self, found):
        return sorted(c["code"] for rows in found.values() for c in rows)

    def test_the_first_ever_status_leaves_the_sync_row_committed(self):
        """On a new server the page's status call made the sync row and left it uncommitted, then the refresh code
        inserted the same row from another session: the page hung 50 s and failed for everybody."""
        fresh = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(fresh, tables=[SalesInvoiceCustomer.__table__, SalesInvoiceCustomerSync.__table__])
        try:
            first = sessionmaker(bind=fresh)()
            customers.status(first)
            first.rollback()                          # what closing the request's session does with anything uncommitted
            self.assertIsNotNone(first.get(SalesInvoiceCustomerSync, 1))
            first.close()
        finally:
            fresh.dispose()

    def test_suggestions_contain_the_typed_words_active_customers_first(self):
        self.assertEqual([s["code"] for s in customers.suggest(self.db, "acme")], ["101", "102", "103"])
        self.assertEqual([s["code"] for s in customers.suggest(self.db, "acme pune")], ["102"])
        self.assertEqual([s["code"] for s in customers.suggest(self.db, "101")], ["101"])     # by code too
        self.assertEqual(customers.suggest(self.db, "a"), [])                                   # one letter: too wide
        self.assertEqual(customers.suggest(self.db, "nothing like this"), [])

    def test_plain_words_need_every_word_and_a_star_is_any_text(self):
        found, nothing = customers.match(self.db, ["acme builders", "acme*", "*projects*", "quux"])
        self.assertEqual(self.codes({"a": found["acme builders"]}), ["101"])
        self.assertEqual(self.codes({"a": found["acme*"]}), ["101", "102"])                   # the name must START so
        self.assertEqual(self.codes({"a": found["*projects*"]}), ["104"])
        self.assertEqual(nothing, ["quux"])

    def test_question_mark_is_one_letter_and_an_underscore_is_only_an_underscore(self):
        found, nothing = customers.match(self.db, ["acme?", "_sure", "zeta_"])
        self.assertEqual(sorted(nothing), ["acme?", "zeta_"])                                 # '?' = exactly one letter; '_' is not one
        self.assertEqual(self.codes({"a": found["_sure"]}), ["105"])

    def test_the_list_is_replaced_by_the_erp_and_vanished_customers_are_soft_deleted(self):
        customers.store(self.db, [{"ACCOUNT_NUMBER": "101", "PARTY_NAME": "ACME BUILDERS PVT LTD", "STATUS": "A"}])
        self.assertEqual([s["name"] for s in customers.suggest(self.db, "acme")], ["ACME BUILDERS PVT LTD"])
        self.assertTrue(self.db.get(SalesInvoiceCustomer, "103").is_deleted)
        self.assertEqual(customers.status(self.db)["count"], 1)

    def test_a_refresh_is_due_once_a_day_and_only_one_runs_at_a_time(self):
        state = customers.status(self.db)
        self.assertFalse(state["due"])                                                          # stored just now
        row = customers.sync_row(self.db)
        row.last_success_at = datetime(2020, 1, 1)
        self.db.commit()
        self.assertTrue(customers.status(self.db)["due"])
        self.assertTrue(customers.begin_refresh(self.db))
        self.assertFalse(customers.begin_refresh(self.db))
        self.assertTrue(customers.status(self.db)["running"])
        customers.fail(self.db, "ERP down")
        self.assertFalse(customers.status(self.db)["running"])
        self.assertEqual(customers.status(self.db)["last_error"], "ERP down")


class Checks(unittest.TestCase):
    def page(self, **row):
        pdf = render.render_invoice_pdf(q1_row(**row), q2_row(), q2_row()["QR_CODE_PAYLOAD"], ASSETS)
        return checks.read_pdf(pdf, q2_row()["QR_CODE_PAYLOAD"])

    def test_a_good_invoice_has_no_finding(self):
        self.assertEqual(checks.judge("5XY26ARS1001", 31170.84, self.page(), {IRN}, {}), [])

    def test_a_wrong_amount_number_or_irn_is_found(self):
        pdf = self.page()
        kinds = lambda found: {k for k, _ in found}  # noqa: E731
        self.assertIn("content", kinds(checks.judge("5XY26ARS1001", 99999.0, pdf, {IRN}, {})))
        self.assertIn("content", kinds(checks.judge("5XY26ARS9999", 31170.84, pdf, {IRN}, {})))
        self.assertIn("wrong_irn", kinds(checks.judge("5XY26ARS1001", 31170.84, pdf, {"c" * 64}, {})))
        self.assertIn("missing_irn", kinds(checks.judge("5XY26ARS1001", 31170.84,
                                                         {**pdf, "irns": set()}, {IRN}, {})))
        self.assertIn("signed", kinds(checks.judge("5XY26ARS1001", 500.0, {**pdf, "irns": set(), "amounts": {500.0}}, set(), {})))

    def test_a_challan_and_an_invoice_without_e_invoice_are_told_apart(self):
        challan = checks.read_pdf(render.render_invoice_pdf(q1_row(TRUCKWISE_FLAG="NO"), {}, None, ASSETS))
        self.assertEqual([k for k, _ in checks.judge("5XY26ARS1001", 31170.84, challan, set(), {})][:1], ["challan"])
        plain = checks.read_pdf(render.render_invoice_pdf(q1_row(), {}, None, ASSETS))
        self.assertEqual({k for k, _ in checks.judge("5XY26ARS1001", 31170.84, plain, set(), {})}, {"no_einvoice"})
        self.assertEqual([k for k, _ in checks.judge("5XY26ARS1001", 1.0, None, set(), {})], ["file"])

    def test_the_first_check_of_a_batch_pdf_reads_pages_number_and_amount(self):
        self.assertEqual(checks.number_and_amount(self.page(), "5XY26ARS1001", 31170.84), (1, True, True))
        self.assertEqual(checks.number_and_amount(self.page(), "5XY26ARS1001", 99999.0)[2], False)

    def test_marks_are_added_once_and_never_turn_a_failure_back_to_yes(self):
        found = [("wrong_irn", "WRONG e-INVOICE NUMBER PRINTED - do not send: x.")]
        texts, flag = checks.new_marks({"Remarks": "", "PDF Generated": "Yes"}, found)
        self.assertTrue(flag)
        self.assertEqual(len(texts), 1)
        again, _ = checks.new_marks({"Remarks": texts[0], "PDF Generated": checks.CHECK}, found)
        self.assertEqual(again, [])


class FakeErp:
    """The three selection queries, answered from made-up ERP rows."""

    def __init__(self, invoices):
        self.invoices = invoices            # [(gst, trx number, date, account, name)]
        self.calls = []

    def _row(self, i):
        return {"TAX_INVOICE_NUM": i[0], "TRX_NUMBER": i[1], "TRX_DATE": i[2], "ACCOUNT_NUMBER": i[3], "PARTY_NAME": i[4]}

    def by_numbers(self, numbers):
        return [self._row(i) for i in self.invoices if i[0] in numbers]

    def in_period(self, numbers, start, end):
        lo, hi = date.fromisoformat(start), date.fromisoformat(end)
        return [self._row(i) for i in self.invoices if i[0] in numbers and lo <= i[2].date() <= hi]

    def by_customers(self, codes, start, end):
        self.calls.append((sorted(codes), start, end))
        lo, hi = date.fromisoformat(start), date.fromisoformat(end)
        return [self._row(i) for i in self.invoices if i[3] in codes and lo <= i[2].date() <= hi]


class ChoosingInvoices(unittest.TestCase):
    INVOICES = [
        ("5AA26ARS1", "9001", datetime(2026, 11, 3), "101", "ACME BUILDERS PRIVATE LIMITED"),
        ("5AA26ARS2", "9002", datetime(2026, 11, 20), "101", "ACME BUILDERS PRIVATE LIMITED"),
        ("5AA26ARS3", "9003", datetime(2026, 11, 4), "102", "Acme Cement (Pune) Ltd"),
        ("5AA26ARS4", "9004", datetime(2026, 11, 5), "104", "Zeta Projects, Mumbai"),
        ("5AA26ARS5", "9005", datetime(2026, 11, 6), "104", "Zeta Projects, Mumbai"),
        ("5AA26ARS5", "9006", datetime(2026, 11, 6), "104", "Zeta Projects, Mumbai"),     # one GST number on two AR invoices
    ]

    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine, tables=[SalesInvoiceCustomer.__table__, SalesInvoiceCustomerSync.__table__])
        self.db = sessionmaker(bind=self.engine)()
        customers.store(self.db, [
            {"ACCOUNT_NUMBER": "101", "PARTY_NAME": "ACME BUILDERS PRIVATE LIMITED", "STATUS": "A"},
            {"ACCOUNT_NUMBER": "102", "PARTY_NAME": "Acme Cement (Pune) Ltd", "STATUS": "A"},
            {"ACCOUNT_NUMBER": "104", "PARTY_NAME": "Zeta Projects, Mumbai", "STATUS": "A"},
        ])

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def choose(self, **spec):
        from app.services.sales_invoices import engine

        spec = {"numbers": [], "codes": [], "names": [], "input": None, "sheet": None, "start": "2026-11-01",
                "end": "2026-11-10", **spec}
        ctx = engine.Context(spec, None, need_assets=False)
        ctx.erp = FakeErp(self.INVOICES)
        engine.choose(ctx, self.db)
        return ctx

    def gst(self, ctx):
        return [r["gst"] for r in ctx.rows]

    def test_listed_numbers_are_kept_only_inside_the_dates(self):
        ctx = self.choose(numbers=["5AA26ARS1", "5AA26ARS2", "5AA26ARS404"])
        self.assertEqual(self.gst(ctx), ["5AA26ARS1"])
        why = {r[1]: r[3] for r in ctx.left_out}
        self.assertIn("outside the chosen period", why["5AA26ARS2"])
        self.assertEqual(why["5AA26ARS404"], "Not found in ERP")
        self.assertEqual(ctx.rows[0]["Customer ERP Name"], "ACME BUILDERS PRIVATE LIMITED")      # taken from ERP
        self.assertEqual(ctx.rows[0]["Selected by"], "Invoice number")

    def test_a_customer_code_gives_all_its_invoices_inside_the_dates(self):
        ctx = self.choose(codes=["101", "999"])
        self.assertEqual(self.gst(ctx), ["5AA26ARS1"])                                          # the 20th is outside
        self.assertTrue(any("Customer 999" in r[3] for r in ctx.left_out))
        self.assertEqual(ctx.rows[0]["Selected by"], "Customer code")

    def test_a_customer_name_with_words_or_a_star_gives_the_matching_customers_invoices(self):
        ctx = self.choose(names=["acme*"])
        self.assertEqual(self.gst(ctx), ["5AA26ARS1", "5AA26ARS3"])
        self.assertEqual(ctx.erp.calls[0][0], ["101", "102"])
        self.assertEqual({r["Selected by"] for r in ctx.rows}, {"Customer name 'acme*'"})
        ctx = self.choose(names=["zeta", "no such customer"])
        self.assertEqual(self.gst(ctx), ["5AA26ARS4"])                                          # ARS5 sits on two AR invoices
        reasons = [r[3] for r in ctx.left_out]
        self.assertTrue(any("on invoices 9005, 9006" in r for r in reasons))
        self.assertTrue(any("No customer in the ERP list matches the name 'no such customer'" in r for r in reasons))

    def test_numbers_codes_and_names_together_make_each_invoice_once(self):
        ctx = self.choose(numbers=["5AA26ARS1"], codes=["101"], names=["acme"])
        self.assertEqual(self.gst(ctx), ["5AA26ARS1", "5AA26ARS3"])
        self.assertEqual(ctx.rows[0]["Selected by"], "Invoice number")                          # the first reason is kept

    def test_the_dates_apply_to_every_way_of_choosing(self):
        ctx = self.choose(numbers=["5AA26ARS2"], codes=["101"], start="2026-11-20", end="2026-11-30")
        self.assertEqual(self.gst(ctx), ["5AA26ARS2"])

    def test_too_many_invoices_are_refused_with_a_clear_message(self):
        from app.jobs import JobUserError
        from app.services.sales_invoices import engine

        many = [(f"5AA26ARS{n}", str(n), datetime(2026, 11, 2), "101", "ACME") for n in range(engine.MAX_INVOICES + 1)]
        spec = {"numbers": [], "codes": ["101"], "names": [], "input": None, "sheet": None, "start": "2026-11-01", "end": "2026-11-10"}
        ctx = engine.Context(spec, None, need_assets=False)
        ctx.erp = FakeErp(many)
        with self.assertRaises(JobUserError) as caught:
            engine.choose(ctx, self.db)
        self.assertIn("at most", str(caught.exception))

    def test_the_preview_counts_customers_and_names_without_making_anything(self):
        from app.services.sales_invoices import engine

        spec = {"numbers": [], "codes": [], "names": ["acme*", "quux"], "input": None, "sheet": None,
                "start": "2026-11-01", "end": "2026-11-10"}
        real = engine.Context

        class Fake(real):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self.erp = FakeErp(ChoosingInvoices.INVOICES)

        engine.Context = Fake
        try:
            preview = engine.preview(spec, self.db)
        finally:
            engine.Context = real
        self.assertEqual((preview["selected"], preview["customer_count"]), (2, 2))
        self.assertEqual(preview["names"], {"acme*": 2})
        self.assertEqual(preview["no_match"], ["quux"])
        self.assertFalse(preview["too_many"])


class RunErp(FakeErp):
    """Everything a whole run asks of the ERP, answered from made-up rows (no Oracle, no pictures from disk)."""

    def __init__(self):
        from app.services.sales_invoices import erp as real

        day = datetime(2026, 11, 5)
        super().__init__([(f"5XY26ARS100{k}", f"900{k}", day, "101", "ACME BUILDERS PRIVATE LIMITED") for k in (1, 2, 3)])
        self.log, self.sheet, self.einv_ids = real.SqlLog(), "Status", {}
        self.irn = {"5XY26ARS1001": IRN, "5XY26ARS1002": "d" * 64}      # what the ERP holds; ARS1003 has no e-invoice

    def find_einvoices(self, numbers):
        pass

    def family(self, numbers):
        return []

    def ar_batch_irn(self, numbers):
        ar = {n: [{"TAX_INVOICE_NUM": n, "CUSTOMER_TRX_ID": k, "TRX_NUMBER": f"900{k}", "TRX_DATE": datetime(2026, 11, 5),
                   "SALES_ORDER": "200700000001", "INVOICE_AMOUNT": 31170.84, "LINE_COUNT": 1}]
              for k, n in enumerate(numbers, 1)}
        batch = {n: [{"EXCISE_NUMBER": n, "SALESORDER": "200700000001", "LINENUMBER": "1.1", "PLANTNO": "XY1",
                      "ORGANIZATION_ID": 106}] for n in numbers if n in ("5XY26ARS1001", "5XY26ARS1002")}
        return ar, batch, {n for n in numbers if n in self.irn}

    def fetch_group(self, sales_order, org_id, items):
        out = {}
        for number, _ in items:
            q2 = q2_row(IRN=IRN, QR_CODE_PAYLOAD=signed_payload(number, 31170.84))   # both print the same IRN
            out[number] = ((q1_row(ORDER_NO=number), q2), "")
        return out

    def ar_data(self, numbers):
        return {n: {"h": [], "lines": [], "tax": [], "einv": [], "order": {}} for n in numbers}

    def irn_by_number(self, numbers):
        return {n: {self.irn[n]} for n in numbers if n in self.irn}

    def owner_of_irn(self, irns):
        return {}

    def einvoice_totals(self, numbers):
        return {}


class WholeRun(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.folder.name)
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine, tables=[SalesInvoiceCustomer.__table__, SalesInvoiceCustomerSync.__table__])
        self.db = sessionmaker(bind=self.engine)()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()
        self.folder.cleanup()

    def run_it(self, numbers, **spec):
        import zipfile as zf_module

        from app.services.sales_invoices import engine

        spec = {"numbers": numbers, "codes": [], "names": [], "input": None, "sheet": None, "start": "2026-11-01",
                "end": "2026-11-30", **spec}
        real_erp, real_assets = engine.Erp, engine.load_assets
        engine.Erp = lambda cancelled=None: RunErp()
        engine.load_assets = lambda: ASSETS
        try:
            result = engine.run(spec, str(self.root / "out.zip"), "Test.zip", self.db)
        finally:
            engine.Erp, engine.load_assets = real_erp, real_assets
        archive = zf_module.ZipFile(result["output_path"])
        self.addCleanup(archive.close)
        return result, archive

    def test_good_wrong_irn_missing_and_unknown_invoices_get_the_right_status(self):
        import io

        result, zf = self.run_it(["5XY26ARS1001", "5XY26ARS1002", "5XY26ARS1003", "5XY26ARS9999"])
        self.assertEqual(result["selected"], 3)
        self.assertEqual(result["left_out"], 1)
        self.assertEqual(result["counts"], {"Yes": 1, "Check - see remarks": 1, "No": 1})
        wb = openpyxl.load_workbook(io.BytesIO(zf.read("Invoice PDF status.xlsx")))
        self.assertEqual(wb.sheetnames, ["Status", "Not generated", "SQL queries"])
        ws = wb["Status"]
        head = [c.value for c in ws[1]]
        rows = {r[3]: dict(zip(head, r)) for r in ws.iter_rows(min_row=2, values_only=True)}
        good, wrong, no_batch = rows["5XY26ARS1001"], rows["5XY26ARS1002"], rows["5XY26ARS1003"]
        self.assertEqual(good["PDF Generated"], "Yes")
        self.assertEqual((good["Invoice No found in PDF"], good["Invoice Amount found in PDF"]), ("Yes", "Yes"))
        self.assertEqual(good["PDF Source"], "Batch record")
        self.assertIsInstance(good["Invoice Date"], datetime)                       # a real date, not text
        self.assertEqual(good["Selected by"], "Invoice number")
        self.assertEqual(wrong["PDF Generated"], "Check - see remarks")
        self.assertIn("WRONG e-INVOICE NUMBER PRINTED", wrong["Remarks"])
        self.assertEqual(no_batch["PDF Generated"], "No")
        self.assertIn("Not made", no_batch["Remarks"])
        self.assertIn("No batch record", no_batch["Remarks"])
        names_ = zf.namelist()
        self.assertEqual(sum(n.endswith(".pdf") for n in names_), 2)
        self.assertIn("invoice-pdfs/101/5XY26ARS1001.pdf", names_)
        self.assertEqual(good["PDF File"], "invoice-pdfs/101/5XY26ARS1001.pdf")
        left = [r for r in wb["Not generated"].iter_rows(min_row=2, values_only=True)]
        self.assertEqual([r[1] for r in left], ["5XY26ARS9999"])
        self.assertTrue(zf.read("invoice-pdfs/101/5XY26ARS1001.pdf").startswith(b"%PDF-"))

    def test_nothing_chosen_still_gives_a_report_with_the_reasons(self):
        import io

        result, zf = self.run_it(["5XY26ARS9999"])
        self.assertEqual((result["selected"], result["left_out"], result["counts"]), (0, 1, {}))
        self.assertEqual(zf.namelist(), ["Invoice PDF status.xlsx"])
        wb = openpyxl.load_workbook(io.BytesIO(zf.read("Invoice PDF status.xlsx")))
        self.assertIn("Not generated", wb.sheetnames)

    def test_the_work_folder_is_removed_and_cancelling_stops_the_run(self):
        import threading

        from app.jobs import JobCancelled
        from app.services.sales_invoices import engine

        result, _ = self.run_it(["5XY26ARS1001"])
        self.assertEqual([p.name for p in self.root.iterdir() if p.is_dir()], [])
        cancelled = threading.Event()
        cancelled.set()
        real_erp, real_assets = engine.Erp, engine.load_assets
        engine.Erp = lambda cancelled=None: RunErp()
        engine.load_assets = lambda: ASSETS
        try:
            with self.assertRaises(JobCancelled):
                engine.run({"numbers": ["5XY26ARS1001"], "codes": [], "names": [], "input": None, "sheet": None,
                            "start": "2026-11-01", "end": "2026-11-30"}, str(self.root / "c.zip"), "c.zip", self.db,
                           cancel_event=cancelled)
        finally:
            engine.Erp, engine.load_assets = real_erp, real_assets
        self.assertEqual([p.name for p in self.root.iterdir() if p.is_dir()], [])
        self.assertFalse((self.root / "c.zip").exists())


class Registration(unittest.TestCase):
    def test_the_app_is_in_the_key_list_with_its_name(self):
        self.assertIn("sales-invoices", APP_KEYS)
        self.assertEqual(APP_LABELS["sales-invoices"], "RDC Sales Invoice Generator")

    def test_the_two_background_jobs_are_registered_with_the_queue(self):
        """A job function the queue does not know is refused when it is submitted: the page would show nothing."""
        from app import jobs
        from app.routers import sales_invoices as routes

        for fn in (routes._run_job, customers.refresh_job):
            self.assertEqual(jobs._task_name(fn), f"{fn.__module__}:{fn.__qualname__}")
        self.assertEqual(jobs._RESOURCE_BY_TASK[jobs._task_name(routes._run_job)], "oracle-gst")

    def test_the_routes_are_open_only_to_users_with_the_app(self):
        from app.routers import sales_invoices as routes

        self.assertTrue(routes.router.dependencies)
        paths = {route.path for route in routes.router.routes}
        for tail in ("/status", "/template", "/list", "/preview", "/run", "/customers/suggest", "/customers/refresh",
                     "/assets/import", "/jobs/{job_id}", "/download/{job_id}", "/download/{job_id}/report"):
            self.assertIn("/api/tools/sales-invoices" + tail, paths)


class DateWindow(unittest.TestCase):
    """The From - To window is at most six months."""

    def window(self, start, end):
        from app.routers.sales_invoices import SelectionIn
        return SelectionIn(numbers=["A"], start=start, end=end)

    def test_latest_end_is_six_months_later_minus_a_day(self):
        from datetime import date
        from app.routers.sales_invoices import last_allowed_end
        for start, end in [("2026-01-01", "2026-06-30"), ("2026-11-05", "2027-05-04"), ("2026-08-31", "2027-02-27"),
                           ("2026-12-31", "2027-06-29"), ("2024-08-31", "2025-02-27"), ("2026-03-31", "2026-09-29")]:
            self.assertEqual(last_allowed_end(date.fromisoformat(start)), date.fromisoformat(end), start)

    def test_a_window_inside_six_months_is_accepted(self):
        self.window("2026-01-01", "2026-06-30")
        self.window("2026-11-05", "2026-11-05")

    def test_a_longer_window_is_refused_with_the_latest_date_named(self):
        from pydantic import ValidationError
        with self.assertRaises(ValidationError) as caught:
            self.window("2026-01-01", "2026-07-01")
        self.assertIn("30-06-2026", str(caught.exception))
        with self.assertRaises(ValidationError):
            self.window("2020-01-01", "2026-01-01")

    def test_to_before_from_is_still_refused(self):
        from pydantic import ValidationError
        with self.assertRaises(ValidationError):
            self.window("2026-11-05", "2026-11-04")


if __name__ == "__main__":
    unittest.main()
