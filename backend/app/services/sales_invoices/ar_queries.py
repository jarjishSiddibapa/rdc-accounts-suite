"""Invoices without a batch record: the data of the printed invoice read from the standard AR tables instead.

Same statements as the desktop app (invoice_pdf_from_ar.py). Fields that exist only on a batch record (vehicle, batch
no., mix details, time, order and cumulative quantity) are not read: nothing is invented.
"""

from __future__ import annotations

# Address expressions are the ones of q1.sql, driven by the invoice's own bill-to / ship-to sites.
ADDRESS = """{a}.ADDRESS1 || DECODE({a}.ADDRESS2, NULL, '', CHR(10))
         || {a}.ADDRESS2 || DECODE({a}.ADDRESS3, NULL, '', CHR(10))
         || {a}.ADDRESS3 || DECODE({a}.ADDRESS4, NULL, '', CHR(10))
         || {a}.ADDRESS4 || DECODE({a}.CITY, NULL, '', CHR(10))
         || {a}.CITY || DECODE({a}.STATE, NULL, '', ',')
         || {a}.STATE || DECODE({a}.POSTAL_CODE, '', ',') || '{gap}' || {a}.POSTAL_CODE"""


def reg(column: str, site: str, where: str, current: bool = True) -> str:
    """Customer GST / PAN registration of one account site (the sub-query q1.sql uses)."""
    dates = ("AND TRUNC(SYSDATE) BETWEEN r.EFFECTIVE_FROM AND NVL(r.EFFECTIVE_TO, TRUNC(SYSDATE) + 1)" if current
             else "AND r.EFFECTIVE_TO IS NULL")
    return f"""(SELECT r.{column} FROM apps.JAI_PARTY_REG_LINES r
          WHERE r.PARTY_REG_ID IN (SELECT b.PARTY_REG_ID FROM apps.JAI_PARTY_REGS b
                 WHERE b.PARTY_ID = t.BILL_TO_CUSTOMER_ID AND b.PARTY_SITE_ID = {site}.CUST_ACCT_SITE_ID
                   AND b.PARTY_TYPE_CODE = 'THIRD_PARTY_SITE')
            AND {where} {dates} AND r.LINE_CONTEXT = 'REGISTRATIONS' AND ROWNUM = 1)"""


GST = "r.REGIME_ID = 10000 AND r.REGISTRATION_TYPE_CODE = 'GST'"
PAN2 = "r.SEC_REGISTRATION_TYPE_CODE = 'PAN'"
PAN1 = "r.REGISTRATION_TYPE_CODE IN ('PAN')"


def header_sql() -> str:
    bill_gst, ship_gst = reg("REGISTRATION_NUMBER", "sb", GST), reg("REGISTRATION_NUMBER", "ss", GST)
    return f"""SELECT DISTINCT j.TAX_INVOICE_NUM, t.CUSTOMER_TRX_ID, t.TRX_NUMBER, t.TRX_DATE, t.PURCHASE_ORDER,
       t.INTERFACE_HEADER_CONTEXT CONTEXT_NAME, t.INTERFACE_HEADER_ATTRIBUTE1 INTERFACE_ORDER,
       src.NAME BATCH_SOURCE, ty.NAME TRX_TYPE,
       (SELECT SUM(ps.AMOUNT_DUE_ORIGINAL) FROM apps.AR_PAYMENT_SCHEDULES_ALL ps
         WHERE ps.CUSTOMER_TRX_ID = t.CUSTOMER_TRX_ID) INVOICE_AMOUNT,
       (SELECT COUNT(*) FROM apps.RA_CUSTOMER_TRX_LINES_ALL l
         WHERE l.CUSTOMER_TRX_ID = t.CUSTOMER_TRX_ID AND l.LINE_TYPE = 'LINE') LINE_COUNT,
       (SELECT SUM(l.EXTENDED_AMOUNT) FROM apps.RA_CUSTOMER_TRX_LINES_ALL l
         WHERE l.CUSTOMER_TRX_ID = t.CUSTOMER_TRX_ID AND l.LINE_TYPE = 'TAX') AR_TAX,
       ood.ORGANIZATION_CODE ORG_ID, ood.ORGANIZATION_ID, haou.ATTRIBUTE5 OCI_CIRT,
       hla.ADDRESS_LINE_1 || ',' || hla.ADDRESS_LINE_2 || ',' || hla.ADDRESS_LINE_3 || ',' || 'Dist-' || hla.LOC_INFORMATION15 ORG_ADDR1,
       hla.LOC_INFORMATION16 || ',' || 'PIN -' || hla.POSTAL_CODE ORG_ADDR2,
       hla.TELEPHONE_NUMBER_1 PLANT_PHONE_NUMBER,
       acc.ACCOUNT_NUMBER CUST_CODE, party.PARTY_NAME CUST_NAME,
       NVL(psb.ATTRIBUTE1, 'YES') TRUCKWISE_FLAG,
       lb.STATE BILL_TO_STATE, ls.STATE SHIP_TO_STATE, ls.CITY PLACE_OF_SUPPLY,
       {ADDRESS.format(a="lb", gap=" ")} BILL_TO_ADD1,
       {ADDRESS.format(a="ls", gap="")} SHIP_DEL_ADD,
       term.NAME PAYMENT_TERM,
       {bill_gst} CSTMR_GST_NUMBER,
       NVL({ship_gst}, {bill_gst}) CSTMR_GST_NUMBER1,
       NVL({reg("SECONDARY_REGISTRATION_NUMBER", "sb", PAN2)},
           {reg("REGISTRATION_NUMBER", "sb", PAN1)}) CSTMR_PAN_NUMBER,
       NVL(NVL({reg("SECONDARY_REGISTRATION_NUMBER", "ss", PAN2)},
               {reg("SECONDARY_REGISTRATION_NUMBER", "sb", PAN2)}),
           NVL({reg("REGISTRATION_NUMBER", "ss", PAN1)},
               {reg("REGISTRATION_NUMBER", "sb", PAN1)})) CSTMR_PAN_NUMBER1,
       SUBSTR({reg("REGISTRATION_NUMBER", "sb", GST, False)}, 1, 2) ORG_CODE,
       COALESCE(SUBSTR({reg("REGISTRATION_NUMBER", "ss", GST, False)}, 1, 2),
                (SELECT MAX(v.MEANING) FROM apps.FND_LOOKUP_VALUES v WHERE v.LOOKUP_TYPE = 'JA_IN_STATE_CODE'
                    AND UPPER(v.DESCRIPTION) = UPPER(ls.STATE)),
                SUBSTR({reg("REGISTRATION_NUMBER", "sb", GST, False)}, 1, 2)) ORG_CODE_1,
       (SELECT e.EXEMPTION_NUM FROM apps.JAI_PARTY_REGS_V pr JOIN apps.JAI_PARTY_REG_LINES e ON e.PARTY_REG_ID = pr.PARTY_REG_ID
         WHERE e.LINE_CONTEXT = 'EXEMPTION' AND pr.PARTY_CLASS_CODE = 'CUSTOMER' AND pr.PARTY_NUMBER = acc.ACCOUNT_NUMBER
           AND pr.PARTY_SITE_ID = sb.CUST_ACCT_SITE_ID AND e.EFFECTIVE_FROM <= t.TRX_DATE
           AND (e.EFFECTIVE_TO >= t.TRX_DATE OR e.EFFECTIVE_TO IS NULL) AND ROWNUM = 1) EXEMPTION_NUM
  FROM apps.JAI_TAX_DET_FACTORS j
  JOIN apps.RA_CUSTOMER_TRX_ALL t ON t.CUSTOMER_TRX_ID = j.TRX_ID
  LEFT JOIN apps.RA_BATCH_SOURCES_ALL src ON src.BATCH_SOURCE_ID = t.BATCH_SOURCE_ID AND src.ORG_ID = t.ORG_ID
  LEFT JOIN apps.RA_CUST_TRX_TYPES_ALL ty ON ty.CUST_TRX_TYPE_ID = t.CUST_TRX_TYPE_ID AND ty.ORG_ID = t.ORG_ID
  JOIN apps.ORG_ORGANIZATION_DEFINITIONS ood ON ood.ORGANIZATION_ID = j.ORGANIZATION_ID
  JOIN apps.HR_ALL_ORGANIZATION_UNITS haou ON haou.ORGANIZATION_ID = ood.ORGANIZATION_ID
  JOIN apps.HR_LOCATIONS_ALL hla ON hla.LOCATION_ID = haou.LOCATION_ID
  JOIN apps.HZ_CUST_ACCOUNTS acc ON acc.CUST_ACCOUNT_ID = t.BILL_TO_CUSTOMER_ID
  JOIN apps.HZ_PARTIES party ON party.PARTY_ID = acc.PARTY_ID
  JOIN apps.HZ_CUST_SITE_USES_ALL ub ON ub.SITE_USE_ID = t.BILL_TO_SITE_USE_ID
  JOIN apps.HZ_CUST_ACCT_SITES_ALL sb ON sb.CUST_ACCT_SITE_ID = ub.CUST_ACCT_SITE_ID
  JOIN apps.HZ_PARTY_SITES psb ON psb.PARTY_SITE_ID = sb.PARTY_SITE_ID
  JOIN apps.HZ_LOCATIONS lb ON lb.LOCATION_ID = psb.LOCATION_ID
  JOIN apps.HZ_CUST_SITE_USES_ALL us ON us.SITE_USE_ID = NVL(t.SHIP_TO_SITE_USE_ID, t.BILL_TO_SITE_USE_ID)
  JOIN apps.HZ_CUST_ACCT_SITES_ALL ss ON ss.CUST_ACCT_SITE_ID = us.CUST_ACCT_SITE_ID
  JOIN apps.HZ_PARTY_SITES pss ON pss.PARTY_SITE_ID = ss.PARTY_SITE_ID
  JOIN apps.HZ_LOCATIONS ls ON ls.LOCATION_ID = pss.LOCATION_ID
  LEFT JOIN apps.RA_TERMS_VL term ON term.TERM_ID = t.TERM_ID
 WHERE j.ENTITY_CODE = 'TRANSACTIONS' AND j.TAX_INVOICE_NUM IN ({{values}})"""


LINES_SQL = """SELECT j.TAX_INVOICE_NUM, l.CUSTOMER_TRX_ID, l.CUSTOMER_TRX_LINE_ID, l.LINE_NUMBER, l.DESCRIPTION,
       l.UOM_CODE, NVL(l.QUANTITY_INVOICED, l.QUANTITY_CREDITED) QUANTITY, l.UNIT_SELLING_PRICE, l.EXTENDED_AMOUNT,
       l.INTERFACE_LINE_CONTEXT CONTEXT_NAME, l.INTERFACE_LINE_ATTRIBUTE6 ORDER_LINE_ID,
       (SELECT MAX(v.HSN_CODE) FROM apps.JAI_TAX_DET_FCT_LINES_V v WHERE v.TRX_ID = l.CUSTOMER_TRX_ID
           AND v.TRX_LINE_ID = l.CUSTOMER_TRX_LINE_ID AND v.ENTITY_CODE = 'TRANSACTIONS') HSN_CODE
  FROM apps.JAI_TAX_DET_FACTORS j
  JOIN apps.RA_CUSTOMER_TRX_LINES_ALL l ON l.CUSTOMER_TRX_ID = j.TRX_ID AND l.CUSTOMER_TRX_LINE_ID = j.TRX_LINE_ID
   AND l.LINE_TYPE = 'LINE'
 WHERE j.ENTITY_CODE = 'TRANSACTIONS' AND j.TAX_INVOICE_NUM IN ({values})
 ORDER BY j.TAX_INVOICE_NUM, l.LINE_NUMBER"""

TAX_SQL = """SELECT j.TAX_INVOICE_NUM, x.TRX_LINE_ID, x.TAX_LINE_ID, x.TAX_RATE_CODE, x.TAX_RATE_PERCENTAGE,
       x.ROUNDED_TAX_AMT_TRX_CURR TAX_AMOUNT, x.FIRST_PARTY_PRIMARY_REG_NUM OUR_GSTIN
  FROM apps.JAI_TAX_DET_FACTORS j
  JOIN apps.JAI_TAX_LINES x ON x.TRX_ID = j.TRX_ID AND x.TRX_LINE_ID = j.TRX_LINE_ID AND x.ENTITY_CODE = 'TRANSACTIONS'
 WHERE j.ENTITY_CODE = 'TRANSACTIONS' AND j.TAX_INVOICE_NUM IN ({values})"""

ORDER_SQL = """SELECT j.TAX_INVOICE_NUM, l.CUSTOMER_TRX_LINE_ID, h.ORDER_NUMBER, h.ATTRIBUTE4 TYPE_OF_WORK,
       ol.LINE_NUMBER, ol.SHIPMENT_NUMBER,
       (SELECT SUM(x.ORDERED_QUANTITY) FROM apps.OE_ORDER_LINES_ALL x
         WHERE x.HEADER_ID = ol.HEADER_ID AND x.LINE_NUMBER = ol.LINE_NUMBER) ORDER_QTY,
       (SELECT SUM(x.SHIPPED_QUANTITY) FROM apps.OE_ORDER_LINES_ALL x
         WHERE x.HEADER_ID = ol.HEADER_ID AND x.SHIPMENT_NUMBER <= ol.SHIPMENT_NUMBER) SHIPPED_TO_DATE
  FROM apps.JAI_TAX_DET_FACTORS j
  JOIN apps.RA_CUSTOMER_TRX_LINES_ALL l ON l.CUSTOMER_TRX_ID = j.TRX_ID AND l.CUSTOMER_TRX_LINE_ID = j.TRX_LINE_ID
   AND l.LINE_TYPE = 'LINE' AND l.INTERFACE_LINE_CONTEXT = 'ORDER ENTRY'
  JOIN apps.OE_ORDER_LINES_ALL ol ON ol.LINE_ID = TO_NUMBER(l.INTERFACE_LINE_ATTRIBUTE6)
  JOIN apps.OE_ORDER_HEADERS_ALL h ON h.HEADER_ID = ol.HEADER_ID
 WHERE j.ENTITY_CODE = 'TRANSACTIONS' AND j.TAX_INVOICE_NUM IN ({values})"""

P_HEADER = ("AR invoice header, plant, bill-to / ship-to party, GST / PAN registrations and payment term (invoices "
            "without a batch record)")
P_LINES = "AR invoice lines (description, quantity, price, amount) and HSN code"
P_TAX = "GST tax lines of each AR invoice line (rate, amount, RDC GSTIN)"
P_EINV = ("e-Invoice data printed on the PDF (IRN, acknowledgement, e-way bill, QR) and e-invoice total used for "
          "checking")
P_ORDER = "Sales order behind an AR invoice line (type of work, quantities), for sales-order invoices"


def collect(erp, numbers: list[str]) -> dict[str, dict]:
    """-> {gst number: {'h': header, 'lines': [...], 'tax': [...], 'einv': [...], 'order': {line id: row}}}"""
    from .erp import _marks, chunks

    data = {n: {"h": [], "lines": [], "tax": [], "einv": [], "order": {}} for n in numbers}
    for part in chunks(numbers, 500):
        for r in erp.in_list(P_HEADER, header_sql(), part):
            data[r["TAX_INVOICE_NUM"]]["h"].append(r)
        for r in erp.in_list(P_LINES, LINES_SQL, part):
            data[r["TAX_INVOICE_NUM"]]["lines"].append(r)
        for r in erp.in_list(P_TAX, TAX_SQL, part):
            data[r["TAX_INVOICE_NUM"]]["tax"].append(r)
        only, extra = erp.only_records(part)
        marks, binds = _marks("n", part)
        for r in erp.q(P_EINV, f"""SELECT DOCDTLS_NO, IRN, ACK_NO, ACK_DT ACKDATE, EWBNO, EWBDT, QR_CODE_PAYLOAD, VALDTLS_TOTINVVAL
  FROM apps.XXRDC_EINV_AR_IRN_HDR_TBL
 WHERE IRN IS NOT NULL AND DOCDTLS_NO IN ({marks}){only}""", {**binds, **extra},
                       shown_binds=":N0, :N1 ... = the GST invoice numbers being read"):
            data[r["DOCDTLS_NO"]]["einv"].append(r)
        for r in erp.in_list(P_ORDER, ORDER_SQL, part):
            data[r["TAX_INVOICE_NUM"]]["order"][r["CUSTOMER_TRX_LINE_ID"]] = r
    return data
