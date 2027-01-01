"""`ak` draws its main screen at once and Esc leaves at once, however slow what is behind it,
and opening `ak` or a session leaves dead runs and old seats to the tick.

Slow seat reads stay blocked while the menu draws and leaves on Esc. Count the menu thread's
work and blocking waits, excluding time queued for CPU on a busy host.
Offline, in a throwaway HOME: the update, the Mac bridge and the boot resume do nothing, the
probe is never started, and every thread the menu leaves behind is waited for before the fakes
go.
"""

from contextlib import redirect_stdout, suppress
import io
import os
from pathlib import Path
import select
import threading
import time
from unittest.mock import patch
import unittest

from fixtures.sandbox import SHM, Sandbox, menu_input
from agentkit import config, macbridge, menu, orch, record as run_record, terminal, transitions, watch

SLOW = 15         # what a look or a later read takes, unless the test is over first
FRAME = 0.1       # what the first frame and Esc may take
Key = terminal.Key


def queued(thread):
    """Seconds runnable but waiting for CPU."""
    return int(Path(f"/proc/self/task/{thread.native_id}/schedstat").read_bytes().split()[1]) / 1e9


class Keyboard:
    """A terminal the menu has taken, so keys are `terminal.Key`s and the screen is written over."""

    def take(self):
        return True

    def give(self, **_kw):
        pass

    def close(self):
        pass


class OpensAtOnce(Sandbox):
    def setUp(self):
        super().setUp(directory=SHM)
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        repo = config.CODE / "acme"
        (repo / ".git").mkdir(parents=True)
        self.seats = [{"name": name, "repo": str(repo), "path": str(repo), "created": 0}
                      for name in ("fix-api", "tidy-docs", "web-portal")]
        self.gone = threading.Event()         # the test is over: every fake returns at once
        self.reads, self.reading = 0, threading.Event()    # set once a read is behind the menu
        self.readers, self.waits = set(), set()
        self.threads = set(threading.enumerate())

        def slow(what, started=None):
            self.readers.add(threading.current_thread())
            if started is not None:
                started.set()
            if not self.gone.wait(SLOW):
                self.waits.add(what + " timed out")

        def listing(*args, **kwargs):
            self.reads += 1
            if self.reads > 1:                # the first read is the records as they stand
                slow("a read of the seats", self.reading)
            return [dict(seat) for seat in self.seats]

        def row_state(cfg, session, look=True, **facts):
            if look:
                slow("a seat's look")         # its pane captured and its hooks read
            return {"word": "working", "reason": "", "since": None}

        # Keep pause.stands_still off the host's cgroup tree, whose opens wait in
        # kernfs_dop_revalidate while other processes change cgroups.
        slice_dir = self.root / "slice"
        slice_dir.mkdir()
        (slice_dir / "cgroup.freeze").write_text("0\n")
        self.real_listing, self.real_run_records = orch.listing, menu.run_records
        for target, name, fake in (
                (orch, "listing", listing),
                (menu, "run_records", lambda **_kw: []),
                (menu, "seat_row_state", row_state),
                (menu, "seat_progress", lambda name: (1, 3)),
                (orch, "job_notices", lambda: []),
                (orch, "slice_cgroup", lambda: slice_dir),
                (menu.Live, "probe", lambda self, now=None: False),
                (menu, "update_first", lambda live=None, **_kw: None),
                (macbridge, "start_background", lambda: None),
                (watch, "resume_after_boot", lambda *args, **kwargs: None),
                (config, "server_alias", lambda: None),
                (terminal, "Keyboard", Keyboard),
                (terminal, "sense", lambda: None),
                (terminal, "width", lambda *args: 90)):
            self.stack.enter_context(patch.object(target, name, fake))
        self.addCleanup(self.settle)   # before the fakes go: every thread left behind has ended

    def settle(self):
        """Every thread the menu left behind ended."""
        self.gone.set()
        for thread in set(threading.enumerate()) - self.threads:
            # enumerate includes threads whose start() is still waiting for bootstrap.
            self.assertTrue(thread._started.wait(15), f"{thread.name} did not start")
            thread.join(15)
            self.assertFalse(thread.is_alive(), thread)

    def elapsed(self):
        # A preemption between reading the two clocks would charge it to the wrong frame.
        ui = threading.current_thread()
        while True:
            before = queued(ui)
            now = time.monotonic_ns() / 1e9
            if queued(ui) == before:
                return now - before - self.excluded

    def menu(self, answer):
        """Run `ak` with each wait answered by `answer()`, waiting on the wake pipe for a
        twentieth of a second when it answers None."""
        def wait_key(prompt, timeout=None, wake=None):
            key = answer()
            if key is None:
                select.select([wake] if wake is not None else [], [], [], 0.05)
            return key

        ui = threading.current_thread()
        start, run, join = threading.Thread.start, threading.Thread.run, threading.Thread.join
        started, ended = {}, {}
        self.excluded = 0

        def blocked():
            return self.elapsed() - time.thread_time()

        def starting(thread):
            if threading.current_thread() is not ui:
                return start(thread)
            # Thread.start waits for the new thread to get CPU on its own run queue.
            began = blocked()
            start(thread)
            self.excluded += blocked() - began
            with suppress(FileNotFoundError, ProcessLookupError):  # already finished
                started[thread] = queued(thread), began

        def running(thread):
            run(thread)
            ended[thread] = queued(thread)

        def joining(thread, timeout=None):
            if threading.current_thread() is not ui or timeout == 0:
                return join(thread, timeout)
            if thread in self.readers:
                # Let Live.close finish signalling the watcher before failing the test.
                self.waits.add("menu waited for a slow read")
                return
            join(thread, timeout)
            # The runs reader delivers a Future before the join. Its queue time can
            # hold up either wait, but never deduct time the menu itself ran.
            if thread in started and thread in ended:
                before, began = started.pop(thread)
                self.excluded += max(0, min(ended[thread] - before, blocked() - began))

        with patch.object(threading.Thread, "start", starting), \
                patch.object(threading.Thread, "run", running), \
                patch.object(threading.Thread, "join", joining), \
                menu_input(wait=wait_key, return_value=""), \
                redirect_stdout(io.StringIO()):
            self.began = self.elapsed()
            self.assertEqual(menu.main([]), 0)
            self.assertFalse(self.waits)

    def test_the_first_frame_comes_at_once(self):
        waits = []
        self.menu(lambda: waits.append(self.elapsed()) or Key("esc"))
        self.assertLess(waits[0] - self.began, FRAME, "the first frame")

    def test_esc_leaves_at_once_with_a_read_going(self):
        pressed = []

        def answer():
            if not pressed:
                pressed.append(None)        # the wait runs out: a read is asked
                return None
            self.assertTrue(self.reading.wait(SLOW))
            pressed.append(self.elapsed())
            return Key("esc")

        self.menu(answer)
        left = self.elapsed()
        self.assertEqual(self.reads, 2)
        self.assertLess(left - pressed[-1], FRAME, "Esc")

    def test_a_mocked_live_cannot_request_a_restart(self):
        # Login and config tests stub Live without supplying any update messages.
        with patch.object(menu, "Live", **{"return_value.heard.return_value": [],
                                         "return_value.asking.return_value": None}), \
                patch.object(menu, "wait_key", return_value=Key("esc")) as keys, \
                patch.object(menu.os, "execve") as restart, redirect_stdout(io.StringIO()):
            self.assertEqual(menu.loop(self.cfg, dry_run=True), 0)
        self.assertEqual(restart.call_count, 0)
        self.assertEqual(keys.call_count, 1)

    def test_opening_leaves_a_dead_run_and_an_old_seat_to_the_tick(self):
        now = 10_000_000
        seen = now - 8 * 86400
        repo = config.CODE / "acme"
        dead = config.RUNS / "20261102-0001-dead"
        dead.mkdir(parents=True)
        run_record.save_state(dead, {
            "run_id": dead.name, "title": "A loop whose process is gone",
            "state": "running", "verdict": None, "merged": False, "reported": False,
            "executor": "opus", "reviewer": "astra", "pid": 99999999,
            "started_at": now - 3600, "finished_at": None})
        config.save_session(self.cfg, "stale", "opus", ["astra"], {
            "cwd": str(repo), "repo": str(repo), "created": seen - 86400, "seen": seen,
            "conversation": "conv-stale", "id_source": orch.LAUNCHER, "resumable": True})
        dead_file, old_file = dead / "run.json", config.session_path("stale")
        dead_before, old_before = dead_file.read_bytes(), old_file.read_bytes()
        live_seat = {**self.seats[0], "created": now - 600, "exited": False, "attached": False,
                     "legacy": False}
        with patch.object(time, "time", return_value=now), \
                patch.object(orch, "listing", self.real_listing), \
                patch.object(menu, "run_records", self.real_run_records), \
                patch.object(orch, "sessions", return_value=[live_seat]), \
                patch.object(orch, "tmux_out", return_value=(1, "no server running on /tmp/x")), \
                patch.object(orch, "attach", return_value=0) as attach:
            self.menu(lambda: Key("esc"))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(orch.main(["fix-api"]), 0)
            attach.assert_called_once_with("fix-api")
            self.settle()
            self.assertEqual(dead_file.read_bytes(), dead_before)
            self.assertEqual(old_file.read_bytes(), old_before)
            logs = []
            with redirect_stdout(io.StringIO()):
                watch.offer_endings(logs.append)
                orch.stamp()
                orch.sweep(logs.append)
        state = run_record.read_state(dead)
        self.assertEqual(state["state"], "interrupted", state)
        self.assertTrue(transitions.needs_recovery(state), state)
        self.assertFalse(old_file.exists())
        self.assertEqual(logs, ["forgot the session stale, gone for 8d"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
