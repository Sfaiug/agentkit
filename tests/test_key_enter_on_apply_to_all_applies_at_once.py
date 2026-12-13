"""Enter on `a apply to all sessions` answers the question above the ticked sessions.

The owner, 13 Dec 2026, picked "Enter applies at once".  The list itself is the confirmation.
Where Enter reads a different question it shows that one and changes nothing.
Black-box through fixtures.akterm, over the seats of test_key_apply_to_all_lists_its_sessions.
"""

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
        shown = self.term.wait(lambda screen: key_line(screen) == PAGE_KEYS.replace("3", "2"))
        self.assertEqual(lines(shown)[2], "  Give new seats' models and efforts to 2 sessions?")
        return lines(shown)

    def test_enter_gives_only_the_ticked_seats_the_defaults(self):
        self.page("Down", "Space")
        self.assertEqual(self.two()[3:7], [
            PAGE[1], "  Fable 5.1  □ 2 sessions", "›   □ acme-api", "    ■ acme-web"])
        self.applied("acme-web", "acme-docs")

    def test_enter_after_a_seat_stops_shows_the_new_count_and_only_then_applies(self):
        self.page()
        stopped = self.home.ak("orch", "stop", "acme-api")
        self.assertEqual(stopped.code, 0, stopped.err)
        self.term.keys("Enter")
        self.assertEqual(self.two()[3:8], [
            PAGE[1], *PAGE[-2:], "› Fable 5.1  ■ 1 session", "    ■ acme-web"])
        self.assertEqual(self.records(), self.before)
        self.applied("acme-web", "acme-docs")

    def test_none_ticked_enter_does_nothing(self):
        self.page("Space", "Down", "Down", "Down", "Space")
        self.term.wait(lambda screen: key_line(screen) == "  ↑↓←→ move   ␣ mark   esc back")
        self.term.keys("Enter", "Up")
        self.assertEqual(lines(self.term.wait("›   □ acme-web"))[2:7], [
            "  Fable 5.1  □ 2 sessions", "    □ acme-api", "›   □ acme-web",
            "  6 Astra    □ 1 session", "    □ acme-docs"])
        self.assertEqual(self.records(), self.before)

    def test_esc_on_the_page_as_it_opens_goes_back_to_c(self):
        self.page("Escape")
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        self.assertEqual(self.records(), self.before)
        self.assertEqual([seat.lines() for seat in self.seats.values()], [[]] * 3)
        self.assertEqual(self.config.read_text(), self.given)


if __name__ == "__main__":
    unittest.main()
