"""An application an administrator switched off is off for everyone: API, automatic mails, portal checks, jobs."""
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import app_switch, jobs
from app.database import Base
from app.models import Application, BackgroundJob, MailSchedule, ScheduledReportMail
from app.permissions import APP_KEYS, require_app_access, seed_applications
from app.routers import admin_routes, auth_routes
from app.services import scheduled_report_mail

ADMIN = SimpleNamespace(role="admin", allowed_apps=None, email="a@x.test", first_name="A", last_name="B",
                        must_change_password=False)
KEY = "rdc-payables"


@compiles(LONGTEXT, "sqlite")
def _longtext(_type, _compiler, **_kw):
    return "TEXT"


class AppSwitchTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(bind=engine, tables=[
            Application.__table__, BackgroundJob.__table__, MailSchedule.__table__, ScheduledReportMail.__table__])
        self.Session = sessionmaker(bind=engine, expire_on_commit=False)
        self.db = self.Session()
        seed_applications(self.db)
        for target in (jobs, scheduled_report_mail):
            patcher = mock.patch.object(target, "SessionLocal", self.Session)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(engine.dispose)
        self.addCleanup(self.db.close)

    def switch(self, active, key=KEY):
        return admin_routes.set_application_active(key, admin_routes.ActiveBody(is_active=active), self.db)

    def job(self, job_id, task, status="queued"):
        now = datetime(2026, 12, 17, 10, 0)
        self.db.add(BackgroundJob(id=job_id, owner_id=1, task_name=task, args_json="[]", kwargs_json="{}",
                                  status=status, progress=0.0, phase="Queued", priority=100, attempts=0,
                                  created_at=now, updated_at=now, is_deleted=False, cancel_requested=False,
                                  cancel_on_disconnect=False))
        self.db.commit()

    def status(self, job_id):
        self.db.expire_all()
        return self.db.get(BackgroundJob, job_id).status

    def test_every_background_task_belongs_to_an_application(self):
        for task in jobs._ALLOWED_TASKS:
            self.assertIn(app_switch.app_of_task(task), APP_KEYS, task)

    def test_applications_start_active(self):
        self.assertEqual(app_switch.inactive_app_keys(self.db), [])
        self.assertTrue(all(row["is_active"] for row in admin_routes.list_apps(self.db)))

    def test_switched_off_app_refuses_even_an_administrator_and_comes_back(self):
        gate = require_app_access(KEY)
        self.assertIs(gate(ADMIN, self.db), ADMIN)
        self.assertFalse(self.switch(False)["is_active"])
        with self.assertRaises(HTTPException) as caught:
            gate(ADMIN, self.db)
        self.assertEqual((caught.exception.status_code, caught.exception.detail), (403, app_switch.OFF_MESSAGE))
        self.assertIs(require_app_access("unaccounted")(ADMIN, self.db), ADMIN)
        self.assertEqual(auth_routes._me_dict(ADMIN, self.db)["inactive_apps"], [KEY])
        self.switch(True)
        self.assertIs(gate(ADMIN, self.db), ADMIN)
        self.assertEqual(auth_routes._me_dict(ADMIN, self.db)["inactive_apps"], [])

    def test_switching_off_cancels_only_that_apps_waiting_jobs(self):
        mine = "app.services.rdc_payables.auto_mail:run_auto_mail_job"
        self.job("waiting", mine)
        self.job("running", mine, status="running")
        self.job("other", "app.services.unaccounted.auto_mail:run_auto_mail_job")
        self.switch(False)
        self.assertEqual([self.status(j) for j in ("waiting", "running", "other")],
                         ["cancelled", "running", "queued"])

    def test_no_job_of_a_switched_off_app_is_started(self):
        self.switch(False)
        self.job("late", "app.routers.rdc_payables:_job_erp_fetch")      # queued after the switch
        with mock.patch.object(jobs, "_cancel_expired_queued_jobs"), mock.patch.object(jobs, "_recover_stale_jobs"):
            self.assertIsNone(jobs._claim_next_job_once("worker-test"))
        self.assertEqual(self.status("late"), "cancelled")

    def test_automatic_mail_is_not_started_and_missed_slots_are_not_sent_later(self):
        self.db.add(MailSchedule(app_key=KEY, name="Daily", enabled=True, send_days="0,1,2,3,4,5,6",
                                 send_time="09:00", send_times="09:00",
                                 subject_template="s", intro_template="i"))
        self.db.commit()
        self.switch(False)
        noon = datetime(2026, 12, 17, 12, 0)
        with mock.patch.object(scheduled_report_mail, "now_ist", return_value=noon), \
                mock.patch.object(jobs, "submit_job") as submit:
            self.assertEqual(scheduled_report_mail.enqueue_due_checks(), [])
            self.switch(True)
            self.assertEqual(scheduled_report_mail.enqueue_due_checks(), [])
            submit.assert_not_called()
        row = self.db.query(MailSchedule).one()
        self.db.refresh(row)
        self.assertEqual(row.last_attempt_slot, "2026-12-17 09:00")

    def test_unknown_application(self):
        with self.assertRaises(HTTPException) as caught:
            self.switch(False, key="nope")
        self.assertEqual(caught.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
