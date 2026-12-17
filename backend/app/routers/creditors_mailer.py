"""Creditors Reports Auto Mailer routes.

One application that mails the creditors reports (Unaccounted Transactions, Pending MRN, Uninvoiced Expense POs,
Loans & Advance, IOCL, TDS and the Payables Ageing) in a single mail; see app.services.creditors_mailer.auto_mail.
It has any number of MAIL SCHEDULES (see app.services.mail_schedules and app.routers.schedule_routes):

  /schedules ...     the schedules, and everything of one schedule.
  /mappings/...      the creditors applications' shared mapping tables (the same ones Unaccounted and Loans &
                     Advance use), so a value found missing can be mapped from here.

Everything is open to anyone granted the application; the mail always goes from the system email.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.database import get_db
from app.models import User
from app.permissions import require_app_access
from app.routers import unaccounted_txn as unaccounted
from app.routers.report_mail_routes import make_report_mail_router
from app.routers.schedule_routes import add_job_routes, make_schedules_router
from app.services.creditors_mailer import auto_mail
from app.services.unaccounted import mappings

APP_KEY = auto_mail.APP_KEY

router = APIRouter(
    prefix=f"/api/tools/{APP_KEY}", tags=[APP_KEY],
    dependencies=[Depends(require_app_access(APP_KEY))],
)

# the Unaccounted application's own mapping endpoints, so both pages read and write the tables the same way
for _path, _method, _endpoint in (
    ("/mappings/site-overrides", "GET", unaccounted.list_site_overrides),
    ("/mappings/site-overrides", "POST", unaccounted.create_site_override),
    ("/mappings/site-overrides/{supplier_site}", "PUT", unaccounted.update_site_override),
    ("/mappings/site-overrides/{supplier_site}", "DELETE", unaccounted.delete_site_override),
    ("/mappings/location-incharge", "GET", unaccounted.list_location_incharge),
    ("/mappings/location-incharge", "POST", unaccounted.create_location_incharge),
    ("/mappings/location-incharge/{location}", "PUT", unaccounted.update_location_incharge),
    ("/mappings/location-incharge/{location}", "DELETE", unaccounted.delete_location_incharge),
    ("/mappings/creator", "GET", unaccounted.list_creator_mappings),
    ("/mappings/creator", "POST", unaccounted.create_creator_mapping),
    ("/mappings/creator/{created_by}", "PUT", unaccounted.update_creator_mapping),
    ("/mappings/creator/{created_by}", "DELETE", unaccounted.delete_creator_mapping),
    ("/mappings/site-overrides/archived", "GET", unaccounted.list_archived_site_overrides),
    ("/mappings/site-overrides/{supplier_site}/restore", "POST", unaccounted.restore_site_override),
    ("/mappings/location-incharge/archived", "GET", unaccounted.list_archived_location_incharge),
    ("/mappings/location-incharge/{location}/restore", "POST", unaccounted.restore_location_incharge),
    ("/mappings/creator/archived", "GET", unaccounted.list_archived_creator_mappings),
    ("/mappings/creator/{created_by}/restore", "POST", unaccounted.restore_creator_mapping),
):
    router.add_api_route(_path, _endpoint, methods=[_method])


# a value found missing while previewing a mail sent by hand is mapped under the warning
@router.get("/mappings/site-location")
def known_locations(db: Session = Depends(get_db)):
    return [{"location": name} for name in mappings._known_locations(db)]


@router.post("/mappings/site-location")
def fix_site(body: unaccounted.SiteFixBody, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return unaccounted.fix_site_mapping(body, user=user, db=db)


add_job_routes(router)
# by hand, without a schedule
router.include_router(make_report_mail_router(APP_KEY, auto_mail.run_preview_job, sender_choice=True))
router.include_router(make_schedules_router(
    APP_KEY, auto_mail.run_preview_job, sender_choice=True,
    add_schedule_routes=unaccounted._add_schedule_mapping_routes))
