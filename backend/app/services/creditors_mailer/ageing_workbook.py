"""The Payables Ageing Report as a workbook: the rows and columns of the ERP fetch, with real dates and numbers.

The page's "Fetch from the ERP" saves the same rows as the ERP report's .xls (an HTML table), which for some 1.5
lakh rows is far too big to email; as .xlsx the same data is a fraction of the size and opens straight away.
"""

from __future__ import annotations

from datetime import datetime

import xlsxwriter

from app.services import fast_xlsx
from app.services.rdc_payables import erp_fetch
from app.services.xlsx_autofit import autofit_xlsx

SHEET = "Payables Ageing"
_DATE_COLUMNS = {6, 7, 16}
_WHOLE_COLUMNS = {17}                              # Days Past Due
_AMOUNT_COLUMNS = {14, 15, 18, 19, 20, 21, 22}


def write(path, rows: list[list]) -> None:
    """``rows``: ``erp_fetch.typed_rows``."""
    workbook = xlsxwriter.Workbook(str(path), {"constant_memory": True})
    base = {"font_name": "Calibri", "font_size": 11}
    heading = workbook.add_format({**base, "bold": True, "bg_color": "#8DB3E2", "border": 1, "text_wrap": True,
                                   "valign": "vcenter"})
    text = workbook.add_format(base)
    day = workbook.add_format({**base, "num_format": "dd-mmm-yy"})
    amount = workbook.add_format({**base, "num_format": "#,##0.00"})
    whole = workbook.add_format({**base, "num_format": "0"})

    sheet_ws = workbook.add_worksheet(SHEET)
    sheet_ws.write_row(0, 0, erp_fetch.EXPORT_HEADERS, heading)
    sheet_ws.freeze_panes(1, 0)
    sheet_ws.autofilter(0, 0, max(len(rows), 1), len(erp_fetch.EXPORT_HEADERS) - 1)

    sheet = fast_xlsx.new_sheet(sheet_ws)
    for number, row in enumerate(rows, 1):
        sheet.begin_row(number)
        for column, value in enumerate(row):
            if value is None:
                continue
            if column in _DATE_COLUMNS:
                if isinstance(value, datetime) and value.year >= 1900:
                    sheet.date(column, value, day)
                else:                              # Excel has no date before 1900: the ERP's own words for it
                    sheet.text(column, str(value)[:10], text)
            elif column in _AMOUNT_COLUMNS:
                sheet.number(column, value, amount)
            elif column in _WHOLE_COLUMNS:
                sheet.number(column, value, whole)
            else:
                sheet.text(column, value, text)
        sheet.end_row()
    fast_xlsx.close_workbook(workbook, [sheet])
    autofit_xlsx(path)
