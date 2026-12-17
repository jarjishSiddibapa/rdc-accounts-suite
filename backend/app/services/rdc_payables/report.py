"""What the page's report and the scheduled mail share, so the two can never differ: the cut-off month, the file
name and which values have no mapping.

The cut-off month is always the month before the one the report is run in, and the file name always follows from it
and the day of the run. Neither can be chosen.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

FILENAME_PREFIX = "Loans and Advance, IOCL, TDS, Other"


def last_month(today: date) -> tuple[int, int]:
    """``(year, month)`` of the month before ``today``'s: the report's cut-off month."""
    before = today.replace(day=1) - timedelta(days=1)
    return before.year, before.month


def month_label(year: int, month: int) -> str:
    return datetime(year, month, 1).strftime("%b-%y")


def filename(cutoff_year: int, cutoff_month: int, day: date) -> str:
    return f"{FILENAME_PREFIX} till {month_label(cutoff_year, cutoff_month)} as on {day:%d.%m.%Y}.xlsx"


def missing_mappings(df) -> tuple[list, list]:
    """``(vendor sites with no Region, Regions with no Accounts Incharge)`` among the report's rows."""
    sites: list = []
    if "Region" in df.columns and "Vendor Site Code" in df.columns:
        unmapped = df[df["Region"] == ""]
        if not unmapped.empty:
            sites = unmapped["Vendor Site Code"].dropna().unique().tolist()
    # a row that has a Region but no Accounts Incharge for it would go out with a blank incharge
    regions: list = []
    if "Region" in df.columns and "Accounts Incharge" in df.columns:
        region = df["Region"].fillna("").astype(str).str.strip()
        incharge = df["Accounts Incharge"].fillna("").astype(str).str.strip()
        regions = sorted(region[(region != "") & (incharge == "")].unique().tolist())
    return sites, regions
