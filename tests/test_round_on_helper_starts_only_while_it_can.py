"""A round's piece starts on the suite helper only while its run goes on, and a piece that cannot
start there runs its commands here (`gate.run_round`).  In-process, the helper and the launch
faked, in a temporary directory."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
import errno
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import activity, check_activity, gate, helper, history, host, menu, piece_activity, worker
from agentkit import record as run_record

AWAY = helper.Away("acme-mac", "key", "repo", "image", 1, 2, 1024, 1, "main", "", "")


class RoundOnHelper(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ak-test-round-on-helper-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run_dir = self.root / "run"
        self.run_dir.mkdir()
        self.said, self.here = [], []
        self.addCleanup(patch.stopall)
        patch.object(gate, "suite_cost", return_value=(None, 1, 410)).start()
        patch.object(gate, "run_done_when", side_effect=self.run_here).start()
        patch.object(gate.suite_times, "handed", return_value="").start()
        patch.object(helper, "start", return_value=(AWAY, "")).start()
        patch.object(helper, "reports", return_value=(b"",) * 4).start()
        self.finish = patch.object(helper, "finish").start()

    def run_here(self, cmds, *_a, **_kw):
        self.here.extend(cmds)
        return True, "$ true\n[exit 0]"

    def round(self):
        return gate.run_round(["true"], self.root, self.root / "donewhen.log", set(), 60,
                              self.said.append, 60, self.run_dir)

    def worker(self, pid=None, slot=10):
        state = dict(run_id=self.run_dir.name, state="running", slot_started_at=slot,
                     step="done-when", step_at=time.time(),
                     **run_record.process_owner(pid))
        (self.run_dir / "run.json").write_text(json.dumps(state))
        return check_activity.worker_state(self.run_dir)

    def evidence(self, state, ready):
        deadline = time.monotonic() + 10
        while True:
            seen = check_activity.running_worker(self.run_dir, state)
            if ready(seen):
                return seen
            if time.monotonic() >= deadline:
                self.fail(f"last worker evidence: {seen!r}")
            time.sleep(.01)

    def test_only_the_worker_that_still_owns_the_snapshot_can_publish(self):
        original = self.worker()
        with subprocess.Popen(["cat"], stdin=subprocess.PIPE) as replacement:
            current = self.worker(replacement.pid)
            for snapshot in (current, original):
                with check_activity.prepare_worker(self.run_dir, snapshot) as report:
                    self.assertIsNone(report)
        self.worker(slot=20)
        with check_activity.prepare_worker(self.run_dir, original) as report:
            self.assertIsNone(report)

    def test_neither_wait_nor_execution_follows_a_new_worker_or_slot(self):
        state = self.worker()
        frozen = dict(state, frozen_since=20)
        with (subprocess.Popen(["cat"], stdin=subprocess.PIPE) as replacement,
              subprocess.Popen(["cat"], stdin=subprocess.PIPE) as command,
              check_activity.prepare_worker(self.run_dir, state) as report):
            report.wait("1/1")()
            wait = self.evidence(state, lambda seen: isinstance(seen, check_activity.Waiting))
            self.assertFalse(wait)
            self.assertGreater(wait.since, 0)
            later = self.worker(slot=30)
            other = self.worker(replacement.pid)
            for current in (later, other):
                self.assertIsNone(check_activity.running_worker(self.run_dir, current))

            report.bind("1/1", "acme-mac")(command.pid)
            with patch.object(host, "frozen_cgroup", return_value="/held"):
                reason, _ = self.evidence(frozen, bool)
                self.assertEqual(reason, "running tests on acme-mac")
            for current in (later, other, dict(state, state="stopped"), dict(state, slot_waiting=True),
                            dict(state, launch_pending=True), dict(state, run_id="other")):
                self.assertIsNone(check_activity.running_worker(self.run_dir, current))
            command.stdin.close()
            command.wait()
            self.assertIsNone(check_activity.running_worker(self.run_dir, state))

    def test_refusal_clears_the_wait_before_local_fallback(self):
        state = self.worker()
        with check_activity.prepare_worker(self.run_dir, state) as report:
            report.wait("1/1")()
            self.evidence(state, lambda seen: isinstance(seen, check_activity.Waiting))
            report.finished("1/1")
            self.evidence(state, lambda seen: seen is None)
            with (subprocess.Popen(["cat"], stdin=subprocess.PIPE) as local,
                  patch.object(host, "frozen_cgroup", return_value="/held")):
                report.bind("1/1")(local.pid)
                self.evidence(state, lambda seen: seen is check_activity.SUSPENDED)

    def test_buffered_admission_after_exit_ends_the_wait_without_reporting_a_child(self):
        state = self.worker()
        cmd = piece_activity.Command(["bash", "-c", r"printf '\0admit\n'; echo result >&2"], None, "")
        for reaped in (False, True):
            with (self.subTest(reaped=reaped), check_activity.prepare_worker(self.run_dir, state) as report,
                  subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as client):
                report.wait("1/1")()
                self.evidence(state, lambda seen: isinstance(seen, check_activity.Waiting))
                if reaped:
                    client.wait()
                else:
                    os.waitid(os.P_PID, client.pid, os.WEXITED | os.WNOWAIT)
                log = cmd.log(client, b"\0admit\n", report.bind("1/1", "acme-mac"))
                self.assertEqual(next(log), b"result\n")
                self.evidence(state, lambda seen: seen is None)
                self.assertEqual(activity.current(self.run_dir), [])

    def test_another_child_born_during_the_wait_cannot_inherit_admission(self):
        state = self.worker()
        with (check_activity.prepare_worker(self.run_dir, state) as report,
              subprocess.Popen(["cat"], stdin=subprocess.PIPE) as replacement):
            born = host.proc_stat(replacement.pid).start
            with patch.object(check_activity, "_tick", return_value=born - 1):
                report.wait("1/1")()
            self.evidence(state, lambda seen: isinstance(seen, check_activity.Waiting))
            report.bind("1/1", "acme-mac")(replacement.pid)
            self.evidence(state, lambda seen: seen is None)

    def test_display_failures_leave_the_command_and_stops_alone(self):
        state = self.worker()
        with (patch.object(activity, "progress", side_effect=OSError),
              check_activity.prepare_worker(self.run_dir, state) as report):
            self.assertIsNone(report)
        with (self.assertRaises(run_record.StopRequested),
              patch.object(activity, "progress", side_effect=run_record.StopRequested),
              check_activity.prepare_worker(self.run_dir, state)):
            self.fail("stop swallowed")

    def test_only_the_slot_that_asked_gets_the_live_helper_even_while_paused(self):
        state = self.worker()
        frozen = dict(state, frozen_since=time.time())
        release = self.root / "release"
        cmd = ["bash", "-c", "until test -e release; do sleep .05; done"]
        stat = host.proc_stat

        def paused(pid):
            proc = stat(pid)
            return proc._replace(state="T") if pid == state["pid"] else proc

        with patch.object(helper, "piece", return_value=cmd), ThreadPoolExecutor(1) as pool:
            job = pool.submit(self.round)
            try:
                reason, since = self.evidence(state, bool)
                self.assertEqual(reason, "running tests on acme-mac")
                with patch.object(host, "proc_stat", paused):
                    for current in (state, frozen):
                        task = menu.task_projection(current, run_dir=self.run_dir)
                        self.assertEqual((task, task.reason, task.since), ((0, "moving"), reason, since))
                    self.assertEqual(menu.task_projection(dict(frozen, slot_started_at=20),
                                                          run_dir=self.run_dir), (0, "waiting"))
            finally:
                release.touch()
            self.assertTrue(job.result()[0])
        self.assertEqual(activity.current(self.run_dir), [])
        self.assertEqual(menu.task_projection(frozen, run_dir=self.run_dir), (0, "waiting"))

    def test_helper_preparation_cannot_give_the_next_slot_its_command(self):
        self.worker()

        def prepare(*_a, **_kw):
            self.worker(slot=20)
            return AWAY, ""

        with (patch.object(helper, "start", prepare),
              patch.object(gate.worker, "limited", return_value=(0, "", False)) as launch):
            self.assertTrue(self.round()[0])
        self.assertIsNone(launch.call_args.kwargs.get("on_child"))

    def test_only_the_client_and_its_watchdog_need_task_slots(self):
        self.worker()
        start = threading.Thread.start

        def one_thread(thread):
            if threading.active_count() >= cap:
                raise RuntimeError("can't start new thread")
            return start(thread)

        cap = threading.active_count() + 1
        with (patch.object(helper, "piece", return_value=["true"]),
              patch.object(threading.Thread, "start", one_thread)):
            self.assertTrue(self.round()[0])
        self.assertEqual(self.here, [])
        self.assertEqual(activity.current(self.run_dir), [])

    def test_failed_writer_start_cannot_spend_the_helpers_budget(self):
        self.worker()
        timed = []

        def unavailable(*_a, **_kw):
            timed.append(clock.monotonic.called)
            clock.monotonic.return_value = 120
            raise RuntimeError("can't start new thread")

        tail = "; head -c 262144 /dev/zero >&2"
        cmd = piece_activity.Command(["bash", "-c", "slot=image" + tail], "slot=", tail)
        with (patch.object(gate.gitcall._RUN_CONTEXT, "check", create=True) as clock,
              patch.object(ThreadPoolExecutor, "submit", unavailable),
              patch.object(helper, "piece", return_value=cmd)):
            clock.monotonic.return_value = 0
            self.assertTrue(self.round()[0])
        self.assertEqual(timed, [False])
        self.assertEqual(self.here, [])

    def test_refused_round_clears_capacity_wait_before_history_closes(self):
        state = self.worker()

        @contextmanager
        def history(*_a, **_kw):
            yield {}
            self.evidence(state, lambda seen: seen is None)

        def refuse(*_a, on_wait, **_kw):
            self.assertEqual(menu.task_projection(state, run_dir=self.run_dir).reason, "checking changes")
            on_wait()
            wait = self.evidence(state, lambda seen: isinstance(seen, check_activity.Waiting))
            task = menu.task_projection(state, run_dir=self.run_dir)
            self.assertEqual((task, task.reason, task.since), ((0, "waiting"), gate.GATE_WAIT, wait.since))
            return helper.FULL, "", False

        with patch.object(gate.history, "check", history), patch.object(gate.worker, "limited", refuse):
            self.assertTrue(self.round()[0])
        self.assertEqual(self.here, ["true"])
        self.assertEqual(activity.current(self.run_dir), [])

    def test_a_stop_during_display_setup_prevents_launch(self):
        state = self.worker()
        progress = activity.progress

        def stop(*args, **kw):
            (self.run_dir / "run.json").write_text(json.dumps(dict(state, state="stopped")))
            return progress(*args, **kw)

        with (patch.object(activity, "progress", stop), patch.object(gate.worker, "limited") as launch,
              self.assertRaises(run_record.StopRequested)):
            self.round()
        launch.assert_not_called()
        self.finish.assert_called_once_with(AWAY)
        self.assertEqual(self.here, [])

    def test_failed_argv_construction_is_recorded_before_local_fallback(self):
        self.worker()
        error = OSError(errno.E2BIG, "Argument list too long")
        with (patch.object(gate.history, "check") as history,
              patch.object(helper, "piece", side_effect=error)):
            self.assertTrue(self.round()[0])
        self.assertIs(history.return_value.__exit__.call_args.args[1], error)
        self.assertEqual(self.here, ["true"])
        self.assertEqual(activity.current(self.run_dir), [])

    def test_a_round_stopped_while_its_piece_prepared_starts_nothing_there(self):
        (self.run_dir / "run.json").write_text(json.dumps({"state": "stopped"}))
        with patch.object(gate.worker, "limited") as launch:
            with self.assertRaises(run_record.StopRequested):
                self.round()
        launch.assert_not_called()
        self.finish.assert_called_once_with(AWAY)
        self.assertEqual(self.here, [])

    @contextmanager
    def _reused_pid(self, old_pid):
        stat, wait = host.proc_stat, os.waitid
        with subprocess.Popen(["cat"], stdin=subprocess.PIPE) as sibling:
            remap = lambda pid: sibling.pid if pid == old_pid else pid
            with (patch.object(host, "proc_stat", lambda pid, *a, **kw: stat(remap(pid), *a, **kw)),
                  patch.object(os, "waitid", lambda kind, pid, flags: wait(kind, remap(pid), flags))):
                yield sibling

    def _until(self, check, timeout=5):
        deadline = time.monotonic() + timeout
        while not (value := check()):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.005)
        return value

    def _dark(self, parked):
        for _ in range(30):
            self.assertIsNone(check_activity.running(self.run_dir, parked))
            time.sleep(.005)

    def _cleanup_group(self, pgid, client):
        client.stdin.close()
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        client.stdout.read()

    def test_reaped_helper_admission_never_lights_a_parked_task_or_keeps_a_wait(self):
        parked = dict(run_id="acme", state="waiting", review=dict(verdict="PASS"),
                      waiting_on=dict(line="main", joined=1))
        tail = r'; printf "\0%s\n" "${slot#admit=}"; echo result >&2; exec sleep 15'
        for chosen in (False, True):
            with self.subTest(chosen=chosen):
                cmd = piece_activity.Command(["bash", "-c", "slot=image" + tail], "slot=", tail)
                raw_pids = []

                def delayed(proc, notice, on_child):
                    self._until(lambda: proc.returncode is not None, timeout=10)
                    with self._reused_pid(proc.pid):
                        yield from piece_activity.Command.log(cmd, proc, notice, on_child)
                        self.assertIsNone(piece_activity.client_exited(proc.pid))
                        self._dark(parked)

                cmd.log = delayed
                log_path = self.root / f"chosen-{chosen}.log"
                with check_activity.prepare([(self.run_dir, parked)]) as report:
                    wrapped = lambda pid: (raw_pids.append(pid), report.bind("1/1", "acme-mac")(pid))
                    if chosen:
                        with log_path.open("ab", buffering=0) as fh:
                            result = worker.limited(cmd, 0.2, output=piece_activity.chosen_output(fh),
                                                    stderr=subprocess.STDOUT, on_child=wrapped)
                        logged = log_path.read_bytes()
                    else:
                        out = io.BytesIO()
                        result = worker.limited(cmd, 0.2, output=out, stderr=subprocess.STDOUT, on_child=wrapped)
                        logged = out.getvalue()
                    self.assertEqual((result, logged, len(raw_pids)), ((worker.TIMEOUT, "", True), b"result\n", 1))
                    # No leftover context: a real live launch right after is shown.
                    with subprocess.Popen(["cat"], stdin=subprocess.PIPE) as live:
                        report.bind("1/1", "acme-mac")(live.pid)
                        self.assertEqual(self._until(lambda: check_activity.running(self.run_dir, parked))[0],
                                         "running tests on acme-mac")

    def test_mid_reap_admission_rejects_reused_pid_while_blocked_live_wait_stays_visible(self):
        parked = dict(run_id="acme", state="waiting", review=dict(verdict="PASS"),
                      waiting_on=dict(line="main", joined=1))
        state, notice = self.worker(), b"\0abcdef0123456789\n"
        # Mid-reap in _handle_exitstatus with a descendant still holding stdout open.
        for mode in ("landing-wait", "landing-poll", "worker-wait"):
            with self.subTest(mode=mode):
                cmd = piece_activity.Command(
                    ["bash", "-c", r"printf '\0abcdef0123456789\nresult\n'; read -r _ <&0 2>&- &"], None, "")
                ctx = (check_activity.prepare_worker(self.run_dir, state) if mode == "worker-wait"
                       else check_activity.prepare([(self.run_dir, parked)]))
                with (ctx as report, ThreadPoolExecutor(1) as pool,
                      subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, start_new_session=True) as client):
                    pgid, reaped, resume = client.pid, threading.Event(), threading.Event()
                    if mode == "worker-wait":
                        report.wait("1/1")()
                        self.evidence(state, lambda seen: isinstance(seen, check_activity.Waiting))
                    handle = client._handle_exitstatus
                    client._handle_exitstatus = lambda sts: (reaped.set(), resume.wait(5), handle(sts))
                    waiter = pool.submit(client.poll if mode == "landing-poll" else client.wait,
                                         *(() if mode == "landing-poll" else (5,)))
                    try:
                        if mode == "landing-poll":
                            deadline = time.monotonic() + 5
                            while not reaped.is_set():
                                if waiter.done():
                                    waiter = pool.submit(client.poll)
                                self.assertLess(time.monotonic(), deadline)
                                time.sleep(.005)
                        self.assertTrue(reaped.wait(5))
                        self.assertIsNone(client.returncode)
                        with self._reused_pid(client.pid):
                            self.assertEqual(next(cmd.log(client, notice, report.bind("1/1", "acme-mac"))), b"result\n")
                            resume.set()
                            self.assertEqual(waiter.result(timeout=5), 0)
                            if mode == "worker-wait":
                                self.evidence(state, lambda seen: seen is None)
                            else:
                                self._dark(parked)
                            self.assertEqual(activity.current(self.run_dir), [])
                    finally:
                        resume.set()
                        self._cleanup_group(pgid, client)

        def profiled(method, event, paused, resume):
            def pause(_frame, ev, fn):
                if ev == event and fn is os.waitpid:
                    paused.set()
                    resume.wait(5)

            sys.setprofile(pause)
            try:
                return method()
            finally:
                sys.setprofile(None)

        # waitpid has reaped the client but Popen hasn't received the result yet.
        for hold_pipe in (True, False):
            script = (r"printf '\0abcdef0123456789\nok\n'; read -r _ <&0 2>&- &" if hold_pipe
                      else r"printf '\0abcdef0123456789\nok\n'")
            short = piece_activity.Command(["bash", "-c", script], None, "")
            for mode in ("wait", "timed", "poll"):
                with (self.subTest(c_return=mode, hold_pipe=hold_pipe),
                      patch.object(sys, "_current_frames", side_effect=PermissionError),
                      check_activity.prepare([(self.run_dir, parked)]) as report, ThreadPoolExecutor(1) as pool,
                      subprocess.Popen(short, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       start_new_session=True) as client):
                    reaped, resume = threading.Event(), threading.Event()
                    os.waitid(os.P_PID, client.pid, os.WEXITED | os.WNOWAIT)
                    method = {"wait": client.wait, "timed": lambda: client.wait(5), "poll": client.poll}[mode]
                    waiter = pool.submit(profiled, method, "c_return", reaped, resume)
                    try:
                        self.assertTrue(reaped.wait(5))
                        self.assertIsNone(client.returncode)
                        with self._reused_pid(client.pid):
                            self.assertEqual(next(short.log(client, notice, report.bind("1/1", "acme-mac"))), b"ok\n")
                            resume.set()
                            self.assertEqual(waiter.result(timeout=5), 0)
                            self._dark(parked)
                    finally:
                        resume.set()
                        self._cleanup_group(client.pid, client)

        # The same lock is held before waitpid even starts, and while it waits on a
        # live client that may already have closed both captured streams.
        for pipes, mode in ((1, "closed"), (2, "closed"), (1, "c_call"), (1, "worker")):
            closed = mode == "closed"
            script = (r"printf '\0abcdef0123456789\n'; exec >&- 2>&-; read -r line" if closed
                      else r"printf '\0abcdef0123456789\nready\n'; read -r line")
            live_cmd = piece_activity.Command(["bash", "-c", script], None, "")
            ctx = (check_activity.prepare_worker(self.run_dir, state) if mode == "worker"
                   else check_activity.prepare([(self.run_dir, parked)]))
            deny = patch.object(sys, "_current_frames", side_effect=PermissionError)
            with (self.subTest(pipes=pipes, mode=mode), deny if mode == "worker" else nullcontext(),
                  ctx as report, ThreadPoolExecutor(1) as pool,
                  subprocess.Popen(live_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE if pipes == 2 else subprocess.DEVNULL) as client):
                if mode == "worker":
                    report.wait("1/1")()
                    self.evidence(state, lambda seen: isinstance(seen, check_activity.Waiting))
                log = live_cmd.log(client, notice, report.bind("1/1", "acme-mac"))
                before, resume = threading.Event(), threading.Event()
                waiter = (pool.submit(profiled, client.wait, "c_call", before, resume)
                          if mode == "c_call" else pool.submit(client.wait))
                try:
                    if mode == "c_call":
                        self.assertTrue(before.wait(5))
                    else:
                        self._until(client._waitpid_lock.locked)
                    self.assertEqual(b"".join(log) if closed else next(log), b"" if closed else b"ready\n")
                    shown = (self.evidence(state, bool) if mode == "worker"
                             else self._until(lambda: check_activity.running(self.run_dir, parked)))
                    self.assertEqual(shown[0], "running tests on acme-mac")
                    self.assertFalse(waiter.done())
                finally:
                    resume.set()
                    client.stdin.write(b"done\n")
                    client.stdin.close()
                    self.assertEqual(b"".join(log), b"")
                    self.assertEqual(waiter.result(timeout=5), 0)
        self.assertIsNone(piece_activity.client_exited(client.pid))
        self.assertFalse(client._waitpid_lock.locked())
        # An interrupted callback never leaks admission context or locks the client.
        with subprocess.Popen(live_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as interrupted:
            try:
                with self.assertRaises(KeyboardInterrupt):
                    list(live_cmd.log(interrupted, notice, lambda _pid: (_ for _ in ()).throw(KeyboardInterrupt)))
                self.assertIsNone(piece_activity.client_exited(interrupted.pid))
                self.assertFalse(interrupted._waitpid_lock.locked())
            finally:
                interrupted.stdin.write(b"done\n")
                interrupted.stdin.close()
                interrupted.wait(timeout=5)

    def test_a_piece_that_cannot_start_there_runs_its_commands_here(self):
        too_long = OSError(errno.E2BIG, "Argument list too long")
        with patch.object(gate.worker, "limited", side_effect=too_long):
            ok, text = self.round()
        self.assertTrue(ok)
        self.assertEqual(self.here, ["true"])
        self.finish.assert_called_once_with(AWAY)
        self.assertIn("done-when runs here: helper acme-mac failed (exit 126)", self.said)
        self.assertTrue(text.startswith("On the suite helper acme-mac, as one piece: [exit 126]\n"
                                         "[Errno 7] Argument list too long\n\n$ true\n[exit 0]"),
                        text)

    def test_a_helper_red_where_the_list_then_passed_here_is_left_out_for_the_round(self):
        for name, value in (("HOME", self.root), ("STATE", self.root / "state")):
            patch.object(history.config, name, value).start()
        cmds = ["true", "test -d ."]
        red, green = ("\n".join(cmds), 1, "acme-mac"), [(cmd, 0) for cmd in cmds]

        def keep(run, rows):
            history.start_run(run, repo=self.root)
            for cmd, code, place, tree in ((*row, *(None, "tree")[len(row) - 2:]) for row in rows):
                split = ("acme:1/1",) if place else ()
                with history.check((run, 1, "done-when", tree, *split), cmd, 0, place) as ended:
                    ended["exit"] = code

        def offered(run, cmds=cmds, rnd=1):
            useful = []

            def start(*_a, **kw):
                useful.extend(alias for alias in ("acme-mac", "acme-mini") if kw["useful"](alias))
                return None, "no room"
            self.here.clear()
            with patch.object(helper, "start", side_effect=start):
                self.assertTrue(gate.run_round(
                    cmds, self.root, self.root / "donewhen.log", set(), 60, self.said.append, 60,
                    None, checked=(self.root / run, rnd, "done-when", "rebased"))[0])
            self.assertEqual(self.here, cmds)
            return useful

        keep("fix-api", [red, *green])
        self.assertEqual(offered("fix-api"), ["acme-mini"])
        self.assertIn("done-when leaves out helper acme-mac: this round the same commands failed "
                      "there (exit 1), then passed here on the same tree", self.said)
        # Later rows of the round, its rebased head's and another helper's, leave it out still.
        keep("fix-api", [(cmd, 0, None, "moved") for cmd in cmds])
        keep("fix-api", [(red[0], 1, "acme-mini"), *green])
        self.assertEqual(offered("fix-api"), [])
        both = ["acme-mac", "acme-mini"]
        self.assertEqual(offered("fix-api", rnd=2), both)
        self.assertEqual(offered("fix-api", cmds[::-1]), both)
        self.assertEqual(offered("fix-api", cmds[:1]), both)
        for index, rows in enumerate((
                [], green, [red], [red, green[0]], [red, *green[::-1]],
                [red, green[0], (cmds[1], 1)], [red, green[0], (cmds[1], None)],
                [red, green[0], (*green[1], None, "moved")],
                [red, (cmds[0], 1), *green],                  # passed here only on a re-run
                [(red[0], None, "acme-mac"), *green],         # stopped there
                [(red[0], helper.LOST, "acme-mac"), *green],
                [red, *green, (red[0], 0, "acme-mac")])):     # its last go there passed
            with self.subTest(rows=rows):
                keep(f"other-{index}", rows)
                self.assertEqual(offered(f"other-{index}"), both)
        # A helper named as this host is: its one command's local rows read as its own, but for a split_id.
        with patch.object(history.socket, "gethostname", return_value="acme-mac"):
            for index, line in enumerate((cmds[:1], cmds)):
                with self.subTest(line=line):
                    run, listed = f"alike-{index}", ("\n".join(line), 1, "acme-mac")
                    keep(run, [listed, *((cmd, 0) for cmd in line)])
                    self.assertEqual(offered(run, line), ["acme-mini"])
                    keep(run, [(cmd, 0, None, "moved") for cmd in line])
                    self.assertEqual(offered(run, line), ["acme-mini"])
                    keep(run, [(listed[0], 0, "acme-mac")])
                    self.assertEqual(offered(run, line), both)
        there = "place='acme-mac'"
        for index, (change, where) in enumerate((
                ("finished_at=NULL", there), ("finished_at=finished_at+9", there),    # overlaps
                ("tree=NULL", "1"), ("narrow=1", there), ("split_id='acme:1/2'", there),
                ("split_id=NULL", f"{there} AND exit=0"))):   # a newer go, its record incomplete
            with self.subTest(change=change):
                run = f"incomplete-{index}"
                keep(run, [red, *green])
                self.assertEqual(offered(run), ["acme-mini"])
                if "exit=0" in where:
                    keep(run, [(red[0], 0, "acme-mac")])
                with closing(history._connect()) as db, db:
                    self.assertTrue(db.execute(
                        f"UPDATE checks SET {change} WHERE run_id=? AND {where}", (run,)).rowcount)
                self.assertEqual(offered(run), both)
        with patch.object(history, "_connect", side_effect=history.sqlite3.OperationalError):
            self.assertEqual(offered("fix-api"), both)


if __name__ == "__main__":
    unittest.main()
