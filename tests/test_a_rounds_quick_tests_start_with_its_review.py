"""A review meets its chosen groups on the verified commit, in a checkout of their own."""

import subprocess
import threading
import unittest
from unittest.mock import patch

from test_delivery_approval import FAIL, PASS, Approving
from fixtures.hand_in import submitting
from fixtures.sandbox import account_home
from agentkit import box, config, gate, gitcall, history, host, orch, prompts, round_tests, roundloop, suite_times, worker


class QuickTests(Approving):
    def setUp(self):
        super().setUp()
        self.root = self.lp.run_dir.parent
        self.enterContext(account_home(self.root))
        self.lp.turn_limit = 30
        self.enterContext(patch.object(suite_times, "handed", return_value='{"slow":10,"red":10}'))
        self.enterContext(patch.object(gate, "places", return_value=2))
        self.enterContext(patch.object(gate, "_piece_fits", return_value=True))

    def idle(self, named=None):
        runs = self.root / "runs.slice"
        home = runs / "acme.scope"
        home.mkdir(parents=True)
        (home / "memory.max").write_text("1000")
        (home / "memory.swap.max").write_text("max")
        quick = roundloop._QuickTests(self.lp, named, self.head)
        with patch.object(host, "cgroup_path", return_value=home), \
                patch.object(orch, "run_slice_cgroup", return_value=runs):
            quick.yield_cpu()
        return quick, home

    def test_idle_beside_the_runs_slice_then_back_in_the_run(self):
        quick, home = self.idle()
        self.assertEqual(quick.group.parent, self.root)
        self.assertEqual((quick.group / "cpu.idle").read_text(), "1")
        self.assertEqual((quick.group / "memory.max").read_text(), "1000")
        self.assertEqual((quick.group / "memory.swap.max").read_text(), "max")
        subprocess.run(quick.launch(["true"]), check=True)
        self.assertEqual((quick.group / "cgroup.procs").read_text().strip(), "0")
        (quick.group / "cgroup.procs").write_text("123")
        with patch.object(type(home), "rmdir"):
            quick.promote()
        self.assertEqual((home / "cgroup.procs").read_text(), "123")
        self.assertEqual(quick.launch(["true"]), ["true"])

    def test_idle_kill_survives_promotion_and_retry_has_the_full_budget(self):
        log, limits = [], []
        self.lp.state["memory_cap_mb"], self.lp.log = 1024, log.append
        config.STATE.mkdir(exist_ok=True)
        script = 'test -f retry || { touch retry; exit 137; }; cp "$AK_ONLY" "$AK_RAN"'
        quick, home = self.idle((script, ["a"]))
        limited, self.clock.monotonic = worker.limited, lambda: 0

        def attempt(cmd, limit, **kw):
            limits.append(limit)
            result = limited(cmd, limit, **kw)
            if quick.group:
                self.clock.monotonic = lambda: 3600
                (quick.group / "memory.events").write_text("oom_kill 1\n")
                quick.promote()
            return result

        with patch.object(type(home), "rmdir"), patch.object(gate, "time", self.clock), \
                patch.object(worker, "limited", attempt):
            ok, output = quick.run()
        self.assertTrue(ok, output)
        self.assertEqual(limits, [self.lp.done_when_limit] * 2)
        self.assertTrue(box.spilled(self.lp.wt).exists())
        self.assertEqual(sum("memory cap 1 GB hit" in line for line in log), 1)

    def test_tests_see_the_target_ref_and_origin_of_the_reviewed_checkout(self):
        gitconfig = self.root / "gitconfig"
        gitconfig.write_text("[clone]\n    defaultRemoteName = upstream\n")
        self.enterContext(patch.dict("os.environ", GIT_CONFIG_GLOBAL=str(gitconfig)))
        url = "https://example.org/acme/api"
        gitcall.git(self.lp.wt, "remote", "add", "origin", url)
        gitcall.git(self.lp.wt, "update-ref", "refs/remotes/origin/main", self.lp.base_sha)
        script = (f'test "$(git rev-parse origin/main)" = {self.lp.base_sha} && '
                  f'test "$(git remote get-url origin)" = {url} && cp "$AK_ONLY" "$AK_RAN"')
        with patch.object(round_tests, "chosen", return_value=(script, ["a"])), \
                patch.object(roundloop.turns, "call_retrying", side_effect=submitting(PASS)):
            self.assertEqual(roundloop.review(self.lp, "work", True, ""), "PASS")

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
