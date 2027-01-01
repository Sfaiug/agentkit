"""A review meets its chosen groups on the verified commit, in a checkout of their own."""

import errno
import json
import os
import subprocess
import threading
import time
import unittest
from contextlib import closing, nullcontext
from unittest.mock import patch

from test_delivery_approval import FAIL, PASS, Approving
from test_round_on_helper_starts_only_while_it_can import AWAY
from fixtures.hand_in import submitting
from fixtures.sandbox import account_home
from agentkit import (activity, box, check_activity, config, deliver, gate, gitcall, helper, history,
                      host, menu, orch, prompts, record, round_tests, roundloop, run, suite_times, worker)

PIECE_FITS = gate._piece_fits


class QuickTests(Approving):
    def setUp(self):
        super().setUp()
        self.root = self.lp.run_dir.parent
        self.enterContext(account_home(self.root))
        self.lp.turn_limit = 30
        self.enterContext(patch.object(host, "cpu_count", return_value=2))
        self.enterContext(patch.object(suite_times, "snapshot", return_value=("acme", '{"slow":10,"red":10}')))
        self.enterContext(patch.object(gate, "places", return_value=2))
        self.enterContext(patch.object(gate, "_piece_fits", return_value=True))

    def idle(self, named=None):
        runs = self.root / "runs.slice"
        home = runs / "acme.scope"
        home.mkdir(parents=True, exist_ok=True)
        (home / "memory.max").write_text("1000")
        (home / "memory.swap.max").write_text("max")
        quick = roundloop._QuickTests(self.lp, named, self.head)
        with patch.object(host, "cgroup_path", return_value=home), \
                patch.object(orch, "run_slice_cgroup", return_value=runs):
            quick.yield_cpu()
        return quick, home

    def test_idle_beside_the_runs_slice_then_ahead_of_it_until_they_end(self):
        stopped, held = self.root / "chosen-0-stopped", self.root / f"chosen-{os.getpid()}-held"
        stopped.mkdir(), held.mkdir()
        quick, home = self.idle()
        self.assertEqual((stopped.exists(), held.exists()), (False, True))
        self.assertEqual(quick.group.parent, self.root)
        self.assertEqual((quick.group / "cpu.idle").read_text(), "1")
        self.assertEqual((quick.group / "memory.max").read_text(), "1000")
        self.assertEqual((quick.group / "memory.swap.max").read_text(), "max")
        subprocess.run(quick.launch(["true"]), check=True)
        self.assertEqual((quick.group / "cgroup.procs").read_text().strip(), "0")
        quick.promote()
        self.assertEqual((quick.group / "cpu.idle").read_text(), "0")
        self.assertEqual((quick.group / "cpu.weight").read_text(), "1000")
        self.assertIn(str(quick.group), quick.launch(["true"]))
        group = quick.group
        (group / "cgroup.procs").write_text("123")
        (group / "io.stat").write_text("8:0 wbytes=4096\n259:1 rbytes=13 wbytes=8192\n")
        (home / "io.stat").write_text("8:0 wbytes=512\n")
        with patch.dict(os.environ, AK_CGROUP_ROOT=str(self.root)), patch.object(quick.lp, "log") as log, \
                patch.object(type(home), "rmdir", side_effect=[OSError(errno.EBUSY, "busy"), None]) as remove:
            quick.close()
            quick.close()
        self.assertEqual(remove.call_count, 2)
        log.assert_not_called()
        log.file_only.assert_called_once_with(
            f"disk writes ({group.name}, cumulative bytes written): 8:0=4096 259:1=8192")
        self.assertEqual((home / "cgroup.procs").read_text(), "123")
        self.assertEqual(quick.launch(["true"]), ["true"])

    def test_cancelled_group_closes_without_counters_or_when_logging_fails(self):
        for counters in (False, True):
            quick, home = self.idle()
            quick.cancel()
            (quick.group / "cgroup.procs").write_text("")
            if counters:
                (quick.group / "io.stat").write_text("8:0 wbytes=1\n")
            with patch.dict(os.environ, AK_CGROUP_ROOT=str(self.root)), patch.object(quick.lp, "log") as log, \
                    patch.object(type(home), "rmdir") as remove:
                log.file_only.side_effect = OSError(errno.ENOSPC, "full")
                quick.close()
            self.assertEqual(log.file_only.call_count, int(counters))
            remove.assert_called_once()
            self.assertIsNone(quick.group)

    def test_speculative_group_needs_spare_cpu_before_approval(self):
        quick, _home = self.idle(("suite", ["slow"]))
        mgr = f"user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service"
        cg_root = self.root / "cg"
        scope = cg_root / mgr / "runs.slice" / "acme.scope"
        scope.mkdir(parents=True)
        (scope / "cpu.weight").write_text("1\n")
        member = self.root / "cgroup"
        member.write_text(f"0::/{scope.relative_to(cg_root)}\n")
        base_env = {"AK_CGROUP_FILE": str(member), "AK_CGROUP_ROOT": str(cg_root)}
        def env(readings):
            return {**base_env, "AK_HOST_READINGS": json.dumps(readings)}

        with patch.object(gate, "_reserve", return_value=0), \
                patch.object(helper, "places", return_value=0):
            # Repro: managed low-weight controller has no priority reading, yet host is saturated.
            saturated = {"cpus": 18, "procs_running": 188, "free_mb": 8192}
            with patch.dict(os.environ, env(saturated)):
                self.assertIsNone(host.cpu_room())
                self.assertTrue(PIECE_FITS(.7, 110, None, waited=False))
                self.assertFalse(PIECE_FITS(.7, 110, None, waited=False, group=quick.group))
                self.assertTrue(PIECE_FITS(.7, 110, None, waited=True, group=quick.group))

            # Measured CPUs, requested cost, explicit cpu_wanted, memory protection, invalid data.
            for readings, cost, want in (
                ({"cpus": 18, "procs_running": 18, "free_mb": 8192}, .7, False),
                ({"cpus": 18, "procs_running": 17, "free_mb": 8192}, .7, True),
                ({"cpus": 18, "procs_running": 17, "free_mb": 8192}, 1.5, False),
                ({"cpus": 4, "procs_running": 4, "free_mb": 8192}, .7, False),
                ({"cpus": 4, "procs_running": 3, "free_mb": 8192}, .7, True),
                ({"cpus": 4, "procs_running": 3, "free_mb": 8192}, 1.5, False),
                ({"nproc": 8, "procs_running": 7, "free_mb": 8192}, .7, True),
                ({"cpus": 18, "cpu_wanted": 18, "free_mb": 8192}, .7, False),
                ({"cpus": 18, "cpu_wanted": 17, "free_mb": 8192}, .7, True),
                ({"cpus": 18, "cpu_wanted": None, "procs_running": 188, "free_mb": 8192}, .7, True),
                ({"cpus": 18, "procs_running": 0, "free_mb": 50}, .7, False),
                ({"free_mb": 8192}, .7, True),
                ({"cpus": 18, "free_mb": 8192}, .7, True),
                ({"procs_running": 188, "free_mb": 8192}, .7, True),
                ({"cpus": 0, "procs_running": 188, "free_mb": 8192}, .7, True),
                ({"cpus": -4, "procs_running": 188, "free_mb": 8192}, .7, True),
                ({"cpus": "bad", "procs_running": 188, "free_mb": 8192}, .7, True),
                ({"cpus": 18, "procs_running": None, "free_mb": 8192}, .7, True),
                ({"cpus": 18, "procs_running": -1, "free_mb": 8192}, .7, True),
                ({"cpus": 18, "procs_running": "bad", "free_mb": 8192}, .7, True),
            ):
                with self.subTest(readings=readings, cost=cost), patch.dict(os.environ, env(readings)), \
                        patch.object(host, "_procs_running", side_effect=AssertionError("real /proc")):
                    self.assertIs(PIECE_FITS(cost, 110, None, waited=False, group=quick.group), want)

            # Live /proc/stat: top-weight controller can reclaim a yielding sibling; idle group cannot.
            proc = self.root / "proc"
            proc.mkdir()
            peer = scope.parent / "peer.scope"
            peer.mkdir()
            (peer / "cpu.weight").write_text("1\n")
            (peer / "cgroup.threads").write_text("4242\n")
            task = proc / "4242" / "task" / "4242"
            task.mkdir(parents=True)
            (task / "stat").write_text("4242 (acme) R 1 " + "0 " * 26 + "0\n")
            (scope / "cpu.weight").write_text(f"{host.CPU_WEIGHT_MAX}\n")
            (proc / "stat").write_text("procs_running 4\n")
            with patch.dict(os.environ, base_env), \
                    patch.object(host, "PROC", proc), \
                    patch.object(os, "cpu_count", return_value=4), \
                    patch.object(host, "cpu_count", return_value=4), \
                    patch.object(host, "host_readings", return_value={"free_mb": 8192}), \
                    patch.object(host.time, "sleep") as sleep:
                os.environ.pop("AK_HOST_READINGS", None)
                self.assertEqual(host.cpu_room(), 1)
                self.assertTrue(PIECE_FITS(.7, 110, None, waited=False))
                sleep.reset_mock()
                self.assertFalse(PIECE_FITS(.7, 110, None, waited=False, group=quick.group))
                (proc / "stat").write_text("procs_running 3\n")
                self.assertTrue(PIECE_FITS(.7, 110, None, waited=False, group=quick.group))
                (scope / "cpu.weight").write_text("1\n")
                (proc / "stat").write_text("procs_running 4\n")
                self.assertIsNone(host.cpu_room())
                self.assertFalse(PIECE_FITS(.7, 110, None, waited=False, group=quick.group))
                for stat_text in ("cpu 0 0 0 0\n", "procs_running -1\n", "procs_running bad\n"):
                    (proc / "stat").write_text(stat_text)
                    self.assertTrue(PIECE_FITS(.7, 110, None, waited=False, group=quick.group))
                (proc / "stat").write_text("procs_running 1\n")
                with patch.object(os, "cpu_count", return_value=None):
                    self.assertTrue(PIECE_FITS(.7, 110, None, waited=False, group=quick.group))
                sleep.assert_not_called()

            # Scheduler flow 1: saturated host defers speculative piece until CPU relief.
            (scope / "cpu.weight").write_text("1\n")
            decisions, seen = [], []
            def relief_fits(*args, **kw):
                fit = PIECE_FITS(*args, **kw)
                decisions.append((kw.get("waited"), fit))
                if len(decisions) == 1:
                    self.assertEqual(seen, [])
                    os.environ["AK_HOST_READINGS"] = json.dumps(
                        {"cpus": 18, "procs_running": 17, "free_mb": 8192})
                return fit
            def run_group(*_args, only, **_kw):
                seen.extend(only)
                return True, ""
            with patch.dict(os.environ, env(saturated)), \
                    patch.object(gate, "GATE_POLL", 0), \
                    patch.object(roundloop, "CHOSEN_STOP_POLL", 0.01), \
                    patch.object(gate, "_piece_fits", side_effect=relief_fits), \
                    patch.object(gate, "run_done_when", side_effect=run_group):
                ok, text = quick.run()
            self.assertTrue(ok, text)
            self.assertFalse(quick.promoted.done())
            self.assertEqual((decisions[0], decisions[-1], seen), ((False, False), (False, True), ["slow"]))

            # Scheduler flow 2: approval proceeds even while the host stays saturated.
            quick2, _ = self.idle(("suite", ["slow", "red"]))
            decisions2, seen2 = [], []
            def approve_fits(*args, **kw):
                fit = PIECE_FITS(*args, **kw)
                decisions2.append((kw.get("waited"), fit))
                if len(decisions2) == 1:
                    self.assertEqual(seen2, [])
                    quick2.promote()
                return fit
            def run_group2(*_args, only, **_kw):
                seen2.extend(only)
                return True, ""
            with patch.dict(os.environ, env(saturated)), \
                    patch.object(gate, "_piece_fits", side_effect=approve_fits), \
                    patch.object(gate, "run_done_when", side_effect=run_group2):
                ok, text = quick2.run()
            self.assertTrue(ok, text)
            self.assertEqual(decisions2, [(False, False), (True, True)])
            self.assertCountEqual(seen2, ["slow", "red"])

    def test_idle_cpu_is_asked_only_before_approval_where_turns_leave_no_place(self):
        for places, idle, last, approved, asked in (
                (0, True, True, False, True), (0, False, True, True, True), (0, True, False, True, True),
                (2, False, True, False, False)):
            quick, _home = self.idle(("suite", ["slow"]))
            starts, polls = [], []
            def fits(*_args, waited, strict, **_kw):
                self.assertIs(strict, not waited and not places)
                return waited or last
            def group(*_args, **_kw):
                starts.append(quick.promoted.done())
                return True, ""
            def poll(*args, wait=roundloop.wait, **kw):
                if not starts and not polls:
                    polls.append(1)
                    if approved:
                        quick.promote()
                return wait(*args, **kw)
            with self.subTest(places=places, idle=idle, last=last), \
                    patch.object(gate, "places", return_value=places), \
                    patch.object(gate, "idle_piece_fits", return_value=idle) as ask, \
                    patch.object(gate, "_piece_fits", side_effect=fits), \
                    patch.object(helper, "places", return_value=0), \
                    patch.object(gate, "selected_piece", side_effect=lambda *_, **_kw: nullcontext((None, "closed", None))), \
                    patch.object(roundloop, "wait", poll), \
                    patch.object(gate, "run_done_when", side_effect=group):
                ok, text = quick.run()
                self.assertTrue(ok, text)
                self.assertEqual((starts, ask.call_count), ([approved], int(asked)))
                if asked:
                    self.assertEqual(ask.call_args.args[2:], (0, quick.group))

    def test_approved_groups_wait_for_room_under_the_cap_of_the_group_they_run_in(self):
        quick, _home = self.idle(("suite", ["slow", "red"]))
        # Full throughout: rewriting these beside the check would let it read an empty file.
        for name in ("memory.max", "memory.current"):
            (quick.group / name).write_text(str(1000 << 20))
        (quick.group / "memory.stat").write_text("inactive_file 0\nactive_file 0\n")
        quick.promote()
        decided, seen = threading.Event(), []
        def fits(*args, **kw):
            fit = PIECE_FITS(*args, **kw)
            if not fit:
                decided.set()
            return fit
        def group(*_args, **_kw):
            seen.append("start")
            if len(seen) > 1:
                decided.set()
            self.assertTrue(decided.wait(15))
            seen.append("end")
            return True, ""
        with patch.object(host, "host_readings", return_value={"free_mb": 8192}), \
                patch.object(gate, "_reserve", return_value=0), \
                patch.object(helper, "places", return_value=0), \
                patch.object(gate, "_piece_fits", side_effect=fits), \
                patch.object(gate, "run_done_when", side_effect=group):
            ok, text = quick.run()
        self.assertTrue(ok, text)
        self.assertEqual(seen, ["start", "end"] * 2)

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

    def test_rejected_review_does_not_make_a_checkout_for_checks_waiting_on_approval(self):
        waiting = threading.Event()

        def defer(quick):
            # A host unable to yield CPU waits for approval or cancellation.
            wait = quick.ready.wait

            def blocked():
                waiting.set()
                wait()

            quick.ready.wait = blocked

        def reject(*args, **kw):
            self.assertTrue(waiting.wait(20))
            return FAIL

        with patch.object(round_tests, "chosen", return_value=("suite", ["slow"])), \
                patch.object(roundloop._QuickTests, "yield_cpu", defer), \
                patch.object(roundloop.turns, "call_retrying", side_effect=submitting(reject)), \
                patch.object(roundloop, "_check_checkout") as checkout, \
                patch.object(roundloop, "chosen_tests") as chosen:
            self.assertEqual(roundloop.review(self.lp, "work", True, ""), "FAIL")
        checkout.assert_not_called()
        chosen.assert_not_called()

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


class OnceApproved(Approving):
    def setUp(self):
        super().setUp()
        self.lp.state.update(repo=str(self.lp.wt), scope="acme", **record.process_owner())
        self.lp.write = lambda: record.save_state(self.lp.run_dir, self.lp.state)
        self.enterContext(patch.object(deliver.landing, "start_line"))
        self.lp.write()
        self.weights = ["idle"]
        def weigh(unit, name, value, log):
            self.assertEqual((unit, name), ("acme.scope", "CPUWeight"))
            self.weights.append(value)
            return True
        self.enterContext(patch.object(run, "set_property", weigh))
        self.enterContext(patch.object(host, "process_cgroup", return_value="/acme.scope"))
        self.enterContext(patch.object(host, "cpu_count", return_value=3))
        self.enterContext(patch.object(host, "cpu_room", return_value=1))
        self.enterContext(patch.object(gate, "_reserve", return_value=0))
        self.memory = self.enterContext(patch.object(host, "host_readings", return_value={"free_mb": 8192}))
        self.away = self.enterContext(patch.object(helper, "places", return_value=0))
        self.path = gate.suite_cost("suite", self.lp.wt, self.lp.run_dir)[0]
        gate.write_suite_cost(self.path, {"mem_mb": 501, "quiet": [7]})

    def check(self, times, group, reviewer, places):
        with patch.object(suite_times, "snapshot", return_value=("acme", json.dumps(times))), \
                patch.object(gate, "places", side_effect=places), \
                patch.object(gate, "run_done_when", side_effect=group), \
                patch.object(round_tests, "chosen", return_value=("suite", list(times))), \
                patch.object(roundloop.turns, "call_retrying", side_effect=submitting(reviewer)):
            return roundloop.review(self.lp, "work", True, "")

    def test_full_host_starts_all_groups_on_approval_and_a_new_commit_needs_fresh_approval(self):
        full, meet, starts = threading.Event(), threading.Barrier(3, timeout=15), []
        def group(*args, only, **_kw):
            starts.append((only, self.weights[-1]))
            self.assertTrue(run.weighs_first(record.read_state(self.lp.run_dir)))
            meet.wait()
            return True, ""
        def reviewer(*args, **_kw):
            self.assertTrue(full.wait(15))
            self.assertEqual(self.weights[-1], "idle")
            self.assertFalse(run.weighs_first(record.read_state(self.lp.run_dir)))
            return PASS
        self.assertEqual(self.check(dict.fromkeys("abcd", 10), group, reviewer,
                                    lambda *_: full.set() or 0), "PASS")
        top = host.CPU_WEIGHT_MAX
        self.assertCountEqual(starts, [(["a", "d"], top), (["b"], top), (["c"], top)])
        self.assertEqual(self.weights, ["idle", top])
        lp = self.lp
        lp.rounds = 3
        lp.state.update(branch="main", base_sha=lp.base_sha, delivery_origin_digest="saved")
        gitcall.git(lp.wt, "checkout", "-b", "target", lp.base_sha)
        gitcall.git(lp.wt, "commit", "--allow-empty", "-m", "advance target")
        tip = gitcall.git(lp.wt, "rev-parse", "HEAD")
        origin = str(lp.wt.parent / "origin.git")
        gitcall.git(lp.wt, "init", "--bare", "-b", "main", origin)
        gitcall.git(lp.wt, "remote", "add", "origin", origin)
        gitcall.git(lp.wt, "push", "origin", "target:main")
        gitcall.git(lp.wt, "checkout", "main")
        def verify(loop):
            self.assertEqual(self.weights[-1], top)
            self.assertEqual(gitcall.git(loop.wt, "rev-parse", "HEAD^"), tip)
            with gitcall.moving_head():
                gitcall.git(loop.wt, "commit", "--allow-empty", "-m", "regenerated")
            loop.validation = gitcall.commit_identity(loop.wt)
            return True, ""
        with patch.object(deliver, "_origin_ready", return_value=True), \
                patch.object(roundloop, "verify_work", side_effect=verify), \
                patch.object(round_tests, "chosen", return_value=None), \
                patch.object(roundloop.turns, "call_retrying", side_effect=submitting(reviewer)), \
                patch.object(deliver, "_merges_ahead", return_value=(False, "")):
            self.assertFalse(deliver.join_line(lp, lp.upstream, self.fail))
        self.assertEqual(lp.state["state"], "waiting")
        self.assertEqual(self.weights, ["idle", top, "idle", top, "idle"])
        self.assertFalse(run.weighs_first(record.read_state(lp.run_dir)))

    def advance_target(self):
        git = lambda *args, **kw: gitcall.git(self.lp.wt, *args, **kw)    # noqa: E731
        moved = git("mktree", data=f"100644 blob {git('rev-parse', 'HEAD:api.py')}\tmoved\n")
        tip = git("commit-tree", moved, "-p", self.lp.base_sha, "-m", "advance target")
        git("update-ref", "refs/remotes/origin/main", tip)

    def test_the_helper_check_on_the_new_target_replaces_reviewing_after_approval(self):
        lp = self.lp
        lp.state.update(state="running")
        lp.every, lp.save = ["own"], lp.write
        self.clock.now = time.time()
        self.advance_target()
        queued, finished = threading.Event(), threading.Event()

        def observe(action, reason):
            state = record.read_state(lp.run_dir)
            self.assertEqual(state["step"], "reviewer")
            deadline = time.monotonic() + 10
            while True:
                task = menu.task_projection(state, run_dir=lp.run_dir)
                if task.reason == reason or time.monotonic() >= deadline:
                    self.assertEqual((task, task.reason), ((1, action), reason))
                    return
                time.sleep(.01)

        def reviewer(*_a, **_kw):
            observe("moving", "reviewing")
            return PASS

        def chosen(*_a, snapshot, **_kw):
            self.assertTrue(queued.wait(15))
            with (subprocess.Popen(["cat"], stdin=subprocess.PIPE) as sibling,
                  check_activity.worker_command(lp.run_dir, snapshot, "ak@acme.example.test") as (running, _)):
                running(sibling.pid)
                observe("moving", "running tests on acme")
            finished.set()
            return True, ""

        def launch(*_a, on_wait, on_child, **_kw):
            observe("waiting", "waiting for tests")
            with subprocess.Popen(["cat"], stdin=subprocess.PIPE) as client:
                on_wait()
                observe("waiting", gate.GATE_WAIT)
                queued.set()
                self.assertTrue(finished.wait(15))
                observe("waiting", gate.GATE_WAIT)
                on_child(client.pid)
                observe("moving", "running tests on acme-mac")
            observe("waiting", "waiting for tests")
            return 0, "", False

        away = AWAY._replace(alias="ak@acme-mac.example.test")
        with (patch.object(gitcall, "fetch", return_value=(0, "")),
              patch.object(helper, "start", return_value=(away, "")), patch.object(helper, "finish"),
              patch.object(worker, "limited", side_effect=launch) as command):
            verdict = self.check({"a": 10}, chosen, reviewer, lambda *_: 1)
            self.assertEqual(verdict, "PASS")
        command.assert_called_once()
        self.assertEqual(activity.current(lp.run_dir), [])

    def test_own_checks_run_on_the_newest_target_beside_the_chosen_tests_and_count_for_that_tree(self):
        lp, git, ran = self.lp, lambda *args, **kw: gitcall.git(self.lp.wt, *args, **kw), []
        lp.every, lp.step, meet = ["own"], lambda _: None, [threading.Barrier(2, timeout=15).wait] * 2
        def group(cmds, cwd, *_args, **_kw):
            if meet:
                meet.pop()()
            ran.extend([(cwd / "moved").exists()] * (cmds == ["own"]))
            return True, ""
        self.advance_target()
        with patch.object(gitcall, "fetch", return_value=(0, "")):
            self.assertEqual(self.check({"a": 10}, group, lambda *_args, **_kw: PASS, lambda *_: 1), "PASS")
        for change, runs in (("rebase", "origin/main"), 1), (("revert", "--no-edit", "HEAD"), 2):
            git(*change)
            with patch.object(gate, "run_done_when", side_effect=group):
                self.assertTrue(roundloop.verify_work(lp)[0])
            self.assertEqual(ran, [True] * runs)

    def test_chosen_tests_that_fail_start_no_further_own_check(self):
        lp, real = self.lp, gate.run_done_when
        lp.every, lp.step, lp.turn_limit = ["sleep 60", "sleep 61"], lambda _: None, 30
        self.advance_target()
        def begun():
            with closing(history._connect(readonly=True)) as db:
                return [cmd for cmd, in db.execute("select command from checks where kind='done-when'")]
        def group(cmds, *args, **kw):
            if cmds == lp.every:
                return real(cmds, *args, **kw)
            until = time.monotonic() + 15
            while not begun() and time.monotonic() < until:
                time.sleep(.05)
            return False, "FAIL  red"
        with patch.object(gitcall, "fetch", return_value=(0, "")):
            self.assertEqual(self.check({"a": 10}, group, lambda *_args, **_kw: PASS, lambda *_: 1), "FAIL")
        self.assertEqual(set(begun()), {"sleep 60"})

    def test_a_pass_after_rebase_does_not_promote_the_line_fixer(self):
        lp = self.lp
        lp.context = "context"
        deliver.prioritize(lp)
        def fix(*args, **_kw):
            self.assertEqual(self.weights, ["idle", host.CPU_WEIGHT_MAX, "idle"])
            self.assertFalse(run.weighs_first(record.read_state(lp.run_dir)))
            raise record.StopRequested("cut off")
        with patch.object(roundloop, "execute", fix), self.assertRaises(record.StopRequested):
            roundloop.fix_final_check(lp, lp.upstream, "FAIL t/api.py")

    def test_one_idle_group_then_only_memory_holds_back_a_sibling_and_red_yields(self):
        gate.write_suite_cost(self.path, {"chosen_mb": [81, 60]})
        self.memory.return_value = {"free_mb": 162}
        first, second, third, finished = (threading.Event() for _ in range(4))
        def group(*args, only, **_kw):
            if only == ["a"]:
                self.assertEqual(self.weights[-1], "idle")
                first.set()
                self.assertTrue(second.wait(15))
                finished.set()
            elif only == ["b"]:
                self.assertEqual(self.weights[-1], host.CPU_WEIGHT_MAX)
                second.set()
                self.assertTrue(third.wait(15))
            else:
                self.assertTrue(finished.is_set())
                third.set()
            return only != ["b"], "failed"
        def reviewer(*args, **_kw):
            self.assertTrue(first.wait(15))
            self.assertFalse(second.is_set())
            host.cpu_room.return_value = 0
            return PASS
        self.assertEqual(self.check(dict.fromkeys("abc", 10), group, reviewer, lambda *_: 1), "FAIL")
        self.assertEqual(self.weights, ["idle", host.CPU_WEIGHT_MAX, "idle"])

    def test_a_peak_above_the_cap_still_allows_one_approved_group_at_a_time(self):
        gate.write_suite_cost(self.path, {"chosen_mb": [990]})
        self.memory.return_value = {"free_mb": 900}
        self.clock.monotonic = lambda: self.clock.now
        self.clock.sleep = lambda seconds: setattr(self.clock, "now", self.clock.now + seconds)
        starts = []
        def group(cmds, cwd, log, artifacts, limit, *args, only, **_kw):
            starts.append((only, self.weights[-1]))
            return limit > 0, ""
        self.assertEqual(self.check({"a": 10, "b": 10}, group, PASS, lambda *_: 0), "PASS")
        self.assertEqual(starts, [(["a"], host.CPU_WEIGHT_MAX), (["b"], host.CPU_WEIGHT_MAX)])

    def test_interrupted_approval_keeps_the_dispute_for_the_pending_review(self):
        from test_blocking_gate import BlockingGate
        case = BlockingGate()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.disputed()
        case.lp.state.update(scope="acme")
        case.lp.save()
        with patch.object(round_tests, "chosen", return_value=("suite", ["a"])), \
                patch.object(roundloop, "chosen_tests", side_effect=record.StopRequested("cut off")), \
                self.assertRaises(record.StopRequested):
            case.review(["concede", "api.py:2", "The flag is correct."])
        self.assertEqual(self.weights, ["idle", host.CPU_WEIGHT_MAX, "idle"])
        case.lp.state = record.read_state(case.directory)
        self.assertEqual(case.lp.state["review_pending"]["round"], 2)
        self.assertEqual([row["what"] for row in prompts.dispute_rows(case.lp)], ["flag is wrong"])
        self.assertNotIn("disputes", case.lp.state)

    def test_local_group_peaks_price_both_hosts_and_age_out(self):
        def boxed(*args, used, only, ran, **_kw):
            ran.extend(only)
            used["peak_mb"] = int(only[0])
            return 0, "", False
        def groups(tests):
            quick = roundloop._QuickTests(self.lp, ("suite", tests), self.head)
            quick.promote()
            with patch.object(worker, "boxed", side_effect=boxed), \
                    patch.object(suite_times, "snapshot", return_value=("acme", json.dumps(dict.fromkeys(tests, 10)))):
                ok, text = quick.run()
                self.assertTrue(ok, text)
            return self.away.call_args.args[1]
        self.assertEqual(groups(["305"]), 501)
        self.assertEqual(groups(["81", "90"]), 305)
        cost = gate.read_suite_cost(self.path)
        self.assertCountEqual(cost["chosen_mb"], [305, 81, 90])
        gate.write_suite_cost(self.path, {"chosen_mb": cost["chosen_mb"] + [80] * 17})
        self.assertEqual(groups(["85"]), 305)
        self.away.return_value = 1
        with patch.object(helper, "start", return_value=(None, "full")) as start:
            self.assertEqual(groups(["75"]), 90)
        self.assertEqual(start.call_args.args[1], 90)
        cost = gate.read_suite_cost(self.path)
        self.assertEqual((len(cost["chosen_mb"]), cost["quiet"], cost["mem_mb"]), (20, [7], 501))


if __name__ == "__main__":
    unittest.main()
