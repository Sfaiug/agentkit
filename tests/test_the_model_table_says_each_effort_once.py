"""Each role shows its efforts beside its mark. Its list ticks them for that role alone.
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

    def ticked(self, **choices):
        """Waits for the seat's record to hold `choices`, and EFFORTS as they were."""
        path = self.home.path / ".agentkit/state/session-acme-fix.json"
        deadline = time.monotonic() + 30
        while [(now := json.loads(path.read_text())).get(key) for key in (
                "role_choices", "efforts")] != [choices, {"opus": EFFORTS}]:
            self.assertLess(time.monotonic(), deadline, now)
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

    def test_space_ticks_the_build_and_review_efforts(self):
        self.open()
        # past orch's effort, build's mark: xhigh on in its list, high off
        self.term.keys(*["Right"] * 3)
        self.term.tick("xhigh", "high")
        self.ticked(executor={"opus": ["xhigh"]})
        self.term.keys("Right", "Right")
        self.term.tick("max", "medium")
        self.term.wait(lambda screen: opus(screen).split()[-3:] == ["xhigh", "■", "max"])
        self.ticked(executor={"opus": ["xhigh"]}, reviewer={"opus": ["max"]})


if __name__ == "__main__":
    unittest.main()
