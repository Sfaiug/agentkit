"""A builder the tick's stall handover puts in place starts its own conversation.

`ak run resume` taking the round from its saved builder records it (`staffing.handed_from`), and
the tick's stall handover records it the same way before it resumes the run: nova hangs, the
tick hands its build to bolt, and bolt's turn carries no session argument and its prompt the
note that nova began the round.  So it is where bolt and nova are one harness and model id under
two providers, which would otherwise resume nova's conversation.  dash finds one defect, and the
round bolt fixes it in is bolt's own: its prompt carries no such note.  Where bolt cannot run,
runs dry or fails twice before it builds, reef takes the round over told nova began it; nova
taking it back, under another name at another effort, is told nothing of itself.  Black-box and boxed, on the staging of
tests/test_key_a_stalled_builder_keeps_no_builder_out_of_its_handover.py.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import BOXED, REAL_TMUX, rerun_boxed
from test_key_a_stalled_builder_keeps_no_builder_out_of_its_handover import stage

FINDING = {"hand_in": [["finding", "retry.txt:1", "fixture defect", "an old value remains",
                        "--run", "test ! -f retry.txt || ! grep -qx hello retry.txt"], ["done"]]}
FIX = {"write": {"retry.txt": "fixed\n"}, "commit": "fix retry file", "hand_in": [["done"]]}
NOTE = "## Another model started this round"
CANNOT_RUN = {"exit": 2, "stderr": "The model gpt-acme was not found. Try a different model.\n"}


class Handover:
    harness = None

    @classmethod
    def builds(cls):
        """bolt's turns, round 1's and round 2's: a hung turn, killed, logs no call."""
        return [turn for turn in cls.fakes[cls.harness].runs() if turn["role"] != "reviewer"]

    def test_bolt_starts_its_own_conversation_told_nova_began_the_round(self):
        self.assertEqual(self.resumed["stalls"][-1]["action"], "resumed with handover to bolt")
        turn = self.builds()[0]
        self.assertEqual((turn["role"], turn["argv"][5:]), ("executor", []))
        self.assertIn(f"{NOTE}\nnova began this round", Path(turn["argv"][3]).read_text())

    def test_the_round_bolt_fixes_in_is_its_own(self):
        self.assertEqual((self.state["state"], len(self.state["round_summaries"])), ("pass", 2))
        turn = self.builds()[1]
        self.assertIn("round-2", Path(turn["argv"][3]).parts)
        self.assertNotIn(NOTE, Path(turn["argv"][3]).read_text())


@unittest.skipUnless(REAL_TMUX and BOXED, "no tmux, or no bwrap able to box the test here")
class AnotherHarness(Handover, unittest.TestCase):
    harness = "codex"

    @classmethod
    def setUpClass(cls):
        stage(cls, {"nova": "claude", "bolt": "codex", "dash": "codex"},
              lambda hung: {"claude": hung, "codex": ["work", FINDING, FIX, "pass"]})


@unittest.skipUnless(REAL_TMUX and BOXED, "no tmux, or no bwrap able to box the test here")
class OneModelUnderTwoProviders(Handover, unittest.TestCase):
    """bolt is nova's harness and model id on dash's provider, of dash's lab as in the staging."""
    harness = "claude"

    @classmethod
    def setUpClass(cls):
        stage(cls, {"nova": "claude", "bolt": {"harness": "claude", "model": "nova",
                                               "provider": "openai"}, "dash": "codex"},
              lambda hung: {"claude": [hung, hung, "work", FIX], "codex": [FINDING, "pass"]})


class BoltHandsOver:
    """reef, then nova, after bolt; dash, alone on its provider, reviews whoever builds."""
    bolt = None

    @classmethod
    def setUpClass(cls):
        stage(cls, {"bolt": "codex", "reef": "muse", "nova": "claude",
                    "dash": {"harness": "codex", "provider": "acme"}},
              lambda hung: {"claude": hung, "codex": [*cls.bolt, "pass"], "muse": "work"},
              "--exec", "nova")

    def test_reef_takes_the_round_over_told_nova_began_it(self):
        self.assertEqual([(move["from"], move["to"]) for move in self.state["executor_history"]],
                         [("nova", "bolt"), ("bolt", "reef")])
        [turn] = self.fakes["muse"].runs()
        self.assertEqual((turn["role"], turn["argv"][5:]), ("executor", []))
        self.assertIn(f"{NOTE}\nnova began this round", Path(turn["argv"][3]).read_text())


@unittest.skipUnless(REAL_TMUX and BOXED, "no tmux, or no bwrap able to box the test here")
class BoltCannotRun(BoltHandsOver, unittest.TestCase):
    bolt = [CANNOT_RUN]


@unittest.skipUnless(REAL_TMUX and BOXED, "no tmux, or no bwrap able to box the test here")
class BoltRunsDry(BoltHandsOver, unittest.TestCase):
    bolt = ["dead"]


@unittest.skipUnless(REAL_TMUX and BOXED, "no tmux, or no bwrap able to box the test here")
class BoltFailsTwice(BoltHandsOver, unittest.TestCase):
    bolt = ["flaky", "flaky"]


@unittest.skipUnless(REAL_TMUX and BOXED, "no tmux, or no bwrap able to box the test here")
class NovaTakesTheRoundBack(unittest.TestCase):
    """bolt cannot run, and nova-deep, nova's provider and model id at another effort, is the
    builder left: on nova's provider, the tick's handover passed it over."""

    @classmethod
    def setUpClass(cls):
        stage(cls, {"nova-deep": {"harness": "claude", "model": "nova", "effort": "xhigh"},
                    "nova": "claude", "bolt": "codex",
                    "dash": {"harness": "codex", "provider": "acme"}},
              lambda hung: {"claude": [hung, hung, "work"], "codex": [CANNOT_RUN, "pass"]},
              "--exec", "nova")

    def test_nova_is_told_nothing_of_itself(self):
        self.assertEqual([(move["from"], move["to"]) for move in self.state["executor_history"]],
                         [("nova", "bolt"), ("bolt", "nova-deep")])
        [turn] = self.fakes["claude"].runs()
        self.assertEqual((turn["role"], turn["argv"][:2]), ("executor", ["nova", "xhigh"]))
        self.assertNotIn(NOTE, Path(turn["argv"][3]).read_text())


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()
