"""Delivery lock contention is waiting, not silence. Offline, with this process as the worker."""

from contextlib import ExitStack, redirect_stdout
import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import (activity, config, deliver as delivery, gitcall, handback, host, menu, record, run,
                      status, terminal, transitions, turns, watch)


class DeliveryWait(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-delivery-wait-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AGENTKIT_SESSION": "",
            "AGENTKIT_RUN_DIR": ""}))
        self.stack.enter_context(patch.object(gitcall, "git", return_value="base"))
        config.ensure_dirs()
        directory = config.RUNS / "acme-waiter"
        directory.mkdir()
        (directory / "log.txt").touch()
        state = {"run_id": directory.name, "state": "running", **record.process_owner(),
                 "repo": str(self.root / "acme"), "rounds": 3, "base": "origin/main"}
        self.lp = SimpleNamespace(state=state, run_dir=directory, wt=self.root / "acme",
                                  base_sha="base", log=lambda _: None)
        self.lp.write = lambda: record.save_state(directory, state)
        self.lp.write()

    def age_files(self):
        old = time.time() - 3600
        for path in self.lp.run_dir.rglob("*"):
            os.utime(path, (old, old))
        return old

    def watch_bar(self):
        lp = self.lp
        lp.state.update(step="merge", step_at=time.time(), launched_session="acme")
        lp.write()
        clock = self.stack.enter_context(patch.object(time, "time", return_value=time.time()))
        moves = []

        def draw(name):
            task = menu.task_projection(record.read_state(lp.run_dir), run_dir=lp.run_dir)
            moves.append((name, task[1], task.reason, tuple(record.held_locks())))

        # Draw at the exact handoff, before the next simulated poll advances the clock.
        self.stack.enter_context(patch.object(threading.Thread, "start", threading.Thread.run))
        self.stack.enter_context(patch.object(handback, "redress_seat", draw))
        return clock, moves

    def test_delivery_retry_and_a_required_check_from_queued_to_running(self):
        lp = self.lp
        lp.target = "main"
        lp.state.update(delivery_sha="a" * 40)
        clock, moves = self.watch_bar()
        lp.state["launched_session"] = "stale"
        rules = [[{"type": "required_status_checks", "parameters": {
            "required_status_checks": [{"context": "build", "integration_id": 1}]}}]]
        classic = {"data": {"repository": {"ref": {"branchProtectionRule": None}}}}
        def check(name, status):
            return {"id": 1, "name": name, "app": {"id": 1}, "status": status,
                    "conclusion": "success" if status == "completed" else None}
        checks = [[{"check_runs": [check("build", step), check("other", "in_progress")]}]
                  for step in ("queued", "queued", "in_progress", "completed")]
        seen = []

        def pause(seconds):
            seen.extend(menu.own_tasks([(lp.run_dir, record.read_state(lp.run_dir))]))
            self.assertEqual(moves[-1][1], seen[-1][1])
            clock.return_value += seconds

        with patch.object(time, "sleep", pause), \
                patch.object(delivery, "gh_json", side_effect=[(v, "") for v in [rules, classic, *checks]]):
            delivery._wait_out(lp, 60)
            delivery._wait_out(lp, 300)
            self.assertEqual(delivery.checks(lp, "https://github.com/acme/widget/pull/1"), (True, ""))
        self.assertEqual(seen, [(2, "waiting")] * 4 + [(2, "moving")])
        merging = ("acme", "moving", "merging", ())
        retry = [("acme", "waiting", "GitHub retry", ()), merging]
        self.assertEqual(moves, retry * 2 + [("acme", "waiting", "waiting for checks", ()), merging])

    def test_mergeability_polls_redraw_after_an_allowance_retry(self):
        lp = self.lp
        lp.state.update(merge_method="rebase", delivery_origin="acme", delivery_sha="a" * 40,
                        review={"head_sha": "a" * 40})
        clock, moves = self.watch_bar()

        def answers():
            yield 1, "Pull Request is not mergeable"
            yield 0, "UNKNOWN"
            yield 0, "UNKNOWN"
            turns.run_wait(lp.run_dir, 60)
            yield 0, "UNKNOWN"
            yield 0, "CLEAN"
            yield 0, ""

        def pause(seconds):
            self.assertEqual(watch.loop_wait(record.read_state(lp.run_dir)), clock.return_value + seconds)
            clock.return_value += seconds

        with patch.object(time, "sleep", pause), patch.object(gitcall, "gh", side_effect=answers()), \
                patch.object(delivery, "require_review_pass"), patch.object(delivery, "merged", return_value=True):
            self.assertTrue(delivery.do_merge(lp, "https://github.com/acme/widget/pull/1", "origin/main"))
        self.assertEqual(moves, [("acme", "waiting", "waiting for GitHub", ()),
                                 ("acme", "waiting", "waiting to retry", ()),
                                 ("acme", "moving", "merging", ()),
                                 ("acme", "waiting", "waiting for GitHub", ()),
                                 ("acme", "moving", "merging", ())])

    def test_harness_swap_renews_each_deadline_but_redraws_once_each_way(self):
        lp = self.lp
        clock, moves = self.watch_bar()
        end = clock.return_value + 3 * turns.SWAP_POLL
        sleeps = []

        def pause(seconds):
            sleeps.append(seconds)
            clock.return_value += seconds
            self.assertEqual(watch.loop_wait(record.read_state(lp.run_dir)), clock.return_value)

        answers = [(127, "", None, False, False), (0, "Done.", "sess-1", False, False)]
        with patch.object(time, "sleep", pause), patch.object(turns.update, "swap_end", return_value=end), \
                patch.object(turns.worker, "turn", side_effect=answers):
            turns.call_retrying(config.load(), "opus", "body", self.root, lp.run_dir / "round-1" / "executor",
                                "executor", None, lp.log)
        self.assertEqual(sleeps, [turns.SWAP_POLL] * 3)
        self.assertEqual([move[1] for move in moves], ["waiting", "moving"])

    def test_run_wait_redraws_only_for_its_recorded_owner(self):
        lp = self.lp
        clock, moves = self.watch_bar()

        def pause(seconds):
            clock.return_value += seconds

        with patch.object(time, "sleep", pause), patch.dict(os.environ, AGENTKIT_SESSION="other"):
            turns.run_wait(lp.run_dir, 60)
            with patch.object(record.Record, "flush", side_effect=OSError):
                delivery._wait_out(lp, 60)
            for change in (dict(launched_session=""), dict(pid=os.getpid() + 1),
                           dict(process_identity=dict(lp.state["process_identity"], ticks=-1))):
                record.save_state(lp.run_dir, {**lp.state, **change})
                delivery._wait_out(lp, 60)
            (lp.run_dir / "run.json").unlink()
            turns.run_wait(lp.run_dir, 60)
        self.assertEqual(moves, [("acme", "waiting", "waiting to retry", ()),
                                 ("acme", "moving", "merging", ())])

    def test_resume_follows_a_seat_rename_but_never_a_replaced_process(self):
        lp = self.lp
        clock, moves = self.watch_bar()
        birth = lp.state["process_identity"]

        def change_owner(seconds):
            with record.record(lp.run_dir) as state:
                state.update(launched_session="build", **replacement)
            clock.return_value += seconds

        # Without /proc/stat the boot ID and per-process start ticks still identify the worker.
        with patch.object(host, "process_identity", return_value=None), \
                patch.object(time, "sleep", change_owner):
            replacement = {}
            delivery._wait_out(lp, 60)
            self.assertEqual(moves, [("acme", "waiting", "GitHub retry", ()),
                                     ("build", "moving", "merging", ())])
            for replacement in (dict(pid=os.getpid() + 1), dict(process_identity=None),
                                dict(process_identity=dict(birth, ticks=birth["ticks"] - 1)),
                                dict(process_identity=dict(birth, boot="previous"))):
                lp.write()
                moves.clear()
                delivery._wait_out(lp, 60)
                self.assertEqual(moves, [("acme", "waiting", "GitHub retry", ())], replacement)

    def test_slow_or_broken_bar_cannot_delay_a_retry_or_hide_a_stop(self):
        lp = self.lp
        lp.state.update(launched_session="acme")
        lp.write()
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()

        def draw(name):
            entered.set()
            release.wait(5)
            finished.set()
            raise RuntimeError("no display")

        def pause(seconds):
            self.assertTrue(entered.wait(5))
            self.assertFalse(finished.is_set())
            raise record.StopRequested

        with patch.object(handback, "redress_seat", draw), patch.object(time, "sleep", pause):
            try:
                with self.assertRaises(record.StopRequested):
                    delivery._wait_out(lp, 60)
            finally:
                release.set()
                self.assertTrue(finished.wait(5))
        with patch.object(threading.Thread, "start", side_effect=RuntimeError), \
                patch.object(time, "sleep") as sleep:
            turns.run_wait(lp.run_dir, 60)
            sleep.assert_called_once_with(60)

    def test_remote_timeout_retry_waits_during_sleep_and_moves_on_retry(self):
        from agentkit import menu
        lp = self.lp
        lp.state.update(step="merge")
        lp.write()
        calls = (
            lambda: delivery.git_push(lp, "-u", "origin", "ak/fix"),
            lambda: gitcall.fetch(lp.wt, "origin", "main"),
            lambda: gitcall.git_out(lp.wt, "ls-remote", "origin", "HEAD"),
            lambda: gitcall.gh(lp.run_dir, "pr", "view", "7"),
        )

        def squares():
            return menu.own_tasks([(lp.run_dir, record.read_state(lp.run_dir))])

        seen = []

        def pause(seconds):
            seen.append(squares())
            clock.return_value += seconds

        with patch.object(gitcall._RUN_CONTEXT, "state", lp.state, create=True), \
                patch.object(gitcall.time, "time", return_value=400) as clock, \
                patch.object(gitcall.time, "sleep", pause):
            for call in calls:
                attempts = 0

                def attempt(cmd, **_kw):
                    nonlocal attempts
                    attempts += 1
                    if attempts == 1:
                        raise subprocess.TimeoutExpired(cmd, 120)
                    seen.append(squares())
                    return subprocess.CompletedProcess(cmd, 0, "", "")

                with patch.object(gitcall, "run_capped", side_effect=attempt):
                    self.assertEqual(call(), (0, ""))
        self.assertEqual(seen, [[(2, "waiting")], [(2, "moving")]] * len(calls))

    def test_land_wait_is_not_stalled_and_clears_before_delivery(self):
        lp = self.lp
        waiting = threading.Event()
        flock = fcntl.flock
        path = delivery.turn_path(lp, "origin/main")

        def observe_wait(lock, operation):
            if operation == fcntl.LOCK_EX and getattr(lock, "name", None) == str(path):
                waiting.set()
            return flock(lock, operation)

        results, errors = [], []
        verify = Mock(return_value=True)

        def delivered():
            self.assertNotIn("delivery_wait", record.read_state(lp.run_dir))
            return True

        deliver = Mock(side_effect=delivered)

        def land():
            try:
                results.append(run.land(lp, "origin/main", verify, deliver))
            except BaseException as error:
                errors.append(error)

        with path.open("a") as holder:
            flock(holder, fcntl.LOCK_EX)
            with patch.object(gitcall, "integration_checkout"), \
                    patch.object(transitions, "origin_branch_sha", return_value=lp.base_sha), \
                    patch.object(delivery.fcntl, "flock", side_effect=observe_wait):
                waiter = threading.Thread(target=land, daemon=True)
                waiter.start()
                try:
                    self.assertTrue(waiting.wait(10), errors)
                    deliver.assert_not_called()
                    self.age_files()
                    state = record.read_state(lp.run_dir)
                    self.assertGreater(watch.stall_clock(lp.run_dir, state), time.time() - 60)
                finally:
                    flock(holder, fcntl.LOCK_UN)
                    waiter.join(10)
                self.assertFalse(waiter.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results, [True])
        verify.assert_called_once()
        deliver.assert_called_once()
        self.assertNotIn("delivery_wait", record.read_state(lp.run_dir))
        old = self.age_files()
        self.assertLess(watch.stall_clock(lp.run_dir, record.read_state(lp.run_dir)), old + 1)

    def test_a_display_report_never_restarts_the_stall_clock(self):
        directory, state = self.lp.run_dir, self.lp.state
        self.age_files()
        before = watch.stall_clock(directory, state)
        with patch.object(activity.os, "unlink", side_effect=PermissionError):
            with activity.scope(directory, "test"):
                self.assertTrue(activity.current(directory))
                self.assertEqual(watch.stall_clock(directory, state), before)
        self.assertFalse(activity.current(directory))
        self.assertEqual(watch.stall_clock(directory, state), before)
        # A check's own files still count, even if a nested folder has the same name.
        output = directory / "round-1" / ".activity" / "output"
        output.parent.mkdir(parents=True)
        output.touch()
        self.assertEqual(watch.stall_clock(directory, state), output.stat().st_mtime)

    def test_dead_or_resumed_wait_does_not_exempt_silence(self):
        old = self.age_files()
        current = self.lp.state["pid"]
        for alive, pid in ((False, current), (True, current + 1)):
            with self.subTest(alive=alive, pid=pid), \
                    patch.object(record, "process_active", return_value=alive):
                state = {**self.lp.state, "delivery_wait": pid}
                self.assertLess(watch.stall_clock(self.lp.run_dir, state), old + 1)

    def test_interrupted_lock_wait_clears_its_mark(self):
        path = delivery.turn_path(self.lp, "origin/main")
        flock = fcntl.flock
        errors = iter((BlockingIOError(), OSError("stopped")))

        def interrupt(lock, operation):
            if getattr(lock, "name", None) == str(path):
                raise next(errors)
            return flock(lock, operation)

        with patch.object(delivery.fcntl, "flock", side_effect=interrupt):
            with self.assertRaises(OSError):
                with delivery.merge_lock(self.lp, "origin/main"):
                    self.fail("an interrupted waiter cannot deliver")
        self.assertNotIn("delivery_wait", record.read_state(self.lp.run_dir))

    def _run_block(self, args):
        with patch.dict(os.environ, COLUMNS="100"), redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(status.cmd_status(args), 0)
        lines = [terminal.plain(line, spaced=True) for line in buf.getvalue().splitlines()]
        run_id = self.lp.run_dir.name
        start = next(i for i, line in enumerate(lines) if line.startswith(run_id))
        block = [lines[start]]
        for line in lines[start + 1:]:
            if not line.startswith(" "):
                break
            block.append(line)
        return block

    def _status_notes(self, block):
        return [line.strip() for line in block[1:]
                if not line.strip().startswith(("result:", "record:", "workspace:"))]

    def test_status_views_agree_on_delivery_retry_check_gate_and_resume(self):
        d, pid = self.lp.run_dir, self.lp.state["pid"]
        env = {"AK_HOST_READINGS": json.dumps({"cpus": 8, "free_mb": 7168}),
               "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
        with patch.dict(os.environ, env), patch("time.time", return_value=1000):
            # 1. Sleeping delivery retry: waiting + GitHub retry 2m, total age 15m kept, no stale merge 11m.
            self.lp.state.update(
                started_at=100, step="merge", step_at=300,
                transient_wait={"pid": pid, "since": 870, "until": 1100, "reason": "GitHub retry"})
            self.lp.write()
            for args in ([], ["--why"], [d.name]):
                block = self._run_block(args)
                self.assertIn(terminal.state_text("waiting"), block[0])
                self.assertNotIn(terminal.state_text("working"), block[0])
                self.assertTrue(block[0].endswith(" 15m"), block[0])
                notes = self._status_notes(block)
                self.assertIn("GitHub retry 2m", notes)
                self.assertFalse(any("merge" in n or "11m" in n for n in notes), notes)
            plain_row = self._run_block(["--plain"])[0]
            self.assertIn(" waiting ", plain_row)
            self.assertIn("GitHub retry 2m", plain_row)
            self.assertNotIn("merge", plain_row)
            self.assertNotIn("11m", plain_row)
            with patch.object(menu, "task_projection") as proj, redirect_stdout(io.StringIO()) as buf:
                self.assertEqual(status.cmd_status(["--json"]), 0)
            proj.assert_not_called()
            self.assertEqual(json.loads(buf.getvalue())[0]["state"], "running")

            # 2. Executing check with a specific projected test reason, even with a stale gate_turn.
            self.lp.state.update(step="done-when", step_at=300, transient_wait=None,
                                 gate_turn={"pid": pid, "since": 400})
            self.lp.write()
            check_task = menu.Task(0, "moving", d.name, "running test_api", 880, 1000)
            with patch.object(menu, "task_projection", return_value=check_task) as proj:
                for args in ([], ["--why"], ["--plain"]):
                    block = self._run_block(args)
                    text = " ".join([block[0], *self._status_notes(block)])
                    self.assertIn("running test_api 2m", text)
                    self.assertNotIn("heavy suite turn", text)
                    if args != ["--plain"]:
                        self.assertIn(terminal.state_text("working"), block[0])
                        self.assertTrue(block[0].endswith(" 15m"), block[0])
                    else:
                        self.assertIn(" working ", block[0])
                self.assertTrue(all(call.kwargs.get("run_dir") == d for call in proj.call_args_list))

            # 3. Heavy suite gate turn: specific note + age only when actually waiting; never duplicated or stale.
            self.lp.state["process_identity"] = {**self.lp.state["process_identity"], "started_at": 500}
            self.lp.state["gate_turn"] = {"pid": pid, "since": 870}
            self.lp.write()
            for args in ([], ["--why"], ["--plain"]):
                block = self._run_block(args)
                text = " ".join([block[0], *self._status_notes(block)])
                self.assertEqual(text.count("waiting for a heavy suite turn 2m"), 1, text)
                self.assertNotIn("waiting for test capacity", text)
                self.assertNotIn("11m", text)
            self.lp.state["gate_turn"] = {"pid": pid, "since": 400}
            self.lp.write()
            for args in ([], ["--why"], ["--plain"]):
                block = self._run_block(args)
                text = " ".join([block[0], *self._status_notes(block)])
                self.assertNotIn("heavy suite turn", text)
                self.assertNotIn("10m", text)
                self.assertEqual(text.count("waiting"), 1, text)

            # 4. Resumed run with stale step_at shows preparing, never the stale phase age.
            self.lp.state.update(step="reviewer", step_at=300, gate_turn=None, slot_started_at=950)
            self.lp.state["process_identity"] = {**self.lp.state["process_identity"], "started_at": 940}
            self.lp.write()
            for args in ([], ["--why"], ["--plain"]):
                block = self._run_block(args)
                text = " ".join([block[0], *self._status_notes(block)])
                self.assertIn("preparing <1m", text)
                self.assertNotIn("review", text)
                self.assertNotIn("11m", text)

            # 5. Recent resume notice stays visible alongside total run age and distinct activity duration.
            self.lp.state.update(
                started_at=100, step="merge", step_at=800, slot_started_at=760,
                resume_notice={"at": 750, "role": "merge", "restarted": False},
                transient_wait={"pid": pid, "since": 870, "until": 1100, "reason": "GitHub retry"})
            self.lp.state["process_identity"] = {**self.lp.state["process_identity"], "started_at": 755}
            self.lp.write()
            notice = status.resume_age(self.lp.state, 1000)
            self.assertTrue(notice.endswith("· continued the merge"), notice)
            for args in ([], ["--why"], [d.name]):
                block = self._run_block(args)
                self.assertIn(terminal.state_text("waiting"), block[0])
                self.assertTrue(block[0].endswith(" 15m"), block[0])
                notes = self._status_notes(block)
                self.assertIn("GitHub retry 2m", notes)
                self.assertIn(notice, notes)
            plain_row = self._run_block(["--plain"])[0]
            self.assertIn("GitHub retry 2m", plain_row)
            self.assertIn(notice, plain_row)

    def test_status_keeps_model_backoff_until_the_retry_rejoins_the_queue(self):
        state = self.lp.state
        state["process_identity"]["started_at"] = 100
        state.update(state="queued", started_at=100, slot_waiting=False,
                     slot_wait_reason="model retry backoff",
                     transient_wait=dict(reason="retry", pid=state["pid"], since=550, until=870))
        with patch("time.time", return_value=1000), \
                patch.object(status.gate, "_queue_snapshot", wraps=status.gate._queue_snapshot) as slot:
            self.lp.write()
            views = ([], ["--plain"], ["--why"], [self.lp.run_dir.name])
            for args in views:
                self.assertIn("model retry 7m", " ".join(self._run_block(args)))
            state["process_identity"]["started_at"] = 560
            self.lp.write()
            for args in views:
                block = self._run_block(args)
                text = " ".join([block[0], *self._status_notes(block)])
                self.assertIn("model retry backoff", text)
                self.assertNotIn("7m", text.split())
            slot.assert_not_called()
            state.update(slot_waiting=True, queued_at=870, launched_session="fix-api", slot_wait_kind="count",
                         slot_wait_reason=status.gate.slot_line(1), slot_wait_since=875, slot_wait_at=990)
            self.lp.write()
            config.save_session(config.load(), "fix-api", "fable", ["opus"])
            status.gate._save_queue(0, ["first", self.lp.run_dir.name])
            for ahead in (1, None):
                config.set_seat_paused("fix-api", ahead is None)
                for args in views:
                    block = self._run_block(args)
                    text = " ".join([block[0], *self._status_notes(block)])
                    self.assertIn(status.gate.slot_line(ahead), text)
                    self.assertNotIn("7m", text.split())
                    self.assertEqual(text.split().count("2m"), int(ahead is not None))

    def test_status_reads_projection_once_while_transitioning_and_handles_missing_reading(self):
        d, pid = self.lp.run_dir, self.lp.state["pid"]
        self.lp.state.update(
            started_at=100, step="merge", step_at=300, gate_turn={"pid": pid, "since": 870},
            transient_wait={"pid": pid, "since": 870, "until": 1100, "reason": "GitHub retry"})
        self.lp.write()
        env = {"AK_HOST_READINGS": json.dumps({"cpus": 8, "free_mb": 7168}),
               "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
        waiting = menu.Task(2, "waiting", d.name, "GitHub retry", 870, 1000)
        moving = menu.Task(2, "moving", d.name, "merging", 990, 1000)
        with patch.dict(os.environ, env), patch("time.time", return_value=1000):
            for args in ([], ["--why"], [d.name], ["--plain"]):
                with patch.object(menu, "task_projection", side_effect=[waiting, moving]) as proj:
                    block = self._run_block(args)
                self.assertEqual(proj.call_count, 1, args)
                self.assertEqual(proj.call_args.kwargs.get("run_dir"), d)
                text = " ".join([block[0], *self._status_notes(block)])
                self.assertIn("waiting", text)
                self.assertIn("GitHub retry 2m", text)
                self.assertNotIn("merging", text)
            for failure in (RuntimeError("reading unavailable"), None):
                effect = failure if isinstance(failure, Exception) else [failure]
                for args in ([], ["--why"], [d.name], ["--plain"]):
                    with patch.object(menu, "task_projection", side_effect=effect):
                        block = self._run_block(args)
                    text = " ".join([block[0], *self._status_notes(block)])
                    self.assertIn("unknown", block[0])
                    self.assertIn("activity unavailable", text)
                    self.assertNotIn("heavy suite turn", text)
                    self.assertNotIn("11m", text)
            with patch.object(menu, "task_projection", side_effect=RuntimeError("down")):
                self.assertEqual(status.status_state_word(self.lp.state), "unknown")
                self.assertIn("unknown", terminal.plain(status.status_rows([(d, self.lp.state)], 100)[1][0][0]))
                self.assertIn("  activity unavailable", status.status_details(d, self.lp.state))
            with patch.object(menu, "task_projection", side_effect=record.StopRequested):
                for args in ([], ["--why"], [d.name], ["--plain"]):
                    with self.assertRaises(record.StopRequested), redirect_stdout(io.StringIO()):
                        status.cmd_status(args)
                with self.assertRaises(record.StopRequested):
                    status.status_rows([(d, self.lp.state)], 100)
                with self.assertRaises(record.StopRequested):
                    status.status_details(d, self.lp.state)
                with self.assertRaises(record.StopRequested):
                    status.status_state_word(self.lp.state)


if __name__ == "__main__":
    unittest.main()
