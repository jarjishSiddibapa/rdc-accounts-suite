"""Dev mode: the admin switch that stops every automatic alert and scheduled mail on one server."""

import datetime as dt
import json
import os
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy import BigInteger, create_engine
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import auth, dev_mode, scheduler, security
from app.database import Base
from app.models import IoclBalanceCheck, IoclBalanceNotification, IoclBalanceSettings
from app.routers import system_admin_routes
from app.services.iocl_balance import monitor as iocl


@compiles(LONGTEXT, "sqlite")
def _longtext_as_text(_type, _compiler, **_kw):
    return "TEXT"


@compiles(BigInteger, "sqlite")
def _bigint_as_integer(_type, _compiler, **_kw):
    # SQLite numbers its rows by itself only for an INTEGER primary key; it is 64-bit anyway.
    return "INTEGER"


class SwitchTests(unittest.TestCase):
    def test_off_until_switched_on_and_remembers_who_did_it(self):
        self.assertEqual(dev_mode.status(), {"on": False, "changed_at": None, "changed_by": None})
        result = dev_mode.set_on(True, "admin@rdc.in")
        self.assertTrue(result["on"])
        self.assertEqual(result["changed_by"], "admin@rdc.in")
        self.assertTrue(dev_mode.is_on())
        self.assertFalse(dev_mode.set_on(False, "admin@rdc.in")["on"])
        self.assertFalse(dev_mode.is_on())

    def test_an_unreadable_file_counts_as_off(self):
        Path(os.environ["DEV_MODE_FILE"]).write_text("{not json", encoding="utf-8")
        self.assertFalse(dev_mode.is_on())
        Path(os.environ["DEV_MODE_FILE"]).write_text(json.dumps({"on": "yes"}), encoding="utf-8")
        self.assertFalse(dev_mode.is_on(), "only a real true switches it on")

    def test_only_an_admin_can_read_or_change_it(self):
        for route in system_admin_routes.router.routes:
            if route.path == "/api/admin/dev-mode":
                calls = [d.call for d in route.dependant.dependencies]
                self.assertIn(auth.require_admin, calls, route.methods)

    def test_the_admin_endpoint_switches_it_and_logs_it(self):
        admin = SimpleNamespace(id=1, email="admin@rdc.in")
        with patch.object(system_admin_routes.audit_middleware, "log_event") as log:
            result = system_admin_routes.put_dev_mode(system_admin_routes.DevModeBody(on=True), admin)
        self.assertTrue(result["on"])
        self.assertTrue(system_admin_routes.get_dev_mode()["on"])
        log.assert_called_once_with("admin.dev_mode", user=admin, details={"on": True})


class SchedulerTests(unittest.TestCase):
    def _one_loop(self):
        """Run the scheduler loop once; returns the mocks of what it may start."""
        mocks = {
            "iocl": MagicMock(return_value=None),
            "tracker": MagicMock(return_value=None),
            "mail": MagicMock(return_value=[]),
            "customers": MagicMock(return_value=None),
        }

        class Stop(Exception):
            pass

        with patch.object(scheduler, "_log_heartbeat"), patch.object(scheduler, "_tick"), \
                patch.object(scheduler, "_sweep_scratch"), patch.object(scheduler, "_sweep_database_runtime_state"), \
                patch.object(scheduler.iocl_monitor, "enqueue_due_check", mocks["iocl"]), \
                patch.object(scheduler.invoice_booking_monitor, "enqueue_due_check", mocks["tracker"]), \
                patch.object(scheduler.scheduled_report_mail, "enqueue_due_checks", mocks["mail"]), \
                patch.object(scheduler.sales_invoice_customers, "enqueue_due_refresh", mocks["customers"]), \
                patch.object(scheduler.time, "sleep", side_effect=Stop):
            with self.assertRaises(Stop):
                scheduler._loop()
        return mocks

    def test_normally_every_automatic_check_and_mail_is_considered(self):
        mocks = self._one_loop()
        for name, mock in mocks.items():
            mock.assert_called_once()

    def test_in_dev_mode_nothing_that_checks_a_portal_or_mails_people_starts(self):
        dev_mode.set_on(True)
        mocks = self._one_loop()
        mocks["iocl"].assert_not_called()
        mocks["tracker"].assert_not_called()
        mocks["mail"].assert_not_called()
        mocks["customers"].assert_called_once()  # only reads the ERP's customer list; mails nobody

    def _backup_tick(self, tmp):
        now = dt.datetime(2026, 12, 10, 3, 0)
        settings = SimpleNamespace(enabled=True, backup_time="03:00", max_backups=3, mail_recipients="it@rdc.in")
        mail = MagicMock(return_value=(True, "mailed"))
        with patch.object(scheduler, "SessionLocal", MagicMock()), \
                patch.object(scheduler, "_get_or_create_settings", return_value=settings), \
                patch.object(scheduler, "now_ist", return_value=now), \
                patch.object(scheduler, "_last_run_path", Path(tmp) / "last_backup"), \
                patch.object(scheduler.backup, "run_backup_and_prune", return_value=(True, "ok")) as run, \
                patch.object(scheduler.backup_mail, "mail_backup", mail), \
                patch.object(scheduler.audit_middleware, "log_event") as log:
            scheduler._tick()
        return run, mail, log

    def test_the_backup_still_runs_in_dev_mode_but_is_not_mailed(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            dev_mode.set_on(True)
            run, mail, log = self._backup_tick(tmp)
        run.assert_called_once()
        mail.assert_not_called()
        self.assertEqual(log.call_args.kwargs["details"]["mail"], "Not mailed: dev mode is on.")

    def test_the_backup_is_mailed_when_dev_mode_is_off(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            _, mail, _ = self._backup_tick(tmp)
        mail.assert_called_once()


class IoclCheckTests(unittest.TestCase):
    """A check that still runs in dev mode (queued earlier, or the Check button) sends no alert."""

    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine, tables=[
            IoclBalanceSettings.__table__, IoclBalanceCheck.__table__, IoclBalanceNotification.__table__])
        self.factory = sessionmaker(bind=engine, expire_on_commit=False)
        db = self.factory()
        iocl.seed_settings(db)
        settings = db.query(IoclBalanceSettings).filter_by(id=1).one()
        settings.username = "portal-user"
        settings.password_encrypted = security.encrypt("portal-pass")
        settings.daily_email_enabled = True
        settings.mail_to = json.dumps(["boss@rdc.in"])
        db.add(IoclBalanceNotification(
            notification_key="old", notification_type="threshold", balance=Decimal("5"), subject="Low balance",
            body="b", to_recipients=json.dumps(["boss@rdc.in"]), status="pending"))
        db.commit()
        db.close()
        self.sent = MagicMock(return_value=(True, "sent"))
        for patcher in (
            patch.object(iocl, "SessionLocal", self.factory),
            patch.object(iocl, "fetch_balance_with_retries", return_value=(Decimal("100.00"), {}, 1)),
            patch.object(iocl, "system_sender", return_value={"configured": True, "email": "no-reply@rdc.in",
                                                              "app_password": "pw", "problem": None}),
            patch.object(iocl, "_send_from_system_email", self.sent),
            patch.object(iocl.audit_middleware, "log_event"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def notifications(self):
        db = self.factory()
        try:
            return {(n.notification_type, n.status) for n in db.query(IoclBalanceNotification).all()}
        finally:
            db.close()

    def test_in_dev_mode_the_balance_is_checked_but_no_alert_is_made_or_sent(self):
        dev_mode.set_on(True)
        result = iocl.run_check_job("scheduled")
        self.assertEqual(Decimal(str(result["balance"])), Decimal("100.00"))
        self.sent.assert_not_called()
        self.assertEqual(self.notifications(), {("threshold", "pending")}, "no daily mail made; the old one waits")

    def test_without_dev_mode_the_daily_mail_and_waiting_alerts_go_out(self):
        iocl.run_check_job("scheduled")
        # the waiting alert, the daily mail, and (the seeded thresholds being above 100) a low-balance alert
        self.assertEqual(self.sent.call_count, 3)
        self.assertEqual(self.notifications(), {("threshold", "sent"), ("daily", "sent")})


class TrackerCheckTests(unittest.TestCase):
    """The invoice booking tracker: a scheduled check in dev mode makes and sends no daily mail."""

    def setUp(self):
        from app.models import (InvoiceBookingTrackerCheck, InvoiceBookingTrackerMapping,
                                InvoiceBookingTrackerNotification, InvoiceBookingTrackerSettings)
        from app.services.invoice_booking_tracker import monitor as tracker

        self.tracker, self.Notification = tracker, InvoiceBookingTrackerNotification
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine, tables=[
            InvoiceBookingTrackerSettings.__table__, InvoiceBookingTrackerMapping.__table__,
            InvoiceBookingTrackerCheck.__table__, InvoiceBookingTrackerNotification.__table__])
        self.factory = sessionmaker(bind=engine, expire_on_commit=False)
        db = self.factory()
        tracker.seed_settings(db)
        settings = db.query(InvoiceBookingTrackerSettings).filter_by(id=1).one()
        settings.username = "dms-user"
        settings.password_encrypted = security.encrypt("dms-pass")
        settings.scheduled_email_enabled = True
        settings.mail_to = json.dumps(["boss@rdc.in"])
        db.add(InvoiceBookingTrackerMapping(location_key="pune", location="Pune", responsible_person="A",
                                            queue_label="Pune queue"))
        db.commit()
        db.close()
        rows = [{"location": "Pune", "responsible_person": "A", "pending": 2, "records_scanned": 5, "pages_scanned": 1}]
        self.sent = MagicMock()
        for patcher in (
            patch.object(tracker, "SessionLocal", self.factory),
            patch.object(tracker, "fetch_tracker_with_retries", return_value=(rows, {}, 1)),
            patch.object(tracker, "render_templates", return_value=("Tracker", "<p>body</p>")),
            patch.object(tracker, "send_mail", self.sent),
            patch.object(tracker, "system_sender", return_value={"configured": True, "email": "no-reply@rdc.in",
                                                                 "app_password": "pw", "problem": None}),
            patch.object(tracker.audit_middleware, "log_event"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def mails(self):
        db = self.factory()
        try:
            return db.query(self.Notification).count()
        finally:
            db.close()

    def test_in_dev_mode_the_tracker_is_checked_but_not_mailed(self):
        dev_mode.set_on(True)
        result = self.tracker.run_check_job("scheduled")
        self.assertEqual(result["total_pending"], 2)
        self.assertIsNone(result["notification"])
        self.sent.assert_not_called()
        self.assertEqual(self.mails(), 0)

    def test_without_dev_mode_the_scheduled_check_mails_the_tracker(self):
        result = self.tracker.run_check_job("scheduled")
        self.assertEqual(result["notification"]["status"], "sent")
        self.sent.assert_called_once()
