"""A seat's own `c` keeps `●` on its main and reads `▒` and `in use` on the model it runs.

The owner, 10 Dec 2026, of a seat a tick moved from Fable onto Opus: "its just opus is selected,
but its not that shown that we have fable actually"; 11 Dec 2026, "Marks stay true": the marks
what the owner chose, the words what runs now.  Its main (`back_to`) reads `●`, the model it runs
`▒` and `in use` after its row, `w` on either changing nothing, nor Space on its main; a seat
never moved draws as before.  Space on the model it runs makes that its main where it stands: the
owner, 22 Dec 2026, of seats off a spent model, "don't make them continue with" it, "Just switch
fully".  Black-box, the program `AK_BIN` names as the menu over a seat (tests/fixtures/akterm.py,
tests/fixtures/akseat.py); fails against `/bin/false`.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import models_page

SEAT = "acme-fix"
ORCH_KEYS = "  ↑↓←→ move   esc back"     # on the orchestrator in use, or its main
MAIN_KEYS = "  ↑↓←→ move   ␣ main   ⏎ efforts   esc back"     # on the one a moved seat runs
MODELS = {"fable": "claude", "opus": "claude", "astra": "codex"}
LATER = {"orchestrator": ["opus"]}


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def key_line(screen):
    return ([*filter(None, lines(screen))] or [""])[-1]


def row(screen, label):
    """A model's row past its label, word by word, or empty while a wait screen covers it."""
    line = next((line for line in lines(screen) if label in line), None)
    return line.split(label)[1].replace("]", "] ").split() if line else []


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMovedSeatsMain(unittest.TestCase):
    def opened(self, model, **record):
        """`SEAT`'s own `c`, `model` orchestrating it, the highlight on Fable 5.1's mark."""
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass", codex="pass")
        akconfig.write(self.home, MODELS)
        Seat(self.home, SEAT, model=model, record={
            "workers": ["astra"], "reviewers": ["astra"], "continue_with": LATER, **record})
        self.term = models_page(self, self.home, SEAT, env={"NO_COLOR": "1"})
        return self.term.wait(lambda screen: "› Fable 5.1" in screen and row(screen, "Astra"))

    def record(self):
        return json.loads((self.home.path / f".agentkit/state/session-{SEAT}.json").read_text())

    def test_its_main_reads_marked_and_the_model_it_runs_continued_with_in_use(self):
        screen = self.opened("opus", back_to="fable")
        self.assertEqual(key_line(screen), ORCH_KEYS)
        self.assertEqual(row(screen, "Fable 5.1")[0], "[●]")
        self.assertNotEqual(row(screen, "Fable 5.1")[-2:], ["in", "use"])
        self.assertEqual(row(screen, "Opus 5.5")[0], "▒")
        self.assertEqual(row(screen, "Opus 5.5")[-2:], ["in", "use"])
        given = self.record()
        self.term.keys("Space", "w", "Down")        # on Fable 5.1's orch mark, then Opus 5.5's
        screen = self.term.wait(lambda screen: row(screen, "Opus 5.5")[:1] == ["[▒]"])
        self.assertEqual(key_line(screen), MAIN_KEYS)
        self.assertEqual(row(screen, "Fable 5.1")[0], "●")
        self.term.keys("w", "Up")
        screen = self.term.wait(lambda screen: row(screen, "Fable 5.1")[:1] == ["[●]"])
        self.assertEqual(row(screen, "Opus 5.5")[0], "▒")
        self.assertEqual(row(screen, "Opus 5.5")[-2:], ["in", "use"])
        self.assertEqual(self.record(), given)

    def test_space_on_the_model_it_runs_makes_it_its_main(self):
        self.opened("opus", back_to="fable")
        given = self.record()
        self.term.keys("Down", "Space", "Down")     # a save, not a switch: no key typed is let go
        self.term.wait(lambda screen: "› 6 Astra" in screen and row(screen, "Opus 5.5")[0] == "●")
        self.term.keys("Up")
        screen = self.term.wait(lambda screen: row(screen, "Opus 5.5")[:1] == ["[●]"])
        self.assertEqual(key_line(screen), ORCH_KEYS)
        self.assertEqual(row(screen, "Fable 5.1")[0], "○")
        self.assertEqual(self.record(),     # the same launch and conversation: nothing restarted
                         {key: value for key, value in given.items() if key != "back_to"})

    def test_a_main_that_cannot_be_saved_is_said_under_the_rows(self):
        self.opened("opus", back_to="fable")
        given = self.record()
        # in the way of the new record
        (self.home.path / f".agentkit/state/session-{SEAT}.tmp").mkdir()
        self.term.keys("Down", "Space")
        screen = self.term.wait(lambda screen: "  session: " in screen)
        self.assertEqual(row(screen, "Opus 5.5")[0], "[▒]")
        self.assertEqual(row(screen, "Fable 5.1")[0], "●")
        self.assertEqual(self.record(), given)

    def test_a_seat_never_moved_draws_as_before(self):
        screen = self.opened("fable")
        self.assertEqual(key_line(screen), ORCH_KEYS)
        self.assertEqual(row(screen, "Fable 5.1")[0], "[●]")
        self.assertEqual(row(screen, "Opus 5.5")[0], "▒")
        for label in ("Fable 5.1", "Opus 5.5"):
            self.assertNotEqual(row(screen, label)[-2:], ["in", "use"])


if __name__ == "__main__":
    unittest.main()
