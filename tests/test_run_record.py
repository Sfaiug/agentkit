"""A write to a live run's record survives the loop's next save; `record.record` is how it lands.

The watcher's freeze marks and stall entries and a rename's `launched_session` are written
while the loop runs, holding a record of its own in memory: its next save merges what it
changed and keeps the rest.  The tick's passes change a record only through `record.record`,
and one it cannot read is left as it is.  Offline: a sandbox HOME, no real process, tmux or
seat.
"""

from contextlib import redirect_stdout
from functools import partial
import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from fixtures.sandbox import REPO, Sandbox
from agentkit import config, deliver, gate, gitcall, handback, host, job, land, orch, roundloop, run, staffing, transitions, watch, worker
from agentkit import notify, record


class Fixture(Sandbox):
    def setUp(self):
        super().setUp()
        # a worker running this file carries its own run's marker; nothing here may end it
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        self.run_dir = config.RUNS / "20260929-1710-fix-api"
        self.run_dir.mkdir(parents=True)
        record.save_state(self.run_dir, {
            "run_id": self.run_dir.name, "state": "running", "pid": 999999999,
            "launched_session": "lagoon", "base": "main", "rounds": 3, "executor": "opus",
            "reviewer": "astra", "round_summaries": [], "stalls": [], "silence_minutes": 17})
        self.lp = run.Loop({}, self.run_dir, record.read_state(self.run_dir), {}, lambda _: None,
                           self.root, "", [], "")
        self.stack.enter_context(patch.object(record, "run_paths", return_value=[str(self.run_dir)]))
        self.stack.enter_context(patch.object(record, "process_active", return_value=True))

    def loop_saves(self, step):
        self.lp.step(step)
        state = record.read_state(self.run_dir)
        self.assertEqual(state["step"], step)
        return state


class Logging(Fixture):
    def child_logs(self, logger, stdout, *messages):
        return subprocess.run([
            sys.executable, "-c",
            "from pathlib import Path\nimport sys\n"
            f"from {logger.__module__} import {logger.__name__}\n"
            f"log = {logger.__name__}(Path(sys.argv[1]))\n"
            "for message in sys.argv[2:]: log(message)\n",
            str(self.run_dir), *messages], cwd=REPO, stdout=stdout,
            stderr=subprocess.PIPE, text=True, check=True, timeout=10)

    def test_stdout_is_the_log_file(self):
        path = self.run_dir / "log.txt"
        for logger in (run.logger, job.job_logger):
            with self.subTest(logger=logger.__name__):
                path.write_text("waiting for a slot\n")
                with path.open("a") as stdout:
                    self.child_logs(logger, stdout, "resuming at round 2/3", "already passed")
                lines = path.read_text().splitlines()
                self.assertEqual(lines[0], "waiting for a slot")
                self.assertEqual([line.split(" ", 1)[1] for line in lines[1:]],
                                 ["resuming at round 2/3", "already passed"])

    def test_stdout_is_elsewhere(self):
        path = self.run_dir / "log.txt"
        for logger in (run.logger, job.job_logger):
            with self.subTest(logger=logger.__name__):
                path.unlink(missing_ok=True)
                child = self.child_logs(logger, subprocess.PIPE, "resumed")
                self.assertEqual(path.read_text(), child.stdout)
                self.assertEqual([line.split(" ", 1)[1] for line in child.stdout.splitlines()],
                                 ["resumed"])

    def test_stdout_has_no_descriptor(self):
        path = self.run_dir / "log.txt"
        for logger in (run.logger, job.job_logger):
            with self.subTest(logger=logger.__name__):
                path.unlink(missing_ok=True)
                log = logger(self.run_dir)
                with redirect_stdout(io.StringIO()) as stdout:
                    log("resumed")
                self.assertEqual(path.read_text(), stdout.getvalue())
                self.assertEqual(len(stdout.getvalue().splitlines()), 1)


class LiveRun(Fixture):
    def test_freeze_marks_survive_the_loops_next_save(self):
        with patch.object(host, "frozen_cgroup", return_value="/agentkit.slice"):
            watch.recover_runs({}, log=lambda _: None, now=5000)
        self.assertEqual(self.loop_saves("execute")["frozen_since"], 5000)
        with patch.object(host, "frozen_cgroup", return_value=None):
            watch.recover_runs({}, log=lambda _: None, now=6000)
        state = self.loop_saves("done-when")
        self.assertEqual(state["thawed_at"], 6000)
        self.assertNotIn("frozen_since", state)

    def test_a_stall_entry_survives_the_loops_next_save(self):
        child, argv = 999999998, ["bash", "-c", "sleep 600"]
        with patch.object(watch, "step_for_run",
                          return_value=("done-when", "done-when", child, argv)), \
                patch.object(watch, "loop_children", return_value=[(child, argv)]), \
                patch.object(watch, "run_last_write", return_value=1000), \
                patch.object(watch, "kill_tree") as kill, \
                patch.object(watch, "launch_resume") as resume:
            grace = worker.KILL_GRACE + 2 * worker.ACTIVITY_POLL
            watch.recover_runs({}, log=lambda _: None, now=1000 + 17 * 60 + grace + 1)
        kill.assert_called_once()
        resume.assert_not_called()
        self.assertEqual([entry["action"] for entry in self.loop_saves("execute")["stalls"]],
                         ["killed step"])

    def test_a_renamed_launched_session_survives_the_loops_next_save(self):
        seat = {"name": "lagoon", "path": str(self.root), "created": 100, "attached": True,
                "exited": False, "legacy": False}
        config.save_session(self.cfg, "lagoon", "opus", ["astra"], {"cwd": str(self.root)})

        def tmux(*args, **kwargs):
            if args[0] == "rename-session":
                seat["name"] = args[-1]
            return 0, ""

        edit = record.record
        def before_receipt(directory):
            # The run can send its ending, but a stop cannot free its seat's old name yet.
            with notify.name_lock("quay", wait=False) as free, watch.state_lock_path().open("a") as lock:
                self.assertTrue(free)
                self.assertRaises(BlockingIOError, fcntl.flock, lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return edit(directory)

        with patch.object(orch, "sessions", side_effect=lambda: [dict(seat)]), \
                patch.object(orch, "tmux_out", side_effect=tmux), \
                patch.object(record, "record", before_receipt), \
                patch.object(watch, "announce_state"), patch.object(watch, "sync_title"):
            self.assertEqual(orch.rename("lagoon", "quay", log=lambda _: None), "quay")
        self.assertEqual(self.loop_saves("execute")["launched_session"], "quay")

    def test_a_write_before_the_loop_is_built_survives_its_first_save(self):
        handed = record.read_state(self.run_dir)
        with patch.object(host, "frozen_cgroup", return_value="/agentkit.slice"):
            watch.recover_runs({}, log=lambda _: None, now=5000)
        self.lp = run.Loop({}, self.run_dir, handed, {}, lambda _: None, self.root, "", [], "")
        self.assertEqual(self.loop_saves("execute")["frozen_since"], 5000)

    def test_a_stop_between_two_saves_still_ends_the_loop(self):
        state = record.read_state(self.run_dir)
        record.save_state(self.run_dir, {**state, "state": "stopped"})
        with self.assertRaises(record.StopRequested):
            self.lp.step("execute")
        self.assertEqual(record.read_state(self.run_dir)["state"], "stopped")


class MergePipeline(Fixture):
    """The merge pipeline's saves merge what the loop changed, as `Loop.save` does."""

    def survives(self, save):
        self.lp.save()
        with record.record(self.run_dir) as current:
            current["frozen_since"] = 5000
        save()
        state = record.read_state(self.run_dir)
        self.assertEqual(state["frozen_since"], 5000)
        return state

    def test_a_note(self):
        state = self.survives(lambda: run.note(self.lp, "the PR is closed", failed=True))
        self.assertEqual(state["merge_note"], "the PR is closed")

    def test_parking_waiting(self):
        state = self.survives(lambda: roundloop.park_waiting(self.lp, "red", "origin/main", "abc"))
        self.assertEqual((state["state"], state["waiting_on"]),
                         ("waiting", {"ref": "origin/main", "sha": "abc"}))


    def test_a_final_check(self):
        self.lp.once, self.lp.every = ["true"], []
        with patch.object(gitcall, "integration_checkout"), \
                patch.object(gitcall, "git", return_value="a" * 40), \
                patch.object(land, "_absent_sparse", return_value=()), \
                patch.object(land, "_clean_checkout", return_value=True), \
                patch.object(gitcall, "commit_identity", return_value={"head_sha": "a" * 40,
                                                                   "tree_sha": "b" * 40}), \
                patch.object(gate, "run_done_when", return_value=(True, "$ true\n[exit 0]")):
            state = self.survives(lambda: self.assertTrue(run.final_check(self.lp, "origin/main")))
        self.assertEqual(state["final_check"]["outcome"], "passed")

    def test_a_stop_still_ends_a_pipeline_save(self):
        record.save_state(self.run_dir, {**record.read_state(self.run_dir), "state": "stopped"})
        with self.assertRaises(record.StopRequested):
            run.note(self.lp, "the PR is closed")
        self.assertEqual(record.read_state(self.run_dir)["state"], "stopped")


class Contract(Fixture):
    def writes(self):
        return patch.object(record, "_write_state", wraps=record._write_state)

    def test_a_record_writes_once_and_only_when_something_changed(self):
        with self.writes() as write:
            with record.record(self.run_dir) as state:
                self.assertEqual(state["state"], "running")
            write.assert_not_called()
            with record.record(self.run_dir) as state:
                state["thawed_at"] = 7000
                state.pop("stalls")
            write.assert_called_once()
        state = record.read_state(self.run_dir)
        self.assertEqual(state["thawed_at"], 7000)
        self.assertNotIn("stalls", state)

    def test_flush_writes_early_and_the_exit_writes_only_what_came_after(self):
        with self.writes() as write:
            with record.record(self.run_dir) as state:
                state["stall_resume_at"] = 7000
                state.flush()
                self.assertEqual(record.read_state(self.run_dir)["stall_resume_at"], 7000)
                state.flush()
            self.assertEqual(write.call_count, 1)

    def test_an_exception_writes_nothing(self):
        with self.assertRaises(KeyError):
            with record.record(self.run_dir) as state:
                state["thawed_at"] = 7000
                raise KeyError("thawed_at")
        self.assertNotIn("thawed_at", record.read_state(self.run_dir))

    def test_a_record_keeps_the_stop_guard(self):
        record.save_state(self.run_dir, {**record.read_state(self.run_dir), "state": "stopped"})
        with self.assertRaises(record.StopRequested):
            with record.record(self.run_dir) as state:
                state["state"] = "running"
        self.assertEqual(record.read_state(self.run_dir)["state"], "stopped")
        # a stopped record still takes a mark that leaves it stopped: a rename's, say
        with record.record(self.run_dir) as state:
            state["launched_session"] = "quay"
        self.assertEqual(record.read_state(self.run_dir)["launched_session"], "quay")

    def test_a_delivery_and_a_save_never_share_a_temporary_file(self):
        temps, real = [], Path.replace

        def replacing(path, target):
            temps.append(path.name)
            return real(path, target)
        state = record.read_state(self.run_dir)
        with patch.object(Path, "replace", replacing):
            record.save_state(self.run_dir, {**state, "step": "execute"})
            with record.record(self.run_dir) as current:
                current["step"] = "done-when"
            handback.mark_delivery(self.run_dir, state, handback_pending=True)
        self.assertEqual(len(temps), 3)
        self.assertEqual(temps[0], temps[1])
        self.assertNotEqual(temps[1], temps[2])
        self.assertTrue(record.read_state(self.run_dir)["handback_pending"])

    def test_a_save_from_an_older_copy_leaves_the_decision_mark_as_the_watcher_wrote_it(self):
        typed = {"line": "The maintainer requested changes.", "seat": 1}
        for before, after in ((None, typed), (typed, None)):    # typed, then seen sent
            with self.subTest(after=after):
                handback.mark_delivery(self.run_dir, record.read_state(self.run_dir),
                                       decision_typed=before)
                older = record.read_state(self.run_dir)
                handback.mark_delivery(self.run_dir, record.read_state(self.run_dir),
                                       decision_typed=after)
                older["step"] = "execute"
                record.save_state(self.run_dir, older)
                # its own change and the watcher's mark, on the record and the saver's copy alike
                self.assertEqual((older.get("decision_typed"), older["step"]), (after, "execute"))
                self.assertEqual(record.read_state(self.run_dir), older)

    def test_an_unreadable_record_is_left_as_it_is_and_the_caller_learns_it(self):
        path = self.run_dir / "run.json"
        path.write_text('{"state": "runn')
        with self.assertRaises(record.Unreadable), self.writes() as write:
            with record.record(self.run_dir) as state:
                state["thawed_at"] = 7000
        write.assert_not_called()
        self.assertEqual(path.read_text(), '{"state": "runn')
        path.unlink()
        with self.assertRaises(record.Unreadable):
            with record.record(self.run_dir) as state:
                state["thawed_at"] = 7000
        self.assertFalse(path.exists())

    def test_a_special_record_is_left_intact(self):
        path = self.run_dir / "run.json"
        stored = path.rename(self.run_dir / "stored.json")
        before = stored.read_bytes()
        path.symlink_to(stored)
        with self.assertRaises(record.Unreadable), self.writes() as write:
            with record.record(self.run_dir) as state:
                state["thawed_at"] = 7000
        write.assert_not_called()
        self.assertTrue(path.is_symlink() and path.samefile(stored))
        self.assertEqual(stored.read_bytes(), before)

        path.unlink()
        os.mkfifo(path)
        with self.assertRaises(record.Unreadable), self.writes() as write:
            with record.record(self.run_dir) as state:
                state["thawed_at"] = 7000
        write.assert_not_called()

        for kind, swap in (("link", lambda: (path.unlink(), path.symlink_to(stored))),
                           ("fifo", lambda: (path.unlink(), os.mkfifo(path)))):
            path.unlink(missing_ok=True)
            path.write_bytes(before)
            with self.subTest(kind=kind), self.assertRaises(record.Unreadable):
                with record.record(self.run_dir) as state:
                    state["thawed_at"] = 7000
                    swap()
            self.assertTrue(path.is_symlink() if kind == "link" else path.is_fifo())
            self.assertEqual(stored.read_bytes(), before)

        # Writers refuse a linked receipt before callbacks or publish can overwrite it.
        path.unlink(missing_ok=True)
        now = {"state": "running", "pid": 200, "run_id": self.run_dir.name}
        stored.write_text(json.dumps(now))
        path.symlink_to(stored)
        old = {"state": "error", "pid": 100, "finished_at": 123, "run_id": self.run_dir.name}
        with self.assertRaises(record.Unreadable):
            handback.mark_delivery(self.run_dir, old, handed_back=234, reported=True)
        self.assertTrue(path.is_symlink() and path.samefile(stored))
        self.assertEqual(record.read_state(self.run_dir), now)
        stale = {**now, "decision_typed": {"line": "Please revise.", "seat": 1}}
        with self.assertRaises(record.Unreadable):
            record.save_state(self.run_dir, stale)
        self.assertTrue(path.is_symlink() and path.samefile(stored))
        self.assertNotIn("decision_typed", record.read_state(self.run_dir))

        # A link installed while run.tmp is written is not replaced at publish.
        path.unlink()
        path.write_text(json.dumps(now))
        real_write = Path.write_text
        def swap_during_tmp(target, text, *args, **kwargs):
            result = real_write(target, text, *args, **kwargs)
            if target == self.run_dir / record._RUN_TEMP:
                path.unlink()
                path.symlink_to(stored)
            return result
        with patch.object(Path, "write_text", swap_during_tmp), self.assertRaises(record.Unreadable):
            with record.record(self.run_dir) as state:
                state["thawed_at"] = 7000
        self.assertTrue(path.is_symlink() and path.samefile(stored))
        self.assertFalse((self.run_dir / record._RUN_TEMP).exists())

    def test_a_malformed_policy_does_not_block_healthy_runs(self):
        wt = self.root / "worktree"
        wt.mkdir()
        repo = str(self.root / "acme")
        task = "# Fix api\n\n## Done when\n\n```bash\ntrue\n```\n"

        def write(name, **fields):
            folder = config.RUNS / name
            folder.mkdir(exist_ok=True)
            (folder / "task.md").write_text(task)
            (folder / "run.json").write_text(json.dumps({
                "run_id": name, "state": "pass", "title": name, "repo": repo,
                "worktree": str(wt), "launched_session": "acme", "branch": f"ak/{name}",
                "base": "main", "base_sha": "a" * 40, "rounds": 2, "finished_at": 9900,
                **fields}))
            return folder

        quota = write("quota", state="exhausted", quota_dry=True, policy={"rounds": 3})
        retry = write("retry", state="error", error_retry_at=9999, policy=None)
        self.assertEqual(record.read_state(quota)["policy"], {"review_rounds": 3})
        self.assertIsNone(record.read_state(retry)["policy"])
        for n, bad in enumerate((42, 0, True, False, "rounds", "fast", "", ["rounds"], [])):
            with self.subTest(policy=bad):
                archived = write(f"archived-{n}", policy=bad)
                for shared in (False, True):
                    loaded = record.read_state(archived, shared=shared)
                    self.assertEqual(loaded["policy"], bad)
                    self.assertEqual(record.kept_policy(loaded), {})
                with patch.object(record, "run_paths", return_value=[str(quota), str(retry), str(archived)]), \
                        patch.object(watch, "parked_pick", return_value=("window refilled",)), \
                        patch.object(watch.transitions, "tick_admission", return_value=True):
                    self.assertEqual(record.branches(repo),
                                     {"ak/quota", "ak/retry", f"ak/archived-{n}"})
                    exhausted, errored = [], []
                    watch.resume_exhausted({}, {}, [], dry_run=True, log=exhausted.append,
                                           now=10000)
                    watch.resume_errored(dry_run=True, log=errored.append, now=10000)
                self.assertEqual(exhausted, ["would resume quota: window refilled"])
                self.assertEqual(errored, ["would resume retry: error retry due"])


class Tick(Fixture):
    """Each pass changes a record through `record`, onto the record as it stands under the lock.

    `between` changes run.json right after the pass's first read, before its locked one.  A
    torn record there is left byte for byte, and so is a key another writer set when the locked
    read fails for a moment: the pass never writes the copy it read first, and says why.
    """
    NOW = 10000

    def setUp(self):
        super().setUp()
        self.base = record.read_state(self.run_dir)
        for target, name, value in (
                (record, "process_active", False),        # every loop here is gone
                (transitions, "is_superseded", True),          # a later merged run did the work
                (transitions, "tick_admission", True),
                (transitions, "exhausted_wait", "window"),
                (staffing, "run_workers", []),
                (staffing, "executable_models", []),
                (run, "run_scope_limits", (None, [])),
                (run, "spawn_bg", 0),
                (config, "role_groups", (None, None)),
                (worker, "auth_ok", (True, "")),       # the login is back
                (watch, "tell_parked", True),          # the parking's notice lands
                (orch, "start_in_slice", 4242)):
            self.stack.enter_context(patch.object(target, name, return_value=value))
        self.stack.enter_context(patch.object(watch.usage, "readiness",
                                              side_effect=lambda cfg, providers: providers))

    def passes(self):
        gone, now = str(self.root / "gone"), self.NOW
        return (
            ("resume_dead_loops", {"worktree": gone},
             lambda log: watch.resume_dead_loops(log=log, now=now)),
            ("recover_runs", {"state": "stalled"},
             lambda log: watch.recover_runs({}, log=log, now=now)),
            ("resume_waiting_login", {"state": "waiting_login", "waiting_for": "claude"},
             lambda log: watch.resume_waiting_login(log=log, now=now)),
            ("resume_exhausted", {"state": "exhausted"},
             lambda log: watch.resume_exhausted({}, {}, [], log=log, now=now)),
            ("resume_errored", {"state": "error", "error_retry_at": now},
             lambda log: watch.resume_errored(log=log, now=now)),
            ("resume_waiting", {"state": "waiting", "worktree": gone},
             lambda log: watch.resume_waiting(log=log, now=now)))

    def tear(self):
        (self.run_dir / "run.json").write_text('{"state": "runn')

    def another_writer(self):
        """A mark landing past the pass's lock, as `mark_delivery`'s does."""
        path = self.run_dir / "run.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "handback_pending": True}))

    def tick(self, state, run_pass, between, fail=False):
        """One pass over `state`, with `between` right after its first read; the pass's log.

        With `fail`, every read under the lock after that finds nothing, as a read can for a
        moment (too many open files) on a record that is whole.  `self.between` is what
        run.json held once `between` ran.
        """
        record.save_state(self.run_dir, {**self.base, **state})
        path, logs, self.between = self.run_dir / "run.json", [], None

        def read(real, run_dir, *args, **kw):
            if self.between is None:
                first = real(run_dir, *args, **kw)
                between()
                self.between = path.read_bytes()
                return first
            locked = str(run_dir) in getattr(record._RECOVERY_HELD, "paths", ())
            return None if fail and locked else real(run_dir, *args, **kw)
        with patch.object(record, "read_state", partial(read, record.read_state)), \
                patch.object(record, "read_matching", partial(read, record.read_matching)):
            run_pass(logs.append)
        return logs

    def test_every_pass_leaves_a_record_it_cannot_read_as_it_is_and_says_so(self):
        for name, state, run_pass in self.passes():
            for between, fail in ((self.tear, False), (self.another_writer, True)):
                with self.subTest(name, between=between.__name__):
                    logs = self.tick(state, run_pass, between, fail)
                    self.assertEqual((self.run_dir / "run.json").read_bytes(), self.between)
                    self.assertTrue(any(line.startswith("WARN")
                                        and "run.json cannot be read" in line
                                        for line in logs), logs)

    def test_every_pass_keeps_a_key_another_writer_set_while_it_decided(self):
        for name, state, run_pass in self.passes():
            with self.subTest(name):
                self.tick(state, run_pass, self.another_writer)
                self.assertNotEqual((self.run_dir / "run.json").read_bytes(), self.between)
                self.assertTrue(record.read_state(self.run_dir)["handback_pending"])

    def test_waiting_pass_leaves_a_member_that_joined_after_its_first_read(self):
        path = self.run_dir / "run.json"

        def joined():
            state = json.loads(path.read_text())
            state["waiting_on"] = {"line": deliver.merge_lock_path(
                "https://github.com/acme/widget.git", "origin/main").name, "joined": self.NOW}
            path.write_text(json.dumps(state))

        logs = self.tick({"state": "waiting", "worktree": str(self.root / "gone")},
                         lambda log: watch.resume_waiting(log=log, now=self.NOW), joined)
        self.assertEqual(path.read_bytes(), self.between)
        self.assertEqual(logs, [])

    def test_a_launch_leaves_a_record_it_cannot_read_as_it_is_and_says_so(self):
        # unreadable after the start: the child owns the run now, so the launch stands
        launch = lambda log: self.assertEqual(watch.launch_resume(self.run_dir.name, log), 4242)
        for between, fail in ((self.tear, False), (self.another_writer, True)):
            with self.subTest(between.__name__):
                logs = self.tick({}, launch, between, fail)
                self.assertEqual((self.run_dir / "run.json").read_bytes(), self.between)
                self.assertTrue(any(line.startswith("WARN") and "run.json cannot be read" in line
                                    for line in logs), logs)
        # unreadable before it: nothing is started
        self.tear()
        orch.start_in_slice.reset_mock()
        logs = []
        self.assertFalse(watch.launch_resume(self.run_dir.name, logs.append))
        orch.start_in_slice.assert_not_called()
        self.assertEqual((self.run_dir / "run.json").read_text(), '{"state": "runn')
        self.assertTrue(any(line.startswith("WARN") and "run.json cannot be read" in line
                            for line in logs), logs)
        self.tick({"scope": "none"}, launch, self.another_writer)
        state = record.read_state(self.run_dir)
        self.assertTrue(state["handback_pending"])
        self.assertIsNone(state["scope"])     # the launch's own placement, empty in a fake start


if __name__ == "__main__":
    unittest.main(verbosity=2)
