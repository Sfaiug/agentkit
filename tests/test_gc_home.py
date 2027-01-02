"""Nothing in ak's home outlives its use.

At its top, anything not ak's own goes a week after its last change; a task file, and a file
fetched from the Mac, 30 days after theirs.  Offline: HOME, the Mac bridge's folder and /proc
are the fixture's.  The clock moves forward to age files, since utime cannot backdate an
inode's change time.
"""

from contextlib import redirect_stdout
import errno
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, file_blocks, gc, job as jobs, macbridge, orch, record, retention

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

    def planned(self, *, automatic=False):
        return {item["path"] for item in gc.gc_plan(automatic=automatic)
                if item["kind"] == "home-entry"}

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

    def test_tasks_and_inbox_files_opened_after_the_first_removal_stay(self):
        first = self.made(config.HOME / "tasks" / "a.md")
        task = self.made(config.HOME / "tasks" / "b.md")
        fetched = self.made(macbridge.home() / "inbox" / "image.png")
        self.now += 31 * DAY

        def report(line):
            if str(first) in line and not first.exists():
                self.holds(task)
                self.holds(fetched)

        self.assertEqual(self.planned(automatic=True), {str(first), str(task), str(fetched)})
        self.assertEqual(gc.gc(report, automatic=True), [str(first)])
        self.assertTrue(task.exists())
        self.assertTrue(fetched.exists())

    def test_a_task_opened_while_removing_its_project_stays(self):
        project = config.HOME / "tasks" / "acme"
        tasks = [self.made(project / name) for name in ("draft.md", "fix.md")]
        self.now += 31 * DAY
        self.assertEqual(self.planned(automatic=True), {str(project)})
        unlink = os.unlink

        def after_unlink(*args, **kwargs):
            unlink(*args, **kwargs)
            remaining = [task for task in tasks if task.exists()]
            if len(remaining) == 1:
                self.holds(remaining[0])

        said = []
        with patch.object(os, "unlink", after_unlink):
            removed = gc.gc(said.append, automatic=True)
        gone = [str(task) for task in tasks if not task.exists()]
        self.assertEqual(len(gone), 1)
        self.assertEqual(removed, gone)
        line = f"gc: remove home-entry {gone[0]}"
        self.assertIn(line, said)
        self.assertIn(line, (config.STATE / "gc.log").read_text())

    def test_a_failed_rmdir_still_reports_what_was_removed_inside(self):
        project = config.HOME / "tasks" / "acme"
        task = self.made(project / "drafts" / "fix.md")
        self.now += 31 * DAY
        rmdir = os.rmdir

        def refuse_project(name, **kwargs):
            if name == project.name:
                raise PermissionError("busy")
            rmdir(name, **kwargs)

        said = []
        with patch.object(os, "rmdir", refuse_project):
            removed = gc.gc(said.append)
        self.assertFalse(task.parent.exists())
        self.assertTrue(project.exists())
        self.assertEqual(removed, [str(task), str(task.parent)])
        for path in removed:
            self.assertIn(f"gc: remove home-entry {path}", said)
        self.assertIn(f"gc: kept {project}: busy", said)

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
             "agentkit", "bin", "adapters", "hooks", "tools", "install.sh"],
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
        real_remove = retention.remove_tmp_file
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
                    backup = self.made(config.HOME / "tasks" / f"old-{code}-{mode}.md", "x" * 8192)
                    kept = (self.made(config.HOME / "tasks" / f"aaa-kept-{code}-{mode}.md", "y" * 64)
                            if mode == "still-full" else None)
                    self.now += 31 * DAY
                    self.assertTrue(gc.disk_pressure() and gc.gc_due())
                    self.assertIn(str(backup), self.planned(automatic=True))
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
                            patch.object(retention, "remove_tmp_file", side_effect=remove_path):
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
        backup = self.made(config.HOME / "tasks" / "old-protected.md", "x" * 8192)
        self.now += 31 * DAY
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
        real_remove = retention.remove_tmp_file

        def remove_then_link(path, *args, **kwargs):
            done = real_remove(path, *args, **kwargs)
            if path == backup:
                (config.STATE / "gc.json").symlink_to(target)
            return done

        with patch.object(config, "_write_json",
                          side_effect=lambda p, *a, **kw: (_ for _ in ()).throw(
                              OSError(errno.ENOSPC, "No space left on device"))
                          if p.name == "gc.json" and backup.exists() else real_write(p, *a, **kw)), \
                patch.object(retention, "remove_tmp_file", side_effect=remove_then_link):
            removed = gc.gc(lambda _: None, automatic=True)
        self.assertIn(str(backup), removed)
        self.assertFalse(backup.exists())
        self.assertTrue((config.STATE / "gc.json").is_symlink())
        self.assertEqual(target.read_text(), "keep")
        (config.STATE / "gc.json").unlink()

    def test_automatic_collection_only_takes_managed_home_entries_without_walking_unknown_folders(self):
        top_unknown = self.made(config.HOME / "field-notes.txt", "unique")
        nested_unknown = self.made(config.HOME / "acme" / "draft.txt", "unique")
        idle_unknown = self.made(config.HOME / "scratch" / "old.txt", "unique")
        tasks = config.HOME / "tasks"
        inbox = macbridge.home() / "inbox"
        old_task = self.made(tasks / "old.md")
        project_old = self.made(tasks / "acme" / "old-task.md")
        queued = self.made(tasks / "acme" / "queued.md")
        held_task = self.made(tasks / "acme" / "held.md")
        gone_project = self.made(tasks / "widget" / "task.md")
        old_inbox = self.made(inbox / "abc.png")
        held_inbox = self.made(inbox / "held.png")
        jobs.save_job(self.made(config.JOBS / "job-1" / "log.txt").parent, {
            "tasks": [{"name": "queued", "state": "queued", "task_file": str(queued)}]})
        self.holds(held_task)
        self.holds(held_inbox)
        self.now += 20 * DAY
        recent_task = self.made(tasks / "acme" / "new-task.md")
        self.now += 11 * DAY
        recent_unknown = self.made(config.HOME / "acme" / "current.txt", "keep")

        expected_auto = {str(old_task), str(project_old), str(gone_project.parent), str(old_inbox)}
        expected_manual = expected_auto | {str(top_unknown), str(nested_unknown),
                                           str(idle_unknown.parent)}
        listed = []
        real_listdir = gc.tmp_listdir

        def record_listdir(path):
            listed.append(Path(path))
            return real_listdir(path)

        with patch.object(gc, "tmp_listdir", side_effect=record_listdir):
            auto_items = [i for i in gc.gc_plan(automatic=True) if i["kind"] == "home-entry"]
        self.assertEqual({i["path"] for i in auto_items}, expected_auto)
        self.assertNotIn(config.HOME, listed)
        self.assertNotIn(config.HOME / "acme", listed)
        self.assertNotIn(config.HOME / "scratch", listed)

        manual_items = [i for i in gc.gc_plan(automatic=False) if i["kind"] == "home-entry"]
        self.assertEqual({i["path"] for i in manual_items}, expected_manual)

        with patch.object(gc, "gc_candidates", return_value=iter(manual_items)):
            removed = gc.gc(lambda _: None, automatic=True)
        self.assertEqual(set(removed), expected_auto)
        for path in (top_unknown, nested_unknown, idle_unknown):
            self.assertEqual(path.read_text(), "unique")
        for path in (recent_unknown, recent_task, queued, held_task, held_inbox, tasks, inbox):
            self.assertTrue(path.exists(), path)

    def test_home_entry_recheck_rejects_roots_traversal_and_unsafe_locations(self):
        tasks = config.HOME / "tasks"
        inbox = macbridge.home() / "inbox"
        unknown = self.made(config.HOME / "field-notes.txt", "unique")
        old_task = self.made(tasks / "sub" / "old.md", "keep")
        old_inbox = self.made(inbox / "old.png", "keep")
        req = self.made(macbridge.home() / "requests" / "req", "keep")
        own_state = self.made(config.STATE / "keep.json", "keep")
        outside = self.made(self.root / "outside.txt", "keep")
        target_dir = self.made(self.root / "target-dir" / "old.txt", "keep").parent
        link_file = tasks / "link.md"
        link_file.symlink_to(outside)
        link_dir = tasks / "sublink"
        link_dir.symlink_to(target_dir)
        hard_other = self.made(self.root / "hard-other.md", "keep")
        hard_task = tasks / "hard.md"
        os.link(hard_other, hard_task)
        self.now += 22 * DAY
        fresh_task = self.made(tasks / "fresh.md", "keep")
        self.now += 9 * DAY

        def item(path, age=gc.GC_AGE):
            return {"action": "remove", "kind": "home-entry", "path": str(path), "age": age,
                    "why": "stale"}

        rejected = [
            item(config.HOME),
            item(tasks),
            item(inbox),
            item(f"{tasks}/."),
            item(f"{tasks}/../field-notes.txt"),
            item(f"{tasks}/sub/../old.md"),
            item(f"{inbox}/../requests/req"),
            item("tasks/sub/old.md"),
            item(outside),
            item(own_state),
            item(link_file),
            item(link_dir / "old.txt"),
            item(hard_task),
            item(fresh_task, age=gc.GC_AGE),
        ]
        self.assertTrue(gc.gc_due())
        pending = iter(rejected)
        with patch.object(gc, "gc_candidates", return_value=pending):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        self.assertIsNone(next(pending, None))
        for path in (unknown, old_task, old_inbox, req, own_state, outside,
                     target_dir / "old.txt", hard_task, fresh_task, tasks, inbox):
            self.assertTrue(path.exists(), path)
        self.assertTrue(link_file.is_symlink() and link_dir.is_symlink())

        # Even in manual mode, roots, parent traversal, ak's own names and unsafe entries stay.
        pending = iter(rejected)
        with patch.object(gc, "gc_candidates", return_value=pending):
            self.assertEqual(gc.gc(lambda _: None, automatic=False), [])
        self.assertIsNone(next(pending, None))
        for path in (unknown, old_task, old_inbox, req, own_state, outside,
                     target_dir / "old.txt", hard_task, fresh_task, tasks, inbox):
            self.assertTrue(path.exists(), path)

        # A managed root replaced by a symlink is neither walked nor accepted on recheck.
        old_inbox.unlink()
        inbox.rmdir()
        inbox.symlink_to(target_dir)
        listed = []
        real_listdir = gc.tmp_listdir
        with patch.object(gc, "tmp_listdir",
                          side_effect=lambda p: (listed.append(Path(p)), real_listdir(p))[1]):
            self.assertNotIn(str(inbox / "old.txt"), self.planned(automatic=True))
            self.assertNotIn(str(inbox / "old.txt"), self.planned(automatic=False))
        self.assertNotIn(inbox, listed)
        self.now += DAY + 1
        self.assertTrue(gc.gc_due())
        pending = iter([item(inbox / "old.txt", age=gc.RUN_DIR_AGE)])
        with patch.object(gc, "gc_candidates", return_value=pending):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        self.assertIsNone(next(pending, None))
        self.assertTrue((target_dir / "old.txt").exists())

    def test_concurrent_file_created_during_final_directory_check_keeps_directory(self):
        for label, folder in (("tasks", config.HOME / "tasks" / "acme"),
                              ("inbox", macbridge.home() / "inbox" / "batch")):
            with self.subTest(folder=label):
                old = self.made(folder / "old.md", "old")
                self.now += 31 * DAY
                plan = [item for item in gc.gc_plan(automatic=True) if item["path"] == str(folder)]
                self.assertEqual(len(plan), 1)
                draft = folder / "draft.md"
                created = []
                real_listdir = gc.tmp_listdir

                def listing(path):
                    names = real_listdir(path)
                    if path == folder and not created:
                        created.append(self.made(draft, "new work"))
                    return names

                with patch.object(gc, "gc_candidates", return_value=iter(plan)), \
                        patch.object(gc, "tmp_listdir", listing):
                    removed = gc.gc(lambda _: None, automatic=True)
                self.assertEqual(removed, [])
                self.assertEqual(draft.read_text(), "new work")
                self.assertEqual(old.read_text(), "old")

    def test_concurrent_file_created_in_already_scanned_subdir_keeps_directory(self):
        project = config.HOME / "tasks" / "acme"
        first = self.made(project / "a" / "old.md", "old")
        second = self.made(project / "b" / "old.md", "old")
        self.now += 31 * DAY
        plan = gc.gc_plan(automatic=True)
        self.assertEqual({item["path"] for item in plan}, {str(project)})
        seen, created = [], []
        real_listdir = gc.tmp_listdir

        def listing(path):
            names = real_listdir(path)
            if path in (first.parent, second.parent):
                seen.append(path)
                if len(seen) == 2 and not created:
                    target = seen[0] / "draft.md"
                    created.append(self.made(target, "new work"))
            return names

        with patch.object(gc, "gc_candidates", return_value=iter(plan)), \
                patch.object(gc, "tmp_listdir", listing):
            removed = gc.gc(lambda _: None, automatic=True)
        self.assertEqual(removed, [])
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].read_text(), "new work")
        self.assertTrue(first.exists() and second.exists())

    def test_concurrent_save_or_edit_after_final_check_never_loses_new_work(self):
        # A draft saved right as the final scan returns, before any deletion, keeps both
        # the new draft and the original files in tasks and Mac inbox folders.
        roots = [config.HOME / "tasks" / "acme", macbridge.home() / "inbox" / "batch"]
        old_files = [self.made(folder / "old.md", "old") for folder in roots]
        self.now += 31 * DAY
        plan = gc.gc_plan(automatic=True)
        real_scan = gc.tmp_tree_newest
        saved = []

        def save_after_scan(path, **kw):
            result = real_scan(path, **kw)
            if path in roots and kw.get("observe"):
                saved.append(self.made(path / "draft.md", "arrived after recheck"))
            return result

        with patch.object(gc, "gc_candidates", return_value=iter(plan)), \
                patch.object(gc, "tmp_tree_newest", save_after_scan):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        self.assertEqual(len(saved), 2)
        for draft, old_file in zip(saved, old_files):
            self.assertEqual(draft.read_text(), "arrived after recheck")
            self.assertEqual(old_file.read_text(), "old")

        # An in-place edit after the final check keeps the edited file and its directory.
        project, old = roots[0], old_files[0]
        saved[0].unlink()
        os.utime(project, (old.lstat().st_mtime, old.lstat().st_mtime))
        self.now += DAY
        plan = [item for item in gc.gc_plan(automatic=True) if item["path"] == str(project)]
        real_reading = retention.reading
        edited = []

        def edit_before_unlink(path, *args, **kwargs):
            if path == project and not edited:
                old.write_text("edited in place")
                os.utime(old, (self.now, self.now))
                edited.append(old)
            return real_reading(path, *args, **kwargs)

        with patch.object(gc, "gc_candidates", return_value=iter(plan)), \
                patch.object(retention, "reading", edit_before_unlink):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        self.assertEqual(old.read_text(), "edited in place")

        # Even a draft created mid-deletion (after old.md is unlinked, before rmdir) survives.
        self.now += 31 * DAY
        plan = [item for item in gc.gc_plan(automatic=True) if item["path"] == str(project)]
        late = project / "late-draft.md"
        real_unlink = os.unlink

        def create_during_unlink(name, *, dir_fd=None):
            real_unlink(name, dir_fd=dir_fd)
            if name == "old.md" and not late.exists():
                self.made(late, "saved mid-removal")

        with patch.object(gc, "gc_candidates", return_value=iter(plan)), \
                patch.object(os, "unlink", create_during_unlink):
            removed = gc.gc(lambda _: None, automatic=True)
        self.assertEqual(removed, [str(old)])
        self.assertEqual(late.read_text(), "saved mid-removal")
        self.assertTrue(project.is_dir())

    def test_replacing_a_stale_task_or_inbox_file_during_collection_keeps_the_new_file(self):
        # Replacement published after any stat/lstat/fstat read of the stale file, or during
        # fingerprint validation, survives beside its active sibling and is not reported removed.
        for label, folder in (("tasks", config.HOME / "tasks" / "acme"),
                              ("inbox", macbridge.home() / "inbox")):
            def attempt(at):
                target = self.made(folder / f"result-{at}.md", "stale")
                old = target.lstat()
                self.now += 31 * DAY
                keep = self.made(folder / f"keep-{at}.md", "active")
                incoming = self.made(self.root / f"incoming-{label}-{at}", "new report")
                saved = self.root / f"saved-{label}-{at}"
                reads = []
                raw = gc.remove_home_entry

                def watch(call):
                    def wrapped(*args, **kwargs):
                        info = call(*args, **kwargs)
                        if os.path.samestat(info, old):
                            reads.append(call.__name__)
                            if len(reads) == at:
                                try:
                                    target.rename(saved)
                                except FileNotFoundError:
                                    incoming.rename(target)
                                else:
                                    incoming.rename(target)
                        return info
                    return wrapped

                def inspect(*args, **kwargs):
                    with (patch.object(os, "stat", watch(os.stat)),
                          patch.object(os, "lstat", watch(os.lstat)),
                          patch.object(os, "fstat", watch(os.fstat))):
                        return raw(*args, **kwargs)

                with patch.object(gc, "remove_home_entry", inspect), \
                        patch.object(gc, "pack_repositories"):
                    removed = gc.gc(lambda _: None, automatic=True)
                self.assertEqual(keep.read_text(), "active")
                keep.unlink()
                if at == 0:
                    self.assertFalse(target.exists())
                    self.assertIn(str(target), removed)
                    incoming.unlink()
                else:
                    self.assertFalse(incoming.exists())
                    self.assertEqual(target.read_text(), "new report")
                    self.assertNotIn(str(target), removed)
                    target.unlink()
                    saved.unlink(missing_ok=True)
                return len(reads)

            with self.subTest(folder=label, trigger="stat"):
                count = attempt(0)
                self.assertGreater(count, 0)
                for at in range(1, count + 1):
                    attempt(at)

            with self.subTest(folder=label, trigger="fingerprint"):
                target = self.made(folder / "task.md", "stale")
                self.now += 31 * DAY
                keep = self.made(folder / "keep-fp.md", "active")
                incoming = self.made(self.root / f"incoming-fp-{label}", "fresh task")
                saved = self.root / f"saved-fp-{label}"
                check = retention.fingerprint

                def publish(path):
                    result = check(path)
                    if path == target and not saved.exists():
                        target.rename(saved)
                        incoming.rename(target)
                    return result

                with patch.object(retention, "fingerprint", publish), \
                        patch.object(gc, "pack_repositories"):
                    removed = gc.gc(lambda _: None, automatic=True)
                self.assertTrue(saved.exists())
                self.assertEqual(target.read_text(), "fresh task")
                self.assertNotIn(str(target), removed)
                self.assertEqual(keep.read_text(), "active")
                target.unlink()
                keep.unlink()
                saved.unlink()

            with self.subTest(folder=label, trigger="late-writer"):
                busy = self.made(folder / "busy.md", "stale\n")
                idle = self.made(folder / "idle.md", "stale\n")
                self.now += 31 * DAY
                keep = self.made(folder / "keep-writer.md", "active")
                writer = []
                check = retention.fingerprint

                def open_writer(path):
                    result = check(path)
                    if path == busy and not writer:
                        writer.append(self.stack.enter_context(busy.open("a")))
                    return result

                with patch.object(retention, "fingerprint", open_writer), \
                        patch.object(gc, "pack_repositories"):
                    removed = gc.gc(lambda _: None, automatic=True)
                self.assertEqual(len(writer), 1)
                self.assertIn(str(idle), removed)
                self.assertFalse(idle.exists())
                self.assertNotIn(str(busy), removed)
                writer[0].write("appended\n")
                writer[0].flush()
                self.assertEqual(busy.read_text(), "stale\nappended\n")
                writer[0].close()
                busy.unlink()
                keep.unlink()

    def scratch_run(self, name, age, *, work=..., payload=b"output\n", **extra):
        directory = config.RUNS / name
        directory.mkdir(parents=True, exist_ok=True)
        workspace = config.WORK / name if work is ... else work
        if workspace is not None and payload is not None:
            workspace.mkdir(parents=True, exist_ok=True)
            (workspace / "summary.txt").write_bytes(payload)
        when = self.now - age
        state = {"run_id": name, "title": name, "state": "pass", "verdict": "PASS",
                 "scratch": True, "repo": None,
                 "worktree": str(workspace) if workspace is not None else None,
                 "launched_session": None, "started_at": when, "finished_at": when,
                 "pid": 99999999, "process_identity": None, "rounds": 1, **extra}
        record.save_state(directory, state)
        (directory / "result.md").write_text("result\n")
        return directory, workspace

    def preview(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(gc.cmd_gc(list(argv)), 0)
        return out.getvalue()

    def checkout(self, name, state, age=DAY, **extra):
        wt = config.WT / name
        wt.mkdir()
        fields = dict(repo=str(self.root), worktree=str(wt), merged=False,
                      started_at=self.now - age - 60, finished_at=self.now - age)
        self.ended(name, owner=None, state=state, **(fields | extra))
        return wt

    def test_automatic_preview_explains_only_retained_checkouts_and_excludes_their_data(self):
        stopped = self.checkout("later", "stopped", 2 * DAY, stop_kept=True)
        pending = self.checkout("pending", "pass", 3600, merge_note="private\nmessage")
        failed = self.checkout("fix", "fail", handed_back=True, rounds=1, round_summaries=[{}])
        blocked = self.checkout("question", "blocked", finished_at=None, error="private")
        error = self.checkout("broken", "error", checkout_kept=True, finished_at=self.now + DAY)
        selected = self.checkout("done", "fail", handed_back=True)
        self.checkout("unrelated", "stopped", worktree=str(stopped))
        self.checkout("wrong-id", "pass", run_id="pending")
        self.checkout("active", "running")
        self.checkout("scratch", "pass", scratch=True)
        self.checkout("old", "pass", 8 * DAY)
        (stopped / "notes").write_bytes(b"x" * 8192)
        data = selected / "output"
        data.write_bytes(b"y" * 4096)

        removal = f"gc: would remove ended-worktree {selected}"
        self.assertEqual(self.preview("--dry-run").splitlines(), [removal])
        lines = self.preview("--dry-run", "--automatic").splitlines()
        self.assertEqual(lines[0], removal)
        self.assertCountEqual(lines[1:-1], [
            f"gc: would keep worktree {stopped}: kept when the run stopped 2d ago",
            f"gc: would keep worktree {pending}: passed 1h ago, no merge recorded",
            f"gc: would keep worktree {failed}: run failed 1d ago",
            f"gc: would keep worktree {blocked}: run blocked",
            f"gc: would keep worktree {error}: run ended in error, could not save work"])
        self.assertIn(f"estimate of {data.stat().st_blocks * 512} bytes", lines[-1])
        self.assertEqual((stopped / "notes").read_bytes(), b"x" * 8192)

    def test_keep_lines_are_safe_on_a_strict_terminal_with_partial_records(self):
        self.checkout("caf\u00e9\n\x1b[31mred", "stopped", stop_kept="false", finished_at=True)
        with io.TextIOWrapper(io.BytesIO(), "ascii") as out, redirect_stdout(out):
            self.assertEqual(gc.cmd_gc(["--automatic", "--dry-run"]), 0)
            out.seek(0)
            kept, summary = out.read().splitlines()
        self.assertTrue(kept.endswith(r"/caf\xe9 red: run stopped"), kept)
        self.assertEqual(summary, "gc: no eligible artifacts")

    def test_automatic_preview_follows_selection_when_records_change_before_the_checkout_visit(self):
        gone = self.checkout("gone", "stopped", stop_kept=True)
        selected = self.checkout("selected", "blocked", handed_back=True)
        retry = self.checkout("retry", "error", 32 * DAY, finished_at=None, checkout_kept=True)
        retry_dir = config.RUNS / retry.name
        children = retention.children

        def change_records(path, **kw):
            if path == config.WT:
                for wt in (gone, selected):
                    (config.RUNS / wt.name / "run.json").unlink()
                record.save_state(retry_dir, {**record.read_state(retry_dir), "finished_at": self.now})
            return children(path, **kw)

        with patch.object(retention, "children", change_records):
            *actions, counts, estimate = self.preview("--automatic", "--dry-run").splitlines()
        self.assertCountEqual(actions, [
            f"gc: would remove ended-worktree {selected}",
            f"gc: would keep worktree {gone}: no run record, recent",
            f"gc: would retry saving old-run {retry_dir} and remove it only if the save succeeds"])
        self.assertTrue(counts.startswith("gc: worktrees kept without a run record"))
        self.assertTrue(counts.endswith(" 1 recent"))
        self.assertIn("incomplete estimate", estimate)

    def test_scratch_old_run_preview_shows_and_estimates_workspace_once(self):
        old_dir, old_work = self.scratch_run("old-output", 32 * DAY, payload=b"n" * 131072)
        _, young_work = self.scratch_run("young-output", DAY, payload=b"y" * 131072)
        # Hard-link a file between run dir and scratch output to verify single-estimate overlap.
        shared = old_work / "shared.bin"
        shared.write_bytes(b"s" * 16384)
        os.link(shared, old_dir / "shared.bin")

        for automatic in (False, True):
            items = [i for i in gc.gc_plan(automatic=automatic) if i["kind"] == "old-run"]
            self.assertEqual([i["path"] for i in items], [str(old_dir)])
            self.assertEqual(items[0].get("scratch_output"), str(old_work))
            self.assertNotIn("scratch_uncertain", items[0])

        scanned = []
        real_scandir = os.scandir

        def watch_scandir(target):
            if isinstance(target, int):
                scanned.append(os.fstat(target).st_ino)
            return real_scandir(target)

        with patch.object(file_blocks, "estimate", side_effect=AssertionError("manual estimate")), \
                patch.object(os, "scandir", side_effect=watch_scandir):
            plain = self.preview("--dry-run")
        self.assertNotIn(old_work.stat().st_ino, scanned)
        self.assertIn(f"gc: would remove old-run {old_dir}", plain)
        self.assertIn(f"gc: would also remove scratch output {old_work} with this run", plain)
        self.assertNotIn(str(young_work), plain)
        self.assertNotIn("estimate of", plain)

        expected, incomplete = file_blocks.estimate([
            {"action": "remove", "kind": "old-run", "path": str(p)} for p in (old_dir, old_work)])
        self.assertFalse(incomplete)
        self.assertGreaterEqual(expected, 131072 + 16384)
        with patch.object(file_blocks, "estimate", wraps=file_blocks.estimate) as est:
            auto = self.preview("--dry-run", "--automatic")
        est.assert_called_once()
        self.assertIn(f"gc: would remove old-run {old_dir}", auto)
        self.assertIn(f"gc: would also remove scratch output {old_work} with this run", auto)
        self.assertNotIn(str(young_work), auto)
        self.assertIn(f"gc: estimate of {expected} bytes of file data.", auto)
        self.assertNotIn("incomplete estimate", auto)
        self.assertEqual((old_work / "summary.txt").stat().st_size, 131072)

        # A retry_save item alongside a scratch old-run must still mark the estimate incomplete.
        plan = [*gc.gc_plan(automatic=True),
                {"action": "remove", "kind": "ended-worktree",
                 "path": str(config.WT / "retry"), "retry_save": True}]
        with patch.object(gc, "gc_plan", return_value=plan):
            mixed = self.preview("--dry-run", "--automatic")
        self.assertIn(f"gc: incomplete estimate of {expected} bytes of file data.", mixed)

        # Real collection performs no estimate scan and removes both via the single old-run item.
        with patch.object(file_blocks, "estimate", side_effect=AssertionError("real estimate")), \
                patch.object(gc, "pack_repositories"):
            removed = gc.gc(lambda _: None)
        self.assertEqual(removed, [str(old_dir)])
        self.assertFalse(old_dir.exists() or old_work.exists())
        self.assertTrue((young_work / "summary.txt").is_file())

    def test_scratch_old_run_preview_excludes_held_leftover_missing_unrelated_and_linked(self):
        big = b"x" * 131072
        held_dir, held_work = self.scratch_run("held", 32 * DAY, payload=big)
        self.holds(held_work / "summary.txt")

        left_dir, left_work = self.scratch_run("leftover", 32 * DAY, payload=big)
        config._write_json(config.STATE / "gc-leftovers.json", {str(left_work): self.now})

        miss_dir, miss_work = self.scratch_run("missing", 32 * DAY, payload=None)

        sibling = config.WORK / "other-owner"
        sibling.mkdir(parents=True)
        (sibling / "summary.txt").write_bytes(big)
        sib_dir, _ = self.scratch_run("wrong-id", 32 * DAY, work=sibling, payload=None)

        outside = self.root / "outside-work"
        outside.mkdir()
        (outside / "summary.txt").write_bytes(big)
        out_dir, _ = self.scratch_run("outside", 32 * DAY, work=outside, payload=None)

        not_scratch_dir, not_scratch_work = self.scratch_run(
            "not-scratch", 32 * DAY, payload=big, scratch=False)

        link_target = self.root / "link-target"
        link_target.mkdir()
        (link_target / "summary.txt").write_bytes(big)
        link_work = config.WORK / "linked"
        link_work.symlink_to(link_target)
        link_dir, _ = self.scratch_run("linked", 32 * DAY, work=link_work, payload=None)

        file_work = config.WORK / "plain-file"
        file_work.write_bytes(big)
        file_dir, _ = self.scratch_run("plain-file", 32 * DAY, work=file_work, payload=None)

        expected_runs = [left_dir, miss_dir, sib_dir, out_dir, not_scratch_dir, link_dir, file_dir]
        excluded_paths = [held_dir, held_work, left_work, miss_work, sibling, outside,
                          not_scratch_work, link_work, link_target, file_work]
        size, incomplete = file_blocks.estimate([
            {"action": "remove", "kind": "old-run", "path": str(d)} for d in expected_runs])
        self.assertFalse(incomplete)
        self.assertLess(size, 131072)

        for flags in (("--dry-run",), ("--dry-run", "--automatic")):
            out = self.preview(*flags)
            for run_dir in expected_runs:
                self.assertIn(f"gc: would remove old-run {run_dir}", out)
            for path in excluded_paths:
                self.assertNotIn(str(path), out)
            self.assertNotIn("scratch output", out)
            if "--automatic" in flags:
                self.assertIn(f"gc: estimate of {size} bytes of file data.", out)
                self.assertNotIn("incomplete estimate", out)

        # A symlinked ~/.agentkit/work root must also be excluded and never walked.
        real_work = self.root / "real-work"
        shutil.move(str(config.WORK), str(real_work))
        config.WORK.symlink_to(real_work)
        try:
            sym_dir, _ = self.scratch_run("under-link", 32 * DAY, work=config.WORK / "under-link",
                                          payload=None)
            (real_work / "under-link").mkdir()
            (real_work / "under-link" / "summary.txt").write_bytes(big)
            auto = self.preview("--dry-run", "--automatic")
            self.assertIn(f"gc: would remove old-run {sym_dir}", auto)
            self.assertNotIn("scratch output", auto)
            self.assertNotIn(str(config.WORK / "under-link"), auto)
        finally:
            config.WORK.unlink()
            shutil.move(str(real_work), str(config.WORK))

    def test_scratch_old_run_preview_warns_without_walking_uncertain_targets(self):
        big = b"z" * 131072
        d, w = self.scratch_run("uncertain", 32 * DAY, payload=big)
        run_size, incomplete = file_blocks.estimate([
            {"action": "remove", "kind": "old-run", "path": str(d)}])
        self.assertFalse(incomplete)
        self.assertLess(run_size, 131072)

        def check_uncertain(reason):
            scanned = []
            real_scandir = os.scandir

            def watch_scandir(target):
                scanned.append(os.fstat(target).st_ino if isinstance(target, int)
                               else os.stat(target).st_ino)
                return real_scandir(target)

            with patch.object(os, "scandir", side_effect=watch_scandir):
                plain = self.preview("--dry-run")
                auto = self.preview("--dry-run", "--automatic")
            self.assertNotIn(w.stat().st_ino, scanned)
            expected_line = f"gc: may also remove scratch output {w} with this run ({reason})"
            for out in (plain, auto):
                self.assertIn(f"gc: would remove old-run {d}", out)
                self.assertIn(expected_line, out)
                self.assertNotIn(f"would also remove scratch output {w}", out)
            self.assertNotIn("estimate of", plain)
            self.assertIn(f"gc: incomplete estimate of {run_size} bytes of file data.", auto)

        ledger = config.STATE / "gc-leftovers.json"
        ledger.write_text("{corrupt")
        try:
            check_uncertain("leftovers ledger unreadable")
        finally:
            ledger.unlink()

        state = record.read_state(d)
        record.save_state(d, {**state, "scratch": "yes"})
        try:
            check_uncertain("run record scratch flag is not a boolean")
        finally:
            record.save_state(d, state)

        real_lstat = os.lstat

        def deny_work(path, *args, **kwargs):
            if Path(path) == w:
                raise PermissionError(errno.EACCES, "denied")
            return real_lstat(path, *args, **kwargs)

        with patch.object(os, "lstat", side_effect=deny_work):
            check_uncertain("scratch output could not be inspected")

        # An external hard link inside a valid scratch workspace yields an incomplete estimate.
        outside = self.root / "kept-hardlink"
        os.link(w / "summary.txt", outside)
        auto = self.preview("--dry-run", "--automatic")
        self.assertIn(f"gc: would also remove scratch output {w} with this run", auto)
        self.assertIn(f"gc: incomplete estimate of {run_size} bytes of file data.", auto)


if __name__ == "__main__":
    unittest.main(verbosity=2)
