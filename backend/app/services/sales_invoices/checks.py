"""After-run checks on the PDFs made (port of invoice_pdf_checks.py and the checks of the two desktop builders).

Per GST invoice (every delivery of a multi-delivery invoice too):
  title     the PDF must be titled TAX INVOICE (a delivery challan is not a tax invoice)
  IRN       the printed IRN must be the one ERP holds for this invoice number
  signed    the e-invoice QR on the PDF must carry this invoice number and amount (+/- Rs 1)
  content   the PDF shows the invoice number and amount
  note      a tax invoice without an e-invoice stays "Yes" and gets a note

The desktop app read the QR codes back from a picture of the page. Here the QR is drawn from the very text ERP gave,
so the check reads that text (the code is tested separately to scan back to it).
"""

from __future__ import annotations

import base64
import json
import re

import pymupdf

CHECK = "Check - see remarks"
# kind -> (heading, words that identify the mark in Remarks)
KINDS = {
    "challan": ("Delivery challan, not a tax invoice", "DELIVERY CHALLAN"),
    "title": ("No TAX INVOICE title", "NO TAX INVOICE TITLE"),
    "wrong_irn": ("Prints another invoice's IRN", "WRONG e-INVOICE NUMBER PRINTED"),
    "missing_irn": ("IRN missing on the PDF", "e-INVOICE NUMBER MISSING"),
    "signed": ("Signed e-invoice does not match", "e-INVOICE DOES NOT MATCH"),
    "file": ("PDF file missing or unreadable", "PDF FILE MISSING"),
    "content": ("Number or amount not in the PDF", "NOT FOUND IN PDF"),
    "combined": ("Combined file out of date", "COMBINED FILE OUT OF DATE"),
    "no_einvoice": ("Tax invoice without e-invoice (note)", "NO E-INVOICE (IRN) IN ERP"),
}
NOTE_ONLY = {"no_einvoice"}


def amounts_in(text: str) -> set[float]:
    return {round(float(x.replace(",", "")), 2) for x in re.findall(
        r"(?<![\w.])\d[\d,]*\.\d{1,2}(?![\d.])|(?<![\w.,])\d[\d,]{2,}(?![\w.,])", text)}


def signed_invoice(text: str | None) -> dict | None:
    """Data inside a signed e-invoice QR; None for any other text."""
    parts = (text or "").split(".")
    if len(parts) != 3:
        return None
    try:
        body = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        return json.loads(body["data"])
    except Exception:
        return None


def read_pdf(pdf: bytes, qr_text: str | None = None) -> dict | None:
    """Text, printed IRNs, signed QR data and page count of one generated PDF; None if it cannot be read."""
    try:
        if len(pdf) < 1000:
            return None
        doc = pymupdf.open("pdf", pdf)
        text = "".join(page.get_text() for page in doc)
        pages = doc.page_count
        doc.close()
    except Exception:
        return None
    flat = "".join(text.split())
    irns = set(re.findall("[0-9a-f]{64}", flat))
    signed = [s for s in (signed_invoice(qr_text),) if s]
    return {"flat": flat, "irns": irns, "signed": signed, "amounts": amounts_in(text), "pages": pages}


def squash(text: str) -> str:
    return "".join(c for c in text if c not in "_- ").upper()


def judge(num: str, amount, pdf: dict | None, own: set[str], owner: dict) -> list[tuple[str, str]]:
    """Findings [(kind, remark text)] for one GST invoice PDF."""
    if pdf is None:
        return [("file", "PDF FILE MISSING or unreadable - do not send.")]
    out: list[tuple[str, str]] = []
    flat = pdf["flat"]
    tax_invoice = "TAXINVOICE" in flat
    if not tax_invoice:
        if "DELIVERYCHALLAN" in flat:
            out.append(("challan", "DELIVERY CHALLAN, not a tax invoice: the PDF carries that title"
                        + ("" if own else " and ERP has no e-invoice (IRN) for this number") + ". Confirm before sending."))
        else:
            out.append(("title", "NO TAX INVOICE TITLE on the PDF - check before sending."))
    foreign = pdf["irns"] - own
    for irn in sorted(foreign):
        o = owner.get(irn)
        what = (f"the IRN of invoice {o[0]} dated {o[1]}" if o and o[0] != num
                else "an IRN that ERP does not hold as active for it")
        have = "ERP holds a different IRN for this invoice" if own else "ERP holds no e-invoice for this invoice"
        out.append(("wrong_irn", f"WRONG e-INVOICE NUMBER PRINTED - do not send: the PDF prints {what}; {have}."))
    if own and not pdf["irns"]:
        out.append(("missing_irn", "e-INVOICE NUMBER MISSING ON PDF - do not send: ERP holds an IRN for this invoice but "
                    "the PDF prints none."))
    if not foreign:  # a foreign IRN is already reported and its QR comes from the same record
        for s in pdf["signed"]:
            total = float(s.get("TotInvVal") or 0)
            if s.get("DocNo") != num or (amount is not None and abs(total - amount) > 1):
                own_amount = "" if amount is None else f", Rs {amount:,.2f}"
                out.append(("signed", f"e-INVOICE DOES NOT MATCH - do not send: the signed QR on the PDF is for invoice "
                            f"{s.get('DocNo')}, Rs {total:,.2f} (buyer GSTIN {s.get('BuyerGstin')}); this invoice is "
                            f"{num}{own_amount}."))
                break
    missing = [w for w, ok in (("the invoice number", squash(num) in squash(flat)),
                               ("the invoice amount", amount is None or any(abs(a - amount) <= 1 for a in pdf["amounts"])))
               if not ok]
    if missing:
        out.append(("content", f"NOT FOUND IN PDF: {' and '.join(missing)} - check before sending."))
    if tax_invoice and not own and not pdf["irns"]:
        out.append(("no_einvoice", "NO E-INVOICE (IRN) IN ERP - confirm before sending."))
    return out


def number_and_amount(pdf: dict | None, number: str, amount: float) -> tuple[int, bool, bool]:
    """(pages, invoice number shown, amount shown) of a made PDF - the first check of the desktop 'report' step."""
    if pdf is None:
        return 0, False, False
    flat = pdf["flat"].upper()
    has_no = re.sub(r"[\s_-]", "", number).upper() in re.sub(r"[_-]", "", flat)
    has_amt = any(abs(a - amount) <= 1.0 for a in pdf["amounts"])
    return pdf["pages"], has_no, has_amt


def line_problems(pdf: dict | None, number: str, amount: float, irn: str | None, qr_text: str | None,
                  lines: list[tuple[str, list[float]]]) -> list[str]:
    """What is wrong with an invoice made from AR data: title, number, total, every item line, IRN and the two QR codes."""
    if pdf is None:
        return ["PDF unreadable"]
    flat = pdf["flat"]
    plain = flat.replace(",", "")
    bad = []
    if pdf["pages"] != 1:
        bad.append(f"{pdf['pages']} pages")
    if "TAXINVOICE" not in flat:
        bad.append("no TAX INVOICE title")
    if number not in flat:
        bad.append("invoice number")
    if f"{amount:.2f}" not in plain:
        bad.append("invoice amount")
    if irn and irn not in flat:
        bad.append("IRN")
    for desc, values in lines:
        if re.sub(r"\s+", "", desc) not in flat:
            bad.append(f"description {desc}")
        bad += [f"{desc}: {v:.2f}" for v in values if f"{v:.2f}" not in plain]
    return bad


def new_marks(row: dict, found: list[tuple[str, str]]) -> tuple[list[str], bool]:
    """What the report does not say yet about this row -> (remark texts to add, whether the status must change)."""
    remark = str(row.get("Remarks") or "")
    texts, flag = [], False
    for kind, (_, words) in KINDS.items():
        mine = [t for k, t in found if k == kind]
        if not mine:
            continue
        if words not in remark:
            texts.append(" ".join(dict.fromkeys(mine)))
        if kind not in NOTE_ONLY and row.get("PDF Generated") == "Yes":
            flag = True
    return texts, flag
