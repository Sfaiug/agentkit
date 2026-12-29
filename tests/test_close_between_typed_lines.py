"""A seat closes only between the lines typed into it.

Every line ak types into a seat goes in under the seat's own lock (`notify.session_lock`), the
one a rename takes.  `ak orch stop` takes it too, around writing the stop mark and killing its
tmux session, so a line under way finishes into the seat it was meant for and one waiting finds
it closed -- never a seat opened again under the same name; a second stop removes the seat's
files.  Offline: fake HOME, fake tmux, no real seat.

Locks survive the close so senders into a reopened seat still wait on the same inode.
"""

from contextlib import nullcontext
import errno
import fcntl
import os
import threading
import time
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import browser, config, notify, orch, run, stop, watch

SEAT = "acme-ui"


class CloseBetweenTypedLines(Sandbox):
    def setUp(self):
        super().setUp()
        os.environ.pop(config.SESSION_ENV, None)      # the owner, who may stop any seat
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {"cwd": str(self.root)})
        self.seat = {"name": SEAT, "path": str(self.root), "created": 100, "attached": False,
                     "exited": False, "legacy": False}
        self.stack.enter_context(patch.object(orch, "find", side_effect=lambda name:
                                              self.seat if name == SEAT else None))
        self.stack.enter_context(patch.object(orch, "records", side_effect=lambda **_kw:
                                              config.session_records()))
        self.stack.enter_context(patch.object(stop, "stop_owned_runs"))
        self.stack.enter_context(patch.object(stop, "release_session"))
        self.stack.enter_context(patch.object(notify, "forget_card"))
        self.stack.enter_context(patch.object(browser, "close_owned"))
        self.killed = []
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.tmux))

    def tmux(self, *args, **_kw):
        if args[0] == "kill-session":
            self.killed.append(self.lock_free())
        return 0, ""

    def lock_free(self):
        """Could another process take the seat's lock now, on the file it lives in?"""
        with config.notify_path(SEAT).with_suffix(".lock").open("a") as other:
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            fcntl.flock(other, fcntl.LOCK_UN)
            return True

    def test_a_close_waits_for_the_line_being_typed_and_holds_the_lock_while_it_closes(self):
        holding, seen = threading.Event(), []

        def typer():
            # a line going in: the close, started meanwhile, has to wait for it
            with notify.session_lock(SEAT):
                holding.set()
                time.sleep(1.0)
                seen.append((SEAT in config.session_records(), list(self.killed)))

        line = threading.Thread(target=typer)
        line.start()
        holding.wait(10)
        self.assertEqual(orch.cmd_stop([SEAT]), 0)     # signal handlers: the main thread's
        line.join(10)
        self.assertEqual(seen, [(True, [])], "the seat closed under a line being typed")
        self.assertIn(SEAT, config.session_records())     # kept, for its number to reopen it
        self.assertTrue(watch.seat_read(SEAT).get("stopped_at"))
        # while it closed, its lock was held on the very file a typer waits on
        self.assertEqual(self.killed, [False])

    def test_reopened_seat_keeps_one_typing_lock(self):
        first_typed, release_first, second_typed = (threading.Event() for _ in range(3))
        events, results, threads = [], [], []
        lock_inodes = []
        lock_path = config.notify_path(SEAT).with_suffix(".lock")

        composer = [""]     # what is typed shows there until its Enter takes it

        def tmux(*args, **_kw):
            if args[0] == "kill-session":
                self.seat = None
            if args[0] == "send-keys":
                events.append(args[-1])
                if args[-1] == "first":
                    first_typed.set()
                    if not release_first.wait(10):
                        raise AssertionError("first sender was not released")
                elif args[-1] == "second":
                    second_typed.set()
                composer[0] = args[-1] if "-l" in args else ""
            return 0, f"❯ {composer[0]}" if args[0] == "capture-pane" else ""

        def start(*_args, **_kw):
            self.seat = {"name": SEAT, "path": str(self.root), "created": 200, "legacy": False}

        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=tmux))
        self.stack.enter_context(patch.object(orch, "start", side_effect=start))
        self.stack.enter_context(patch.object(watch, "KEY_GAP", 0))

        real_drop_aliases = orch.drop_aliases

        def reopen_before_last_unlink(name):
            real_drop_aliases(name)
            config.save_session(self.cfg, name, "opus", ["astra"],
                                {"cwd": str(self.root), "created": 200})
            orch.launch(name, "opus", self.root, ["fake-harness"], "new-conversation")
            first = threading.Thread(target=lambda:
                results.append(watch.type_into(dict(self.seat), "first", print)))
            threads.append(first)
            first.start()
            self.assertTrue(first_typed.wait(5), "first sender did not start")
            lock_inodes.append(lock_path.stat().st_ino)

        # Reopen after the second stop releases its locks, just before its old final cleanup.
        with patch.object(orch, "drop_aliases", side_effect=reopen_before_last_unlink):
            try:
                self.assertEqual(orch.cmd_stop([SEAT]), 0)     # stopped: tmux gone, record kept
                self.assertEqual(orch.cmd_stop([SEAT]), 0)     # stopped again: its files go
                second = threading.Thread(target=lambda:
                    results.append(watch.type_into(dict(self.seat), "second", print)))
                threads.append(second)
                second.start()
                overlapped = second_typed.wait(1)
            finally:
                release_first.set()
                for thread in threads:
                    thread.join(10)
                    self.assertFalse(thread.is_alive(), "sender left running")
        self.assertFalse(overlapped,
                         "stop removed the reopened seat's held lock: two lines overlapped; "
                         + repr(events))
        self.assertEqual(lock_path.stat().st_ino, lock_inodes[0])
        self.assertEqual(events, ["first", "Enter", "second", "Enter"])
        self.assertEqual(results, [True, True])

    def test_a_stop_after_launch_releases_its_lock_keeps_its_stop_mark(self):
        ready, stopped = threading.Event(), threading.Event()
        errors = []
        watch.seat_write(SEAT, stopped_at=100.0, closed_by_owner=True)
        self.seat = None

        def start(name, cwd, cmd, started):
            self.seat = {"name": name, "path": str(cwd), "created": 200, "attached": False,
                         "exited": False, "legacy": False}
            started()

        plugin = type(orch.seat_plugin(config.session_records()[SEAT]))
        real_retire = plugin.retire

        def delayed_retire(plugin_self, record):
            if not notify.holds_session(SEAT):
                ready.set()
                if not stopped.wait(10):
                    raise AssertionError("stop did not release launch")
            return real_retire(plugin_self, record)

        def launching():
            try:
                orch.launch(SEAT, "opus", self.root, ["fake-harness"], "conv-next")
            except BaseException as exc:
                errors.append(exc)
            finally:
                ready.set()

        def finish_stop(_name):
            stopped.set()
            thread.join(10)

        with (patch.object(orch, "start", side_effect=start),
              patch.object(plugin, "retire", delayed_retire),
              patch.object(stop, "release_session", side_effect=finish_stop)):
            thread = threading.Thread(target=launching)
            thread.start()
            self.assertTrue(ready.wait(10), "launch did not reach retire")
            self.assertFalse(errors, errors)
            self.assertIsNone(watch.seat_stopped_at(SEAT))
            self.assertEqual(orch.cmd_stop([SEAT]), 0)
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertFalse(errors, errors)
        self.assertTrue(watch.seat_closed_by_owner(SEAT))
        self.assertIsNotNone(watch.seat_stopped_at(SEAT))

    def test_reopening_clears_the_old_stop_mark_through_transient_seat_file_errors(self):
        seat_file = config.seat_state_path(SEAT)
        plan = config.plan_path(SEAT)
        plan.write_text("- [ ] keep this plan\n")
        wait_mark = {"on": "run-1", "kind": "run", "at": 50.0}

        def start(name, cwd, cmd, started):
            self.seat = {"name": name, "path": str(cwd), "created": 200, "attached": False,
                         "exited": False, "legacy": False}
            started()

        for fault in ("read_eio", "write_eio"):
            with self.subTest(fault=fault):
                watch.seat_write(SEAT, stopped_at=100.0, closed_by_owner=True, wait=wait_mark)
                self.seat = None
                reads, writes = [], []
                real_open, real_put = os.open, watch._seat_put

                def flaky_open(path, flags, *args, **kw):
                    if str(path) == str(seat_file) and flags & os.O_ACCMODE == os.O_RDONLY:
                        reads.append(path)
                        if fault == "read_eio" and len(reads) == 2:
                            raise OSError(errno.EIO, "temporary read failure")
                    return real_open(path, flags, *args, **kw)

                def flaky_put(name, data, fields):
                    writes.append(fields)
                    if fault == "write_eio" and len(writes) == 1:
                        raise OSError(errno.EIO, "temporary write failure")
                    return real_put(name, data, fields)

                with (patch.object(orch, "start", side_effect=start),
                      patch.object(os, "open", flaky_open),
                      patch.object(watch, "_seat_put", flaky_put)):
                    orch.launch(SEAT, "opus", self.root, ["fake-harness"], "conv-next")

                self.assertFalse(watch.seat_closed_by_owner(SEAT))
                self.assertIsNone(watch.seat_stopped_at(SEAT))
                self.assertEqual(watch.seat_read(SEAT).get("wait"), wait_mark)
                self.seat = None
                self.assertEqual(orch.cmd_stop([SEAT]), 0)
                self.assertTrue(plan.exists())
                self.assertTrue(config.session_path(SEAT).exists())

    def test_persistent_read_error_leaves_existing_seat_state_intact(self):
        seat_file = config.seat_state_path(SEAT)
        seat_file.unlink(missing_ok=True)
        real_open = os.open

        def unreadable(path, flags, *args, **kw):
            if (str(path) == str(seat_file) and os.path.exists(path)
                    and flags & os.O_ACCMODE == os.O_RDONLY):
                raise OSError(errno.EIO, "temporary read failure")
            return real_open(path, flags, *args, **kw)

        self.seat = None
        with patch.object(os, "open", unreadable):
            self.assertEqual(orch.cmd_stop([SEAT]), 0)
            self.assertEqual(watch.seat_write(SEAT, wait=None), {})
        mark = watch.seat_read(SEAT)
        self.assertTrue(mark.get("closed_by_owner"))
        self.assertIsNotNone(mark.get("stopped_at"))

        wait_mark = {"on": "release-window", "kind": "until", "at": 50.0, "until": "2099-01-01"}
        watch.seat_write(SEAT, stopped_at=None, closed_by_owner=None, wait=wait_mark)

        def start(name, cwd, cmd, started):
            self.seat = {"name": name, "path": str(cwd), "created": 200, "attached": False,
                         "exited": False, "legacy": False}
            started()

        with patch.object(orch, "start", side_effect=start), patch.object(os, "open", unreadable):
            orch.launch(SEAT, "opus", self.root, ["fake-harness"], "conv-next")
        self.assertEqual(watch.seat_read(SEAT).get("wait"), wait_mark)

    def test_reopening_never_leaves_an_earlier_stop_able_to_delete_the_session(self):
        seat_file = config.seat_state_path(SEAT)
        tmp_file = seat_file.with_suffix(".tmp")
        plan = config.plan_path(SEAT)
        wait_mark = {"on": "run-1", "kind": "run", "at": 50.0}
        real_open, real_fchmod = os.open, os.fchmod

        def start(name, cwd, cmd, started):
            self.seat = {"name": name, "path": str(cwd), "created": 200, "attached": False,
                         "exited": False, "legacy": False}
            started()

        def deny_fchmod(fd, mode):
            if tmp_file.exists() and os.path.samestat(os.fstat(fd), tmp_file.stat()):
                raise PermissionError(errno.EPERM, "cannot change mode")
            return real_fchmod(fd, mode)

        def unreadable(path, flags, *args, **kw):
            if (str(path) == str(seat_file) and os.path.exists(path)
                    and flags & os.O_ACCMODE == os.O_RDONLY):
                raise OSError(errno.EIO, "temporary read failure")
            return real_open(path, flags, *args, **kw)

        for fault in ("fchmod_denied", "blocked_tmp", "read_eio"):
            with self.subTest(fault=fault):
                plan.write_text("- [ ] keep this plan\n")
                watch.seat_write(SEAT, stopped_at=100.0, closed_by_owner=True, wait=wait_mark)
                self.seat = None
                if fault == "blocked_tmp":
                    tmp_file.mkdir()
                try:
                    patcher = (patch.object(os, "fchmod", deny_fchmod) if fault == "fchmod_denied"
                               else patch.object(os, "open", unreadable) if fault == "read_eio"
                               else nullcontext())
                    with patch.object(orch, "start", side_effect=start), patcher:
                        orch.launch(SEAT, "opus", self.root, ["fake-harness"], "conv-next")
                    self.assertFalse(watch.seat_closed_by_owner(SEAT))
                    self.assertIsNone(watch.seat_stopped_at(SEAT))
                    self.assertEqual(watch.seat_read(SEAT).get("wait"), wait_mark)
                    self.seat = None
                    if fault == "blocked_tmp":
                        with self.assertRaises(config.Error):
                            orch.cmd_stop([SEAT])
                        self.assertTrue(plan.exists())
                        self.assertTrue(config.session_path(SEAT).exists())
                        tmp_file.rmdir()
                    self.assertEqual(orch.cmd_stop([SEAT]), 0)
                    self.assertTrue(plan.exists())
                    self.assertTrue(config.session_path(SEAT).exists())
                    self.assertNotIn("stop_cleared", config.session_records()[SEAT])
                    self.assertTrue(watch.seat_closed_by_owner(SEAT))
                finally:
                    if tmp_file.is_dir():
                        tmp_file.rmdir()
        # A second stop after the fresh first stop removes the session and plan.
        self.assertEqual(orch.cmd_stop([SEAT]), 0)
        self.assertFalse(plan.exists())
        self.assertFalse(config.session_path(SEAT).exists())

    def test_denied_fchmod_still_refuses_to_publish_an_unreadable_seat_file(self):
        seat_file = config.seat_state_path(SEAT)
        tmp_file = seat_file.with_suffix(".tmp")
        tmp_file.write_text("{}\n")
        tmp_file.chmod(0o200)
        real_fchmod = os.fchmod

        def deny_fchmod(fd, mode):
            if tmp_file.exists() and os.path.samestat(os.fstat(fd), tmp_file.stat()):
                raise PermissionError(errno.EPERM, "cannot change mode")
            return real_fchmod(fd, mode)

        with patch.object(os, "fchmod", deny_fchmod):
            with self.assertRaises(config.Error):
                orch.cmd_stop([SEAT])
        self.assertFalse(seat_file.exists())
        self.assertEqual(self.killed, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
