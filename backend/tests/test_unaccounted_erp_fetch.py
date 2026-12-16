"""Fetching the Unaccounted / Pending MRN / Expense PO data from the ERP. The ERP itself is always replaced."""

import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import oracledb
from fastapi import HTTPException

from app.jobs import JobUserError
from app.routers import unaccounted_txn as routes
from app.services.unaccounted import erp_fetch, processing


class _Log:
    def put(self, item) -> None:
        pass


def _mrn_row(period: str, receipt: str) -> list[str]:
    values = {
        "ACCOUNTING PERIOD": period, "SUPPLIER NUMBER": "101", "SUPPLIER NAME": "A & B <Traders>",
        "ORGANIZATION NAME": "PLANT ONE", "SUPPLIER SITE": "SITE-1", "PO NUMBER": "9001",
        "RECEIPT NUMBER": receipt, "RECEIPT DATE": "05-NOV-2026", "BASE AMOUNT": "1250.5", "CGST": "0",
    }
    return [values.get(heading, "") for heading in erp_fetch.MRN_HEADERS]


def _po_row(number: str, approved: str) -> list[str]:
    values = {
        "PO Number": number, "Line Number": "1", "PO Approved Date": approved, "Supplier Site": "SITE-1",
        "Item Description": "Diesel", "Header Description": "Fuel", "Organization Name": "PLANT ONE",
        "PO Amount": "100", "GST Amount": "0",
    }
    return [values.get(heading, "") for heading in erp_fetch.PO_HEADERS]


def _unaccounted_row(invoice: str) -> list[str]:
    values = {"Supplier Name": "A & B", "Supplier Site": "SITE-1", "Invoice Number": invoice, "Amount": "1,250.50"}
    return [values.get(heading, "") for heading in erp_fetch.UNACCOUNTED_HEADERS]


class ExportShapeTests(unittest.TestCase):
    """What a fetch writes is read by the report processing exactly as an ERP export is."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_mrn(self):
        path = self.folder / "mrn.xls"
        erp_fetch.write_export(path, erp_fetch.MRN_HEADERS, [_mrn_row("NOV-2026", "1"), _mrn_row("DEC-2026", "2")])
        self.assertEqual(processing.detect_mrn_periods(str(path)), ["NOV-2026", "DEC-2026"])
        df, total, *_ = processing.process_mrn_report(str(path), {"DEC-2026"}, _Log())
        self.assertEqual(total, 2)
        self.assertEqual(len(df), 1)
        self.assertEqual(df.iloc[0]["SUPPLIER NAME"], "A & B <Traders>")

    def test_po(self):
        path = self.folder / "po.xls"
        erp_fetch.write_export(path, erp_fetch.PO_HEADERS, [_po_row("5001", "03-NOV-2026,10:15:00")])
        self.assertEqual(processing.detect_po_periods(str(path)), ["Nov-26"])
        self.assertEqual(processing.detect_po_numbers(str(path)), ["5001"])

    def test_unaccounted_periods_keep_their_own_month(self):
        paths = []
        for period in ("Dec-26", "Nov-26"):
            path = self.folder / f"{period}.xls"
            erp_fetch.write_export(path, erp_fetch.UNACCOUNTED_HEADERS, [_unaccounted_row(f"INV-{period}")],
                                   period=period)
            paths.append(str(path))
        df, total, *_ = processing.process_report_multi(paths, _Log())
        self.assertEqual(total, 2)
        self.assertEqual(dict(zip(df["Invoice Number"], df["__month__"])),
                         {"INV-Dec-26": "Dec-26", "INV-Nov-26": "Nov-26"})


class FetchJobTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = patch.object(routes, "SCRATCH_DIR", Path(folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_mrn_job_writes_one_file(self):
        with patch.object(erp_fetch, "fetch_mrn", return_value=[_mrn_row("NOV-2026", "1")]) as fetch:
            result = routes._job_erp_fetch("mrn", "2026-07-01", "2026-12-12", [])
        self.assertEqual(fetch.call_args.args[:2], (date(2026, 7, 1), date(2026, 12, 12)))
        (file,) = result["files"]
        self.assertEqual(file["name"], "ERP Pending MRN 01-Jul-26 to 12-Dec-26.xls")
        self.assertEqual(file["rows"], 1)
        self.assertEqual(processing.detect_mrn_periods(file["output_path"]), ["NOV-2026"])

    def test_po_file_is_named_for_the_last_day_it_holds(self):
        with patch.object(erp_fetch, "fetch_po", return_value=[["x"]]):
            result = routes._job_erp_fetch("po", "2026-07-01", "2026-12-16", [])
        self.assertEqual(result["files"][0]["name"], "ERP Expense PO 01-Jul-26 to 15-Dec-26.xls")

    def test_mrn_job_keeps_receipts_to_last_month_end_and_counts_bookings_to_today(self):
        with patch.object(erp_fetch, "fetch_mrn", return_value=[_mrn_row("NOV-2026", "1")]) as fetch:
            result = routes._job_erp_fetch("mrn", "2026-07-01", "2026-11-30", [], "2026-12-15")
        self.assertEqual(fetch.call_args.args[:2], (date(2026, 7, 1), date(2026, 11, 30)))
        self.assertEqual(fetch.call_args.kwargs["booked_until"], date(2026, 12, 15))
        self.assertEqual(result["files"][0]["name"], "ERP Pending MRN 01-Jul-26 to 30-Nov-26.xls")

    def test_the_fetch_endpoint_hands_the_mrn_job_its_booking_day(self):
        with patch.object(routes, "_erp_configured", return_value=True), \
                patch.object(routes, "now_ist", return_value=datetime(2026, 12, 15, 10, 0)), \
                patch.object(routes, "submit_job", return_value="j") as submit:
            routes.erp_fetch_start(routes.ErpFetchBody(kind="mrn"), user=SimpleNamespace(id=7))
            routes.erp_fetch_start(routes.ErpFetchBody(kind="po"), user=SimpleNamespace(id=7))
        mrn, po = submit.call_args_list
        self.assertEqual(mrn.args[1:], ("mrn", "2026-07-01", "2026-11-30", [], "2026-12-15"))
        self.assertEqual(po.args[1:], ("po", "2026-07-01", "2026-12-16", [], None))

    def test_empty_unaccounted_periods_are_left_out_and_named(self):
        rows = [("Dec-26", [_unaccounted_row("1")]), ("Sep-26", [])]
        with patch.object(erp_fetch, "fetch_unaccounted", return_value=rows):
            result = routes._job_erp_fetch("unaccounted", "", "", ["Dec-26", "Sep-26"])
        self.assertEqual([f["name"] for f in result["files"]], ["ERP Unaccounted Dec-26.xls"])
        self.assertEqual(result["empty_periods"], ["Sep-26"])

    def test_nothing_in_the_erp_is_said_plainly(self):
        with patch.object(erp_fetch, "fetch_po", return_value=[]), self.assertRaises(JobUserError) as raised:
            routes._job_erp_fetch("po", "2026-07-01", "2026-07-02", [])
        self.assertIn("no Uninvoiced Expense PO rows", str(raised.exception))

    def test_an_unreachable_erp_points_back_to_the_upload(self):
        failure = oracledb.OperationalError("DPY-6005: cannot connect\nmore detail")
        with patch.object(erp_fetch, "fetch_mrn", side_effect=failure), self.assertRaises(JobUserError) as raised:
            routes._job_erp_fetch("mrn", "2026-07-01", "2026-07-02", [])
        self.assertIn("upload the export file", str(raised.exception))
        self.assertNotIn("more detail", str(raised.exception))


class FetchEndpointTests(unittest.TestCase):
    user = SimpleNamespace(id=7)
    today = datetime(2026, 12, 15, 10, 0)

    def start(self, **body):
        with patch.object(routes, "_erp_configured", return_value=True), \
                patch.object(routes, "now_ist", return_value=self.today), \
                patch.object(routes, "submit_job", return_value="job-1") as submit:
            return routes.erp_fetch_start(routes.ErpFetchBody(**body), user=self.user), submit

    def rejected(self, **body) -> HTTPException:
        with self.assertRaises(HTTPException) as raised:
            self.start(**body)
        return raised.exception

    def test_nothing_is_chosen_the_dates_are_worked_out(self):
        answer, submit = self.start(kind="unaccounted")
        self.assertEqual(answer, {"job_id": "job-1"})
        # by accounting date: from the start of the quarter before this one, to today
        self.assertEqual(submit.call_args.args[1:], ("unaccounted", "2026-07-01", "2026-12-15", [], None))
        # receipts to the end of last month, not booked as on today (a booking made this month counts)
        _, submit = self.start(kind="mrn")
        self.assertEqual(submit.call_args.args[1:], ("mrn", "2026-07-01", "2026-11-30", [], "2026-12-15"))
        # the PO program takes its To date at 00:00, so tomorrow includes everything created up to the end of today
        _, submit = self.start(kind="po")
        self.assertEqual(submit.call_args.args[1:], ("po", "2026-07-01", "2026-12-16", [], None))

    def test_dates_periods_and_organization_sent_by_an_old_page_are_ignored(self):
        _, submit = self.start(kind="po", from_date="2020-01-01", to_date="2020-02-01", periods=["Jan-20"],
                               organization="Plant A")
        self.assertEqual(submit.call_args.args[1:], ("po", "2026-07-01", "2026-12-16", [], None))
        self.assertNotIn("organization", submit.call_args.kwargs)

    def test_bad_requests(self):
        self.assertEqual(self.rejected(kind="ledger").status_code, 422)

    def test_without_an_erp_connection(self):
        with patch.object(routes, "_erp_configured", return_value=False), self.assertRaises(HTTPException) as raised:
            routes.erp_fetch_start(routes.ErpFetchBody(kind="mrn"), user=self.user)
        self.assertEqual(raised.exception.status_code, 400)

    def test_unaccounted_and_po_are_as_on_today_and_mrn_receipts_stop_at_the_end_of_last_month(self):
        cases = {
            # today: the last day of last month
            date(2026, 12, 15): date(2026, 11, 30),
            date(2027, 1, 1): date(2026, 12, 31),
            date(2027, 3, 1): date(2027, 2, 28),
            date(2028, 3, 1): date(2028, 2, 29),
            date(2026, 12, 31): date(2026, 11, 30),
        }
        for today, month_end in cases.items():
            with self.subTest(today=today):
                self.assertEqual(routes.erp_window("unaccounted", today)["as_of"], today)
                self.assertEqual(routes.erp_window("unaccounted", today)["to"], today)
                self.assertEqual(routes.erp_window("po", today)["as_of"], today)
                self.assertEqual(routes.erp_window("po", today)["to"], today + timedelta(days=1))
                self.assertEqual(routes.erp_window("mrn", today)["as_of"], month_end)
                self.assertEqual(routes.erp_window("mrn", today)["to"], today)
                for kind in ("unaccounted", "mrn", "po"):
                    window = routes.erp_window(kind, today)
                    self.assertLess(window["from"], window["as_of"])

    def test_the_options_tell_the_page_what_will_be_read(self):
        with patch.object(routes, "now_ist", return_value=datetime(2027, 2, 15, 10, 0)), \
                patch.object(routes, "_erp_configured", return_value=True):
            options = routes.erp_options()
        self.assertTrue(options["available"])
        self.assertEqual(options["windows"]["unaccounted"], {"from": "2026-10-01", "as_of": "2027-02-15", "to": "2027-02-15"})
        self.assertEqual(options["windows"]["mrn"], {"from": "2026-10-01", "as_of": "2027-01-31", "to": "2027-02-15"})
        self.assertEqual(options["windows"]["po"], {"from": "2026-10-01", "as_of": "2027-02-15", "to": "2027-02-16"})

    def test_download_serves_only_this_users_finished_fetch(self):
        with patch.object(routes, "get_job", return_value=None), self.assertRaises(HTTPException) as raised:
            routes.erp_download("job-1", index=0, user=self.user)
        self.assertEqual(raised.exception.status_code, 404)
        done = {"status": "done", "result": {"files": [{"name": "a.xls", "output_path": "gone"}]}}
        for index in (0, 3):
            with patch.object(routes, "get_job", return_value=done), self.assertRaises(HTTPException) as raised:
                routes.erp_download("job-1", index=index, user=self.user)
            self.assertEqual(raised.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()


def test_one_organization_is_picked_out_of_the_full_po_read(monkeypatch):
    names = [column for _, column in erp_fetch.PO_COLUMNS]
    asked = {}

    def row(organization, number):
        return tuple(organization if name == "ORGANIZATION_NAME" else number if name == names[0] else "1" for name in names)

    class Stub:
        def __init__(self, cancel_event=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def query(self, sql, **binds):
            asked.update(binds)
            return names, [row("Plant A", "101"), row("Plant B", "102"), row("Plant A", "103")]

    monkeypatch.setattr(erp_fetch, "_Erp", Stub)
    day = date(2026, 12, 1)
    assert [cells[0] for cells in erp_fetch.fetch_po(day, day, organization="Plant A")] == ["101", "103"]
    assert asked["P_ORG_NAME"] is None
    assert [cells[0] for cells in erp_fetch.fetch_po(day, day)] == ["101", "102", "103"]
    assert erp_fetch.fetch_po(day, day, organization="Plant C") == []


def test_mrn_invoices_clear_a_receipt_only_up_to_the_booking_day(monkeypatch):
    asked = {}

    class Stub:
        def __init__(self, cancel_event=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def query(self, sql, **binds):
            asked.update(binds)
            asked["sql"] = sql
            return [], []

    monkeypatch.setattr(erp_fetch, "_Erp", Stub)
    erp_fetch.fetch_mrn(date(2026, 7, 1), date(2026, 11, 30), booked_until=date(2026, 12, 15))
    assert asked["P_END_DATE"] == datetime(2026, 11, 30) and asked["P_BOOKED_DATE"] == datetime(2026, 12, 15)
    assert "AIA.gl_date <= :P_BOOKED_DATE" in asked["sql"]
    assert "TRUNC(RCT.transaction_date) BETWEEN :P_START_DATE AND :P_END_DATE" in asked["sql"]
    erp_fetch.fetch_mrn(date(2026, 7, 1), date(2026, 12, 15))      # no booking day: the end day, as before
    assert asked["P_BOOKED_DATE"] == datetime(2026, 12, 15)
