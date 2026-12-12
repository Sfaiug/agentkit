"""A moved seat's own `c` says, after its main's last cell, that the main is out of usage and
when it is back.

The owner, 11 Dec 2026, "Marks stay true": "Fable keeps its ● and reads 'out of usage · back
Fri 13:00'", a seat row's own words (`○ out of usage  back 22:52`), its reset as menu.back_at
writes a seat's, on the reading the page draws its rows from; `out of usage` alone where that
reading names no reset; with room, or on a seat never moved, the row ends at its last cell.
Black-box, staged as tests/test_key_c_shows_a_moved_seat_s_main.py stages its seat; fails
against `/bin/false`.
"""

from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_key_c_shows_a_moved_seat_s_main import LATER, MODELS, SEAT, row


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMovedSeatsMainReadsOutOfUsage(unittest.TestCase):
    def fable(self, model, used, resets=True, **record):
        """Fable 5.1's row on `SEAT`'s own `c`, `model` orchestrating it, Fable's own week
        (config.default.toml's `meter`) `used`% spent as read just now, so no probe reads it
        again while `c` is open, resetting in two days where it `resets`: a weekday however
        near midnight the screen draws."""
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass")
        akconfig.write(home, MODELS)
        now = time.time()
        # menu.back_at's `Fri 19:20` for a moment within the week past today, in the seat's UTC
        self.back = time.strftime("%a %H:%M", time.gmtime(now + 2 * 86400)).split()
        week = {"name": "weekly_scoped", "used": used, "window_secs": 604800,
                **({"resets_at": now + 2 * 86400} if resets else {})}
        home.write(".agentkit/state/usage.json", {"fetched_at": now, "providers": {
            "anthropic": {"meters": [week]}, "openai": {"meters": [], "error": "unknown: fake"}}})
        Seat(home, SEAT, model=model, record={
            "workers": ["astra"], "reviewers": ["astra"], "continue_with": LATER, **record})
        term = Terminal(home, "attach", "--overlay", size=(100, 30),
                        env={"NO_COLOR": "1", "AGENTKIT_SESSION": SEAT})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        screen = term.wait(lambda screen: "› Fable 5.1" in screen and row(screen, "Astra"))
        return row(screen, "Fable 5.1")

    def test_a_spent_main_says_when_it_is_back(self):
        self.assertEqual(self.fable("opus", 100, back_to="fable")[-8:],
                         ["□", "out", "of", "usage", "·", "back", *self.back])

    def test_a_spent_main_whose_reading_names_no_reset_reads_out_of_usage(self):
        self.assertEqual(self.fable("opus", 100, resets=False, back_to="fable")[-4:],
                         ["□", "out", "of", "usage"])

    def test_a_main_with_room_ends_at_its_last_cell(self):
        self.assertEqual(self.fable("opus", 25, back_to="fable")[-1], "□")

    def test_a_seat_never_moved_draws_its_spent_orchestrator_as_before(self):
        self.assertEqual(self.fable("fable", 100)[-1], "□")


if __name__ == "__main__":
    unittest.main()
