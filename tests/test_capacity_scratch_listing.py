"""Collection looks for scratch marks only in possible directories, never beneath plain files.

Offline, in a temporary Sandbox home: verifies `gc.left_scratch` with ordinary files, pipes,
symlinks, empty directories, live and dead marks in arbitrarily named folders, uncertain entry
types, no-atime preservation, unreadable directories, the fallback listing path when
descriptor-based `os.scandir` is unavailable, unchanged `gc.scratch_lives`, and the folders a
killed process left in ak's own temporary folder.
"""

import errno
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import box, config, gc, host, record, retention

GONE = {"pid": 99999999}


def _mark(folder, data):
    folder.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        (folder / record.SCRATCH).write_text(data)
    else:
        (folder / record.SCRATCH).write_text(json.dumps(data))
    return folder


class ScratchListing(Sandbox):
    def setUp(self):
        super().setUp()
        self.live = record.process_owner(os.getpid())

    def test_stopped_turn_scratch_is_collected_after_its_maker_exits(self):
        run = config.RUNS / "fix-api"
        out = run / "round-1" / "executor"
        out.mkdir(parents=True, mode=0o700)
        log = out / "stdout.log"
        log.write_text("evidence\n")
        neighbor = run / ".box-old"
        neighbor.mkdir()
        (neighbor / "notes").write_text("keep\n")

        def turn():
            return box.command(["true"], {"HOME": str(self.root)}, out, cwd=self.root)

        with turn() as (cmd, _, _):
            scratch = Path(cmd[cmd.index("/var/tmp") - 1]).parent
            self.assertEqual(retention.read_json(scratch / record.SCRATCH), self.live)
            self.assertEqual(list(gc.left_scratch()), [])
        self.assertFalse(scratch.exists())

        child = os.fork()
        if not child:
            try:
                with turn():
                    os._exit(0)
            finally:
                os._exit(1)
        self.assertEqual(os.waitpid(child, 0), (child, 0))
        found = list(gc.left_scratch())
        self.assertEqual(len(found), 1)
        left = Path(found[0]["path"])
        self.assertEqual(left.parent, run)
        self.assertTrue(left.name.startswith("tmp"))    # left out of standby's copy of the run
        self.assertEqual(retention.read_json(left / record.SCRATCH)["pid"], child)
        gc.clear_scratch(left)
        self.assertFalse(left.exists())
        self.assertEqual(log.read_text(), "evidence\n")
        self.assertEqual((neighbor / "notes").read_text(), "keep\n")

    def populate_runs(self):
        outside_dead = _mark(self.root / "outside-dead", GONE)
        outside_run = self.root / "outside-run"
        _mark(outside_run / "dead-through-run-link", GONE)

        # Non-directory entries directly under config.RUNS.
        (config.RUNS / "stray.txt").write_text("plain\n")
        os.mkfifo(config.RUNS / "stray.pipe")
        (config.RUNS / "run-link").symlink_to(outside_run, target_is_directory=True)

        run_a = config.RUNS / "run-a"
        run_a.mkdir()
        (run_a / "run.json").write_text("{}\n")
        (run_a / "log.txt").write_text("output\n")
        (run_a / "notes.md").write_text("plain\n")
        os.mkfifo(run_a / "fifo")
        (run_a / "link-dead").symlink_to(outside_dead, target_is_directory=True)
        (run_a / "link-file").symlink_to(run_a / "notes.md")
        (run_a / "link-broken").symlink_to(self.root / "missing-target")
        (run_a / "empty-box").mkdir()
        _mark(run_a / "alpha-live", self.live)
        dead_custom = _mark(run_a / "custom-dead", GONE)
        dead_zebra = _mark(run_a / "zebra-dead", GONE)
        _mark(run_a / "broken-mark", "not-json")
        _mark(run_a / "bad-pid", {"pid": -1})
        link_mark = run_a / "link-mark"
        link_mark.mkdir()
        (link_mark / record.SCRATCH).symlink_to(outside_dead / record.SCRATCH)

        run_b = config.RUNS / "run-b"
        run_b.mkdir()
        (run_b / "task.md").write_text("task\n")
        dead_renamed = _mark(run_b / "renamed-work", GONE)

        expected = [
            {"action": "remove", "kind": "run-scratch", "path": str(folder)}
            for folder in (dead_custom, dead_zebra, dead_renamed)
        ]
        return run_a, run_b, expected

    def test_left_scratch_excludes_non_directories_and_skips_plain_file_mark_reads(self):
        run_a, run_b, expected = self.populate_runs()
        read_paths, opened_paths, scan_args = [], [], []
        real_read_json, real_reading, real_scandir = (
            retention.read_json, retention.reading, os.scandir,
        )

        def track_read_json(path):
            read_paths.append(Path(path))
            return real_read_json(path)

        def track_reading(path, directory=False):
            opened_paths.append((Path(path), directory))
            return real_reading(path, directory=directory)

        def track_scandir(target):
            scan_args.append(target)
            return real_scandir(target)

        with patch.object(retention, "read_json", side_effect=track_read_json), \
                patch.object(retention, "reading", side_effect=track_reading), \
                patch.object(os, "scandir", side_effect=track_scandir):
            found = list(gc.left_scratch())

        self.assertEqual(found, expected)
        if os.scandir in os.supports_fd:
            self.assertTrue(scan_args)
            self.assertTrue(all(isinstance(arg, int) for arg in scan_args))
            non_dirs = (
                run_a / "run.json", run_a / "log.txt", run_a / "notes.md",
                run_a / "fifo", run_a / "link-dead", run_a / "link-file",
                run_a / "link-broken", run_b / "task.md",
            )
            for entry in non_dirs:
                self.assertNotIn(entry / record.SCRATCH, read_paths)
                self.assertNotIn((entry / record.SCRATCH, False), opened_paths)
            for entry in (config.RUNS / "stray.txt", config.RUNS / "stray.pipe",
                          config.RUNS / "run-link"):
                self.assertNotIn((entry, True), opened_paths)
            self.assertEqual(
                read_paths,
                [folder / record.SCRATCH for folder in (
                    run_a / "alpha-live", run_a / "bad-pid", run_a / "broken-mark",
                    run_a / "custom-dead", run_a / "empty-box", run_a / "link-mark",
                    run_a / "zebra-dead", run_b / "renamed-work",
                )],
            )

    def test_unavailable_directory_type_fast_path_falls_back_to_usual_listing(self):
        _, _, expected = self.populate_runs()
        for exc in (NotImplementedError("no fd scandir"),
                    TypeError("scandir does not accept fd"),
                    OSError(errno.ENOSYS, "unsupported")):
            with self.subTest(exc=type(exc).__name__), \
                    patch.object(os, "scandir", side_effect=exc), \
                    patch.object(os, "listdir", wraps=os.listdir) as listdir:
                self.assertEqual(list(gc.left_scratch()), expected)
                self.assertGreater(listdir.call_count, 0)

    def test_uncertain_entry_type_never_suppresses_other_folders(self):
        run_dir = config.RUNS / "run-uncertain"
        run_dir.mkdir()
        dead_a = _mark(run_dir / "a-dead", GONE)
        dead_b = _mark(run_dir / "b-uncertain-dir", GONE)
        (run_dir / "c-uncertain-file").write_text("plain\n")
        (run_dir / "d-plain").write_text("plain\n")
        dead_e = _mark(run_dir / "e-dead", GONE)

        real_scandir = os.scandir
        uncertain = {"b-uncertain-dir", "c-uncertain-file"}

        class UncertainEntry:
            def __init__(self, entry):
                self._entry = entry
                self.name = entry.name

            def is_dir(self, *, follow_symlinks=True):
                if follow_symlinks:
                    raise AssertionError("must not follow symlinks")
                if self.name in uncertain:
                    raise OSError(errno.EIO, "uncertain entry type")
                return self._entry.is_dir(follow_symlinks=False)

        class WrappedScan:
            def __init__(self, inner):
                self._inner = inner

            def __enter__(self):
                return (UncertainEntry(entry) for entry in self._inner.__enter__())

            def __exit__(self, *args):
                return self._inner.__exit__(*args)

        read_paths = []
        real_read_json = retention.read_json

        def track_read_json(path):
            read_paths.append(Path(path))
            return real_read_json(path)

        with patch.object(os, "scandir", side_effect=lambda fd: WrappedScan(real_scandir(fd))), \
                patch.object(retention, "read_json", side_effect=track_read_json):
            found = list(gc.left_scratch())

        self.assertEqual(found, [
            {"action": "remove", "kind": "run-scratch", "path": str(folder)}
            for folder in (dead_a, dead_b, dead_e)
        ])
        self.assertNotIn(run_dir / "d-plain" / record.SCRATCH, read_paths)

    def test_preserves_no_atime_and_unreadable_directory_behavior(self):
        run_ok = config.RUNS / "run-ok"
        dead = _mark(run_ok / "renamed-dead", GONE)
        (run_ok / "plain.txt").write_text("plain\n")
        locked_child = run_ok / "locked-child"
        locked_child.mkdir()
        locked_child.chmod(0o000)
        self.addCleanup(locked_child.chmod, 0o700)

        locked_run = config.RUNS / "run-locked"
        locked_run.mkdir()
        locked_run.chmod(0o000)
        self.addCleanup(locked_run.chmod, 0o700)

        for directory in (config.RUNS, run_ok):
            info = directory.stat()
            os.utime(directory, (1_000_000, info.st_mtime))
        before = {directory: directory.stat().st_atime_ns for directory in (config.RUNS, run_ok)}

        expected = [{"action": "remove", "kind": "run-scratch", "path": str(dead)}]
        self.assertEqual(list(gc.left_scratch()), expected)
        for directory, atime in before.items():
            self.assertEqual(directory.stat().st_atime_ns, atime)

        with patch.object(os, "scandir", side_effect=NotImplementedError):
            self.assertEqual(list(gc.left_scratch()), expected)
        for directory, atime in before.items():
            self.assertEqual(directory.stat().st_atime_ns, atime)

        with patch.object(retention, "reading", side_effect=OSError("no O_NOATIME")):
            self.assertEqual(list(gc.left_scratch()), [])

    def test_what_a_killed_process_left_in_ak_s_temporary_folder_goes(self):
        left = _mark(config.TMP / "check-fix-api-1", GONE)
        _mark(config.TMP / "check-fix-api-2", self.live)
        _mark(config.TMP / "unknown", {})
        _mark(config.TMP / "no-pid", {"pid": None})
        (config.TMP / "lease").mkdir()      # no scratch: ak's own, which stays
        self.assertEqual([item["path"] for item in gc.left_scratch()], [str(left)])
        gc.clear_scratch(left)
        self.assertEqual(sorted(path.name for path in config.TMP.iterdir()),
                         ["check-fix-api-2", "lease", "no-pid", "unknown"])

    def test_a_live_maker_without_a_fingerprint_need_not_be_ak_run(self):
        run = config.RUNS / "fix-api"
        run.mkdir()
        with patch.object(host, "boot_id", return_value=None):
            self.enterContext(record.scratch(config.TMP, prefix="lend-"))
            folder = self.enterContext(record.scratch(run))
            Path(folder, record.SCRATCH).unlink()
        self.assertEqual(list(gc.left_scratch()), [])
        self.assertTrue(gc.scratch_lives(run))

    def test_a_scratch_name_in_a_task_does_not_make_its_output_scratch(self):
        run = config.RUNS / "fix-api"
        run.mkdir()
        with patch.object(record, "process_owner", return_value=GONE), \
                record.scratch(config.TMP, prefix="setup-") as folder:
            name = Path(folder).name
        (config.TMP / f"worker-acme-inspect-{name}").mkdir()
        (run / f"attachment-{name}").mkdir()
        self.assertEqual(list(gc.left_scratch()), [])

    def test_a_maker_stopped_before_writing_its_mark_or_after_removing_it(self):
        child = os.fork()
        if not child:
            try:
                with patch.object(host, "process_identity", return_value={"boot": "one", "ticks": 150}), \
                        record.scratch(config.TMP) as folder:
                    Path(folder, "payload").touch()
                    Path(folder, record.SCRATCH).unlink()
                    with patch.object(Path, "write_text", side_effect=lambda *a: os._exit(0)), \
                            record.scratch(config.TMP):
                        pass
            finally:
                os._exit(1)
        self.assertEqual(os.waitpid(child, 0), (child, 0))
        with patch.object(host, "alive", return_value=True), \
                patch.object(host, "process_identity", return_value={"boot": "two", "ticks": 150}):
            found = list(gc.left_scratch())
        self.assertEqual(len(found), 2)
        for item in found:
            gc.clear_scratch(Path(item["path"]))
        self.assertEqual(list(config.TMP.iterdir()), [])

    def test_a_failed_removal_keeps_the_makers_birth_until_the_next_collection(self):
        run = config.RUNS / "fix-api"
        run.mkdir()
        with patch.object(host, "process_identity", return_value={"boot": "a+b", "ticks": 100}):
            cache = self.enterContext(record.scratch(config.TMP, prefix="update-npm-"))
            folder = self.enterContext(record.scratch(run))
            for path in (cache, folder):
                with patch.object(os, "rmdir", side_effect=OSError(errno.ENOTEMPTY, "late write")), \
                        self.assertRaises(OSError):
                    gc.clear_scratch(Path(path))
            self.assertTrue(gc.scratch_lives(run))
            self.assertEqual(list(gc.left_scratch()), [])
        with patch.object(host, "process_identity", return_value={"boot": "a+b", "ticks": 150}):
            self.assertFalse(gc.scratch_lives(run))
            self.assertEqual({item["path"] for item in gc.left_scratch()}, {cache, folder})

    def test_scratch_lives_stays_unchanged(self):
        outside_live = _mark(self.root / "outside-live", self.live)
        run_dir = config.RUNS / "run-lives"
        run_dir.mkdir()
        (run_dir / "notes.txt").write_text("plain\n")
        os.mkfifo(run_dir / "fifo")
        (run_dir / "empty").mkdir()
        (run_dir / "link-live").symlink_to(outside_live, target_is_directory=True)
        _mark(run_dir / "dead-only", GONE)

        with patch.object(os, "scandir", side_effect=AssertionError("scratch_lives uses listdir")):
            self.assertFalse(gc.scratch_lives(run_dir))
            _mark(run_dir / "custom-live", self.live)
            self.assertTrue(gc.scratch_lives(run_dir))


if __name__ == "__main__":
    unittest.main()
