"""`w` on a seat's own `c` marks a model a role continues with, in that seat's record.

The owner, 1 Dec 2026, of the model selectors "in every role": "be an option to say, hey I want
the following main models, but if out of usage, then continue with the following model/s";
Space marks main, `w` continue with, on a seat's own `c` as on new seats'
(tests/test_key_w_marks_continue_with_on_c.py), the seat's record taking it and the seat never
moving.  Black-box, the program `AK_BIN` names as the menu over a seat
(tests/fixtures/akterm.py, tests/fixtures/akseat.py); fails against `/bin/false`.
"""

import json
import sys
from pathlib import Path
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import models_page

SEAT = "acme-fix"
KEYS = "  ↑↓←→ move   ␣ main   w ▒ continue with   esc back"     # on a mark
ORCH_KEYS = "  ↑↓←→ move   esc back"     # on the orchestrator in use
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
    def opened(self, workers, reviewers, workspace=None):
        """`SEAT`'s own `c`, Fable orchestrating it, the highlight on Fable 5.1's mark."""
        self.home = Home()
        self.addCleanup(self.home.close)
        fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        if workspace:       # what codex's manifest says it loads of a checkout
            manifest = fakes["codex"].manifest
            manifest.write_text(manifest.read_text().replace(
                "[instructions]\n", f"[instructions]\nworkspace = {workspace}\n", 1))
            self.harness_name = tomllib.loads(manifest.read_text())["name"]
        self.config = akconfig.write(self.home, MODELS)
        self.given = self.config.read_bytes()
        self.seat = Seat(self.home, SEAT, model="fable",
                         record={"workers": workers, "reviewers": reviewers})
        self.term = models_page(self, self.home, SEAT, env={"NO_COLOR": "1"})
        self.term.wait(lambda screen: key_line(screen) == ORCH_KEYS and "› Fable 5.1" in screen)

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
        # Astra's entry is malformed: with Opus not reviewing, no reviewer is left that may
        self.opened(["fable", "opus"], ["astra", "opus"], workspace='"AGENTS.md"')
        self.term.keys("Down", "Right", "w")        # Opus 5.5's builds mark, one of two
        self.term.wait(lambda screen: row(screen, "Opus 5.5")[1:2] == ["[▒]"])
        record = self.saved(lambda record: record.get("continue_with") == {"workers": ["opus"]})
        self.assertEqual(record["workers"], ["fable"])
        given = self.record()
        self.term.keys("Right", "Right", "w")       # its reviews mark: refused as Space is
        screen = self.term.wait(f"6 Astra cannot review: {self.harness_name}'s manifest has a malformed workspace entry")
        self.assertIn("[■]", row(screen, "Opus 5.5"))
        self.assertEqual(self.record(), given)

    def test_w_marks_a_reviewer_whose_harness_loads_the_checkouts_own_files(self):
        self.opened(["fable"], ["fable"], workspace='["AGENTS.md"]')
        self.term.keys("Down", "Down", "Right", "Right", "w")       # 6 Astra's reviews cell
        self.term.wait(lambda screen: "[▒]" in row(screen, "6 Astra")[2:])
        self.saved(lambda record: record.get("continue_with") == {"reviewers": ["astra"]})

    def test_w_on_the_main_orchestrator_changes_nothing(self):
        self.opened(["fable"], ["astra"])
        given = self.record()
        self.term.keys("w", "Down")         # on Fable 5.1's orchestrator mark, then off it
        screen = self.term.wait(lambda screen: row(screen, "Opus 5.5")[:1] == ["[○]"])
        self.assertEqual(row(screen, "Fable 5.1")[:1], ["●"])
        shown = lines(screen)
        version = next(at for at, line in enumerate(shown) if line.strip().startswith("Version"))
        self.assertEqual([*filter(None, shown[version + 1:])], [KEYS])     # nothing said
        self.assertEqual(self.record(), given)
        self.assertEqual(self.config.read_bytes(), self.given)


if __name__ == "__main__":
    unittest.main()
