"""Bank statement readers (statements.py): amounts written every way banks write them, dates, statement proof, the
cut-off. Made-up files only: no real bank data is kept in the repository."""

from __future__ import annotations

import datetime as dt
import tempfile
import unittest
from pathlib import Path

from app.jobs import JobUserError
from app.services.bank_reco import statements as stm


class Amounts(unittest.TestCase):
    def test_every_way_of_writing_an_amount(self):
        cases = {
            "5000": 5000.0, "5,000.00": 5000.0, "1,44,32,230.88": 14432230.88, "INR 5000000": 5000000.0,
            "INR5,000.50": 5000.5, "Rs. 1,200.00": 1200.0, "Rs 1200": 1200.0, "₹ 10,000": 10000.0, "10,000 INR": 10000.0,
            "(1,200.00)": -1200.0, "-1,200.00": -1200.0, "1,200.00-": -1200.0, "12,345.00 Cr": 12345.0,
            "12,345.00 CR": 12345.0, "1,44,32,230.88 DR": -14432230.88, "1,200.00 Dr.": -1200.0, "_8099776.55": 8099776.55,
            " 77 ": 77.0, 12.5: 12.5, 0: 0.0, "0.00": 0.0, "INR 0": 0.0, "1 234.50": 1234.5,
        }
        for text, want in cases.items():
            self.assertEqual(stm.parse_amount(text), want, repr(text))

    def test_blank_and_non_numbers_are_not_amounts(self):
        for v in (None, "", "  ", "-", "NA", "Opening Balance", "abc"):
            self.assertIsNone(stm.parse_amount(v), repr(v))


class Dates(unittest.TestCase):
    def test_the_ways_banks_write_a_date(self):
        want = dt.date(2026, 11, 5)
        for v in ("05/11/2026", "05-11-2026", "05/11/26", "05 Nov 2026", "05-Nov-2026", "05-Nov-26", "5 November 2026",
                  dt.datetime(2026, 11, 5, 10, 30), dt.date(2026, 11, 5), "2026-11-05"):
            self.assertEqual(stm.parse_date(v), want, repr(v))
        for v in (None, "", "Date", "total"):
            self.assertIsNone(stm.parse_date(v), repr(v))


GENERIC = """Some Bank statement
Account No,0012345678
Txn Date,Description,Cheque No,Debit,Credit,Balance
01/11/2026,OPENING ADJ,,,"INR 1,000.00","1,001,000.00"
02/11/2026,PAID TO A,123,"INR 200.00",,"1,000,800.00"
05/11/2026,RECEIVED FROM B,,,"500.00","1,001,300.00"
"""


class Reading(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: [p.unlink() for p in self.dir.iterdir()] and self.dir.rmdir())

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_generic_statement_proves_out_and_gets_its_closing_from_the_file(self):
        st = stm.read_statement(self.write("a.csv", GENERIC), stm.GENERIC)
        self.assertEqual(len(st.lines), 3)
        self.assertEqual((st.total_credits, st.total_debits), (1500.0, 200.0))
        self.assertEqual(st.closing, 1001300.0)
        self.assertEqual(st.opening, 1000000.0)
        self.assertTrue(st.proves)
        self.assertEqual((st.first_date, st.last_date), (dt.date(2026, 11, 1), dt.date(2026, 11, 5)))

    def test_newest_first_statements_are_put_in_date_order(self):
        rows = GENERIC.splitlines()
        text = "\n".join(rows[:3] + rows[:2:-1] + [])  # header block, then the lines newest first
        st = stm.read_statement(self.write("b.csv", text), stm.GENERIC)
        self.assertEqual([x.date for x in st.lines], sorted(x.date for x in st.lines))
        self.assertTrue(st.proves)

    def test_a_missing_line_is_caught_by_the_proof(self):
        gap = "\n".join(x for x in GENERIC.splitlines() if "PAID TO A" not in x)
        st = stm.read_statement(self.write("c.csv", gap), stm.GENERIC)
        self.assertFalse(st.proves)
        self.assertEqual(abs(st.proof_difference), 200.0)
        self.assertTrue(st.warnings)

    def test_the_cutoff_drops_later_lines_and_takes_that_days_closing(self):
        st = stm.read_statement(self.write("a.csv", GENERIC), stm.GENERIC)
        cut = st.until(dt.date(2026, 11, 3))
        self.assertEqual(len(cut.lines), 2)
        self.assertEqual(cut.closing, 1000800.0)
        self.assertTrue(cut.proves)
        self.assertTrue(any("after the cut-off" in w for w in cut.warnings))
        self.assertIs(st.until(dt.date(2026, 12, 31)), st)  # nothing later: unchanged
        empty = st.until(dt.date(2026, 10, 31))
        self.assertEqual(empty.lines, [])
        self.assertTrue(empty.warnings)

    def test_a_file_with_no_debit_and_credit_columns_is_refused_in_plain_words(self):
        with self.assertRaises(JobUserError):
            stm.read_statement(self.write("d.csv", "a,b\n1,2\n"), stm.GENERIC)

    def test_lines_are_numbered_from_one_in_date_order(self):
        st = stm.read_statement(self.write("a.csv", GENERIC), stm.GENERIC)
        self.assertEqual([x.no for x in st.lines], [1, 2, 3])


if __name__ == "__main__":
    unittest.main()
