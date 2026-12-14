"""The three reports of one mail - Unaccounted Transactions, Pending MRN, Uninvoiced Expense PO - built from their
export files. The page's manual mail and the automatic mail both use this, so they cannot differ."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.services.unaccounted import cutoff as cutoff_month
from app.services.unaccounted import excel_writers, processing
from app.services.unaccounted.constants import MRN_SITE_COL, PO_SITE_COL


@dataclass
class Built:
    ua_out: str | None = None
    mrn_out: str | None = None
    po_out: str | None = None
    unmapped: dict[str, list] = field(default_factory=dict)       # report key -> supplier sites with no location
    no_incharge: dict[str, list] = field(default_factory=dict)    # report key -> locations with no incharge

    @property
    def paths(self) -> dict[str, str | None]:
        return {"unaccounted": self.ua_out, "mrn": self.mrn_out, "po": self.po_out}


def locations_without_incharge(*frames) -> list:
    """Locations that rows carry (from the supplier's ERP region or the site mapping) but that have no Accounts
    Incharge on file. The report would otherwise go out with a blank Accounts Incharge for them, so the user is
    asked to assign one - the same way an unmapped supplier site is asked for."""
    found = set()
    for frame in frames:
        if frame is None or frame.empty or "Location" not in frame.columns or "Accounts Incharge" not in frame.columns:
            continue
        loc = frame["Location"].fillna("").astype(str).str.strip()
        inc = frame["Accounts Incharge"].fillna("").astype(str).str.strip()
        found.update(loc[(loc != "") & (inc == "")].unique().tolist())
    return sorted(found, key=str.lower)


def drop_after_cutoff(df, cutoff: str | None):
    """The Unaccounted rows of periods up to the cut-off month."""
    if not cutoff or "__month__" not in df.columns:
        return df
    late = df["__month__"].map(lambda value: cutoff_month.is_after(value, cutoff))
    return df[~late].reset_index(drop=True) if late.any() else df


def _require_rows(df, report: str, cutoff: str | None) -> None:
    if len(df) == 0 and cutoff:
        raise ValueError(f"{report} has nothing up to {cutoff_month.label(cutoff)}, the cut-off month.")


def build_reports(*, output_dir: Path, safe_date: str, log_q, supplier_regions: dict | None,
                  ua_paths: list | None = None, mrn_path: str | None = None, po_path: str | None = None,
                  exclude_periods: set | None = None, exclude_months: set | None = None,
                  keywords: list | None = None, fuzzy_threshold: float = 0.82,
                  month_ua: str = "Report", month_mrn: str = "Report", month_po: str = "Report",
                  cutoff: str | None = None) -> Built:
    """Write a workbook into ``output_dir`` for every report that has a file. ``cutoff`` ("YYYY-MM") leaves out the
    periods / months after it."""
    built = Built()

    def note(key: str, unmapped: list, missing: list) -> None:
        if unmapped:
            built.unmapped[key] = unmapped
        if missing:
            built.no_incharge[key] = missing

    if ua_paths:
        df, *_ = processing.process_report_multi(ua_paths, log_q, supplier_regions)
        df = drop_after_cutoff(df, cutoff)
        _require_rows(df, "Unaccounted Transactions", cutoff)
        note("unaccounted",
             sorted(df[df["Location"].astype(str).str.strip() == ""]["Supplier Site"].map(str).unique().tolist()),
             locations_without_incharge(df))
        built.ua_out = str(output_dir / f"Unaccounted {month_ua} as on {safe_date}.xlsx")
        excel_writers.write_formatted_excel(df, built.ua_out)

    if mrn_path:
        excluded = set(exclude_periods or ())
        if cutoff:
            excluded |= cutoff_month.after(processing.detect_mrn_periods(mrn_path), cutoff)
        df, *_ = processing.process_mrn_report(mrn_path, excluded, log_q, supplier_regions)
        _require_rows(df, "Pending MRN", cutoff)
        note("mrn",
             sorted(df[df["Location"].astype(str).str.strip() == ""][MRN_SITE_COL].map(str).unique().tolist()),
             locations_without_incharge(df))
        built.mrn_out = str(output_dir / f"Pending MRN till {month_mrn} as on {safe_date}.xlsx")
        excel_writers.write_formatted_mrn_excel(df, built.mrn_out)

    if po_path:
        excluded = set(exclude_months or ())
        if cutoff:
            excluded |= cutoff_month.after(processing.detect_po_periods(po_path), cutoff)
        main_df, moved_df, unmapped_df, *_ = processing.process_po_report(
            po_path, excluded, keywords, log_q, fuzzy_threshold, supplier_regions
        )
        _require_rows(main_df, "Uninvoiced Expense PO", cutoff)
        note("po",
             sorted(unmapped_df[PO_SITE_COL].map(str).unique().tolist())
             if PO_SITE_COL in unmapped_df.columns else [],
             locations_without_incharge(main_df, moved_df))
        built.po_out = str(output_dir / f"Uninvoiced Expense Report till {month_po} as on {safe_date}.xlsx")
        excel_writers.write_formatted_po_excel(main_df, moved_df, unmapped_df, built.po_out)
    return built
