"""RDC Bank Reco Application: the ERP run (port of manish-sir-reco's reco.py).

ERP side of one bank account: ``gather`` reads and applies the rules (and matches the bank statement when there is
one), ``finish`` writes the workbook (see workbook.py). runner.py runs it over many banks.

Speed (the script took about 11 minutes, almost all of it the ERP report's payments SQL):
  * the payments SQL is replaced by one that returns the same rows in seconds (sql.fast_payments);
  * the eight report queries run side by side, each on its own ERP connection (threads: the
    work is in the database, so processes would add nothing but start-up time);
  * the payments' status on the cut-off date is read as soon as the payments are in, in
    parallel batches of 900, while the other queries are still running;
  * rows come in large batches (arraysize 5000) instead of the driver's 100;
  * the workbook is written with xlsxwriter.

Progress: no query can report its own progress, so the bar fills by the time each step took
on the last run (kept in a small JSON file); the estimate gets better with every run.
Cancel: every open ERP connection is told to stop at once (``conn.cancel()``).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
import time
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from pathlib import Path

import oracledb

from app.jobs import JobCancelled, JobUserError
from app.services.bank_reco import analysis as analysis_mod, dashboard as dashboard_mod, rules, sql as q, workbook
from app.services.unapplied_receipts import processor

logger = logging.getLogger(__name__)

ARRAYSIZE = 5000
STATUS_BATCH = 900
STATUS_THREADS = 3

# step -> (label, seconds expected until there is a run to learn from)
STEPS = {
    "setup": ("looking up the bank account and period", 4),
    q.AP_ID: ("payments", 40),
    "pay_extra": ("payments after cut-off", 25),
    rules.REC: ("receipts", 45),
    q.JE_ID: ("journal entries", 10),
    "je_info": ("journal details", 25),
    q.ERR_ID: ("error lines", 20),
    "recon_pay": ("reconciled payments", 5),
    "cleared_rec": ("cleared receipts", 5),
    "register": ("bank transfer register", 5),
    "je_recon": ("reconciled journals", 8),
    "status_payments": ("payment status on the cut-off date", 6),
    "rules": ("applying the rules", 2),
    "workbook": ("writing the workbook", 3),
}
PARALLEL = [q.AP_ID, "pay_extra", rules.REC, q.JE_ID, "je_info", q.ERR_ID, "recon_pay", "cleared_rec", "register"]


_TIMINGS_LOCK = threading.Lock()


# ---- progress --------------------------------------------------------------------------------------------------
class Progress:
    """Time-based progress: done = elapsed / (elapsed + expected time left). A ticker thread
    reports it every second; a cancel seen there (JobCancelled) stops the run."""

    def __init__(self, progress_cb, stop: threading.Event, timings_path: Path | None, extra: tuple = ()):
        self.cb, self.stop, self.path = progress_cb, stop, timings_path
        self.parallel = PARALLEL + [x for x in extra if x not in PARALLEL]  # a statement adds the reconciled journals
        self.lock = threading.Lock()
        self.started: dict[str, float] = {}
        self.took: dict[str, float] = {}
        self.t0 = time.monotonic()
        self.best = 0.0
        last = {}
        if timings_path is not None:
            try:
                last = json.loads(timings_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                last = {}
        self.est = {k: max(1.0, float(last.get(k, s))) for k, (_label, s) in STEPS.items()}
        self.done_evt = threading.Event()
        self.ticker = None

    def begin(self):
        if self.cb is not None:
            self.ticker = threading.Thread(target=self._tick, daemon=True, name="bank-reco-progress")
            self.ticker.start()

    def start(self, step):
        with self.lock:
            self.started.setdefault(step, time.monotonic())

    def finish(self, step):
        with self.lock:
            if step not in self.took:
                self.took[step] = round(time.monotonic() - self.started.get(step, time.monotonic()), 1)

    def _left(self, step, now):
        if step in self.took:
            return 0.0
        est = self.est[step]
        if step in self.started:
            return max(est - (now - self.started[step]), 1.0, 0.1 * est)
        return est

    def remaining(self, now=None) -> float:
        now = time.monotonic() if now is None else now
        with self.lock:
            par = max(self._left(s, now) for s in self.parallel)
            chain = max(self._left(q.AP_ID, now), self._left("pay_extra", now)) + self._left("status_payments", now)
            return (self._left("setup", now) + max(par, chain)
                    + self._left("rules", now) + self._left("workbook", now))

    def snapshot(self):
        now = time.monotonic()
        elapsed = now - self.t0
        left = self.remaining(now)
        frac = min(0.99, elapsed / max(elapsed + left, 0.001))
        self.best = max(self.best, frac)
        with self.lock:
            running = [s for s in self.started if s not in self.took]
        if not running:
            phase = "Starting..."
        elif running == ["setup"]:
            phase = "Looking up the bank account and period..."
        elif set(running) & set(self.parallel + ["status_payments"]):
            names = ", ".join(f"{STEPS[s][0]} {_clock(now - self.started[s])}" for s in running)
            done = sum(1 for s in self.parallel + ["status_payments"] if s in self.took)
            phase = f"Reading the ERP side by side ({done} of {len(self.parallel) + 1} done) - running: {names}"
        else:
            phase = STEPS[running[-1]][0].capitalize() + "..."
        return self.best, f"{phase} - about {_clock(left)} left"

    def report(self, frac=None, phase=None):
        if self.cb is None:
            return
        f, p = self.snapshot()
        try:
            self.cb(f if frac is None else frac, p if phase is None else phase)
        except JobCancelled:
            self.stop.set()

    def _tick(self):
        while not self.done_evt.wait(1.0):
            if self.stop.is_set():
                return
            try:
                self.report()
            except Exception:  # a hiccup writing the progress must not stop the run
                logger.exception("bank reco progress update failed")

    def close(self, save=True):
        self.done_evt.set()
        if self.ticker is not None:
            self.ticker.join(timeout=5)
        if save and self.path is not None and self.took:
            with _TIMINGS_LOCK:  # several banks of a run finish side by side
                self._save()

    def _save(self):
        try:
            last = {}
            try:
                last = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            self.path.write_text(json.dumps({**last, **self.took}, indent=1), encoding="utf-8")
        except OSError:
            pass


def _clock(sec) -> str:
    sec = int(max(0, sec))
    return f"{sec // 60}:{sec % 60:02d}"


# ---- ERP access ------------------------------------------------------------------------------------------------
class Erp:
    """Connections of one run; all of them are told to stop when the run is cancelled."""

    def __init__(self, cfg, stop: threading.Event, cancel_event=None):
        self.cfg, self.stop, self.cancel_event = cfg, stop, cancel_event
        self.lock = threading.Lock()
        self.conns: list = []
        self.closed = threading.Event()
        processor._init_oracle_client(cfg.instant_client_dir)
        self.watcher = threading.Thread(target=self._watch, daemon=True, name="bank-reco-cancel")
        self.watcher.start()

    def _watch(self):
        told = set()
        while not self.closed.wait(0.25):
            if self.cancel_event is not None and self.cancel_event.is_set():
                self.stop.set()
            if self.stop.is_set():
                # keeps looking until the run is closed: a connection opened just as the cancel came is stopped too
                with self.lock:
                    conns = [c for c in self.conns if id(c) not in told]
                for c in conns:
                    told.add(id(c))
                    try:
                        c.cancel()
                    except Exception:
                        pass

    def check(self):
        if self.stop.is_set() or (self.cancel_event is not None and self.cancel_event.is_set()):
            self.stop.set()
            raise JobCancelled("Cancelled")

    def connect(self):
        self.check()
        conn = processor._connect_oracle(self.cfg)
        with self.lock:
            self.conns.append(conn)
        cur = conn.cursor()
        cur.execute("alter session set current_schema=APPS")
        cur.close()
        return conn

    def release(self, conn):
        with self.lock:
            if conn in self.conns:
                self.conns.remove(conn)
        try:
            conn.close()
        except Exception:
            pass

    def fetch(self, conn, sql_text, binds, what="the ERP") -> list[dict]:
        self.check()
        cur = conn.cursor()
        cur.arraysize = ARRAYSIZE
        cur.prefetchrows = ARRAYSIZE + 1
        try:
            cur.execute(sql_text, binds)
            cols = [d[0] for d in cur.description]
            rows = []
            while True:
                batch = cur.fetchmany()
                if not batch:
                    break
                rows.extend(dict(zip(cols, r)) for r in batch)
                self.check()
            return rows
        except oracledb.Error as exc:
            self.check()  # a cancelled query fails with ORA-01013: that is the cancel, not an error
            raise JobUserError(f"The ERP returned an error while reading {what}: {str(exc).splitlines()[0]}") from exc
        finally:
            try:
                cur.close()
            except Exception:
                pass

    def close(self):
        self.closed.set()
        with self.lock:
            conns, self.conns = list(self.conns), []
        for c in conns:
            try:
                c.close()
            except Exception:
                pass


def list_accounts(cfg) -> list[dict]:
    """Bank accounts for the suggestions on the page: number, name, bank, currency, closed or not."""
    erp = Erp(cfg, threading.Event())
    try:
        conn = erp.connect()
        rows = erp.fetch(conn, q.ACCOUNTS_SQL, {}, "the bank accounts")
    finally:
        erp.close()
    today = dt.datetime.now()
    return [{"num": r["BANK_ACCOUNT_NUM"], "name": r["BANK_ACCOUNT_NAME"] or "", "bank": r["BANK_NAME"] or "",
             "currency": r["CURRENCY_CODE"] or "",
             "closed": bool(r["END_DATE"] and r["END_DATE"] < today)}
            for r in rows if r["BANK_ACCOUNT_NUM"]]


# ---- the run ---------------------------------------------------------------------------------------------------
def _prepare(view: str, sql_text: str, binds: dict) -> tuple[str, dict]:
    """The statement as the read-only login can run it, with only the binds it uses."""
    sql_text = q.unsecure(sql_text, view)
    return sql_text, q.used_binds(sql_text, binds)


def safe_name(account: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", account)


def output_filename(account_num: str, as_of, from_date=None) -> str:
    if from_date is not None:
        return (f"RDC GL Reconciliation - {safe_name(account_num)} - from {from_date:%d-%b-%Y} "
                f"to cut-off {as_of:%d-%b-%Y}.xlsx")
    return f"RDC GL Reconciliation - {safe_name(account_num)} - cut-off {as_of:%d-%b-%Y}.xlsx"


def read_last_event(erp: Erp, cutoff: dt.datetime):
    """The latest accounting event in the ERP up to the cut-off date (part 2 of the payments SQL): the same number for
    every bank account, so a run of many banks reads it once (sql.LAST_EVENT_SQL)."""
    conn = erp.connect()
    try:
        rows = erp.fetch(conn, q.unsecure(q.LAST_EVENT_SQL, ""), {"C_AS_OF_DATE": cutoff}, "the latest ERP event")
    finally:
        erp.release(conn)
    return rows[0]["ACCOUNTING_EVENT_ID"] if rows else None


def gather(erp: Erp, prog: Progress, account: str, cutoff: dt.datetime, from_date: dt.datetime | None = None,
           statement=None, account_row: dict | None = None, last_event=None) -> dict:
    """Everything read from the ERP for one bank account, with the rules applied. With a ``statement`` (bank statement
    lines, see statements.py) the reconciled items of the statement's window are read too and the statement is matched.
    ``account_row`` is the ERP bank account when already known (its number is then not looked up again).
    ``last_event``: a Future of read_last_event(cutoff) shared by the banks of a run; only the payments statement
    waits for it (without it, the payments statement works the number out itself, as it always did)."""
    t_start = time.monotonic()
    captured = q.captured()
    prog.start("setup")
    conn = erp.connect()
    try:
        found = erp.fetch(conn, q.BANK_SQL, {"P_ACCOUNT": account if account_row is None else account_row["num"]},
                          "the bank account")
        if not found:
            raise JobUserError(f"Bank account '{account}' was not found in the ERP. Pick one from the suggestions.")
        if len(found) > 1:
            raise JobUserError(f"Bank account '{account}' matches {len(found)} accounts in the ERP: "
                               + ", ".join(f"{r['BANK_ACCOUNT_NUM']} ({r['BANK_ACCOUNT_NAME']})" for r in found))
        bank_id, org = found[0]["BANK_ACCOUNT_ID"], found[0]["ORG_ID"]
        le = erp.fetch(conn, q.LEGAL_ENTITY_SQL, {"o": org}, "the legal entity")[0]["LE"] or -1
        view = q.recon_view(org, le)

        def setup(sql_text, binds, what):
            return erp.fetch(conn, *_prepare(view, sql_text, binds), what)

        per = setup(q.PERIOD_FOR_DATE_SQL, {"P_ORG_ID": org, "P_CUTOFF_DATE": cutoff}, "the period")
        if len(per) != 1:
            raise JobUserError(f"No single GL period was found for {cutoff:%d-%b-%Y}.")
        period = per[0]["PERIOD_NAME"]
        setup(captured[q.FLAGS_ID], {}, "the setup")
        ledger = setup(captured[q.LEDGER_ID], {"b1": period}, "the ledger")
        if len(ledger) != 1:
            raise JobUserError(f"Period '{period}' was not found in the ERP's cash management setup.")
        sob, gl_curr, _coa, _all, period_end, cb_begin = ledger[0].values()
        as_of = cutoff
        bank_rows = setup(captured[q.BANK_ID], {"b1": bank_id}, "the bank account setup")
        if not bank_rows:
            raise JobUserError(f"Bank account '{account}' has no setup the report can use (bank, branch, cash account).")
        branch, bank_name, acct_name, acct_num, bank_curr, asset_ccid = list(bank_rows[0].values())[:6]
        # The ERP report's lower limit on every line is the cash book begin date. A from date raises it (never lowers
        # it: nothing before the cash book began exists to list).
        low = cb_begin if from_date is None or cb_begin is None or from_date <= cb_begin else from_date
        binds = {"P_BANK_ACCOUNT_ID": bank_id, "C_AS_OF_DATE": as_of, "C_CASHBOOK_BEGIN_DATE": low,
                 "C_ASSET_CC_ID": asset_ccid, "C_BANK_CURR_DSP": bank_curr, "C_GL_CURRENCY_CODE": gl_curr,
                 "C_SET_OF_BOOKS_ID": sob, "P_PERIOD_NAME": period}
        start = setup(q.PERIOD_SQL, binds, "the period dates")[0]["START_DATE"]
        # the reconciled-payments / cleared-receipts sheets list statements from the period start, or the from date
        binds["P_PERIOD_START"] = start if from_date is None else from_date
        if statement is not None and statement.lines:
            # the statement's lines can start before the period: what the ERP reconciled to them is read from there
            first = dt.datetime.combine(statement.first_date, dt.time())
            binds["P_PERIOD_START"] = min(binds["P_PERIOD_START"], first)
            binds["P_WINDOW_START"] = first - dt.timedelta(days=5)
        account_code = setup(q.ACCOUNT_SQL, binds, "the GL account")
        # at period end the balance is in GL_BALANCES; before it, add the posted lines up to the cut-off date
        gl_sql = q.GL_BALANCE_SQL if as_of >= period_end else q.GL_BALANCE_TO_DATE_SQL
        gl_bal = setup(gl_sql, binds, "the GL balance")
    finally:
        erp.release(conn)
    prog.finish("setup")
    head = dict(period=period, start=start, from_date=from_date, as_of=as_of, period_end=period_end, bank_id=bank_id, bank=bank_name,
                branch=branch, name=acct_name, num=acct_num, curr=bank_curr,
                account=account_code[0]["CONCATENATED_SEGMENTS"] if account_code else asset_ccid,
                gl=rules.num(gl_bal[0]["GL_CASH_BALANCE"]))

    # every statement is prepared here; then they all run side by side
    jobs = {key: _prepare(view, sql_text, binds) for key, sql_text in (
        (q.AP_ID, q.fast_payments(captured[q.AP_ID])),      # ERP report SQL: unreconciled payments
        ("pay_extra", q.PAY_EXTRA_SQL),                     # outstanding on the cut-off date, reconciled/voided later
        (rules.REC, q.RECEIPTS_SQL),                        # remitted, not reconciled on the cut-off date
        (q.JE_ID, captured[q.JE_ID]),                       # ERP report SQL: unreconciled journal entries
        ("je_info", q.JE_INFO_SQL),                         # journal id, reversal link, transfer status (rules 2, 3)
        (q.ERR_ID, captured[q.ERR_ID]),                     # ERP report SQL: lines marked as errors
        ("recon_pay", q.RECON_PAY_SQL),                     # rule 6
        ("cleared_rec", q.CLEARED_REC_SQL),                 # rule 6
        ("register", q.TRANSFER_REGISTER_SQL),              # the ERP's bank account transfers (who to whom, when, how much)
    )}
    if statement is not None and statement.lines:
        jobs["je_recon"] = _prepare(view, q.JE_RECONCILED_SQL, binds)  # what the ERP already reconciled (transfers)
    status_sql, status_binds = _prepare(view, q.PAY_STATUS_SQL, binds)

    def statement_of(key):
        if key == q.AP_ID and last_event is not None:
            value = last_event.result()
            erp.check()
            if value is not None:  # no event at all up to the cut-off: the statement as it always was
                return _prepare(view, q.fast_payments(captured[q.AP_ID], True), {**binds, "P_LAST_EVENT": value})
        return jobs[key]

    def one(key):
        prog.start(key)
        c = erp.connect()
        try:
            rows = erp.fetch(c, *statement_of(key), STEPS[key][0])
        finally:
            erp.release(c)
        prog.finish(key)
        return rows

    def status_batch(ids):
        c = erp.connect()
        try:
            return erp.fetch(c, status_sql.format(ids=", ".join(str(int(v)) for v in ids)), status_binds,
                             STEPS["status_payments"][0])
        finally:
            erp.release(c)

    data: dict = {}
    pool = ThreadPoolExecutor(len(jobs) + STATUS_THREADS, thread_name_prefix="bank-reco-erp")
    try:
        futures = {k: pool.submit(one, k) for k in jobs}
        # the payments' status starts as soon as both payment lists are in, while the rest still runs
        pay_futures = [futures[q.AP_ID], futures["pay_extra"]]
        while True:
            done, _ = wait(list(futures.values()), timeout=0.5, return_when=FIRST_EXCEPTION)
            for f in done:
                if f.exception() is not None:
                    raise f.exception()
            if all(f.done() for f in pay_futures):
                break
        extra = futures["pay_extra"].result()
        for r in extra:
            r["ADDED"] = True
        payments = futures[q.AP_ID].result() + extra
        ids = sorted({r["C_AP_ID"] for r in payments if r["C_AP_ID"] is not None})
        prog.start("status_payments")
        batches = [ids[i:i + STATUS_BATCH] for i in range(0, len(ids), STATUS_BATCH)]
        status_futures = []
        # at most STATUS_THREADS batches at a time, on top of the queries still running
        sem = threading.Semaphore(STATUS_THREADS)

        def gated(batch):
            with sem:
                return status_batch(batch)

        status_futures = [pool.submit(gated, b) for b in batches]
        everything = list(futures.values()) + status_futures
        while True:
            done, pending = wait(everything, timeout=0.5, return_when=FIRST_EXCEPTION)
            for f in done:
                if f.exception() is not None:
                    raise f.exception()
            if all(f.done() for f in status_futures):
                prog.finish("status_payments")
            if not pending:
                break
        data = {k: f.result() for k, f in futures.items()}
        status_rows = [r for f in status_futures for r in f.result()]
    except BaseException:
        erp.stop.set()  # tell the queries still running to stop
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    prog.finish("status_payments")
    erp.check()

    data[q.AP_ID] = payments
    data.pop("pay_extra")
    got = {r["CHECK_ID"]: r for r in status_rows}
    for r in data[q.AP_ID]:
        g = got.get(r["C_AP_ID"], {})
        r["ERP_STATUS_CODE"], r["ERP_STATUS"] = rules.pay_status_at(g.get("CUT_EVENT"))
        r["NOW_STATUS"] = g.get("STATUS")
    for r in data[rules.REC]:
        r["ERP_STATUS_CODE"], r["ERP_STATUS"] = r["CUT_STATUS_CODE"], r["CUT_STATUS"]
    for r in data[q.ERR_ID]:
        r["ERP_STATUS_CODE"], r["ERP_STATUS"] = "ERROR", "Error"
    je_info = {(r["NAME"], r["JE_LINE_NUM"], r["EFFECTIVE_DATE"]): r for r in data["je_info"]}
    data["register"] = rules.register_entries(data.get("register", []), bank_id)

    prog.start("rules")
    kept, removed = rules.apply_rules(data, je_info)
    prog.finish("rules")
    erp.check()

    je_reconciled = data.pop("je_recon", [])
    analysis = None
    if statement is not None:
        items = analysis_mod.erp_items(kept, data, je_reconciled)
        analysis = analysis_mod.analyse(statement, items, head["gl"], data["register"])
        analysis["items"] = items
    return {"head": head, "kept": kept, "data": data, "removed": removed, "from_date": from_date, "prog": prog,
            "statement": statement, "analysis": analysis, "t_start": t_start, "account": account}


def finish(g: dict, out_dir: Path, closing: float | None, *, dashboard_rows: list[dict] | None = None,
           bank_info: dict | None = None, file_stem: str | None = None) -> dict:
    """Write the workbook of a gathered bank. With a statement its closing balance is the closing balance, and the
    workbook gets the Dashboard (first sheet), the Bank summary and the statement sheets."""
    head, kept, data, removed, prog = g["head"], g["kept"], g["data"], g["removed"], g["prog"]
    from_date, statement, analysis = g["from_date"], g["statement"], g["analysis"]
    if statement is not None:
        closing = statement.closing
    if closing is None:  # no statement: nothing to compare the ERP balance with
        closing = head["gl"]
    prog.start("workbook")
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = output_filename(head["num"], head["as_of"], head["from_date"])
    path = out_dir / f"{time.time_ns()}_{file_stem or safe_name(head['num'])}.xlsx"
    front = back = None
    if dashboard_rows is not None:
        def front(wb):
            st = dashboard_mod.Styles(wb)
            dashboard_mod.write_dashboard(wb, st, dashboard_rows, head["as_of"], highlight=(bank_info or {}).get("name"))
            sources = {"lines": len(statement.lines) if statement is not None else 0,
                       "rows": {workbook.S_NEG: len(kept["negotiable"]), workbook.S_REC: len(kept["remitted"]),
                                workbook.S_JE: len(kept["journals"]), workbook.S_BT: len(kept["transfers"])}}
            dashboard_mod.write_bank_summary(wb, st, bank_info, sources)

        def back(wb):
            if statement is not None:
                dashboard_mod.write_statement_sheets(wb, dashboard_mod.Styles(wb), statement, analysis,
                                                     {it.key: it for it in analysis["items"]})
    totals = workbook.write(path, head, kept, data, closing, front=front, back=back)
    prog.finish("workbook")

    counts = {workbook.S_NEG: len(kept["negotiable"]), workbook.S_REC: len(kept["remitted"]),
              workbook.S_JE: len(kept["journals"]), workbook.S_BT: len(kept["transfers"]),
              workbook.S_RECON_P: len(data["recon_pay"]), workbook.S_CLEARED_R: len(data["cleared_rec"])}
    if kept["errors"]:
        counts[workbook.S_ERR] = len(kept["errors"])
    return {
        "output_path": str(path),
        "download_filename": filename,
        "account": head["num"], "account_name": head["name"], "bank": head["bank"], "branch": head["branch"],
        "gl_account": head["account"], "currency": head["curr"],
        "period": head["period"], "period_start": f"{head['start']:%Y-%m-%d}",
        "period_end": f"{head['period_end']:%Y-%m-%d}", "cutoff": f"{head['as_of']:%Y-%m-%d}",
        "from_date": None if from_date is None else f"{from_date:%Y-%m-%d}",
        "totals": totals,
        "removed": [{"rule": r, "what": w, "lines": n, "amount": a} for r, w, n, a in removed],
        "sheets": counts,
        "added_payments": sum(1 for x in kept["negotiable"] if x.get("ADDED")),
        "lone_reversals": kept["lone_reversals"],
        "rows_read": {STEPS[k][0]: len(v) for k, v in data.items() if k in STEPS},
        "seconds": round(time.monotonic() - g["t_start"], 1),
        "step_seconds": {STEPS[k][0]: v for k, v in prog.took.items()},
    }
