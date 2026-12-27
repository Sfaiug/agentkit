"""The menu's first look, its return and `x` without the local waits (`agentkit/menu.py`).

The watcher's first look comes FIRST_LOOK after the first frame, not STIR.  `Live.recorded`, what
the watcher compares round to round, notices a seat's session, plan or notify file replaced -- twice
in one tick, the first inode back, too -- a seat record's words moving under the stat it had, and
tmux's moved mark and watch.json; never a hook's word, which its seat record follows, nor any other
file.  Those three kinds are kept with STATE's listing (`parsed`): stat'ed again only while STATE is
fresh, and never kept missing after an error but a file gone.  `Live.back` draws the warm server's
read where it began after its own last read landed, never an older one; `stop_behind` stops through
the warm server but on a dry run, and in a process of its own where the server cannot.
"""

from concurrent.futures import ThreadPoolExecutor
import errno
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, menu, notify, orch, parsed, warm, watch
from fixtures.sandbox import Sandbox

SEAT = "fix-api"
OLD = [[], [("acme", [])]]
READ = [[{"name": SEAT}], [("acme", [menu.Task(1, "moving", "acme-run")])]]


def replace(path, text="x"):
    """`path` written whole, as ak writes a state file: a new inode in its place."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


class Live(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(menu._SWITCHES, clear=True))
        self.live = menu.Live(self.cfg)
        self.addCleanup(self.live.close)


class FirstLook(Live):
    def first_wait(self):
        waits, done = [], self.live.done

        class Asked(threading.Event):
            def wait(self, timeout=None):
                waits.append(timeout)
                done.set()             # one round: the watcher ends at its first look
                return False

        self.live.asked = Asked()
        self.live._watch()
        return waits

    def test_the_first_look_comes_before_a_stir(self):
        self.assertLess(menu.FIRST_LOOK, menu.STIR)
        self.assertEqual(self.first_wait(), [menu.FIRST_LOOK])

    def test_a_stir_shorter_still_bounds_it(self):
        with patch.object(menu, "STIR", menu.FIRST_LOOK / 2):
            self.assertEqual(self.first_wait(), [menu.FIRST_LOOK / 2])


class Recorded(Live):
    def setUp(self):
        super().setUp()
        for name in ("seat", "session", "plan", "notify", "hook"):
            replace(config.STATE / f"{name}-{SEAT}.{config.SEAT_FILES[name]}")
        for name in ("seats-moved", "watch.json", "unrelated.txt"):
            replace(config.STATE / name)
        stat, self.stats = os.stat, []

        def counting(path, *args, **kw):
            self.stats.append(os.path.basename(path))
            return stat(path, *args, **kw)

        self.stack.enter_context(patch.object(os, "stat", counting))

    def kinds_stated(self):
        """How many stats the last `recorded` spent on seats' session, plan and notify files."""
        said = sum(name.startswith(("session-", "plan-", "notify-")) for name in self.stats)
        self.stats.clear()
        return said

    def test_a_replaced_seat_file_or_mark_is_news(self):
        for name in (f"session-{SEAT}.json", f"plan-{SEAT}.md", f"notify-{SEAT}.json",
                     "seats-moved", "watch.json"):
            with self.subTest(name):
                was = self.live.recorded()
                replace(config.STATE / name)
                self.assertNotEqual(self.live.recorded(), was)

    def test_two_replaces_in_one_tick_are_news_while_state_is_fresh(self):
        plan = config.STATE / f"plan-{SEAT}.md"
        first = plan.with_name("first")
        os.link(plan, first)                   # its inode, for the second replace to reuse
        with patch.object(parsed, "FRESH", float("inf")):
            before = os.stat(plan)
            self.stats.clear()
            was = self.live.recorded()
            self.assertGreater(self.kinds_stated(), 0)
            replace(plan, "second")
            first.write_text("third")
            os.replace(first, plan)
            # a minute on: past any filesystem's timestamp grain
            os.utime(plan, ns=(before.st_mtime_ns + 60 * 10**9,) * 2)
            after = os.stat(plan)
            self.stats.clear()
            now = self.live.recorded()
            self.assertGreater(self.kinds_stated(), 0)
        self.assertEqual(after.st_ino, before.st_ino)
        self.assertNotEqual(after.st_mtime_ns, before.st_mtime_ns)
        self.assertIn((plan.name, before.st_ino, before.st_mtime_ns), was)
        self.assertIn((plan.name, after.st_ino, after.st_mtime_ns), now)

    def test_a_seat_records_words_moving_under_the_stat_it_had_are_news(self):
        # a look's two writes in one tick of the filesystem's clock, the second on the inode the
        # first freed, can leave all a stat says of the record as the last round saw it, and a
        # parse cache that trusts a stat at once, as any does on some clock, trusts this one
        seat, stat, fstat = config.STATE / f"seat-{SEAT}.json", os.stat, os.fstat
        replace(seat, '{"word": "working"}')
        before = stat(seat)

        def same_stat(path, *args, **kw):
            return before if os.path.basename(path) == seat.name else stat(path, *args, **kw)

        def same_fstat(fd):
            info = fstat(fd)
            return before if info.st_ino == stat(seat).st_ino else info

        with patch.object(os, "stat", same_stat), patch.object(os, "fstat", same_fstat), \
                patch.object(parsed, "FRESH", 0), \
                patch.object(watch, "seat_read", side_effect=AssertionError("parsed json")):
            was = self.live.recorded()
            replace(seat, '{"word": "needs you"}')
            self.assertNotEqual(self.live.recorded(), was)

    def test_recorded_skips_a_non_regular_seat_file_without_blocking(self):
        fifo = config.STATE / "seat-fifo.json"
        os.mkfifo(fifo)
        seen = self.live.recorded()
        self.assertFalse(any(entry[0] == fifo.name for entry in seen))

    def test_a_hooks_word_and_any_other_file_are_no_news(self):
        was = self.live.recorded()
        for name in (f"hook-{SEAT}.json", "unrelated.txt", f"session-{SEAT}.json.tmp.7",
                     f"plan-{SEAT}.json"):
            replace(config.STATE / name)
        self.assertEqual(self.live.recorded(), was)

    def test_settled_state_costs_no_stat_of_those_kinds(self):
        with patch.object(parsed, "FRESH", 0):       # every listing settled as it is made
            was = self.live.recorded()
            self.assertEqual(self.kinds_stated(), 3)
            self.assertEqual(self.live.recorded(), was)
            self.assertEqual(self.kinds_stated(), 0)
            seat = config.STATE / f"seat-{SEAT}.json"
            os.utime(seat, ns=(1, 1))                # touched in place: STATE stays as it was
            self.assertNotEqual(self.live.recorded(), was)
            self.assertEqual(self.kinds_stated(), 0)

    def test_an_error_is_never_kept_as_a_file_gone(self):
        plan, stat = config.STATE / f"plan-{SEAT}.md", os.stat

        def failing(path, *args, **kw):
            if os.path.basename(path) == plan.name:
                raise OSError(errno.EIO, "I/O error")
            return stat(path, *args, **kw)

        with patch.object(parsed, "FRESH", 0):
            with patch.object(os, "stat", failing):
                self.live.recorded()
            info = plan.stat()
            self.assertIn((plan.name, info.st_ino, info.st_mtime_ns), self.live.recorded())


class Back(Live):
    def setUp(self):
        super().setUp()
        self.live.last = [list(part) for part in OLD]
        self.stack.enter_context(patch.object(menu, "rows", return_value=([], [], OLD[1])))
        self.handed = self.stack.enter_context(patch.object(menu, "switches_handed"))

    def back(self, read_at, frame=READ):
        self.live.away()
        with patch.object(warm, "latest_stamped", return_value=(frame, read_at)) as asked:
            self.live.back()
        asked.assert_called_once_with(menu.CODE, wait=menu._hub_wait())
        self.assertTrue(self.live.watching.is_set())
        self.assertTrue(self.live.asked.is_set() and self.live.looking)

    def test_a_warm_read_begun_after_its_own_is_drawn(self):
        self.live.read()
        landed = self.live.fresh_at
        self.assertLessEqual(landed, time.monotonic())
        self.back(landed + 1)
        self.assertEqual(self.live.last, READ)
        self.assertEqual(self.live.fresh_at, landed + 1)
        self.handed.assert_called_once_with(READ[1])

    def test_one_begun_before_its_own_landed_is_not(self):
        began = time.monotonic()
        self.live.read()
        for read_at in (began, self.live.fresh_at):
            with self.subTest(read_at):
                self.back(read_at)
                self.assertEqual(self.live.last, OLD)
        self.handed.assert_not_called()

    def test_a_frame_in_hand_at_the_start_is_not_rolled_back(self):
        self.live.watcher = object()           # no thread: the frame stays the server's
        shown = [[], None]
        with patch.object(warm, "latest", return_value=READ):
            began = time.monotonic()
            self.live.watch(shown)
        self.assertEqual(shown, READ)
        self.back(began, OLD)
        self.assertEqual(shown, READ)
        self.back(time.monotonic() + 1, OLD)
        self.assertEqual(shown, OLD)

    def test_a_menu_with_no_read_asks_no_server(self):
        self.live.last = None
        with patch.object(warm, "latest_stamped") as asked:
            self.live.back()
        asked.assert_not_called()

    def test_the_wait_is_the_shorter_of_its_own_and_the_servers(self):
        self.assertEqual(menu._hub_wait(), min(warm.WAIT, menu.HUB_WAIT))
        with patch.object(warm, "WAIT", menu.HUB_WAIT / 2):
            self.assertEqual(menu._hub_wait(), menu.HUB_WAIT / 2)
        with patch.object(warm, "WAIT", None):
            self.assertIsNone(menu._hub_wait())


class StopBehind(Sandbox):
    def stop(self, dry_run, warm_stops):
        with patch.object(warm, "stop_seat", return_value=warm_stops) as warmed, \
                patch.object(menu.subprocess, "Popen") as cold:
            menu.stop_behind(SEAT, dry_run)
        return warmed, cold

    def test_the_warm_server_stops_it(self):
        warmed, cold = self.stop(False, True)
        warmed.assert_called_once_with(SEAT, False, wait=menu._hub_wait())
        cold.assert_not_called()

    def test_a_server_that_cannot_leaves_it_to_a_process_of_its_own(self):
        warmed, cold = self.stop(False, False)
        warmed.assert_called_once()
        self.assertEqual(cold.call_args.args[0], menu.teardown(SEAT, False))

    def test_a_dry_run_never_asks_the_server(self):
        warmed, cold = self.stop(True, True)
        warmed.assert_not_called()
        self.assertEqual(cold.call_args.args[0], menu.teardown(SEAT, True))

    def test_a_seat_stopped_from_another_screen_as_it_asked_is_kept_and_only_x_removes_it(self):
        (self.root / ".agentkit").mkdir()          # the processes' own HOME, this test's state
        (self.root / ".agentkit/state").symlink_to(config.STATE)
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {"cwd": str(self.root)})
        watch.seat_write(SEAT, closed_by_owner=True)
        subprocess.run(menu.teardown(SEAT, False), cwd=REPO, env=config.owner_env(), check=True,
                       timeout=60)
        self.assertIn(SEAT, orch.records())
        # opened again on another screen as the past one asked, it is running, and stays as it is,
        # though the launch has yet to clear the stop's mark
        with patch.object(orch, "find", return_value={"name": SEAT}), \
                patch.object(orch, "tmux_out", side_effect=AssertionError("Remove stopped it")), \
                patch.object(menu, "pause") as refused:
            menu.close_seat(SEAT, False, forget=True)
        refused.assert_called_once_with(f"stop: {SEAT} was opened again, so it stays")
        self.assertIn(SEAT, orch.records())
        menu.remove_seat(SEAT, False)
        self.assertNotIn(SEAT, orch.records())

    def test_a_stop_or_remove_waits_for_a_reopen_under_way_on_another_screen(self):
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {"cwd": str(self.root)})
        lock, write = notify.session_lock, watch.seat_write

        for forget in (True, False):
            with self.subTest(forget=forget):
                watch.seat_write(SEAT, closed_by_owner=True)
                live, opening, came, ended = [], *(threading.Event() for _ in range(3))

                def start(*_args):       # its pane is up only once the other screen came to it
                    opening.set()
                    came.wait(15)
                    live.append({"name": SEAT})

                def locking(*args, **kw):
                    if opening.is_set():
                        came.set()
                    return lock(*args, **kw)

                def find(_name):
                    found = live[0] if live else None
                    came.set()
                    return found

                def writing(name, **fields):     # what no lock holds back comes after the stop
                    if "closed_by_owner" in fields and not notify.holds_session(name):
                        ended.wait(15)
                    return write(name, **fields)

                def tmux(*args, **_kw):
                    if args[0] == "kill-session":
                        live.clear()
                    return 0, ""

                with patch.object(orch, "start", start), patch.object(orch, "find", find), \
                        patch.object(notify, "session_lock", locking), \
                        patch.object(watch, "seat_write", writing), \
                        patch.object(orch, "tmux_out", tmux), \
                        patch.object(menu, "pause") as refused, ThreadPoolExecutor(1) as screen:
                    reopened = screen.submit(orch.launch, SEAT, "opus", self.root,
                                             ["fake-harness"], "acme-conversation")
                    self.assertTrue(opening.wait(15))
                    menu.close_seat(SEAT, False, forget=forget)
                    ended.set()
                    reopened.result()
                self.assertIn(SEAT, orch.records())
                self.assertEqual(bool(live), forget)
                self.assertEqual(watch.seat_closed_by_owner(SEAT), not forget)
                self.assertEqual([call.args for call in refused.call_args_list],
                                 [(f"stop: {SEAT} was opened again, so it stays",)] * forget)

    def test_a_reopen_starts_neither_a_seat_removed_since_nor_a_new_one_under_its_name(self):
        launch = orch.launch
        for new in (False, True):
            with self.subTest(new=new):
                config.save_session(self.cfg, SEAT, "opus", ["astra"],
                                    {"cwd": str(self.root), "created": 1})
                orch.mark_owner_closed(SEAT)
                found = []

                def late(*args, **kw):       # the reopen has read its record by now
                    menu.close_seat(SEAT, False, forget=True)
                    if new:
                        config.save_session(self.cfg, SEAT, "opus", ["astra"],
                                            {"cwd": str(self.root), "created": 2})
                    found.append(config.session_record(SEAT))
                    return launch(*args, **kw)

                with patch.object(orch, "launch", late), patch.object(orch, "start") as started, \
                        self.assertRaisesRegex(config.Error, "was removed meanwhile"):
                    orch.resume(self.cfg, SEAT, hand_over=False)
                started.assert_not_called()
                self.assertEqual(bool(found[0]), new)
                self.assertEqual(config.session_record(SEAT), found[0])


if __name__ == "__main__":
    unittest.main()
