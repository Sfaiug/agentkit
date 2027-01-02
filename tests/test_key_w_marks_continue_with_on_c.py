"""`w` on new seats' `c` marks a model a role continues with, drawn `▒`, and the key line says so.

The owner, 1 Dec 2026, of the model selectors "in every role": "be an option to say, hey I want
the following main models, but if out of usage, then continue with the following model/s";
Space marks main, `w` continue with.  `w` on an off cell puts the model in that role's
[defaults.continue_with] list, on `▒`, from its mark or its effort, takes it out; on a main
builds or reviews mark it takes the mark off as Space does, refused where Space is, and puts the
model in the list; on the one main orchestrator it changes nothing.  Black-box, the program
`AK_BIN` names in a person's terminal (tests/fixtures/akterm.py); fails against `/bin/false`.
"""

import sys
from pathlib import Path
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal

TAIL = "w ▒ continue with   a apply to current sessions   esc back"
KEYS = f"  ↑↓←→ move   ␣ main   {TAIL}"         # on a mark
ORCH_KEYS = "  ↑↓←→ move   ⏎ efforts   a apply to current sessions   esc back"   # on the orchestrator in use
STEP_KEYS = f"  ↑↓←→ move   ⏎ efforts   {TAIL}"    # on an effort
MODELS = {"fable": {"harness": "claude", "effort": "xhigh"}, "opus": "claude", "astra": "codex"}


def lines(screen):
    return [line.rstrip() for line in screen.replace("tab next tab   ", "").split("\n")]


def key_line(screen):
    return ([*filter(None, lines(screen))] or [""])[-1]


def row(screen, label):
    """A model's row past its label, word by word, or empty while a save's wait screen covers it
    (a save past motion.WAIT, as on a loaded host)."""
    line = next((line for line in lines(screen) if label in line), None)
    return line.split(label)[1].replace("]", "] ").split() if line else []


def under_version(screen):
    """What the page shows under its last row, or under its last model on a seat's own page,
    which has none, blank lines aside: the key line, after anything said."""
    shown = lines(screen)
    version = max((at for at, line in enumerate(shown)
                   if line.strip().startswith(("6 Astra", "Subscriptions"))), default=len(shown))
    return [*filter(None, shown[version + 1:])]


def loads(manifest, workspace):
    """Has `manifest` say its harness loads `workspace` of a checkout, where given; its name."""
    if workspace:
        manifest.write_text(manifest.read_text().replace(
            "[instructions]\n", f"[instructions]\nworkspace = {workspace}\n", 1))
    return tomllib.loads(manifest.read_text())["name"]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ContinueWith(unittest.TestCase):
    def opened(self, workers, reviewers, workspace=None):
        """New seats' `c`, Fable orchestrating."""
        self.home = Home()
        self.addCleanup(self.home.close)
        fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        self.harness_name = loads(fakes["codex"].manifest, workspace)
        akconfig.write(self.home, MODELS, workers=workers, reviewers=reviewers)
        self.term = Terminal(self.home, size=(100, 30), env={"NO_COLOR": "1"})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("c config")
        self.term.keys("c")
        self.term.wait(lambda screen: key_line(screen) == ORCH_KEYS)

    def defaults(self):
        return akconfig.read(self.home)["defaults"]

    def saved(self, test):      # config.toml once `test` holds of its [defaults]
        self.term.wait(lambda _: test(self.defaults()))

    def test_w_on_an_off_builds_cell_continues_with_it_and_again_from_its_effort_not(self):
        self.opened(["fable"], ["astra"])
        self.term.keys("Down", "Right", "w")        # Opus 5.5's builds cell
        # each part of the draw waited for: tmux may be read part way through it
        self.term.wait(lambda screen: row(screen, "Opus 5.5")[:2] == ["□", "[▒]"]
                       and len(row(screen, "Opus 5.5")) > 3     # its effort beside it
                       and key_line(screen) == KEYS.replace("main   ", "main   ⏎ efforts   "))
        self.saved(lambda defaults: "continue_with" in defaults)
        self.assertEqual(self.defaults(), {"orchestrator": "fable", "workers": ["fable"],
                                           "reviewers": ["astra"],
                                           "continue_with": {"workers": ["opus"]}})
        self.term.keys("Right")
        self.term.wait(lambda screen: key_line(screen) == STEP_KEYS)
        self.term.keys("w")
        self.term.wait(lambda screen: row(screen, "Opus 5.5") == ["□", "[□]", "□"])
        self.saved(lambda defaults: "opus" not in defaults["continue_with"]["workers"])
        self.assertEqual(self.defaults()["workers"], ["fable"])

    def test_w_takes_a_main_builder_off_as_space_does_into_the_list(self):
        # Astra's entry is malformed: with Opus not reviewing, no reviewer is left that may
        self.opened(["fable", "opus"], ["astra", "opus"], workspace='"AGENTS.md"')
        self.term.keys("Down", "Right", "w")        # Opus 5.5's builds mark, one of two
        self.term.wait(lambda screen: row(screen, "Opus 5.5")[1:2] == ["[▒]"])
        self.saved(lambda defaults: defaults.get("continue_with") == {"workers": ["opus"]})
        self.assertEqual(self.defaults()["workers"], ["fable"])
        given = (self.home.path / ".agentkit/config.toml").read_bytes()
        self.term.keys("Right", "Right", "w")       # its reviews mark: refused as Space is
        refused = f"6 Astra cannot review: {self.harness_name}'s manifest has a malformed workspace entry"
        self.term.wait(lambda screen: refused in screen and "[■]" in row(screen, "Opus 5.5"))
        self.assertEqual((self.home.path / ".agentkit/config.toml").read_bytes(), given)

    def test_w_marks_a_reviewer_whose_harness_loads_the_checkouts_own_files(self):
        self.opened(["fable"], ["fable"], workspace='["AGENTS.md"]')
        self.term.keys("Down", "Down", "Down", "Right", "Right", "w")   # 6 Astra's reviews cell
        self.term.wait(lambda screen: "[▒]" in row(screen, "6 Astra")[2:])
        self.saved(lambda defaults: defaults.get("continue_with") == {"reviewers": ["astra"]})

    def test_w_on_the_main_orchestrator_changes_nothing(self):
        self.opened(["fable"], ["astra"])
        given = (self.home.path / ".agentkit/config.toml").read_bytes()
        self.term.keys("w", "Down")         # on Fable 5.1's orchestrator mark, then off it
        self.term.wait(lambda screen: row(screen, "Opus 5.5")[:1] == ["[□]"]
                       and row(screen, "Fable 5.1")[:1] == ["■"]
                       and under_version(screen) == [KEYS])     # nothing said
        self.assertEqual((self.home.path / ".agentkit/config.toml").read_bytes(), given)


if __name__ == "__main__":
    unittest.main()
