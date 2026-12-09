"""Bank statement matching (app.services.bank_reco.matcher): the accountant's reco steps, on made-up data."""

import datetime as dt

from app.services.bank_reco import matcher as m
from app.services.bank_reco.statements import Line

D = lambda day: dt.date(2026, 12, day)  # noqa: E731


def ln(no, day, narr, debit=0.0, credit=0.0, ref=""):
    return Line(no, D(day), narr, ref, debit, credit)


def item(key, kind, number, day, amount, state=m.OUTSTANDING, party=""):
    return m.ErpItem(key, kind, number, D(day), amount, party, state)


def tag(res, no):
    return res.tags[no].tag


def test_receipt_matched_by_last_six_digits_and_exact_amount():
    lines = [ln(1, 3, "NEFT-ABC CONSTRUCTIONS-UTR 749173 HDFC", credit=500000.0),
             ln(2, 3, "NEFT-OTHER 111111", credit=500000.0)]
    res = m.match(lines, [item("r1", m.RECEIPT, "NE/HYD/011226/749173", 2, 500000.0)])
    assert res.tags[1].items == ["r1"] and res.tags[1].how == "Reference + amount"
    assert tag(res, 2) == m.T_BANK_IN  # same amount but the digits are not in its narration


def test_receipt_with_two_qualifying_lines_is_not_accepted_by_reference():
    lines = [ln(1, 3, "NEFT 749173 A", credit=1000.0), ln(2, 3, "NEFT 749173 B", credit=1000.0)]
    res = m.match(lines, [item("r1", m.RECEIPT, "X/749173", 2, 1000.0)])
    assert res.matched.get("r1", (0, ""))[1] != "Reference + amount"  # ambiguous: not by reference
    assert res.control["ok"]


def test_no_bank_line_is_used_twice():
    lines = [ln(1, 3, "RTGS 123456", credit=2000.0)]
    res = m.match(lines, [item("a", m.RECEIPT, "A/123456", 3, 2000.0), item("b", m.RECEIPT, "B/123456", 3, 2000.0)])
    assert sum(1 for k in ("a", "b") if k in res.matched) <= 1


def test_bulk_receipt_matched_to_the_group_of_small_credits():
    small = [ln(i, 4, f"NEFT FROM CUSTOMER {i}", credit=100.0 + i) for i in range(1, 184)]
    total = round(sum(x.credit for x in small), 2)
    res = m.match(small, [item("ho", m.RECEIPT, "NE/HO/011226/413171", 3, total)])
    assert res.matched["ho"][1] == "Group of bank lines" and len(res.matched["ho"][0]) == 183
    assert all(tag(res, x.no) == m.T_ERP for x in small)


def test_cheque_equals_the_loan_repay_debits_of_the_day():
    lines = [ln(1, 3, "Loan Repay 1", debit=100000.0), ln(2, 3, "Loan Repay 2", debit=120410.0),
             ln(3, 3, "Loan Repay 3", debit=150000.0), ln(4, 3, "Loan Repay 4", debit=100000.0),
             ln(5, 3, "Loan Repay 5", debit=100000.0), ln(6, 3, "Salary", debit=999.0)]
    res = m.match(lines, [item("c", m.PAYMENT, "900001", 3, -570410.0)])
    assert sorted(res.matched["c"][0]) == [1, 2, 3, 4, 5]
    assert tag(res, 6) == m.T_BANK_OUT


def test_payment_by_amount_and_date_and_negative_payment_is_an_inflow():
    lines = [ln(1, 4, "WCDL closed on maturity", debit=19014836.0), ln(2, 4, "WCDL disbursal", credit=19000000.0)]
    items = [item("p1", m.PAYMENT, "777", 4, -19014836.0), item("p2", m.PAYMENT, "778", 4, 19000000.0)]
    res = m.match(lines, items)
    assert res.matched["p1"][0] == [1] and res.matched["p2"][0] == [2]


def test_payment_date_tolerance():
    lines = [ln(1, 7, "NEFT PAY", debit=5000.0)]
    assert "p" in m.match(lines, [item("p", m.PAYMENT, "1", 5, -5000.0)]).matched  # 2 days apart
    assert "p" not in m.match(lines, [item("p", m.PAYMENT, "1", 1, -5000.0)]).matched  # 6 days apart


def test_fund_transfer_by_amount_date_and_direction():
    lines = [ln(1, 3, "FT TO HDFC", debit=10000000.0), ln(2, 3, "FT FROM HSBC", credit=10000000.0)]
    items = [item("out", m.TRANSFER, "IDFC TO CC", 3, -10000000.0), item("in", m.TRANSFER, "HSBC TO IDFC", 3, 10000000.0)]
    res = m.match(lines, items)
    assert res.matched["out"][0] == [1] and res.matched["in"][0] == [2]


def test_big_early_month_unmatched_lines_are_previous_month_not_a_difference():
    lines = [ln(1, 2, "NEFT BIG", credit=2578082.0), ln(2, 2, "NEFT BIGGER", credit=3000000.0),
             ln(3, 2, "NEFT SMALL", credit=500000.0), ln(4, 9, "NEFT LATE BIG", credit=3000000.0)]
    res = m.match(lines, [])
    assert [tag(res, n) for n in (1, 2, 3, 4)] == [m.T_PREV, m.T_PREV, m.T_BANK_IN, m.T_BANK_IN]


def test_control_totals_balance_and_every_line_is_tagged():
    lines = [ln(1, 3, "A 749173", credit=500000.0), ln(2, 3, "pay", debit=7000.0), ln(3, 2, "X", credit=2500000.0),
             ln(4, 8, "Y", credit=12.0)]
    res = m.match(lines, [item("r", m.RECEIPT, "R/749173", 3, 500000.0), item("p", m.PAYMENT, "9", 3, -7000.0)])
    c = res.control
    assert c["ok"] and c["tagged"] == 4
    assert c["credits"]["bank_total"] == 3000012.0
    assert c["credits"]["erp_outstanding"] == 500000.0 and c["credits"]["previous_month"] == 2500000.0
    assert c["credits"]["not_in_erp"] == 12.0 and c["debits"]["erp_outstanding"] == 7000.0


def test_reconciled_item_takes_its_own_line_before_an_outstanding_twin():
    lines = [ln(1, 3, "NEFT ONE", credit=1000.0), ln(2, 3, "NEFT TWO", credit=1000.0)]
    items = [item("open", m.PAYMENT, "1", 3, 1000.0, m.OUTSTANDING), item("done", m.PAYMENT, "2", 3, 1000.0, m.RECONCILED)]
    res = m.match(lines, items)
    assert res.matched["done"][0] == [1]  # the reconciled one is served first
    assert res.tags[1].erp_state == m.RECONCILED and res.tags[2].erp_state == m.OUTSTANDING


def test_ambiguous_receipt_amount_is_left_alone():
    lines = [ln(1, 3, "NEFT", credit=1500.0)]
    items = [item("a", m.RECEIPT, "A/1", 3, 1500.0), item("b", m.RECEIPT, "B/2", 3, 1500.0)]
    res = m.match(lines, items)
    assert not res.matched  # two receipts could be this credit: not guessed


def test_several_vouchers_paid_in_one_bank_line():
    lines = [ln(1, 5, "BULK PAYMENT FILE", debit=6000.0)]
    items = [item("a", m.PAYMENT, "1", 5, -1000.0), item("b", m.PAYMENT, "2", 5, -2000.0), item("c", m.PAYMENT, "3", 5, -3000.0)]
    res = m.match(lines, items)
    assert sorted(res.tags[1].items) == ["a", "b", "c"]
