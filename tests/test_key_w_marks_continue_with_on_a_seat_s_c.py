"""`w` on a seat's own `c` marks a model a role continues with, in that seat's record.

The owner, 1 Dec 2026, of the model selectors "in every role": "be an option to say, hey I want
the following main models, but if out of usage, then continue with the following model/s";
Space marks main, `w` continue with, on a seat's own `c` as on new seats'
(tests/test_key_w_marks_continue_with_on_c.py), the seat's record taking it and the seat never
moving.  Black-box, the program `AK_BIN` names as the popup over a seat
(tests/fixtures/akterm.py, tests/fixtures/akseat.py); fails against `/bin/false`.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import looks, plain
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_key_a_press_on_the_model_grid_blinks_its_cell import cell_text, lit

SEAT = "acme-fix"
KEYS = "  ↑↓←→ move   ␣ main   w ▒ continue with   esc back"     # on a mark
MODELS = {"fable": "claude", "opus": "claude", "astra": "codex"}


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def key_line(screen):
    return ([*filter(None, lines(screen))] or [""])[-1]


def row(screen, label):
    """A model's row past its label, word by word, or empty while a wait screen covers it."""
    line = next((line for line in lines(screen) if label in line), None)
    return line.split(label)[1].split() if line else []


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ContinueWithOnASeat(unittest.TestCase):
    def at(self, seconds):
        """ak's motion at `seconds` from now on, its clock's file swapped whole."""
        (new := self.clock.with_name("clock.new")).write_text(repr(seconds))
        new.replace(self.clock)

    def opened(self, workers, reviewers, barred=False, clocked=False):
        """`SEAT`'s own `c`, Fable orchestrating it, the highlight on Fable 5.1's mark."""
        self.home = Home()
        self.addCleanup(self.home.close)
        fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        if barred:      # codex loads the branch's own AGENTS.md: Astra never reviews
            manifest = fakes["codex"].manifest
            manifest.write_text(manifest.read_text().replace(
                "[instructions]\n", '[instructions]\nworkspace = ["AGENTS.md"]\n', 1))
        self.config = akconfig.write(self.home, MODELS)
        self.given = self.config.read_bytes()
        self.seat = Seat(self.home, SEAT, model="fable",
                         record={"workers": workers, "reviewers": reviewers})
        env = {"NO_COLOR": "1"}
        if clocked:
            self.clock = self.home.root / "clock"
            self.at(1000.0)
            env = {"COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.clock)}
        self.term = Terminal(self.home, "attach", "--overlay", size=(100, 30),
                             env={**env, "AGENTKIT_SESSION": SEAT})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        return self.term.wait(lambda screen: key_line(screen) == KEYS and "› Fable 5.1" in screen)

    def record(self):
        return json.loads((self.home.path / f".agentkit/state/session-{SEAT}.json").read_text())

    def saved(self, test):      # the seat's record once `test` holds of it
        self.term.wait(lambda _: test(self.record()))
        return self.record()

    def test_w_on_an_off_orchestrator_cell_continues_with_it_and_again_not(self):
        self.opened(["fable"], ["astra"])
        self.term.keys("Down", "w")         # Opus 5.5's orchestrator cell
        screen = self.term.wait(lambda screen: row(screen, "Opus 5.5")[:1] == ["[▒]"])
        self.assertEqual(key_line(screen), KEYS)
        record = self.saved(lambda record: "continue_with" in record)
        self.assertEqual(record["continue_with"], {"orchestrator": ["opus"]})
        self.assertEqual(record["orchestrator"], "fable")
        self.assertEqual(self.seat.typed(), "")
        self.assertEqual(self.config.read_bytes(), self.given)
        self.term.keys("w")
        self.term.wait(lambda screen: row(screen, "Opus 5.5")[:1] == ["[○]"])
        record = self.saved(lambda record: "opus" not in record["continue_with"]["orchestrator"])
        self.assertEqual(record["orchestrator"], "fable")

    def test_w_takes_a_main_builder_off_as_space_does_into_the_list(self):
        # Astra is barred: with Opus not reviewing, no reviewer is left that may
        self.opened(["fable", "opus"], ["astra", "opus"], barred=True)
        self.term.keys("Down", "Right", "w")        # Opus 5.5's builds mark, one of two
        self.term.wait(lambda screen: row(screen, "Opus 5.5")[1:2] == ["[▒]"])
        record = self.saved(lambda record: record.get("continue_with") == {"workers": ["opus"]})
        self.assertEqual(record["workers"], ["fable"])
        given = self.record()
        self.term.keys("Right", "Right", "w")       # its reviews mark: refused as Space is
        screen = self.term.wait("no allowed executor/reviewer pair")
        self.assertIn("[■]", row(screen, "Opus 5.5"))
        self.assertEqual(self.record(), given)

    def test_w_on_the_main_orchestrator_changes_nothing(self):
        # Press `w` alone and wait for its refusal shake before `Down`: a seat's `w` checks its
        # saved record under lock (menu.roles_saved), and a save past motion.WAIT drops queued keys.
        screen = self.opened(["fable"], ["astra"], clocked=True)
        self.at(1001.0)
        mark_col = lambda shown: next((line.index("●") for line in lines(shown)
                                       if "Fable 5.1" in line and "●" in line), None)
        col = mark_col(screen)
        given = self.record()
        self.term.keys("w")                 # on Fable 5.1's orchestrator mark: refused, shakes
        self.term.wait(lambda shown: mark_col(shown) == col - 1)
        self.at(1002.0)                     # past motion.SHAKE: back in place
        screen = self.term.wait(lambda shown: mark_col(shown) == col)
        shown = lines(screen)
        version = next(at for at, line in enumerate(shown) if line.strip().startswith("Version"))
        self.assertEqual([*filter(None, shown[version + 1:])], [KEYS])     # nothing said
        self.term.keys("Down")              # off it, once `w`'s save check has ended

        def opus_orch_selected():
            rows = looks(self.term.screen(colours=True, blank=True))
            opus = next((r for r in rows if plain(r).startswith("› Opus 5.5")), None)
            return bool(opus and cell_text(opus).strip() == "○" and col in lit(opus))

        screen = self.term.wait(lambda shown: (
            any(line.startswith("› Opus 5.5") for line in lines(shown))
            and row(shown, "Opus 5.5")[:1] == ["○"]
            and opus_orch_selected()
        ))
        self.assertEqual(row(screen, "Fable 5.1")[:1], ["●"])
        self.assertEqual(self.record(), given)
        self.assertEqual(self.config.read_bytes(), self.given)


if __name__ == "__main__":
    unittest.main()
