"""Everything the Sales Invoices app reads from the Oracle ERP (read only), with the exact SQL kept for the report.

Every statement goes through ``Erp.q``, which runs it with bind variables and records it (once, with how often it ran)
for the "SQL queries" sheet of the status workbook. Lists of numbers are sent as bind variables, never pasted into
the statement.
"""

from __future__ import annotations

import collections
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app import config
from app.oracle_runtime import initialize_oracle_client

logger = logging.getLogger(__name__)

Q1_SQL = (Path(__file__).with_name("q1.sql")).read_text(encoding="utf-8")   # the production invoice query, unchanged
BATCH = 900                  # Oracle takes at most 1000 values in an IN list
DB_WORKERS = 4               # reads side by side
BULK_MAX = 200               # invoices of one sales order read in one go
FETCH_ROWS = 2000


class ErpUnavailable(RuntimeError):
    """The ERP could not be reached; the message is meant for the user."""


def chunks(seq, n: int = BATCH):
    seq = list(seq)
    for start in range(0, len(seq), n):
        yield seq[start:start + n]


def connect():
    import oracledb

    if not (config.ORACLE_HOST and config.ORACLE_SERVICE_NAME and config.ORACLE_USER and config.ORACLE_PASSWORD):
        raise ErpUnavailable("The ERP connection is not set up: fill the ORACLE_ settings in backend/.env.")
    initialize_oracle_client(oracledb, config.ORACLE_INSTANT_CLIENT_DIR)
    try:
        connection = oracledb.connect(
            user=config.ORACLE_USER, password=config.ORACLE_PASSWORD,
            dsn=f"{config.ORACLE_HOST}:{config.ORACLE_PORT}/{config.ORACLE_SERVICE_NAME}",
        )
    except Exception as exc:
        logger.exception("Sales Invoices: could not connect to the ERP")
        raise ErpUnavailable(
            "Could not connect to the Oracle ERP. Check that the ERP server is reachable, then try again.") from exc
    connection.call_timeout = 15 * 60_000
    cursor = connection.cursor()
    cursor.execute("ALTER SESSION SET CURRENT_SCHEMA=APPS")
    cursor.close()
    return connection


def friendly(exc: Exception) -> str:
    """A message for the user: never the ERP address or login."""
    text = str(exc)
    if re.search(r"ORA-(12170|12154|12514|12541|12545|12535|03113|03114|12637)|DPY-(6005|6000|4011|4024)|timed out", text):
        return "The ERP database cannot be reached. Try again in a few minutes."
    if re.search(r"ORA-(01017|28001|28000)", text):
        return "The ERP login stored for the suite was refused. Ask the administrator."
    if "DPY-4001" in text or "DPI-1047" in text:
        return "The Oracle client could not be loaded on the server. Ask the administrator."
    return "The ERP lookup failed. Try again; if it keeps failing, contact the administrator."


class SqlLog:
    """Each distinct statement once: {key: {purpose, sql, binds, n}} for the SQL sheet of the report."""

    def __init__(self):
        self.entries: dict[tuple, dict] = collections.OrderedDict()
        self.lock = threading.Lock()

    def add(self, purpose: str, sql: str, binds: dict | None, shown_binds: str | None = None,
            sheet: str = "Status") -> None:
        key = (sheet, purpose, re.sub(r"\s+", " ", re.sub(r":[A-Za-z_]+\d+", ":x", sql)).strip())
        with self.lock:
            entry = self.entries.get(key)
            if entry is None:
                text = shown_binds if shown_binds is not None else ", ".join(
                    f":{k} = {v!r}" for k, v in (binds or {}).items() if not re.fullmatch(r"[a-z]+\d+", k))
                self.entries[key] = entry = {"sheet": sheet, "purpose": purpose, "sql": _tidy(sql), "binds": text, "n": 0}
            entry["n"] += 1


def _tidy(sql: str) -> str:
    lines = sql.strip("\n").split("\n")
    indent = min((len(x) - len(x.lstrip()) for x in lines[1:] if x.strip()), default=0)
    return "\n".join([lines[0].strip()] + [x[indent:] if x.strip() else x for x in lines[1:]])


def _marks(prefix: str, values: list) -> tuple[str, dict]:
    keys = [f"{prefix}{i}" for i in range(len(values))]
    return ",".join(f":{k}" for k in keys), dict(zip(keys, values))


class Erp:
    """Read-only access with its own SQL log. One connection per call, so threads can use it side by side."""

    def __init__(self, log: SqlLog | None = None, cancelled=None):
        self.log = log or SqlLog()
        self.cancelled = cancelled or (lambda: False)
        self.sheet = "Status"                         # worksheet the statements being run feed (for the SQL sheet)
        self.einv_ids: dict[str, list[int]] = {}     # filled by find_einvoices(); empty = not used

    # -- plumbing -------------------------------------------------------------------------------------------------
    def q(self, purpose: str, sql: str, binds: dict | None = None, shown_binds: str | None = None) -> list[dict]:
        if self.cancelled():
            raise InterruptedError("cancelled")
        binds = binds or {}
        self.log.add(purpose, sql, binds, shown_binds, self.sheet)
        started = time.monotonic()
        try:
            connection = connect()
            try:
                cursor = connection.cursor()
                cursor.arraysize = FETCH_ROWS
                cursor.prefetchrows = FETCH_ROWS + 1
                cursor.execute(sql, binds)
                names = [d[0] for d in cursor.description]
                rows = [dict(zip(names, row)) for row in cursor.fetchall()]
                if time.monotonic() - started > 5:
                    logger.info("Sales Invoices: slow ERP read (%.1f s, %d rows): %s", time.monotonic() - started,
                                len(rows), purpose[:90])
                return rows
            finally:
                connection.close()
        except ErpUnavailable:
            raise
        except Exception as exc:
            logger.exception("Sales Invoices: ERP query failed (%s)", purpose)
            raise ErpUnavailable(friendly(exc)) from exc

    def in_list(self, purpose: str, sql: str, values, extra: dict | None = None, token="{values}") -> list[dict]:
        """Run ``sql`` for every chunk of ``values``: ``{values}`` becomes the bind list."""
        out: list[dict] = []
        for part in chunks(values):
            marks, binds = _marks("v", part)
            out += self.q(purpose, sql.replace(token, marks), {**binds, **(extra or {})},
                          shown_binds=", ".join([f":v0 ... :v{len(part) - 1} = the listed values"]
                                                + [f":{k} = {v!r}" for k, v in (extra or {}).items()]))
        return out

    # -- who and which invoices ----------------------------------------------------------------------------------
    def customers(self) -> list[dict]:
        """Every ERP customer that has invoices: account number, name, status (for the name suggestions)."""
        return self.q("Customers with invoices (names and codes for the suggestions)", """
SELECT acc.ACCOUNT_NUMBER, party.PARTY_NAME, acc.STATUS
  FROM apps.HZ_CUST_ACCOUNTS acc
  JOIN apps.HZ_PARTIES party ON party.PARTY_ID = acc.PARTY_ID
 WHERE EXISTS (SELECT 1 FROM apps.RA_CUSTOMER_TRX_ALL t WHERE t.BILL_TO_CUSTOMER_ID = acc.CUST_ACCOUNT_ID)""")

    def by_numbers(self, numbers: list[str]) -> list[dict]:
        return self.in_list("Invoice number, date and customer of each listed GST invoice number", """
SELECT DISTINCT j.TAX_INVOICE_NUM, t.TRX_NUMBER, t.TRX_DATE, acc.ACCOUNT_NUMBER, party.PARTY_NAME
  FROM apps.JAI_TAX_DET_FACTORS j
  JOIN apps.RA_CUSTOMER_TRX_ALL t ON t.CUSTOMER_TRX_ID = j.TRX_ID
  LEFT JOIN apps.HZ_CUST_ACCOUNTS acc ON acc.CUST_ACCOUNT_ID = t.BILL_TO_CUSTOMER_ID
  LEFT JOIN apps.HZ_PARTIES party ON party.PARTY_ID = acc.PARTY_ID
 WHERE j.ENTITY_CODE = 'TRANSACTIONS' AND j.TAX_INVOICE_NUM IN ({values})""", numbers)

    def in_period(self, numbers: list[str], start: str, end: str) -> list[dict]:
        return self.in_list("Listed invoices whose ERP invoice date is inside the chosen period (the period filter)", """
SELECT DISTINCT j.TAX_INVOICE_NUM, t.TRX_NUMBER
  FROM apps.JAI_TAX_DET_FACTORS j
  JOIN apps.RA_CUSTOMER_TRX_ALL t ON t.CUSTOMER_TRX_ID = j.TRX_ID
 WHERE j.ENTITY_CODE = 'TRANSACTIONS' AND j.TAX_INVOICE_NUM IN ({values})
   AND t.TRX_DATE >= TO_DATE(:p_start, 'YYYY-MM-DD') AND t.TRX_DATE < TO_DATE(:p_end, 'YYYY-MM-DD') + 1""",
                            numbers, {"p_start": start, "p_end": end})

    def by_customers(self, codes: list[str], start: str, end: str) -> list[dict]:
        """Every sales invoice of the customers within the period (credit and debit memos are not invoices here)."""
        return self.in_list("Every invoice of the chosen customers inside the chosen period (the period filter)", """
SELECT DISTINCT j.TAX_INVOICE_NUM, t.TRX_NUMBER, t.TRX_DATE, acc.ACCOUNT_NUMBER, party.PARTY_NAME
  FROM apps.JAI_TAX_DET_FACTORS j
  JOIN apps.RA_CUSTOMER_TRX_ALL t ON t.CUSTOMER_TRX_ID = j.TRX_ID
  JOIN apps.RA_CUST_TRX_TYPES_ALL ty ON ty.CUST_TRX_TYPE_ID = t.CUST_TRX_TYPE_ID AND ty.ORG_ID = t.ORG_ID
  JOIN apps.HZ_CUST_ACCOUNTS acc ON acc.CUST_ACCOUNT_ID = t.BILL_TO_CUSTOMER_ID
  JOIN apps.HZ_PARTIES party ON party.PARTY_ID = acc.PARTY_ID
 WHERE j.ENTITY_CODE = 'TRANSACTIONS' AND j.TAX_INVOICE_NUM IS NOT NULL
   AND ty.TYPE = 'INV' AND t.COMPLETE_FLAG = 'Y'
   AND t.TRX_DATE >= TO_DATE(:p_start, 'YYYY-MM-DD') AND t.TRX_DATE < TO_DATE(:p_end, 'YYYY-MM-DD') + 1
   AND acc.ACCOUNT_NUMBER IN ({values})""", codes, {"p_start": start, "p_end": end})

    # -- e-invoice records ----------------------------------------------------------------------------------------
    def find_einvoices(self, numbers) -> None:
        """The e-invoice table has no index on the invoice number (a read by number scans 3.7 million rows, about
        15 s). One scan per 900 numbers, side by side, finds the primary keys of every record of this run; later
        reads add those keys and are immediate."""
        forms = sorted({f for n in numbers for f in (n, n.replace("_", "-"))})
        found: dict[str, list[int]] = {f: [] for f in forms}
        sql = ("SELECT IRN_RECORD_ID, DOCDTLS_NO FROM apps.XXRDC_EINV_AR_IRN_HDR_TBL WHERE DOCDTLS_NO IN ({values})")
        with ThreadPoolExecutor(max_workers=DB_WORKERS) as pool:
            for rows in pool.map(lambda part: self.in_list(
                    "Record key of every e-invoice of the invoice numbers in this run: one read of the e-invoice table "
                    "(it has no index on the invoice number); later e-invoice reads go by this key", sql, part),
                    list(chunks(forms))):
                for row in rows:
                    found[row["DOCDTLS_NO"]].append(row["IRN_RECORD_ID"])
        self.einv_ids.update(found)

    def only_records(self, numbers) -> tuple[str, dict]:
        """' AND (IRN_RECORD_ID IN (...))' for numbers whose records are known, else nothing."""
        if not self.einv_ids or any(n not in self.einv_ids for n in numbers):
            return "", {}
        ids = sorted({i for n in numbers for i in self.einv_ids[n]}) or [-1]
        parts, binds = [], {}
        for k, part in enumerate(chunks(ids)):
            marks, b = _marks(f"r{k}_", part)
            parts.append(f"IRN_RECORD_ID IN (/* ids */ {marks})")
            binds.update(b)
        return "\n   AND (" + "\n    OR ".join(parts) + ")", binds

    def einvoice_print(self, numbers: list[str]) -> dict[str, list[dict]]:
        """{ERP invoice number: [e-invoice records to print]} for numbers written with '-' (as the e-invoice holds them)."""
        out: dict[str, list[dict]] = {}
        for part in chunks(numbers, 500):
            wanted = [n.replace("_", "-") for n in part]
            marks, binds = _marks("n", wanted)
            only, extra = self.only_records(wanted)
            rows = self.q("e-Invoice / QR print data (IRN, acknowledgement, e-way bill, QR) from the record of the "
                          "invoice's own number", f"""
SELECT DOCDTLS_NO, QR_CODE_PAYLOAD, IRN, ACK_NO, ACK_DT ACKDATE, EWBNO, EWBDT
  FROM apps.XXRDC_EINV_AR_IRN_HDR_TBL
 WHERE IRN IS NOT NULL AND NVL(STATUS, 'ACT') = 'ACT' AND DOCDTLS_NO IN ({marks}){only}
 ORDER BY DOCDTLS_NO, CASE WHEN ATTRIBUTE1 = 'External' THEN 0 ELSE 1 END, CREATION_DATE DESC""",
                          {**binds, **extra}, shown_binds=":N0, :N1 ... = the GST invoice numbers being read (shown with two)")
            for row in rows:
                out.setdefault(row.pop("DOCDTLS_NO"), []).append(row)
        return out

    # -- batch-record invoices ------------------------------------------------------------------------------------
    def ar_batch_irn(self, numbers: list[str]) -> tuple[dict, dict, set]:
        """AR invoice, batch record and whether an IRN exists, for each GST invoice number."""
        ar: dict[str, list[dict]] = {}
        batch: dict[str, list[dict]] = {}
        irn: set[str] = set()
        for part in chunks(numbers):
            for a in self.in_list("AR invoice behind each requested GST invoice number (sales order, date, amount) - "
                                  "used to pick the right batch record and to check the PDF", """
SELECT DISTINCT j.TAX_INVOICE_NUM, t.CUSTOMER_TRX_ID, t.TRX_NUMBER, t.TRX_DATE,
       t.INTERFACE_HEADER_ATTRIBUTE1 SALES_ORDER,
       (SELECT SUM(ps.AMOUNT_DUE_ORIGINAL) FROM apps.AR_PAYMENT_SCHEDULES_ALL ps
         WHERE ps.CUSTOMER_TRX_ID = t.CUSTOMER_TRX_ID) INVOICE_AMOUNT,
       (SELECT COUNT(*) FROM apps.RA_CUSTOMER_TRX_LINES_ALL l
         WHERE l.CUSTOMER_TRX_ID = t.CUSTOMER_TRX_ID AND l.LINE_TYPE = 'LINE') LINE_COUNT
  FROM apps.JAI_TAX_DET_FACTORS j
  JOIN apps.RA_CUSTOMER_TRX_ALL t ON t.CUSTOMER_TRX_ID = j.TRX_ID
 WHERE j.ENTITY_CODE = 'TRANSACTIONS' AND j.TAX_INVOICE_NUM IN ({values})""", part):
                ar.setdefault(a["TAX_INVOICE_NUM"], []).append(a)
            for b in self.in_list("Batch record of the GST invoice number (sales order, line, plant) - required to "
                                  "generate the invoice PDF", """
SELECT b.EXCISE_NUMBER, b.SALESORDER, b.LINENUMBER, b.PLANTNO, ood.ORGANIZATION_ID
  FROM APPSREAD.RDC_BATCH_TRX_HEADERS b
  LEFT JOIN apps.ORG_ORGANIZATION_DEFINITIONS ood ON ood.ORGANIZATION_CODE = b.PLANTNO
 WHERE b.EXCISE_NUMBER IN ({values})""", part):
                batch.setdefault(b["EXCISE_NUMBER"], []).append(b)
            only, extra = self.only_records(part)
            marks, binds = _marks("n", part)
            irn |= {x["DOCDTLS_NO"] for x in self.q(
                "Whether a GST e-invoice (IRN) exists for the invoice number - shown for invoices without a PDF", f"""
SELECT DISTINCT DOCDTLS_NO FROM apps.XXRDC_EINV_AR_IRN_HDR_TBL
 WHERE IRN IS NOT NULL AND DOCDTLS_NO IN ({marks}){only}""", {**binds, **extra},
                shown_binds=":N0, :N1 ... = the GST invoice numbers being read")}
        return ar, batch, irn

    def family(self, numbers: list[str]) -> list[dict]:
        return self.in_list("All GST invoice numbers on the same ERP invoice as each listed number", """
SELECT DISTINCT a.TAX_INVOICE_NUM LISTED_NUM, a.TRX_ID CUSTOMER_TRX_ID, b.TAX_INVOICE_NUM GST_NUM
  FROM apps.JAI_TAX_DET_FACTORS a
  JOIN apps.JAI_TAX_DET_FACTORS b ON b.TRX_ID = a.TRX_ID AND b.ENTITY_CODE = 'TRANSACTIONS'
 WHERE a.ENTITY_CODE = 'TRANSACTIONS' AND a.TAX_INVOICE_NUM IN ({values})""", numbers)

    def einvoice_totals(self, numbers: list[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        for part in chunks(numbers):
            only, extra = self.only_records(part)
            marks, binds = _marks("n", part)
            for x in self.q("e-Invoice total of each GST invoice - used to check its PDF", f"""
SELECT DOCDTLS_NO, VALDTLS_TOTINVVAL FROM apps.XXRDC_EINV_AR_IRN_HDR_TBL
 WHERE IRN IS NOT NULL AND DOCDTLS_NO IN ({marks}){only}""", {**binds, **extra},
                            shown_binds=":N0, :N1 ... = the GST invoice numbers being read"):
                out[x["DOCDTLS_NO"]] = float(x["VALDTLS_TOTINVVAL"])
        return out

    @staticmethod
    def bulk_q1_sql(n: int) -> str:
        """q1.sql for n invoices of ONE sales order and plant: only the three line filters change, the rest is untouched."""
        new = {
            "andM.T003=:P_LINENUM": "and BH.EXCISE_NUMBER IN (%s)" % ",".join(f":E{i}" for i in range(n)),
            "andBH.LINENUMBER=:P_LINENUM": "and BH.LINENUMBER = M.T003",
            "andL.LINE_NUMBER||'.'||L.SHIPMENT_NUMBER=:P_LINENUM": "and L.LINE_NUMBER||'.'||L.SHIPMENT_NUMBER = M.T003",
        }
        lines, hit = Q1_SQL.split("\n"), 0
        for i, line in enumerate(lines):
            key = "".join(line.split())
            if key in new:
                lines[i], hit = new[key], hit + 1
        sql = "\n".join(lines)
        assert hit == 3 and ":P_LINENUM" not in sql, "q1.sql line filters not found"
        return sql

    def fetch_group(self, sales_order, org_id, items: list[tuple[str, str]]) -> dict[str, tuple[dict | None, str]]:
        """items = [(gst number, line number)] of one sales order -> {gst: ((q1 row, e-invoice row) or None, error)}.
        Anything the bulk read does not return as exactly one row is read again on its own."""
        out: dict[str, tuple] = {}
        try:
            binds = {"P_ORDER_NO": sales_order, "P_ORG_ID": org_id, "P_STATUS": None}
            binds.update({f"E{i}": n for i, (n, _) in enumerate(items)})
            sql = self.bulk_q1_sql(len(items))
            self.log.add("Same invoice query, loading all requested invoices of one sales order at once (used for most "
                         "PDFs; shown with two numbers)", self.bulk_q1_sql(2),
                         None, f":P_ORDER_NO = {sales_order!r}, :P_ORG_ID = {org_id!r}, :E0, :E1 ... = the GST invoice "
                                f"numbers of that sales order, :P_STATUS = None", self.sheet)
            connection = connect()
            try:
                cursor = connection.cursor()
                cursor.arraysize = FETCH_ROWS
                cursor.execute(sql, binds)
                cols = [d[0] for d in cursor.description]
                by: dict[str, list[dict]] = {}
                for row in cursor.fetchall():
                    r = dict(zip(cols, row))
                    by.setdefault(r["ORDER_NO"], []).append(r)
            finally:
                connection.close()
            for n, _ in items:
                found = by.get(n.replace("_", "-"), [])
                if len(found) == 1:
                    out[n] = ((found[0], {}), "")
        except Exception:
            logger.exception("Sales Invoices: bulk read of sales order %s failed; reading one by one", sales_order)
        for n, line in items:
            if n not in out:
                out[n] = self._fetch_one(n, sales_order, line, org_id)
        return self._with_einvoice(out)

    def _fetch_one(self, number: str, sales_order, line, org_id) -> tuple[dict | None, str]:
        self.log.add("Invoice header, party and line data printed on the PDF (RDC GST invoice template)", Q1_SQL, None,
                     f":P_ORDER_NO = {sales_order!r}, :P_LINENUM = {line!r}, :P_ORG_ID = {org_id!r}, :P_STATUS = None",
                     self.sheet)
        try:
            connection = connect()
            try:
                cursor = connection.cursor()
                cursor.execute(Q1_SQL, {"P_ORDER_NO": sales_order, "P_LINENUM": line, "P_ORG_ID": org_id, "P_STATUS": None})
                cols = [d[0] for d in cursor.description]
                row = cursor.fetchone()
            finally:
                connection.close()
        except Exception as exc:
            return None, friendly(exc)
        if not row:
            return None, "The invoice query returned no row"
        return (dict(zip(cols, row)), {}), ""

    def _with_einvoice(self, out: dict) -> dict:
        """The second row becomes the invoice's own e-invoice record (q2.sql is not used: it looks up a transaction id
        that older e-invoices can share and printed their IRN)."""
        got = [n for n, (data, _) in out.items() if data]
        if not got:
            return out
        try:
            einv = self.einvoice_print(got)
        except ErpUnavailable as exc:
            return {**out, **{n: (None, f"e-invoice read failed: {exc}") for n in got}}
        for n in got:
            q1 = out[n][0][0]
            rows = einv.get(n.replace("_", "-"), [])
            if len({r["IRN"] for r in rows}) > 1:
                out[n] = (None, "two different e-invoice numbers in ERP for this invoice number")
                continue
            record = rows[0] if rows else {}
            signed = signed_total(record.get("QR_CODE_PAYLOAD"))
            if signed is not None and abs(signed - float(q1["INV_TOTAL"])) > 1:
                out[n] = (None, f"the signed e-invoice under this number is for Rs {signed:,.2f}, "
                                f"the invoice is Rs {float(q1['INV_TOTAL']):,.2f}")
            else:
                out[n] = ((q1, record), "")
        return out

    # -- invoices without a batch record: built from the standard AR tables -------------------------------------
    def ar_data(self, numbers: list[str]) -> dict[str, dict]:
        """-> {gst number: {'h': headers, 'lines': [...], 'tax': [...], 'einv': [...], 'order': {line id: row}}}"""
        from . import ar_queries

        return ar_queries.collect(self, numbers)

    # -- after-run checks -----------------------------------------------------------------------------------------
    def irn_by_number(self, numbers: list[str]) -> dict[str, set[str]]:
        own: dict[str, set[str]] = collections.defaultdict(set)
        for part in chunks(numbers):
            only, extra = self.only_records(part)
            marks, binds = _marks("n", part)
            for x in self.q("After-run check: IRN that ERP holds for each invoice number, compared with the IRN printed "
                            "on the PDF", f"""
SELECT DOCDTLS_NO, IRN FROM apps.XXRDC_EINV_AR_IRN_HDR_TBL
 WHERE IRN IS NOT NULL AND NVL(STATUS, 'ACT') = 'ACT' AND DOCDTLS_NO IN ({marks}){only}""", {**binds, **extra},
                            shown_binds=":N0, :N1 ... = the GST invoice numbers being checked"):
                own[x["DOCDTLS_NO"]].add(str(x["IRN"]).lower())
        return own

    def owner_of_irn(self, irns: list[str]) -> dict[str, tuple[str, str]]:
        out: dict[str, tuple[str, str]] = {}
        for x in self.in_list("After-run check: invoice that a wrongly printed IRN belongs to", """
SELECT IRN, DOCDTLS_NO, DOCDTLS_DT FROM apps.XXRDC_EINV_AR_IRN_HDR_TBL
 WHERE IRN IN ({values})""", irns):
            out[str(x["IRN"]).lower()] = (x["DOCDTLS_NO"], str(x["DOCDTLS_DT"])[:10])
        return out


def signed_total(payload) -> float | None:
    """Invoice total inside the signed e-invoice QR; None if there is none to read."""
    import base64
    import json

    from .render import qr_payload_to_text

    try:
        token = qr_payload_to_text(payload).split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))["data"]
        return float(json.loads(data)["TotInvVal"])
    except Exception:
        return None
