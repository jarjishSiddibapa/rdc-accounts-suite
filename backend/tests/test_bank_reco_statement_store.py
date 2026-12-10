"""The kept bank statements: stored lines, replacement of re-uploaded dates, gaps, the period of a report."""

import datetime as dt
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.jobs import JobUserError
from app.models import User
from app.services.bank_reco import statement_store as store, statements as stm
from app.services.bank_reco.models import BankRecoStatement, BankRecoStatementLine

D = dt.date


def stmt(rows):
    """rows: (date, debit, credit, balance) oldest first."""
    st = stm.Statement(stm.GENERIC, account_number="000123456789")
    for i, (d, dr, cr, bal) in enumerate(rows, start=1):
        st.lines.append(stm.Line(i, d, f"line {i}", "", dr, cr, bal))
    st.opening = round(rows[0][3] - (rows[0][2] - rows[0][1]), 2)
    st.closing = rows[-1][3]
    st.proof_difference = round(st.opening + sum(x.net for x in st.lines) - st.closing, 2)
    return st


class Store(unittest.TestCase):
    def setUp(self):
        eng = create_engine("sqlite://")
        Base.metadata.create_all(eng, tables=[User.__table__, BankRecoStatement.__table__, BankRecoStatementLine.__table__])
        self.db = sessionmaker(bind=eng, expire_on_commit=False)()
        self.db.add_all([User(id=5, email="asha@rdc.in", first_name="Asha", last_name="Rao", password_hash="x", role="user"),
                         User(id=6, email="only.email@rdc.in", password_hash="x", role="user")])
        self.db.commit()
        self.addCleanup(self.db.close)
        self.nov = stmt([(D(2026, 11, 2), 0, 500, 1500), (D(2026, 11, 20), 200, 0, 1300), (D(2026, 11, 30), 0, 100, 1400)])
        self.dec = stmt([(D(2026, 12, 1), 0, 2500000, 2501400), (D(2026, 12, 4), 400, 0, 2501000)])

    def test_every_line_is_kept_and_a_report_sees_its_own_period(self):
        store.store(self.db, 1, self.nov, "nov.csv", 5)
        store.store(self.db, 1, self.dec, "dec.csv", 5)
        full = store.load(self.db, 1, "generic")
        self.assertEqual(len(full.lines), 5)
        self.assertEqual((full.opening, full.closing, full.proves), (1000.0, 2501000.0, True))
        nov = store.load(self.db, 1, "generic", D(2026, 11, 30))
        self.assertEqual((len(nov.lines), nov.closing, nov.proves), (3, 1400.0, True))
        # the December lines are still there for December
        dec = store.load(self.db, 1, "generic", D(2026, 12, 31), D(2026, 12, 1))
        self.assertEqual((len(dec.lines), dec.opening, dec.closing), (2, 1400.0, 2501000.0))
        self.assertIsNone(store.load(self.db, 2, "generic"))
        self.assertIsNone(store.load(self.db, 1, "generic", D(2026, 10, 31)))

    def test_a_line_already_stored_is_not_stored_again(self):
        store.store(self.db, 1, self.nov, "nov.csv", 5)
        again = store.store(self.db, 1, self.nov, "nov again.csv", 5)
        self.assertEqual((again["lines"], again["added_lines"], again["already_stored_lines"]), (3, 0, 3))
        self.assertEqual(len(store.load(self.db, 1, "generic").lines), 3)
        # a longer file with the same November lines plus December only adds December
        longer = stmt([(x.date, x.debit, x.credit, x.balance) for x in self.nov.lines] +
                      [(x.date, x.debit, x.credit, x.balance) for x in self.dec.lines])
        up = store.store(self.db, 1, longer, "all.csv", 5)
        self.assertEqual((up["added_lines"], up["already_stored_lines"]), (2, 3))
        full = store.load(self.db, 1, "generic")
        self.assertEqual((len(full.lines), full.proves), (5, True))
        self.assertEqual(store.coverage(self.db)[1]["lines"], 5)
        # another bank is not touched
        store.store(self.db, 2, self.nov, "n.csv", 5)
        self.assertEqual(len(store.load(self.db, 1, "generic").lines), 5)

    def test_a_part_day_file_adds_only_what_is_missing_and_keeps_the_day_in_order(self):
        day = D(2026, 11, 20)
        a = stmt([(D(2026, 11, 19), 0, 1000, 5000), (day, 100, 0, 4900), (day, 0, 50, 4950), (day, 20, 0, 4930)])
        # a later download of the same day holds the first two lines and a line the first file did not have
        part = stmt([(day, 100, 0, 4900), (day, 0, 50, 4950), (day, 30, 0, 4920), (day, 10, 0, 4910)])
        for st_ in (a, part):  # the same booking reads the same in both downloads
            for x in st_.lines:
                x.narration = f"BOOKING {x.balance:.0f}"
        store.store(self.db, 1, a, "full.csv", 5)
        up = store.store(self.db, 1, part, "part.csv", 5)
        self.assertEqual((up["added_lines"], up["already_stored_lines"]), (2, 2))
        st = store.load(self.db, 1, "generic")
        self.assertEqual(len(st.lines), 6)
        balances = [x.balance for x in st.lines if x.date == day]
        self.assertEqual(balances[:2], [4900.0, 4950.0])  # the shared lines stay in the bank's order
        self.assertEqual(sorted(balances), [4900.0, 4910.0, 4920.0, 4930.0, 4950.0])

    def test_genuine_repeats_in_the_banks_own_statement_are_both_kept(self):
        d = D(2026, 11, 5)
        twice = stmt([(d, 0, 1000, 2000), (d, 0, 1000, 3000)])
        for x in twice.lines:
            x.narration = "UPI SMALL CREDIT"
        store.store(self.db, 1, twice, "a.csv", 5)
        self.assertEqual(len(store.load(self.db, 1, "generic").lines), 2)
        store.store(self.db, 1, twice, "a again.csv", 5)  # the same file again: still two, not four
        self.assertEqual(len(store.load(self.db, 1, "generic").lines), 2)
        # without a balance column two identical lines are counted, not merged
        bare = stmt([(d, 0, 1000, 0), (d, 0, 1000, 0)])
        for x in bare.lines:
            x.balance, x.narration = None, "UPI X"
        store.store(self.db, 3, bare, "b.csv", 5)
        store.store(self.db, 3, bare, "b again.csv", 5)
        self.assertEqual(len(store.load(self.db, 3, "generic").lines), 2)
        three = stmt([(d, 0, 1000, 0)] * 3)
        for x in three.lines:
            x.balance, x.narration = None, "UPI X"
        up = store.store(self.db, 3, three, "c.csv", 5)
        self.assertEqual((up["added_lines"], up["already_stored_lines"]), (1, 2))

    def test_missing_lines_are_found_from_the_running_balance(self):
        gap = stmt([(D(2026, 11, 2), 0, 500, 1500)])
        gap2 = stmt([(D(2026, 11, 9), 0, 100, 2100)])  # 1500 -> 2100 with only 100 credited: 500 is missing
        store.store(self.db, 1, gap, "a.csv", 5)
        store.store(self.db, 1, gap2, "b.csv", 5)
        st = store.load(self.db, 1, "generic")
        self.assertFalse(st.proves)
        self.assertEqual(st.proof_difference, -500.0)
        self.assertTrue(any("02-Nov-2026 and 09-Nov-2026" in w for w in st.warnings))
        cov = store.coverage(self.db)[1]
        self.assertEqual(cov["gap_count"], 1)
        self.assertEqual(cov["gaps"], [{"from": D(2026, 11, 2), "to": D(2026, 11, 9), "difference": 500.0}])
        self.assertEqual((cov["first"], cov["last"], cov["lines"], cov["uploads"], cov["closing"]),
                         (D(2026, 11, 2), D(2026, 11, 9), 2, 2, 2100.0))
        # inside a period that holds only one of them there is no gap
        self.assertEqual(store.coverage(self.db, None, D(2026, 11, 5))[1]["gap_count"], 0)

    def test_coverage_and_deleting_an_upload(self):
        store.store(self.db, 1, self.nov, "nov.csv", 5)
        up = store.store(self.db, 1, self.dec, "dec.csv", 5)
        cov = store.coverage(self.db, [1])[1]
        self.assertEqual((cov["lines"], cov["uploads"], cov["gap_count"], cov["opening"]), (5, 2, 0, 1000.0))
        self.assertEqual(store.delete_upload(self.db, up["id"]), 1)
        self.assertEqual(store.coverage(self.db)[1]["lines"], 3)
        self.assertIsNone(store.delete_upload(self.db, up["id"]))

    def test_an_empty_statement_is_refused(self):
        with self.assertRaises(JobUserError):
            store.store(self.db, 1, stm.Statement(stm.GENERIC), "x.csv", 5)


if __name__ == "__main__":
    unittest.main()

    def test_who_uploaded_each_statement_is_named(self):
        a = store.store(self.db, 1, self.nov, "nov.csv", 5)
        store.store(self.db, 1, self.dec, "dec.csv", 6)
        store.store(self.db, 1, stmt([(D(2026, 12, 9), 0, 1, 2)]), "old.csv", 99)  # an account that no longer exists
        self.assertEqual(a["uploaded_by_name"], "Asha Rao")
        names = {u["filename"]: u["uploaded_by_name"] for u in store.uploads(self.db, 1)}
        self.assertEqual(names, {"nov.csv": "Asha Rao", "dec.csv": "only.email@rdc.in", "old.csv": ""})

    def test_stored_lines_can_be_viewed_by_upload_date_and_text_one_page_at_a_time(self):
        a = store.store(self.db, 1, self.nov, "nov.csv", 5)
        b = store.store(self.db, 1, self.dec, "dec.csv", 5)
        store.store(self.db, 2, stmt([(D(2026, 11, 3), 0, 9, 9)]), "other bank.csv", 5)
        every = store.lines(self.db, 1)
        self.assertEqual((every["total"], every["credits"], every["debits"]), (5, 2500600.0, 600.0))
        self.assertEqual([x["date"] for x in every["lines"]], sorted(x["date"] for x in every["lines"]))
        mine = store.lines(self.db, 1, upload_id=b["id"])
        self.assertEqual([x["file"] for x in mine["lines"]], ["dec.csv", "dec.csv"])
        self.assertEqual(store.lines(self.db, 1, upload_id=a["id"])["total"], 3)
        self.assertEqual(store.lines(self.db, 1, from_date=D(2026, 11, 20), to_date=D(2026, 12, 1))["total"], 3)
        paged = store.lines(self.db, 1, offset=3, limit=2)
        self.assertEqual((paged["total"], len(paged["lines"])), (5, 2))
        self.assertEqual(store.lines(self.db, 1, text="line 2")["total"], 2)  # 'line 2' of each statement
        self.assertEqual(store.lines(self.db, 1, text="100%")["total"], 0)  # % is a letter, not a wildcard
