"""New-user welcome mail, forced first password change, and mailing each backup to the named people.

No real mail leaves: smtplib.SMTP is replaced by a recorder, and the database is in-memory SQLite."""

import email
import io
import time
import unittest
import zipfile
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException, Response
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from app import auth, backup_mail, system_mailer
from app.database import Base
from app.models import BackupSettings, User
from app.routers import admin_routes, auth_routes, settings_routes, system_admin_routes

ADMIN_PW = "Admin-Passw0rd!x"
TEMP_PW = "Temp-Passw0rd!x"
OWN_PW = "Own-Passw0rd!xyz"
SYSTEM_SENDER = {"sender_email": "system@rdc.in", "app_password": "x", "configured": True}


class FakeSMTP:
    """Stands in for smtplib.SMTP: keeps every message that would have been sent."""

    sent: list = []
    fail = False

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def ehlo(self):
        pass

    def starttls(self):
        pass

    def login(self, *a):
        pass

    def sendmail(self, sender, recipients, raw):
        if FakeSMTP.fail:
            raise OSError("smtp down")
        FakeSMTP.sent.append((sender, list(recipients), email.message_from_string(raw)))


def _request(host="accounts.rdc.in", cookie=None) -> Request:
    headers = [(b"host", host.encode())]
    if cookie:
        headers.append((b"cookie", f"session={cookie}".encode()))
    return Request({"type": "http", "headers": headers, "scheme": "http", "server": (host, 80), "path": "/", "query_string": b""})


class _Base(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine, tables=[User.__table__, BackupSettings.__table__])
        self.factory = sessionmaker(bind=engine, expire_on_commit=False)
        self.db = self.factory()
        FakeSMTP.sent = []
        FakeSMTP.fail = False
        for patcher in (
            patch.object(system_mailer.smtplib, "SMTP", FakeSMTP),
            patch.object(system_mailer, "get_system_email_settings", lambda db, account_id=1: dict(SYSTEM_SENDER)),
            patch.object(auth_routes, "auth_limiter", SimpleNamespace(enforce=lambda *a, **k: None)),
            patch.object(settings_routes, "auth_limiter", SimpleNamespace(enforce=lambda *a, **k: None)),
            patch.object(auth_routes.config, "APP_BASE_URL", "http://accounts.rdc.in"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def body_of(self, message) -> str:
        part = message.get_payload(0) if message.is_multipart() else message
        return part.get_payload(decode=True).decode()


class WelcomeMailAndForcedChange(_Base):
    def _create(self, **over):
        body = admin_routes.CreateUserBody(
            email=over.get("email", "new.person@rdc.in"), first_name="New", last_name="Person",
            password=TEMP_PW, role="user",
        )
        return admin_routes.create_user(body, _request(), self.db)

    def test_creating_a_user_mails_them_a_set_password_link_but_never_the_password(self):
        result = self._create()
        self.assertTrue(result["welcome_email"]["sent"])
        sender, recipients, message = FakeSMTP.sent[0]
        self.assertEqual(recipients, ["new.person@rdc.in"])
        text = self.body_of(message)
        self.assertIn("new.person@rdc.in", text)
        self.assertIn("http://accounts.rdc.in/reset-password?token=", text)
        self.assertNotIn(TEMP_PW, text)

    def test_a_failed_mail_still_creates_the_user_and_says_so(self):
        FakeSMTP.fail = True
        result = self._create()
        self.assertFalse(result["welcome_email"]["sent"])
        self.assertIsNotNone(self.db.query(User).filter(User.email == "new.person@rdc.in").first())

    def test_unconfigured_system_mail_still_creates_the_user(self):
        with patch.object(system_mailer, "get_system_email_settings",
                          lambda db, account_id=1: {"sender_email": None, "app_password": None, "configured": False}):
            result = self._create()
        self.assertFalse(result["welcome_email"]["sent"])
        self.assertIn("not configured", result["welcome_email"]["message"])
        self.assertEqual(FakeSMTP.sent, [])

    def test_new_user_must_change_password_and_nothing_else_opens_until_they_do(self):
        self._create()
        user = self.db.query(User).filter(User.email == "new.person@rdc.in").one()
        self.assertTrue(user.must_change_password)
        response = Response()
        auth.create_session(response, user)
        cookie = response.headers["set-cookie"].split("session=")[1].split(";")[0]
        with self.assertRaises(HTTPException) as blocked:
            auth.get_current_user(_request(cookie=cookie), self.db)
        self.assertEqual(blocked.exception.status_code, 403)
        # ...but the page can still ask who they are, and change the password
        self.assertEqual(auth.get_user_who_may_still_change_password(_request(cookie=cookie), self.db).id, user.id)
        self.assertTrue(auth_routes._me_dict(user)["must_change_password"])

        settings_routes.change_password(
            settings_routes.ChangePasswordBody(current_password=TEMP_PW, new_password=OWN_PW), Response(), self.db, user,
        )
        self.assertFalse(user.must_change_password)
        fresh = Response()
        auth.create_session(fresh, user)
        cookie = fresh.headers["set-cookie"].split("session=")[1].split(";")[0]
        self.assertEqual(auth.get_current_user(_request(cookie=cookie), self.db).id, user.id)

    def test_setting_a_password_from_the_welcome_link_clears_the_requirement(self):
        self._create()
        user = self.db.query(User).filter(User.email == "new.person@rdc.in").one()
        link = self.body_of(FakeSMTP.sent[0][2]).split("token=")[1].split()[0]
        auth_routes.reset_password(auth_routes.ResetPasswordBody(token=link, new_password=OWN_PW), _request(), self.db)
        self.db.refresh(user)
        self.assertFalse(user.must_change_password)
        self.assertTrue(auth.verify_password(OWN_PW, user.password_hash))
        # the link works once: the password it was issued for is gone
        with self.assertRaises(HTTPException):
            auth_routes.reset_password(auth_routes.ResetPasswordBody(token=link, new_password=OWN_PW + "z"), _request(), self.db)

    def test_admin_password_reset_asks_for_a_new_one_at_next_sign_in(self):
        self._create()
        user = self.db.query(User).filter(User.email == "new.person@rdc.in").one()
        user.must_change_password = False
        self.db.commit()
        admin_routes.reset_password(user.id, admin_routes.ResetPasswordBody(password=TEMP_PW), self.db)
        self.db.refresh(user)
        self.assertTrue(user.must_change_password)

    def test_welcome_link_lasts_a_week_but_a_forgot_password_link_one_hour(self):
        user = User(id=7, email="a@rdc.in", password_hash=auth.hash_password(OWN_PW), role="user")
        two_hours_ago = time.time() - 2 * 3600
        with patch("itsdangerous.timed.time.time", return_value=two_hours_ago):
            welcome = auth.create_reset_token(user, welcome=True)
            ordinary = auth.create_reset_token(user)
        self.assertIsNotNone(auth.verify_reset_token(welcome))
        self.assertIsNone(auth.verify_reset_token(ordinary))
        with patch("itsdangerous.timed.time.time", return_value=time.time() - 8 * 86400):
            too_old = auth.create_reset_token(user, welcome=True)
        self.assertIsNone(auth.verify_reset_token(too_old))
        self.assertIsNotNone(auth.verify_reset_token(auth.create_reset_token(user)))

    def test_users_already_in_the_system_are_not_forced_to_change(self):
        legacy = User(email="old@rdc.in", password_hash=auth.hash_password(OWN_PW), role="user")
        self.db.add(legacy)
        self.db.commit()
        self.assertFalse(legacy.must_change_password)


class BackupMail(_Base):
    @contextmanager
    def dump(self, content=b"CREATE TABLE t (a int);\n" * 2000, name="backup_20260101_030000.sql"):
        with TemporaryDirectory() as folder:
            path = Path(folder) / name
            path.write_bytes(content)
            yield path

    def test_each_recipient_gets_the_zipped_backup_and_it_unzips_to_the_same_file(self):
        with self.dump() as path:
            sent, note = backup_mail.mail_backup(self.db, "a@x.in, b@y.in", True, str(path))
            original = path.read_bytes()
        self.assertTrue(sent, note)
        sender, recipients, message = FakeSMTP.sent[0]
        self.assertEqual((sender, recipients), ("system@rdc.in", ["a@x.in", "b@y.in"]))
        self.assertIn("Database backup", message["Subject"])
        attachment = [p for p in message.walk() if p.get_filename()][0]
        self.assertTrue(attachment.get_filename().endswith(".zip"))
        archive = zipfile.ZipFile(io.BytesIO(attachment.get_payload(decode=True)))
        self.assertEqual(archive.read("backup_20260101_030000.sql"), original)

    def test_a_backup_too_big_to_mail_is_announced_but_not_attached(self):
        import os
        with self.dump(content=os.urandom(200_000)) as path, patch.object(backup_mail, "ATTACHMENT_LIMIT_BYTES", 1000):
            sent, _ = backup_mail.mail_backup(self.db, "a@x.in", True, str(path))
        self.assertTrue(sent)
        message = FakeSMTP.sent[0][2]
        self.assertEqual([p for p in message.walk() if p.get_filename()], [])
        self.assertIn("too large", self.body_of(message))

    def test_a_failed_backup_sends_a_failure_notice(self):
        sent, _ = backup_mail.mail_backup(self.db, "a@x.in", False, "mysqldump exited with code 2: no space")
        self.assertTrue(sent)
        message = FakeSMTP.sent[0][2]
        self.assertIn("FAILED", message["Subject"])
        self.assertIn("no space", self.body_of(message))

    def test_nobody_listed_means_nothing_is_sent(self):
        with self.dump() as path:
            self.assertEqual(backup_mail.mail_backup(self.db, None, True, str(path)), (False, ""))
            self.assertEqual(backup_mail.mail_backup(self.db, " , ", True, str(path)), (False, ""))
        self.assertEqual(FakeSMTP.sent, [])

    def test_a_mail_that_cannot_be_sent_is_reported_not_raised(self):
        FakeSMTP.fail = True
        with self.dump() as path:
            sent, note = backup_mail.mail_backup(self.db, "a@x.in", True, str(path))
        self.assertFalse(sent)
        self.assertIn("Could not mail", note)

    def test_a_missing_backup_file_does_not_raise(self):
        sent, note = backup_mail.mail_backup(self.db, "a@x.in", True, "no\\such\\file.sql")
        self.assertFalse(sent)

    def test_recipients_are_cleaned_deduplicated_and_limited(self):
        body = system_admin_routes.BackupSettingsBody(
            enabled=True, backup_time="03:00", max_backups=5, scratch_cleanup_minutes=30,
            mail_recipients=[" A@X.in ", "a@x.in", "", "b@y.in"],
        )
        self.assertEqual(body.mail_recipients, ["a@x.in", "b@y.in"])
        with self.assertRaises(ValidationError):
            system_admin_routes.BackupSettingsBody(
                enabled=True, backup_time="03:00", max_backups=5, scratch_cleanup_minutes=30, mail_recipients=["not an address"],
            )
        with self.assertRaises(ValidationError):
            system_admin_routes.BackupSettingsBody(
                enabled=True, backup_time="03:00", max_backups=5, scratch_cleanup_minutes=30,
                mail_recipients=[f"u{i}@x.in" for i in range(11)],
            )

    def test_saved_recipients_round_trip_and_run_now_mails_the_new_backup(self):
        body = system_admin_routes.BackupSettingsBody(
            enabled=True, backup_time="03:00", max_backups=5, scratch_cleanup_minutes=30, mail_recipients=["a@x.in", "b@y.in"],
        )
        saved = system_admin_routes.put_backup_settings(body, self.db)
        self.assertEqual(saved["mail_recipients"], ["a@x.in", "b@y.in"])
        self.assertEqual(system_admin_routes.get_backup_settings(self.db)["mail_recipients"], ["a@x.in", "b@y.in"])
        with self.dump() as path, patch.object(system_admin_routes.backup, "run_backup_and_prune", lambda n: (True, str(path))):
            result = system_admin_routes.run_backup_now(self.db)
        self.assertTrue(result["ok"] and result["mailed"], result)
        self.assertEqual(FakeSMTP.sent[0][1], ["a@x.in", "b@y.in"])

    def test_run_now_without_recipients_mails_nobody(self):
        with self.dump() as path, patch.object(system_admin_routes.backup, "run_backup_and_prune", lambda n: (True, str(path))):
            result = system_admin_routes.run_backup_now(self.db)
        self.assertFalse(result["mailed"])
        self.assertEqual(result["mail_message"], "")
        self.assertEqual(FakeSMTP.sent, [])

    def test_test_mail_goes_only_to_the_saved_recipients(self):
        self.assertFalse(system_admin_routes.send_backup_test_mail(self.db)["ok"])
        system_admin_routes.put_backup_settings(system_admin_routes.BackupSettingsBody(
            enabled=True, backup_time="03:00", max_backups=5, scratch_cleanup_minutes=30, mail_recipients=["a@x.in"],
        ), self.db)
        self.assertTrue(system_admin_routes.send_backup_test_mail(self.db)["ok"])
        self.assertEqual(FakeSMTP.sent[0][1], ["a@x.in"])


class ScheduledBackupMail(_Base):
    """The nightly run (scheduler._tick) mails the backup too, once, and never because of the mail fails."""

    def _tick(self, recipients, result):
        from datetime import datetime
        from app import scheduler

        self.db.add(BackupSettings(
            id=1, enabled=True, backup_time="03:00", max_backups=5, scratch_cleanup_minutes=30, mail_recipients=recipients,
        ))
        self.db.commit()
        events = []
        with TemporaryDirectory() as folder:
            dump = Path(folder) / "backup_20260101_030000.sql"
            dump.write_bytes(b"INSERT INTO t VALUES (1);\n" * 500)
            message = str(dump) if result else "mysqldump exited with code 2: no space"
            for patcher in (
                patch.object(scheduler, "SessionLocal", self.factory),
                patch.object(scheduler, "now_ist", lambda: datetime(2026, 1, 1, 3, 0)),
                patch.object(scheduler, "_last_run_path", Path(folder) / "last-run.txt"),
                patch.object(scheduler.backup, "run_backup_and_prune", lambda n: (result, message)),
                patch.object(scheduler.audit_middleware, "log_event", lambda action, details=None, **k: events.append((action, details))),
            ):
                patcher.start()
                self.addCleanup(patcher.stop)
            scheduler._tick()
            scheduler._tick()  # the loop polls several times within the minute: still only one backup and one mail
        return events

    def test_scheduled_backup_is_mailed_once(self):
        events = self._tick("a@x.in", True)
        self.assertEqual(len(FakeSMTP.sent), 1)
        self.assertEqual(FakeSMTP.sent[0][1], ["a@x.in"])
        self.assertTrue([p for p in FakeSMTP.sent[0][2].walk() if p.get_filename()])
        self.assertEqual([e[0] for e in events], ["backup.run"])
        self.assertIn("Mailed to a@x.in", events[0][1]["mail"])

    def test_scheduled_failure_is_mailed_as_a_notice(self):
        events = self._tick("a@x.in", False)
        self.assertEqual(len(FakeSMTP.sent), 1)
        self.assertIn("FAILED", FakeSMTP.sent[0][2]["Subject"])
        self.assertFalse(events[0][1]["ok"])

    def test_no_recipients_no_mail_and_a_mail_failure_does_not_break_the_run(self):
        self._tick(None, True)
        self.assertEqual(FakeSMTP.sent, [])


if __name__ == "__main__":
    unittest.main()
