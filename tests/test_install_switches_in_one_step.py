"""~/agentkit moves between versions in one step: a move cut off anywhere leaves the old one running.

A git killed in a run's worktree left ~/agentkit's HEAD.lock; the tick's fast-forward moved the
files and failed on it, and nothing went live for nineteen hours.  Now each version is checked
out whole beside ~/agentkit and swapped in by one rename(2) (agentkit/versions.py): a cut before
it leaves the old version as it was, one after it leaves the new one whole and its install owed,
and a lock in the old version's git directory is in nobody's way.  The clone a fresh install
made is adopted at its first move, and the worktrees added from it go on working.  Each move here
is made final by a tick of the version it put live, as the next tick does (`versions.final`).
test_go_live_retries_install's offline clone, its origin one commit ahead.
"""

from contextlib import redirect_stdout
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import py_compile
import shutil
import signal
import subprocess
import sys
import threading
import time
from types import ModuleType
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_go_live_retries_install as base
from agentkit import back, config, gc, gitcall, record, retention, standby, update, versions, watch

git = base.git


def still_in(path):
    """The processes working in `path`, once those killed have had the time a loaded host takes."""
    until = time.monotonic() + 30
    while True:
        found = []
        for proc in Path("/proc").glob("[0-9]*"):
            try:
                if os.readlink(proc / "cwd") == str(path):
                    found.append(proc.name)
            except OSError:
                continue        # gone, a zombie, or another user's
        if not found or time.monotonic() > until:
            return found
        time.sleep(0.01)


class InstallSwitchesInOneStep(unittest.TestCase):
    installs = base.GoLiveRetriesInstall.installs

    def setUp(self):
        base.GoLiveRetriesInstall.setUp(self)
        self.old, self.held = git(self.clone, "rev-parse", "HEAD"), set()
        self.wt = config.WT / "fix-api"      # a run's, added from the clone before it was adopted
        git(self.clone, "worktree", "add", "-q", "--detach", str(self.wt))

    def go_live(self, final=True):
        """One tick's go_live, and with `final` one of the version it leaves live completing."""
        said = []
        with patch.object(gc, "tmp_processes", lambda: (self.held, {})):
            update.go_live(said.append)
        if final:
            with patch.object(config, "BEGAN", os.stat(self.clone)):
                versions.final(time.time())
        return said

    def live(self, commit):
        """~/agentkit whole at `commit`, and the run's worktree still a checkout."""
        self.assertEqual((git(self.clone, "rev-parse", "HEAD"),
                          git(self.clone, "status", "--porcelain")), (commit, ""))
        self.assertEqual(git(self.wt, "status", "--porcelain"), "")

    def push(self, name):
        seed = self.root / "seed"
        (seed / name).write_text(f"{name}\n")
        git(seed, "add", "-A")
        git(seed, "commit", "-q", "-m", name)
        git(seed, "push", "-q", "origin", "main")
        return git(seed, "rev-parse", "HEAD")

    def swapped_out(self):
        return sorted(git(path, "rev-parse", "HEAD")
                      for path in (config.HOME / versions.VERSIONS).iterdir())

    def test_run_checkouts_are_shared_by_commit(self):
        self.go_live()
        with versions.checkout() as first:
            inode = first.stat().st_ino
        with versions.checkout() as second:
            self.assertEqual((second, second.stat().st_ino), (first, inode))

    def watch_commit(self):
        self.enterContext(patch.dict(sys.modules, {"agentkit.watch": ModuleType("agentkit.watch")}))
        self.enterContext(patch.object(sys, "dont_write_bytecode", False))
        self.enterContext(patch.object(sys, "pycache_prefix", None))
        (self.clone / "bin").mkdir()
        (self.clone / "bin" / "ak").touch()
        watch = self.clone / "agentkit" / "watch.py"
        watch.parent.mkdir()
        self.ran = self.root / "ran"
        watch.write_text(f"from pathlib import Path\nPath({str(self.ran)!r}).touch()\n")
        git(self.clone, "add", "-A")
        git(self.clone, "commit", "-q", "-m", "watch")
        watch.write_text("raise AssertionError('uncommitted')\n")
        return git(self.clone, "rev-parse", "HEAD")

    def test_a_new_run_version_prepares_the_watch_bytecode_once(self):
        commit = self.watch_commit()
        self.enterContext(patch.dict(os.environ, {"PYTHONOPTIMIZE": f" +{sys.flags.optimize}"}))
        with versions.checkout() as first:
            self.assertEqual(first, config.HOME / versions.VERSIONS / commit)
            spec = importlib.util.spec_from_file_location("agentkit.watch", first / "agentkit" / "watch.py")
            cache = Path(spec.cached)
            self.assertTrue(cache.is_file())
            self.assertFalse(self.ran.exists())
            with patch.object(spec.loader, "source_to_code", side_effect=AssertionError("recompiled")):
                spec.loader.exec_module(importlib.util.module_from_spec(spec))
            self.assertTrue(self.ran.exists())
        cache.unlink()
        cache.parent.rmdir()
        with versions.checkout() as second:
            self.assertEqual(second, first)
            self.assertFalse(cache.exists())

    def test_watch_cache_uses_the_optimization_enter_inherits(self):
        self.watch_commit()
        level = "2" if sys.flags.optimize == 3 else "3"
        with patch.dict(os.environ, {"PYTHONOPTIMIZE": level}), versions.checkout() as path:
            watch = path / "agentkit" / "watch.py"
            self.assertTrue(Path(importlib.util.cache_from_source(str(watch), optimization=level)).is_file())

    def check_failed_preparation(self, error):
        commit = self.watch_commit()
        with patch.object(py_compile, "compile", side_effect=error) as compile_watch, \
                versions.checkout() as path:
            compile_watch.assert_called_once()
            self.assertEqual(path, config.HOME / versions.VERSIONS / commit)
            self.assertFalse(self.ran.exists())

    def test_a_run_can_enter_without_a_writable_cache(self):
        self.check_failed_preparation(PermissionError)

    def test_a_run_can_enter_without_memory_to_compile_before_exec(self):
        self.check_failed_preparation(MemoryError)

    def test_a_lock_a_killed_git_left_is_in_no_move_s_way(self):
        for name in ("HEAD.lock", "index.lock"):
            (self.clone / ".git" / name).write_text("")
        self.assertEqual(self.go_live(), [f"agentkit is live at {self.new[:12]}"])
        self.live(self.new)
        self.assertTrue(versions.owned(self.clone))
        self.assertEqual(self.installs(), 1)
        # a worktree added from the clone is still of agentkit's checkout, wherever its repository went
        self.assertEqual(gitcall.main_checkout(self.wt), self.clone)
        self.assertEqual(retention.common_directory(self.clone), versions.repository().resolve())
        # ak's own, never a session's leftover a week unchanged
        later = time.time() + gc.GC_AGE + 60
        self.assertEqual(list(gc.home_entries(config.HOME, gc.GC_AGE, later, set())), [])
        third = self.push("third")
        gitdir = Path(git(self.clone, "rev-parse", "--absolute-git-dir"))
        (gitdir / "HEAD.lock").write_text("")
        (gitdir / "index.lock").write_text("")
        self.assertEqual(self.go_live(), [f"agentkit is live at {third[:12]}"])
        self.live(third)
        # the clone adopted went once nothing used it; the version before this one waits
        self.assertEqual((self.installs(), self.swapped_out()), (2, [self.new]))

    def test_a_move_cut_off_before_the_swap_leaves_the_old_version_as_it_was(self):
        real = versions.git

        def no_checkout(where, *args):
            return (128, "fatal: killed") if "add" in args else real(where, *args)
        for name, cut in (("checkout", patch.object(versions, "git", no_checkout)),
                          ("swap", patch.object(versions, "exchange",
                                                side_effect=OSError(errno.EXDEV, "cut")))):
            with self.subTest(name), cut:
                self.go_live(final=False)
                self.live(self.old)
                self.assertEqual((self.installs(), self.swapped_out(), versions.kept()),
                                 (0, [], None))
        self.assertEqual(self.go_live(), [f"agentkit is live at {self.new[:12]}"])
        self.live(self.new)

    def test_a_prepare_past_its_cap_or_cut_off_is_stopped_with_all_it_started(self):
        version, build = self.root / "building", ["sh", "-c", "sleep 600 & wait"]
        version.mkdir()
        with patch.object(versions, "CAP", 1):
            self.assertEqual(versions.run(build, version)[0], 1)
        self.assertEqual(still_in(version), [])
        # the tick, stopped by ^C a second into it
        self.addCleanup(signal.signal, signal.SIGALRM,
                        signal.signal(signal.SIGALRM, signal.default_int_handler))
        signal.alarm(1)
        with self.assertRaises(KeyboardInterrupt):
            versions.run(build, version)
        self.assertEqual(still_in(version), [])

    def test_a_move_cut_off_after_the_swap_is_live_whole_and_installs_next(self):
        self.go_live()
        third, real, swapped = self.push("third"), versions.exchange, []
        real_repair = versions.repair

        def exchange(one, other):
            real(one, other)
            swapped.append(other)

        def repair(*paths):
            if swapped:
                raise KeyboardInterrupt     # the tick, killed the moment after its swap
            return real_repair(*paths)
        with patch.object(versions, "exchange", exchange), \
                patch.object(versions, "repair", repair), self.assertRaises(KeyboardInterrupt):
            self.go_live()
        self.live(third)
        self.assertEqual(self.installs(), 1)
        self.assertEqual(self.go_live(), [f"agentkit is live at {third[:12]}"])
        self.assertEqual(self.installs(), 2)
        # records git could not put right keep every version, the live one's among them
        with patch.object(versions, "repair", return_value=False):
            versions.tidy(self.clone)
        self.live(third)
        self.assertEqual(self.swapped_out(), [self.new])
        # the two swapped left each other's record of where they are; the next move puts them
        # right before it removes the one swapped out, and the live one is no worse for it
        fourth = self.push("fourth")
        self.assertEqual(self.go_live(), [f"agentkit is live at {fourth[:12]}"])
        self.live(fourth)
        self.assertEqual(self.swapped_out(), [third])

    def test_a_newer_move_replaces_an_owed_install_and_keeps_the_last_final_version(self):
        (self.root / "broken").write_text("")
        self.go_live(final=False)
        (self.root / "broken").unlink()
        third = self.push("third")
        self.assertEqual(self.go_live(final=False), [f"agentkit is live at {third[:12]}"])
        self.live(third)
        self.assertEqual(self.installs(), 2)
        self.assertEqual(self.swapped_out(), [self.old])
        self.assertEqual(git(versions.kept(), "rev-parse", "HEAD"), self.old)

    def interrupt_after_swap(self):
        real = versions.exchange

        def exchange(one, other):
            real(one, other)
            raise KeyboardInterrupt
        with patch.object(versions, "exchange", exchange), self.assertRaises(KeyboardInterrupt):
            self.go_live()

    def check_records(self, keep):
        replaced, = set(keep.parent.iterdir()) - {keep}
        for path in (self.clone, replaced, keep):
            self.assertEqual((versions.owned(path) / "gitdir").read_text().strip(),
                             str(path / ".git"))
        return replaced

    def test_back_repairs_an_intermediate_move_cut_off_after_the_swap(self):
        self.go_live()
        self.push("third")
        self.go_live(final=False)
        keep = versions.kept()
        fourth = self.push("fourth")
        self.interrupt_after_swap()
        self.live(fourth)
        with patch.dict(os.environ, {"AK_NOTIFY_SINK": "dry-run"}), redirect_stdout(io.StringIO()):
            self.assertEqual(back.main([]), 0)
        self.live(self.new)
        self.check_records(keep)     # even when Git happened to leave live/.git pointing at the right record

    def test_intermediate_moves_repair_before_install_and_scan_after_it(self):
        self.go_live()
        third = self.push("third")
        self.interrupt_after_swap()     # the kept version's record still names the live checkout
        keep, scans = versions.kept(), []
        pending = config.STATE / update.PENDING

        def progress(done, total):
            if done == total - 1:     # install.sh is about to read the checkout
                self.live(fourth)
                replaced = self.check_records(keep)
                self.held.add(str(replaced))

        def processes():
            with update.moving() as lock:
                self.assertIsNone(lock)
            scans.append((self.installs(), pending.exists(), versions.kept()))
            return self.held, {}

        with patch.object(gc, "tmp_processes", processes), redirect_stdout(io.StringIO()):
            fourth = self.push("fourth")
            self.assertEqual(update.update_agentkit(progress), 0)
            self.live(fourth)
            self.assertEqual(self.swapped_out(), sorted([self.new, third]))
            self.held.clear()
            (self.clone / "mine").touch()
            (self.root / "broken").touch()
            fifth = self.push("fifth")
            self.assertEqual(update.update_agentkit(), 3)
        self.live(fifth)
        self.assertEqual(scans, [(2, False, keep), (3, True, keep)])
        self.assertTrue(pending.exists())
        self.assertEqual(self.swapped_out(), sorted([self.new, fourth]))

    def test_a_failed_client_start_keeps_the_failed_checkout_after_restoring(self):
        self.go_live(final=False)
        (config.STATE / "server").write_text("acme\n")
        third = self.push("third")     # no bin/ak to start
        with patch.dict(os.environ, {"AK_NOTIFY_SINK": "dry-run"}), \
                patch.object(gc, "tmp_processes", return_value=(set(), {})), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(update.update_agentkit(), 1)
        self.live(self.old)
        self.assertEqual(self.installs(), 3)
        self.assertFalse((config.STATE / update.PENDING).exists())
        self.assertIsNone(versions.kept())
        self.assertEqual(self.swapped_out(), [third])

    def left(self):
        """Each folder under `VERSIONS`, the commit in it and what git finds changed there."""
        return {path.name: (git(path, "rev-parse", "HEAD"), git(path, "status", "--porcelain"))
                for path in (config.HOME / versions.VERSIONS).iterdir()}

    def mac_move(self, name, final=True):
        """`name` live on a Mac, where nothing says what a process uses, and what it `left`."""
        commit = self.push(name)
        git(self.clone, "fetch", "-q", "origin", "main")
        with patch.object(sys, "platform", "darwin"), \
                patch.object(gc, "tmp_processes", return_value=(None, None)):
            self.assertEqual(versions.switch(self.clone, commit), "")
        if final:
            versions.keep_link().unlink()
        self.live(commit)
        return self.left()

    def spare(self, name):
        """A version swapped out before."""
        path = config.HOME / versions.VERSIONS / name
        git(self.clone, "worktree", "add", "-q", "--detach", "--lock", "--reason", versions.LOCKED,
            str(path))
        return path

    def test_a_mac_makes_each_version_in_one_it_replaced(self):
        module = self.root / "seed" / "agentkit" / "x.py"
        module.parent.mkdir()
        module.touch()
        self.enterContext(patch.object(config, "__file__", str(self.clone / "agentkit" / "x.py")))
        self.mac_move("one", final=False)       # swaps out the clone ak began as, here the way back
        self.mac_move("two", final=False)
        for name in ("three.md", "four"):       # as while no install.sh passes, or each day after
            live, written = git(self.clone, "rev-parse", "HEAD"), config.code_written()
            left = self.mac_move(name, final=name == "four")
            self.assertEqual(len(left), 2)
            self.assertIn((live, ""), left.values())
            # what ak runs changed, no module among it: an open menu starts again all the same
            self.assertEqual(config.code_written() == written, name == "three.md")

    def test_a_mac_leaves_a_version_somebody_worked_in_as_it_is(self):
        self.mac_move("one")
        (self.spare("0-added") / "mine").touch()
        (self.spare("1-changed") / "notes").write_text("mine\n")
        git(self.spare("2-committed"), "commit", "-q", "--allow-empty", "-m", "mine")
        (versions.owned(self.spare("3-locked")) / "index.lock").touch()     # as a git at work there
        before = self.left()
        for name in ("two", "three"):       # the first in a new folder, the next in the one it left
            left = self.mac_move(name)
            self.assertEqual({name: left[name] for name in before}, before)
            self.assertEqual(len(left), len(before) + 1)

    def test_a_mac_keeps_what_is_saved_while_git_works_and_the_version_of_a_failed_swap(self):
        self.mac_move("one")
        self.spare("0")
        real = versions.git

        def saving(where, *args):
            """A process working in the one taken saves a file there as git begins."""
            if args[0] == "checkout":
                (where / "mine").touch()
            return real(where, *args)
        with patch.object(versions, "git", saving):
            left = self.mac_move("two")         # in a new folder, without that file
        self.assertEqual((left["0"][1], len(left)), ("?? mine", 3))
        live, commit = git(self.clone, "rev-parse", "HEAD"), self.push("three")
        git(self.clone, "fetch", "-q", "origin", "main")
        with patch.object(sys, "platform", "darwin"), \
                patch.object(gc, "tmp_processes", return_value=(None, None)), \
                patch.object(versions, "exchange", side_effect=OSError(errno.EIO, "no swap")):
            self.assertIn("could not be swapped in", versions.switch(self.clone, commit))
        self.live(live)
        left = self.left()
        self.assertEqual(len(left), 3)
        self.assertIn((commit, ""), left.values())      # whole, for the move after
        self.assertEqual(len(self.mac_move("four")), 3)

    def test_a_mac_makes_no_version_in_the_way_back_or_with_the_record_of_one_in_use(self):
        self.mac_move("one")
        one = git(self.clone, "rev-parse", "HEAD")
        self.mac_move("two", final=False)
        kept, read, failed = versions.kept(), Path.read_text, []
        with patch.object(sys, "platform", "darwin"), \
                patch.object(gc, "tmp_processes", return_value=(None, None)), \
                patch.object(versions, "exchange", side_effect=OSError(errno.EIO, "no swap")):
            self.assertIn("could not be swapped in", versions.switch(self.clone, one, rollback=True))
        self.assertEqual((versions.kept(), self.left()[kept.name]), (kept, (one, "")))

        def unread(path, *args, **kw):
            """The way back's record not read at first, where its name still tells it."""
            if path == kept / ".git" and not failed:
                failed.append(path)
                raise OSError(errno.EIO, "I/O error")
            return read(path, *args, **kw)
        with patch.object(Path, "read_text", unread):
            left = self.mac_move("three", final=False)
        self.assertEqual((left[kept.name], len(failed)), ((one, ""), 1))
        three = git(self.clone, "rev-parse", "HEAD")
        folder = kept.parent
        (folder / "0").symlink_to(self.wt)      # a link to somebody's worktree, clean
        for name, path in (("1", self.clone), ("2", kept)):
            shutil.copytree(path, folder / name, symlinks=True)
        left = self.mac_move("four", final=False)
        self.assertEqual((versions.kept(), left[kept.name]), (kept, (one, "")))
        self.assertIn((three, ""), [at for name, at in left.items() if name not in "012"])
        self.assertEqual(((folder / "0").readlink(), left["0"]), (self.wt, (self.old, "")))
        self.assertEqual(len(left), 6)      # the clone, the way back, the one replaced, and these

    def test_a_tick_completing_during_checkout_sets_the_new_way_back(self):
        self.go_live(final=False)
        third = self.push("third")
        with patch.object(config, "BEGAN", os.stat(self.clone)), \
                patch.object(versions, "keep_times", lambda *_: versions.final(time.time())):
            self.go_live(final=False)
        self.live(third)
        self.assertEqual(git(versions.kept(), "rev-parse", "HEAD"), self.new)

    def test_a_tick_starting_during_checkout_can_confirm_before_the_next_move(self):
        self.go_live(final=False)
        now = int(time.time())
        when = self.age_keep(watch.TICK_HUNG, now)
        kept, third = versions.kept(), self.push("third")
        prepare, tick = versions.keep_times, []

        def start(*args):
            prepare(*args)
            held = self.hold_tick(0, now)
            self.addCleanup(held.close)
            tick.append((held, os.stat(self.clone)))

        with patch.object(versions, "keep_times", start), patch.object(time, "time", return_value=now):
            self.assertEqual(self.go_live(final=False), [])
        self.live(self.new)
        self.assertEqual(self.installs(), 1)
        self.assertFalse((config.STATE / update.PENDING).exists())
        self.assertEqual(self.swapped_out(), [self.old])
        self.assertEqual(versions.kept(), kept)
        self.assertEqual(versions.keep_link().lstat().st_mtime_ns, when)
        held, began = tick[0]
        with patch.object(config, "BEGAN", began):
            versions.final(now)
        held.close()
        self.assertIsNone(versions.kept())
        self.assertEqual(self.go_live(), [f"agentkit is live at {third[:12]}"])
        self.live(third)
        self.assertEqual(self.installs(), 2)

    def test_a_tick_of_the_version_replaced_ending_mid_move_leaves_its_link(self):
        real, ending = versions.exchange, []

        def exchange(one, other):
            # the tick before the move completes between its link and its exchange
            ending.append(threading.Thread(target=versions.final, args=(time.time(),)))
            ending[0].start()
            ending[0].join(1)
            real(one, other)
        with patch.object(config, "BEGAN", os.stat(self.clone)), \
                patch.object(versions, "exchange", exchange):
            self.go_live(final=False)
        ending[0].join()
        self.live(self.new)
        self.assertIsNotNone(versions.kept())

    def test_a_move_a_server_left_a_client_holds_nothing_and_its_own_is_final_once_it_starts(self):
        self.go_live(final=False)
        (config.STATE / "server").write_text("acme\n")
        ak = self.root / "seed" / "bin" / "ak"     # one that starts: a client's move tries it
        ak.parent.mkdir()
        ak.write_text("#!/bin/sh\n")
        ak.chmod(0o755)
        third = self.push("third")
        self.assertEqual(update.update_agentkit(), 0)
        self.live(third)
        self.assertIsNone(versions.kept())

    def test_an_adoption_cut_off_between_its_renames_is_finished(self):
        (self.clone / ".git").rename(versions.repository())
        self.assertEqual(self.go_live(), [f"agentkit is live at {self.new[:12]}"])
        self.live(self.new)

    def test_a_version_in_use_or_with_changes_of_its_own_stays(self):
        self.go_live()
        (self.clone / "mine").write_text("somebody's\n")      # against the owner's rule
        third = self.push("third")
        self.go_live()
        fourth = self.push("fourth")
        self.go_live()
        used = next(path for path in (config.HOME / versions.VERSIONS).iterdir()
                    if git(path, "rev-parse", "HEAD") == third)
        self.held = {str(used.resolve() / "agentkit")}         # a process working in it
        fifth = self.push("fifth")
        self.go_live()
        self.live(fifth)
        self.assertEqual(self.swapped_out(), sorted([self.new, third, fourth]))
        kept = [path for path in (config.HOME / versions.VERSIONS).iterdir()
                if (path / "mine").exists()]
        self.assertEqual([(path / "mine").read_text() for path in kept], ["somebody's\n"])
        # nor one whose changes git could not read
        unread = next(path for path in (config.HOME / versions.VERSIONS).iterdir()
                      if git(path, "rev-parse", "HEAD") == fourth)
        Path(git(unread, "rev-parse", "--absolute-git-dir"), "index").write_bytes(b"cut")
        sixth = self.push("sixth")
        self.go_live()
        self.live(sixth)
        self.assertEqual(self.swapped_out(), sorted([self.new, third, fourth, fifth]))

    def pruned_unseen(self, path):
        """A prune by whatever cannot see `path`, from a run's worktree of the same repository."""
        away = self.root / "away"
        path.rename(away)
        git(self.wt, "worktree", "prune")
        away.rename(path)

    def test_no_prune_takes_the_record_of_the_version_live(self):
        self.go_live()
        self.pruned_unseen(self.clone)
        self.live(self.new)

    def test_the_version_the_code_before_the_lock_put_live_is_locked_at_its_next_tick(self):
        self.go_live()
        third = self.push("third")
        self.interrupt_after_swap()
        self.assertEqual(versions.kept(), next(     # made before the swap: the version replaced
            path for path in (config.HOME / versions.VERSIONS).iterdir()
            if git(path, "rev-parse", "HEAD") == self.new))
        # ~/agentkit's record, as that code left it: no lock, and the path of the version swapped out
        record = Path(git(self.clone, "rev-parse", "--absolute-git-dir"))
        (record / "locked").unlink()
        self.go_live()      # its install, owed, and nothing to move
        self.pruned_unseen(Path((record / "gitdir").read_text().strip()).parent)
        self.live(third)

    def test_a_version_git_will_not_remove_leaves_no_record(self):
        self.go_live()
        third = self.push("third")
        self.go_live()
        real = versions.git

        def refusing(where, *args):
            return (1, "refused") if args[:2] == ("worktree", "remove") else real(where, *args)
        swapped = next(path for path in (config.HOME / versions.VERSIONS).iterdir()
                       if git(path, "rev-parse", "HEAD") == self.new)
        with patch.object(versions, "git", refusing):
            versions.remove(swapped)
        self.assertFalse(swapped.exists())
        self.assertNotIn(self.new, git(self.clone, "worktree", "list", "--porcelain"))
        self.live(third)

    def test_checkout_and_pinned_resume_ignore_inherited_git_env(self):
        (self.clone / "bin").mkdir()
        # Simulates a pre-fix pinned bin/ak whose startup resolves its commit with raw os.environ.
        (self.clone / "bin" / "ak").write_text(
            "import json, os, subprocess, sys\n"
            "from pathlib import Path\n"
            "src = Path.home() / 'agentkit'\n"
            "pin = Path(__file__).resolve().parents[1]\n"
            "rev = subprocess.run(['git', '-C', str(src), 'rev-parse', '--verify',\n"
            "                      f'{pin.name}^{{commit}}'], capture_output=True, text=True)\n"
            "if rev.returncode:\n"
            "    print(f'cannot read ak version: {rev.stderr.strip()}', file=sys.stderr)\n"
            "    raise SystemExit(2)\n"
            "print(json.dumps({'sha': rev.stdout.strip(), 'argv': sys.argv[1:],\n"
            "                  'env': dict(os.environ)}))\n"
        )
        git(self.clone, "add", "bin/ak")
        git(self.clone, "commit", "-q", "-m", "bin/ak")
        commit = git(self.clone, "rev-parse", "HEAD")

        other = self.root / "other"
        other.mkdir()
        git(other, "init", "-q", "-b", "main")
        tracked = other / "tracked.txt"
        tracked.write_text("base\n")
        git(other, "add", "tracked.txt")
        git(other, "commit", "-q", "-m", "other")
        tracked.write_text("staged\n")
        git(other, "add", "tracked.txt")
        tracked.write_text("working\n")

        def snapshot():
            paths = (other / ".git" / "HEAD", other / ".git" / "index",
                     other / ".git" / "config", tracked)
            return [(p.name, p.read_bytes()) for p in paths] + [("refs", git(other, "show-ref"))]

        before = snapshot()
        repo_local = {
            "GIT_DIR": str(other / ".git"),
            "GIT_COMMON_DIR": str(other / ".git"),
            "GIT_WORK_TREE": str(other),
            "GIT_IMPLICIT_WORK_TREE": "1",
            "GIT_INDEX_FILE": str(other / ".git" / "index"),
            "GIT_PREFIX": "sub/",
            "GIT_OBJECT_DIRECTORY": str(other / ".git" / "objects"),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(other / ".git" / "objects"),
            "GIT_CONFIG": str(other / ".git" / "config"),
            "GIT_QUARANTINE_PATH": str(other / ".git" / "objects" / "incoming"),
        }
        inherited = {
            **repo_local,
            "GIT_CONFIG_PARAMETERS": "'core.bare=true' 'safe.bareRepository=explicit'",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.worktree",
            "GIT_CONFIG_VALUE_0": str(other),
        }
        with patch.dict(os.environ, inherited), versions.checkout(self.clone) as pinned:
            self.assertEqual(pinned, (config.HOME / versions.VERSIONS / commit).resolve())
            self.assertTrue((pinned / "bin" / "ak").is_file())
        run_dir = config.RUNS / "fix-api"
        run_dir.mkdir()
        record.save_state(run_dir, {"state": "interrupted", "ak_checkout": str(pinned),
                                    "recovery_pending": True})
        for env in ({"GIT_DIR": str(other / ".git")}, inherited):
            with self.subTest(dispatch=sorted(env)), patch.dict(os.environ, env), \
                    patch.object(versions, "enter") as enter:
                versions.dispatch(["run", "resume", run_dir.name])
                enter.assert_called_once_with(pinned)
        # Real execv handoff from this launcher into a pre-fix pinned bin/ak drops repo-local
        # Git variables while preserving caller config controls.
        caller = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "acme.requested",
                  "GIT_CONFIG_VALUE_0": "retained"}
        for extra in ({"GIT_DIR": str(other / ".git")}, {**repo_local, **caller}):
            with self.subTest(handoff=sorted(extra)):
                proc = subprocess.run(
                    [sys.executable, str(base.REPO / "bin" / "ak"), "run", "resume", run_dir.name],
                    cwd=other, env={**os.environ, **extra},
                    capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                said = json.loads(proc.stdout)
                self.assertEqual(said["sha"], commit)
                self.assertEqual(said["argv"], ["run", "resume", run_dir.name])
                for key in repo_local:
                    self.assertNotIn(key, said["env"])
                if "GIT_CONFIG_COUNT" in extra:
                    self.assertEqual(said["env"].get("GIT_CONFIG_COUNT"), "1")
                    self.assertEqual(said["env"].get("GIT_CONFIG_VALUE_0"), "retained")
        self.assertEqual(snapshot(), before)

    def age_keep(self, seconds, now):
        link = versions.keep_link()
        mark = now - seconds
        os.utime(link, (mark, mark), follow_symlinks=False)
        return link.lstat().st_mtime_ns

    def hold_tick(self, seconds, now):
        held = watch.tick_lock()
        self.assertIsNotNone(held)
        mark = now - seconds
        os.utime(watch.tick_lock_path(), (mark, mark))
        return held

    def test_a_late_forward_move_waits_for_a_healthy_tick_then_catches_up(self):
        now = int(time.time())
        self.go_live(final=False)
        when = self.age_keep(watch.TICK_HUNG, now)
        tick = os.stat(self.clone)
        third = self.push("third")
        held = self.hold_tick(watch.TICK_HUNG - 1, now)
        self.addCleanup(held.close)
        with patch.object(update.time, "time", return_value=now), \
                patch.object(watch.time, "time", return_value=now):
            self.assertEqual(watch.tick_running(), (os.getpid(), watch.TICK_HUNG - 1))
            with patch.object(update, "live_tick") as live_tick:
                self.assertEqual(self.go_live(final=False), [])
            live_tick.assert_called_once()
            self.live(self.new)
            self.assertEqual(self.installs(), 1)
            self.assertEqual(versions.keep_link().lstat().st_mtime_ns, when)
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(update.update_agentkit(pull=third), 0)
            self.assertEqual(out.getvalue().splitlines(),
                             ["update: agentkit: moves once the tick running now completes"])
            self.live(self.new)
            self.assertEqual(self.installs(), 1)
            self.assertEqual(versions.keep_link().lstat().st_mtime_ns, when)
        with patch.object(config, "BEGAN", tick):
            versions.final(now)
        held.close()
        self.assertFalse(versions.keep_link().is_symlink())
        self.assertEqual(self.go_live(final=False), [f"agentkit is live at {third[:12]}"])
        self.live(third)
        self.assertEqual(self.installs(), 2)
        self.assertEqual(git(versions.kept(), "rev-parse", "HEAD"), self.new)

    def test_fresh_clock_idle_hung_or_unproven_tick_never_holds_a_forward_move(self):
        now = int(time.time())
        self.go_live(final=False)
        for name, keep_age, tick_age, tamper in (
            ("fresh clock", watch.TICK_HUNG - 1, 2, None),
            ("no active tick", watch.TICK_HUNG + 60, None, None),
            ("hung tick", watch.TICK_HUNG + 60, watch.TICK_HUNG, None),
            ("corrupt tick lock", watch.TICK_HUNG + 60, 2, "corrupt"),
            ("non-symlink keep path", watch.TICK_HUNG + 60, 2, "file"),
        ):
            with self.subTest(name):
                if tamper == "file":
                    versions.keep_link().unlink()
                    versions.keep_link().write_text("not a link\n")
                when = self.age_keep(keep_age, now)
                commit = self.push(name.replace(" ", "-"))
                held = self.hold_tick(tick_age, now) if tick_age is not None else None
                try:
                    if tamper == "corrupt":
                        held.seek(0)
                        held.truncate()
                        held.write("bad\n")
                        held.flush()
                    with patch.object(update.time, "time", return_value=now), \
                            patch.object(watch.time, "time", return_value=now):
                        self.assertEqual(self.go_live(final=False),
                                         [f"agentkit is live at {commit[:12]}"])
                finally:
                    if held is not None:
                        held.close()
                self.live(commit)
                if tamper != "file":
                    self.assertEqual(versions.keep_link().lstat().st_mtime_ns, when)
                    self.assertEqual(git(versions.kept(), "rev-parse", "HEAD"), self.old)

    def test_owed_install_standby_client_and_rollback_ignore_the_tick_hold(self):
        now = int(time.time())
        (self.root / "broken").write_text("")
        self.go_live(final=False)
        self.assertEqual(self.installs(), 1)
        when = self.age_keep(watch.TICK_HUNG + 60, now)
        held = self.hold_tick(2, now)
        self.addCleanup(held.close)
        with patch.object(update.time, "time", return_value=now), \
                patch.object(watch.time, "time", return_value=now):
            # Owed install.sh retry runs, and a newer commit still supersedes it.
            self.go_live(final=False)
            self.assertEqual(self.installs(), 2)
            (self.root / "broken").unlink()
            ak = self.root / "seed" / "bin" / "ak"
            ak.parent.mkdir()
            ak.write_text("#!/bin/sh\n")
            ak.chmod(0o755)
            third = self.push("third")
            self.assertEqual(self.go_live(final=False), [f"agentkit is live at {third[:12]}"])
            self.live(third)
            self.assertEqual(self.installs(), 3)
            self.assertEqual(versions.keep_link().lstat().st_mtime_ns, when)
            # Standby keeps its own wait and retry semantics; plain clients still move.
            (config.STATE / "server").write_text("acme\n")
            (config.TMP / standby.FOLDER).mkdir()
            fourth = self.push("fourth")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(update.update_agentkit(pull=fourth), 0)
            self.assertEqual(out.getvalue().splitlines(),
                             ["update: agentkit: moves once a pass of the version live now completes"])
            self.live(third)
            (config.STATE / update.PENDING).touch()
            with redirect_stdout(io.StringIO()):
                self.assertEqual(update.update_agentkit(pull=fourth), 0)
            self.live(third)
            self.assertEqual(self.installs(), 4)
            (config.TMP / standby.FOLDER).rmdir()
            with redirect_stdout(io.StringIO()):
                self.assertEqual(update.update_agentkit(), 0)
            self.live(fourth)
            self.assertIsNone(versions.kept())
        # Rollback is never delayed by an active tick.
        (config.STATE / "server").unlink()
        fifth = self.push("fifth")
        self.assertEqual(self.go_live(final=False), [f"agentkit is live at {fifth[:12]}"])
        self.age_keep(back.WAIT + 60, now)
        with patch.object(back.time, "time", return_value=now), \
                patch.dict(os.environ, {"AK_NOTIFY_SINK": "dry-run"}), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(back.main(["--when-broken"]), 0)
        self.live(fourth)
        self.assertIsNone(versions.kept())


if __name__ == "__main__":
    unittest.main(verbosity=2)
