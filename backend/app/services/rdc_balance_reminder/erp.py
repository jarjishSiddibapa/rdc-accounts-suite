"""The ERP reads of a payment reminder run, for the chosen customers only.

The desktop app ran one large query over every open item of every customer (about a minute) and kept the
chosen customers afterwards. Here each part is read for the chosen customers' accounts only, on its own
connection, at the same time:

* the open items (invoices, credit and debit memos, receipts) with their balance;
* the payment term of each customer (its profile's standard terms, as the desktop app took it);
* the sales persons' e-mail addresses;
* then, for the invoices found, their GST invoice numbers and value (line amount + GST, as the desktop app).

As-on date: on or after today the items are the ones open now, aged to the date (what the desktop app did).
Before today the balances are the ones that stood on that date, worked back from the receivables ledger with
the same SQL the suite's ageing as on a date uses (app.services.erp_ageing).
"""

from __future__ import annotations

import datetime as _dt
import threading
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait

import pandas as pd

from app.jobs import JobCancelled
from app.services.erp_ageing import _AS_ON_FROM, _AS_ON_WITH, EitherEvent, _fetch_rows, oracle_config
from app.services.unapplied_receipts.processor import _init_oracle_client

_CHUNK = 900            # bind variables per IN list (Oracle allows 1000)
_MAX_CONNECTIONS = 4

ITEMS_SQL = """
SELECT apsa.payment_schedule_id, apsa.customer_id, apsa.customer_trx_id, apsa.class, apsa.trx_number,
       apsa.trx_date, apsa.acctd_amount_due_remaining
FROM apps.ar_payment_schedules_all apsa
WHERE apsa.status = 'OP'
  AND apsa.amount_due_remaining <> 0
  AND apsa.customer_id IN ({ids})
"""

_AS_ON_ITEMS_PREFIX, _sep, _ = _AS_ON_FROM.partition("\n    ) apsa,")
assert _sep, "app.services.erp_ageing._AS_ON_FROM changed shape: update rdc_balance_reminder.erp"


def as_on_items_sql(ids: str) -> str:
    """The items open on :as_on for the customers ``ids`` (a bind list), from the ledger."""
    return (
        _AS_ON_WITH.format(slice=f"AND p.customer_id IN ({ids})")
        + "SELECT apsa.payment_schedule_id, apsa.customer_id, apsa.customer_trx_id, apsa.class, apsa.trx_number,\n"
          "       apsa.trx_date, apsa.acctd_amount_due_remaining"
        + _AS_ON_ITEMS_PREFIX + "\n    ) apsa\n"
    )


TERMS_SQL = """
SELECT hcp.cust_account_id, MIN(rtl.due_days)
FROM apps.hz_customer_profiles hcp, apps.ra_terms rt, apps.ra_terms_lines rtl
WHERE hcp.standard_terms = rt.term_id
  AND rtl.term_id = rt.term_id
  AND hcp.site_use_id IS NULL
  AND hcp.cust_account_id IN ({ids})
GROUP BY hcp.cust_account_id
"""

SALESPERSON_SQL = """
SELECT papf.full_name, papf.email_address, papf.effective_start_date, papf.effective_end_date
FROM apps.per_all_people_f papf
WHERE papf.email_address IS NOT NULL
  AND papf.full_name IN ({ids})
"""

GST_SQL = """
SELECT rctl.customer_trx_id, rctl.customer_trx_line_id, jtl.det_factor_id, jtl.tax_invoice_num, jtl.line_amt,
       (SELECT SUM(jtl1.rounded_tax_amt_tax_curr)
        FROM apps.jai_tax_lines jtl1
        WHERE jtl1.det_factor_id = jtl.det_factor_id) tax_amt
FROM apps.ra_customer_trx_lines_all rctl, apps.jai_tax_lines_all jtl
WHERE rctl.line_type = 'LINE'
  AND rctl.customer_trx_id = jtl.trx_id
  AND rctl.customer_trx_line_id = jtl.trx_line_id
  AND jtl.application_id = 222
  AND jtl.entity_code = 'TRANSACTIONS'
  AND rctl.customer_trx_id IN ({ids})
"""

ORIGINAL_SQL = """
SELECT apsa.customer_trx_id, SUM(apsa.amount_due_original)
FROM apps.ar_payment_schedules_all apsa
WHERE apsa.customer_trx_id IN ({ids})
GROUP BY apsa.customer_trx_id
"""


ADDRESS_SQL = """
SELECT cas.cust_account_id, su.primary_flag, su.status, cas.status,
       loc.address1, loc.address2, loc.address3, loc.address4, loc.city, loc.state, loc.postal_code
  FROM apps.hz_cust_acct_sites_all cas
  JOIN apps.hz_cust_site_uses_all su ON su.cust_acct_site_id = cas.cust_acct_site_id AND su.site_use_code = 'BILL_TO'
  JOIN apps.hz_party_sites ps ON ps.party_site_id = cas.party_site_id
  JOIN apps.hz_locations loc ON loc.location_id = ps.location_id
 WHERE cas.cust_account_id IN ({ids})
"""


def _chunks(values: list, size: int = _CHUNK) -> list[list]:
    return [values[i:i + size] for i in range(0, len(values), size)]


def _in_list(values: list) -> tuple[str, dict]:
    names = [f"v{i}" for i in range(len(values))]
    return ", ".join(f":{n}" for n in names), dict(zip(names, values))


def _run_parallel(tasks: list, cancel_event, progress=None) -> list:
    """Run ``tasks`` (callables taking the shared stop event) at once, at most _MAX_CONNECTIONS ERP connections.
    The first failure stops the others and is raised."""
    if not tasks:
        return []
    failed = threading.Event()
    either = EitherEvent(cancel_event, failed)
    first_error: list[BaseException] = []
    lock = threading.Lock()

    def run(task):
        try:
            return task(either)
        except BaseException as exc:
            with lock:
                if not first_error:
                    first_error.append(exc)
            failed.set()
            raise

    with ThreadPoolExecutor(max_workers=min(_MAX_CONNECTIONS, len(tasks)), thread_name_prefix="rdc-pr-erp") as pool:
        futures = [pool.submit(run, t) for t in tasks]
        while True:
            done, pending = wait(futures, timeout=0.5, return_when=FIRST_EXCEPTION)
            if progress:
                progress(len(done), len(futures))
            if not pending or any(f.exception() for f in done):
                break
        if first_error:
            if cancel_event is not None and cancel_event.is_set():
                raise JobCancelled("ERP fetch cancelled") from first_error[0]
            raise first_error[0]
        return [f.result() for f in futures]


def _query(sql_template: str, values: list, extra_binds: dict | None = None):
    """A task reading ``sql_template`` for one chunk of ``values``."""
    ids, binds = _in_list(values)
    binds.update(extra_binds or {})
    sql = sql_template(ids) if callable(sql_template) else sql_template.format(ids=ids)
    cfg = oracle_config()

    def task(stop):
        return _fetch_rows(cfg, sql, stop, binds=binds)[1]

    return task


def address_text(parts) -> str:
    """One line from the ERP's address columns, without the empty ones, repeats or stray commas."""
    kept = []
    for part in parts:
        text = " ".join(str(part or "").split()).strip(" ,")
        if text and text.casefold() not in (k.casefold() for k in kept):
            kept.append(text)
    return ", ".join(kept)


def fetch_addresses(account_ids: list[int], cancel_event=None) -> dict[int, str]:
    """account_id -> its billing address: the primary bill-to site that is active, else the next best."""
    account_ids = sorted({int(a) for a in account_ids})
    if not account_ids:
        return {}
    results = _run_parallel([_query(ADDRESS_SQL, chunk) for chunk in _chunks(account_ids)], cancel_event)
    best: dict[int, tuple] = {}
    for account, primary, use_status, site_status, *parts in (row for part in results for row in part):
        text = address_text(parts)
        key = (use_status == "A" and site_status == "A", primary == "Y", bool(text), text)
        if int(account) not in best or key > best[int(account)][0]:
            best[int(account)] = (key, text)
    return {account: text for account, (_, text) in best.items()}


ITEM_COLUMNS = ["payment_schedule_id", "account_id", "customer_trx_id", "class", "trx_number", "trx_date", "amount"]


def fetch(account_ids: list[int], salespeople: list[str], as_on: _dt.date, today: _dt.date,
          cancel_event=None, progress_cb=None) -> dict:
    """Everything a run needs from the ERP for these customer accounts. Returns frames:
    ``items`` (one row per open payment schedule), ``terms`` (account_id -> due days), ``salesperson``
    (name -> e-mail) and ``gst`` (customer_trx_id -> GST invoice numbers and value)."""
    cfg = oracle_config()
    _init_oracle_client(cfg.instant_client_dir)
    account_ids = sorted({int(a) for a in account_ids})
    names = sorted({s for s in salespeople if s})
    historic = as_on < today

    def stage(label: str, lo: float, hi: float):
        def report(done: int, total: int) -> None:
            if progress_cb:
                progress_cb(lo + (hi - lo) * done / max(total, 1), label)
        return report

    item_tasks = [
        _query(as_on_items_sql if historic else ITEMS_SQL, chunk,
               {"as_on": _dt.datetime.combine(as_on, _dt.time())} if historic else None)
        for chunk in _chunks(account_ids)
    ]
    term_tasks = [_query(TERMS_SQL, chunk) for chunk in _chunks(account_ids)]
    person_tasks = [_query(SALESPERSON_SQL, chunk) for chunk in _chunks(names)]
    results = _run_parallel(item_tasks + term_tasks + person_tasks, cancel_event,
                            stage("Reading the open items from the ERP...", 0.08, 0.45))
    item_rows = [r for part in results[:len(item_tasks)] for r in part]
    term_rows = [r for part in results[len(item_tasks):len(item_tasks) + len(term_tasks)] for r in part]
    person_rows = [r for part in results[len(item_tasks) + len(term_tasks):] for r in part]

    items = pd.DataFrame.from_records(item_rows, columns=ITEM_COLUMNS)
    items["amount"] = pd.to_numeric(items["amount"], errors="coerce").fillna(0.0).astype(float)
    items["trx_date"] = pd.to_datetime(items["trx_date"], errors="coerce").dt.normalize()
    items["trx_number"] = items["trx_number"].fillna("").astype(str).str.strip()
    items = items[items["amount"].round(2) != 0].reset_index(drop=True)

    trx_ids = sorted({int(t) for t in items.loc[items["class"] != "PMT", "customer_trx_id"].dropna()})
    gst_tasks = [_query(GST_SQL, chunk) for chunk in _chunks(trx_ids)]
    original_tasks = [_query(ORIGINAL_SQL, chunk) for chunk in _chunks(trx_ids)]
    results = _run_parallel(gst_tasks + original_tasks, cancel_event,
                            stage("Reading the invoices' GST details...", 0.45, 0.62))
    gst_rows = [r for part in results[:len(gst_tasks)] for r in part]
    original_rows = [r for part in results[len(gst_tasks):] for r in part]

    return {
        "items": items,
        "terms": pd.DataFrame.from_records(term_rows, columns=["account_id", "due_days"]),
        "salesperson": _salesperson_emails(person_rows, today),
        "left": _salesperson_left(person_rows, today),
        "gst": _gst_by_invoice(gst_rows, original_rows),
    }


def _salesperson_emails(rows: list, today: _dt.date) -> dict[str, str]:
    """name -> e-mail: the record in force today, else the latest one (a person who has left keeps the last
    address the ERP had for them)."""
    best: dict[str, tuple] = {}
    for name, email, start, end in rows:
        email = str(email or "").strip()
        if not email:
            continue
        start_d = pd.Timestamp(start).date() if start is not None else _dt.date.min
        end_d = pd.Timestamp(end).date() if end is not None else _dt.date.max
        current = start_d <= today <= end_d
        key = (current, end_d, start_d)
        name = " ".join(str(name).split())
        if name not in best or key > best[name][0]:
            best[name] = (key, email)
    return {name: email for name, (_, email) in best.items()}


def _salesperson_left(rows: list, today: _dt.date) -> set[str]:
    """Names with an HR record but none in force today: that person has left (their last address is still used)."""
    current, seen = set(), set()
    for name, email, start, end in rows:
        name = " ".join(str(name).split())
        seen.add(name)
        start_d = pd.Timestamp(start).date() if start is not None else _dt.date.min
        end_d = pd.Timestamp(end).date() if end is not None else _dt.date.max
        if start_d <= today <= end_d:
            current.add(name)
    return seen - current


def _gst_by_invoice(gst_rows: list, original_rows: list) -> pd.DataFrame:
    """customer_trx_id -> GST invoice number(s) and invoice value. The value is the sum over the invoice's lines
    of (line amount + that line's GST), as the desktop app had it; an invoice with no GST lines (some credit and
    debit memos) takes its amount in receivables instead."""
    original = {int(t): float(v or 0) for t, v in original_rows}
    frame = pd.DataFrame.from_records(
        gst_rows, columns=["customer_trx_id", "line_id", "det_factor_id", "gst_number", "line_amt", "tax_amt"],
    )
    out = {}
    if not frame.empty:
        frame["line_amt"] = pd.to_numeric(frame["line_amt"], errors="coerce").fillna(0.0)
        frame["tax_amt"] = pd.to_numeric(frame["tax_amt"], errors="coerce").fillna(0.0)
        # one value per invoice line (each line has one row per tax type, all with the same amounts)
        per_line = frame.drop_duplicates(subset=["customer_trx_id", "line_id", "det_factor_id"])
        values = (per_line["line_amt"] + per_line["tax_amt"]).groupby(per_line["customer_trx_id"]).sum()
        numbers = (
            frame.dropna(subset=["gst_number"])
            .assign(gst_number=lambda f: f["gst_number"].astype(str).str.strip())
            .query("gst_number != ''")
            .groupby("customer_trx_id")["gst_number"]
            .agg(lambda s: ", ".join(dict.fromkeys(s)))
        )
        for trx, value in values.items():
            out[int(trx)] = (numbers.get(trx, ""), float(value))
    for trx, value in original.items():
        if trx not in out:
            out[trx] = ("", value)
    return pd.DataFrame(
        [(t, n, v) for t, (n, v) in out.items()], columns=["customer_trx_id", "gst_number", "invoice_value"],
    )
