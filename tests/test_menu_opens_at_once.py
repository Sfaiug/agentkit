"""`ak` draws its main screen at once and Esc leaves at once, however slow what is behind it,
and opening `ak` or a session leaves dead runs and old seats to the tick.

`menu.main` in-process on a keyboard it has taken, every seat's look a fake taking two seconds:
the first frame is out within 100 ms of starting, and Esc leaves within 100 ms with a 600 ms read
of the seats still going.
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

from fixtures.sandbox import Sandbox, menu_input
from agentkit import config, macbridge, menu, orch, record as run_record, terminal, transitions, watch

SLOW = 2.0        # what each seat's look takes
READ = 0.6        # what a read of the seats takes once the first is drawn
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
        self.reads = []
        self.threads = set(threading.enumerate())

        def listing(*args, **kwargs):
            self.reads.append(time.monotonic())
            if len(self.reads) > 1:           # the first read is the records as they stand
                self.gone.wait(READ)
            return [dict(seat) for seat in self.seats]

        def row_state(cfg, session, look=True, **facts):
            if look:
                self.gone.wait(SLOW)          # the seat's pane captured and its hooks read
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

    def menu(self, answer):
        """`ak`, each wait answered by `answer()`, or waited out on the wake pipe for a twentieth
        of a second when it answers None; what main answered, and when it started (`began`)."""
        def wait_key(prompt, timeout=None, wake=None):
            key = answer()
            if key is None:
                select.select([wake] if wake is not None else [], [], [], 0.05)
            return key

        self.began = time.monotonic()
        self.live = menu.Live(self.cfg)
        with menu_input(wait=wait_key, return_value=""), \
                patch.object(menu, "Live", return_value=self.live), \
                redirect_stdout(io.StringIO()):
            return menu.main([])

    def test_the_first_frame_comes_at_once(self):
        waits = []
        self.assertEqual(self.menu(lambda: waits.append(time.monotonic()) or Key("esc")), 0)
        self.assertLess(waits[0] - self.began, FRAME, "the first frame")

    def test_esc_leaves_at_once_with_a_read_going(self):
        pressed = []

        def answer():
            if not pressed:
                pressed.append(None)        # the wait runs out: a read is asked
                return None
            until = time.monotonic() + 1
            while len(self.reads) < 2 and time.monotonic() < until:
                time.sleep(0.005)
            pressed.append(time.monotonic())
            return Key("esc")

        self.assertEqual(self.menu(answer), 0)
        left = time.monotonic()
        self.assertLess(left - pressed[-1], FRAME, "Esc")
        self.assertEqual(len(self.reads), 2)
        self.assertLess(left - self.reads[1], READ, "the read is still going as the menu leaves")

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
