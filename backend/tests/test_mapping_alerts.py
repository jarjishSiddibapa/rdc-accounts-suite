"""The missing-mapping alert: mailed only by a SCHEDULED run that finds values with no mapping, to the suite-wide
people or the application's own, once a day for the same values. No mail leaves these tests."""

import json
from unittest.mock import patch

from app.models import MappingAlertRecipients
from app.services import mapping_alerts
from app.services import mail_schedules as ms
from app.services import scheduled_report_mail as mail
from tests.test_mail_schedules import APP, GST, UNTAGGED, _Case

UNMAPPED = [{"category": "Location Not Mapped", "items": ["NEW PLANT", "OTHER <PLANT>"]}]
PEOPLE = {"to": ["incharge@rdc.in"], "cc": ["lead@rdc.in"]}


class _AlertCase(_Case):
    def setUp(self):
        super().setUp()
        patcher = patch.object(mapping_alerts, "now_ist", lambda: self.at(2026, 11, 13, 8, 31))
        patcher.start()
        self.addCleanup(patcher.stop)
        # the send log is stamped with the real clock; the same moment is "today" for the once-a-day rule
        stamped = patch.object(mail, "_utcnow", lambda: self.at(2026, 11, 13, 8, 31).astimezone().replace(tzinfo=None))
        stamped.start()
        self.addCleanup(stamped.stop)

    def set_up_people(self, default=PEOPLE, **applications):
        return mapping_alerts.save(
            self.db, default, {key.replace("_", "-"): value for key, value in applications.items()}, "admin@rdc.in")

    def schedule(self, app_key=UNTAGGED, name="Morning mail", send_unmapped=True):
        row = ms.create(self.db, app_key, name, None)
        self.save(row, to=["team@rdc.in"], send_when_unmapped=send_unmapped)
        return row

    def run_mail(self, row, trigger="scheduled", unmapped=UNMAPPED, hold=None):
        def build(snapshot, progress_cb=None, cancel_event=None):
            return mail.MailPayload(values={"date": "13-Nov-2026"}, hold_reason=hold,
                                    detail={"unmapped": unmapped} if unmapped else {})

        outcome = mail.run_mail_job(row.app_key, trigger, build, schedule_id=row.id)
        entry = mail.log_view(self.db, row.app_key, schedule_id=row.id)["items"][0]
        return outcome, entry

    def alerts(self):
        return [c for c in self.sent.call_args_list if len(c.args) > 4 and c.args[4].startswith("Action needed")]


class WhenTheAlertGoesTests(_AlertCase):
    def test_a_scheduled_run_with_missing_mappings_mails_the_report_and_then_the_alert(self):
        self.set_up_people()
        outcome, entry = self.run_mail(self.schedule())
        self.assertEqual(outcome["status"], "sent")
        self.assertEqual(self.sent.call_count, 2)
        sender, password, to, cc, subject, body, attachments = self.alerts()[0].args
        self.assertEqual((sender, to, cc, attachments), ("sys@rdc.in", ["incharge@rdc.in"], ["lead@rdc.in"], []))
        self.assertIn("2 missing mapping(s) in Untagged Invoices Report", subject)
        for text in ("Morning mail", "Location Not Mapped", "NEW PLANT", "The report mail was sent"):
            self.assertIn(text, body)
        self.assertIn("OTHER &lt;PLANT&gt;", body)          # a name is never read as markup
        self.assertEqual(entry["detail"]["alert"]["status"], "sent")
        self.assertEqual(entry["to"], ["team@rdc.in"])     # the run's own recipients are still the report's

    def test_a_held_mail_still_alerts_and_says_it_has_not_gone(self):
        self.set_up_people()
        outcome, entry = self.run_mail(self.schedule(send_unmapped=False), hold="Some values have no mapping")
        self.assertEqual(outcome["status"], "held")
        self.assertEqual(self.sent.call_count, 1)
        self.assertIn("has NOT been sent", self.alerts()[0].args[5])
        self.assertEqual(entry["detail"]["alert"]["status"], "sent")

    def test_a_run_by_hand_alerts_nobody(self):
        self.set_up_people()
        _, entry = self.run_mail(self.schedule(), trigger="manual")
        self.assertEqual(self.alerts(), [])
        self.assertNotIn("alert", entry["detail"])

    def test_nothing_missing_means_no_alert(self):
        self.set_up_people()
        for unmapped in (None, [], [{"category": "Location Not Mapped", "items": []}]):
            self.run_mail(self.schedule(name=f"S{unmapped}"), unmapped=unmapped)
        self.assertEqual(self.alerts(), [])

    def test_nobody_set_up_sends_only_the_report_and_says_so(self):
        _, entry = self.run_mail(self.schedule())
        self.assertEqual(self.sent.call_count, 1)
        self.assertEqual(entry["detail"]["alert"], {"status": "not_set_up"})

    def test_dev_mode_holds_the_run_and_alerts_nobody(self):
        self.set_up_people()
        row = self.schedule()
        with patch.object(mail.dev_mode, "is_on", return_value=True):
            outcome, _ = self.run_mail(row)
        self.assertEqual(outcome["status"], "held")
        self.sent.assert_not_called()

    def test_a_failed_report_mail_is_still_alerted_and_keeps_its_own_error(self):
        self.set_up_people()
        row = self.schedule()
        self.sent.side_effect = [OSError("smtp down"), None]
        with self.assertRaises(Exception):
            self.run_mail(row)
        entry = mail.log_view(self.db, row.app_key, schedule_id=row.id)["items"][0]
        self.assertEqual(entry["status"], "failed")
        self.assertIn("smtp down", entry["error"])
        self.assertEqual(entry["detail"]["alert"]["status"], "sent")

    def test_a_failed_alert_does_not_change_the_report_mails_outcome(self):
        self.set_up_people()
        row = self.schedule()
        self.sent.side_effect = [None, OSError("alert refused")]
        outcome, entry = self.run_mail(row)
        self.assertEqual((outcome["status"], entry["status"]), ("sent", "sent"))
        self.assertEqual(entry["detail"]["alert"]["status"], "failed")
        self.assertIn("alert refused", entry["detail"]["alert"]["problem"])


class OnceADayTests(_AlertCase):
    def test_the_same_values_are_mailed_once_a_day_and_new_ones_at_once(self):
        self.set_up_people()
        morning, evening = self.schedule(), self.schedule(name="Evening mail")
        self.run_mail(morning)
        _, again = self.run_mail(evening)
        self.assertEqual(len(self.alerts()), 1)
        self.assertEqual(again["detail"]["alert"]["status"], "already_sent_today")
        self.run_mail(morning, unmapped=[{"category": "Location Not Mapped", "items": ["THIRD PLANT"]}])
        self.assertEqual(len(self.alerts()), 2)

    def test_a_bigger_count_after_the_same_name_is_not_news(self):
        first = [{"category": "Party", "items": ["ACME (2)"]}]
        more = [{"category": "Party", "items": ["ACME (5)"]}]
        self.assertEqual(mapping_alerts.fingerprint("a", first, PEOPLE),
                         mapping_alerts.fingerprint("a", more, PEOPLE))

    def test_a_change_of_people_gets_the_alert_to_the_new_ones(self):
        self.set_up_people()
        row = self.schedule()
        self.run_mail(row)
        self.set_up_people({"to": ["new@rdc.in"], "cc": []})
        self.run_mail(row)
        self.assertEqual([c.args[2] for c in self.alerts()], [["incharge@rdc.in"], ["new@rdc.in"]])

    def test_an_alert_that_failed_is_tried_again_at_the_next_run(self):
        self.set_up_people()
        row = self.schedule()
        self.sent.side_effect = [None, OSError("refused"), None, None]
        self.run_mail(row)
        _, entry = self.run_mail(row)
        self.assertEqual(entry["detail"]["alert"]["status"], "sent")


class WhoIsMailedTests(_AlertCase):
    def test_an_applications_own_people_replace_everyones(self):
        self.set_up_people(untagged_invoices_report={"to": ["untagged@rdc.in"], "cc": []})
        self.assertEqual(mapping_alerts.recipients_for(self.db, UNTAGGED)["to"], ["untagged@rdc.in"])
        self.assertEqual(mapping_alerts.recipients_for(self.db, APP), PEOPLE)
        self.set_up_people(untagged_invoices_report=None)
        self.assertEqual(mapping_alerts.recipients_for(self.db, UNTAGGED), PEOPLE)

    def test_addresses_are_checked_and_nothing_is_stored_when_one_is_wrong(self):
        self.set_up_people()
        for default, apps, message in (
            ({"to": ["not-an-address"], "cc": []}, {}, "not a valid email"),
            ({"to": ["a@rdc.in"], "cc": ["A@rdc.in"]}, {}, "both To and Cc"),
            ({"to": [], "cc": ["a@rdc.in"]}, {}, "at least one address in To"),
            ({"to": [f"p{i}@rdc.in" for i in range(21)], "cc": []}, {}, "at most 20"),
            (PEOPLE, {UNTAGGED: {"to": [], "cc": []}}, "use everyone's list"),
            ({"to": ["ok@rdc.in"], "cc": []}, {GST: PEOPLE}, "Unknown application"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                mapping_alerts.save(self.db, default, apps, None)
        self.assertEqual(mapping_alerts.recipients_for(self.db, APP), PEOPLE)

    def test_repeats_and_blanks_are_dropped(self):
        self.set_up_people({"to": ["A@rdc.in", "a@rdc.in", "  "], "cc": []})
        self.assertEqual(mapping_alerts.recipients_for(self.db, APP), {"to": ["a@rdc.in"], "cc": []})

    def test_the_schedule_settings_say_who_is_told_only_where_there_are_mappings(self):
        self.set_up_people()
        self.assertEqual(mail.settings_view(self.db, UNTAGGED, self.schedule().id)["mapping_alert"], PEOPLE)
        gst = ms.create(self.db, GST, "GST", None)
        self.assertIsNone(mail.settings_view(self.db, GST, gst.id)["mapping_alert"])

    def test_every_application_listed_is_a_real_scheduled_one(self):
        self.assertTrue(set(mapping_alerts.APPS) <= set(mail.SPECS))
        view = mapping_alerts.view(self.db)
        self.assertEqual([a["key"] for a in view["applications"]], list(mapping_alerts.APPS))
        json.dumps(view)
