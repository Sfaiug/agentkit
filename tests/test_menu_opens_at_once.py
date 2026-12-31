"""`ak` draws its main screen at once and Esc leaves at once, however slow what is behind it,
and opening `ak` or a session leaves dead runs and old seats to the tick.

Slow seat reads stay blocked while the menu draws and leaves on Esc. A busy host can deschedule
the menu for longer than a frame, so count its own CPU and the sleeps it asks for.
Offline, in a throwaway HOME: the update, the Mac bridge and the boot resume do nothing, the
probe is never started, and every thread the menu leaves behind is waited for before the fakes
go.
"""

from contextlib import redirect_stdout
import io
import os
import select
import threading
import time
from unittest.mock import patch
import unittest

from fixtures.clock import Clock
from fixtures.sandbox import Sandbox, menu_input
from agentkit import config, macbridge, menu, orch, record as run_record, terminal, transitions, watch

SLOW = 15         # what a look or a later read takes, unless the test is over first
FRAME = 0.1       # what the first frame and Esc may take
Key = terminal.Key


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
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        repo = config.CODE / "acme"
        (repo / ".git").mkdir(parents=True)
        self.seats = [{"name": name, "repo": str(repo), "path": str(repo), "created": 0}
                      for name in ("fix-api", "tidy-docs", "web-portal")]
        self.gone = threading.Event()         # the test is over: every fake returns at once
        self.reads, self.reading = 0, threading.Event()    # set once a read is behind the menu
        self.readers, self.waited_out = set(), []
        self.threads = set(threading.enumerate())

        def slow(what, started=None):
            self.readers.add(threading.current_thread())
            if started is not None:
                started.set()
            if not self.gone.wait(SLOW):
                self.waited_out.append(what)

        def listing(*args, **kwargs):
            self.reads += 1
            if self.reads > 1:                # the first read is the records as they stand
                slow("a read of the seats", self.reading)
            return [dict(seat) for seat in self.seats]

        def row_state(cfg, session, look=True, **facts):
            if look:
                slow("a seat's look")         # its pane captured and its hooks read
            return {"word": "working", "reason": "", "since": None}

        self.real_listing, self.real_run_records = orch.listing, menu.run_records
        for target, name, fake in (
                (orch, "listing", listing),
                (menu, "run_records", lambda **_kw: []),
                (menu, "seat_row_state", row_state),
                (menu, "seat_progress", lambda name: (1, 3)),
                (orch, "job_notices", lambda: []),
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
        return time.thread_time() + self.slept

    def menu(self, answer):
        """`ak`, each wait answered by `answer()`, or waited out on the wake pipe for a twentieth
        of a second when it answers None; what main answered, and when it started (`began`)."""
        def wait_key(prompt, timeout=None, wake=None):
            key = answer()
            if key is None:
                select.select([wake] if wake is not None else [], [], [], 0.05)
            return key

        ui, join = threading.current_thread(), threading.Thread.join
        self.slept = 0

        def sleep(seconds):
            if threading.current_thread() is ui:
                self.slept += seconds
            else:
                time.sleep(seconds)

        def joining(thread, timeout=None):
            if timeout != 0 and threading.current_thread() is ui and thread in self.readers:
                self.fail("menu waited for a slow read")
            return join(thread, timeout)

        self.began = self.elapsed()
        with patch.object(menu, "time", Clock(sleep)), patch.object(threading.Thread, "join", joining), \
                menu_input(wait=wait_key, return_value=""), \
                redirect_stdout(io.StringIO()):
            self.live = menu.Live(self.cfg)
            with patch.object(menu, "Live", return_value=self.live):
                return menu.main([])

    def test_the_first_frame_comes_at_once(self):
        waits = []
        self.assertEqual(self.menu(lambda: waits.append(self.elapsed()) or Key("esc")), 0)
        self.assertEqual(self.waited_out, [])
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

        self.assertEqual(self.menu(answer), 0)
        left = self.elapsed()
        self.assertEqual(self.reads, 2)
        self.assertEqual(self.waited_out, [], "the read is still going as the menu leaves")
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
            self.assertEqual(self.menu(lambda: Key("esc")), 0)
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
