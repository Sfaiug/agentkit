"""A review meets its chosen groups on the verified commit, in a checkout of their own."""

import subprocess
import threading
import unittest
from unittest.mock import patch

from test_delivery_approval import FAIL, Approving
from fixtures.hand_in import submitting
from fixtures.sandbox import account_home
from agentkit import gate, history, host, orch, prompts, round_tests, roundloop, suite_times, worker


class QuickTests(Approving):
    def setUp(self):
        super().setUp()
        self.root = self.lp.run_dir.parent
        self.enterContext(account_home(self.root))
        self.lp.turn_limit = 30
        self.enterContext(patch.object(suite_times, "handed", return_value='{"slow":10,"red":10}'))
        self.enterContext(patch.object(gate, "places", return_value=2))
        self.enterContext(patch.object(gate, "_piece_fits", return_value=True))

    def test_idle_beside_the_runs_slice_then_back_in_the_run(self):
        runs = self.root / "runs.slice"
        home = runs / "acme.scope"
        home.mkdir(parents=True)
        for name in ("memory.max", "memory.swap.max"):
            (home / name).write_text("1000")
        quick = roundloop._QuickTests(self.lp, None, None)
        with patch.object(host, "cgroup_path", return_value=home), \
                patch.object(orch, "run_slice_cgroup", return_value=runs):
            quick.yield_cpu()
        self.assertEqual(quick.group.parent, runs.parent)
        self.assertEqual((quick.group / "cpu.idle").read_text(), "1")
        subprocess.run(quick.launch(["true"]), check=True)
        self.assertEqual((quick.group / "cgroup.procs").read_text().strip(), "0")
        (quick.group / "cgroup.procs").write_text("123")
        with patch.object(type(home), "rmdir"):
            quick.promote()
        self.assertEqual((home / "cgroup.procs").read_text(), "123")
        self.assertEqual(quick.launch(["true"]), ["true"])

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
