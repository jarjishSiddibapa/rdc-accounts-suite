"""Turn the AR data of an invoice without a batch record into the row the invoice page is drawn from.

Port of ``build`` / ``with_lines`` of the desktop app (invoice_pdf_from_ar.py), unchanged in what it decides: any
problem found while checking the data against AR and the e-invoice means the invoice is not drawn at all.
"""

from __future__ import annotations

from .render import _plain


def number(v):
    return None if v is None else float(v)


def money(v) -> str:
    return f"{v:,.2f}"


def build(n: str, d: dict, invoice_no=None):
    """-> (template row, e-invoice row, per-line values, problems). Any problem means: do not render."""
    heads = [h for h in d["h"] if invoice_no is None or str(h["TRX_NUMBER"]) == str(invoice_no)]
    if len(heads) != 1:
        return None, None, None, [f"{len(heads)} AR invoice headers"]
    h = heads[0]
    lines = [x for x in d["lines"] if x["CUSTOMER_TRX_ID"] == h["CUSTOMER_TRX_ID"]]
    problems: list[str] = []
    if len(lines) != h["LINE_COUNT"]:
        problems.append(f"{len(lines)} of {h['LINE_COUNT']} AR lines carry this GST number")
    if not lines:
        return None, None, None, problems or ["no AR lines"]
    taxes = {x["TAX_LINE_ID"]: x for x in d["tax"]}.values()
    our = {x["OUR_GSTIN"] for x in taxes if x["OUR_GSTIN"]}
    if len(our) != 1:
        problems.append(f"RDC GSTIN on the tax lines: {sorted(our)}")
    items = []
    for ln in lines:
        mine = [x for x in taxes if x["TRX_LINE_ID"] == ln["CUSTOMER_TRX_LINE_ID"]]
        amount, rate = {"CGST": 0.0, "SGST": 0.0, "IGST": 0.0}, {}
        for x in mine:
            kind = next((k for k in amount if str(x["TAX_RATE_CODE"]).upper().startswith(k)), None)
            if kind is None:
                problems.append(f"tax code {x['TAX_RATE_CODE']} is not handled")
                continue
            amount[kind] += float(x["TAX_AMOUNT"])
            rate[kind] = x["TAX_RATE_PERCENTAGE"]
        basic = float(ln["EXTENDED_AMOUNT"])
        items.append(dict(ln=ln, basic=basic, tax=amount, rate=rate, gross=round(basic + sum(amount.values()), 2)))
    total = float(h["INVOICE_AMOUNT"])
    gross = round(sum(i["gross"] for i in items), 2)
    if abs(gross - total) > 0.05:
        problems.append(f"lines + tax Rs {gross:,.2f} differ from the AR invoice amount Rs {total:,.2f}")
    tax_total = sum(sum(i["tax"].values()) for i in items)
    if abs(tax_total - float(h["AR_TAX"] or 0)) > 0.05:
        problems.append("GST tax lines differ from the AR tax lines")
    einv = d["einv"][0] if len(d["einv"]) == 1 else None
    if len(d["einv"]) > 1:
        problems.append(f"{len(d['einv'])} e-invoices for this number")
    if einv and abs(float(einv["VALDTLS_TOTINVVAL"]) - total) > 1.0:
        problems.append(f"e-invoice total Rs {float(einv['VALDTLS_TOTINVVAL']):,.2f} differs from AR Rs {total:,.2f}")

    order = d["order"].get(lines[0]["CUSTOMER_TRX_LINE_ID"])
    first = items[0]
    state_code = h["ORG_ID"] or ""
    row = {k: h[k] for k in (
        "ORG_ID", "ORG_ADDR1", "ORG_ADDR2", "PLANT_PHONE_NUMBER", "CUST_CODE", "CUST_NAME", "BILL_TO_ADD1", "SHIP_DEL_ADD",
        "CSTMR_GST_NUMBER", "CSTMR_GST_NUMBER1", "CSTMR_PAN_NUMBER", "CSTMR_PAN_NUMBER1", "PAYMENT_TERM", "EXEMPTION_NUM",
        "BILL_TO_STATE", "SHIP_TO_STATE", "ORG_CODE", "ORG_CODE_1", "PLACE_OF_SUPPLY", "OCI_CIRT", "TRUCKWISE_FLAG")}
    row.update(
        ORG_GSTNO=next(iter(our), None),
        TAN="MUMR22552F" if h["TRX_DATE"].year < 2022 else "PNER28625C",
        KFC_ORG="Y" if state_code in ("KO1", "KO2", "TV1", "TV2", "TR1") else None,
        BG_ORG="Y" if state_code in ("BG2", "BG3", "BG5") else None,
        BG2_ORG="Y" if state_code == "BG4" else None,
        BG3_ORG="Y" if state_code in ("BG9", "B11") else None,
        ORDER_NO=n.replace("_", "-"),
        TICKET_DAT=f"{h['TRX_DATE']:%Y-%m-%d}",  # q1 returns this text; the page formats it
        PRODTIME=None,
        VEHICLENUMBER=None,
        SALESORDER1=order["ORDER_NUMBER"] if order else None,
        CUST_PO_NUM=h["PURCHASE_ORDER"],
        TYPE_OF_WORK=order["TYPE_OF_WORK"] if order else None,
        DESCRI=first["ln"]["DESCRIPTION"],
        HSN_CODE=first["ln"]["HSN_CODE"],
        UOM=first["ln"]["UOM_CODE"],
        PROD_QTY=number(first["ln"]["QUANTITY"]),
        UNITPRICE=number(first["ln"]["UNIT_SELLING_PRICE"]),
        CGST_RATE=first["rate"].get("CGST"), CGST=round(first["tax"]["CGST"], 2),
        SGST_RATE=first["rate"].get("SGST"), SGST=round(first["tax"]["SGST"], 2),
        IGST_RATE=first["rate"].get("IGST"), IGST=round(first["tax"]["IGST"], 2),
        GROSS_AMT=first["gross"],
        TCS_RATE=None, TCS=None, KFC_RATE=None, KFC=0,
        INV_TOTAL=round(total, 2),
        CEMENT_TYPE=None, MAX_AGG_SIZE=None, ADMIXTURE_TYPE=None, SLUMP=None, BATCHCODE=None,
        TO_ORDQTY=None, CUM_QTY=None,
    )
    return row, einv, items, problems


def line_fields(k: int, item: dict) -> dict[int, str]:
    """Template field number -> text for one item row (field numbers of the 97-field template)."""
    ln = item["ln"]
    return {63: str(k), 64: str(ln["DESCRIPTION"] or ""), 65: str(ln["HSN_CODE"] or ""), 66: str(ln["UOM_CODE"] or ""),
            67: money(float(ln["QUANTITY"])), 68: money(float(ln["UNIT_SELLING_PRICE"])), 69: money(item["basic"]),
            70: _plain(item["rate"].get("CGST")), 71: money(item["tax"]["CGST"]),
            72: _plain(item["rate"].get("SGST")), 73: money(item["tax"]["SGST"]),
            74: _plain(item["rate"].get("IGST")), 75: money(item["tax"]["IGST"]), 76: money(item["gross"])}


def with_lines(row: dict, einv, items) -> dict:
    """The template row ready to render: every AR line gets its own item row; basic amount is AR's line amount."""
    row = dict(row)
    first = line_fields(1, items[0])
    row["_FIELD_VALUES"] = {69: first[69]}
    row["_FIT_FIELDS"] = [67, 68, 69, 71, 73, 75, 76]  # numbers of a whole consolidated invoice are long
    if len(items) > 1:
        units = {i["ln"]["UOM_CODE"] for i in items}
        qty = sum(float(i["ln"]["QUANTITY"]) for i in items)
        row["_FIELD_VALUES"][89] = money(qty) if len(units) == 1 else ""  # 'Quantity with this load' = whole invoice
        row["_EXTRA_ITEM_ROWS"] = [line_fields(k, it) for k, it in enumerate(items[1:], 2)]
    if einv:
        row["TRUCKWISE_FLAG"] = "YES"  # an e-invoice exists: this is the tax invoice, not a delivery challan
    return row
