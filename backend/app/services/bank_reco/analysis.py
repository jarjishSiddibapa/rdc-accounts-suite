"""From the ERP rows of one bank and its statement to the Dashboard row.

``erp_items`` turns the rows the ERP run read (outstanding payments / receipts / journals, plus what the ERP already
reconciled) into the items the matcher works on. ``analyse`` matches them to the statement and works out the Dashboard
columns:

    Balance as per ERP                      E   the GL balance on the cut-off date
    Chq Issued but not clear / Negotiable   F   ERP payments (and outgoing transfers) open in the ERP on the cut-off
    Receipts Remitted                       G   ERP receipts (and incoming transfers) open in the ERP on the cut-off
    Receipts In Bank not in ERP             H   bank credits the ERP has no entry for
    Payments in Bank not in ERP             I   bank debits the ERP has no entry for
    Closing Balance                         J   E + F + H - G - I
    Balance as per Bank Statement           K   the statement's closing balance
    Control total                           L   K - J   (0 when everything is explained)

F and G come from the ERP: every item still open in the ERP on the cut-off date (Negotiable payments, Remitted receipts,
unreconciled journals / transfers), as the ERP report lists them. An item the bank has already cleared (matched to a
statement line) but the ERP has not reconciled stays in F / G; it is shown as "cleared in bank" and is the part of the
Control total that reconciling it in the ERP clears. Bank lines of the "previous month" bucket (20 lakh rule) are not differences and are left out of H / I.
"""

from __future__ import annotations

import datetime as dt

from app.services.bank_reco import matcher as m
from app.services.bank_reco.rules import num
from app.services.bank_reco.statements import Statement


def _d(v):
    if isinstance(v, dt.datetime):
        return v.date()
    return v if isinstance(v, dt.date) else None


def _transfer(r: dict) -> dict | None:
    """The register entry a journal row was linked to (rules.link_transfers), as the matcher wants it."""
    if not r.get("TRANSFER_NO") or not r.get("TRANSFER_FROM"):
        return None
    return {"no": str(r["TRANSFER_NO"]), "from": r["TRANSFER_FROM"], "to": r["TRANSFER_TO"],
            "narration": r.get("TRANSFER_NARRATION") or "", "direction": r.get("TRANSFER_DIRECTION") or "",
            "other_num": r.get("TRANSFER_OTHER_NUM") or ""}


def erp_items(kept: dict, data: dict, je_reconciled: list[dict]) -> list[m.ErpItem]:
    """The matcher's items. Outstanding ones come from the lists the ERP run keeps; reconciled ones (the ERP has already
    tied them to a statement line) from the reconciled payments / cleared receipts / journals and the lines the rules
    dropped as Settled."""
    out: list[m.ErpItem] = []

    def add(key, kind, number, date, amount, party, state, row, sheet=""):
        out.append(m.ErpItem(key, kind, str(number or ""), date, round(float(amount or 0.0), 2), str(party or ""), state,
                             row, sheet, _transfer(row) if kind == m.TRANSFER else None))

    for i, r in enumerate(kept["negotiable"]):
        add(f"neg{i}", m.PAYMENT, r.get("C_AP_PAYMENT_NUMBER"), _d(r.get("C_AP_PAYMENT_DATE")) or _d(r.get("C_AP_GL_DATE")),
            -num(r.get("C_AP_AMOUNT")), r.get("C_AP_SUPPLIER_NAME"), m.OUTSTANDING, r, "Negotiable")
    for i, r in enumerate(kept["remitted"]):
        add(f"rem{i}", m.RECEIPT, r.get("C_AR_RECEIPT_NUMBER"), _d(r.get("C_AR_REMIT_DATE")) or _d(r.get("C_AR_GL_DATE")),
            num(r.get("C_AR_AMOUNT")), r.get("C_AR_CUSTOMER_NAME"), m.OUTSTANDING, r, "Received, not credited by bank")
    for i, r in enumerate(kept["journals"]):
        add(f"je{i}", m.TRANSFER, r.get("C_JE_JOURNAL_ENTRY_NAME"), _d(r.get("C_JE_EFFECTIVE_DATE")),
            num(r.get("C_JE_AMOUNT")), "", m.OUTSTANDING, r, "Journal entries")
    for i, r in enumerate(kept["transfers"]):
        add(f"bt{i}", m.TRANSFER, r.get("C_JE_JOURNAL_ENTRY_NAME"), _d(r.get("C_JE_EFFECTIVE_DATE")),
            num(r.get("C_JE_AMOUNT")), "", m.OUTSTANDING, r, "Bank Transfer")

    for i, r in enumerate(data.get("recon_pay", [])):
        add(f"rp{i}", m.PAYMENT, r.get("CHECK_NUMBER"), _d(r.get("CLEARED_DATE")) or _d(r.get("STATEMENT_DATE"))
            or _d(r.get("CHECK_DATE")), -num(r.get("ACCOUNTED_AMOUNT")), r.get("VENDOR_NAME"), m.RECONCILED, r)
    for i, r in enumerate(data.get("cleared_rec", [])):
        add(f"cr{i}", m.RECEIPT, r.get("RECEIPT_NUMBER"), _d(r.get("CLEARED_DATE")) or _d(r.get("STATEMENT_DATE"))
            or _d(r.get("RECEIPT_DATE")), num(r.get("ACCOUNTED_AMOUNT")), r.get("CUSTOMER_NAME"), m.RECONCILED, r)
    for i, r in enumerate(je_reconciled):
        add(f"jr{i}", m.TRANSFER, r.get("NAME"), _d(r.get("EFFECTIVE_DATE")), num(r.get("AMOUNT")), "", m.RECONCILED, r)
    settled = kept.get("settled", {})
    for i, r in enumerate(settled.get("payments", [])):
        add(f"sp{i}", m.PAYMENT, r.get("C_AP_PAYMENT_NUMBER"), _d(r.get("C_AP_PAYMENT_DATE")),
            -num(r.get("C_AP_AMOUNT")), r.get("C_AP_SUPPLIER_NAME"), m.RECONCILED, r)
    for i, r in enumerate(settled.get("receipts", [])):
        add(f"sr{i}", m.RECEIPT, r.get("C_AR_RECEIPT_NUMBER"), _d(r.get("C_AR_REMIT_DATE")),
            num(r.get("C_AR_AMOUNT")), r.get("C_AR_CUSTOMER_NAME"), m.RECONCILED, r)
    for i, r in enumerate(settled.get("journals", [])):
        add(f"sj{i}", m.TRANSFER, r.get("C_JE_JOURNAL_ENTRY_NAME"), _d(r.get("C_JE_EFFECTIVE_DATE")),
            num(r.get("C_JE_AMOUNT")), "", m.RECONCILED, r)
    return out


def analyse(statement: Statement, items: list[m.ErpItem], gl_balance: float, register: list[dict] | None = None) -> dict:
    """Match, then the Dashboard figures and everything the Bank summary and the statement sheets show."""
    result = m.match(statement.lines, items, register=register)
    f = g = 0.0
    open_items, unmatched = [], []
    day_of = {x.no: x.date for x in statement.lines}
    cleared: dict[str, dt.date | None] = {}  # open item key -> the (last) day the bank cleared it
    for it in items:
        if it.state != m.OUTSTANDING:
            continue
        # F and G are the ERP's own figures: every item still open in the ERP on the cut-off date, whether or not the
        # bank has cleared it already (one the bank has cleared shows up in the Control total until it is reconciled in
        # the ERP).
        open_items.append(it)
        if it.key in result.matched:
            days = [day_of[n] for n in result.matched[it.key][0] if day_of.get(n)]
            cleared[it.key] = max(days) if days else None
        else:
            unmatched.append(it)
        if it.kind == m.RECEIPT or (it.kind == m.TRANSFER and it.amount > 0):
            g += it.amount
        else:  # a payment (a negative payment, money in, takes F down) or an outgoing transfer
            f += -it.amount
    cleared_items = [it for it in open_items if it.key in cleared]
    cleared_in = [it for it in cleared_items if it.kind == m.RECEIPT or (it.kind == m.TRANSFER and it.amount > 0)]
    cleared_out = [it for it in cleared_items if it not in cleared_in]
    h = round(sum(x.credit for x in statement.lines if result.tags[x.no].tag == m.T_BANK_IN), 2)
    i = round(sum(x.debit for x in statement.lines if result.tags[x.no].tag == m.T_BANK_OUT), 2)
    prev_in = round(sum(x.credit for x in statement.lines if result.tags[x.no].tag == m.T_PREV), 2)
    prev_out = round(sum(x.debit for x in statement.lines if result.tags[x.no].tag == m.T_PREV), 2)
    return {"match": result, "figures": figures(gl_balance, f, g, h, i, statement.closing),
            "open_items": open_items, "unmatched_items": unmatched, "cleared_in_bank": cleared,
            "cleared_open": {"items": len(cleared_items),
                             "payments": round(sum(-it.amount for it in cleared_out), 2),  # their part of F
                             "receipts": round(sum(it.amount for it in cleared_in), 2),  # their part of G
                             "net": round(sum(it.amount for it in cleared_items), 2)},
            "previous": {"credits": prev_in, "debits": prev_out},
            "matched_items": sum(1 for it in items if it.key in result.matched)}


def figures(e: float, f: float, g: float, h: float, i: float, k: float | None) -> dict:
    e, f, g, h, i = (round(float(v or 0.0), 2) for v in (e, f, g, h, i))
    j = round(e + f + h - g - i, 2)
    return {"erp": e, "negotiable": f, "remitted": g, "bank_receipts": h, "bank_payments": i, "closing": j,
            "statement": None if k is None else round(float(k), 2),
            "control": None if k is None else round(float(k) - j, 2)}
