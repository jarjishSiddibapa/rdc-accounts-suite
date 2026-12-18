"""GST Invoice Number Adder — ported from the desktop app "RDCTRAK GST
Invoice Number Enricher v12" (single-file customtkinter script).

Framework-agnostic port: every GUI class (GSTEnricherApp, THEMES, the whole
customtkinter widget tree) is dropped entirely — none of it is business
logic. What's ported is exactly the v9-proven query/matching logic plus the
v11/v12 performance layer on top of it, verbatim:

  - GST_QUERY: byte-for-byte identical to the original. Per the original's
    own docstring, this is "the only approach that works correctly" —
    filtering by BOTH invoice number AND transaction date, with
    _to_oracle_date() generating the date string used as BOTH the SQL bind
    variable and the gst_map dict key, so they're identical by construction
    and immune to date-format mismatches. Do not "simplify" this query.
  - Vectorized (inv_no, trx_date) key extraction, unique-date-parsed-once
    lookup, and the pooled/parallel Oracle fetch (ThreadPoolExecutor +
    oracledb connection pool) — all unchanged from the original.
  - openpyxl-based GST column insertion with style/merge/width preservation
    — unchanged.

Adaptations for the web suite (matching this suite's established
conventions, not desktop-app choices):
  - Oracle connectivity is an explicit OracleConfig value object built by
    the router from app.config's ORACLE_* env vars, instead of hardcoded
    DB_USER/DB_PASS/DB_HOST/DB_PORT/DB_SERVICE globals and a
    sys.frozen/_MEIPASS-based instant-client path resolver — same pattern
    already established in services/unapplied_receipts/processor.py (this
    suite's other Oracle-backed tool, same actual Oracle server).
  - No tkinter progress_cb/status_cb/cancel_ev split. Every function that
    used to report progress now takes the suite's standard `log_q` (an
    object exposing .put((level, message)); see e.g.
    app.routers.unaccounted_txn's _LogQueue adapter, which the router wires
    up to translate these messages into the background job's progress_cb).
  - .xlsb uploads no longer go through Excel COM automation at all. The
    original app (and an earlier version of this port) converted .xlsb to
    .xlsx via win32com so openpyxl could write into it - but Excel COM
    automation turned out to be too fragile running unattended on a server
    (needs an interactive desktop session; breaks under Task Scheduler
    with nobody logged in, or when a leftover EXCEL.EXE process is stuck).
    .xlsb genuinely doesn't expose cell styling to any Python library
    (verified against both pyxlsb and python-calamine - neither returns
    anything beyond raw cell values), so build_gst_report_pure_python()
    builds a brand-new .xlsx directly from the data pyxlsb already reads,
    styled with this suite's own report look instead of trying to
    preserve the source .xlsb's specific formatting - a deliberate,
    explicitly-agreed tradeoff in exchange for zero external dependency.
    .xlsx uploads are unaffected: insert_gst_column() still edits the
    real uploaded file in place via openpyxl, preserving its exact
    original styling, exactly as before.
"""

from __future__ import annotations

import copy
import logging
import numbers
import os
import re as _re
from dataclasses import dataclass
from datetime import date as _date_type, datetime
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from threading import Lock

import oracledb
import pandas as pd
import xlsxwriter
from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import column_index_from_string, get_column_letter

from app.jobs import JobCancelled, JobUserError
from app.oracle_runtime import initialize_oracle_client
from app.services import fast_xlsx, tabular_input
from app.services.gst_invoice_adder import customer_summary
from app.services.report_dash import DASH, FMT_DEC, FMT_INT, is_blank
from app.services.xlsx_autofit import autofit_xlsx

logger = logging.getLogger(__name__)

try:
    import pyxlsb as _pyxlsb
    _PYXLSB_OK = True
except ImportError:
    _PYXLSB_OK = False


# ── Oracle connection config (same shape as unapplied_receipts.processor) ────

@dataclass(frozen=True)
class OracleConfig:
    host: str
    port: str
    service_name: str
    user: str
    password: str
    instant_client_dir: str

    @property
    def dsn(self) -> str:
        return f"{self.host}:{self.port}/{self.service_name}"


def init_oracle_client(instant_client_dir: str) -> None:
    """Initialize thick mode once across every Oracle-backed application."""
    initialize_oracle_client(oracledb, instant_client_dir)


# ── Constants (verbatim from the original) ───────────────────────────────────

SKIP_ROWS = 13
COL_INV_NO = "Transaction No / Receipt No"
COL_INV_DATE = "Transaction / Receipt Date"
# the names the AR Ageing export / ERP frame carried before they were renamed (old files still read)
LEGACY_NAMES = {"Invoice No/ Receipt No": COL_INV_NO, "Invoice/ Receipt Date": COL_INV_DATE}


def with_current_names(df):
    """``df`` with the two renamed columns under their current names (a frame already current is returned as is)."""
    old = {k: v for k, v in LEGACY_NAMES.items() if k in df.columns and v not in df.columns}
    return df.rename(columns=old) if old else df

COL_GST_NEW = "GST Invoice Number"

THREAD_WORKERS = 8
POOL_MIN = 2
POOL_MAX = THREAD_WORKERS
BULK_QUERY_SIZE = max(20, min(500, int(os.environ.get("GST_ORACLE_BATCH_SIZE", "200"))))

# ── GST query (byte-for-byte identical to the original v9/v12 query) ─────────

GST_QUERY = """
SELECT
    rtrim(
        regexp_replace(
            LISTAGG(jtl.tax_invoice_num, ', ')
                WITHIN GROUP (ORDER BY jtl.tax_invoice_num),
            '([^-]*)(-\\1)+($|-)',
            '\\1\\3'
        ),
        '-'
    ) AS gst_inv_num
FROM
    apps.jai_tax_det_factors      jtl,
    apps.ra_customer_trx_lines_all rctl,
    apps.ra_customer_trx_all       rcta
WHERE
        jtl.trx_line_id      = rctl.customer_trx_line_id
    AND jtl.trx_id           = rctl.customer_trx_id
    AND rctl.customer_trx_id = rcta.customer_trx_id
    AND rcta.trx_number      = :inv_no
    AND rctl.line_type       = 'LINE'
    AND jtl.entity_code      = 'TRANSACTIONS'
    AND jtl.trx_date         = :trx_date
"""


# Every open ageing item at once. Same joins, same LISTAGG/regexp de-duplication
# and same filters as GST_QUERY, but Oracle hash-joins the whole open-item set
# in one pass instead of answering ~1,000 batched look-ups (about 34 s against
# about 185 s for 217k pairs). The open items are made DISTINCT on the
# truncated date first, otherwise two schedule rows of one invoice that differ
# only by time of day would feed the same GST row into LISTAGG twice.
OPEN_ITEMS_GST_QUERY = """
SELECT
    rcta.trx_number,
    jtl.trx_date,
    rtrim(
        regexp_replace(
            LISTAGG(jtl.tax_invoice_num, ', ')
                WITHIN GROUP (ORDER BY jtl.tax_invoice_num),
            '([^-]*)(-\\1)+($|-)',
            '\\1\\3'
        ),
        '-'
    ) AS gst_inv_num
FROM
    apps.jai_tax_det_factors      jtl,
    apps.ra_customer_trx_lines_all rctl,
    apps.ra_customer_trx_all       rcta,
    (SELECT DISTINCT apsa.trx_number, TRUNC(apsa.trx_date) AS trx_date
       FROM apps.ar_payment_schedules_all apsa
      WHERE apsa.status = 'OP'
        AND apsa.amount_due_remaining <> 0) oi
WHERE
        jtl.trx_line_id      = rctl.customer_trx_line_id
    AND jtl.trx_id           = rctl.customer_trx_id
    AND rctl.customer_trx_id = rcta.customer_trx_id
    AND rcta.trx_number      = oi.trx_number
    AND jtl.trx_date         = oi.trx_date
    AND rctl.line_type       = 'LINE'
    AND jtl.entity_code      = 'TRANSACTIONS'
GROUP BY rcta.trx_number, jtl.trx_date
"""

# Below this many pairs the batched look-up is as fast as one full scan.
SET_BASED_MIN_PAIRS = 3000


def _bulk_query(pairs: list[tuple[str, str]]) -> tuple[str, dict[str, str]]:
    """Build one bind-only query for a bounded set of invoice/date pairs.

    The joins and aggregation are identical to ``GST_QUERY``; the difference
    is that Oracle receives up to ``BULK_QUERY_SIZE`` pairs per round trip
    instead of one.  No uploaded value is interpolated into SQL.
    """
    selects = []
    binds: dict[str, str] = {}
    for index, (inv_no, trx_date) in enumerate(pairs):
        selects.append(
            f"SELECT :inv_no_{index} AS inv_no, :trx_date_{index} AS trx_date FROM dual"
        )
        binds[f"inv_no_{index}"] = inv_no
        binds[f"trx_date_{index}"] = trx_date
    inputs = "\nUNION ALL\n".join(selects)
    return f"""
WITH input_pairs (inv_no, trx_date) AS (
{inputs}
)
SELECT
    p.inv_no,
    p.trx_date,
    rtrim(
        regexp_replace(
            LISTAGG(jtl.tax_invoice_num, ', ')
                WITHIN GROUP (ORDER BY jtl.tax_invoice_num),
            '([^-]*)(-\\1)+($|-)',
            '\\1\\3'
        ),
        '-'
    ) AS gst_inv_num
FROM input_pairs p
LEFT JOIN apps.ra_customer_trx_all rcta
    ON rcta.trx_number = p.inv_no
LEFT JOIN apps.ra_customer_trx_lines_all rctl
    ON rctl.customer_trx_id = rcta.customer_trx_id
   AND rctl.line_type = 'LINE'
LEFT JOIN apps.jai_tax_det_factors jtl
    ON jtl.trx_line_id = rctl.customer_trx_line_id
   AND jtl.trx_id = rctl.customer_trx_id
   AND jtl.entity_code = 'TRANSACTIONS'
   AND jtl.trx_date = p.trx_date
GROUP BY p.inv_no, p.trx_date
""", binds


# ── Date helpers (verbatim logic from the original) ──────────────────────────

def _xlsb_serial_to_datetime(serial):
    try:
        n = float(serial)
        if n <= 0:
            return None
        return _pyxlsb.convert_date(n)
    except Exception:
        return None


def _to_oracle_date(val) -> str:
    """Convert any date representation to Oracle DD-Mon-YY string."""
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.strftime("%d-%b-%y")
    if isinstance(val, _date_type):
        return val.strftime("%d-%b-%y")
    if hasattr(val, "strftime"):
        try:
            return pd.Timestamp(val).strftime("%d-%b-%y")
        except Exception:
            pass
    s = str(val).strip()
    try:
        f = float(s)
        if f > 1000 and _PYXLSB_OK:
            dt = _xlsb_serial_to_datetime(f)
            if dt:
                return dt.strftime("%d-%b-%y")
    except ValueError:
        pass
    for fmt in ("%d-%b-%y", "%d-%b-%Y", "%Y-%m-%d",
                "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y",
                "%d %b %Y", "%d %b %y"):
        try:
            return datetime.strptime(s, fmt).strftime("%d-%b-%y")
        except ValueError:
            pass
    return s


def _clean_inv_no(val) -> str:
    s = str(val).strip()
    if s.endswith(".0"):
        s = s[:-2]
    return s


# ── Vectorized key extraction (verbatim from the original) ───────────────────

_INVALID_INV = frozenset({"nan", "none", "nat", ""})


def _extract_pairs_vectorized(df, inv_no_col, inv_date_col) -> list:
    """Extract unique (inv_no, oracle_date) pairs using vectorised pandas
    ops. Each unique date value is parsed only once (lookup table)."""
    raw_inv = df[inv_no_col]
    inv = (raw_inv
           .astype(str)
           .str.strip()
           .str.replace(r'\.0$', '', regex=True))

    # pandas 3.x's Series.astype(str) leaves a genuine NaN cell as an actual
    # float NaN instead of stringifying it to "nan" (verified directly
    # against pandas 3.0.5 - a behavior change from older pandas, where this
    # same line used to reliably produce the literal string "nan"). Without
    # raw_inv.notna() here, a truly blank invoice-number cell survives the
    # string-based _INVALID_INV check below and gets sent toward Oracle as a
    # non-string bind value.
    valid_mask = raw_inv.notna() & ~inv.str.lower().isin(_INVALID_INV)
    inv = inv[valid_mask]
    raw_dates = df.loc[valid_mask, inv_date_col]

    unique_raw = raw_dates.unique()
    date_lookup = {v: _to_oracle_date(v) for v in unique_raw}
    oracle_dates = raw_dates.map(date_lookup)

    pairs = set(zip(inv, oracle_dates))
    pairs.discard(("nan", ""))
    pairs.discard(("None", ""))
    return list(pairs)


def _valid_invoice_rows(df, inv_no_col: str):
    """The rows of ``df`` that are written to the report: those with an invoice / receipt number."""
    raw = df[inv_no_col]
    numbers = raw.astype(str).str.strip().str.replace(r'\.0$', '', regex=True)
    return (raw.notna() & ~numbers.str.lower().isin(_INVALID_INV)).to_numpy()


def gst_for_rows(df, gst_map: dict) -> list:
    """The GST number of every row of an ageing frame, in row order ("" where there is none: no invoice number,
    or the ERP holds none). The row's key is built exactly as _extract_pairs_vectorized builds it."""
    raw_inv = df[COL_INV_NO]
    inv = raw_inv.astype(str).str.strip().str.replace(r'\.0$', '', regex=True)
    valid = raw_inv.notna() & ~inv.str.lower().isin(_INVALID_INV)
    raw_dates = df[COL_INV_DATE]
    date_lookup = {value: _to_oracle_date(value) for value in raw_dates[valid].unique()}
    oracle_dates = raw_dates.map(date_lookup).fillna("")
    return [gst_map.get(key, "") if ok else ""
            for key, ok in zip(zip(inv.tolist(), oracle_dates.tolist()), valid.tolist())]


# ── Read input file for key extraction (verbatim logic) ──────────────────────

def detect_header_index(input_path: str) -> int:
    """0-based row of the header (the one holding both the invoice-number and
    invoice-date columns); the export's usual position when not found."""
    grid = tabular_input.read_grid(input_path, nrows=40)
    found = tabular_input.find_header_row(grid, (COL_INV_NO, COL_INV_DATE), search_range=40)
    return SKIP_ROWS if found is None else found


def read_data_df(input_path: str):
    """The aging report as a table. .xlsx and .xlsb are read directly (any
    other format is converted to .xlsx by the caller first)."""
    kind = tabular_input.detect_format(input_path)
    engine = "pyxlsb" if kind == "xlsb" else "openpyxl"
    header_index = detect_header_index(input_path)
    try:
        df = pd.read_excel(input_path, skiprows=header_index,
                           engine=engine, dtype=object, header=0)
    except Exception as exc:  # noqa: BLE001
        raise tabular_input._excel_error(exc, input_path, kind) from exc
    df = df.dropna(how="all").reset_index(drop=True)
    if "Customer Name" in df.columns:
        df = df[~df["Customer Name"].astype(str)
                 .str.strip().str.lower().str.startswith("grand total")]
        df = df.reset_index(drop=True)

    col_map = {str(c).strip().lower(): c for c in df.columns}
    inv_no_col = col_map.get(COL_INV_NO.strip().lower())
    inv_date_col = col_map.get(COL_INV_DATE.strip().lower())

    missing_cols = [
        name for name, col in ((COL_INV_NO, inv_no_col), (COL_INV_DATE, inv_date_col))
        if col is None
    ]
    if missing_cols:
        found = ", ".join(str(c) for c in df.columns if str(c).strip() and not str(c).startswith("Unnamed"))
        raise JobUserError(
            f"The file is missing required column(s): {', '.join(missing_cols)}. "
            f"Columns found in it: {found or '(none)'}. "
            "Please upload the RDC Receivable Aging report exactly as exported from the ERP."
        )

    return df, inv_no_col, inv_date_col


# ── Pure-Python .xlsb output builder (no Excel/COM, no external app) ─────────
# .xlsb genuinely doesn't expose cell formatting (font/fill/border/number
# format) to any Python library - verified directly against both pyxlsb
# (Cell = namedtuple('Cell', ['r', 'c', 'v']) - value only) and
# python-calamine (same: values + merged-cell ranges, no style info) against
# a real sample file. Only a full spreadsheet engine (Excel, LibreOffice)
# actually parses .xlsb's style records, and Excel COM automation turned out
# to be too fragile server-side (requires an interactive desktop session,
# breaks under Task Scheduler / no logged-in console, leftover EXCEL.EXE
# processes get stuck). So for .xlsb uploads this builds a brand-new .xlsx
# from the data pyxlsb already gives us, styled with this suite's own
# established report look, instead of trying to preserve the source file's
# specific original formatting - a deliberate accepted tradeoff (data is
# 100% unchanged; only the visual styling differs from the source .xlsb).
# .xlsx uploads still go through insert_gst_column() below, which preserves
# the original file's exact styling - openpyxl can read/write .xlsx natively,
# no conversion needed there at all.

_HDR_FILL = PatternFill("solid", fgColor="1F3864")
_HDR_FONT = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
_HDR_ALIGN = Alignment(horizontal="center", vertical="center", wrap_text=True)
_DAT_FONT = Font(name="Calibri", size=10)
_GST_FONT = Font(name="Calibri", size=10, bold=True, color="1F3864")
_THIN_BORDER = Border(*(Side(style="thin", color="D8DEE8") for _ in range(4)))


def _cell_value_for_output(raw_val, is_date_col: bool):
    """Returns (value, needs_date_format). pyxlsb doesn't expose cell number
    formats, so a date column often comes back as a raw Excel serial float
    (e.g. 46032.0) rather than a real date - convert it to an actual date so
    the output shows "24-Aug-2026", not a bare number."""
    if pd.isna(raw_val):
        return None, False
    if is_date_col:
        if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
            dt = _xlsb_serial_to_datetime(raw_val)
            if dt is not None:
                return dt, True
        if hasattr(raw_val, "strftime"):
            return raw_val, True
    return raw_val, False


def _write_plain(sheet, col, value, date_fmt, int_fmt, dec_fmt, txt_fmt) -> None:
    """One non-GST data cell, typed the way the previous openpyxl writer did:
    numbers get the dash-for-zero formats, dates a date format, anything else
    is text (never parsed as a formula or link). ``sheet`` is a fast_xlsx row writer."""
    if isinstance(value, bool):
        sheet.boolean(col, value, txt_fmt)
    elif isinstance(value, numbers.Real):
        if value != value or value in (float("inf"), float("-inf")):
            sheet.text(col, DASH, txt_fmt)
        else:
            sheet.number(col, value, int_fmt if isinstance(value, numbers.Integral) else dec_fmt)
    elif isinstance(value, (datetime, _date_type)):
        sheet.date(col, value, date_fmt)
    elif isinstance(value, str):
        sheet.text(col, value if value.strip() else DASH, txt_fmt)
    else:
        sheet.text(col, str(value), txt_fmt)


def build_gst_report_pure_python(
    df,
    inv_no_col: str,
    inv_date_col: str,
    gst_map: dict,
    output_path: str,
    log_q,
    progress_cb=None,
    look: str = "default",
    customer_sheet: str = "formulas",
    summary_df=None,
) -> tuple[int, int, int]:
    """Build the enriched output workbook directly from the already-read
    .xlsb data, with no Excel/COM/LibreOffice involved at all. Returns
    (total, found, blank), same contract as insert_gst_column().

    Next to the invoice-wise "Invoice Wise Ageing" sheet it writes the customer-wise "Customer Wise Ageing" sheet (see
    customer_summary): ``customer_sheet`` "formulas" (every amount a SUMIFS over the invoice-wise sheet), "values"
    (the same figures as plain numbers, from ``summary_df`` - the whole ageing - when this is only a part of it) or
    "none". An ageing without the customer / type / amount columns has no such sheet."""
    log_q.put(("info", "Building output workbook (pure Python, no Excel required)..."))

    orig_cols = list(df.columns)
    inv_idx = orig_cols.index(inv_no_col)
    # GST column goes immediately before Invoice No, matching where
    # insert_gst_column() places it for .xlsx uploads.
    new_cols = orig_cols[:inv_idx] + [COL_GST_NEW] + orig_cols[inv_idx:]

    raw_inv = df[inv_no_col]
    inv_values = (raw_inv
                  .astype(str)
                  .str.strip()
                  .str.replace(r'\.0$', '', regex=True))
    # See _extract_pairs_vectorized's comment: astype(str) alone no longer
    # catches a genuinely blank/NaN cell on pandas 3.x, so a row that must be
    # skipped entirely (matching insert_gst_column's dtype-independent
    # pd.isna() check for the .xlsx path) would otherwise be written to the
    # output as a spurious "blank" row instead of being excluded.
    valid_mask = raw_inv.notna() & ~inv_values.str.lower().isin(_INVALID_INV)
    raw_dates = df[inv_date_col]
    unique_dates = raw_dates[valid_mask].unique()
    date_lookup = {value: _to_oracle_date(value) for value in unique_dates}
    oracle_dates = raw_dates.map(date_lookup).fillna("")
    valid_array = valid_mask.to_numpy()
    valid_positions = valid_array.nonzero()[0]

    # Write-only mode avoids constructing hundreds of thousands of Python
    # Cell objects in memory. Column widths must be known before rows are
    # streamed, so sample the same first 199 output rows the prior writer used.
    widths = [len(str(name)) for name in new_cols]
    source_indices = {name: index for index, name in enumerate(orig_cols)}
    for position in valid_positions[:199]:
        values = df.iloc[position]
        gst = gst_map.get((inv_values.iat[position], oracle_dates.iat[position]), "")
        for output_index, name in enumerate(new_cols):
            if name == COL_GST_NEW:
                value = gst or None
            else:
                value, _ = _cell_value_for_output(
                    values.iat[source_indices[name]], name == inv_date_col,
                )
            if value is not None:
                widths[output_index] = max(widths[output_index], len(str(value)))

    # xlsxwriter in constant-memory mode streams rows straight to disk and is
    # several times faster than openpyxl's write-only cells at 200k+ rows.
    wb = xlsxwriter.Workbook(output_path, {"constant_memory": True})
    ws = wb.add_worksheet(customer_summary.INVOICE_SHEET)
    summary_source = df if summary_df is None else summary_df
    with_summary = (customer_sheet != "none" and len(valid_positions) > 0
                    and customer_summary.is_possible(summary_source) and customer_summary.is_possible(df))
    summary_ws = wb.add_worksheet(customer_summary.SHEET) if with_summary else None

    # look="accounts": the Unaccounted / MRN / PO reports' look (Calibri 11,
    # black thin borders, light-blue header, centred dates)
    accounts = look == "accounts"

    def fmt(**props):
        return wb.add_format({"font_name": "Calibri", "font_size": 11 if accounts else 10, "border": 1,
                              "border_color": "#000000" if accounts else "#D8DEE8", **props})

    hdr_fmt = (
        fmt(bold=True, font_color="#000000", bg_color="#C2D8ED", align="center", valign="vcenter", text_wrap=True)
        if accounts else
        fmt(bold=True, font_color="#FFFFFF", bg_color="#1F3864", align="center", valign="vcenter", text_wrap=True)
    )
    txt_fmt = fmt()
    int_fmt = fmt(num_format=FMT_INT)
    dec_fmt = fmt(num_format=FMT_DEC)
    date_fmt = fmt(num_format="DD-MMM-YYYY", **({"align": "center"} if accounts else {}))
    gst_fmt = fmt(bold=True, **({} if accounts else {"font_color": "#1F3864"}))
    # whole numbers the ERP hands over as text, written as numbers (invoice numbers stay text)
    id_fmt = fmt(num_format="0", **({"align": "center"} if accounts else {}))
    whole_number_cols = {i for i, name in enumerate(new_cols) if str(name).strip() in ("Customer Account", "Payment Terms")}

    ws.freeze_panes(1, 0)
    ws.set_row(0, 26)
    for ci, max_len in enumerate(widths):
        ws.set_column(ci, ci, min(max_len + 3, 45) - 0.71)   # xlsxwriter adds 0.71 padding
    total = len(valid_positions)
    for ci, name in enumerate(new_cols):
        ws.write_string(0, ci, str(name), hdr_fmt)
    if total:
        ws.autofilter(0, 0, total, len(new_cols) - 1)

    gst_index = new_cols.index(COL_GST_NEW)
    date_index = new_cols.index(inv_date_col)
    source_for_output = [source_indices.get(name) for name in new_cols]
    found = blank = 0
    out_row = 0
    # The loop below runs once per cell (millions of them): plain lists instead of per-row pandas lookups,
    # bound methods, and a dispatch on the exact Python type instead of numbers.Real / isinstance chains
    # (those abstract-class checks were a fifth of this loop). Anything not a plain str / float / int
    # still goes through _write_plain, so the written file is unchanged.
    # the rows are written by fast_xlsx (the same cells and XML as xlsxwriter's own writing, much quicker)
    sheet = fast_xlsx.new_sheet(ws)
    write_string, write_number, write_datetime = sheet.text, sheet.number, sheet.date
    inv_list, date_list, valid_list = inv_values.tolist(), oracle_dates.tolist(), valid_array.tolist()
    not_a_number = (float("inf"), float("-inf"))
    for position, row in enumerate(df.itertuples(index=False, name=None)):
        if not valid_list[position]:
            continue
        out_row += 1
        sheet.begin_row(out_row)
        gst = gst_map.get((inv_list[position], date_list[position]), "")
        if gst:
            found += 1
        else:
            blank += 1

        for ci, source in enumerate(source_for_output):
            if ci == gst_index:
                write_string(ci, gst if gst else DASH, gst_fmt)
                continue
            value = row[source]
            if ci == date_index:
                value, is_date = _cell_value_for_output(value, True)
                if is_blank(value):
                    write_string(ci, DASH, date_fmt)
                elif is_date:
                    write_datetime(ci, value, date_fmt)
                else:
                    _write_plain(sheet, ci, value, date_fmt, int_fmt, dec_fmt, txt_fmt)
                continue
            kind = type(value)
            if kind is str:
                if ci in whole_number_cols:
                    digits = value.strip()
                    if digits.isdigit() and not digits.startswith("0"):
                        write_number(ci, int(digits), id_fmt)
                        continue
                    write_string(ci, value if digits else DASH, txt_fmt)
                else:
                    write_string(ci, value if value.strip() else DASH, txt_fmt)
            elif kind is float:
                if value != value or value in not_a_number:
                    write_string(ci, DASH, txt_fmt)
                else:
                    write_number(ci, value, dec_fmt)
            elif kind is int:
                write_number(ci, value, int_fmt)
            elif value is None or value is pd.NA or value is pd.NaT:
                write_string(ci, DASH, txt_fmt)
            else:
                _write_plain(sheet, ci, value, date_fmt, int_fmt, dec_fmt, txt_fmt)
        sheet.end_row()

        if progress_cb and (out_row % 5000 == 0 or out_row == total):
            progress_cb(
                0.92 + (0.07 * out_row / max(total, 1)),
                f"Writing {out_row:,} / {total:,} output rows",
            )

    if summary_ws is not None:
        # the customers of the rows written above (a part of a split workbook: of the whole ageing)
        counted = summary_source[_valid_invoice_rows(summary_source, inv_no_col)]
        buckets, customers = customer_summary.customer_rows(counted)
        customer_summary.write_sheet(
            summary_ws, counted, new_cols, total + 1,
            {"head": hdr_fmt, "text": txt_fmt, "dec": dec_fmt, "whole": id_fmt,
             "bold_text": fmt(bold=True), "bold_dec": fmt(bold=True, num_format=FMT_DEC)},
            buckets, customers, formulas=customer_sheet == "formulas")

    log_q.put(("info", "Saving enriched output..."))
    fast_xlsx.close_workbook(wb, [sheet])
    log_q.put(("ok", f"Saved - total={total} found={found} blank={blank}"))
    return total, found, blank


# ── Style copy helper (verbatim) ──────────────────────────────────────────────

def _copy_cell_style(src, dst):
    if not src.has_style:
        return
    try:
        dst.font = copy.copy(src.font)
        dst.fill = copy.copy(src.fill)
        dst.border = copy.copy(src.border)
        dst.alignment = copy.copy(src.alignment)
        dst.number_format = src.number_format
        dst.protection = copy.copy(src.protection)
    except Exception:
        pass


# ── Insert GST column (verbatim logic) ────────────────────────────────────────

def insert_gst_column(wb_path: str, output_path: str, gst_map: dict,
                       header_row: int, log_q) -> tuple[int, int, int]:
    log_q.put(("info", "Loading workbook for column insertion..."))
    wb = load_workbook(wb_path)
    ws = wb.active

    merged_before = [str(m) for m in ws.merged_cells.ranges]

    header_map = {}
    for c in range(1, ws.max_column + 1):
        v = ws.cell(row=header_row, column=c).value
        if v is not None:
            header_map[str(v).strip()] = c

    def _require(name):
        if name not in header_map:
            found = ", ".join(str(k) for k in header_map.keys())
            raise JobUserError(
                f"Could not find the expected header '{name}' in row {header_row}. Found: {found}.")
        return header_map[name]

    insert_col = _require(COL_INV_NO)
    inv_no_col = insert_col
    inv_date_col = _require(COL_INV_DATE)

    col_widths = {column_index_from_string(k): v.width
                  for k, v in ws.column_dimensions.items()}
    row_heights = {r: ws.row_dimensions[r].height
                   for r in ws.row_dimensions if ws.row_dimensions[r].height}

    for mr in list(ws.merged_cells.ranges):
        ws.unmerge_cells(str(mr))

    ws.insert_cols(insert_col)

    if inv_no_col >= insert_col:
        inv_no_col += 1
    if inv_date_col >= insert_col:
        inv_date_col += 1

    for ci_before, w in sorted(col_widths.items(), reverse=True):
        ci_after = ci_before + 1 if ci_before >= insert_col else ci_before
        ws.column_dimensions[get_column_letter(ci_after)].width = w

    gst_w = col_widths.get(inv_no_col - 1, 28)
    ws.column_dimensions[get_column_letter(insert_col)].width = max(gst_w, 24)

    for r, h in row_heights.items():
        ws.row_dimensions[r].height = h

    cell_ref_pat = _re.compile(r'([A-Z]+)(\d+)')

    def _shift_col_str(col_str: str) -> str:
        ci = column_index_from_string(col_str)
        return get_column_letter(ci + 1 if ci >= insert_col else ci)

    def _shift_ref(ref: str) -> str:
        return cell_ref_pat.sub(lambda m: _shift_col_str(m.group(1)) + m.group(2), ref)

    for mr_str in merged_before:
        try:
            ws.merge_cells(_shift_ref(mr_str))
        except Exception:
            logger.warning(
                "Could not re-apply merged range %r after inserting the GST column; "
                "the output workbook will be missing that merge.", mr_str,
            )

    inv_hdr = ws.cell(row=header_row, column=inv_no_col)
    gst_hdr = ws.cell(row=header_row, column=insert_col)
    gst_hdr.value = COL_GST_NEW
    _copy_cell_style(inv_hdr, gst_hdr)
    gst_hdr.font = Font(
        name=inv_hdr.font.name or "Calibri",
        size=inv_hdr.font.size or 9,
        bold=inv_hdr.font.bold,
        italic=inv_hdr.font.italic,
        underline=inv_hdr.font.underline,
        color=inv_hdr.font.color.rgb
        if inv_hdr.font.color and inv_hdr.font.color.type == "rgb"
        else "FFFFFF",
    )

    log_q.put(("info", "Writing GST values..."))
    found = blank = total = 0

    for row_idx in range(header_row + 1, ws.max_row + 1):
        inv_no_cell = ws.cell(row=row_idx, column=inv_no_col)
        inv_date_cell = ws.cell(row=row_idx, column=inv_date_col)
        raw_inv = inv_no_cell.value
        raw_date = inv_date_cell.value

        if raw_inv is None and raw_date is None:
            continue

        inv_no = _clean_inv_no(raw_inv) if raw_inv is not None else ""
        trx_date = _to_oracle_date(raw_date) if raw_date is not None else ""

        if not inv_no or inv_no in ("nan", "None", ""):
            continue

        total += 1
        gst = gst_map.get((inv_no, trx_date), "")

        new_cell = ws.cell(row=row_idx, column=insert_col)
        new_cell.value = gst
        _copy_cell_style(inv_no_cell, new_cell)

        if gst:
            found += 1
        else:
            blank += 1

    log_q.put(("info", "Saving enriched output..."))
    wb.save(output_path)
    autofit_xlsx(output_path)
    log_q.put(("ok", f"Saved - total={total} found={found} blank={blank}"))
    return total, found, blank


# ── Oracle fetch: pooled + parallel (verbatim logic) ──────────────────────────

_ORACLE_CONNECT_ERROR = (
    "Could not connect to the Oracle ERP database - this isn't an application "
    "bug. Check that the ERP server is reachable from this network and that "
    "ORACLE_HOST/ORACLE_SERVICE_NAME/ORACLE_USER/ORACLE_PASSWORD in backend/.env "
    "are correct, then try again."
)


def _make_pool(oracle_cfg: OracleConfig, log_q):
    log_q.put(("info", f"Creating connection pool (min={POOL_MIN}, max={POOL_MAX})..."))
    try:
        pool = oracledb.create_pool(
            user=oracle_cfg.user, password=oracle_cfg.password, dsn=oracle_cfg.dsn,
            min=POOL_MIN, max=POOL_MAX, increment=1,
            timeout=30,
        )
    except Exception as exc:
        # Catches bare Exception, not just oracledb.Error: a DNS/host
        # resolution failure surfaces as a plain socket.gaierror in thin
        # mode, not an oracledb exception (verified against a real failed
        # connection). A cryptic driver string here reads as "the
        # application is broken" - say plainly that Oracle is unreachable.
        raise JobUserError(_ORACLE_CONNECT_ERROR) from exc
    log_q.put(("ok", "Pool ready - connections established"))
    return pool


def _fetch_batch_pooled(
    pairs: list,
    pool,
    log_q,
    cancel_event=None,
    active_connections: set | None = None,
    active_lock: Lock | None = None,
) -> dict:
    """Fetch GST numbers for a batch of (inv_no, trx_date) pairs. gst_map
    key is (inv_no, trx_date) - the SAME strings used as SQL bind
    variables, so the lookup in insert_gst_column always hits."""
    results = {}
    try:
        if cancel_event is not None and cancel_event.is_set():
            raise JobCancelled("Oracle lookup cancelled")
        with pool.acquire() as conn:
            if active_connections is not None and active_lock is not None:
                with active_lock:
                    active_connections.add(conn)
            try:
                cursor = conn.cursor()
                cursor.prefetchrows = max(len(pairs), 2)
                results = {pair: "" for pair in pairs}
                try:
                    query, binds = _bulk_query(pairs)
                    cursor.execute(query, binds)
                    for inv_no, trx_date, raw_gst in cursor.fetchall():
                        key = (str(inv_no).strip(), str(trx_date).strip())
                        results[key] = (
                            str(raw_gst).strip() if raw_gst is not None else ""
                        )
                except JobCancelled:
                    raise
                except Exception as bulk_error:
                    if cancel_event is not None and cancel_event.is_set():
                        raise JobCancelled("Oracle lookup cancelled") from bulk_error
                    # Compatibility fallback: one malformed source date must
                    # not blank a whole bulk batch. Retry with the proven
                    # legacy one-pair query path.
                    log_q.put((
                        "warn",
                        f"Bulk Oracle lookup failed for {len(pairs)} pairs; "
                        f"retrying them individually: {bulk_error}",
                    ))
                    for inv_no, trx_date in pairs:
                        if cancel_event is not None and cancel_event.is_set():
                            raise JobCancelled("Oracle lookup cancelled")
                        key = (inv_no, trx_date)
                        try:
                            cursor.execute(GST_QUERY, inv_no=inv_no, trx_date=trx_date)
                            row = cursor.fetchone()
                            results[key] = (
                                str(row[0]).strip()
                                if row and row[0] is not None else ""
                            )
                        except JobCancelled:
                            raise
                        except Exception as pair_error:
                            if cancel_event is not None and cancel_event.is_set():
                                raise JobCancelled("Oracle lookup cancelled") from pair_error
                            log_q.put((
                                "err",
                                f"inv={inv_no!r} date={trx_date!r} -> {pair_error}",
                            ))
                cursor.close()
            finally:
                if active_connections is not None and active_lock is not None:
                    with active_lock:
                        active_connections.discard(conn)
    except JobCancelled:
        raise
    except Exception as conn_err:
        # pool.acquire() itself failed (ERP dropped mid-run, network blip,
        # DNS failure) - distinct from a single bad row above. Let this
        # propagate instead of blank-filling the batch: silently returning
        # "" for every pair here looks identical to "no GST number found",
        # which hides a real connectivity failure behind what looks like a
        # normal empty result.
        log_q.put(("err", f"Pool error: {conn_err}"))
        raise
    return results


def _fetch_all_parallel(
    pairs_unique: list,
    pool,
    log_q,
    progress_cb,
    cancel_event=None,
) -> dict:
    n = len(pairs_unique)
    batch_sz = BULK_QUERY_SIZE
    batches = [pairs_unique[i:i + batch_sz] for i in range(0, n, batch_sz)]

    log_q.put(("info", f"Fetching {n} unique pairs in {len(batches)} bulk batch(es), "
                        f"{THREAD_WORKERS} workers, up to {batch_sz} pairs per query"))

    merged: dict = {}
    done = 0
    lock = Lock()
    active_lock = Lock()
    active_connections: set = set()
    conn_failures = 0

    executor = ThreadPoolExecutor(max_workers=THREAD_WORKERS)
    futures = {
        executor.submit(
            _fetch_batch_pooled,
            batch,
            pool,
            log_q,
            cancel_event,
            active_connections,
            active_lock,
        ): batch
        for batch in batches
    }
    pending = set(futures)
    cancelled = False
    try:
        while pending:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                with active_lock:
                    connections = list(active_connections)
                for conn in connections:
                    try:
                        conn.cancel()
                    except Exception:
                        pass
                for future in pending:
                    future.cancel()
                raise JobCancelled("Oracle lookup cancelled after browser tab closed")

            completed, pending = wait(
                pending,
                timeout=0.25,
                return_when=FIRST_COMPLETED,
            )
            for fut in completed:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    raise JobCancelled("Oracle lookup cancelled after browser tab closed")
                try:
                    res = fut.result()
                    with lock:
                        merged.update(res)
                        done += len(res)
                    if progress_cb:
                        pct = 0.10 + 0.78 * (done / max(n, 1))
                        progress_cb(min(pct, 0.88), f"Fetched {done:,} / {n:,} GST numbers")
                except JobCancelled:
                    cancelled = True
                    raise
                except Exception as e:
                    # _fetch_batch_pooled only ever propagates here on a
                    # pool.acquire()-level failure - every per-row query error is
                    # already caught and blank-filled inside it.
                    conn_failures += 1
                    log_q.put(("err", f"Future error: {e}"))
    finally:
        if cancelled:
            with active_lock:
                connections = list(active_connections)
            for conn in connections:
                try:
                    conn.cancel()
                except Exception:
                    pass
        executor.shutdown(wait=not cancelled, cancel_futures=cancelled)

    # Every batch failed to even acquire a connection - Oracle went
    # unreachable mid-run. Raise instead of returning a "successful" job
    # whose report has a GST Number column that's blank on every row, which
    # reads as the application failing to do its job rather than as Oracle
    # being down.
    if batches and conn_failures == len(batches):
        raise JobUserError(_ORACLE_CONNECT_ERROR)

    return merged


class OpenItemsGst:
    """The GST number of every open ageing item, fetched by one set-based query
    on a background thread. Start it as early as possible: it does not depend
    on the ageing, so it can run while the ageing itself is being fetched.
    ``result()`` waits for it and returns {(trx_number, 'DD-Mon-YY'): gst}, or
    None when the query failed (the caller then falls back to the batched
    look-up)."""

    def __init__(self, pool):
        self._conn = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gst-open-items")
        self._future = self._executor.submit(self._run, pool)

    def _run(self, pool) -> dict:
        with pool.acquire() as conn:
            self._conn = conn
            cursor = conn.cursor()
            cursor.arraysize = 5000
            cursor.execute(OPEN_ITEMS_GST_QUERY)
            found: dict = {}
            while True:
                rows = cursor.fetchmany(5000)
                if not rows:
                    break
                for trx_number, trx_date, gst in rows:
                    if trx_number is None or trx_date is None:
                        continue
                    found[(str(trx_number).strip(), _to_oracle_date(trx_date))] = (
                        str(gst).strip() if gst is not None else ""
                    )
            cursor.close()
            return found

    def cancel(self) -> None:
        """Stop the query now (job cancelled) and release the thread."""
        conn = self._conn
        if conn is not None:
            try:
                conn.cancel()
            except Exception:
                pass
        self._executor.shutdown(wait=False, cancel_futures=True)

    def result(self, log_q, progress_cb=None, cancel_event=None) -> dict | None:
        if progress_cb:
            progress_cb(0.10, "Fetching GST numbers for all open items...")
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    self.cancel()
                    raise JobCancelled("Oracle lookup cancelled after browser tab closed")
                done, _ = wait({self._future}, timeout=0.25, return_when=FIRST_COMPLETED)
                if done:
                    break
            try:
                return self._future.result()
            except Exception as exc:
                log_q.put(("warn", f"Set-based GST lookup failed, using batched lookup: {exc}"))
                return None
        finally:
            self._executor.shutdown(wait=False, cancel_futures=True)


def fetch_gst_for_pairs(pairs_unique: list, pool, log_q, progress_cb=None, cancel_event=None,
                        open_items: OpenItemsGst | None = None) -> dict:
    """GST numbers for the (invoice no, date) pairs of a freshly fetched ERP
    ageing: one set-based query for every open item, then the batched look-up
    only for pairs it did not cover (so the result equals the batched look-up's
    for every pair). Small inputs, or a failed set-based query, use the batched
    look-up throughout. ``open_items`` is a set-based query already started by
    the caller (see OpenItemsGst); without one it is started here."""
    if open_items is None and len(pairs_unique) >= SET_BASED_MIN_PAIRS:
        open_items = OpenItemsGst(pool)
    if open_items is not None:
        open_map = open_items.result(log_q, progress_cb, cancel_event)
        if open_map is not None:
            result = {pair: open_map[pair] for pair in pairs_unique if pair in open_map}
            rest = [pair for pair in pairs_unique if pair not in open_map]
            log_q.put(("info", f"{len(result)} pairs resolved by the set-based query; "
                               f"{len(rest)} left for the batched look-up"))
            if rest:
                result.update(_fetch_all_parallel(rest, pool, log_q, progress_cb, cancel_event=cancel_event))
            return result
    return _fetch_all_parallel(pairs_unique, pool, log_q, progress_cb, cancel_event=cancel_event)


# ── Orchestrator ───────────────────────────────────────────────────────────────

def process_report(input_path: str, output_path: str, oracle_cfg: OracleConfig,
                    log_q, progress_cb=None, cancel_event=None) -> dict:
    """Enrich the uploaded RDC Receivable Aging Report with a GST Invoice
    Number column, querying Oracle for each unique (invoice no, invoice
    date) pair. Returns {"total", "found", "blank"}."""
    if progress_cb:
        progress_cb(0.02, "Reading input file...")
    df, inv_no_col_pd, inv_date_col_pd = read_data_df(input_path)
    log_q.put(("info", f"{len(df)} data rows found"))
    if len(df) == 0:
        raise JobUserError("No data rows found after skipping header rows.")

    if progress_cb:
        progress_cb(0.04, "Extracting unique keys...")
    pairs_unique = _extract_pairs_vectorized(df, inv_no_col_pd, inv_date_col_pd)
    log_q.put(("info", f"{len(pairs_unique)} unique (invoice no, date) pairs"))

    if progress_cb:
        progress_cb(0.08, "Connecting to Oracle...")
    init_oracle_client(oracle_cfg.instant_client_dir)
    pool = _make_pool(oracle_cfg, log_q)

    try:
        gst_map = _fetch_all_parallel(
            pairs_unique, pool, log_q, progress_cb, cancel_event=cancel_event
        )
    finally:
        try:
            pool.close(force=bool(cancel_event is not None and cancel_event.is_set()))
        except TypeError:
            pool.close()
        except Exception:
            pass

    if progress_cb:
        progress_cb(0.90, "Preparing output workbook...")
    ok_cnt = sum(1 for v in gst_map.values() if v)
    log_q.put(("info", f"{ok_cnt}/{len(gst_map)} keys returned a GST number"))

    if tabular_input.detect_format(input_path) == "xlsb":
        if progress_cb:
            progress_cb(0.92, "Building enriched output (pure Python)...")
        total, found, blank = build_gst_report_pure_python(
            df, inv_no_col_pd, inv_date_col_pd, gst_map, output_path, log_q,
            progress_cb=progress_cb,
        )
    else:
        if progress_cb:
            progress_cb(0.94, "Inserting GST Invoice Number column...")
        header_row_1based = detect_header_index(input_path) + 1
        total, found, blank = insert_gst_column(
            wb_path=input_path, output_path=output_path,
            gst_map=gst_map, header_row=header_row_1based, log_q=log_q,
        )

    if progress_cb:
        progress_cb(1.0, "Done")
    return {"total": total, "found": found, "blank": blank}
