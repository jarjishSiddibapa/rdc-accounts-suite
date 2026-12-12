"""Matches a bank statement against the ERP's receipts, payments and fund transfers (the reco the accountant used to
do by hand). Pure Python, no ERP or file access: the tests run it on made-up data.

Sign convention: money IN to the bank is +, money OUT is -. A statement line's amount is credit - debit; an ERP
item's amount is its effect on the bank balance (a receipt +, a payment -, a negative payment +, a transfer by
direction).

The order of the passes (each works only on what the earlier ones left, items already reconciled in the ERP first, so a
statement line goes to its own twin before an outstanding item with the same amount can take it):

  1. Reference + amount. The last 6 digits of the ERP number (receipt number, cheque number) appear in the bank line's
     narration/reference AND the amount is exactly equal. Accepted only when exactly one bank line qualifies (and the
     line qualifies for exactly one ERP item): no bank line is ever used twice.
  1b. Bank transfers. An ERP item that is a bank account transfer (the ERP's transfer register knows its number, its
     two banks and its narration) takes the bank line of the same amount and direction within the date tolerance; when
     several lines qualify, the one whose narration names the other bank account or the transfer number. Then the
     register's own settled transfers that no journal line in the list stands for (their journal was reconciled in an
     earlier statement) take their bank line the same way.
  2. Amount + date. Exactly equal amount, bank date within the tolerance of the ERP date, direction by the sign.
     Payments and transfers take the nearest date; receipts only when the match is unique.
  3. One ERP item = several bank lines. A bulk receipt = the group of small NEFT credits that sum to it; a cheque = the
     "Loan Repay" debits of the same day that sum to it. Pools tried: every line of a day, a narration type on a day,
     a narration type across the tolerance window, every remaining line; then the lines of a day by exact subset-sum.
  4. Several ERP items = one bank line (one bulk bank debit paying several vouchers).
  5. What is left over of the bank lines: a line of 20 lakh or more dated in the first days of the month is the previous
     month's item (marked "previous month", not a difference); everything else is "in bank, not in ERP".

Every statement line ends up with exactly one tag, and ERP receipts + other credits + previous-month = bank credits
(same for debits): ``MatchResult.control`` proves it.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from dataclasses import dataclass, field

from app.services.bank_reco.statements import Line

EPS = 0.005
OUTSTANDING, RECONCILED = "outstanding", "reconciled"
RECEIPT, PAYMENT, TRANSFER = "receipt", "payment", "transfer"

# line tags
T_ERP = "erp"  # matched to an ERP item
T_PREV = "previous"  # large, early in the month: belongs to the previous month
T_BANK_IN = "bank_receipt"  # credit in the bank, not in the ERP
T_BANK_OUT = "bank_payment"  # debit in the bank, not in the ERP

BIG_LINE = 2_000_000.0  # "20 lakh rule"
EARLY_DAYS = 5  # "the first days of the month"
DATE_TOLERANCE = 3  # days between the ERP date and the bank date

_STOP = {"NEFT", "RTGS", "IMPS", "INEFT", "IRTGS", "FROM", "TO", "TRANSFER", "BY", "THE", "CHQ", "CHEQUE", "CR", "DR"}


@dataclass
class ErpItem:
    key: str
    kind: str  # receipt / payment / transfer
    number: str  # receipt number, cheque number or journal name
    date: dt.date | None
    amount: float  # effect on the bank balance: + in, - out
    party: str = ""
    state: str = OUTSTANDING  # outstanding or reconciled (in the ERP)
    row: dict = field(default_factory=dict)
    sheet: str = ""  # where an unmatched item is shown
    transfer: dict | None = None  # the bank account transfer behind it (register entry), if any

    @property
    def tail(self) -> str:
        """The last 6 digits of the ERP number (of its last part: 'NE/HYD/011226/749173' -> 749173), for receipts and
        payments; a journal's name has dates and counters in it, so transfers are matched without it."""
        if self.kind == TRANSFER:
            return ""
        parts = re.findall(r"\d+", self.number or "")
        return parts[-1][-6:] if parts and len(parts[-1]) >= 6 else ""


@dataclass
class LineTag:
    tag: str = ""
    items: list[str] = field(default_factory=list)  # keys of the ERP items matched
    how: str = ""
    group: int = 0
    erp_state: str = ""  # state of the matched item(s): reconciled / outstanding
    note: str = ""  # something worth a look on a line that stays unmatched (e.g. same amount as a bank transfer)


@dataclass
class MatchResult:
    tags: dict[int, LineTag]  # statement line no -> tag
    matched: dict[str, tuple[list[int], str, int]]  # item key -> (line nos, how, group)
    control: dict
    groups: int = 0


def _class(narration: str) -> str:
    return re.sub(r"[^A-Z]", "", str(narration or "").upper())[:8]


def _text(line: Line) -> str:
    return f"{line.narration} {line.reference}".upper()


def subset_sum(items: list[tuple[int, float]], target: float, max_items: int = 8, cap: int = 40_000):
    """Indexes of at most ``max_items`` of the (index, amount) pairs whose amounts add up to ``target`` exactly (to the
    paisa; same sign), else None. Fewest items first."""
    t = round(target * 100)
    reach: dict[int, list[int]] = {0: []}
    for idx, v in items:
        v = round(v * 100)
        new = {}
        for s, picks in reach.items():
            s2 = s + v
            if len(picks) < max_items and s2 not in reach and s2 not in new and abs(s2) <= abs(t):
                new[s2] = picks + [idx]
        reach.update(new)
        if t in reach and reach[t]:
            return reach[t]
        if len(reach) > cap:
            break
    return reach.get(t) or None


def transfer_text(x: dict) -> str:
    """'Bank transfer 7365: HSBC TO CC (HSBC Bank - ... -> HDFC ...)' for a register entry."""
    bits = [f"Bank transfer {x['no']}"]
    if x.get("narration"):
        bits.append(f": {x['narration']}")
    return "".join(bits)


def _evidence(line: Line, x: dict) -> int:
    """How strongly the line's text points at this transfer: its number, or the other bank account's number."""
    text = _text(line)
    score = 0
    no = str(x.get("no") or "")
    if no and re.search(rf"(?<!\d){re.escape(no)}(?!\d)", text):
        score += 2
    other = re.sub(r"\D", "", str(x.get("other_num") or ""))
    if len(other) >= 6 and any(other[-6:] in run for run in re.findall(r"\d+", text)):
        score += 2
    return score


def match(lines: list[Line], items: list[ErpItem], *, date_tolerance: int = DATE_TOLERANCE,
          big_line: float = BIG_LINE, early_days: int = EARLY_DAYS, register: list[dict] | None = None) -> MatchResult:
    by_no = {x.no: x for x in lines if abs(x.net) > EPS}
    # a line's amount, text and narration class never change while matching: worked out once per line here (the
    # passes below read them hundreds of thousands of times)
    net = {n: x.net for n, x in by_no.items()}
    text = {n: _text(x) for n, x in by_no.items()}
    cls = {n: _class(x.narration) for n, x in by_no.items()}
    tags: dict[int, LineTag] = {}
    matched: dict[str, tuple[list[int], str, int]] = {}
    free: set[int] = set(by_no)
    state = {"group": 0}
    by_key = {it.key: it for it in items}
    # reconciled items first in every pass
    order = sorted(items, key=lambda it: (it.state != RECONCILED, it.date or dt.date.min, it.key))

    def settle(item_keys: list[str], line_nos: list[int], how: str):
        state["group"] += 1
        g = state["group"]
        if how == "Amount + date" and len(item_keys) == 1 and by_key[item_keys[0]].transfer:
            how = transfer_text(by_key[item_keys[0]].transfer) + " (amount + date)"  # say which transfer it is
        states = {by_key[k].state for k in item_keys}
        for k in item_keys:
            matched[k] = (list(line_nos), how, g)
        for n in line_nos:
            free.discard(n)
            tags[n] = LineTag(T_ERP, list(item_keys), how, g, RECONCILED if states == {RECONCILED} else OUTSTANDING)

    def near(a, b) -> bool:
        return a is None or b is None or abs((a - b).days) <= date_tolerance

    def same_sign(item: ErpItem, n: int) -> bool:
        return (item.amount > 0) == (net[n] > 0)

    def left() -> list[ErpItem]:
        return [it for it in order if it.key not in matched and abs(it.amount) > EPS]

    # ---- pass 1: reference + amount -------------------------------------------------------------------------
    cands: dict[str, list[int]] = {}
    for it in left():
        tail = it.tail
        if not tail:
            continue
        cands[it.key] = [n for n in sorted(free) if tail in text[n]
                         and abs(net[n] - it.amount) <= EPS]
    claims: dict[int, list[str]] = defaultdict(list)
    for k, ns in cands.items():
        for n in ns:
            claims[n].append(k)
    for k, ns in cands.items():
        if len(ns) == 1 and len(claims[ns[0]]) == 1 and k not in matched and ns[0] in free:
            settle([k], ns, "Reference + amount")

    # ---- pass 1b: bank account transfers ----------------------------------------------------------------------
    register = register or []

    def line_pool(amount, date):
        return [n for n in sorted(free) if abs(net[n] - amount) <= EPS and near(by_no[n].date, date)]

    def pick_line(pool, x):
        """The one line a transfer is: the only one, or the one whose text points at it (its number, the other bank
        account's number) more than at any other line; None when the pool cannot tell."""
        if len(pool) == 1:
            return pool[0]
        scored = sorted(((_evidence(by_no[n], x), n) for n in pool), reverse=True)
        if scored[0][0] > 0 and scored[0][0] > scored[1][0]:
            return scored[0][1]
        return None

    for it in left():
        if it.transfer is None or it.key in matched:
            continue
        pool = line_pool(it.amount, it.date)
        n = pick_line(pool, it.transfer) if pool else None
        if n is None:
            continue  # nothing, or look-alike lines: the amount + date pass takes the nearest date
        if len(pool) == 1:  # a look-alike transfer whose text fits this line better takes it
            rivals = [o for o in left() if o.key != it.key and o.transfer is not None and abs(o.amount - it.amount) <= EPS
                      and near(o.date, it.date)]
            if any(_evidence(by_no[n], o.transfer) > _evidence(by_no[n], it.transfer) for o in rivals):
                continue
        settle([it.key], [n], transfer_text(it.transfer))
    # a settled transfer of the register that no journal line of the list stands for (same amount, near date)
    stand = [it for it in items if it.kind == TRANSFER]
    for x in register:
        if x["status"] != "SETTLED" or x.get("date") is None:
            continue
        d = x["date"].date() if isinstance(x["date"], dt.datetime) else x["date"]
        if any(abs(it.amount - x["amount"]) <= EPS and near(it.date, d) for it in stand):
            continue
        pool = line_pool(x["amount"], d)
        n = pick_line(pool, x) if pool else None
        if n is not None:
            state["group"] += 1
            free.discard(n)
            tags[n] = LineTag(T_ERP, [], transfer_text(x) + " (settled in the ERP)", state["group"], RECONCILED)

    # ---- pass 2: amount + date ------------------------------------------------------------------------------
    for it in left():
        pool = [n for n in sorted(free) if abs(net[n] - it.amount) <= EPS and near(by_no[n].date, it.date)]
        if not pool:
            continue
        if it.kind == RECEIPT:  # a receipt is taken by amount + date only when nothing else could be meant
            rivals = [o for o in left() if o.key != it.key and o.kind == RECEIPT and abs(o.amount - it.amount) <= EPS
                      and near(o.date, it.date)]
            if len(pool) != 1 or rivals:
                continue
        pick = min(pool, key=lambda n: (abs((by_no[n].date - it.date).days) if it.date else 0, n))
        settle([it.key], [pick], "Amount + date")

    # ---- pass 3: one ERP item = several bank lines ----------------------------------------------------------
    for it in sorted(left(), key=lambda x: (x.state != RECONCILED, -abs(x.amount), x.date or dt.date.min)):
        if it.key in matched:
            continue
        pool_all = [n for n in sorted(free) if same_sign(it, n) and abs(net[n]) < abs(it.amount) - EPS]
        if len(pool_all) < 2:
            continue
        window = [n for n in pool_all if near(by_no[n].date, it.date)]
        pools: list[list[int]] = []
        days = sorted({by_no[n].date for n in window})
        for d in days:
            pools.append([n for n in window if by_no[n].date == d])
        classes = defaultdict(list)
        for n in window:
            classes[cls[n]].append(n)
        for d in days:
            per_day = defaultdict(list)
            for n in window:
                if by_no[n].date == d:
                    per_day[cls[n]].append(n)
            pools.extend(v for v in per_day.values() if len(v) >= 2)
        pools.extend(v for v in classes.values() if len(v) >= 2)
        pools.append(window)
        pools.append(pool_all)  # a bulk receipt booked at head office: every small credit left
        cls_all = defaultdict(list)
        for n in pool_all:
            cls_all[cls[n]].append(n)
        pools.extend(v for v in cls_all.values() if len(v) >= 2)
        done = False
        seen = set()
        for pool in pools:
            sig = tuple(pool)
            if len(pool) < 2 or sig in seen:
                continue
            seen.add(sig)
            if abs(sum(net[n] for n in pool) - it.amount) <= 0.01 + EPS:
                settle([it.key], pool, "Group of bank lines")
                done = True
                break
        if done:
            continue
        for pool in pools[: len(days)]:  # the lines of one day: exact subset-sum, a few lines
            if 2 <= len(pool) <= 60:
                sol = subset_sum([(n, net[n]) for n in pool], it.amount)
                if sol and len(sol) >= 2:
                    settle([it.key], sol, "Group of bank lines")
                    break

    # ---- pass 4: several ERP items = one bank line ---------------------------------------------------------
    for n in sorted(free, key=lambda x: -abs(net[x])):
        if n not in free:
            continue
        ln = by_no[n]
        ln_net = net[n]
        pool = [it for it in left() if (it.amount > 0) == (ln_net > 0) and abs(it.amount) < abs(ln_net) - EPS
                and near(ln.date, it.date)]
        if len(pool) < 2:
            continue
        groups = []
        for kind in (RECEIPT, PAYMENT, TRANSFER):
            same = [it for it in pool if it.kind == kind]
            if len(same) >= 2:
                groups.append(same)
        groups.append(pool)
        for g in groups:
            if abs(sum(it.amount for it in g) - ln_net) <= 0.01 + EPS and len(g) >= 2:
                settle([it.key for it in g], [n], "Several ERP items in one bank line")
                break
            if 2 <= len(g) <= 40:
                sol = subset_sum([(i, it.amount) for i, it in enumerate(g)], ln_net, max_items=8)
                if sol and len(sol) >= 2:
                    settle([g[i].key for i in sol], [n], "Several ERP items in one bank line")
                    break

    # ---- pass 5: what is left of the bank lines -------------------------------------------------------------
    for n in sorted(free):
        ln = by_no[n]
        if abs(ln.net) >= big_line - EPS and ln.date.day <= early_days:
            tags[n] = LineTag(T_PREV, how="Previous month (20 lakh rule)")
        else:
            tags[n] = LineTag(T_BANK_IN if ln.net > 0 else T_BANK_OUT, how="In bank, not in ERP")
        near_reg = [x for x in register if x.get("date") is not None and abs(x["amount"] - ln.net) <= EPS
                    and near(ln.date, x["date"].date() if isinstance(x["date"], dt.datetime) else x["date"])]
        if near_reg:
            tags[n].note = "Same amount as " + "; ".join(
                f"{transfer_text(x)} ({str(x['date'])[:10]}, {x['status'].title()})" for x in near_reg[:3])
    for ln in lines:
        if ln.no not in tags:  # a zero line: nothing moved
            tags[ln.no] = LineTag(T_ERP, how="Zero amount")
    return MatchResult(tags, matched, control(lines, tags), state["group"])


def control(lines: list[Line], tags: dict[int, LineTag]) -> dict:
    """Proof that every line is tagged once and the buckets add up to the statement's totals."""
    out = {"lines": len(lines), "tagged": sum(1 for x in lines if x.no in tags)}
    for side, attr in (("credits", "credit"), ("debits", "debit")):
        total = round(sum(getattr(x, attr) for x in lines), 2)
        part = defaultdict(float)
        for x in lines:
            t = tags.get(x.no)
            if t is None:
                continue
            amt = getattr(x, attr)
            if not amt:
                continue
            part[t.tag] += amt
        erp_reco = round(sum(getattr(x, attr) for x in lines if tags.get(x.no) and tags[x.no].tag == T_ERP
                             and tags[x.no].erp_state == RECONCILED), 2)
        erp_open = round(part[T_ERP] - erp_reco, 2)
        other = round(part[T_BANK_IN if side == "credits" else T_BANK_OUT], 2)
        prev = round(part[T_PREV], 2)
        out[side] = {"bank_total": total, "erp_reconciled": erp_reco, "erp_outstanding": erp_open,
                     "not_in_erp": other, "previous_month": prev,
                     "difference": round(total - (erp_reco + erp_open + other + prev), 2)}
    out["ok"] = (out["lines"] == out["tagged"] and abs(out["credits"]["difference"]) < 0.01
                 and abs(out["debits"]["difference"]) < 0.01)
    return out
