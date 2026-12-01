"""A reading another reader published first is still looked at by the seat's own look.

Another reader (`orch.explain`, as `ak orch why` runs it) publishes the seat's word and
`word_from` without running the seat's own look (`watch.hook_look`).  The wrapper's `Looks`
checks both `word_from` and `looked_from` (`watch.unseen`), so the seat's own look still runs
once on a reading another reader published first, never runs again on redraws or later reads of
that same reading, and still runs when another reader published a passing screen B and the pane
returned to A.
"""

import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import orch, watch  # noqa: E402
import test_live_status  # noqa: E402

WRAPPER = REPO / "tools/idle-compact.py"
FIXTURES = REPO / "tests/fixtures"

spec = importlib.util.spec_from_file_location("idle_compact", WRAPPER)
idle_compact = importlib.util.module_from_spec(spec)
spec.loader.exec_module(idle_compact)


class AnotherReaderPublishedFirst(unittest.TestCase):
    def setUp(self):
        self.seat = test_live_status.LiveStatus()
        self.seat.setUp()
        self.addCleanup(lambda: self.assertTrue(self.seat.doCleanups()))

    def looks(self, harness="claude"):
        """The seat's `Looks`, its look `watch.hook_look` in-process, each one counted."""
        made = []

        def look(wait=True):
            made.append(wait)
            watch.hook_look("herdr")
        with patch.object(idle_compact.threading.Thread, "start"):
            looks = idle_compact.Looks("herdr", harness, "/fake/agentkit-test", "%7", look=look)
        looks.read = lambda: self.seat.pane.return_value
        return looks, made

    def show(self, name):
        self.seat.pane.return_value = (FIXTURES / name).read_text(encoding="utf-8")

    def test_a_reading_orch_explain_published_is_looked_at_once_and_not_again_on_redraws(self):
        looks, made = self.looks()
        # A new reading that `orch.explain` publishes before the wrapper checks: one check
        # starts one look, though `word_from` already matches the pane.
        self.show("claude-question-pane.txt")
        orch.explain(self.seat.seat, self.seat.cfg)
        before = watch.seat_read("herdr")
        self.assertEqual(before["word"], "needs you")
        self.assertIsNotNone(before.get("word_from"))
        self.assertIsNone(before.get("looked_from"))
        looks.check()
        self.assertEqual(made, [True])
        after = watch.seat_read("herdr")
        self.assertEqual(after["looked_from"], after["word_from"])
        # Once the seat's own look has run on that reading: a redraw, `orch.explain` again,
        # and another check start no look.
        looks.check()
        orch.explain(self.seat.seat, self.seat.cfg)
        looks.check()
        self.assertEqual(made, [True])
        # The same holds when `looked_from` already held an earlier reading A and `orch.explain`
        # publishes a new reading B before the wrapper checks.
        self.show("claude-prompt-pane.txt")
        orch.explain(self.seat.seat, self.seat.cfg)
        self.assertNotEqual(watch.seat_read("herdr")["word_from"],
                            watch.seat_read("herdr")["looked_from"])
        looks.check()
        self.assertEqual(made, [True, True])
        looks.check()
        orch.explain(self.seat.seat, self.seat.cfg)
        looks.check()
        self.assertEqual(made, [True, True])

    def test_returning_to_looked_reading_a_after_orch_explain_published_b_is_looked_at(self):
        looks, made = self.looks()
        self.show("claude-prompt-pane.txt")
        looks.check()
        self.assertEqual(made, [True])
        self.assertEqual(watch.seat_read("herdr")["word"], "idle")
        # Another reader publishes a passing screen B while `looked_from` stays A.
        self.show("claude-question-pane.txt")
        orch.explain(self.seat.seat, self.seat.cfg)
        self.assertEqual(watch.seat_read("herdr")["word"], "needs you")
        # Back on A: `word_from` still holds B, so one check starts one look and restores A.
        self.show("claude-prompt-pane.txt")
        looks.check()
        self.assertEqual(made, [True, True])
        record = watch.seat_read("herdr")
        self.assertEqual(record["word"], "idle")
        self.assertEqual(record["word_from"], record["looked_from"])


if __name__ == "__main__":
    unittest.main()
