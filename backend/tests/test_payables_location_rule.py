"""Loans & Advance / IOCL / TDS takes Location from the supplier SITE mapping, as Unaccounted / MRN / PO do."""

import inspect
import unittest

from app.services.rdc_payables import processor as payables
from app.services.unaccounted import processing

COLUMNS = ["Vendor Name", "Vendor Number", "Invoice Number", "Invoice Date", "Header GL Date", "Invoice Type",
           "Vendor Site Code", "Liability Account", "Distribution Account", "Accounted Outstanding Amount"]
MAPPING = {"MOHALI": {"Region": "PUNJAB", "Accounts Incharge": "A"},
           "PUNE-1": {"Region": "PUNE", "Accounts Incharge": "B"}}


def _row(invoice, site):
    return ["A Vendor", "91363", invoice, "01-Jan-2026", "05-Jan-2026", "Standard", site, "x", "1.2.3.4", "-100"]


class PayablesLocationTests(unittest.TestCase):
    def test_location_and_incharge_follow_the_site_not_the_supplier(self):
        """One supplier, three sites: each row goes where its own site says, an unknown site stays blank."""
        df, _ = payables.process_report(
            COLUMNS, [_row("I1", "MOHALI"), _row("I2", "pune-1"), _row("I3", "BRAND-NEW-SITE")], 2026, 12, MAPPING,
            region_incharge_map={"PUNJAB": "Punjab Incharge"})
        df = df.set_index("Invoice Number")
        self.assertEqual(df["Region"].to_dict(), {"I1": "PUNJAB", "I2": "PUNE", "I3": ""})
        self.assertEqual(df["Accounts Incharge"].to_dict(), {"I1": "Punjab Incharge", "I2": "B", "I3": ""})

    def test_no_report_takes_an_erp_supplier_region(self):
        for fn in (payables.process_report, processing.process_report, processing.process_mrn_report,
                   processing.process_po_report):
            self.assertNotIn("supplier_regions", inspect.signature(fn).parameters, fn.__name__)


if __name__ == "__main__":
    unittest.main()
