"""Untagged Invoices Report Generator — processing pipeline.

Single input: the open AR ageing, fetched live from the Oracle ERP
(``fetch_ageing_from_erp``) - there is no file to upload. The query returns
the data under the same column names the old Oracle "Aging" export used, so
everything below is unchanged. Produces one workbook with 5 sheets, in this
fixed order:

  1. Untagged Summary    - Location-wise pivot of the Untagged Ageing rows,
                            sorted by Accounted Outstanding ascending
  2. Untagged Ageing      - rows from Ageing where Type = Transactions and
                            Accounted Outstanding < 0 (keeps the Type column)
  3. Below 1k Summary     - Location-wise pivot of the Below 1k Ageing rows,
                            sorted by Total O/S descending
  4. Below 1k Ageing      - rows from Ageing where Type = Transactions and
                            0 < Accounted Outstanding < 1,000 (keeps the
                            Type column)
  5. Ageing               - the full input, with a "Location" column added
                            right after "Location Name" (mapped via the
                            centralized Location Name -> Location mapping)
                            and ageing buckets recomputed; every row, both
                            Transactions and Receipts, unfiltered

Every ageing sheet also carries the "GST Invoice Number" of each row, right before
"Transaction No / Receipt No" (blank for a receipt or an invoice the ERP holds no GST
number for), exactly as in the AR Ageing.

Both "Ageing" detail sheets (Untagged Ageing, Below 1k Ageing) are
restricted to Type = Transactions - Receipts rows are never untagged or
below-1k candidates, only the raw "Ageing" sheet itself carries them.

Ageing buckets (Days O/S, 0-15 Days, 16-30 Days, ...) are always recomputed
from (Transaction / Receipt Date, as_on_date) rather than taken from the ERP
query's own 0-30 / 31-60 ... buckets, which use different ranges. The report
always runs on the live ERP data, so as_on_date is simply today.

In the written workbook an empty cell or a zero shows "-".
"""

from __future__ import annotations

import datetime as _dt
import numbers
import re
from pathlib import Path

import numpy as np
import pandas as pd
import xlsxwriter
from openpyxl.utils import get_column_letter

from app.jobs import JobUserError
from app.services import customer_region, fast_xlsx, tabular_input
from app.services.erp_ageing import fetch_ageing_from_erp  # noqa: F401 - tests and callers reach it through this module
from app.services.report_dash import DASH as _DASH, FMT_DEC as _FMT_DEC, FMT_INT as _FMT_INT, is_blank as _is_blank
from app.services.report_progress import row_progress_reporter
from app.services.xlsx_formulas import column_ref, count_ifs, mixed_case, sum_ifs
from app.services.xlsx_autofit import autofit_xlsx

# ── column name resolution (tolerant of minor header drift - trailing
#    spaces / a stray nbsp are already known to show up in this export,
#    see the "\xa0Sum of Unapplied Amount" / "361-999999 Days " columns) ──

_HEADER_MARKER = "Customer Name"
_LOCATION_NAME_TOKENS = ("location", "name")
_CUSTOMER_ACCOUNT_TOKENS = ("customer", "account")
_ACCOUNTED_OUTSTANDING_TOKENS = ("accounted", "outstanding")
# the transaction date: "Transaction / Receipt Date" (older exports: "Invoice/ Receipt Date"); not "GL Date"
_INVOICE_DATE_TOKENS = ("transaction", "date")
_LEGACY_DATE_TOKENS = ("invoice", "date")
_TYPE_TOKENS = ("type", "transaction", "receipt")    # "Type (Transaction/Receipt)", not "Invoice Type"
_DAYS_OS_COL = "Days O/S"

# Bucket columns, in order - recomputed from (as_on_date - invoice date).days.
BUCKET_COLS = [
    "0-15 Days", "16-30 Days", "31-60 Days", "61-90 Days", "91-120 Days",
    "121-150 Days", "151-180 Days", "181-360 Days", "360+ Days",
]
_BUCKET_EDGES = (15, 30, 60, 90, 120, 150, 180, 360)  # last bucket = anything above 360

# Matches any "<number>-<number> Days" / "<number>+ Days"-shaped header,
# regardless of its exact wording - used to strip the source file's own
# (frozen) bucket columns before recomputing, see recompute_ageing_buckets.
_BUCKET_LIKE_RE = re.compile(r"^\d+\s*[-+]")


def _looks_like_bucket_col(name) -> bool:
    s = str(name).strip()
    return bool(_BUCKET_LIKE_RE.match(s)) and "day" in s.lower()


LOCATION_COL = "Location"
_LAKH = 100_000
COUNT_COL = "Count of Invoices"


def _find_col(columns, *token_sets: tuple[str, ...]) -> str | None:
    """Return the first column whose lowercased name contains every token
    in one of the given token sets (tried in order)."""
    lowered = {c: str(c).lower() for c in columns}
    for tokens in token_sets:
        for col, low in lowered.items():
            if all(t in low for t in tokens):
                return col
    return None


def _bucket_index(days: float) -> int:
    for i, edge in enumerate(_BUCKET_EDGES):
        if days <= edge:
            return i
    return len(BUCKET_COLS) - 1


_REQUIRED = (
    # (what the user sees, tokens that identify the column)
    ("Customer Name", ("customer", "name")),
    ("Location Name", _LOCATION_NAME_TOKENS),
    ("Transaction / Receipt Date", _INVOICE_DATE_TOKENS, _LEGACY_DATE_TOKENS),
    ("Accounted Outstanding", _ACCOUNTED_OUTSTANDING_TOKENS),
    ("Type (Transaction/Receipt)", _TYPE_TOKENS),
)


def _sample(values, limit: int = 8) -> str:
    shown = [str(v) for v in values if str(v).strip() and str(v).strip().lower() != "nan"][:limit]
    return ", ".join(shown) if shown else "(none)"


def _locate_header_row(grid: pd.DataFrame) -> int:
    """The header row of the Aging export: the row that holds 'Customer Name'
    (normally row 14); failing that, the row in the first 40 that looks most
    like it (matches the most required columns)."""
    exact = tabular_input.find_header_row(grid, _HEADER_MARKER, search_range=40)
    if exact is not None:
        return exact
    best_row, best_hits = None, 0
    for i in range(min(40, len(grid))):
        cols = [str(v).strip() for v in grid.iloc[i].tolist() if v is not None and not pd.isna(v)]
        hits = sum(1 for _, *tokens in _REQUIRED if _find_col(cols, *tokens) is not None)
        if hits > best_hits:
            best_row, best_hits = i, hits
    if best_row is not None and best_hits >= 3:
        return best_row
    first_cells = [str(v).strip() for v in grid.iloc[0].tolist() if v is not None and not pd.isna(v)]
    raise JobUserError(
        "This doesn't look like the Aging export: no header row containing 'Customer Name' was "
        f"found in its first 40 rows. The first row reads: {_sample(first_cells)}. "
        "Please upload the Aging report exactly as exported from the ERP."
    )


def _unique_columns(columns: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for name in columns:
        if name in seen:
            seen[name] += 1
            out.append(f"{name}.{seen[name]}")
        else:
            seen[name] = 0
            out.append(name)
    return out


def read_ageing_file(path: str, log_q=None) -> pd.DataFrame:
    """Read the Aging export (any Excel flavour, ERP HTML, or CSV), promote
    the real header row, drop the metadata/blank/Grand-Total rows around it,
    and check that every column the report needs is there and holds usable
    values. Every problem is reported in plain words."""
    shown = tabular_input._name(path)
    if log_q:
        log_q.put(("info", f"Reading {shown} ..."))
    grid = tabular_input.read_grid(path, log_q=log_q)
    header_row = _locate_header_row(grid)
    df = tabular_input.promote_header(grid, header_row)
    df.columns = _unique_columns([c if c else f"Column {i + 1}" for i, c in enumerate(df.columns)])

    missing = [label for label, *tokens in _REQUIRED if _find_col(df.columns, *tokens) is None]
    if missing:
        raise JobUserError(
            f"The uploaded file is missing required column(s): {', '.join(missing)}. "
            f"Columns found in it: {_sample(df.columns, 25)}. "
            "Please upload the Aging report exactly as exported from the ERP (no columns removed or renamed)."
        )

    cust_col = _find_col(df.columns, ("customer", "name"))
    before = len(df)
    cleaned = df[cust_col].astype(str).str.strip()
    is_grand_total = cleaned.str.lower().str.rstrip(":") == "grand total"
    df = df[~is_grand_total].copy()
    df = df.dropna(subset=[cust_col]).reset_index(drop=True)
    df = df.dropna(how="all").reset_index(drop=True)
    df = df[df[cust_col].astype(str).str.strip().ne("")].reset_index(drop=True)

    if log_q:
        log_q.put(("ok", f"Read {before:,} raw rows -> {len(df):,} data rows after cleanup"))
    if df.empty:
        raise JobUserError(
            "The Aging export has its header row but no data rows beneath it. "
            "Please check the report was run for the right period and exported with data."
        )

    # values: amounts must be numbers, dates must be dates, locations present
    outstanding_col = _find_col(df.columns, _ACCOUNTED_OUTSTANDING_TOKENS)
    amounts, bad_amounts = tabular_input.clean_numeric(df[outstanding_col])
    if amounts.notna().sum() == 0:
        raise JobUserError(
            f"Every value in the '{outstanding_col}' column is blank or not a number "
            f"(for example: {_sample(df[outstanding_col].dropna().astype(str).unique(), 5)}). "
            "Please check the right column is in that position and the file wasn't altered."
        )
    if bad_amounts and log_q:
        log_q.put(("warn", f"'{outstanding_col}' has value(s) that are not numbers and are treated "
                           f"as blank: {', '.join(bad_amounts)}"))
    df[outstanding_col] = amounts

    date_col = _find_col(df.columns, _INVOICE_DATE_TOKENS, _LEGACY_DATE_TOKENS)
    dates, bad_dates = tabular_input.parse_dates(df[date_col])
    if dates.notna().sum() == 0:
        raise JobUserError(
            f"No value in the '{date_col}' column could be read as a date "
            f"(for example: {_sample(df[date_col].dropna().astype(str).unique(), 5)}). "
            "Dates should look like 31-Aug-2026 or 31/08/2026."
        )
    if bad_dates and log_q:
        log_q.put(("warn", f"'{date_col}' has value(s) that are not dates (their Days O/S and "
                           f"buckets stay blank): {', '.join(bad_dates)}"))
    df[date_col] = dates

    location_col = _find_col(df.columns, _LOCATION_NAME_TOKENS)
    if df[location_col].fillna("").astype(str).str.strip().replace({"nan": "", "None": ""}).eq("").all():
        raise JobUserError(
            f"The '{location_col}' column is empty for every row, so no location can be worked out. "
            "Please check the Aging export was run with locations."
        )

    type_col = _find_col(df.columns, _TYPE_TOKENS)
    # blank cells would otherwise surface as NA inside the row filters below
    df[type_col] = df[type_col].fillna("")
    df[location_col] = df[location_col].fillna("")
    types = df[type_col].astype(str).str.strip().str.lower()
    if not types.str.startswith("transaction").any() and log_q:
        log_q.put(("warn", f"No row has '{type_col}' = Transaction (values found: "
                           f"{_sample(df[type_col].dropna().astype(str).unique(), 5)}) - the "
                           "Untagged and Below 1k sheets will be empty."))
    return df


def _location_of_each_row(df: pd.DataFrame, location_map: dict[str, str],
                          region_by_account: dict[str, str] | None) -> tuple[pd.Series, pd.Series]:
    """(Location per row, mask of the rows that took it from the customer's ERP region). The plant decides - its
    'Location Name' through the mapping - and the ERP region only where the plant gives no place (see
    customer_region.location_with_regions)."""
    loc_name_col = _find_col(df.columns, _LOCATION_NAME_TOKENS)
    raw_upper = df[loc_name_col].fillna("").astype(str).str.strip().str.upper()
    mapped = raw_upper.map(location_map).fillna("")
    account_col = _find_col(df.columns, _CUSTOMER_ACCOUNT_TOKENS)
    if not region_by_account or not account_col:
        return mapped, pd.Series(False, index=df.index)
    return customer_region.location_with_regions(df[account_col], mapped, region_by_account)


def _region_of_each_row(df: pd.DataFrame, region_by_account: dict[str, str] | None) -> pd.Series | None:
    """The ERP region of every row's customer (NaN where the ERP has none), or
    None when there are no regions or no Customer Account column."""
    account_col = _find_col(df.columns, _CUSTOMER_ACCOUNT_TOKENS)
    if not region_by_account or not account_col:
        return None
    return customer_region.regions_for(df[account_col], region_by_account)


def count_rows_from_erp_region(df: pd.DataFrame, location_map: dict[str, str],
                               region_by_account: dict[str, str] | None) -> int:
    """How many rows took their Location from the customer's ERP region (their plant gave no place)."""
    return int(_location_of_each_row(df, location_map, region_by_account)[1].sum())


def missing_location_mappings(df: pd.DataFrame, location_map: dict[str, str],
                              region_by_account: dict[str, str] | None = None) -> list[str]:
    """Distinct raw 'Location Name' values (uppercased) with no entry in
    location_map, for the rows that have no Location at all (a customer with an
    ERP region falls back to it, so such a row holds nothing up)."""
    loc_name_col = _find_col(df.columns, _LOCATION_NAME_TOKENS)
    if not loc_name_col:
        return []
    raw = df[loc_name_col].fillna("").astype(str).str.strip().str.upper()
    region = _region_of_each_row(df, region_by_account)
    if region is not None:
        raw = raw[region.isna()]
    uniq = sorted(v for v in raw.unique() if v and v not in ("NAN", "NONE"))
    return [v for v in uniq if v not in location_map]


def customers_without_location(df: pd.DataFrame, location_map: dict[str, str],
                               region_by_account: dict[str, str] | None) -> list[str]:
    """The customers ('account - name') with a row that names no place at all (blank 'Location Name') and no ERP
    region to fall back on: such a row would get no Location and so no Accounts Incharge. A row whose Location Name
    is not mapped is not listed here - missing_location_mappings lists its Location Name."""
    loc_name_col = _find_col(df.columns, _LOCATION_NAME_TOKENS)
    account_col = _find_col(df.columns, _CUSTOMER_ACCOUNT_TOKENS)
    if not loc_name_col or not account_col:
        return []
    raw = df[loc_name_col].fillna("").astype(str).str.strip().str.upper()
    no_name = raw.isin(["", "NAN", "NONE", "-"])
    if not no_name.any():
        return []
    location = _location_of_each_row(df, location_map, region_by_account)[0]
    name_col = _find_col(df.columns, ("customer", "name"))
    return customer_region.customers_without_location(
        df.loc[no_name, account_col], df.loc[no_name, name_col] if name_col else None, location[no_name])


def mapping_warnings(df: pd.DataFrame, location_map: dict[str, str], incharge_map: dict[str, str],
                     region_by_account: dict[str, str] | None) -> list[dict]:
    """Everything that would leave a row of the ageing without an Accounts Incharge, as the popup's categories:
    a Location Name with no mapping, a Location with no incharge, a customer with no place and no region."""
    warnings = []
    if not _find_col(df.columns, _LOCATION_NAME_TOKENS):
        return warnings
    missing_locations = missing_location_mappings(df, location_map, region_by_account)
    if missing_locations:
        warnings.append({"category": "Location Not Mapped", "items": missing_locations})
    location = _location_of_each_row(df, location_map, region_by_account)[0].fillna("").astype(str).str.strip()
    missing_incharges = missing_incharge_mappings(sorted(location.unique()), incharge_map)
    if missing_incharges:
        warnings.append({"category": "Accounts Incharge Not Mapped", "items": missing_incharges})
    no_region = customers_without_location(df, location_map, region_by_account)
    if no_region:
        warnings.append({"category": customer_region.REGION_NOT_MAPPED, "items": no_region})
    return warnings


def missing_incharge_mappings(locations: list[str], incharge_map: dict[str, str]) -> list[str]:
    uniq = sorted({loc for loc in locations if loc})
    return [loc for loc in uniq if loc not in incharge_map]


INCHARGE_COL = "Accounts Incharge"


def add_incharge_column(df: pd.DataFrame, incharge_map: dict[str, str]) -> pd.DataFrame:
    """Insert 'Accounts Incharge' immediately after 'Location': the incharge the Accounts Incharge mapping holds
    for each row's Location (blank where it has none, as in the summaries). Only the Debtors reports ask for it."""
    df = df.copy()
    df[INCHARGE_COL] = df[LOCATION_COL].map(lambda loc: incharge_map.get(loc, "")).fillna("")
    cols = list(df.columns)
    cols.remove(INCHARGE_COL)
    cols.insert(cols.index(LOCATION_COL) + 1, INCHARGE_COL)
    return df[cols]


def add_location_column(df: pd.DataFrame, location_map: dict[str, str],
                        region_by_account: dict[str, str] | None = None) -> pd.DataFrame:
    """Insert the 'Location' column immediately after 'Location Name'.

    A row's Location is that of its plant (the 'Location Name' -> Location
    mapping); where the plant gives no place, the customer's ERP region."""
    df = df.copy()
    loc_name_col = _find_col(df.columns, _LOCATION_NAME_TOKENS)
    if not loc_name_col:
        raise JobUserError("Could not find a 'Location Name' column in the uploaded file.")

    df[LOCATION_COL] = _location_of_each_row(df, location_map, region_by_account)[0]

    cols = list(df.columns)
    cols.remove(LOCATION_COL)
    cols.insert(cols.index(loc_name_col) + 1, LOCATION_COL)
    return df[cols]


GST_COL = "GST Invoice Number"


def add_gst_column(df: pd.DataFrame, gst_map: dict) -> pd.DataFrame:
    """Insert the 'GST Invoice Number' column right before 'Transaction No / Receipt No' - where the AR Ageing
    has it - so every ageing sheet of this report carries the GST invoice number of each row (blank where
    the ERP holds none, e.g. a receipt). ``gst_map``: {(invoice no, 'DD-Mon-YY'): GST number}."""
    from app.services.gst_invoice_adder import processor as gst
    df = gst.with_current_names(df)
    if gst.COL_INV_NO not in df.columns or gst.COL_INV_DATE not in df.columns:
        raise JobUserError(f"Could not find the '{gst.COL_INV_NO}' and/or '{gst.COL_INV_DATE}' columns in the ageing.")
    df = df.copy()
    if GST_COL in df.columns:
        df = df.drop(columns=[GST_COL])
    df.insert(list(df.columns).index(gst.COL_INV_NO), GST_COL, gst.gst_for_rows(df, gst_map))
    return df


def add_incharge_after_location_name(df: pd.DataFrame, location_map: dict[str, str], incharge_map: dict[str, str],
                                     region_by_account: dict[str, str] | None = None) -> pd.DataFrame:
    """For an ageing frame that has no 'Location' column (the GST-numbered ageing): insert 'Accounts Incharge'
    right after 'Location Name'. The incharge is that of the row's Location, worked out exactly as
    add_location_column does (the plant's Location, else the customer's ERP region)."""
    loc_name_col = _find_col(df.columns, _LOCATION_NAME_TOKENS)
    if not loc_name_col:
        raise JobUserError("Could not find a 'Location Name' column in the ageing.")
    location = _location_of_each_row(df, location_map, region_by_account)[0]
    df = df.copy()
    df.insert(list(df.columns).index(loc_name_col) + 1, INCHARGE_COL,
              location.map(lambda loc: incharge_map.get(loc, "")).fillna(""))
    return df


def recompute_ageing_buckets(df: pd.DataFrame, as_on_date: _dt.date, log_q=None) -> pd.DataFrame:
    """Overwrite Days O/S and every bucket column from
    (as_on_date - Transaction/Receipt Date).days, ignoring whatever the source
    file's own bucket columns held (they're frozen to the ERP export's own
    "As of Date").

    The source file's own bucket columns are dropped and replaced rather
    than overwritten in place by exact name match: the ERP export's last
    bucket header ("361-999999 Days ") carries a trailing space that
    read_ageing_file's own column-name stripping removes, so an exact-name
    overwrite silently left that untouched raw column behind alongside a
    freshly computed one of an almost-identical name - the sheet then
    showed that bucket column twice. Matching any "<number>-Days"-shaped
    header instead avoids relying on the exact wording of either the source
    file's or this module's own bucket names."""
    df = df.copy()
    date_col = _find_col(df.columns, _INVOICE_DATE_TOKENS, _LEGACY_DATE_TOKENS)
    outstanding_col = _find_col(df.columns, _ACCOUNTED_OUTSTANDING_TOKENS)
    if not date_col or not outstanding_col:
        raise JobUserError(
            "Could not find the 'Transaction / Receipt Date' and/or 'Accounted Outstanding' "
            "columns in the uploaded file."
        )

    stale_bucket_cols = [c for c in df.columns if _looks_like_bucket_col(c)]
    df = df.drop(columns=stale_bucket_cols)
    insert_at = (df.columns.get_loc(_DAYS_OS_COL) + 1) if _DAYS_OS_COL in df.columns else len(df.columns)

    invoice_dates = pd.to_datetime(df[date_col], errors="coerce")
    as_on_ts = pd.Timestamp(as_on_date)
    days_os = (as_on_ts - invoice_dates).dt.days
    outstanding = pd.to_numeric(df[outstanding_col], errors="coerce").fillna(0.0)

    unparseable = int(invoice_dates.isna().sum())
    if unparseable and log_q:
        log_q.put(("warn", f"{unparseable:,} row(s) have no readable invoice date - "
                            "Days O/S and buckets left blank for those rows"))

    df[_DAYS_OS_COL] = days_os
    valid = days_os.notna()

    # Vectorized equivalent of `days_os.apply(_bucket_index)` + a per-bucket
    # loop: a row-wise Python callback and repeated boolean-mask passes are
    # both far too slow at 200k+ rows, so this does the same one-bucket-per-
    # row assignment with a single numpy fancy-index write instead.
    edges_arr = np.asarray(_BUCKET_EDGES)
    days_arr = days_os.fillna(edges_arr[-1] + 1).to_numpy()
    bucket_idx = np.searchsorted(edges_arr, days_arr, side="left")

    bucket_matrix = np.zeros((len(df), len(BUCKET_COLS)), dtype=float)
    valid_arr = valid.to_numpy()
    row_idx = np.nonzero(valid_arr)[0]
    bucket_matrix[row_idx, bucket_idx[row_idx]] = outstanding.to_numpy()[row_idx]
    bucket_frame = pd.DataFrame(bucket_matrix, index=df.index, columns=BUCKET_COLS)

    for offset, col in enumerate(BUCKET_COLS):
        df.insert(insert_at + offset, col, bucket_frame[col].where(valid, other=pd.NA))
    df[_DAYS_OS_COL] = df[_DAYS_OS_COL].where(valid, other=pd.NA)

    if log_q:
        log_q.put(("ok", f"Ageing buckets recomputed as on {as_on_date.strftime('%d-%b-%Y')}"))
    return df


# ── pivots ────────────────────────────────────────────────────────────────

def _invoice_counts(subset: pd.DataFrame, pivot: pd.DataFrame) -> pd.Series:
    """Number of Ageing rows (one per invoice) behind each pivot Location."""
    per_location = subset.groupby(LOCATION_COL).size()
    return pivot[LOCATION_COL].map(per_location).fillna(0).astype(int)


def build_below_1k_ageing(df: pd.DataFrame) -> pd.DataFrame:
    """Rows where Type = Transactions and 0 < Accounted Outstanding < 1,000 -
    same columns as the Ageing sheet, Type column included. Feeds the Below
    1k Summary pivot and is also written as its own "Below 1k Ageing"
    detail sheet."""
    type_col = _find_col(df.columns, _TYPE_TOKENS)
    outstanding_col = _find_col(df.columns, _ACCOUNTED_OUTSTANDING_TOKENS)
    if not type_col or not outstanding_col:
        raise JobUserError(
            "Could not find the 'Type (Transaction/Receipt)' and/or 'Accounted Outstanding' "
            "columns in the uploaded file."
        )
    is_transaction = df[type_col].astype(str).str.strip().str.lower().str.startswith("transaction")
    outstanding = pd.to_numeric(df[outstanding_col], errors="coerce").fillna(0.0)
    mask = is_transaction & (outstanding > 0) & (outstanding < 1000)
    return df[mask].reset_index(drop=True)


def build_below_1k_summary(df_below_1k_ageing: pd.DataFrame, incharge_map: dict[str, str]) -> pd.DataFrame:
    """Location-wise pivot of the Below 1k Ageing rows, sorted by Total O/S
    descending."""
    outstanding_col = _find_col(df_below_1k_ageing.columns, _ACCOUNTED_OUTSTANDING_TOKENS)
    subset = df_below_1k_ageing.copy()
    subset["_outstanding"] = pd.to_numeric(subset[outstanding_col], errors="coerce").fillna(0.0)

    if subset.empty:
        pivot = pd.DataFrame(columns=[LOCATION_COL, "_outstanding", *BUCKET_COLS])
    else:
        pivot = (
            subset.groupby(LOCATION_COL)[["_outstanding", *BUCKET_COLS]]
            .sum()
            .reset_index()
        )

    pivot = pivot.rename(columns={"_outstanding": "Total O/S"})
    for col in BUCKET_COLS:
        if col not in pivot.columns:
            pivot[col] = 0.0
    pivot[COUNT_COL] = _invoice_counts(subset, pivot)
    pivot["Above 30 days"] = pivot["Total O/S"] - pivot[BUCKET_COLS[0]] - pivot[BUCKET_COLS[1]]
    pivot["Account Incharges"] = pivot[LOCATION_COL].map(lambda loc: incharge_map.get(loc, ""))
    pivot = pivot.sort_values("Total O/S", ascending=False).reset_index(drop=True)

    return pivot[[LOCATION_COL, "Account Incharges", COUNT_COL, "Total O/S", *BUCKET_COLS, "Above 30 days"]]


def build_untagged_ageing(df: pd.DataFrame) -> pd.DataFrame:
    """Rows where Type = Transactions and Accounted Outstanding < 0 - same
    columns as the Ageing sheet, Type column included."""
    type_col = _find_col(df.columns, _TYPE_TOKENS)
    outstanding_col = _find_col(df.columns, _ACCOUNTED_OUTSTANDING_TOKENS)
    if not type_col or not outstanding_col:
        raise JobUserError(
            "Could not find the 'Type (Transaction/Receipt)' and/or 'Accounted Outstanding' "
            "columns in the uploaded file."
        )
    is_transaction = df[type_col].astype(str).str.strip().str.lower().str.startswith("transaction")
    outstanding = pd.to_numeric(df[outstanding_col], errors="coerce").fillna(0.0)
    mask = is_transaction & (outstanding < 0)
    return df[mask].reset_index(drop=True)


def build_untagged_summary(df_untagged_ageing: pd.DataFrame, incharge_map: dict[str, str]) -> pd.DataFrame:
    """Location-wise pivot of the Untagged Ageing rows, values in Lakhs
    (÷ 1,00,000) - this is the one summary sheet the report shows in Lakhs;
    Below 1k Summary stays in actual rupees. Sorted by Accounted Outstanding
    ascending."""
    outstanding_col = _find_col(df_untagged_ageing.columns, _ACCOUNTED_OUTSTANDING_TOKENS)
    subset = df_untagged_ageing.copy()
    subset["_outstanding"] = pd.to_numeric(subset[outstanding_col], errors="coerce").fillna(0.0)

    if subset.empty:
        pivot = pd.DataFrame(columns=[LOCATION_COL, "_outstanding", *BUCKET_COLS])
    else:
        pivot = (
            subset.groupby(LOCATION_COL)[["_outstanding", *BUCKET_COLS]]
            .sum()
            .reset_index()
        )

    pivot = pivot.rename(columns={"_outstanding": "Accounted Outstanding"})
    for col in BUCKET_COLS:
        if col not in pivot.columns:
            pivot[col] = 0.0
    pivot[COUNT_COL] = _invoice_counts(subset, pivot)

    value_cols = ["Accounted Outstanding", *BUCKET_COLS]
    pivot[value_cols] = pivot[value_cols] / _LAKH

    pivot["Above 30 Days"] = pivot["Accounted Outstanding"] - pivot[BUCKET_COLS[0]] - pivot[BUCKET_COLS[1]]
    pivot["Account Incharges"] = pivot[LOCATION_COL].map(lambda loc: incharge_map.get(loc, ""))
    pivot = pivot.sort_values("Accounted Outstanding").reset_index(drop=True)

    return pivot[[LOCATION_COL, "Account Incharges", COUNT_COL, "Accounted Outstanding", *BUCKET_COLS, "Above 30 Days"]]


# ══════════════════════════════════════════════════════════════════════════
#  EXCEL FORMATTING
# ══════════════════════════════════════════════════════════════════════════

_CURRENCY_MARKERS = ("outstanding", "invoice", "amount", "limit", "o/s", "days")
# Whole numbers the ERP hands over as text: written to Excel as numbers (format 0, no thousands
# separator) so they sort, filter and look up as numbers. Invoice numbers are identifiers: they stay text.
_WHOLE_NUMBER_COLS = {"Customer Account", "Payment Terms"}


def _whole_number(val):
    """The int in a plain digit string (no leading zero, which Excel would drop), else None."""
    if isinstance(val, bool):
        return None
    if isinstance(val, numbers.Integral):
        return int(val)
    if isinstance(val, float) and val == val and val.is_integer():
        return int(val)
    if isinstance(val, str):
        text = val.strip()
        if text.isdigit() and not text.startswith("0"):
            return int(text)
    return None
_HDR_BG   = "1F3864"
_TITLE_BG = "152748"
_ROW_ODD  = "FFFFFF"
_ROW_EVEN = "EDF2FB"


def _snap_to_zero(value: float) -> float:
    """An amount below half a paisa (in the Lakhs summary: a few rupees) would
    show as -0.00; it is zero for every purpose, so it shows as "-"."""
    return 0.0 if abs(value) < 0.005 else value


def _is_numeric_col(col_name: str) -> bool:
    low = str(col_name).lower()
    if col_name in BUCKET_COLS or col_name == _DAYS_OS_COL:
        return True
    # "Transaction No / Receipt No" and "Invoice Type" contain "invoice" but are identifiers, not amounts
    if "no/" in low or "no /" in low or "type" in low or "gst" in low:
        return False
    return any(m in low for m in _CURRENCY_MARKERS)


# The workbook is written with xlsxwriter in constant-memory mode: rows go
# straight to disk and a styled cell costs a dict lookup, which makes the
# 200k-row Ageing sheet several times faster than openpyxl's write-only cells
# (whose per-cell style handling dominated the run time).
_XW_BORDER = "#D0D8E4"


class _Formats:
    """The cell formats of this report, created once per workbook.

    ``look="accounts"`` is the look of the Unaccounted / MRN / PO reports: Calibri
    11, black thin borders, plain white rows, light-blue headers on the detail
    sheets and pink headers and totals on the summary tables, whose values are
    centred. The default look is this report's own (navy headers, striped rows)."""

    def __init__(self, wb, look: str = "default"):
        accounts = look == "accounts"
        font, size = ("Calibri", 11) if accounts else ("Segoe UI", 10)
        border_color = "#000000" if accounts else _XW_BORDER

        def fmt(font=font, **props):
            return wb.add_format({"font_name": font, "font_size": size, "border": 1,
                                  "border_color": border_color, "valign": "vcenter", **props})

        if accounts:
            detail_header = {"bold": True, "font_color": "#000000", "bg_color": "#C2D8ED"}
            pivot_header = {"bold": True, "font_color": "#000000", "bg_color": "#F4B8C8"}
        else:
            detail_header = pivot_header = {"bold": True, "font_color": "#FFFFFF", "bg_color": "#" + _HDR_BG}
        self.header = fmt(**detail_header, align="center", text_wrap=True)
        self.pivot_header = fmt(**pivot_header, align="center", text_wrap=True)
        self.grand = fmt(**pivot_header)
        self.grand_text = fmt(**pivot_header, align="center" if accounts else "left", **({} if accounts else {"indent": 1}))
        self.grand_int = fmt(**pivot_header, align="center" if accounts else "right", num_format=_FMT_INT)
        self.grand_dec = fmt(**pivot_header, align="center" if accounts else "right", num_format=_FMT_DEC)
        self.note = wb.add_format({"font_name": font, "font_size": 9, "italic": True,
                                   "font_color": "#808080"})

        def striped(font=font, **props):    # [odd row, even row]; the accounts look has no banding
            fills = ("FFFFFF", "FFFFFF") if accounts else (_ROW_ODD, _ROW_EVEN)
            return [fmt(font, bg_color="#" + fill, **props) for fill in fills]

        mono = font if accounts else "Consolas"
        self.id_int = striped(font, align="center" if accounts else "right", num_format="0")
        self.num_int = striped(mono, align="right", num_format=_FMT_INT)
        self.num_dec = striped(mono, align="right", num_format=_FMT_DEC)
        self.text = striped(align="left", **({} if accounts else {"indent": 1}))
        self.date = striped(align="center" if accounts else "left", num_format="DD-MMM-YYYY",
                            **({} if accounts else {"indent": 1}))
        # the summary tables: centred values in the accounts look, as the detail lists otherwise
        if accounts:
            self.pivot_text = striped(align="center")
            self.pivot_int = striped(mono, align="center", num_format=_FMT_INT)
            self.pivot_dec = striped(mono, align="center", num_format=_FMT_DEC)
        else:
            self.pivot_text, self.pivot_int, self.pivot_dec = self.text, self.num_int, self.num_dec


def _width(chars: float) -> float:
    return chars - 0.71   # xlsxwriter adds 0.71 of padding to every column width


_WIDTH_SAMPLE_ROWS = 200


def _display_length(val, numeric: bool, is_days: bool) -> int:
    """Characters a value takes on screen - enough to size its column."""
    if _is_blank(val):
        return 1
    if isinstance(val, _dt.datetime):
        return 11   # 01-Jan-2026
    if numeric:
        try:
            return len(f"{int(val):,}") if is_days else len(f"{float(val):,.2f}")
        except (TypeError, ValueError):
            return len(str(val))
    return len(str(val))


def _write_detail_sheet(wb, fmts: _Formats, title: str, df: pd.DataFrame, tab_color: str,
                        log_q=None, progress_cb=None, base: float = 0.0, span: float = 0.3):
    """Write a full-detail sheet (Ageing / Untagged Detailed Ageing) - every
    original column plus Location. Returns the sheet's row writer, which the
    workbook has to be closed with (fast_xlsx.close_workbook)."""
    ws = wb.add_worksheet(title)
    ws.set_tab_color("#" + tab_color)
    ws.hide_gridlines(2)

    cols = list(df.columns)
    n_cols = len(cols)
    n_rows = len(df)
    report_row = row_progress_reporter(progress_cb, base=base, span=span, total_rows=n_rows)

    numeric_cols = [_is_numeric_col(c) for c in cols]
    days_os_idx  = cols.index(_DAYS_OS_COL) if _DAYS_OS_COL in cols else -1
    whole_number_cols = {i for i, c in enumerate(cols) if str(c).strip() in _WHOLE_NUMBER_COLS}

    # Widths come from the header and the first 200 rows.
    col_max_len = [len(str(col_name).strip()) for col_name in cols]
    for sample in df.head(_WIDTH_SAMPLE_ROWS).itertuples(index=False, name=None):
        for ci, val in enumerate(sample):
            length = _display_length(val, numeric_cols[ci], ci == days_os_idx)
            if length > col_max_len[ci]:
                col_max_len[ci] = length
    for ci in range(n_cols):
        ws.set_column(ci, ci, _width(min(max(col_max_len[ci] + 3, 10), 45)))
    ws.freeze_panes(1, 0)
    ws.set_row(0, 32)
    for ci, col_name in enumerate(cols):
        ws.write_string(0, ci, str(col_name).strip(), fmts.header)

    num_int, num_dec, text, date, id_int = fmts.num_int, fmts.num_dec, fmts.text, fmts.date, fmts.id_int
    # the rows are written by fast_xlsx (the same cells and XML as xlsxwriter's own writing, much quicker)
    sheet = fast_xlsx.new_sheet(ws)
    write_datetime, write_number, write_string, begin_row, end_row = (
        sheet.date, sheet.number, sheet.text, sheet.begin_row, sheet.end_row)
    for ri, row_vals in enumerate(df.itertuples(index=False, name=None), 1):
        parity = 1 if (ri + 1) % 2 == 0 else 0     # stripe by the sheet row, as before
        begin_row(ri)
        for ci, val in enumerate(row_vals):
            blank = _is_blank(val)
            if not blank and isinstance(val, _dt.datetime):
                # a date is never a number, whatever its column is called
                write_datetime(ci, val, date[parity])
            elif ci in whole_number_cols and _whole_number(val) is not None:
                write_number(ci, _whole_number(val), id_int[parity])
            elif numeric_cols[ci]:
                is_days = ci == days_os_idx
                cell_fmt = (num_int if is_days else num_dec)[parity]
                if blank:
                    write_string(ci, _DASH, cell_fmt)
                    continue
                try:
                    number = int(val) if is_days else float(val)
                    if number != number or number in (float("inf"), float("-inf")):
                        raise ValueError
                    write_number(ci, number, cell_fmt)
                except (TypeError, ValueError, OverflowError):
                    write_string(ci, str(val), cell_fmt)
            else:
                write_string(ci, _DASH if blank else str(val), text[parity])
        end_row()
        report_row(ri)

    if n_rows:
        ws.autofilter(0, 0, n_rows, n_cols - 1)
    return sheet


def _summary_sources(sheet_name: str, detail: pd.DataFrame, amount_col: str, locations) -> tuple | None:
    """The detail sheet's columns a summary adds up: (ranges by summary column, the location range, exact).
    None when the sheet lacks them, so the summary is written as figures."""
    def column(index):
        return column_ref(sheet_name, index + 1, 2, len(detail) + 1)

    names = list(detail.columns)
    outstanding = _find_col(detail.columns, _ACCOUNTED_OUTSTANDING_TOKENS)
    if outstanding is None or LOCATION_COL not in names:
        return None
    ranges = {amount_col: column(names.index(outstanding))}
    ranges.update({bucket: column(names.index(bucket)) for bucket in BUCKET_COLS if bucket in names})
    # COUNTIFS and SUMIFS ignore capitals: two locations that differ only in those need the exact comparison
    return ranges, column(names.index(LOCATION_COL)), mixed_case(locations)


def _write_pivot_sheet(wb, fmts: _Formats, title: str, df: pd.DataFrame, tab_color: str,
                       location_col_header: str, amount_col: str, above_30_formula,
                       footnote: str | None = None, source: tuple | None = None, divisor: int = 1) -> None:
    """Write a Location-wise pivot sheet (Below 1k Summary / Untagged
    Summary) with a live-SUBTOTAL Grand Total row.

    `footnote`, if given, is written a couple of rows below the Grand
    Total row (e.g. a "values are in Lakhs" note) - the values themselves
    are expected to already be in whatever unit the footnote describes;
    this only writes the note text.

    above_30_formula(amount_ref, bucket_refs) -> the Excel formula string
    for that sheet's own "Above 30 Days" column, built from cell refs so it
    (and the Grand Total row's own copy of it) recalculates live in Excel.
    Each formula is also written with its current value (Total minus the
    first two buckets, which is what both sheets' formula computes), so a
    reader that does not recalculate still shows the numbers.

    ``source`` is (sheet name, rows) of the detail sheet in the same workbook:
    the counts and amounts are then COUNTIFS / SUMIFS over it (amounts divided
    by ``divisor``). Without it (the small workbook the mail tables are read
    from) they are written as figures.
    """
    ws = wb.add_worksheet(title)
    ws.set_tab_color("#" + tab_color)
    ws.hide_gridlines(2)

    cols = [LOCATION_COL, "Account Incharges", COUNT_COL, amount_col, *BUCKET_COLS, "Above 30 Days"]
    header_labels = {LOCATION_COL: location_col_header}
    n_cols = len(cols)
    n_rows = len(df)

    ws.set_column(0, 0, _width(26))
    ws.set_column(1, 1, _width(18))
    ws.set_column(2, n_cols - 1, _width(15))
    ws.freeze_panes(1, 0)
    ws.set_row(0, 32)
    for ci, col_name in enumerate(cols):
        ws.write_string(0, ci, header_labels.get(col_name, col_name.strip()), fmts.pivot_header)

    sources = None
    if source and len(source[1]) and n_rows:
        sources = _summary_sources(source[0], source[1], amount_col, df[LOCATION_COL].dropna())

    amount_col_idx = cols.index(amount_col) + 1          # 1-based column numbers
    bucket_first_idx = amount_col_idx + 1
    bucket_last_idx = bucket_first_idx + len(BUCKET_COLS) - 1

    # Plain positional tuples (name=None) rather than itertuples' namedtuple
    # form - several of these column names ("Account Incharges", "Above 30
    # Days") aren't valid Python identifiers.
    data_cols = [LOCATION_COL, "Account Incharges", COUNT_COL, amount_col, *BUCKET_COLS]
    amount_pos = 3                                        # position of the amount in data_cols
    column_sums = [0.0] * len(data_cols)
    for ri, row_vals in enumerate(df[data_cols].itertuples(index=False, name=None), 2):
        parity = 1 if ri % 2 == 0 else 0
        row_numbers = [0.0] * len(data_cols)
        location = _DASH if _is_blank(row_vals[0]) else str(row_vals[0])      # as the detail sheet writes it
        for pos, (col_name, val) in enumerate(zip(data_cols, row_vals)):
            if col_name in (LOCATION_COL, "Account Incharges"):
                ws.write_string(ri - 1, pos, _DASH if _is_blank(val) else str(val), fmts.pivot_text[parity])
                continue
            is_count = col_name == COUNT_COL
            cell_fmt = (fmts.pivot_int if is_count else fmts.pivot_dec)[parity]
            if _is_blank(val):
                ws.write_string(ri - 1, pos, _DASH, cell_fmt)
            else:
                number = int(val) if is_count else _snap_to_zero(float(val))
                if sources and (is_count or col_name in sources[0]):
                    ranges, places, exact = sources
                    if is_count:
                        formula = count_ifs([(places, location)], exact)
                    else:
                        formula = sum_ifs(ranges[col_name], [(places, location)], exact)[1:]
                        if divisor != 1:
                            formula += f"/{divisor}"
                        # to the paisa; an amount too small to show is a true zero, as before
                        places_kept = 2 if divisor == 1 or (number == 0 and float(val) != 0) else 7
                        formula = f"=ROUND({formula},{places_kept})"
                    ws.write_formula(ri - 1, pos, formula, cell_fmt, number)
                else:
                    ws.write_number(ri - 1, pos, number, cell_fmt)
                row_numbers[pos] = float(number)
                column_sums[pos] += number

        amount_ref = f"{get_column_letter(amount_col_idx)}{ri}"
        bucket_refs = [f"{get_column_letter(i)}{ri}" for i in range(bucket_first_idx, bucket_last_idx + 1)]
        above_value = round(row_numbers[amount_pos] - row_numbers[amount_pos + 1] - row_numbers[amount_pos + 2], 2)
        ws.write_formula(ri - 1, n_cols - 1, above_30_formula(amount_ref, bucket_refs),
                         fmts.pivot_dec[parity], above_value)

    grand_row = n_rows + 2                                # 1-based sheet row
    ws.set_row(grand_row - 1, 22)
    ws.write_string(grand_row - 1, 0, "Grand Total", fmts.grand_text)
    ws.write_blank(grand_row - 1, 1, None, fmts.grand)
    for pos in range(2, n_cols - 1):  # count + amount + bucket cols (excludes Above 30 Days)
        grand_fmt = fmts.grand_int if cols[pos] == COUNT_COL else fmts.grand_dec
        if n_rows:
            letter = get_column_letter(pos + 1)
            ws.write_formula(grand_row - 1, pos, f"=SUBTOTAL(9,{letter}2:{letter}{n_rows + 1})",
                             grand_fmt, column_sums[pos])
        else:
            ws.write_number(grand_row - 1, pos, 0, grand_fmt)
    grand_above = round(column_sums[amount_pos] - column_sums[amount_pos + 1] - column_sums[amount_pos + 2], 2)
    grand_bucket_refs = [f"{get_column_letter(i)}{grand_row}" for i in range(bucket_first_idx, bucket_last_idx + 1)]
    ws.write_formula(grand_row - 1, n_cols - 1,
                     above_30_formula(f"{get_column_letter(amount_col_idx)}{grand_row}", grand_bucket_refs),
                     fmts.grand_dec, grand_above)

    if footnote:   # one blank row below the Grand Total
        ws.write_string(grand_row + 1, 0, footnote, fmts.note)

    if n_rows:
        ws.autofilter(0, 0, n_rows, n_cols - 1)


LAKHS_NOTE = "All amounts in Lakhs (÷ 1,00,000)"


# Both summaries' "Above 30 Days" is Total minus the first two bucket columns
# (0-15 + 16-30 Days = 0-30 days), so both use the same formula. Rounded so
# float noise never turns a true zero into a visible 0.00.
def _above_30_formula(amount_ref, bucket_refs) -> str:
    return f"=ROUND({amount_ref}-{bucket_refs[0]}-{bucket_refs[1]},2)"


def _untagged_summary_sheet(wb, fmts: _Formats, df: pd.DataFrame, footnote: bool = True,
                            detail: pd.DataFrame | None = None) -> None:
    _write_pivot_sheet(
        wb, fmts, "Untagged Summary", df, "6A1B9A",
        location_col_header="Location Name", amount_col="Accounted Outstanding",
        above_30_formula=_above_30_formula,
        footnote=LAKHS_NOTE if footnote else None,
        source=None if detail is None else ("Untagged Ageing", detail), divisor=_LAKH,
    )


def _below_1k_summary_sheet(wb, fmts: _Formats, df: pd.DataFrame, detail: pd.DataFrame | None = None) -> None:
    _write_pivot_sheet(
        wb, fmts, "Below 1k Summary", df, "00897B",
        location_col_header="Location Name", amount_col="Total O/S",
        above_30_formula=_above_30_formula,
        source=None if detail is None else ("Below 1k Ageing", detail),
    )


def write_summary_workbook(df_untagged_summary: pd.DataFrame, df_below_1k_summary: pd.DataFrame,
                           output_path: str | Path, look: str = "default") -> None:
    """A small workbook holding only the two summary sheets, formatted exactly
    as in the report - the source of the tables shown in the automatic mail."""
    wb = xlsxwriter.Workbook(str(output_path), {"constant_memory": True})
    fmts = _Formats(wb, look)
    # the mail states the unit once in its text, so the table carries no footnote
    _untagged_summary_sheet(wb, fmts, df_untagged_summary, footnote=False)
    _below_1k_summary_sheet(wb, fmts, df_below_1k_summary)
    wb.close()
    autofit_xlsx(output_path)


def write_report(
    df_ageing: pd.DataFrame,
    df_untagged_summary: pd.DataFrame,
    df_untagged_ageing: pd.DataFrame,
    df_below_1k_summary: pd.DataFrame,
    df_below_1k_ageing: pd.DataFrame,
    output_path: str | Path,
    as_on_date: _dt.date,
    log_q=None,
    progress_cb=None,
    include_full_ageing: bool = True,
    only_full_ageing: bool = False,
    look: str = "default",
) -> None:
    """Write the 5-sheet workbook, in the required order:
    Untagged Summary, Untagged Ageing, Below 1k Summary, Below 1k
    Ageing, Ageing. For an email too big for one attachment the same data is
    written in pieces, nothing left out: ``include_full_ageing=False`` writes
    the four other sheets, and ``only_full_ageing=True`` writes just the
    Ageing sheet (pass a slice of its rows to split it further).

    Built with xlsxwriter in constant-memory mode: every sheet is streamed
    row by row, which is what makes this practical at 200k+ rows.
    "Ageing" is written last since it's by far the largest sheet - most of
    the write-phase progress span belongs to it."""
    output_path = Path(output_path)
    wb = xlsxwriter.Workbook(str(output_path), {"constant_memory": True})
    fmts = _Formats(wb, look)

    sheets = []                      # the detail sheets' row writers, closed with the workbook
    if not only_full_ageing:
        if progress_cb:
            progress_cb(0.55, "Writing Untagged Summary...")
        _untagged_summary_sheet(wb, fmts, df_untagged_summary, detail=df_untagged_ageing)

        if progress_cb:
            progress_cb(0.60, "Writing Untagged Ageing...")
        sheets.append(_write_detail_sheet(
            wb, fmts, "Untagged Ageing", df_untagged_ageing, "37474F",
            log_q=log_q, progress_cb=progress_cb, base=0.60, span=0.03,
        ))

        if progress_cb:
            progress_cb(0.65, "Writing Below 1k Summary...")
        _below_1k_summary_sheet(wb, fmts, df_below_1k_summary, detail=df_below_1k_ageing)

        if progress_cb:
            progress_cb(0.68, "Writing Below 1k Ageing...")
        sheets.append(_write_detail_sheet(
            wb, fmts, "Below 1k Ageing", df_below_1k_ageing, "C0CA33",
            log_q=log_q, progress_cb=progress_cb, base=0.68, span=0.05,
        ))

    if include_full_ageing or only_full_ageing:
        if progress_cb:
            progress_cb(0.73, "Writing Ageing (full detail)...")
        sheets.append(_write_detail_sheet(
            wb, fmts, "Ageing", df_ageing, "1F3864",
            log_q=log_q, progress_cb=progress_cb, base=0.73, span=0.25,
        ))

    fast_xlsx.close_workbook(wb, sheets)
    if log_q:
        log_q.put(("success", f"Saved -> {output_path}"))
    if progress_cb:
        progress_cb(1.0, "Report ready")
