import unittest

from app.routers.admin_routes import ApplicationCollaboratorBody


def saved(value):
    return ApplicationCollaboratorBody(collaborator=value).collaborator


class CollaboratorNamesTest(unittest.TestCase):
    def test_first_and_last_name(self):
        self.assertEqual(saved("  priya   shah "), "Priya Shah")

    def test_several_names_are_comma_separated(self):
        self.assertEqual(saved("priya shah,Amit Rao ,  neha k. iyer,"), "Priya Shah, Amit Rao, Neha K. Iyer")
        self.assertEqual(saved("Priya Shah & Amit Rao; Neha Iyer"), "Priya Shah, Amit Rao, Neha Iyer")

    def test_capitals_already_typed_are_kept(self):
        self.assertEqual(saved("Ian McDonald, Maria DSouza"), "Ian McDonald, Maria DSouza")

    def test_nothing_typed_clears_the_credit(self):
        for value in (None, "", "   ", " , ,"):
            self.assertIsNone(saved(value))

    def test_too_long_is_refused(self):
        with self.assertRaises(ValueError):
            saved(", ".join(["Priya Shah"] * 30))


if __name__ == "__main__":
    unittest.main()
