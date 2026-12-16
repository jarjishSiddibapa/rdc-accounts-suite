"""Four applications mail only from the system email (no-reply@rdc.in), whoever presses Send."""

import unittest
from unittest.mock import patch

from app.routers import rdc_payables, unaccounted_txn
from app.services import scheduled_report_mail as mail

SYSTEM = {"configured": True, "email": "no-reply@rdc.in", "app_password": "pw", "signature": "", "problem": None}


class UnaccountedSenderTests(unittest.TestCase):
    def test_the_unaccounted_schedules_are_fixed_to_the_system_email(self):
        self.assertTrue(mail.SPECS["unaccounted"].fixed_sender)

    def test_the_manual_mail_sender_is_the_system_email_whoever_asks(self):
        with patch.object(mail, "resolve_manual_sender", return_value=SYSTEM) as resolved, \
                patch.object(unaccounted_txn.mailer_shared, "get_email_settings") as own:
            sender = unaccounted_txn._mail_sender(42)
        self.assertEqual(sender["email"], "no-reply@rdc.in")
        self.assertEqual(resolved.call_args.args[1], "system")      # never the person's own ("me") email
        own.assert_not_called()

    def test_a_system_email_that_is_not_set_up_is_reported_not_replaced(self):
        missing = {**SYSTEM, "configured": False, "email": None, "problem": "The system email is not set up yet."}
        with patch.object(mail, "resolve_manual_sender", return_value=missing):
            sender = unaccounted_txn._mail_sender(42)
        self.assertFalse(sender["configured"])
        self.assertIn("system email", sender["problem"])


class PayablesSenderTests(unittest.TestCase):
    def test_the_loans_and_advance_mail_button_is_wired_to_the_system_email(self):
        import inspect
        source = inspect.getsource(rdc_payables)
        self.assertIn('make_finished_report_mail_router("rdc-payables", "Loans & Advance, IOCL, TDS Report", from_system=True)', source)


if __name__ == "__main__":
    unittest.main()
