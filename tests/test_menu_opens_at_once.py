"""`ak` draws its main screen at once and Esc leaves at once, however slow what is behind it.

`menu.main` in-process on a keyboard it has taken, every seat's look and every read of the seats
after the first a fake held until the menu has left, so nothing hangs on the host's speed: the first
frame is out with no look landed, its rows from the saved census of the runs: no run.json is
read back for it or behind it, only one changed since is opened, once, for its row, and no dead loop
is reaped.  Esc leaves with a read of the seats still going.
Offline, in a throwaway HOME: the update, the Mac bridge and the boot resume do nothing, the
probe is never started, and every thread the menu leaves behind is waited for before the fakes
go.
"""

from contextlib import redirect_stdout
import io
import json
import os
import select
import threading
import time
from unittest.mock import patch
import unittest

from fixtures.sandbox import Sandbox, menu_input
from agentkit import config, macbridge, menu, orch, parsed, record, terminal, watch

HELD = 60         # seconds a look or a read is held at most: a menu that waits on one fails, not hangs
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
        self.reads, self.landed = 0, []       # reads begun; held looks and reads that ended
        self.threads = set(threading.enumerate())

        def listing(*args, **kwargs):
            self.reads += 1
            if self.reads > 1:                # the first read is the records as they stand
                self.gone.wait(HELD)
                self.landed.append("read")
            return [dict(seat) for seat in self.seats]

        def row_state(cfg, session, look=True, **facts):
            if look:
                self.gone.wait(HELD)          # the seat's pane captured and its hooks read
                self.landed.append("look")
            return {"word": "working", "reason": "", "since": None}

        for target, name, fake in (
                (orch, "listing", listing),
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
        of a second when it answers None; what main answered."""
        def wait_key(prompt, timeout=None, wake=None):
            key = answer()
            if key is None:
                select.select([wake] if wake is not None else [], [], [], 0.05)
            return key

        self.live = menu.Live(self.cfg)
        with menu_input(wait=wait_key, return_value=""), \
                patch.object(menu, "Live", return_value=self.live), \
                redirect_stdout(io.StringIO()):
            return menu.main([])

    def test_the_first_frame_comes_at_once_and_no_run_record_is_read(self):
        self.ended("rested", owner="fix-api")
        changed = self.ended("changed", owner="fix-api")
        dead = self.ended("dead", owner="fix-api", state="running", verdict=None,
                          finished_at=None, pid=99999999)
        before = (dead / "run.json").read_bytes()
        landed = []
        with patch.object(parsed, "FRESH", 0), patch.object(parsed, "_KEPT", {}), \
                patch.object(menu, "_RUN_RECORDS", None):
            self.assertEqual(len(menu.run_records()), 3)     # the census an earlier `ak` saved
            menu._RUN_RECORDS.close()
            menu._RUN_RECORDS = None                         # and this one a new process
            record.save_state(changed, {**record.read_state(changed), "reported": True})
            parsed._KEPT.clear()
            with patch.object(record, "_parsed", wraps=record._parsed) as opened:
                self.assertEqual(self.menu(lambda: landed.extend(self.landed) or Key("esc")), 0)
                self.settle()                 # what it left behind has ended, and opened none again
            self.assertEqual(len(menu.run_records()), 3)
            menu._RUN_RECORDS.close()
        self.assertEqual(landed, [], "the first frame waited")
        self.assertEqual([json.loads(call.args[0])["run_id"] for call in opened.call_args_list],
                         ["changed"])         # news since the census, which its row shows
        self.assertEqual((dead / "run.json").read_bytes(), before)    # the tick alone reaps it

    def test_esc_leaves_at_once_with_a_read_going(self):
        waits = []

        def answer():
            waits.append(None)
            if len(waits) == 1:             # the wait runs out: a read is asked
                return None
            until = time.monotonic() + 15
            while self.reads < 2 and time.monotonic() < until:
                time.sleep(0.005)
            return Key("esc")

        self.assertEqual(self.menu(answer), 0)
        self.assertEqual(self.landed, [], "the read is still going as the menu leaves")
        self.assertEqual(self.reads, 2)

    def test_a_mocked_live_cannot_request_a_restart(self):
        # Login and config tests stub Live without supplying any update messages.
        with patch.object(menu, "Live", **{"return_value.heard.return_value": [],
                                         "return_value.asking.return_value": None}), \
                patch.object(menu, "wait_key", return_value=Key("esc")) as keys, \
                patch.object(menu.os, "execve") as restart, redirect_stdout(io.StringIO()):
            self.assertEqual(menu.loop(self.cfg, dry_run=True), 0)
        self.assertEqual(restart.call_count, 0)
        self.assertEqual(keys.call_count, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
