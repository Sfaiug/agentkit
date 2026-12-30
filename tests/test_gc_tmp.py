"""Temporary files age from their last change and stay while a process holds them.

Offline: /tmp, /proc, HOME and privileged inspection are all fixture-owned.
Move the clock forward to age files; utime cannot backdate inode change times.
"""

from contextlib import contextmanager, redirect_stdout
import errno
import gc as cyclic_gc
import io
import json
import mmap
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import unittest
from unittest.mock import patch
import warnings
import weakref

from fixtures.sandbox import Sandbox
from agentkit import config, gc, machines, orch, owner, proc_snapshot, readings, retention, run, session_scratch
from agentkit.harness import claude

DAY = 86400
HIDDEN_INSPECT = gc.tmp_hidden_processes


class GcTmp(Sandbox):
    def setUp(self):
        self.now = time.time() + 1
        super().setUp()
        self.stack.enter_context(patch.object(time, "time", side_effect=lambda: self.now))
        self.stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        self.stack.enter_context(patch.dict(os.environ, {"AGENTKIT_GC_DISK_PERCENT": "100",
                                                        "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        for name in ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG", "CLAUDE_CONFIG_DIR"):
            os.environ.pop(name, None)
        self.stack.enter_context(patch.object(config, "JOBS", self.root / "jobs"))
        self.stack.enter_context(patch.object(retention, "unix_sockets", return_value=set()))
        self.tmp = self.root / "tmp-base"
        self.tmp.mkdir()
        self.stack.enter_context(patch.object(gc, "TMP_BASE", self.tmp))
        self.proc = self.root / "proc"
        self.proc.mkdir()
        self.stack.enter_context(patch.object(retention, "process_dirs", self.proc.iterdir))
        self.hidden = self.stack.enter_context(
            patch.object(gc, "tmp_hidden_processes", return_value=None))

    def process(self, args=("fixture",), cwd=None, opened=(), uid=None, kernel=False, pid=None):
        proc = self.proc / str(pid or 1000 + len(list(self.proc.iterdir())))
        (proc / "fd").mkdir(parents=True)
        fields = ["S", "1", *(["0"] * 18)]
        fields[6], fields[19] = str(0x200000 if kernel else 0), "12345"
        (proc / "stat").write_text(f"{proc.name} (fixture) " + " ".join(fields))
        uid = os.getuid() if uid is None else uid
        (proc / "status").write_text("Uid:\t" + "\t".join([str(uid)] * 4) + "\n")
        (proc / "cmdline").write_bytes(b"\0".join(os.fsencode(arg) for arg in args))
        (proc / "cwd").symlink_to(cwd or self.root)
        for index, path in enumerate(opened):
            (proc / "fd" / str(index)).symlink_to(path)
        return proc

    def session_record(self, proc, session, account=".claude", **extra):
        directory = self.root / account / "sessions"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{proc.name}.json"
        path.write_text(json.dumps({"pid": int(proc.name), "procStart": "12345",
                                    "sessionId": session, **extra}))
        return path

    @contextmanager
    def unreadable(self, proc):
        scandir, readlink = os.scandir, os.readlink
        def directory(path):
            if path == proc / "fd":
                raise PermissionError("fixture hidden descriptors")
            return scandir(path)
        def link(path, *args, **kwargs):
            if path == proc / "cwd":
                raise PermissionError("fixture hidden cwd")
            return readlink(path, *args, **kwargs)
        with patch.object(os, "scandir", directory), patch.object(os, "readlink", link):
            yield

    def touch(self, path):
        os.utime(path, (self.now, self.now), follow_symlinks=False)
        return path

    def entry(self, name):
        path = self.tmp / name
        path.mkdir()
        (path / "inner").write_text("temp\n")
        self.touch(path / "inner")
        return self.touch(path)

    def scratch(self, name="sess-gone", project="acme"):
        path = self.tmp / f"claude-{os.getuid()}" / project / name
        path.mkdir(parents=True)
        (path / "scratch").write_text("temp\n")
        for item in (path / "scratch", path, path.parent, path.parents[1]):
            self.touch(item)
        return path

    def planned(self):
        return {item["path"]: item for item in gc.gc_plan()
                if item["kind"] in ("tmp-entry", "claude-session")}

    def gc_out(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(gc.cmd_gc(list(argv)), 0)
        return out.getvalue()

    def test_only_manual_collection_walks_and_removes_unclaimed_entries(self):
        old_dir = self.entry("acme-notes")
        old_file = self.tmp / "ak-looking-name"
        old_file.write_text("temp\n")
        self.touch(old_file)
        self.now += 3 * DAY
        self.assertEqual(set(self.planned()), {str(old_dir), str(old_file)})
        dry = self.gc_out("--dry-run")
        for path in (old_dir, old_file):
            self.assertIn(f"gc: would remove tmp-entry {path}: untouched for 3 days", dry)
            self.assertTrue(path.exists())

        with patch.object(gc, "tmp_tree_newest", wraps=gc.tmp_tree_newest) as inspected, \
                patch.object(gc, "pack_repositories"):
            automatic = self.gc_out("--dry-run", "--automatic")
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        for path in (old_dir, old_file):
            self.assertNotIn(str(path), automatic)
            self.assertNotIn(path, [call.args[0] for call in inspected.call_args_list])
        self.assertEqual((old_dir / "inner").read_text(), "temp\n")
        self.assertEqual(old_file.read_text(), "temp\n")
        self.assertEqual(set(gc.gc(lambda _: None)), {str(old_dir), str(old_file)})
        self.assertFalse(old_dir.exists() or old_file.exists())

    def test_stale_scratch_goes_and_is_logged_once(self):
        old = self.scratch().parents[1]
        self.now += 3 * DAY
        self.assertIn(f"gc: would remove tmp-entry {old}:", self.gc_out("--dry-run", "--automatic"))

        def disk_use(path):
            if path == config.HOME:
                return (1000, 1456 if old.exists() else 1123)

        with patch.object(gc.host, "disk_use", side_effect=disk_use), \
                patch.object(gc, "pack_repositories"):
            removed = gc.gc(lambda _: None, automatic=True)
            gc.gc(lambda _: None, automatic=True)
        logged = (config.STATE / "gc.log").read_text()
        self.assertIn(str(old), removed)
        self.assertFalse(old.exists())
        self.assertEqual(logged.count(f"gc: remove tmp-entry {old}:"), 1)
        self.assertEqual(logged.count("gc: automatic sweep finished"), 1)
        self.assertIn("gc: automatic sweep finished · 456 MiB free before, 123 MiB free after", logged)

    def test_only_a_completed_automatic_sweep_simulates_short_peaks_without_changing_admission(self):
        old = self.scratch()
        self.now += 3 * DAY
        started = self.now
        for day, (guest, host) in enumerate(((0, 7000), (5000, 0), (0, 4200)), 1):
            for i, fraction in enumerate((0, 0, 0.5, 1, 0, 0)):
                row = dict(load=1, cores=2, memory_mb=2048, free_mb=1000, disk_free_mb=100000 - guest * fraction)
                if 1 <= i <= 4:
                    row["host_free_mb"] = 32000 - host * fraction
                readings.keep(started - day * DAY + i * 120, {machines.HERE: row})

        def report(message):
            if "automatic sweep finished" in message:
                self.now += 1

        with patch.dict(os.environ, {"AGENTKIT_GC_DISK_PERCENT": "85"}), \
                patch.object(gc.host, "disk_use", return_value=(80000, 88000)), \
                patch.object(gc, "pack_repositories"), \
                patch.object(readings, "simulated_reserve", wraps=readings.simulated_reserve) as measure:
            self.gc_out("--automatic", "--dry-run")
            gc.gc(report, automatic=True)
            gc.gc(report, automatic=True)
            gc.gc(report)
            self.assertEqual(readings.disk_hour(started), 0)
            self.assertIsNone(gc.disk_short())
            measure.assert_called_once_with(started, gc.DISK_FLOOR_MB)
        logged = (config.STATE / "gc.log").read_text()
        self.assertFalse(old.exists())
        self.assertEqual(logged.count("simulated reserve 10000 MiB · comparable samples on 3 of 7 days"), 1)
        self.assertLess(logged.index("automatic sweep finished"), logged.index("simulated reserve"))

    def test_simulation_and_log_errors_leave_the_sweep_report_and_packing_intact(self):
        record = gc.record_gc
        def write(message):
            if "simulated reserve" in message:
                raise RuntimeError("log failed")
            record(message)

        for failure in (MemoryError(), None):
            old = self.scratch()
            self.now += 3 * DAY
            with self.subTest(failure=failure), patch.object(gc, "pack_repositories") as pack, \
                    patch.object(gc, "record_gc", side_effect=write) as log, \
                    patch.object(readings, "simulated_reserve", side_effect=failure, return_value=(9000, 2)) as measure:
                gc.gc(lambda _: None, automatic=True)
                self.assertFalse(old.exists())
                pack.assert_called_once()
                measure.assert_called_once()
                self.assertEqual("simulated reserve" in log.call_args.args[0], failure is None)
                self.assertIn("automatic sweep finished", (config.STATE / "gc.log").read_text().splitlines()[-1])

    def test_unavailable_disk_readings_do_not_stop_the_sweep(self):
        old = self.scratch()
        self.now += 3 * DAY
        said = []
        with patch.object(gc, "disk_pressure", return_value=None), \
                patch.object(gc.host, "disk_use", side_effect=[OSError(), None]), \
                patch.object(gc, "pack_repositories"):
            gc.gc(said.append, automatic=True)
        self.assertFalse(old.exists())
        self.assertIn("gc: automatic sweep finished · unknown before, unknown after", said)

    def test_a_failed_stamp_retry_still_logs_the_finished_sweep(self):
        old = self.scratch()
        self.now += 3 * DAY
        with patch.object(gc.host, "disk_use", return_value=(900, 900)), \
                patch.object(gc, "_write_gc_stamp", side_effect=[False, OSError()]) as stamp, \
                patch.object(gc, "pack_repositories") as pack:
            gc.gc(lambda _: None, automatic=True)
        self.assertFalse(old.exists())
        self.assertEqual(stamp.call_count, 2)
        pack.assert_not_called()
        logged = (config.STATE / "gc.log").read_text()
        finished = "gc: automatic sweep finished · 0 MiB free before, 0 MiB free after"
        self.assertEqual(logged.count(finished), 1)

    def test_a_name_that_is_no_text_ends_no_pass(self):
        def collect():
            with patch.object(sys, "argv", ["retention", "collect"]), patch.object(owner, "mark"), \
                    warnings.catch_warnings(action="ignore"):     # runpy's, of a module loaded already
                runpy.run_module("agentkit.retention", run_name="__main__")

        for ran, told, make, kind, age in (
                (lambda: gc.cmd_gc(["--dry-run"]), "would remove", self.entry, "tmp-entry", 3 * DAY),
                (lambda: gc.cmd_gc([]), "remove", self.entry, "tmp-entry", 3 * DAY),
                (collect, "remove", self.scratch, "claude-session", DAY + 3600)):
            paths = [make(os.fsdecode(name)) for name in (b"caf\xe9", b"plain")]
            self.now += age
            strict = io.TextIOWrapper(io.BytesIO(), "utf-8", write_through=True)
            with redirect_stdout(strict):
                ran()
            self.assertIn(f"gc: {told} {kind} {paths[0].parent}/caf\\xe9:", strict.buffer.getvalue().decode())
            self.assertEqual([path.exists() for path in paths], [told == "would remove"] * 2)
            for path in paths:
                shutil.rmtree(path, ignore_errors=True)

    def test_a_reader_that_left_stops_no_pass(self):
        paths = [self.entry(name) for name in ("one", "two")]
        self.now += 3 * DAY
        read, write = os.pipe()
        os.close(read)
        with io.TextIOWrapper(os.fdopen(write, "wb", 0), write_through=True) as left, redirect_stdout(left):
            self.assertEqual(gc.cmd_gc([]), 0)
        self.assertEqual([path.exists() for path in paths], [False, False])

    def test_open_files_and_working_directories_stay(self):
        held = self.entry("held")
        nested = self.entry("nested (deleted)")
        self.process(cwd=held, opened=[nested / "inner"])
        self.now += 3 * DAY
        self.assertEqual(self.planned(), {})
        gc.gc(lambda _: None)
        self.assertTrue(held.is_dir())
        self.assertTrue(nested.is_dir())

    def test_recent_entry_and_recent_nested_change_stay(self):
        mixed = self.entry("mixed")
        self.now += 3 * DAY
        fresh = self.entry("fresh")
        (mixed / "inner").write_text("just now\n")
        self.touch(mixed / "inner")
        self.assertEqual(self.planned(), {})
        gc.gc(lambda _: None)
        self.assertTrue(fresh.is_dir())
        self.assertTrue(mixed.is_dir())

    def test_restored_mtimes_do_not_backdate_changes(self):
        # Tar restores historical mtimes but these inodes were created just now.
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            entry = tarfile.TarInfo("inner")
            entry.mtime, entry.size = self.now - 5 * DAY, 4
            archive.addfile(entry, io.BytesIO(b"temp"))
        tree = self.tmp / "restored"
        tree.mkdir()
        buffer.seek(0)
        with tarfile.open(fileobj=buffer) as archive:
            archive.extractall(tree)
        old = self.now - 5 * DAY
        os.utime(tree, (old, old))
        standalone = self.tmp / "restored-file"
        standalone.write_text("temp")
        os.utime(standalone, (old, old))
        link = tree / "link"
        link.symlink_to("inner")
        os.utime(link, (old, old), follow_symlinks=False)
        for path in (tree, tree / "inner", standalone, link):
            self.assertGreaterEqual(gc.tmp_tree_newest(tree if path == link else path),
                                    path.lstat().st_ctime)
        self.assertEqual(self.planned(), {})
        self.now += 3 * DAY
        self.assertEqual(set(self.planned()), {str(tree), str(standalone)})

    def test_running_sessions_stay_and_ended_sessions_go(self):
        running, gone = self.scratch("sess-running"), self.scratch()
        proc = self.process(args=["claude", "--resume", "before-clear"])
        self.session_record(proc, running.name, account=".claude-work")
        self.now += DAY + 3600
        plan = self.planned()
        self.assertEqual(set(plan), {str(gone)})
        self.assertEqual(plan[str(gone)]["kind"], "claude-session")
        self.assertIn(f"gc: would remove claude-session {gone}", self.gc_out("--dry-run"))
        gc.gc(lambda _: None)
        self.assertFalse(gone.exists())
        self.assertTrue(running.is_dir())

    def session_with_output(self, name):
        session = self.scratch(name)
        output = session / "output"
        output.mkdir()
        (output / "previous").write_text("old")
        return session

    def test_session_removal_uses_only_the_final_scan(self):
        resumed, locked, edited, idle = map(self.session_with_output, ("resumed", "locked", "edited", "idle"))
        (locked / "read-only" / "child").mkdir(parents=True)
        (locked / "read-only").chmod(0o555)
        self.now += DAY + 3600
        recent = self.scratch("recent")
        scan = gc.tmp_tree_newest

        def publish(path, **kwargs):
            newest = scan(path, **kwargs)
            if kwargs.get("observe") and path in (resumed, locked, edited):
                name = "previous" if path == edited else "new"
                (path / "output" / name).write_text("new results")
            return newest

        with patch.object(gc, "tmp_tree_newest", publish), patch.object(gc, "pack_repositories"):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [str(idle)])
        self.assertFalse(idle.exists())
        self.assertTrue(recent.exists())
        for session in (resumed, locked):
            self.assertEqual((session / "output" / "new").read_text(), "new results")
        self.assertEqual((edited / "output" / "previous").read_text(), "new results")

    def test_output_published_during_unlink_keeps_the_session_even_on_retry(self):
        plain, locked = map(self.session_with_output, ("plain", "locked"))
        (locked / "output").chmod(0o555)
        self.now += DAY + 3600
        unlink = os.unlink

        def publish(name, *, dir_fd=None):
            unlink(name, dir_fd=dir_fd)
            if name == "previous":
                with os.fdopen(os.open("new", os.O_CREAT | os.O_WRONLY, dir_fd=dir_fd), "w") as f:
                    f.write("resumed")

        log = []
        with patch.object(os, "unlink", publish):
            self.assertEqual(gc.gc(log.append), [])
        for session in (plain, locked):
            self.assertEqual((session / "output" / "new").read_text(), "resumed")
            self.assertFalse(any(f"gc: remove claude-session {session}:" in line for line in log))
        self.assertEqual(stat.S_IMODE((locked / "output").stat().st_mode), 0o555)

    def test_current_session_keeps_output_moved_during_unlink(self):
        outputs = [self.session_with_output(name) / "output" for name in ("plain", "locked")]
        for output in outputs:
            (output / "other").write_text("old")
        outputs[1].chmod(0o555)
        self.now += DAY + 3600
        current = self.scratch("current")
        readlink = os.readlink

        def move(*args, **kwargs):
            name = readlink(*args, **kwargs)
            output = Path(name).parent
            # Move after the kernel supplied the last file's old name, on
            # the writable retry for the locked folder.
            if output in outputs and os.access(output, os.W_OK) and len(list(output.iterdir())) == 1:
                output.rename(current / output.parent.name)
            return name

        with patch.object(os, "readlink", move):
            self.assertEqual(gc.gc(lambda _: None), [])
        for output in outputs:
            saved = current / output.parent.name
            self.assertEqual([path.read_text() for path in saved.iterdir()], ["old"])
        self.assertEqual(stat.S_IMODE((current / "locked").stat().st_mode), 0o555)

    def test_move_or_replacement_while_checking_the_open_entry(self):
        moved, edited, emptied = map(self.session_with_output, ("moved", "edited", "emptied"))
        report = moved / "output" / "previous"
        file = edited / "output" / "previous"
        folder = emptied / "output"
        original, previous, emptying = report.stat(), file.stat(), folder.stat()
        self.now += DAY + 3600
        current = self.scratch("current")
        saved, draft, fresh = current / "saved", current / "draft", current / "fresh"
        draft.write_text("finished")
        fresh.mkdir()
        replacement = fresh.stat()
        fstat = os.fstat

        def publish(fd):
            info = fstat(fd)
            if os.path.samestat(info, original) and not saved.exists():
                moved.symlink_to(moved.rename(saved))
            if os.path.samestat(info, previous) and draft.exists():
                draft.replace(file)
            if os.path.samestat(info, emptying) and fresh.exists() and not any(folder.iterdir()):
                fresh.replace(folder)
            return info

        with patch.object(os, "fstat", publish):
            self.assertEqual(gc.gc(lambda _: None), [])
        self.assertEqual((saved / "output" / "previous").read_text(), "old")
        self.assertEqual(file.read_text(), "finished")
        self.assertTrue(os.path.samestat(folder.stat(), replacement))

    def test_in_place_save_during_verification_survives_even_on_retry(self):
        names = ("plain", "locked", "mapped", "mapped-locked")
        reports = [self.session_with_output(name) / "output" / "previous" for name in names]
        for path in reports[1::2]:
            path.parent.chmod(0o555)
        self.now += DAY + 3600
        pending = {path.stat().st_ino: path for path in reports}
        fstat = os.fstat

        def finish(fd):
            info = fstat(fd)
            path = pending.get(info.st_ino)
            if path and os.access(path.parent, os.W_OK):
                pending.pop(info.st_ino)
                if path in reports[:2]:
                    path.write_text("new")
                else:
                    with path.open("r+b") as f, mmap.mmap(f.fileno(), 0) as writer:
                        writer[:] = b"new"
                        writer.flush()
            return info

        with patch.object(os, "fstat", finish):
            self.assertEqual(gc.gc(lambda _: None), [])
        for path in reports:
            self.assertEqual(path.read_text(), "new")
        for path in reports[1::2]:
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o555)

    def test_report_refreshed_after_the_last_stat_survives_even_on_retry(self):
        reports = [self.session_with_output(name) / "output" / "previous" for name in ("plain", "locked")]
        reports[1].parent.chmod(0o555)
        self.now += DAY + 3600
        lstat = os.lstat

        def refresh(name, *, dir_fd=None):
            info = lstat(name, dir_fd=dir_fd)
            if name == "previous" and dir_fd is not None and os.access(".", os.W_OK, dir_fd=dir_fd):
                os.utime(name, (self.now, self.now), dir_fd=dir_fd)
            return info

        with patch.object(os, "lstat", refresh):
            self.assertEqual(gc.gc(lambda _: None), [])
        for path in reports:
            self.assertEqual(int(path.stat().st_mtime), int(self.now))
        self.assertEqual(stat.S_IMODE(reports[1].parent.stat().st_mode), 0o555)

    def test_only_removal_opens_read_only_session_folders_to_writing(self):
        gone = self.scratch()
        outer = gone / "outer"
        nested = outer / "nested"
        (nested / "empty").mkdir(parents=True)
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "work").write_bytes(b"keep")
        (nested / "pointer").symlink_to(outside, target_is_directory=True)
        for folder in (nested, outer, outside):
            folder.chmod(0o555)
        self.now += DAY + 3600
        with patch.object(os, "fchmod", wraps=os.fchmod) as change:
            preview = self.gc_out("--dry-run", "--automatic")
            self.assertIn(f"gc: would remove claude-session {gone}:", preview)
            change.assert_not_called()
        for folder in (nested, outer):
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o555)
        with patch.object(gc, "pack_repositories"):
            self.assertIn(str(gone), gc.gc(lambda _: None, automatic=True))
        self.assertFalse(gone.exists())
        self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o555)
        self.assertEqual((outside / "work").read_bytes(), b"keep")

    def test_failed_child_removal_retries_once_and_restores_the_parent(self):
        gone = self.scratch()
        locked = gone / "locked"
        (locked / "leaf").mkdir(parents=True)
        locked.chmod(0o1550)
        self.now += DAY + 3600
        modes, log = [], []
        rmdir = os.rmdir

        def denied(name, *, dir_fd=None):
            if name == "leaf":
                modes.append(stat.S_IMODE(os.fstat(dir_fd).st_mode))
                raise PermissionError(errno.EACCES, "still denied", name)
            return rmdir(name, dir_fd=dir_fd)

        with patch.object(os, "rmdir", denied):
            self.assertNotIn(str(gone), gc.gc(log.append))
        self.assertEqual(modes, [0o1550, 0o1750])
        self.assertEqual(stat.S_IMODE(locked.stat().st_mode), 0o1550)
        self.assertTrue(any(f"gc: kept {gone}:" in line and "still denied" in line for line in log))

        change = os.fchmod

        def interrupt(fd, mode):
            change(fd, mode)
            if mode & stat.S_IWUSR:
                raise KeyboardInterrupt

        with patch.object(os, "fchmod", interrupt), self.assertRaises(KeyboardInterrupt):
            gc.gc(lambda _: None)
        self.assertEqual(stat.S_IMODE(locked.stat().st_mode), 0o1550)

    def test_recheck_does_not_follow_a_replacement_session_link(self):
        gone = self.scratch()
        self.now += DAY + 3600
        plan = list(self.planned().values())
        self.assertEqual([item["kind"] for item in plan], ["claude-session"])
        outside = self.root / "outside"
        outside.symlink_to(gone.rename(self.root / "saved"))
        os.utime(outside, (1000, 1000), follow_symlinks=False)
        gone.symlink_to(outside)
        with patch.object(gc, "gc_candidates", return_value=iter(plan)):
            self.assertEqual(gc.gc(lambda _: None), [])
        self.assertEqual(outside.lstat().st_atime, 1000)

    def test_no_repair_in_a_folder_moved_after_opening(self):
        results = self.scratch() / "results"
        locked = results / "locked"
        locked.mkdir(parents=True)
        (locked / "work").write_bytes(b"keep")
        locked.chmod(0o555)
        self.now += DAY + 3600
        saved = self.scratch("current") / "saved"
        opening = os.open

        def move(name, flags, *args, **kwargs):
            fd = opening(name, flags, *args, **kwargs)
            if name == results.name and flags & os.O_PATH and not saved.exists():
                results.symlink_to(results.rename(saved))
            return fd

        with patch.object(os, "open", move), patch.object(os, "fchmod", wraps=os.fchmod) as change:
            self.assertEqual(gc.gc(lambda _: None), [])
            change.assert_not_called()
        self.assertEqual((saved / "locked" / "work").read_bytes(), b"keep")

    def test_no_repair_for_changed_output_a_mount_or_a_swapped_directory(self):
        gone = self.scratch()
        locked = gone / "locked"
        locked.mkdir()
        (locked / "work").write_bytes(b"keep")
        locked.chmod(0o555)
        self.now += DAY + 3600
        mount, unlink = retention.mount_id, os.unlink
        remove = session_scratch.Removal.remove
        inventories = weakref.WeakSet()

        def track(candidate, **kwargs):
            inventories.add(candidate)
            return remove(candidate, **kwargs)

        def bound(fd):
            return -1 if os.path.samestat(os.fstat(fd), gone.stat()) else mount(fd)

        def write(name, *, dir_fd=None):
            if name == "work":
                (locked / name).write_bytes(b"new results")
                raise PermissionError(errno.EACCES, "denied", name)
            return unlink(name, dir_fd=dir_fd)

        def swap(name, *, dir_fd=None):
            if name == "work":
                locked.symlink_to(locked.rename(gone / "saved"))
                raise PermissionError(errno.EACCES, "denied", name)
            return unlink(name, dir_fd=dir_fd)

        # A refused retry must release its entire inventory without waiting for cycle collection.
        if cyclic_gc.isenabled():
            cyclic_gc.disable()
            self.addCleanup(cyclic_gc.enable)
        self.stack.enter_context(patch.object(session_scratch.Removal, "remove", track))
        for fault in (patch.object(os, "unlink", write), patch.object(retention, "mount_id", bound),
                      patch.object(os, "unlink", swap)):
            with fault, patch.object(os, "fchmod", wraps=os.fchmod) as change:
                self.assertNotIn(str(gone), gc.gc(lambda _: None))
                change.assert_not_called()
            self.assertFalse(inventories)
            self.assertEqual((locked / "work").read_bytes(), b"new results")
        self.assertTrue(locked.is_symlink())

    def test_no_repair_for_a_whole_scratch_tree(self):
        session = self.scratch()
        session.chmod(0o555)
        self.now += 3 * DAY
        self.assertEqual(set(self.planned()), {str(session.parents[1])})
        with patch.object(os, "fchmod", wraps=os.fchmod) as change:
            gc.gc(lambda _: None)
            change.assert_not_called()
        self.assertTrue((session / "scratch").is_file())

    def test_nested_metadata_changes_reset_the_age(self):
        tree = self.entry("old-tree")
        link = tree / "link"
        link.symlink_to("inner")
        self.now += 3 * DAY
        original = Path.lstat
        for changed in (tree / "inner", link):
            def metadata(path, *args, **kwargs):
                info = original(path, *args, **kwargs)
                if path == changed:
                    fields = list(info)
                    fields[9] = self.now       # a change at the advanced fixture clock
                    return os.stat_result(fields)
                return info
            with self.subTest(changed=changed), patch.object(Path, "lstat", metadata):
                self.assertEqual(gc.tmp_tree_newest(tree), self.now)
                self.assertEqual(self.planned(), {})

    def test_live_record_protects_whole_tree_after_clear_and_hand_launch(self):
        running, gone = self.scratch("after-clear"), self.scratch()
        proc = self.process()
        self.session_record(proc, running.name)
        self.now += 3 * DAY
        for args in (["claude"], ["claude", "--session-id", "before-clear"],
                     ["node", "/opt/lib/@anthropic-ai/claude-code/cli.js"]):
            with self.subTest(args=args):
                (proc / "cmdline").write_bytes(b"\0".join(os.fsencode(a) for a in args))
                self.assertEqual(set(self.planned()), {str(gone)})
        gc.gc(lambda _: None)
        self.assertFalse(gone.exists())
        self.assertTrue(running.is_dir())
        shutil.rmtree(proc)
        self.now += 3 * DAY
        self.assertEqual(set(self.planned()), {str(running.parents[1])})

    def test_unidentified_client_keeps_only_its_own_project_scratch(self):
        other, ordinary = self.scratch(), self.entry("ordinary")
        own = self.scratch("sess-own", project=claude.project(self.root))
        proc = self.process(args=["claude"])
        self.now += 3 * DAY
        for extra in (None, {"pid": int(proc.name) + 1}, {"procStart": "old-start"},
                      {"sessionId": ""}):
            with self.subTest(extra=extra):
                if extra is not None:
                    self.session_record(proc, "sess-other", **extra)
                self.assertEqual(set(self.planned()), {str(ordinary), str(other)})
        # A missing client record makes neither ordinary files nor other projects permanent.
        gc.gc(lambda _: None)
        self.assertFalse(ordinary.exists())
        self.assertFalse(other.exists())
        self.assertTrue(own.is_dir())

    def test_kernel_hidden_foreign_and_exiting_processes_do_not_block_collection(self):
        old, held = self.entry("old"), self.entry("held")
        foreign = self.process(uid=os.getuid() + 1, cwd=held, pid=1)
        kernel = self.process(args=[], uid=0, kernel=True, pid=2)
        (kernel / "cwd").unlink()
        (kernel / "fd").rmdir()
        exited = self.process(pid=3)
        readable, _ = proc_snapshot.collect([foreign])
        self.assertNotEqual(readable[1]["uid"], os.getuid())
        self.hidden.return_value = readable
        original = Path.read_text
        def disappear(path, *args, **kwargs):
            if path == exited / "stat":
                shutil.rmtree(exited)
                raise FileNotFoundError("fixture process exited")
            return original(path, *args, **kwargs)
        self.now += 3 * DAY
        with self.unreadable(foreign), patch.object(Path, "read_text", disappear):
            self.assertEqual(set(self.planned()), {str(old)})
            gc.gc(lambda _: None)
        self.assertFalse(old.exists())
        self.assertTrue(held.is_dir())
        self.assertFalse(exited.exists())
        self.hidden.assert_called_with([1])

    def test_readable_foreign_process_keeps_our_open_file(self):
        held = self.entry("held")
        foreign = self.process(uid=os.getuid() + 1, opened=[held / "inner"])
        self.now += 3 * DAY
        paths, table = gc.tmp_processes()
        self.assertEqual(table[int(foreign.name)]["uid"], os.getuid() + 1)
        self.assertIn(str(held / "inner"), paths)
        self.assertEqual(self.planned(), {})
        self.hidden.assert_not_called()

    def test_closed_descriptor_does_not_cancel_the_inventory(self):
        old = self.entry("old")
        proc = self.process(opened=[self.root / "unrelated"])
        original = os.readlink
        def close(path, *args, **kwargs):
            if path == proc / "fd" / "0":
                path.unlink()
                raise FileNotFoundError("fixture descriptor closed")
            return original(path, *args, **kwargs)
        self.now += 3 * DAY
        with patch.object(os, "readlink", close):
            self.assertEqual(set(self.planned()), {str(old)})
        self.hidden.assert_not_called()

    def test_unresolved_processes_still_keep_files(self):
        old = self.entry("old")
        proc = self.process()
        self.now += 3 * DAY
        with self.unreadable(proc):
            self.assertEqual(self.planned(), {})
            gc.gc(lambda _: None)
        self.assertTrue(old.exists())
        self.hidden.assert_called_with([int(proc.name)])
        with patch.object(retention, "process_dirs", side_effect=PermissionError):
            self.assertEqual(self.planned(), {})

    def test_empty_userspace_argv_still_protects_handles_and_its_project_scratch(self):
        old, held = self.entry("old"), self.entry("held")
        scratch = self.scratch(project=claude.project(self.root))
        self.process(args=[], opened=[held / "inner"])
        self.now += 3 * DAY
        self.assertEqual(set(self.planned()), {str(old)})
        gc.gc(lambda _: None)
        self.assertFalse(old.exists())
        self.assertTrue(held.is_dir())
        self.assertTrue(scratch.is_dir())
        self.hidden.assert_not_called()

    def test_privileged_helper_is_read_only_bounded_and_refusal_keeps_files(self):
        proc = self.process(uid=os.getuid() + 1)
        rows, _ = proc_snapshot.collect([proc])
        response = subprocess.CompletedProcess([], 0, json.dumps([rows, []]))
        with patch.object(run.subprocess, "run", return_value=response) as call:
            self.assertEqual(HIDDEN_INSPECT([int(proc.name)]), rows)
            argv, kwargs = call.call_args.args[0], call.call_args.kwargs
            self.assertEqual(argv[:6], ["sudo", "-n", "/usr/bin/python3", "-I", "-S", "-B"])
            self.assertEqual(argv[6:], [proc_snapshot.__file__, proc.name])
            self.assertEqual(kwargs["timeout"], 10)
            response.returncode = 1
            self.assertIsNone(HIDDEN_INSPECT([int(proc.name)]))

    def test_recheck_keeps_newly_held_files_and_sessions(self):
        held, scratch = self.entry("held"), self.scratch()
        self.now += 3 * DAY
        plan = list(self.planned().values())
        self.assertEqual(len(plan), 2)
        proc = self.process(args=["claude"], opened=[held / "inner"])
        self.session_record(proc, scratch.name)
        with patch.object(gc, "gc_candidates", return_value=iter(plan)):
            self.assertEqual(gc.gc(lambda _: None), [])
        self.assertTrue(held.is_dir())
        self.assertTrue(scratch.is_dir())

    def test_recheck_refuses_failed_inspection(self):
        old, scratch = self.entry("old"), self.scratch()
        self.now += 3 * DAY
        plan = list(self.planned().values())
        self.assertEqual(len(plan), 2)
        with patch.object(gc, "gc_candidates", return_value=iter(plan)), \
                patch.object(retention, "process_dirs", side_effect=PermissionError):
            self.assertEqual(gc.gc(lambda _: None), [])
        self.assertTrue(old.is_dir())
        self.assertTrue(scratch.is_dir())

    def test_automatic_recheck_keeps_scratch_no_harness_still_claims(self):
        old = self.scratch().parents[1]
        self.now += 3 * DAY
        plan = gc.gc_plan(automatic=True)
        self.assertEqual([item["path"] for item in plan], [str(old)])
        with patch.object(gc, "gc_candidates", return_value=iter(plan)), \
                patch.object(gc, "tmp_harness_rules", return_value=[]), \
                patch.object(gc, "pack_repositories"):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        self.assertTrue(old.is_dir())

    def repo_tmp(self, name="acme"):
        base = Path(os.path.realpath(self.root)) / "var-tmp"
        repo = base / f"ak-{name}"
        repo.mkdir(parents=True, exist_ok=True)
        self.stack.enter_context(patch.object(gc, "VAR_TMP_BASE", base))
        (config.ENV / f"{name}.env").write_text(f"TMPDIR={repo}\n")
        return repo

    def test_recheck_between_removals_keeps_newly_open_targets_and_removes_idle_ones(self):
        repo = self.repo_tmp()
        first = self.entry("a")
        opened_dir = self.entry("b")
        idle_dir = self.entry("c")
        opened_scratch = self.scratch("sess-opened")
        started_scratch = self.scratch("sess-started")
        idle_scratch = self.scratch("sess-idle")
        repo_first, repo_opened, repo_idle = [repo / name for name in ("a", "b", "c")]
        for file in (repo_first, repo_opened, repo_idle):
            file.write_text("temp\n")
            self.touch(file)
        self.now += 3 * DAY
        self.scratch("recent")

        def report(line):
            if str(first) in line and not first.exists():
                self.process(opened=[opened_dir / "inner", opened_scratch / "scratch"])
                proc = self.process(args=["claude"])
                self.session_record(proc, started_scratch.name)
            if str(repo_first) in line and not repo_first.exists():
                self.process(opened=[repo_opened])

        removed = gc.gc(report)
        self.assertEqual(set(removed),
                         {str(first), str(idle_dir), str(idle_scratch),
                          str(repo_first), str(repo_idle)})
        self.assertTrue((opened_dir / "inner").is_file())
        self.assertTrue((opened_scratch / "scratch").is_file())
        self.assertTrue((started_scratch / "scratch").is_file())
        self.assertTrue(repo_opened.is_file())
        for gone in (first, idle_dir, idle_scratch, repo_first, repo_idle):
            self.assertFalse(gone.exists())

    def test_recheck_between_removals_refuses_fresh_missing_process_evidence(self):
        repo = self.repo_tmp()
        first = self.entry("a")
        second = self.entry("b")
        scratch = self.scratch("sess-gone")
        repo_first, repo_second = repo / "a", repo / "b"
        for file in (repo_first, repo_second):
            file.write_text("temp\n")
            self.touch(file)
        self.now += 3 * DAY
        self.scratch("recent")

        broken = False
        real_dirs = retention.process_dirs

        def dirs():
            if broken:
                raise PermissionError("fixture proc unavailable")
            return real_dirs()

        def report(line):
            nonlocal broken
            if (str(first) in line and not first.exists()) or (
                    str(repo_first) in line and not repo_first.exists()):
                broken = True

        with patch.object(retention, "process_dirs", dirs):
            self.assertEqual(gc.gc(report), [str(first)])
            self.assertFalse(first.exists())
            self.assertTrue(second.is_dir())
            self.assertTrue(scratch.is_dir())
            self.assertTrue(repo_first.is_file())
            self.assertTrue(repo_second.is_file())

            broken = False
            # Second pass: repo TMPDIR removes its first entry, then loses process evidence.
            self.assertEqual(gc.gc(report), [str(second), str(scratch), str(repo_first)])
        self.assertFalse(repo_first.exists())
        self.assertTrue(repo_second.is_file())

    def test_automatic_recheck_between_removals_covers_open_missing_evidence_and_idle(self):
        repo = self.repo_tmp()
        unrelated = self.entry("unrelated")
        s_first = self.scratch("sess-a")
        s_open = self.scratch("sess-b")
        s_live = self.scratch("sess-c")
        s_idle = self.scratch("sess-d")
        r_first, r_open, r_idle = [repo / name for name in ("a", "b", "c")]
        for file in (r_first, r_open, r_idle):
            file.write_text("temp\n")
            self.touch(file)
        self.now += 3 * DAY
        s_next = self.scratch("recent")

        def report(line):
            if str(s_first) in line and not s_first.exists():
                self.process(opened=[s_open / "scratch"])
                proc = self.process(args=["claude"])
                self.session_record(proc, s_live.name)
            if str(r_first) in line and not r_first.exists():
                self.process(opened=[r_open])

        with patch.object(gc, "pack_repositories"):
            removed = gc.gc(report, automatic=True)
        self.assertEqual(set(removed), {str(s_first), str(s_idle), str(r_first), str(r_idle)})
        self.assertTrue((unrelated / "inner").is_file())
        self.assertTrue((s_open / "scratch").is_file())
        self.assertTrue((s_live / "scratch").is_file())
        self.assertTrue(r_open.is_file())

        # Fresh missing process evidence during an automatic pass keeps later eligible entries.
        s_keep = self.scratch("sess-f")
        self.now += 3 * DAY
        self.scratch("recent-next")
        broken = False
        real_dirs = retention.process_dirs

        def dirs():
            if broken:
                raise PermissionError("fixture proc unavailable")
            return real_dirs()

        def break_after_first(line):
            nonlocal broken
            if str(s_next) in line and not s_next.exists():
                broken = True

        with patch.object(gc, "pack_repositories"), patch.object(retention, "process_dirs", dirs):
            self.assertEqual(gc.gc(break_after_first, automatic=True), [str(s_next)])
        self.assertFalse(s_next.exists())
        self.assertTrue((s_keep / "scratch").is_file())
        self.assertTrue((unrelated / "inner").is_file())

    def test_process_inventory_is_batched_for_plan_and_once_per_selected_entry(self):
        paths = []
        for index in range(3):
            entry = self.entry(f"old-{index}")
            nested = entry / "sub"
            nested.mkdir()
            for child in range(4):
                file = nested / f"f{child}"
                file.write_text("temp\n")
                self.touch(file)
            self.touch(nested)
            self.touch(entry)
            paths.append(entry)
        self.now += 3 * DAY
        fresh = [self.entry(f"fresh-{index}") for index in range(2)]
        with patch.object(gc, "tmp_processes", wraps=gc.tmp_processes) as inventory, \
                patch.object(gc, "tmp_harness_rules", wraps=gc.tmp_harness_rules) as rules:
            plan = gc.gc_plan()
            self.assertEqual({item["path"] for item in plan if item["kind"] == "tmp-entry"},
                             set(map(str, paths)))
            # Plan /tmp, the home and harness conversations once each regardless of entry or file count.
            self.assertEqual(inventory.call_count, 3)
            self.assertEqual(rules.call_count, 1)
            inventory.reset_mock()
            rules.reset_mock()
            removed = gc.gc(lambda _: None)
        self.assertEqual(set(removed), set(map(str, paths)))
        self.assertTrue(all(path.is_dir() for path in fresh))
        # The same 3 batched planning scans plus one fresh recheck per selected entry.
        self.assertEqual(inventory.call_count, 3 + len(paths))
        self.assertEqual(rules.call_count, 1 + len(paths))

    def test_protected_names_stay(self):
        kept = [self.entry(name) for name in (".X11-unix", "tmux-1000", "systemd-private-abc")]
        self.now += 3 * DAY
        self.assertEqual(self.planned(), {})
        gc.gc(lambda _: None)
        self.assertTrue(all(path.is_dir() for path in kept))


if __name__ == "__main__":
    unittest.main(verbosity=2)
