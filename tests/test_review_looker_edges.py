"""The edges of a seat's look by the warm looker (`agentkit/looker.py`).

A census that could not be read authorizes no completion nudge; the looker's census serves every
decision the look makes, the usage wait and the account's settlement too; a looker installed over
while it read, or handed an event heard under other adapters, refuses it; and one orphaned as it
starts leaves the current socket be.
"""

from contextlib import chdir
from functools import partial
import inspect
import json
import os
from pathlib import Path
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
from agentkit import (activity, bar_tasks, check_activity, config, gitcall, looker, menu, parsed,
                      record, statusbar, update, watch, warm)
from fixtures.sandbox import Sandbox
import test_harness_stop_parity as stop_fixture
import test_key_a_seat_event_is_looked_at_warm as events


class BarTasks(Sandbox):
    def receipt(self, run, state, **fields):
        directory = config.RUNS / run
        directory.mkdir(exist_ok=True)
        path = directory / "run.json"
        path.write_text(json.dumps(dict(state=state, launched_session="acme") | fields))
        return path

    def warm(self):
        self.enterContext(patch.object(parsed, "FRESH", 0))
        menu.run_records(cache=False, rest_may_lag=True)
        return menu._RUN_RECORDS.reader

    def test_a_failed_refresh_cannot_erase_a_resume_since_the_fork(self):
        mine = self.receipt("parser", "pass", launched_session="before")
        other = self.receipt("archive", "pass", launched_session="beta")
        for path in (mine, other):
            os.utime(path, (1000, 1000))
        reader = self.warm()
        self.assertFalse(reader.open)
        config.session_path("before").write_text('{"renamed":"acme"}')
        self.receipt("parser", "running", launched_session="before", step="reviewer")
        self.receipt("new", "running", step="executor")
        stat, seen = os.stat, []

        def once(path, *args, **kwargs):
            if str(path) == str(mine) and mine not in seen:
                seen.append(mine)
                raise OSError(5, "I/O error")
            if str(path) == str(other):
                seen.append(other)
            return stat(path, *args, **kwargs)

        with patch.object(os, "stat", once):
            self.assertIsNone(bar_tasks.read("acme"))
            self.assertEqual([task.reason for task in bar_tasks.read("acme")], ["building", "reviewing"])
        self.assertEqual(seen, [mine])
        self.assertEqual(reader.found[mine.parent][0]["state"], "pass")

    def test_unconfirmed_is_distinct_from_no_tasks(self):
        path = self.receipt("parser", "running")
        self.warm()
        with patch.object(os, "scandir", side_effect=PermissionError):
            self.assertIsNone(bar_tasks.read("acme"))
        self.receipt("parser", "running", step="reviewer")
        with patch.object(os, "open", side_effect=PermissionError):
            self.assertIsNone(bar_tasks.read("acme"))
        path.unlink()
        self.assertEqual(bar_tasks.read("acme"), [])

    def test_a_bad_launch_time_or_sibling_cannot_hide_a_health_check(self):
        sha = "a" * 40
        path = self.receipt("parser", "pass", merged=True, merge_sha=sha, repo=str(self.root),
                            started_at="unknown", finished_at=9900, health={"command": "true"})
        self.receipt("error", "error", error={"message": "bad"}, finished_at=9800)
        self.receipt("broken", "pass", merged=True, finished_at=["bad"], repo=str(self.root),
                     health={"command": "true"})
        self.receipt("builder", "running", started_at=["bad"], step="executor")
        self.receipt("bad-owner", "running", launched_session="bad\0name")
        reader = self.warm()

        def check(reason):
            for tasks in (bar_tasks.read("acme"), bar_tasks.by_seat(reader.split[2])["acme"]):
                self.assertEqual([(task.run, task.reason) for task in tasks],
                                 [("builder", "building"), ("parser", reason)])

        with activity.scope(path.parent, "health", pid=None, merge_sha=sha, finished_at=9900,
                            interrupted_at=None):
            check("checking health")
        check("waiting for health")
        for stop in (record.StopRequested, gitcall.Stopped):
            with patch.object(menu, "task_projection", side_effect=stop):
                with self.assertRaises(stop):
                    bar_tasks.read("acme")
                with self.assertRaises(stop):
                    bar_tasks.by_seat(reader.split[2])

    def test_a_new_pipe_never_waits_for_a_writer(self):
        self.receipt("builder", "running", step="executor")
        self.warm()
        pipe = config.RUNS / "pipe" / "run.json"
        pipe.parent.mkdir()
        os.mkfifo(pipe)
        original = os.open

        def guarded(path, flags, *args, **kwargs):
            if Path(path) == pipe:
                self.assertTrue(flags & os.O_NONBLOCK)
            return original(path, flags, *args, **kwargs)

        checked = partial(open, opener=guarded)
        with patch.object(os, "open", guarded), patch("io.open", checked), patch("builtins.open", checked):
            self.assertEqual([task.run for task in bar_tasks.read("acme")], ["builder"])
            records = menu.run_records(cache=False, rest_may_lag=True)
            self.assertEqual([directory.name for directory, _ in records], ["builder"])

    def test_resting_records_cannot_add_spurious_waits(self):
        config.session_path("acme").write_text("{}")
        self.receipt("builder", "running", step="executor")
        self.receipt("deploy", "error", merged=True, finished_at=9900, repo=str(self.root),
                     health={"command": "true"}, error_retry_at=10**400)
        for path in (self.receipt("retry", "error", finished_at=9900, error_retry_at=10**400),
                     self.receipt("repo", "pass", merged=True, finished_at=9900, repo=["bad"],
                                  health={"command": "true"}),
                     self.receipt("command", "error", merged=True, finished_at=9900, repo=str(self.root),
                                  health={"command": {"bad": 1}}, error_retry_at=10005, handed_back=True)):
            os.utime(path, (1000, 1000))
        reader = self.warm()
        self.assertEqual(len(reader.split[1]), 3)
        for tasks in (bar_tasks.by_seat(reader.split[2])["acme"], bar_tasks.read("acme")):
            self.assertEqual([(task.run, task.reason) for task in tasks],
                             [("builder", "building"), ("deploy", "waiting for health")])

    def test_a_finish_during_the_scan_is_already_waiting(self):
        config.session_path("acme").write_text("{}")
        for name in ("deploy", "retry"):
            self.receipt(name, "running")
        self.warm()
        paths = record.run_paths

        def finish(*args, **kwargs):
            listed = paths(*args, **kwargs)
            time.time.return_value = 10001
            self.receipt("deploy", "pass", merged=True, repo=str(self.root), finished_at=10001,
                         health={"command": "true"})
            self.receipt("retry", "error", finished_at=10001, error_retry_at=10050)
            return listed

        with patch.object(record, "run_paths", finish):
            self.assertEqual([task.reason for task in bar_tasks.read("acme")],
                             ["waiting to retry", "waiting for health"])

    def test_grouped_and_fresh_reads_keep_menu_order_and_ownership(self):
        self.receipt("a", "queued")
        self.receipt("b", "running", step="reviewer")
        self.receipt("c", "running", step="executor", launched_session=None, session="before")
        self.receipt("d", "running", step="executor")
        self.receipt("e", "running", launched_session="beta")
        self.receipt("hidden", "running", unattended=True)
        self.receipt("smoke", "running", repo=str(config.TMP / "smoke-test"))
        reader = self.warm()
        config.session_path("before").write_text('{"renamed":"acme"}')
        groups = bar_tasks.by_seat(reader.split[2])
        self.assertEqual({name: [task.run for task in tasks] for name, tasks in groups.items()},
                         {"acme": ["c", "d", "a", "b"], "beta": ["e"]})
        self.assertEqual([task.run for task in bar_tasks.read("acme")], ["c", "d", "a", "b"])

    def test_bars_stir_tracks_confirmation_changes_errors_and_single_child_bound(self):
        self.addCleanup(signal.signal, signal.SIGCHLD, signal.signal(signal.SIGCHLD, signal.SIG_IGN))
        bars = looker._Bars()
        self.addCleanup(bars.close)
        listener = self.enterContext(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        held = type("Held", (), {"reader": type("R", (), {"split": ([], [], [])})()})()
        runs, lock, blocked = self.root / "reconciles", config.STATE / "statusbar.lock", self.root / "blocked"
        current, reply, (gate_r, gate_w) = {}, True, os.pipe()
        for fd in (gate_r, gate_w):
            self.addCleanup(os.close, fd)

        def reconcile(tasks, read):
            assert read is bar_tasks.read
            with runs.open("a") as out:
                out.write("x")
            if blocked.exists():
                os.read(gate_r, 1)
            return reply

        def settle(expected, confirmed=True):
            self.assertTrue(bars.checking and select.select([bars.checking], [], [], 10)[0])
            self.assertEqual(len(runs.read_text()), expected)
            bars.stir(listener)
            if confirmed:
                self.assertIsNone(bars.checking)

        def row(seat, *args):
            return {seat: [menu.Task(*args, 10000)]}

        with patch.object(menu, "_RUN_RECORDS", held), \
                patch.object(bar_tasks, "by_seat", side_effect=lambda _: current), \
                patch.object(statusbar, "reconcile_tasks", side_effect=reconcile), \
                patch.object(update, "publishes", return_value=True):
            bars.stir(listener)                     # initial reconcile even when empty; steady skips
            settle(1)
            reply, current = False, row("acme", 2, "waiting", "r1", "waiting to land", 9900)
            bars.stir(listener)                     # unconfirmed child retries same sample
            reply = True
            settle(2, confirmed=False)
            settle(3)
            for expected, spec in enumerate((
                ("acme", 1, "waiting", "r1", "waiting to land", 9900),
                ("acme", 1, "moving", "r1", "waiting to land", 9900),
                ("acme", 1, "spent", "r1", "usage exhausted", 9900),
                ("acme", 0, "moving", "r1", "building", 9800),
                ("beta", 1, "moving", "r1", "running tests", 9800), None,
            ), 4):
                current = row(*spec) if spec else {}
                bars.stir(listener)
                settle(expected)
                if expected == 5:       # reason or wait age alone never redraws
                    for same in (("acme", 1, "moving", "r1", "running tests", 9900),
                                 ("acme", 1, "moving", "r1", "running tests", 9800)):
                        current = row(*same)
                        bars.stir(listener)
                        self.assertIsNone(bars.checking)
            lock.write_text("")
            os.utime(lock, ns=(100, 200))
            bars.stir(listener)
            settle(10)
            for expected, ctx in (
                (11, patch.object(bar_tasks, "by_seat", return_value=None)),
                (12, patch.object(update, "publishes", return_value=False)),
                (13, patch.object(Path, "stat", side_effect=PermissionError)),
                (14, patch.object(os, "fork", side_effect=OSError)),
            ):
                os.utime(lock, ns=(100, 200 + expected))
                with ctx:
                    if expected == 14:
                        with self.assertRaises(OSError):
                            bars.stir(listener)
                    else:
                        bars.stir(listener)
                self.assertEqual((bars.checking, bars.sample), (None, None))
                bars.stir(listener)
                settle(expected)
            # At most one child runs at a time, even across transient recv or reply-close errors.
            blocked.touch()
            os.utime(lock, ns=(100, 400))
            real_close, parent_pid = socket.socket.close, os.getpid()

            def flaky_close(sock):
                real_close(sock)
                if os.getpid() == parent_pid:
                    raise OSError("close failed")

            with patch.object(socket.socket, "close", flaky_close), self.assertRaises(OSError):
                bars.stir(listener)
            with patch.object(socket.socket, "recv", side_effect=OSError("memory pressure")):
                bars.stir(listener)
            self.assertIsNotNone(bars.checking)
            bars.stir(listener)
            os.write(gate_w, b"g")
            settle(15)


@unittest.skipUnless(events.REAL_TMUX, "no tmux installed")
class TaskBar(unittest.TestCase):
    def test_warm_task_bar_transitions_steady_state_retry_and_archive_isolation(self):
        seat = events.Warm()
        self.addCleanup(seat.doCleanups)
        seat.setUp()
        (seat.home.path / "agentkit").symlink_to(events.ROOT)
        target, run_dir = f"={events.NAME}:", seat.runs / "20261113-1400-parser"
        path = run_dir / "run.json"

        def opt(key):
            return seat.home.tmux("show-options", "-qv", "-t", target, key).out

        def wait(ready):
            deadline = time.monotonic() + events.BOUND
            while not ready():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.05)

        def shown(label):
            wait(lambda: (label in opt("@ak_why_all")) if label else (not opt("@ak_why_all").strip()))

        seat.audit("""
import time
from agentkit import bar_tasks, menu, parsed, statusbar
menu.STIR, parsed.FRESH = 0.1, 0
def count(name):
    with open(name, "a") as out: out.write("x")
def stat(path, *args, original=os.stat, **kw):
    if str(path).endswith("-fix-api/run.json"): sys.audit("open", str(path))
    return original(path, *args, **kw)
def by_seat(records, original=bar_tasks.by_seat):
    if os.path.exists("confirmed"): count("wakes")
    return original(records)
def reconcile(tasks, read, original=statusbar.reconcile_tasks):
    count("reconciles")
    if os.path.exists("expired") and not os.path.exists("missed"): count("missed"); return False
    ok = original(tasks, read)
    if ok and os.path.exists("older"): count("confirmed")
    return ok
os.stat, bar_tasks.by_seat, statusbar.reconcile_tasks, clock = stat, by_seat, reconcile, time.time
time.time = lambda: clock() + (7200 if os.path.exists("expired") else 2400 if os.path.exists("older") else 0)
""")
        ended, sha = time.time() - 5400, "a" * 40
        landing = dict(run_id=run_dir.name, launched_session=events.NAME, state="waiting", pid=12345678,
                       review={"verdict": "PASS"}, waiting_on={"line": "main", "joined": time.time()})
        seat.home.write(path, landing)
        looker_pid = seat.warm()
        seat.prompt()
        grey, blue = "bg=#868d97] 1 ", "bg=#4da3ff] 1 "
        shown(grey)
        before_forks, top = seat.forks(looker_pid)[0], opt("@ak_top")
        seat.home.write(seat.runs / "bad/run.json", dict(landing, launched_session="bad\0name"))
        seat.home.write(seat.runs / "broken/run.json", dict(state="pass", launched_session=events.NAME,
                        merged=True, finished_at=["bad"], repo=str(seat.home.root), health={"command": "true"}))
        with check_activity.prepare([(run_dir, landing)]):
            with subprocess.Popen(["cat"], stdin=subprocess.PIPE) as child:
                check_activity.on_child.get()(child.pid)
                shown(blue)
            shown(grey)
        self.assertEqual(opt("@ak_top"), top)
        seat.home.write(path, dict(run_id=run_dir.name, launched_session=events.NAME, state="pass",
                        merged=True, merge_sha=sha, repo=str(seat.home.root),
                        health={"command": "true"}, finished_at=ended), ago=5400)
        with activity.scope(run_dir, "health", pid=None, merge_sha=sha, finished_at=ended, interrupted_at=None):
            shown(blue)
            (seat.state / "older").touch()
        shown(grey)
        wait(lambda: (seat.state / "confirmed").exists())
        reconciles = len((seat.state / "reconciles").read_text())
        wait(lambda: (seat.state / "wakes").exists() and len((seat.state / "wakes").read_text()) >= 3)
        self.assertEqual(len((seat.state / "reconciles").read_text()), reconciles)
        self.assertEqual(seat.home.tmux("set-option", "-t", target, "@ak_told", "", ";",
                         "set-option", "-t", target, "@ak_why_all", "checking health").code, 0)
        (seat.state / "statusbar.lock").touch()
        shown(grey)
        (seat.state / "expired").touch()
        shown(None)
        self.assertTrue((seat.state / "missed").exists())
        reconcilers = seat.forks(looker_pid)[0] - before_forks
        self.assertTrue(reconcilers and not ({what for pid, _, event, what in seat.read()
                                              if pid in reconcilers and event == "open"} & seat.resting))


class ReviewEdges(unittest.TestCase):
    def fixture(self, harness="muse"):
        owner = stop_fixture.StopParity()
        f = owner.seat(harness)
        self.addCleanup(owner.doCleanups)
        return owner, f

    def test_unreadable_run_census_cannot_start_another_turn(self):
        owner, f = self.fixture()
        f.receipt("20261113-1000-fix-api", "acme-api", "running")
        scandir = os.scandir

        def unreadable(path):
            if Path(path) == config.RUNS:
                raise PermissionError("run census is temporarily unreadable")
            return scandir(path)

        with patch.object(os, "scandir", side_effect=unreadable):
            try:
                owner.look(f)
            except PermissionError:
                pass  # A refused look is safe; an unreadable census proves no run absent.
        self.assertEqual(f.sent, [], "a failed census must not become evidence that no run is going")

    def test_a_supplied_census_serves_the_usage_wait_decision_too(self):
        owner, f = self.fixture("claude")
        config.plan_path("acme-api").write_text("- [x] acme parser works\n")
        watch.seat_write("acme-api", usage_wait={
            "reason": "anthropic out of usage", "until": 20000,
            "since": 10000, "continue": False})
        directory = config.RUNS / "20261113-1000-fix-api"
        directory.mkdir()
        (directory / "run.json").write_text('{"state":"pass","launched_session":"other"}')
        records = menu.run_records(cache=False, rest_may_lag=True)
        # Record the full scans, not elapsed time.  This is what a fork inherits.
        scandir, reads = os.scandir, []

        def reading(path):
            if Path(path) == config.RUNS:
                reads.append(str(path))
            return scandir(path)

        with patch.object(os, "scandir", side_effect=reading):
            if "records" in inspect.signature(watch.hook_look).parameters:
                owner.look(f, records=records)
            else:
                owner.look(f)
        self.assertEqual(reads, [], "the hook's decisions must use its handed-in census")

    def test_a_supplied_census_serves_account_settlement_too(self):
        from test_limit_moves_at_once import LimitMovesAtOnce, NAME, LIMIT
        f = LimitMovesAtOnce()
        f.setUp()
        self.addCleanup(f.doCleanups)
        os.environ.update(TMUX="/tmp/acme-socket,1,0", TMUX_PANE="%1")
        config.plan_path(NAME).write_text("- [x] acme parser works\n")
        f.pane = f"● {LIMIT}\n❯"
        f.fact("StopFailure")
        records = menu.run_records(cache=False, rest_may_lag=True)
        scandir, reads = os.scandir, []

        def reading(path):
            if Path(path) == config.RUNS:
                reads.append(str(path))
            return scandir(path)

        with patch.object(watch, "recorded_error", return_value=LIMIT), \
                patch.object(os, "scandir", side_effect=reading):
            if "records" in inspect.signature(watch.hook_look).parameters:
                watch.hook_look(NAME, records=records)
            else:
                watch.hook_look(NAME)
        self.assertEqual(reads, [], "settling the account must use the looker's census too")

    def test_an_empty_supplied_census_serves_the_usage_wait_decision_too(self):
        owner, f = self.fixture("claude")
        config.plan_path("acme-api").write_text("- [x] acme parser works\n")
        watch.seat_write("acme-api", usage_wait={
            "reason": "anthropic out of usage", "until": 20000,
            "since": 10000, "continue": False})
        # An empty filtered result can still stand for a large HOME's census.
        for number in range(40):
            directory = config.RUNS / f"20261113-{number:04d}-fix-api"
            directory.mkdir()
            (directory / "run.json").write_text(json.dumps({
                "state": "pass", "launched_session": "other", "unattended": True}))
        records = menu.run_records(cache=False, rest_may_lag=True)
        self.assertEqual(records, [])
        scandir, reads = os.scandir, []

        def reading(path):
            if Path(path) == config.RUNS:
                reads.append(str(path))
            return scandir(path)

        with patch.object(os, "scandir", side_effect=reading):
            if "records" in inspect.signature(watch.hook_look).parameters:
                owner.look(f, records=records)
            else:
                owner.look(f)
        self.assertEqual(reads, [], "a successful empty census must not trigger another full scan")


class LookerLifecycle(unittest.TestCase):
    def setUp(self):
        try:
            from agentkit import looker
        except ImportError:
            self.skipTest("base always looks cold and has no looker lifecycle")
        self.looker = looker
        tmp = tempfile.TemporaryDirectory(prefix=".ak-review-looker-", dir=Path(__file__).resolve().parents[1])
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for p in (patch.dict(os.environ, {"HOME": str(self.root)}),
                  patch.object(config, "HOME", self.root / ".agentkit"),
                  patch.object(warm, "_resident", lambda: None)):
            p.start()
            self.addCleanup(p.stop)
        config.ensure_dirs()
        self.enterContext(chdir(config.STATE))
        self.name = warm.hook_name(warm.place(str(config.REPO))[1])

    def pipes(self):
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        return r, w

    def start(self, read, parent=None):
        listener, ino = warm._bind(self.name)
        pid = os.fork()
        if pid == 0:
            try:
                with patch.object(menu, "run_records", side_effect=read):
                    if parent is not None:
                        with patch.object(os, "getppid", side_effect=parent):
                            self.looker.serve(listener, ino)
                    else:
                        self.looker.serve(listener, ino)
            finally:
                os._exit(1)
        listener.close()

        def finish():
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass
        self.addCleanup(finish)
        return pid

    def connect(self):
        while True:
            conn = socket.socket(socket.AF_UNIX)
            try:
                conn.connect(self.name)
                return conn
            except (FileNotFoundError, ConnectionRefusedError):
                conn.close()
                time.sleep(0.01)

    def test_an_install_during_the_census_is_refused_before_ready(self):
        reached_r, reached_w = self.pipes()
        gate_r, gate_w = self.pipes()
        calls = 0

        def read(**_kw):
            nonlocal calls
            calls += 1
            if calls == 2:
                os.write(reached_w, b"r")
                os.read(gate_r, 1)
            return []

        self.start(read)
        conn = self.connect()
        try:
            self.assertEqual(os.read(reached_r, 1), b"r")
            (config.STATE / "installed-at").write_text(str(time.time()))
            data = b"\0".join((b"acme-api", b"", b"UserPromptSubmit", b"go", b"0",
                               b"TMUX=/fake/acme,1,0", b"TMUX_PANE=%7"))
            conn.sendall(len(data).to_bytes(4, "big") + data)
            os.write(gate_w, b"g")
            try:
                ready = conn.recv(1)
            except (ConnectionAbortedError, ConnectionResetError):
                ready = b""
        finally:
            conn.close()
        self.assertNotEqual(ready, b"R", "code older than the install must refuse the event")

    def test_an_event_heard_under_other_adapters_is_refused_before_ready(self):
        mine = str(self.root / "adapters")
        p = patch.dict(os.environ, {config.ADAPTER_DIR_ENV: mine})
        p.start()
        self.addCleanup(p.stop)
        self.start(lambda **_kw: [])

        def ready(adapters):
            conn = self.connect()
            try:
                data = b"\0".join((b"acme-api", b"", b"Notification", b"", b"2",
                                   b"permission_prompt", b"", b"TMUX=/fake/acme,1,0",
                                   b"TMUX_PANE=%7", f"{config.ADAPTER_DIR_ENV}={adapters}".encode()))
                conn.sendall(len(data).to_bytes(4, "big") + data)
                try:
                    return conn.recv(1)
                except (ConnectionAbortedError, ConnectionResetError):
                    return b""
            finally:
                conn.close()        # never told go: the child leaves without a look
        self.assertEqual(ready(mine), b"R", "the looker's own adapters are its to hear")
        self.assertNotEqual(ready(str(self.root / "other")), b"R",
                            "what an event means is the hook's adapters' to say: it goes cold")

    def test_an_orphan_finishing_startup_cannot_replace_the_current_socket(self):
        reached_r, reached_w = self.pipes()
        gate_r, gate_w = self.pipes()
        orphaned = self.root / "orphaned"

        def initial_read(**_kw):
            os.write(reached_w, b"r")
            os.read(gate_r, 1)
            return []

        old = self.start(initial_read, lambda: 1 if orphaned.exists() else 4242)
        self.assertEqual(os.read(reached_r, 1), b"r")
        self.start(lambda **_kw: [])
        conn = self.connect()
        conn.close()
        current = (config.STATE / self.name).stat().st_ino
        orphaned.touch()
        os.write(gate_w, b"g")
        os.waitpid(old, 0)
        self.assertEqual((config.STATE / self.name).stat().st_ino, current,
                         "the old looker unlinked the live looker's socket before noticing its parent left")

    def test_start_look_waits_for_the_warm_look_in_a_session_of_its_own(self):
        entered_r, entered_w = self.pipes()
        release_r, release_w = self.pipes()
        done = self.root / "warm-acme-api"

        def warm_look(seat, *_args, **_kw):
            os.write(entered_w, b"l")
            os.read(release_r, 1)
            done.write_text(seat)

        with patch.object(self.looker, "look", side_effect=warm_look):
            self.start(lambda **_kw: [])
        self.connect().close()
        with patch.dict(os.environ, {"TMUX": "/fake/acme,1,0", "TMUX_PANE": "%7"}):
            proc = watch.start_look("acme-api")
        self.assertIsNotNone(proc)
        self.addCleanup(proc.wait)
        self.assertEqual(os.read(entered_r, 1), b"l")
        self.assertEqual(os.getsid(proc.pid), proc.pid)
        self.assertIsNone(proc.poll(), "the caller's wait must hold until the warm look finishes")
        os.write(release_w, b"g")
        self.assertEqual(proc.wait(timeout=30), 0)
        self.assertEqual(done.read_text(), "acme-api")

    def test_blocked_bar_child_never_blocks_hooks_and_stops_propagate(self):
        entered_r, entered_w = self.pipes()
        release_r, release_w = self.pipes()
        held = type("Held", (), {"reader": type("R", (), {"split": ([], [], [])})()})()
        def slow(*_args):
            os.write(entered_w, b"b")
            os.read(release_r, 1)
            return True
        with patch.object(menu, "STIR", 0.05), patch.object(menu, "_RUN_RECORDS", held), \
                patch.object(statusbar, "reconcile_tasks", side_effect=slow):
            self.start(lambda **_kw: [])
        self.assertEqual(os.read(entered_r, 1), b"b")
        with self.connect() as conn:
            data = b"\0".join((b"acme-api", b"", b"Notification", b"", b"2",
                               b"permission_prompt", b"", b"TMUX=/fake/acme,1,0", b"TMUX_PANE=%7"))
            conn.sendall(len(data).to_bytes(4, "big") + data)
            self.assertEqual(conn.recv(1), b"R")
        os.write(release_w, b"g")
        self.addCleanup(signal.signal, signal.SIGCHLD, signal.getsignal(signal.SIGCHLD))
        for stop in (record.StopRequested, gitcall.Stopped):
            listener, ino = warm._bind(self.name + ".stop")
            self.addCleanup(listener.close)
            with patch.object(menu, "STIR", 0.01), patch.object(menu, "run_records", return_value=[]), \
                    patch.object(menu, "_RUN_RECORDS", held), \
                    patch.object(bar_tasks, "by_seat", side_effect=stop), self.assertRaises(stop):
                self.looker.serve(listener, ino, reader=0)


if __name__ == "__main__":
    unittest.main()
