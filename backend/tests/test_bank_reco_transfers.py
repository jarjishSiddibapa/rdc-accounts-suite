"""Bank account transfers in Bank Reco: identified from the ERP's transfer register (the table behind the Interbank
Transactions report), not from the words 'Bank Transfer'. Made-up data."""

import datetime as dt

from app.services.bank_reco import analysis, matcher as m, rules, sql as q, workbook
from app.services.bank_reco.statements import Line

DT = dt.datetime
ME = "10092"  # this bank's account id in the register


def reg_row(no, day, amount, src, dst, status="SETTLED", desc="", src_num="S-1", dst_num="D-1"):
    return {"TRANSFER_NO": no, "STATUS": status, "TRANSACTION_DATE": DT(2026, 12, day), "AMOUNT": amount,
            "SOURCE_ID": src, "SOURCE_NUM": src_num, "SOURCE_NAME": f"Bank {src}",
            "DEST_ID": dst, "DEST_NUM": dst_num, "DEST_NAME": f"Bank {dst}", "DESCRIPTION": desc}


def je(name, amount, day=1, line=1):
    return {"C_JE_JOURNAL_ENTRY_NAME": name, "C_JE_LINE_NUMBER": line, "C_JE_EFFECTIVE_DATE": DT(2026, 12, day),
            "C_JE_POSTED_DATE": DT(2026, 12, day), "C_JE_LINE_TYPE": "Debit" if amount > 0 else "Credit",
            "C_JE_CURRENCY": "INR", "C_JE_TRANS_AMOUNT": amount, "C_JE_AMOUNT": amount}


def info(header, name, line=1, day=1, **extra):
    base = {"JE_HEADER_ID": header, "REVERSED_JE_HEADER_ID": None, "JE_SOURCE": "Manual", "JE_CATEGORY": "Adjustment",
            "REVERSED_JE_NAME": None, "TRANSFER_INFO": None}
    base.update(extra)
    return (name, line, DT(2026, 12, day)), base


def run_rules(lines, infos, register_rows):
    data = {q.AP_ID: [], rules.REC: [], q.JE_ID: lines, q.ERR_ID: [],
            "register": rules.register_entries(register_rows, ME)}
    return rules.apply_rules(data, dict(infos))[0]


# ---- the register from this bank's side ---------------------------------------------------------------------------
def test_register_entries_take_the_direction_from_this_banks_side():
    rows = [reg_row(1, 1, 500.0, "10011", ME, desc="BNG TO CC", src_num="14722380000014"),
            reg_row(2, 1, 700.0, ME, "10011"),
            reg_row(3, 1, 900.0, "10011", "27000"),  # between two other banks
            reg_row(4, 1, 100.0, ME, ME)]  # a bank to itself
    got = rules.register_entries(rows, ME)
    assert [(x["no"], x["amount"], x["direction"]) for x in got] == [("1", 500.0, "In"), ("2", -700.0, "Out")]
    assert got[0]["other_num"] == "14722380000014" and got[0]["narration"] == "BNG TO CC"


# ---- journal lines: by transfer number, or by amount + date --------------------------------------------------------
def test_a_journal_line_with_the_transfer_number_gets_the_transfer_details():
    kept = run_rules([je("Bank Transfers INR", -500.0)],
                     [info(1, "Bank Transfers INR", JE_SOURCE="Cash Management", JE_CATEGORY="Bank Transfers",
                           TRANSFER_INFO="INITIATED|INITIATED|7")],
                     [reg_row(7, 1, 500.0, ME, "10011", "INITIATED", "CC TO BNG")])
    (r,) = kept["transfers"]
    assert (r["TRANSFER_NO"], r["TRANSFER_DIRECTION"], r["TRANSFER_NARRATION"], r["TRANSFER_STATUS"]) == (
        "7", "Out", "CC TO BNG", "Initiated")
    assert r["TRANSFER_MATCH"] == "ERP transfer number" and "Bank 10011" in r["TRANSFER_TO"]


def test_a_hand_made_journal_equal_to_an_unlinked_transfer_goes_to_the_bank_transfer_sheet():
    kept = run_rules([je("Manual 55", 34_000_000.0, day=1)], [info(5, "Manual 55")],
                     [reg_row(7368, 1, 34_000_000.0, "10011", ME, desc="BNG TO CC")])
    assert kept["journals"] == []
    (r,) = kept["transfers"]
    assert r["TRANSFER_NO"] == "7368" and r["TRANSFER_MATCH"] == "Amount + date"
    assert workbook._bt_how(r) == "Amount + date (ERP register)"


def test_amount_and_date_is_not_enough_when_it_is_ambiguous_or_the_direction_differs():
    # two journal lines, one transfer: nobody is chosen
    kept = run_rules([je("Manual A", 1000.0, line=1), je("Manual B", 1000.0, line=2)],
                     [info(1, "Manual A", 1), info(1, "Manual B", 2)],
                     [reg_row(9, 1, 1000.0, "10011", ME)])
    assert len(kept["journals"]) == 2 and kept["transfers"] == []
    # same amount and date but the money goes the other way
    kept = run_rules([je("Manual C", 1000.0)], [info(2, "Manual C")], [reg_row(9, 1, 1000.0, ME, "10011")])
    assert len(kept["journals"]) == 1 and kept["transfers"] == []
    # another date
    kept = run_rules([je("Manual D", 1000.0, day=2)], [info(3, "Manual D", day=2)],
                     [reg_row(9, 1, 1000.0, "10011", ME)])
    assert len(kept["journals"]) == 1 and kept["transfers"] == []


def test_a_cancelled_transfer_and_a_transfer_that_has_its_own_journal_do_not_claim_a_look_alike():
    kept = run_rules([je("Manual E", 1000.0)], [info(1, "Manual E")],
                     [reg_row(9, 1, 1000.0, "10011", ME, status="CANCELED")])
    assert len(kept["journals"]) == 1
    kept = run_rules([je("Bank Transfers INR", 1000.0, line=1), je("Manual F", 1000.0, line=2)],
                     [info(1, "Bank Transfers INR", 1, JE_SOURCE="Cash Management", JE_CATEGORY="Bank Transfers",
                           TRANSFER_INFO="INITIATED|INITIATED|9"), info(2, "Manual F", 2)],
                     [reg_row(9, 1, 1000.0, "10011", ME, status="INITIATED")])
    assert [r["C_JE_JOURNAL_ENTRY_NAME"] for r in kept["journals"]] == ["Manual F"]


def test_without_a_register_the_old_identification_still_works():
    kept = run_rules([je("CM 1", 10.0)], [info(1, "CM 1", JE_SOURCE="Cash Management", JE_CATEGORY="Bank Transfers")], [])
    (r,) = kept["transfers"]
    assert workbook._bt_how(r) == "Journal category Bank Transfers"


# ---- the statement side --------------------------------------------------------------------------------------------
def line(no, day, narr, debit=0.0, credit=0.0):
    return Line(no, dt.date(2026, 12, day), narr, "", debit, credit)


def tr_item(key, day, amount, no, other_num="", narr="", state=m.OUTSTANDING):
    it = m.ErpItem(key, m.TRANSFER, f"Bank Transfers {no}", dt.date(2026, 12, day), amount, "", state)
    it.transfer = {"no": str(no), "from": "A", "to": "B", "narration": narr, "direction": "In" if amount > 0 else "Out",
                   "other_num": other_num}
    return it


def test_a_transfer_item_takes_its_line_and_is_labelled_with_the_transfer():
    res = m.match([line(1, 2, "RTGS HSBC", credit=6_000_000.0)], [tr_item("t", 1, 6_000_000.0, 7365, narr="HSBC TO CC")])
    assert res.tags[1].tag == m.T_ERP and res.tags[1].how == "Bank transfer 7365: HSBC TO CC"


def test_look_alike_transfers_are_told_apart_by_the_other_banks_account_number():
    # two 1 crore credits on the same day, from two different banks: the narration names the sender's account
    lines = [line(1, 3, "NEFT FROM 006479786001 HSBC", credit=10_000_000.0),
             line(2, 3, "NEFT FROM 14722380000014 HDFC", credit=10_000_000.0)]
    items = [tr_item("hsbc", 3, 10_000_000.0, 1, other_num="006479786001", narr="HSBC TO CC"),
             tr_item("bng", 3, 10_000_000.0, 2, other_num="14722380000014", narr="BNG TO CC")]
    res = m.match(lines, list(reversed(items)))
    assert res.matched["hsbc"][0] == [1] and res.matched["bng"][0] == [2]


def test_a_settled_register_transfer_without_a_journal_line_still_explains_its_bank_line():
    reg = rules.register_entries([reg_row(5, 4, 22_000_000.0, "10011", ME, desc="BNG TO CC")], ME)
    res = m.match([line(1, 4, "NEFT BNG", credit=22_000_000.0)], [], register=reg)
    assert res.tags[1].tag == m.T_ERP and "Bank transfer 5" in res.tags[1].how and res.control["ok"]
    # ... but not when a journal line of the list is that transfer's (it is handled with the items)
    res = m.match([line(1, 4, "NEFT BNG", credit=22_000_000.0), line(2, 4, "NEFT OTHER", credit=22_000_000.0)],
                  [tr_item("t", 4, 22_000_000.0, 5)], register=reg)
    assert sorted(res.matched["t"][0]) in ([1], [2]) and sum(1 for t in res.tags.values() if t.tag == m.T_ERP) == 1


def test_an_unmatched_line_with_the_amount_of_an_unsettled_transfer_gets_a_note():
    reg = rules.register_entries([reg_row(8, 4, 500_000.0, ME, "10011", status="INITIATED", desc="CC TO BNG")], ME)
    res = m.match([line(1, 4, "RTGS OUT", debit=500_000.0)], [], register=reg)
    t = res.tags[1]
    assert t.tag == m.T_BANK_OUT and "Bank transfer 8: CC TO BNG" in t.note and "Initiated" in t.note
    assert res.control["ok"]


def test_erp_items_carry_the_transfer_of_their_journal_row():
    data = {"transfers": [dict(je("Bank Transfers INR", -5.0), TRANSFER_NO="3", TRANSFER_FROM="A", TRANSFER_TO="B",
                               TRANSFER_NARRATION="X TO Y", TRANSFER_DIRECTION="Out")],
            "negotiable": [], "remitted": [], "journals": [dict(je("Manual", 1.0))]}
    items = analysis.erp_items(data, {}, [])
    by = {i.sheet: i for i in items}
    assert by["Bank Transfer"].transfer["no"] == "3" and by["Journal entries"].transfer is None


def test_look_alike_transfers_without_evidence_are_still_named_by_the_date_pass():
    lines = [line(1, 3, "FT A", credit=10_000_000.0), line(2, 3, "FT B", credit=10_000_000.0)]
    items = [tr_item("x", 3, 10_000_000.0, 1, narr="HSBC TO CC"), tr_item("y", 3, 10_000_000.0, 2, narr="BNG TO CC")]
    res = m.match(lines, items)
    hows = sorted(t.how for t in res.tags.values())
    assert hows == ["Bank transfer 1: HSBC TO CC (amount + date)", "Bank transfer 2: BNG TO CC (amount + date)"]
