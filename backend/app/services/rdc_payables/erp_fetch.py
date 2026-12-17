"""The RDC Payables Ageing Report, read straight from the Oracle ERP (no uploaded export).

The SQL is the ERP's own XML publisher query of that report, as supplied, with three changes only:
every table / view is written ``apps.<name>`` (the read-only login has no synonyms), the three report
parameters that restrict the vendor type / payment type / invoice type are left out (the report is
always run for all of them), and the trailing ``;`` is dropped.

Each parameter of the report is a bind with the value the report is always run with: every vendor,
every location, the one operating unit (RDC OP UNIT, 102), sorted by vendor name.
"""

from __future__ import annotations

import datetime as _dt

from app import config

ORG_ID = 102                                   # RDC OP UNIT, the only operating unit of the ERP

PAYABLES_AGEING_SQL = """
select  distinct
q1.*
,q1.vendor_name
,q1.supplier_number
,q1.MSME_REG_NUM
,q1.MSME_TYPE
from(
SELECT
         decode(upper(:P_SORT),
          'VENDOR NAME',decode(:C_VENDOR_NAME_SELECT,
                      '%',upper(a.vendor_name),
                          a.vendor_name),
                   a.ref_transaction_type) C_PRIMARY_BRK,
       a.invoice_id INVOICE_ID,
       a.ref_invoice_num invoice_num,
       api.DOC_SEQUENCE_VALUE  DOC_NO,
       api.invoice_date "DATE",
       api.gl_date,
       a.vendor_id,
       a.vendor_name,
       pov.attribute2 MSME_REG_NUM,
       pov.attribute3 MSME_TYPE,
       a.vendor_code supplier_number,
       plcv.displayed_field C_VENDOR_TYPE,
       alcp.displayed_field C_PAYMENT_TYPE
     ,  alci.displayed_field C_INVOICE_TYPE
      ,  sum(a.FUNCTIONAL_cR) - sum(a.FUNCTIONAL_DR) OUTSTANDING
      ,  b.due_date DUE_DATE
      ,  round(trunc(:P_AS_OF_DATE) - b.due_date,0) C_DAYS_PAST_DUE1
      ,  a.CURRENCY_CODE
      ,  a.VENDOR_SITE_CODE
      ,gsb.currency_code functional_currency
      ,nvl(api.exchange_rate,1) exchange_rate
      ,round((sum(a.FUNCTIONAL_cR) - sum(a.FUNCTIONAL_DR))/nvl(api.exchange_rate,1),2) entered_outstanding_amount
      ,api.invoice_amount enetered_inv_amount
      ,round((api.invoice_amount*nvl(api.exchange_rate,1)),2) accounted_inv_amount
    ,he.employee_num employee_number
    ,((select nvl(sum(ip.amount),0) from apps.ap_invoice_payments_all ip where ip.invoice_id = a.invoice_id and ip.accounting_date <= :P_AS_OF_DATE  )
      +
      (select NVL(sum(amount),0)*-1 from apps.ap_invoice_distributions_all id2
        where id2.invoice_id = a.invoice_id
        and id2.line_type_lookup_code = 'PREPAY'
        and id2.accounting_date <= :P_AS_OF_DATE
      )
     )amt_paid
,(select concatenated_segments from apps.gl_code_combinations_kfv
       where code_combination_id=api.accts_pay_code_combination_id) Liability_acc
                  ,(select DISTINCT concatenated_segments
       from apps.gl_code_combinations_kfv,apps.ap_invoice_distributions_all apid
       where code_combination_id = apid.DIST_CODE_COMBINATION_ID
       and apid.invoice_id=api.invoice_id
       and apid.LINE_TYPE_LOOKUP_CODE IN ('ITEM','ACCRUAL') AND ROWNUM =1) Distribution_account
FROM apps.XXRDC_VENDOR_ACCOUNT_DETAIL_V a,
     apps.ap_suppliers pov,
     apps.hr_employees he,
     apps.ap_invoices_all api,
     apps.gl_sets_of_books gsb,
    ( select invoice_id, min(due_date) due_date from apps.ap_payment_schedules_all group by invoice_id) b,
    (select  displayed_field , lookup_code from apps.po_lookup_codes where lookup_type = 'VENDOR TYPE' ) plcv,
    (select  displayed_field , lookup_code from apps.ap_lookup_codes where lookup_type = 'INVOICE TYPE') alci,
    (select  displayed_field , lookup_code from apps.ap_lookup_codes where lookup_type = 'PAYMENT METHOD' ) alcp,
    (select distinct gcc.segment3, aid1.invoice_id from
apps.ap_invoice_distributions_all aid1
,apps.gl_code_combinations gcc
where aid1.dist_code_combination_id=GCC.code_combination_id
) gcc
where 1=1
and a.invoice_id=gcc.invoice_id(+)
    and a.invoice_id = b.invoice_id
    and a.vendor_id = pov.vendor_id(+)
   AND  a.posted_flag = 'Y'
    and a.gl_date <= :P_AS_OF_DATE
    and a.ORG_ID = :P_ORG_ID
    and he.employee_id(+)=pov.employee_id
    and a.vendor_id = NVL(:P_VENDOR_ID,a.vendor_id)
    AND a.vendor_code = NVL(:P_VENDOR_NUM,a.vendor_code)
    AND pov.vendor_type_lookup_code = plcv.lookup_code (+)
    and a.invoice_id = api.invoice_id
    and gsb.set_of_books_id=api.set_of_books_id
    AND     api.payment_method_lookup_code = alcp.lookup_code(+)
    and     a.ref_transaction_type = alci.lookup_code(+)
and a.invoice_id not in (SELECT aia.invoice_id
FROM apps.ap_invoice_lines_all AID
     ,apps.ap_invoices_all aia
where 1=1
and aid.line_type_lookup_code='MISCELLANEOUS'
and aia.invoice_id=aid.invoice_id
and aia.invoice_type_lookup_code='PREPAYMENT')
and gcc.segment3=nvl(:P_LOCATION,gcc.segment3)
GROUP BY
            a.vendor_id
         ,   a.VENDOR_NAME
         ,   alci.displayed_field
         ,   a.ref_transaction_type
         ,   a.VENDOR_CODE
         ,   api.DOC_SEQUENCE_VALUE
         ,   plcv.displayed_field
         ,   a.ref_invoice_num
         ,   a.invoice_id
         ,   api.invoice_date
         ,   alcp.displayed_field
         ,   b.due_date
         ,  a.CURRENCY_CODE
         ,  a.VENDOR_SITE_CODE
         ,api.gl_date
         ,gsb.currency_code
         ,api.exchange_rate
         ,api.invoice_amount
         ,he.employee_num
         ,gcc.segment3
         ,api.accts_pay_code_combination_id
                              ,api.invoice_id
                              ,pov.attribute2
                              ,pov.attribute3
having round((sum(FUNCTIONAL_cR) - sum(FUNCTIONAL_DR)),2) <> 0
)q1
where 1=1
and (case
      when amt_paid = enetered_inv_amount and entered_outstanding_amount <> enetered_inv_amount and entered_outstanding_amount  between -0.99 and 0.99 then
             2
        else 1
      end
     ) = 1
"""


def configured() -> bool:
    return bool(config.ORACLE_HOST and config.ORACLE_SERVICE_NAME and config.ORACLE_USER and config.ORACLE_PASSWORD)


def binds(as_of: _dt.date) -> dict:
    """The report's parameters: everything, as of ``as_of``."""
    return {
        "P_SORT": "VENDOR NAME", "C_VENDOR_NAME_SELECT": "%",
        "P_AS_OF_DATE": _dt.datetime.combine(as_of, _dt.time()),
        "P_ORG_ID": ORG_ID, "P_VENDOR_ID": None, "P_VENDOR_NUM": None, "P_LOCATION": None,
    }


# --- running it -------------------------------------------------------------------------------------------------
# One run of the whole query scans every invoice the ERP has ever had (3.1 million, the view behind the report is a
# nine-way UNION ALL over them) and the ERP ends the session long before it finishes (ORA-00028, 16 Dec 2026). Cut
# into disjoint ranges of invoice id it takes a few seconds per slice - the query groups, filters and de-duplicates
# per invoice, so the slices together are exactly the rows of the one big run.

SLICE_IDS = 25_000          # invoice ids per slice; ~10-25 s in the ERP, the heaviest (newest) ones 24 s
WORKERS = 8                 # read-only connections used at once: 6 -> 10 min 21 s, 8 -> 5 min (16 Dec 2026, live ERP)
_ID_RANGE_SQL = "SELECT MIN(invoice_id), MAX(invoice_id) FROM apps.ap_invoices_all WHERE org_id = :P_ORG_ID"
_ID_FILTER_OLD = "    and a.ORG_ID = :P_ORG_ID\n"
_ID_FILTER_NEW = _ID_FILTER_OLD + "    and a.invoice_id between :P_ID_FROM and :P_ID_TO\n"


def slice_sql() -> str:
    """The report query restricted to the invoices with an id between ``:P_ID_FROM`` and ``:P_ID_TO``."""
    if PAYABLES_AGEING_SQL.count(_ID_FILTER_OLD) != 1:
        raise RuntimeError("the payables query no longer has its single ORG_ID line")
    return PAYABLES_AGEING_SQL.replace(_ID_FILTER_OLD, _ID_FILTER_NEW, 1)


def id_slices(first: int, last: int, size: int = SLICE_IDS) -> list[tuple[int, int]]:
    """Disjoint inclusive id ranges that cover ``first`` to ``last``; the final one is open-ended, so an invoice
    entered while the report is running is not lost."""
    slices = []
    start = int(first)
    while start <= int(last):
        slices.append((start, start + size - 1))
        start += size
    slices[-1] = (slices[-1][0], 10 ** 15)
    return slices


def fetch(as_of: _dt.date, cancel_event=None, progress_cb=None, workers: int = WORKERS,
          size: int = SLICE_IDS) -> tuple[list[str], list[tuple]]:
    """Every invoice with a balance on ``as_of``: (columns, rows), the rows in the report's order (vendor name, then
    invoice date and id). ``progress_cb(done, total)`` is called after each slice."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from app.jobs import JobCancelled
    from app.services.unaccounted.erp_fetch import _Erp

    bind = binds(as_of)
    with _Erp(cancel_event) as erp:
        _, ranges = erp.query(_ID_RANGE_SQL, P_ORG_ID=ORG_ID)
    first, last = ranges[0]
    if first is None:
        return [], []
    slices = id_slices(first, last, size)
    sql = slice_sql()
    results: list = [None] * len(slices)
    lock = threading.Lock()
    done = [0]
    columns: list[list[str]] = []
    failed = threading.Event()

    def cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    def worker(my_slices):
        with _Erp(cancel_event) as erp:
            for position in my_slices:
                if cancelled():
                    raise JobCancelled("ERP fetch cancelled")
                if failed.is_set():  # another connection's slice failed: the report cannot be built, so stop
                    return
                try:
                    names, rows = erp.query(sql, **bind, P_ID_FROM=slices[position][0], P_ID_TO=slices[position][1])
                except Exception as exc:
                    failed.set()
                    # these threads do not carry the job's cancel flag, so a cancelled query arrives as an ERP error
                    if cancelled():
                        raise JobCancelled("ERP fetch cancelled") from exc
                    raise
                with lock:
                    results[position] = rows
                    columns.append(names)
                    done[0] += 1
                    if progress_cb:
                        progress_cb(done[0], len(slices))

    count = max(1, min(workers, len(slices)))
    # newest ids hold nearly all the open items, so deal the slices out round-robin to even the load
    with ThreadPoolExecutor(max_workers=count) as pool:
        for future in [pool.submit(worker, list(range(i, len(slices), count))) for i in range(count)]:
            future.result()
    names = columns[0]
    rows = [row for part in results for row in part]
    index = {name: i for i, name in reversed(list(enumerate(names)))}
    rows.sort(key=lambda r: (str(r[index["VENDOR_NAME"]] or "").upper(), r[index["DATE"]] or _dt.datetime.min,
                             r[index["INVOICE_ID"]]))
    return names, rows


# --- the same shape as the ERP report's own export ------------------------------------------------------------------
# A fetch writes the file the ERP would have given: the same column headings and the same text in every cell, so the
# report is built from it exactly as from an uploaded export (matched against a real one, 16 Dec 2026).

EXPORT_HEADERS = [
    "Vendor Name", "MSME Registration Number", "MSME Classification Type", "Vendor Number", "Emp Number",
    "Invoice Number", "Invoice Date", "Header GL Date", "Doc No", "Invoice Currency Code", "Invoice Type",
    "Vendor Site Code", "Liability Account", "Distribution Account", "Accounted Currency Invoice Amount",
    "Accounted Outstanding Amount", "Due Date", "Days Past Due", "0-60 Days", "61-90 Days", "91-180 Days",
    "181-365 Days", "Above 365",
]
_BUCKET_LIMITS = (60, 90, 180, 365)          # days past due; anything not yet due is in the first
_TOO_FEW_COLUMNS = "the ERP returned the report without the column {}"


def _text(value) -> str:
    # a few ERP values hold a line break; the ERP's export leaves it out
    return "" if value is None else str(value).replace("\r", "").replace("\n", "").strip()


def _day(value) -> str:
    return value.strftime("%d-%b-%y").upper() if value else ""


def _money(value) -> str:
    return "" if value is None else f"{float(value):,.2f}"


def export_rows(names: list[str], rows: list[tuple]) -> list[list[str]]:
    """The fetched rows as the export's cells, in the order of ``EXPORT_HEADERS``."""
    index: dict[str, int] = {}
    for position, name in enumerate(names):
        index.setdefault(name.upper(), position)          # q1.* and the repeated columns: the first one

    def at(name: str) -> int:
        if name not in index:
            raise RuntimeError(_TOO_FEW_COLUMNS.format(name))
        return index[name]

    plain = [at(n) for n in ("VENDOR_NAME", "MSME_REG_NUM", "MSME_TYPE", "SUPPLIER_NUMBER", "EMPLOYEE_NUMBER",
                             "INVOICE_NUM")]
    date, gl_date, due = at("DATE"), at("GL_DATE"), at("DUE_DATE")
    after = [at(n) for n in ("CURRENCY_CODE", "C_INVOICE_TYPE", "VENDOR_SITE_CODE", "LIABILITY_ACC",
                             "DISTRIBUTION_ACCOUNT")]
    invoiced, outstanding, days_due = at("ACCOUNTED_INV_AMOUNT"), at("OUTSTANDING"), at("C_DAYS_PAST_DUE1")

    out = []
    for row in rows:
        days = row[days_due]
        amount = _money(row[outstanding])
        buckets = [""] * 5
        if days is not None:
            buckets = ["0.00"] * 5
            buckets[sum(days > limit for limit in _BUCKET_LIMITS)] = amount
        out.append([_text(row[i]) for i in plain]
                   + [_day(row[date]), _day(row[gl_date]), ""]          # the export leaves Doc No empty
                   + [_text(row[i]) for i in after]
                   + [_money(row[invoiced]), amount, _day(row[due]), "" if days is None else str(int(days))]
                   + buckets)
    return out


def typed_rows(names: list[str], rows: list[tuple]) -> list[list]:
    """The export's cells as values, in the order of ``EXPORT_HEADERS``: dates, numbers and text, None where empty.
    For the workbook the Creditors Reports mail attaches; the same rows and columns as ``export_rows``."""
    index: dict[str, int] = {}
    for position, name in enumerate(names):
        index.setdefault(name.upper(), position)
    text_at = {i: index[n] for i, n in (
        (0, "VENDOR_NAME"), (1, "MSME_REG_NUM"), (2, "MSME_TYPE"), (3, "SUPPLIER_NUMBER"), (4, "EMPLOYEE_NUMBER"),
        (5, "INVOICE_NUM"), (9, "CURRENCY_CODE"), (10, "C_INVOICE_TYPE"), (11, "VENDOR_SITE_CODE"),
        (12, "LIABILITY_ACC"), (13, "DISTRIBUTION_ACCOUNT"))}
    date, gl_date, due = index["DATE"], index["GL_DATE"], index["DUE_DATE"]
    invoiced, outstanding, days_due = index["ACCOUNTED_INV_AMOUNT"], index["OUTSTANDING"], index["C_DAYS_PAST_DUE1"]

    def number(value):
        return None if value is None else round(float(value), 2)

    out = []
    for row in rows:
        cells = [None] * len(EXPORT_HEADERS)
        for column, position in text_at.items():
            cells[column] = _text(row[position]) or None
        cells[6], cells[7], cells[16] = row[date] or None, row[gl_date] or None, row[due] or None
        cells[14], cells[15] = number(row[invoiced]), number(row[outstanding])
        days = row[days_due]
        if days is not None:
            cells[17] = int(days)
            cells[18:23] = [0.0] * 5
            cells[18 + sum(days > limit for limit in _BUCKET_LIMITS)] = cells[15]
        out.append(cells)
    return out


def write_export(path, rows: list[list[str]]) -> None:
    """Save ``export_rows`` the way the ERP report's .xls holds them: an HTML table whose heading row has the blue
    background the report's parser looks for."""
    from html import escape

    def cells(values, mark=""):
        return "<tr>" + "".join(f"<td{mark}>{escape(value, quote=False)}</td>" for value in values) + "</tr>\n"

    with open(path, "w", encoding="utf-8", newline="\n") as out:
        out.write('<html><head><meta http-equiv="Content-Type" content="text/html; charset=UTF-8"/>'
                  "<style>.c1 {background-color: #8db3e2;}</style></head><body>\n<table>\n")
        out.write(cells(EXPORT_HEADERS, ' class="c1"'))
        for row in rows:
            out.write(cells(row))
        out.write("</table></body></html>\n")
