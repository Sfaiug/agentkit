"""A seat on a continue-with orchestrator names its main on the menu and in `ak orch list`."""

import re
import unittest

from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MovedSeatRows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        Seat(cls.home, "moved", model="opus", record={"back_to": "fable"})
        Seat(cls.home, "home", model="fable")
        Seat(cls.home, "returned", model="fable", record={"back_to": "fable"})

    def columns(self, *args, width=100, locale="C.UTF-8"):
        done = self.home.ak(*args, input="\n", env={"COLUMNS": str(width), "LC_ALL": locale})
        self.assertEqual(done.code, 0, done.err)
        return [re.split(" {2,}", line.strip()) for line in done.out.splitlines()]

    def menu_models(self, **options):
        return {row[1]: row[2] for row in self.columns(**options) if row[0].isdigit()}

    def test_only_a_moved_seat_names_its_main_in_each_display(self):
        for locale, mark in (("C.UTF-8", "▒"), ("C", "%")):
            with self.subTest(locale=locale):
                self.assertEqual(self.menu_models(locale=locale), {
                    "moved": f"Opus 5.5 xhigh {mark} for Fable 5.1",
                    "home": "Fable 5.1 xhigh", "returned": "Fable 5.1 xhigh"})
                rows = self.columns("orch", "list", locale=locale)
                orch = rows[0].index("orchestrator")
                self.assertEqual({row[0]: row[orch] for row in rows[1:] if len(row) > orch},
                                 {"moved": f"opus {mark} for fable",
                                  "home": "fable", "returned": "fable"})

    def test_a_narrow_menu_cuts_the_main_before_the_running_model(self):
        label = self.menu_models(width=40)["moved"]
        self.assertTrue(label.startswith("Opus 5.5 xhigh"), label)
        self.assertNotIn("Fable 5.1", label)


if __name__ == "__main__":
    unittest.main()
