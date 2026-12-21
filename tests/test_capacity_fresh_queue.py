"""Simultaneous fresh single launches from one seat share its one waiting place atomically.

The seat's final queue check (`run.check_seat_queue(1)`) and publication of its first run
receipt happen under one `gate.admission()` hold, before directory allocation or plan-line
claiming, for fresh single launches (`run_dir is None and not job_id and not url`).  Offline:
temporary HOME (`fixtures.live_runs`), invented seat/repo, live holder record, real
`gate.admission()` flock and event barriers (no sleeps).
"""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from fixtures.live_runs import LiveRuns
from agentkit import box, config, gate, handback, job as jobs, plan, record, run

SEAT, RENAMED = "acme", "fix-api"
OTHER_HOLDER = "20261221-0900-unrelated-holds"
URL = "https://github.com/acme/widget/pull/7"
READINGS = {"free_mb": 64000, "mem_total_mb": 128000, "cpus": 8, "load": 0.1,
            "slice_cpu_pressure": 0, "slice_memory_pressure": 0}


class CapacityFreshQueue(LiveRuns):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            config.SESSION_ENV: SEAT, config.RUN_DIR_ENV: "", "AK_PARENT_RUN": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "1",
            "AK_HOST_READINGS": json.dumps(READINGS)}))
        pr = {"state": "OPEN", "title": "Mend the fence", "author": "someone",
              "baseRefName": "main", "headRefOid": "a" * 40, "body": ""}
        for obj, attr, value in (
            (box, "check", None), (run, "spawn_bg", 0),
            (run, "preset_models", ("opus", "astra")), (run, "redress_seat", None),
            (handback, "redress_seat", None), (jobs, "spawn_job_bg", 0),
            (run, "history_start", None), (run, "pr_view", pr),
            (run, "viewer_login", "owner"), (run, "collect_usage", {}),
        ):
            self.stack.enter_context(patch.object(obj, attr, return_value=value))
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        (self.repo / "AGENTS.md").write_text("---\ntests: none\nhealth: none\nusers: none\n---\n")
        self.git(self.repo, "add", "AGENTS.md")
        self.git(self.repo, "commit", "-qm", "Rules")
        self.git(self.repo, "update-ref", config.RULES_REF, "HEAD")
        self.cfg = config.load()
        config.save_session(self.cfg, SEAT, "opus", ["opus"],
                            {"cwd": str(self.root), "reviewers": ["astra"]})
        project = plan.named(self.repo)
        self.checks = ("test -f alpha.txt", "test -f beta.txt", "test -f gamma.txt")
        lines = [plan.compose(f"Ship {name}", f"check: `{check}`", project, "2026-12-21 09:00", None)
                 for name, check in zip(("alpha", "beta", "gamma"), self.checks)]
        config.plan_path(SEAT).write_text("\n".join(lines) + "\n")
        self.line_a, self.line_b, self.line_c = [plan.link(plan.LINE.match(t)) for t in lines]
        self.task_a = self.write_task("alpha.md", "Add alpha file", self.checks[0])
        self.task_b = self.write_task("beta.md", "Add beta file", self.checks[1])
        self.task_c = self.write_task("gamma.md", "Add gamma file", self.checks[2])
        self.hold_machine_slot()

    def write_task(self, name, title, *checks):
        path = self.root / name
        path.write_text(f"---\nrepo: {self.repo}\n---\n# {title}\n\n## Goal\nShip it.\n\n"
                        f"## Done when\n```bash\n" + "\n".join(checks) + "\n```\n")
        return path

    def hold_machine_slot(self):
        directory = config.RUNS / OTHER_HOLDER
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "task.md").write_text(
            f"---\nrepo: {self.repo}\n---\n# Unrelated\n\n## Done when\n```bash\n"
            "python3 tests/test_shared.py\n```\n")
        now = time.time() - 60
        record.save_state(directory, {
            "run_id": OTHER_HOLDER, "title": "Unrelated", "repo": str(self.repo),
            "launched_session": None, "state": "running", "slot_waiting": False,
            "run_depth": 0, "started_at": now, "queued_at": now,
            "slot_started_at": now, **record.process_owner()})

    def finish(self, run_id):
        directory = config.RUNS / run_id
        record.save_state(directory, {**record.read_state(directory),
                                      "state": "pass", "slot_waiting": False})

    def seat_runs(self):
        return sorted(d.name for d in record.run_dirs() if d.name != OTHER_HOLDER)

    def launch_in_thread(self, task):
        outcome = []

        def target():
            try:
                outcome.append(("ok", run.main([str(task), "--bg"])))
            except BaseException as exc:
                outcome.append(("err", exc))

        return threading.Thread(target=target, daemon=True), outcome

    def test_crossing_at_capture_launch_refuses_loser_and_allows_launch_after_release(self):
        """Regression failing on main: pausing launch 1 at capture_launch entry before
        gate.admission() while launch 2 queues a different task lets only one wait."""
        real_capture = run.capture_launch
        paused, release, seen = (threading.Event() for _ in range(3))
        self.addCleanup(release.set)

        def pause_first(*args, **kwargs):
            if not seen.is_set():
                seen.set()
                paused.set()
                self.assertTrue(release.wait(10), "first launch was never released")
            return real_capture(*args, **kwargs)

        worker, outcome = self.launch_in_thread(self.task_a)
        with patch.object(run, "capture_launch", side_effect=pause_first):
            worker.start()
            self.assertTrue(paused.wait(10), "first launch never reached capture_launch")
            try:
                self.assertEqual(run.main([str(self.task_b), "--bg"]), 0)
                winner, = self.seat_runs()
                winner_state = record.read_state(config.RUNS / winner)
                self.assertEqual((winner_state["state"], winner_state["slot_waiting"],
                                  winner_state["plan_line"]), ("queued", True, self.line_b))
            finally:
                release.set()
                worker.join(10)
            self.assertFalse(worker.is_alive())

        self.assertEqual(len(outcome), 1)
        self.assertEqual(outcome[0][0], "err", f"expected refusal, got {outcome[0]!r}")
        self.assertIsInstance(outcome[0][1], config.Error)
        self.assertIn(f"`ak wait {winner}`", str(outcome[0][1]))
        self.assertEqual(self.seat_runs(), [winner])
        self.assertEqual(run.claimed_plan_lines(SEAT), {self.line_b: winner})

        # Once the unrelated holder releases and the winner holds or finishes, ordinary
        # launches from the seat succeed again.
        self.finish(OTHER_HOLDER)
        record.save_state(config.RUNS / winner, {
            **winner_state, "state": "running", "slot_waiting": False,
            "slot_started_at": time.time()})
        self.assertEqual(run.main([str(self.task_a), "--bg"]), 0)
        after_hold, = set(self.seat_runs()) - {winner}
        self.assertEqual(run.claimed_plan_lines(SEAT),
                         {self.line_b: winner, self.line_a: after_hold})
        self.finish(winner)
        self.finish(after_hold)
        self.assertEqual(run.main([str(self.task_c), "--bg"]), 0)
        self.assertEqual(len(self.seat_runs()), 3)

    def test_rename_between_reading_the_seat_and_counting_its_runs(self):
        self.assertEqual(run.main([str(self.task_a), "--bg"]), 0)
        winner, = self.seat_runs()
        seat_full = gate.seat_full

        def rename_then_count(seat, launches):
            config.rename_session(seat, RENAMED)
            return seat_full(seat, launches)

        with patch.object(gate, "seat_full", rename_then_count):
            with self.assertRaisesRegex(config.Error, f"`ak wait {winner}`"):
                run.main([str(self.task_b), "--bg"])
        self.assertEqual(self.seat_runs(), [winner])

    def test_rename_back_has_installed_the_record_but_not_the_pointer(self):
        config.rename_session(SEAT, RENAMED)
        self.assertEqual(run.main([str(self.task_a), "--bg"]), 0)
        winner, = self.seat_runs()
        self.assertEqual(record.read_state(config.RUNS / winner)["launched_session"], RENAMED)

        # Both names still hold records until the rename releases their locks.
        config.session_path(SEAT).write_bytes(config.session_path(RENAMED).read_bytes())
        lock = config._record_lock

        def finish_rename_before_lock(path, **kwargs):
            with patch.object(config, "_record_lock", lock):
                config.rename_session(RENAMED, SEAT)
            return lock(path, **kwargs)

        with patch.object(config, "_record_lock", finish_rename_before_lock):
            with self.assertRaisesRegex(config.Error, f"`ak wait {winner}`"):
                run.check_seat_queue(1)

    def test_waiting_for_a_seat_leaves_the_host_lock_free(self):
        self.assertEqual(run.main([str(self.task_a), "--bg"]), 0)
        winner, = self.seat_runs()
        flock = fcntl.flock
        with config.record_lock_path(config.session_path(SEAT)).open("a") as writer:
            flock(writer, fcntl.LOCK_EX)

            def observe(fd, operation):
                number = fd if isinstance(fd, int) else fd.fileno()
                if operation == fcntl.LOCK_EX and os.path.sameopenfile(number, writer.fileno()):
                    with (config.RUNS / ".slots.lock").open("a") as unrelated:
                        flock(unrelated, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    flock(writer, fcntl.LOCK_UN)
                return flock(fd, operation)

            with patch.object(fcntl, "flock", observe):
                with self.assertRaisesRegex(config.Error, f"`ak wait {winner}`"):
                    run.main([str(self.task_b), "--bg"])
        self.assertEqual(self.seat_runs(), [winner])

    def test_a_pipe_cannot_serve_as_a_seat_lock(self):
        lock = config.record_lock_path(config.session_path(SEAT))
        lock.unlink()
        os.mkfifo(lock)
        worker, outcome = self.launch_in_thread(self.task_a)
        worker.start()
        worker.join(10)
        try:
            self.assertFalse(worker.is_alive())
            self.assertIsInstance(outcome[0][1], config.Error)
        finally:
            # Release a stuck writer on regression. Even with a reader the pipe is invalid.
            self.addCleanup(os.close, os.open(lock, os.O_RDONLY | os.O_NONBLOCK))
            worker.join(10)
        with self.assertRaises(config.Error):
            run.main([str(self.task_a), "--bg"])
        self.assertEqual(self.seat_runs(), [])

    def test_rename_keeps_the_oldest_supported_alias_visible_before_flattening(self):
        self.assertEqual(run.main([str(self.task_a), "--bg"]), 0)
        winner, = self.seat_runs()
        chain = [SEAT, *(f"acme-{i}" for i in range(config.RENAME_HOPS))]
        config.rename_session(SEAT, chain[-1])
        for former, following in zip(chain, chain[1:]):
            config._write_json(config.session_path(former), {"renamed": following})
        write = config._write_json

        def after_pointer(path, data, **kwargs):
            write(path, data, **kwargs)
            if path == config.session_path(chain[-1]):
                self.assertEqual(config.resolve_session(SEAT), RENAMED)

        with patch.object(config, "_write_json", after_pointer):
            config.rename_session(chain[-1], RENAMED)
        self.assertIn(f"`ak wait {winner}`", gate.seat_full(RENAMED, 1))

    def test_admission_lock_serializes_check_and_publication_with_git_outside_lock(self):
        """Inside gate.admission(), check_seat_queue(1) runs before claim/allocation and
        after any earlier holder saves its receipt, while task_repo stays outside the lock."""
        real_lock, real_save = gate.slot_lock, record.save_state
        held, events = threading.local(), []
        in_lock, second_waiting, allow_save, once = (threading.Event() for _ in range(4))
        self.addCleanup(allow_save.set)

        @contextmanager
        def tracked_lock(*args, **kwargs):
            if in_lock.is_set():
                second_waiting.set()
            with real_lock(*args, **kwargs):
                held.depth = getattr(held, "depth", 0) + 1
                try:
                    yield
                finally:
                    held.depth -= 1

        def track(name, fn):
            def wrapped(*args, **kwargs):
                events.append((name, getattr(held, "depth", 0) > 0))
                return fn(*args, **kwargs)
            return wrapped

        def pause_before_save(run_dir, state):
            if not once.is_set():
                once.set()
                in_lock.set()
                self.assertTrue(allow_save.wait(10), "save was never released")
            return real_save(run_dir, state)

        worker, outcome = self.launch_in_thread(self.task_b)
        with patch.object(gate, "slot_lock", tracked_lock), \
                patch.object(run, "task_repo", track("task_repo", run.task_repo)), \
                patch.object(run, "check_seat_queue", track("check_seat_queue", run.check_seat_queue)), \
                patch.object(run, "claim_plan_match", track("claim_plan_match", run.claim_plan_match)), \
                patch.object(jobs, "job_allocate_run_dir", track("allocate", jobs.job_allocate_run_dir)), \
                patch.object(record, "save_state", pause_before_save):
            def release_once_contended():
                try:
                    if in_lock.wait(10):
                        worker.start()
                        second_waiting.wait(10)
                finally:
                    allow_save.set()

            releaser = threading.Thread(target=release_once_contended, daemon=True)
            releaser.start()
            self.assertEqual(run.main([str(self.task_a), "--bg"]), 0)
            releaser.join(10)
            worker.join(10)
            self.assertFalse(worker.is_alive())

        winner, = self.seat_runs()
        self.assertEqual(outcome[0][0], "err")
        self.assertIn(f"`ak wait {winner}`", str(outcome[0][1]))
        self.assertEqual(run.claimed_plan_lines(SEAT), {self.line_a: winner})
        self.assertTrue(all(not inside for name, inside in events if name == "task_repo"), events)
        self.assertEqual([name for name, inside in events if inside],
                         ["check_seat_queue", "claim_plan_match", "allocate", "check_seat_queue"])

    def test_preserves_earlier_refusals_and_non_fresh_or_seatless_launches(self):
        """With the seat's waiting place taken, earlier refusals still win, and existing
        run_dirs, job launches, PR reviews, seatless launches and renamed seats keep behavior."""
        self.assertEqual(run.main([str(self.task_a), "--bg"]), 0)
        winner, = self.seat_runs()

        # Earlier refusals (missing plan line, taken plan line, already_under_way) still win.
        unplanned = self.write_task("unplanned.md", "Unplanned work", "test -f nope.txt")
        with self.assertRaisesRegex(config.Error, "ak plan add"):
            run.main([str(unplanned), "--bg"])
        with self.assertRaisesRegex(config.Error, "already serves"):
            run.main([str(self.task_a), "--bg"])
        rival = self.write_task("rival.md", "Shared check work",
                                self.checks[1], "python3 tests/test_shared.py")
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(run.main([str(rival), "--bg"]), 2)
        self.assertIn("already under way", err.getvalue())
        self.assertEqual(self.seat_runs(), [winner])

        # Non-fresh / job / PR-review capture_launch calls are not gated by check_seat_queue.
        existing = config.RUNS / "20261221-0910-existing"
        existing.mkdir()
        (existing / "task.md").write_text(self.task_b.read_text())
        run.capture_launch(existing, {}, cfg=self.cfg)
        self.assertEqual(record.read_state(existing)["state"], "queued")
        shutil.rmtree(existing)

        job_run, _ = run.capture_launch(None, {}, job_id="20261221-0911-job",
                                        cfg=self.cfg, task_file=self.task_b)
        self.assertEqual(record.read_state(job_run)["job_id"], "20261221-0911-job")
        shutil.rmtree(job_run)

        pr_run, taken = run.capture_launch(None, {"--review-pr": URL},
                                           cfg=self.cfg, task_file=self.task_b)
        self.assertIsNone(taken)
        self.assertEqual(record.read_state(pr_run)["review_pr"], URL)
        shutil.rmtree(pr_run)

        # CLI PR review and seatless launches are still accepted while seat is full.
        self.assertEqual(run.main(["--review-pr", URL, "--bg"]), 0)
        with patch.dict(os.environ, {config.SESSION_ENV: ""}):
            self.assertEqual(run.main([str(self.task_b), "--bg"]), 0)
        self.assertEqual(len(self.seat_runs()), 3)
        for name in list(self.seat_runs()):
            if name != winner:
                shutil.rmtree(config.RUNS / name)

        # Multi-task job still refuses whole, and renamed seat keeps the cap under old name.
        with self.assertRaisesRegex(config.Error, f"`ak wait {winner}`"):
            run.main([str(self.task_b), str(self.task_c), "--bg"])
        self.assertEqual(jobs.job_dirs(), [])
        config.rename_session(SEAT, RENAMED)
        # A rename can also land just before the check looks for the seat's record.
        with patch.object(config, "current_session", return_value=SEAT):
            with self.assertRaisesRegex(config.Error, f"`ak wait {winner}`"):
                run.check_seat_queue(1)
        with self.assertRaisesRegex(config.Error, f"`ak wait {winner}`"):
            run.main([str(self.task_b), "--bg"])
        self.assertEqual(self.seat_runs(), [winner])


if __name__ == "__main__":
    unittest.main(verbosity=2)
