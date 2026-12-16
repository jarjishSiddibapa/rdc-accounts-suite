"""The cut-off month, and the automatic mail of the Unaccounted, Pending MRN and Expense PO reports."""

from __future__ import annotations

import datetime as dt
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.jobs import JobUserError
from app.services.unaccounted import auto_mail, cutoff, report_build

TODAY = dt.date(2026, 12, 14)


class CutoffTests(unittest.TestCase):
    def test_the_cut_off_is_a_year_and_month_or_nothing(self):
        self.assertIsNone(cutoff.parse(""))
        self.assertEqual(cutoff.parse(" 2026-07 "), "2026-07")
        for bad in ("2026-13", "Jul-26", "2026-7"):
            with self.assertRaises(ValueError):
                cutoff.parse(bad)

    def test_both_month_labels_are_understood_and_unreadable_ones_are_kept(self):
        self.assertEqual(cutoff.month_of("Jul-26"), "2026-07")
        self.assertEqual(cutoff.month_of("Jul-2026"), "2026-07")
        self.assertEqual(cutoff.after(["Jun-26", "Jul-26", "Aug-2026", "Unknown"], "2026-07"), {"Aug-2026"})
        self.assertEqual(cutoff.after(["Aug-26"], None), set())

    def test_rows_of_later_periods_are_left_out(self):
        rows = pd.DataFrame({"__month__": ["Jun-26", "Aug-26", "Jul-26"], "n": [1, 2, 3]})
        self.assertEqual(list(report_build.drop_after_cutoff(rows, "2026-07")["n"]), [1, 3])
        self.assertIs(report_build.drop_after_cutoff(rows, None), rows)

    def test_the_erp_is_read_from_the_previous_quarter_up_to_the_cut_off(self):
        first, periods = auto_mail.data_window("2026-11", None, TODAY)
        self.assertEqual(first, dt.date(2026, 7, 1))
        self.assertEqual(periods, ["Jul-26", "Aug-26", "Sep-26", "Oct-26", "Nov-26"])
        first, periods = auto_mail.data_window("2026-01", None, TODAY)        # across the year end
        self.assertEqual(first, dt.date(2025, 10, 1))
        self.assertEqual(periods[0], "Oct-25")

    def test_a_start_after_the_cut_off_month_is_refused(self):
        with self.assertRaises(JobUserError):
            auto_mail.data_window("2026-10", dt.date(2026, 11, 1), TODAY)

    def test_pending_mrn_never_takes_in_the_current_month(self):
        july, november = dt.date(2026, 7, 1), dt.date(2026, 11, 30)
        self.assertEqual(auto_mail.mrn_window("2026-12", None, TODAY), (july, november))
        self.assertEqual(auto_mail.mrn_window("2026-11", None, TODAY), (july, november))
        # an earlier cut-off month ends it there; a picked first day is kept
        self.assertEqual(auto_mail.mrn_window("2026-09", None, TODAY), (dt.date(2026, 4, 1), dt.date(2026, 9, 30)))
        self.assertEqual(auto_mail.mrn_window("2027-01", None, dt.date(2027, 1, 5)), (july, dt.date(2026, 12, 31)))
        self.assertEqual(auto_mail.mrn_window("2026-12", dt.date(2026, 5, 1), TODAY), (dt.date(2026, 5, 1), november))
        both = auto_mail.wording(["mrn", "po"], "Dec-26", TODAY, "Nov-26")
        self.assertEqual(both["report_list"], "1. Pending MRN till Nov-26\n2. Uninvoiced Expenses till Dec-26")

    def test_the_scheduled_fetch_counts_bookings_up_to_today(self):
        with patch.object(auto_mail.erp_fetch, "fetch_mrn", return_value=[]) as fetch:
            auto_mail._fetch(["mrn"], dt.date(2026, 7, 1), [], TODAY, None, Path("."), None, None,
                             (dt.date(2026, 7, 1), dt.date(2026, 11, 30)))
        self.assertEqual(fetch.call_args.args[:2], (dt.date(2026, 7, 1), dt.date(2026, 11, 30)))
        self.assertEqual(fetch.call_args.kwargs["booked_until"], TODAY)

    def test_the_wording_names_only_the_reports_in_the_mail(self):
        both = auto_mail.wording(["unaccounted", "po"], "Nov-26", TODAY)
        self.assertEqual(both["report_list"],
                         "1. Unaccounted transactions till Nov-26\n2. Uninvoiced Expenses till Nov-26")
        self.assertEqual(both["po_note"], auto_mail.PO_NOTE)
        one = auto_mail.wording(["mrn"], "Nov-26", TODAY)
        self.assertEqual((one["report_list"], one["po_note"]), ("Pending MRN till Nov-26", ""))


class AutoMailBuildTests(unittest.TestCase):
    def _build(self, snapshot, files):
        calls = {}

        def fetch(selected, first, periods, today, organization, work_dir, progress_cb, cancel_event, mrn_days):
            calls["fetch"] = (list(selected), first, periods, organization)
            return {key: [Path(work_dir) / f"{key}.xls"] for key in files}

        with patch.object(auto_mail, "_fetch", fetch), patch.object(auto_mail, "today_ist", lambda: TODAY), \
                patch.object(auto_mail.processing, "detect_mrn_periods", lambda path: ["Dec-2026"]), \
                patch.object(auto_mail.processing, "detect_po_periods", lambda path: ["Oct-26", "Dec-26"]):
            payload = auto_mail.build(snapshot)
        self.addCleanup(lambda: [shutil.rmtree(p, ignore_errors=True) for p in payload.cleanup])
        return payload, calls

    def test_nothing_up_to_the_cut_off_holds_the_mail(self):
        payload, calls = self._build({"month": "2026-11", "reports": ["mrn"]}, ["mrn"])
        self.assertIn("Nothing to send", payload.hold_reason)
        self.assertEqual(calls["fetch"][0], ["mrn"])
        self.assertEqual(payload.attachment_groups or [], [])

    def test_without_a_picked_month_it_is_this_month_and_the_organization_goes_to_the_erp(self):
        payload, calls = self._build({"reports": ["po"], "po_organization": "RDC Pune"}, [])
        self.assertEqual(calls["fetch"][2][-1], "Dec-26")
        self.assertEqual(calls["fetch"][3], "RDC Pune")
        self.assertEqual(payload.detail["po_organization"], "RDC Pune")


if __name__ == "__main__":
    unittest.main()
