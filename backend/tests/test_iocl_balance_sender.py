import unittest
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker

from app.models import IoclBalanceSettings, User
from app.routers.iocl_balance import SettingsBody, TestMailBody, put_settings, send_test_mail
from app.services.iocl_balance.monitor import _send_from_system_email


@compiles(LONGTEXT, "sqlite")
def _longtext_as_text_on_sqlite(element, compiler, **kw):
    return "TEXT"


def _settings_body(**overrides) -> SettingsBody:
    values = dict(
        version=1,
        enabled=False,
        login_url="https://beta.iocxtrapower.com/account/login",
        username="portal-user",
        password=None,
        sender_email="alerts@rdc.in",
        sender_app_password=None,
        login_timeout_seconds=60,
        check_interval_minutes=30,
        daily_email_enabled=True,
        daily_email_time="08:00",
        daily_to=["a@rdc.in"],
        daily_cc=[],
        daily_subject_template="IOCL Balance as on {date}",
        daily_body_template="Balance is {balance}",
        alerts_enabled=True,
        alert_start_amount=Decimal("500000"),
        alert_repeat_minutes=30,
        alert_to=["a@rdc.in"],
        alert_cc=[],
        alert_subject_template="Alert - balance below {threshold}",
        alert_body_template="Balance is {balance}, threshold {threshold}",
    )
    values.update(overrides)
    return SettingsBody(**values)


def _settings(**overrides) -> IoclBalanceSettings:
    values = dict(
        id=1,
        enabled=False,
        login_url="https://beta.iocxtrapower.com/account/login?returnUrl=%2F",
        username="portal-user",
        password_encrypted="portal-cipher",
        sender_email="alerts@rdc.in",
        sender_app_password_encrypted="mail-cipher",
        login_timeout_seconds=60,
        check_interval_minutes=30,
        daily_email_enabled=True,
        daily_email_time="08:00",
        daily_subject_template="IOCL Balance as on {date}",
        daily_body_template="Balance is {balance}",
        alerts_enabled=True,
        alert_start_amount=Decimal("500000"),
        alert_step_amount=Decimal("50000"),
        alert_repeat_minutes=30,
        alert_subject_template="Alert - balance below {threshold}",
        alert_body_template="Balance is {balance}, threshold {threshold}",
        updated_at=datetime(2026, 8, 27, 0, 0),
        version=1,
        is_deleted=False,
    )
    values.update(overrides)
    return IoclBalanceSettings(**values)


SYSTEM_OK = {"configured": True, "email": "no-reply@rdc.in", "app_password": "app-pass", "problem": None}
SYSTEM_MISSING = {"configured": False, "email": None, "app_password": None,
                  "problem": "The system email is not set up yet. Ask an administrator to configure it."}


class PutSettingsSenderTests(unittest.TestCase):
    """Every IOCL balance mail goes from the system email (no-reply@rdc.in): the app has no sender of its own."""

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        User.__table__.create(self.engine)
        IoclBalanceSettings.__table__.create(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.db = self.Session()
        self.db.add(_settings())
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_settings_show_the_system_email_as_the_fixed_sender(self):
        with patch("app.routers.iocl_balance._system_sender", return_value=SYSTEM_OK):
            result = put_settings(_settings_body(check_interval_minutes=45), db=self.db)

        self.assertEqual(result["sender_email"], "no-reply@rdc.in")
        self.assertTrue(result["sender_fixed"])
        self.assertTrue(result["mail_configured"])
        self.assertEqual(self.db.query(IoclBalanceSettings).one().check_interval_minutes, 45)

    def test_a_sender_sent_with_the_settings_is_ignored(self):
        with patch("app.routers.iocl_balance._system_sender", return_value=SYSTEM_OK):
            put_settings(_settings_body(sender_email="someone-else@rdc.in", sender_app_password="x"), db=self.db)

        row = self.db.query(IoclBalanceSettings).one()
        self.assertEqual(row.sender_email, "alerts@rdc.in")              # untouched, and never used
        self.assertEqual(row.sender_app_password_encrypted, "mail-cipher")
        self.assertIsNone(row.sender_user_id)

    def test_email_automation_cannot_be_enabled_without_the_system_email(self):
        with patch("app.routers.iocl_balance._system_sender", return_value=SYSTEM_MISSING):
            with self.assertRaises(HTTPException) as ctx:
                put_settings(_settings_body(enabled=True), db=self.db)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("system email", ctx.exception.detail)

    def test_email_automation_can_be_enabled_with_the_system_email(self):
        with patch("app.routers.iocl_balance._system_sender", return_value=SYSTEM_OK):
            result = put_settings(_settings_body(enabled=True), db=self.db)
        self.assertTrue(result["enabled"])


class SendTestMailTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        User.__table__.create(self.engine)
        IoclBalanceSettings.__table__.create(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.db = self.Session()
        self.db.add(_settings(last_balance=Decimal("1245620.60")))
        self.db.add(User(
            id=1,
            email="admin@rdc.in",
            first_name="Admin",
            password_hash="x",
            role="admin",
            is_active=True,
            is_deleted=False,
        ))
        self.db.commit()
        self.user = self.db.query(User).filter(User.id == 1).one()
        self.body = TestMailBody(
            mail_type="daily",
            subject_template="Balance on {date}",
            body_template="It is {balance}",
        )

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_test_mail_goes_from_the_system_email_to_only_the_admin_inbox(self):
        with patch("app.routers.iocl_balance.monitor.system_sender", return_value=SYSTEM_OK), \
             patch("app.routers.iocl_balance.send_mail") as mock_send:
            result = send_test_mail(self.body, db=self.db, current_user=self.user)

        self.assertEqual(result, {"ok": True, "sent_to": "admin@rdc.in"})
        kwargs = mock_send.call_args.kwargs
        self.assertEqual(kwargs["from_email"], "no-reply@rdc.in")
        self.assertEqual(kwargs["app_password"], "app-pass")
        self.assertEqual(kwargs["to_addresses"], ["admin@rdc.in"])
        self.assertEqual(kwargs["cc_addresses"], [])
        self.assertIn("12,45,620.60", kwargs["html_body"])

    def test_requires_the_system_email(self):
        with patch("app.routers.iocl_balance.monitor.system_sender", return_value=SYSTEM_MISSING), \
             patch("app.routers.iocl_balance.send_mail") as mock_send:
            with self.assertRaises(HTTPException) as ctx:
                send_test_mail(self.body, db=self.db, current_user=self.user)
        self.assertEqual(ctx.exception.status_code, 400)
        mock_send.assert_not_called()


class SystemEmailDeliveryTests(unittest.TestCase):
    def test_sends_from_the_system_email(self):
        with patch("app.services.mailer_shared.send_mail") as mock_send:
            ok, message = _send_from_system_email(
                SYSTEM_OK, ["ops@rdc.in"], [], "IOCL Balance as on 27-Aug-2026", "Balance is 12,45,620.60",
            )

        self.assertTrue(ok)
        self.assertIn("no-reply@rdc.in", message)
        self.assertEqual(mock_send.call_args.kwargs["from_email"], "no-reply@rdc.in")
        self.assertEqual(mock_send.call_args.kwargs["app_password"], "app-pass")

    def test_missing_system_email_fails_without_falling_back_to_the_old_sender(self):
        with patch("app.services.mailer_shared.send_mail") as mock_send:
            ok, message = _send_from_system_email(SYSTEM_MISSING, ["ops@rdc.in"], [], "subject", "body")

        self.assertFalse(ok)
        self.assertIn("system email", message)
        mock_send.assert_not_called()

    def test_smtp_failure_is_recorded_as_soft_failure(self):
        with patch("app.services.mailer_shared.send_mail", side_effect=RuntimeError("SMTP auth failed")):
            ok, message = _send_from_system_email(SYSTEM_OK, ["ops@rdc.in"], [], "subject", "body")

        self.assertFalse(ok)
        self.assertIn("SMTP auth failed", message)


if __name__ == "__main__":
    unittest.main()
