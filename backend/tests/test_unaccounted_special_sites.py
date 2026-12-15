"""Locations go by the supplier site mapping; what is saved from the missing-mapping popup sticks.

OFFICE / HOME / TDS TAX Authori rows of the Unaccounted report belong to whoever created them: the creator
decides, and only a row of an unknown creator uses the site mapping (so the popup never asks twice).
"""
import queue

import openpyxl
import pytest

from app.services.unaccounted import mappings, processing as P

SPECIAL = ["HOME", "OFFICE", "TDS TAX Authori"]


@pytest.fixture
def saved(monkeypatch):
    """The saved site (and ``creators``) mappings, held in memory: no test touches a database."""
    sites: dict = {}
    creators: dict = {}
    sites["creators"] = creators
    monkeypatch.setattr(P, "_load_custom_mappings",
                        lambda: ({k: v for k, v in sites.items() if k != "creators"}, dict(creators)))
    monkeypatch.setattr(P, "_load_location_incharge", lambda: {"PUNE": "Test Incharge"})
    monkeypatch.setattr(P, "_upsert_creator_mapping", lambda *args: None)
    monkeypatch.setattr(mappings, "_load_po_excluded", lambda: [])
    return sites


def _book(path, rows):
    wb = openpyxl.Workbook()
    for row in rows:
        wb.active.append(row)
    wb.save(path)
    return str(path)


def _unaccounted(tmp_path, rows):
    head = ["Supplier Name", "Supplier Site", "Invoice Number", "Created By", "Amount"]
    return _book(tmp_path / "ua.xlsx", [["Unaccounted Transactions", "Period Name: Nov-26", None, None, None], head] + [
        ["Test Supplier", site, f"INV-{i}", who, 100] for i, (site, who) in enumerate(rows)])


def _sites_without_location(df, column):
    return sorted(df[df["Location"] == ""][column].astype(str).unique())


def _run_unaccounted(path):
    return P.process_report(path, queue.Queue())[0]


@pytest.mark.parametrize("site", SPECIAL)
def test_the_creator_decides_even_when_the_site_is_mapped(tmp_path, saved, site):
    path = _unaccounted(tmp_path, [(site, "NOBODY"), ("MUMBAI", "CREATOR"), (site, "CREATOR"), (site, "KNOWN")])
    saved[site] = ("PUNE", "")
    saved["creators"]["KNOWN"] = ("NAGPUR", "Makrand")
    df = _run_unaccounted(path)
    assert list(df["Location"]) == ["PUNE", "HEAD OFFICE", "HEAD OFFICE", "NAGPUR"]
    assert df["Accounts Incharge"].iloc[0] == "Test Incharge"
    assert df["Accounts Incharge"].iloc[3] == "Makrand"


def test_the_saved_creator_wins_over_what_the_file_suggests(tmp_path, saved):
    saved["creators"]["CREATOR"] = ("NAGPUR", "Makrand")
    df = _run_unaccounted(_unaccounted(tmp_path, [("MUMBAI", "CREATOR"), ("HOME", "CREATOR")]))
    assert list(df["Location"]) == ["HEAD OFFICE", "NAGPUR"]


def test_other_sites_never_follow_the_creator(tmp_path, saved):
    saved["creators"]["CREATOR"] = ("NAGPUR", "Makrand")
    df = _run_unaccounted(_unaccounted(tmp_path, [("MUMBAI", "CREATOR"), ("ZZ New Site", "CREATOR")]))
    assert list(df["Location"]) == ["HEAD OFFICE", ""]


def test_without_a_saved_mapping_the_creator_decides(tmp_path, saved):
    df = _run_unaccounted(_unaccounted(tmp_path, [("MUMBAI", "CREATOR"), ("HOME", "CREATOR"), ("HOME", "NOBODY")]))
    assert list(df["Location"]) == ["HEAD OFFICE", "HEAD OFFICE", ""]


def test_unaccounted_never_asks_again_once_saved(tmp_path, saved):
    path = _unaccounted(tmp_path, [(site, f"U{i}") for i, site in enumerate(SPECIAL + ["ZZ New Site"])])
    asked = _sites_without_location(_run_unaccounted(path), "Supplier Site")
    assert asked == sorted(SPECIAL + ["ZZ New Site"])
    saved.update({site: ("PUNE", "") for site in asked})
    assert _sites_without_location(_run_unaccounted(path), "Supplier Site") == []


def test_unaccounted_merged_files_use_the_saved_mapping(tmp_path, saved):
    path = _unaccounted(tmp_path, [(site, "NOBODY") for site in SPECIAL])
    saved.update({site: ("PUNE", "") for site in SPECIAL})
    df = P.process_report_multi([path, path], queue.Queue())[0]
    assert list(df["Location"]) == ["PUNE"] * 6


def test_mrn_never_asks_again_once_saved(tmp_path, saved):
    path = _book(tmp_path / "mrn.xlsx", [["ACCOUNTING PERIOD", "SUPPLIER SITE"]] + [["NOV-2026", s] for s in SPECIAL])
    run = lambda: P.process_mrn_report(path, set(), queue.Queue())[0]
    assert _sites_without_location(run(), "SUPPLIER SITE") == SPECIAL
    saved.update({site: ("PUNE", "") for site in SPECIAL})
    assert _sites_without_location(run(), "SUPPLIER SITE") == []


def test_po_never_asks_again_once_saved(tmp_path, saved):
    path = _book(tmp_path / "po.xlsx", [["PO Number", "Organization Name", "Supplier Site"]] + [
        [f"PO-{i}", "Org", s] for i, s in enumerate(SPECIAL)])
    run = lambda: P.process_po_report(path, set(), [], queue.Queue())[2]
    assert sorted(run()["Supplier Site"]) == SPECIAL
    saved.update({site: ("PUNE", "") for site in SPECIAL})
    assert len(run()) == 0
