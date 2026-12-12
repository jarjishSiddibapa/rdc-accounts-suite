"""The closing balance of a bank's statement: whichever way round the bank's file lists its lines, and however a day's
lines were stored, the closing balance is that of the bank's last line (made-up figures only)."""

import datetime as dt
import tempfile
import unittest
from pathlib import Path

import openpyxl
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import User
from app.services.bank_reco import statement_store as store, statements as stm
from app.services.bank_reco.models import BankRecoStatement, BankRecoStatementLine as L

# one day of a made-up account, oldest first: (time, debit, credit, running balance); the balance runs
# -1,000.00 -> ... and comes back to an earlier figure (+100, -50, -50), as real days do
DAY = [("09:00:00", 10, 0, -1010.00), ("10:00:00", 0, 100, -910.00), ("10:00:05", 50, 0, -960.00),
       ("10:00:05", 50, 0, -1010.00), ("11:30:00", 0, 300, -710.00), ("18:45:10", 25.5, 0, -735.50)]
OPENING, CLOSING = -1000.00, -735.50


def hdfc_file(folder: Path, newest_first: bool) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Account Number", "00000000000000"])
    ws.append([]); ws.append([])
    ws.append(["Customer Name", "TEST COMPANY"])
    ws.append(["Account Currency", "INR"])
    ws.append(["Opening Balance", OPENING])
    ws.append(["Closing Balance", CLOSING])
    ws.append([])
    ws.append(["Transaction Date", "Transaction Description", "Transaction Amount", "Debit / Credit", "Reference No.",
               "Value Date", "Transaction Branch", "Running Balance"])
    rows = list(enumerate(DAY, start=1))
    for i, (t, dr, cr, bal) in (reversed(rows) if newest_first else rows):
        ws.append([f"08/12/2026 {t}", f"line {i}", dr or cr, "D" if dr else "C", f"REF{i}", "08/12/2026", "BRANCH", bal])
    path = folder / f"hdfc_{'newest' if newest_first else 'oldest'}.xlsx"
    wb.save(path)
    return path


class HdfcEitherOrder(unittest.TestCase):
    def test_closing_is_the_banks_closing_whichever_way_round_the_file_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            for newest_first in (True, False):
                st = stm.read_statement(hdfc_file(Path(tmp), newest_first), stm.HDFC)
                self.assertEqual((st.opening, st.closing, st.proves), (OPENING, CLOSING, True), newest_first)
                self.assertEqual([x.narration for x in st.lines], [f"line {i}" for i in range(1, 7)], newest_first)


class StoredDayOrder(unittest.TestCase):
    def setUp(self):
        eng = create_engine("sqlite://")
        Base.metadata.create_all(eng, tables=[User.__table__, BankRecoStatement.__table__, L.__table__])
        self.db = sessionmaker(bind=eng, expire_on_commit=False)()
        self.addCleanup(self.db.close)

    def _statement(self, order):
        st = stm.Statement(stm.HDFC, account_number="0")
        for i in order:
            t, dr, cr, bal = DAY[i - 1]
            st.lines.append(stm.Line(i, dt.date(2026, 12, 8), f"line {i}", "", dr, cr, bal, t))
        st.opening, st.closing = OPENING, CLOSING
        return st

    def test_a_day_stored_in_the_wrong_order_is_put_in_booking_order(self):
        store.store(self.db, 1, self._statement([6, 5, 4, 3, 2, 1]), "wrong way round.xlsx", None)
        got = store.load(self.db, 1, stm.HDFC)
        self.assertEqual((got.opening, got.closing, got.proves), (OPENING, CLOSING, True))
        self.assertEqual([x.narration for x in got.lines], [f"line {i}" for i in range(1, 7)])

    def test_the_repair_fixes_days_stored_by_the_old_reader_and_leaves_good_days_alone(self):
        store.store(self.db, 1, self._statement([1, 2, 3, 4, 5, 6]), "right.xlsx", None)
        for n, r in enumerate(self.db.query(L).order_by(L.id.desc()), start=1):  # as the old reader stored it
            r.day_seq = n
        self.db.commit()
        self.assertEqual(store.load(self.db, 1, stm.HDFC).closing, -1010.00)  # the day's first line: wrong
        self.assertEqual(store.repair_day_order(self.db), 1)
        got = store.load(self.db, 1, stm.HDFC)
        self.assertEqual((got.closing, got.proves, got.warnings), (CLOSING, True, []))
        self.assertEqual(store.repair_day_order(self.db), 0)


if __name__ == "__main__":
    unittest.main()
