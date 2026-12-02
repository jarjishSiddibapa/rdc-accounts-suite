"""Draws one RDC GST tax invoice (or delivery challan) as a one-page A4 PDF. No Word, no Excel.

The page is laid out like the Word template of the desktop app (RDCPGSTBATCHREPRINT): the same rules, labels, fonts and
positions, measured from the Word output. What changes with the data is worked out here: how many lines the address
and the amount in words take, how tall the letterhead is, how many item rows there are.

``render_invoice_pdf(q1_row, q2_row, qr_payload, assets)`` takes the rows of ``q1.sql`` (invoice) and the e-invoice
record, with the same optional keys the desktop code used for invoices that have no batch record:
``_FIELD_VALUES`` {template field number: text}, ``_EXTRA_ITEM_ROWS`` [{field number: text}] and ``_FIT_FIELDS``.
"""

from __future__ import annotations

import base64
import datetime
import decimal
import io
import os
import re
from pathlib import Path

import pymupdf
import qrcode
from PIL import Image

from .assets import Assets

PAGE_W, PAGE_H = 595.32, 841.92
LEFT, RIGHT = 22.35, 582.4          # outer rules of the table
RULE = 0.48                          # rule thickness
S8, S7, S6, S5 = 8.04, 6.96, 6.0, 5.04   # Word writes 8 / 7 / 5 pt as 8.04 / 6.96 / 5.04
PAD = 5.4                            # cell padding left and right
LINK = (0.02, 0.39, 0.76)

TITLE_CELL = (233.8, 445.4)          # letterhead: logo | certification logos | title | QR
LOGO_CELL = (22.35, 134.8)
CERT_CELL = (134.8, 233.8)
QR_CELL = (445.4, 582.4)
SPLIT = 287.8                        # bill-to | ship-to
ITEM_X = [22.35, 50.6, 116.8, 157.3, 188.8, 215.8, 251.8, 296.8, 334.1, 373.4, 412.1, 454.7, 499.4, 525.5, 582.4]
ITEM_FIELDS = list(range(63, 77))    # template fields of one item row: Sl. No ... Gross Amount
ROW_PITCH = 9.77

TERMS = [
    "Please Note:  This concrete delivery is subject to the terms and a condition of sales shown is our quotation. The "
    "time is allowed for updating this delivery is 15 minute. We reserve the right to charge for any detention beyond "
    "this time as per our quotation Any un ",
    "authorized addition of water and or/ any other material to concrete shall absolve us from any liability "
    "whatsoever. Any deficiency in methods of placing, compacting, finishing and curing of concrete adopted at site may "
    "affect quality of concrete in the finished work, for ",
    "which we shall not be held liable and responsible .Any disputes that arise on quantity and quality (except comp. "
    "strength) of concrete supplied in this load shell be reported to us in writing within 24 hours from the time of "
    "supply. In no event shall we be liable for direct, ",
    "indirect, incidental or consequential damage arising out of use of this product, even if advised of possibility of "
    "such damage.  In no case shall our liability exceed the purchase price of this product. ",
    "In case of any discrepancies in the Invoice please inform us within 3 working days from the date of Invoice, "
    "otherwise it will be assumed that the Invoice is correct and accepted. ",
    "24% interest per annum will be charged from the date of Invoice on the amount remaining partly or wholly unpaid "
    "after due date. ",
    "*This document also constitutes as a Delivery Challan. ",
    "I hereby confirm that: ",
    "1. I/We have accepted delivery of concrete as per the details mentioned above. 2. I/We have authorized addition of "
    "any water and /or admixture as mentioned above.",
]
CERTIFIED = ("Certified that the particulars given above are true and correct and amount indicated represents the price "
             "charged and that there is no flow of additional consideration directly or indirectly from the buyer ")
CAUTION = ["Caution: Cement and concrete contain lime and other chemicals which can be cause irritation, dermatitis and "
           "burning. To avoid harm to skin, minimize contact with wet  ",
           "concrete and wear suitable protective clothing. Whenever contact occur (whether directly or through "
           "saturated clothing) wash thoroughly. "]


class InvoiceTooLong(ValueError):
    """The invoice has more item lines than fit on one page."""


# ───────────────────────────────────────────────── text helpers (ported unchanged from the desktop code)

def _money(v) -> str:
    if v is None:
        return ""
    try:
        return f"{float(v):,.2f}"
    except (TypeError, ValueError):
        return str(v)


def _fixed2(v) -> str:
    if v is None:
        return ""
    try:
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return str(v)


def _plain(v) -> str:
    if v is None:
        return ""
    if isinstance(v, decimal.Decimal):
        f = float(v)
        return str(int(f)) if f == int(f) else str(f)
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else str(v)
    if isinstance(v, datetime.datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, datetime.date):
        return v.strftime("%d-%m-%Y")
    # Word prints a line break inside a field's text as a space that cannot be broken: the words on both sides of it
    # always stay on one line (the address runs on and wraps at the cell edge, but never at the old line ends)
    return re.sub("[" + chr(13) + chr(10) + "]+", chr(160), str(v))


_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
         "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _two_digit_words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    return (_TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else "")).strip()


def _three_digit_words(n: int) -> str:
    if n >= 100:
        rest = n % 100
        return _ONES[n // 100] + " Hundred" + (" " + _two_digit_words(rest) if rest else "")
    return _two_digit_words(n)


def _int_to_words_indian(n: int) -> str:
    if n == 0:
        return "Zero"
    parts = []
    crore, n = divmod(n, 10000000)
    lakh, n = divmod(n, 100000)
    thousand, n = divmod(n, 1000)
    if crore:
        parts.append(_three_digit_words(crore) + " Crore")
    if lakh:
        parts.append(_three_digit_words(lakh) + " Lakh")
    if thousand:
        parts.append(_three_digit_words(thousand) + " Thousand")
    if n:
        parts.append(_three_digit_words(n))
    return " ".join(parts)


def amount_in_words_inr(amount) -> str:
    if amount is None:
        return ""
    amount = round(float(amount), 2)
    rupees = int(amount)
    paise = int(round((amount - rupees) * 100))
    if paise:
        return f"{_int_to_words_indian(rupees)} and {_int_to_words_indian(paise)} Paise Only"
    return f"{_int_to_words_indian(rupees)} Only"


def _dmy(v) -> str:
    """The invoice date as dd-mm-yyyy (ERP gives 'yyyy-mm-dd' text, sometimes a date)."""
    if v is None or v == "":
        return ""
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.strftime("%d-%m-%Y")
    found = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(v))
    return f"{found.group(3)}-{found.group(2)}-{found.group(1)}" if found else str(v)


def qr_payload_to_text(qr_payload):
    """The e-invoice QR is stored as signed text on some plants and as a base64 PNG on others: give the text."""
    if not qr_payload or not str(qr_payload).startswith("iVBOR"):
        return qr_payload
    import zxingcpp

    image = Image.open(io.BytesIO(base64.b64decode(qr_payload))).convert("L")
    padded = Image.new("L", (image.width + 40, image.height + 40), 255)
    padded.paste(image, (20, 20))
    padded = padded.resize((padded.width * 4, padded.height * 4), Image.NEAREST)
    found = zxingcpp.read_barcodes(padded)
    if not found:
        raise ValueError("could not decode stored QR bitmap")
    return found[0].text


def _qr_png(text: str, error_correction) -> bytes:
    qr = qrcode.QRCode(error_correction=error_correction, box_size=10, border=4)
    qr.add_data(text)
    qr.make(fit=True)
    buf = io.BytesIO()
    qr.make_image().save(buf, format="PNG")
    return buf.getvalue()


# ───────────────────────────────────────────────── the values of the 97 template fields

_MONEY_COMMAS = {"UNITPRICE", "PROD_QTY", "TO_ORDQTY", "CUM_QTY"}
_MONEY_PLAIN = {"CGST", "SGST", "IGST", "GROSS_AMT", "TCS", "KFC", "INV_TOTAL"}


def item_cell(field: int, text) -> str:
    """The text of an item cell as the template's own number format prints it: the unit price and quantity keep their
    thousands separators ("2,370.00"), the amounts do not ("28440.00"). Word re-formatted whatever text was put into
    such a field, so values that arrive with separators (invoices made from AR data) must lose them here."""
    text = "" if text is None else str(text)
    if field in (67, 68) or field in (69, 71, 73, 75, 76):
        try:
            number = float(text.replace(",", ""))
        except ValueError:
            return text
        return f"{number:,.2f}" if field in (67, 68) else f"{number:.2f}"
    return text


def field_values(data: dict) -> dict[int, str]:
    """{template field number: the text the field prints}, for the fields the layout uses."""
    def plain(key):
        return _plain(data.get(key))

    def number(key):
        v = data.get(key)
        if key in _MONEY_COMMAS:
            return _money(v)
        if key in _MONEY_PLAIN:
            return _fixed2(v)
        return _plain(v)

    qty, price = data.get("PROD_QTY") or 0, data.get("UNITPRICE") or 0
    date = _dmy(data.get("TICKET_DAT"))
    out = {
        16: plain("ORG_ADDR1"), 17: plain("ORG_ADDR2"), 19: plain("PLANT_PHONE_NUMBER"), 20: plain("ORG_GSTNO"),
        21: plain("TAN"), 22: plain("CUST_CODE"), 23: plain("CUST_NAME"), 24: plain("CUST_NAME"),
        25: plain("BILL_TO_ADD1"), 26: plain("SHIP_DEL_ADD"), 27: plain("CSTMR_GST_NUMBER"),
        28: data.get("CSTMR_GST_NUMBER1") or "Not Applicable", 29: plain("CSTMR_PAN_NUMBER"),
        30: plain("CSTMR_PAN_NUMBER1"), 31: plain("ORDER_NO"), 32: plain("PAYMENT_TERM"), 33: date,
        34: plain("EXEMPTION_NUM"), 35: plain("BILL_TO_STATE"), 36: plain("SHIP_TO_STATE"), 37: plain("ORG_CODE_1"),
        38: plain("ORG_CODE"), 39: plain("VEHICLENUMBER"), 40: plain("ORDER_NO"), 41: plain("PLACE_OF_SUPPLY"),
        42: date, 43: plain("PRODTIME"), 44: date, 45: plain("SALESORDER1"), 46: plain("CUST_PO_NUM"),
        48: plain("IRN"), 52: plain("ACK_NO"), 55: plain("ACKDATE"), 58: plain("EWBNO"), 61: plain("EWBDT"),
        63: "1", 64: plain("DESCRI"), 65: plain("HSN_CODE"), 66: plain("UOM"), 67: number("PROD_QTY"),
        68: number("UNITPRICE"), 69: _fixed2(float(qty) * float(price)), 70: plain("CGST_RATE"), 71: number("CGST"),
        72: plain("SGST_RATE"), 73: number("SGST"), 74: plain("IGST_RATE"), 75: number("IGST"),
        76: number("GROSS_AMT"), 77: plain("TCS_RATE"), 78: number("TCS"), 79: plain("KFC_RATE"), 80: number("KFC"),
        81: number("INV_TOTAL"), 82: amount_in_words_inr(data.get("INV_TOTAL")), 83: plain("CEMENT_TYPE"),
        84: plain("MAX_AGG_SIZE"), 85: plain("ADMIXTURE_TYPE"), 86: plain("SLUMP"), 87: plain("BATCHCODE"),
        88: number("TO_ORDQTY"), 89: number("PROD_QTY"), 90: number("CUM_QTY"), 91: plain("TYPE_OF_WORK"),
    }
    # the date and time the delivery was made, printed together on the "DC Date" line
    out[44] = f"{date} {out[43]}".strip()
    out.update({k: item_cell(k, v) for k, v in (data.get("_FIELD_VALUES") or {}).items()})
    return out


# ───────────────────────────────────────────────── fonts

def _font_file(name: str) -> str | None:
    folders = [os.environ.get("SALES_INVOICE_FONT_DIR", ""), os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
               "/usr/share/fonts/truetype/crosextra", "/usr/share/fonts/truetype/msttcorefonts", "/usr/share/fonts/truetype"]
    for folder in folders:
        if folder and (Path(folder) / name).is_file():
            return str(Path(folder) / name)
    return None


class Fonts:
    """Calibri (the invoice's font) from the fonts folder of Windows. Helvetica if it is not installed."""

    def __init__(self):
        regular, bold = _font_file("calibri.ttf"), _font_file("calibrib.ttf")
        self.calibri = bool(regular and bold)
        self.regular = pymupdf.Font(fontfile=regular) if regular else pymupdf.Font("helv")
        self.bold = pymupdf.Font(fontfile=bold) if bold else pymupdf.Font("hebo")

    def width(self, text: str, size: float, bold: bool = False) -> float:
        return (self.bold if bold else self.regular).text_length(text, fontsize=size)


_FONTS: Fonts | None = None


def fonts() -> Fonts:
    global _FONTS
    if _FONTS is None:
        _FONTS = Fonts()
    return _FONTS


# ───────────────────────────────────────────────── the page

class Sheet:
    def __init__(self, doc: pymupdf.Document, fnt: Fonts):
        self.page = doc.new_page(width=PAGE_W, height=PAGE_H)
        self.fnt = fnt
        self.writers = {}
        self.rules: list[tuple[float, float, float, float]] = []

    def width(self, text, size, bold=False):
        return self.fnt.width(text, size, bold)

    def text(self, x, baseline, text, size, bold=False, color=(0, 0, 0)):
        if not text:
            return
        text = text.replace(chr(160), " ")
        writer = self.writers.get(color)
        if writer is None:
            writer = self.writers[color] = pymupdf.TextWriter(self.page.rect)
        writer.append((x, baseline), text, font=self.fnt.bold if bold else self.fnt.regular, fontsize=size)

    def centered(self, cx, baseline, text, size, bold=False):
        self.text(cx - self.width(text, size, bold) / 2, baseline, text, size, bold)

    def hline(self, y, x0=LEFT, x1=RIGHT):
        self.rules.append((x0, y, x1, y))

    def vline(self, x, y0, y1):
        self.rules.append((x, y0, x, y1))

    def wrap(self, text: str, width: float, size: float, bold=False, first_indent: float = 0.0) -> list[str]:
        """Word wrap (a word longer than the line is cut); newlines in the text start a new line."""
        lines: list[str] = []
        for paragraph in str(text).replace("\r", "").split("\n"):
            line, room = "", width - first_indent if not lines else width
            for word in paragraph.split(" "):
                if not word and not line:
                    continue
                # a word may also break after a hyphen (Dist-Hyderabad -> Dist- / Hyderabad), as Word does
                pieces = re.findall(r"[^-]*-|[^-]+", word) or [word]
                for k, piece in enumerate(pieces):
                    joiner = " " if (k == 0 and line) else ""
                    trial = f"{line}{joiner}{piece}"
                    if self.width(trial, size, bold) <= room:
                        line = trial
                        continue
                    if line:
                        lines.append(line)
                        room = width
                    line = piece
                    while self.width(line, size, bold) > room and len(line) > 1:  # a long token: cut by characters
                        cut = len(line) - 1
                        while cut > 1 and self.width(line[:cut], size, bold) > room:
                            cut -= 1
                        lines.append(line[:cut])
                        line, room = line[cut:], width
            lines.append(line)
        return lines or [""]

    def image(self, rect, data: bytes | None):
        if data:
            # the boxes are the sizes Word printed the pictures at (it stretches some a little): fill them as they are
            self.page.insert_image(pymupdf.Rect(*rect), stream=data, keep_proportion=False)

    def finish(self):
        for color, writer in self.writers.items():
            writer.write_text(self.page, color=color)
        if self.rules:
            shape = self.page.new_shape()
            for x0, y0, x1, y1 in self.rules:
                shape.draw_line((x0, y0), (x1, y1))
            shape.finish(width=RULE, color=(0, 0, 0))
            shape.commit()


def _plain_space_and_hyphen(doc: pymupdf.Document) -> None:
    """Calibri's space and hyphen glyphs also carry the codes of the no-break space and the typographic hyphen, and
    that is what a text reader would get back. Make them the ordinary space and hyphen again, so a search for an
    invoice number such as 4PU26BP1-2419 (or any text copied from the PDF) works."""
    newline = chr(10)
    for xref in range(1, doc.xref_length()):
        if doc.xref_get_key(xref, "ToUnicode")[0] != "xref":
            continue
        target = int(doc.xref_get_key(xref, "ToUnicode")[1].split()[0])
        lines = doc.xref_stream(target).decode("latin-1").split(newline)
        changed = False
        for i, line in enumerate(lines):
            tail = line.rstrip().lower()
            if tail.endswith("<00a0>"):
                lines[i], changed = re.sub(r"<00[aA]0>\s*$", "<0020>", line), True
            elif tail.endswith("<2010>"):
                lines[i], changed = re.sub(r"<2010>\s*$", "<002d>", line), True
        if changed:
            doc.update_stream(target, newline.join(lines).encode("latin-1"))


# ───────────────────────────────────────────────── the invoice

# certification pictures in the order they are stacked, the flag that switches each on, and the size they print at
_CERTS = [("neptune", lambda d: d.get("KFC_ORG") == "Y", (66.0, 21.1)),
          ("qci", lambda d: d.get("OCI_CIRT") == "Y", (84.4, 42.4)),
          ("bv", lambda d: d.get("BG_ORG") == "Y", (72.9, 46.0)),
          ("tuv", lambda d: d.get("BG2_ORG") == "Y", (69.6, 39.9)),
          ("iso", lambda d: d.get("BG3_ORG") == "Y", (46.5, 41.9))]


def _cert_boxes(data: dict, assets: Assets) -> list[tuple[str, tuple[float, float]]]:
    return [(name, size) for name, on, size in _CERTS if on(data) and assets.get(name)]


def render_invoice_pdf(q1_row: dict, q2_row: dict | None, qr_payload: str | None, assets: Assets) -> bytes:
    return render_invoice(q1_row, q2_row, qr_payload, assets)[0]


def render_invoice(q1_row: dict, q2_row: dict | None, qr_payload: str | None, assets: Assets) -> tuple[bytes, str | None]:
    """-> (the PDF, the text the e-invoice QR on it carries)."""
    data = dict(q1_row)
    if q2_row:
        for key in ("IRN", "ACK_NO", "ACKDATE", "EWBNO", "EWBDT"):
            data[key] = q2_row.get(key)
    values = field_values(data)
    extra_rows: list[dict] = data.get("_EXTRA_ITEM_ROWS") or []
    fit = set(data.get("_FIT_FIELDS") or ())
    fnt = fonts()
    doc = pymupdf.open()
    sh = Sheet(doc, fnt)
    challan = data.get("TRUCKWISE_FLAG") == "NO"

    # ── letterhead ───────────────────────────────────────────────────────────────────────────────────────────
    top = 26.4
    cell_w = 198.0                       # measured: Word's widest letterhead line is 197.3 pt, none wider
    address = sh.wrap(values[16], cell_w, S7) + sh.wrap(values[17], cell_w, S7)
    address = [line for line in address if line]
    n_addr = len(address)
    certs = _cert_boxes(data, assets)
    stack = sum(h for _, (_, h) in certs) + 11.5 * max(0, len(certs) - 1)
    head_h = max(94.3, 72.9 + 8.5 * n_addr, 23.4 + stack if certs else 0)
    bottom = top + head_h
    mid = top + head_h / 2
    cx = (TITLE_CELL[0] + TITLE_CELL[1]) / 2
    title_y = top + (head_h - 8.5 * n_addr) / 2 - 2.89
    sh.centered(cx, title_y, "DELIVERY CHALLAN" if challan else "TAX INVOICE", 11.04, bold=True)
    sh.centered(cx, title_y + 23.19, "RDC CONCRETE (INDIA) LIMITED", 9.0, bold=True)
    for i, line in enumerate(address):
        sh.centered(cx, title_y + 23.19 + 9.0 + 8.5 * i, line, S7)
    sh.image((27.8, mid + 6.75 - 26.9, 136.7, mid + 6.75 + 26.9), assets.get("logo"))
    y = mid - stack / 2
    for name, (w, h) in certs:
        cx2 = (CERT_CELL[0] + CERT_CELL[1]) / 2
        sh.image((cx2 - w / 2, y, cx2 + w / 2, y + h), assets.get(name))
        y += h + 11.5
    qr_x = (QR_CELL[0] + QR_CELL[1]) / 2
    order_no = data.get("ORDER_NO")
    if order_no:
        sh.image((qr_x - 40.95, mid - 40.95, qr_x + 40.95, mid + 40.95), _qr_png(str(order_no), qrcode.constants.ERROR_CORRECT_M))
    sh.hline(top)
    sh.hline(bottom)
    for x in (LEFT, LOGO_CELL[1], CERT_CELL[1], QR_CELL[0], RIGHT):
        sh.vline(x, top, bottom)

    # ── phone / GSTIN / bill-to header rows ───────────────────────────────────────────────────────────────────
    y0 = bottom
    sh.text(27.72, y0 + 7.84, "Phone :", S8)
    sh.text(27.72 + sh.width("Phone : ", S8), y0 + 7.84, values[19], S8)
    email = "customercare@rdc.in"
    email_x = 191.6
    sh.text(email_x - sh.width("Email-Id : ", S8), y0 + 7.84, "Email-Id :", S8)
    sh.text(email_x, y0 + 7.84, email, S8, color=LINK)
    sh.hline(y0 + 9.0, email_x, email_x + sh.width(email, S8))
    y1 = y0 + 10.4
    sh.hline(y1)
    sh.text(27.72, y1 + 7.73, "GSTIN : ", S8, bold=True)
    sh.text(53.9, y1 + 7.73, values[20], S8)
    sh.text(180.1, y1 + 7.73, "PAN :", S8, bold=True)
    sh.text(200.3, y1 + 7.73, "AAACU0108Q", S8, bold=True)
    sh.text(276.9, y1 + 7.73, f"CIN : U74999MH1993PLC172842       TAN : {values[21]}", S8, bold=True)
    y2 = y1 + 10.2
    sh.hline(y2)
    sh.text(27.72, y2 + 8.96, "Bill To Party", S8, bold=True)
    sh.text(293.2, y2 + 8.96, "Ship To Party", S8, bold=True)
    body_top = y2 + 11.5
    sh.hline(body_top)

    # ── bill-to (left) and ship-to (right) columns: one table, so a row takes the height of the taller side ─────
    left_w, right_w = SPLIT - PAD - 112.7, 199.4   # measured on 1,167 Word invoices: left 166.2-171.1, right 198.8-200.1
    p = ROW_PITCH
    first = body_top + 1.7 + 6.03          # baseline of the first row (customer number)

    def lines_of(text, width):
        return sh.wrap(text, width, S8) if text else [""]

    def put(x, y, rows):
        for i, row in enumerate(rows):
            sh.text(x, y + i * p, row, S8)

    left_name, right_name = lines_of(values[23], left_w), lines_of(values[24], right_w)
    m = max(len(left_name), len(right_name))
    sh.text(27.72, first + (m - 1) * p / 2, "Customer Number :", S8)
    sh.text(112.7, first, values[22], S8)
    name_y = first + p
    sh.text(27.72, name_y + (m - 1) * p / 2, "Party Name :", S8)
    sh.text(293.2, first + m * p / 2, "Party Name :", S8)
    put(112.7, name_y, left_name)
    put(378.8, name_y, right_name)
    addr_y = name_y + m * p
    # the address cells wrap a little narrower than the name cells (measured: 168.2-170.4 and 196.7-197.4)
    left_addr, right_addr = lines_of(values[25], 169.3), lines_of(values[26], 196.95)
    n = max(len(left_addr), len(right_addr))
    sh.text(27.72, addr_y + (n - 1) * p / 2, "Address  :", S8)
    sh.text(293.2, addr_y + (n - 1) * p / 2, "Address  : ", S8)
    put(112.7, addr_y, left_addr)
    put(378.8, addr_y, right_addr)

    pairs = [("GSTIN", values[27], "GSTIN   :", values[28]), ("PAN ", values[29], "PAN      : ", values[30]),
             ("Invoice Number :", values[31], "Terms of Payment  :", values[32]),
             ("Invoice Date :", values[33], "Transport Mode  :  ", "By Road"),
             ("State :", values[35], "State : ", values[36]), ("State Code", values[38], "Vehicle No  :", values[39]),
             ("DC No   :", values[40], "Place of Supply : ", values[41]),
             ("DC Date  : ", values[44], "Date of Supply : ", values[42]),
             ("Sales Order : ", values[45], "PO No: ", values[46])]
    y = addr_y + n * p
    last = y
    for k, (left_label, left_value, right_label, right_value) in enumerate(pairs):
        if k in (4, 5):                    # the State rows are a little taller in the template
            y += 0.63
        rows_l, rows_r = lines_of(left_value, left_w), lines_of(right_value, right_w)
        sh.text(27.72, y, left_label, S8)
        sh.text(293.2, y, right_label, S8)
        put(112.7, y, rows_l)
        put(378.8, y, rows_r)
        if k == 3:                          # LUT number: beside the transport mode
            sh.text(432.8, y, "LUT No: ", S8)
            sh.text(432.8 + sh.width("LUT No: ", S8), y, values[34], S8)
        if k == 4:                          # state code of the ship-to state, in 9 pt
            sh.text(432.8, y - 0.3, "Code: ", 9.0)
            sh.text(477.8, y - 0.3, values[37], 9.0)
        last = y
        y += max(len(rows_l), len(rows_r)) * p
    sh.text(27.72, last + 15.9, "Whether tax is payable on reverse charge basis: No", S8, bold=True)
    left_bottom = last + 15.9 + 2.8

    # right column: the e-invoice details under the paired rows
    ry = y - p + 10.8
    sh.text(293.2, ry - 0.9, "IRN : ", S8)
    irn_rows = sh.wrap(values[48], 198.97, S8, first_indent=22.3) if values[48] else [""]   # Word's 1st line ends at x = 577.77
    for i, row in enumerate(irn_rows):
        sh.text((401.1 if i == 0 else 378.8), ry + i * 11.0, row, S8)
    ry += len(irn_rows) * 11.0
    for label, key in (("Ackno.Number : ", 52), ("Ackno. Date : ", 55), ("EWB Number : ", 58), ("EWB Date : ", 61)):
        sh.text(293.2, ry - 0.9, label, S8)
        sh.text(401.1, ry, values[key], S8)
        ry += 11.0
    right_bottom = ry - 11.0 + 2.8

    items_top = max(right_bottom, left_bottom)
    sh.hline(items_top)
    sh.vline(LEFT, body_top, items_top)
    sh.vline(SPLIT, y2, items_top)
    sh.vline(RIGHT, body_top, items_top)

    # ── item table ───────────────────────────────────────────────────────────────────────────────────────────
    s = items_top
    headers = [["Sl. No"], ["Description of", "Goods"], ["HSN Code"], ["UOM"], ["Qty"], ["Unit", "Price"],
               ["Basic", "Amount"], ["CGST %"], ["CGST", "Amount"], ["SGST %"], ["SGST", "Amount"], ["IGST %"],
               ["IGST", "Amo", "unt"], ["Gross Amount"]]
    head_lines = {1: [15.33], 2: [11.12, 19.62], 3: [6.82, 15.33, 23.82]}     # baselines below the top rule, by line count
    for col, lines in enumerate(headers):
        for text, offset in zip(lines, head_lines[len(lines)]):
            sh.centered((ITEM_X[col] + ITEM_X[col + 1]) / 2, s + offset, text, S7, bold=True)
    head_bottom = s + 26.1
    sh.hline(head_bottom)
    for x in ITEM_X:
        sh.vline(x, s, head_bottom)

    rows = [{n: values[n] for n in ITEM_FIELDS}] + [{n: item_cell(n, t) for n, t in r.items()} for r in extra_rows]
    y = head_bottom
    for row in rows:
        desc_lines = sh.wrap(row.get(64, ""), ITEM_X[2] - ITEM_X[1] - 2 * PAD, S7)
        height = max(9.0, 8.5 * len(desc_lines) + 0.5)
        for col, n in enumerate(ITEM_FIELDS):
            text = str(row.get(n, "") or "")
            lo, hi = ITEM_X[col], ITEM_X[col + 1]
            size = S7
            if n in fit and text:  # a long number stays on one line: smaller type
                while size > 5 and sh.width(text, size) > hi - lo - 1:
                    size -= 0.5
            if n == 64:            # the description is left-aligned and may take several lines
                for i, line in enumerate(desc_lines):
                    sh.text(lo + PAD, y + 6.87 + 8.5 * i, line, size)
            else:
                sh.centered((lo + hi) / 2, y + 6.87, text, size)
        y += height
        sh.hline(y)
        for x in ITEM_X:
            sh.vline(x, y - height, y)

    # ── totals, amount in words, concrete details ────────────────────────────────────────────────────────────
    t = y                                                  # TCS / Grand Total row
    sh.text(27.72, t + 9.2, "TCS % : ", S6, bold=True)
    sh.text(27.72 + sh.width("TCS % : ", S6, True) + 2, t + 9.2, values[77], S6)
    sh.text(105.6, t + 9.2, "TCS Amount : ", S6, bold=True)
    sh.text(105.6 + sh.width("TCS Amount : ", S6, True) + 2, t + 9.2, values[78], S6)
    sh.text(183.5, t + 9.2, "KFC% :", S6)
    sh.text(183.5 + sh.width("KFC% : ", S6) + 2, t + 9.2, values[79], S6)
    sh.text(261.5, t + 9.2, "KFC Amount : ", S6, bold=True)
    sh.centered((296.8 + 334.1) / 2, t + 9.3, values[80], S7)
    sh.text(353.47, t + 8.8, "Grand Total", S8, bold=True)
    sh.centered((412.1 + RIGHT) / 2, t + 8.8, values[81], S8)
    t2 = t + 11.3
    sh.hline(t2)
    for x in (LEFT, 100.2, 178.1, 256.1, 334.1, 412.1, RIGHT):
        sh.vline(x, t, t2)

    words = "Net Value in Rupees"
    lead = sh.width(words, S8, True)
    text = ": Rupees " + values[82]
    wrapped = sh.wrap(text, 328.7 - 27.72 - lead - sh.width(" ", S8), S8)
    # the first line shares the row with the bold label, the rest start at the left edge
    first_line = wrapped[0]
    rest = " ".join(wrapped[1:])
    more = sh.wrap(rest, 328.7 - 27.72, S8) if rest else []
    net_h = 10.3 + 9.8 * len(more)
    sh.text(27.72, t2 + 7.83, words, S8, bold=True)
    sh.text(27.72 + lead + sh.width(" ", S8), t2 + 7.83, first_line.lstrip(), S8)
    for i, line in enumerate(more, 1):
        sh.text(27.72, t2 + 7.83 + 9.8 * i, line, S8)
    sh.text(395.6, t2 + 7.83, " Note:  Density as per approved design", S8)
    t3 = t2 + net_h
    sh.hline(t3)
    for x in (LEFT, 334.1, RIGHT):
        sh.vline(x, t2, t3)

    def band(top, height, xs):
        bottom_ = top + height
        sh.hline(bottom_)
        for x in xs:
            sh.vline(x, top, bottom_)
        return bottom_

    # concrete details
    b = t3
    cells = [(LEFT, 121.5), (121.5, 213.7), (213.7, 334.1), (334.1, 454.7), (454.7, RIGHT)]
    for (lo, hi), label in zip(cells, ["Cementitious Type", "Max. Agg Size", "Admixure type", "Slump",
                                       "Min. Cementitious Content"]):
        sh.centered((lo + hi) / 2, b + 7.73, label, S8)
    b = band(b, 10.2, [LEFT, 121.5, 213.7, 334.1, 454.7, RIGHT])
    for (lo, hi), n in zip(cells[:4], (83, 84, 85, 86)):
        sh.centered((lo + hi) / 2, b + 7.73, values[n], S8)
    b = band(b, 10.3, [LEFT, 121.5, 213.7, 334.1, 454.7, RIGHT])
    sh.text(27.72, b + 7.73, "Batch No: ", S8)
    sh.text(27.72 + sh.width("Batch No:  ", S8), b + 7.73, values[87], S8)
    b = band(b, 10.2, [LEFT, 213.7, 409.9, RIGHT])
    cells3 = [(LEFT, 213.7), (213.7, 409.9), (409.9, RIGHT)]
    for (lo, hi), label in zip(cells3, ["Order Quantity (Cubic Meter)", "Quantity with this load (Cubic Meter)",
                                         "Cumulative Quantity (Cubic Meter)"]):
        sh.centered((lo + hi) / 2, b + 7.73, label, S8)
    b = band(b, 10.3, [LEFT, 213.7, 409.9, RIGHT])
    for (lo, hi), n in zip(cells3, (88, 89, 90)):
        sh.centered((lo + hi) / 2, b + 7.73, values[n], S8)
    b = band(b, 10.2, [LEFT, 213.7, 409.9, RIGHT])
    sh.text(27.72, b + 7.73, "Pouring Location / Structure :", S8)
    b = band(b, 10.3, [LEFT, 213.7, 409.9, RIGHT])
    sh.text(27.72, b + 7.73, f"Type Of Work: {values[91]}".rstrip(), S8)
    sh.text(219.1, b + 7.73, "Time of arrival on site:", S8)
    b = band(b, 10.2, [LEFT, 213.7, 409.9, RIGHT])
    for x, label in ((27.72, "Time discharged completed:"), (173.8, "Time released from site:"),
                     (302.2, "Water added at site:"), (415.3, "Admixture  added at site:")):
        sh.text(x, b + 7.73, label, S8)
    b = band(b, 10.3, [LEFT, 168.4, 296.8, 409.9, RIGHT])
    sh.text(27.72, b + 7.73, "Remarks:", S8)
    b = band(b, 10.4, [LEFT, RIGHT])
    for i, line in enumerate(TERMS):
        sh.text(27.72, b + 4.9 + 6.12 * i, line, S5)
    b = band(b, 55.4, [LEFT, RIGHT])

    # ── signature row ────────────────────────────────────────────────────────────────────────────────────────
    sig = b
    if sig + 120 > PAGE_H - 20:
        raise InvoiceTooLong("The invoice has too many item lines for one page.")
    sh.image((65.0, sig + 0.2, 116.9, sig + 52.2), assets.get("seal"))
    text_qr = qr_payload_to_text(qr_payload) if qr_payload else None
    if text_qr:
        sh.image((208.2, sig + 6.3, 248.3, sig + 46.4), _qr_png(text_qr, qrcode.constants.ERROR_CORRECT_L))
    sh.image((357.7, sig + 2.2, 393.6, sig + 64.1), assets.get("badge"))
    sh.text(460.66, sig + 13.1, "For RDC Concrete (INDIA) Limited", 8.52)
    sh.image((494.2, sig + 26.8, 542.7, sig + 51.1), assets.get("signature"))
    sh.centered((454.7 + RIGHT) / 2, sig + 59.1, "Authorised Signatory", 8.52)
    sig2, sig3 = sig + 52.6, sig + 66.6
    sh.hline(sig2, LEFT, 296.8)
    sh.hline(sig3)
    for x in (LEFT, 296.8, 454.7, RIGHT):
        sh.vline(x, sig, sig3)
    for x in (159.6,):
        sh.vline(x, sig, sig2)
    sh.text(72.02, sig + 84.16, CERTIFIED, S5)
    for i, line in enumerate(CAUTION):
        sh.text(72.02, sig + 97.72 + 7.08 * i, line, S5)
    sh.text(450.7, sig + 113.56, "Receiver Signature & Seal", S7)

    sh.finish()
    doc.set_metadata({"title": str(order_no or ""), "author": "RDC Concrete (India) Limited",
                      "producer": "RDC Accounts Suite", "creator": "RDC Accounts Suite"})
    doc.subset_fonts()          # keep only the letters used: 1.8 MB -> about 0.3 MB per invoice
    _plain_space_and_hyphen(doc)
    pdf = doc.tobytes(garbage=4, deflate=True)
    doc.close()
    return pdf, text_qr
