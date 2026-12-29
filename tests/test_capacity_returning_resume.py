"""Back from a lightweight waiter or head pickup, a resume carries on only its own queued launch (offline)."""

from contextlib import contextmanager, redirect_stdout
import errno, io, itertools, json, os, subprocess, sys, threading, unittest
from pathlib import Path
from unittest.mock import patch

from test_capacity_resume_owner import BASE, REPO, Replaced, ResumeSandbox, TASK
from fixtures.akbin import rerun_on_tmpfs
from fixtures.clock import Clock
from fixtures.hand_in import submitting
from fixtures.sandbox import SHM
from agentkit import box, config, gate, gitcall, handback, history, host, job as jobs, orch, record, run, versions, waiter, watch, worker

BOX_REFUSED = config.Error("worker box cannot start: no room")
TASK_FULL = BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")
PR_URL = "https://github.com/acme/demo/pull/42"
PR = {"title": "Acme", "author": "bravo", "baseRefName": "main", "headRefOid": "a" * 40}


class WorkingResume(ResumeSandbox):
    # A scratch run must have no checkout above it, even with TMPDIR in the repo.
    directory = SHM or Path("/tmp")

    def setUp(self):
        super().setUp(directory=self.directory)
        self.enterContext(patch.dict(os.environ, AGENTKIT_RUN="", AK_PARENT_RUN="", AK_RUN_LOG=""))
        self.enterContext(patch.object(host, "alive", side_effect=lambda pid: pid in (os.getpid(), self.other_pid)))
        for obj, attr, value in ((host, "process_cgroup", None), (run.jobs, "forget_owner_words", None), (run, "collect_usage", {}),
                                 (run.usage, "pick_order", ["opus", "astra"]), (run, "resume_models", ("opus", "astra"))):
            self.enterContext(patch.object(obj, attr, return_value=value))
        self.roles, self.counted = [], None
        self.enterContext(patch.object(worker, "call", side_effect=submitting(self.work)))
        self.kills = self.enterContext(patch.object(worker, "kill_marked", return_value=True))

    def work(self, cfg, name, body, workspace, out_dir, role, session, **_kw):
        self.roles.append(role)
        if role == "executor-scratch":
            (workspace / "done").write_text("ok\n")
            return 0, "## Summary\nFixed Acme.", "build", False
        return 0, "VERDICT: PASS\n## Findings\n- none", "review", False


class ReturningResume(WorkingResume):
    def setUp(self):
        super().setUp()
        self.target = self.receipt("target", queued_at=BASE - 10, base=None, base_sha=None, branch=None, repo=None)
        self.path, self.log_path = self.target / "run.json", self.target / "log.txt"
        self.argv = self.wait_and_promote(self.target, self.promote)
        self.head_marker = self.pickup_at_head(self.target)
        self.enterContext(patch.dict(os.environ, {config.RUN_DIR_ENV: str(self.target), waiter.SLOT_WAIT_ENV: self.counted}))

    def wait_and_promote(self, target, on_sleep):
        real_main = waiter.main
        def capture(argv):
            try:
                return real_main(argv)
            finally:
                self.counted = os.environ.get(waiter.SLOT_WAIT_ENV)
        with patch.object(waiter, "main", side_effect=capture):
            return super().wait_and_promote(target, on_sleep)

    def pickup_at_head(self, target):
        seen, cap = [], lambda _e, l: (seen.append((list(l), os.environ.get(waiter.SLOT_WAIT_ENV))), (_ for _ in ()).throw(Replaced()))
        with patch.dict(os.environ, {config.RUN_DIR_ENV: str(target)}), \
                patch.object(sys, "argv", [str(REPO / "bin" / "ak"), "run", "resume", target.name]), \
                patch.object(run, "_PICKUP_START", "rev1"), self.assertRaises(Replaced):
            os.environ.pop(waiter.SLOT_WAIT_ENV, None)
            run.pickup_while_queued(target, execv=cap, current="rev2")
        self.assertEqual((seen[0][0][2:4], len((seen[0][1] or "").split())), (["run", "resume"], 1))
        return seen[0][1]

    def promote(self, now, name=None):
        os.environ["AK_MIN_FREE_MB"] = "0"
        for run_id in ("holder", "ahead"):
            with record.record(config.RUNS / run_id) as state:
                state.update(state="pass", slot_waiting=False)
        (config.RUNS / ".slots.queue").write_text(json.dumps({"at": now, "queue": [name or self.target.name]}))

    def untouched(self, before, log_before=None, target=None):
        target = target or self.target
        path = target / "run.json"
        self.assertEqual((path.read_bytes() if path.exists() else None, (target / "result.md").exists(), self.roles, self.stops),
                         (before, False, [], []))
        log_before is not None and self.assertEqual((target / "log.txt").read_bytes(), log_before)
        [spy.assert_not_called() for spy in (*self.spies, self.kills)]

    def ended(self, call):
        code, result = None, None
        with patch.object(run, "lone_run", return_value=True), \
                patch.object(run.os, "_exit", side_effect=SystemExit) as exited, redirect_stdout(io.StringIO()):
            try:
                result = call()
            except SystemExit:
                code = exited.call_args.args[0]
        return code, result

    def flaky_identity(self):
        drop, orig = [], host.process_identity
        return drop, patch.object(host, "process_identity", side_effect=lambda p: None if p == os.getpid() and drop and drop.pop() else orig(p))

    def test_head_pickup_marks_resume_only_clears_failed_exec_and_preserves_accounting(self):
        for behind in (None, (BASE, BASE)):  # failed exec leaves no marker set on head or waiter pickup
            with self.subTest(failed_exec=bool(behind)), patch.dict(os.environ, {config.RUN_DIR_ENV: str(self.target)}), \
                    patch.object(sys, "argv", [str(REPO / "bin" / "ak"), "run", "resume", self.target.name]), patch.object(run, "_PICKUP_START", "rev1"):
                os.environ.pop(waiter.SLOT_WAIT_ENV, None)
                self.assertFalse(run.pickup_while_queued(self.target, behind, execv=lambda *_a: (_ for _ in ()).throw(OSError("exec failed")), current="rev2"))
                self.assertNotIn(waiter.SLOT_WAIT_ENV, os.environ)
        for cli in (["run", "acme.md"], ["run", "--review-pr", "https://github.com/acme/repo/pull/1"]):  # other launches unchanged
            seen = []
            with self.subTest(launch=cli[1]), patch.dict(os.environ, {config.RUN_DIR_ENV: str(self.target)}), \
                    patch.object(sys, "argv", [str(REPO / "bin" / "ak"), *cli]), patch.object(run, "_PICKUP_START", "rev1"):
                os.environ.pop(waiter.SLOT_WAIT_ENV, None)
                self.assertTrue(run.pickup_while_queued(self.target, execv=lambda _e, l: seen.append((l, os.environ.get(waiter.SLOT_WAIT_ENV))), current="rev2"))
                self.assertEqual((seen[0][1], waiter.SLOT_WAIT_ENV in os.environ), (None, False))
        before_wait, probed, (drop, id_patch) = history.get(self.target.name)["slot_wait_seconds"], [], self.flaky_identity()
        with id_patch, patch.dict(os.environ, {waiter.SLOT_WAIT_ENV: self.head_marker}), \
                patch.object(box, "check", side_effect=lambda: (probed.append(str(self.target) in getattr(record._RECOVERY_HELD, "paths", ())), drop.append(True))), \
                patch.object(record, "process_owner", return_value={"pid": os.getpid(), "process_identity": None}):
            self.assertEqual(run.cmd_resume(self.argv), 0, self.log_path.read_text())
            self.assertNotIn(waiter.SLOT_WAIT_ENV, os.environ)
        self.passed()
        self.assertEqual((probed, history.get(self.target.name)["slot_wait_seconds"]), ([False], before_wait))

    def test_stale_and_replaced_returns_are_left_as_found(self):
        identity, pin, original, moved = self.own["process_identity"], str(config.HOME / "previous-ak"), self.path.read_bytes(), self.target.with_name("collected")
        (job := config.JOBS / self.target.name).mkdir(parents=True)
        cases = (("changed start ticks", dict(process_identity={**identity, "ticks": identity["ticks"] + 1}), {}),
                 ("changed boot", dict(process_identity={**identity, "boot": "another-boot"}), {}),
                 ("live replacement", self.other_owner, {}), ("transfer", dict(state="queued", slot_waiting=True, **self.other_owner), {}),
                 ("dead replacement", dict(pid=self.other_pid + 1), {}), ("dead pinned replacement", dict(pid=self.other_pid + 1, ak_checkout=pin), {}),
                 ("admitted", dict(state="running", slot_waiting=False), {}), ("stopped", dict(state="stopped", verdict="STOPPED", slot_waiting=False), {}),
                 ("removed from queue", dict(slot_waiting=False), {}), ("changed run id", dict(run_id="other"), {}),
                 ("pending handoff", dict(launch_pending=True), {}), ("missing receipt", None, {}), ("collected", "collect", {}),
                 ("changed directory", {}, {config.RUN_DIR_ENV: str(config.RUNS / "other")}), ("same-named job", {}, None))
        for mode, marker in (("waiter", self.counted), ("head", self.head_marker)):
            for case, changes, env in cases:
                with self.subTest(mode=mode, case=case), patch.dict(os.environ, {waiter.SLOT_WAIT_ENV: marker, **(env or {})}), \
                        patch.object(versions, "enter") as enter, patch.object(jobs, "cmd_job_resume") as job_resume, \
                        patch.object(box, "check", side_effect=AssertionError("box probe ran on stale return")):
                    moved.exists() and moved.rename(self.target)
                    jobs.receipt_path(job).unlink(missing_ok=True)
                    env is None and jobs.save_job(job, {"job_id": job.name, "tasks": []})
                    job_before = jobs.receipt_path(job).read_bytes() if env is None else None
                    self.path.write_bytes(original)
                    self.target.rename(moved) if changes == "collect" else self.path.unlink() if changes is None else record.save_state(self.target, {**json.loads(original), **changes})
                    check_dir = moved if changes == "collect" else self.target
                    before, log_before = ((check_dir / "run.json").read_bytes() if (check_dir / "run.json").exists() else None), (check_dir / "log.txt").read_bytes()
                    versions.dispatch(["run", "resume", *self.argv])
                    self.assertEqual(run.cmd_resume(self.argv), 1)
                    self.untouched(before, log_before, target=check_dir)
                    self.assertEqual((enter.call_count, job_resume.call_count), (0, 0))
                    job_before is not None and self.assertEqual(jobs.receipt_path(job).read_bytes(), job_before)
            moved.exists() and moved.rename(self.target)

    def unstarted(self):
        self.enterContext(patch.object(run, "_PICKUP_START", "rev2"))
        self.enterContext(patch.object(run, "installed_head", return_value="rev2"))
        return {**record.read_state(self.target), "worktree": None, "scope": "none", "judged_on": "rev2",
                "launch_opts": {"--rounds": "1", "--no-merge": True}}

    def test_the_old_resume_notice_cannot_reach_a_new_launch(self):
        original, result = self.unstarted(), self.target / "result.md"

        def snapshot():
            return self.path.read_bytes(), self.log_path.read_bytes(), result.read_bytes() if result.exists() else None

        def replace():
            self.assertNotIn(str(self.target), getattr(record._RECOVERY_HELD, "paths", ()))
            self.replace(self.target)
            self.log_path.rename(self.target / "previous.log")
            self.log_path.touch()
            taken.append(snapshot())

        def flush():
            if line and line in out.getvalue():
                replace()
                if failed:
                    raise OSError("terminal lost")

        cases = ((None, False), ("resume target:", False), ("resume target:", True), ("old launch receipt", False))
        for marker, (line, failed) in itertools.product((self.counted, ""), cases):
            taken, out = [], io.StringIO()
            state = dict(original)
            if line == "old launch receipt":
                state.pop("launch_opts")
            record.save_state(self.target, state)
            with self.subTest(returning=bool(marker), at=line, failed=failed), patch.dict(os.environ, {waiter.SLOT_WAIT_ENV: marker}), \
                    patch.object(jobs, "answer_job_line", side_effect=lambda _: None if line else replace()), \
                    redirect_stdout(out), patch.object(out, "flush", side_effect=flush), patch.object(run, "drive", wraps=run.drive) as launch:
                self.assertEqual(run.cmd_resume(self.argv), 1)
                self.assertEqual(taken, [snapshot()])
                if not line:
                    self.assertEqual(out.getvalue(), "")
                launch.assert_not_called()
                self.untouched(*taken[0][:2])

    def test_detached_notices_are_complete_before_stdout_closes(self):
        state, opening = self.unstarted(), os.open

        def checked_open(path, flags, *args, **kw):
            if Path(path) == self.log_path:
                self.assertIn(str(self.target), getattr(record._RECOVERY_HELD, "paths", ()))
                self.assertTrue(flags & os.O_NONBLOCK and flags & os.O_NOFOLLOW)
            return opening(path, flags, *args, **kw)

        state.pop("launch_opts")
        record.save_state(self.target, state)
        os.environ.pop(waiter.SLOT_WAIT_ENV)
        self.log_path.write_bytes(b"")
        with self.log_path.open("a") as out, redirect_stdout(out), patch.object(run, "drive", return_value=0) as launch:
            self.assertTrue(gitcall.log_is_stdout(self.target))
            with patch.object(out, "flush", side_effect=OSError("cannot flush stdout")), patch.object(os, "open", checked_open):
                self.assertEqual(run.cmd_resume(self.argv), 0)
            launch.assert_called_once()
            lines = self.log_path.read_text().splitlines()
            self.assertEqual([line[11:] for line in lines], [
                f"resume target: {self.target / 'task.md'}",
                "old launch receipt has no saved options; recovery keeps work local (--no-merge)"])
            for line in lines:
                self.assertRegex(line, r"^\[\d\d:\d\d:\d\d\] ")
            self.replace(self.target)
            self.log_path.write_text("")
        self.assertEqual(self.log_path.read_bytes(), b"")

    def test_an_owned_notice_failure_releases_the_queue_place(self):
        original = self.unstarted()
        for error, output in ((OSError(errno.EIO, "terminal lost"), "flush"), (ValueError("terminal closed"), "flush"),
                              (OSError(errno.ENOSPC, "log full"), "open")):
            record.save_state(self.target, original)
            self.stops.clear()
            with self.subTest(error=error), redirect_stdout(io.StringIO()) as out, \
                    patch.object(out if output == "flush" else run, output, create=True, side_effect=error):
                with self.assertRaises(type(error)) as raised:
                    run.cmd_resume(self.argv)
                self.assertIs(raised.exception, error)
                state = record.read_state(self.target)
                self.assertEqual((state["state"], state["slot_waiting"], state["error"]), ("error", False, str(error)))
                self.assertIn(str(error), (self.target / "result.md").read_text())
                self.assertEqual([s["pid"] for s in self.stops], [os.getpid()])

    def test_an_unreadable_receipt_or_unsafe_log_ends_the_notice(self):
        original = self.unstarted()
        for path, kind in itertools.product((self.path, self.log_path), ("link", "fifo")):
            def swap():
                saved = path.rename(path.with_suffix(".saved"))
                if kind == "link":
                    path.symlink_to(saved)
                else:
                    os.mkfifo(path)
                    # Keep both ends open so even an ordinary open would finish.
                    self.addCleanup(os.close, os.open(path, os.O_RDWR | os.O_NONBLOCK))

            record.save_state(self.target, original)
            self.log_path.write_bytes(b"")
            with self.subTest(path=path.name, kind=kind), redirect_stdout(io.StringIO()) as out, \
                    patch.object(out, "flush", side_effect=swap), patch.object(run, "drive") as launch:
                if path == self.path:
                    self.assertEqual(run.cmd_resume(self.argv), 1)
                else:
                    with self.assertRaises(OSError) as raised:
                        run.cmd_resume(self.argv)
                    state = record.read_state(self.target)
                    self.assertEqual((state["state"], state["slot_waiting"], state["error"]), ("error", False, str(raised.exception)))
                launch.assert_not_called()
                path.unlink()
                path.with_suffix(".saved").rename(path)
                self.assertEqual(self.log_path.read_bytes(), b"")

    def locked(self):
        return str(self.target) in getattr(record._RECOVERY_HELD, "paths", ())

    def rejudged(self, original, **changes):
        """The unstarted launch as its waiter hands it back to newer code, whose checks judge it again."""
        self.path.unlink()
        record.save_state(self.target, {**original, "judged_on": "rev1", **changes})
        self.log_path.write_bytes(b"")
        (self.target / "result.md").unlink(missing_ok=True)
        self.stops.clear()
        for spy in self.spies:
            spy.reset_mock()

    def take(self):
        """A successor takes the launch, its receipt and log as they must then stay."""
        self.assertFalse(self.locked())
        self.replace(self.target)
        self.log_path.write_text("replacement log\n")
        return self.path.read_bytes(), self.log_path.read_bytes()

    def test_a_transfer_during_rejudgment_leaves_the_replacement_untouched(self):
        original, down = self.unstarted(), config.Error("GitHub is down")
        fresh = {key: value for key, value in original.items() if key != "resume_from"}
        review = {"review_pr": PR_URL, "launch_opts": {"--review-pr": PR_URL}}
        launches = (("waiter", self.counted, lambda _: run.cmd_resume(self.argv), original),
                    ("detached resume", "", lambda _: run.cmd_resume(self.argv), original),
                    ("detached launch", self.counted, run.main, fresh))
        stages = ((run.taskfile, "checks_refusal", None, {}), (run.taskfile, "checks_refusal", "too many checks", {}),
                  (run, "task_project", None, {}), (run, "launch_policy", {"review_rounds": 1}, {}),
                  (run, "launch_policy", down, {}), (run, "pr_view", PR, review),
                  (run, "pr_writer", (False, None, None), review), (run, "pr_writer", (True, None, None), review))
        for (name, marker, launch, state), (owner, stage, answer, changes) in itertools.product(launches, stages):
            taken = []

            def check(*_args, **_kw):
                taken.append(self.take())
                if answer is down:
                    raise down
                return answer

            self.rejudged(state, **changes)
            with self.subTest(launch=name, stage=stage, answer=answer), redirect_stdout(io.StringIO()), \
                    patch.dict(os.environ, {waiter.SLOT_WAIT_ENV: marker}), patch.object(run, "pr_view", return_value=PR), \
                    patch.object(owner, stage, side_effect=check), patch.object(run, "drive") as work:
                self.assertEqual(launch(["--review-pr", PR_URL] if changes else [str(self.target / "task.md")]), 1)
                work.assert_not_called()
                self.assertEqual(len(taken), 1)
                self.untouched(*taken[0])

    def test_a_transfer_at_the_terminal_keeps_later_lines_out_of_the_replacement(self):
        original = self.unstarted()
        for line, refusal, code in (("--- preflight", None, 1), ("result:", None, 1), ("ERROR too many", "too many checks", 2)):
            taken = []

            def say(message):
                printed = gitcall.say(message)
                if message.startswith(line):
                    taken.append(self.take())
                return printed

            self.rejudged(original)
            with self.subTest(at=line), redirect_stdout(io.StringIO()), patch.object(run, "say", side_effect=say), \
                    patch.object(run.taskfile, "checks_refusal", return_value=refusal), \
                    patch.object(run, "announce_safely") as told, patch.object(run, "drive") as work:
                self.assertEqual(run.cmd_resume(self.argv), code)
                self.assertEqual(taken, [(self.path.read_bytes(), self.log_path.read_bytes())])
                self.assertEqual((self.target / "result.md").exists(), bool(refusal))
                told.assert_not_called()
                work.assert_not_called()

    def test_a_refusal_is_logged_once_its_locks_are_released(self):
        original, opening = self.unstarted(), open

        def hand_back(_state, run_dir, log, _cfg):
            self.assertFalse(self.locked())
            with handback.delivery_lock(run_dir):
                log("the seat is busy")
                self.assertFalse(self.log_path.is_file() and "the seat is busy" in self.log_path.read_text())

        self.spies[1].side_effect = lambda _seat: self.assertFalse(self.locked())
        opened, told = f"resume target: {self.target / 'task.md'}", ["ERROR too many checks", "the seat is busy"]
        for fault, said in ((None, told), (OSError(errno.EIO, "terminal lost"), told), (ValueError("terminal closed"), told),
                            ("detached", told), ("full", []), ("fifo", None)):
            refused = []

            def refuse(_every):
                refused.append(1)
                if fault == "fifo":
                    self.log_path.unlink()
                    os.mkfifo(self.log_path)
                return "too many checks"

            def say(message):
                self.assertNotIn(fault, ("detached", "full"))   # their stdout is the log, which takes each line once
                if refused and isinstance(fault, Exception):
                    raise fault
                return gitcall.say(message)

            def append(path, *args, **kw):
                if refused and fault == "full":
                    raise OSError(errno.ENOSPC, "log full")
                return opening(path, *args, **kw)

            self.rejudged(original)
            with self.subTest(fault=fault), self.log_path.open("a") as log, \
                    redirect_stdout(log if isinstance(fault, str) else io.StringIO()), patch.object(run, "say", side_effect=say), \
                    patch.object(run, "open", append, create=True), patch.object(run.taskfile, "checks_refusal", side_effect=refuse), \
                    patch.object(run, "announce_safely", side_effect=hand_back):
                self.assertEqual(run.cmd_resume(self.argv), 2)
            if said is not None:
                self.assertEqual([line[11:] for line in self.log_path.read_text().splitlines()], [opened, *said])
            self.spies[1].assert_called_once()
            state = record.read_state(self.target)
            self.assertEqual((state["state"], state["slot_waiting"], state["error"]), ("error", False, "too many checks"))
            self.assertIn("too many checks", (self.target / "result.md").read_text())

    def test_a_launch_lost_behind_a_history_writer_leaves_the_replacements_row(self):
        original, writing = self.unstarted(), history._writing

        def fifo():
            self.path.unlink()
            os.mkfifo(self.path)

        def note():
            with record.record(self.target) as state:
                state["notes"] = ["still mine"]

        for change, code, kind in ((self.take, 1, "task"), (fifo, 1, "task"), (note, 0, "PR")):
            waited = []

            @contextmanager
            def contended():
                if not waited:
                    waited.append(self.assertFalse(self.locked()))
                    change()
                with writing():
                    yield

            self.rejudged(original, review_pr=PR_URL, launch_opts={"--review-pr": PR_URL})
            history.update_run(self.target.name, kind="task")
            with self.subTest(change=change.__name__), redirect_stdout(io.StringIO()), patch.object(run, "pr_view", return_value=PR), \
                    patch.object(run, "pr_writer", return_value=(False, None, None)), \
                    patch.object(history, "_writing", contended), patch.object(run, "drive", return_value=0) as work:
                self.assertEqual(run.cmd_resume(self.argv), code)
                self.assertEqual((len(waited), work.call_count, history.get(self.target.name)["kind"]), (1, 1 - code, kind))
        state = record.read_state(self.target)
        self.assertEqual((state["judged_on"], state["notes"], state["title"]), ("rev2", ["still mine"], "Review PR #42: Acme"))

    def test_a_transfer_at_admission_leaves_the_replacement_queued(self):
        admission, transferred = gate.admission, []
        def transfer(*held):     # after its own queue entry is saved, before it asks for the slot
            record.save_state(self.target, {**record.read_state(self.target), **self.other_owner})
            transferred.append(self.path.read_bytes())
            return admission(*held)
        with patch.object(gate, "admission", side_effect=transfer):
            self.assertEqual(run.cmd_resume(self.argv), 1)
        self.untouched(transferred[0])

    def test_a_transfer_while_the_install_is_read_stops_the_waiter_unheard(self):
        os.environ["AK_MIN_FREE_MB"] = "99999"
        now, taken = [float(self.counted.split()[1])], []
        def updated_install():     # a successor takes the launch as the sleeping waiter looks for new code
            self.replace(self.target)
            taken.append((self.path.read_bytes(), self.log_path.read_bytes()))
            return "rev2"
        clock = Clock(lambda delay: (now.__setitem__(0, now[0] + delay), self.promote(now[0])))
        clock.time = clock.monotonic = lambda: now[0]
        with patch.object(gate, "time", clock), patch.object(run, "_PICKUP_START", "rev1"), \
                patch.object(run, "installed_head", side_effect=updated_install), \
                patch.object(run.os, "execv", side_effect=Replaced) as execv, patch.object(run, "loop", side_effect=AssertionError("work ran")):
            self.assertEqual(run.cmd_resume(self.argv), 1)
        execv.assert_not_called()
        self.untouched(*taken[0])

    def test_a_checkout_lost_before_admission_ends_only_its_own_launch(self):
        prior, resolve, left = record.read_state(self.target), gitcall.common_dir, []
        old, retired = Path(prior["worktree"]), Path(prior["worktree"]).with_name("retired")
        subprocess.run(["git", "init", "-q", str(old)], check=True)
        back, direct = {**prior, "repo": str(old)}, {**prior, "repo": str(old), "state": "interrupted", "slot_waiting": False}
        # taken by a successor during the probe or still its own; back from its waiter or resumed by hand;
        # its checkout gone before git names its directory or after
        for taken, receipt, named in itertools.product((True, False), (back, direct), (False, True)):
            def lose(path, env=None):
                common = resolve(path, env) if named else None
                if path == old:
                    taken and self.replace(self.target); left.append(self.path.read_bytes()); old.rename(retired)
                return common or resolve(path, env)
            retired.exists() and retired.rename(old); record.save_state(self.target, receipt); left.clear(); self.stops.clear()
            with self.subTest(taken=taken, direct=receipt is direct, named=named), patch.dict(os.environ), \
                    patch.object(gitcall, "common_dir", side_effect=lose), \
                    patch.object(run, "loop", side_effect=AssertionError("work")), patch.object(run.worktrees, "settle_run"):
                receipt is direct and [os.environ.pop(key) for key in (config.RUN_DIR_ENV, waiter.SLOT_WAIT_ENV)]
                code = run.cmd_resume(self.argv)
                if taken:
                    self.assertEqual(code, 1); self.untouched(left[0])
                else:   # once git named it, a directory gone is no checkout git refused: an error, retried
                    self.assertEqual((code, record.read_state(self.target)["state"], [s["pid"] for s in self.stops]),
                                     ((2, "error") if named else (1, "exhausted")) + ([os.getpid()],))

    def test_host_box_failure_preserves_own_queue_and_never_speaks_in_replacement(self):
        original, moved = self.path.read_bytes(), self.target.with_name("collected")
        for mode, marker in (("waiter", self.counted), ("head", self.head_marker)):
            for failure in (BOX_REFUSED, TASK_FULL):
                self.path.write_bytes(original); self.log_path.write_text("")
                held, (drop, id_patch) = [], self.flaky_identity()
                def fail_probe(err=failure, d=drop):
                    held.append(str(self.target) in getattr(record._RECOVERY_HELD, "paths", ())); d.append(True); raise err
                with self.subTest(mode=mode, genuine=type(failure).__name__), id_patch, \
                        patch.dict(os.environ, {waiter.SLOT_WAIT_ENV: marker}), patch.object(box, "check", side_effect=fail_probe):
                    self.assertEqual(self.ended(lambda: run.cmd_resume(self.argv)), (os.EX_TEMPFAIL, None))
                self.assertEqual(held, [False]); self.untouched(original)
                isinstance(failure, config.Error) and self.assertIn("worker box cannot start", self.log_path.read_text())
        for case, mutate in (("replaced", lambda: self.replace(self.target)),
                             ("dead replacement", lambda: record.save_state(self.target, {**json.loads(original), "pid": self.other_pid + 1})),
                             ("stopped", lambda: record.save_state(self.target, {**json.loads(original), "state": "stopped", "slot_waiting": False})),
                             ("removed", self.path.unlink), ("collected", lambda: self.target.rename(moved))):
            for failure in (BOX_REFUSED, TASK_FULL, None):
                moved.exists() and moved.rename(self.target)
                self.path.write_bytes(original); self.log_path.write_text("replacement log\n")
                expected_log, after_mutate = self.log_path.read_bytes(), []
                def race(fn=mutate, err=failure, name=case):
                    self.assertNotIn(str(self.target), getattr(record._RECOVERY_HELD, "paths", ()))
                    fn(); after_mutate.append(original if name == "collected" else (self.path.read_bytes() if self.path.exists() else None))
                    if err is not None:
                        raise err
                with self.subTest(case=case, failure=type(failure).__name__ if failure else "ok"), patch.object(box, "check", side_effect=race):
                    self.assertEqual(self.ended(lambda: run.cmd_resume(self.argv)), (None, 1))
                moved.exists() and moved.rename(self.target); self.untouched(after_mutate[0], expected_log)
        self.path.write_bytes(original); self.log_path.write_text("replacement log\n")
        expected_log, real_parse, snap = self.log_path.read_bytes(), run.taskfile.parse_task, []
        with patch.object(run.taskfile, "parse_task", side_effect=lambda p: (self.replace(self.target), snap.append(self.path.read_bytes()), real_parse(p))[2]):
            self.assertEqual(run.cmd_resume(self.argv), 1)
        self.untouched(snap[0], expected_log)

    def test_admitted_resume_leaves_the_queue_reason_behind(self):
        queued = record.read_state(self.target)
        self.assertEqual((queued["state"], queued["slot_waiting"], queued["slot_wait_reason"], queued["slot_wait_kind"]),
                         ("queued", True, gate.slot_line(1), "count"))
        began, since = map(float, self.counted.split())
        clock = Clock(lambda _: self.fail("an extra poll"))
        clock.time = clock.monotonic = lambda: since + 3
        argv = [str(REPO / "bin" / "ak"), "run", "resume", *self.argv]
        running = []

        def work(*args, **kw):
            running.append(record.read_state(self.target))
            return self.work(*args, **kw)

        with patch.object(sys, "argv", argv), patch.object(sys, "orig_argv", [sys.executable, *argv]), \
                patch.object(gate, "time", clock), patch.object(worker, "call", side_effect=submitting(work)):
            self.assertEqual(run.cmd_resume(self.argv), 0, self.log_path.read_text())
        self.passed()
        self.assertEqual(history.get(self.target.name)["slot_wait_seconds"], clock.time() - began)
        self.assertEqual([s["state"] for s in running], ["running", "running"])
        for state in [*running, record.read_state(self.target)]:
            self.assertEqual((state["slot_waiting"], state["slot_waited"], state["queued_at"]), (False, True, queued["queued_at"]))
            self.assertEqual((state["started_at"], state["slot_started_at"], state["ak_checkout"]), (queued["started_at"], clock.time(), str(REPO)))
            self.assertNotIn("slot_wait_reason", state)
            self.assertNotIn("slot_wait_kind", state)

    def test_its_own_return_is_admitted_with_its_counted_wait_and_fingerprint(self):
        began, since = map(float, self.counted.split())
        self.assertEqual(history.get(self.target.name)["slot_wait_seconds"], since - began)
        clock, admission, admitted, probed, (drop, id_patch) = Clock(lambda _: self.fail("an extra poll")), gate.admission, [], [], self.flaky_identity()
        clock.time = clock.monotonic = lambda: since + 3
        with id_patch, patch.object(box, "check", side_effect=lambda: (probed.append(str(self.target) in getattr(record._RECOVERY_HELD, "paths", ())), drop.append(True))), \
                patch.object(gate, "time", clock), patch.object(gate, "admission", side_effect=lambda *held: (admitted.append(record.read_state(self.target)["process_identity"]), admission(*held))[1]), \
                patch.object(record, "process_owner", return_value={"pid": os.getpid(), "process_identity": None}):
            self.assertEqual(run.cmd_resume(self.argv), 0, self.log_path.read_text())
            self.assertNotIn(waiter.SLOT_WAIT_ENV, os.environ)
        self.passed()
        self.assertEqual((probed, admitted, history.get(self.target.name)["slot_wait_seconds"]), ([False], [self.own["process_identity"]], since + 3 - began))
        old, make = self.receipt("old-round", queued_at=BASE - 10, rounds=2, round_summaries=[{"round": 1, "verdict": "FAIL"}],
                                 base=None, base_sha=None, branch=None, repo=None), self.receipt
        with patch.dict(os.environ, {config.RUN_DIR_ENV: str(old), waiter.SLOT_WAIT_ENV: ""}), \
                patch.object(self, "receipt", side_effect=lambda n, *a, **kw: make(n, *a, **({**kw, "first": True} if n == "ahead" else kw))):
            argv = self.wait_and_promote(old, lambda now: self.promote(now, old.name))
        with patch.dict(os.environ, {config.RUN_DIR_ENV: str(old), waiter.SLOT_WAIT_ENV: self.counted}), \
                patch.object(run, "drive", side_effect=lambda _c, d, *_a, **_kw: 0 if gate.wait_for_slot(d)["state"] == "running" else 2):
            self.assertEqual(run.cmd_resume(argv), 0)
        self.assertEqual((record.read_state(old)["state"], record.read_state(old)["queued_at"]), ("running", BASE - 10))
        record.save_state(old, {**record.read_state(old), "state": "pass", "slot_waiting": False})
        legacy = self.receipt("legacy-return", queued_at=BASE - 10, process_identity=None, started_at=self.own["process_identity"]["started_at"],
                              base=None, base_sha=None, branch=None, repo=None)
        real_read, cmd = Path.read_bytes, b"\x00".join(x.encode() for x in ("python3", "/opt/ak/bin/ak", "run", "resume", legacy.name)) + b"\x00"
        with patch.dict(os.environ, {config.RUN_DIR_ENV: str(legacy), waiter.SLOT_WAIT_ENV: self.head_marker}), \
                patch.object(Path, "read_bytes", lambda p: cmd if str(p) == f"/proc/{os.getpid()}/cmdline" else real_read(p)), \
                patch.object(run, "drive", side_effect=lambda _c, d, *_a, **_kw: 0 if gate.wait_for_slot(d)["state"] == "running" else 2):
            self.assertEqual(run.cmd_resume([legacy.name]), 0)
        self.assertEqual((record.read_state(legacy)["state"], record.read_state(legacy)["process_identity"]), ("running", self.own["process_identity"]))

    def test_explicit_fresh_resume_reads_under_lock_after_probe_and_recovers_dead_waiter(self):
        [os.environ.pop(key) for key in (config.RUN_DIR_ENV, waiter.SLOT_WAIT_ENV)]
        replaced = []
        with patch.object(box, "check", side_effect=lambda: (self.assertNotIn(str(self.target), getattr(record._RECOVERY_HELD, "paths", ())),
                                                             self.replace(self.target), replaced.append(self.path.read_bytes()))), \
                self.assertRaisesRegex(config.Error, f"still running as pid {self.other_pid}"):
            run.cmd_resume([self.target.name])
        self.untouched(replaced[0])
        record.save_state(self.target, {**record.read_state(self.target), "state": "queued", "slot_waiting": True,
                                        "resume_from": "interrupted", "pid": self.other_pid + 1})
        self.assertEqual(run.cmd_resume([self.target.name]), 0, self.log_path.read_text())
        self.passed()

    def test_pinned_resume_waits_light_and_keeps_its_checkout(self):
        installed, pin = config.HOME / "installed-ak", config.HOME / "pinned-ak"
        installed.symlink_to(REPO); pin.symlink_to(REPO)
        record.save_state(self.target, {**record.read_state(self.target), "state": "pass", "slot_waiting": False})
        self.receipt("holder", state="running", queued_at=BASE - 30, **self.other_owner)
        self.receipt("ahead", state="queued", queued_at=BASE - 20, **self.other_owner)
        pinned = self.receipt("pinned-exhausted", queued_at=BASE - 10, resume_from="exhausted", ak_checkout=str(pin),
                              base=None, base_sha=None, branch=None, repo=None)
        history.start_run(pinned.name, repo="acme", started_at=BASE)
        now, captured, relaunch, routed, granted_execs = [BASE], [], [], [], []
        make_clock = lambda step: (c := Clock(step), setattr(c, "time", lambda: now[0]), setattr(c, "monotonic", lambda: now[0]))[0]
        cap = lambda out: lambda _e, l: (out.append((list(l), dict(os.environ))), (_ for _ in ()).throw(Replaced()))
        pin_argv = [str(pin / "bin" / "ak"), "run", "resume", pinned.name]
        # 1. Detached pinned resume behind another launch transfers to the lightweight waiter with empty version.
        with patch.dict(os.environ, {config.RUN_DIR_ENV: str(pinned), waiter.SLOT_WAIT_ENV: ""}), \
                patch.object(config, "REPO", pin), patch.object(sys, "argv", pin_argv), \
                patch.object(gate, "time", make_clock(lambda _: self.fail("pinned controller should have handed off to the lightweight waiter before sleeping"))), \
                patch.object(run.os, "execv", side_effect=cap(captured)), patch.object(run, "_PICKUP_START", "rev1"), \
                patch.object(run, "installed_head", side_effect=AssertionError("pinned polled git")), self.assertRaises(Replaced):
            run.cmd_resume([pinned.name])
        waiter_argv, waiter_env = captured[0]
        self.assertEqual((waiter_argv[1:4], waiter_argv[9], waiter_argv[10:], waiter_env[waiter.SLOT_WAIT_ENV], waiter.SLOT_LAUNCH_ENV in waiter_env),
                         (["-I", "-S", waiter.__file__], "", [sys.executable, *pin_argv], f"{BASE} {BASE}", True))
        queued = record.read_state(pinned)
        self.assertEqual((queued["state"], queued["resume_from"], queued["ak_checkout"], queued["queued_at"], queued["pid"]),
                         ("queued", "exhausted", str(pin), BASE - 10, os.getpid()))

        # 2. Waiter sleeps behind without polling git, counts wait, then promotes back under the same PID.
        polls = [0]
        def waiter_sleep(delay):
            now[0] += delay; polls[0] += 1
            if polls[0] == 1:
                (config.RUNS / ".slots.queue").write_text(json.dumps({"at": now[0], "queue": ["ahead", pinned.name]}))
            else:
                self.promote(now[0], pinned.name)
        with patch.dict(os.environ, waiter_env, clear=True), patch.object(waiter, "time", make_clock(waiter_sleep)), \
                patch.object(waiter.os, "execv", side_effect=cap(relaunch)), \
                patch.object(waiter, "head", side_effect=AssertionError("pinned waiter polled git")), self.assertRaises(Replaced):
            waiter.main(waiter_argv[4:])
        back_argv, back_env = relaunch[0]
        waiter_wait = now[0] - BASE
        self.assertGreater(waiter_wait, 0)
        self.assertEqual((back_argv, back_env[waiter.SLOT_WAIT_ENV], waiter.SLOT_LAUNCH_ENV in back_env, history.get(pinned.name)["slot_wait_seconds"]),
                         ([sys.executable, *pin_argv], f"{BASE} {now[0]}", False, waiter_wait))

        # 3. Returning through versions.dispatch from a VERSIONS checkout routes via live() without following a pin.
        ver_dir = config.HOME / versions.VERSIONS / "v1"
        with patch.dict(os.environ, {**back_env, versions.CODE_ENV: str(ver_dir)}, clear=True), \
                patch.object(config, "REPO", ver_dir), patch.object(versions, "live", return_value=installed), \
                patch.object(versions, "enter", side_effect=AssertionError("entered pin before ownership")), \
                patch.object(versions.os, "execve", side_effect=lambda _e, l, env: (routed.append((list(l), dict(env))), (_ for _ in ()).throw(Replaced()))), \
                self.assertRaises(Replaced):
            versions.dispatch(["run", "resume", pinned.name])
        live_argv, live_env = routed[0]
        self.assertEqual((live_argv, versions.CODE_ENV in live_env, live_env[waiter.SLOT_WAIT_ENV], live_env[config.RUN_DIR_ENV]),
                         ([sys.executable, str(installed / "bin" / "ak"), "run", "resume", pinned.name], False, back_env[waiter.SLOT_WAIT_ENV], str(pinned)))

        # 4. On live(), a pinned head does not pick up a newer install while waiting, then admits and enters its pin.
        live_env["AK_MIN_FREE_MB"] = "99999"
        head_clock = make_clock(lambda d: (now.__setitem__(0, now[0] + d), os.environ.__setitem__("AK_MIN_FREE_MB", "0")))
        with patch.dict(os.environ, live_env, clear=True), patch.object(config, "REPO", installed), \
                patch.object(versions, "live", return_value=installed), \
                patch.object(sys, "argv", live_argv[1:]), patch.object(sys, "orig_argv", live_argv), \
                patch.object(gate, "time", head_clock), patch.object(run, "_PICKUP_START", "rev1"), \
                patch.object(run, "installed_head", side_effect=AssertionError("pinned head polled git")), \
                patch.object(versions.os, "execv", side_effect=cap(granted_execs)), self.assertRaises(Replaced):
            versions.dispatch(["run", "resume", pinned.name])
            run.cmd_resume([pinned.name])
        pin_entry_argv, pin_entry_env = granted_execs[0]
        self.assertGreater(now[0] - BASE, waiter_wait)
        admitted = record.read_state(pinned)
        self.assertEqual((pin_entry_argv, waiter.SLOT_WAIT_ENV in pin_entry_env, pin_entry_env[versions.CODE_ENV],
                          history.get(pinned.name)["slot_wait_seconds"], admitted["state"], admitted["ak_checkout"], admitted["queued_at"], admitted["pid"]),
                         ([sys.executable, str(REPO / "bin" / "ak"), "run", "resume", pinned.name], False, str(REPO),
                          now[0] - BASE, "running", str(REPO), BASE - 10, os.getpid()))

        # 5. Entered pinned checkout keeps its granted slot through versions.dispatch and runs the work there.
        with patch.dict(os.environ, pin_entry_env, clear=True), patch.object(config, "REPO", REPO), \
                patch.object(versions, "live", return_value=installed), \
                patch.object(sys, "argv", pin_entry_argv[1:]), patch.object(sys, "orig_argv", pin_entry_argv), \
                patch.object(os, "execv", side_effect=AssertionError("unexpected exec in pinned checkout")):
            versions.dispatch(["run", "resume", pinned.name])
            self.assertEqual(run.cmd_resume([pinned.name]), 0, (pinned / "log.txt").read_text())
            self.assertEqual((versions.GRANTED_ENV in os.environ, waiter.SLOT_WAIT_ENV in os.environ), (False, False))
        self.passed(pinned)
        self.assertEqual(record.read_state(pinned)["ak_checkout"], str(REPO))

    def test_pinned_pickup_guards_and_fallback(self):
        pin = str(config.HOME / "pinned-ak")
        pinned = self.receipt("pinned-guard", queued_at=BASE - 10, resume_from="exhausted", ak_checkout=pin,
                              base=None, base_sha=None, branch=None, repo=None)
        base_state, receipt_path, log_path = record.read_state(pinned), pinned / "run.json", pinned / "log.txt"
        original_bytes, log_before = receipt_path.read_bytes(), log_path.read_bytes()
        resume_argv = [str(REPO / "bin" / "ak"), "run", "resume", pinned.name]
        history.start_run(pinned.name, repo="acme", started_at=BASE)

        # Pinned head never picks up a new version, and pinned non-resumes never enter the waiter.
        for label, behind, argv in (
            ("pinned head", None, resume_argv),
            ("pinned fresh run", (BASE, BASE), [str(REPO / "bin" / "ak"), "run", "acme.md"]),
            ("pinned pr review", (BASE, BASE), [str(REPO / "bin" / "ak"), "run", "--review-pr", PR_URL]),
        ):
            with self.subTest(case=label), patch.dict(os.environ, {config.RUN_DIR_ENV: str(pinned)}), \
                    patch.object(sys, "argv", argv), patch.object(run, "_PICKUP_START", "rev1"), \
                    patch.object(run, "installed_head", side_effect=AssertionError("pinned polled git")):
                os.environ.pop(waiter.SLOT_WAIT_ENV, None)
                os.environ.pop(waiter.SLOT_LAUNCH_ENV, None)
                self.assertFalse(run.pickup_while_queued(pinned, behind, execv=lambda *_: self.fail("unexpected exec"), current="rev2"))
                self.assertEqual((waiter.SLOT_WAIT_ENV in os.environ, waiter.SLOT_LAUNCH_ENV in os.environ, log_path.read_bytes()),
                                 (False, False, log_before))

        # Detached, thread, job, argv, symlink and missing-birth guards return False without exec.
        (job_dir := config.JOBS / pinned.name).mkdir(parents=True)
        for label, env, argv, state_patch, extra in (
            ("no RUN_DIR_ENV", {config.RUN_DIR_ENV: ""}, resume_argv, {}, None),
            ("wrong RUN_DIR_ENV", {config.RUN_DIR_ENV: str(self.target)}, resume_argv, {}, None),
            ("worker thread", {config.RUN_DIR_ENV: str(pinned)}, resume_argv, {}, "thread"),
            ("job muted", {config.RUN_DIR_ENV: str(pinned)}, resume_argv, {}, "muted"),
            ("same-named job", {config.RUN_DIR_ENV: str(pinned)}, resume_argv, {}, "same_job"),
            ("--bg argv", {config.RUN_DIR_ENV: str(pinned)}, [*resume_argv, "--bg"], {}, None),
            ("other run argv", {config.RUN_DIR_ENV: str(pinned)}, [str(REPO / "bin" / "ak"), "run", "resume", "other"], {}, None),
            ("linked receipt", {config.RUN_DIR_ENV: str(pinned)}, resume_argv, {}, "symlink"),
            ("missing birth", {config.RUN_DIR_ENV: str(pinned)}, resume_argv, {"process_identity": None}, None),
            ("unavailable birth", {config.RUN_DIR_ENV: str(pinned)}, resume_argv, {}, "no_birth"),
        ):
            with self.subTest(guard=label), patch.dict(os.environ, env), patch.object(sys, "argv", argv), \
                    patch.object(run, "_PICKUP_START", "rev1"):
                os.environ.pop(waiter.SLOT_WAIT_ENV, None)
                os.environ.pop(waiter.SLOT_LAUNCH_ENV, None)
                record.save_state(pinned, {**base_state, **state_patch})
                jobs.receipt_path(job_dir).unlink(missing_ok=True)
                if extra == "same_job":
                    jobs.save_job(job_dir, {"job_id": pinned.name, "tasks": []})
                elif extra == "symlink":
                    saved = (pinned / "run.json").rename(pinned / "real.json")
                    (pinned / "run.json").symlink_to(saved)
                try:
                    call = lambda: run.pickup_while_queued(pinned, (BASE, BASE), execv=lambda *_: self.fail("unexpected exec"))
                    if extra == "thread":
                        out = []
                        t = threading.Thread(target=lambda: out.append(call()))
                        t.start(); t.join(30)
                        self.assertEqual(out, [False])
                    elif extra == "muted":
                        with jobs.job_muted():
                            self.assertFalse(call())
                    elif extra == "no_birth":
                        with patch.object(host, "process_identity", return_value=None):
                            self.assertFalse(call())
                    else:
                        self.assertFalse(call())
                    self.assertEqual((waiter.SLOT_WAIT_ENV in os.environ, waiter.SLOT_LAUNCH_ENV in os.environ), (False, False))
                finally:
                    jobs.receipt_path(job_dir).unlink(missing_ok=True)
                    if extra == "symlink":
                        (pinned / "run.json").unlink()
                        (pinned / "real.json").rename(pinned / "run.json")

        # Lost or invalid receipts raise StopRequested without touching replacement or setting env markers.
        birth = base_state["process_identity"]
        for label, changes, validate in (
            ("replaced pid", self.other_owner, None),
            ("other boot", {"process_identity": {**birth, "boot": "previous-boot"}}, None),
            ("other ticks", {"process_identity": {**birth, "ticks": birth["ticks"] + 1}}, None),
            ("running", {"state": "running", "slot_waiting": False}, None),
            ("stopped", {"state": "stopped", "slot_waiting": False}, None),
            ("not slot_waiting", {"slot_waiting": False}, None),
            ("launch_pending", {"launch_pending": True}, None),
            ("wrong run_id", {"run_id": "other"}, None),
            ("bad resume_from", {"resume_from": "stopped"}, None),
            ("validate rejects", {}, lambda _s: (_ for _ in ()).throw(record.StopRequested)),
        ):
            with self.subTest(lost=label), patch.dict(os.environ, {config.RUN_DIR_ENV: str(pinned)}), \
                    patch.object(sys, "argv", resume_argv), patch.object(run, "_PICKUP_START", "rev1"):
                os.environ.pop(waiter.SLOT_WAIT_ENV, None)
                os.environ.pop(waiter.SLOT_LAUNCH_ENV, None)
                receipt_path.write_bytes(original_bytes)
                record.save_state(pinned, {**base_state, **changes})
                before = receipt_path.read_bytes()
                with self.assertRaises(record.StopRequested):
                    run.pickup_while_queued(pinned, (BASE, BASE), execv=lambda *_: self.fail("unexpected exec"), validate=validate)
                self.assertEqual((receipt_path.read_bytes(), waiter.SLOT_WAIT_ENV in os.environ, waiter.SLOT_LAUNCH_ENV in os.environ),
                                 (before, False, False))

        # Failed exec clears both markers and retains the pin; lost launch in waiter exits harmlessly.
        receipt_path.write_bytes(original_bytes)
        with patch.dict(os.environ, {config.RUN_DIR_ENV: str(pinned)}), patch.object(sys, "argv", resume_argv), \
                patch.object(run, "_PICKUP_START", "rev1"):
            os.environ.pop(waiter.SLOT_WAIT_ENV, None)
            os.environ.pop(waiter.SLOT_LAUNCH_ENV, None)
            tried = []
            def fail_exec(*_):
                tried.append(1)
                raise OSError("exec failed")
            self.assertFalse(run.pickup_while_queued(pinned, (BASE, BASE), execv=fail_exec))
            self.assertEqual((tried, waiter.SLOT_WAIT_ENV in os.environ, waiter.SLOT_LAUNCH_ENV in os.environ, record.read_state(pinned)["ak_checkout"]),
                             ([1], False, False, pin))
            captured = []
            self.assertTrue(run.pickup_while_queued(pinned, (BASE, BASE), execv=lambda _e, l: captured.append((list(l), dict(os.environ)))))
            waiter_argv, waiter_env = captured[0]
            self.assertEqual(waiter_argv[9], "")
            self.replace(pinned)
            replaced = (pinned / "run.json").read_bytes()
            now = [BASE]
            clock = Clock(lambda d: (now.__setitem__(0, now[0] + d), (config.RUNS / ".slots.queue").write_text(json.dumps({"at": now[0], "queue": [pinned.name]}))))
            clock.time = clock.monotonic = lambda: now[0]
            with patch.dict(os.environ, waiter_env, clear=True), patch.object(waiter, "time", clock), \
                    patch.object(waiter.os, "execv", side_effect=AssertionError("lost launch exec'd")), \
                    self.assertRaises(SystemExit):
                waiter.main(waiter_argv[4:])
            self.assertEqual(((pinned / "run.json").read_bytes(), history.get(pinned.name)["slot_wait_seconds"]), (replaced, 0))

        # A returning started pinned child taken over during answer_job_line must not append to the successor's log.
        receipt_path.write_bytes(original_bytes)
        taken_log = []
        def takeover(_state):
            self.assertNotIn(str(pinned), getattr(record._RECOVERY_HELD, "paths", ()))
            self.replace(pinned)
            log_path.write_text("replacement log\n")
            taken_log.append((receipt_path.read_bytes(), log_path.read_bytes()))
        with log_path.open("a") as out, redirect_stdout(out), \
                patch.dict(os.environ, {config.RUN_DIR_ENV: str(pinned), waiter.SLOT_WAIT_ENV: self.counted}), \
                patch.object(sys, "argv", resume_argv), \
                patch.object(jobs, "answer_job_line", side_effect=takeover), \
                patch.object(run, "drive", side_effect=AssertionError("work ran")):
            self.assertTrue(gitcall.log_is_stdout(pinned))
            self.assertEqual(run.cmd_resume([pinned.name]), 1)
        self.assertEqual(taken_log, [(receipt_path.read_bytes(), log_path.read_bytes())])

        # Unpinned behavior preserved: resume_from="error" with ak_checkout stays unpinned (passes version and picks up head).
        receipt_path.write_bytes(original_bytes)
        record.save_state(pinned, {**base_state, "resume_from": "error"})
        with patch.dict(os.environ, {config.RUN_DIR_ENV: str(pinned)}), patch.object(sys, "argv", resume_argv), \
                patch.object(run, "_PICKUP_START", "rev1"):
            seen = []
            self.assertTrue(run.pickup_while_queued(pinned, (BASE, BASE), execv=lambda _e, l: seen.append(list(l))))
            self.assertEqual(seen[0][9], "rev1")
            seen.clear()
            self.assertTrue(run.pickup_while_queued(pinned, None, execv=lambda _e, l: seen.append(list(l)), current="rev2"))
            self.assertEqual(seen[0][2:4], ["run", "resume"])

    def passed(self, target=None):
        state = record.read_state(target or self.target)
        self.assertEqual((state["state"], state["verdict"], state["pid"], state["queued_at"]), ("pass", "PASS", os.getpid(), BASE - 10))
        self.assertEqual((self.roles, len(self.stops)), (["executor-scratch", "reviewer-scratch"], 1))


class RestoredWaiter(WorkingResume):
    def setUp(self):
        super().setUp()
        os.environ.pop(config.JOB_DIR_ENV, None)  # as watch._tick_env does
        read = host._stat_fields
        self.stat = ["S", "1", str(os.getpid()), str(os.getpid()), "0"]

        def stat(root, *args):
            if args != ("self",):
                return read(root, *args)
            if self.stat is None:
                raise FileNotFoundError
            return self.stat

        self.enterContext(patch.object(host, "_stat_fields", stat))
        self.enterContext(patch.object(handback, "redress_seat"))
        self.enterContext(patch.object(run, "_PICKUP_START", "rev1"))
        self.installed = self.enterContext(patch.object(run, "installed_head", return_value="rev1"))
        self.enterContext(patch.object(gate, "SLOT_POLL", 30.0))
        self.now, self.rounds = BASE, 2
        self.clock = Clock(lambda _: self.fail("full ak slept behind the head"))
        self.clock.time = self.clock.monotonic = lambda: self.now
        for module in (gate, waiter, history):
            self.enterContext(patch.object(module, "time", self.clock))
        self.first = self.receipt("first", queued_at=BASE - 20, **self.other_owner)
        self.target = self.receipt("acme", worktree=False, repo=None, scope=None, queued_at=BASE - 10,
                                   pid=self.other_pid + 1, stall_resume_at=BASE, rounds=2,
                                   launch_opts={"--rounds": "2", "--no-merge": True})
        with record.record(self.target) as state:
            state.pop("resume_from")
        (self.target / "task.md").write_text(TASK.replace("test -f done", "test -f done && echo ok >> proof"))
        history.start_run("acme", repo="acme", started_at=BASE)
        with patch.object(orch, "start_in_slice", return_value=os.getpid()) as start:
            self.assertEqual(watch.launch_resume("acme"), os.getpid())
        self.argv, _, env, self.log, _ = start.call_args.args
        self.assertNotIn(config.RUN_DIR_ENV, env)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(patch.object(sys, "argv", self.argv[1:]))
        self.execv = self.enterContext(patch.object(os, "execv", side_effect=Replaced))

    def resume(self):
        with self.log.open("a") as out, redirect_stdout(out):
            return run.main(sys.argv[2:])

    def advance(self, delay):
        self.now += delay

    def promote(self, delay):
        self.advance(delay)
        self.clock.sleep = lambda _: self.fail("extra poll after promotion")
        with record.record(self.first) as state:
            state.update(state="pass", slot_waiting=False)
        gate._save_queue(0, ["acme"])

    def wake(self, *, install=False):
        def place_owned(directory, log, place=run.place_here):
            self.assertNotIn(config.RUN_DIR_ENV, os.environ)
            self.assertTrue(self.own.items() <= record.read_state(directory).items())
            return place(directory, log)

        with patch.object(run, "place_here", side_effect=place_owned) as placed, self.assertRaises(Replaced):
            self.resume()
        placed.assert_called_once()
        self.assertEqual(self.roles, [])
        self.assertEqual(os.environ[config.RUN_DIR_ENV], str(self.target))
        self.assertEqual(gate.slot_queue()[2], ["first", "acme"])
        queued = record.read_state(self.target)
        self.assertEqual(queued["scope"], "none")  # placed without a user manager
        self.assertTrue(self.own.items() <= queued.items())
        self.assertEqual((queued["state"], queued["resume_from"], queued["queued_at"], queued["rounds"]),
                         ("queued", "interrupted", BASE - 10, self.rounds))
        self.assertEqual(queued["launch_opts"], {"--rounds": "2", "--no-merge": True})
        self.wait(install=install)
        self.assertEqual(record.read_state(self.target), queued)

    def wait(self, *, install=False):
        self.execv.assert_called_once()
        args = self.execv.call_args.args[1]
        self.assertEqual(args[1:4], ["-I", "-S", waiter.__file__])
        self.clock.sleep = self.advance if install else self.promote
        with patch.object(waiter, "head", return_value="rev2"), self.assertRaises(Replaced):
            waiter.main(args[4:])
        self.assertEqual(self.execv.call_args.args[1], self.argv)
        self.execv.reset_mock()
        self.assertEqual(history.get("acme")["slot_wait_seconds"], self.now - BASE)
        if install:
            run._PICKUP_START = self.installed.return_value = "rev2"

    def finish(self):
        self.advance(3)  # reentry belongs to the same wait
        self.assertEqual(self.resume(), 0, self.log.read_text())
        self.execv.assert_not_called()
        self.assertEqual(history.get("acme")["slot_wait_seconds"], self.now - BASE)
        state = record.read_state(self.target)
        self.assertTrue(self.own.items() <= state.items())
        self.assertEqual((state["state"], state["queued_at"], state["rounds"]), ("pass", BASE - 10, self.rounds))
        self.assertEqual((state["scope"], state["judged_on"]), ("none", self.installed.return_value))
        self.assertEqual(self.roles, ["executor-scratch", "reviewer-scratch"])
        self.assertEqual((config.WORK / "acme" / "proof").read_text(), "ok\n")

    def test_waiter_returns_to_one_round_of_work(self):
        self.wake()
        self.finish()

    def test_new_install_keeps_the_requested_rounds(self):
        self.rounds = 3
        self.argv.extend(["--rounds", "3"])
        sys.argv[:] = self.argv[1:]
        self.wake(install=True)
        self.promote(0)
        self.finish()

    def test_task_away_only_while_picking_up_an_install(self):
        self.wake(install=True)
        task = self.target / "task.md"
        away = task.rename(self.target / "away")
        with self.assertRaises(Replaced):
            self.resume()
        away.rename(task)
        self.wait()
        self.finish()

    def test_replacement_during_adopted_preflight(self):
        path, result = self.target / "run.json", self.target / "result.md"
        result.write_text("previous result")
        original = path.read_bytes()

        def snapshot():
            return path.read_bytes(), self.log.read_bytes(), result.read_bytes(), history.get("acme")

        def take(*_args):
            self.assertEqual(os.environ[config.RUN_DIR_ENV], str(self.target))
            self.assertNotIn(str(self.target), getattr(record._RECOVERY_HELD, "paths", ()))
            self.replace(self.target)
            taken.append(snapshot())
            return refusal

        for refusal in (None, "new rule"):
            path.write_bytes(original)
            taken = []
            with self.subTest(refusal=refusal), patch.dict(os.environ), patch.object(run.taskfile, "checks_refusal", take), \
                    patch.object(run, "drive") as launch:
                self.assertEqual(self.resume(), 1)
                self.assertEqual(taken, [snapshot()])
                launch.assert_not_called()
                self.execv.assert_not_called()

    def poll_to_admission(self):
        self.clock.sleep = self.promote
        with patch.object(run, "loop", side_effect=Replaced) as work, self.assertRaises(Replaced):
            self.resume()
        work.assert_called_once()
        self.assertNotIn(waiter.SLOT_WAIT_ENV, os.environ)
        self.assertNotIn(waiter.SLOT_LAUNCH_ENV, os.environ)

    def stays_in_process(self):
        marker = os.environ.get(config.RUN_DIR_ENV)
        self.poll_to_admission()
        self.execv.assert_not_called()
        self.assertEqual(os.environ.get(config.RUN_DIR_ENV), marker)

    def test_failed_exec_keeps_polling(self):
        self.execv.side_effect = OSError
        self.poll_to_admission()
        self.execv.assert_called_once()
        self.assertEqual(self.execv.call_args.args[1][3], waiter.__file__)
        self.assertEqual(history.get("acme")["slot_wait_seconds"], self.now - BASE)
        state = record.read_state(self.target)
        self.assertTrue(self.own.items() <= state.items())
        self.assertEqual((state["queued_at"], state["scope"], state["rounds"]), (BASE - 10, "none", 2))

    def test_failed_exec_still_checks_ownership_at_admission(self):
        path, taken = self.target / "run.json", []

        def transfer(delay):
            self.promote(delay)
            with record.record(self.target) as state:
                state["process_identity"] = self.other_owner["process_identity"]
            taken.append((path.read_bytes(), self.log.read_bytes()))

        self.execv.side_effect = OSError
        self.clock.sleep = transfer
        self.assertEqual(self.resume(), 1)
        self.execv.assert_called_once()
        self.assertEqual(taken, [(path.read_bytes(), self.log.read_bytes())])
        self.assertEqual((history.get("acme")["slot_wait_seconds"], history.phases("acme")), (0, []))
        self.assertEqual(self.roles, [])
        self.assertFalse((self.target / "result.md").exists())

    def test_foreground(self):
        self.log = self.root / "output"
        self.stays_in_process()

    def test_terminal_with_output_redirected_to_log(self):
        self.stat[4] = "123"
        self.stays_in_process()

    def test_noninteractive_shell_with_output_redirected_to_log(self):
        self.stat[2:4] = ["1", "1"]
        self.stays_in_process()

    def test_missing_proc(self):
        self.stat = None
        self.stays_in_process()

    def test_linked_directory(self):
        moved = self.target.rename(self.root / "relocated")
        self.target.symlink_to(moved, target_is_directory=True)
        self.stays_in_process()

    def test_missing_birth_cannot_pick_up_an_install_at_the_head(self):
        self.installed.return_value = "rev2"
        with patch.object(record, "process_owner", return_value=dict(pid=os.getpid(), process_identity=None)):
            self.stays_in_process()

    def test_job(self):
        with run.jobs.job_muted():
            self.stays_in_process()

    def test_job_task(self):
        with record.record(self.target) as state:
            state["job_id"] = "batch"
        self.stays_in_process()

    def test_unrelated_marker(self):
        os.environ[config.RUN_DIR_ENV] = str(self.first)
        self.stays_in_process()

    def test_started(self):
        with record.record(self.target) as state:
            state["worktree"] = str(self.root)
        self.stays_in_process()

    def test_error_retry(self):
        with record.record(self.target) as state:
            state["resume_from"] = "error"
        self.stays_in_process()

    def test_pinned_stays_on_its_version_even_when_promoted(self):
        with record.record(self.target) as state:
            state["ak_checkout"] = str(config.REPO)
        self.installed.return_value = "rev2"
        self.stays_in_process()
        self.assertEqual(record.read_state(self.target)["ak_checkout"], str(config.REPO))


if __name__ == "__main__":
    if not SHM:
        WorkingResume.directory = rerun_on_tmpfs(WorkingResume.directory)
    unittest.main(verbosity=2)
