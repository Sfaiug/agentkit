"""A repository TMPDIR directly under /var/tmp is collected even in automatic mode.

Offline: /tmp, /var/tmp, /proc and HOME are all fixture-owned. A TMPDIR that is
not a canonical path directly under /var/tmp is named once per pass and never
swept. Move the clock forward to age files; utime cannot backdate inode change
times.
"""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import time
import tracemalloc
import unittest
from unittest.mock import patch

from fixtures.sandbox import SHM, Sandbox
from agentkit import config, file_blocks, gc, orch, retention

DAY = 86400


class GcRepoTmp(Sandbox):
    def setUp(self):
        self.now = time.time()
        super().setUp(directory=SHM)
        self.stack.enter_context(patch.object(time, "time", side_effect=lambda: self.now))
        self.stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        self.stack.enter_context(patch.dict(os.environ, {
            "AK_HOST_READINGS": '{"disk_used_mb": 0, "disk_free_mb": 1000}',
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        for name in ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG", "CLAUDE_CONFIG_DIR"):
            os.environ.pop(name, None)
        self.stack.enter_context(patch.object(config, "JOBS", self.root / "jobs"))
        self.stack.enter_context(patch.object(retention, "unix_sockets", return_value=set()))
        self.tmp = self.root / "tmp-base"
        self.tmp.mkdir()
        self.stack.enter_context(patch.object(gc, "TMP_BASE", self.tmp))
        # Canonical spelling, or realpath would refuse the fixture values below.
        self.var_tmp = Path(os.path.realpath(self.root)) / "var-tmp"
        self.var_tmp.mkdir()
        self.stack.enter_context(patch.object(gc, "VAR_TMP_BASE", self.var_tmp))
        self.proc = self.root / "proc"
        self.proc.mkdir()
        self.stack.enter_context(patch.object(retention, "process_dirs", self.proc.iterdir))
        self.stack.enter_context(
            patch.object(gc, "tmp_hidden_processes", return_value=None))

    def process(self, args=("fixture",), cwd=None, opened=(), uid=None, pid=None):
        proc = self.proc / str(pid or 1000 + len(list(self.proc.iterdir())))
        (proc / "fd").mkdir(parents=True)
        fields = ["S", "1", *(["0"] * 18)]
        fields[6], fields[19] = "0", "12345"
        (proc / "stat").write_text(f"{proc.name} (fixture) " + " ".join(fields))
        uid = os.getuid() if uid is None else uid
        (proc / "status").write_text("Uid:\t" + "\t".join([str(uid)] * 4) + "\n")
        (proc / "cmdline").write_bytes(b"\0".join(os.fsencode(arg) for arg in args))
        (proc / "cwd").symlink_to(cwd or self.root)
        for index, path in enumerate(opened):
            (proc / "fd" / str(index)).symlink_to(path)
        return proc

    def touch(self, path):
        os.utime(path, (self.now, self.now), follow_symlinks=False)
        # utime advances ctime on the real clock. Count full days from that change.
        self.now = max(self.now, path.lstat().st_ctime)
        return path

    def repo(self, name, tmpdir):
        (config.ENV / f"{name}.env").write_text(f"TMPDIR={tmpdir}\n")

    def entry(self, base, name):
        path = base / name
        path.mkdir()
        (path / "inner").write_text("temp\n")
        self.touch(path / "inner")
        return self.touch(path)

    def planned(self):
        return {item["path"]: item for item in gc.gc_plan()
                if item["kind"] in ("tmp-entry", "repo-tmp")}

    def gc_out(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(gc.cmd_gc(list(argv)), 0)
        return out.getvalue()

    def test_stale_entry_goes_and_directory_itself_stays(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        old = self.entry(base, "old-dir")
        self.now += 3 * DAY
        plan = self.planned()
        self.assertEqual(set(plan), {str(old)})
        self.assertEqual(plan[str(old)]["kind"], "tmp-entry")
        dry = self.gc_out("--dry-run")
        self.assertIn(f"gc: would remove tmp-entry {old}: untouched for 3 days", dry)
        self.assertIn(f"gc: would remove tmp-entry {old}:", self.gc_out("--dry-run", "--automatic"))
        self.assertTrue(old.exists())
        removed = gc.gc(lambda _: None, automatic=True)
        logged = (config.STATE / "gc.log").read_text()
        self.assertIn(str(old), removed)
        self.assertFalse(old.exists())
        self.assertTrue(base.is_dir())
        self.assertEqual(logged.count(f"gc: remove tmp-entry {old}:"), 1)

    def test_open_entry_stays(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        held = self.entry(base, "held")
        nested = self.entry(base, "nested")
        self.process(cwd=held, opened=[nested / "inner"])
        self.now += 3 * DAY
        self.assertEqual(self.planned(), {})
        gc.gc(lambda _: None)
        self.assertTrue(held.is_dir())
        self.assertTrue(nested.is_dir())

    def test_lost_setting_spares_the_next_file_but_not_an_independent_repository(self):
        base = self.var_tmp / "ak-acme"
        other = self.var_tmp / "ak-beta"
        for name, folder in (("acme", base), ("beta", other)):
            folder.mkdir()
            self.repo(name, folder)
            for file in ("a", "b"):
                (folder / file).write_text("temp")
        self.now += 3 * DAY

        def retire(message):
            if f"gc: remove tmp-entry {base / 'a'}:" in message:
                (config.ENV / "acme.env").unlink()

        with patch.object(gc, "pack_repositories"):
            removed = gc.gc(retire, automatic=True)
        self.assertEqual(removed, [str(base / "a"), str(other / "a"), str(other / "b")])
        self.assertEqual((base / "b").read_text(), "temp")

    def nested_session(self):
        base = self.var_tmp / "ak-acme"
        project = base / f"claude-{os.getuid()}" / "acme"
        project.mkdir(parents=True)
        self.repo("acme", base)
        live = self.entry(project, "live")
        self.process(opened=[live / "inner"])
        return self.entry(project, "ended")

    def test_original_session_in_a_replaced_base_stays(self):
        target = self.nested_session()
        scratch = target.parents[1]
        base = scratch.parent
        first = self.entry(base, "a")
        before = retention.fingerprint(target)
        self.now += 3 * DAY

        def move(message):
            if f"gc: remove tmp-entry {first}:" in message:
                archived = base.rename(self.var_tmp / "archived")
                base.mkdir()
                (archived / scratch.name).rename(scratch)

        with patch.object(gc, "pack_repositories"):
            self.assertEqual(gc.gc(move, automatic=True), [str(first)])
        self.assertTrue((self.var_tmp / "archived").is_dir())
        self.assertEqual(retention.fingerprint(target), before)
        self.assertTrue((target / "inner").is_file())

    def test_setting_changes_between_children_of_one_session(self):
        target = self.nested_session()
        (target / "report").write_text("saved")
        self.now += 3 * DAY
        unlink = os.unlink

        def retire(name, *, dir_fd=None):
            unlink(name, dir_fd=dir_fd)
            if name in ("inner", "report"):
                self.repo("acme", self.var_tmp / "elsewhere")

        with patch.object(os, "unlink", retire), patch.object(gc, "pack_repositories"):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        self.assertEqual(len(list(target.iterdir())), 1)

    def test_retirement_during_the_last_file_lookup_stops_removal(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        target = base / "report"
        target.write_text("saved")
        self.now += 3 * DAY
        lookup = os.lstat

        def retire(name, *, dir_fd=None):
            info = lookup(name, dir_fd=dir_fd)
            if name == target.name and dir_fd is not None:
                self.repo("acme", self.var_tmp / "ak-beta")
            return info

        with patch.object(os, "lstat", retire), patch.object(gc, "pack_repositories"):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        self.assertEqual(config.repo_env("acme")["TMPDIR"], str(self.var_tmp / "ak-beta"))
        self.assertEqual(target.read_text(), "saved")

    def test_setting_lost_during_permission_retry_spares_the_file_and_restores_mode(self):
        target = self.nested_session()
        target.chmod(0o555)
        self.now += 3 * DAY
        chmod = os.fchmod
        env = config.ENV / "acme.env"

        def retire(fd, mode):
            chmod(fd, mode)
            if mode & 0o200:
                env.write_text("invalid")

        with patch.object(os, "fchmod", retire), patch.object(gc, "pack_repositories"):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        self.assertEqual(env.read_text(), "invalid")
        self.assertEqual(target.stat().st_mode & 0o777, 0o555)
        self.assertTrue((target / "inner").is_file())

    def test_save_during_final_setting_check_survives(self):
        session = self.nested_session()
        base = session.parents[2]
        direct = base / "log"
        direct.write_text("old")
        files = [direct, self.entry(base, "tree") / "inner", session / "inner"]
        self.now += 3 * DAY
        readlink, fingerprint = os.readlink, retention.fingerprint
        checking = None

        def location(*args, **kwargs):
            nonlocal checking
            name = readlink(*args, **kwargs)
            if Path(name) in files:
                checking = Path(name)
            return name

        def save(path):
            nonlocal checking
            result = fingerprint(path)
            if checking and path == config.ENV / "acme.env":
                checking.write_text("saved")
                checking = None
            return result

        with patch.object(os, "readlink", location), patch.object(retention, "fingerprint", save), \
                patch.object(gc, "pack_repositories"):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        for path in files:
            self.assertEqual(path.read_text(), "saved")

    def preview_entries(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        first = self.entry(base, "first")
        second = self.entry(base, "second")
        data = first / "data"
        data.write_bytes(b"x" * 16384)
        self.now += 3 * DAY
        plan = self.planned()
        self.assertEqual(set(plan), {str(first), str(second)})
        stable = sum((entry / "inner").stat().st_blocks for entry in (first, second)) * 512
        return data, second, [plan[str(first)], plan[str(second)]], stable

    def test_preview_excludes_a_direct_file_truncated_while_listing_the_next_entry(self):
        log = self.tmp / "log"
        log.write_bytes(b"x" * 16384)
        tree = self.entry(self.tmp, "tree")
        plan = [dict(kind="tmp-entry", action="remove", path=str(path)) for path in (log, tree)]
        stable = (tree / "inner").stat().st_blocks * 512
        self.assertEqual(file_blocks.estimate(plan), (stable + log.stat().st_blocks * 512, False))
        scan = os.scandir

        def truncate(fd):
            if os.path.samestat(os.fstat(fd), tree.stat()):
                log.write_bytes(b"")
            return scan(fd)

        with patch.object(os, "scandir", truncate):
            self.assertEqual(file_blocks.estimate(plan), (stable, True))
        self.assertEqual(log.stat().st_size, 0)

    def test_preview_requires_write_and_search_access_to_the_immediate_parent(self):
        tree = self.entry(self.tmp, "tree")
        held = tree / "inner"
        held.write_bytes(b"h" * 16384)
        good = self.entry(tree, "writable") / "inner"
        good.chmod(0o444)
        alias = self.tmp / "alias"
        size = good.stat().st_blocks * 512
        total = size + held.stat().st_blocks * 512
        self.assertGreater(total, size)

        def preview(*paths):
            return file_blocks.estimate([dict(kind="tmp-entry", action="remove", path=str(p)) for p in paths])

        self.assertEqual(preview(tree), (total, False))
        try:
            tree.chmod(0o555)
            self.assertEqual(preview(good), (size, False))
            self.assertEqual(preview(tree), (size, True))
            self.assertEqual(preview(held, good), (size, True))
            os.link(held, alias)
            self.assertEqual(preview(tree, alias), (size, True))
            self.assertEqual(preview(alias, held, good), (size, True))
            tree.chmod(0o666)
            self.assertEqual(preview(tree, alias), (0, True))
        finally:
            tree.chmod(0o700)
        self.assertEqual(preview(alias, held, good), (total, False))

    def test_preview_streams_empty_files_beside_one_allocation(self):
        base = self.var_tmp / "ak-acme"
        old = base / "old"
        old.mkdir(parents=True)
        self.repo("acme", base)
        stable = old / "stable"
        stable.write_bytes(b"x" * 8192)
        size = stable.stat().st_blocks * 512
        self.assertGreater(size, 0)
        self.now += 3 * DAY

        def peak(start, stop):
            for i in range(start, stop):
                (old / f"leaf-{i}").touch()
            plan = [self.planned()[str(old)]]
            tracemalloc.start()
            try:
                estimate = file_blocks.estimate(plan)
                used = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            self.assertEqual(estimate, (size, False))
            return used

        small = peak(0, 128)
        self.assertLessEqual(peak(128, 2048), 3 * small)

    def test_preview_checks_all_names_of_an_empty_shared_file(self):
        tree, direct, good = self.tmp / "tree", self.tmp / "direct", self.tmp / "good"
        tree.mkdir()
        direct.touch()
        alias = tree / "alias"
        os.link(direct, alias)
        good.write_bytes(b"g" * 8192)
        size = good.stat().st_blocks * 512

        def preview(*paths):
            return file_blocks.estimate([dict(kind="tmp-entry", action="remove", path=str(p)) for p in paths])

        self.assertEqual(preview(direct, tree, good), (size, False))
        self.assertEqual(preview(tree, direct, good), (size, False))
        self.assertEqual(preview(tree, good), (size, True))
        direct.rename(tree / "other")
        self.assertEqual(preview(tree, good), (size, False))
        opening = os.open
        hits = 0

        def allocate(name, flags, **kwargs):
            nonlocal hits
            if name == good.name:
                hits += 1
                if hits == 2:
                    alias.write_bytes(b"x" * 16384)
            return opening(name, flags, **kwargs)

        with patch.object(os, "open", allocate):
            self.assertEqual(preview(tree, good), (size, True))
        self.assertGreater(alias.stat().st_blocks, 0)

    def test_preview_reserves_watches_for_other_applications(self):
        tree = self.tmp / "tree"
        tree.mkdir()
        for i in range(128):
            (tree / str(i)).write_bytes(b"x")
        plan = [dict(kind="tmp-entry", action="remove", path=str(tree))]
        size = sum(p.stat().st_blocks * 512 for p in tree.iterdir())
        with patch.object(Path, "read_text", return_value="256"):
            partial, incomplete = file_blocks.estimate(plan)
        self.assertTrue(incomplete)
        self.assertGreater(partial, 0)
        self.assertLess(partial, size)
        with patch.object(Path, "read_text", return_value="8192"):
            self.assertEqual(file_blocks.estimate(plan), (size, False))

    def test_preview_excludes_a_link_saved_outside_both_entries(self):
        data, second, plan, stable = self.preview_entries()
        scan = os.scandir

        def publish(fd):
            if os.path.samestat(os.fstat(fd), second.stat()):
                os.link(data, self.root / "saved")
            return scan(fd)

        with patch.object(os, "scandir", publish):
            self.assertEqual(file_blocks.estimate(plan), (stable, True))
        self.assertEqual(data.stat().st_nlink, 2)

    def test_preview_watches_listed_files_through_the_last_lookup(self):
        data, second, plan, stable = self.preview_entries()
        good = second / "good"
        (second / "inner").rename(good)
        saved = self.root / "saved"
        opening = os.open

        def change(name, flags, **kwargs):
            nonlocal hits
            if name == good.name:
                hits += 1
                if hits == 2:
                    action()
            return opening(name, flags, **kwargs)

        for action in (lambda: os.link(data, saved), lambda: data.write_bytes(b""),
                       lambda: data.rename(saved)):
            hits = 0
            data.write_bytes(b"x" * 16384)
            with patch.object(os, "open", change):
                self.assertEqual(file_blocks.estimate(plan), (stable, True))
            self.assertEqual(hits, 2)
            saved.unlink(missing_ok=True)

    def test_preview_watches_listed_files_through_shared_name_checks(self):
        data, second, plan, _ = self.preview_entries()
        copy = second / "copy"
        os.link(second / "inner", copy)
        saved = self.root / "saved"
        opening = os.open
        seen = False

        def publish(name, flags, **kwargs):
            nonlocal seen
            if name == copy.name:
                if seen:
                    os.link(data, saved)
                    os.link(data, self.root / "new")
                    os.replace(self.root / "new", copy)
                seen = True
            return opening(name, flags, **kwargs)

        with patch.object(os, "open", publish):
            estimate = file_blocks.estimate(plan)
        self.assertTrue(saved.samefile(data))
        self.assertEqual(estimate, ((data.parent / "inner").stat().st_blocks * 512, True))

    def test_preview_watches_direct_files_through_shared_name_checks(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        log = base / "log"
        log.write_bytes(b"x" * 16384)
        self.touch(log)
        tree = base / "tree"
        tree.mkdir()
        good = tree / "good"
        good.write_bytes(b"g" * 4096)
        self.touch(good)
        self.touch(tree)
        self.now += 3 * DAY
        plan = self.planned()
        self.assertEqual(set(plan), {str(log), str(tree)})
        os.link(good, tree / "second")
        saved = self.root / "saved"
        lookup = os.lstat
        calls = 0

        def save(name, **kwargs):
            nonlocal calls
            if name == "second":
                calls += 1
                if calls == 3:
                    os.link(log, saved)
            return lookup(name, **kwargs)

        with patch.object(os, "lstat", save):
            estimate = file_blocks.estimate([plan[str(log)], plan[str(tree)]])
        self.assertTrue(saved.samefile(log))
        self.assertEqual(estimate, (good.stat().st_blocks * 512, True))

    def test_preview_rejects_a_file_moved_to_a_direct_input_after_a_marker(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        first = self.entry(base, "first")
        second = base / "second"
        second.write_text("temp\n")
        self.now += 3 * DAY
        plan = self.planned()
        lookup = os.lstat

        def move(name, **kwargs):
            if name == second.name and (first / "inner").exists():
                (first / "marker").touch()
                (first / "inner").replace(second)
            return lookup(name, **kwargs)

        with patch.object(os, "lstat", move):
            estimate = file_blocks.estimate([plan[str(first)], plan[str(second)]])
        self.assertFalse((first / "inner").exists())
        self.assertEqual(estimate, (0, True))

    def test_preview_remembers_a_single_link_even_if_its_name_disappears(self):
        data, second, plan, stable = self.preview_entries()
        original = data.stat()
        copy = second / "copy"
        lookup = os.fstat

        def move(fd):
            info = lookup(fd)
            if os.path.samestat(info, original) and data.exists():
                (data.parent / "marker").touch()
                data.rename(copy)
                os.link(copy, second / "alias")
            return info

        with patch.object(os, "fstat", move):
            estimate = file_blocks.estimate(plan)
        self.assertTrue(os.path.samestat(original, copy.stat()))
        self.assertEqual(estimate, (stable, True))

    def test_preview_rejects_a_shared_file_moved_before_opening_its_first_name(self):
        data, second, plan, stable = self.preview_entries()
        backup = self.root / "backup"
        os.link(data, backup)
        original = data.stat()
        copy = second / "copy"
        opening = os.open

        def move(name, *args, **kwargs):
            if name == data.name:
                (data.parent / "marker").touch()
                backup.unlink()
                data.rename(copy)
            return opening(name, *args, **kwargs)

        with patch.object(os, "open", move):
            estimate = file_blocks.estimate(plan)
        self.assertTrue(os.path.samestat(original, copy.stat()))
        self.assertEqual(estimate, (stable, True))

    def test_preview_requires_stable_parents_through_final_single_link_checks(self):
        first, last = self.tmp / "first", self.tmp / "last"
        first.mkdir()
        last.mkdir()
        log, good = first / "log", last / "good"
        log.write_bytes(b"x" * 16384)
        good.write_bytes(b"g" * 4096)
        good_size = good.stat().st_blocks * 512
        full_size = good_size + log.stat().st_blocks * 512

        def plan(*paths):
            return [dict(kind="tmp-entry", action="remove", path=str(p)) for p in paths]

        opening = os.open

        # Moving a parent after its single-link child passed confirmation drops that subtree,
        # while a sibling rename in the shared ancestor leaves both entries intact.
        bystander = self.tmp / "bystander"
        bystander.mkdir()
        hits = 0

        def touch_sibling(name, flags, **kwargs):
            nonlocal hits
            if name == good.name:
                hits += 1
                if hits == 2:
                    bystander.rename(self.tmp / "moved")
            return opening(name, flags, **kwargs)

        with patch.object(os, "open", touch_sibling):
            self.assertEqual(file_blocks.estimate(plan(log, last)), (full_size, False))
        self.assertEqual(hits, 2)
        self.assertTrue((self.tmp / "moved").is_dir())

        saved = self.tmp / "saved"

        def move_first(name, flags, **kwargs):
            nonlocal hits
            if name == good.name:
                hits += 1
                if hits == 2:
                    first.rename(saved)
            return opening(name, flags, **kwargs)

        for planned in (log, first):
            hits = 0
            with patch.object(os, "open", move_first):
                self.assertEqual(file_blocks.estimate(plan(planned, last)), (good_size, True))
            self.assertEqual(hits, 2)
            self.assertTrue((saved / "log").exists() and not log.exists())
            saved.rename(first)

        # Returning a folder before single-link checks must not clear earlier movement evidence.
        one = first / "one"
        one.write_bytes(b"s" * 8192)
        os.link(one, last / "two")
        hits = 0

        def bounce_first(name, flags, **kwargs):
            nonlocal hits
            if name == "two":
                hits += 1
                if hits == 2:
                    first.rename(saved)
                    saved.rename(first)
            return opening(name, flags, **kwargs)

        with patch.object(os, "open", bounce_first):
            self.assertEqual(file_blocks.estimate(plan(first, last)), (good_size, True))
        self.assertEqual(hits, 2)

    def test_preview_watches_selected_directories_through_final_single_link_checks(self):
        queue, good = self.tmp / "queue", self.tmp / "good"
        good.write_bytes(b"g" * 4096)
        good_size = good.stat().st_blocks * 512
        plan = [dict(kind="tmp-entry", action="remove", path=str(p)) for p in (queue, good)]
        lookup = os.lstat

        for remove_empty in (False, True):
            queue.mkdir(exist_ok=True)
            log = queue / "log"
            log.write_bytes(b"x" * 16384)
            saved = self.tmp / "archived"
            held = os.open(queue, os.O_DIRECTORY)
            seen = 0

            def archive(path, **kwargs):
                nonlocal seen
                info = lookup(path, **kwargs)
                if path == good.name:
                    seen += 1
                    if seen == 3:
                        os.rename("log", saved, src_dir_fd=held)
                        if remove_empty:
                            queue.rmdir()
                return info

            try:
                with patch.object(os, "lstat", archive):
                    estimate = file_blocks.estimate(plan)
            finally:
                os.close(held)
            self.assertEqual(seen, 3)
            self.assertTrue(saved.exists() and not log.exists())
            self.assertEqual(estimate, (good_size, True))
            saved.unlink()

        # Moving an unrelated child out of a selected directory still leaves a verified
        # shared file in that directory intact when its parent never moves.
        queue.mkdir(exist_ok=True)
        log = queue / "log"
        log.write_bytes(b"x" * 16384)
        alias = queue / "alias"
        os.link(good, alias)
        saved = self.tmp / "archived"
        opening = os.open
        hits = 0

        def archive_beside_shared(path, *args, **kwargs):
            nonlocal hits
            if path == good.name:
                hits += 1
                if hits == 2:
                    log.rename(saved)
            return opening(path, *args, **kwargs)

        with patch.object(os, "open", archive_beside_shared):
            estimate = file_blocks.estimate(plan)
        self.assertEqual(hits, 2)
        self.assertTrue(saved.exists() and not log.exists())
        self.assertTrue(good.samefile(alias) and good.stat().st_nlink == 2)
        self.assertEqual(estimate, (good_size, True))

    def test_preview_excludes_a_single_link_when_the_file_or_a_parent_cannot_be_watched(self):
        private = self.tmp / "queue"
        tree = private / "job" / "run"
        tree.mkdir(parents=True)
        sibling = self.tmp / "public"
        sibling.mkdir()
        output = tree / "output"
        output.write_bytes(b"x" * 8192)
        proof = sibling / "result"
        proof.write_bytes(b"z" * 4096)
        size = proof.stat().st_blocks * 512
        self.assertGreater(size, 0)

        def inspect(path):
            return file_blocks.estimate(
                [dict(kind="old-run", action="remove", path=str(p)) for p in (path, sibling)])

        for path in (tree, output):
            self.assertEqual(inspect(path), (size + output.stat().st_blocks * 512, False))
            output.chmod(0)
            try:
                self.assertEqual(inspect(path), (size, True))
            finally:
                output.chmod(0o600)
            for modes in ((0o311, 0o311), (0o700, 0o311), (0o311, 0o700)):
                private.chmod(modes[0])
                tree.parent.chmod(modes[1])
                try:
                    self.assertEqual(inspect(path), (size, True))
                finally:
                    private.chmod(0o700)
                    tree.parent.chmod(0o700)

    def test_recent_entry_stays(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        mixed = self.entry(base, "mixed")
        self.now += 3 * DAY
        fresh = self.entry(base, "fresh")
        (mixed / "inner").write_text("just now\n")
        self.touch(mixed / "inner")
        self.assertEqual(self.planned(), {})
        gc.gc(lambda _: None)
        self.assertTrue(fresh.is_dir())
        self.assertTrue(mixed.is_dir())

    def assert_skipped_untouched(self, value, *paths):
        self.now += 3 * DAY
        plan = self.planned()
        self.assertEqual(set(plan), {value})
        item = plan[value]
        self.assertEqual((item["action"], item["kind"]), ("skip", "repo-tmp"))
        self.assertEqual(item["why"], f"not a canonical path directly under {self.var_tmp}")
        dry = self.gc_out("--dry-run")
        self.assertIn(f"gc: would skip repo-tmp {value}: {item['why']}", dry)
        self.assertNotIn("would remove tmp-entry", dry)
        removed = gc.gc(lambda _: None, automatic=True)
        self.assertEqual(removed, [])
        logged = (config.STATE / "gc.log").read_text()
        self.assertEqual(logged.count(f"gc: skip repo-tmp {value}:"), 1)
        for path in paths:
            self.assertTrue(Path(path).exists(), path)

    def test_symlinked_tmpdir_is_skipped_untouched(self):
        target = self.var_tmp / "ak-real"
        target.mkdir()
        old = self.entry(target, "old-dir")
        link = self.var_tmp / "ak-link"
        link.symlink_to(target)
        self.repo("acme", link)
        self.assert_skipped_untouched(str(link), link, old, old / "inner")

    def test_dotdot_tmpdir_is_skipped_untouched(self):
        base = self.var_tmp / "ak-thing"
        base.mkdir()
        old = self.entry(base, "old-dir")
        self.repo("acme", self.var_tmp / "sub" / ".." / "ak-thing")
        self.assert_skipped_untouched(str(self.var_tmp / "sub" / ".." / "ak-thing"),
                                      base, old, old / "inner")

    def test_setting_tmpdir_to_tmp_leaves_unclaimed_entries_for_manual_collection(self):
        self.repo("acme", "/tmp")
        old = self.entry(self.tmp, "old-dir")
        self.now += 3 * DAY
        plan = self.planned()
        self.assertEqual(set(plan), {str(old), "/tmp"})
        self.assertEqual(plan[str(old)]["kind"], "tmp-entry")
        self.assertEqual((plan["/tmp"]["action"], plan["/tmp"]["kind"]), ("skip", "repo-tmp"))
        dry = self.gc_out("--dry-run")
        self.assertIn(f"gc: would remove tmp-entry {old}: untouched for 3 days", dry)
        self.assertIn("gc: would skip repo-tmp /tmp:", dry)
        automatic = self.gc_out("--dry-run", "--automatic")
        self.assertIn("gc: would skip repo-tmp /tmp:", automatic)
        self.assertNotIn(str(old), automatic)
        self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        self.assertTrue(old.is_dir())
        self.assertEqual(gc.gc(lambda _: None), [str(old)])
        self.assertFalse(old.exists())

    def test_replaced_top_level_entries_stay_while_idle_siblings_go(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        first = self.entry(base, "a")
        idle_dir = self.entry(base, "b")
        first_file = base / "c"
        first_file.write_text("original\n")
        self.touch(first_file)
        idle_file = base / "d"
        idle_file.write_text("idle\n")
        self.touch(idle_file)
        other_dir = self.entry(self.var_tmp, "unrelated-dir")
        (other_dir / "inner").write_text("incoming-dir\n")
        self.touch(other_dir / "inner")
        self.touch(other_dir)
        other_file = self.var_tmp / "unrelated-file"
        other_file.write_text("incoming-file\n")
        self.touch(other_file)
        self.now += 3 * DAY

        scan = gc.tmp_tree_newest
        swapped_dir = []
        swapped_file = []

        def swap(path, **kw):
            if path == idle_dir and not swapped_dir:
                swapped_dir.append(first.rename(self.var_tmp / "archive-dir"))
                other_dir.rename(first)
            result = scan(path, **kw)
            if path == first_file and not swapped_file:
                swapped_file.append(first_file.rename(self.var_tmp / "archive-file"))
                other_file.rename(first_file)
            return result

        with patch.object(gc, "tmp_tree_newest", swap), \
                patch.object(gc, "tmp_listdir", wraps=gc.tmp_listdir) as listed, \
                patch.object(gc, "pack_repositories"):
            removed = gc.gc(lambda _: None, automatic=True)
        self.assertEqual(set(removed), {str(idle_dir), str(idle_file)})
        self.assertEqual((first / "inner").read_text(), "incoming-dir\n")
        self.assertEqual((self.var_tmp / "archive-dir" / "inner").read_text(), "temp\n")
        self.assertEqual(first_file.read_text(), "incoming-file\n")
        self.assertEqual((self.var_tmp / "archive-file").read_text(), "original\n")
        self.assertFalse(idle_dir.exists() or idle_file.exists())
        # The replacement directory was rejected by fingerprint before walking it.
        self.assertEqual(sum(call.args == (first,) for call in listed.call_args_list), 1)

    def sweep_at_empty_read(self, publish):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        folder = self.entry(base, "old-dir")
        self.now += 3 * DAY
        read = os.read

        def save(fd, size):
            try:
                return read(fd, size)
            except BlockingIOError:
                publish(folder)
                raise

        with patch.object(os, "read", save), patch.object(gc, "pack_repositories"):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        return folder

    def test_new_sibling_as_the_event_read_returns_spares_the_first_file(self):
        folder = self.sweep_at_empty_read(lambda d: (d / "extra").write_text("saved sibling"))
        self.assertEqual((folder / "extra").read_text(), "saved sibling")
        self.assertEqual((folder / "inner").read_text(), "temp\n")

    def test_report_replaced_as_the_event_read_returns_survives(self):
        saved = self.var_tmp / "saved"
        incoming = self.var_tmp / "incoming"
        incoming.write_text("new report")

        def publish(folder):
            (folder / "inner").rename(saved)
            incoming.rename(folder / "inner")

        folder = self.sweep_at_empty_read(publish)
        self.assertEqual(saved.read_text(), "temp\n")
        self.assertEqual((folder / "inner").read_text(), "new report")

    def test_report_published_after_the_last_fingerprint_survives(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        report = base / "result"
        report.write_text("stale")
        original = report.stat()
        self.now += 3 * DAY
        incoming = self.var_tmp / "incoming"
        incoming.write_text("new report")
        self.touch(incoming)
        saved = self.var_tmp / "saved"
        fstat = os.fstat

        def publish(fd):
            info = fstat(fd)
            if os.path.samestat(info, original) and not saved.exists():
                report.rename(saved)
                incoming.rename(report)
            return info

        with patch.object(os, "fstat", publish), patch.object(gc, "pack_repositories"):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
        self.assertEqual(saved.read_text(), "stale")
        self.assertEqual(report.read_text(), "new report")
        self.assertEqual(list(base.iterdir()), [report])

    def test_late_writers_keep_their_files_and_idle_unreadable_files_go(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        busy = base / "report", base / "write-only"
        idle = base / "unused", base / "locked"
        for path, mode in zip((*busy, *idle), (0o600, 0o200, 0o200, 0)):
            path.write_text("stale\n")
            path.chmod(mode)
        self.now += 3 * DAY
        writers = {}
        check = retention.fingerprint

        def open_writer(path):
            identity = check(path)
            if path in busy and path not in writers:
                writers[path] = self.stack.enter_context(path.open("a"))
            return identity

        with patch.object(retention, "fingerprint", open_writer), patch.object(gc, "pack_repositories"):
            removed = gc.gc(lambda _: None, automatic=True)
        self.assertEqual(set(removed), set(map(str, idle)))
        self.assertEqual(set(base.iterdir()), set(busy))
        for path in busy:
            writers[path].write("new report\n")
            writers[path].flush()
            path.chmod(0o600)
            self.assertEqual(path.read_text(), "stale\nnew report\n")

    def test_failed_unlink_never_restores_over_a_new_report(self):
        report = self.tmp / "result"
        report.write_text("stale")
        identity = retention.fingerprint(report)

        def publish(name, *, dir_fd):
            self.assertFalse(report.exists())
            report.write_text("new report")
            raise PermissionError

        with patch.object(os, "unlink", publish), self.assertRaises(FileExistsError):
            retention.remove_tmp_file(report, identity)
        self.assertEqual(report.read_text(), "new report")
        saved, = set(self.tmp.iterdir()) - {report}
        self.assertEqual(saved.read_text(), "stale")

    def write_only_report(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        report = base / "result"
        report.write_bytes(b"old")
        report.chmod(0o200)
        self.now += 3 * DAY
        self.stack.enter_context(patch.object(gc, "pack_repositories"))
        self.stack.enter_context(patch.object(retention, "process_dirs",
                                              return_value=[Path("/proc/self").resolve()]))
        return report

    def test_child_inherits_write_only_report_opened_during_age_check(self):
        report = self.write_only_report()
        scan = gc.tmp_tree_newest
        writer = child = None

        def append(path, **kw):
            nonlocal writer
            newest = scan(path, **kw)
            if path == report and kw.get("expected") is not None and writer is None:
                writer = self.stack.enter_context(report.open("ab"))
            return newest

        def launch():
            nonlocal child
            child = self.stack.enter_context(subprocess.Popen(
                ["/bin/cat"], stdin=subprocess.PIPE, stdout=writer))
            writer.close()

        def inventory():
            # The child can inherit stdout after the PID list is taken but
            # before the launcher's descriptors are inspected.
            procs = [Path("/proc/self").resolve()]
            if child is not None:
                procs.append(Path("/proc") / str(child.pid))
            elif writer is not None:
                launch()
            return procs

        with (patch.object(gc, "tmp_tree_newest", append),
              patch.object(retention, "process_dirs", inventory)):
            removed = gc.gc(lambda _: None, automatic=True)
        self.assertIsNotNone(writer)
        if child is None:
            launch()
        child.communicate(b" update", timeout=5)
        self.assertEqual(child.returncode, 0)
        self.assertNotIn(str(report), removed)
        self.assertEqual(report.stat().st_mode & 0o777, 0o200)
        report.chmod(0o600)
        self.assertEqual(report.read_bytes(), b"old update")
        report.chmod(0o200)
        self.now += 3 * DAY
        self.assertEqual(gc.gc(lambda _: None, automatic=True), [str(report)])
        self.assertEqual(list(report.parent.iterdir()), [])

    def test_sibling_work_during_eligibility_allows_idle_write_only_report_to_go(self):
        report = self.write_only_report()
        log = report.with_name(".log")
        job = report.with_name("job")
        scan = gc.tmp_tree_newest

        def inventory():
            with log.open("ab") as out:
                out.write(b"scan\n")
            return [Path("/proc/self").resolve()]

        def start_job(path, **kw):
            newest = scan(path, **kw)
            if path == report and kw.get("expected") is not None:
                job.mkdir()
                with log.open("ab") as out:
                    out.write(b"job\n")
            return newest

        with (patch.object(gc, "tmp_tree_newest", start_job),
              patch.object(retention, "process_dirs", inventory)):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [str(report)])
        self.assertEqual(set(report.parent.iterdir()), {log, job})
        self.assertTrue(job.is_dir())
        self.assertIn(b"scan\njob\n", log.read_bytes())

    def sweep_claimed_report(self, report, action):
        old = report.lstat()
        lookup = os.lstat

        def after_move(name, *, dir_fd=None):
            info = lookup(name, dir_fd=dir_fd)
            if dir_fd is not None and os.path.samestat(info, old) and not report.exists():
                action(report.with_name(name))
            return info

        with patch.object(os, "lstat", after_move):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])

    def test_write_only_report_opened_through_another_name_during_removal(self):
        report = self.write_only_report()
        alias = report.with_name("result.part")
        for link in (False, True):
            writers = []

            def open_alias(private):
                if link:
                    alias.hardlink_to(private)
                else:
                    private.rename(alias)
                writers.append(self.stack.enter_context(alias.open("ab")))
                if link:
                    alias.unlink()
                else:
                    alias.rename(private)

            self.sweep_claimed_report(report, open_alias)
            writer, = writers
            writer.write(b" update")
            writer.close()
            self.assertEqual(list(report.parent.iterdir()), [report])
            self.now += 3 * DAY
        report.chmod(0o600)
        self.assertEqual(report.read_bytes(), b"old update update")

    def test_publication_after_claim_leaves_only_the_new_report(self):
        report = self.write_only_report()
        incoming = self.var_tmp / "incoming"
        incoming.write_bytes(b"new")
        self.touch(incoming)
        self.sweep_claimed_report(report, lambda _: incoming.rename(report))
        self.assertEqual(report.read_bytes(), b"new")
        self.assertEqual(list(report.parent.iterdir()), [report])
        self.now += 3 * DAY
        self.assertEqual(gc.gc(lambda _: None, automatic=True), [str(report)])
        self.assertEqual(list(report.parent.iterdir()), [])

    def test_publication_during_restore_keeps_both_reports(self):
        report = self.write_only_report()

        def publish(private):
            with private.open("ab") as out:
                out.write(b" update")
            report.write_bytes(b"new")

        self.sweep_claimed_report(report, publish)
        self.assertEqual(report.read_bytes(), b"new")
        saved, = set(report.parent.iterdir()) - {report}
        saved.chmod(0o600)
        self.assertEqual(saved.read_bytes(), b"old update")

    def sweep_report_at_read(self, at, action, *, include_self=False):
        base = self.var_tmp / "ak-acme"
        if base.exists():
            for child in list(base.iterdir()):
                child.unlink()
        else:
            base.mkdir()
        self.repo("acme", base)
        report = base / "result"
        report.write_text("stale")
        old = report.lstat()
        self.now += 3 * DAY
        reads = []
        raw = gc.remove_tmp_entry

        def watch(call):
            def wrapped(*args, **kwargs):
                info = call(*args, **kwargs)
                if os.path.samestat(info, old):
                    reads.append(call.__name__)
                    if len(reads) == at:
                        action(base, report)
                return info
            return wrapped

        def inspect(*args, **kwargs):
            with (patch.object(os, "stat", watch(os.stat)),
                  patch.object(os, "lstat", watch(os.lstat)),
                  patch.object(os, "fstat", watch(os.fstat))):
                return raw(*args, **kwargs)

        procs = ([Path("/proc/self").resolve()] if include_self else None)
        with (patch.object(gc, "remove_tmp_entry", inspect),
              patch.object(gc, "pack_repositories"),
              patch.object(retention, "process_dirs", return_value=procs)
              if include_self else patch.object(gc, "tmp_hidden_processes", return_value=None)):
            removed = gc.gc(lambda _: None, automatic=True)
        return base, report, reads, removed

    def test_readable_report_opened_during_any_removal_read_survives_and_idle_retry_removes_it(self):
        with patch.object(gc, "tmp_processes", wraps=gc.tmp_processes) as inventory:
            _, report, reads, removed = self.sweep_report_at_read(
                0, lambda *_: None, include_self=True)
        self.assertTrue(reads)
        self.assertIn(str(report), removed)
        self.assertFalse(report.exists())
        # Planning scans /var/tmp/ak-acme, home and conversations once each, plus one recheck.
        self.assertEqual(inventory.call_count, 4)

        for at in range(1, len(reads) + 1):
            opened = []
            prior = []

            def open_writer(_base, path):
                try:
                    handle = path.open("r+")
                    handle.seek(0, 2)
                    prior.append("stale")
                except FileNotFoundError:
                    handle = path.open("x")
                    prior.append("")
                opened.append(handle)

            try:
                _, report, _, removed = self.sweep_report_at_read(
                    at, open_writer, include_self=True)
                self.assertEqual(len(opened), 1, f"read {at}")
                opened[0].write(" new report")
                opened[0].close()
            finally:
                for handle in opened:
                    handle.close()
            self.assertNotIn(str(report), removed, f"read {at}")
            self.assertTrue(report.is_file(), f"read {at}")
            self.assertEqual(report.read_text(), prior[0] + " new report", f"read {at}")

            self.now += 3 * DAY
            with (patch.object(retention, "process_dirs",
                               return_value=[Path("/proc/self").resolve()]),
                  patch.object(gc, "pack_repositories")):
                retry = gc.gc(lambda _: None, automatic=True)
            self.assertIn(str(report), retry, f"idle retry after read {at}")
            self.assertFalse(report.exists(), f"idle retry after read {at}")

    def test_readable_report_protects_replacement_setting_and_moved_base_at_every_read(self):
        _, report, reads, removed = self.sweep_report_at_read(0, lambda *_: None)
        self.assertTrue(reads)
        self.assertIn(str(report), removed)
        self.assertFalse(report.exists())

        for at in range(1, len(reads) + 1):
            incoming = self.var_tmp / "incoming"
            saved = self.var_tmp / "saved"
            saved.unlink(missing_ok=True)
            incoming.write_text("new report")
            self.touch(incoming)

            def publish(_base, path):
                try:
                    path.rename(saved)
                except FileNotFoundError:
                    incoming.rename(path)
                else:
                    incoming.rename(path)

            _, report, _, removed = self.sweep_report_at_read(at, publish)
            self.assertNotIn(str(report), removed, f"replacement at read {at}")
            self.assertFalse(incoming.exists(), f"replacement at read {at}")
            self.assertEqual(report.read_text(), "new report", f"replacement at read {at}")
            saved.unlink(missing_ok=True)

            _, report, _, removed = self.sweep_report_at_read(
                at, lambda *_: self.repo("acme", self.var_tmp / "ak-beta"))
            self.assertNotIn(str(report), removed, f"setting change at read {at}")
            self.assertEqual(report.read_text(), "stale", f"setting change at read {at}")

            archived = self.var_tmp / "archived"
            _, report, _, removed = self.sweep_report_at_read(
                at, lambda base, _path: base.rename(archived))
            self.assertNotIn(str(report), removed, f"moved base at read {at}")
            self.assertEqual((archived / "result").read_text(), "stale", f"moved base at read {at}")
            (archived / "result").unlink()
            archived.rmdir()

        # Replacing the base directory during eligibility inspection also spares the report.
        archived = self.var_tmp / "archived"

        def replace_base(base, path):
            base.rename(archived)
            base.mkdir()
            (archived / path.name).rename(path)

        _, report, _, removed = self.sweep_report_at_read(2, replace_base, include_self=True)
        self.assertNotIn(str(report), removed)
        self.assertEqual(report.read_text(), "stale")
        archived.rmdir()

    def test_unreadable_reports_keep_existing_path_on_sibling_activity_and_immediate_retry(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        other = base / ".log"
        other.write_text("other")
        reports = [base / "locked", base / "write-only"]
        for path, mode in zip(reports, (0, 0o200)):
            path.write_text("stale")
            path.chmod(mode)
        self.now += 3 * DAY
        originals = {path.lstat().st_ino: path for path in reports}
        claimed = {}
        lookup = os.lstat
        opened = []

        def read_sibling(name, *, dir_fd=None):
            info = lookup(name, dir_fd=dir_fd)
            if dir_fd is not None and name in ("locked", "write-only"):
                opened.append(other.read_text())
            elif dir_fd is not None and info.st_ino in originals and not originals[info.st_ino].exists():
                # The claim and restore can share a filesystem clock tick with creation.
                claimed[info.st_ino] = self.now
            return info

        changed = gc.tmp_changed

        def change_time(info):
            return claimed.get(info.st_ino, changed(info))

        with (patch.object(retention, "process_dirs", return_value=[Path("/proc/self").resolve()]),
              patch.object(gc, "pack_repositories"), patch.object(gc, "tmp_changed", change_time)):
            with patch.object(os, "lstat", read_sibling):
                self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
            self.assertEqual(opened, ["other", "other"])
            self.assertEqual(claimed.keys(), originals.keys())
            self.assertEqual(gc.gc(lambda _: None), [])
            self.assertEqual({path.lstat().st_ino: path for path in reports}, originals)
            self.now += 3 * DAY
            self.assertCountEqual(gc.gc(lambda _: None), list(map(str, reports)))
            self.assertEqual(list(base.iterdir()), [other])

    def test_replaced_nested_claude_session_and_scratch_root_stay_while_siblings_go(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        proj = base / f"claude-{os.getuid()}" / "acme"
        proj.mkdir(parents=True)
        after_scan = self.entry(proj, "ended-a")
        before_sibling = self.entry(proj, "ended-b")
        idle = self.entry(proj, "ended-c")
        live = self.entry(proj, "live")
        self.process(opened=[live / "inner"])
        other_a = self.entry(self.var_tmp, "other-a")
        other_b = self.entry(self.var_tmp, "other-b")
        (other_a / "inner").write_text("replacement-a\n")
        (other_b / "inner").write_text("replacement-b\n")
        self.touch(other_a / "inner")
        self.touch(other_a)
        self.touch(other_b / "inner")
        self.touch(other_b)
        self.now += 3 * DAY

        scan = gc.tmp_tree_newest
        moved_a, moved_b = [], []

        def swap_session(path, **kw):
            if path == idle and not moved_b:
                moved_b.append(before_sibling.rename(self.var_tmp / "archive-b"))
                other_b.rename(before_sibling)
            result = scan(path, **kw)
            if path == after_scan and not moved_a:
                moved_a.append(after_scan.rename(self.var_tmp / "archive-a"))
                other_a.rename(after_scan)
            return result

        with patch.object(gc, "tmp_tree_newest", swap_session), \
                patch.object(gc, "pack_repositories"):
            removed = gc.gc(lambda _: None, automatic=True)
        self.assertEqual(removed, [str(idle)])
        self.assertFalse(idle.exists())
        self.assertTrue((live / "inner").is_file())
        self.assertEqual((after_scan / "inner").read_text(), "replacement-a\n")
        self.assertEqual((before_sibling / "inner").read_text(), "replacement-b\n")
        self.assertEqual((self.var_tmp / "archive-a" / "inner").read_text(), "temp\n")
        self.assertEqual((self.var_tmp / "archive-b" / "inner").read_text(), "temp\n")

        # Whole claude-<uid> tree replaced after its age scan is neither listed nor removed.
        (config.ENV / "acme.env").unlink()
        base2 = self.var_tmp / "ak-beta"
        base2.mkdir()
        self.repo("beta", base2)
        scratch = self.entry(base2, f"claude-{os.getuid()}")
        idle_top = self.entry(base2, "z")
        other_scratch = self.entry(self.var_tmp, "other-scratch")
        (other_scratch / "inner").write_text("replacement-root\n")
        self.touch(other_scratch / "inner")
        self.touch(other_scratch)
        self.now += 3 * DAY
        moved_root = []

        def swap_root(path, **kw):
            result = scan(path, **kw)
            if path == scratch and not moved_root:
                moved_root.append(scratch.rename(self.var_tmp / "archive-root"))
                other_scratch.rename(scratch)
            return result

        with patch.object(gc, "tmp_tree_newest", swap_root), \
                patch.object(gc, "tmp_listdir", wraps=gc.tmp_listdir) as listed, \
                patch.object(gc, "pack_repositories"):
            removed = gc.gc(lambda _: None, automatic=True)
        self.assertEqual(removed, [str(idle_top)])
        self.assertFalse(idle_top.exists())
        self.assertEqual((scratch / "inner").read_text(), "replacement-root\n")
        self.assertEqual((self.var_tmp / "archive-root" / "inner").read_text(), "temp\n")
        # Planned listing (live check + age walk) ran twice; removal skipped listing replacement.
        self.assertEqual(sum(call.args == (scratch,) for call in listed.call_args_list), 2)

    def test_recreated_directory_with_restored_mtime_and_recycled_inode_stays(self):
        base = self.var_tmp / "ak-acme"
        base.mkdir()
        self.repo("acme", base)
        first = self.entry(base, "a")
        target = self.entry(base, "b")
        old = self.entry(self.var_tmp, "unrelated")
        self.now += 3 * DAY
        seen = []

        def report(msg):
            if "gc: remove tmp-entry" in msg and not seen:
                previous = target.stat()
                (target / "inner").rename(self.var_tmp / "saved")
                target.rmdir()
                target.mkdir()
                old.rename(target / "restored")
                os.utime(target, ns=(previous.st_atime_ns, previous.st_mtime_ns))
                seen.append(previous)

        with patch.object(gc, "pack_repositories"):
            removed = gc.gc(report, automatic=True)
        self.assertEqual(removed, [str(first)])
        self.assertFalse(first.exists())
        self.assertTrue((target / "restored" / "inner").is_file())
        self.assertTrue((self.var_tmp / "saved").is_file())

        # Even if the filesystem recycles the exact inode alongside an identical mtime,
        # the stat fingerprint still distinguishes the recreated directory.
        reused = self.entry(base, "reused")
        reused_old = self.entry(self.var_tmp, "reused-old")
        self.now += 3 * DAY
        plan = [self.planned()[str(reused)]]
        before = reused.lstat()
        (reused / "inner").unlink()
        reused.rmdir()
        reused.mkdir()
        reused_old.rename(reused / "restored")
        os.utime(reused, ns=(before.st_atime_ns, before.st_mtime_ns))
        real_lstat = Path.lstat

        def recycled(path):
            info = real_lstat(path)
            if path == reused:
                fields = list(info)
                fields[1] = before.st_ino
                return os.stat_result(fields)
            return info

        with patch.object(gc, "gc_candidates", return_value=iter(plan)), \
                patch.object(Path, "lstat", recycled):
            self.assertEqual(gc.gc(lambda _: None), [])
        self.assertTrue((reused / "restored" / "inner").is_file())

        # A candidate lacking a recorded identity is refused rather than removed blindly.
        missing_id = [{k: v for k, v in plan[0].items() if k != "identity"}]
        with patch.object(gc, "gc_candidates", return_value=iter(missing_id)):
            self.assertEqual(gc.gc(lambda _: None), [])
        self.assertTrue((reused / "restored" / "inner").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
