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
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_config_matrix import RIGHT, Screen, down

SEAT = "acme-fix"
KEYS = "  ↑↓←→ move   ␣ main   w ▒ continue with   r your runs   esc back"     # on a mark
MODELS = {"fable": "claude", "opus": "claude", "astra": "codex"}


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def key_line(screen):
    return [*filter(None, lines(screen))][-1]


def row(screen, label):
    """A model's row past its label, word by word."""
    return next(line for line in lines(screen) if label in line).split(label)[1].split()


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ContinueWithOnASeat(unittest.TestCase):
    def opened(self, workers, reviewers, settings=None):
        """`SEAT`'s own `c`, Fable orchestrating it, the highlight on Fable 5.1's mark."""
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass", codex="pass")
        self.config = akconfig.write(self.home, MODELS, settings=settings)
        self.given = self.config.read_bytes()
        self.seat = Seat(self.home, SEAT, model="fable",
                         record={"workers": workers, "reviewers": reviewers})
        self.term = Terminal(self.home, "attach", "--overlay", size=(100, 30),
                             env={"NO_COLOR": "1", "AGENTKIT_SESSION": SEAT})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait(lambda screen: key_line(screen) == KEYS and "› Fable 5.1" in screen)

    def record(self):
        return json.loads((self.home.path / f".agentkit/state/session-{SEAT}.json").read_text())

    def saved(self, test):      # the seat's record once `test` holds of it
        self.term.wait(lambda _: test(self.record()))
        return self.record()

    def test_w_on_an_off_orchestrator_cell_continues_with_it_and_again_not(self):
        self.opened(["fable"], ["astra"])
        self.term.keys("Down", "w")         # Opus 5.5's orchestrator cell
        screen = self.term.wait(lambda screen: row(screen, "Opus 5.5")[0] == "[▒]")
        self.assertEqual(key_line(screen), KEYS)
        record = self.saved(lambda record: "continue_with" in record)
        self.assertEqual(record["continue_with"], {"orchestrator": ["opus"]})
        self.assertEqual(record["orchestrator"], "fable")
        self.assertEqual(self.seat.typed(), "")
        self.assertEqual(self.config.read_bytes(), self.given)
        self.term.keys("w")
        self.term.wait(lambda screen: row(screen, "Opus 5.5")[0] == "[○]")
        record = self.saved(lambda record: "opus" not in record["continue_with"]["orchestrator"])
        self.assertEqual(record["orchestrator"], "fable")

    def test_w_takes_a_main_builder_off_as_space_does_into_the_list(self):
        # Astra is off: with Opus not reviewing, no reviewer is left that can run
        self.opened(["fable", "opus"], ["astra", "opus"],
                    {"models_off": [akconfig.SHIPPED["astra"]["model"]]})
        self.term.keys("Down", "Right", "w")        # Opus 5.5's builds mark, one of two
        self.term.wait(lambda screen: row(screen, "Opus 5.5")[1] == "[▒]")
        record = self.saved(lambda record: record.get("continue_with") == {"workers": ["opus"]})
        self.assertEqual(record["workers"], ["fable"])
        given = self.record()
        self.term.keys("Right", "Right", "w")       # its reviews mark: refused as Space is
        screen = self.term.wait("no allowed executor/reviewer pair")
        self.assertIn("[■]", row(screen, "Opus 5.5"))
        self.assertEqual(self.record(), given)

    def test_w_on_the_main_orchestrator_changes_nothing(self):
        self.opened(["fable"], ["astra"])
        given = self.record()
        self.term.keys("w", "Down")         # on Fable 5.1's orchestrator mark, then off it
        screen = self.term.wait(lambda screen: row(screen, "Opus 5.5")[0] == "[○]")
        self.assertEqual(row(screen, "Fable 5.1")[0], "●")
        shown = lines(screen)
        version = next(at for at, line in enumerate(shown) if line.strip().startswith("Version"))
        self.assertEqual([*filter(None, shown[version + 1:])], [KEYS])     # nothing said
        self.assertEqual(self.record(), given)
        self.assertEqual(self.config.read_bytes(), self.given)


class AsTheRecordStands(unittest.TestCase):
    """`w` decides on the seat's record as it stands when the key is read: Fable 5.1's mark,
    drawn off, made main by another window's save as `w` is read, is refused as that mark is,
    the list as it was (tests/test_config_matrix.py's child on a pty, Astra logged out)."""

    def pressed(self, column, since):
        hook = f"""
def read_key(*args, read=terminal.read_key, **kwargs):
    key = read(*args, **kwargs)
    if key and key.name == "char" and key.char == "w":
        config.update_session(session, **{since!r})
    return key
terminal.read_key = read_key
with closing("""
        screen = Screen(self, child=down("astra").replace("with closing(", hook, 1))
        shown = screen.through(RIGHT * column + b"w")
        self.assertEqual({key: screen.record()[key] for key in since}, since)
        self.assertNotIn("continue_with", screen.record())
        return [line.strip() for line in shown]

    def test_the_orchestrator_made_main_is_refused_unsaid(self):
        self.assertEqual(self.pressed(0, {"orchestrator": "fable"})[-3:],
                         ["Version 2816 · 2026-09-29", "", KEYS.strip()])

    def test_a_builder_made_main_taking_off_leaves_no_pair_so_refused(self):
        self.assertIn("no allowed executor/reviewer pair",
                      self.pressed(1, {"workers": ["fable", "astra"], "reviewers": ["opus"]}))


if __name__ == "__main__":
    unittest.main()
