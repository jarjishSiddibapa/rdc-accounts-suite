 
--select * from RDC_BATCH_MASTER_HEADER order by creation_date desc;


select BILL_TO_AD.EXEMPTION_NUM, -- Add by a developer 31- Dec - 2018 
 BILL_TO_AD.REPORTING_CODE REPORTING_CODE, -- Add by a developer 31- Dec - 2018
 BILL_TO_AD.EFFECTIVE_FROM EFFECTIVE_FROM,              --Added by a developer 6-Aug-2020
 BILL_TO_AD.EFFECTIVE_TO EFFECTIVE_TO,                --Added by a developer 6-Aug-2020
 BILL_TO_AD.TRUCKWISE_FLAG,                        -- Added by a developer on 01-Apr-2024
OOD.ORGANIZATION_ID ,  
        M.T004 SALESORDER1,
        M.T002 ORG_ID,
        CASE WHEN M.T002 IN ('KO1','KO2','TV1','TV2','TR1')
             THEN 'Y'
             ELSE NULL
        END KFC_ORG,
		-- Added by a developer on 09-Aug-2024 -- Start
		CASE WHEN M.T002 IN ('BG2','BG3','BG5')
             THEN 'Y'
             ELSE NULL
        END BG_ORG,
		CASE WHEN M.T002 IN ('BG4')
             THEN 'Y'
             ELSE NULL
        END BG2_ORG,
		CASE WHEN M.T002 IN ('BG9','B11')
             THEN 'Y'
             ELSE NULL
        END BG3_ORG,
		-- Added by a developer on 09-Aug-2024 -- End
		CASE WHEN TRUNC(M.t007) < '1-APR-2022' 
		     THEN 'MUMR22552F'
			 ELSE 'PNER28625C'
		END TAN,
        M.T003 LINE_NUM                       ,
        --M.T029 Order_No                       ,
        --replace(M.T029,'_','-') Order_No   ,
        replace(BH.excise_number,'_','-') Order_No    ,
		--ZT_QR.f_qr_as_bmp(BH.excise_number,'H','N','000000','FFFFFF') B,
		--(select FILE_DATA from fnd_lobs where FILE_ID = 6689971) B,
		--(SELECT QR_IMAGE FROM SYSTEM.RDC_QR_CODE_TABLE WHERE ID = 'XYZ123') B,
		NULL B,
        M.T005 MIX_CODE                       ,
        M.T006 DESCRI                         ,
        bh.proddate  Ticket_Dat                     ,
        bh.prodtime   PRODTIME   ,
        M.T008 CUST_CODE                      ,
        M.T009 CUST_NAME                      ,
        M.T009  ||','|| T010 DELVERY_ADDR ,
        M.T010 DELEVARY_ADD               ,
        M.T011 DELEVARY_ADD1              ,
        M.T012 SPACIAL_INS                ,
        M.T013 TI_TIME                    ,
        BH.PRODUCED_QUANTITY PROD_QTY                   ,
        (select sum (produced_quantity) 
           from rdc_batch_trx_headers 
          where salesorder = M.T004 
           -- and status = 'Processed' --Commented by a developer 3 Nov 2020
            --and EXCISE_NUMBER <= M.T029  --Remove Comment ON by a developer 4 Nov 2020
			AND TO_NUMBER(SUBSTR(LINENUMBER,3,2)) <= TO_NUMBER(SUBSTR(M.t003,3,2))     --Added by a developer 2 APR 2022
            )CUM_QTY , -- Modified by a developer -- and linenumber <= M.T003
        (select NVL(T016,0) from RDC_BATCH_MASTER_HEADER where T004 = M.T004 and T003 ='1.1' ) TO_ORDQTY                  ,
        (select cust_po_number from oe_order_headers_all where order_number = M.T004 and rownum=1)Cust_po_num                  ,
        M.T017 UOM                        ,
        --Added By a developer 31-Jan-2020
 --Start
CASE WHEN (select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)   
                From JAI_TAX_LINES JTL1 
               where JTL1.TRX_ID =L.HEADER_ID 
                 and (TAX_RATE_CODE like 'CGST%' 
                      OR TAX_RATE_CODE like 'SGST%')
                 AND JTL1.TAX_RATE_PERCENTAGE IS NOT NULL
                 and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID 
                 AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 > 0 
    THEN (SELECT ROUND (NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0) 
                                                                          from JAI_TAX_LINES JTL1 
                                                                         where JTL1.TRX_ID =L.HEADER_ID 
                                                                           and TAX_RATE_CODE like 'CGST%' 
                                                                           and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID 
                                                                           AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0),2)--added by a developer on 05-08-26
            FROM dual) +                 
    (SELECT ROUND (NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)   
                                                              from JAI_TAX_LINES JTL1 
                                                             where JTL1.TRX_ID =L.HEADER_ID 
                                                             and TAX_RATE_CODE like 'SGST%' 
                                                             and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID 
                                                             AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0),2)--added by a developer on 05-08-26
      FROM dual)
    ELSE (SELECT round (NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0) 
                                                             FROM JAI_TAX_LINES JTL1 
                                                            WHERE JTL1.TRX_ID =L.HEADER_ID 
                                                              AND TAX_RATE_CODE LIKE 'IGST%' 
                                                              and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID 
                                                              AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0),2)--added by a developer on 05-08-26
            FROM dual)

END TAX_AMOUNT,
--END a developer 31-JAN-2020
        M.T018 SOR                        ,
        M.T021 CEMENT_TYPE                ,
        M.T022 MAX_AGG_SIZE               ,
        M.T023 ADMIXTURE_TYPE             ,
        M.T024 MAX_CEMENT_CONTENT         ,
        M.T025 SLUMP                      ,
        M.T026 VEHICLENUMBER              ,
        M.T027 MODEOFTRANSPORT            ,
        M.T028 ROAD_PERMIT_NUMBER         ,
        L.UNIT_SELLING_PRICE UNITPRICE    ,
        L.HEADER_ID                       ,
        L.LINE_ID                         ,
        NVL(BH.PRODUCED_QUANTITY        * UNIT_SELLING_PRICE ,0) LINEAMOUNT,
(select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)  from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like 'CGST%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')  CGST_RATE    ,    -- Added Condition by Amol 15-Jul
 (select distinct nvl(JTL1.TAX_RATE_PERCENTAGE,0)  from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like 'SGST%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')  SGST_RATE    , -- Added Condition by Amol 15-Jul
 (select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)  from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like 'IGST%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')  IGST_RATE    , -- Added Condition by Amol 15-Jul
(select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)  from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like '%TCS%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')  TCS_RATE  , --Added By a developer 24 DEC 2020 
(select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)  from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like '%Kerala%Flood%Cess%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')  KFC_RATE,     --Added By a developer 26 MAR 2021
    ROUND(NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)   from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like 'CGST%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0),2) CGST, -- Added Condition by Amol 15-Jul,updated by a developer round off 2 on 11-08-26
    ROUND(NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)   from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like 'SGST%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0),2) SGST, -- Added Condition by Amol 15-Jul,updated by a developer round off 2 on 11-08-26
    ROUND(NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)   FROM  JAI_TAX_LINES JTL1 WHERE JTL1.TRX_ID =L.HEADER_ID AND TAX_RATE_CODE LIKE 'IGST%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0),2) IGST, -- Added Condition by Amol 15-Jul,updated by a developer round off 2 on 11-08-26
    (NVL(  BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE +
      NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)   FROM  JAI_TAX_LINES JTL1 WHERE JTL1.TRX_ID =L.HEADER_ID AND TAX_RATE_CODE LIKE 'CGST%' AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)    -- Added Condition by Amol 15-Jul
    + NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)   FROM  JAI_TAX_LINES JTL1 WHERE JTL1.TRX_ID =L.HEADER_ID AND TAX_RATE_CODE LIKE 'SGST%' AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)  -- Added Condition by Amol 15-Jul
    + NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)   FROM  JAI_TAX_LINES JTL1 WHERE JTL1.TRX_ID =L.HEADER_ID AND TAX_RATE_CODE LIKE 'IGST%' AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)  
    ,0)* (select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)  from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like '%TCS%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100) TCS,  --Added By a developer 24 DEC 2020 
    (SELECT JTL1.UNROUND_TAX_AMT_TRX_CURR   FROM  JAI_TAX_LINES JTL1 WHERE JTL1.TRX_ID =L.HEADER_ID AND JTL1.trx_line_id = L.LINE_ID AND TAX_RATE_CODE LIKE '%Kerala%Flood%Cess%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS') KFC_Orginal,   --Added by a developer 26 MAR 2021
    NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)   from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like 'Kerala%Flood%Cess%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0) KFC,
--ROUND(NVL(  BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE +
--      NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)   from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like 'CGST%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)    -- Added Condition by Amol 15-Jul
--    + NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)   from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like 'SGST%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)  -- Added Condition by Amol 15-Jul
--    + NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)   FROM  JAI_TAX_LINES JTL1 WHERE JTL1.TRX_ID =L.HEADER_ID AND TAX_RATE_CODE LIKE 'IGST%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)
--    + NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)   FROM  JAI_TAX_LINES JTL1 WHERE JTL1.TRX_ID =L.HEADER_ID AND TAX_RATE_CODE LIKE 'Kerala%Flood%Cess%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)
--    +     (NVL(  BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE +
--      NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)   FROM  JAI_TAX_LINES JTL1 WHERE JTL1.TRX_ID =L.HEADER_ID AND TAX_RATE_CODE LIKE 'CGST%' AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)    -- Added Condition by Amol 15-Jul
--    + NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)   FROM  JAI_TAX_LINES JTL1 WHERE JTL1.TRX_ID =L.HEADER_ID AND TAX_RATE_CODE LIKE 'SGST%' AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)  -- Added Condition by Amol 15-Jul
--    + NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)   FROM  JAI_TAX_LINES JTL1 WHERE JTL1.TRX_ID =L.HEADER_ID AND TAX_RATE_CODE LIKE 'IGST%' AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)  
--    ,0)* (select distinct NVL(MAX(JTL1.TAX_RATE_PERCENTAGE),0)  from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like '%TCS%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100)    
--     ,0),2)INV_TOTAL,
    ROUND(
      NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE,0)

    + ROUND(NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE *
       (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)
          FROM JAI_TAX_LINES JTL1
         WHERE JTL1.TRX_ID = L.HEADER_ID
           AND TAX_RATE_CODE LIKE 'CGST%'
           AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID
           AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS'
       ) / 100,0),2)

    + ROUND(NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE *
       (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)
          FROM JAI_TAX_LINES JTL1
         WHERE JTL1.TRX_ID = L.HEADER_ID
           AND TAX_RATE_CODE LIKE 'SGST%'
           AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID
           AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS'
       ) / 100,0),2)

    + ROUND(NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE *
       (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)
          FROM JAI_TAX_LINES JTL1
         WHERE JTL1.TRX_ID = L.HEADER_ID
           AND TAX_RATE_CODE LIKE 'IGST%'
           AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID
           AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS'
       ) / 100,0),2)

    + ROUND(NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE *
       (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)
          FROM JAI_TAX_LINES JTL1
         WHERE JTL1.TRX_ID = L.HEADER_ID
           AND TAX_RATE_CODE LIKE 'Kerala%Flood%Cess%'
           AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID
           AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS'
       ) / 100,0),2)

    + ROUND(
          (
              NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE,0)

            + ROUND(NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE *
               (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)
                  FROM JAI_TAX_LINES JTL1
                 WHERE JTL1.TRX_ID = L.HEADER_ID
                   AND TAX_RATE_CODE LIKE 'CGST%'
                   AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID
                   AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS'
               ) / 100,0),2)

            + ROUND(NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE *
               (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)
                  FROM JAI_TAX_LINES JTL1
                 WHERE JTL1.TRX_ID = L.HEADER_ID
                   AND TAX_RATE_CODE LIKE 'SGST%'
                   AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID
                   AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS'
               ) / 100,0),2)

            + ROUND(NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE *
               (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)
                  FROM JAI_TAX_LINES JTL1
                 WHERE JTL1.TRX_ID = L.HEADER_ID
                   AND TAX_RATE_CODE LIKE 'IGST%'
                   AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID
                   AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS'
               ) / 100,0),2)
          )
          *
          (
             SELECT NVL(MAX(JTL1.TAX_RATE_PERCENTAGE),0)
               FROM JAI_TAX_LINES JTL1
              WHERE JTL1.TRX_ID = L.HEADER_ID
                AND TAX_RATE_CODE LIKE '%TCS%'
                AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID
                AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS'
          ) / 100
      ,2)

,2) INV_TOTAL,--modified on 11-08-2026 by a developer
--     Round(NVL(  BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE +
--      NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)   from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like 'CGST%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)    -- Added Condition by Amol 15-Jul
--    + NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (select distinct NVL(JTL1.TAX_RATE_PERCENTAGE,0)   from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and TAX_RATE_CODE like 'SGST%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)  -- Added Condition by Amol 15-Jul
--    + NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)   FROM  JAI_TAX_LINES JTL1 WHERE JTL1.TRX_ID =L.HEADER_ID AND TAX_RATE_CODE LIKE 'IGST%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)  -- Added Condition by Amol 15-Jul -- Added Condition by Amol 15-Jul
--    + NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE * (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)   FROM  JAI_TAX_LINES JTL1 WHERE JTL1.TRX_ID =L.HEADER_ID AND TAX_RATE_CODE LIKE 'Kerala%Flood%Cess%' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')/100 ,0)
--     ,0),2)GROSS_AMT,
   ROUND(
      NVL(BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE,0)

    + ROUND(
        NVL(
          BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE *
          (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)
             FROM JAI_TAX_LINES JTL1
            WHERE JTL1.TRX_ID = L.HEADER_ID
              AND TAX_RATE_CODE LIKE 'CGST%'
              AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID
              AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS'
          ) / 100
        ,0)
      ,2)

    + ROUND(
        NVL(
          BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE *
          (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)
             FROM JAI_TAX_LINES JTL1
            WHERE JTL1.TRX_ID = L.HEADER_ID
              AND TAX_RATE_CODE LIKE 'SGST%'
              AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID
              AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS'
          ) / 100
        ,0)
      ,2)

    + ROUND(
        NVL(
          BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE *
          (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)
             FROM JAI_TAX_LINES JTL1
            WHERE JTL1.TRX_ID = L.HEADER_ID
              AND TAX_RATE_CODE LIKE 'IGST%'
              AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID
              AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS'
          ) / 100
        ,0)
      ,2)

    + ROUND(
        NVL(
          BH.PRODUCED_QUANTITY * UNIT_SELLING_PRICE *
          (SELECT DISTINCT NVL(JTL1.TAX_RATE_PERCENTAGE,0)
             FROM JAI_TAX_LINES JTL1
            WHERE JTL1.TRX_ID = L.HEADER_ID
              AND TAX_RATE_CODE LIKE 'Kerala%Flood%Cess%'
              AND JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID
              AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS'
          ) / 100
        ,0)
      ,2)

,2) GROSS_AMT,--modified on 11-08-26 by a developer
 (select distinct JTL1.FIRST_PARTY_PRIMARY_REG_NUM from  JAI_TAX_LINES JTL1 where JTL1.TRX_ID =L.HEADER_ID and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.FIRST_PARTY_PRIMARY_REG_NAME='GST' AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS' AND ROWNUM = 1)  ORG_GSTNO    ,    -- Added Condition by a developer 29 Apr 2021
 --(SELECT DISTINCT JTL1.THIRD_PARTY_PRIMARY_REG_NUM FROM  JAI_TAX_LINES JTL1 WHERE JTL1.TRX_ID =L.HEADER_ID AND JTL1.THIRD_PARTY_PRIMARY_REG_NAME='GST' and JTL1.ORGANIZATION_ID = OOD.ORGANIZATION_ID AND JTL1.ENTITY_CODE = 'OE_ORDER_HEADERS')CSTMR_GST_NUMBER,  -- Added Condition by Amol 15-Jul,
 (select REGISTRATION_NUMBER
            from jai_party_reg_lines 
                where PARTY_REG_ID in (
                select b.PARTY_REG_ID
                from  OE_ORDER_HEADERS_all h , jai_party_regs b
                where h.SOLD_TO_ORG_ID=b.party_id
                AND h.ORDER_NUMBER=:P_ORDER_NO
                and b.party_site_id=BILL_TO_AD.BILL_PARTY_SITE_ID
                AND party_type_code = 'THIRD_PARTY_SITE')
                AND REGIME_ID  = 10000
                --AND EFFECTIVE_TO is null
				AND TRUNC(SYSDATE) BETWEEN EFFECTIVE_FROM AND NVL(EFFECTIVE_TO,TRUNC(SYSDATE)+1)  --Added by a developer 31 JAN 2022
                AND registration_type_code   = 'GST'
                AND LINE_CONTEXT = 'REGISTRATIONS'
                AND rownum=1)CSTMR_GST_NUMBER,
NVL((select SECONDARY_REGISTRATION_NUMBER
            from jai_party_reg_lines 
                where PARTY_REG_ID in (
                select b.PARTY_REG_ID
                from  OE_ORDER_HEADERS_all h , jai_party_regs b
                where h.SOLD_TO_ORG_ID=b.party_id
                AND h.ORDER_NUMBER=:P_ORDER_NO
                and b.party_site_id=BILL_TO_AD.BILL_PARTY_SITE_ID
                AND party_type_code = 'THIRD_PARTY_SITE')
                --AND REGIME_ID  = 10000  --Commeneted By a developer
                --AND EFFECTIVE_TO is null
				AND TRUNC(SYSDATE) BETWEEN EFFECTIVE_FROM AND NVL(EFFECTIVE_TO,TRUNC(SYSDATE)+1)  --Added by a developer 31 JAN 2022
                AND SEC_REGISTRATION_TYPE_CODE   = 'PAN'
                AND LINE_CONTEXT = 'REGISTRATIONS'
                and rownum=1),(select REGISTRATION_NUMBER
            from jai_party_reg_lines 
                where PARTY_REG_ID in (
                select b.PARTY_REG_ID
                from  OE_ORDER_HEADERS_all h , jai_party_regs b
                where h.SOLD_TO_ORG_ID=b.party_id
                AND h.ORDER_NUMBER=:P_ORDER_NO
                and b.party_site_id=BILL_TO_AD.BILL_PARTY_SITE_ID
                AND party_type_code = 'THIRD_PARTY_SITE')
                --AND REGIME_ID IN (10000,4) --Commeneted By a developer
                --AND EFFECTIVE_TO is null
				AND TRUNC(SYSDATE) BETWEEN EFFECTIVE_FROM AND NVL(EFFECTIVE_TO,TRUNC(SYSDATE)+1)  --Added by a developer 31 JAN 2022
                AND registration_type_code  IN ('PAN')
                AND LINE_CONTEXT = 'REGISTRATIONS'
                and rownum=1))CSTMR_PAN_NUMBER,  --Added by a developer 2 MAR 21
 nvl((select REGISTRATION_NUMBER
           from jai_party_reg_lines 
                where PARTY_REG_ID in (
                select b.PARTY_REG_ID
                from  OE_ORDER_HEADERS_all h , jai_party_regs b
                where h.SOLD_TO_ORG_ID=b.party_id
                AND h.ORDER_NUMBER=:P_ORDER_NO
                and b.party_site_id=BILL_TO_AD.SHIP_PARTY_SITE_ID
                AND party_type_code = 'THIRD_PARTY_SITE')
                AND REGIME_ID  = 10000
                --AND EFFECTIVE_TO is null
				AND TRUNC(SYSDATE) BETWEEN EFFECTIVE_FROM AND NVL(EFFECTIVE_TO,TRUNC(SYSDATE)+1)  --Added by a developer 31 JAN 2022
                AND registration_type_code   = 'GST'
                AND LINE_CONTEXT = 'REGISTRATIONS'
                and rownum=1),(select REGISTRATION_NUMBER
            from jai_party_reg_lines 
                where PARTY_REG_ID in (
                select b.PARTY_REG_ID
                from  OE_ORDER_HEADERS_all h , jai_party_regs b
                where h.SOLD_TO_ORG_ID=b.party_id
                AND h.ORDER_NUMBER=:P_ORDER_NO
                and b.party_site_id=BILL_TO_AD.BILL_PARTY_SITE_ID
                AND party_type_code = 'THIRD_PARTY_SITE')
                AND REGIME_ID  = 10000
                --AND EFFECTIVE_TO is null
				AND TRUNC(SYSDATE) BETWEEN EFFECTIVE_FROM AND NVL(EFFECTIVE_TO,TRUNC(SYSDATE)+1)  --Added by a developer 31 JAN 2022
                AND registration_type_code   = 'GST'
                AND LINE_CONTEXT = 'REGISTRATIONS'
                and rownum=1))    CSTMR_GST_NUMBER1, 
  NVL(nvl((select SECONDARY_REGISTRATION_NUMBER
           from jai_party_reg_lines 
                where PARTY_REG_ID in (
                select b.PARTY_REG_ID
                from  OE_ORDER_HEADERS_all h , jai_party_regs b
                where h.SOLD_TO_ORG_ID=b.party_id
                AND h.ORDER_NUMBER=:P_ORDER_NO
                and b.party_site_id=BILL_TO_AD.SHIP_PARTY_SITE_ID
                AND party_type_code = 'THIRD_PARTY_SITE')
                --AND REGIME_ID IN (10000,4)  --Commeneted By a developer
                --AND EFFECTIVE_TO is null
				AND TRUNC(SYSDATE) BETWEEN EFFECTIVE_FROM AND NVL(EFFECTIVE_TO,TRUNC(SYSDATE)+1)  --Added by a developer 31 JAN 2022
                AND SEC_REGISTRATION_TYPE_CODE   = 'PAN'
                AND LINE_CONTEXT = 'REGISTRATIONS'
                and rownum=1),(select SECONDARY_REGISTRATION_NUMBER
            from jai_party_reg_lines 
                where PARTY_REG_ID in (
                select b.PARTY_REG_ID
                from  OE_ORDER_HEADERS_all h , jai_party_regs b
                where h.SOLD_TO_ORG_ID=b.party_id
                AND h.ORDER_NUMBER=:P_ORDER_NO 
                and b.party_site_id=BILL_TO_AD.BILL_PARTY_SITE_ID
                AND party_type_code = 'THIRD_PARTY_SITE')
                --AND REGIME_ID IN (10000,4)  --Commeneted By a developer
                --AND EFFECTIVE_TO is null
				AND TRUNC(SYSDATE) BETWEEN EFFECTIVE_FROM AND NVL(EFFECTIVE_TO,TRUNC(SYSDATE)+1)  --Added by a developer 31 JAN 2022
                AND SEC_REGISTRATION_TYPE_CODE   = 'PAN'
                AND LINE_CONTEXT = 'REGISTRATIONS'
                and rownum=1)),  nvl((select REGISTRATION_NUMBER
           from jai_party_reg_lines 
                where PARTY_REG_ID in (
                select b.PARTY_REG_ID
                from  OE_ORDER_HEADERS_all h , jai_party_regs b
                where h.SOLD_TO_ORG_ID=b.party_id
                AND h.ORDER_NUMBER=:P_ORDER_NO
                and b.party_site_id=BILL_TO_AD.SHIP_PARTY_SITE_ID
                AND party_type_code = 'THIRD_PARTY_SITE')
                --AND REGIME_ID  IN (10000,4)  --Commeneted By a developer
                --AND EFFECTIVE_TO is null
				AND TRUNC(SYSDATE) BETWEEN EFFECTIVE_FROM AND NVL(EFFECTIVE_TO,TRUNC(SYSDATE)+1)  --Added by a developer 31 JAN 2022
                AND registration_type_code  IN ('PAN')
                AND LINE_CONTEXT = 'REGISTRATIONS'
                and rownum=1),(select REGISTRATION_NUMBER
            from jai_party_reg_lines 
                where PARTY_REG_ID in (
                select b.PARTY_REG_ID
                from  OE_ORDER_HEADERS_all h , jai_party_regs b
                where h.SOLD_TO_ORG_ID=b.party_id
                AND h.ORDER_NUMBER=:P_ORDER_NO
                and b.party_site_id=BILL_TO_AD.BILL_PARTY_SITE_ID
                AND party_type_code = 'THIRD_PARTY_SITE')
                --AND REGIME_ID IN (10000,4)  --Commeneted By a developer
                --AND EFFECTIVE_TO is null
				AND TRUNC(SYSDATE) BETWEEN EFFECTIVE_FROM AND NVL(EFFECTIVE_TO,TRUNC(SYSDATE)+1)  --Added by a developer 31 JAN 2022
                AND registration_type_code  IN ('PAN')
                AND LINE_CONTEXT = 'REGISTRATIONS'
                and rownum=1)))CSTMR_PAN_NUMBER1,    --Added by a developer 2 MAR 21              
        REG_ADDRESS.ADDRESS                    REG_ADDRESS1   ,
        REG_ADDRESS.PHONE                      PH_NO          ,
        REG_ADDRESS.LOCATION_CODE              COM_NAME       ,
        BILL_TO_AD.BILL_TO_ADDRESS             BILL_TO_ADD1   ,
        BILL_TO_AD.SHIP_TO_ADDRESS             SHIP_DEL_ADD   ,
        BILL_TO_AD.BILL_TO_STATE        BILL_TO_STATE  ,
        BILL_TO_AD.SHIP_TO_STATE        SHIP_TO_STATE  ,
        BILL_TO_AD.PLACE_OF_SUPPLY                     ,
        h.CUST_PO_NUMBER                po_number      ,
        Haou.Attribute5                 OCI_CIRT       ,
        Haou.Attribute6                 ISO_CIRT       ,
       'QCI_'||Ood.Organization_Id||'.gif'  QCI ,
       'ISO_'||ood.Organization_id||'.gif'  ISO ,
        BH.PRODDATE   ||' '|| PRODTIME  REM_DATE       ,
        BH.BATCHCODE                                   ,     
        HLA.ADDRESS_LINE_1 ||','|| HLA.ADDRESS_LINE_2||','||HLA.ADDRESS_LINE_3||','|| 'Dist-'||LOC_INFORMATION15  ORG_ADDR1, 
        LOC_INFORMATION16 ||','||'PIN -'||HLA.POSTAL_CODE    ORG_ADDR2 ,
        HLA.TELEPHONE_NUMBER_1 PLANT_PHONE_NUMBER      ,
        DECODE(h.ATTRIBUTE10 , 'Without Pump' , 'No', 'With Pump'  , 'Yes' , 'Yes/No' ) PUMP,
        h.ATTRIBUTE4 TYPE_OF_WORK,
        (SELECT DISTINCT HSN_CODE FROM JAI_TAX_DET_FCT_LINES_V WHERE TRX_ID = L.HEADER_ID AND ENTITY_CODE ='OE_ORDER_HEADERS' AND ROWNUM =1 ) HSN_CODE ,
        --(select SUBSTR(FIRST_PARTY_PRIMARY_REG_NUM, 1,2) from JAI_TAX_LINES where TRX_ID = L.HEADER_ID and ENTITY_CODE ='OE_ORDER_HEADERS'  and rownum =1)ORG_CODE ,
        --(select SUBSTR(THIRD_PARTY_PRIMARY_REG_NUM, 1,2) from JAI_TAX_LINES where TRX_ID = L.HEADER_ID and ENTITY_CODE ='OE_ORDER_HEADERS' and rownum =1)ORG_CODE_1, -- Add by a developer 08-Jan-2019 4:31 PM
        (select nvl(SUBSTR(REGISTRATION_NUMBER, 1,2),'-') 
            from jai_party_reg_lines 
                where PARTY_REG_ID in (
                select b.PARTY_REG_ID
                from  OE_ORDER_HEADERS_all h , jai_party_regs b
                where h.SOLD_TO_ORG_ID=b.party_id
                AND h.ORDER_NUMBER=:P_ORDER_NO
                and b.party_site_id=BILL_TO_AD.BILL_PARTY_SITE_ID
                AND party_type_code = 'THIRD_PARTY_SITE')
                AND REGIME_ID  = 10000
                AND EFFECTIVE_TO is null
                AND registration_type_code   = 'GST'
                AND LINE_CONTEXT = 'REGISTRATIONS'
                and rownum=1) ORG_CODE,
              COALESCE(  
        (select nvl(SUBSTR(REGISTRATION_NUMBER, 1,2),'-') 
           from jai_party_reg_lines 
                where PARTY_REG_ID in (
                select b.PARTY_REG_ID
                from  OE_ORDER_HEADERS_all h , jai_party_regs b
                where h.SOLD_TO_ORG_ID=b.party_id
                AND h.ORDER_NUMBER=:P_ORDER_NO
                and b.party_site_id=BILL_TO_AD.SHIP_PARTY_SITE_ID
                AND party_type_code = 'THIRD_PARTY_SITE')
                AND REGIME_ID  = 10000
                AND EFFECTIVE_TO is null
                AND registration_type_code   = 'GST'
                AND LINE_CONTEXT = 'REGISTRATIONS'
                and rownum=1),(select MEANING from fnd_lookup_values where 
lookup_type = 'JA_IN_STATE_CODE'
AND UPPER(DESCRIPTION)= UPPER(BILL_TO_AD.SHIP_TO_STATE)),(select nvl(SUBSTR(REGISTRATION_NUMBER, 1,2),'-') 
            from jai_party_reg_lines 
                where PARTY_REG_ID in (
                select b.PARTY_REG_ID
                from  OE_ORDER_HEADERS_all h , jai_party_regs b
                where h.SOLD_TO_ORG_ID=b.party_id
                AND h.ORDER_NUMBER=:P_ORDER_NO
                and b.party_site_id=BILL_TO_AD.BILL_PARTY_SITE_ID
                AND party_type_code = 'THIRD_PARTY_SITE')
                AND REGIME_ID  = 10000
                AND EFFECTIVE_TO is null
                AND registration_type_code   = 'GST'
                AND LINE_CONTEXT = 'REGISTRATIONS'
                and rownum=1)) ORG_CODE_1,
        RTV.NAME PAYMENT_TERM,
        M.T030,
		CASE WHEN ( (select REGISTRATION_NUMBER
            from jai_party_reg_lines 
                where PARTY_REG_ID in (
                select b.PARTY_REG_ID
                from  OE_ORDER_HEADERS_all h , jai_party_regs b
                where h.SOLD_TO_ORG_ID=b.party_id
                AND h.ORDER_NUMBER=:P_ORDER_NO
                and b.party_site_id=BILL_TO_AD.BILL_PARTY_SITE_ID
                AND party_type_code = 'THIRD_PARTY_SITE')
                AND REGIME_ID  = 10000
                AND EFFECTIVE_TO is null
                AND registration_type_code   = 'GST'
                AND LINE_CONTEXT = 'REGISTRATIONS'
                AND rownum=1) IS NULL)
			  THEN 'Y'
		ELSE 'N'
		END CUS_FLAG
  from APPSREAD.RDC_BATCH_MASTER_HEADER     M              ,    
       APPSREAD.RDC_BATCH_TRX_HEADERS       BH             ,
       OE_ORDER_HEADERS_ALL                 H              ,
       OE_ORDER_LINES_ALL                   L              ,
      ORG_ORGANIZATION_DEFINITIONS          OOD            ,
      HR_ALL_ORGANIZATION_UNITS           HAOU         ,
      HR_LOCATIONS_ALL                    HLA          ,
      RA_TERMS_VL                         RTV          ,
  (select distinct  OH.ORDER_NUMBER                           , 
                    HR.LOCATION_ID                            ,
                    hr.location_code                          ,
    hr.location_code ||', '    || HR.ADDRESS_LINE_2     ||DECODE(HR.ADDRESS_LINE_2,null,'',CHR(10))
                              ||hr.address_line_3      ||DECODE(hr.address_line_3,NULL,'',chr(10))
                              ||hr.loc_information14   ||DECODE(hr.loc_information14,NULL,'',chr(10))
                              ||hr.loc_information15   ||DECODE(hr.loc_information15,NULL,'',chr(10)
                              ||hr.loc_information16   ||DECODE(hr.loc_information16,NULL,'',chr(10)))
                                                       ||DECODE(hr.postal_code,'',',') Address,
    NVL(HR.TELEPHONE_NUMBER_1,HR.TELEPHONE_NUMBER_2) PHONE
  from OE_ORDER_HEADERS_ALL OH      ,
    HZ_CUST_ACCOUNTS        HCA     ,
    HZ_CUST_ACCT_SITES_ALL  HCAS    ,
    hz_cust_site_uses_all   HCSU    ,
    hr_locations            HR
  WHERE OH.SOLD_TO_ORG_ID     = HCA.CUST_ACCOUNT_ID
  AND HCA.CUST_ACCOUNT_ID     = HCAS.CUST_ACCOUNT_ID
  and HCAS. CUST_ACCT_SITE_ID = HCSU.CUST_ACCT_SITE_ID
  AND OH.ship_from_org_id     = hr.inventory_organization_id(+)
  and HCSU.SITE_USE_CODE      = 'BILL_TO'
  and OH.ORDER_NUMBER         = :P_ORDER_NO
  ) REG_ADDRESS,
   (SELECT OOH.ORDER_NUMBER ORDER_NUMBER ,NVL(HPS_BILL.ATTRIBUTE1,'YES') TRUCKWISE_FLAG,
            HL_BILL.STATE   bill_to_state ,
--          HP_BILL.PARTY_NAME ||', '||
                                    HL_BILL.ADDRESS1    ||DECODE(HL_BILL.ADDRESS2,null,'',CHR(10))
                                  ||HL_BILL.ADDRESS2    ||DECODE(HL_BILL.ADDRESS3,null,'',CHR(10))  
                                  ||HL_BILL.ADDRESS3    ||DECODE(HL_BILL.ADDRESS4,null,'',CHR(10))  
                                  ||HL_BILL.ADDRESS4    ||DECODE(HL_BILL.CITY,null,'',CHR(10))  
                                  ||HL_BILL.CITY        ||DECODE(HL_BILL.STATE,null,'',',')
                                  ||HL_BILL.STATE       ||DECODE(HL_BILL.POSTAL_CODE,'',',') ||' ' ||HL_BILL.POSTAL_CODE BILL_TO_ADDRESS,
                                  HL_SHIP.STATE SHIP_TO_STATE ,
                                  HL_SHIP.CITY   place_of_supply,
      hl_ship.address1     ||
                                  DECODE(hl_ship.address2,NULL,'',chr(10)) 
                                  ||hl_ship.address2    ||DECODE(hl_ship.address3,NULL,'',chr(10))
                                  ||hl_ship.address3    ||DECODE(hl_ship.address4,NULL,'',chr(10))
                                  ||HL_SHIP.ADDRESS4    ||DECODE(HL_SHIP.CITY,null,'',CHR(10))
                                  ||HL_SHIP.CITY        ||DECODE(HL_SHIP.STATE,null,'',',')
                                  ||HL_SHIP.STATE       ||DECODE(HL_SHIP.POSTAL_CODE,'',',')
                                  ||''||HL_SHIP.POSTAL_CODE       SHIP_TO_ADDRESS ,
          OOH.TRANSACTIONAL_CURR_CODE     CURRENCY_CODE , 
          MP.ORGANIZATION_CODE ,
         (select   
               ejprl.EXEMPTION_NUM 
         from  jai_party_regs_v ejpr,
               jai_party_reg_lines ejprl
         where 1=1 
               and ejpr.party_reg_id=ejprl.party_reg_id
               and ejprl.LINE_CONTEXT='EXEMPTION'
               and ejpr.PARTY_CLASS_CODE='CUSTOMER'
               AND ejprl.EFFECTIVE_FROM <= TRUNC(OOH.ORDERED_DATE)
               AND (ejprl.EFFECTIVE_TO >= TRUNC(OOH.ORDERED_DATE)
                OR  ejprl.EFFECTIVE_TO IS NULL)                        --Added by a developer 6-Aug-2020
              -- and ejprl.EFFECTIVE_TO is null
               and ejpr.party_number=hcaa.account_number
               and ejpr.party_site_id=HCA_BILL.CUST_ACCT_SITE_ID and rownum=1) EXEMPTION_NUM,    -- Add by a developer 31- Dec - 2018
       (select   
               ejprl.EFFECTIVE_FROM 
         from  jai_party_regs_v ejpr,
               jai_party_reg_lines ejprl
         where 1=1 
               and ejpr.party_reg_id=ejprl.party_reg_id
               and ejprl.LINE_CONTEXT='EXEMPTION'
               and ejpr.PARTY_CLASS_CODE='CUSTOMER'
               AND ejprl.EFFECTIVE_FROM <= TRUNC(OOH.ORDERED_DATE)
               AND (ejprl.EFFECTIVE_TO >= TRUNC(OOH.ORDERED_DATE)
                OR  ejprl.EFFECTIVE_TO IS NULL)
              -- and ejprl.EFFECTIVE_TO is null
               and ejpr.party_number=hcaa.account_number
               and ejpr.party_site_id=HCA_BILL.CUST_ACCT_SITE_ID and rownum=1) EFFECTIVE_FROM,  --Added by a developer 6-Aug-2020
       (select   
               ejprl.EFFECTIVE_TO 
         from  jai_party_regs_v ejpr,
               jai_party_reg_lines ejprl
         where 1=1 
               and ejpr.party_reg_id=ejprl.party_reg_id
               and ejprl.LINE_CONTEXT='EXEMPTION'
               and ejpr.PARTY_CLASS_CODE='CUSTOMER'
               AND ejprl.EFFECTIVE_FROM <= TRUNC(OOH.ORDERED_DATE)
               AND (ejprl.EFFECTIVE_TO >= TRUNC(OOH.ORDERED_DATE)
                OR  ejprl.EFFECTIVE_TO IS NULL)
              -- and ejprl.EFFECTIVE_TO is null
               and ejpr.party_number=hcaa.account_number
               and ejpr.party_site_id=HCA_BILL.CUST_ACCT_SITE_ID and rownum=1) EFFECTIVE_TO,  --Added by a developer 6-Aug-2020
      (select   
              ejra.REPORTING_CODE REPORTING_CODE
        from  jai_party_regs_v ejpr,
              jai_party_reg_lines ejprl,
              JAI_reporting_associations_v ejra  
        where 1=1 
              and ejpr.party_reg_id=ejprl.party_reg_id
              and ejprl.party_reg_id=ejra.ENTITY_ID
              and ejra.reporting_code='SEZ'
              and ejprl.LINE_CONTEXT='EXEMPTION'
             -- and ejra.EFFECTIVE_TO is null
              and ejpr.party_number=hcaa.account_number
               and ejpr.party_site_id=HCA_BILL.CUST_ACCT_SITE_ID and rownum=1) REPORTING_CODE, -- Add by a developer 31- Dec - 2018    
               HCA_SHIP.CUST_ACCT_SITE_ID SHIP_PARTY_SITE_ID,
               HCA_BILL.CUST_ACCT_SITE_ID BILL_PARTY_SITE_ID               
  from    OE_ORDER_HEADERS_ALL        OOH           ,
          HZ_CUST_SITE_USES_ALL       HCS_SHIP      ,
          HZ_CUST_ACCT_SITES_ALL      HCA_SHIP      ,
          HZ_PARTY_SITES              HPS_SHIP      ,
          HZ_PARTIES                  HP_SHIP       ,
          HZ_LOCATIONS                HL_SHIP       ,
          HZ_CUST_SITE_USES_ALL       HCS_BILL      ,
          HZ_CUST_ACCT_SITES_ALL      HCA_BILL      ,
          HZ_PARTY_SITES              HPS_BILL      ,
          HZ_PARTIES                  HP_BILL       ,
          HZ_LOCATIONS                HL_BILL       ,
          mtl_parameters              mp            ,
          hz_cust_accounts_all        hcaa -- Add by a developer 31- Dec - 2018
  WHERE 1 = 1
  AND ooh.ship_to_org_id                         = hcs_ship.site_use_id
  AND hcs_ship.cust_acct_site_id                 = hca_ship.cust_acct_site_id
  AND hca_ship.party_site_id                     = hps_ship.party_site_id
  AND hps_ship.party_id                          = hp_ship.party_id
  AND hps_ship.location_id                       = hl_ship.location_id
  AND ooh.invoice_to_org_id                      = hcs_bill.site_use_id
  AND hcs_bill.cust_acct_site_id                 = hca_bill.cust_acct_site_id
  AND hca_bill.party_site_id                     = hps_bill.party_site_id
  AND hps_bill.party_id                          = hp_bill.party_id
  AND hps_bill.location_id                       = hl_bill.location_id
  AND mp.organization_id(+)                      = ooh.ship_from_org_id
  AND HCAA.PARTY_ID                             =  HP_SHIP.PARTY_ID  -- Add by a developer 31- Dec - 2018
    and HCAA.PARTY_ID                             = HP_BILL.PARTY_ID 
  and HCA_BILL.CUST_ACCOUNT_ID                  = HCAA.CUST_ACCOUNT_ID
  and HCA_SHIP.CUST_ACCOUNT_ID                  = HCAA.CUST_ACCOUNT_ID
  --and OOH.ORDER_NUMBER                           =:P_ORDER_NO
  ) BILL_TO_AD
 where M.T004                                      = H.ORDER_NUMBER
and M.T004                                        = BH.SALESORDER
and H.HEADER_ID                                   = L.HEADER_ID
and REG_ADDRESS.ORDER_NUMBER(+)                   = H.ORDER_NUMBER
and L.FLOW_STATUS_CODE                            = NVL(:P_STATUS,L.FLOW_STATUS_CODE)
AND Bill_to_Ad.Order_number(+)                    = H.order_number
and M.T004                                        = :P_ORDER_NO
and M.T003                                        = :P_LINENUM
and BH.LINENUMBER                                 = :P_LINENUM 
and L.LINE_NUMBER||'.'||L.SHIPMENT_NUMBER         = :P_LINENUM
and M.T002                                        = OOD.ORGANIZATION_CODE
and OOD.ORGANIZATION_ID                           = :P_ORG_ID
and OOD.ORGANIZATION_ID                           = HAOU.ORGANIZATION_ID 
and HAOU.LOCATION_ID                              = HLA.LOCATION_ID 
and RTV.TERM_ID                                   = H.PAYMENT_TERM_ID
