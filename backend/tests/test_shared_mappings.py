"""The AR applications share one set of mappings and the AP applications share another."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.services import shared_mappings
from app.services.debtors_mailer import mapping_store as mailer
from app.services.debtors_mailer import models as ar
from app.services.rdc_payables import mapping_store as payables
from app.services.rdc_payables.models import RegionInchargeMap, VendorSiteMapping
from app.services.unaccounted import mappings as unaccounted
from app.services.unaccounted import processing
from app.services.unaccounted.models import CreatorMapping, LocationIncharge, SiteOverride
from app.services.unapplied_receipts import mapping_store as unapplied
from app.services.unapplied_receipts import models as old_unapplied
from app.services.untagged_invoices import mapping_store as untagged
from app.services.untagged_invoices import models as old_untagged

MODELS = [ar.LocationMap, ar.AccountsInchargeMap, old_untagged.LocationMap, old_untagged.AccountsInchargeMap,
          old_unapplied.SupplierSiteMap, old_unapplied.AccountsInchargeMap, VendorSiteMapping, RegionInchargeMap,
          SiteOverride, LocationIncharge, CreatorMapping]


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[model.__table__ for model in MODELS])
    with sessionmaker(bind=engine, expire_on_commit=False)() as session:
        yield session
    engine.dispose()


def _payables_sites(db):
    rows = db.query(VendorSiteMapping).filter(VendorSiteMapping.is_deleted == False).all()  # noqa: E712
    return {row.vendor_site_code: row.region for row in rows}


def test_an_ar_mapping_saved_in_one_application_counts_in_all_three(db):
    mailer.upsert_location(db, "Corporate Office Mumbai", "Head Office")
    untagged.upsert_accounts_incharge(db, "Head Office", "Test Incharge")
    unapplied.upsert_supplier_site(db, "new plant", "Pune")

    for location_map in (mailer.load_all(db)[0], untagged.load_all(db)[0], unapplied.load_all(db)[1]):
        assert location_map["CORPORATE OFFICE MUMBAI"] == "Head Office"
        assert location_map["NEW PLANT"] == "Pune"
    for incharge_map in (mailer.load_all(db)[1], untagged.load_all(db)[1], unapplied.load_all(db)[0]):
        assert incharge_map["Head Office"] == "Test Incharge"

    assert unapplied.delete_supplier_site(db, "New Plant")
    assert "NEW PLANT" not in mailer.load_all(db)[0]


def test_an_ap_mapping_saved_in_one_application_counts_in_both(db):
    unaccounted._upsert_site_override("New-Site", "PUNE", "Old Name", db)
    payables.upsert_region_incharge(db, "PUNE", "Test Incharge")
    assert _payables_sites(db)["New-Site"] == "PUNE"
    assert unaccounted._load_location_incharge(db) == {"PUNE": "Test Incharge"}

    payables.upsert_vendor_site_code(db, "Another-Site", "GOA", "")
    sites = processing._effective_sites(unaccounted._load_custom_mappings(db)[0])
    assert sites["NEW-SITE"][0] == "PUNE" and sites["ANOTHER-SITE"][0] == "GOA"


def test_a_site_removed_from_the_shared_list_is_not_brought_back_by_the_built_in_one(db):
    name = next(iter(processing.SITE_MAPPING))
    shared_mappings.join_old_copies(db)
    assert name.strip().upper() in processing._effective_sites(unaccounted._load_custom_mappings(db)[0])

    assert payables.delete_vendor_site_code(db, name)
    assert name.strip().upper() not in processing._effective_sites(unaccounted._load_custom_mappings(db)[0])
    shared_mappings.join_old_copies(db)
    assert name not in _payables_sites(db)


def test_joining_adds_only_what_the_shared_lists_never_held(db):
    db.add_all([
        ar.LocationMap(location_name="PLANT A", location="Pune"),
        ar.LocationMap(location_name="PLANT GONE", location="Goa", is_deleted=True),
        ar.AccountsInchargeMap(location="Mangalore", accounts_incharge="Kept Name"),
        old_untagged.LocationMap(location_name="PLANT GONE", location="Goa"),
        old_untagged.LocationMap(location_name="PLANT ONLY UNTAGGED", location="Goa"),
        old_unapplied.SupplierSiteMap(supplier_site="Plant A", location="Delhi"),
        old_unapplied.AccountsInchargeMap(location="Mangalore", accounts_incharge="Other Name"),
        VendorSiteMapping(vendor_site_code="Site-A", region="BHOPAL"),
        SiteOverride(supplier_site="SITE-A", location="MADHYA PRADESH"),
        SiteOverride(supplier_site="Site-Only-Unaccounted", location="GOA", accounts_incharge="Someone"),
        LocationIncharge(location="GOA", accounts_incharge="Goa Incharge"),
    ])
    db.commit()

    assert shared_mappings.join_old_copies(db) > 0
    location_map, incharge_map = mailer.load_all(db)
    assert location_map == {"PLANT A": "Pune", "PLANT ONLY UNTAGGED": "Goa"}
    assert incharge_map["Mangalore"] == "Kept Name"
    sites = _payables_sites(db)
    assert sites["Site-A"] == "BHOPAL" and "SITE-A" not in sites
    assert sites["Site-Only-Unaccounted"] == "GOA"
    assert unaccounted._load_location_incharge(db)["GOA"] == "Goa Incharge"
    assert shared_mappings.join_old_copies(db) == 0


def test_a_brand_new_database_gets_the_defaults_in_the_erp_region_names(db):
    location_map, incharge_map = untagged.load_all(db)
    assert location_map["KHALAPUR"] == "Mumbai" and incharge_map["Mumbai"] == "Haresh"
