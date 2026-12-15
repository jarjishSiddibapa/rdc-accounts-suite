"""The Untagged Invoices report's mappings are the AR applications' shared set: a mapping entered here counts in the
Debtors Reports Auto Mailer and the Unapplied Receipts report too (see app.services.shared_mappings).

location_map  : { raw_location_name_upper: location }
incharge_map  : { location: accounts_incharge }
"""

from app.services.debtors_mailer.mapping_store import (  # noqa: F401
    delete_accounts_incharge,
    delete_location,
    load_all,
    upsert_accounts_incharge,
    upsert_location,
)
