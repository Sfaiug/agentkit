"""Nothing in ak's home outlives its use.

At its top, anything not ak's own goes a week after its last change; a task file, and a file
fetched from the Mac, 30 days after theirs.  Offline: HOME, the Mac bridge's folder and /proc
are the fixture's.  The clock moves forward to age files, since utime cannot backdate an
inode's change time.
"""

from datetime import datetime
import errno
import json
import os
from pathlib import Path
import re
import subprocess
import time
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, gc, job as jobs, macbridge, notify, orch, retention

DAY = 86400
REPO = Path(__file__).resolve().parent.parent


class GcHome(Sandbox):
    def setUp(self):
        self.now = time.time() + 1
        super().setUp()
        self.stack.enter_context(patch.object(time, "time", side_effect=lambda: self.now))
        self.stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        self.stack.enter_context(patch.dict(os.environ, {"AGENTKIT_GC_DISK_PERCENT": "100",
                                                        "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        for name in ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG"):
            os.environ.pop(name, None)
        self.stack.enter_context(patch.object(retention, "unix_sockets", return_value=set()))
        self.proc = self.root / "proc"
        self.proc.mkdir()
        self.stack.enter_context(patch.object(retention, "process_dirs", self.proc.iterdir))
        self.stack.enter_context(patch.object(gc, "tmp_hidden_processes", return_value=None))

    def made(self, path, text="kept\n"):
        """A file at `path`, changed at the clock's now."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        for each in (path, path.parent):
            os.utime(each, (self.now, self.now))
        return path

    def holds(self, path):
        """A process of this user with `path` open."""
        proc = self.proc / str(1000 + len(list(self.proc.iterdir())))
        (proc / "fd").mkdir(parents=True)
        fields = ["S", "1", *(["0"] * 18)]
        fields[19] = "12345"
        (proc / "stat").write_text(f"{proc.name} (fixture) " + " ".join(fields))
        (proc / "status").write_text("Uid:\t" + "\t".join([str(os.getuid())] * 4) + "\n")
        (proc / "cmdline").write_bytes(b"fixture")
        (proc / "cwd").symlink_to(self.root)
        (proc / "fd" / "3").symlink_to(path)

    def planned(self):
        return {item["path"] for item in gc.gc_plan() if item["kind"] == "home-entry"}

    def test_a_stray_at_the_top_goes_a_week_after_its_last_change(self):
        notes = self.made(config.HOME / "handover" / "seat.md")
        backup = self.made(config.HOME / "rules.md-20260929")
        own = [self.made(config.HOME / name / "x") if name in ("bin", "tasks") else
               self.made(config.HOME / name) for name in ("bin", "config.tmp", "rules.md",
                                                         "history.db", "history.db-journal",
                                                         "history.db-wal", "history.lock", "tasks")]
        self.now += 6 * DAY
        self.made(config.HOME / "handover" / "today.md")
        self.now += 2 * DAY
        # a folder still in use loses only what nothing changed for a week
        self.assertEqual(self.planned(), {str(notes), str(backup)})
        self.now += 6 * DAY
        self.assertEqual(self.planned(), {str(notes.parent), str(backup)})
        removed = gc.gc(lambda _: None)
        self.assertEqual(set(removed) & {str(notes.parent), str(backup)},
                         {str(notes.parent), str(backup)})
        self.assertFalse(notes.parent.exists())
        self.assertFalse(backup.exists())
        for path in own:
            self.assertTrue(path.exists(), path)

    def test_old_task_files_go_after_thirty_days_and_new_ones_beside_them_stay(self):
        tasks = config.HOME / "tasks"
        old = self.made(tasks / "acme" / "old-task.md")
        shots = self.made(tasks / "acme" / "ref" / "hero.png")
        loose = self.made(tasks / "fix-api.md")
        gone_project = self.made(tasks / "widget" / "task.md")
        queued = self.made(tasks / "acme" / "queued.md")
        jobs.save_job(self.made(config.JOBS / "job-1" / "log.txt").parent, {
            "tasks": [{"name": "queued", "state": "queued", "task_file": str(queued)}]})
        self.now += 20 * DAY
        new = self.made(tasks / "acme" / "new-task.md")
        self.assertEqual(self.planned(), set())
        self.now += 11 * DAY
        self.assertEqual(self.planned(), {str(old), str(shots.parent), str(loose),
                                          str(gone_project.parent)})
        self.assertTrue(new.exists() and queued.exists())

    def test_a_file_fetched_from_the_mac_goes_thirty_days_after_it_came(self):
        inbox = macbridge.home() / "inbox"
        fetched = self.made(inbox / "0123456789abcdef.png")
        receipt = self.made(inbox / ".0123456789abcdef.ready")
        self.now += 29 * DAY
        self.assertEqual(self.planned(), set())
        self.now += 2 * DAY
        self.assertEqual(self.planned(), {str(fetched), str(receipt)})
        gc.gc(lambda _: None)
        self.assertFalse(fetched.exists())
        self.assertTrue(inbox.is_dir())

    def test_what_a_process_holds_stays_and_its_untouched_neighbours_go(self):
        held = self.made(config.HOME / "scripts" / "watch.sh")
        idle = self.made(config.HOME / "scripts" / "old.sh")
        self.holds(held)
        self.now += 8 * DAY
        self.assertEqual(self.planned(), {str(idle)})
        gc.gc(lambda _: None)
        self.assertTrue(held.exists())
        self.assertFalse(idle.exists())

    def test_a_process_whose_handles_cannot_be_read_keeps_everything(self):
        notes = self.made(config.HOME / "handover.md")
        (self.proc / "1234").mkdir()
        self.now += 8 * DAY
        self.assertEqual(self.planned(), set())
        gc.gc(lambda _: None)
        self.assertTrue(notes.exists())

    def test_every_name_ak_keeps_at_the_top_of_its_home_is_its_own(self):
        # A new folder of ak's own the collector does not know would go a week after it is
        # left unchanged: anything the code names directly under HOME is in config.OWN.
        pattern = r'HOME / "([A-Za-z0-9_.-]+)"|\.agentkit/([A-Za-z0-9_.-]+)'
        found = subprocess.run(
            ["git", "-C", str(REPO), "grep", "-h", "-o", "-I", "-E", pattern, "--",
             "agentkit", "bin", "adapters", "hooks", "tools", "templates", "install.sh"],
            capture_output=True, text=True).stdout.splitlines()
        names = {(match[1] or match[2]).rstrip(".")
                 for match in map(lambda line: re.fullmatch(pattern, line), found) if match}
        self.assertGreater(len(names), 5, names)
        self.assertEqual({name for name in names if name not in config.OWN}, set())

    def test_a_full_disk_is_collected_every_hour_and_any_other_every_day(self):
        for percent, wait in (("100", DAY), ("0", 3600)):
            with self.subTest(percent=percent), \
                    patch.dict(os.environ, {"AGENTKIT_GC_DISK_PERCENT": percent}):
                self.now += DAY + 1
                gc.gc(lambda _: None, automatic=True)
                self.now += wait - 1
                self.assertFalse(gc.gc_due())
                self.now += 2
                self.assertTrue(gc.gc_due())

    def test_a_disk_a_pass_leaves_short_pages_the_owner_once_a_day(self):
        self.now = datetime(2026, 1, 15, 12).timestamp()
        posts = []

        def post(payload, place, message, receipt):
            posts.append(payload["content"])
            receipt.update(status="pending" if len(posts) == 1 else "delivered")

        def sweep(free, total=100, hours=1):
            self.now += hours * 3600
            with patch.object(gc.host, "disk_use", return_value=((total - free) * 1024, total * 1024)):
                gc.gc(lambda _: None, automatic=True)
            events = (json.loads(path.read_text()) for path in notify.outbox().glob("*.json"))
            return [(event["status"], event["text"]) for event in events]

        with patch.dict(os.environ, {"AGENTKIT_GC_DISK_PERCENT": "85"}), \
                patch.object(notify, "post", side_effect=post):
            self.assertEqual(sweep(10), [])
            self.assertEqual(posts, [])
            pending = sweep(4)
            self.assertEqual(pending, [("pending", posts[0])])
            self.assertEqual(sweep(8), pending)
            self.assertEqual(len(posts), 1)
            with patch.object(notify, "installed_at", return_value=self.now):
                delivered = sweep(2, total=20)
                self.assertEqual(delivered, [("delivered", posts[1])])
                self.assertEqual(sweep(1, total=20), delivered)
            self.assertEqual(len(posts), 2)
            # Past local midnight, less than a day since delivery.
            both = sweep(3, hours=8)
            self.assertEqual(len(posts), 3)
            self.assertCountEqual(both, [("delivered", text) for text in posts[1:]])
            for free, text in zip((4, 2, 3), posts):
                self.assertIn(f"the disk of this machine is nearly full · {free} G free, "
                              "no run starts below 5 G while over 85% full", text)
            with patch.object(notify, "page", side_effect=OSError(errno.ENOSPC, "full")) as page:
                sweep(3)
            page.assert_called_once()

    def test_without_an_openable_state_dir_no_pass_runs_or_is_scheduled(self):
        stray = self.made(config.HOME / "handover.md")
        self.now += 8 * DAY
        config.STATE.rmdir()
        with patch.object(gc.subprocess, "Popen", side_effect=AssertionError("scheduled")):
            gc.schedule_gc(lambda _: None)
        self.assertEqual(gc.gc(lambda _: None), [])
        self.assertEqual(gc.sweep(lambda _: None), [])
        self.assertTrue(stray.exists())

    def test_capacity_errors_in_log_or_stamp_do_not_stop_freeing_space(self):
        real_write, real_open, real_record = config._write_json, Path.open, gc.record_gc
        real_remove = retention.remove
        errnos = [errno.ENOSPC]
        if hasattr(errno, "EDQUOT"):
            errnos.append(errno.EDQUOT)
        for code in errnos:
            for mode in ("stamp", "log", "both", "record-gc", "still-full"):
                with self.subTest(errno=code, mode=mode), \
                        patch.dict(os.environ, {"AGENTKIT_GC_DISK_PERCENT": "85"}), \
                        patch.object(gc.host, "disk_use", return_value=(100, 100)):
                    for name in ("gc.json", "gc.tmp", "gc.log", "gc.log.1"):
                        (config.STATE / name).unlink(missing_ok=True)
                    backup = self.made(config.HOME / f"old-{code}-{mode}", "x" * 8192)
                    kept = (self.made(config.HOME / f"aaa-kept-{code}-{mode}", "y" * 64)
                            if mode == "still-full" else None)
                    self.now += 8 * DAY
                    self.assertTrue(gc.disk_pressure() and gc.gc_due())
                    self.assertIn(str(backup), self.planned())
                    full = lambda: mode == "still-full" or backup.exists()
                    err = OSError(code, os.strerror(code))

                    def write_json(path, *args, **kwargs):
                        if path.name == "gc.json" and mode in ("stamp", "both", "still-full") and full():
                            path.with_suffix(".tmp").write_text("{")
                            raise err
                        return real_write(path, *args, **kwargs)

                    def open_path(path, *args, **kwargs):
                        if path.name == "gc.log" and mode in ("log", "both", "still-full") and full():
                            raise err
                        return real_open(path, *args, **kwargs)

                    def record_line(message):
                        if mode == "record-gc" and full():
                            raise err
                        return real_record(message)

                    def remove_path(path, *args, **kwargs):
                        if path == kept:
                            raise err
                        return real_remove(path, *args, **kwargs)

                    said = []
                    with patch.object(config, "_write_json", side_effect=write_json), \
                            patch.object(Path, "open", open_path), \
                            patch.object(gc, "record_gc", side_effect=record_line), \
                            patch.object(retention, "remove", side_effect=remove_path):
                        removed = gc.gc(said.append, automatic=True)
                    self.assertFalse(backup.exists())
                    self.assertIn(str(backup), removed)
                    self.assertIn("gc: automatic collection started", said)
                    self.assertFalse((config.STATE / "gc.tmp").exists())
                    if mode == "still-full":
                        self.assertTrue(kept.exists())
                        self.assertTrue(any(f"gc: kept {kept}:" in line for line in said))
                        self.assertTrue(gc.gc_due())
                        kept.unlink()
                    else:
                        self.assertFalse(gc.gc_due())
                        self.assertEqual(retention.read_json(config.STATE / "gc.json"),
                                         {"started_at": self.now, "packed_at": self.now})
                        self.assertIn(f"remove home-entry {backup}",
                                      (config.STATE / "gc.log").read_text())

    def test_unsafe_and_non_capacity_log_or_stamp_errors_still_decline_collection(self):
        real_write, real_open = config._write_json, Path.open
        backup = self.made(config.HOME / "old-protected", "x" * 8192)
        self.now += 8 * DAY
        target = self.root / "foreign-target"
        target.write_text("keep")
        for name in ("gc.json", "gc.tmp", "gc.log", "gc.log.1"):
            with self.subTest(symlink=name):
                link = config.STATE / name
                link.symlink_to(target)
                try:
                    said = []
                    self.assertEqual(gc.gc(said.append, automatic=True), [])
                    self.assertTrue(backup.exists())
                    self.assertEqual(target.read_text(), "keep")
                    self.assertEqual(said, [])
                finally:
                    link.unlink()
        for err in (PermissionError(errno.EACCES, "denied"), OSError(errno.EROFS, "read-only")):
            with self.subTest(stamp_err=err.errno), \
                    patch.object(config, "_write_json",
                                 side_effect=lambda p, *a, **kw: (_ for _ in ()).throw(err)
                                 if p.name == "gc.json" else real_write(p, *a, **kw)):
                self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
                self.assertTrue(backup.exists())
            with self.subTest(log_err=err.errno), \
                    patch.object(Path, "open",
                                 lambda p, *a, **kw: (_ for _ in ()).throw(err)
                                 if p.name == "gc.log" else real_open(p, *a, **kw)):
                self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
                self.assertTrue(backup.exists())
        # A symlink placed at gc.json before the post-pass retry is still refused.
        real_remove = retention.remove

        def remove_then_link(path, *args, **kwargs):
            real_remove(path, *args, **kwargs)
            if path == backup:
                (config.STATE / "gc.json").symlink_to(target)

        with patch.object(config, "_write_json",
                          side_effect=lambda p, *a, **kw: (_ for _ in ()).throw(
                              OSError(errno.ENOSPC, "No space left on device"))
                          if p.name == "gc.json" and backup.exists() else real_write(p, *a, **kw)), \
                patch.object(retention, "remove", side_effect=remove_then_link):
            removed = gc.gc(lambda _: None, automatic=True)
        self.assertIn(str(backup), removed)
        self.assertFalse(backup.exists())
        self.assertEqual(target.read_text(), "keep")
        (config.STATE / "gc.json").unlink()


if __name__ == "__main__":
    unittest.main(verbosity=2)
