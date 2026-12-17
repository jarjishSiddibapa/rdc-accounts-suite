"""The balance confirmation letter sent with a reminder: one A4 page per customer, to be signed and returned.

The wording and layout follow the ERP's own letter (XXRDCCUSTDUNNINGLET), with the company logo added. The balance
is the customer ledger's closing balance on the as-on date, so the letter and the ledger sent with it agree. As in
the ERP letter, a customer whose balance is zero gets none.
"""

from __future__ import annotations

import datetime as _dt
import html

COMPANY = "RDC Concrete (INDIA) Limited"

_ONES = ("", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
         "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen")
_TENS = ("", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety")


def _below_hundred(n: int) -> str:
    return _ONES[n] if n < 20 else f"{_TENS[n // 10]} {_ONES[n % 10]}".strip()


def _words(n: int) -> str:
    """A whole number in Indian words: crore, lakh, thousand, hundred."""
    parts = []
    crore, n = divmod(n, 10_000_000)
    if crore:
        parts.append(f"{_words(crore)} Crore")
    for size, name in ((100_000, "Lakh"), (1_000, "Thousand")):
        count, n = divmod(n, size)
        if count:
            parts.append(f"{_below_hundred(count)} {name}")
    hundreds, n = divmod(n, 100)
    if hundreds:
        parts.append(f"{_ONES[hundreds]} Hundred")
    if n:
        parts.append(_below_hundred(n))
    return " ".join(parts)


def amount_in_words(value: float) -> str:
    """The words between "Rupees" and "Only", for the amount without its sign."""
    rupees, paise = divmod(int(round(abs(value) * 100)), 100)
    text = _words(rupees) or "Zero"
    return f"{text} and {_below_hundred(paise)} Paise" if paise else text


def needs_letter(customer: dict) -> bool:
    return abs(customer.get("balance") or 0.0) >= 0.005


def customers_of(group: dict) -> list[dict]:
    return [c for c in group["customers"] if needs_letter(c)]


def _date(day: _dt.date) -> str:
    return day.strftime("%d-%b-%Y")


_CSS = """
@page { size: A4 portrait; margin: 16mm 22mm 14mm 22mm; }
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body { font-family: Calibri, Carlito, "Segoe UI", Arial, sans-serif; color: #1A1A1A; font-size: 11.5pt;
       line-height: 1.45; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.letter { break-after: page; }
.letter:last-child { break-after: auto; }
.head { display: flex; justify-content: space-between; align-items: center; padding-bottom: 9px;
        border-bottom: 2.5px solid #00B51A; margin-bottom: 20px; }
.head img { height: 62px; }
.head .co { font-size: 15pt; font-weight: 700; }
p { margin: 0 0 11px; }
.to { margin-bottom: 16px; }
.to b { font-size: 12pt; }
.address { max-width: 115mm; }
.sub { text-align: center; font-weight: 700; text-decoration: underline; margin: 16px 0; }
.body { text-align: justify; }
.sign { margin-top: 16px; font-weight: 700; }
.sign .gap { height: 56px; }
.cut { border-top: 1.4px dashed #1A1A1A; margin: 26px 0 16px; }
.reply-gap { height: 62px; }
"""


def _letter(customer: dict, as_on: _dt.date, letter_date: _dt.date, logo: str) -> str:
    e = lambda text: html.escape(str(text or ""))       # noqa: E731
    balance = customer["balance"]
    kind = "debit" if balance > 0 else "credit"
    from app.services.rdc_balance_reminder.render import inr     # render imports this module
    logo_img = f'<img src="{logo}" alt="{COMPANY}">' if logo else f'<div class="co">{COMPANY}</div>'
    return f"""<section class="letter">
<div class="head">{logo_img}<div><b>Date:</b> {_date(letter_date)}</div></div>
<div class="to">To,<br><b>{e(customer["name"])}</b><br>
<div class="address">Address : {e(customer.get("address"))}</div></div>
<p>Dear Sir/Madam,</p>
<div class="sub">SUB: Confirmation of balance</div>
<p class="body">In connection with the Audit of our accounts we like to state that your account with us shows a
<b>{kind} Balance of Rs: {inr(abs(balance))} /-</b> (Rupees {amount_in_words(balance)} Only) as on
<b style="white-space:nowrap">{_date(as_on)}</b>.</p>
<p class="body">If the amount shown is in agreement with your books, please sign in the place provided below and
return this letter to us. If the balance is not in line with your records, kindly send your accounts statement.
Your immediate compliance to this request will be highly appreciated.</p>
<p class="body">In case, no reply is received within 15 days from the date of this letter, it will be assumed that
the balance shown in this letter is correct.</p>
<div class="sign">Thanking you,<br><br>Yours faithfully,<br>For {COMPANY},<div class="gap"></div>Authorised Signatory</div>
<div class="cut"></div>
<p>To,<br><b>{COMPANY}</b></p>
<p>We confirm that the above stated amount is correct as on <b>{_date(as_on)}</b>.</p>
<div class="reply-gap"></div>
<p><b>Signature</b><br>(Name and Designation of the signatory)</p>
</section>"""


def letters_html(group: dict, as_on: _dt.date, letter_date: _dt.date, logo: str = "", screen: bool = False,
                 first_page: bool = False) -> str:
    """The group's letters, a page for each customer with a balance. ``screen`` lays them on sheets to look at."""
    customers = customers_of(group)
    if first_page:
        customers = customers[:1]
    extra = ("@media screen { body { width: 210mm; } .letter { padding: 16mm 22mm 14mm; min-height: 297mm; "
             "border-bottom: 1px solid #CBD5E1; } }") if screen else ""
    body = "".join(_letter(c, as_on, letter_date, logo) for c in customers)
    return f'<!DOCTYPE html><html><head><meta charset="utf-8"><style>{_CSS}{extra}</style></head><body>{body}</body></html>'
