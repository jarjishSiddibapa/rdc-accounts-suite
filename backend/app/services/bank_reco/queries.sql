-- RDC General Ledger Reconciliation Report  (concurrent program RDC_CEXRECRE, app RDCCUS)
-- Excel variant: RDC General Ledger Reconciliation Report -(Excel)  (RDC_CEXRECRE_XLS, RTF/XSL template RDC_CEXRECRE_V1)
-- Both are Oracle Reports (.rdf) executables, a custom copy of Oracle's CEXRECRE (Cash Management).
-- Parameters: Bank Account Number, Period Name, Closing Balance, Report Type (SUMMARY/DETAIL), SQL Trace, Display Debug.
--
-- Source: the .rdf file is on the application server, so these statements were captured from the database's
-- SQL cache (V$SQL) / AWR history for the runs on 03-04 Dec 2026 (requests 99120650, 99120599, 99107670 ...).
-- Text is exactly as the database received it. Bind variables are the report's own:
--   :P_BANK_ACCOUNT_ID     bank account chosen in the parameter
--   :C_AS_OF_DATE          end date of the Period Name (from query 2)
--   :C_CASHBOOK_BEGIN_DATE cashbook begin date (CE system parameters, query 2)
--   :C_ASSET_CC_ID         bank account's cash GL code combination (query 3)
--   :C_SET_OF_BOOKS_ID, :C_GL_CURRENCY_CODE (query 2), :C_BANK_CURR_DSP (bank account currency, query 3)
-- The Closing Balance parameter is not in any query: the report prints it and reconciles to it in the layout.
-- Not captured: the report's PL/SQL formula/summary columns (totals, the GL balance line); those live only in the .rdf.

-- ====================================================================================================
-- 1. Setup (Before Report): multi-org / multi-currency flags
-- sql_id g9d6byyn2yfr4
-- ====================================================================================================
SELECT NVL(MULTI_ORG_FLAG, 'N') , NVL(MULTI_CURRENCY_FLAG, 'N') FROM FND_PRODUCT_GROUPS
;

-- ====================================================================================================
-- 2. Setup: ledger, currency, chart of accounts, the word "All", period end date (= C_AS_OF_DATE), cashbook begin date
-- sql_id 5cq337js6qudg
-- ====================================================================================================
SELECT DISTINCT GL.SET_OF_BOOKS_ID , GL.CURRENCY_CODE , GL.CHART_OF_ACCOUNTS_ID , L.MEANING , P.END_DATE , CB.CASHBOOK_BEGIN_DATE FROM GL_SETS_OF_BOOKS GL , CE_SYSTEM_PARAMETERS CB , CE_LOOKUPS L , GL_PERIOD_STATUSES P   WHERE P.PERIOD_NAME =  :b1  AND P.APPLICATION_ID =  101  AND P.SET_OF_BOOKS_ID =  CB.SET_OF_BOOKS_ID  AND GL.SET_OF_BOOKS_ID =  CB.SET_OF_BOOKS_ID  AND L.LOOKUP_TYPE =  'LITERAL'  AND L.LOOKUP_CODE =  'ALL'
;

-- ====================================================================================================
-- 3. Setup: bank account header (bank, branch, account, currency, cash GL account = C_ASSET_CC_ID) for parameter Bank Account Number
-- sql_id fjr1u1tyv6h4c
-- ====================================================================================================
SELECT ABB.BANK_BRANCH_NAME , ABB.BANK_NAME , ABA.BANK_ACCOUNT_NAME , ABA.BANK_ACCOUNT_NUM , ABA.CURRENCY_CODE , ABA.ASSET_CODE_COMBINATION_ID , ABA.CASH_CLEARING_CCID , NVL(SYS.RECON_ACCOUNTING_FLAG , 'N' )  FROM CE_BANK_BRANCHES_V ABB , CE_BANK_ACCOUNTS ABA , CE_BANK_ACCT_USES_ALL CBU , AP_SYSTEM_PARAMETERS SYS   WHERE ABB.BRANCH_PARTY_ID =  ABA.BANK_BRANCH_ID  AND ABA.BANK_ACCOUNT_ID =  :b1  AND CBU.BANK_ACCOUNT_ID =  ABA.BANK_ACCOUNT_ID  AND CBU.ORG_ID =  SYS.ORG_ID
;

-- ====================================================================================================
-- 4. Main: AP payments not yet cleared / reconciled as of period end (C_AP_TYPE = PAYMENT)
-- sql_id 2q5606kvkd2an
-- ====================================================================================================
SELECT
    'PAYMENT'                    C_AP_TYPE,
    C.check_id                   C_AP_ID,
    DECODE(:C_BANK_CURR_DSP,:C_GL_CURRENCY_CODE,
            NVL(NVL(C.cleared_base_amount,C.base_amount),C.amount),
            C.amount)            C_AP_AMOUNT,
    C.vendor_name                C_AP_SUPPLIER_NAME,
    E.event_date            C_AP_GL_DATE,
    C.check_date                 C_AP_PAYMENT_DATE,
    C.payment_method_lookup_code C_AP_PAYMENT_METHOD,
    C.check_number               C_AP_PAYMENT_NUMBER,
    C.currency_code              C_AP_CURRENCY,
    C.amount                     C_AP_TRANS_AMOUNT,
    C.status_lookup_code         C_AP_STATUS
FROM
     ap_checks_all C,
	  ce_bank_acct_uses_all cbu,
     xla_events E,
     xla_ae_headers H,
     xla_ae_lines L
	  ,xla.xla_transaction_entities xte
	  ,
     -- join to fetch for max accounted event
     (SELECT xte1.source_id_int_1 SOURCE_ID,
      MAX(event_id)  KEEP(DENSE_RANK LAST ORDER BY event_id) ACCOUNTING_EVENT_ID,
      xte1.entity_code source_table
     FROM   xla_events ae,xla.xla_transaction_entities xte1
     WHERE  ae.event_date <= :C_AS_OF_DATE
       AND  ae.event_date >= :C_CASHBOOK_BEGIN_DATE
       AND  ae.event_status_code IN ('P','U')
		 AND  xte1.entity_id = ae.entity_id
     GROUP  BY xte1.source_id_int_1, xte1.security_id_int_1, xte1.entity_code
     HAVING xte1.entity_code='AP_PAYMENTS') E2
WHERE
     Cbu.bank_account_id = :P_BANK_ACCOUNT_ID AND
	  cbu.bank_acct_use_id = c.ce_bank_acct_use_id AND
     C.check_id = xte.source_id_int_1 AND
	  xte.entity_id = e.entity_id
	  AND entity_code = 'AP_PAYMENTS' 
	  AND
     xte.security_id_int_1 = C.org_id AND
     E.event_id = E2.accounting_event_id AND
     H.ledger_id = :C_SET_OF_BOOKS_ID AND
     H.event_id = E.event_id AND
     H.ae_header_id = L.ae_header_id AND
     --L.ae_line_type_code = 'CASH' AND
     c.status_lookup_code = 'NEGOTIABLE' AND
     L.accounted_cr IS NOT NULL AND
  1 !=
   nvl(( SELECT distinct 1
         FROM   ce_statement_reconcils_all sr,
                ce_statement_lines sl,
                ce_statement_headers sh
         WHERE  sr.reference_id = c.check_id
         AND    sr.org_id = c.org_id
         AND    sr.reference_type = 'PAYMENT'
         AND    sr.status_flag = 'M'
         AND    sr.current_record_flag = 'Y'
         AND    sl.statement_line_id = sr.statement_line_id
         AND    sl.statement_header_id = sh.statement_header_id
         AND    sh.statement_date <= :C_AS_OF_DATE
         AND    sh.statement_date >= :C_CASHBOOK_BEGIN_DATE
    ),2)
UNION
SELECT 
	'PAYMENT'                                                         C_AP_TYPE,
        	c.check_id                                                            C_AP_ID,
        	DECODE(:C_BANK_CURR_DSP,:C_GL_CURRENCY_CODE,
            		NVL(NVL(c.cleared_base_amount,c.base_amount),c.amount), c.amount)    C_AP_AMOUNT,
 	c.vendor_name			C_AP_SUPPLIER_NAME,
	h.accounting_date			C_AP_GL_DATE,
	c.check_date			C_AP_PAYMENT_DATE,
	c.payment_method_lookup_code		C_AP_PAYMENT_METHOD,
	c.check_number			C_AP_PAYMENT_NUMBER,
	c.currency_code			C_AP_CURRENCY,
	c.amount				C_AP_TRANS_AMOUNT,
	c.status_lookup_code			C_AP_STATUS
FROM   ap_checks_all c,
	    ce_bank_acct_uses_all cbu,
		 xla_events e,
				  XLA_AE_Headers h, 
				 XLA_AE_Lines l,
				 xla.xla_transaction_entities xte,
             (SELECT xte1.source_id_int_1 SOURCE_ID,
      MAX(event_id)  KEEP(DENSE_RANK LAST ORDER BY event_id) ACCOUNTING_EVENT_ID,
      xte1.entity_code source_table
     FROM   xla_events ae,xla.xla_transaction_entities xte1
	where ae.event_date <= FND_DATE.CANONICAL_TO_DATE(:C_AS_OF_DATE)
	group by xte1.source_id_int_1, xte1.entity_code
	having xte1.entity_code='AP_PAYMENTS') e2	
WHERE  Cbu.bank_account_id = :P_BANK_ACCOUNT_ID 
AND cbu.bank_acct_use_id = c.ce_bank_acct_use_id 
AND C.check_id = xte.source_id_int_1 
AND  xte.entity_id = e.entity_id
AND entity_code = 'AP_PAYMENTS' 
AND xte.security_id_int_1 = C.org_id 
AND E.event_id = E2.accounting_event_id
AND    l.ae_header_id = h.ae_header_id
--AND    h.journal_sequence_id = l.journal_sequence_id
AND    h.LEDGER_ID = l.LEDGER_ID
AND    l.code_combination_id = to_number(:C_ASSET_CC_ID)
AND    h.accounting_date <= fnd_conc_date.string_to_date(:C_AS_OF_DATE)
AND    h.accounting_date >= :C_CASHBOOK_BEGIN_DATE
AND    xte.source_id_int_1 = e2.source_id
AND   H.event_id = E.event_id
AND   (( c.status_lookup_code in
                ('CLEARED', 'STOP INITIATED', 'NEGOTIABLE')
and 1 !=
   nvl(( select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh
    where sr.reference_id = c.check_id
    and   sr.reference_type = 'PAYMENT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    and   sh.bank_account_id = :P_BANK_ACCOUNT_ID
    and   sh.statement_date <= :C_AS_OF_DATE
    and   sh.statement_date >= :C_CASHBOOK_BEGIN_DATE
    ),2)    
    AND   NVL(c.ORG_ID,NVL(TO_NUMBER(DECODE(SUBSTRB(USERENV('CLIENT_INFO'),1,1),' ',
	NULL,SUBSTRB(USERENV('CLIENT_INFO'),1,10))),-99)) 
	= NVL(TO_NUMBER(DECODE(SUBSTRB(USERENV('CLIENT_INFO'),1,1),' ',
	NULL,SUBSTRB(USERENV('CLIENT_INFO'),1,10))),-99)
	)
	)
/*Changes done in above query */

UNION

SELECT
    'PAYMENT'                    C_AP_TYPE,
    C.check_id                   C_AP_ID,
    DECODE(:C_BANK_CURR_DSP,:C_GL_CURRENCY_CODE,
            NVL(NVL(C.cleared_base_amount,C.base_amount),C.amount),
            C.amount)            C_AP_AMOUNT,
    C.vendor_name                C_AP_SUPPLIER_NAME,
    E.accounting_date            C_AP_GL_DATE,
    C.check_date                 C_AP_PAYMENT_DATE,
    C.payment_method_lookup_code C_AP_PAYMENT_METHOD,
    C.check_number               C_AP_PAYMENT_NUMBER,
    C.currency_code              C_AP_CURRENCY,
    C.amount                     C_AP_TRANS_AMOUNT,
    C.status_lookup_code         C_AP_STATUS
FROM
     ap_checks C,
	  ce_bank_acct_uses_all cbu,
     ap_accounting_events_all E,
     ap_ae_headers_all H,
     ap_ae_lines_all L,
     -- join to fetch for max accounted event
     (SELECT ae.source_id SOURCE_ID,
      MAX(accounting_event_id)  KEEP(DENSE_RANK LAST ORDER BY accounting_event_id) ACCOUNTING_EVENT_ID,
      ae.source_table source_table
     FROM   ap_accounting_events_all ae
     WHERE  ae.accounting_date <= :C_AS_OF_DATE
       AND  ae.accounting_date >= :C_CASHBOOK_BEGIN_DATE
       AND  ae.event_status_code = 'ACCOUNTED'
     GROUP  BY ae.source_id, ae.org_id, ae.source_table
     HAVING ae.source_table='AP_CHECKS') E2
WHERE
     Cbu.bank_account_id = :P_BANK_ACCOUNT_ID AND
	  cbu.bank_acct_use_id = c.ce_bank_acct_use_id AND
     C.check_id = E.source_id AND
     E.org_id = C.org_id AND
     E.accounting_event_id = E2.accounting_event_id AND
     H.set_of_books_id = :C_SET_OF_BOOKS_ID AND
     H.accounting_event_id = E.accounting_event_id AND
     H.ae_header_id = L.ae_header_id AND
     --L.ae_line_type_code = 'CASH' AND
     c.status_lookup_code = 'NEGOTIABLE' AND
     L.accounted_cr IS NOT NULL AND
	  E.accounting_date <'14-MAR-16' AND 
  1 !=
   nvl(( SELECT distinct 1
         FROM   ce_statement_reconcils_all sr,
                ce_statement_lines sl,
                ce_statement_headers sh
         WHERE  sr.reference_id = c.check_id
         AND    sr.org_id = c.org_id
         AND    sr.reference_type = 'PAYMENT'
         AND    sr.status_flag = 'M'
         AND    sr.current_record_flag = 'Y'
         AND    sl.statement_line_id = sr.statement_line_id
         AND    sl.statement_header_id = sh.statement_header_id
         AND    sh.statement_date <= :C_AS_OF_DATE
         AND    sh.statement_date >= :C_CASHBOOK_BEGIN_DATE
    ),2)
UNION
SELECT 
	'PAYMENT'                                                         C_AP_TYPE,
        	c.check_id                                                            C_AP_ID,
        	DECODE(:C_BANK_CURR_DSP,:C_GL_CURRENCY_CODE,
            		NVL(NVL(c.cleared_base_amount,c.base_amount),c.amount), c.amount)    C_AP_AMOUNT,
 	c.vendor_name			C_AP_SUPPLIER_NAME,
	h.accounting_date			C_AP_GL_DATE,
	c.check_date			C_AP_PAYMENT_DATE,
	c.payment_method_lookup_code		C_AP_PAYMENT_METHOD,
	c.check_number			C_AP_PAYMENT_NUMBER,
	c.currency_code			C_AP_CURRENCY,
	c.amount				C_AP_TRANS_AMOUNT,
	c.status_lookup_code			C_AP_STATUS
FROM   ap_checks_all c, ce_bank_acct_uses_all cbu,/*ax_ap_accounting_events_all_v*/AP_Accounting_Events_All e,
              /*ax_ap_ae_headers_all_v*/XLA_AE_Headers h, /*ax_ap_ae_lines_all_v*/XLA_AE_Lines l,
             (select ae.source_id source_id,
	        max(accounting_event_id) KEEP(DENSE_RANK LAST ORDER BY accounting_event_id) accounting_event_id,
	       ae.source_table source_table
	FROM AP_Accounting_Events_All/*ax_ap_accounting_events_all_v*/ ae	
	where ae.accounting_date <= fnd_conc_date.string_to_date(:C_AS_OF_DATE)
	group by ae.source_id, ae.source_table
	having ae.source_table='AP_CHECKS') e2	
WHERE  Cbu.bank_account_id = :P_BANK_ACCOUNT_ID AND
	  cbu.bank_acct_use_id = c.ce_bank_acct_use_id
AND    e.source_id = c.check_id
AND    e.source_table = 'AP_CHECKS'
AND    h.event_id = e.accounting_event_id
AND    l.ae_header_id = h.ae_header_id
--AND    h.journal_sequence_id = l.journal_sequence_id
AND    h.LEDGER_ID = l.LEDGER_ID
AND    l.code_combination_id = to_number(:C_ASSET_CC_ID)
AND    h.accounting_date <= fnd_conc_date.string_to_date(:C_AS_OF_DATE)
AND    h.accounting_date >= :C_CASHBOOK_BEGIN_DATE
AND    e.accounting_event_id = e2.accounting_event_id
AND    e.source_id = e2.source_id
AND h.accounting_date <='14-MAR-16' 
AND   (( c.status_lookup_code in
                ('CLEARED', 'STOP INITIATED', 'NEGOTIABLE')
and 1 !=
   nvl(( select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh
    where sr.reference_id = c.check_id
    and   sr.reference_type = 'PAYMENT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    and   sh.bank_account_id = :P_BANK_ACCOUNT_ID
    and   sh.statement_date <= :C_AS_OF_DATE
    and   sh.statement_date >= :C_CASHBOOK_BEGIN_DATE
    ),2)    
    AND   NVL(c.ORG_ID,NVL(TO_NUMBER(DECODE(SUBSTRB(USERENV('CLIENT_INFO'),1,1),' ',
	NULL,SUBSTRB(USERENV('CLIENT_INFO'),1,10))),-99)) 
	= NVL(TO_NUMBER(DECODE(SUBSTRB(USERENV('CLIENT_INFO'),1,1),' ',
	NULL,SUBSTRB(USERENV('CLIENT_INFO'),1,10))),-99)
	)
	)


	ORDER BY C_AP_GL_DATE, C_AP_SUPPLIER_NAME
;

-- ====================================================================================================
-- 5. Main: AR receipts not yet cleared / reconciled as of period end (C_AR_TYPE = RECEIPT)
-- sql_id ftthqk4jcg2rk
-- ====================================================================================================
SELECT  'RECEIPT'                                                       C_AR_TYPE,
	DECODE(:C_BANK_CURR_DSP, :C_GL_CURRENCY_CODE,
	DECODE(crh.status, 'REVERSED', - crh.acctd_amount, crh.acctd_amount),
	DECODE(crh.status, 'REVERSED', - crh.amount, crh.amount))   C_AR_AMOUNT,
--	rc.customer_name		C_AR_CUSTOMER_NAME,
   hp.party_name      C_AR_CUSTOMER_NAME,
	crh.gl_date			C_AR_GL_DATE,
	cr.receipt_date		C_AR_REMIT_DATE,
	arm.name			C_AR_PAYMENT_METHOD,
	cr.receipt_number		C_AR_RECEIPT_NUMBER,
	cr.currency_code		C_AR_CURRENCY,
	cr.amount			C_AR_TRANS_AMOUNT,
	crh.status			C_AR_STATUS
FROM    ar_cash_receipts_all cr,
   ce_bank_acct_uses_all cbu,
	ar_cash_receipt_history_all crh,
	hz_cust_accounts rc,
	hz_parties       hp,
	ar_receipt_methods arm
WHERE   cr.cash_receipt_id = crh.cash_receipt_id
--AND     cr.remittance_bank_account_id = :P_BANK_ACCOUNT_ID
AND     cr.remit_bank_acct_use_id = cbu.bank_acct_use_id
AND     cbu.bank_account_id = :P_BANK_ACCOUNT_ID
AND     hp.party_id(+) = rc.party_id
AND     CRH.ACCOUNT_CODE_COMBINATION_ID = TO_NUMBER(:C_ASSET_CC_ID)
AND     CRH.STATUS IN ('REMITTED')
AND     CRH.GL_DATE <= SYSDATE-90--:C_AS_OF_DATE
AND     crh.gl_date >= SYSDATE-100--:C_CASHBOOK_BEGIN_DATE
AND     CRH.GL_POSTED_DATE IS NOT NULL
AND CR.RECEIPT_NUMBER in (
SELECT cr.receipt_number		
FROM    ar_cash_receipts_all cr,
   ce_bank_acct_uses_all cbu,
	ar_cash_receipt_history_all crh,
	hz_cust_accounts rc,
	hz_parties       hp,
	ar_receipt_methods arm
WHERE   cr.cash_receipt_id = crh.cash_receipt_id
--AND     cr.remittance_bank_account_id = :P_BANK_ACCOUNT_ID
AND     cr.remit_bank_acct_use_id = cbu.bank_acct_use_id
AND     cbu.bank_account_id = :P_BANK_ACCOUNT_ID
AND     CRH.ACCOUNT_CODE_COMBINATION_ID = TO_NUMBER(:C_ASSET_CC_ID)
AND     CRH.STATUS IN ('REVERSED')
AND     CRH.GL_DATE <= sysdate-80--:C_AS_OF_DATE
AND     crh.gl_date >= sysdate-90--:C_CASHBOOK_BEGIN_DATE
AND     CRH.GL_POSTED_DATE IS NOT NULL
AND CR.RECEIPT_NUMBER not in (
SELECT cr.receipt_number		
FROM    ar_cash_receipts_all cr,
   ce_bank_acct_uses_all cbu,
	ar_cash_receipt_history_all crh,
	hz_cust_accounts rc,
	ar_receipt_methods arm
WHERE   cr.cash_receipt_id = crh.cash_receipt_id
AND     cr.remit_bank_acct_use_id = cbu.bank_acct_use_id
AND     cbu.bank_account_id = :P_BANK_ACCOUNT_ID
--AND     cr.remittance_bank_account_id = :P_BANK_ACCOUNT_ID
AND     CRH.ACCOUNT_CODE_COMBINATION_ID = TO_NUMBER(:C_ASSET_CC_ID)
AND     CRH.STATUS IN ('CLEARED')
AND     CRH.GL_DATE <= sysdate-80--:C_AS_OF_DATE
AND     crh.gl_date >= sysdate-90--:C_CASHBOOK_BEGIN_DATE
AND     crh.gl_posted_date is not null
--AND     crh.current_record_flag = 'Y'
AND     rc.cust_account_id(+) = cr.pay_from_customer
AND     arm.receipt_method_id = cr.receipt_method_id
AND     nvl(cr.status, 'X') = decode(nvl(cr.status,'X'),'REV','U',nvl(cr.status,'X'))
and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh
    where sr.reference_id = crh.cash_receipt_history_id
    and   sr.reference_type = 'RECEIPT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    AND   SH.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
    AND   SH.STATEMENT_DATE <= sysdate-80--:C_AS_OF_DATE
    AND   SH.STATEMENT_DATE >= sysdate-90--:C_CASHBOOK_BEGIN_DATE 
    ) ,2)
    and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh,
         ar_cash_receipt_history_all      crh_rc         
    where sr.reference_id = crh_rc.cash_receipt_history_id    
    and   sr.reference_type = 'RECEIPT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    AND   SH.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
    AND   SH.STATEMENT_DATE <= sysdate-80--:C_AS_OF_DATE
    AND   SH.STATEMENT_DATE >= SYSDATE-90--:C_CASHBOOK_BEGIN_DATE
    AND   CRH_RC.CASH_RECEIPT_ID = CR.CASH_RECEIPT_ID     ),2)
)
--AND     crh.current_record_flag = 'Y'
AND     rc.cust_account_id(+) = cr.pay_from_customer
AND     arm.receipt_method_id = cr.receipt_method_id
AND     nvl(cr.status, 'X') = decode(nvl(cr.status,'X'),'REV','U',nvl(cr.status,'X'))
and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh
    where sr.reference_id = crh.cash_receipt_history_id
    and   sr.reference_type = 'RECEIPT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    AND   SH.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
    AND   SH.STATEMENT_DATE <= sysdate-80--:C_AS_OF_DATE
    AND   SH.STATEMENT_DATE >= sysdate-90--:C_CASHBOOK_BEGIN_DATE 
    ) ,2)
    and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh,
         ar_cash_receipt_history_all      crh_rc         
    where sr.reference_id = crh_rc.cash_receipt_history_id    
    and   sr.reference_type = 'RECEIPT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    AND   SH.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
    AND   SH.STATEMENT_DATE <= sysdate-80--:C_AS_OF_DATE
    AND   SH.STATEMENT_DATE >= SYSDATE-90--:C_CASHBOOK_BEGIN_DATE
    AND   CRH_RC.CASH_RECEIPT_ID = CR.CASH_RECEIPT_ID     ),2)
)
--AND     crh.current_record_flag = 'Y'
AND     RC.cust_account_id(+) = CR.PAY_FROM_CUSTOMER
AND CR.RECEIPT_NUMBER not in (
SELECT cr.receipt_number		
FROM    ar_cash_receipts_all cr,
   ce_bank_acct_uses_all cbu,
	ar_cash_receipt_history_all crh,
	hz_cust_accounts rc,
	ar_receipt_methods arm
WHERE   cr.cash_receipt_id = crh.cash_receipt_id
--AND     cr.remittance_bank_account_id = :P_BANK_ACCOUNT_ID
AND     cr.remit_bank_acct_use_id = cbu.bank_acct_use_id
AND     cbu.bank_account_id = :P_BANK_ACCOUNT_ID
AND     CRH.ACCOUNT_CODE_COMBINATION_ID = TO_NUMBER(:C_ASSET_CC_ID)
AND     CRH.STATUS IN ('CLEARED')
AND     CRH.GL_DATE <= sysdate-90--:C_AS_OF_DATE
AND     crh.gl_date >= sysdate-100--:C_CASHBOOK_BEGIN_DATE
AND     crh.gl_posted_date is not null
--AND     crh.current_record_flag = 'Y'
AND     rc.cust_account_id(+) = cr.pay_from_customer
AND     ARM.RECEIPT_METHOD_ID = CR.RECEIPT_METHOD_ID
AND     NVL(CR.STATUS, 'X') = DECODE(NVL(CR.STATUS,'X'),'REV','U',NVL(CR.STATUS,'X'))
)
AND     arm.receipt_method_id = cr.receipt_method_id
AND     nvl(cr.status, 'X') = decode(nvl(cr.status,'X'),'REV','U',nvl(cr.status,'X'))
and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh
    where sr.reference_id = crh.cash_receipt_history_id
    and   sr.reference_type = 'RECEIPT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    AND   SH.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
    AND   SH.STATEMENT_DATE <= SYSDATE-90--:C_AS_OF_DATE
    AND   SH.STATEMENT_DATE >= SYSDATE-100--:C_CASHBOOK_BEGIN_DATE 
    ) ,2)
    and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh,
         ar_cash_receipt_history_all      crh_rc         
    where sr.reference_id = crh_rc.cash_receipt_history_id    
    and   sr.reference_type = 'RECEIPT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    AND   SH.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
    AND   SH.STATEMENT_DATE <= SYSDATE-90--:C_AS_OF_DATE
    AND   SH.STATEMENT_DATE >= SYSDATE-100--:C_CASHBOOK_BEGIN_DATE
    AND   CRH_RC.CASH_RECEIPT_ID = CR.CASH_RECEIPT_ID     ),2) 
union
SELECT  'RECEIPT'                                                       C_AR_TYPE,
	DECODE(:C_BANK_CURR_DSP, :C_GL_CURRENCY_CODE,
	DECODE(crh.status, 'REVERSED', - crh.acctd_amount, crh.acctd_amount),
	DECODE(crh.status, 'REVERSED', - crh.amount, crh.amount))   C_AR_AMOUNT,
--	rc.customer_name		C_AR_CUSTOMER_NAME,
   hp.party_name      C_AR_CUSTOMER_NAME,
	crh.gl_date			C_AR_GL_DATE,
	cr.receipt_date		C_AR_REMIT_DATE,
	arm.name			C_AR_PAYMENT_METHOD,
	cr.receipt_number		C_AR_RECEIPT_NUMBER,
	cr.currency_code		C_AR_CURRENCY,
	cr.amount			C_AR_TRANS_AMOUNT,
	crh.status			C_AR_STATUS
FROM    ar_cash_receipts_all cr,
   ce_bank_acct_uses_all cbu,
	ar_cash_receipt_history_all crh,
	hz_cust_accounts rc,
	hz_parties       hp,
	ar_receipt_methods arm
WHERE   cr.cash_receipt_id = crh.cash_receipt_id
--AND     cr.remittance_bank_account_id = :P_BANK_ACCOUNT_ID
AND     cr.remit_bank_acct_use_id = cbu.bank_acct_use_id
AND     cbu.bank_account_id = :P_BANK_ACCOUNT_ID
AND     CRH.ACCOUNT_CODE_COMBINATION_ID = TO_NUMBER(:C_ASSET_CC_ID)
AND     hp.party_id(+) = rc.party_id
AND     CRH.STATUS IN ('REMITTED','REVERSED')
AND     CRH.GL_DATE <= SYSDATE--:C_AS_OF_DATE
AND     crh.gl_date >= sysdate-90--:C_CASHBOOK_BEGIN_DATE
AND     CRH.GL_POSTED_DATE IS NOT NULL
AND CR.RECEIPT_NUMBER not in (
SELECT  cr.receipt_number
FROM    ar_cash_receipts_all cr,
   ce_bank_acct_uses_all cbu,
	ar_cash_receipt_history_all crh,
	hz_cust_accounts rc,
	ar_receipt_methods arm
WHERE   cr.cash_receipt_id = crh.cash_receipt_id
--AND     cr.remittance_bank_account_id = :P_BANK_ACCOUNT_ID
AND     cr.remit_bank_acct_use_id = cbu.bank_acct_use_id
AND     cbu.bank_account_id = :P_BANK_ACCOUNT_ID
AND     CRH.ACCOUNT_CODE_COMBINATION_ID = TO_NUMBER(:C_ASSET_CC_ID)
AND     CRH.STATUS IN ('CLEARED')
AND     CRH.GL_DATE <= SYSDATE--:C_AS_OF_DATE
AND     crh.gl_date >= sysdate-90--:C_CASHBOOK_BEGIN_DATE
AND     crh.gl_posted_date is not null
--AND     crh.current_record_flag = 'Y'
AND     rc.cust_account_id(+) = cr.pay_from_customer
AND     arm.receipt_method_id = cr.receipt_method_id
AND     nvl(cr.status, 'X') = decode(nvl(cr.status,'X'),'REV','U',nvl(cr.status,'X'))
and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh
    where sr.reference_id = crh.cash_receipt_history_id
    and   sr.reference_type = 'RECEIPT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    AND   SH.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
    AND   SH.STATEMENT_DATE <= SYSDATE--:C_AS_OF_DATE
    AND   SH.STATEMENT_DATE >= sysdate-90--:C_CASHBOOK_BEGIN_DATE 
    ) ,2)
    and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh,
         ar_cash_receipt_history_all      crh_rc         
    where sr.reference_id = crh_rc.cash_receipt_history_id    
    and   sr.reference_type = 'RECEIPT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    AND   SH.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
    AND   SH.STATEMENT_DATE <= SYSDATE--:C_AS_OF_DATE
    AND   SH.STATEMENT_DATE >= SYSDATE-90--:C_CASHBOOK_BEGIN_DATE
    AND   CRH_RC.CASH_RECEIPT_ID = CR.CASH_RECEIPT_ID     ),2)
)
AND CR.RECEIPT_NUMBER not in (
SELECT cr.receipt_number		
FROM    ar_cash_receipts_all cr,
   ce_bank_acct_uses_all cbu,
	ar_cash_receipt_history_all crh,
	hz_cust_accounts rc,
	ar_receipt_methods arm
WHERE   cr.cash_receipt_id = crh.cash_receipt_id
--AND     cr.remittance_bank_account_id = :P_BANK_ACCOUNT_ID
AND     cr.remit_bank_acct_use_id = cbu.bank_acct_use_id
AND     cbu.bank_account_id = :P_BANK_ACCOUNT_ID
AND     CRH.ACCOUNT_CODE_COMBINATION_ID = TO_NUMBER(:C_ASSET_CC_ID)
AND     CRH.STATUS IN ('CLEARED')
AND     CRH.GL_DATE <= SYSDATE-90--:C_AS_OF_DATE
AND     crh.gl_date >= sysdate-95--:C_CASHBOOK_BEGIN_DATE
AND     crh.gl_posted_date is not null
--AND     crh.current_record_flag = 'Y'
AND     rc.cust_account_id(+) = cr.pay_from_customer
AND     ARM.RECEIPT_METHOD_ID = CR.RECEIPT_METHOD_ID
AND     NVL(CR.STATUS, 'X') = DECODE(NVL(CR.STATUS,'X'),'REV','U',NVL(CR.STATUS,'X'))
)
--AND     crh.current_record_flag = 'Y'
AND     rc.cust_account_id(+) = cr.pay_from_customer
AND     arm.receipt_method_id = cr.receipt_method_id
AND     nvl(cr.status, 'X') = decode(nvl(cr.status,'X'),'REV','U',nvl(cr.status,'X'))
and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh
    where sr.reference_id = crh.cash_receipt_history_id
    and   sr.reference_type = 'RECEIPT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    AND   SH.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
    AND   SH.STATEMENT_DATE <= SYSDATE--:C_AS_OF_DATE
    AND   SH.STATEMENT_DATE >= sysdate-90--:C_CASHBOOK_BEGIN_DATE 
    ) ,2)
    and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh,
         ar_cash_receipt_history_all      crh_rc         
    where sr.reference_id = crh_rc.cash_receipt_history_id    
    and   sr.reference_type = 'RECEIPT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    AND   SH.BANK_ACCOUNT_ID = :P_BANK_ACCOUNT_ID
    AND   SH.STATEMENT_DATE <= SYSDATE--:C_AS_OF_DATE
    AND   SH.STATEMENT_DATE >= SYSDATE-90--:C_CASHBOOK_BEGIN_DATE
    AND   CRH_RC.CASH_RECEIPT_ID = CR.CASH_RECEIPT_ID     ),2)
union
SELECT  'RECEIPT'                                                       C_AR_TYPE,
	DECODE(:C_BANK_CURR_DSP, :C_GL_CURRENCY_CODE,
	DECODE(crh.status, 'REVERSED', - crh.acctd_amount, crh.acctd_amount),
	DECODE(crh.status, 'REVERSED', - crh.amount, crh.amount))   C_AR_AMOUNT,
--	rc.customer_name		C_AR_CUSTOMER_NAME,
   hp.party_name      C_AR_CUSTOMER_NAME,	
	crh.gl_date			C_AR_GL_DATE,
	cr.receipt_date		C_AR_REMIT_DATE,
	arm.name			C_AR_PAYMENT_METHOD,
	cr.receipt_number		C_AR_RECEIPT_NUMBER,
	cr.currency_code		C_AR_CURRENCY,
	cr.amount			C_AR_TRANS_AMOUNT,
	crh.status			C_AR_STATUS
FROM    ar_cash_receipts_all cr,
   ce_bank_acct_uses_all cbu,
	ar_cash_receipt_history_all crh,
	hz_cust_accounts rc,
	hz_parties       hp,
	ar_receipt_methods arm
where   cr.cash_receipt_id = crh.cash_receipt_id
--AND     cr.remittance_bank_account_id = :P_BANK_ACCOUNT_ID
AND     cr.remit_bank_acct_use_id = cbu.bank_acct_use_id
AND     cbu.bank_account_id = :P_BANK_ACCOUNT_ID
AND     hp.party_id(+) = rc.party_id
AND     crh.account_code_combination_id = to_number(:C_ASSET_CC_ID)
and     crh.status in ('REMITTED')
and     crh.gl_date <= :C_AS_OF_DATE
AND     crh.gl_date >= :C_CASHBOOK_BEGIN_DATE
AND     crh.gl_posted_date is not null
--AND     crh.current_record_flag = 'Y'
AND     crh.current_record_flag is not null
AND     rc.cust_account_id(+) = cr.pay_from_customer
AND     arm.receipt_method_id = cr.receipt_method_id
and     nvl(cr.status, 'X') = decode(nvl(cr.status,'X'),'REV','U',nvl(cr.status,'X'))
and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh
    where sr.reference_id = crh.cash_receipt_history_id
    and   sr.reference_type = 'RECEIPT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    and   sh.bank_account_id = :P_BANK_ACCOUNT_ID
    and   sh.statement_date <= :c_as_of_date
    and   sh.statement_date >= :C_CASHBOOK_BEGIN_DATE ) 
    ,2)
and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh,
         ar_cash_receipt_history_all      crh_rc,
         ar_cash_receipts_all cr1,
			ce_bank_acct_uses_all cbu,
         hz_cust_accounts rc,
         ar_receipt_methods arm        
    where sr.reference_id = crh_rc.cash_receipt_history_id
    and   cr1.cash_receipt_id = cr.cash_receipt_id 
    and   crh_rc.cash_receipt_id = cr1.cash_receipt_id
    and   sr.reference_type = 'RECEIPT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    and   sh.bank_account_id = :p_bank_account_id
    and   sh.statement_date <= :C_AS_OF_DATE
    AND   sh.statement_date >= :C_CASHBOOK_BEGIN_DATE
--    and     cr.remittance_bank_account_id = :P_BANK_ACCOUNT_ID
AND     cr.remit_bank_acct_use_id = cbu.bank_acct_use_id
AND     cbu.bank_account_id = :P_BANK_ACCOUNT_ID
AND     crh.account_code_combination_id = to_number(:C_ASSET_CC_ID)
and     crh.status in ('REMITTED')
and     crh.gl_date <= :C_AS_OF_DATE
AND     crh.gl_date >= :C_CASHBOOK_BEGIN_DATE
AND     crh.gl_posted_date is not null
--AND     crh.current_record_flag = 'Y'
AND     crh.current_record_flag is not null
AND     crh_rc.current_record_flag is not null
AND     rc.cust_account_id(+) = cr.pay_from_customer
AND     arm.receipt_method_id = cr.receipt_method_id
and     nvl(cr.status, 'X') = decode(nvl(cr.status,'X'),'REV','U',nvl(cr.status,'X'))
),2)
UNION ALL
SELECT 'RECEIPT'                                                       C_AR_TYPE,
	DECODE(:C_BANK_CURR_DSP, :C_GL_CURRENCY_CODE,  crh.acctd_amount,  crh.amount)   C_AR_AMOUNT,
--	rc.customer_name		C_AR_CUSTOMER_NAME,
   hp.party_name      C_AR_CUSTOMER_NAME,
	crh.gl_date			C_AR_GL_DATE,
	cr.receipt_date		C_AR_REMIT_DATE,
	arm.name			C_AR_PAYMENT_METHOD,
	cr.receipt_number		C_AR_RECEIPT_NUMBER,
	cr.currency_code		C_AR_CURRENCY,
	cr.amount			C_AR_TRANS_AMOUNT,
	crh.status			C_AR_STATUS
FROM    ar_cash_receipts_all cr,
   ce_bank_acct_uses_all cbu,
	ar_cash_receipt_history_all crh2,
	ar_cash_receipt_history_all crh,
	hz_cust_accounts rc,
	hz_parties       hp,
	ar_receipt_methods arm
where   cr.cash_receipt_id = crh.cash_receipt_id
--AND     cr.remittance_bank_account_id = :P_BANK_ACCOUNT_ID
AND     cr.remit_bank_acct_use_id = cbu.bank_acct_use_id
AND     cbu.bank_account_id = :P_BANK_ACCOUNT_ID
AND     hp.party_id(+) = rc.party_id
AND     crh.account_code_combination_id = to_number(:C_ASSET_CC_ID)
and     crh.status in ('REMITTED')
and     crh.gl_date <= :c_as_of_date
AND     crh.gl_date >= :C_CASHBOOK_BEGIN_DATE
AND     crh.gl_posted_date is not null
AND     crh.current_record_flag is not null
AND     crh2.current_record_flag is not null
AND     crh2.cash_receipt_id = crh.cash_receipt_id
AND     crh2.cash_receipt_history_id = crh.reversal_cash_receipt_hist_id
AND     crh2.status = 'REVERSED'
AND     rc.cust_account_id(+) = cr.pay_from_customer
AND     arm.receipt_method_id = cr.receipt_method_id
AND     nvl(cr.status, 'X') = decode(nvl(cr.status,'X'),'REV','U',nvl(cr.status,'X'))
and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh
    where sr.reference_id = crh.cash_receipt_history_id
    and   sr.reference_type = 'RECEIPT'
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    and   sh.bank_account_id = :P_BANK_ACCOUNT_ID
    and   sh.statement_date <= :C_AS_OF_DATE
    and   sh.statement_date >= :C_CASHBOOK_BEGIN_DATE) 
    ,2)
ORDER BY C_AR_GL_DATE, C_AR_CUSTOMER_NAME
;

-- ====================================================================================================
-- 6. Main: GL journal lines on the bank's cash account not reconciled (C_JE_TYPE = JE_LINE)
-- sql_id 22nnycth4cfmu
-- ====================================================================================================
SELECT  'JE_LINE'       C_JE_TYPE,
        DECODE(:C_BANK_CURR_DSP, :C_GL_CURRENCY_CODE,
          DECODE(NVL(jel.accounted_dr, 0), 0, nvl(-jel.accounted_cr, 0),
                                              nvl( jel.accounted_dr, 0)),
          DECODE(NVL(jel.entered_dr, 0), 0, nvl(-jel.entered_cr, 0),
                                            nvl( jel.entered_dr, 0)))  C_JE_AMOUNT,
	jeh.name		C_JE_JOURNAL_ENTRY_NAME,
	jel.effective_date	C_JE_EFFECTIVE_DATE,
	jeh.posted_date	C_JE_POSTED_DATE,
	cel.meaning	C_JE_LINE_TYPE,
	jel.je_line_num	C_JE_LINE_NUMBER,
	jeh.currency_code	C_JE_CURRENCY,
	DECODE(nvl(jel.entered_dr,0),0, jel.entered_cr,
		jel.entered_dr)	C_JE_TRANS_AMOUNT,
	gll.meaning	C_JE_STATUS
FROM    gl_je_lines jel, 
	gl_je_headers jeh,
	ce_lookups cel,
	gl_lookups gll,
	ce_bank_accounts aba,
	gl_sets_of_books sob
WHERE   jel.ledger_id = to_number(:C_SET_OF_BOOKS_ID)
AND     jel.code_combination_id = aba.asset_code_combination_id
AND    aba.bank_account_id = :P_BANK_ACCOUNT_ID
AND    sob.set_of_books_id = to_number(:C_SET_OF_BOOKS_ID)
AND    decode(aba.currency_code, sob.currency_code,
	jeh.currency_code,aba.currency_code ) = jeh.currency_code
AND     jel.status = 'P'
AND     jel.code_combination_id = to_number(:C_ASSET_CC_ID)
AND     jel.effective_date <= :C_AS_OF_DATE
AND     jel.effective_date >= :C_CASHBOOK_BEGIN_DATE
AND     jeh.je_header_id = jel.je_header_id
AND     jeh.je_source not in ('Payables', 'Receivables','AP Translator','AR Translator','Treasury')
AND     jeh.je_category <> 'Revaluation'
AND     cel.lookup_type = 'TRX_TYPE'
AND     cel.lookup_code = DECODE(nvl(jel.entered_dr,0),0, 'JE_CREDIT',
	'JE_DEBIT')
AND gll.lookup_type = 'MJE_BATCH_STATUS'
AND gll.lookup_code = jel.status
AND jeh.actual_flag = 'A'
and 1 !=
   nvl((select distinct 1
    from ce_statement_reconciliations sr,
         ce_statement_lines sl,
         ce_statement_headers sh
    where sr.reference_id = jel.je_line_num
    and   sr.reference_type = 'JE_LINE'
    and   sr.je_header_id = jel.je_header_id
    and   sr.status_flag = 'M'
    and   sr.current_record_flag = 'Y'
    and   sl.statement_line_id = sr.statement_line_id
    and   sl.statement_header_id = sh.statement_header_id
    and   sh.statement_date <= :C_AS_OF_DATE
    and   sh.statement_date >= :c_cashbook_begin_date) 
    ,2)
ORDER BY C_JE_EFFECTIVE_DATE, C_JE_JOURNAL_ENTRY_NAME
;

-- ====================================================================================================
-- 7. Main: bank statement lines not reconciled / in error (C_LINE_TYPE = LINE_ERROR)
-- sql_id av2f3sp0fkc35
-- ====================================================================================================
SELECT  'LINE_ERROR'                                            C_LINE_TYPE,
	DECODE(sl.trx_type, 'CREDIT', - sl.amount,
                            'MISC_CREDIT', - sl.amount,
                            'STOP', - sl.amount,
                            'DEBIT', sl.amount,
                            'MISC_DEBIT', sl.amount,
                            'NSF', sl.amount,
                            'REJECTED', sl.amount,
                            0)                                  C_ERROR_AMOUNT,
	sh.statement_number		C_ERR_STMT_NUMBER,
	sh.statement_date	C_ERR_STATEMENT_DATE,
	sl.trx_date		C_ERR_TRANSACTION_DATE,
	sl.trx_type		C_ERR_TRX_TYPE,
	sl.line_number	C_ERR_LINE_NUMBER,
	nvl(sl.currency_code,nvl(sh.currency_code,aba.currency_code))	
			C_ERR_CURRENCY,
	DECODE(nvl(sl.currency_code,nvl(sh.currency_code,aba.currency_code)), sob.currency_code, sl.amount,
		nvl(sl.original_amount, sl.amount))
			C_ERR_TRANS_AMOUNT,
	'ERROR'		C_ERR_STATUS
FROM    ce_statement_lines sl,
	ce_statement_headers sh,
	ce_bank_accounts aba,
	gl_sets_of_books sob,
	ce_system_parameters sys
WHERE   sl.statement_header_id = sh.statement_header_id
AND     sh.bank_account_id = :P_BANK_ACCOUNT_ID
AND     sh.statement_date <= :C_AS_OF_DATE
AND     sh.statement_date >= :C_CASHBOOK_BEGIN_DATE
AND     sl.status = 'ERROR'
AND     aba.bank_account_id = sh.bank_account_id
AND     sob.set_of_books_id = sys.set_of_books_id
ORDER BY C_ERR_STATEMENT_DATE, C_ERR_STMT_NUMBER
;
