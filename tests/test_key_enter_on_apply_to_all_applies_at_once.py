"""Enter answers the question above the ticked sessions only while it still reads as shown."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_apply_to_all_lists_its_sessions import PAGE, PAGE_KEYS, Sessions
from test_key_defaults_apply_to_all import KEYS, key_line, lines


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class EnterOnApplyToAllAppliesAtOnce(Sessions):
    def two(self):
        shown = lines(self.term.wait(lambda s: key_line(s) == PAGE_KEYS.replace("3", "2")))
        self.assertEqual(shown[2], "  Apply these models and efforts to 2 sessions?")
        return shown

    def test_enter_gives_only_the_ticked_seats_the_defaults(self):
        self.page("Down", "Down", "Down", "Space")
        self.assertEqual(self.two()[3:10], [
            PAGE[1], "  − All (3)", "  − Fable 5.1 (2)  Only Fable 5.1", PAGE[4],
            "  › □ acme-api", *PAGE[6:8]])
        self.applied("acme-web", "acme-docs")

    def test_enter_after_a_seat_stops_shows_the_new_count_and_only_then_applies(self):
        self.page()
        stopped = self.home.ak("orch", "stop", "acme-api")
        self.assertEqual(stopped.code, 0, stopped.err)
        self.term.keys("Enter")
        self.assertEqual(self.two()[3:11], [
            PAGE[1], "› ■ All (2)", *PAGE[-3:], "  ■ Fable 5.1 max (1)  Only Fable 5.1",
            "    builds: Opus 5.5 low · reviews: Fable 5.1 max", "    ■ acme-web"])
        self.assertEqual(self.records(), self.before)
        self.applied("acme-web", "acme-docs")

    def test_none_ticked_enter_does_nothing(self):
        self.page("Space")
        self.term.wait(lambda screen: key_line(screen) == "  ↑↓←→ move   ␣ mark   esc back")
        self.term.keys("Enter", "Down")
        self.assertEqual(lines(self.term.wait("› □ Fable 5.1"))[2:11], [
            "  □ All (3)", "› □ Fable 5.1 (2)  Only Fable 5.1", PAGE[4], "    □ acme-api",
            PAGE[6], "    □ acme-web", "  □ 6 Astra low (1)  Only 6 Astra", PAGE[9], "    □ acme-docs"])
        self.term.keys("Escape")
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        self.assertEqual(self.records(), self.before)
        self.assertEqual([seat.lines() for seat in self.seats.values()], [[]] * 3)
        self.assertEqual(self.config.read_text(), self.given)

    def test_esc_on_the_page_as_it_opens_goes_back_to_c(self):
        self.page("Escape")
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        self.assertEqual(self.records(), self.before)
        self.assertEqual([seat.lines() for seat in self.seats.values()], [[]] * 3)
        self.assertEqual(self.config.read_text(), self.given)


if __name__ == "__main__":
    unittest.main()
