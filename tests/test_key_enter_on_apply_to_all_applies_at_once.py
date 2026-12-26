"""Enter answers the question under the ticked sessions only while it still reads as shown."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_apply_to_all_lists_its_sessions import PAGE, PAGE_KEYS, QUESTION, Sessions
from test_key_defaults_apply_to_all import KEYS, key_line, lines


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class EnterOnApplyToAllAppliesAtOnce(Sessions):
    def two(self):
        shown = lines(self.term.wait(lambda s: "  2 sessions  → Fable 5.1 xhigh" in lines(s)
                                     and key_line(s) == PAGE_KEYS))
        end = shown.index("  2 sessions  → Fable 5.1 xhigh")
        self.assertEqual(shown[end + 1], QUESTION[1])
        return shown[next(n for n, line in enumerate(shown) if "↓ Choose" in line) + 1:end]

    def test_enter_gives_only_the_ticked_seats_the_defaults(self):
        self.page("Down", "Down", "Space")
        self.assertEqual(self.two(), [
            "  − All (3)  Current orchestrator", "  − Fable 5.1 (1 of 2)  Only Fable 5.1", PAGE[2],
            "  › □ acme-api", *PAGE[4:]])
        self.applied("acme-web", "acme-docs")

    def test_a_seat_that_stops_leaves_the_list_and_the_count_and_enter_then_applies(self):
        self.page()
        stopped = self.home.ak("orch", "stop", "acme-api")
        self.assertEqual(stopped.code, 0, stopped.err)
        self.assertEqual(self.two(), [
            "› ■ All (2)  Current orchestrator", *PAGE[-3:], "  ■ Fable 5.1 max (1)  Only Fable 5.1",
            "    builds: Opus 5.5 low · reviews: Fable 5.1 max", "    ■ acme-web"])
        self.assertEqual(self.records(), self.before)
        self.applied("acme-web", "acme-docs")

    def test_none_ticked_enter_does_nothing(self):
        self.page("Space")
        self.term.wait(lambda screen: key_line(screen) == "  ↑↓←→ move   ␣ mark   esc back")
        self.term.keys("Enter", "Down")
        shown = lines(self.term.wait("› □ Fable 5.1"))
        at = shown.index("  ↓ Choose sessions  None selected") + 1
        self.assertEqual(shown[at:at + len(PAGE)], [
            "  □ All (3)  Current orchestrator", "› □ Fable 5.1 (2)  Only Fable 5.1", PAGE[2], "    □ acme-api",
            PAGE[4], "    □ acme-web", "  □ 6 Astra low (1)  Only 6 Astra", PAGE[7], "    □ acme-docs"])
        self.term.keys("Escape", "Escape")
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        self.assertEqual(self.records(), self.before)
        self.assertEqual([seat.lines() for seat in self.seats.values()], [[]] * 3)
        self.assertEqual(self.config.read_text(), self.given)

    def test_esc_twice_as_it_opens_goes_back_to_c(self):
        self.page("Escape", "Escape")
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        self.assertEqual(self.records(), self.before)
        self.assertEqual([seat.lines() for seat in self.seats.values()], [[]] * 3)
        self.assertEqual(self.config.read_text(), self.given)


if __name__ == "__main__":
    unittest.main()
