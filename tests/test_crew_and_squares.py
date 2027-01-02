"""The line under a working row says who builds and who reviews; a seat's bar adds its tasks.

The owner's design (14 Oct 2026): pointing at a working seat shows one line above the keys --
`build: astra   review: fable` -- each role, then the models in it (their pick of 17 Nov 2026,
at menu.crew), muted as the row's orchestrator, and no task's squares (theirs of 17 Nov 2026,
at menu.detail).  The seat's bar draws each task in flight as three squares (build, review,
land), the stages it reached filled: in working's colour while a model or ak works on it, dim
while it waits; a run that ended is gone from it, whatever it delivered (their word of 19 Oct
2026).  No task's name appears anywhere.
Offline: a temporary HOME, fake run records, no tmux.
"""

from contextlib import ExitStack, contextmanager, nullcontext, redirect_stdout
from pathlib import Path
import errno
import fcntl
import io
from itertools import product
import json
import math
import os
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import weakref

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from test_capacity_reserve_before_slots import descriptors  # noqa: E402
from agentkit import (activity, bar_tasks, behind, check_activity, config, deliver, gc, gitcall,  # noqa: E402
                      handback, history, host, menu, record, retention, status, terminal, turns, watch)

SEAT = "acme-api"
NOW = 1_800_000_000


def run(name, **state):
    return Path(name), {"run_id": name, "launched_session": SEAT, "started_at": NOW - 600,
                        "task_file": f"/t/{name}.md", **state}


@contextmanager
def retained_lock():
    lock, duplicate = activity._lock, None

    def retain(fd, *args):
        nonlocal duplicate
        result = lock(fd, *args)
        duplicate = os.dup(fd)
        return result

    try:
        with patch.object(activity, "_lock", retain):
            yield
    finally:
        if duplicate is not None:
            os.close(duplicate)


class CrewAndSquares(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))

    # each task in flight as three squares (build, review, land).
    # Reason: ended runs stayed red squares. [2, 14, 19, 23, 26 Oct 2026]
    def test_each_run_in_flight_is_a_task_at_its_stage_moving_or_waiting_and_an_ended_one_none(self):
        records = [
            run("g1-parser", state="running", step="executor"),
            run("g2-review", state="running", step="reviewer"),
            run("g3-merge", state="running", step="merge"),
            run("g4-queued", state="queued"),
            run("g5-line", state="waiting", waiting_on={"line": "main", "joined": NOW}),
            run("g6-failed", state="fail", verdict="FAIL", step="reviewer", handed_back=True,
                finished_at=NOW - 60),
            run("g7-merged", state="pass", merged=True, live_at=NOW - 30),
            run("g8-blocked", state="blocked", step="executor", finished_at=NOW - 60),
            run("g9-error", state="error", step="merge", finished_at=NOW - 60),
            run("other", state="running", step="executor", launched_session="other-seat"),
        ]
        self.assertEqual(menu.seat_tasks(SEAT, records, NOW), [
            (0, "moving"), (0, "waiting"), (1, "moving"), (2, "moving"), (2, "waiting")])

    def test_a_running_loop_that_only_waits_is_waiting(self):
        """Its pid on a transient wait not yet over, a suite turn or another delivery's turn."""
        owner = record.process_owner()
        pid = owner["pid"]
        records = [
            run("g1-retry", state="running", step="executor", **owner,
                transient_wait={"until": NOW + 60, "pid": pid}),
            run("g2-retried", state="running", step="executor", **owner,
                transient_wait={"until": NOW - 1, "pid": pid}),
            run("g3-suite", state="running", step="done-when", **owner,
                gate_turn={"pid": pid, "of": "acme", "since": NOW}),
            run("g4-delivery", state="running", step="merge", **owner, delivery_wait=pid),
        ]
        self.assertEqual(menu.seat_tasks(SEAT, records, NOW),
                         [(0, "moving"), (0, "waiting"), (0, "waiting"), (2, "waiting")])
        with patch.object(record, "process_active", side_effect=[True, False]):
            self.assertEqual(menu.own_tasks([records[-1]], NOW), [(2, "waiting")])

    def test_only_the_current_worker_moves_even_after_a_stall(self):
        owner = record.process_owner()
        birth = owner["process_identity"]
        old = dict(birth, ticks=birth["ticks"] + 1)

        def tasks(**changes):
            worker = run("worker", state="running", step="reviewer", **{**owner, **changes})
            return menu.own_tasks([worker], NOW)

        with patch.object(host, "frozen_cgroup", return_value=None) as frozen:
            with descriptors(0):
                self.assertEqual(tasks(process_identity=old), [(1, "waiting")])
            with patch.object(host, "process_identity", return_value=None):
                self.assertEqual(menu.own_tasks([run("legacy", state="running", pid=owner["pid"])], NOW),
                                 [(0, "waiting")])
                self.assertEqual(tasks(process_identity=None), [(1, "waiting")])
                self.assertEqual(tasks(process_identity=old), [(1, "waiting")])
                self.assertEqual(tasks(process_identity=dict(birth, boot="other")), [(1, "waiting")])
            for wait in (dict(launch_pending=True, launch_owner=owner), dict(slot_waiting=True),
                         dict(frozen_since=NOW - 60), dict(pid=None), dict(pid=2 ** 30),
                         dict(process_identity=old)):
                with self.subTest(wait=wait):
                    self.assertEqual(tasks(**wait), [(1, "waiting")])
            frozen.assert_not_called()
            self.assertEqual(tasks(stalls=[{"time": NOW - 60, "step": "reviewer"}]),
                             [(1, "moving")])
            frozen.assert_called_once_with(owner["pid"])
            frozen.return_value = "/acme.slice"
            self.assertEqual(tasks(), [(1, "waiting")])
            frozen.side_effect = OSError
            self.assertEqual(tasks(), [(1, "waiting")])
            frozen.side_effect = record.StopRequested
            with self.assertRaises(record.StopRequested):
                tasks()

    def test_landing_moves_only_during_its_own_health_and_deployment_commands(self):
        sha = "a" * 40
        command = "echo ready >started && read <go"
        with patch.object(watch, "start_live_probe"):
            directory = self.ended("merge", SEAT, merged=True, merge_sha=sha, pid=42,
                                   repo=str(self.root), health={"command": command + " && false"},
                                   deployed=command)
        state = record.read_state(directory)

        def pipe(name):
            os.mkfifo(self.root / name)
            fd = os.open(self.root / name, os.O_RDWR)
            self.addCleanup(os.close, fd)
            return fd

        started, go = pipe("started"), pipe("go")

        def tasks(**changes):
            return menu.own_tasks([(directory, {**state, **changes})])

        seen, launch = [], subprocess.Popen

        def running(*args, **kw):
            child = launch(*args, **kw)
            self.addCleanup(child.wait)
            self.addCleanup(child.kill)
            # The child can run before its parent gets back from Popen.
            poll = select.poll()
            poll.register(started, select.POLLIN)
            self.assertTrue(poll.poll(10000))
            os.read(started, 100)
            seen.append((activity.current(directory)[0].kind, tasks()))
            for other in ({"pid": 43}, {"finished_at": 9995}, {"interrupted_at": 9991},
                          {"merge_sha": "b" * 40}):
                self.assertEqual(tasks(**other), [(2, "waiting")])
            for gone in ({"live_at": 9999}, {"state": "stopped"}, {"merged": False},
                         {"finished_at": 9999 - watch.AFTER_MERGE_WINDOW}):
                self.assertEqual(tasks(**gone), [])
            os.write(go, b"done\n")
            return child

        def history(*_args):
            seen.append(("history", tasks()))

        self.assertEqual(tasks(), [(2, "waiting")])
        with patch.object(subprocess, "Popen", running), patch.object(watch.history, "update_run"), \
                patch.object(watch.history, "_write", history):
            watch.after_merge_health(directory, state, "acme", sha, None, 10000, False, print, {})
        self.assertEqual(seen, [("health", [(2, "moving")]), ("history", [(2, "waiting")]),
                                ("deployed", [(2, "moving")]), ("history", [(2, "waiting")])])
        self.assertEqual(tasks(), [(2, "waiting")])

    def test_a_direct_probe_cannot_cover_a_new_record_after_the_clock_steps_back(self):
        directory, sha = self.root, "a" * 40
        state = dict(state="pass", repo=str(directory), merged=True, pid=42,
                     merge_sha=sha, finished_at=9990, health={"command": "true"})
        with watch._probe_scope((directory, None, "health", sha), sha, None):
            self.assertEqual(menu.own_tasks([(directory, state)]), [(2, "moving")])
            later = dict(state, pid=43, finished_at=9999)
            (directory / "run.json").write_text(json.dumps(later))
            self.assertEqual(menu.own_tasks([(directory, later)], now=9999), [(2, "waiting")])

    def test_activity_leaves_the_descriptors_the_command_needs(self):
        directory, sha = self.ended("checks"), "a" * 40
        with patch.object(watch.history, "_write", return_value=None), descriptors(4), \
                activity.scope(directory, "other"):
            self.assertEqual(len(activity.current(directory)), 1)
            for kind in ("health", "deployed"):
                checked = directory, None, kind, sha
                self.assertEqual(watch.health_command(self.root, sha, "echo ok", checked), (True, "ok"))
        with patch.object(os, "rename", side_effect=PermissionError) as publish, descriptors(1):
            with activity.scope(directory, "test"), open(os.devnull):
                publish.assert_called_once()    # failure already gave back the last descriptor

    def test_prepared_check_replaces_only_the_attempt_without_reopening_storage(self):
        directory = self.ended("checks")
        line = ["a"]
        with descriptors(1), activity.progress(directory, "test", line=line) as show:
            self.assertEqual(activity.current(directory), [])
            line.append("b")
            with open(os.devnull), patch.object(os, "rename", side_effect=AssertionError), \
                    patch.object(os, "unlink", side_effect=AssertionError), \
                    patch.object(activity, "_lock", side_effect=AssertionError):
                show(child=22, attempt=1)
            self.assertEqual(activity.current(directory), [
                ("test", 10000, {"line": ["a"], "child": 22, "attempt": 1})])
            with patch.object(activity.time, "time", return_value=10001):
                show(child=33, line="changed")
            self.assertEqual(activity.current(directory), [
                ("test", 10001, {"line": ["a"], "child": 33})])
            show()
            self.assertEqual(activity.current(directory), [])
            show(child=44)
            self.assertEqual(activity.current(directory)[0].identity["child"], 44)
        with activity.progress(directory, "test") as next_check:
            next_check(child=55)
            show(child=66)    # the mapping address may have been reused
            self.assertEqual(activity.current(directory), [("test", 10000, {"child": 55})])
        self.assertEqual(activity.current(directory), [])

    def test_fork_during_attempt_encoding_never_writes_to_the_inherited_address(self):
        child = None

        class Items(list):
            def __iter__(self):
                nonlocal child
                child = os.fork()
                return super().__iter__()

        directory = self.ended("checks")
        with activity.progress(directory, "test") as show, patch.object(activity, "_copy") as copy:
            try:
                show(child=22, items=Items([1]))
                if child == 0:
                    os._exit(int(copy.called))
            finally:
                if child == 0:
                    os._exit(1)
            self.assertEqual(os.waitpid(child, 0), (child, 0))
            copy.assert_called_once()

    def test_preparation_and_updates_release_inputs_at_the_report_limit(self):
        discarded = []

        class Lines(list):
            def __iter__(self):
                discarded.append(weakref.ref(self))
                yield "x" * activity._LIMIT
                raise AssertionError("kept expanding an oversized report")

        directory = self.ended("checks")
        with activity.progress(directory, "test", line=Lines([1])) as show:
            self.assertIsNone(discarded[-1]())
            show(child=22)
            self.assertEqual(activity.current(directory), [])
        with activity.progress(directory, "test") as show:
            show(child=22)
            show(child=33, lines=Lines([1]))
            self.assertIsNone(discarded[-1]())
            self.assertEqual(activity.current(directory), [])
            show(child=44)
            self.assertEqual(activity.current(directory), [("test", 10000, {"child": 44})])
            with patch.object(json.JSONEncoder, "iterencode", side_effect=MemoryError):
                show(child=55)
                with activity.progress(directory, "test") as other:
                    other(child=66)
            self.assertEqual(activity.current(directory), [])

    def test_details_changing_during_encoding_do_not_interrupt_a_check(self):
        class Lines(list):
            def __iter__(self):
                details["finished"] = True
                return super().__iter__()

        directory = self.ended("checks")
        for prepare in (activity.scope, activity.progress):
            details = {"lines": Lines(["first"])}
            with prepare(directory, "test", details=details):
                self.assertEqual(activity.current(directory), [])
        with activity.progress(directory, "test") as show:
            show(child=22)
            details = {"lines": Lines(["first"])}
            show(child=33, details=details)
            self.assertEqual(activity.current(directory), [])
            with patch.object(json.JSONEncoder, "iterencode", side_effect=record.StopRequested), \
                    self.assertRaises(record.StopRequested):
                show(child=44)

    def test_consecutive_replacements_between_reads_still_show_a_complete_snapshot(self):
        directory = self.ended("checks")
        with activity.progress(directory, "test") as show:
            show(child=22, padding="a" * 10000)
            path, = directory.glob("*/*.progress.json")
            with path.open("rb", buffering=4096) as file:
                read, children = file.read, iter((33, 44))

                def overlap(size):
                    header = read(size)
                    if file.tell() == 4 and (child := next(children, None)):
                        show(child=child, padding=str(child) * 6000)
                    return header

                file.read = overlap
                with patch.object(config, "open_regular", return_value=file):
                    self.assertEqual(activity.current(directory)[0].identity["child"], 44)

    def test_failed_attempt_updates_leave_no_old_or_partial_report(self):
        directory = self.ended("checks")
        cycle = []
        cycle.append(cycle)
        with activity.progress(directory, "test") as show:
            for value in (object(), float("nan"), "x" * activity._LIMIT, cycle):
                show(child=22)
                self.assertEqual(len(activity.current(directory)), 1)
                show(child=value)
                self.assertEqual(activity.current(directory), [])

            copy = activity._copy

            def interrupted(write, address, data):
                if data == activity._CLEAR:
                    return copy(write, address, data)
                # The mixed JSON still parses but its child and end disagree.
                copy(write, address, data[:len(data) // 2])
                self.assertEqual(activity.current(directory), [])
                raise OSError

            show(child=22, padding="a" * 3000, end=22)
            with patch.object(activity, "_copy", interrupted):
                show(child=33, padding="b" * 3000, end=33)
            self.assertEqual(activity.current(directory), [])
            show(child=44)
            self.assertEqual(len(activity.current(directory)), 1)
            with patch.object(activity, "_copy", side_effect=OSError):
                show()
            self.assertEqual(activity.current(directory), [])

        with self.assertRaises(record.StopRequested), patch.object(os, "rename", side_effect=OSError):
            with activity.progress(directory, "test") as show:
                show(child=22)
                self.assertEqual(activity.current(directory), [])
                raise record.StopRequested

    def test_retained_lock_cannot_keep_a_finished_report_or_failed_attempt_visible(self):
        for action in ("scope", "progress", "clear", "replace"):
            directory = self.ended(action)
            publish = activity.scope if action == "scope" else activity.progress
            with (self.subTest(action=action), retained_lock(),
                  patch.object(os, "unlink", side_effect=PermissionError)):
                with publish(directory, "test") as show:
                    if show:
                        show(child=22)
                    report, = directory.glob("*/*.json")
                    backup = report.with_name("backup-" + report.name)
                    backup.hardlink_to(report)
                    raw = backup.read_bytes()
                    self.assertEqual(len(activity.current(directory)), 1)
                    if action in ("clear", "replace"):
                        with descriptors(1), patch.object(activity, "_copy", side_effect=OSError):
                            if action == "clear":
                                show()
                            else:
                                show(child=33)
                        self.assertEqual(activity.current(directory), [])
                self.assertEqual(activity.current(directory), [])
                self.assertEqual(backup.read_bytes(), raw)
                self.assertEqual((report.parent / "report").read_bytes(), b"")

    def test_cleanup_spares_a_directory_swapped_in_at_open_even_with_a_link_to_the_report(self):
        real_open = os.open

        def swap(name, flags, *args, **kw):
            if name == folder and flags & os.O_DIRECTORY:
                folder.rename(directory / "old")
                incoming.rename(folder)
            return real_open(name, flags, *args, **kw)

        for publish in (activity.scope, activity.progress):
            directory = self.ended(publish.__name__)
            incoming = directory / "incoming"
            incoming.mkdir()
            incoming.chmod(0o755)
            folder = None
            with patch.object(os, "open", swap), publish(directory, "test") as show:
                folder, = directory.glob("tmp-activity-*")
                report, = folder.iterdir()
                if show:
                    show(child=22)
                    (incoming / report.name).hardlink_to(report)
                else:
                    (incoming / report.name).write_text("unrelated")
                expected = (incoming / report.name).stat()
            self.assertTrue(os.path.samestat(report.stat(), expected))
            self.assertEqual(folder.stat().st_mode & 0o777, 0o755)
            self.assertEqual(os.listdir(folder), [report.name])

    def test_cleanup_spares_a_report_linked_back_into_a_rebuilt_directory(self):
        for publish in (activity.scope, activity.progress):
            with self.subTest(publish=publish.__name__):
                directory = self.ended(publish.__name__)
                with publish(directory, "test") as show:
                    if show:
                        show(child=22)
                    report, = directory.glob("tmp-activity-*/*.json")
                    saved = report.rename(directory / "saved")
                    report.parent.rmdir()
                    report.parent.mkdir()
                    report.hardlink_to(saved)
                self.assertTrue(report.samefile(saved))
                self.assertEqual(activity.current(directory), [])

    def test_failed_staging_removes_only_its_own_file_from_its_own_directory(self):
        others = {"report.json": "other", "report.progress.json": "other"}

        def fill(files):
            for name, text in files.items():
                (folder / name).write_text(text)

        def fail(*_):
            nonlocal folder
            folder, = directory.glob("tmp-activity-*")
            if case == "swapped":
                folder.rename(directory / "old")
                folder.mkdir(mode=0o700)
            fill(expected)
            raise stop or OSError

        for case, expected in (("clean", {}), ("others", others),
                               ("swapped", {"report": "pending", **others})):
            for publish in (activity.scope, activity.progress):
                for stop in (None, record.StopRequested()):
                    with self.subTest(case=case, publish=publish.__name__, stop=stop):
                        directory = self.ended(f"{case}-{publish.__name__}-{bool(stop)}")
                        folder = None
                        with (self.assertRaises(record.StopRequested) if stop else nullcontext(),
                              patch.object(activity, "_lock", fail), publish(directory, "test")):
                            pass
                        self.assertEqual({p.name: p.read_text() for p in
                                          directory.glob("tmp-activity-*/*")}, expected)
                        self.assertEqual(folder.exists(), bool(expected))

    def test_stop_in_failed_staging_survives_a_close_error_and_hides_no_other_report(self):
        path_open, unlink = Path.open, os.unlink

        def close_error(path, *args, **kw):
            file = path_open(path, *args, **kw)
            if path.name == "report":
                close = file.close

                def fail():
                    close()
                    raise OSError

                file.close = fail
            return file

        def fail(*_):
            folder, = directory.glob("tmp-activity-*")
            other = held.enter_context((folder / "report.json").open("w"))
            fcntl.flock(other, fcntl.LOCK_EX)
            json.dump(["other", 1, {}], other)
            other.flush()
            raise OSError

        def stop(*args, **kw):
            unlink(*args, **kw)
            raise record.StopRequested

        for publish in (activity.scope, activity.progress):
            directory = self.ended(publish.__name__)
            with self.subTest(publish=publish.__name__), ExitStack() as held:
                with (self.assertRaises(record.StopRequested), patch.object(Path, "open", close_error),
                      patch.object(activity, "_lock", fail), patch.object(os, "unlink", stop),
                      publish(directory, "test")):
                    self.fail("the command ran despite the stop")
                self.assertEqual(activity.current(directory), [("other", 1, {})])
            # Alone, the close error is a failed write: nothing is published over a restored report.
            directory, ran = self.ended(f"{publish.__name__}-alone"), False
            with (patch.object(Path, "open", close_error),
                  patch.object(os, "rename", side_effect=AssertionError), publish(directory, "test")):
                ran = True
                self.assertFalse(gc.scratch_lives(directory))
            self.assertTrue(ran)

    def test_staging_stopped_or_failed_after_its_mapping_leaves_nothing(self):
        rename = os.rename

        def stop_after_rename(*args, **kw):
            rename(*args, **kw)
            raise record.StopRequested

        directory = self.ended("checks")
        for publish in (activity.scope, activity.progress):
            with self.subTest(publish=publish.__name__):
                with (patch.object(os, "rename", stop_after_rename),
                      self.assertRaises(record.StopRequested), publish(directory, "test")):
                    pass
                self.assertFalse(gc.scratch_lives(directory))
        # The second encoding is the staged report's, with its mapping in place.
        encode = activity._encode
        with (patch.object(activity, "_encode", side_effect=[encode(("test", 1, {})), OSError]),
              descriptors(1), activity.scope(directory, "test"), open(os.devnull)):
            self.assertFalse(gc.scratch_lives(directory))

    def test_failed_mapping_keeps_the_directory_pinned_through_rmdir_on_the_last_descriptor(self):
        directory = self.ended("checks")
        rmdir = os.rmdir

        def remove(name, *, dir_fd):
            # Closing the last handle would let a restore reuse this inode number.
            self.assertTrue(os.path.samestat(os.fstat(dir_fd), os.lstat(name, dir_fd=dir_fd)))
            rmdir(name, dir_fd=dir_fd)

        for publish in (activity.scope, activity.progress):
            with (self.subTest(publish=publish.__name__), patch.object(activity, "_map", side_effect=OSError),
                  patch.object(os, "rmdir", wraps=remove) as removed, descriptors(1), publish(directory, "test")):
                removed.assert_called_once()
            self.assertFalse(any(directory.glob("tmp-activity-*")))

    def test_cleanup_spares_restores_before_and_after_claiming_each_name(self):
        move = retention.rename_noreplace

        def claim(fd, source, target):
            nonlocal public
            name = Path(source).name
            if public is not None or bool(activity.REPORT.fullmatch(name)) != folder:
                return move(fd, source, target)
            parent = directory if folder else next(directory.glob("tmp-activity-*"))
            public = parent / name
            if when != "after":
                public.rename(directory / "old")
                incoming.rename(public)
            move(fd, source, target)
            if when == "stop":
                raise record.StopRequested
            if when == "after":
                incoming.rename(public)

        for publish, failed, folder, when in product((activity.scope, activity.progress), (False, True),
                                                     (False, True), ("before", "after", "stop")):
            case = f"{publish.__name__}-{failed}-{folder}-{when}"
            with self.subTest(case=case):
                directory = self.ended(case)
                public, incoming = None, directory / "incoming"
                if folder:
                    incoming.mkdir()
                else:
                    incoming.write_text("pending")
                expected = incoming.stat()
                lock = patch.object(activity, "_lock", side_effect=OSError) if failed else nullcontext()
                stop = self.assertRaises(record.StopRequested) if when == "stop" else nullcontext()
                with (stop, lock, patch.object(retention, "rename_noreplace", claim),
                      publish(directory, "test")):
                    pass
                self.assertTrue(os.path.samestat(public.stat(), expected))

    def test_cleanup_without_rename_noreplace(self):
        replace = os.replace

        def restore(source, target, **kw):
            if Path(source).name == folder.name:
                folder.rename(directory / "old")
                incoming.rename(folder)
            replace(source, target, **kw)

        # ENOSYS is also what a libc without renameat2 gives.
        for code in (errno.ENOSYS, errno.EINVAL):
            error = OSError(code, "unsupported")
            with self.subTest(error=error), patch.object(retention, "rename_noreplace", side_effect=error):
                directory = self.ended(errno.errorcode[code])
                for publish in (activity.scope, activity.progress):
                    with publish(directory, "test"):
                        folder, = directory.glob("tmp-activity-*")
                        folder.chmod(0o300)
                    self.assertFalse(any(directory.glob("tmp-activity-*")))
                incoming = directory / "incoming"
                incoming.mkdir()
                (incoming / "saved").write_text("other")
                with patch.object(os, "replace", restore), activity.scope(directory, "test"):
                    folder, = directory.glob("tmp-activity-*")
                self.assertEqual((folder / "saved").read_text(), "other")
                with activity.scope(directory, "test"):
                    report, = directory.glob("tmp-activity-*/*.json")
                    saved = report.with_name("saved")
                    saved.write_text("other")
                self.assertEqual(list(saved.parent.iterdir()), [saved])

    def test_cleanup_removes_only_the_published_name_and_rechecks_before_rmdir(self):
        directory = self.ended("checks")
        chmod = os.chmod
        with patch.object(os, "chmod", side_effect=AssertionError), activity.scope(directory, "test"):
            folder, = directory.glob("tmp-activity-*")
            for name in ("report", "report.progress.json"):
                (folder / name).write_text("other")
            chmod(folder, 0o2700)
        self.assertEqual(sorted(os.listdir(folder)), ["report", "report.progress.json"])

        directory = self.ended("moved")
        unlink = os.unlink

        def move_after_unlink(name, **kw):
            # The mapping still pins the original inodes at unlink.
            self.assertEqual(activity._read(folder / name), ("test", 10000, {}))
            unlink(name, **kw)
            folder.rename(directory / "old")
            folder.mkdir()

        with patch.object(os, "unlink", move_after_unlink), activity.scope(directory, "test"):
            folder, = directory.glob("tmp-activity-*")
        self.assertEqual(os.listdir(directory / "old"), [])
        self.assertTrue(folder.is_dir())

    def test_fork_during_unlink_leaves_the_childs_mapping_alone(self):
        directory = self.ended("checks")
        child, unlink = None, os.unlink
        held = ExitStack()

        def fork(name, **kw):
            nonlocal child
            child = os.fork()
            if not child:
                held.enter_context(activity.scope(directory, "child"))
                return
            unlink(name, **kw)

        try:
            with patch.object(os, "unlink", fork), activity.scope(directory, "parent"):
                self.assertTrue(activity.current(directory))
            if child == 0:
                self.assertIn("child", [w.kind for w in activity.current(directory)])
                held.close()
                os._exit(0)
        finally:
            if child == 0:
                os._exit(1)
        self.assertEqual(os.waitpid(child, 0), (child, 0))

    def test_exit_waits_for_a_failed_clear_to_retire_the_previous_wait(self):
        directory = self.ended("checks")
        opening, proceed = threading.Event(), threading.Event()
        real_open = os.open

        def slow_open(*args, **kw):
            opening.set()
            proceed.wait(0.1)
            return real_open(*args, **kw)

        with activity.progress(directory, "worker") as show:
            show(waiting=123)
            with patch.object(activity, "_copy", side_effect=OSError), patch.object(os, "open", slow_open):
                thread = threading.Thread(target=show)
                thread.start()
                self.assertTrue(opening.wait(10))
                show()
        try:
            self.assertEqual(activity.current(directory), [])
        finally:
            proceed.set()
            thread.join()

    def test_shutdown_inside_a_failed_clear_leaves_cleanup_to_the_clearing_thread(self):
        directory = self.ended("checks")
        unlink = os.unlink

        def shutdown(name, **kw):
            signal.alarm(5)
            try:
                reports.close()
            finally:
                signal.alarm(0)
            folder, = directory.glob("tmp-activity-*")
            self.assertEqual(activity._read(folder / name), ("worker", 10000, {"waiting": 123}))
            unlink(name, **kw)

        old = signal.signal(signal.SIGALRM, lambda *_: self.fail("shutdown waited on itself"))
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        with ExitStack() as reports:
            show = reports.enter_context(activity.progress(directory, "worker"))
            show(waiting=123)
            with patch.object(activity, "_copy", side_effect=OSError), patch.object(os, "unlink", shutdown):
                show()
        self.assertFalse(any(directory.glob("tmp-activity-*")))

    def test_failed_clear_retires_once_even_when_unlink_stops(self):
        directory = self.ended("checks")
        close = os.close

        def close_error(fd):
            close(fd)
            raise OSError

        def stop(*args, **kw):
            with patch.object(activity, "_copy", side_effect=AssertionError):
                show(child=33)
            raise record.StopRequested

        with activity.progress(directory, "test") as show:
            show(child=22)
            report, = directory.glob("*/*.progress.json")
            with (patch.object(activity, "_copy", side_effect=OSError),
                  patch.object(os, "unlink", stop), patch.object(os, "mknod", side_effect=PermissionError),
                  patch.object(os, "close", close_error),
                  self.assertRaises(record.StopRequested)):
                show()
            self.assertEqual(activity.current(directory), [])
            report.unlink()
            report.write_text("unrelated")
        self.assertEqual(report.read_text(), "unrelated")

    def test_truncated_progress_replaced_before_exit(self):
        directory = self.ended("checks")
        with retained_lock(), activity.progress(directory, "test", clear_on_error=False) as show:
            show(child=22)
            report, = directory.glob("*/*.progress.json")
            raw = report.read_bytes()
            with patch.object(activity, "_copy", side_effect=OSError):
                show(child=33)
            self.assertEqual(activity.current(directory), [("test", 10000, {"child": 22})])
            with report.open("wb") as restore, descriptors(1):
                show()
                restore.write(raw)
            show(child=44)
            self.assertEqual(activity.current(directory), [])
            activity.clear_report(report.parent)
            report.parent.mkdir()
            report.write_text("unrelated")
        self.assertEqual(report.read_text(), "unrelated")

    def test_overlapping_scopes_and_a_writer_that_dies_without_cleanup(self):
        directory = self.ended("checks")
        with ExitStack() as parent:
            with patch.object(host, "proc_stat", return_value=None):
                parent.enter_context(activity.scope(directory, "test", piece="first"))
            self.assertTrue(gc.scratch_lives(directory))
            child = os.fork()
            if not child:
                try:
                    with activity.scope(directory, "test", piece="second"):
                        parent.close()    # the child's lock can reuse the parent's mapping address
                        pieces = sorted(work.identity["piece"] for work in activity.current(directory))
                        os._exit(0 if pieces == ["first", "second"] else 1)
                finally:
                    os._exit(1)
            self.assertEqual(os.waitpid(child, 0), (child, 0))
            self.assertEqual(activity.current(directory), [("test", 10000, {"piece": "first"})])
            stale, = gc.left_scratch()
            folder = Path(stale["path"])
            folder.chmod(0o500)
            gc.clear_scratch(folder)
            self.assertFalse(folder.exists())
            self.assertEqual(activity.current(directory), [("test", 10000, {"piece": "first"})])
        self.assertEqual(activity.current(directory), [])
        self.assertFalse(any(activity.report_folder(p.name) for p in directory.iterdir()))

    def test_interrupted_creation_and_failed_removal_leave_collectible_reports(self):
        directory = self.ended("checks")
        with activity.scope(directory, "health"):
            before = set(directory.iterdir())
            for operation in ("_lock", "unlink", "rmdir", "denied"):
                child = os.fork()
                if not child:
                    try:
                        def die(*_args, **_kw):
                            os._exit(0)

                        if operation == "denied":
                            stop = patch.object(os, "rmdir", side_effect=PermissionError)
                        else:
                            stop = patch.object(activity if operation == "_lock" else os, operation, die)
                        with stop, activity.progress(directory, "landing") as show:
                            show(child=22)
                        os._exit(0 if operation == "denied" else 1)
                    finally:
                        os._exit(1)
                self.assertEqual(os.waitpid(child, 0), (child, 0))
                stale, = gc.left_scratch()
                gc.clear_scratch(Path(stale["path"]))
                self.assertEqual(set(directory.iterdir()), before)
                self.assertEqual([w.kind for w in activity.current(directory)], ["health"])

    def test_orphaned_locked_activity_stops_showing_when_its_writer_is_gone_or_replaced(self):
        directory = self.ended("checks")
        # A preparation-time fork keeps flock held after the writer exits without cleanup.
        for report in (activity.scope, activity.progress):
            hold_r, hold_w = os.pipe()
            done_r, done_w = os.pipe()
            writer = os.fork()
            if not writer:
                try:
                    lock = activity._lock

                    def during_prep(*args, **kw):
                        result = lock(*args, **kw)
                        if not os.fork():
                            os.close(hold_w)
                            os.close(done_r)
                            os.read(hold_r, 1)
                            os._exit(0)
                        return result

                    with patch.object(activity, "_lock", during_prep), \
                            report(directory, "test", piece=report.__name__) as show:
                        if show:
                            show(child=22)
                        assert activity.current(directory)
                        os._exit(0)
                finally:
                    os._exit(2)
            os.close(hold_r)
            os.close(done_w)
            try:
                self.assertEqual(os.waitpid(writer, 0), (writer, 0))
                report_file, = directory.glob("tmp-activity-*/*.json")
                with report_file.open("rb") as fh, self.assertRaises(BlockingIOError):
                    fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
                self.assertEqual(activity.current(directory), [])
            finally:
                os.close(hold_w)
                os.read(done_r, 1)
                os.close(done_r)
            activity.clear_report(report_file.parent)
            self.assertEqual(activity.current(directory), [])

        # A replaced writer (reused PID with different ticks) is rejected even on the last FD,
        # and a report whose PID disagrees with its folder is rejected while 3-field reports match.
        pid = os.getpid()
        ticks = host.proc_stat(pid).start
        page = activity.mmap.PAGESIZE
        replaced = directory / f"tmp-activity-{pid}-{ticks + 1}-{'0' * 16}"
        replaced.mkdir()
        with (replaced / "report.json").open("w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            json.dump(["health", 1, {}, pid, page], fh)
            fh.flush()
            with descriptors(1):
                self.assertEqual(activity.current(directory), [])
        activity.clear_report(replaced)

        mismatch = directory / f"tmp-activity-{pid}-{ticks}-{'1' * 16}"
        mismatch.mkdir()
        with (mismatch / "report.json").open("w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            json.dump(["health", 1, {}, 1 if pid != 1 else 2, page], fh)
            fh.flush()
            self.assertEqual(activity.current(directory), [])
            fh.seek(0)
            fh.truncate()
            json.dump(["health", 1, {}], fh)
            fh.flush()
            self.assertEqual(activity.current(directory), [("health", 1, {})])
        activity.clear_report(mismatch)

        # Older shared-folder 5-field reports stay visible while their writer lives, not after.
        legacy = directory / ".activity"
        legacy.mkdir()
        (legacy / "report").touch()
        with (legacy / "live.json").open("w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            json.dump(["health", 1, {"v": 1}, pid, page], fh)
            fh.flush()
            self.assertEqual(activity.current(directory), [("health", 1, {"v": 1})])
            with patch.object(host, "alive", return_value=False):
                self.assertEqual(activity.current(directory), [])
        (legacy / "live.json").unlink()
        (legacy / "report").unlink()
        legacy.rmdir()

        # Live writers remain visible with /proc/<pid>/map_files masked and on a bind-mounted run.
        # Put this case on /dev/shm so flock survives descriptor close even in an overlay checkout.
        reader = (
            "import json, sys; from agentkit import activity; "
            "print(json.dumps([sorted(w.kind for w in activity.current(p)) for p in sys.argv[1:]]))"
        )
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)}
        with tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
            locked_run, alias = Path(tmp) / "run", Path(tmp) / "bind-run"
            locked_run.mkdir()
            alias.mkdir()
            with activity.scope(locked_run, "health"), activity.progress(locked_run, "landing") as show:
                show(child=22)
                result = subprocess.run(
                    ["bwrap", "--unshare-user", "--ro-bind", "/", "/",
                     "--ro-bind", str(locked_run), str(alias),
                     "--tmpfs", f"/proc/{pid}/map_files",
                     "--", sys.executable, "-c", reader, str(locked_run), str(alias)],
                    env=env, capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertEqual(json.loads(result.stdout), [["health", "landing"]] * 2)

    def test_broken_activity_neither_blocks_nor_changes_the_command_or_a_stop(self):
        self.stack.enter_context(patch.object(watch.history, "_write", return_value=None))
        directory = config.RUNS / "gone"
        sha = "a" * 40
        checked = directory, None, "health", sha
        self.assertEqual(watch.health_command(self.root, sha, "true", checked), (True, ""))
        self.assertFalse(directory.exists())
        directory.mkdir()
        with patch.object(activity.os, "rename", side_effect=PermissionError):
            self.assertEqual(watch.health_command(self.root, sha, "echo down; exit 1", checked),
                             (False, "down"))
        with self.assertRaises(record.StopRequested):
            with activity.scope(directory, "test", piece=1):
                raise record.StopRequested
        folder = directory / ".activity"
        folder.mkdir()
        os.mkfifo(folder / "pipe.json")
        with (folder / "partial.json").open("w") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            for data in ('["health",', '[]', '["health",true,{}]', '["health",1,[]]',
                         '["health",1,{"elapsed":NaN}]', '["health",1,{"elapsed":Infinity}]',
                         '["health",1,{"elapsed":[-Infinity]}]', '["health",1,{"elapsed":1e500}]'):
                file.seek(0)
                file.truncate()
                file.write(data)
                file.flush()
                self.assertEqual(activity.current(directory), [])

    def test_overlay_probe_stays_visible_to_a_fresh_reader_until_end_or_death(self):
        script = r"""
from contextlib import ExitStack
import fcntl, json, mmap, os, subprocess, sys, tempfile
from pathlib import Path
from unittest.mock import patch
from agentkit import activity

def fresh(paths):
    code = (
        "import json, sys; from agentkit import activity; "
        "print(json.dumps([[list(w) for w in activity.current(p)] for p in sys.argv[1:]]))"
    )
    out = subprocess.check_output([sys.executable, "-c", code, *map(str, paths)], text=True)
    return json.loads(out)

with tempfile.TemporaryDirectory(dir=sys.argv[1]) as name:
    root = Path(name)
    d = root / "storage"
    d.mkdir()
    link = root / "runs"
    link.symlink_to(d, target_is_directory=True)
    fds_before = len(os.listdir("/proc/self/fd"))
    with activity.scope(link, "health", merge_sha="a" * 40):
        assert len(os.listdir("/proc/self/fd")) == fds_before
        reports = list(d.glob("*/*.json"))
        assert len(reports) == 1
        with reports[0].open("rb") as fh:
            fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)  # overlay drops flock on close
        seen = fresh((d, link))
        assert len(seen[0]) == 1 and seen[0] == seen[1]
        assert seen[0][0][0] == "health" and seen[0][0][2] == {"merge_sha": "a" * 40}
        # Copying a live report or naming a live PID without this exact mapping must not light up.
        copy = reports[0].with_name("copy.json")
        copy.write_bytes(reports[0].read_bytes())
        stale = reports[0].with_name("stale.json")
        stale.write_text(json.dumps(["health", 1, {}, os.getpid(), mmap.PAGESIZE]))
        assert fresh((d, link)) == seen
        copy.unlink()
        stale.unlink()
    assert fresh((d, link)) == [[], []]

    # A store through a mapping truncated out from under the writer can raise SIGBUS.
    with activity.progress(d, "test") as show:
        show(child=22)
        next(d.glob("*/*.json")).write_bytes(b"")
        show(child=33)
        assert activity.current(d) == []

    # Failed cleanup leaves the file on disk; even a read-only mmap in the same process stays dark.
    with patch.object(activity.os, "unlink", side_effect=PermissionError):
        with activity.scope(link, "health", merge_sha="b" * 40):
            leftover = next(d.glob("*/*.json"))
            assert len(fresh((d, link))[0]) == 1
    assert leftover.exists()
    assert fresh((d, link)) == [[], []]
    with leftover.open("rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ):
        assert fresh((d, link)) == [[], []]
    with activity.scope(link, "deployed", merge_sha="c" * 40):
        seen = fresh((d, link))
        assert [[w[0] for w in side] for side in seen] == [["deployed"], ["deployed"]]
    assert fresh((d, link)) == [[], []]

    # Concurrent scopes across a fork survive child death without cleanup, then clear on exit.
    with ExitStack() as parent:
        parent.enter_context(activity.scope(link, "health", piece="first"))
        child = os.fork()
        if not child:
            try:
                with activity.scope(d, "deployed", piece="second"):
                    parent.close()
                    seen = [sorted(w.identity["piece"] for w in activity.current(p)) for p in (d, link)]
                    os._exit(0 if seen == [["first", "second"], ["first", "second"]] else 1)
            finally:
                os._exit(1)
        assert os.waitpid(child, 0) == (child, 0)
        seen = fresh((d, link))
        assert [[w[2]["piece"] for w in side] for side in seen] == [["first"], ["first"]]
    assert fresh((d, link)) == [[], []]

    with ExitStack() as parent:
        show = parent.enter_context(activity.progress(link, "test"))
        assert fresh((d, link)) == [[], []]
        show(child=22)
        child = os.fork()
        if not child:
            try:
                with activity.progress(d, "test") as own:
                    own(child=33)
                    show(child=44)
                    parent.close()
                    seen = sorted(w.identity["child"] for w in activity.current(d))
                    os._exit(0 if seen == [22, 33] else 1)
            finally:
                os._exit(1)
        assert os.waitpid(child, 0) == (child, 0)
        assert [[w[2] for w in side] for side in fresh((d, link))] == [[{"child": 22}]] * 2
        show()
        assert fresh((d, link)) == [[], []]
        show(child=55)
    assert fresh((d, link)) == [[], []]
"""
        overlay = self.root / "overlay"
        overlay.mkdir()
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)}
        result = subprocess.run(
            ["bwrap", "--unshare-user", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
             "--overlay-src", "/dev/shm", "--tmp-overlay", str(overlay),
             "--", sys.executable, "-c", script, str(overlay)],
            env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)

    def test_unlocked_activity_requires_an_exact_live_mapping_and_ignores_damage(self):
        storage = self.ended("checks")
        link = self.root / "runs-link"
        link.symlink_to(storage, target_is_directory=True)
        real_readlink = os.readlink
        reads = []

        def track_readlink(path):
            reads.append(str(path))
            return real_readlink(path)

        with patch.object(activity.fcntl, "flock", return_value=None), \
                patch.object(activity.os, "readlink", side_effect=track_readlink):
            with activity.scope(link, "health", merge_sha="a" * 40):
                for target in (storage, link):
                    self.assertEqual(activity.current(target), [("health", 10000, {"merge_sha": "a" * 40})])
                self.assertEqual(len(reads), 4)
                self.assertEqual(sum(p.startswith(f"/proc/{os.getpid()}/map_files/") for p in reads), 2)
                self.assertEqual(sum(p.startswith("/proc/self/fd/") for p in reads), 2)
                # Replacing the file on disk invalidates the old mapping (kernel marks it deleted).
                report = next(storage.glob("*/*.json"))
                raw = report.read_bytes()
                report.unlink()
                report.write_bytes(raw)
                self.assertEqual(activity.current(storage), [])
                self.assertEqual(activity.current(link), [])
            self.assertEqual(report.read_bytes(), raw)
            folder = storage / ".activity"
            folder.mkdir()
            unreadable = folder / "unreadable.json"
            unreadable.write_text('["health",1,{},1,4096]')
            unreadable.chmod(0o000)
            self.addCleanup(lambda: unreadable.exists() and unreadable.chmod(0o600))
            (folder / "sym.json").symlink_to(storage / "run.json")
            (folder / "huge.json").write_bytes(b" " * (activity._LIMIT + 1))
            for idx, payload in enumerate((
                '["health",1,{}]',
                '["health",1,{},true,4096]',
                '["health",1,{},123,true]',
                '["health",1,{},0,4096]',
                '["health",1,{},-1,4096]',
                '["health",1,{},123,0]',
                '["health",1,{},123,-4096]',
                '["health",1,{},"../self","0-1000"]',
                '["health",1,{},123,1.5]',
                '["health",1,{},123]',
                '["health",1,{},123,4096,8192]',
                f'["health",1,{{}},{os.getpid()},{1 << 64}]',
                '{"kind":"health"}',
            )):
                (folder / f"bad-{idx}.json").write_text(payload)
            self.assertEqual(activity.current(storage), [])
            self.assertEqual(activity.current(link), [])
        # A locked 3-element report still reads when flock is held, and disappears once unlocked.
        legacy = storage / ".activity" / "legacy.json"
        with legacy.open("w") as fh:
            fh.write('["health",1,{"v":1}]')
            fh.flush()
            fcntl.flock(fh, fcntl.LOCK_EX)
            self.assertEqual(activity.current(storage), [("health", 1, {"v": 1})])
            # Impossible 5-field metadata is rejected even while exclusively locked.
            page = activity.mmap.PAGESIZE
            for pid, addr in ((os.getpid(), page + 1), (2 ** 64, page),
                              (activity._MAX_PID + 1, page), (os.getpid(), (1 << 64) - page)):
                fh.seek(0)
                fh.truncate()
                json.dump(["health", 1, {"v": 1}, pid, addr], fh)
                fh.flush()
                self.assertEqual(activity.current(storage), [])
        self.assertEqual(activity.current(storage), [])

    def test_squares_fill_the_stages_reached_and_count_what_does_not_fit(self):
        tasks = [(0, "moving"), (1, "waiting"), (2, "moving")]
        with patch.object(terminal, "colour_depth", return_value=0):
            self.assertEqual(menu.squares(tasks, 40), "■□□  ■■□  ■■■")
            self.assertEqual(menu.squares(tasks * 4, 21), "■□□  ■■□  ■■■  +9")
            # the count takes the cells its digits need, no more and no fewer
            self.assertEqual(menu.squares(tasks[:2], 7), "■□□  +1")
            self.assertEqual(menu.squares(tasks[:1] * 103, 8), "+103")
        with patch.dict(os.environ, {"LANG": "C", "LC_ALL": ""}), \
                patch.object(terminal, "colour_depth", return_value=0):
            self.assertEqual(menu.squares(tasks, 40), "#--  ##-  ###")
        with patch.object(terminal, "colour_depth", return_value=24):
            drawn = menu.squares(tasks, 40)
            working, dim = terminal.styled("■", "working"), terminal.styled("□", "dim")
            self.assertTrue(drawn.startswith(working + terminal.styled("□□", "dim")), drawn)
            self.assertIn(terminal.styled("■■", "dim") + dim, drawn)
            self.assertTrue(drawn.endswith(terminal.styled("■■■", "working")), drawn)

    def test_the_line_names_who_builds_and_reviews_and_never_a_task(self):
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {"reviewers": ["fable"]})
        records = [run("g1-parser-rewrite", state="running", step="executor"),
                   run("g2-schema-switch", state="running", step="reviewer")]
        info = menu.v5o_seat_info(self.cfg, 1, {"name": SEAT, "created": NOW}, records, {},
                                  None, NOW)
        info["word"] = "working"
        with patch.object(terminal, "colour_depth", return_value=0):
            self.assertEqual(menu.detail(info, 100), [])
            line = menu.crew(info, room=100)
        self.assertEqual(line, "build: 6 Astra xhigh   review: Fable 5.1 xhigh")
        # a model in two roles is named under each; two roles holding the same are one
        info["crew"] = (["opus", "astra"], ["fable", "opus"])
        with patch.object(terminal, "colour_depth", return_value=0):
            self.assertEqual(menu.crew(info, room=100), "build: opus, astra   review: fable, opus")
            self.assertEqual(menu.crew({"crew": (["opus", "astra"], ["astra", "opus"])}),
                             "build and review: opus, astra")
        # the names are the colour of the row's orchestrator, their roles with them
        with patch.object(terminal, "colour_depth", return_value=24):
            self.assertEqual(menu.crew({"crew": (["astra"], ["fable"])}),
                             terminal.styled("build: astra   review: fable", "muted"))
        # a narrow line cuts the crew
        info["crew"] = (["astra", "opus"], ["fable", "spark"])
        with patch.object(terminal, "colour_depth", return_value=0):
            self.assertEqual(menu.crew(info, room=33), "build: astra, opus   review:…")
            # and a phone's longest name leaves the lists nine cells of its lines at the top
            self.assertEqual(menu.crew_lines(info, {"names": 7, "left": 33}, 40)[0],
                             "  acme-api             build   astra  +1")
            # which name models whole and count the rest, but for a first that has no room
            crew = "opus", "astra", "fable"
            self.assertEqual([menu.listed(crew, room) for room in (18, 17, 10, 9, 8, 5)], [
                "opus, astra, fable", "opus, astra  +1", "opus  +2", "opus  +2", "opus  +2",
                "…  +2"])

    def test_an_orchestrator_building_alone_is_no_builder_on_the_line(self):
        """The owner's word of 21 Oct 2026: with no executor marked, no `build` names the
        seat's own model, so the line differs from one whose executor is that same model."""
        records = [run("g1-parser", state="running", step="reviewer")]
        lines = {}
        for workers in ([], ["astra"]):
            config.save_session(self.cfg, SEAT, "astra", workers, {"reviewers": ["fable"]})
            info = menu.v5o_seat_info(self.cfg, 1, {"name": SEAT, "created": NOW}, records, {},
                                      None, NOW)
            info["word"] = "working"
            with patch.object(terminal, "colour_depth", return_value=0):
                lines[bool(workers)] = menu.crew(info, room=80)
        self.assertEqual(lines, {
            False: "review: Fable 5.1 xhigh",
            True: "build: 6 Astra xhigh   review: Fable 5.1 xhigh"})

    def test_queued_review_and_task_share_one_projection_across_bar_and_status(self):
        pr = "https://github.com/acme/widget/pull/12"
        owner = record.process_owner()
        with patch.object(host, "frozen_cgroup", return_value=None):
            # Queued -> active for both a task run and a PR review, even with an alive launcher.
            for kind, extra, stage in (("task", {}, 0), ("review", {"review_pr": pr}, 1)):
                queued = run(f"20261229-0900-{kind}", state="queued", queued_at=NOW - 90,
                             slot_waiting=True, slot_wait_reason="waiting for a slot", **owner,
                             **extra)
                active = run(f"20261229-0900-{kind}", state="running",
                             **({} if kind == "review" else {"step": "executor"}), **owner, **extra)
                with self.subTest(kind=kind):
                    self.assertEqual(menu.own_tasks([queued], NOW), [(stage, "waiting")])
                    self.assertEqual(menu.own_tasks([active], NOW), [(stage, "moving")])
                    with patch.object(terminal, "colour_depth", return_value=24):
                        qrow = status.status_rows([queued], 100)[1][0][0]
                        arow = status.status_rows([active], 100)[1][0][0]
                    self.assertIn(terminal.styled("○ waiting", "waiting"), qrow)
                    self.assertNotIn("working", terminal.plain(qrow))
                    self.assertIn("● working", terminal.plain(arow))
            # A real fixer stays at build; review-waiting states resolve to review.
            for extra, stage in (
                ({"review_pr": pr, "step": "executor"}, 0),
                ({"review_pr": pr, "step": "fixer"}, 0),
                ({"review_pr": pr, "own_pr": True, "own_pr_wait": "deadbeef"}, 0),
                ({"review_pr": pr, "own_pr": True, "own_pr_wait": "deadbeef", "step": "reviewer"}, 0),
                ({"review_pr": pr, "own_pr": True, "reviewers": []}, 0),
                ({"step": "executor", "review_pending": {"round": 1, "record": False}}, 0),
                ({"review_pending": {"round": 1, "summary": "done"}}, 1),
                ({"step": "done-when", "review_pending": {"round": 1, "parked": True}}, 1),
                ({"state": "exhausted", "error": "reviewer astra died on API/transport errors"}, 1),
                ({"step": ["bad"], "review_pending": "bad"}, 0),
            ):
                with self.subTest(extra=extra):
                    rec = run("stage", **{"state": "queued", **extra})
                    self.assertEqual(menu.own_tasks([rec], NOW), [(stage, "waiting")])
            # A resumed run rechecking done-when keeps its build stage even while parked stays set.
            recheck = run("recheck", state="running", step="done-when",
                          review_pending={"round": 1, "summary": "built", "parked": True}, **owner)
            self.assertEqual(menu.own_tasks([recheck], NOW), [(0, "moving")])

    def test_status_reads_the_live_probe_once_even_when_it_ends_mid_draw(self):
        sha = "a" * 40
        with patch.object(watch, "start_live_probe"):
            directory = self.ended("merge", SEAT, merged=True, merge_sha=sha, repo=str(self.root),
                                   health={"command": "true"}, started_at=8800, finished_at=9700)
        project = menu.task_projection

        def finish(*args, **kw):
            task = project(*args, **kw)
            probe.close()
            return task

        def draw(args, word, note):
            with patch.object(menu, "task_projection", side_effect=finish) as read, \
                    patch.object(terminal, "content_width", return_value=100), \
                    redirect_stdout(io.StringIO()) as out:
                self.assertEqual(status.cmd_status(args), 0)
            self.assertEqual(read.call_count, 1)
            self.assertEqual(read.call_args.kwargs["run_dir"], directory)
            lines = [terminal.plain(line) for line in out.getvalue().splitlines()]
            row = next(line for line in lines if line.startswith("merge "))
            self.assertIn(word, row)
            self.assertEqual("\n".join(lines).count(note), 1, lines)
            if "--plain" in args:
                self.assertIn(f"{word} PASS", row)
                self.assertIn(f"merged {note}", row)
            else:
                self.assertTrue(row.endswith(" 15m"), row)

        for kind, what in (("health", "health"), ("deployed", "deployment")):
            with record.record(directory) as state:
                state["deployed"] = "true" if kind == "deployed" else None
            for args in ([], [directory.name], ["--why"], ["--plain"]):
                with self.subTest(kind=kind, args=args), ExitStack() as probe:
                    with patch("time.time", return_value=9880):
                        probe.enter_context(watch._probe_scope((directory, None, kind, sha), sha, state))
                    draw(args, "working", f"checking {what} 2m")
                    draw(args, "waiting", f"waiting for {what} 5m")

    def test_status_keeps_terminal_merges_and_handbacks_beside_a_live_wait(self):
        self.stack.enter_context(patch.object(watch, "start_live_probe"))
        self.stack.enter_context(patch.object(terminal, "content_width", return_value=100))
        fields = dict(merged=True, repo=str(self.root), health={"command": "true"}, merge_sha="a" * 40)
        self.ended("live", live_at=9995, **fields)
        self.ended("expired", finished_at=9999 - watch.AFTER_MERGE_WINDOW, **fields)
        self.ended("stopped", state="stopped", **fields)
        self.ended("damaged", **{**fields, "health": ["bad"]})
        directory = self.ended("pending", SEAT, handback_pending=True, handback_wait_reason="no pane",
                               **fields)
        with patch.object(activity, "current", wraps=activity.current) as reads, \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status(["--why"]), 0)
        reads.assert_called_once_with(directory)
        lines = [terminal.plain(line) for line in out.getvalue().splitlines()]
        for name in ("live", "expired", "stopped", "damaged"):
            self.assertIn("✓ done", next(line for line in lines if line.startswith(name + " ")))
        self.assertIn("hand-back waiting: no pane", lines)
        self.assertEqual(lines.count("waiting for health <1m"), 1)
        with patch.dict(os.environ, {config.SESSION_ENV: SEAT}), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status([]), 0)
        text = terminal.plain(out.getvalue())
        self.assertIn("needs you", text)
        self.assertIn("its ending waits for you: ak run status pending", text)
        self.assertIn("waiting for health <1m", text)

    def test_status_why_json_and_precedence_preserve_existing_contracts(self):
        config.save_session(self.cfg, SEAT, "opus", ["astra"])
        pr = "https://github.com/acme/widget/pull/12"
        owner = record.process_owner()
        run_dir = config.RUNS / "20261229-0900-review-pr-widget-12"
        run_dir.mkdir(parents=True)
        record.save_state(run_dir, {
            "run_id": run_dir.name, "title": "Review PR #12", "state": "queued",
            "review_pr": pr, "queued_at": NOW - 90, "started_at": NOW - 90,
            "slot_waiting": True, "slot_wait_reason": "waiting for memory · 2 G free, needs 4 G",
            "launched_session": SEAT, **owner})
        for argv, check in (
            (["--why"], lambda out: (self.assertIn("○ waiting", out),
                                     self.assertNotIn("● working", out),
                                     self.assertIn("waiting for memory", out))),
            (["--json"], lambda out: self.assertEqual(json.loads(out)[0]["state"], "queued")),
        ):
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(status.cmd_status(argv), 0)
            check(buf.getvalue())
        queued_state = record.read_state(run_dir)
        # Owner handback, login, done work awaiting live check, and model exhaustion keep precedence.
        self.assertEqual(status.status_state_word(queued_state, owed=True), "needs you")
        self.assertEqual(menu.run_state_word({"state": "waiting_login", "waiting_for": "claude"}),
                         "waiting for claude login")
        self.assertEqual(menu.run_state_word({"state": "waiting_login", "login_back_at": NOW}),
                         "waiting to resume")
        done_live = run("live", state="pass", merged=True, finished_at=NOW - 10,
                        repo=str(self.root), merge_sha="a" * 40, health={"command": "true"})
        self.assertEqual(menu.own_tasks([done_live], NOW), [(2, "waiting")])
        self.assertEqual(menu.run_state_word(done_live[1], NOW), "done")
        spent = run("spent", state="exhausted", quota_dry=True, review_pr=pr)
        self.assertEqual(menu.own_tasks([spent], NOW), [(1, "spent")])
        self.assertEqual(menu.run_state_word(spent[1], NOW), "out of usage")
        with patch.object(host, "frozen_cgroup", side_effect=record.StopRequested):
            with self.assertRaises(record.StopRequested):
                menu.run_state_word(run("live-worker", state="running", **owner)[1], NOW)
        past = NOW - 40 * 86400
        for i, (ended, live_at) in enumerate(((past, past + 60), (past, None), (NOW - 90, NOW - 30))):
            self.ended(f"past-{i}", merged=True, finished_at=ended, live_at=live_at,
                       repo=str(self.root), health={"command": "true"})
        with patch("time.time", return_value=NOW):
            for args in (["--history", "--plain"], ["--history"], ["--history", "--why"]):
                with patch.object(watch, "awaiting_live", wraps=watch.awaiting_live) as live, \
                        redirect_stdout(io.StringIO()):
                    self.assertEqual(status.cmd_status(args), 0)
                self.assertEqual(live.call_count, 0, args)

    def test_bad_worker_identity_keeps_the_other_runs_in_status_and_history(self):
        self.stack.enter_context(patch("time.time", return_value=float(NOW)))
        self.ended("neighbor", merged=True, finished_at=NOW - 60)
        damaged = self.ended("damaged", merged=True, pid=os.getpid(), finished_at=NOW - 30,
                             process_identity="unknown", tree_stopped=[os.getpid(), "unknown"])
        before = (damaged / "run.json").read_bytes()
        for args in ([], ["--history"], ["--json"], ["--history", "--json"]):
            with self.subTest(args=args), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(status.cmd_status(args), 0)
                self.assertIn("neighbor", out.getvalue())
                self.assertIn("damaged", out.getvalue())
                self.assertEqual((damaged / "run.json").read_bytes(), before)

    def test_partial_worker_identity_is_left_alone_by_status_without_proving_work(self):
        self.stack.enter_context(patch("time.time", return_value=float(NOW)))
        birth = {"boot": "a", "ticks": 19, "started_at": NOW - 60}
        self.ended("good-run", merged=True, finished_at=NOW - 60, tree_stopped=[None, None])
        broken = self.ended("broken", merged=True, pid=4567, started_at=NOW - 90, finished_at=NOW - 30,
                            process_identity="unavailable", tree_stopped=[4567, "unavailable"])
        partial_end = self.ended("ended-partial", merged=True, pid=4567, started_at=NOW - 90,
                                 finished_at=NOW - 30, process_identity={"boot": "a"})
        acme = config.RUNS / "acme"
        acme.mkdir()
        job = config.JOBS / "job-acme"
        job.mkdir(parents=True)
        (job / "job.json").write_text(json.dumps({
            "job_id": job.name, "seat": None, "started_at": NOW - 60, "finished_at": None,
            "pid": 99999999, "process_identity": None,
            "tasks": [{"name": "a.md", "state": "running", "run_id": acme.name}]}))
        before_broken = (broken / "run.json").read_bytes()
        before_partial_end = (partial_end / "run.json").read_bytes()
        partials = [
            ("missing-ticks", {"boot": "a", "started_at": NOW - 60}),
            ("missing-boot", {"ticks": 19, "started_at": NOW - 60}),
            ("empty-dict", {}),
            ("bad-ticks", {"boot": "a", "ticks": "19"}),
            ("neg-ticks-no-boot", {"ticks": -1, "started_at": NOW - 60}),
            ("neg-ticks-same-boot", {"boot": "a", "ticks": -1, "started_at": NOW - 60}),
            ("blank-boot", {"boot": " ", "ticks": 19}),
        ]
        with patch.object(host, "alive", side_effect=lambda p: p == 4567), \
                patch.object(host, "process_identity", return_value=birth), \
                patch.object(host, "boot_id", return_value="a"), \
                patch.object(turns, "stop_run_tree") as stop:
            for label, saved in partials:
                record.save_state(acme, {"run_id": acme.name, "title": "acme", "state": "running",
                                         "pid": 4567, "started_at": NOW - 60, "step": "executor",
                                         "step_at": NOW - 30, "process_identity": saved,
                                         "worktree": str(self.root)})
                before_acme = (acme / "run.json").read_bytes()
                for args in ([], ["--plain"], ["--why"], ["--history"], ["--json"],
                             ["--history", "--json"], [acme.name], [job.name]):
                    with self.subTest(case=label, args=args), redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(status.cmd_status(args), 0)
                        text = out.getvalue()
                        if "--json" in args:
                            by_id = {row["run_id"]: row for row in json.loads(text)}
                            self.assertEqual(by_id["acme"]["state"], "running")
                            self.assertIn("good-run", by_id)
                        elif args == [job.name]:
                            self.assertIn("a.md running acme", text)
                        elif args != [acme.name]:
                            self.assertIn("good-run", text)
                    self.assertEqual((acme / "run.json").read_bytes(), before_acme)
                    self.assertEqual((broken / "run.json").read_bytes(), before_broken)
                    self.assertEqual((partial_end / "run.json").read_bytes(), before_partial_end)
                    stop.assert_not_called()
                current = record.read_state(acme)
                self.assertEqual(menu.task_projection(current, now=NOW, run_dir=acme)[1], "waiting")
                if label in ("missing-ticks", "missing-boot"):
                    self.assertFalse(record.process_active(current))
            # Direct handback.reap (non-status callers) keeps its existing semantics.
            record.save_state(acme, {"run_id": acme.name, "state": "running", "pid": 4567,
                                     "started_at": NOW - 60, "process_identity": {"boot": "a"},
                                     "worktree": str(self.root)})
            self.assertEqual(handback.reap(acme, {})["state"], "interrupted")
            self.assertTrue(stop.called)

    def test_status_reap_observes_disproved_reuse_exit_zombie_legacy_and_locked_updates(self):
        self.stack.enter_context(patch("time.time", return_value=float(NOW)))
        birth = {"boot": "a", "ticks": 19, "started_at": NOW - 60}
        zombie = host.ProcStat("Z", 1, 19, 1)
        cases = [
            ("partial-wrong-boot", 4567, {"boot": "old", "started_at": NOW - 60}, NOW - 60),
            ("neg-ticks-wrong-boot", 4567, {"boot": "old", "ticks": -1, "started_at": NOW - 60}, NOW - 60),
            ("partial-wrong-ticks", 4567, {"ticks": 20, "started_at": NOW - 60}, NOW - 60),
            ("complete-wrong-ticks", 4567, {"boot": "a", "ticks": 20}, NOW - 60),
            ("complete-wrong-boot", 4567, {"boot": "old", "ticks": 19}, NOW - 60),
            ("exited-partial", 4568, {"boot": "a"}, NOW - 60),
            ("zombie-partial", 4569, {"boot": "a"}, NOW - 60),
            ("legacy-reused", 4567, None, NOW - 300),
        ]
        with patch.object(host, "alive", side_effect=lambda p: p in (4567, 4569)), \
                patch.object(host, "process_identity",
                             side_effect=lambda p: birth if p == 4567 else None), \
                patch.object(host, "proc_stat",
                             side_effect=lambda p: zombie if p == 4569 else None), \
                patch.object(host, "boot_id", return_value="a"), \
                patch.object(turns, "stop_run_tree") as stop:
            for name, pid, ident, started in cases:
                with self.subTest(case=name):
                    d = config.RUNS / name
                    d.mkdir()
                    record.save_state(d, {"run_id": name, "state": "running", "pid": pid,
                                          "started_at": started, "process_identity": ident,
                                          "worktree": str(self.root)})
                    stop.reset_mock()
                    with redirect_stdout(io.StringIO()):
                        self.assertEqual(status.cmd_status(["--json"]), 0)
                    self.assertEqual(record.read_state(d)["state"], "interrupted")
                    self.assertTrue(stop.called)
            # A changed receipt read under the recovery lock wins over the listing snapshot.
            locked = config.RUNS / "locked-update"
            locked.mkdir()
            record.save_state(locked, {"run_id": locked.name, "title": "updated", "state": "running",
                                       "pid": 4567, "started_at": NOW - 60,
                                       "process_identity": {"boot": "a"}, "worktree": str(self.root)})
            stale = {"run_id": locked.name, "title": "stale", "state": "running",
                     "pid": 4567, "started_at": NOW - 60, "process_identity": {"boot": "a"}}
            stop.reset_mock()
            with patch.object(record, "read_state", wraps=record.read_state) as reads:
                shown = status._reap(locked, stale)
            self.assertEqual((shown["title"], shown["state"]), ("updated", "running"))
            self.assertEqual(reads.call_count, 2)  # Only handback.reap's own reads, none after.
            stop.assert_not_called()
            # Changing on disk to a disproved identity under the lock still reaps despite a partial snapshot.
            record.save_state(locked, {"run_id": locked.name, "title": "reused", "state": "running",
                                       "pid": 4567, "started_at": NOW - 60,
                                       "process_identity": {"boot": "old", "ticks": 19},
                                       "worktree": str(self.root)})
            shown = status._reap(locked, stale)
            self.assertEqual(shown["state"], "interrupted")
            self.assertTrue(stop.called)

    def test_bad_finish_keeps_the_other_runs_in_status_and_history(self):
        self.stack.enter_context(patch("time.time", return_value=float(NOW)))
        self.stack.enter_context(patch.object(terminal, "content_width", return_value=100))
        old = NOW - gc.GC_AGE - 3600
        self.ended("owed", merged=True, started_at=old - 60, finished_at=old)
        behind.owe(deliver.merge_lock_path("acme", "origin/main"), None, "owed")
        self.ended("neighbor", merged=True, started_at=NOW - 1800, finished_at=NOW - 600.0)
        self.ended("newest", merged=True, started_at=NOW - 3600, finished_at=NOW - 60)
        broken = dict(huge=10**400, text="soon", array=["bad"], missing=None, boolean=True)
        for name, finish in broken.items():
            self.ended(name, merged=True, started_at=NOW - 1800.0, finished_at=finish)
        job = config.JOBS / "acme"
        job.mkdir(parents=True)
        (job / "job.json").write_text(json.dumps({
            "job_id": job.name, "finished_at": NOW - 60,
            "tasks": [dict(name="fix", run_id="text", state="merged", finished_at=NOW - 60,
                           verdict_line="fix: merged")]}))

        for args in ([], ["--history"]):
            with self.subTest(args=args), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(status.cmd_status(args), 0)
                lines = [terminal.plain(line) for line in out.getvalue().splitlines()]
                self.assertIn("fix: merged", lines)
                ages = {line.split()[0]: line.split()[-1] for line in lines if " Finished " in line}
                self.assertEqual([name for name in ages if name not in broken], ["newest", "neighbor", "owed"])
                self.assertEqual(ages["neighbor"], "20m")
                for name in broken:
                    self.assertEqual(ages[name], "<1m")

    def test_status_json_keeps_its_window_and_recorded_dates(self):
        self.stack.enter_context(patch("time.time", return_value=float(NOW)))
        self.ended("absent", merged=True, finished_at=None)
        self.ended("boolean", merged=True, started_at=NOW - 60, finished_at=True)
        self.ended("neighbor", merged=True, started_at=NOW - 60, finished_at=NOW - 10.0)
        for args in (["--json"], ["--history", "--json"]):
            with self.subTest(args=args), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(status.cmd_status(args), 0)
                dates = [(row["run_id"], row["finished_at"]) for row in json.loads(out.getvalue())]
                expected = [("neighbor", NOW - 10.0)]
                if "--history" in args:
                    expected.extend([("boolean", True), ("absent", None)])
                self.assertEqual(dates, expected)

    def test_nan_date_leaves_other_json_completions_newest_first(self):
        self.stack.enter_context(patch("time.time", return_value=float(NOW)))
        self.ended("a-old", merged=True, finished_at=NOW - 30)
        fields = ("finished_at", "interrupted_at", "started_at")
        for field in fields:
            dates = {"started_at": NOW - 60, "finished_at": None, field: float("nan")}
            self.ended(field, merged=True, **dates)
        self.ended("z-new", merged=True, finished_at=NOW - 10)
        for args in (["--json"], ["--history", "--json"]):
            with self.subTest(args=args), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(status.cmd_status(args), 0)
                rows = {row["run_id"]: row for row in json.loads(out.getvalue())}
                for field in fields:
                    self.assertTrue(math.isnan(rows.pop(field)[field]))
                self.assertEqual(list(rows), ["z-new", "a-old"])

    def test_status_shows_outstanding_post_merge_suite_even_after_live_or_without_health(self):
        self.stack.enter_context(patch.object(watch, "start_live_probe"))
        self.stack.enter_context(patch.object(terminal, "content_width", return_value=120))
        sha = "a" * 40
        turn = deliver.merge_lock_path(str(self.root), "origin/main")
        base = dict(started_at=9090, finished_at=9990, merge_sha=sha,
                    delivery_origin=str(self.root), target="main",
                    waiting_on={"line": turn.name})
        live = self.ended("live", SEAT, merged=True, live_at=9995, pid=42,
                          handback_pending=True, **base)
        nohealth = self.ended("nohealth", merged=True, pid=43, **base)
        upstream = self.ended("upstream", merged=False, on_target=True, pid=44,
                              final_check={"where": "landing"}, **base)
        deploy = self.ended("deploy", merged=True, repo=str(self.root), pid=45,
                            health={"command": "true"}, **base)
        settled = self.ended("settled", merged=True, live_at=9995, pid=46, **base)
        old = self.ended("old", merged=True, live_at=100, started_at=10, finished_at=90, pid=47)
        stopped = self.ended("stopped", state="stopped", merged=True, pid=48, **base)
        covered = [live, nohealth, upstream, deploy]
        with patch("time.time", return_value=9880):
            for directory in (*covered, settled):
                behind.owe(turn, sha, directory.name)
        behind.prove(turn, ["settled"])

        def draw(args):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(status.cmd_status(args), 0)
            return [terminal.plain(line) for line in out.getvalue().splitlines()]

        def row(lines, name):
            return next(line for line in lines if line.startswith(name + " "))

        with (patch.object(behind, "_read_pending", wraps=behind._read_pending) as reads,
              patch.object(activity, "current", wraps=activity.current) as scans,
              patch.object(watch, "awaiting_live", wraps=watch.awaiting_live) as health):
            lines = draw(["--history"])
        self.assertEqual(reads.call_count, 1)
        self.assertEqual({c.args[0] for c in scans.call_args_list}, set(covered))
        self.assertEqual({c.args[0]["run_id"] for c in health.call_args_list}, {d.name for d in covered})
        for name in ("live", "nohealth", "upstream", "deploy"):
            self.assertIn("○ waiting", row(lines, name))
        for name in ("settled", "old", "stopped"):
            self.assertIn("✓ done", row(lines, name))
        self.assertEqual(lines.count("live, waiting for full tests 2m"), 1)
        self.assertEqual(lines.count("waiting for full tests 2m"), 2)
        self.assertEqual(lines.count("waiting for health <1m"), 1)
        with patch.object(behind, "_read_pending", wraps=behind._read_pending) as reads:
            direct = [terminal.plain(g[0]) for g in status.status_rows(
                [(d, record.read_state(d)) for d in (*covered, settled, old, stopped)], 120)[1]]
        self.assertEqual(reads.call_count, 1)
        self.assertEqual(sum("○ waiting" in line for line in direct), 4)
        self.assertEqual(sum("✓ done" in line for line in direct), 3)

        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            expected = f"running tests on {history.machine_name(None)} 2m"
            members = [(d, record.read_state(d)) for d in covered]
            with check_activity.prepare_behind(members, behind.owed(turn)):
                with patch("time.time", return_value=9880):
                    check_activity.on_child.get()(child.pid)
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if all(check_activity.running_behind(d, s, behind.for_run(d.name, s)) for d, s in members):
                        break
                    time.sleep(0.01)
                late = self.ended("late", merged=True, live_at=9995, pid=49, **base)
                with patch("time.time", return_value=9880):
                    behind.owe(turn, sha, "late")
                for args in ([], ["--why"], [live.name], ["--plain"]):
                    lines = draw(args)
                    shown = [live] if args == [live.name] else covered
                    for directory in shown:
                        line = row(lines, directory.name)
                        self.assertIn("working" if "--plain" in args else "● working", line)
                        if "--plain" in args:
                            self.assertIn(expected, line)
                            if directory is upstream:
                                self.assertIn("not merged:", line)
                            else:
                                self.assertIn(f"merged {'live, ' * (directory is live)}{expected}", line)
                    if args != [live.name]:
                        self.assertIn("waiting" if "--plain" in args else "○ waiting", row(lines, "late"))
                        self.assertIn("pass" if "--plain" in args else "✓ done", row(lines, "settled"))
                        self.assertIn("stopped" if "--plain" in args else "✓ done", row(lines, "stopped"))
                    self.assertEqual("\n".join(lines).count(expected), len(shown), args)
                with patch.dict(os.environ, {config.SESSION_ENV: SEAT}):
                    for args in ([], ["--why"], ["--plain"]):
                        lines = draw(args)
                        self.assertIn("needs you", row(lines, "live"))
                        self.assertTrue(any("its ending waits for you: ak run status live" in line
                                            for line in lines), args)
                        self.assertTrue(any(expected in line for line in lines), args)
                with (patch.object(menu, "task_projection", wraps=menu.task_projection) as proj,
                      patch.object(behind, "_read_pending", wraps=behind._read_pending) as reads,
                      redirect_stdout(io.StringIO()) as out):
                    self.assertEqual(status.cmd_status(["--json"]), 0)
                self.assertEqual((proj.call_count, reads.call_count), (0, 0))
                by_id = {item["run_id"]: item for item in json.loads(out.getvalue())}
                self.assertEqual((by_id["live"]["state"], by_id["live"]["merged"]), ("pass", True))
                self.assertEqual((by_id["upstream"]["state"], by_id["upstream"]["on_target"]), ("pass", True))
                with patch("time.time", return_value=10000 + 8 * 86400):
                    for args in ([], ["--why"], ["--plain"]):
                        lines = draw(args)
                        text = "\n".join(lines)
                        self.assertEqual(text.count("running tests on "), len(covered), args)
                        self.assertIn("working", row(lines, "live"))
                        self.assertIn("waiting for full tests 8d", text)
                        self.assertIn("3 older run(s) hidden", lines[-1])
                    self.assertEqual(json.loads("\n".join(draw(["--json"]))), [])
        finally:
            child.kill()
            child.wait()

        behind.settle(turn, [d.name for d in covered])
        lines = draw([])
        for name in ("live", "nohealth", "upstream", "settled", "stopped"):
            self.assertIn("✓ done", row(lines, name))
        self.assertIn("○ waiting", row(lines, "deploy"))
        self.assertIn("○ waiting", row(lines, "late"))
        self.assertEqual(lines.count("waiting for health <1m"), 1)
        self.assertEqual(lines.count("live, waiting for full tests 2m"), 1)
        late_state = record.read_state(late)
        self.assertIsNone(status._activity(None, late_state))
        self.assertEqual(status.status_state_word(late_state), "done")
        with patch.object(behind, "for_run", side_effect=RuntimeError("boom")):
            self.assertIsNone(status._activity(late, late_state))
            self.assertIn("✓ done", row(draw([]), "late"))
        for exc in (record.StopRequested, gitcall.Stopped):
            with patch.object(behind, "for_run", side_effect=exc()):
                self.assertRaises(exc, status._activity, late, late_state)
                with redirect_stdout(io.StringIO()):
                    self.assertRaises(exc, status.cmd_status, [])

    def test_status_shows_active_post_merge_suite_on_acknowledged_interrupted_run(self):
        self.stack.enter_context(patch.object(terminal, "content_width", return_value=120))
        turn = deliver.merge_lock_path(str(self.root), "origin/main")
        sha = "a" * 40
        with patch("time.time", return_value=NOW):
            behind.owe(turn, sha, "acme")
            behind.owe(turn, sha, "unacked")
            behind.owe(turn, sha, "parked")
            acked = self.ended(
                "acme", SEAT, merged=True, merge_sha=sha, started_at=NOW - 100,
                waiting_on={"line": turn.name}, pid=42, tree_stopped=[42, None],
                finished_at=None, state="interrupted", interrupted_at=NOW + 5,
                recovery_pending=True, recovery_acknowledged_at=NOW + 10)
            unacked = self.ended(
                "unacked", SEAT, merged=True, merge_sha=sha, started_at=NOW - 100,
                waiting_on={"line": turn.name}, pid=44, tree_stopped=[44, None],
                finished_at=None, state="interrupted", interrupted_at=NOW + 5,
                recovery_pending=True, interruption_reason="Worker exited after merge",
                deaths=[{"pid": 40, "at": NOW - 50}, {"pid": 41, "at": NOW - 20},
                        {"pid": 44, "at": NOW + 5, "parked": True}])
            parked = self.ended(
                "parked", SEAT, merged=True, merge_sha=sha, started_at=NOW - 100,
                waiting_on={"line": turn.name}, pid=43, tree_stopped=[43, None],
                finished_at=None, state="error", error="post-merge hook failed",
                recovery_pending=True, recovery_acknowledged_at=NOW + 10)
        state = record.read_state(acked)
        unacked_state = record.read_state(unacked)
        parked_state = record.read_state(parked)
        attempt = check_activity._delivery(state, *behind.for_run(acked.name, state)[0])
        unacked_attempt = check_activity._delivery(
            unacked_state, *behind.for_run(unacked.name, unacked_state)[0])
        parked_attempt = check_activity._delivery(
            parked_state, *behind.for_run(parked.name, parked_state)[0])
        pid = os.getpid()
        birth = host.proc_stat(pid).start
        now = NOW + 120
        expected = f"running tests on {history.machine_name(None)} <1m"
        recovery = "The run stopped before recording completion.; ak run resume acme offers recovery"

        def draw(args):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(status.cmd_status(args), 0)
            return [terminal.plain(line) for line in out.getvalue().splitlines()]

        def row(lines, name):
            return next(line for line in lines if line.startswith(name + " "))

        with patch("time.time", return_value=now):
            for args in ([], ["--why"], ["--plain"]):
                lines = draw(args)
                self.assertIn("waiting" if "--plain" in args else "○ waiting", row(lines, "acme"))
                self.assertIn("needs you" if "--plain" in args else "! needs you", row(lines, "unacked"))
                self.assertTrue(any("waiting for full tests 2m" in line for line in lines), args)
                if args:
                    self.assertTrue(any(recovery in line for line in lines), args)
                    self.assertTrue(any("Worker exited after merge" in line for line in lines), args)

            with (activity.scope(acked, "behind", attempt=attempt,
                                 children=[[pid, birth, None, now - 30]]),
                  activity.scope(unacked, "behind", attempt=unacked_attempt,
                                 children=[[pid, birth, None, now - 30]]),
                  activity.scope(parked, "behind", attempt=parked_attempt,
                                 children=[[pid, birth, None, now - 30]])):
                tasks = bar_tasks.read(SEAT)
                self.assertEqual(tasks, [(2, "moving"), (2, "moving"), (2, "moving")])
                for args in ([], ["--why"], [acked.name], ["--plain"]):
                    lines = draw(args)
                    self.assertIn("working" if "--plain" in args else "● working", row(lines, "acme"))
                    self.assertTrue(any(expected in line for line in lines), args)
                    if args:
                        self.assertTrue(any(recovery in line for line in lines), args)
                    if args != [acked.name]:
                        self.assertIn("needs you" if "--plain" in args else "! needs you",
                                      row(lines, "unacked"))
                        self.assertIn("working" if "--plain" in args else "● working",
                                      row(lines, "parked"))
                        self.assertTrue(any("post-merge hook failed" in line for line in lines), args)
                        self.assertEqual("\n".join(lines).count(expected), 3, args)
                details = [terminal.plain(line) for line in status.status_details(acked, state)]
                self.assertTrue(any(expected in line for line in details), details)
                self.assertTrue(any(recovery in line for line in details), details)
                with (patch.object(menu, "task_projection", wraps=menu.task_projection) as proj,
                      patch.object(behind, "_read_pending", wraps=behind._read_pending) as reads,
                      redirect_stdout(io.StringIO()) as out):
                    self.assertEqual(status.cmd_status(["--json"]), 0)
                self.assertEqual((proj.call_count, reads.call_count), (0, 0))
                by_id = {item["run_id"]: item for item in json.loads(out.getvalue())}
                self.assertEqual(by_id["acme"]["state"], "interrupted")

            with patch.object(behind, "for_run", side_effect=RuntimeError("boom")):
                self.assertIsNone(status._activity(acked, state))
                self.assertIn("✓ done", row(draw([]), "acme"))
            for exc in (record.StopRequested, gitcall.Stopped):
                with patch.object(behind, "for_run", side_effect=exc()):
                    self.assertRaises(exc, status._activity, acked, state)

            with patch("time.time", return_value=NOW + 8 * 86400):
                lines = draw([])
                self.assertIn("○ waiting", row(lines, "acme"))
                self.assertIn("waiting for full tests 8d", "\n".join(lines))

            behind.settle(turn, ["acme", "unacked", "parked"])
            for args in ([], ["--why"], ["--plain"]):
                lines = draw(args)
                self.assertIn("interrupted" if "--plain" in args else "✓ done", row(lines, "acme"))
                self.assertIn("interrupted" if "--plain" in args else "! needs you", row(lines, "unacked"))
                self.assertFalse(any("running tests" in line or "waiting for full tests" in line
                                     for line in lines), args)


if __name__ == "__main__":
    unittest.main()
