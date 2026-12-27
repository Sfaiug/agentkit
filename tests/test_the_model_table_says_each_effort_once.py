"""Each role shows its efforts beside its mark. Space steps one effort for that role alone.
Black-box against AK_BIN on a seat's models page, with fake harnesses.
"""

import json
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import models_page

EFFORTS = {"effort": "low", "exec_effort": "high", "review_effort": "medium"}


def opus(screen):
    return next(line for line in screen.splitlines()
                if line.lstrip("› ").startswith("Opus 5.5"))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class EffortBesideMark(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        akconfig.write(self.home, ["opus"])
        fakeadapter.install(self.home, claude="pass", codex="pass")

    def open(self, **choices):
        Seat(self.home, "acme-fix", record={"reviewers": ["opus"], "efforts": {"opus": EFFORTS},
                                            "role_choices": choices})
        self.term = models_page(self, self.home, "acme-fix", env={"NO_COLOR": "1"})
        return self.term.wait(lambda screen: "esc back" in screen and "› Opus" in screen)

    def stepped_to(self, **efforts):
        """Waits for the seat's record to hold EFFORTS with `efforts` changed."""
        path = self.home.path / ".agentkit/state/session-acme-fix.json"
        deadline = time.monotonic() + 30
        while json.loads(path.read_text())["efforts"]["opus"] != {**EFFORTS, **efforts}:
            self.assertLess(time.monotonic(), deadline, path.read_text())
            time.sleep(0.05)

    def test_each_mark_has_its_role_s_effort_after_it_and_no_effort_column(self):
        opened = self.open()
        self.assertEqual(opus(opened).replace("]", "] ").split()[3:], [
            "[●]", "low", "■", "high", "■", "medium"])
        heads = [line.split() for line in opened.split("\n") if line.split()[:1] == ["orchestrates"]]
        self.assertEqual(heads, [["orchestrates", "builds", "reviews"]])

    def test_three_neighbours_and_a_gap(self):
        opened = self.open(executor={"opus": ["low", "medium", "high"]},
                           reviewer={"opus": ["low", "high", "xhigh", "max"]})
        self.assertEqual(" ".join(opus(opened).split()),
                         "› Opus 5.5 [●]low ■ low – high ■ low, high – max")
        self.term.resize(52, 30)
        self.term.wait(lambda screen: "■ 3 efforts" in opus(screen) and "■ 4 efforts" in opus(screen))

    def test_space_steps_the_build_and_review_efforts(self):
        self.open()
        self.term.keys("Right", "Right", "Right", "Space")    # past orch's effort, build's mark
        self.term.wait(lambda screen: "xhigh" in opus(screen))
        self.term.keys("Right", "Right", "Space", "Space", "Space")
        self.term.wait(lambda screen: opus(screen).split()[-1] == "max")
        self.term.keys("Escape")        # the page applies both as it closes
        self.stepped_to(exec_effort="xhigh", review_effort="max")


if __name__ == "__main__":
    unittest.main()
