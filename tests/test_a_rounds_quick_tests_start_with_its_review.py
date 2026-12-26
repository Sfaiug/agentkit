"""A review meets its chosen groups on the verified commit, in a checkout of their own."""

import os
import threading
import unittest
from unittest.mock import patch

from test_delivery_approval import FAIL, Loop
from fixtures.hand_in import submitting
from fixtures.sandbox import Sandbox
from agentkit import gate, history, prompts, round_tests, roundloop, suite_times, worker


class QuickTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"AGENTKIT_RUN": "", "AK_PARENT_RUN": "",
                                                        "AK_RUN_LOG": "", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        self.lp = lp = Loop(self.root)
        lp.turn_limit = 30
        history.start_run(lp.run_dir.name, repo="acme")
        self.stack.enter_context(patch.object(suite_times, "handed", return_value='{"slow":10,"red":10}'))
        self.stack.enter_context(patch.object(gate, "places", return_value=2))
        self.stack.enter_context(patch.object(gate, "_piece_fits", return_value=True))

    def test_failed_review_keeps_finished_red_and_stops_its_sibling(self):
        lp, red = self.lp, threading.Event()
        script = ('t=$(cat "$AK_ONLY"); touch generated; echo "$t" >"$AK_RAN"; '
                  'if [ "$t" = slow ]; then touch running; exec sleep 60; fi; '
                  'until test -f running; do sleep .05; done; echo "FAIL  red broke"; echo red >"$AK_FAILED"; exit 1')
        run = gate.run_done_when

        def group(commands, cwd, *args, **kw):
            result = run(commands, cwd, *args, **kw)
            if kw.get("only") == ["red"]:
                red.set()
            return result

        def reviewer(*args, **kw):
            self.assertTrue(red.wait(20))
            self.assertTrue(list(lp.run_dir.glob("*/checkout/running")))
            self.assertFalse((lp.wt / "generated").exists())
            self.assertNotIn("red broke", args[2])
            return FAIL

        with patch.object(round_tests, "chosen", return_value=(script, ["slow", "red"])), \
                patch.object(gate, "run_done_when", side_effect=group), \
                patch.object(roundloop.turns, "call_retrying", side_effect=submitting(reviewer)):
            self.assertEqual(roundloop.review(lp, "work", True, ""), "FAIL")
        self.assertIn("wrong answer", lp.findings)
        self.assertIn("FAIL  red broke", prompts.overridden_section(lp.state, with_log=True))
        self.assertFalse(history.check_passed(lp.run_dir.name, "chosen", lp.validation["head_sha"]))
        self.assertEqual(worker.run_pids(worker.run_marker(lp.run_dir.name)), [])


if __name__ == "__main__":
    unittest.main()
