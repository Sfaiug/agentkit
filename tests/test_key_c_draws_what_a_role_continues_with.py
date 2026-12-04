"""On `c`, new seats' and a seat's own, a model a role's continue-with list names and its marks
do not reads `▒` in that role, in the accent as an on mark is, its effort beside it as a marked
one's; a model the list names that is also marked there reads marked.  Space on `▒` marks the
model, and on that mark takes it off, back to `▒`; neither writes the list.

The owner (1 Dec 2026): "be an option to say, hey I want the following main models, but if out
of usage, then continue with the following model/s", "visually understandable".  Black-box: the
program `AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py), its harnesses the
fakes of tests/fixtures/fakeadapter.py, judged by what the terminal shows and config.toml.
"""

import re
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import Terminal
from test_key_models_own_tables import MODELS as OWN, home_of

MODELS = {"fable": {"harness": "claude", "effort": "xhigh"},
          "astra": {"harness": "codex", "effort": "high"}}


def row(screen, label):
    return next((line for line in screen.split("\n") if label in line), "")


def marks(screen, label):
    """The orch, builds and reviews marks on `label`'s row."""
    return "".join(char for char in row(screen, label) if char in "●○■□▒")


def until(test):
    deadline = time.monotonic() + 30
    while not test():
        assert time.monotonic() < deadline, "never came"
        time.sleep(0.05)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class NewSeats(unittest.TestCase):
    """New seats' marks: fable orchestrates, builds and reviews; builders continue with astra,
    and with fable, which they are marked with."""

    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass", codex="pass")
        akconfig.write(self.home, MODELS, workers=["fable"], reviewers=["fable"],
                       extra='[defaults.continue_with]\nworkers = ["astra", "fable"]\n')
        self.term = Terminal(self.home, size=(100, 30))
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("Astra")     # its first draw: every row in it

    def read(self, key):
        return akconfig.read(self.home)["defaults"][key]

    def test_astra_s_builds_cell_reads_continue_with_in_the_accent_with_its_effort(self):
        screen = self.term.wait(lambda screen: marks(screen, "6 Astra") == "○▒□")
        self.assertIn("▒  ━━━───  high", row(screen, "6 Astra"))

        def accent():   # `▒` as `■` is and `○` is not: the page fades in, every mark alike first
            lit = self.term.screen(colours=True)
            found = [re.search(rf"\x1b\[([\d;]+)m {mark} ", row(lit, label)) for mark, label in
                     (("■", "Fable 5.1"), ("▒", "6 Astra"), ("○", "6 Astra"))]
            return all(found) and found[0][1] == found[1][1] != found[2][1]
        until(accent)

    def test_a_list_naming_a_main_mark_reads_main(self):
        self.term.wait(lambda screen: marks(screen, "Fable 5.1") == "●■■")

    def test_space_marks_it_main_and_again_takes_that_off_back_to_continue_with(self):
        self.term.keys("j", "Right", "Space")
        self.term.wait(lambda screen: marks(screen, "6 Astra") == "○■□")
        until(lambda: self.read("workers") == ["fable", "astra"])
        self.assertEqual(self.read("continue_with"), {"workers": ["astra", "fable"]})
        self.term.keys("Space")
        self.term.wait(lambda screen: marks(screen, "6 Astra") == "○▒□")
        until(lambda: self.read("workers") == ["fable"])
        self.assertEqual(self.read("continue_with"), {"workers": ["astra", "fable"]})


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class SeatsOwn(unittest.TestCase):
    def test_the_orchestrator_its_record_continues_with_reads_continue_with(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass")
        akconfig.write(home, MODELS)
        Seat(home, "acme-fix", model="fable",
             record={"continue_with": {"orchestrator": ["astra"]}})
        term = Terminal(home, "attach", "--overlay", size=(100, 30),
                        env={"NO_COLOR": "1", "AGENTKIT_SESSION": "acme-fix"})
        term.wait("esc leave")
        term.keys("c")
        term.wait("For  acme-fix")
        term.wait(lambda screen: marks(screen, "6 Astra") == "▒□□")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRuns(unittest.TestCase):
    def test_a_step_there_leaves_what_a_role_continues_with_unmarked_its_effort_following(self):
        """← on nova's row in use, or Space on its row at medium: nova's builds and reviews,
        which it continues with, follow its effort as an unmarked role's do."""
        for keys in (("Left",), ("Down", "Space")):
            with self.subTest(keys=keys), home_of([("now", 2, 1, {}), ("other", 2, 1, {
                    "orchestrator_effort": "medium"})]) as home:
                akconfig.write(home, OWN, orchestrator="nova", workers=["bolt"], reviewers=[
                    "crux"], extra='[defaults.continue_with]\nworkers = ["nova"]\n'
                                   'reviewers = ["nova"]\n')
                term = Terminal(home, size=(100, 30), env={"NO_COLOR": "1"})
                term.wait("esc leave")
                term.keys("c")
                term.wait("r your runs")
                term.keys("r")
                term.wait("○ Acme Nova 7 Plus medium")
                term.keys(*keys)
                term.wait("● Acme Nova 7 Plus medium")      # drawn once saved
                self.assertEqual({key: value for key, value in akconfig.read(home)["models"][
                    "nova"].items() if key.endswith("effort")}, {"effort": "medium"})


if __name__ == "__main__":
    unittest.main()
