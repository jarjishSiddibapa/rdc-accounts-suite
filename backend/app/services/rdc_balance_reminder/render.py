"""The reminder mail (HTML that reads well in Outlook and Gmail) and the PDF statement attached to it.

The mail keeps the desktop app's wording and its customer-wise "Ageing Details" table, laid out as a letter with
three figures on top. The PDF is a statement of account per group: the figures, the ageing profile as a bar, a
summary by customer and then every customer's open invoices and unapplied receipts. It is HTML drawn to PDF by
Chromium (the browser the suite already runs for its portal apps), several statements at once.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as _dt
import html
from pathlib import Path

from app.config import DATA_DIR
from app.services.rdc_balance_reminder import letter
from app.services.rdc_balance_reminder.build import BUCKETS, BUCKET_KEYS

COMPANY = "RDC Concrete (India) Limited"
GREEN = "#00B51A"        # RDC's green, as on its logo and in the desktop app's mails
DEEP = "#0E3B22"
INK = "#1F2A37"
MUTED = "#5B6B7A"
LINE = "#E3E9EF"
TINT = "#F2FAF4"
RED = "#B42318"
RED_TINT = "#FEF3F2"

SUBJECT = ("Payment Reminder - {name} - Total Outstanding Rs.{net} - Total Overdue Rs.{overdue} "
           "as on {date}")

_LOGO_PLACES = (DATA_DIR / "rdc_balance_reminder" / "logo.png", DATA_DIR / "sales_invoice_assets" / "logo.png")


def logo_data_uri() -> str:
    """The RDC logo as a data URI, or "" (the statement then carries the company name alone). The logo is kept
    under backend/data, never in Git."""
    for path in _LOGO_PLACES:
        if path.is_file():
            return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    return ""


def inr(value, blank_zero: bool = True, decimals: bool = True) -> str:
    """Indian grouping, 2 decimals: 12,34,567.80; "-" for 0."""
    try:
        v = float(value or 0.0)
    except (TypeError, ValueError):
        return html.escape(str(value))
    if blank_zero and abs(v) < 0.005:
        return "-"
    neg = v < 0
    v = abs(v)
    whole, frac = f"{v:.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    text = ",".join(groups + [tail]) if groups else tail
    if decimals:
        text += "." + frac
    return ("-" if neg else "") + text


def subject_amount(value) -> str:
    """The desktop app's subject figure: Indian grouping, paise only when there are any, "-" for 0."""
    text = inr(value)
    return text[:-3] if text.endswith(".00") else text


def nice_date(iso_or_date) -> str:
    if not iso_or_date:
        return ""
    d = iso_or_date if isinstance(iso_or_date, _dt.date) else _dt.date.fromisoformat(str(iso_or_date)[:10])
    return d.strftime("%d %b %Y").lstrip("0")


# what goes with a reminder; runs made before the choice existed had the statement and the ledger
DEFAULT_OPTIONS = {"ageing": True, "ledger": True, "letter": False}


def subject_for(group: dict, as_on: _dt.date, options: dict = DEFAULT_OPTIONS) -> str:
    t = group["totals"]
    if not options["ageing"]:
        balance, date = t["balance"], as_on.strftime("%d-%m-%Y")
        if balance > 0.005:
            lead = "Payment Reminder and Balance Confirmation" if options["letter"] else "Payment Reminder"
            return f"{lead} - {group['name']} - Total Outstanding Rs.{subject_amount(balance)} as on {date}"
        lead = "Balance Confirmation" if options["letter"] else "Statement of Account"
        money = f"Credit Balance Rs.{subject_amount(-balance)}" if balance < -0.005 else "Nil Balance"
        return f"{lead} - {group['name']} - {money} as on {date}"
    return SUBJECT.format(name=group["name"], net=subject_amount(t["net_os"]), overdue=subject_amount(t["overdue"]),
                          date=as_on.strftime("%d-%m-%Y"))


def _e(text) -> str:
    return html.escape(str(text if text is not None else ""))


# ── the mail ─────────────────────────────────────────────────────────────────────────────────────────────────────

_TD = f"padding:7px 8px;border-bottom:1px solid {LINE};font-size:13px;color:{INK};"
_TH = (f"padding:9px 8px;background:{DEEP};color:#ffffff;font-size:12px;font-weight:600;"
       "text-align:center;white-space:nowrap;")


def _ledger_from(as_on: _dt.date) -> str:
    return nice_date(_dt.date(as_on.year if as_on.month >= 4 else as_on.year - 1, 4, 1))


def _letters_word(group: dict) -> str:
    """"", "letter" or "letters": what the mail calls the confirmations it carries."""
    count = len(letter.customers_of(group))
    return "" if not count else "letter" if count == 1 else "letters"


def _confirm_text(word: str) -> str:
    one = word == "letter"
    return (f"Kindly sign the attached balance confirmation {word} and return {'it' if one else 'them'} to us. If the "
            "balance does not agree with your books, please send us your account statement. If we do not receive a "
            "reply within 15 days of the letter date, the balance shown will be taken as correct.")


def _shell(body: str, signature: str) -> str:
    sig = "<br>".join(_e(line) for line in (signature or "").strip().splitlines())
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"></head>
<body style="margin:0;padding:0;background:#ffffff;">
<div style="font-family:Segoe UI,Calibri,Arial,sans-serif;max-width:1180px;padding:4px 2px;color:{INK};">
<div style="height:4px;background:{GREEN};border-radius:2px;margin-bottom:18px;"></div>
{body}
<div style="margin-top:22px;font-size:14px;line-height:1.55;color:{INK};">{sig}</div>
</div></body></html>"""


_P = f'style="margin:0 0 12px;font-size:14px;line-height:1.6;color:{INK};"'


def _balances_table(group: dict) -> str:
    """Each customer's balance, for a group's mail without the ageing."""
    rows = [c for c in group["customers"] if letter.needs_letter(c)]
    if len(group["customers"]) < 2 or not rows:
        return ""
    cell = f"padding:7px 12px;border:1px solid {LINE};font-size:13px;color:{INK};"
    head = f"padding:8px 12px;border:1px solid {DEEP};background:{DEEP};color:#ffffff;font-size:12px;font-weight:600;"
    total = f"{cell}background:{TINT};font-weight:700;color:{DEEP};border-top:2px solid {GREEN};"
    side = lambda v: "Dr" if v >= 0 else "Cr"       # noqa: E731
    body = "".join(
        f'<tr><td style="{cell}">{_e(c["code"])}</td><td style="{cell}">{_e(c["name"])}</td>'
        f'<td style="{cell}text-align:right;white-space:nowrap;">{inr(abs(c["balance"]))}</td>'
        f'<td style="{cell}text-align:center;">{side(c["balance"])}</td></tr>' for c in rows)
    balance = group["totals"]["balance"]
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" style="border-collapse:collapse;margin:2px 0 18px;'
        f'font-family:Segoe UI,Calibri,Arial,sans-serif;"><tr><th style="{head}">Customer Code</th>'
        f'<th style="{head}text-align:left;">Customer Name</th><th style="{head}text-align:right;">Balance (&#8377;)</th>'
        f'<th style="{head}">Dr / Cr</th></tr>{body}<tr><td colspan="2" style="{total}">TOTAL</td>'
        f'<td style="{total}text-align:right;white-space:nowrap;">{inr(abs(balance), blank_zero=False)}</td>'
        f'<td style="{total}text-align:center;">{side(balance)}</td></tr></table>')


def _plain_mail(group: dict, as_on: _dt.date, signature: str, options: dict) -> str:
    """The mail without the ageing: the balance, what is attached and what the customer is asked to do."""
    balance = group["totals"]["balance"]
    when = nice_date(as_on)
    word = _letters_word(group) if options["letter"] else ""
    attached = []
    if options["ledger"]:
        attached.append(f"your customer ledger (GL) from {_ledger_from(as_on)} to {when} (Excel)")
    if word:
        attached.append(f"the balance confirmation {word} (PDF)")
    parts = [f"<p {_P}>Dear Sir/Madam,</p>",
             f'<p {_P}><strong style="color:{GREEN};">Greetings from {COMPANY}!</strong></p>']
    if attached:
        parts.append(f'<p {_P}>Please find attached {" and ".join(attached)} for <strong>{_e(group["name"])}</strong>.</p>')
    else:
        parts.append(f'<p {_P}>This is regarding the account of <strong>{_e(group["name"])}</strong>.</p>')
    if abs(balance) < 0.005:
        parts.append(f"<p {_P}>As per our books, the account shows a <strong>nil balance</strong> as on "
                     f"<strong>{when}</strong>.</p>")
    else:
        kind = "debit" if balance > 0 else "credit"
        parts.append(f"<p {_P}>As per our books, the account shows a {kind} balance of "
                     f"<strong>Rs.{inr(abs(balance))}</strong> as on <strong>{when}</strong>.</p>")
    parts.append(_balances_table(group))
    if balance > 0.005:
        parts.append(f"<p {_P}>We request you to kindly arrange for the release of the due amount at the earliest.</p>")
    if word:
        parts.append(f"<p {_P}>{_confirm_text(word)}</p>")
    if balance > 0.005:
        parts.append(f"<p {_P}>In case the payment has already been processed, please share the payment details for "
                     "our reference.</p>")
    parts.append(f"<p {_P}>Thank you for your cooperation.</p>")
    return _shell("\n".join(p for p in parts if p), signature)


def mail_html(group: dict, as_on: _dt.date, signature: str = "", options: dict = DEFAULT_OPTIONS) -> str:
    if not options["ageing"]:
        return _plain_mail(group, as_on, signature, options)
    t = group["totals"]
    when = nice_date(as_on)
    attached = "The attached PDF statement lists every open invoice and receipt"
    if options["ledger"]:
        attached += (f", and the attached customer ledger (Excel) every entry of the account from {_ledger_from(as_on)} "
                     f"to {when}")
    word = _letters_word(group) if options["letter"] else ""
    head = ["Customer<br>Code", "Customer Name", "Pay<br>Term", "Net O/S<br>Amt", "Unapplied<br>Amt",
            "O/S<br>Amount"] + [label for _, label, _, _ in BUCKETS] + ["Overdue<br>Amt"]
    rows = []
    for i, c in enumerate(group["customers"]):
        band = "background:#FAFCFB;" if i % 2 else ""
        cells = [
            (c["code"], "center"), (c["name"], "name"),
            (str(c["term"]) if c["term"] else "-", "center"),
            (f"<b>{inr(c['net_os'])}</b>", "right"),
            (("-" + inr(c["unapplied"])) if c["unapplied"] else "-", "right"),
            (inr(c["os"]), "right"),
        ] + [(inr(c["buckets"][k]), "right") for k in BUCKET_KEYS] + [
            (f"<span style='color:{RED};font-weight:600'>{inr(c['overdue'])}</span>" if c["overdue"] else "-", "right")]
        rows.append("<tr>" + "".join(
            f'<td style="{_TD}{band}text-align:{"left" if a == "name" else a};'
            f'{"white-space:nowrap;" if a == "right" else ""}{"min-width:230px;" if a == "name" else ""}"'
            f'{" width=\"230\"" if a == "name" else ""}>'
            f'{v if str(v).startswith("<") else _e(v)}</td>'
            for v, a in cells) + "</tr>")
    total_style = f"padding:9px 8px;background:{TINT};font-size:13px;font-weight:700;color:{DEEP};" \
                  f"border-top:2px solid {GREEN};white-space:nowrap;text-align:right;"
    rows.append(
        "<tr>"
        f'<td colspan="3" style="{total_style}text-align:center;">TOTAL</td>'
        f'<td style="{total_style}">{inr(t["net_os"])}</td>'
        f'<td style="{total_style}">{("-" + inr(t["unapplied"])) if t["unapplied"] else "-"}</td>'
        f'<td style="{total_style}">{inr(t["os"])}</td>'
        + "".join(f'<td style="{total_style}">{inr(t["buckets"][k])}</td>' for k in BUCKET_KEYS)
        + f'<td style="{total_style}color:{RED};">{inr(t["overdue"])}</td></tr>'
    )
    table = (f'<table role="presentation" cellpadding="0" cellspacing="0" style="border-collapse:collapse;'
             f'width:100%;font-family:Segoe UI,Calibri,Arial,sans-serif;border:1px solid {LINE};">'
             "<tr>" + "".join(f'<th style="{_TH}">{h}</th>' for h in head) + "</tr>" + "".join(rows) + "</table>")

    def tile(label, value, colour, note=""):
        return (f'<td style="padding:0 6px;" valign="top"><table role="presentation" cellpadding="0" cellspacing="0" '
                f'style="width:100%;border-collapse:separate;border:1px solid {LINE};border-radius:10px;'
                f'border-top:4px solid {colour};"><tr><td style="padding:12px 14px;font-family:Segoe UI,Calibri,Arial,'
                f'sans-serif;"><div style="font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:{MUTED};">'
                f'{label}</div><div style="font-size:21px;font-weight:700;color:{INK};margin-top:4px;'
                f'white-space:nowrap;">&#8377; {value}</div><div style="font-size:11px;color:{MUTED};margin-top:2px;">'
                f'{note}&nbsp;</div></td></tr></table></td>')

    share = (t["overdue"] / t["os"] * 100) if t["os"] > 0 else 0
    tiles = (
        '<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;margin:18px 0 22px;"><tr>'
        + tile("Net outstanding", inr(t["net_os"], blank_zero=False), GREEN, "after unapplied receipts")
        + tile("Overdue", inr(t["overdue"], blank_zero=False), RED,
               f"{share:.0f}% of the outstanding" if t["overdue"] else "nothing overdue")
        + tile("Unapplied receipts", inr(t["unapplied"], blank_zero=False), "#2E7CB8",
               "received, not yet adjusted")
        + "</tr></table>"
    )
    confirm = ""
    if word:
        confirm = f"<p {_P}>{_confirm_text(word)}"
        if abs(t["balance"] - t["net_os"]) >= 1:
            kind = "debit" if t["balance"] >= 0 else "credit"
            confirm += (f" The {word} {'shows' if word == 'letter' else 'show'} the balance as per our ledger, a {kind} "
                        f"balance of Rs.{inr(abs(t['balance']), blank_zero=False)}.")
        confirm += "</p>"
    return _shell(f"""<p {_P}>Dear Sir/Madam,</p>
<p {_P}><strong style="color:{GREEN};">Greetings from {COMPANY}!</strong></p>
<p {_P}>Please find below the outstanding statement for <strong>{_e(group["name"])}</strong>.</p>
<p {_P}>As on date, the total outstanding amount is <strong>Rs.{inr(t["net_os"], blank_zero=False)}</strong>,
out of which <strong style="color:{RED};">Rs.{inr(t["overdue"], blank_zero=False)}</strong> is overdue as on
<strong>{when}</strong>. We request you to kindly arrange for the release of the due amount at the earliest.</p>
{tiles}
<p style="margin:0 0 8px;font-size:15px;font-weight:700;color:{DEEP};">Ageing Details</p>
{table}
<p style="margin:10px 0 18px;font-size:12px;color:{MUTED};">Amounts in &#8377;. Net O/S is the outstanding less the
unapplied receipts. {attached}.</p>
{confirm}
<p {_P}>In case the payment has already been processed, please share the payment details for our reference.</p>
<p {_P}>Your prompt support in closing the above dues will be highly appreciated.</p>
<p {_P}>Thank you for your cooperation.</p>""", signature)


# ── the PDF statement ────────────────────────────────────────────────────────────────────────────────────────────

_PDF_CSS = f"""
@page {{ size: A4 landscape; margin: 14mm 12mm 16mm 12mm; }}
* {{ box-sizing: border-box; }}
html, body {{ margin: 0; padding: 0; }}
body {{ font-family: "Segoe UI", "Calibri", Arial, sans-serif; color: {INK}; font-size: 9.2pt;
       -webkit-print-color-adjust: exact; print-color-adjust: exact; font-variant-numeric: tabular-nums; }}
.top {{ display: flex; align-items: center; justify-content: space-between; padding-bottom: 10px;
        border-bottom: 2.5px solid {GREEN}; }}
.brand {{ display: flex; align-items: center; gap: 14px; }}
.brand img {{ height: 50px; }}
.co {{ font-size: 15pt; font-weight: 700; color: {DEEP}; letter-spacing: .01em; }}
.doc {{ font-size: 9pt; color: {MUTED}; letter-spacing: .18em; text-transform: uppercase; margin-top: 2px; }}
.meta {{ text-align: right; }}
.meta .who {{ font-size: 13pt; font-weight: 700; color: {INK}; max-width: 135mm; }}
.meta .sub {{ color: {MUTED}; margin-top: 3px; }}
.chip {{ display: inline-block; padding: 2px 9px; border-radius: 99px; background: {TINT}; color: {DEEP};
         font-weight: 600; font-size: 8.4pt; border: 1px solid #CDEBD4; }}
.kpis {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 9px; margin: 14px 0 12px; }}
.kpi {{ border: 1px solid {LINE}; border-radius: 10px; padding: 9px 12px 8px; position: relative; overflow: hidden; }}
.kpi::before {{ content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 4px; background: var(--c); }}
.kpi .l {{ font-size: 7.4pt; text-transform: uppercase; letter-spacing: .09em; color: {MUTED}; }}
.kpi .v {{ font-size: 14.5pt; font-weight: 700; margin-top: 2px; white-space: nowrap; }}
.kpi .n {{ font-size: 7.8pt; color: {MUTED}; margin-top: 1px; }}
.profile {{ border: 1px solid {LINE}; border-radius: 10px; padding: 10px 12px 9px; margin-bottom: 14px; }}
.profile h3, h2 {{ margin: 0; }}
.ptitle {{ display: flex; justify-content: space-between; font-size: 8.4pt; color: {MUTED}; margin-bottom: 7px; }}
.ptitle b {{ color: {INK}; font-size: 9.4pt; }}
.bar {{ display: flex; height: 13px; border-radius: 7px; overflow: hidden; background: #EEF2F5; }}
.bar span {{ display: block; height: 100%; }}
.legend {{ display: grid; grid-template-columns: repeat(8, 1fr); gap: 6px; margin-top: 7px; }}
.legend div {{ font-size: 7.6pt; color: {MUTED}; }}
.legend i {{ display: inline-block; width: 8px; height: 8px; border-radius: 2px; margin-right: 4px; vertical-align: 0; }}
.legend b {{ display: block; color: {INK}; font-size: 8.6pt; font-weight: 600; margin-top: 1px; }}
h2 {{ font-size: 11pt; color: {DEEP}; margin: 16px 0 7px; display: flex; align-items: baseline; gap: 10px; }}
h2 small {{ font-size: 8.4pt; color: {MUTED}; font-weight: 400; }}
table {{ width: 100%; border-collapse: separate; border-spacing: 0; }}
thead {{ display: table-header-group; }}
table.fx {{ table-layout: fixed; }}
td.l {{ overflow-wrap: break-word; }}
table.sum td, table.sum th {{ font-size: 7.1pt; padding-left: 3px; padding-right: 3px; }}
table.sum td {{ white-space: nowrap; }}
table.sum td.l {{ white-space: normal; min-width: 36mm; }}
tr {{ break-inside: avoid; }}
th {{ background: {DEEP}; color: #fff; font-weight: 600; font-size: 7.9pt; padding: 6px 6px; text-align: right;
      white-space: nowrap; }}
th:first-child {{ border-top-left-radius: 7px; }} th:last-child {{ border-top-right-radius: 7px; }}
th.l, td.l {{ text-align: left; }} th.c, td.c {{ text-align: center; }}
td {{ padding: 4.6px 6px; border-bottom: 1px solid {LINE}; text-align: right; vertical-align: top; }}
tbody tr:nth-child(even) td {{ background: #FAFCFB; }}
tr.od td:first-child {{ box-shadow: inset 3px 0 0 {RED}; }}
td.od {{ color: {RED}; font-weight: 600; }}
td.neg {{ color: #1E7B3A; }}
tr.tot td {{ background: {TINT} !important; font-weight: 700; color: {DEEP}; border-top: 1.6px solid {GREEN};
            border-bottom: 0; }}
.pill {{ display: inline-block; min-width: 46px; text-align: center; padding: 1px 6px; border-radius: 99px;
         font-size: 7.6pt; font-weight: 600; }}
.cust {{ break-before: auto; margin-top: 18px; }}
.cust-head {{ display: flex; justify-content: space-between; align-items: flex-end; padding: 8px 12px;
              border-radius: 9px; background: linear-gradient(90deg, {TINT}, #ffffff); border: 1px solid #D7EEDC;
              margin-bottom: 7px; break-after: avoid; }}
.cust-head .nm {{ font-size: 10.6pt; font-weight: 700; color: {DEEP}; }}
.cust-head .nm span {{ font-weight: 400; color: {MUTED}; font-size: 8.6pt; margin-left: 6px; }}
.cust-head .facts {{ display: flex; gap: 18px; font-size: 8.2pt; color: {MUTED}; text-align: right; }}
.cust-head .facts b {{ display: block; font-size: 9.6pt; color: {INK}; }}
.cust-head .facts .r b {{ color: {RED}; }}
.sub-h {{ font-size: 8.6pt; font-weight: 700; color: {MUTED}; text-transform: uppercase; letter-spacing: .08em;
          margin: 10px 0 5px; }}
.note {{ margin-top: 16px; padding: 10px 13px; border-radius: 9px; background: #F7F9FB; border: 1px solid {LINE};
         color: {MUTED}; font-size: 8.4pt; line-height: 1.55; break-inside: avoid; }}
.note b {{ color: {INK}; }}
"""

_BUCKET_COLOURS = ["#7BD389", "#4DBB63", "#2E9C4A", "#F2C14E", "#F29E4C", "#E8743B", "#D64545", "#8E1F2F"]


def _pill(bucket_key: str) -> str:
    i = BUCKET_KEYS.index(bucket_key)
    colour = _BUCKET_COLOURS[i]
    ink = "#0E3B22" if i < 4 else "#ffffff"
    return f'<span class="pill" style="background:{colour};color:{ink}">{BUCKETS[i][1]}</span>'


def _money_td(value, cls: str = "") -> str:
    neg = " neg" if value is not None and value < 0 else ""
    return f'<td class="{cls}{neg}">{inr(value) if value is not None else ""}</td>'


def statement_html(group: dict, as_on: _dt.date, logo: str = "", rows_limit: int | None = None) -> str:
    """The whole statement. ``rows_limit`` stops after that many open items and receipts (for the small picture of
    the first page on the screen); the totals still count everything."""
    t = group["totals"]
    customers = group["customers"]
    when = nice_date(as_on)
    positive = {k: max(t["buckets"][k], 0.0) for k in BUCKET_KEYS}
    spread = sum(positive.values()) or 1.0
    bar = "".join(
        f'<span style="width:{positive[k] / spread * 100:.3f}%;background:{_BUCKET_COLOURS[i]}"></span>'
        for i, k in enumerate(BUCKET_KEYS) if positive[k] > 0
    )
    legend = "".join(
        f'<div><i style="background:{_BUCKET_COLOURS[i]}"></i>{label} days<b>{inr(t["buckets"][k])}</b></div>'
        for i, (k, label, _, _) in enumerate(BUCKETS)
    )
    share = (t["overdue"] / t["os"] * 100) if t["os"] > 0 else 0

    def kpi(label, value, colour, note):
        return (f'<div class="kpi" style="--c:{colour}"><div class="l">{label}</div><div class="v">{value}</div>'
                f'<div class="n">{note}</div></div>')

    kpis = "".join([
        kpi("Net outstanding", "&#8377; " + inr(t["net_os"], blank_zero=False), GREEN, "outstanding less unapplied"),
        kpi("Overdue", "&#8377; " + inr(t["overdue"], blank_zero=False), RED,
            f"{share:.0f}% of the outstanding" if t["overdue"] else "nothing overdue"),
        kpi("Outstanding", "&#8377; " + inr(t["os"], blank_zero=False), "#2E7CB8",
            f'{t["invoices"]} open item{"s" if t["invoices"] != 1 else ""}'),
        kpi("Unapplied receipts", "&#8377; " + inr(t["unapplied"], blank_zero=False), "#7C5CC4",
            f'{t["receipts"]} receipt{"s" if t["receipts"] != 1 else ""}'),
        kpi("Oldest overdue", f'{t["oldest_overdue_days"]:,} days' if t["oldest_overdue_days"] else "-", "#E8743B",
            "age of the oldest overdue item"),
    ])

    summary = ""
    if len(customers) > 1:
        body = "".join(
            f'<tr class="{"od" if c["overdue"] > 0 else ""}"><td class="c">{_e(c["code"])}</td><td class="l">{_e(c["name"])}</td>'
            f'<td class="c">{c["term"] if c["term"] else "-"}</td>'
            f'<td><b>{inr(c["net_os"])}</b></td><td>{("-" + inr(c["unapplied"])) if c["unapplied"] else "-"}</td>'
            f'{_money_td(c["os"])}'
            + "".join(_money_td(c["buckets"][k]) for k in BUCKET_KEYS)
            + f'<td class="{"od" if c["overdue"] else ""}">{inr(c["overdue"])}</td></tr>'
            for c in customers
        )
        foot = (f'<tr class="tot"><td colspan="3" class="c">Total ({len(customers)} customers)</td><td>{inr(t["net_os"])}</td>'
                f'<td>{("-" + inr(t["unapplied"])) if t["unapplied"] else "-"}</td><td>{inr(t["os"])}</td>'
                + "".join(f'<td>{inr(t["buckets"][k])}</td>' for k in BUCKET_KEYS) + f'<td>{inr(t["overdue"])}</td></tr>')
        summary = (
            '<h2>Summary by customer <small>amounts in &#8377;</small></h2><table class="sum"><thead><tr>'
            '<th class="c">Code</th><th class="l">Customer</th><th class="c">Term</th><th>Net O/S</th><th>Unapplied</th>'
            '<th>O/S</th>' + "".join(f"<th>{label}</th>" for _, label, _, _ in BUCKETS)
            + f'<th>Overdue</th></tr></thead><tbody>{body}{foot}</tbody></table>'
        )

    sections = []
    left = rows_limit
    for c in customers:
        invoices, receipts = c["invoices"], c["receipts"]
        if left is not None:
            if left <= 0:
                break
            invoices = invoices[:left]
            receipts = receipts[:left - len(invoices)]
            left -= len(invoices) + len(receipts)
        facts = (f'<div><span>Payment term</span><b>{str(c["term"]) + " days" if c["term"] else "-"}</b></div>'
                 f'<div><span>Outstanding</span><b>&#8377; {inr(c["os"], blank_zero=False)}</b></div>'
                 + (f'<div><span>Unapplied</span><b>&#8377; {inr(c["unapplied"])}</b></div>' if c["unapplied"] else "")
                 + f'<div class="r"><span>Overdue</span><b>&#8377; {inr(c["overdue"], blank_zero=False)}</b></div>')
        sp = f' &middot; Sales person: {_e(c["salesperson"])}' if c["salesperson"] else ""
        part = [f'<section class="cust"><div class="cust-head"><div class="nm">{_e(c["name"])}'
                f'<span>Customer code {_e(c["code"])}{sp}</span></div><div class="facts">{facts}</div></div>']
        if invoices:
            rows = "".join(
                f'<tr class="{"od" if i["overdue"] and i["amount"] > 0 else ""}"><td class="c">{n}</td>'
                f'<td class="l">{_e(i["number"])}</td><td class="c">{nice_date(i["date"])}</td>'
                f'<td class="l">{_e(i["gst_number"]) or "-"}</td><td class="l">{_e(i["type"])}</td>'
                f'{_money_td(i["value"])}<td class="c">{i["days"]:,}</td><td class="c">{_pill(i["bucket"])}</td>'
                f'{_money_td(i["amount"])}'
                f'<td class="{"od" if i["overdue"] and i["amount"] > 0 else ""}">'
                f'{inr(i["amount"]) if i["overdue"] else "-"}</td></tr>'
                for n, i in enumerate(invoices, start=1)
            )
            part.append(
                '<table class="fx"><colgroup><col style="width:4%"><col style="width:11%"><col style="width:9%">'
                '<col style="width:19%"><col style="width:9%"><col style="width:11%"><col style="width:6%">'
                '<col style="width:9%"><col style="width:11%"><col style="width:11%"></colgroup>'
                '<thead><tr><th class="c">#</th><th class="l">Invoice no.</th><th class="c">Date</th>'
                '<th class="l">GST invoice no.</th><th class="l">Type</th><th>Invoice value</th><th class="c">Days</th>'
                '<th class="c">Ageing</th><th>Outstanding</th><th>Overdue</th></tr></thead>'
                f'<tbody>{rows}<tr class="tot"><td colspan="8" class="l">Total of {len(c["invoices"])} open '
                f'item{"s" if len(c["invoices"]) != 1 else ""}</td><td>{inr(c["os"], blank_zero=False)}</td>'
                f'<td>{inr(c["overdue"])}</td></tr></tbody></table>'
            )
        if receipts:
            rows = "".join(
                f'<tr><td class="c">{n}</td><td class="l">{_e(r["number"])}</td><td class="c">{nice_date(r["date"])}</td>'
                f'<td class="c">{r["days"]:,}</td><td class="c">{_pill(r["bucket"])}</td>{_money_td(abs(r["amount"]))}</tr>'
                for n, r in enumerate(receipts, start=1)
            )
            part.append(
                '<div class="sub-h">Unapplied receipts</div><table class="fx"><colgroup><col style="width:4%">'
                '<col style="width:20%"><col style="width:12%"><col style="width:8%"><col style="width:12%">'
                '<col style="width:14%"></colgroup><thead><tr><th class="c">#</th>'
                '<th class="l">Receipt no.</th><th class="c">Date</th><th class="c">Days</th><th class="c">Ageing</th>'
                f'<th>Unapplied amount</th></tr></thead><tbody>{rows}<tr class="tot"><td colspan="5" class="l">'
                f'Total unapplied</td><td>{inr(c["unapplied"], blank_zero=False)}</td></tr></tbody></table>'
            )
        part.append("</section>")
        sections.append("".join(part))

    logo_img = f'<img src="{logo}" alt="RDC">' if logo else ""
    group_chip = (f'<span class="chip">Customer group: {_e(group["group"])}</span>'
                  if group["group"] and group["group"] != group["name"] else "")
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{_PDF_CSS}</style></head><body>
<div class="top"><div class="brand">{logo_img}<div><div class="co">{COMPANY}</div>
<div class="doc">Statement of account &middot; Payment reminder</div></div></div>
<div class="meta"><div class="who">{_e(group["name"])}</div>
<div class="sub">As on <b>{when}</b> &nbsp; {group_chip}</div></div></div>
<div class="kpis">{kpis}</div>
<div class="profile"><div class="ptitle"><b>Ageing of the outstanding</b><span>days since the invoice date</span></div>
<div class="bar">{bar}</div><div class="legend">{legend}</div></div>
{summary}
<h2>Open items by customer <small>amounts in &#8377; &middot; a red edge marks an overdue item</small></h2>
{"".join(sections)}
<div class="note"><b>Please arrange the payment of the overdue amount at the earliest.</b> If it has already been
made, kindly share the payment details (UTR / cheque number, date and amount) so that we can adjust it against the
invoices above. For any difference in the balance, please write back with the details and we will reconcile it
promptly. This is a system-generated statement.</div>
</body></html>"""


_FOOTER = (f'<div style="width:100%;font-family:Segoe UI,Arial,sans-serif;font-size:7.5pt;color:{MUTED};'
           'padding:0 12mm;display:flex;justify-content:space-between;">'
           f'<span>{COMPANY} &middot; Statement as on {{when}}</span>'
           '<span>Page <span class="pageNumber"></span> of <span class="totalPages"></span></span></div>')


# The statement laid out on a sheet for the screen: A4 landscape with the PDF's margins. No scripts.
_SCREEN_CSS = """<style>
@media screen {
  html { background: #ffffff; }
  body { width: 297mm; padding: 14mm 12mm 16mm; position: relative; }
  body.first-page { height: 210mm; overflow: hidden; }
  .screen-foot { position: absolute; left: 0; right: 0; bottom: 0; height: 16mm; padding: 8mm 12mm 0;
                 background: #ffffff; display: flex; justify-content: space-between; font-size: 7.5pt; color: %s; }
}
</style>""" % MUTED

FIRST_PAGE_ROWS = 40      # more rows than one page holds


def statement_screen_html(group: dict, as_on: _dt.date, logo: str = "", first_page: bool = True) -> str:
    """The statement as the page shows it: the first sheet only (the small picture), or all of it to scroll."""
    markup = statement_html(group, as_on, logo, FIRST_PAGE_ROWS if first_page else None)
    markup = markup.replace("</head>", _SCREEN_CSS + "</head>", 1)
    if first_page:
        foot = (f'<div class="screen-foot"><span>{COMPANY} &middot; Statement as on {nice_date(as_on)}</span>'
                '<span>Page 1</span></div>')
        markup = markup.replace("<body>", '<body class="first-page">', 1).replace("</body>", foot + "</body>", 1)
    return markup


async def _launch(pw):
    """The full Chromium when it is installed: its pages open in under half a second, where the headless shell
    took 4 to 13 seconds for each new page on the office PC. Otherwise whatever Playwright launches."""
    try:
        return await pw.chromium.launch(channel="chromium", headless=True)
    except Exception:  # noqa: BLE001 - only the headless shell is installed
        return await pw.chromium.launch(headless=True)


def render_pdfs(jobs: list[tuple[str, Path, str | None]], progress=None, concurrency: int = 4) -> None:
    """Draw each (html, path, as-on text; None for a confirmation letter) to its PDF with one Chromium, on up to ``concurrency`` pages at once.

    A page is opened once and used for one statement after another. The largest statements start first, so a big one
    is not left running alone at the end."""
    if not jobs:
        return

    async def main():
        from playwright.async_api import async_playwright

        queue = sorted(jobs, key=lambda job: len(job[0]))     # popped from the end: largest first
        done = 0

        async with async_playwright() as pw:
            browser = await _launch(pw)
            try:
                async def worker():
                    nonlocal done
                    page = await browser.new_page()
                    while queue:
                        markup, path, when = queue.pop()
                        await page.set_content(markup, wait_until="load", timeout=300_000)
                        # written under another name first, so a half-drawn statement is never picked up
                        part = path.with_name(path.stem + ".part")
                        if when is None:        # the letter sets its own A4 portrait page and margins
                            await page.pdf(path=str(part), print_background=True, prefer_css_page_size=True)
                        else:
                            await page.pdf(
                                path=str(part), format="A4", landscape=True, print_background=True,
                                display_header_footer=True, header_template="<span></span>",
                                footer_template=_FOOTER.replace("{when}", html.escape(when)),
                                margin={"top": "12mm", "bottom": "14mm", "left": "11mm", "right": "11mm"},
                            )
                        part.replace(path)
                        done += 1
                        if progress:
                            progress(done, len(jobs))

                await asyncio.gather(*(worker() for _ in range(max(1, min(concurrency, len(jobs))))))
            finally:
                await browser.close()

    asyncio.run(main())
