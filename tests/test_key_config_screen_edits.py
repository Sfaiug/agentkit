"""The `c` screen ticks an effort, moves a seat once asked, and ticks models in and out of config.

`c` is where the owner changes the models without opening a file: Space on a model's build
effort opens its list, each tick there saved to the seat's record at once, config.toml as it was; Space on another
model's orchestrator mark asks under the
matrix first, as the owner said on 24 Oct ("when pressing a different orch, it should ask me
to confirm. As this restarts the session."): Esc keeps the record and the pane as they were,
and `Restart` moves the seat, its record naming the new orchestrator and its tmux session running
that model's harness, config.toml as it was; and a harness's name
drops open the models its adapter lists, `□` one the config does not run: Space ticks
it in, `■`, config.toml rewritten at once, whole, with the menu's header, every other value
and an unknown key kept, the model under its provider, and out again, config.toml as it was.
Black-box: the program `AK_BIN` names, as the menu over a seat as ak leaves it
(tests/fixtures/akseat.py) in a person's terminal (tests/fixtures/akterm.py), its harnesses the
fakes of tests/fixtures/fakeadapter.py, judged by what the terminal shows, config.toml, the
seat's record and its pane; this test fails against `/bin/false`.  The terminal has no colour
(NO_COLOR), so the mark the keys are on is bracketed, `[○]`, where a colour terminal lights it.
"""

import json
import sys
from pathlib import Path
import time
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import models_page
from fixtures import akconfig, fakeadapter
from test_key_models_from_own_login import ticks

SEAT = "atoll-ask"
# `x_custom` is a key ak does not know; config.toml is the owner's, so a save must keep it.
MODELS = {"fable": {"harness": "claude", "effort": "xhigh", "x_custom": 1},
          "astra": {"harness": "codex", "effort": "high"}}
# what the claude adapter's `models` lists: a model the config does not run, then Fable, which it
# does
CATALOG = "m1\tModel One\tlow medium high\nclaude-fable-5-1\tFable 5.1\tlow medium high xhigh max"
HEADER = "# agentkit's config, written by the menu's `c` screen."
KEYS = "  ↑↓←→ move   ␣ main   w ▒ continue with   esc back"   # on a mark
ORCH_KEYS = "  ↑↓←→ move   esc back"   # on the orchestrator in use

def rows(screen):
    return [line.rstrip() for line in screen.split("\n")]


def key_line(screen):
    return next((line for line in reversed(rows(screen)) if line), "")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ConfigScreenEdits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        cls.fakes = fakeadapter.install(cls.home, claude="pass", codex="pass")
        cls.seat = Seat(cls.home, SEAT, model="fable", record={"workers": ["astra"]})
        cls.record = cls.home.path / ".agentkit" / "state" / f"session-{SEAT}.json"

    def setUp(self):
        # Each case starts from the same config and record, in a menu of its own: one reads
        # its harnesses' model lists once and keeps them.
        self.config = akconfig.write(self.home, MODELS, workers=["fable", "astra"])
        self.record.write_text(json.dumps(self.seat.record))
        self.given = tomllib.loads(self.config.read_text())
        self.term = models_page(self, self.home, SEAT, env={"NO_COLOR": "1"}, menu=lambda screen:
                                f"›  1   {SEAT}" in screen and "esc leave" in screen)
        self.term.wait(lambda screen: key_line(screen) == ORCH_KEYS and "› Fable 5.1" in screen)

    def test_a_build_effort_ticked_in_its_list_is_the_seat_s_record_s(self):
        self.term.keys("j", "Right", "Right")
        self.term.wait(lambda screen: "› 6 Astra              ○                         ■ high                    ■ high"
                       in rows(screen))
        self.term.tick("xhigh", "high")         # one on, then the other off
        self.term.wait(lambda screen: "› 6 Astra              ○                         ■ xhigh                   ■ high"
                       in rows(screen))
        self.assertEqual(json.loads(self.record.read_text())["role_choices"],
                         {"executor": {"astra": ["xhigh"]}})
        self.term.keys("Escape")
        self.term.wait(lambda screen: f"›  1   {SEAT}" in screen and "esc leave" in screen)
        self.assertEqual(tomllib.loads(self.config.read_text()), self.given)

    def pane(self):
        return self.home.tmux("display-message", "-p", "-t", f"={SEAT}:",
                              "#{pane_id} #{pane_pid}").out.strip()

    def asked(self, model):
        """Space on the highlighted orchestrator mark, and the question it asks under the rows."""
        self.term.keys("Space")
        return self.term.wait(lambda screen: f"  Restart {SEAT} on {model}?" in rows(screen)
                              and "  It starts a new conversation, handed the one it had."
                              in rows(screen) and "› ✓ Keep" in rows(screen)
                              and "  × Restart" in rows(screen))

    def test_another_model_s_orchestrator_mark_asks_and_moves_the_seat_on_move(self):
        # the command it opens astra with leaves the pane it runs in, writing nothing on it: a
        # Codex pane's text would be its composer's
        ran = self.fakes["codex"].dir / "astra-pane"
        ran.unlink(missing_ok=True)
        self.fakes["codex"].answer("interactive", f"sh -c 'echo $TMUX_PANE >{ran}; exec sleep 600'")
        # as Codex's adapter does: its TUI takes no conversation id of ak's making
        self.fakes["codex"].answer("interactive", "", 3, given=["new"])
        marked = "› 6 Astra             [○]                        ■ high                    ■ high"
        self.term.keys("j")
        self.term.wait(lambda screen: marked in rows(screen))
        pane, record = self.pane(), self.record.read_text()
        opened = len(self.fakes["codex"].calls("interactive"))
        # asked, nothing moved yet; Esc keeps the record, the pane and config.toml as they were
        self.asked("6 Astra")
        self.assertEqual((self.pane(), self.record.read_text()), (pane, record))
        self.term.keys("Escape")
        self.term.wait(lambda screen: key_line(screen) == KEYS and marked in rows(screen))
        self.assertEqual((self.pane(), self.record.read_text()), (pane, record))
        self.assertEqual(len(self.fakes["codex"].calls("interactive")), opened)
        self.assertFalse(ran.exists())
        self.assertEqual(tomllib.loads(self.config.read_text()), self.given)
        # asked again, and `Restart` moves it
        self.asked("6 Astra")
        self.term.keys("Down", "Enter")
        self.term.wait(lambda screen: "› 6 Astra             [●]high                    ■ high                    ■ high"
                       in rows(screen)
                       and "  Fable 5.1            ○                         □                         □" in rows(screen)
                       and key_line(screen) == ORCH_KEYS)
        now = json.loads(self.record.read_text())
        self.assertEqual((now["orchestrator"], now["workers"]), ("astra", ["astra"]))
        # the seat's pane runs what Codex's adapter says opens astra, in place of Fable's harness
        deadline = time.monotonic() + 30
        while not (ran.exists() and ran.read_text().endswith("\n")):    # written whole
            self.assertLess(time.monotonic(), deadline, "the seat never ran astra's harness")
            time.sleep(0.2)
        pane = self.home.tmux("display-message", "-p", "-t", f"={SEAT}:", "#{pane_id}").out
        self.assertEqual(ran.read_text().strip(), pane.strip())
        self.assertEqual(self.fakes["codex"].calls("interactive")[-1]["argv"][:2],
                         ["gpt-6-astra", "high"])
        self.assertEqual(tomllib.loads(self.config.read_text()), self.given)
        # back on Fable, as the other cases find the seat
        self.term.keys("k")
        self.asked("Fable 5.1")
        self.term.keys("Down", "Enter")
        self.term.wait(lambda screen: "› Fable 5.1           [●]xhigh                   □                         □"
                       in rows(screen))
        self.assertEqual(json.loads(self.record.read_text())["orchestrator"], "fable")

    def test_models_ticks_a_model_its_harness_lists_in_and_out(self):
        self.fakes["claude"].answer("models", CATALOG)
        self.term.keys("Escape")
        self.term.wait("c config")
        self.term.keys("c")
        self.term.drop("Claude Code")
        # what it lists asked of it behind the list
        self.term.wait(lambda screen: ticks(screen) == ["□ Model One", "■ Fable 5.1"])
        self.term.keys("Up", "Space")
        self.term.wait("│[■]Model One")
        text = self.config.read_text()
        self.assertTrue(text.startswith(HEADER), text)
        models = tomllib.loads(text)["models"]
        # at the effort of its harness's first model, as near as it goes, under the name it is
        # listed by, which its id, `M1`, does not say
        self.assertEqual(models["model-one"], {"harness": "claude", "model": "m1",
                                               "effort": "high", "provider": "anthropic",
                                               "label": "Model One"})
        self.assertEqual({name: models[name] for name in MODELS}, self.given["models"])
        self.term.keys("Space")
        self.term.wait("│[□]Model One")
        self.assertEqual(tomllib.loads(self.config.read_text()),
                         {**self.given, "removed_models": {"model-one": ["anthropic", "claude", "m1"]}})
        self.assertTrue(self.fakes["claude"].calls("models"))

if __name__ == "__main__":
    unittest.main()
