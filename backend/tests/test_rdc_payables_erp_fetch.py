"""The RDC Payables Ageing Report read from the ERP in invoice-id slices (no ERP needed: the connection is faked)."""

from __future__ import annotations

import datetime as dt
import unittest
from unittest import mock

from app.services.rdc_payables import erp_fetch as pf

NAMES = ["C_PRIMARY_BRK", "INVOICE_ID", "VENDOR_NAME", "DATE", "OUTSTANDING"]


class QueryTextTests(unittest.TestCase):
    def test_every_table_has_the_apps_prefix(self):
        import re
        for match in re.finditer(r"\b(?:from|join)\s+([A-Za-z_][\w.]*)", pf.PAYABLES_AGEING_SQL, re.I):
            name = match.group(1)
            if name.lower() in {"dual"}:
                continue
            self.assertTrue(name.lower().startswith("apps."), name)

    def test_slice_sql_adds_one_invoice_id_range(self):
        sql = pf.slice_sql()
        self.assertEqual(sql.count(":P_ID_FROM"), 1)
        self.assertEqual(sql.count(":P_ID_TO"), 1)
        self.assertEqual(sql.replace(pf._ID_FILTER_NEW, pf._ID_FILTER_OLD), pf.PAYABLES_AGEING_SQL)

    def test_no_report_placeholders_are_left(self):
        self.assertNotIn("&", pf.PAYABLES_AGEING_SQL)
        self.assertFalse(pf.PAYABLES_AGEING_SQL.rstrip().endswith(";"))

    def test_binds_are_exactly_what_the_query_uses(self):
        import re
        used = set(re.findall(r":([A-Za-z_]+)", pf.slice_sql()))
        given = set(pf.binds(dt.date(2026, 12, 15))) | {"P_ID_FROM", "P_ID_TO"}
        self.assertEqual(used, given)   # Oracle refuses a bind the query does not use (ORA-01036)


class IdSliceTests(unittest.TestCase):
    def test_slices_are_disjoint_and_cover_everything(self):
        slices = pf.id_slices(15930, 3838293, 25000)
        self.assertEqual(slices[0][0], 15930)
        for (_, hi), (lo, _) in zip(slices, slices[1:]):
            self.assertEqual(lo, hi + 1)
        self.assertGreaterEqual(slices[-1][1], 10 ** 12)   # an invoice entered during the run is still read
        self.assertGreaterEqual(slices[-1][0], 3838293 - 25000)

    def test_one_small_range_is_one_open_ended_slice(self):
        self.assertEqual(pf.id_slices(5, 9, 25000), [(5, 10 ** 15)])


class FakeErp:
    """Stands in for the ERP: invoices 1..100, an invoice is 'open' when its id is a multiple of 7."""

    calls: list = []

    def __init__(self, cancel_event=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def query(self, sql, **binds):
        FakeErp.calls.append(binds)
        if "MIN(invoice_id)" in sql:
            return ["MIN", "MAX"], [(1, 100)]
        lo, hi = binds["P_ID_FROM"], binds["P_ID_TO"]
        rows = [("X", i, f"VENDOR {i % 3}", dt.datetime(2026, 1, 1 + i % 5), 10.0 * i)
                for i in range(1, 101) if i % 7 == 0 and lo <= i <= hi]
        return NAMES, rows


class FetchTests(unittest.TestCase):
    def setUp(self):
        FakeErp.calls = []
        patcher = mock.patch("app.services.unaccounted.erp_fetch._Erp", FakeErp)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_slices_put_back_together_equal_one_run_whatever_the_size_or_workers(self):
        reference = pf.fetch(dt.date(2026, 12, 15), size=1000, workers=1)[1]
        self.assertEqual(len(reference), 14)
        for size, workers in ((7, 1), (7, 3), (10, 6), (33, 2), (1, 4)):
            names, rows = pf.fetch(dt.date(2026, 12, 15), size=size, workers=workers)
            self.assertEqual(rows, reference, (size, workers))
            self.assertEqual(names, NAMES)

    def test_rows_come_back_sorted_by_vendor_then_date_then_invoice(self):
        _, rows = pf.fetch(dt.date(2026, 12, 15), size=10, workers=3)
        keys = [(r[2].upper(), r[3], r[1]) for r in rows]
        self.assertEqual(keys, sorted(keys))

    def test_progress_is_reported_once_per_slice(self):
        seen = []
        pf.fetch(dt.date(2026, 12, 15), size=10, workers=3, progress_cb=lambda d, n: seen.append((d, n)))
        self.assertEqual([d for d, _ in seen], list(range(1, 11)))
        self.assertTrue(all(n == 10 for _, n in seen))

    def test_each_slice_gets_its_own_range_and_the_report_parameters(self):
        pf.fetch(dt.date(2026, 12, 15), size=50, workers=2)
        ranges = sorted((c["P_ID_FROM"], c["P_ID_TO"]) for c in FakeErp.calls if "P_ID_FROM" in c)
        self.assertEqual([r[0] for r in ranges], [1, 51])
        for call in FakeErp.calls:
            if "P_ID_FROM" in call:
                self.assertEqual(call["P_ORG_ID"], 102)
                self.assertEqual(call["P_AS_OF_DATE"], dt.datetime(2026, 12, 15))

    def test_a_cancelled_run_stops_before_the_next_slice(self):
        import threading
        from app.jobs import JobCancelled
        event = threading.Event()
        event.set()
        with self.assertRaises(JobCancelled):
            pf.fetch(dt.date(2026, 12, 15), cancel_event=event, size=10, workers=2)

    def test_a_cancel_in_the_middle_of_a_query_is_a_cancel_not_an_erp_error(self):
        import threading
        from app.jobs import JobCancelled, JobUserError
        event = threading.Event()
        real = FakeErp.query

        def query(erp, sql, **binds):
            if "P_ID_FROM" in binds:  # Cancel is clicked while the ERP is working: it answers with ORA-01013
                event.set()
                raise JobUserError("The ERP could not run the report query: ORA-01013")
            return real(erp, sql, **binds)

        with mock.patch.object(FakeErp, "query", query), self.assertRaises(JobCancelled):
            pf.fetch(dt.date(2026, 12, 15), cancel_event=event, size=10, workers=2)

    def test_one_failed_part_stops_the_others(self):
        import time
        from app.jobs import JobUserError
        real = FakeErp.query

        def query(erp, sql, **binds):
            if binds.get("P_ID_FROM") == 1:
                raise JobUserError("The ERP could not run the report query: ORA-00028")
            if "P_ID_FROM" in binds:
                time.sleep(0.05)
            return real(erp, sql, **binds)

        with mock.patch.object(FakeErp, "query", query), self.assertRaises(JobUserError):
            pf.fetch(dt.date(2026, 12, 15), size=1, workers=2)
        self.assertLess(sum("P_ID_FROM" in c for c in FakeErp.calls), 10)  # not the other 50


if __name__ == "__main__":
    unittest.main()


# --- the export shape, and the page's endpoints ------------------------------------------------------------------

SHAPE_NAMES = ["C_PRIMARY_BRK", "INVOICE_ID", "INVOICE_NUM", "DOC_NO", "DATE", "GL_DATE", "VENDOR_ID", "VENDOR_NAME",
               "MSME_REG_NUM", "MSME_TYPE", "SUPPLIER_NUMBER", "C_VENDOR_TYPE", "C_PAYMENT_TYPE", "C_INVOICE_TYPE",
               "OUTSTANDING", "DUE_DATE", "C_DAYS_PAST_DUE1", "CURRENCY_CODE", "VENDOR_SITE_CODE",
               "FUNCTIONAL_CURRENCY", "EXCHANGE_RATE", "ENTERED_OUTSTANDING_AMOUNT", "ENETERED_INV_AMOUNT",
               "ACCOUNTED_INV_AMOUNT", "EMPLOYEE_NUMBER", "AMT_PAID", "LIABILITY_ACC", "DISTRIBUTION_ACCOUNT",
               "VENDOR_NAME", "SUPPLIER_NUMBER", "MSME_REG_NUM", "MSME_TYPE"]


def _erp_row(**values):
    base = {"VENDOR_NAME": "A & B <Traders>", "SUPPLIER_NUMBER": "15347", "INVOICE_NUM": "IOC-1",
            "DATE": dt.datetime(2026, 11, 14), "GL_DATE": dt.datetime(2026, 11, 14), "C_INVOICE_TYPE": "Standard",
            "VENDOR_SITE_CODE": "PUNE-1", "LIABILITY_ACC": "001.1", "DISTRIBUTION_ACCOUNT": None,
            "OUTSTANDING": -149097.72, "ACCOUNTED_INV_AMOUNT": 9815, "DUE_DATE": dt.datetime(2026, 12, 14),
            "C_DAYS_PAST_DUE1": 2, "CURRENCY_CODE": "INR"}
    base.update(values)
    return tuple(base.get(name) for name in SHAPE_NAMES)


class ExportShapeTests(unittest.TestCase):
    def test_cells_are_written_as_the_export_writes_them(self):
        cells = dict(zip(pf.EXPORT_HEADERS, pf.export_rows(SHAPE_NAMES, [_erp_row()])[0]))
        self.assertEqual(cells["Vendor Number"], "15347")
        self.assertEqual(cells["Invoice Date"], "14-NOV-26")
        self.assertEqual(cells["Accounted Outstanding Amount"], "-149,097.72")
        self.assertEqual(cells["Accounted Currency Invoice Amount"], "9,815.00")
        self.assertEqual(cells["Distribution Account"], "")
        self.assertEqual(cells["Days Past Due"], "2")

    def test_a_line_break_inside_a_value_is_left_out(self):
        rows = pf.export_rows(SHAPE_NAMES, [_erp_row(INVOICE_NUM="APR/24-25\r-TDS")])
        self.assertEqual(rows[0][pf.EXPORT_HEADERS.index("Invoice Number")], "APR/24-25-TDS")

    def test_ageing_buckets_follow_days_past_due(self):
        names = ["0-60 Days", "61-90 Days", "91-180 Days", "181-365 Days", "Above 365"]
        for days, expected in ((-154, 0), (60, 0), (61, 1), (90, 1), (91, 2), (180, 2), (181, 3), (365, 3), (366, 4)):
            cells = dict(zip(pf.EXPORT_HEADERS, pf.export_rows(SHAPE_NAMES, [_erp_row(C_DAYS_PAST_DUE1=days)])[0]))
            self.assertEqual([cells[n] for n in names].index("-149,097.72"), expected, days)

    def test_the_report_reads_the_written_file_back_unchanged(self):
        import tempfile
        from pathlib import Path
        from app.services.rdc_payables import processor
        rows = pf.export_rows(SHAPE_NAMES, [_erp_row(), _erp_row(VENDOR_NAME="'7126 0222", INVOICE_NUM="X-2")])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fetched.xls"
            pf.write_export(path, rows)
            columns, read = processor.parse_html_report(str(path))
        self.assertEqual(columns, pf.EXPORT_HEADERS)
        self.assertEqual(read, rows)

    def test_a_missing_column_is_an_error_not_a_blank_report(self):
        with self.assertRaises(RuntimeError):
            pf.export_rows(["VENDOR_NAME"], [("x",)])


class FetchRouteTests(unittest.TestCase):
    def test_the_queue_accepts_the_fetch_task(self):
        # submit_job is replaced below, so the queue's list of allowed tasks is checked here
        from app import jobs
        from app.routers import rdc_payables as routes
        self.assertEqual(jobs._task_name(routes._job_erp_fetch), "app.routers.rdc_payables:_job_erp_fetch")

    def test_fetch_is_queued_for_today(self):
        from app.routers import rdc_payables as routes
        user = mock.Mock(id=7)
        with mock.patch.object(pf, "configured", return_value=True), \
                mock.patch.object(routes, "submit_job", return_value="job-1") as submit:
            self.assertEqual(routes.erp_fetch_start(routes.ErpFetchBody(), user=user), {"job_id": "job-1"})
        self.assertEqual(submit.call_args.args, (routes._job_erp_fetch, routes.now_ist().date().isoformat()))
        self.assertEqual(submit.call_args.kwargs, {"owner_id": 7})

    def test_without_an_erp_the_page_offers_upload_only(self):
        from fastapi import HTTPException
        from app.routers import rdc_payables as routes
        with mock.patch.object(pf, "configured", return_value=False):
            self.assertFalse(routes.erp_options()["available"])
            with self.assertRaises(HTTPException):
                routes.erp_fetch_start(routes.ErpFetchBody(), user=mock.Mock(id=1))

    def test_the_job_writes_the_file_the_browser_picks_up(self):
        from pathlib import Path
        from app.routers import rdc_payables as routes
        from app.services.rdc_payables import processor
        phases = []
        with mock.patch.object(pf, "fetch", return_value=(SHAPE_NAMES, [_erp_row()])):
            result = routes._job_erp_fetch("2026-12-16", progress_cb=lambda f, p: phases.append(p))
        [item] = result["files"]
        self.addCleanup(Path(item["output_path"]).unlink, True)
        self.assertEqual((item["name"], item["rows"]), ("ERP Payables Ageing as on 16-Dec-26.xls", 1))
        columns, rows = processor.parse_html_report(item["output_path"])
        self.assertEqual((columns, len(rows)), (pf.EXPORT_HEADERS, 1))
        self.assertTrue(phases)

    def test_an_unreachable_erp_is_said_in_plain_words(self):
        import oracledb
        from app.jobs import JobUserError
        from app.routers import rdc_payables as routes
        with mock.patch.object(pf, "fetch", side_effect=oracledb.DatabaseError("ORA-12170: timeout")):
            with self.assertRaisesRegex(JobUserError, "Could not reach the ERP"):
                routes._job_erp_fetch("2026-12-16")
