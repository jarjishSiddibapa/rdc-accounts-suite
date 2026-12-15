"""The three reports' data, read straight from the Oracle ERP (no uploaded export).

Each fetch returns the rows as the text the ERP's own report would have shown, under the same column
headings, and ``write_export`` saves them in the same shape as that report's .xls file (which is really
an HTML table). The report processing therefore reads an ERP fetch exactly as it reads an upload.

Where the SQL comes from:

* Pending MRN and Uninvoiced Expense PO - the queries of the ERP's XML publisher definitions
  (XXRDCUNINVREC, XXRDCUNINVPO), unchanged except that ``fnd_conc_date.string_to_date`` is replaced by
  date binds: the read-only login may not execute ERP functions.
* Unaccounted Transactions (APXUATR) - the ERP report reads a work table that the PL/SQL package
  ``ap_period_close_pkg`` fills first. That package cannot be run read-only, so its four invoice inserts
  (get_unposted_transactions) are reproduced as a WITH clause, and the report's own query runs on top.
  ``ap_utilities_pkg.get_invoice_status`` is likewise written out as a CASE expression.
"""

from __future__ import annotations

import datetime as _dt
import html
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import oracledb

from app.jobs import JobCancelled, JobUserError, cancel_requested
from app.services import erp_ageing
from app.services.unapplied_receipts.processor import _connect_oracle, _init_oracle_client, _start_cancel_watcher

LEDGER_NAME = "RDC Concrete (India)"

MRN_HEADERS = [
    "ACCOUNTING PERIOD", "SUPPLIER NUMBER", "SUPPLIER NAME", "ORGANIZATION NAME", "SUPPLIER SITE", "PO NUMBER",
    "ITEM CODE", "LINE DESCRIPTION", "GL ACCOUNT", "RECEIPT NUMBER", "Expected Invoice Number (From MRN)",
    "RECEIPT DATE", "UOM", "RECEIPT QUANTITY", "BASE AMOUNT", "ITEM GST ENABLED FLAG", "CGST", "SGST", "IGST",
    "STATUS",
]

# heading in the report -> column of the query
PO_COLUMNS = [
    ("PO Number", "PO_NUMBER"), ("Line Number", "LINE_NUMBER"), ("PO Type", "PO_TYPE"), ("PO Status", "PO_STATUS"),
    ("Header Description", "HEADER_DESCRIPTION"), ("PO Creation Date", "PO_CREATION_DATE"),
    ("PO Approved Date", "APPROVED_DATE"), ("Unit Price", "UNIT_PRICE"), ("Quantity", "QUANTITY"), ("UOM", "UOM"),
    ("Basic Amount", "BASIC_AMOUNT"), ("PO Amount", "PO_AMOUNT"), ("Item Number", "ITEM_NUMBER"),
    ("Item Description", "ITEM_DESCRIPTION"), ("Supplier Name", "SUPPLIER_NAME"),
    ("Supplier Number", "SUPPLIER_NUMBER"), ("Supplier Site", "SUPPLIER_SITE"),
    ("Organization Name", "ORGANIZATION_NAME"), ("Organization Code", "ORGANIZATION_CODE"),
    ("Location Code", "LOCATION_CODE"), ("GST Amount", "GST_AMOUNT"),
]
PO_HEADERS = [heading for heading, _ in PO_COLUMNS]

UNACCOUNTED_HEADERS = [
    "Supplier Name", "Supplier Number", "Supplier Site", "Invoice Number", "Voucher Number", "Invoice Date",
    "Currency", "GL Date", "Creation Date", "Created By", "Amount", "PO Number", "Exceptions",
]


# ── Queries ──────────────────────────────────────────────────────────────────

MRN_SQL = """
SELECT
       TO_CHAR(RCT.transaction_date,'MON-YYYY') ACCOUNTING_PERIOD,
       APS.segment1 SUPPLIER_NUMBER,
       APS.vendor_name SUPPLIER_NAME,
       (SELECT HOU.NAME
          FROM apps.hr_organization_units HOU
         WHERE HOU.organization_id = PDA.destination_organization_id)
          ORGANIZATION_NAME,
       ASSA.vendor_site_code SUPPLIER_SITE,
       PHA.segment1 PO_NUMBER,
       (  SELECT MTS.segment1
            FROM apps.mtl_system_items MTS
           WHERE MTS.inventory_item_id = POL.item_id
        GROUP BY MTS.segment1)
          ITEM_CODE,
       pol.item_description LINE_DESCRIPTION,
          GCC.SEGMENT1
       || '.'
       || GCC.SEGMENT2
       || '.'
       || GCC.SEGMENT3
       || '.'
       || GCC.SEGMENT4
       || '.'
       || GCC.SEGMENT5
       || '.'
       || GCC.SEGMENT6
       || '.'
       || GCC.SEGMENT7
          AS GL_ACCOUNT,
       RSH.receipt_num RECEIPT_NUMBER,
       case when RSH.attribute_category = 'RDC Receipt' and RSH.attribute4 is NOT NULL THEN RSH.attribute4
       ELSE nvl(RSH.shipment_num,RSH.packing_slip) END EXPECTED_INVOICE_NUM,
       TO_CHAR(RCT.TRANSACTION_DATE,'DD-MON-YYYY') RECEIPT_DATE,
       RCT.unit_of_measure UOM,
       ABS (RCT.quantity) RECEIPT_QUANTITY,
       ABS (RCT.po_unit_price * RCT.primary_quantity) BASE_AMOUNT,
       CASE
          WHEN NVL (
                  (SELECT (COUNT (1))
                     FROM apps.jai_tax_lines_all JTLA
                    WHERE     JTLA.trx_id = RSH.shipment_header_id
                          AND JTLA.trx_line_id = RSL.shipment_line_id
                          AND JTLA.entity_code = 'RCV_TRANSACTION'
                          AND JTLA.trx_type = 'RECEIVE'
                          AND JTLA.TAX_RATE_CODE LIKE '%CGST%'),
                  0) > 0
          THEN
             'Y'
          WHEN NVL (
                  (SELECT (COUNT (1))
                     FROM apps.jai_tax_lines_all JTLA
                    WHERE     JTLA.trx_id = RSH.shipment_header_id
                          AND JTLA.trx_line_id = RSL.shipment_line_id
                          AND JTLA.entity_code = 'RCV_TRANSACTION'
                          AND JTLA.trx_type = 'RECEIVE'
                          AND JTLA.TAX_RATE_CODE LIKE '%SGST%'),
                  0) > 0
          THEN
             'Y'
          WHEN NVL (
                  (SELECT (COUNT (1))
                     FROM apps.jai_tax_lines_all JTLA
                    WHERE     JTLA.trx_id = RSH.shipment_header_id
                          AND JTLA.trx_line_id = RSL.shipment_line_id
                          AND JTLA.entity_code = 'RCV_TRANSACTION'
                          AND JTLA.trx_type = 'RECEIVE'
                          AND JTLA.TAX_RATE_CODE LIKE '%IGST%'),
                  0) > 0
          THEN
             'Y'
          ELSE
             'N'
       END
          ITEM_GST_ENABLED_FLAG,
       NVL (
          (SELECT ABS (UNROUND_TAX_AMT_TRX_CURR)
             FROM jai_tax_lines_all JTLA
            WHERE     JTLA.trx_id = RSH.shipment_header_id
                  AND JTLA.trx_line_id = RSL.shipment_line_id
                  AND JTLA.entity_code = 'RCV_TRANSACTION'
                  AND JTLA.trx_type = 'RECEIVE'
                  AND JTLA.TAX_RATE_CODE LIKE '%CGST%'
                  AND ROWNUM = 1),
          0)
          CGST,
       NVL (
          (SELECT ABS (UNROUND_TAX_AMT_TRX_CURR)
             FROM jai_tax_lines_all JTLA
            WHERE     JTLA.trx_id = RSH.shipment_header_id
                  AND JTLA.trx_line_id = RSL.shipment_line_id
                  AND JTLA.entity_code = 'RCV_TRANSACTION'
                  AND JTLA.trx_type = 'RECEIVE'
                  AND JTLA.TAX_RATE_CODE LIKE '%SGST%'
                  AND ROWNUM = 1),
          0)
          SGST,
       NVL (
          (SELECT ABS (UNROUND_TAX_AMT_TRX_CURR)
             FROM jai_tax_lines_all JTLA
            WHERE     JTLA.trx_id = RSH.shipment_header_id
                  AND JTLA.trx_line_id = RSL.shipment_line_id
                  AND JTLA.entity_code = 'RCV_TRANSACTION'
                  AND JTLA.trx_type = 'RECEIVE'
                  AND JTLA.TAX_RATE_CODE LIKE '%IGST%'
                  AND ROWNUM = 1),
          0)
          IGST
  FROM ap_suppliers APS,
       ap_supplier_sites_all ASSA,
       po_headers_all PHA,
       po_lines_all POL,
       po_distributions_all PDA,
       gl_code_combinations GCC,
       rcv_transactions RCT,
       rcv_shipment_lines RSL,
       rcv_shipment_headers RSH
 WHERE     APS.vendor_id = ASSA.vendor_id
       AND ASSA.vendor_site_id = PHA.vendor_site_id
       AND PHA.po_header_id = POL.po_header_id
       AND POL.po_line_id = PDA.po_line_id
       AND GCC.code_combination_id = PDA.accrual_account_id
       AND PDA.po_distribution_id = RCT.po_distribution_id
       AND RSH.shipment_header_id = RSL.shipment_header_id
       AND RCT.shipment_line_id = RSL.shipment_line_id
       AND RCT.shipment_header_id = RSH.shipment_header_id
       AND RCT.TRANSACTION_TYPE = 'RECEIVE'
       AND RCT.destination_type_code = 'RECEIVING'
       AND TRUNC(RCT.transaction_date) BETWEEN :P_START_DATE AND :P_END_DATE
       AND RSL.SHIPMENT_LINE_STATUS_CODE = 'FULLY RECEIVED'
       AND RCT.TRANSACTION_ID NOT IN
              (SELECT AILA.RCV_TRANSACTION_ID
                 FROM apps.AP_INVOICES_ALL aia,
                      apps.ap_invoice_lines_all aila
                WHERE     AIA.CANCELLED_BY IS NULL
                      AND AIA.INVOICE_ID = AILA.INVOICE_ID
                      AND AILA.RCV_TRANSACTION_ID IS NOT NULL
                      AND AIA.gl_date <= :P_BOOKED_DATE)
"""

_PO_TAX = """(SELECT SUM (UNROUND_TAX_AMT_TAX_CURR)
              FROM jai_tax_lines_all jtl1, jai_tax_types jtt1
             WHERE ph.po_header_id = jtl1.TRX_ID
               AND pl.po_line_id = jtl1.TRX_LINE_ID
               AND jtl1.ENTITY_CODE = 'PURCHASE_ORDER'
               AND jtl1.tax_type_id = jtt1.tax_type_id(+)
               AND jtt1.TAX_TYPE_NAME LIKE '%{tax}%')"""
_PO_GST = f"nvl({_PO_TAX.format(tax='SGST')} + {_PO_TAX.format(tax='CGST')}, {_PO_TAX.format(tax='IGST')})"

PO_SQL = f"""
SELECT DISTINCT pl.line_num LINE_NUMBER,
       ph.segment1 PO_NUMBER,
       ph.COMMENTS HEADER_DESCRIPTION,
       ph.TYPE_LOOKUP_CODE PO_TYPE,
       ph.AUTHORIZATION_STATUS PO_STATUS,
       TO_CHAR(ph.APPROVED_DATE,'DD-MON-YYYY,HH24:MI:SS') APPROVED_DATE,
       TO_CHAR(ph.CREATION_DATE,'DD-MON-YYYY,HH24:MI:SS') PO_CREATION_DATE,
       pl.unit_price UNIT_PRICE,
       pl.quantity QUANTITY,
       pl.UNIT_MEAS_LOOKUP_CODE UOM,
       (pl.unit_price * pl.quantity) BASIC_AMOUNT,
       nvl({_PO_GST}, 0) + (nvl(pl.unit_price,0) * nvl(pl.quantity,0)) PO_AMOUNT,
       pl.ITEM_DESCRIPTION ITEM_DESCRIPTION,
       sup.vendor_name SUPPLIER_NAME,
       sup.segment1 SUPPLIER_NUMBER,
       pvs.vendor_site_code SUPPLIER_SITE,
       msi.segment1 ITEM_NUMBER,
       ood.ORGANIZATION_NAME ORGANIZATION_NAME,
       ood.ORGANIZATION_CODE ORGANIZATION_CODE,
       gcc.segment3 LOCATION_CODE,
       {_PO_GST} GST_AMOUNT
  FROM po_headers_all ph,
       po_lines_all pl,
       po_line_locations_all Pll,
       po_distributions_all pd,
       ap_invoices_all aia,
       ap_invoice_distributions_all aid,
       ap_suppliers sup,
       mtl_system_items_b msi,
       org_organization_definitions ood,
       po_vendor_sites_all pvs,
       GL_CODE_COMBINATIONS gcc
 WHERE ph.po_header_id = pl.po_header_id
   AND pl.po_line_id = pll.po_line_id
   AND pll.line_location_id = pd.line_location_id
   AND aid.po_distribution_id(+) = pd.po_distribution_id
   AND aia.invoice_id(+) = aid.invoice_id
   AND ph.AUTHORIZATION_STATUS IN ('APPROVED', 'OPEN')
   AND ph.CLOSED_CODE IS NULL
   AND aia.po_header_id IS NULL
   AND aia.INVOICE_NUM IS NULL
   AND sup.vendor_id = ph.vendor_id
   AND msi.inventory_item_id = pl.item_id
   AND pd.destination_organization_id = msi.organization_id (+)
   AND ood.organization_id = pd.destination_organization_id
   AND ph.vendor_site_id = pvs.vendor_site_id
   AND gcc.CODE_COMBINATION_ID (+) = pd.CODE_COMBINATION_ID
   AND msi.segment1 like 'EXP%'
   AND ood.ORGANIZATION_NAME = NVL (:P_ORG_NAME, ood.ORGANIZATION_NAME)
   AND ph.CREATION_DATE BETWEEN NVL (:P_FROM, ph.CREATION_DATE) AND NVL (:P_TO, ph.CREATION_DATE)
 ORDER BY 1
"""

# ap_period_close_pkg's c_get_all_orgs, then the four invoice inserts of get_unposted_transactions.
_UNPOSTED_CTE = """
WITH orgs AS (
    SELECT aspa.org_id, aspa.when_to_account_pmt
      FROM hr_operating_units hou, ap_system_parameters_all aspa
     WHERE aspa.org_id = hou.organization_id
       AND aspa.set_of_books_id = :ledger
       AND TRUNC(SYSDATE) BETWEEN hou.date_from AND NVL(hou.date_to, TRUNC(SYSDATE))
),
unposted AS (
    -- distributions not yet accounted
    SELECT ai.invoice_id, ai.invoice_num, ai.invoice_date, ai.invoice_currency_code, ai.invoice_amount,
           ai.doc_sequence_value, ai.voucher_num, aid.org_id, ai.party_id, ai.vendor_id
      FROM ap_invoices_all ai, ap_invoice_distributions_all aid, orgs o
     WHERE ai.invoice_id = aid.invoice_id
       AND aid.accounting_date BETWEEN :period_start AND :period_end
       AND aid.posted_flag IN ('N', 'S', 'P')
       AND aid.set_of_books_id = :ledger
       AND aid.org_id = o.org_id
       AND ai.approval_ready_flag <> 'S'
       AND NOT EXISTS (SELECT 1 FROM ap_payment_history_all aph
                        WHERE aph.accounting_event_id = aid.accounting_event_id
                          AND ai.invoice_type_lookup_code = 'INTEREST'
                          AND NVL(o.when_to_account_pmt, 'ALWAYS') = 'CLEARING ONLY'
                          AND aph.transaction_type NOT IN ('PAYMENT CLEARING', 'PAYMENT UNCLEARING'))
    UNION
    SELECT ai.invoice_id, ai.invoice_num, ai.invoice_date, ai.invoice_currency_code, ai.invoice_amount,
           ai.doc_sequence_value, ai.voucher_num, aid.org_id, ai.party_id, ai.vendor_id
      FROM ap_invoices_all ai, ap_invoice_distributions_all aid, orgs o
     WHERE ai.invoice_id = aid.invoice_id
       AND aid.accounting_date BETWEEN :period_start AND :period_end
       AND aid.posted_flag IN ('N', 'S', 'P')
       AND aid.bc_event_id IS NOT NULL
       AND NVL(aid.encumbered_flag, 'N') IN ('N', 'H', 'P')
       AND aid.set_of_books_id = :ledger
       AND aid.org_id = o.org_id
       AND ai.approval_ready_flag <> 'S'
       AND NOT EXISTS (SELECT 1 FROM ap_payment_history_all aph
                        WHERE aph.accounting_event_id = aid.accounting_event_id
                          AND ai.invoice_type_lookup_code = 'INTEREST'
                          AND NVL(o.when_to_account_pmt, 'ALWAYS') = 'CLEARING ONLY'
                          AND aph.transaction_type NOT IN ('PAYMENT CLEARING', 'PAYMENT UNCLEARING'))
    UNION
    -- self-assessed tax distributions not yet accounted
    SELECT ai.invoice_id, ai.invoice_num, ai.invoice_date, ai.invoice_currency_code, ai.invoice_amount,
           ai.doc_sequence_value, ai.voucher_num, astd.org_id, ai.party_id, ai.vendor_id
      FROM ap_invoices_all ai, ap_self_assessed_tax_dist_all astd, orgs o
     WHERE ai.invoice_id = astd.invoice_id
       AND astd.accounting_date BETWEEN :period_start AND :period_end
       AND astd.posted_flag IN ('N', 'S', 'P')
       AND astd.set_of_books_id = :ledger
       AND astd.org_id = o.org_id
       AND ai.approval_ready_flag <> 'S'
    UNION
    -- invoice lines that have no distributions
    SELECT ai.invoice_id, ai.invoice_num, ai.invoice_date, ai.invoice_currency_code, ai.invoice_amount,
           ai.doc_sequence_value, ai.voucher_num, ail.org_id, ai.party_id, ai.vendor_id
      FROM ap_invoices_all ai, ap_invoice_lines_all ail, orgs o
     WHERE ai.invoice_id = ail.invoice_id
       AND ail.accounting_date BETWEEN :period_start AND :period_end
       AND NOT EXISTS (SELECT 1 FROM ap_invoice_distributions_all aid
                        WHERE aid.invoice_id = ail.invoice_id
                          AND aid.invoice_line_number = ail.line_number
                          AND aid.org_id = o.org_id)
       AND ail.discarded_flag <> 'Y'
       AND (ail.amount <> 0
            OR (ail.amount = 0 AND (ail.default_dist_ccid IS NOT NULL OR ail.distribution_set_id IS NOT NULL)))
       AND ai.cancelled_date IS NULL
       AND ail.set_of_books_id = :ledger
       AND ail.org_id = o.org_id
       AND ai.approval_ready_flag <> 'S'
    UNION
    -- prepayment history not yet accounted
    SELECT ai.invoice_id, ai.invoice_num, ai.invoice_date, ai.invoice_currency_code, ai.invoice_amount,
           ai.doc_sequence_value, ai.voucher_num, ai.org_id, ai.party_id, ai.vendor_id
      FROM ap_invoices_all ai, ap_prepay_history_all apph, orgs o
     WHERE ai.invoice_id = apph.invoice_id
       AND apph.accounting_date BETWEEN :period_start AND :period_end
       AND apph.posted_flag IN ('N', 'S', 'P')
       AND apph.accounting_event_id IS NOT NULL
       AND ai.set_of_books_id = :ledger
       AND apph.org_id = o.org_id
)
"""

# ap_utilities_pkg.get_invoice_status: 'UNACCOUNTED' when the invoice is validated, else 'UNAPPROVED'.
_INVOICE_STATUS = """(
    SELECT CASE
             WHEN NVL(x.force_revalidation_flag, 'N') = 'Y' THEN 'UNAPPROVED'
             WHEN EXISTS (SELECT 1 FROM ap_invoice_distributions_all d
                           WHERE d.invoice_id = x.invoice_id AND d.match_status_flag = 'N')
               OR (EXISTS (SELECT 1 FROM ap_invoice_distributions_all d
                            WHERE d.invoice_id = x.invoice_id AND d.match_status_flag IS NULL)
                   AND EXISTS (SELECT 1 FROM ap_invoice_distributions_all d
                                WHERE d.invoice_id = x.invoice_id AND d.match_status_flag IN ('T', 'A')))
               OR (x.cancelled_date IS NULL
                   AND EXISTS (SELECT 1 FROM ap_invoice_lines_all l
                                WHERE l.invoice_id = x.invoice_id AND l.amount <> 0
                                  AND NOT EXISTS (SELECT 1 FROM ap_invoice_distributions_all d
                                                   WHERE d.invoice_id = x.invoice_id
                                                     AND d.invoice_line_number = l.line_number)))
               THEN 'UNAPPROVED'
             WHEN EXISTS (SELECT 1 FROM ap_invoice_distributions_all d
                           WHERE d.invoice_id = x.invoice_id AND d.match_status_flag = 'T')
               THEN CASE WHEN NVL((SELECT MAX(f.purch_encumbrance_flag) FROM financials_system_params_all f
                                    WHERE NVL(f.org_id, -99) = NVL(x.org_id, -99)), 'N') = 'Y'
                         THEN 'UNAPPROVED' ELSE 'UNACCOUNTED' END
             WHEN EXISTS (SELECT 1 FROM ap_invoice_distributions_all d
                           WHERE d.invoice_id = x.invoice_id AND d.match_status_flag = 'A')
               THEN 'UNACCOUNTED'
             ELSE 'UNAPPROVED'
           END
      FROM ap_invoices_all x
     WHERE x.invoice_id = ai.invoice_id
)"""

# APXUATR's Q_UNACCT_INVS; "unposted" stands where it read ap_period_close_excps_gt.
UNACCOUNTED_SQL = _UNPOSTED_CTE + f"""
SELECT /*+ NO_MERGE (ai) */ UPPER(decode(asp.SORT_BY_ALTERNATE_FIELD, 'Y',
           nvl(ap.vendor_name_alt, nvl(ap.vendor_name, hp.party_name)), nvl(ap.vendor_name, hp.party_name)))
           upp_vend_name_inv,
       ap.segment1 vendor_num_inv,
       ASSA.VENDOR_SITE_CODE vendor_site_code,
       ai.invoice_num invoice_num,
       nvl(to_char(ai.doc_sequence_value), ai.voucher_num) voucher_num,
       ai.invoice_id invoice_id,
       to_char(ai.invoice_date,'DD-Mon-RRRR') invoice_date,
       ai.invoice_currency_code invoice_curr_code,
       ph.segment1 po_number,
       nvl(ai.invoice_amount,0) invoice_amt,
       decode(ahc.postable_flag,'N',ah.hold_lookup_code, '') hold_code,
       alc.displayed_field exception_inv,
       nvl(ap.vendor_name, hp.party_name) vendor_name_inv,
       fc.precision precision,
       AIA.GL_DATE,
       AIA.creation_date,
       (SELECT user_name FROM fnd_user WHERE user_id = AIA.created_by) CREATED_BY
  FROM (SELECT DISTINCT * FROM unposted) ai,
       ap_holds_all ah,
       ap_hold_codes ahc,
       ap_lookup_codes alc,
       po_line_locations_all pll,
       po_headers_all ph,
       ap_suppliers ap,
       hz_parties hp,
       ap_system_parameters_all asp,
       fnd_currencies fc,
       ap_supplier_sites_all ASSA,
       ap_invoices_all AIA
 WHERE ai.vendor_id = ap.vendor_id (+)
   AND ai.party_id = hp.party_id
   AND ai.invoice_id = ah.invoice_id
   AND pll.po_header_id = ph.po_header_id(+)
   AND ah.line_location_id = pll.line_location_id(+)
   AND ah.hold_lookup_code = ahc.hold_lookup_code
   AND (ah.release_lookup_code is null and ahc.postable_flag = 'N' and ah.hold_lookup_code is not null
        and alc.lookup_type = 'HOLD CODE' and alc.lookup_code = ah.hold_lookup_code)
   AND ai.org_id = asp.org_id
   AND asp.base_currency_code = fc.currency_code
   AND ap.vendor_id = ASSA.vendor_id
   AND ai.invoice_num = AIA.invoice_num
   AND AIA.vendor_site_id = ASSA.vendor_site_id
UNION
SELECT /*+ NO_MERGE (ai) */ upper(decode(asp.SORT_BY_ALTERNATE_FIELD, 'Y',
           nvl(ap.vendor_name_alt, nvl(ap.vendor_name, hp.party_name)), nvl(ap.vendor_name, hp.party_name)))
           upp_vend_name_inv,
       ap.segment1 vendor_num_inv,
       ASSA.VENDOR_SITE_CODE vendor_site_code,
       ai.invoice_num invoice_num,
       nvl(to_char(ai.doc_sequence_value), ai.voucher_num) voucher_num,
       ai.invoice_id invoice_id,
       to_char(ai.invoice_date,'DD-Mon-RRRR') invoice_date,
       ai.invoice_currency_code invoice_curr_code,
       null po_number,
       nvl(ai.invoice_amount,0) invoice_amt,
       null hold_code,
       alc.displayed_field exception_inv,
       nvl(ap.vendor_name, hp.party_name) vendor_name_inv,
       fc.precision precision,
       AIA.GL_DATE,
       AIA.creation_date,
       (SELECT user_name FROM fnd_user WHERE user_id = AIA.created_by) CREATED_BY
  FROM (SELECT DISTINCT * FROM unposted) ai,
       ap_suppliers ap,
       hz_parties hp,
       ap_system_parameters_all asp,
       fnd_currencies fc,
       ap_lookup_codes alc,
       ap_supplier_sites_all ASSA,
       ap_invoices_all AIA
 WHERE ai.vendor_id = ap.vendor_id (+)
   AND ap.vendor_id = ASSA.vendor_id
   AND ai.party_id = hp.party_id
   AND (not exists (select 1 from ap_holds_all ah1, ap_hold_codes ahc1
                     where ah1.release_lookup_code is null and ahc1.postable_flag = 'N'
                       and ahc1.hold_lookup_code = ah1.hold_lookup_code and ah1.invoice_id = AI.invoice_id))
   AND ai.org_id = asp.org_id
   AND asp.base_currency_code = fc.currency_code
   AND alc.lookup_type = 'NLS TRANSLATION'
   AND alc.lookup_code = {_INVOICE_STATUS}
   AND ai.invoice_num = AIA.invoice_num
   AND AIA.vendor_site_id = ASSA.vendor_Site_id
 ORDER BY exception_inv, upp_vend_name_inv, invoice_date, invoice_num
"""


# ── Fetching ─────────────────────────────────────────────────────────────────

def _number_text(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return _number_text(value)
    return str(value)


def _decimal_numbers(cursor, metadata):
    """Read NUMBER columns as exact decimals (amounts must not pick up float noise)."""
    if metadata.type_code is oracledb.DB_TYPE_NUMBER:
        return cursor.var(Decimal, arraysize=cursor.arraysize)
    return None


class _Erp:
    """One read-only ERP connection for a report run, cancellable through the job's Cancel button."""

    def __init__(self, cancel_event=None):
        self._cancel_event = cancel_event

    def __enter__(self):
        config = erp_ageing.oracle_config()
        _init_oracle_client(config.instant_client_dir)
        self._conn = _connect_oracle(config)
        self._stop, self._watcher = _start_cancel_watcher(self._conn, self._cancel_event)
        with self._conn.cursor() as cursor:
            cursor.execute("ALTER SESSION SET current_schema = APPS")
        return self

    def __exit__(self, *_exc):
        self._stop.set()
        if self._watcher is not None:
            self._watcher.join(timeout=2)
        self._conn.close()

    def query(self, sql: str, **binds) -> tuple[list[str], list[tuple]]:
        if cancel_requested():
            raise JobCancelled("ERP fetch cancelled")
        try:
            with self._conn.cursor() as cursor:
                cursor.arraysize = 5000
                cursor.prefetchrows = 5001
                cursor.outputtypehandler = _decimal_numbers
                cursor.execute(sql, binds)
                names = [column[0].upper() for column in cursor.description]
                return names, cursor.fetchall()
        except oracledb.Error as exc:
            if cancel_requested():
                raise JobCancelled("ERP fetch cancelled") from exc
            raise JobUserError(f"The ERP could not run the report query: {exc}") from exc


def _midnight(day: _dt.date) -> _dt.datetime:
    return _dt.datetime.combine(day, _dt.time())


def fetch_mrn(start: _dt.date, end: _dt.date, cancel_event=None, booked_until: _dt.date | None = None) -> list[list[str]]:
    """Receipts created from ``start`` to ``end`` (both included) that have no invoice booked (GL date) up to
    ``booked_until`` - an invoice booked after that day does not clear a receipt. Without it, ``end`` is used."""
    with _Erp(cancel_event) as erp:
        _, rows = erp.query(MRN_SQL, P_START_DATE=_midnight(start), P_END_DATE=_midnight(end),
                            P_BOOKED_DATE=_midnight(booked_until or end))
    return [[_text(value) for value in row] + [""] for row in rows]


def fetch_po(start: _dt.date, end: _dt.date, cancel_event=None,
             organization: str | None = None) -> list[list[str]]:
    """Expense POs without an invoice, created between the two dates, of one organization or (None) of all. Like
    the ERP report, both dates are taken at 00:00, so POs raised during the To date itself are not included."""
    with _Erp(cancel_event) as erp:
        # one organization is picked out here: asked for by name the ERP takes about 40 times as long (86s for one,
        # 2s for all of them, 14 Dec 2026) for exactly the same rows
        names, rows = erp.query(PO_SQL, P_FROM=_midnight(start), P_TO=_midnight(end), P_ORG_NAME=None)
    index = {name: position for position, name in enumerate(names)}
    if organization:
        rows = [row for row in rows if row[index["ORGANIZATION_NAME"]] == organization]
    out = []
    for row in rows:
        cells = [_text(row[index[column]]) for _, column in PO_COLUMNS]
        cells[-1] = cells[-1] or "0"          # the report prints a missing GST amount as 0
        out.append(cells)
    return out


def _ledger_id(erp: _Erp) -> int:
    _, rows = erp.query("SELECT set_of_books_id FROM gl_sets_of_books WHERE name = :name", name=LEDGER_NAME)
    if not rows:
        raise JobUserError(f"The ledger '{LEDGER_NAME}' was not found in the ERP.")
    return int(rows[0][0])


def _unaccounted_cells(names: list[str], row: tuple) -> list[str]:
    value = dict(zip(names, row))
    precision = int(value["PRECISION"] if value["PRECISION"] is not None else 2)
    amount = Decimal(value["INVOICE_AMT"]).quantize(Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP)
    short_date = lambda day: day.strftime("%d-%b-%y").upper() if day else ""   # noqa: E731
    return [
        _text(value["VENDOR_NAME_INV"]), _text(value["VENDOR_NUM_INV"]), _text(value["VENDOR_SITE_CODE"]),
        _text(value["INVOICE_NUM"]), _text(value["VOUCHER_NUM"]), _text(value["INVOICE_DATE"]),
        _text(value["INVOICE_CURR_CODE"]), short_date(value["GL_DATE"]), short_date(value["CREATION_DATE"]),
        _text(value["CREATED_BY"]), f"{amount:,.{precision}f}", _text(value["PO_NUMBER"]),
        _text(value["EXCEPTION_INV"]),
    ]


def fetch_unaccounted(periods: list[str], cancel_event=None, on_period=None) -> list[tuple[str, list[list[str]]]]:
    """[(period name, rows)] for GL periods such as "Sep-26", in the order given. ``on_period`` is told each
    period as its read begins."""
    results = []
    with _Erp(cancel_event) as erp:
        ledger = _ledger_id(erp)
        for period in periods:
            if on_period:
                on_period(period)
            _, dates = erp.query(
                "SELECT start_date, end_date FROM gl_period_statuses WHERE period_name = :period "
                "AND application_id = 200 AND set_of_books_id = :ledger", period=period, ledger=ledger)
            if not dates:
                raise JobUserError(f"The ERP has no accounting period called '{period}'.")
            results.append((period, _unaccounted_rows(erp, ledger, dates[0][0], dates[0][1])))
    return results


def fetch_unaccounted_dates(start: _dt.date, end: _dt.date, cancel_event=None,
                            on_period=None) -> list[tuple[str, list[list[str]]]]:
    """The same report by accounting dates (the program's From / To Accounting Date): read one accounting period
    at a time, each cut to the chosen days, so that every row keeps the period it is counted in."""
    results = []
    with _Erp(cancel_event) as erp:
        ledger = _ledger_id(erp)
        _, periods = erp.query(
            "SELECT period_name, start_date, end_date FROM gl_period_statuses "
            "WHERE application_id = 200 AND set_of_books_id = :ledger AND adjustment_period_flag = 'N' "
            "AND start_date <= :last AND end_date >= :first ORDER BY start_date",
            ledger=ledger, first=_midnight(start), last=_midnight(end))
        if not periods:
            raise JobUserError("The ERP has no accounting period for those dates.")
        for name, period_start, period_end in periods:
            if on_period:
                on_period(name)
            results.append((name, _unaccounted_rows(
                erp, ledger, max(period_start, _midnight(start)), min(period_end, _midnight(end)))))
    return results


def _unaccounted_rows(erp: _Erp, ledger: int, first: _dt.datetime, last: _dt.datetime) -> list[list[str]]:
    names, rows = erp.query(UNACCOUNTED_SQL, ledger=ledger, period_start=first, period_end=last)
    return [_unaccounted_cells(names, row) for row in rows]


def fetch_organizations(cancel_event=None) -> list[str]:
    """The choices of the Expense PO program's "Organization Name" parameter (value set "RDC Org Name")."""
    with _Erp(cancel_event) as erp:
        _, rows = erp.query("SELECT DISTINCT organization_name FROM org_organization_definitions ORDER BY 1")
    return [str(name) for (name,) in rows if name]


# ── Saving in the ERP export's shape ─────────────────────────────────────────

def _row(cells) -> str:
    return "<tr>" + "".join(f"<td>{html.escape(cell)}</td>" for cell in cells) + "</tr>"


def write_export(path: str | Path, headers: list[str], rows: list[list[str]], *, period: str | None = None) -> None:
    """Save rows the way the ERP report's .xls holds them: MRN / PO as one table with the column headings
    first; Unaccounted (give ``period``) with the Period Name block and the section title above them."""
    with open(path, "w", encoding="utf-8", newline="\n") as out:
        out.write('<html><head><meta http-equiv="Content-Type" content="text/html; charset=UTF-8"/></head><body>\n')
        if period is not None:
            out.write(f"<table>{_row(['Period Name:', period])}</table>\n")
        out.write("<table>\n")
        if period is not None:
            out.write(f'<tr><td colspan="{len(headers)}">Unaccounted Invoices</td></tr>\n')
        out.write(_row(headers) + "\n")
        for cells in rows:
            out.write(_row(cells) + "\n")
        out.write("</table></body></html>\n")
