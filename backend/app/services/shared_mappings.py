"""One set of mappings for the AR applications, and one for the AP applications.

AR (Debtors Reports Auto Mailer, Untagged Invoices, Unapplied Receipts): Location Name -> Location and
Location -> Accounts Incharge, kept in the debtors_mailer_* tables.

AP (RDC Payables; Unaccounted, Pending MRN and PO): Supplier Site -> Location in rdc_vendor_site_mapping and
Location -> Accounts Incharge in rdc_region_incharge_map.

Until then each application edited a copy of its own. ``join_old_copies`` brings into the shared tables whatever
only those old copies hold. It runs at every start up and only ever adds a key the shared table has never held, so
nothing saved or removed in a shared list is undone. Where a copy gives a different value for the same key the
shared table's value stays, and it is written to the log. The old tables are left as they were.
"""

import logging

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.services.customer_region import migrate_mappings_to_erp_regions

logger = logging.getLogger(__name__)


def _active(db: Session, model, key: str, value: str) -> list[tuple[str, str]]:
    return [(getattr(row, key), getattr(row, value) or "")
            for row in db.query(model).filter(model.is_deleted == False).all()]  # noqa: E712


class _Shared:
    """One shared table while old copies are added to it: keys are compared without regard to capitals."""

    def __init__(self, db: Session, model, key: str, value: str):
        self.db, self.model, self.key, self.value = db, model, key, value
        self.held = {getattr(row, key).strip().upper(): row for row in db.query(model).all()}
        self.added = 0
        self.differing: list[str] = []

    def take(self, name: str, value: str, source: str, **more) -> None:
        name = name.strip()
        if not name:
            return
        row = self.held.get(name.upper())
        if row is None:
            row = self.model(**{self.key: name, self.value: value}, is_deleted=False, **more)
            self.db.add(row)
            self.held[name.upper()] = row
            self.added += 1
        elif not row.is_deleted and (getattr(row, self.value) or "").strip().upper() != value.strip().upper():
            self.differing.append(f"{name}: kept {getattr(row, self.value)!r}, {source} had {value!r}")


def _join_ar(db: Session) -> list[_Shared]:
    from app.services.debtors_mailer import models as shared
    from app.services.unapplied_receipts import models as unapplied
    from app.services.unapplied_receipts.mapping_store import ACCOUNT_INCHARGE_MAP, LOCATION_MAP
    from app.services.untagged_invoices import models as untagged

    copies = (("Untagged Invoices", untagged.LocationMap, "location_name", untagged.AccountsInchargeMap),
              ("Unapplied Receipts", unapplied.SupplierSiteMap, "supplier_site", unapplied.AccountsInchargeMap))
    # an old copy may still hold the names from before the ERP's region names
    for _, location_model, _, incharge_model in copies:
        migrate_mappings_to_erp_regions(db, location_model, incharge_model)

    locations = _Shared(db, shared.LocationMap, "location_name", "location")
    incharges = _Shared(db, shared.AccountsInchargeMap, "location", "accounts_incharge")
    for source, location_model, key, incharge_model in copies:
        for name, location in _active(db, location_model, key, "location"):
            locations.take(name.upper(), location, source)
        for location, incharge in _active(db, incharge_model, "location", "accounts_incharge"):
            incharges.take(location, incharge, source)

    if not locations.held:  # a brand-new database: the defaults the desktop tool shipped with
        for name, location in LOCATION_MAP.items():
            locations.take(name, location, "defaults")
        for location, incharge in ACCOUNT_INCHARGE_MAP.items():
            incharges.take(location, incharge, "defaults")
        db.flush()
        migrate_mappings_to_erp_regions(db, shared.LocationMap, shared.AccountsInchargeMap)
    return [locations, incharges]


def _join_ap(db: Session) -> list[_Shared]:
    from app.services.rdc_payables.models import RegionInchargeMap, VendorSiteMapping
    from app.services.unaccounted.models import LocationIncharge, SiteOverride
    from app.services.unaccounted.site_mapping import SITE_MAPPING

    sites = _Shared(db, VendorSiteMapping, "vendor_site_code", "region")
    incharges = _Shared(db, RegionInchargeMap, "region", "accounts_incharge")
    for location, incharge in _active(db, LocationIncharge, "location", "accounts_incharge"):
        incharges.take(location, incharge, "Unaccounted")
    # Unaccounted's list: what was built into it, overlaid with what was saved in the application
    saved = {row.supplier_site.strip().upper(): (row.supplier_site, row.location or "", row.accounts_incharge or "")
             for row in db.query(SiteOverride).filter(SiteOverride.is_deleted == False).all()}  # noqa: E712
    built_in = {name.strip().upper(): (name, *pair) for name, pair in SITE_MAPPING.items()}
    for name, location, incharge in {**built_in, **saved}.values():
        sites.take(name, location, "Unaccounted", accounts_incharge=incharge)
    return [sites, incharges]


def join_old_copies(db: Session) -> int:
    """Add to the shared tables what only the old per-application copies hold; the number of entries added."""
    try:
        tables = _join_ar(db) + _join_ap(db)
        db.commit()
    except IntegrityError:
        db.rollback()  # another process did it first
        return 0
    added = sum(table.added for table in tables)
    if added:
        logger.info("Shared mappings: added %d entries from the old per-application copies", added)
        for table in tables:
            for line in table.differing:
                logger.warning("Shared mappings (%s): %s", table.model.__tablename__, line)
    return added
