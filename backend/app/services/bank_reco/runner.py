"""The RDC Bank Reco Application run over one or many banks.

For each chosen bank (company-wide = every active bank, or the ones picked, or just one):

  1. its own bank statement (when one was uploaded) is read and checked (opening + credits - debits = closing) and cut
     at the cut-off date; its closing balance is the "Balance as per Bank Statement";
  2. the ERP side is read with the same rules as the single-account run (engine.gather) and, with a statement, the
     statement lines are matched to the ERP entries (matcher.py);
  3. when every bank is done, each bank's workbook is written with the Dashboard first (every bank of the run), then
     its Bank summary, the ERP sheets and the statement sheets; the stand-alone Dashboard workbook is written too.

A bank with no uploaded statement still gets its ERP sheets and Dashboard row (Balance as per ERP, the entries not
cleared by the bank), but no Receipts / Payments in Bank, no Balance as per Bank Statement and no Control total: those
need the statement. A bank that is not linked to an ERP account (e.g. Razorpay) is on the Dashboard with its statement
closing only.
"""

from __future__ import annotations

import datetime as dt
import re
import threading
import uuid
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.jobs import JobCancelled, JobUserError
from app.services.bank_reco import analysis as analysis_mod, banks as banks_mod, dashboard as dashboard_mod
from app.services.bank_reco import engine, matcher as m, statements as stm
from app.services.bank_reco.rules import num


# banks read from the ERP at the same time (each runs its own queries side by side as well: about 13 connections a bank)
BANKS_AT_ONCE = 3


class _Either:
    """Set when either event is: the job's cancel, or a run-wide stop (another bank failed unexpectedly)."""

    def __init__(self, *events):
        self.events = [e for e in events if e is not None]

    def is_set(self) -> bool:
        return any(e.is_set() for e in self.events)


def _stamp(d: dt.date) -> str:
    return f"{d:%d-%b-%Y}"


def _file_part(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._ -]+", "_", text).strip() or "bank"


def statement_summary(st: stm.Statement, name: str) -> dict:
    return {"file": name, "layout": stm.LAYOUTS.get(st.layout, st.layout), "account_number": st.account_number,
            "first": st.first_date, "last": st.last_date, "opening": st.opening, "closing": st.closing,
            "credits": st.total_credits, "debits": st.total_debits, "proves": st.proves,
            "proof_difference": st.proof_difference, "lines": len(st.lines), "warnings": list(st.warnings)}


def precheck(path, layout: str | None, cutoff: dt.date | None = None) -> dict:
    """What the page shows right after a statement is chosen: the parsed totals and whether it proves out."""
    st = stm.read_statement(path, layout)
    out = statement_summary(st, Path(path).name)
    if cutoff is not None and st.lines:
        cut = st.until(cutoff)
        out["at_cutoff"] = {"closing": cut.closing, "lines": len(cut.lines), "last": cut.last_date,
                            "proves": cut.proves}
    return out


def _digits(text) -> str:
    return re.sub(r"\D", "", str(text or ""))


def _check_account(st: stm.Statement, erp_num: str) -> str | None:
    a, b = _digits(st.account_number), _digits(erp_num)
    if a and b and not (a.endswith(b) or b.endswith(a) or a[-6:] == b[-6:]):
        return (f"The statement is of account {st.account_number}, the ERP bank account is {erp_num}: "
                "check that this is the right bank's statement.")
    return None


def _buckets(open_items: list[m.ErpItem]) -> list[tuple[str, int, float]]:
    out = []
    pay = [x for x in open_items if x.kind == m.PAYMENT or (x.kind == m.TRANSFER and x.amount < 0)]
    rec = [x for x in open_items if x.kind == m.RECEIPT or (x.kind == m.TRANSFER and x.amount > 0)]
    if pay:
        out.append(("Payments / outgoing transfers open in the ERP (Chq Issued but not clear)", len(pay),
                    round(sum(-x.amount for x in pay), 2)))
    if rec:
        out.append(("Receipts / incoming transfers open in the ERP (Receipts Remitted)", len(rec),
                    round(sum(x.amount for x in rec), 2)))
    return out


def run_banks(cfg, banks: list[dict], statements: dict[int, dict], cutoff: dt.date, out_dir: Path, *,
              from_date: dt.date | None = None, progress_cb=None, cancel_event=None, timings_path: Path | None = None
              ) -> dict:
    """banks: [{id, name, gl_code, erp_account, layout, manual_closing?}] in Dashboard order (manual_closing: the closing
    balance of the bank typed in, used only for a bank that has no statement for the period); statements: bank id -> {path, name} (a
    file to read) or {statement, name} (a stm.Statement already read, e.g. the bank's stored lines).
    -> {files, banks, dashboard...}; each bank's problems are in its own row, they do not stop the others."""
    if from_date is not None and from_date > cutoff:
        raise JobUserError("The from date cannot be after the cut-off date.")
    if not banks:
        raise JobUserError("Choose at least one bank.")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cut_dt = dt.datetime(cutoff.year, cutoff.month, cutoff.day)
    from_dt = None if from_date is None else dt.datetime(from_date.year, from_date.month, from_date.day)

    def report(frac, text):
        if progress_cb is not None:
            progress_cb(min(frac, 0.99), text)

    # 1. the statements
    infos: dict[int, dict] = {}
    stmts: dict[int, stm.Statement] = {}
    for b in banks:
        info = {"id": b["id"], "name": b["name"], "gl_code": b.get("gl_code") or "", "as_of": cutoff,
                "erp_account": b.get("erp_account") or "", "figures": None, "note": "", "warnings": [],
                "statement": None, "control": None, "matching": None, "unmatched": None, "workbook": None,
                "status": ""}
        infos[b["id"]] = info
        up = statements.get(b["id"])
        if not up:
            continue
        if b.get("manual_closing") is not None:
            info["warnings"].append("A closing balance was typed in, but this bank has a statement: the statement's closing "
                                    "balance is used.")
        if up.get("statement") is not None:  # the bank's stored lines (statement_store.load)
            st = up["statement"]
        else:
            try:
                st = stm.read_statement(up["path"], b.get("layout"))
            except (JobUserError, ValueError, OSError) as exc:
                info["warnings"].append(f"The bank statement '{up.get('name')}' could not be read: {exc}")
                continue
        up = {**up, "name": up.get("name") or (Path(up["path"]).name if up.get("path") else "stored statement lines")}
        info["statement_all"] = statement_summary(st, up["name"])
        cut = st.until(cutoff)
        if cut.lines and cut.last_date < cutoff:
            cut.warnings.append(f"The statement ends on {_stamp(cut.last_date)}, before the cut-off date "
                                f"{_stamp(cutoff)}: its closing balance is that of {_stamp(cut.last_date)}.")
        if not cut.proves:
            cut.warnings.append(f"The statement does not prove out: opening + credits - debits differs from the closing "
                                f"balance by {cut.proof_difference:,.2f}. Some lines may be missing from the file.")
        stmts[b["id"]] = cut
        info["statement"] = statement_summary(cut, up["name"])
        info["warnings"].extend(cut.warnings)

    # 2. the ERP side, bank by bank
    stop = threading.Event()
    erp = engine.Erp(cfg, stop, cancel_event)
    gathered: dict[int, dict] = {}
    details: dict[str, dict] = {}  # bank id -> the open items behind its Dashboard figures (company workbook)
    try:
        report(0.02, "Looking up the ERP bank accounts...")
        conn = erp.connect()
        try:
            erp_rows = banks_mod.erp_bank_rows(erp.fetch(conn, banks_mod.ERP_BANKS_SQL, {}, "the bank accounts"))
        finally:
            erp.release(conn)
        todo = []
        for b in banks:
            acct, problem = banks_mod.find_erp_account(b, erp_rows)
            info = infos[b["id"]]
            if acct is None:
                info["note"] = problem
                info["status"] = "Not linked to the ERP"
                st = stmts.get(b["id"])
                if st is not None:
                    info["status"] = "Statement only (not linked to the ERP)"
                continue
            info["erp_account"] = acct["num"]
            if not info["gl_code"]:
                info["gl_code"] = acct["gl_code"]
            todo.append((b, acct))
        outcome = _gather_all(cfg, erp, todo, stmts, cut_dt, from_dt, cancel_event, timings_path, report)
        for b, acct in todo:  # in the Dashboard's order, as before: the same warnings, rows and files
            info = infos[b["id"]]
            st = stmts.get(b["id"])
            g = outcome[b["id"]]
            if isinstance(g, JobUserError):
                info["note"] = str(g)
                info["status"] = "Failed"
                continue
            gathered[b["id"]] = g
            if st is None:  # no statement: nothing cleared by the bank, nothing in the bank not in the ERP
                items = analysis_mod.erp_items(g["kept"], g["data"], g["data"].get("je_recon", []))
                g["analysis"] = analysis_mod.analyse(stm.Statement(stm.GENERIC), items, g["head"]["gl"],
                                                          g["data"].get("register"))
                g["analysis"]["items"] = items
                f = g["analysis"]["figures"]
                f.update(bank_receipts=None, bank_payments=None, statement=None, control=None)
                info["status"] = "ERP side only (no bank statement uploaded)"
                typed = b.get("manual_closing")
                if typed is not None:  # the closing balance typed in stands for the statement's
                    f["statement"] = round(float(typed), 2)
                    f["control"] = round(f["statement"] - f["closing"], 2)
                    info["status"] = "ERP side with the closing balance typed in (no bank statement)"
                    info["manual_closing"] = f["statement"]
            else:
                info["status"] = "Reconciled with the statement"
                chk = _check_account(st, acct["num"])
                if chk:
                    info["warnings"].append(chk)
            an = g["analysis"]
            info["figures"] = an["figures"]
            details[str(b["id"])] = dashboard_mod.bank_details(an, st)
            info["unmatched"] = _buckets(an["open_items"])
            co = an.get("cleared_open") or {}
            if co.get("items"):
                info["warnings"].append(
                    f"{co['items']:,} item{'' if co['items'] == 1 else 's'} still open in the ERP "
                    f"{'is' if co['items'] == 1 else 'are'} already cleared in the bank statement (payments "
                    f"{co['payments']:,.2f}, receipts {co['receipts']:,.2f}). They stay in Chq Issued / Receipts "
                    f"Remitted as the ERP shows them and account for {co['net']:,.2f} of the Control total; reconcile "
                    "them in the ERP to clear it.")
            if st is None and info.get("manual_closing") is not None and abs(f["control"]) >= 0.005:
                info["warnings"].append(
                    f"Control total is {f['control']:,.2f}: the typed closing balance differs from the Closing Balance "
                    "worked out from the ERP (there is no statement to explain the difference).")
            if st is not None:
                info["control"] = an["match"].control
                info["matching"] = dict(Counter(t.how or t.tag for t in an["match"].tags.values()).most_common())
                if an["previous"]["credits"] or an["previous"]["debits"]:
                    info["warnings"].append(
                        f"Previous month's lines (20 lakh or more, early in the month) are not counted as differences: "
                        f"credits {an['previous']['credits']:,.2f}, debits {an['previous']['debits']:,.2f}.")
                if not info["control"]["ok"]:
                    info["warnings"].append("The control totals do not tie: see the Bank summary.")
                f2 = an["figures"]
                if f2["control"] is not None and abs(f2["control"]) >= 0.005:
                    info["warnings"].append(
                        f"Control total is {f2['control']:,.2f}: the ERP balance and the bank balance are not fully "
                        "explained by the entries above (the check proves transactions agree, not that the ERP ledger "
                        "equals the bank balance).")
        # statement-only banks (not linked to the ERP) show the statement's closing on the Dashboard
        for b in banks:
            info = infos[b["id"]]
            if info["figures"] is None and stmts.get(b["id"]) is not None:
                info["statement_closing"] = stmts[b["id"]].closing
            elif info["figures"] is None and b.get("manual_closing") is not None:
                info["statement_closing"] = round(float(b["manual_closing"]), 2)

        # 3. the workbooks: every one carries the Dashboard of the whole run
        rows = [infos[b["id"]] for b in banks]
        for r in rows:
            if r["figures"] is None and not r["note"]:
                r["note"] = "; ".join(r["warnings"][:1])
        files: list[dict] = []
        wrote = 0
        for k, b in enumerate(banks):
            g = gathered.get(b["id"])
            if g is None:
                continue
            report(0.9 + 0.08 * wrote / max(len(gathered), 1), f"Writing the workbook of {b['name']}...")
            info = infos[b["id"]]
            name = f"RDC Bank Reco - {_file_part(b['name'])} - cut-off {_stamp(cutoff)}.xlsx"
            res = engine.finish(g, out_dir, info.get("manual_closing"), dashboard_rows=rows, bank_info=info,
                                file_stem=_file_part(b["name"]).replace(" ", "_"))
            info["workbook"] = name
            files.append({"name": name, "path": res["output_path"], "kind": "bank", "bank": b["name"],
                          "bank_id": b["id"]})
            wrote += 1
            erp.check()
        dpath = out_dir / f"{uuid.uuid4().hex[:10]}_dashboard.xlsx"
        dname = f"RDC Bank Reco Dashboard - cut-off {_stamp(cutoff)}.xlsx"
        dashboard_mod.write_dashboard_file(dpath, rows, cutoff)
        files.append({"name": dname, "path": str(dpath), "kind": "dashboard", "bank": ""})
        report(0.985, "Writing the company-wide reconciliation...")
        cpath = out_dir / f"{uuid.uuid4().hex[:10]}_company.xlsx"
        cname = company_filename(cutoff, len(banks))
        dashboard_mod.write_company_file(cpath, rows, cutoff, details)
        files.append({"name": cname, "path": str(cpath), "kind": "company", "bank": ""})
    finally:
        erp.close()

    main = None
    if len([f for f in files if f["kind"] == "bank"]) == 1:
        main = next(f for f in files if f["kind"] == "bank")
    else:
        zname = f"RDC Bank Reco - {len(banks)} banks - cut-off {_stamp(cutoff)}.zip"
        zpath = out_dir / f"{uuid.uuid4().hex[:10]}_all.zip"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                z.write(f["path"], f["name"])
        main = {"name": zname, "path": str(zpath), "kind": "zip", "bank": ""}
        files.append(main)
    report(1.0, "Reports ready")
    return {"output_path": main["path"], "download_filename": main["name"], "files": files,
            "dashboard_filename": dname, "company_filename": cname, "details": details, "cutoff": cutoff.isoformat(),
            "from_date": from_date.isoformat() if from_date else None,
            "banks": [_json_bank(r) for r in rows]}


def _gather_all(cfg, erp, todo: list, stmts: dict, cut_dt: dt.datetime, from_dt, cancel_event, timings_path,
                report) -> dict:
    """engine.gather for every bank, BANKS_AT_ONCE at a time, each on its own ERP connections (a bank that fails
    does not stop the others; a cancel stops them all). The latest ERP event up to the cut-off date is read once
    for the whole run, while the banks' other queries already run. -> bank id -> gathered dict, or the JobUserError
    that bank failed with."""
    n = len(todo)
    if not n:
        return {}
    abort = threading.Event()
    either = _Either(cancel_event, abort)
    lock = threading.Lock()
    done_frac = {b["id"]: 0.0 for b, _ in todo}
    phase = {}
    finished = [0]

    shown = threading.Lock()  # one progress update at a time

    def show():
        with lock:
            frac = sum(done_frac.values()) / n
            running = [f"{name}: {text}" for name, text in phase.values()]
            head = f"{finished[0]} of {n} banks done"
        with shown:
            report(0.05 + 0.85 * frac, head + (" - " + " | ".join(running) if running else ""))

    last_erp = engine.Erp(cfg, threading.Event(), either)
    helper = ThreadPoolExecutor(1, thread_name_prefix="bank-reco-last-event")
    last_event = helper.submit(engine.read_last_event, last_erp, cut_dt)

    def one(b, acct):
        bank_erp = engine.Erp(cfg, threading.Event(), either)
        st = stmts.get(b["id"])

        def cb(frac, text, bid=b["id"], name=b["name"]):
            with lock:
                done_frac[bid] = frac
                phase[bid] = (name, text)
            show()

        prog = engine.Progress(cb, bank_erp.stop, timings_path, extra=("je_recon",))
        prog.begin()
        ok = False
        try:
            g = engine.gather(bank_erp, prog, acct["num"], cut_dt, from_dt, statement=st, account_row=acct,
                              last_event=last_event)
            ok = True
            return g
        except JobUserError as exc:
            return exc
        finally:
            prog.close(save=ok)
            bank_erp.close()
            with lock:
                done_frac[b["id"]] = 1.0
                phase.pop(b["id"], None)
                finished[0] += 1
            show()

    out: dict = {}
    pool = ThreadPoolExecutor(min(BANKS_AT_ONCE, n), thread_name_prefix="bank-reco-bank")
    try:
        futures = [(b, pool.submit(one, b, acct)) for b, acct in todo]
        for b, f in futures:
            out[b["id"]] = f.result()  # a cancel (JobCancelled) or an unexpected error stops the run
            erp.check()
    except BaseException:
        abort.set()
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
        abort.set()  # nothing waits for the latest event any more
        helper.shutdown(wait=True, cancel_futures=True)
        last_erp.close()
    return out


def company_filename(cutoff: dt.date, banks: int) -> str:
    return f"RDC Bank Reco - Company-wide - {banks} bank{'s' if banks != 1 else ''} - cut-off {_stamp(cutoff)}.xlsx"


def _json_bank(r: dict) -> dict:
    """The page's row of a bank: JSON-safe (dates as text)."""
    def iso(v):
        return v.isoformat() if isinstance(v, (dt.date, dt.datetime)) else v

    st = r.get("statement")
    return {"id": r["id"], "name": r["name"], "gl_code": r["gl_code"], "erp_account": r["erp_account"],
            "status": r["status"], "note": r["note"], "warnings": r["warnings"], "figures": r["figures"],
            "statement_closing": r.get("statement_closing"), "manual_closing": r.get("manual_closing"),
            "workbook": r["workbook"],
            "statement": None if st is None else {k: iso(v) for k, v in st.items() if k != "warnings"},
            "control": r["control"], "unmatched": r["unmatched"], "matching": r["matching"]}
