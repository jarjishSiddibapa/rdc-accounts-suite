"""The SQL of the RDC Bank Reco Application.

``queries.sql`` holds the ERP report's own statements (RDC General Ledger Reconciliation
Report -(Excel)), captured from the database, keyed by their sql_id. The extra statements
below are not part of the ERP report: they look up the parameters, put the rows on the
cut-off date and add the columns the rules need.

``fast_payments`` turns the report's payments statement into one that returns the same rows
much sooner (see its docstring); the tests and the first real run compared the two.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

SQL_FILE = Path(__file__).with_name("queries.sql")

AR_ID, AP_ID, JE_ID, ERR_ID = "ftthqk4jcg2rk", "2q5606kvkd2an", "22nnycth4cfmu", "av2f3sp0fkc35"
FLAGS_ID, LEDGER_ID, BANK_ID = "g9d6byyn2yfr4", "5cq337js6qudg", "fjr1u1tyv6h4c"


@lru_cache(maxsize=1)
def captured() -> dict[str, str]:
    """sql_id -> statement text of the ERP report, read from queries.sql."""
    text = SQL_FILE.read_text(encoding="utf-8")
    pattern = r"-- sql_id (\w+)\n-- =+\n(.*?)\n;"
    return {m.group(1): m.group(2) for m in re.finditer(pattern, text, re.S)}


def recon_view(org_id: int, legal_entity_id: int) -> str:
    """ERP runs the report inside the request's org (MO_GLOBAL), which a read-only login cannot
    set: CE_STATEMENT_RECONCILIATIONS is read from its _ALL table for the bank account's org."""
    return (
        "(SELECT CSR.STATEMENT_LINE_ID, CSR.REFERENCE_TYPE, CSR.REFERENCE_ID, CSR.CREATED_BY, CSR.CREATION_DATE, "
        "CSR.LAST_UPDATED_BY, CSR.LAST_UPDATE_DATE, CSR.JE_HEADER_ID, CSR.ORG_ID, CSR.REFERENCE_STATUS, "
        "CSR.STATUS_FLAG, CSR.ACTION_FLAG, CSR.CURRENT_RECORD_FLAG, CSR.AUTO_RECONCILED_FLAG, CSR.REQUEST_ID, "
        "CSR.PROGRAM_APPLICATION_ID, CSR.PROGRAM_ID, CSR.PROGRAM_UPDATE_DATE, CSR.AMOUNT, CSR.LEGAL_ENTITY_ID "
        f"FROM CE_STATEMENT_RECONCILS_ALL CSR WHERE CSR.ORG_ID = {int(org_id)} OR CSR.LEGAL_ENTITY_ID = {int(legal_entity_id)} "
        "OR CSR.REFERENCE_TYPE IN ('JE_LINE', 'ROI_LINE', 'STATEMENT'))"
    )


def unsecure(sql: str, view: str) -> str:
    """Org-secured objects -> their _ALL tables; FND date helpers (not granted to the read-only
    login; they only turn the as-of date back into a date) -> the date bind."""
    # case-insensitive (the captured SQL writes them in lower case too); not the literal 'AP_CHECKS'
    sql = re.sub(r"(?<!')\bAP_CHECKS\b(?!')", "AP_CHECKS_ALL", sql, flags=re.I)
    sql = re.sub(r"\bAP_SYSTEM_PARAMETERS\b", "AP_SYSTEM_PARAMETERS_ALL", sql, flags=re.I)
    sql = re.sub(r"\bCE_STATEMENT_RECONCILIATIONS\b", lambda _m: view, sql, flags=re.I)
    sql = re.sub(r"(FND_DATE\.CANONICAL_TO_DATE|FND_CONC_DATE\.STRING_TO_DATE)\s*\(\s*:C_AS_OF_DATE\s*\)",
                 ":C_AS_OF_DATE", sql, flags=re.I)
    return sql


def used_binds(sql: str, binds: dict) -> dict:
    """The binds the statement really uses (binds inside commented-out lines are not binds)."""
    live = re.sub(r"--[^\n]*", "", sql)
    return {k: v for k, v in binds.items() if re.search(":" + k + r"\b", live, re.I)}


# ---- the payments statement, made fast ------------------------------------------------------------------------
# The report's payments statement has four parts. Each joins its payments to an "E2" list: the
# latest accounting event of every payment in the ERP, built over ALL events of ALL payments of
# every bank account (and, in part 2, over every event times every transaction entity: that part
# has no join between its two tables). That list is what took about ten minutes.
#
# Every E2 row is grouped by the payment it belongs to, and the outer part only keeps the E2 rows
# of this bank account's payments with the given status, so E2 is restricted here to exactly
# those payments: the groups that are kept are unchanged, so the rows are the same. Part 2's E2
# (no join) gives every payment the same event: the latest event in the ERP up to the cut-off
# date; it is computed once here instead of once per pair of rows.
_BANK_CHECKS = ("SELECT RC.CHECK_ID FROM AP_CHECKS_ALL RC, CE_BANK_ACCT_USES_ALL RU "
                "WHERE RU.BANK_ACCT_USE_ID = RC.CE_BANK_ACCT_USE_ID AND RU.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID "
                "AND RC.STATUS_LOOKUP_CODE IN ({statuses})")
_NEG = "'NEGOTIABLE'"
_OPEN = "'CLEARED', 'STOP INITIATED', 'NEGOTIABLE'"

#
# Payments' accounting is Payables' (application 200, the only application with the entity
# 'AP_PAYMENTS'): an event, its headers and lines belong to the application of their entity. Saying
# so lets the database read only Payables' part of the accounting tables (they are partitioned by
# application) - the largest part of the speed-up.
PAYABLES = 200
_APP = (f"AND entity_code = 'AP_PAYMENTS' AND xte.application_id = {PAYABLES} AND e.application_id = {PAYABLES} "
        f"AND h.application_id = {PAYABLES} AND l.application_id = {PAYABLES}")

_E2_PART1 = """     GROUP  BY xte1.source_id_int_1, xte1.security_id_int_1, xte1.entity_code
     HAVING xte1.entity_code='AP_PAYMENTS') E2"""
_E2_PART1_FAST = (f"       AND  xte1.application_id = {PAYABLES} AND ae.application_id = {PAYABLES}\n"
                  "       AND  xte1.entity_code = 'AP_PAYMENTS'\n"
                  "       AND  xte1.source_id_int_1 IN (" + _BANK_CHECKS.format(statuses=_NEG) + ")\n" + _E2_PART1)

_E2_PART2 = """             (SELECT xte1.source_id_int_1 SOURCE_ID,
      MAX(event_id)  KEEP(DENSE_RANK LAST ORDER BY event_id) ACCOUNTING_EVENT_ID,
      xte1.entity_code source_table
     FROM   xla_events ae,xla.xla_transaction_entities xte1
	where ae.event_date <= FND_DATE.CANONICAL_TO_DATE(:C_AS_OF_DATE)
	group by xte1.source_id_int_1, xte1.entity_code
	having xte1.entity_code='AP_PAYMENTS') e2"""
_E2_PART2_FAST = (
    "             (SELECT xte1.source_id_int_1 SOURCE_ID, LAST_EVENT.ACCOUNTING_EVENT_ID, xte1.entity_code source_table\n"
    "     FROM   xla.xla_transaction_entities xte1,\n"
    "            (SELECT MAX(ae.event_id) ACCOUNTING_EVENT_ID FROM xla_events ae\n"
    "              WHERE ae.event_date <= FND_DATE.CANONICAL_TO_DATE(:C_AS_OF_DATE)) LAST_EVENT\n"
    f"    where xte1.application_id = {PAYABLES} AND xte1.entity_code = 'AP_PAYMENTS'\n"
    "      AND LAST_EVENT.ACCOUNTING_EVENT_ID IS NOT NULL\n"
    "      AND xte1.source_id_int_1 IN (" + _BANK_CHECKS.format(statuses=_OPEN) + ")\n"
    "	group by xte1.source_id_int_1, xte1.entity_code, LAST_EVENT.ACCOUNTING_EVENT_ID) e2")

# part 2's latest event, as a statement of its own (the same expression, with the same cut-off bind once
# unsecure() has turned FND_DATE.CANONICAL_TO_DATE(:C_AS_OF_DATE) into :C_AS_OF_DATE), and the bind that stands for it
_LAST_EVENT_SUBQUERY = ("(SELECT MAX(ae.event_id) ACCOUNTING_EVENT_ID FROM xla_events ae\n"
                        "              WHERE ae.event_date <= FND_DATE.CANONICAL_TO_DATE(:C_AS_OF_DATE)) LAST_EVENT")
_LAST_EVENT_BIND = "(SELECT :P_LAST_EVENT ACCOUNTING_EVENT_ID FROM DUAL) LAST_EVENT"
LAST_EVENT_SQL = ("SELECT MAX(ae.event_id) ACCOUNTING_EVENT_ID FROM xla_events ae\n"
                  " WHERE ae.event_date <= FND_DATE.CANONICAL_TO_DATE(:C_AS_OF_DATE)")

_E2_PART3 = """     GROUP  BY ae.source_id, ae.org_id, ae.source_table
     HAVING ae.source_table='AP_CHECKS') E2"""
_E2_PART3_FAST = ("       AND  ae.source_table = 'AP_CHECKS'\n"
                  "       AND  ae.source_id IN (" + _BANK_CHECKS.format(statuses=_NEG) + ")\n" + _E2_PART3)

_E2_PART4 = """	where ae.accounting_date <= fnd_conc_date.string_to_date(:C_AS_OF_DATE)
	group by ae.source_id, ae.source_table"""
_E2_PART4_FAST = ("	where ae.accounting_date <= fnd_conc_date.string_to_date(:C_AS_OF_DATE)\n"
                  "	  and ae.source_table = 'AP_CHECKS'\n"
                  "	  and ae.source_id IN (" + _BANK_CHECKS.format(statuses=_OPEN) + ")\n"
                  "	group by ae.source_id, ae.source_table")


def fast_payments(sql: str, last_event_known: bool = False) -> str:
    """The report's payments statement with each E2 list restricted to this bank account's
    payments (same rows; see the note above). Raises if the statement is not the one expected.

    ``last_event_known``: part 2's "latest event in the ERP up to the cut-off date" is not worked out inside the
    statement but given as the bind :P_LAST_EVENT (LAST_EVENT_SQL, read once for a run of many banks: it is the
    same number for every bank, and reading it is most of each bank's payments time)."""
    part2 = _E2_PART2_FAST
    if last_event_known:
        if part2.count(_LAST_EVENT_SUBQUERY) != 1:
            raise ValueError("The payments SQL is not the captured one: a part to speed up was not found.")
        part2 = part2.replace(_LAST_EVENT_SUBQUERY, _LAST_EVENT_BIND)
    for old, new in ((_E2_PART1, _E2_PART1_FAST), (_E2_PART2, part2),
                     (_E2_PART3, _E2_PART3_FAST), (_E2_PART4, _E2_PART4_FAST)):
        if sql.count(old) != 1:
            raise ValueError("The payments SQL is not the captured one: a part to speed up was not found.")
        sql = sql.replace(old, new)
    # parts 1 and 2: their payment entity, event, header and lines are Payables'
    outer = re.compile(r"AND entity_code = 'AP_PAYMENTS'(?=\s*\n)")
    if len(outer.findall(sql)) != 2:
        raise ValueError("The payments SQL is not the captured one: a part to speed up was not found.")
    return _FAST_NOTE + outer.sub(_APP, sql)


# sent to Oracle at the top of the payments SQL, so a DBA can tell what it is (no colons: used_binds skips '--' lines)
_FAST_NOTE = (
    "-- RDC Bank Reco Application - the ERP report's payments SQL, made fast (same rows, seconds instead of about ten\n"
    "-- minutes). Each part's E2 list (latest accounting event per payment) is built only for this bank account's\n"
    "-- payments with the status that part keeps (parts 1 and 2 on Payables, application 200). Part 2's E2 has no join,\n"
    "-- so it gives every payment the latest event in the ERP up to the cut-off date; that is read once. Everything else\n"
    "-- is the captured SQL as it is.\n"
)


# ---- extra SQL (not part of the ERP report) -------------------------------------------------------------------
# bank account suggestions for the page (account number, name, bank); every account with a use
ACCOUNTS_SQL = """SELECT ABA.BANK_ACCOUNT_NUM, MAX(ABA.BANK_ACCOUNT_NAME) BANK_ACCOUNT_NAME, MAX(ABB.BANK_NAME) BANK_NAME,
       MAX(ABA.CURRENCY_CODE) CURRENCY_CODE, MAX(ABA.END_DATE) END_DATE
  FROM CE_BANK_ACCOUNTS ABA, CE_BANK_BRANCHES_V ABB
 WHERE ABB.BRANCH_PARTY_ID(+) = ABA.BANK_BRANCH_ID
   AND EXISTS (SELECT 1 FROM CE_BANK_ACCT_USES_ALL CBU WHERE CBU.BANK_ACCOUNT_ID = ABA.BANK_ACCOUNT_ID)
 GROUP BY ABA.BANK_ACCOUNT_NUM
 ORDER BY ABA.BANK_ACCOUNT_NUM"""

LEGAL_ENTITY_SQL = "SELECT MAX(DEFAULT_LEGAL_CONTEXT_ID) LE FROM HR_OPERATING_UNITS WHERE ORGANIZATION_ID = :o"

BANK_SQL = """SELECT ABA.BANK_ACCOUNT_ID, ABA.BANK_ACCOUNT_NUM, ABA.BANK_ACCOUNT_NAME, MIN(CBU.ORG_ID) ORG_ID
  FROM CE_BANK_ACCOUNTS ABA, CE_BANK_ACCT_USES_ALL CBU
 WHERE CBU.BANK_ACCOUNT_ID = ABA.BANK_ACCOUNT_ID
   AND (UPPER(ABA.BANK_ACCOUNT_NUM) = UPPER(:P_ACCOUNT) OR TO_CHAR(ABA.BANK_ACCOUNT_ID) = :P_ACCOUNT)
 GROUP BY ABA.BANK_ACCOUNT_ID, ABA.BANK_ACCOUNT_NUM, ABA.BANK_ACCOUNT_NAME"""

PERIOD_SQL = """SELECT P.START_DATE, P.END_DATE
  FROM GL_PERIODS P, GL_LEDGERS L
 WHERE L.LEDGER_ID = :C_SET_OF_BOOKS_ID AND P.PERIOD_SET_NAME = L.PERIOD_SET_NAME
   AND P.PERIOD_TYPE = L.ACCOUNTED_PERIOD_TYPE AND P.PERIOD_NAME = :P_PERIOD_NAME"""

GL_BALANCE_SQL = """SELECT SUM(NVL(B.BEGIN_BALANCE_DR, 0) - NVL(B.BEGIN_BALANCE_CR, 0)
           + NVL(B.PERIOD_NET_DR, 0) - NVL(B.PERIOD_NET_CR, 0)) GL_CASH_BALANCE
  FROM GL_BALANCES B
 WHERE B.CODE_COMBINATION_ID = :C_ASSET_CC_ID AND B.LEDGER_ID = :C_SET_OF_BOOKS_ID
   AND B.PERIOD_NAME = :P_PERIOD_NAME AND B.ACTUAL_FLAG = 'A'
   AND B.CURRENCY_CODE = :C_GL_CURRENCY_CODE AND B.TEMPLATE_ID IS NULL"""

ACCOUNT_SQL = "SELECT CONCATENATED_SEGMENTS FROM GL_CODE_COMBINATIONS_KFV WHERE CODE_COMBINATION_ID = :C_ASSET_CC_ID"

# status of a payment on the cut-off date, from its payment history up to that date (accounting date): voided if
# cancelled by then; cleared if cleared more often than uncleared by then; else negotiable if created by then.
# Not "the last event": migrated cheques (2012-2016) have the cancel row before the create row. Cheques voided /
# cleared with no such history row use their void / cleared date.
PAY_CUT_EVENT = """(CASE WHEN EXISTS (SELECT 1 FROM AP_PAYMENT_HISTORY_ALL H WHERE H.CHECK_ID = C.CHECK_ID
                          AND H.TRANSACTION_TYPE IN ('PAYMENT CANCELLED', 'REFUND CANCELLED')
                          AND H.ACCOUNTING_DATE <= :C_AS_OF_DATE)
                OR (C.VOID_DATE <= :C_AS_OF_DATE AND NOT EXISTS (SELECT 1 FROM AP_PAYMENT_HISTORY_ALL H
                          WHERE H.CHECK_ID = C.CHECK_ID AND H.TRANSACTION_TYPE IN ('PAYMENT CANCELLED', 'REFUND CANCELLED')))
              THEN 'PAYMENT CANCELLED'
              WHEN (SELECT SUM(DECODE(H.TRANSACTION_TYPE, 'PAYMENT CLEARING', 1, 'PAYMENT UNCLEARING', -1, 0))
                      FROM AP_PAYMENT_HISTORY_ALL H WHERE H.CHECK_ID = C.CHECK_ID AND H.ACCOUNTING_DATE <= :C_AS_OF_DATE) > 0
                OR (C.VOID_DATE IS NULL AND C.CLEARED_DATE <= :C_AS_OF_DATE AND NOT EXISTS (SELECT 1 FROM AP_PAYMENT_HISTORY_ALL H
                          WHERE H.CHECK_ID = C.CHECK_ID AND H.TRANSACTION_TYPE = 'PAYMENT CLEARING'))
              THEN 'PAYMENT CLEARING'
              WHEN EXISTS (SELECT 1 FROM AP_PAYMENT_HISTORY_ALL H WHERE H.CHECK_ID = C.CHECK_ID
                          AND H.ACCOUNTING_DATE <= :C_AS_OF_DATE)
              THEN 'PAYMENT CREATED'
         END)"""

PAY_STATUS_SQL = """SELECT C.CHECK_ID, C.STATUS_LOOKUP_CODE, NVL(L.DISPLAYED_FIELD, C.STATUS_LOOKUP_CODE) STATUS,
       """ + PAY_CUT_EVENT + """ CUT_EVENT
  FROM AP_CHECKS_ALL C, AP_LOOKUP_CODES L
 WHERE L.LOOKUP_TYPE(+) = 'CHECK STATE' AND L.LOOKUP_CODE(+) = C.STATUS_LOOKUP_CODE
   AND C.CHECK_ID IN ({ids})"""

PERIOD_FOR_DATE_SQL = """SELECT P.PERIOD_NAME
  FROM GL_PERIODS P, GL_LEDGERS L, HR_OPERATING_UNITS O
 WHERE O.ORGANIZATION_ID = :P_ORG_ID AND L.LEDGER_ID = TO_NUMBER(O.SET_OF_BOOKS_ID)
   AND P.PERIOD_SET_NAME = L.PERIOD_SET_NAME AND P.PERIOD_TYPE = L.ACCOUNTED_PERIOD_TYPE
   AND NVL(P.ADJUSTMENT_PERIOD_FLAG, 'N') = 'N' AND :P_CUTOFF_DATE BETWEEN P.START_DATE AND P.END_DATE"""

# cut-off date inside a period: opening balance of the period + posted journal lines up to the cut-off date
GL_BALANCE_TO_DATE_SQL = """SELECT NVL((SELECT SUM(NVL(B.BEGIN_BALANCE_DR, 0) - NVL(B.BEGIN_BALANCE_CR, 0))
              FROM GL_BALANCES B
             WHERE B.CODE_COMBINATION_ID = :C_ASSET_CC_ID AND B.LEDGER_ID = :C_SET_OF_BOOKS_ID
               AND B.PERIOD_NAME = :P_PERIOD_NAME AND B.ACTUAL_FLAG = 'A'
               AND B.CURRENCY_CODE = :C_GL_CURRENCY_CODE AND B.TEMPLATE_ID IS NULL), 0)
     + NVL((SELECT SUM(NVL(JEL.ACCOUNTED_DR, 0) - NVL(JEL.ACCOUNTED_CR, 0))
              FROM GL_JE_LINES JEL, GL_JE_HEADERS JEH
             WHERE JEH.JE_HEADER_ID = JEL.JE_HEADER_ID AND JEL.LEDGER_ID = :C_SET_OF_BOOKS_ID
               AND JEL.CODE_COMBINATION_ID = :C_ASSET_CC_ID AND JEL.PERIOD_NAME = :P_PERIOD_NAME
               AND JEL.STATUS = 'P' AND JEH.ACTUAL_FLAG = 'A' AND JEL.EFFECTIVE_DATE <= :C_AS_OF_DATE), 0) GL_CASH_BALANCE
  FROM DUAL"""

PAY_NOT_RECONCILED = """NOT EXISTS (SELECT 1 FROM CE_STATEMENT_RECONCILS_ALL SR, CE_STATEMENT_LINES SL, CE_STATEMENT_HEADERS SH
                    WHERE SR.REFERENCE_TYPE = 'PAYMENT' AND SR.REFERENCE_ID = C.CHECK_ID AND SR.STATUS_FLAG = 'M'
                      AND SR.CURRENT_RECORD_FLAG = 'Y' AND SL.STATEMENT_LINE_ID = SR.STATEMENT_LINE_ID
                      AND SH.STATEMENT_HEADER_ID = SL.STATEMENT_HEADER_ID
                      AND SH.STATEMENT_DATE <= :C_AS_OF_DATE AND SH.STATEMENT_DATE >= :C_CASHBOOK_BEGIN_DATE)"""

# The ERP report's payments SQL keeps only payments whose status TODAY is Negotiable / Cleared / Stop initiated, so a
# cheque still outstanding on the cut-off date but reconciled or voided after it drops out. This adds those back.
PAY_EXTRA_SQL = """SELECT 'PAYMENT' C_AP_TYPE, C.CHECK_ID C_AP_ID,
       DECODE(:C_BANK_CURR_DSP, :C_GL_CURRENCY_CODE, NVL(NVL(C.CLEARED_BASE_AMOUNT, C.BASE_AMOUNT), C.AMOUNT),
              C.AMOUNT) C_AP_AMOUNT,
       C.VENDOR_NAME C_AP_SUPPLIER_NAME,
       (SELECT MIN(H.ACCOUNTING_DATE) FROM AP_PAYMENT_HISTORY_ALL H
         WHERE H.CHECK_ID = C.CHECK_ID AND H.TRANSACTION_TYPE IN ('PAYMENT CREATED', 'REFUND RECORDED')) C_AP_GL_DATE,
       C.CHECK_DATE C_AP_PAYMENT_DATE, C.PAYMENT_METHOD_LOOKUP_CODE C_AP_PAYMENT_METHOD,
       C.CHECK_NUMBER C_AP_PAYMENT_NUMBER, C.CURRENCY_CODE C_AP_CURRENCY, C.AMOUNT C_AP_TRANS_AMOUNT,
       C.STATUS_LOOKUP_CODE C_AP_STATUS
  FROM AP_CHECKS_ALL C, CE_BANK_ACCT_USES_ALL CBU
 WHERE CBU.BANK_ACCT_USE_ID = C.CE_BANK_ACCT_USE_ID AND CBU.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
   AND C.CHECK_DATE >= :C_CASHBOOK_BEGIN_DATE AND C.CHECK_DATE <= :C_AS_OF_DATE
   AND C.STATUS_LOOKUP_CODE NOT IN ('NEGOTIABLE', 'CLEARED', 'STOP INITIATED')
   AND """ + PAY_CUT_EVENT + """ IN ('PAYMENT CREATED', 'PAYMENT UNCLEARING', 'PAYMENT MATURITY', 'REFUND RECORDED')
   AND """ + PAY_NOT_RECONCILED

# Receipts on the cut-off date (replaces the ERP report's receipts SQL, which RDC changed to SYSDATE windows and so
# ignores the as-of date). Remitted lines of receipts remitted to this account up to the cut-off date, plus their
# reversal lines up to that date; not reconciled to a bank statement dated on or before it; with the receipt's status
# on the cut-off date (its last history line with GL date <= cut-off) and its status today.
RECEIPTS_SQL = """SELECT 'RECEIPT' C_AR_TYPE,
       DECODE(:C_BANK_CURR_DSP, :C_GL_CURRENCY_CODE,
              DECODE(CRH.STATUS, 'REVERSED', -CRH.ACCTD_AMOUNT, CRH.ACCTD_AMOUNT),
              DECODE(CRH.STATUS, 'REVERSED', -CRH.AMOUNT, CRH.AMOUNT)) C_AR_AMOUNT,
       HP.PARTY_NAME C_AR_CUSTOMER_NAME, CRH.GL_DATE C_AR_GL_DATE, CR.RECEIPT_DATE C_AR_REMIT_DATE,
       ARM.NAME C_AR_PAYMENT_METHOD, CR.RECEIPT_NUMBER C_AR_RECEIPT_NUMBER, CR.CURRENCY_CODE C_AR_CURRENCY,
       CR.AMOUNT C_AR_TRANS_AMOUNT, CRH.STATUS C_AR_STATUS, CR.CASH_RECEIPT_ID,
       AT.STATUS CUT_STATUS_CODE, NVL(LA.MEANING, INITCAP(AT.STATUS)) CUT_STATUS, AT.GL_DATE CUT_STATUS_DATE,
       NVL(LN.MEANING, INITCAP(NW.STATUS)) NOW_STATUS
  FROM AR_CASH_RECEIPTS_ALL CR, CE_BANK_ACCT_USES_ALL CBU, AR_CASH_RECEIPT_HISTORY_ALL CRH,
       AR_CASH_RECEIPT_HISTORY_ALL AT, AR_CASH_RECEIPT_HISTORY_ALL NW,
       HZ_CUST_ACCOUNTS RC, HZ_PARTIES HP, AR_RECEIPT_METHODS ARM, AR_LOOKUPS LA, AR_LOOKUPS LN
 WHERE CR.REMIT_BANK_ACCT_USE_ID = CBU.BANK_ACCT_USE_ID AND CBU.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
   AND CRH.CASH_RECEIPT_ID = CR.CASH_RECEIPT_ID
   AND CRH.ACCOUNT_CODE_COMBINATION_ID = TO_NUMBER(:C_ASSET_CC_ID)
   AND CRH.GL_POSTED_DATE IS NOT NULL
   AND CRH.GL_DATE >= :C_CASHBOOK_BEGIN_DATE AND CRH.GL_DATE <= :C_AS_OF_DATE
   AND (CRH.STATUS = 'REVERSED'
        OR CRH.CASH_RECEIPT_HISTORY_ID = (SELECT MAX(H.CASH_RECEIPT_HISTORY_ID) FROM AR_CASH_RECEIPT_HISTORY_ALL H
                                           WHERE H.CASH_RECEIPT_ID = CR.CASH_RECEIPT_ID AND H.STATUS = 'REMITTED'
                                             AND H.GL_DATE <= :C_AS_OF_DATE))
   AND AT.CASH_RECEIPT_HISTORY_ID = (SELECT MAX(H.CASH_RECEIPT_HISTORY_ID) FROM AR_CASH_RECEIPT_HISTORY_ALL H
                                      WHERE H.CASH_RECEIPT_ID = CR.CASH_RECEIPT_ID AND H.GL_DATE <= :C_AS_OF_DATE)
   AND NW.CASH_RECEIPT_ID = CR.CASH_RECEIPT_ID AND NW.CURRENT_RECORD_FLAG = 'Y'
   AND NOT EXISTS (SELECT 1 FROM CE_STATEMENT_RECONCILS_ALL SR, CE_STATEMENT_LINES SL, CE_STATEMENT_HEADERS SH,
                                 AR_CASH_RECEIPT_HISTORY_ALL H
                    WHERE H.CASH_RECEIPT_ID = CR.CASH_RECEIPT_ID AND SR.REFERENCE_TYPE = 'RECEIPT'
                      AND SR.REFERENCE_ID = H.CASH_RECEIPT_HISTORY_ID AND SR.STATUS_FLAG = 'M'
                      AND SR.CURRENT_RECORD_FLAG = 'Y' AND SL.STATEMENT_LINE_ID = SR.STATEMENT_LINE_ID
                      AND SH.STATEMENT_HEADER_ID = SL.STATEMENT_HEADER_ID
                      AND SH.STATEMENT_DATE <= :C_AS_OF_DATE AND SH.STATEMENT_DATE >= :C_CASHBOOK_BEGIN_DATE)
   AND RC.CUST_ACCOUNT_ID(+) = CR.PAY_FROM_CUSTOMER AND HP.PARTY_ID(+) = RC.PARTY_ID
   AND ARM.RECEIPT_METHOD_ID(+) = CR.RECEIPT_METHOD_ID
   AND LA.LOOKUP_TYPE(+) = 'RECEIPT_CREATION_STATUS' AND LA.LOOKUP_CODE(+) = AT.STATUS
   AND LN.LOOKUP_TYPE(+) = 'RECEIPT_CREATION_STATUS' AND LN.LOOKUP_CODE(+) = NW.STATUS
 ORDER BY C_AR_GL_DATE, C_AR_CUSTOMER_NAME"""

# Same lines as the report's journal query, plus: header id, the journal it reverses, and - for Cash Management
# journals - the status of the bank account transfer (CMS fund transfer) behind the line (SLA -> cashflow -> transfer).
JE_INFO_SQL = """SELECT JEH.NAME, JEL.JE_LINE_NUM, JEL.EFFECTIVE_DATE, JEH.JE_HEADER_ID, JEH.REVERSED_JE_HEADER_ID,
       JEH.JE_SOURCE, JEH.JE_CATEGORY,
       (SELECT O.NAME FROM GL_JE_HEADERS O WHERE O.JE_HEADER_ID = JEH.REVERSED_JE_HEADER_ID) REVERSED_JE_NAME,
       CASE WHEN JEH.JE_SOURCE = 'Cash Management' THEN
         (SELECT MIN(PT.TRXN_STATUS_CODE) || '|' || MAX(PT.TRXN_STATUS_CODE) || '|' || MIN(PT.TRXN_REFERENCE_NUMBER)
                 || '|' || COUNT(DISTINCT PT.TRXN_REFERENCE_NUMBER)
            FROM GL_IMPORT_REFERENCES IR, XLA_AE_LINES XL, XLA_AE_HEADERS XH, XLA.XLA_TRANSACTION_ENTITIES XTE,
                 CE_CASHFLOWS CF, CE_PAYMENT_TRANSACTIONS PT
           WHERE IR.JE_HEADER_ID = JEL.JE_HEADER_ID AND IR.JE_LINE_NUM = JEL.JE_LINE_NUM
             AND XL.GL_SL_LINK_ID = IR.GL_SL_LINK_ID AND XL.GL_SL_LINK_TABLE = IR.GL_SL_LINK_TABLE
             AND XH.AE_HEADER_ID = XL.AE_HEADER_ID AND XH.APPLICATION_ID = XL.APPLICATION_ID
             AND XTE.ENTITY_ID = XH.ENTITY_ID AND XTE.APPLICATION_ID = XH.APPLICATION_ID
             AND XTE.ENTITY_CODE = 'CE_CASHFLOWS' AND CF.CASHFLOW_ID = XTE.SOURCE_ID_INT_1
             AND PT.TRXN_REFERENCE_NUMBER = CF.TRXN_REFERENCE_NUMBER)
       END TRANSFER_INFO
  FROM GL_JE_LINES JEL, GL_JE_HEADERS JEH
 WHERE JEH.JE_HEADER_ID = JEL.JE_HEADER_ID
   AND JEL.LEDGER_ID = :C_SET_OF_BOOKS_ID AND JEL.CODE_COMBINATION_ID = :C_ASSET_CC_ID
   AND JEL.STATUS = 'P' AND JEH.ACTUAL_FLAG = 'A'
   AND JEL.EFFECTIVE_DATE <= :C_AS_OF_DATE AND JEL.EFFECTIVE_DATE >= :C_CASHBOOK_BEGIN_DATE
   AND JEH.JE_SOURCE NOT IN ('Payables', 'Receivables', 'AP Translator', 'AR Translator', 'Treasury')
   AND JEH.JE_CATEGORY <> 'Revaluation'
   AND NOT EXISTS (SELECT 1 FROM CE_STATEMENT_RECONCILIATIONS SR, CE_STATEMENT_LINES SL, CE_STATEMENT_HEADERS SH
                    WHERE SR.REFERENCE_TYPE = 'JE_LINE' AND SR.REFERENCE_ID = JEL.JE_LINE_NUM
                      AND SR.JE_HEADER_ID = JEL.JE_HEADER_ID AND SR.STATUS_FLAG = 'M' AND SR.CURRENT_RECORD_FLAG = 'Y'
                      AND SL.STATEMENT_LINE_ID = SR.STATEMENT_LINE_ID AND SH.STATEMENT_HEADER_ID = SL.STATEMENT_HEADER_ID
                      AND SH.STATEMENT_DATE <= :C_AS_OF_DATE AND SH.STATEMENT_DATE >= :C_CASHBOOK_BEGIN_DATE)"""

# The ERP's own register of bank account transfers (the table behind the "Interbank Transactions" report): one row per
# transfer with its number, date, amount, status and the source and destination bank accounts. A bank's transfers are
# the rows where it is the source (money out) or the destination (money in).
TRANSFER_REGISTER_SQL = """SELECT PT.TRXN_REFERENCE_NUMBER TRANSFER_NO, PT.TRXN_STATUS_CODE STATUS, PT.TRANSACTION_DATE,
       PT.PAYMENT_AMOUNT AMOUNT, PT.PAYMENT_CURRENCY_CODE CURRENCY, PT.TRANSACTION_DESCRIPTION DESCRIPTION,
       PT.SOURCE_BANK_ACCOUNT_ID SOURCE_ID, SB.BANK_ACCOUNT_NUM SOURCE_NUM, SB.BANK_ACCOUNT_NAME SOURCE_NAME,
       PT.DESTINATION_BANK_ACCOUNT_ID DEST_ID, DB.BANK_ACCOUNT_NUM DEST_NUM, DB.BANK_ACCOUNT_NAME DEST_NAME
  FROM CE_PAYMENT_TRANSACTIONS PT, CE_BANK_ACCOUNTS SB, CE_BANK_ACCOUNTS DB
 WHERE PT.TRANSACTION_TYPE = 'BAT'
   AND (PT.SOURCE_BANK_ACCOUNT_ID = TO_CHAR(:P_BANK_ACCOUNT_ID) OR PT.DESTINATION_BANK_ACCOUNT_ID = TO_CHAR(:P_BANK_ACCOUNT_ID))
   AND PT.TRANSACTION_DATE <= :C_AS_OF_DATE AND PT.TRANSACTION_DATE >= :C_CASHBOOK_BEGIN_DATE
   AND SB.BANK_ACCOUNT_ID(+) = PT.SOURCE_BANK_ACCOUNT_ID AND DB.BANK_ACCOUNT_ID(+) = PT.DESTINATION_BANK_ACCOUNT_ID
 ORDER BY PT.TRANSACTION_DATE, PT.TRXN_REFERENCE_NUMBER"""

RECON_PAY_SQL = """SELECT C.CHECK_NUMBER, C.CHECK_DATE, C.VENDOR_NAME, C.PAYMENT_METHOD_LOOKUP_CODE PAYMENT_METHOD,
       C.CURRENCY_CODE, C.AMOUNT, NVL(NVL(C.CLEARED_BASE_AMOUNT, C.BASE_AMOUNT), C.AMOUNT) ACCOUNTED_AMOUNT,
       NVL(L.DISPLAYED_FIELD, C.STATUS_LOOKUP_CODE) STATUS, C.CLEARED_DATE,
       SH.STATEMENT_NUMBER, SH.STATEMENT_DATE, SL.LINE_NUMBER STATEMENT_LINE
  FROM CE_STATEMENT_RECONCILS_ALL SR, CE_STATEMENT_LINES SL, CE_STATEMENT_HEADERS SH, AP_CHECKS_ALL C, AP_LOOKUP_CODES L
 WHERE SR.REFERENCE_TYPE = 'PAYMENT' AND SR.STATUS_FLAG = 'M' AND SR.CURRENT_RECORD_FLAG = 'Y'
   AND SL.STATEMENT_LINE_ID = SR.STATEMENT_LINE_ID AND SH.STATEMENT_HEADER_ID = SL.STATEMENT_HEADER_ID
   AND SH.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
   AND SH.STATEMENT_DATE >= :P_PERIOD_START AND SH.STATEMENT_DATE <= :C_AS_OF_DATE
   AND C.CHECK_ID = SR.REFERENCE_ID
   AND L.LOOKUP_TYPE(+) = 'CHECK STATE' AND L.LOOKUP_CODE(+) = C.STATUS_LOOKUP_CODE
 ORDER BY SH.STATEMENT_DATE, SH.STATEMENT_NUMBER, SL.LINE_NUMBER, C.CHECK_NUMBER"""

CLEARED_REC_SQL = """SELECT CR.RECEIPT_NUMBER, CR.RECEIPT_DATE, HP.PARTY_NAME CUSTOMER_NAME, ARM.NAME PAYMENT_METHOD,
       CR.CURRENCY_CODE, CR.AMOUNT, CRH.ACCTD_AMOUNT ACCOUNTED_AMOUNT,
       NVL(LK.MEANING, INITCAP(CUR.STATUS)) STATUS, CRH.TRX_DATE CLEARED_DATE,
       SH.STATEMENT_NUMBER, SH.STATEMENT_DATE, SL.LINE_NUMBER STATEMENT_LINE
  FROM CE_STATEMENT_RECONCILS_ALL SR, CE_STATEMENT_LINES SL, CE_STATEMENT_HEADERS SH,
       AR_CASH_RECEIPT_HISTORY_ALL CRH, AR_CASH_RECEIPTS_ALL CR, HZ_CUST_ACCOUNTS RC, HZ_PARTIES HP,
       AR_RECEIPT_METHODS ARM, AR_CASH_RECEIPT_HISTORY_ALL CUR, AR_LOOKUPS LK
 WHERE SR.REFERENCE_TYPE = 'RECEIPT' AND SR.STATUS_FLAG = 'M' AND SR.CURRENT_RECORD_FLAG = 'Y'
   AND SL.STATEMENT_LINE_ID = SR.STATEMENT_LINE_ID AND SH.STATEMENT_HEADER_ID = SL.STATEMENT_HEADER_ID
   AND SH.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
   AND SH.STATEMENT_DATE >= :P_PERIOD_START AND SH.STATEMENT_DATE <= :C_AS_OF_DATE
   AND CRH.CASH_RECEIPT_HISTORY_ID = SR.REFERENCE_ID AND CR.CASH_RECEIPT_ID = CRH.CASH_RECEIPT_ID
   AND RC.CUST_ACCOUNT_ID(+) = CR.PAY_FROM_CUSTOMER AND HP.PARTY_ID(+) = RC.PARTY_ID
   AND ARM.RECEIPT_METHOD_ID(+) = CR.RECEIPT_METHOD_ID
   AND CUR.CASH_RECEIPT_ID(+) = CR.CASH_RECEIPT_ID AND CUR.CURRENT_RECORD_FLAG(+) = 'Y'
   AND LK.LOOKUP_TYPE(+) = 'RECEIPT_CREATION_STATUS' AND LK.LOOKUP_CODE(+) = CUR.STATUS
 ORDER BY SH.STATEMENT_DATE, SH.STATEMENT_NUMBER, SL.LINE_NUMBER, CR.RECEIPT_NUMBER"""


# Every posted journal line on the bank's cash account in the statement window that is already reconciled to a bank
# statement in the ERP (fund transfers and other journals; Payables / Receivables postings are the payments and receipts).
# The statement matching needs them: the bank's line of a transfer the ERP has reconciled is not "missing in the ERP".
JE_RECONCILED_SQL = """SELECT JEH.NAME, JEL.JE_LINE_NUM, JEL.EFFECTIVE_DATE, JEH.JE_SOURCE, JEH.JE_CATEGORY,
       NVL(JEL.ACCOUNTED_DR, 0) - NVL(JEL.ACCOUNTED_CR, 0) AMOUNT
  FROM GL_JE_LINES JEL, GL_JE_HEADERS JEH
 WHERE JEH.JE_HEADER_ID = JEL.JE_HEADER_ID
   AND JEL.LEDGER_ID = :C_SET_OF_BOOKS_ID AND JEL.CODE_COMBINATION_ID = :C_ASSET_CC_ID
   AND JEL.STATUS = 'P' AND JEH.ACTUAL_FLAG = 'A'
   AND JEL.EFFECTIVE_DATE <= :C_AS_OF_DATE AND JEL.EFFECTIVE_DATE >= :P_WINDOW_START
   AND JEH.JE_SOURCE NOT IN ('Payables', 'Receivables', 'AP Translator', 'AR Translator', 'Treasury')
   AND JEH.JE_CATEGORY <> 'Revaluation'
   AND EXISTS (SELECT 1 FROM CE_STATEMENT_RECONCILIATIONS SR, CE_STATEMENT_LINES SL, CE_STATEMENT_HEADERS SH
                WHERE SR.REFERENCE_TYPE = 'JE_LINE' AND SR.REFERENCE_ID = JEL.JE_LINE_NUM
                  AND SR.JE_HEADER_ID = JEL.JE_HEADER_ID AND SR.STATUS_FLAG = 'M' AND SR.CURRENT_RECORD_FLAG = 'Y'
                  AND SL.STATEMENT_LINE_ID = SR.STATEMENT_LINE_ID AND SH.STATEMENT_HEADER_ID = SL.STATEMENT_HEADER_ID
                  AND SH.STATEMENT_DATE <= :C_AS_OF_DATE)"""
