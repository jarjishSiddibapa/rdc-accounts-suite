"""RDC Bank Reco Application: the ERP run (port of manish-sir-reco's reco.py).

Inputs: bank account number, cut-off date, bank statement closing balance on that date.
Output: the reconciliation workbook (see workbook.py) and the totals shown on the page.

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
from app.services.bank_reco_v1 import rules, sql as q, workbook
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
    "status_payments": ("payment status on the cut-off date", 6),
    "rules": ("applying the rules", 2),
    "workbook": ("writing the workbook", 3),
}
PARALLEL = [q.AP_ID, "pay_extra", rules.REC, q.JE_ID, "je_info", q.ERR_ID, "recon_pay", "cleared_rec"]


# ---- progress --------------------------------------------------------------------------------------------------
class Progress:
    """Time-based progress: done = elapsed / (elapsed + expected time left). A ticker thread
    reports it every second; a cancel seen there (JobCancelled) stops the run."""

    def __init__(self, progress_cb, stop: threading.Event, timings_path: Path | None):
        self.cb, self.stop, self.path = progress_cb, stop, timings_path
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
            par = max(self._left(s, now) for s in PARALLEL)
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
        elif set(running) & set(PARALLEL + ["status_payments"]):
            names = ", ".join(f"{STEPS[s][0]} {_clock(now - self.started[s])}" for s in running)
            done = sum(1 for s in PARALLEL + ["status_payments"] if s in self.took)
            phase = f"Reading the ERP side by side ({done} of {len(PARALLEL) + 1} done) - running: {names}"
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


def list_accounts(cfg, cancel_event=None) -> list[dict]:
    """Bank accounts for the suggestions on the page: number, name, bank, currency, closed or not."""
    erp = Erp(cfg, threading.Event(), cancel_event)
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
class _Run:
    """One run's SQL log (shown on the SQL queries sheet), in the order the statements were prepared."""

    def __init__(self, view: str):
        self.view = view
        self.log: list[list] = []

    def prepare(self, sheet, sql_text, binds, purpose):
        sql_text = q.unsecure(sql_text, self.view)
        used = q.used_binds(sql_text, binds)
        self.log.append([sheet, purpose, ", ".join(f":{k} = {_shown(v)}" for k, v in used.items()), 1, sql_text])
        return sql_text, used


def _shown(v):
    return repr(v)  # as the script writes the binds on the SQL queries sheet


def safe_name(account: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", account)


def output_filename(account_num: str, as_of) -> str:
    return f"RDC GL Reconciliation - {safe_name(account_num)} - cut-off {as_of:%d-%b-%Y}.xlsx"


def run_reco(cfg, account: str, cutoff: dt.date, closing: float, out_dir: Path, *,
             progress_cb=None, cancel_event=None, timings_path: Path | None = None) -> dict:
    """The whole run. -> dict with the saved path, file name, totals, rule removals and sheet counts."""
    stop = threading.Event()
    prog = Progress(progress_cb, stop, timings_path)
    erp = Erp(cfg, stop, cancel_event)
    ok = False
    prog.begin()
    try:
        result = _run(erp, prog, account.strip(), dt.datetime(cutoff.year, cutoff.month, cutoff.day),
                      float(closing), Path(out_dir))
        ok = True
    finally:
        erp.close()
        prog.close(save=ok)
    if progress_cb is not None:
        progress_cb(1.0, "Report ready")
    return result


def _run(erp: Erp, prog: Progress, account: str, cutoff: dt.datetime, closing: float, out_dir: Path) -> dict:
    t_start = time.monotonic()
    captured = q.captured()
    prog.start("setup")
    conn = erp.connect()
    try:
        found = erp.fetch(conn, q.BANK_SQL, {"P_ACCOUNT": account}, "the bank account")
        if not found:
            raise JobUserError(f"Bank account '{account}' was not found in the ERP. Pick one from the suggestions.")
        if len(found) > 1:
            raise JobUserError(f"Bank account '{account}' matches {len(found)} accounts in the ERP: "
                               + ", ".join(f"{r['BANK_ACCOUNT_NUM']} ({r['BANK_ACCOUNT_NAME']})" for r in found))
        bank_id, org = found[0]["BANK_ACCOUNT_ID"], found[0]["ORG_ID"]
        le = erp.fetch(conn, q.LEGAL_ENTITY_SQL, {"o": org}, "the legal entity")[0]["LE"] or -1
        run = _Run(q.recon_view(org, le))
        s = workbook.S_SETUP

        def setup(sql_text, binds, purpose, what):
            sql_text, used = run.prepare(s, sql_text, binds, purpose)
            return erp.fetch(conn, sql_text, used, what)

        # logged first, as in the script
        run.log.insert(0, [s, "Bank account parameter: bank account number -> bank account id and its operating unit",
                           f":P_ACCOUNT = {account!r}", 1, q.BANK_SQL])
        per = setup(q.PERIOD_FOR_DATE_SQL, {"P_ORG_ID": org, "P_CUTOFF_DATE": cutoff},
                    "Cut-off date parameter -> the GL period it falls in", "the period")
        if len(per) != 1:
            raise JobUserError(f"No single GL period was found for {cutoff:%d-%b-%Y}.")
        period = per[0]["PERIOD_NAME"]
        setup(captured[q.FLAGS_ID], {}, "Report setup (ERP report SQL): multi-org / multi-currency flags", "the setup")
        ledger = setup(captured[q.LEDGER_ID], {"b1": period},
                       "Report setup (ERP report SQL): ledger, currency, period end date, cashbook begin date",
                       "the ledger")
        if len(ledger) != 1:
            raise JobUserError(f"Period '{period}' was not found in the ERP's cash management setup.")
        sob, gl_curr, _coa, _all, period_end, cb_begin = ledger[0].values()
        as_of = cutoff
        bank_rows = setup(captured[q.BANK_ID], {"b1": bank_id},
                          "Report setup (ERP report SQL): bank, branch, account, currency, cash GL account "
                          "(AP_SYSTEM_PARAMETERS read from its _ALL table)", "the bank account setup")
        if not bank_rows:
            raise JobUserError(f"Bank account '{account}' has no setup the report can use (bank, branch, cash account).")
        branch, bank_name, acct_name, acct_num, bank_curr, asset_ccid = list(bank_rows[0].values())[:6]
        binds = {"P_BANK_ACCOUNT_ID": bank_id, "C_AS_OF_DATE": as_of, "C_CASHBOOK_BEGIN_DATE": cb_begin,
                 "C_ASSET_CC_ID": asset_ccid, "C_BANK_CURR_DSP": bank_curr, "C_GL_CURRENCY_CODE": gl_curr,
                 "C_SET_OF_BOOKS_ID": sob, "P_PERIOD_NAME": period}
        start = setup(q.PERIOD_SQL, binds, "Start and end date of the period", "the period dates")[0]["START_DATE"]
        binds["P_PERIOD_START"] = start
        account_code = setup(q.ACCOUNT_SQL, binds, "GL cash account code shown in the header", "the GL account")
        if as_of >= period_end:
            gl_bal = setup(q.GL_BALANCE_SQL, binds, "General Ledger Cash Account Balance at period end (GL_BALANCES); "
                           "the ERP report computes it in a formula", "the GL balance")
        else:
            gl_bal = setup(q.GL_BALANCE_TO_DATE_SQL, binds,
                           "General Ledger Cash Account Balance on the cut-off date: opening balance of the period + "
                           "posted journal lines with effective date up to the cut-off date", "the GL balance")
    finally:
        erp.release(conn)
    prog.finish("setup")
    head = dict(period=period, start=start, as_of=as_of, period_end=period_end, bank_id=bank_id, bank=bank_name,
                branch=branch, name=acct_name, num=acct_num, curr=bank_curr,
                account=account_code[0]["CONCATENATED_SEGMENTS"] if account_code else asset_ccid,
                gl=rules.num(gl_bal[0]["GL_CASH_BALANCE"]))

    # every statement is prepared (and logged) here in order; then they all run side by side
    jobs = {
        q.AP_ID: run.prepare(workbook.S_NEG, q.fast_payments(captured[q.AP_ID]), binds,
                             "Unreconciled Payments section - ERP report SQL "
                             "(AP_CHECKS -> AP_CHECKS_ALL, FND date function -> date bind)"),
        "pay_extra": run.prepare(workbook.S_NEG, q.PAY_EXTRA_SQL, binds,
                                 "Payments still outstanding on the cut-off date that the ERP report's SQL leaves out "
                                 "because they were reconciled or voided after the cut-off date"),
        rules.REC: run.prepare(workbook.S_REC, q.RECEIPTS_SQL, binds,
                               "Receipts remitted to this bank account and not reconciled on the cut-off date, with "
                               "their status on the cut-off date (replaces the ERP report's receipts SQL, which uses "
                               "SYSDATE windows and ignores the as-of date)"),
        q.JE_ID: run.prepare(workbook.S_JE, captured[q.JE_ID], binds, "Unreconciled Journal Entries section - ERP report SQL"),
        "je_info": run.prepare(workbook.S_JE, q.JE_INFO_SQL, binds,
                               "Journal lines of the report with their journal id, the journal a reversal reverses, and "
                               "for Cash Management journals the status of the CMS fund transfer behind the line "
                               "(rules 2 and 3)"),
        q.ERR_ID: run.prepare(workbook.S_ERR, captured[q.ERR_ID], binds, "Lines Marked As Errors section - ERP report SQL"),
        "recon_pay": run.prepare(workbook.S_RECON_P, q.RECON_PAY_SQL, binds,
                                 "Payments reconciled to bank statement lines of this bank account dated from the "
                                 "period start to the cut-off date (rule 6)"),
        "cleared_rec": run.prepare(workbook.S_CLEARED_R, q.CLEARED_REC_SQL, binds,
                                   "Receipts cleared (reconciled) to bank statement lines of this bank account dated "
                                   "from the period start to the cut-off date (rule 6)"),
    }
    status_sql = q.unsecure(q.PAY_STATUS_SQL, run.view)
    status_binds = q.used_binds(status_sql, binds)

    def one(key):
        prog.start(key)
        c = erp.connect()
        try:
            rows = erp.fetch(c, *jobs[key], STEPS[key][0])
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
    run.log.append([workbook.S_NEG, "Payment status on the cut-off date (last payment-history event accounted on or "
                    "before it) and today (AP lookup CHECK STATE)",
                    ", ".join(f":{k} = {_shown(v)}" for k, v in status_binds.items()), max(1, len(batches)),
                    status_sql.format(ids=f":ID_LIST  /* the report rows' {len(ids)} distinct values, sent in lists "
                                          f"of {STATUS_BATCH} */")])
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

    prog.start("rules")
    kept, removed = rules.apply_rules(data, je_info)
    prog.finish("rules")
    erp.check()

    prog.start("workbook")
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = output_filename(head["num"], head["as_of"])
    path = out_dir / f"{time.time_ns()}_{safe_name(head['num'])}.xlsx"
    totals = workbook.write(path, head, kept, removed, data, closing, [tuple(x) for x in run.log])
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
        "totals": totals,
        "removed": [{"rule": r, "what": w, "lines": n, "amount": a} for r, w, n, a in removed],
        "sheets": counts,
        "added_payments": sum(1 for x in kept["negotiable"] if x.get("ADDED")),
        "lone_reversals": kept["lone_reversals"],
        "rows_read": {STEPS[k][0]: len(v) for k, v in data.items() if k in STEPS},
        "seconds": round(time.monotonic() - t_start, 1),
        "step_seconds": {STEPS[k][0]: v for k, v in prog.took.items()},
    }
