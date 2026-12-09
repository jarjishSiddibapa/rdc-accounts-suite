"""The reconciliation rules (Manish sir's), applied to the rows read from the ERP.

  1. Payments Negotiable on the cut-off date with a non-zero amount -> sheet "Negotiable".
  2. Journal entries named 'Reverses "<original name>"...' are removed together with the lines
     they reverse (debit and credit), when both are in the list.
  3. Lines whose status is Settled (CMS fund transfers / bank account transfers) are removed.
  4. Receipts Remitted on the cut-off date -> sheet "Received, not credited by bank".
  5. Receipts reversed by the cut-off date are removed together with their original remitted entry.
  6. Extra sheets: payments reconciled and receipts cleared against bank statements dated from
     the period start to the cut-off date (no rule work: straight from the ERP).

Pure Python, no ERP access: the tests run it on made-up rows.
"""

from __future__ import annotations

import collections
import re

from app.services.bank_reco.sql import AP_ID, ERR_ID, JE_ID

REC = "receipts"

REV_PREFIX = 'Reverses "'
# after the closing quote ERP appends the date/time (older journals, e.g. "01-JUN-12 16:30:18) or a number (newer
# ones, e.g. " 3491367); either may be cut short by the 100-character name limit
TIMESTAMP_TAIL = re.compile('^(.*)"[ 0-9A-Za-z:-]{0,25}$', re.S)
# when the cut removed the closing quote too, the date/time follows the name directly ('...31-Dec-202' + '2-FEB-2022 19:03:24')
DATE_TAIL_NO_QUOTE = re.compile('^(.*?)[0-9]{1,2}-[A-Za-z]{3}-[0-9]{2,4} [0-9:]+$', re.S)


def num(v) -> float:
    return float(v or 0)


def pay_status_at(event):
    """Payment-history event on the cut-off date -> (status code, status shown)."""
    if not event:
        return "NOT ACCOUNTED", "Not accounted by the cut-off date"
    e = event.upper()
    if "CANCEL" in e:
        return "VOIDED", "Voided"
    if "CLEARING" in e and "UNCLEARING" not in e:
        return "CLEARED", "Cleared"
    return "NEGOTIABLE", "Negotiable"


def apply_rules(data: dict, je_info: dict):
    """-> kept rows per sheet + a list of (rule, what, lines removed, amount removed)."""
    removed = []

    def drop(rule, what, rows, key):
        if rows:
            removed.append((rule, what, len(rows), sum(num(r[key]) for r in rows)))

    # payments: rules 3 and 1
    pay = data[AP_ID]
    settled = [r for r in pay if str(r["ERP_STATUS_CODE"]).upper() == "SETTLED"]
    gone = {id(r) for r in settled}
    rest = [r for r in pay if id(r) not in gone]
    negotiable = [r for r in rest if r["ERP_STATUS_CODE"] == "NEGOTIABLE" and num(r["C_AP_AMOUNT"])]
    zero = [r for r in rest if r["ERP_STATUS_CODE"] == "NEGOTIABLE" and not num(r["C_AP_AMOUNT"])]
    other = [r for r in rest if r["ERP_STATUS_CODE"] != "NEGOTIABLE"]
    drop("3", "Payments with status Settled on the cut-off date", settled, "C_AP_AMOUNT")
    drop("1", "Payments Negotiable with zero amount", zero, "C_AP_AMOUNT")
    for st in sorted({str(r["ERP_STATUS"]) for r in other}):
        drop("1", f"Payments {st} on the cut-off date (not Negotiable)",
             [r for r in other if str(r["ERP_STATUS"]) == st], "C_AP_AMOUNT")

    # receipts: rules 3, 5, 4
    rec = data[REC]
    rec_settled = [r for r in rec if str(r["ERP_STATUS_CODE"]).upper() == "SETTLED"]
    reversed_nos = {r["C_AR_RECEIPT_NUMBER"] for r in rec
                    if r["C_AR_STATUS"] == "REVERSED" or r["ERP_STATUS_CODE"] == "REVERSED"}
    gone = {id(r) for r in rec_settled}
    rev_rows = [r for r in rec if r["C_AR_RECEIPT_NUMBER"] in reversed_nos and id(r) not in gone]
    gone |= {id(r) for r in rev_rows}
    rest = [r for r in rec if id(r) not in gone]
    remitted = [r for r in rest if r["ERP_STATUS_CODE"] == "REMITTED"]
    not_remitted = [r for r in rest if r["ERP_STATUS_CODE"] != "REMITTED"]
    drop("3", "Receipts with status Settled on the cut-off date", rec_settled, "C_AR_AMOUNT")
    drop("5", f"Receipts reversed by the cut-off date, with their original remitted entry ({len(reversed_nos)} receipts)",
         rev_rows, "C_AR_AMOUNT")
    for st in sorted({str(r["ERP_STATUS"]) for r in not_remitted}):
        drop("4", f"Receipts {st} on the cut-off date, not reconciled (not Remitted)",
             [r for r in not_remitted if str(r["ERP_STATUS"]) == st], "C_AR_AMOUNT")

    # journal entries: rules 3 and 2
    je = data[JE_ID]
    for r in je:
        info = je_info.get((r["C_JE_JOURNAL_ENTRY_NAME"], r["C_JE_LINE_NUMBER"], r["C_JE_EFFECTIVE_DATE"]), {})
        r["JE_HEADER_ID"], r["REVERSED_JE_HEADER_ID"] = info.get("JE_HEADER_ID"), info.get("REVERSED_JE_HEADER_ID")
        r["JE_SOURCE"], r["JE_CATEGORY"] = info.get("JE_SOURCE"), info.get("JE_CATEGORY")
        r["REVERSED_JE_NAME"] = info.get("REVERSED_JE_NAME")
        t = (info.get("TRANSFER_INFO") or "").split("|")
        r["TRANSFER_NO"] = t[2] if len(t) > 2 else None
        if len(t) > 1 and t[0] and t[0] == t[1]:
            r["ERP_STATUS_CODE"], r["ERP_STATUS"] = t[0], t[0].title()
        elif len(t) > 1 and t[0]:
            r["ERP_STATUS_CODE"], r["ERP_STATUS"] = "MIXED", f"Transfers {t[0].title()} / {t[1].title()}"
        else:
            r["ERP_STATUS_CODE"], r["ERP_STATUS"] = "UNRECONCILED", "Unreconciled"
    link_transfers(je, data.get("register") or [])
    je_settled = [r for r in je if r["ERP_STATUS_CODE"] == "SETTLED"]
    drop("3", "Journal lines of CMS fund transfers (bank account transfers) with ERP status Settled", je_settled,
         "C_JE_AMOUNT")
    left = [r for r in je if r["ERP_STATUS_CODE"] != "SETTLED"]
    pairs, removed_lines, kept_rev, how = rule2_pairs(left)
    drop("2", f"Reversal journal lines with the original lines they reverse ({pairs} pairs of lines; "
              + ", ".join(f"{n} by {w}" for w, n in how.items()) + "; debit and credit lines)",
         removed_lines, "C_JE_AMOUNT")
    gone = {id(r) for r in removed_lines}
    journals = [r for r in left if id(r) not in gone]

    # bank account transfers (CMS) go to their own sheet, not 'Journal entries'
    def is_bt(r):
        return bool(r.get("TRANSFER_NO")) or (
            r.get("JE_SOURCE") == "Cash Management" and r.get("JE_CATEGORY") == "Bank Transfers")

    transfers = [r for r in journals if is_bt(r)]
    journals = [r for r in journals if not is_bt(r)]
    # what the rules removed as Settled is already settled in the ERP: the statement matching needs it to recognise the
    # bank's line of a transfer / payment / receipt the ERP considers done
    return {"negotiable": negotiable, "remitted": remitted, "journals": journals, "transfers": transfers,
            "errors": data[ERR_ID], "lone_reversals": kept_rev,
            "settled": {"payments": settled, "receipts": rec_settled, "journals": je_settled}}, removed


CANCELLED = {"CANCELED", "CANCELLED", "REJECTED", "VOIDED"}


def bank_label(num_, name) -> str:
    """'<account name> (<account number>)' of a bank account in the transfer register."""
    num_, name = str(num_ or "").strip(), str(name or "").strip()
    return f"{name} ({num_})" if name and num_ else name or num_


def register_entries(register: list[dict], bank_id) -> list[dict]:
    """The ERP's transfer register rows for one bank account, each with its direction from that bank's side:
    signed amount (+ money in, when the bank is the destination; - money out, when it is the source), the other
    bank account, and a date. Rows of other banks, or from a bank to itself, are left out."""
    out = []
    for r in register:
        src, dst = str(r.get("SOURCE_ID") or ""), str(r.get("DEST_ID") or "")
        me = str(bank_id)
        if src == dst or me not in (src, dst):
            continue
        amt = abs(num(r.get("AMOUNT")))
        incoming = dst == me
        out.append({"no": str(r.get("TRANSFER_NO") or ""), "date": r.get("TRANSACTION_DATE"),
                    "amount": amt if incoming else -amt, "status": str(r.get("STATUS") or "").upper(),
                    "from": bank_label(r.get("SOURCE_NUM"), r.get("SOURCE_NAME")),
                    "to": bank_label(r.get("DEST_NUM"), r.get("DEST_NAME")),
                    "other_num": str((r.get("SOURCE_NUM") if incoming else r.get("DEST_NUM")) or ""),
                    "narration": str(r.get("DESCRIPTION") or "").strip(),
                    "direction": "In" if incoming else "Out"})
    return out


def link_transfers(je: list[dict], register: list[dict]) -> None:
    """Puts the bank account transfer behind each journal line on the line (TRANSFER_* keys), from the ERP's transfer
    register: first by the transfer number the journal's accounting carries (Cash Management journals); then a journal
    line that carries none (a hand-made journal, another source) but equals a transfer that no journal line was linked
    to, in amount, direction and date, is that transfer's line (TRANSFER_MATCH 'Amount + date'). A match is made only
    when it is unique on both sides, so a look-alike never takes a transfer that is not its own."""
    if not register:
        for r in je:
            r["TRANSFER_MATCH"] = "Cash Management" if r.get("TRANSFER_NO") else None
        return
    by_no = {x["no"]: x for x in register}
    for r in je:
        x = by_no.get(str(r.get("TRANSFER_NO") or ""))
        if x:
            _put_transfer(r, x, "ERP transfer number")
        else:
            r["TRANSFER_MATCH"] = "Cash Management" if r.get("TRANSFER_NO") else None
    linked = {str(r["TRANSFER_NO"]) for r in je if r.get("TRANSFER_NO")}
    key = lambda d, a: (str(d)[:10], round(a, 2))  # noqa: E731
    free_reg = collections.defaultdict(list)
    for x in register:
        if x["no"] not in linked and x["status"] not in CANCELLED and x.get("date") is not None:
            free_reg[key(x["date"], x["amount"])].append(x)
    free_je = collections.defaultdict(list)
    for r in je:
        if not r.get("TRANSFER_NO") and r.get("C_JE_EFFECTIVE_DATE") is not None:
            free_je[key(r["C_JE_EFFECTIVE_DATE"], num(r["C_JE_AMOUNT"]))].append(r)
    for k, lines in free_je.items():
        cands = free_reg.get(k, [])
        if len(lines) == 1 and len(cands) == 1:
            _put_transfer(lines[0], cands[0], "Amount + date")


def _put_transfer(r: dict, x: dict, how: str) -> None:
    r["TRANSFER_NO"] = x["no"]
    r["TRANSFER_DATE"], r["TRANSFER_FROM"], r["TRANSFER_TO"] = x["date"], x["from"], x["to"]
    r["TRANSFER_DIRECTION"], r["TRANSFER_NARRATION"], r["TRANSFER_STATUS"] = x["direction"], x["narration"], x["status"].title()
    line_in = num(r.get("C_JE_AMOUNT")) > 0
    if num(r.get("C_JE_AMOUNT")) and line_in != (x["direction"] == "In"):
        r["TRANSFER_DIRECTION"] += " (reversing line)"  # the line goes against the transfer: it undoes a leg of it
    r["TRANSFER_MATCH"] = how
    r["TRANSFER_OTHER_NUM"] = x.get("other_num", "")


def norm_name(x) -> str:
    return " ".join(str(x or "").split()).upper()


def reversed_name(name):
    """'Reverses "<original name>"01-JUN-12 16:30:18' -> '<original name>' (ERP cuts long names, so this may be
    only the start of the original name); None if the journal is not a reversal."""
    name = str(name or "")
    if not name.startswith(REV_PREFIX):
        return None
    s = name[len(REV_PREFIX):]
    m = TIMESTAMP_TAIL.match(s)  # '"' + (part of) the date/time ERP appends, possibly cut short
    m2 = None if m else DATE_TAIL_NO_QUOTE.match(s)
    if m:
        s = m.group(1)
    elif m2:
        s = m2.group(1)
    return s.strip()


def rule2_pairs(lines):
    """Rule 2 at line level: each line of a 'Reverses "..."' journal is paired with the line of the journal it
    reverses that has the same line number and the offsetting amount (else any offsetting line of that journal).
    The journal it reverses = the journal(s) whose name starts with the name inside the quotes (ERP's reversal link,
    GL_JE_HEADERS.REVERSED_JE_HEADER_ID, first among them), else ERP's reversal link on its own. Both lines of a
    pair are removed; unpaired reversal lines stay, with a note. -> (pairs, removed lines, kept reversals, how)."""
    by_header = collections.defaultdict(list)
    for r in lines:
        by_header[r["JE_HEADER_ID"]].append(r)
    names = {h: norm_name(rows[0]["C_JE_JOURNAL_ENTRY_NAME"]) for h, rows in by_header.items()}
    used, removed, how, pairs = set(), [], collections.Counter(), 0
    revs = [h for h, rows in by_header.items()
            if h is not None and reversed_name(rows[0]["C_JE_JOURNAL_ENTRY_NAME"]) is not None]
    revs.sort(key=lambda h: (by_header[h][0]["C_JE_EFFECTIVE_DATE"], h))
    for h in revs:
        rows = by_header[h]
        target = norm_name(reversed_name(rows[0]["C_JE_JOURNAL_ENTRY_NAME"]))
        link = rows[0].get("REVERSED_JE_HEADER_ID")
        when = rows[0]["C_JE_EFFECTIVE_DATE"]

        def near(c, when=when):
            return abs((by_header[c][0]["C_JE_EFFECTIVE_DATE"] - when).days)

        by_nm = [c for c, n in names.items() if c not in (h, None) and len(target) >= 5 and n.startswith(target)]
        by_nm.sort(key=lambda c: (c != link, near(c)))
        groups = [(by_nm, "name"), ([link] if link in by_header and link not in (h, *by_nm) else [], "ERP reversal link")]
        cands = [c for g, _w in groups for c in g]
        for r in rows:
            if id(r) in used:
                continue
            match = way = None
            for group, gway in groups:
                for same_line in (True, False):
                    for c in group:
                        for o in by_header[c]:
                            offset = abs(num(o["C_JE_AMOUNT"]) + num(r["C_JE_AMOUNT"])) < 0.005
                            if id(o) not in used and offset and (
                                    not same_line or o["C_JE_LINE_NUMBER"] == r["C_JE_LINE_NUMBER"]):
                                match, way = o, gway
                                break
                        if match:
                            break
                    if match:
                        break
                if match:
                    break
            if match:
                used |= {id(r), id(match)}
                removed += [match, r]
                pairs += 1
                how[way] += 1
                continue
            orig = rows[0].get("REVERSED_JE_NAME") or reversed_name(rows[0]["C_JE_JOURNAL_ENTRY_NAME"])
            if cands:
                r["NOTE"] = f"Reversal kept: no line with the offsetting amount in the journal it reverses ({orig})"
            else:
                r["NOTE"] = (f"Reversal kept: the journal it reverses ({orig}) is not among the unreconciled lines "
                             "(already reconciled, or not on this bank account)")
    for r in lines:  # a reversal kept above may itself be reversed later (and so removed after all)
        if id(r) in used:
            r.pop("NOTE", None)
    kept_rev = sum(1 for r in lines if r.get("NOTE"))
    return pairs, removed, kept_rev, how
