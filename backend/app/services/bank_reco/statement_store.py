"""The bank statements kept for the RDC Bank Reco Application.

A statement can be uploaded whenever the user has it, whether or not a report is being run. Every line is kept (the
file itself is not): lines dated after a report's cut-off, and the previous month's lines that arrive early in a month,
stay stored and are used when their period is reconciled.

A bank's stored lines are one running record. A line is the same line when its date, narration, amounts and running
balance are the same: such a line is stored once however many uploads contain it, while genuine repeats (the same
line twice in the bank's own statement) are both kept. Gaps are found
from the bank's own running balance: a line whose balance does not follow from the line before it means lines are
missing between the two.
"""

from __future__ import annotations

import datetime as dt
import json
from collections import Counter

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.jobs import JobUserError
from app.services.bank_reco import statements as stm
from app.services.bank_reco.models import BankRecoStatement, BankRecoStatementLine as L

MAX_GAPS_LISTED = 5


def _f(v) -> float | None:
    return None if v is None else float(v)


def _ordered(q):
    return q.order_by(L.line_date, L.day_seq, L.id)


def _key(narration, debit, credit, balance, date) -> tuple:
    """What makes a line the same line: its date, narration, amounts and the running balance after it."""
    return (date, " ".join(str(narration or "").split()).upper(), round(float(debit or 0), 2), round(float(credit or 0), 2),
            None if balance is None else round(float(balance), 2))


def _day_order(rows: list[dict]) -> list[dict]:
    """One day's lines in the order the bank booked them. Each line takes the balance from its opening (the balance
    before it) to its closing (its running balance); the booking order is the path through the day that uses every
    line once (Hierholzer's method), so a run that comes back to an earlier balance (+1 crore, -50 lakh, -50 lakh)
    is still put in its right place. Where several lines could come next, the earlier time of day goes first. Lines
    without a running balance, or a day with no such path, keep the order of their time of day and upload."""
    rows = sorted(rows, key=lambda r: (r.get("time") or "", r["statement_id"], r["line_no"]))
    if len(rows) < 2 or any(r["balance"] is None for r in rows):
        return rows
    opening = lambda r: round(r["balance"] - (r["credit"] - r["debit"]), 2)  # noqa: E731
    closing = lambda r: round(r["balance"], 2)  # noqa: E731
    out_edges: dict[float, list[dict]] = {}
    degree: Counter = Counter()
    for r in rows:
        out_edges.setdefault(opening(r), []).append(r)
        degree[opening(r)] += 1
        degree[closing(r)] -= 1
    starts = [n for n, d in degree.items() if d == 1]
    if len(starts) > 1 or any(d not in (-1, 0, 1) for d in degree.values()):
        return rows
    start = starts[0] if starts else opening(rows[0])
    for edges in out_edges.values():
        edges.reverse()  # popped from the end: the earliest line first
    stack, path = [(start, None)], []
    while stack:
        node, via = stack[-1]
        edges = out_edges.get(node)
        if edges:
            r = edges.pop()
            stack.append((closing(r), r))
        else:
            stack.pop()
            if via is not None:
                path.append(via)
    path.reverse()
    return path if len(path) == len(rows) else rows


def _reorder_day(db: Session, bank_id: int, day: dt.date) -> bool:
    """Put one stored day in booking order. -> True when its order changed."""
    rows = db.query(L).filter(L.bank_id == bank_id, L.line_date == day).order_by(L.day_seq, L.id).all()
    if len(rows) < 2:
        return False
    day_rows = [{"id": r.id, "statement_id": r.statement_id, "line_no": r.line_no, "time": r.line_time or "",
                 "debit": float(r.debit), "credit": float(r.credit), "balance": _f(r.balance)} for r in rows]
    new = [r["id"] for r in _day_order(day_rows)]
    if new == [r.id for r in rows] and [r.day_seq for r in rows] == list(range(1, len(rows) + 1)):
        return False
    db.bulk_update_mappings(L, [{"id": i, "day_seq": n} for n, i in enumerate(new, start=1)])
    return True


def _chain_breaks(rows) -> int:
    """How many lines of a day do not follow from the line before them by the running balance."""
    return sum(1 for a, b in zip(rows, rows[1:]) if a.balance is not None and b.balance is not None
               and abs(float(b.balance) - (float(a.balance) + float(b.credit) - float(b.debit))) > stm.TOLERANCE)


def repair_day_order(db: Session) -> int:
    """Put back in booking order the stored days whose lines do not follow each other by the running balance (lines of
    a newest-first file stored the wrong way round). Days already in order are left alone. -> days changed."""
    changed = 0
    by_day: dict[tuple, list] = {}
    for r in db.query(L).order_by(L.bank_id, L.line_date, L.day_seq, L.id):
        by_day.setdefault((r.bank_id, r.line_date), []).append(r)
    for (bank_id, day), rows in by_day.items():
        if len(rows) < 2 or not _chain_breaks(rows):
            continue
        before = _chain_breaks(rows)
        if _reorder_day(db, bank_id, day):
            db.flush()
            after = _chain_breaks(db.query(L).filter(L.bank_id == bank_id, L.line_date == day)
                                  .order_by(L.day_seq, L.id).all())
            if after < before:
                changed += 1
            else:  # no better: keep the order it had
                db.bulk_update_mappings(L, [{"id": r.id, "day_seq": n} for n, r in enumerate(rows, start=1)])
    db.commit()
    return changed


# ---- storing --------------------------------------------------------------------------------------------------
def store(db: Session, bank_id: int, st: stm.Statement, filename: str, user_id: int | None) -> dict:
    """Keep the lines of an uploaded statement that the bank does not have yet. -> what was kept (for the page)."""
    if not st.lines:
        raise JobUserError("The statement has no lines to keep.")
    first, last = min(x.date for x in st.lines), max(x.date for x in st.lines)
    have = Counter(_key(r.narration, r.debit, r.credit, r.balance, r.line_date) for r in db.query(
        L.narration, L.debit, L.credit, L.balance, L.line_date).filter(L.bank_id == bank_id, L.line_date >= first,
                                                                       L.line_date <= last))
    fresh: list[stm.Line] = []
    for x in st.lines:  # a repeat is skipped once per stored copy, so genuine identical lines are never merged
        k = _key(x.narration, x.debit, x.credit, x.balance, x.date)
        if have[k] > 0:
            have[k] -= 1
        else:
            fresh.append(x)
    rec = BankRecoStatement(
        bank_id=bank_id, filename=(filename or "statement")[:255], layout=st.layout, account_number=st.account_number or "",
        first_date=first, last_date=last, opening=st.opening, closing=st.closing, total_credits=st.total_credits,
        total_debits=st.total_debits, proves=st.proves, proof_difference=st.proof_difference,
        line_count=len(fresh), uploaded_lines=len(st.lines), already_stored_lines=len(st.lines) - len(fresh),
        warnings_json=json.dumps(list(st.warnings)), uploaded_by=user_id)
    db.add(rec)
    db.flush()
    seen: Counter = Counter()
    rows = []
    for x in fresh:
        seen[x.date] += 1
        rows.append({"statement_id": rec.id, "bank_id": bank_id, "line_no": x.no, "day_seq": seen[x.date],
                     "line_date": x.date, "line_time": x.time or "", "narration": x.narration or "",
                     "reference": (x.reference or "")[:255], "debit": x.debit, "credit": x.credit, "balance": x.balance})
    if rows:
        db.bulk_insert_mappings(L, rows)
    db.flush()
    # every day this upload touched, in the bank's booking order (by the running balance): a file's own order is not
    # trusted, since a bank's downloads differ (newest first or oldest first), and a day may mix several uploads
    for d in sorted({r["line_date"] for r in rows}):
        _reorder_day(db, bank_id, d)
    db.commit()
    return upload_row(rec, user_names(db, [user_id]))


def user_names(db: Session, ids) -> dict[int, str]:
    """User id -> the name shown for it ('First Last', else the email); accounts that were removed are still named."""
    from app.models import User

    ids = {int(i) for i in ids if i}
    if not ids:
        return {}
    out = {}
    for u in db.query(User).filter(User.id.in_(ids)).all():
        out[u.id] = " ".join(x for x in (u.first_name, u.last_name) if x and x.strip()).strip() or u.email
    return out


def upload_row(r: BankRecoStatement, names: dict[int, str] | None = None) -> dict:
    return {"id": r.id, "bank_id": r.bank_id, "filename": r.filename, "first": r.first_date, "last": r.last_date,
            "opening": _f(r.opening), "closing": _f(r.closing), "credits": _f(r.total_credits),
            "debits": _f(r.total_debits), "proves": bool(r.proves), "proof_difference": _f(r.proof_difference),
            "lines": r.uploaded_lines, "added_lines": r.line_count, "already_stored_lines": r.already_stored_lines,
            "warnings": json.loads(r.warnings_json or "[]"), "uploaded_at": r.uploaded_at,
            "uploaded_by": r.uploaded_by, "uploaded_by_name": (names or {}).get(r.uploaded_by, "")}


def uploads(db: Session, bank_id: int) -> list[dict]:
    rows = db.query(BankRecoStatement).filter(BankRecoStatement.bank_id == bank_id).order_by(
        BankRecoStatement.uploaded_at.desc(), BankRecoStatement.id.desc()).all()
    names = user_names(db, [r.uploaded_by for r in rows])
    return [upload_row(r, names) for r in rows]


def lines(db: Session, bank_id: int, upload_id: int | None = None, from_date: dt.date | None = None,
          to_date: dt.date | None = None, text: str | None = None, offset: int = 0, limit: int = 50) -> dict:
    """The stored lines of a bank (of one upload, a date range, lines whose narration / reference holds ``text``),
    oldest first, one page of them, with the totals of everything that was found."""
    q = db.query(L).filter(L.bank_id == bank_id)
    if upload_id is not None:
        q = q.filter(L.statement_id == upload_id)
    if from_date is not None:
        q = q.filter(L.line_date >= from_date)
    if to_date is not None:
        q = q.filter(L.line_date <= to_date)
    text = (text or "").strip()
    if text:
        like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        q = q.filter(or_(L.narration.like(like, escape="\\"), L.reference.like(like, escape="\\")))
    total, credits, debits = q.with_entities(func.count(L.id), func.coalesce(func.sum(L.credit), 0),
                                             func.coalesce(func.sum(L.debit), 0)).one()
    page = q.order_by(L.line_date, L.day_seq, L.id).offset(max(0, offset)).limit(max(1, min(limit, 500))).all()
    files = {r.id: r.filename for r in db.query(BankRecoStatement.id, BankRecoStatement.filename).filter(
        BankRecoStatement.id.in_({x.statement_id for x in page}))} if page else {}
    return {"total": int(total), "credits": _f(credits), "debits": _f(debits),
            "lines": [{"id": x.id, "date": x.line_date, "time": x.line_time or "", "narration": x.narration or "",
                       "reference": x.reference or "", "debit": _f(x.debit), "credit": _f(x.credit),
                       "balance": _f(x.balance), "upload_id": x.statement_id, "file": files.get(x.statement_id, "")}
                      for x in page]}


def delete_upload(db: Session, upload_id: int) -> int | None:
    """Forget an upload and the lines it still holds. -> its bank id (None when there is no such upload)."""
    rec = db.query(BankRecoStatement).filter(BankRecoStatement.id == upload_id).first()
    if rec is None:
        return None
    bank_id = rec.bank_id
    db.query(L).filter(L.statement_id == upload_id).delete(synchronize_session=False)
    db.delete(rec)
    db.commit()
    return bank_id


# ---- reading back ---------------------------------------------------------------------------------------------
def _range(q, cutoff, from_date):
    if from_date is not None:
        q = q.filter(L.line_date >= from_date)
    if cutoff is not None:
        q = q.filter(L.line_date <= cutoff)
    return q


def load(db: Session, bank_id: int, layout: str | None, cutoff: dt.date | None = None, from_date: dt.date | None = None
         ) -> stm.Statement | None:
    """The bank's stored lines from ``from_date`` to ``cutoff`` as one statement: the opening is the first line's
    balance before it, the closing the last line's balance. None when the bank has no stored line in the period."""
    rows = _ordered(_range(db.query(L).filter(L.bank_id == bank_id), cutoff, from_date)).all()
    if not rows:
        return None
    last_up = db.query(BankRecoStatement).filter(BankRecoStatement.bank_id == bank_id).order_by(
        BankRecoStatement.id.desc()).first()
    st = stm.Statement(layout or (last_up.layout if last_up else stm.GENERIC),
                       account_number=(last_up.account_number if last_up else "") or "")
    prev = None
    breaks: list[tuple[dt.date, dt.date, float]] = []
    for i, r in enumerate(rows, start=1):
        line = stm.Line(no=i, date=r.line_date, narration=r.narration or "", reference=r.reference or "",
                        debit=float(r.debit), credit=float(r.credit), balance=_f(r.balance), time=r.line_time or "")
        st.lines.append(line)
        if prev is not None and prev.balance is not None and line.balance is not None:
            gap = round(line.balance - (prev.balance + line.net), 2)
            if abs(gap) > stm.TOLERANCE:
                breaks.append((prev.date, line.date, gap))
        prev = line
    first, final = st.lines[0], st.lines[-1]
    st.first_date, st.last_date = first.date, final.date
    st.opening = round(first.balance - first.net, 2) if first.balance is not None else None
    st.closing = final.balance
    if st.opening is not None and st.closing is not None:
        st.proof_difference = round(st.opening + sum(x.net for x in st.lines) - st.closing, 2)
    for a, b, gap in breaks[:MAX_GAPS_LISTED]:
        st.warnings.append(f"Lines may be missing between {a:%d-%b-%Y} and {b:%d-%b-%Y}: the running balance is off by "
                           f"{gap:,.2f}. Upload the statement of those days.")
    if len(breaks) > MAX_GAPS_LISTED:
        st.warnings.append(f"{len(breaks) - MAX_GAPS_LISTED} more place(s) where lines may be missing.")
    return st


def coverage(db: Session, bank_ids: list[int] | None = None, cutoff: dt.date | None = None,
             from_date: dt.date | None = None) -> dict[int, dict]:
    """What is stored for each bank (in the period when given): dates, lines, closing balance, places where lines are
    missing. Computed in the database, so it stays quick with years of lines."""
    base = _range(db.query(L), cutoff, from_date)
    if bank_ids is not None:
        base = base.filter(L.bank_id.in_(bank_ids))
    agg = base.with_entities(L.bank_id, func.min(L.line_date), func.max(L.line_date), func.count(L.id),
                             func.count(func.distinct(L.statement_id)), func.sum(L.credit), func.sum(L.debit)
                             ).group_by(L.bank_id).all()
    out: dict[int, dict] = {}
    for bank_id, first, last, n, ups, cr, dr in agg:
        out[bank_id] = {"first": first, "last": last, "lines": n, "uploads": ups, "credits": _f(cr), "debits": _f(dr),
                        "closing": None, "opening": None, "gaps": [], "gap_count": 0}
    if not out:
        return out
    # the running-balance check: each line against the one before it
    sub = _range(db.query(
        L.bank_id.label("bank_id"), L.line_date.label("d"), L.balance.label("bal"),
        (L.credit - L.debit).label("net"),
        func.lag(L.balance).over(partition_by=L.bank_id, order_by=(L.line_date, L.day_seq, L.id)).label("pb"),
        func.lag(L.line_date).over(partition_by=L.bank_id, order_by=(L.line_date, L.day_seq, L.id)).label("pd"),
    ).filter(L.bank_id.in_(list(out))), cutoff, from_date).subquery()
    gap_expr = sub.c.bal - (sub.c.pb + sub.c.net)
    bad = db.query(sub.c.bank_id, sub.c.pd, sub.c.d, gap_expr).filter(
        sub.c.pb.isnot(None), sub.c.bal.isnot(None), func.abs(gap_expr) > stm.TOLERANCE).order_by(sub.c.bank_id, sub.c.d).all()
    for bank_id, a, b, gap in bad:
        a = a if isinstance(a, dt.date) else dt.date.fromisoformat(str(a)[:10])  # sqlite hands back text for lag()
        b = b if isinstance(b, dt.date) else dt.date.fromisoformat(str(b)[:10])
        o = out[bank_id]
        o["gap_count"] += 1
        if len(o["gaps"]) < MAX_GAPS_LISTED:
            o["gaps"].append({"from": a, "to": b, "difference": round(float(gap), 2)})
    for bank_id, o in out.items():  # the closing balance: that of the last line of the period
        q = _ordered(_range(db.query(L).filter(L.bank_id == bank_id), cutoff, from_date))
        last = q.order_by(None).order_by(L.line_date.desc(), L.day_seq.desc(), L.id.desc()).first()
        o["closing"] = _f(last.balance) if last is not None else None
        first = q.first()
        o["opening"] = round(float(first.balance) - float(first.credit - first.debit), 2) if first and first.balance is not None else None
    return out
