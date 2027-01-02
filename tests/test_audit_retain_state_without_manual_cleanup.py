"""Finding 11: automatic conservative retention and useful history, entirely offline.

All writable state, fake adapters and socket directories live inside this checkout. No
collector is ever pointed at the owner's ~/.agentkit, and no real model or account is used.
"""

from contextlib import ExitStack, nullcontext, redirect_stdout, suppress
import errno
import fcntl
import gzip
import io
import itertools
import json
import mmap
import os
from pathlib import Path
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zlib

REAL_TMUX = shutil.which("tmux")
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.hand_in import scripted
from fixtures.sandbox import private_sweep
from fixtures.tick import only_passes
from agentkit import closed_stream, config, gate, gc, gitcall, host, menu, notify, orch, retention, run, status, update, watch
from agentkit import record as run_record

DAY = 86400
RETENTION = ("collection", "exit clocks", "seat sweep")    # the tick's retention passes


class RetainState(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-retention-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        # Unlistable from creation: no reader of the checkout ever learns the fixture's name,
        # whose access times the snapshots compare. Cleanup restores the permission itself.
        self.root = Path(tmp.name) / "hidden" / "fixture"
        self.root.parent.mkdir(0o300)
        self.root.mkdir()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(config, "HOME", self.root / ".agentkit"))
        for name in ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK"):
            self.stack.enter_context(patch.object(config, name, config.HOME / name.lower()))
        self.stack.enter_context(patch.object(config, "CODE", self.root / "code"))
        sockets, binaries, adapters = (self.root / name for name in ("sockets", "bin", "adapters"))
        for directory in (sockets, binaries, adapters):
            directory.mkdir(mode=0o700)
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "PATH": f"{binaries}:{os.environ['PATH']}",
            "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "", "AK_RUN_ROLE": "",
            "AK_RUN_LOG": "", "AGENTKIT_DISCORD_WEBHOOK": "off", "TMUX": "",
            "AGENTKIT_TMUX_SOCKET": "agentkit-test", "TMUX_TMPDIR": str(sockets),
            "AGENTKIT_GC_DISK_PERCENT": "100", "PYTHONDONTWRITEBYTECODE": "1",
            "RETENTION_FIXTURE": str(self.root), config.ADAPTER_DIR_ENV: str(adapters)}))
        self.script(binaries / "tmux", '''import os, sys
assert sys.argv[1:3] == ["-L", "agentkit-test"], sys.argv
assert os.environ["TMUX_TMPDIR"].startswith(os.environ["RETENTION_FIXTURE"])
print("no server running on fixture socket")
sys.exit(1)
''')
        for executable in ("gh", "claude", "codex", "muse"):
            self.script(binaries / executable, 'raise AssertionError("external call forbidden")\n')
        self.stack.enter_context(patch.object(notify, "post", side_effect=AssertionError("Discord")))
        self.stack.enter_context(patch.object(gitcall, "gh", side_effect=AssertionError("GitHub")))
        self.stack.enter_context(patch.object(orch, "sessions", return_value=[]))
        self.stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        self.stack.enter_context(patch.object(host, "host_readings", return_value={
            "free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
            "unit_memory_current_mb": 100, "unit_memory_high_mb": 1000}))
        self.stack.enter_context(patch.object(gate, "SLOT_POLL", .01))
        config.ensure_dirs()
        private_sweep(self)
        self.cfg = config.load()
        workers = self.cfg["defaults"]["workers"]
        self.executor = workers[0]
        self.reviewer = next(n for n in workers if config.model(self.cfg, n)["provider"] !=
                             config.model(self.cfg, self.executor)["provider"])
        for harness in {m["harness"] for m in self.cfg["models"].values()}:
            self.script(adapters / f"{harness}.sh", '''import json, pathlib, sys
if sys.argv[1] == "usage":
    print('{"meters":[{"name":"weekly","used":0}]}'); sys.exit(0)
if sys.argv[1] == "reset-status":
    print('{"available":0}'); sys.exit(0)
assert sys.argv[1] == "run", sys.argv
out = pathlib.Path(sys.argv[6])
review = pathlib.Path(sys.argv[5]).read_text().startswith("You are the reviewer")
if not review:
    pathlib.Path(sys.argv[4], "deliverable.txt").write_text("unique fixture output")
(out / "final.md").write_text("VERDICT: PASS\\n## Findings\\n- none" if review else "## Summary\\nDelivered.")
(out / "session_id").write_text("fake-review" if review else "fake-execute")
''')
        self.now = time.time()
        self.head = None
        self.children = []
        # Only fixture-owned processes are visible to this offline test. Production's
        # unreadable-process refusal is tested separately; never inspect account processes.
        self.stack.enter_context(patch.object(retention, "process_dirs", side_effect=lambda:
            [Path(f"/proc/{os.getpid()}"), *[Path(f"/proc/{c.pid}") for c in self.children
                                          if c.poll() is None]]))
        self.addCleanup(self.stop_children)

    def checkout(self):
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q", "-b", "main")
        self.git(self.repo, "config", "user.name", "fixture")
        self.git(self.repo, "config", "user.email", "fixture@localhost")
        (self.repo / "tracked").write_text("committed result\n")
        (self.repo / ".gitignore").write_text("node_modules/\n.env\nexports/\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "fixture base")
        self.head = self.git(self.repo, "rev-parse", "HEAD")

    def script(self, path, body):
        path.write_text(f"#!{sys.executable}\n{scripted(body)}")
        path.chmod(0o755)

    def git(self, repo, *args):
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                              env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def stop_children(self):
        for child in self.children:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=10)

    def old(self, path, age=20 * DAY):
        # Walk links themselves, never their targets. Fake clock ages are the only aging used.
        if not path.is_symlink() and path.is_dir():
            for child in path.iterdir():
                self.old(child, age)
        os.utime(path, (self.now - age, self.now - age), follow_symlinks=False)

    def receipt(self, name, state="pass", age=20 * DAY, **extra):
        directory, wt = config.RUNS / name, config.WT / name
        directory.mkdir()
        if self.head is None:
            self.checkout()
        self.git(self.repo, "worktree", "add", "-q", str(wt), "-b", "ak/" + name)
        record = {"run_id": name, "title": name, "state": state, "verdict": "PASS",
                  "repo": str(self.repo), "worktree": str(wt), "branch": "ak/" + name,
                  "base": "main", "delivery_sha": self.head, "merged": True,
                  "started_at": self.now - age - 300, "finished_at": self.now - age,
                  "pid": 99999999, "reported": True, "launched_session": None,
                  "executor": self.executor, "reviewer": self.reviewer, **extra}
        run_record.save_state(directory, record)
        (directory / "result.md").write_text("result and delivery location\n")
        (directory / "task.md").write_text("task\n")
        (directory / "log.txt").write_text("diagnostics\n" * 1000)
        (directory / "attachment.txt").write_text("user attachment survives\n")
        self.old(directory, age)
        return directory, wt

    def ephemeral(self, name, kind="smoke", age=20 * DAY, finished=True, **owner):
        path = config.TMP / name
        if kind == "smoke":
            path.mkdir()
            (path / "fixture.txt").write_text("disposable test files\n")
        else:
            path.write_text("temporary stream\n")
        retention.begin(path, kind)
        record = retention.read_json(retention.marker(path))
        record.update({"pid": 99999999, "process_identity": None, "created_at": self.now - age, **owner})
        if finished:
            record["finished_at"] = self.now - age
        retention.marker(path).write_text(json.dumps(record))
        self.old(path, age)
        self.old(retention.marker(path), age)
        return path

    def capture(self, command, args):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(command(args), 0)
        return output.getvalue()

    def snapshot(self, path, access_times=True):
        # Include inode, ownership, modes, contents and all filesystem timestamps. Reads in
        # this snapshot use the same no-atime primitive, so the assertion cannot hide writes.
        result = {}
        def visit(item):
            info = item.lstat()
            data = None if item.is_symlink() else (
                retention.read_bytes(item) if item.is_file() else None)
            result[str(item)] = (info.st_mode, info.st_uid, info.st_gid, info.st_ino,
                                 info.st_nlink, info.st_size, info.st_atime_ns if access_times else None,
                                 info.st_mtime_ns, info.st_ctime_ns, data)
            if not item.is_symlink() and item.is_dir():
                for child in retention.children(item):
                    visit(child)
        visit(path)
        return result

    def test_readers_of_the_checkout_never_reach_the_fixture_even_during_setup(self):
        if os.geteuid() == 0:
            self.skipTest("root reads a directory it has no permission for")
        # Git, grep or a parallel test list the checkout with ordinary reads, also while
        # setUp builds the fixture; the snapshots compare access times, so none may reach it.
        others, seen, mkdir = set(REPO.glob(".ak-test-retention-*")), set(), os.mkdir
        def reader(*args, **kwargs):
            mkdir(*args, **kwargs)
            for top in set(REPO.glob(".ak-test-retention-*")) - others:
                seen.update(directory for directory, _, _ in os.walk(top))
        with patch.object(os, "mkdir", reader):
            self.setUp()
            self.checkout()
        before = self.snapshot(self.root)
        for directory in seen:
            with suppress(OSError):     # a parallel run's fixture may be gone already
                os.listdir(directory)
        self.assertEqual(self.snapshot(self.root), before)

    def test_month_fixture_exact_plan_removal_identity_idempotency_and_history(self):
        merged, merged_wt = self.receipt("01-merged")
        (merged_wt / "node_modules").mkdir()
        (merged_wt / "node_modules" / "generated").write_text("reconstructible dependencies")
        failed, failed_wt = self.receipt("02-failed", state="fail", merged=False)
        interrupted, _ = self.receipt("03-interrupted", state="interrupted", merged=False,
                                      finished_at=None, interrupted_at=self.now - 20 * DAY)
        active, _ = self.receipt("04-active", state="running", merged=False,
                                 finished_at=None, **run_record.process_owner())
        recent, recent_wt = self.receipt("05-recent", age=60)
        unmerged, _ = self.receipt("06-unmerged", merged=False)
        scratch, scratch_wt = self.receipt("07-scratch", scratch=True, repo=None, merged=False)
        work = config.WORK / scratch.name
        work.mkdir()
        (work / "deliverable").write_text("cannot reconstruct this")
        record = run_record.read_state(scratch)
        record["worktree"] = str(work)
        run_record.save_state(scratch, record)
        old_smoke = self.ephemeral("smoke-old")
        old_view = self.ephemeral("view-old.txt", "viewer")
        old_update = self.ephemeral("update-old.log", "update")
        self.ephemeral("smoke-recent", age=60)
        # A dead interrupted writer is tmp like any other: a day, not a month.
        interrupted_tmp = self.ephemeral("smoke-interrupted", finished=False)
        abandoned = self.ephemeral("smoke-abandoned", age=31 * DAY, finished=False)
        live = self.ephemeral("view-live.txt", "viewer", **run_record.process_owner())
        foreign = config.TMP / "smoke-foreign"
        foreign.mkdir()
        (foreign / "keep").write_text("a name is not ownership")
        self.old(foreign)
        link = config.TMP / "smoke-link"
        link.symlink_to(foreign, target_is_directory=True)
        # A link *inside* an owned tree is removed as a link; its foreign target is untouched.
        (old_smoke / "external").symlink_to(foreign, target_is_directory=True)
        self.old(old_smoke)
        # Merged checkouts and their logs go on the first pass. A failed checkout older
        # than a week goes too. A delivered scratch workspace stays with its run directory.
        # Tmp older than a day goes.
        paths = {str(merged_wt), str(merged / "log.txt"), str(recent_wt), str(recent / "log.txt"),
                 str(failed_wt), str(old_smoke), str(old_view), str(old_update),
                 str(abandoned), str(interrupted_tmp)}
        before = self.snapshot(self.root)
        plan = gc.gc_plan()
        self.assertEqual({p["path"] for p in plan}, paths)
        dry = self.capture(gc.cmd_gc, ["--dry-run"])
        after_plan = self.snapshot(self.root)
        self.assertEqual([key for key in before if before[key] != after_plan.get(key)], [])
        self.assertEqual(after_plan, before)
        for path in paths:
            self.assertIn(path, dry)
        removed = gc.gc(lambda _: None)
        self.assertEqual(set(removed), paths)
        self.assertFalse(merged_wt.exists())
        self.assertFalse(recent_wt.exists())
        self.assertFalse(failed_wt.exists())
        self.assertEqual((work / "deliverable").read_text(), "cannot reconstruct this")
        gone = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "--verify", "--quiet",
                               "refs/heads/ak/01-merged"], capture_output=True, text=True)
        self.assertNotEqual(gone.returncode, 0, "the local branch survived the merged checkout")
        self.assertTrue((merged / "result.md").exists())
        self.assertEqual(gzip.decompress((merged / "log.txt.gz").read_bytes()), b"diagnostics\n" * 1000)
        self.assertEqual((merged / "attachment.txt").read_text(), "user attachment survives\n")
        # The git worktree the receipt first cut is no longer the run's checkout; the
        # scratch workspace it was pointed at goes only with its run directory.
        self.assertTrue(all(p.exists() for p in (scratch_wt, live, foreign)))
        self.assertTrue(link.is_symlink())
        after = self.snapshot(config.HOME)
        self.assertEqual(gc.gc(lambda _: None), [])
        self.assertEqual(self.snapshot(config.HOME), after)
        rows = json.loads(self.capture(status.cmd_status, ["--json"]))
        self.assertEqual(rows[0]["run_id"], active.name)
        self.assertTrue({interrupted.name, unmerged.name}.issubset({s["run_id"] for s in rows}))
        self.assertNotIn(failed.name, {s["run_id"] for s in rows})
        self.assertNotIn(merged.name, {s["run_id"] for s in rows})
        history = json.loads(self.capture(status.cmd_status, ["--history", "--json"]))
        self.assertIn(failed.name, {s["run_id"] for s in history})
        old = next(s for s in history if s["run_id"] == merged.name)
        self.assertEqual({k: old[k] for k in run_record.read_state(merged)}, run_record.read_state(merged))
        self.assertEqual(old["paths"]["result"], str(merged / "result.md"))
        self.assertFalse(old["paths"]["workspace_present"])
        self.assertIn(str(merged / "result.md"), self.capture(status.cmd_status, [merged.name]))
        self.assertIn("--history", self.capture(status.cmd_status, []))
        # The compressed log still holds the diagnostics `ak run status` reads.
        self.assertEqual(gzip.decompress((merged / "log.txt.gz").read_bytes()), b"diagnostics\n" * 1000)

    def test_pressure_keeps_recent_failed_unmerged_and_unique_work(self):
        old, old_wt = self.receipt("two-days", age=2 * DAY)
        recent, recent_wt = self.receipt("today", age=60)
        failed, failed_wt = self.receipt("failed", state="fail", merged=False)
        unmerged, unmerged_wt = self.receipt("unmerged", merged=False)
        self.ephemeral("view-today.txt", "viewer", age=60)
        old_view = self.ephemeral("view-two-days.txt", "viewer", age=2 * DAY)
        dirty, dirty_wt = self.receipt("dirty")
        (dirty_wt / "tracked").write_text("unique uncommitted work")
        ignored, ignored_wt = self.receipt("ignored")
        (ignored_wt / ".env").write_text("unique ignored output")
        extra, extra_wt = self.receipt("extra-commit")
        (extra_wt / "unique").write_text("new commit after merge")
        self.git(extra_wt, "add", ".")
        self.git(extra_wt, "commit", "-qm", "unique work")
        foreign, _ = self.receipt("foreign-path")
        state = run_record.read_state(foreign)
        state["worktree"] = str(self.repo)
        run_record.save_state(foreign, state)
        # Merged checkouts go without waiting out the week, and tmp older than a day goes,
        # pressure or not. A failed checkout of twenty days goes; unique and unmerged work stays.
        expected = {str(old_wt), str(old / "log.txt"), str(recent_wt), str(recent / "log.txt"),
                    str(failed_wt), str(old_view)}
        self.assertEqual({item["path"] for item in gc.gc_plan()}, expected)
        with patch.object(gc, "disk_pressure", return_value=(99, 85)):
            self.assertEqual({item["path"] for item in gc.gc_plan()}, expected)
            self.assertEqual(set(gc.gc(lambda _: None)), expected)
            self.assertEqual(gc.gc(lambda _: None), [])
        for directory in (unmerged, dirty, ignored, extra, foreign):
            self.assertTrue((directory / "log.txt").exists())
        self.assertTrue((failed / "log.txt").exists())
        self.assertFalse((recent / "log.txt").exists())
        for path in (unmerged_wt, dirty_wt, ignored_wt, extra_wt):
            self.assertTrue(path.exists())
        self.assertFalse(recent_wt.exists())
        self.assertFalse(failed_wt.exists())
        self.assertEqual((dirty_wt / "tracked").read_text(), "unique uncommitted work")

    def test_active_handles_leases_symlinks_and_interrupted_writes(self):
        view = self.ephemeral("view-held.txt", "viewer")
        ready = self.root / "ready"
        child = subprocess.Popen([sys.executable, "-c", "import pathlib,sys,time; "
                                  "f=open(sys.argv[1]); pathlib.Path(sys.argv[2]).touch(); time.sleep(60)",
                                  str(view), str(ready)])
        self.children.append(child)
        deadline = time.monotonic() + 10
        while not ready.exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        held = self.ephemeral("smoke-lease")
        partial = self.ephemeral("smoke-partial")
        receipt = retention.marker(partial)
        receipt.with_name(receipt.name + ".part").write_text('{"unfinished":')
        symlinked = self.ephemeral("view-link.txt", "viewer")
        symlinked.unlink()
        symlinked.symlink_to(view)
        corrupt = self.ephemeral("smoke-corrupt")
        retention.marker(corrupt).write_text("{")
        with retention.marker(held).open() as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            self.assertEqual(gc.gc_plan(), [])
            self.assertEqual(gc.gc(lambda _: None), [])
        child.terminate()
        child.wait(timeout=10)
        candidates = {item["path"] for item in gc.gc_plan()}
        self.assertEqual(candidates, {str(view), str(held)})
        # A file changed since planning cannot be removed by a cached candidate.
        item = next(i for i in gc.gc_plan() if i["path"] == str(view))
        view.write_text("a writer returned")
        self.assertFalse(retention.remove_ephemeral(item))
        self.assertTrue(view.exists())

    def test_planning_does_not_dereference_worktree_archive_or_partial_symlinks(self):
        directory, wt = self.receipt("symlink-checkout")
        self.git(self.repo, "worktree", "remove", str(wt))
        wt.symlink_to(self.repo, target_is_directory=True)
        logs, _ = self.receipt("symlink-archive")
        (logs / "log.txt.gz").symlink_to(directory / "log.txt")
        ephemeral = self.ephemeral("smoke-part-link")
        marker = retention.marker(ephemeral)
        marker.with_name(marker.name + ".part").symlink_to(directory / "run.json")
        (config.STATE / "model-held.json").write_text("{}")
        (config.STATE / "session-acme.json").write_text('{"conversation":"held"}')
        before = self.snapshot(self.root)
        plan = gc.gc_plan()
        after = self.snapshot(self.root)
        self.assertEqual([key for key in before if before[key] != after.get(key)], [])
        self.assertEqual(after, before)
        self.assertEqual({item["path"] for item in plan}, {str(config.WT / logs.name)})
        # Foreign hard-linked data cannot acquire ownership by being put in a temporary tree.
        hard = self.ephemeral("smoke-hardlink")
        os.link(directory / "attachment.txt", hard / "foreign-data")
        self.old(hard)
        self.assertNotIn(str(hard), {item["path"] for item in gc.gc_plan()})

    def test_malformed_receipts_do_not_authorize_retention(self):
        nan, nan_wt = self.receipt("nan", finished_at=float("nan"))
        for name, fields in (("bad-pid", {"pid": "not-a-pid"}),
                             ("bad-identity", {"process_identity": ["unreadable"]}),
                             ("bad-worktree", {"worktree": ["foreign"]})):
            self.receipt(name, **fields)
        artifact = self.ephemeral("smoke-bad-clock")
        path = retention.marker(artifact)
        record = retention.read_json(path)
        record["finished_at"] = float("nan")
        path.write_text(json.dumps(record))
        self.old(path)
        bad_kind = self.ephemeral("smoke-bad-kind")
        kind_path = retention.marker(bad_kind)
        record = retention.read_json(kind_path)
        record["kind"] = ["smoke"]
        kind_path.write_text(json.dumps(record))
        self.old(kind_path)
        # A NaN clock does not keep a merged checkout whose loop is gone. A pid or
        # identity that cannot be read, or a worktree that is not the run's, still
        # authorises nothing, and neither does a tmp receipt with a NaN clock.
        expected = {str(nan_wt), str(nan / "log.txt")}
        self.assertEqual({item["path"] for item in gc.gc_plan()}, expected)
        self.assertEqual(set(gc.gc(lambda _: None)), expected)
        self.assertFalse(nan_wt.exists())
        for name in ("bad-pid", "bad-identity", "bad-worktree"):
            self.assertTrue((config.WT / name).exists(), name)
        self.assertTrue((config.TMP / "smoke-bad-clock").exists())
        self.assertTrue((config.TMP / "smoke-bad-kind").exists())

    def test_fake_run_deliverables_and_viewer_receipts_are_kept(self):
        task = self.root / "task.md"
        task.write_text("---\nrepo: none\nrounds: 1\n---\n# Fixture\n\n## Done when\n```bash\ntest -f deliverable.txt\n```\n")
        self.capture(run.main, [str(task), "--exec", self.executor, "--review", self.reviewer])
        directory = run_record.run_dirs()[0]
        state = run_record.read_state(directory)
        self.assertEqual(state["state"], "pass")
        work = Path(state["worktree"])
        # `ak run status` names the result; the menu no longer follows runs.
        self.assertIn(str(directory / "result.md"), self.capture(status.cmd_status, [directory.name]))
        # The scratch workspace is the delivery and outlives the run. A recent finished_at
        # keeps the run directory and it; ageing the directory's mtime is not the clock
        # that collects them. The run's own clock is, and they go together once its
        # writer -- this process, which ran it in-process -- is gone.
        self.assertEqual((work / "deliverable.txt").read_text(), "unique fixture output")
        self.assertIn("deliverable.txt", (directory / "result.md").read_text())
        self.old(directory, 31 * DAY)
        with patch.object(gc, "disk_pressure", return_value=(99, 85)):
            gc.gc(lambda _: None)
        self.assertTrue((directory / "result.md").exists())
        self.assertTrue((work / "deliverable.txt").exists())
        state = run_record.read_state(directory)
        state.update(started_at=self.now - 31 * DAY, finished_at=self.now - 31 * DAY,
                     pid=99999999, process_identity=None)
        run_record.save_state(directory, state)
        gc.gc(lambda _: None)
        self.assertFalse(directory.exists())
        self.assertFalse(work.exists())

    def test_real_smoke_layout_collects_stale_sockets_but_preserves_live_ones(self):
        smoke = self.ephemeral("smoke-with-sockets")
        # A relative bind name protects every same-named socket on the host, so another
        # process running this test must not share ours.
        own = f"-{os.getpid()}"
        def bind(directory, name="agentkit-test" + own):
            directory.mkdir(parents=True, exist_ok=True)
            sock = socket.socket(socket.AF_UNIX)
            previous = Path.cwd()
            try:
                os.chdir(directory)     # private relative path avoids UNIX's pathname limit
                sock.bind(name)
                sock.listen()
            finally:
                os.chdir(previous)
            return sock
        for directory in ("tmux", "ovt", "seen-tmux", "stall-tmux", "runs-tmux"):
            bind(smoke / directory / f"tmux-{os.getuid()}").close()
        self.old(smoke)
        active = self.ephemeral("smoke-live-socket")
        live = bind(active / "tmux", "live-viewer" + own)
        self.addCleanup(live.close)
        self.old(active)
        before = self.snapshot(config.HOME)
        with patch.object(retention, "unix_sockets", return_value=None):
            self.assertEqual(gc.gc_plan(), [])
        plan = gc.gc_plan()
        self.assertEqual({item["path"] for item in plan}, {str(smoke)})
        self.capture(gc.cmd_gc, ["--dry-run"])
        self.assertEqual(self.snapshot(config.HOME), before)
        self.assertEqual(gc.gc(lambda _: None), [str(smoke)])
        self.assertTrue(active.exists())
        self.assertEqual(gc.gc(lambda _: None), [])
        live.close()
        self.assertEqual(gc.gc(lambda _: None), [str(active)])
        self.assertEqual(gc.gc(lambda _: None), [])

    def run_smoke(self, check="", *, home=None, before="", after=""):
        """Run just the sandbox setup and shared result around a stand-in check."""
        source = (REPO / "tests/smoke.sh").read_text()
        setup = source[source.index('WORK="$HOME/.agentkit/tmp/smoke-'):source.index("# --- the suite's own tmux")]
        result = source[source.index("# --- shared result"):]
        body = "\n".join((before, setup, '. "$REPO/tests/acceptance.sh"', check, result, after))
        env = dict(HOME=str(home or self.root), REPO=str(REPO), PATH=os.environ["PATH"])
        return subprocess.run(["bash", "-uc", 'eval "$1"', "smoke", body], env=env, cwd=self.root,
                              start_new_session=True, capture_output=True, text=True)

    def test_same_second_updates_use_unique_logs_and_optional_registration(self):
        self.muse_install_layout()
        with patch.object(update, "fresh_unavailable", return_value=""), \
                patch.object(update, "version", return_value="1.0.0"), \
                patch.object(update, "step", return_value=True), \
                patch.object(update, "fresh_gate", return_value=(True, "fixture passed")), \
                patch.object(update, "datetime") as clock, redirect_stdout(io.StringIO()):
            clock.now.return_value = __import__("datetime").datetime(2026, 9, 11, 12, 0, 0)
            for _ in range(2):
                self.assertEqual(update.main([]), 0)
        logs = list(config.TMP.glob("update-*.log"))
        self.assertEqual(len(logs), 2)
        self.assertTrue(all(retention.read_json(retention.marker(log))["finished_at"] for log in logs))
        alias = self.root / "symlinked-home"
        alias.symlink_to(config.HOME, target_is_directory=True)
        with patch.object(config, "TMP", alias / "tmp"):
            directory, wt = self.receipt("view-without-registration", age=60)
            with redirect_stdout(io.StringIO()):
                status.cmd_status([directory.name])
            self.assertEqual(list(config.TMP.glob("view-*.txt")), [])
            with patch.object(update, "fresh_unavailable", return_value=""), \
                    patch.object(update, "version", return_value="1.0.0"), \
                    patch.object(update, "step", return_value=True), \
                    patch.object(update, "fresh_gate", return_value=(True, "fixture passed")), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(update.main([]), 0)
            self.assertEqual(len(list(config.TMP.glob("update-*.log"))), 3)
            # The minute-old merged checkout is eligible at once. The symlinked tmp
            # still contributes nothing: a link is not a receipt.
            self.assertEqual({item["path"] for item in gc.gc_plan()},
                             {str(wt), str(directory / "log.txt")})
        # The actual shell prologue also succeeds when HOME contains a symlink; it simply
        # leaves its files unregistered. No models, sockets or account commands follow it.
        home = self.root / "linked-home"
        home.symlink_to(self.root, target_is_directory=True)
        child = self.run_smoke(home=home)
        self.assertEqual(child.returncode, 0, child.stderr)
        smoke = next(config.TMP.glob("smoke-*"))
        self.assertFalse(retention.marker(smoke).exists())

    def test_archive_crash_recovery_and_unknown_files_are_lossless(self):
        directory, wt = self.receipt("archive")
        log = directory / "log.txt"
        data = log.read_bytes()
        part = directory / "log.txt.gz.part"
        part.write_bytes(b"interrupted compressor")
        custom = directory / "attachments"
        custom.mkdir()
        (custom / "events.jsonl").write_text("user output, not a worker stream")
        self.old(custom)
        expected = {str(wt), str(log)}
        self.assertEqual({item["path"] for item in gc.gc_plan()}, expected)
        self.assertEqual(set(gc.gc(lambda _: None)), expected)
        self.assertEqual(gzip.decompress((directory / "log.txt.gz").read_bytes()), data)
        self.assertFalse(part.exists())
        self.assertTrue((custom / "events.jsonl").exists())
        # Publication succeeded but the process died before unlinking the source.
        log.write_bytes(data)
        self.old(log)
        self.assertEqual(gc.gc(lambda _: None), [str(log)])
        self.assertEqual(gzip.decompress((directory / "log.txt.gz").read_bytes()), data)
        log.write_bytes(b"different unique content")
        self.old(log)
        self.assertEqual(gc.gc(lambda _: None), [])
        self.assertEqual(log.read_bytes(), b"different unique content")

    def test_named_archive_keeps_source_if_output_changes(self):
        prefix = b"x" * (1024 * 1024)
        data = prefix + b"original"
        replacement = gzip.compress(prefix + b"modified")
        sync, rename, copy = os.fsync, retention.rename_noreplace, shutil.copyfileobj
        # What each stage leaves under .gz.part and .gz; None is no file.
        for stage, kept, published in (
                ("replace-part", replacement, None), ("change-source", replacement, None),
                ("shared-writer", b"child", None), ("compete", b"", replacement),
                ("overwrite-part", None, replacement),
                ("unsupported", b"", None), ("replace-at-rename", None, replacement),
                ("replace-published", None, replacement), ("interrupted", None, data),
                ("unchanged", None, data)):
            with self.subTest(stage=stage):
                work = self.root / stage
                work.mkdir()
                log, part, dest, other = (work / n for n in ("log", "log.gz.part", "log.gz", "other"))
                log.write_bytes(data)
                part.write_bytes(b"interrupted")
                other.write_bytes(replacement)
                source = data + b"later" if stage in ("change-source", "shared-writer") else data

                def copy_then_share(plain, packed):
                    copy(plain, packed)
                    if stage == "shared-writer":
                        output = packed.fileobj
                        flush = output.flush

                        def write_as_child():
                            output.flush = flush
                            flush()
                            with os.fdopen(os.dup(output.fileno()), "wb") as child:
                                os.pwrite(child.fileno(), b"child", 0)

                        output.flush = write_as_child

                def change_output(fd):
                    sync(fd)
                    if stat.S_ISREG(os.fstat(fd).st_mode):
                        if stage in ("replace-part", "change-source"):
                            other.replace(part)
                        elif stage == "compete":
                            other.replace(dest)
                        elif stage == "overwrite-part":
                            with os.fdopen(os.dup(fd), "wb") as child:
                                child.truncate(0)
                                os.pwrite(child.fileno(), replacement, 0)
                        log.write_bytes(source) if source != data else None
                    elif stage == "replace-published":
                        other.replace(dest)

                def publish(parent, *names):
                    if names[0] == log.name:
                        return rename(parent, *names)
                    self.assertEqual(names, (part.name, dest.name))
                    if stage == "unsupported":
                        raise OSError(errno.EINVAL, "no such rename here")
                    if stage == "replace-at-rename":
                        other.replace(part)
                    rename(parent, *names)
                    self.assertEqual((part.exists(), dest.stat().st_nlink), (False, 1))
                    if stage == "interrupted":
                        raise KeyboardInterrupt

                raises = {"compete": FileExistsError, "unsupported": OSError,
                          "interrupted": KeyboardInterrupt}.get(stage)
                with patch.object(os, "fsync", change_output), \
                        patch.object(shutil, "copyfileobj", copy_then_share), \
                        patch.object(retention, "rename_noreplace", publish), \
                        self.assertRaises(raises) if raises else nullcontext():
                    self.assertEqual(retention.compress(log, retention.fingerprint(log)), stage == "unchanged")
                self.assertEqual(log.read_bytes() if log.exists() else None,
                                 None if stage == "unchanged" else source)
                if kept is None:
                    self.assertFalse(part.exists())
                else:
                    self.assertEqual(part.read_bytes()[:len(kept) if stage == "shared-writer" else None], kept)
                if published is None:
                    self.assertFalse(dest.exists())
                elif published == data:
                    self.assertEqual(gzip.decompress(dest.read_bytes()), data)
                else:
                    self.assertEqual(dest.read_bytes(), published)
                if kept == replacement:
                    self.assertFalse(retention.compress(log, retention.fingerprint(log)))
                    self.assertEqual((log.read_bytes(), part.read_bytes()), (source, replacement))
                    self.assertFalse(dest.exists())
                elif stage != "unchanged":
                    done = published != replacement
                    self.assertEqual(retention.compress(log, retention.fingerprint(log)), done)
                    self.assertEqual(log.exists(), not done)
                    self.assertEqual(gzip.decompress(dest.read_bytes()),
                                     source if done else gzip.decompress(replacement))

        # Two names for one archive may be somebody's own: neither goes.
        log, part, dest = (self.root / ("pair" + suffix) for suffix in ("", ".gz.part", ".gz"))
        log.write_bytes(data)
        dest.write_bytes(gzip.compress(data))
        os.link(dest, part)
        self.assertFalse(retention.compress(log, retention.fingerprint(log)))
        self.assertTrue(log.exists() and part.samefile(dest))

        # Another directory held the path just while the parent was opened: nothing in it is touched.
        real_open = os.open
        for stage in ("fresh", "leased"):
            with self.subTest(moved=stage), ExitStack() as stack:
                work, moved = self.root / stage, self.root / (stage + "-moved")
                work.mkdir()
                moved.mkdir()
                log, part, other = work / "log", work / "log.gz.part", moved / "log.gz.part"
                log.write_bytes(data)
                if stage == "leased":
                    part.write_bytes(b"interrupted")
                    other.write_bytes(b"independent")
                    writer = stack.enter_context(other.open("r+b"))
                    retention._lease(writer.fileno(), fcntl.F_WRLCK)

                def open_moved(name, flags, *args, **kwargs):
                    return real_open(moved if name == work else name, flags, *args, **kwargs)

                with patch.object(os, "open", open_moved), \
                        patch.object(retention, "_supports_anonymous", return_value=False):
                    self.assertFalse(retention.compress(log, retention.fingerprint(log)))
                self.assertEqual(log.read_bytes(), data)
                self.assertEqual(list(moved.iterdir()), [other] if stage == "leased" else [])
                if stage == "leased":
                    self.assertEqual(fcntl.fcntl(writer.fileno(), fcntl.F_GETLEASE), fcntl.F_WRLCK)

    def test_named_archive_rechecks_ownership_after_reading_the_partial(self):
        data = b"diagnostics\n" * 10000
        packed = gzip.compress(data)
        read = closed_stream._GzipStream.readinto
        for stage in ("link", "writer", "source", "error"):
            with self.subTest(stage=stage):
                log, part, other = (self.root / (stage + suffix) for suffix in ("", ".gz.part", ".other"))
                log.write_bytes(data)
                part.write_bytes(packed)

                def change(stream, buf):
                    count = read(stream, buf)
                    if not count:
                        if stage == "link":
                            os.link(part, other)
                        elif stage == "writer":
                            with self.assertRaises(BlockingIOError):
                                os.close(os.open(part, os.O_RDWR | os.O_NONBLOCK))
                        elif stage == "source":
                            other.write_bytes(b"later")
                            other.replace(log)
                        else:
                            raise OSError(errno.EIO, "read failed")
                    return count

                with patch.object(closed_stream._GzipStream, "readinto", change), \
                        self.assertRaises(OSError) if stage == "error" else nullcontext():
                    self.assertFalse(retention.compress(log, retention.fingerprint(log)))
                self.assertEqual(log.read_bytes(), b"later" if stage == "source" else data)
                self.assertEqual(part.read_bytes(), packed)
                self.assertFalse((self.root / (stage + ".gz")).exists())

    def test_named_archive_keeps_source_on_verification_error(self):
        log, dest = self.root / "log.txt", self.root / "log.txt.gz"
        data = b"unique diagnostics"
        log.write_bytes(data)
        ident = retention.fingerprint(log)
        with (patch.object(retention, "_supports_anonymous", return_value=False),
              patch.object(closed_stream._GzipStream, "readinto", side_effect=OSError(errno.EIO, "read failed")),
              self.assertRaises(OSError) as err):
            retention.compress(log, ident)
        self.assertEqual(err.exception.errno, errno.EIO)
        self.assertEqual(log.read_bytes(), data)
        self.assertEqual(gzip.decompress(dest.read_bytes()), data)
        self.assertTrue(retention.compress(log, ident))
        self.assertFalse(log.exists())

    def test_archive_replay_retries_failed_directory_sync(self):
        log, dest = self.root / "log.txt", self.root / "log.txt.gz"
        data = b"diagnostics\n" * 1000
        log.write_bytes(data)
        ident, sync = retention.fingerprint(log), os.fsync

        def fail_parent(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.ENOSPC, "directory sync failed")
            return sync(fd)

        with patch.object(os, "fsync", fail_parent):
            for attempt in ("publish", "replay"):
                with self.assertRaises(OSError, msg=attempt) as err:
                    retention.compress(log, ident)
                self.assertEqual(err.exception.errno, errno.ENOSPC)
                self.assertEqual(log.read_bytes(), data)
                self.assertEqual(gzip.decompress(dest.read_bytes()), data)
        published = retention.fingerprint(dest)
        self.assertTrue(retention.compress(log, ident))
        self.assertFalse(log.exists())
        self.assertEqual(retention.fingerprint(dest), published)

    def test_archive_replay_keeps_source_if_either_file_changes(self):
        log, dest, other = (self.root / name for name in ("log.txt", "log.txt.gz", "other"))
        data = b"unique diagnostics"
        same, sync = retention._same_contents, os.fsync
        for stage, target in (("compare", dest), ("sync", dest), ("sync", log)):
            with self.subTest(stage=stage, target=target.name):
                log.write_bytes(data)
                dest.write_bytes(gzip.compress(data))
                other.write_bytes(b"replacement")

                def compare(*args, **kwargs):
                    matched = same(*args, **kwargs)
                    if stage == "compare" and matched:
                        other.replace(target)
                    return matched

                def sync_parent(fd):
                    sync(fd)
                    if stat.S_ISDIR(os.fstat(fd).st_mode):
                        self.assertEqual(stage, "sync")
                        other.replace(target)

                with patch.object(retention, "_same_contents", compare), patch.object(os, "fsync", sync_parent):
                    self.assertFalse(retention.compress(log, retention.fingerprint(log)))
                self.assertEqual(target.read_bytes(), b"replacement")
                self.assertEqual(log.read_bytes(), data if target == dest else b"replacement")

    def test_archive_keeps_source_if_replaced_during_post_sync_validation(self):
        data = b"unique diagnostics"
        other_archive = gzip.compress(b"different diagnostics")
        other_log = b"newer diagnostics"
        sync, lstat, stat_fn, fstat_fn, ctl = os.fsync, Path.lstat, os.stat, os.fstat, fcntl.fcntl
        can_anon = retention._supports_anonymous()
        for mode in ("replay", "part", "fallback", "fresh"):
            for point in ("source-lstat", "rotate", "fstat-log", "fstat-gz", "lease-check"):
                with self.subTest(mode=mode, point=point):
                    work = self.root / f"post-sync-{mode}-{point}"
                    work.mkdir()
                    log, dest, part, other, backup = (
                        work / n for n in ("log.txt", "log.txt.gz", "log.txt.gz.part", "other", "log.1"))
                    log.write_bytes(data)
                    if mode == "replay":
                        dest.write_bytes(gzip.compress(data))
                    elif mode == "part":
                        part.write_bytes(b"interrupted")
                    target = log if point in ("rotate", "fstat-log") else dest
                    replacement = other_log if target == log else other_archive
                    other.write_bytes(replacement)
                    expected = retention.fingerprint(log)
                    synced = False

                    def record(fd):
                        nonlocal synced
                        sync(fd)
                        if stat.S_ISDIR(fstat_fn(fd).st_mode):
                            synced = True

                    def race_lstat(path, *args, **kwargs):
                        if synced and point == "source-lstat" and path == log and other.exists():
                            other.replace(target)
                        return lstat(path, *args, **kwargs)

                    def race_stat(path, *args, **kwargs):
                        if synced and point == "rotate" and path == dest.name and other.exists():
                            log.rename(backup)
                            other.replace(log)
                        return stat_fn(path, *args, **kwargs)

                    def race_fstat(fd):
                        info = fstat_fn(fd)
                        if synced and info.st_ino == expected[1] and other.exists():
                            if point == "fstat-log":
                                other.replace(log)
                            elif point == "fstat-gz":
                                other.replace(dest)
                        return info

                    def race_ctl(fd, op, *args):
                        res = ctl(fd, op, *args)
                        if synced and point == "lease-check" and op == fcntl.F_GETLEASE and other.exists():
                            other.replace(target)
                        return res

                    with (patch.object(os, "fsync", record),
                          patch.object(Path, "lstat", race_lstat),
                          patch.object(os, "stat", race_stat),
                          patch.object(os, "fstat", race_fstat),
                          patch.object(fcntl, "fcntl", race_ctl),
                          patch.object(retention, "_supports_anonymous", return_value=(mode != "fallback" and can_anon))):
                        self.assertFalse(retention.compress(log, expected))
                    self.assertFalse(other.exists())
                    self.assertEqual(target.read_bytes(), replacement)
                    self.assertEqual(log.read_bytes(), other_log if target == log else data)

        # Mapped rewrites to either file during post-sync validation on fresh anonymous output keep the source.
        for case in ("archive", "source"):
            with self.subTest(mode="fresh", point=f"mmap-{case}"):
                work = self.root / f"post-sync-mmap-{case}"
                work.mkdir()
                log, dest = work / "log.txt", work / "log.txt.gz"
                log.write_bytes(b"old")
                expected = retention.fingerprint(log)
                buf = io.BytesIO()
                with gzip.GzipFile(filename=log.name, mode="wb", fileobj=buf, mtime=0) as packed:
                    packed.write(b"new")
                synced = False
                mutated = False

                def record_dir(fd):
                    nonlocal synced
                    sync(fd)
                    if stat.S_ISDIR(fstat_fn(fd).st_mode):
                        synced = True

                def mmap_race(fd):
                    nonlocal synced, mutated
                    meta = fstat_fn(fd)
                    if synced and meta.st_ino == expected[1]:
                        synced = False
                        target = dest if case == "archive" else log
                        try:
                            writer = os.open(target, os.O_RDWR | os.O_NONBLOCK)
                        except BlockingIOError:
                            return meta
                        with os.fdopen(writer, "r+b") as stream, mmap.mmap(stream.fileno(), 0) as mapping:
                            mapping[:] = buf.getvalue() if case == "archive" else b"new"
                        mutated = True
                    return meta

                with patch.object(os, "fsync", record_dir), patch.object(os, "fstat", mmap_race):
                    self.assertFalse(retention.compress(log, expected))
                if self._can_anonymous_archive(work):
                    self.assertEqual(mutated, case == "archive")
                self.assertEqual(log.read_bytes(), b"old")

            # Even if opened and mapped after file watches are disarmed while the directory watch
            # is still armed, and kept open (no close-write yet), the directory watch catches IN_OPEN.
            with self.subTest(mode="fresh", point=f"mmap-open-held-{case}"), ExitStack() as held:
                work = self.root / f"post-sync-mmap-held-{case}"
                work.mkdir()
                log, dest = work / "log.txt", work / "log.txt.gz"
                log.write_bytes(b"old")
                expected = retention.fingerprint(log)
                buf = io.BytesIO()
                with gzip.GzipFile(filename=log.name, mode="wb", fileobj=buf, mtime=0) as packed:
                    packed.write(b"new")
                libc = retention.ctypes.CDLL(None)
                add, remove = libc.inotify_add_watch, libc.inotify_rm_watch
                directories, wrote = set(), False

                def observe_watch(queue, watch_path, mask):
                    wd = add(queue, watch_path, mask)
                    if wd >= 0 and stat.S_ISDIR(os.stat(watch_path).st_mode):
                        directories.add(wd)
                    return wd

                def held_mmap_race(queue, wd):
                    nonlocal wrote
                    if wd in directories and not wrote:
                        target = dest if case == "archive" else log
                        try:
                            writer = os.open(target, os.O_RDWR | os.O_NONBLOCK)
                        except BlockingIOError:
                            return remove(queue, wd)
                        stream = held.enter_context(os.fdopen(writer, "r+b"))
                        mapping = held.enter_context(mmap.mmap(stream.fileno(), 0))
                        mapping[:] = buf.getvalue() if case == "archive" else b"new"
                        wrote = True
                    return remove(queue, wd)

                libc.inotify_add_watch = observe_watch
                libc.inotify_rm_watch = held_mmap_race
                with patch.object(retention.ctypes, "CDLL", return_value=libc):
                    ok = retention.compress(log, expected)
                if self._can_anonymous_archive(work):
                    self.assertEqual(wrote, case == "archive")
                if wrote:
                    self.assertFalse(ok)
                    self.assertEqual(log.read_bytes(), b"old")
                else:
                    self.assertEqual(gzip.decompress(dest.read_bytes()), b"old")

        # In-place mapped corruption of the published gzip during either post-sync lease query
        # must still be caught before unlinking the source.
        for turn in (1, 2):
            with self.subTest(mode="fresh", point=f"mmap-archive-lease-{turn}"):
                work = self.root / f"post-sync-mmap-lease-{turn}"
                work.mkdir()
                log, dest = work / "log.txt", work / "log.txt.gz"
                log.write_bytes(data)
                expected = retention.fingerprint(log)
                synced, changed, checks = False, False, 0

                def record_lease_dir(fd):
                    nonlocal synced
                    sync(fd)
                    if stat.S_ISDIR(fstat_fn(fd).st_mode):
                        synced = True

                def corrupt_on_lease(fd, op, *args):
                    nonlocal checks, changed
                    if synced and op == fcntl.F_GETLEASE:
                        checks += 1
                        if checks == turn:
                            try:
                                target = os.open(dest, os.O_RDWR | os.O_NONBLOCK)
                            except BlockingIOError:
                                return ctl(fd, op, *args)
                            with os.fdopen(target, "r+b") as stream, mmap.mmap(stream.fileno(), 0) as mapping:
                                mapping[0] = 0
                                changed = True
                    return ctl(fd, op, *args)

                with patch.object(os, "fsync", record_lease_dir), patch.object(fcntl, "fcntl", corrupt_on_lease):
                    ok = retention.compress(log, expected)
                if self._can_anonymous_archive(work):
                    self.assertTrue(changed)
                self.assertFalse(ok)
                self.assertEqual(log.read_bytes(), data)

        # If inotify watches cannot be armed, decline removal and leak no descriptors.
        work = self.root / "post-sync-no-watch"
        work.mkdir()
        log, dest = work / "log.txt", work / "log.txt.gz"
        log.write_bytes(data)
        dest.write_bytes(gzip.compress(data))
        before_fds = set(os.listdir("/proc/self/fd"))
        fake_libc = type("FakeLibc", (), {"inotify_init1": staticmethod(lambda _flags: -1)})()
        with patch.object(retention.ctypes, "CDLL", return_value=fake_libc):
            self.assertFalse(retention.compress(log, retention.fingerprint(log)))
        self.assertEqual((log.read_bytes(), set(os.listdir("/proc/self/fd"))), (data, before_fds))

    def test_archive_completion_preserves_log_rotated_after_watch_disarms(self):
        old, new, newer = b"old", b"latest diagnostics", b"newest diagnostics"
        rename, unlink = retention.rename_noreplace, os.unlink
        can_anon = retention._supports_anonymous()
        fds = lambda: set(os.listdir("/proc/self/fd"))
        before_fds = fds()

        # Rotation right before claiming path.name (after quiet() disarms) or right before unlink
        # must never delete the replacement log on replay, fresh anonymous, or fallback paths.
        for mode in ("replay", "fresh", "fallback"):
            for point in ("before-claim", "before-unlink", "before-unlink-name"):
                with self.subTest(mode=mode, point=point):
                    work = self.root / f"post-quiet-{mode}-{point}"
                    work.mkdir()
                    log, pending, dest = (work / n for n in ("log.txt", "pending", "log.txt.gz"))
                    log.write_bytes(old)
                    pending.write_bytes(new)
                    if mode == "replay":
                        dest.write_bytes(gzip.compress(old))
                    expected = retention.fingerprint(log)

                    def race_claim(parent, source, target):
                        if point == "before-claim" and source == log.name and pending.exists():
                            pending.replace(log)
                        return rename(parent, source, target)

                    def race_unlink(name, *args, **kwargs):
                        if pending.exists() and (point == "before-unlink"
                                                 or (point == "before-unlink-name" and name == log.name)):
                            pending.replace(log)
                        return unlink(name, *args, **kwargs)

                    with (patch.object(retention, "rename_noreplace", race_claim),
                          patch.object(os, "unlink", race_unlink),
                          patch.object(retention, "_supports_anonymous", return_value=(mode != "fallback" and can_anon))):
                        ok = retention.compress(log, expected)
                    self.assertEqual(ok, point != "before-claim")
                    self.assertTrue(any(p.read_bytes() == new for p in work.iterdir()))
                    self.assertEqual(gzip.decompress(dest.read_bytes()), old)
                    if point != "before-unlink-name":
                        self.assertEqual((log.read_bytes(), pending.exists()), (new, False))
                    self.assertFalse(retention.archive_claim(log).exists())
                    self.assertEqual(fds(), before_fds)

        # A second replacement arriving before restore is never clobbered; both replacements survive.
        work = self.root / "post-quiet-double-rotate"
        work.mkdir()
        log, first, second, dest = (work / n for n in ("log.txt", "first", "second", "log.txt.gz"))
        claim = retention.archive_claim(log)
        log.write_bytes(old)
        first.write_bytes(new)
        second.write_bytes(newer)
        dest.write_bytes(gzip.compress(old))

        def double_rotate(parent, source, target):
            if source == log.name and first.exists():
                first.replace(log)
                rename(parent, source, target)
                second.replace(log)
                return
            return rename(parent, source, target)

        with patch.object(retention, "rename_noreplace", double_rotate):
            self.assertFalse(retention.compress(log, retention.fingerprint(log)))
        self.assertEqual((log.read_bytes(), claim.read_bytes()), (newer, new))

        # Archive tamper or mapped corruption between quiet() disarm and claim still restores the source.
        for tamper in ("replace", "mmap"):
            with self.subTest(tamper=tamper):
                work = self.root / f"post-quiet-archive-{tamper}"
                work.mkdir()
                log, dest, other = (work / n for n in ("log.txt", "log.txt.gz", "other"))
                log.write_bytes(old)
                other.write_bytes(gzip.compress(b"other"))
                done = False

                def tamper_before_claim(parent, source, target):
                    nonlocal done
                    if source == log.name and not done:
                        done = True
                        if tamper == "replace":
                            other.replace(dest)
                        else:
                            try:
                                writer = os.open(dest, os.O_RDWR | os.O_NONBLOCK)
                            except BlockingIOError:
                                return rename(parent, source, target)
                            with os.fdopen(writer, "r+b") as stream, mmap.mmap(stream.fileno(), 0) as mapping:
                                mapping[0] = 0
                    return rename(parent, source, target)

                with patch.object(retention, "rename_noreplace", tamper_before_claim):
                    self.assertFalse(retention.compress(log, retention.fingerprint(log)))
                self.assertEqual((log.read_bytes(), retention.archive_claim(log).exists()), (old, False))

        # Without RENAME_NOREPLACE, both fresh and replay archives complete, and restore never clobbers.
        for mode in ("fresh", "replay"):
            for code in (errno.ENOSYS, errno.EOPNOTSUPP, errno.EINVAL):
                with self.subTest(no_noreplace=mode, code=code):
                    work = self.root / f"no-noreplace-{mode}-{code}"
                    work.mkdir()
                    log, dest = work / "log.txt", work / "log.txt.gz"
                    log.write_bytes(old * 1000)
                    if mode == "replay":
                        dest.write_bytes(gzip.compress(old * 1000))
                    with patch.object(retention, "rename_noreplace", side_effect=OSError(code, "unsupported")):
                        self.assertTrue(retention.compress(log, retention.fingerprint(log)))
                    self.assertEqual(([p.name for p in work.iterdir()], gzip.decompress(dest.read_bytes()), fds()),
                                     ([dest.name], old * 1000, before_fds))

        # Primary unlink error surfaces without clobbering a newer log, even without RENAME_NOREPLACE.
        work = self.root / "post-quiet-unlink-error"
        work.mkdir()
        log, dest = work / "log.txt", work / "log.txt.gz"
        claim = retention.archive_claim(log)
        log.write_bytes(old)
        dest.write_bytes(gzip.compress(old))
        error = OSError(errno.EIO, "unlink failed")

        def fail_unlink_after_rotate(name, *args, **kwargs):
            if name == claim.name:
                log.write_bytes(new)
                raise error
            return unlink(name, *args, **kwargs)

        with patch.object(retention, "rename_noreplace", side_effect=OSError(errno.EINVAL, "unsupported")), \
                patch.object(os, "unlink", fail_unlink_after_rotate), self.assertRaises(OSError) as caught:
            retention.compress(log, retention.fingerprint(log))
        self.assertIs(caught.exception, error)
        self.assertEqual((log.read_bytes(), claim.read_bytes(), fds()), (new, old, before_fds))

        # Interrupted claims (stop as claim returns, SIGKILL after claim of old or rotated log) recover in GC.
        for case in ("stopped", "killed-old", "killed-old-with-new", "killed-rotated"):
            with self.subTest(interrupted=case):
                directory, _ = self.receipt(f"claim-{case}")
                log, dest = directory / "log.txt", directory / "log.txt.gz"
                claim = retention.archive_claim(log)
                data = log.read_bytes()
                if case == "stopped":
                    def stop_after_claim(parent, source, target):
                        rename(parent, source, target)
                        if source == log.name:
                            raise KeyboardInterrupt
                    with patch.object(retention, "rename_noreplace", stop_after_claim), \
                            self.assertRaises(KeyboardInterrupt):
                        retention.compress(log, retention.fingerprint(log))
                    self.assertEqual((log.read_bytes(), claim.exists()), (data, False))
                else:
                    dest.write_bytes(gzip.compress(data))
                    claim.write_bytes(new if case == "killed-rotated" else data)
                    log.unlink()
                    if case == "killed-old-with-new":
                        log.write_bytes(new)
                    for entry in directory.iterdir():
                        if entry.is_file():
                            self.old(entry)
                gc.gc(lambda _: None)
                self.assertFalse(claim.exists())
                self.assertEqual(gzip.decompress(dest.read_bytes()), data)
                if case in ("killed-old-with-new", "killed-rotated"):
                    self.assertEqual(log.read_bytes(), new)
                else:
                    self.assertFalse(log.exists())

    def test_archive_replay_keeps_source_when_stream_reader_rejects_archive(self):
        data = b"worker output\n"
        packed = gzip.compress(data, mtime=0)
        bad_flags = bytes([*packed[:3], packed[3] | 0x80, *packed[4:]])
        hdr = bytes([*packed[:3], packed[3] | 0x02, *packed[4:10]])
        bad_hcrc = hdr + ((zlib.crc32(hdr) ^ 1) & 0xffff).to_bytes(2, "little") + packed[10:]
        chunk_data = b"x" * (1024 * 1024)
        chunk_packed = gzip.compress(chunk_data, mtime=0)
        rejected = (
            ("reserved-flag", data, bad_flags),
            ("bad-hcrc", data, bad_hcrc),
            ("zero-padding", data, packed + b"\0" * 8),
            ("chunk-boundary-padding", chunk_data, chunk_packed + b"\0" * 8),
            ("no-member", b"", b""),
        )
        for label, plain, archive in rejected:
            with self.subTest(rejected=label):
                directory, _ = self.receipt(f"bad-archive-{label}")
                log, dest = directory / "log.txt", directory / "log.txt.gz"
                log.write_bytes(plain)
                dest.write_bytes(archive)
                self.assertFalse(retention.same_archive(log))
                self.assertNotIn(str(log), {item["path"] for item in gc.gc_plan()})
                self.assertFalse(retention.compress(log, retention.fingerprint(log)))
                self.assertTrue(log.exists())
                with closed_stream.open_text(log) as stream:
                    self.assertEqual(stream.read().encode(), plain)

        accepted = (
            ("empty-member", b"", gzip.compress(b"", mtime=0)),
            ("multi-member", data + data, packed + packed),
            ("multi-chunk", chunk_data + data, gzip.compress(chunk_data + data, mtime=0)),
        )
        for label, plain, archive in accepted:
            with self.subTest(accepted=label):
                log, dest = self.root / f"{label}.log", self.root / f"{label}.log.gz"
                log.write_bytes(plain)
                dest.write_bytes(archive)
                self.assertTrue(retention.same_archive(log))
                self.assertTrue(retention.compress(log, retention.fingerprint(log)))
                self.assertFalse(log.exists())
                with closed_stream.open_text(log) as stream:
                    self.assertEqual(stream.read().encode(), plain)

    def test_archive_replay_refuses_existing_and_arriving_writers(self):
        log, dest = self.root / "log.txt", self.root / "log.txt.gz"
        data, sync = b"unique diagnostics", os.fsync
        for target in (log, dest):
            with self.subTest(target=target.name):
                log.write_bytes(data)
                dest.write_bytes(gzip.compress(data))
                with target.open("r+b") as stream:
                    writer = mmap.mmap(stream.fileno(), 0)
                with writer:
                    # The mapping can rewrite already compared bytes without changing timestamps.
                    writer[0] = writer[0]
                    ident = retention.fingerprint(log)
                    self.assertFalse(retention.compress(log, ident))

                def try_write(fd):
                    sync(fd)
                    if stat.S_ISDIR(os.fstat(fd).st_mode):
                        with self.assertRaises(BlockingIOError):
                            os.close(os.open(target, os.O_WRONLY | os.O_NONBLOCK))

                with patch.object(os, "fsync", side_effect=try_write) as attempt:
                    self.assertFalse(retention.compress(log, ident))
                attempt.assert_called_once()
                self.assertEqual(log.read_bytes(), data)
                self.assertTrue(retention.compress(log, ident))
                self.assertEqual(gzip.decompress(dest.read_bytes()), data)

    def test_unknown_processes_live_worktrees_and_partial_state_prevent_collection(self):
        directory, wt = self.receipt("busy-checkout")
        temp = self.ephemeral("smoke-unknown")
        with patch.object(retention, "process_paths", return_value=None):
            self.assertEqual(gc.gc_plan(), [])
        with patch.object(retention, "process_paths", return_value={str(wt / "tracked")}):
            self.assertEqual({item["path"] for item in gc.gc_plan()}, {str(temp)})
        (directory / "run.tmp").write_text('{"state":"running"')
        self.assertEqual({item["path"] for item in gc.gc_plan()}, {str(temp)})
        self.assertTrue(wt.exists())
        self.assertTrue((directory / "log.txt").exists())

    def test_empty_state_and_symlinked_roots_have_read_only_empty_plans(self):
        empty = self.root / "absent"
        with patch.object(config, "HOME", empty), patch.object(config, "RUNS", empty / "runs"), \
                patch.object(config, "TMP", empty / "tmp"):
            self.assertIn("no eligible", self.capture(gc.cmd_gc, ["--dry-run"]))
            self.assertFalse(empty.exists())
        target = self.ephemeral("smoke-foreign-target")
        alias = self.root / "alias"
        alias.symlink_to(config.TMP, target_is_directory=True)
        with patch.object(config, "TMP", alias):
            self.assertEqual(gc.gc_plan(), [])
        self.assertTrue(target.exists())

    @unittest.skipUnless(REAL_TMUX, "tmux not installed")
    def test_real_tmux_retires_only_the_dead_marked_detached_seat(self):
        # The checkout path exceeds UNIX socket's limit even before a fixture suffix. Keep
        # the same literal test socket name, addressed relative to its private directory.
        sockets = self.root / "sockets"
        env = {**os.environ, "TMUX_TMPDIR": str(sockets)}
        def tmux(*args, **kwargs):
            self.assertFalse(kwargs.get("socket"))
            proc = subprocess.run([REAL_TMUX, "-L", "agentkit-test", "-S", "./agentkit-test", *args],
                                  capture_output=True, text=True, env=env, cwd=sockets)
            return proc.returncode, (proc.stdout + proc.stderr).strip()
        self.addCleanup(lambda: tmux("kill-server"))
        started = tmux("new-session", "-d", "-s", "dead", "sleep 60")
        self.assertEqual(started[0], 0, started)
        option = tmux("set-option", "-t", "=dead:", "remain-on-exit", "on")
        self.assertEqual(option[0], 0, option)
        marked = tmux("set-option", "-t", "=dead:", orch.MARK, "1")
        self.assertEqual(marked[0], 0, marked)
        self.assertEqual(tmux("respawn-pane", "-k", "-t", "=dead:", "true")[0], 0)
        self.assertEqual(tmux("new-session", "-d", "-s", "live", "sleep 60")[0], 0)
        self.assertEqual(tmux("set-option", "-t", "=live:", orch.MARK, "1")[0], 0)
        deadline = time.monotonic() + 10
        while tmux("display-message", "-p", "-t", "=dead:", "#{pane_dead}")[1] != "1":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        with patch.object(orch, "tmux_out", side_effect=tmux):
            self.assertFalse(orch.retire_exited("dead"))  # freshly exited, even with an old record
            # An actual attached terminal must also veto the final tmux conditional.
            import pty
            master, slave = pty.openpty()
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, slave)
            client = subprocess.Popen([REAL_TMUX, "-L", "agentkit-test", "-S", "./agentkit-test",
                                       "attach-session", "-t", "=dead"], cwd=sockets,
                                      env={**env, "TERM": "xterm"}, stdin=slave, stdout=slave, stderr=slave)
            self.children.append(client)
            deadline = time.monotonic() + 10
            while tmux("display-message", "-p", "-t", "=dead:", "#{session_attached}")[1] != "1":
                self.assertLess(time.monotonic(), deadline)
                self.assertIsNone(client.poll())
                time.sleep(.01)
            with patch.object(orch.time, "time", return_value=self.now + 8 * DAY):
                self.assertFalse(orch.retire_exited("dead"))
                self.assertEqual(tmux("detach-client", "-s", "=dead")[0], 0)
                client.wait(timeout=5)
                self.assertFalse(orch.retire_exited("live"))
                self.assertTrue(orch.retire_exited("dead"))
        self.assertEqual(tmux("has-session", "-t", "=live")[0], 0)
        self.assertEqual(tmux("has-session", "-t", "=dead")[0], 1)

    def test_smoke_and_update_producers_register_their_own_files_offline(self):
        # A passed suite takes its sandbox with it; a failed one keeps it, receipt signed off.
        child = self.run_smoke()
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertEqual(list(config.TMP.glob("smoke-*")), [])
        child = self.run_smoke("exit 1")
        self.assertEqual(child.returncode, 1, child.stderr)
        smoke = next(config.TMP.glob("smoke-*"))
        record = retention.read_json(retention.marker(smoke))
        self.assertEqual(record["kind"], "smoke")
        self.assertGreater(record["finished_at"], 0)
        self.assertFalse(retention.writer_active(record))
        # Cancel the whole group during a foreground command after a successful one.
        child = self.run_smoke('''
echo failure >"$WORK/probe-alpha.log"
cat "$WORK/probe-alpha.log"
(bash -c "kill -TERM -- -$$")
''')
        self.assertEqual(child.returncode, -signal.SIGTERM, child.stderr)
        log, = config.TMP.glob("smoke-*/probe-alpha.log")
        self.assertEqual(log.read_text(), "failure\n")
        self.assertGreater(retention.read_json(retention.marker(log.parent))["finished_at"], 0)
        # Version/upgrade/gate operations are stand-ins. The real update owns its log receipt.
        self.muse_install_layout()
        with patch.object(update, "fresh_unavailable", return_value=""), \
                patch.object(update, "version", return_value="1.0.0"), \
                patch.object(update, "step", return_value=True), \
                patch.object(update, "fresh_gate", return_value=(True, "fixture passed")), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(update.main([]), 0)
        log = next(config.TMP.glob("update-*.log"))
        receipt = retention.read_json(retention.marker(log))
        self.assertEqual(receipt["kind"], "update")
        self.assertGreater(receipt["finished_at"], 0)

    def muse_install_layout(self):
        # The commands remain stand-ins, but update's real snapshot preflight needs a
        # complete install. Keep it beside the existing forbidden-call launcher in bin/.
        binaries = self.root / "bin"
        (binaries / ".muse-version").write_text("1.0.0-R1\n")
        (binaries / ".muse-release-info.json").write_text('{"version":"1.0.0-R1"}\n')
        self.script(binaries / "muse-bin-1.0.0-R1", 'raise AssertionError("external call forbidden")\n')

    def seat(self, name, **extra):
        config.save_session(self.cfg, name, self.cfg["defaults"]["orchestrator"],
                            self.cfg["defaults"]["workers"],
                            {"cwd": str(self.root), "created": self.now - 30 * DAY,
                             "seen": self.now - 20 * DAY, **extra})

    def test_automatic_watch_tick_retention_even_when_github_is_unavailable(self):
        old, wt = self.receipt("auto-old")
        disposable = self.ephemeral("smoke-auto")
        self.seat("gone")
        with only_passes(self.root, *RETENTION), \
                patch.object(gc, "schedule_gc", side_effect=lambda log: gc.gc(log, automatic=True)), \
                patch.object(watch, "gh_json", return_value=(None, "offline")), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(watch.main([]), 0)     # the offline GitHub is skipped, not fatal
        self.assertFalse(wt.exists())
        self.assertFalse(disposable.exists())
        self.assertTrue((old / "result.md").exists())
        self.assertFalse(config.session_path("gone").exists())
        untouched = self.ephemeral("smoke-dry-tick")
        with only_passes(self.root, *RETENTION), \
                patch.object(watch, "gh_json", return_value=(None, "offline")), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(watch.main(["--dry-run"]), 0)
        self.assertTrue(untouched.exists())

    def test_seat_retention_uses_exit_clock_and_protects_live_attached_and_jobs(self):
        seats = []
        for name, exited, attached, age in (("dead-old", True, False, 20 * DAY),
                                           ("dead-recent", True, False, 60),
                                           ("attached", True, True, 20 * DAY),
                                           ("live", False, False, 20 * DAY),
                                           ("legacy", True, False, 20 * DAY),
                                           ("failed-job", True, False, 20 * DAY),
                                           ("newly-dead", True, False, 0)):
            self.seat(name, exited_since=self.now - age if age else None)
            seats.append({"name": name, "exited": exited, "attached": attached,
                          "legacy": name == "legacy"})
        self.receipt("failed-job", state="fail", merged=False, launched_session="failed-job",
                     recovery_pending=True)
        retired = []
        with patch.object(orch, "sessions", return_value=seats), \
                patch.object(orch, "retire_exited", side_effect=lambda n: retired.append(n) or True), \
                patch.object(orch.time, "time", return_value=self.now):
            orch.stamp()
            first = json.loads(config.session_path("newly-dead").read_text())["exited_since"]
            orch.sweep(lambda _: None)
            self.assertEqual(retired, ["dead-old"])
            self.assertFalse(config.session_path("dead-old").exists())
            for name in ("dead-recent", "attached", "live", "legacy", "failed-job", "newly-dead"):
                self.assertTrue(config.session_path(name).exists())
            self.assertNotIn("exited_since", json.loads(config.session_path("attached").read_text()))
            self.assertNotIn("exited_since", json.loads(config.session_path("live").read_text()))
            orch.stamp()
            self.assertEqual(json.loads(config.session_path("newly-dead").read_text())["exited_since"], first)

    def test_failed_tmux_probe_does_not_forget_a_potentially_live_seat(self):
        self.seat("unknown")
        with patch.object(orch, "tmux_out", return_value=(1, "Permission denied")):
            orch.sweep(lambda _: None)
        self.assertTrue(config.session_path("unknown").exists())

    def test_completed_runs_do_not_pin_seats_or_default_status_forever(self):
        cases = {"failure": {"state": "fail"}, "error": {"state": "error"},
                 "review": {"review_pr": 1}, "no-merge": {"no_merge": True},
                 "review-posted": {"review_posted": True},
                 "recovery": {"state": "interrupted", "recovery_notified": True},
                 "active": {"state": "running", "finished_at": None, **run_record.process_owner()},
                 "pending-delivery": {}, "recent-failure": {"state": "fail", "age": 60}}
        for name, extra in cases.items():
            self.seat(name)
            self.receipt(name, age=extra.pop("age", 60 * DAY), merged=False,
                         launched_session=name, **extra)
        # Ordinary seat maintenance may read state on platforms without O_NOATIME.
        evidence = self.snapshot(config.RUNS, False), self.snapshot(config.WT, False)
        orch.sweep(lambda _: None)
        for name in cases:
            self.assertEqual(config.session_path(name).exists(), name in ("recovery", "active"), name)
        self.assertEqual((self.snapshot(config.RUNS, False), self.snapshot(config.WT, False)), evidence)
        rows = json.loads(self.capture(status.cmd_status, ["--json"]))
        self.assertEqual(rows[0]["run_id"], "active")
        self.assertEqual({s["run_id"] for s in rows},
                         {"active", "recovery", "pending-delivery", "recent-failure"})
        history = json.loads(self.capture(status.cmd_status, ["--history", "--json"]))
        self.assertEqual({s["run_id"] for s in history}, set(cases))
        for row in history:
            self.assertTrue(Path(row["paths"]["result"]).is_file())
            self.assertTrue(Path(row["paths"]["workspace"]).is_dir())
        self.assertIn("failure", self.capture(status.cmd_status, ["failure"]))

    def test_unread_questions_keep_dead_and_gone_seats_until_opened(self):
        for name in ("gone-question", "dead-question"):
            self.seat(name, exited_since=self.now - 20 * DAY)
            notify.record(name, "needs", "An unanswered fixture question")
            self.old(config.notify_path(name))
        dead = {"name": "dead-question", "exited": True, "attached": False}
        with patch.object(orch, "sessions", return_value=[dead]), \
                patch.object(orch, "retire_exited", return_value=True) as retire:
            for clock in (self.now, self.now + 60 * DAY):
                with patch.object(orch.time, "time", return_value=clock):
                    orch.sweep(lambda _: None)
                for name in ("gone-question", "dead-question"):
                    self.assertTrue(config.session_path(name).exists())
                    self.assertEqual(notify.last(name)["kind"], "needs")
                self.assertEqual({row["name"] for row in orch.listing()},
                                 {"gone-question", "dead-question"})
            retire.assert_not_called()
            for name in ("gone-question", "dead-question"):
                notice = retention.read_json(config.notify_path(name))
                notice["seen"] = self.now
                config.notify_path(name).write_text(json.dumps(notice))
            orch.sweep(lambda _: None)
            retire.assert_called_once_with("dead-question")
        self.assertFalse(config.session_path("gone-question").exists())
        self.assertFalse(config.session_path("dead-question").exists())

    def test_a_seat_that_could_not_be_reopened_is_kept_until_it_is(self):
        self.seat("gone")
        for failed in ({"text": "could not", "at": 1}, None):
            watch.seat_write("gone", unopened=failed)
            orch.sweep(lambda _: None)
            self.assertEqual(config.session_path("gone").exists(), bool(failed))
            # no pane and no conversation of its own: the row the owner was paged to press stays
            self.assertEqual([row["name"] for row in orch.listing()], ["gone"] * bool(failed))

    def test_automatic_collection_is_detached_daily_and_skips_unknown_output_early(self):
        _, wt = self.receipt("build-output")
        dependencies = wt / "node_modules"
        dependencies.mkdir()
        for i in range(200):
            (dependencies / str(i)).write_text("reconstructible")
        output = wt / "zzz-deliverable"
        output.write_text("unique build output")
        # Unknown output after node_modules in traversal order still avoids dependency
        # traversal and tracked-blob hashing. These are cost assertions, not timing guesses.
        original_reading = retention.reading
        def reading(path, **kwargs):
            self.assertFalse(path == dependencies or dependencies in path.parents)
            return original_reading(path, **kwargs)
        with patch.object(retention, "reading", side_effect=reading), \
                patch.object(retention, "matches_blob", side_effect=AssertionError("hashed a blob")):
            self.assertEqual(gc.gc_plan(), [])
        with patch.object(run.subprocess, "Popen") as launch, \
                patch.object(gc, "gc_candidates", side_effect=AssertionError("scanned in foreground")):
            gc.schedule_gc(lambda _: None)
            launch.assert_called_once()
            self.assertEqual(launch.call_args.args[0][-2:], ["agentkit.retention", "collect"])
            self.assertTrue(launch.call_args.kwargs["start_new_session"])
            self.assertEqual(launch.call_args.kwargs["env"]["HOME"], str(self.root))
        candidate = self.ephemeral("smoke-daily")
        with patch.object(run.time, "time", return_value=self.now):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [str(candidate)])
            before = self.snapshot(config.HOME)
            with patch.object(gc, "gc_candidates", side_effect=AssertionError("daily cooldown")), \
                    patch.object(run.subprocess, "Popen", side_effect=AssertionError("daily cooldown")):
                self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
                gc.schedule_gc(lambda _: None)
            self.assertEqual(self.snapshot(config.HOME), before)
        later = self.ephemeral("smoke-next-day")
        with patch.object(run.time, "time", return_value=self.now + DAY + 1):
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [str(later)])
        self.assertEqual(output.read_text(), "unique build output")

    def test_portable_seat_reads_keep_recovery_and_retire_read_notices(self):
        non_codex = next(n for n in config.offered(self.cfg)
                         if config.model(self.cfg, n)["harness"] != "codex")
        for mode in ("no-noatime", "linked-home"):
            with self.subTest(mode=mode), ExitStack() as stack:
                names = {key: mode + "-" + key for key in
                         ("done", "seen", "question", "dead", "running", "queued", "recovery")}
                for key, name in names.items():
                    self.seat(name, exited_since=self.now - 20 * DAY)
                    config.update_session(name, orchestrator=non_codex)
                config.plan_path(names["done"]).write_text("- [x] fixture\n")
                for key in ("seen", "question"):
                    notify.record(names[key], "needs", "fixture",
                                  seen=None if key == "question" else self.now)
                for key in ("running", "queued", "recovery"):
                    self.receipt(names[key], state="interrupted" if key == "recovery" else key,
                                 merged=False, launched_session=names[key])
                evidence = self.snapshot(config.RUNS, False), self.snapshot(config.WT, False)
                if mode == "no-noatime":
                    stack.enter_context(patch.object(os, "O_NOATIME", create=True))
                    del os.O_NOATIME
                else:
                    alias = self.root / "home-alias"
                    alias.symlink_to(config.HOME, target_is_directory=True)
                    stack.enter_context(patch.object(config, "HOME", alias))
                    for key in ("RUNS", "WT", "STATE", "TMP", "WORK", "ENV", "SECRETS"):
                        stack.enter_context(patch.object(config, key, alias / key.lower()))
                seats = [{"name": names[key], "exited": True, "attached": False}
                         for key in ("dead", "running", "queued", "recovery")]
                stack.enter_context(patch.object(orch, "sessions", return_value=seats))
                retire = stack.enter_context(patch.object(orch, "retire_exited", return_value=True))
                self.assertFalse(orch.needs_owner(names["done"]))
                self.assertFalse(orch.needs_owner(names["seen"]))
                self.assertTrue(orch.needs_owner(names["question"]))
                listed = {row["name"] for row in orch.listing()}
                self.assertNotIn(names["done"], listed)
                self.assertNotIn(names["seen"], listed)
                self.assertIn(names["question"], listed)
                orch.sweep(lambda _: None)
                retire.assert_called_once_with(names["dead"])
                for key, name in names.items():
                    self.assertEqual(config.session_path(name).exists(),
                                     key in ("question", "running", "queued", "recovery"), key)
                # The strict planner and scheduler must still decline unsupported collection.
                with patch.object(run.subprocess, "Popen", side_effect=AssertionError("unsupported GC")):
                    for _ in range(3):
                        gc.schedule_gc(lambda _: None)
                    self.assertEqual(gc.gc_plan(), [])
            self.assertEqual((self.snapshot(config.RUNS, False), self.snapshot(config.WT, False)), evidence)

    def test_registration_process_failure_does_not_abort_smoke_or_update_jobs(self):
        for status in (0, 7):
            home = self.root / f"smoke-home-{status}"
            home.mkdir()
            child = self.run_smoke('printf continued >"$HOME/continued"', home=home, before='''set -e
python3() { printf '%s\\n' "$*" >>"$HOME/registration-calls"; return 23; }
''', after=f"exit {status}")
            self.assertEqual(child.returncode, status, child.stderr)
            self.assertTrue((home / "continued").exists())
            calls = (home / "registration-calls").read_text()
            self.assertIn(" begin ", calls)
            self.assertIn(f" settle {home}/.agentkit/tmp/smoke-", calls)
            self.assertIn(f" {status}\n", calls)
        python = self.root / "fake-python"
        self.script(python, '''import os, pathlib, sys
if sys.argv[1:3] == ["-m", "agentkit.retention"]:
    with pathlib.Path(os.environ["HOME"], "registration-calls").open("a") as out:
        out.write(sys.argv[3] + "\\n")
    raise RuntimeError("fixture registration process failure")
assert sys.argv[-1] == "update", sys.argv
print("fixture update ran")
sys.exit(int(os.environ["FIXTURE_UPDATE_RC"]))
''')
        for status in (0, 1):
            with patch.object(orch.sys, "executable", str(python)), \
                    patch.object(orch, "job_running", return_value=False), \
                    patch.object(orch, "tmux_out", return_value=(0, "")) as tmux:
                orch.start_update()
                script = tmux.call_args.args[-1]
            child = subprocess.run(["sh", "-c", script], cwd=self.root, capture_output=True, text=True,
                                   env={**os.environ, "FIXTURE_UPDATE_RC": str(status)})
            self.assertEqual(child.returncode, 0, child.stderr)
            result = (config.STATE / orch.UPDATE_RESULT).read_text()
            self.assertIn("FAILED" if status else "done", result)
            log = Path(result.split("(", 1)[1].split(")")[0])
            self.assertEqual(log.read_text(), "fixture update ran\n")
        self.assertEqual((self.root / "registration-calls").read_text().splitlines(),
                         ["begin", "finish", "begin", "finish"])

    def test_automatic_collection_records_actions_in_bounded_logs(self):
        directory, wt = self.receipt("logged-collection")
        temp = self.ephemeral("smoke-logged")
        path, previous = config.STATE / "gc.log", config.STATE / "gc.log.1"
        with patch.object(run.time, "time", return_value=self.now):
            expected = {str(wt), str(directory / "log.txt"), str(temp)}
            self.assertEqual(set(gc.gc(lambda _: None, automatic=True)), expected)
        log = path.read_text()
        for action in (f"remove merged-worktree {wt}", f"compress merged-log {directory / 'log.txt'}",
                       f"remove smoke {temp}"):
            self.assertIn(action, log)
        first_log = log
        with patch.object(gc, "GC_LOG_LIMIT", len(log.encode()) + 1):
            for days in (1, 2):
                with patch.object(run.time, "time", return_value=self.now + days * DAY + 1):
                    gc.gc(lambda _: None, automatic=True)
        self.assertEqual(previous.read_text(), first_log)
        self.assertLessEqual(path.stat().st_size, len(first_log.encode()) + 1)
        self.assertEqual(sorted(p.name for p in config.STATE.glob("gc.log*")), ["gc.log", "gc.log.1"])
        before = self.snapshot(config.HOME)
        self.capture(gc.cmd_gc, ["--dry-run"])
        self.assertEqual(self.snapshot(config.HOME), before)

    def test_collector_probe_and_log_paths_decline_unsafe_state(self):
        for path in (config.STATE / "gc.log", config.STATE / "gc.log.1"):
            candidate = self.ephemeral("smoke-protected-" + path.name)
            target = self.root / (path.name + "-foreign")
            target.write_text("keep")
            path.symlink_to(target)
            before = self.snapshot(config.HOME)
            self.assertEqual(gc.gc(lambda _: None, automatic=True), [])
            self.assertTrue(candidate.exists())
            self.assertEqual(target.read_text(), "keep")
            self.assertEqual(self.snapshot(config.HOME), before)
            path.unlink()
        with patch.object(retention, "reading", side_effect=OSError("no-atime open denied")), \
                patch.object(run.subprocess, "Popen", side_effect=AssertionError("unsupported GC")):
            gc.schedule_gc(lambda _: None)

    def test_malformed_runs_do_not_block_health_retry_menu_or_other_seats(self):
        for name, state in {"00-array": [], "01-scalar": 1,
                            "02-owner": {"state": "interrupted", "launched_session": ["bad"]},
                            "03-invalid-name": {"state": "interrupted", "launched_session": "bad/name"},
                            "04-pending": {"state": "fail", "pending_inbox": [1]}}.items():
            directory = config.RUNS / name
            directory.mkdir()
            (directory / "run.json").write_text(json.dumps(state))
        self.seat("gone")
        orch.sweep(lambda _: None)
        self.assertFalse(config.session_path("gone").exists())
        order = []
        with only_passes(self.root, "notification retry", "seat health", *RETENTION), \
                patch.object(notify, "retry_pending", side_effect=lambda **kw: order.append("retry")), \
                patch.object(watch, "health", side_effect=lambda *a: order.append("health")), \
                patch.object(gc, "schedule_gc", side_effect=lambda *a: order.append("schedule")), \
                patch.object(orch, "sweep", side_effect=AttributeError("bad metadata")), \
                patch.object(watch, "gh_json", side_effect=lambda *a, **_kw: (order.append("github") or
                                                                        (None, "offline"))), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(watch.main([]), 0)
        self.assertEqual(order, ["health", "retry", "schedule", "github"])

    def test_seat_kill_rechecks_tmux_conditions_and_changed_panes(self):
        calls = []
        def tmux(*args, **kwargs):
            calls.append(args)
            if args[0] == "display-message":
                return 0, "$12 %34 1234567890"
            if args[0] == "has-session":
                return 0, ""  # attachment/respawn raced with the probe: seat is still here
            return 0, ""
        with patch.object(orch, "tmux_out", side_effect=tmux):
            self.assertFalse(orch.retire_exited("dead"))
        conditional = next(args for args in calls if args[0] == "if-shell")
        for field in ("pane_dead", "session_attached", "window_panes", "session_windows", "@ak_orch",
                      "session_id", "pane_id", "pane_dead_time"):
            self.assertIn(field, conditional[-2])
        self.assertEqual(conditional[-1], "kill-session -t =dead")

    def _can_anonymous_archive(self, directory):
        if not retention._supports_anonymous():
            return False
        with retention.reading(directory, directory=True) as parent, retention._anonymous_output(parent) as fd:
            return fd is not None

    def test_fresh_archive_uses_anonymous_output_and_reclaims_on_failure(self):
        work = self.root / "anon-archive"
        work.mkdir()
        if not self._can_anonymous_archive(work):
            self.skipTest("O_TMPFILE anonymous output unsupported here")
        log, dest = work / "log.txt", work / "log.txt.gz"
        data = os.urandom(65536)
        log.write_bytes(data)
        ident = retention.fingerprint(log)
        fds = lambda: set(os.listdir("/proc/self/fd"))
        before_fds, real_open, real_fdopen, real_fsync = fds(), os.open, os.fdopen, os.fsync

        # Process exit before publication leaves no partial file behind.
        def exit_on_data_sync(fd):
            if stat.S_ISREG(os.fstat(fd).st_mode):
                os._exit(23)
            return real_fsync(fd)
        pid = os.fork()
        if not pid:
            with patch.object(retention.os, "fsync", exit_on_data_sync):
                retention.compress(log, ident)
            os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 23)
        self.assertEqual((list(work.iterdir()), retention.fingerprint(log)), ([log], ident))

        # Disk full and quota failures at creation, writer flush/close, and data sync do not
        # fall back to .part, keep the original intact, and leak no descriptors.
        for code in (errno.ENOSPC, errno.EDQUOT):
            def fail_create(path, flags, *args, _code=code, **kwargs):
                if (flags & os.O_TMPFILE) == os.O_TMPFILE:
                    raise OSError(_code, "full")
                return real_open(path, flags, *args, **kwargs)
            with patch.object(retention.os, "open", side_effect=fail_create), \
                    self.assertRaises(OSError) as err:
                retention.compress(log, ident)
            self.assertEqual((err.exception.errno, list(work.iterdir()), fds()), (code, [log], before_fds))

            for stage in ("flush", "close"):
                def fail_writer(fd, mode="r", *args, _code=code, _stage=stage, **kwargs):
                    stream = real_fdopen(fd, mode, *args, **kwargs)
                    if "w" not in mode:
                        return stream
                    class FailingWriter:
                        def __enter__(self): return self
                        def __exit__(self, *exc): self.close()
                        def write(self, buf): return stream.write(buf)
                        def flush(self):
                            if _stage == "flush":
                                raise OSError(_code, "full")
                            return stream.flush()
                        def close(self):
                            try:
                                if _stage == "close":
                                    raise OSError(_code, "full")
                            finally:
                                stream.close()
                    return FailingWriter()
                with patch.object(retention.os, "fdopen", side_effect=fail_writer), \
                        patch.object(retention.os, "link", side_effect=AssertionError("published")), \
                        self.assertRaises(OSError) as err:
                    retention.compress(log, ident)
                self.assertEqual((err.exception.errno, list(work.iterdir()), fds()), (code, [log], before_fds))

            with patch.object(retention.os, "fsync", side_effect=OSError(code, "full")), \
                    self.assertRaises(OSError) as err:
                retention.compress(log, ident)
            self.assertEqual((err.exception.errno, list(work.iterdir()), log.read_bytes(), fds()),
                             (code, [log], data, before_fds))

        # Source replaced before publication aborts cleanly without publishing.
        def replace_source(fd):
            if stat.S_ISREG(os.fstat(fd).st_mode):
                other = work / "updated"
                other.write_bytes(b"updated source")
                other.replace(log)
            return real_fsync(fd)
        with patch.object(retention.os, "fsync", side_effect=replace_source):
            self.assertFalse(retention.compress(log, ident))
        self.assertEqual((list(work.iterdir()), log.read_bytes(), fds()), ([log], b"updated source", before_fds))
        log.write_bytes(data)
        ident = retention.fingerprint(log)

        # Competing regular file or dangling symlink at publication is never clobbered.
        for kind in ("file", "symlink"):
            def create_competitor(fd, _kind=kind):
                if stat.S_ISREG(os.fstat(fd).st_mode):
                    self.assertEqual(os.fstat(fd).st_nlink, 0)
                    dest.write_bytes(b"other archive") if _kind == "file" else dest.symlink_to(work / "missing")
                return real_fsync(fd)
            with patch.object(retention.os, "fsync", side_effect=create_competitor), \
                    self.assertRaises(FileExistsError):
                retention.compress(log, ident)
            self.assertEqual((log.read_bytes(), len(list(work.iterdir())), dest.is_symlink(), fds()),
                             (data, 2, kind == "symlink", before_fds))
            if kind == "file":
                self.assertEqual(dest.read_bytes(), b"other archive")
            dest.unlink()

        # If the published archive is replaced or removed during parent sync, keep the source.
        for action in ("replace", "unlink"):
            def tamper_during_parent_sync(fd, _action=action):
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    if _action == "replace":
                        other = work / "replacement"
                        other.write_bytes(b"replaced")
                        other.replace(dest)
                    else:
                        dest.unlink()
                return real_fsync(fd)
            with patch.object(retention.os, "fsync", side_effect=tamper_during_parent_sync):
                self.assertFalse(retention.compress(log, ident))
            self.assertEqual(log.read_bytes(), data)
            if action == "replace":
                self.assertEqual(dest.read_bytes(), b"replaced")
                dest.unlink()
            self.assertEqual((list(work.iterdir()), fds()), ([log], before_fds))

        # Metadata I/O errors after data or parent sync propagate while keeping the source.
        real_stat, real_fstat = os.stat, os.fstat
        for stage in ("data", "parent"):
            phase = [None]
            def mark_sync(fd, _phase=phase):
                real_fsync(fd)
                _phase[0] = "parent" if stat.S_ISDIR(real_fstat(fd).st_mode) else "data"
            def fail_stat(name, *args, _stage=stage, _phase=phase, **kwargs):
                if _phase[0] == _stage and kwargs.get("dir_fd") is not None:
                    raise OSError(errno.EIO, "metadata I/O error")
                return real_stat(name, *args, **kwargs)
            with patch.object(retention.os, "fsync", side_effect=mark_sync), \
                    patch.object(retention.os, "stat", side_effect=fail_stat), \
                    self.assertRaises(OSError) as err:
                retention.compress(log, ident)
            self.assertEqual((err.exception.errno, log.read_bytes(), fds()), (errno.EIO, data, before_fds))
            dest.unlink(missing_ok=True)

        # Retry succeeds, publishing that exact unlinked inode with preserved gzip format/mode.
        seen_ino = []
        def record_inode(fd):
            if stat.S_ISREG(os.fstat(fd).st_mode):
                info = os.fstat(fd)
                self.assertEqual(info.st_nlink, 0)
                seen_ino.append(info.st_ino)
            return real_fsync(fd)
        with patch.object(retention.os, "fsync", side_effect=record_inode):
            self.assertTrue(retention.compress(log, ident))
        self.assertEqual((list(work.iterdir()), seen_ino, dest.lstat().st_uid, bool(dest.lstat().st_mode & 0o111)),
                         ([dest], [dest.lstat().st_ino], os.getuid(), False))
        with dest.open("rb") as raw, gzip.GzipFile(fileobj=raw) as decoded:
            self.assertEqual((decoded.read(), decoded.mtime), (data, 0))
        self.assertEqual(fds(), before_fds)

    def test_fresh_archive_refuses_existing_and_arriving_writers(self):
        work = self.root / "anon-writers"
        work.mkdir()
        log, dest = work / "events.jsonl", work / "events.jsonl.gz"
        fds = lambda: set(os.listdir("/proc/self/fd"))
        before_fds, sync, real_fcntl = fds(), os.fsync, fcntl.fcntl

        # An existing writable mapping defers before publication, preserves mapped edits
        # made without changing stat metadata, and succeeds on retry once closed.
        log.write_bytes(b"old")
        with log.open("r+b") as stream:
            writer = mmap.mmap(stream.fileno(), 0)
        with writer:
            writer[0] = writer[0]
            ident, mapped_fds = retention.fingerprint(log), fds()
            self.assertFalse(retention.compress(log, ident))
            self.assertEqual((list(work.iterdir()), fds()), ([log], mapped_fds))
            writer[:] = b"new"
        self.assertTrue(retention.compress(log, retention.fingerprint(log)))
        self.assertEqual((list(work.iterdir()), gzip.decompress(dest.read_bytes()), fds()),
                         ([dest], b"new", before_fds))
        dest.unlink()

        # Competing nonblocking writers breaking the read lease defer before publication
        # (during data sync) or before unlink (during parent sync), and a clean retry finishes.
        if self._can_anonymous_archive(work):
            for stage in ("data", "parent"):
                with self.subTest(stage=stage):
                    log.write_bytes(b"old")
                    ident, probed = retention.fingerprint(log), False

                    def compete(fd):
                        nonlocal probed
                        sync(fd)
                        mode = os.fstat(fd).st_mode
                        if (stage == "data" and stat.S_ISREG(mode)) or (stage == "parent" and stat.S_ISDIR(mode)):
                            with self.assertRaises(BlockingIOError):
                                os.close(os.open(log, os.O_WRONLY | os.O_NONBLOCK))
                            probed = True

                    with patch.object(os, "fsync", side_effect=compete):
                        self.assertFalse(retention.compress(log, ident))
                    self.assertTrue(probed)
                    self.assertEqual((log.read_bytes(), dest.exists(), fds()),
                                     (b"old", stage == "parent", before_fds))
                    self.assertTrue(retention.compress(log, ident))
                    self.assertEqual((list(work.iterdir()), gzip.decompress(dest.read_bytes()), fds()),
                                     ([dest], b"old", before_fds))
                    dest.unlink()

            # Without lease support, fresh anonymous compression declines before publishing.
            log.write_bytes(b"old")
            ident = retention.fingerprint(log)
            def no_lease(fd, op, *args):
                if op == fcntl.F_SETLEASE:
                    raise OSError(errno.EOPNOTSUPP, "no leases")
                return real_fcntl(fd, op, *args)
            with patch.object(fcntl, "fcntl", no_lease), self.assertRaises(OSError) as caught:
                retention.compress(log, ident)
            self.assertEqual((caught.exception.errno, list(work.iterdir()), log.read_bytes(), fds()),
                             (errno.EOPNOTSUPP, [log], b"old", before_fds))
            # A plain source with no writer (even with a read-only mapping) finishes first try.
            with log.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ):
                self.assertTrue(retention.compress(log, ident))
            self.assertEqual((list(work.iterdir()), gzip.decompress(dest.read_bytes()), fds()),
                             ([dest], b"old", before_fds))

    def test_named_archive_reclaims_failed_writes_and_retries(self):
        work = self.root / "named"
        work.mkdir()
        log, part, dest = (work / ("log" + suffix) for suffix in ("", ".gz.part", ".gz"))
        data = os.urandom(256 * 1024)
        log.write_bytes(data)
        ident, copy = retention.fingerprint(log), shutil.copyfileobj

        with patch.object(retention, "_supports_anonymous", return_value=False):
            for stage, code, legacy in (
                    (*failure, legacy) for legacy in (False, True)
                    for failure in (("write", errno.ENOSPC), ("flush", errno.EDQUOT), ("sync", errno.EIO))):
                error = OSError(code, stage)
                if legacy:
                    part.write_bytes(b"old partial")

                def fail(fd):
                    self.assertGreater(os.fstat(fd).st_blocks, 0)
                    raise error

                def copy_then_fail(source, packed):
                    copy(source, packed)
                    # Fail the gzip trailer or the flush that follows it, after real writes.
                    output = packed.fileobj
                    fd = output.fileno()
                    if stage == "write":
                        output.write = lambda buf: fail(fd)
                    elif stage == "flush":
                        output.flush = lambda: fail(fd)

                with self.subTest(stage=stage, legacy=legacy):
                    with patch.object(shutil, "copyfileobj", copy_then_fail), \
                            patch.object(os, "fsync", fail if stage == "sync" else os.fsync), \
                            self.assertRaises(OSError) as caught:
                        retention.compress(log, ident)
                    self.assertIs(caught.exception, error)
                    self.assertEqual(log.read_bytes(), data)
                    self.assertEqual(set(work.iterdir()), {log, part})
                    self.assertEqual((part.stat().st_size, part.stat().st_blocks), (0, 0))

            self.assertTrue(retention.compress(log, ident))
            self.assertEqual(list(work.iterdir()), [dest])
            self.assertEqual(gzip.decompress(dest.read_bytes()), data)

    def test_archive_unwind_close_errors_do_not_mask_primary_failure(self):
        work = self.root / "unwind-close"
        work.mkdir()
        data = os.urandom(65536)
        fds = lambda: set(os.listdir("/proc/self/fd"))
        before_fds, real_close, real_fsync = fds(), os.close, os.fsync

        def fail_close(fd):
            real_close(fd)
            raise OSError(errno.EIO, "close failed")

        # Named compressor: source close error during unwind must not mask output fsync ENOSPC.
        log, part = work / "named.log", work / "named.log.gz.part"
        log.write_bytes(data)
        ident = retention.fingerprint(log)
        error = OSError(errno.ENOSPC, "output full")
        with patch.object(retention, "_supports_anonymous", return_value=False), \
                patch.object(os, "close", fail_close), \
                patch.object(os, "fsync", side_effect=error), \
                self.assertRaises(OSError) as caught:
            retention.compress(log, ident)
        self.assertIs(caught.exception, error)
        self.assertIsNone(caught.exception.__context__)
        self.assertEqual((log.read_bytes(), part.stat().st_size, fds()), (data, 0, before_fds))

        # Normal exit still reports a close failure from reading().
        with patch.object(os, "close", fail_close), self.assertRaises(OSError) as caught:
            with retention.reading(log):
                pass
        self.assertEqual((caught.exception.errno, fds()), (errno.EIO, before_fds))

        # Replay: parent fsync ENOSPC survives close failures on inotify and all reading() fds.
        rlog, rdest = work / "replay.log", work / "replay.log.gz"
        rlog.write_bytes(data)
        rdest.write_bytes(gzip.compress(data))
        with patch.object(os, "close", fail_close), \
                patch.object(os, "fsync", side_effect=error), \
                self.assertRaises(OSError) as caught:
            retention.compress(rlog, retention.fingerprint(rlog))
        self.assertIs(caught.exception, error)
        self.assertEqual((rlog.read_bytes(), fds()), (data, before_fds))

        # Anonymous compressor: output/parent fsync and write errors survive unwinding close failures.
        if self._can_anonymous_archive(work):
            alog, adest = work / "anon.log", work / "anon.log.gz"
            alog.write_bytes(data)
            aident = retention.fingerprint(alog)

            def fail_dir_fsync(fd):
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise error
                return real_fsync(fd)

            for stage, sync in (("data-sync", error), ("parent-sync", fail_dir_fsync)):
                with self.subTest(stage=stage):
                    with patch.object(os, "close", fail_close), \
                            patch.object(os, "fsync", side_effect=sync), \
                            self.assertRaises(OSError) as caught:
                        retention.compress(alog, aident)
                    self.assertIs(caught.exception, error)
                    self.assertEqual((alog.read_bytes(), fds()), (data, before_fds))
                    adest.unlink(missing_ok=True)

            # Secondary writer close error in anonymous path must not mask the primary write error.
            real_fdopen = os.fdopen

            def failing_anon_writer(fd, mode="r", *args, **kwargs):
                stream = real_fdopen(fd, mode, *args, **kwargs)
                if "w" not in mode:
                    return stream
                class BadClose:
                    def write(self, buf): raise error
                    def flush(self): stream.flush()
                    def close(self):
                        try:
                            raise OSError(errno.EIO, "secondary close")
                        finally:
                            stream.close()
                return BadClose()

            with patch.object(retention.os, "fdopen", side_effect=failing_anon_writer), \
                    patch.object(os, "close", fail_close), \
                    self.assertRaises(OSError) as caught:
                retention.compress(alog, aident)
            self.assertIs(caught.exception, error)
            self.assertEqual((alog.read_bytes(), fds()), (data, before_fds))

    def test_named_archive_defers_reclamation_on_uncertain_ownership(self):
        data = os.urandom(16384)
        for stage in ("writer", "shared", "linked", "replaced", "modified", "memory", "cleanup"):
            with self.subTest(stage=stage):
                log, part, dest = (self.root / (stage + suffix) for suffix in ("", ".gz.part", ".gz"))
                log.write_bytes(data)
                other = self.root / (stage + ".other")
                error = OSError(errno.ENOSPC, "full")

                def fail(fd):
                    if stage == "writer":
                        with self.assertRaises(BlockingIOError):
                            os.close(os.open(part, os.O_WRONLY | os.O_NONBLOCK))
                    elif stage == "shared":
                        with self.assertRaises(PermissionError):
                            mmap.mmap(fd, 0, access=mmap.ACCESS_WRITE)
                        stack.callback(os.close, os.dup(fd))
                    elif stage == "linked":
                        os.link(part, other)
                    elif stage == "replaced":
                        part.rename(other)
                        part.write_bytes(b"replacement")
                    elif stage == "modified":
                        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
                        part.write_bytes(b"changed")
                    raise error

                with ExitStack() as stack:
                    if stage == "cleanup":
                        failed = OSError(errno.EIO, "cleanup")
                        stack.enter_context(patch.object(os, "ftruncate", side_effect=failed))
                    elif stage == "memory":
                        stack.enter_context(patch.object(retention.hashlib, "file_digest", side_effect=MemoryError))
                    stack.enter_context(patch.object(retention, "_supports_anonymous", return_value=False))
                    stack.enter_context(patch.object(os, "fsync", fail))
                    with self.assertRaises(OSError) as caught:
                        retention.compress(log, retention.fingerprint(log))
                self.assertIs(caught.exception, error)
                self.assertEqual(log.read_bytes(), data)
                self.assertFalse(dest.exists())
                if stage == "replaced":
                    self.assertEqual(part.read_bytes(), b"replacement")
                    self.assertEqual(gzip.decompress(other.read_bytes()), data)
                elif stage == "modified":
                    self.assertEqual(part.read_bytes(), b"changed")
                else:
                    self.assertEqual(gzip.decompress(part.read_bytes()), data)

    def test_named_archive_rechecks_links_after_lease_query(self):
        data, control = os.urandom(16384), fcntl.fcntl
        for stage in ("fresh", "empty", "legacy"):
            with self.subTest(stage=stage):
                log, part, saved = (self.root / (stage + suffix) for suffix in ("", ".gz.part", ".saved"))
                log.write_bytes(data)
                if stage != "fresh":
                    part.write_bytes(b"old partial" if stage == "legacy" else b"")

                synced = False

                def link_on_query(fd, op, *args):
                    # A fresh partial's own writes query the lease too: wait for the check after them.
                    if (op == fcntl.F_GETLEASE and (synced or stage == "legacy")
                            and os.fstat(fd).st_size and not saved.exists()):
                        os.link(part, saved)
                    return control(fd, op, *args)

                error = OSError(errno.EDQUOT, "full")

                def fail_sync(fd):
                    nonlocal synced
                    synced = True
                    raise error

                with patch.object(retention, "_supports_anonymous", return_value=False), \
                        patch.object(fcntl, "fcntl", link_on_query), patch.object(os, "fsync", fail_sync):
                    if stage == "legacy":
                        self.assertFalse(retention.compress(log, retention.fingerprint(log)))
                        self.assertEqual(saved.read_bytes(), b"old partial")
                    else:
                        with self.assertRaises(OSError) as caught:
                            retention.compress(log, retention.fingerprint(log))
                        self.assertIs(caught.exception, error)
                        self.assertEqual(gzip.decompress(saved.read_bytes()), data)
                self.assertEqual(log.read_bytes(), data)

    def test_named_archive_keeps_writes_through_a_shared_descriptor(self):
        data, copy = os.urandom(65536), shutil.copyfileobj
        for stage in ("extend", "overwrite"):
            with self.subTest(stage=stage):
                log, part = self.root / stage, self.root / (stage + ".gz.part")
                log.write_bytes(data)
                error = OSError(errno.ENOSPC, "full")

                def change_on_flush(source, packed):
                    copy(source, packed)
                    output = packed.fileobj
                    flush = output.flush

                    def fail():
                        output.flush = flush
                        flush()
                        with os.fdopen(os.dup(output.fileno()), "wb") as other:
                            offset = part.stat().st_size if stage == "extend" else 0
                            os.pwrite(other.fileno(), b"child", offset)
                        raise error

                    output.flush = fail

                with patch.object(retention, "_supports_anonymous", return_value=False), \
                        patch.object(shutil, "copyfileobj", change_on_flush), self.assertRaises(OSError) as caught:
                    retention.compress(log, retention.fingerprint(log))
                self.assertIs(caught.exception, error)
                self.assertEqual(log.read_bytes(), data)
                self.assertEqual(part.read_bytes()[-5:] if stage == "extend" else part.read_bytes()[:5], b"child")

    def test_named_archive_protects_a_competing_writer_until_synced(self):
        data, copy, sync = os.urandom(256 * 1024), shutil.copyfileobj, os.fsync
        for legacy, stage, lost in itertools.product((False, True), ("start", "stall", "sync"), (False, True)):
            with self.subTest(legacy=legacy, stage=stage, lost=lost):
                name = f"{stage}-{legacy}-{lost}"
                log, part, dest = (self.root / (name + suffix) for suffix in ("", ".gz.part", ".gz"))
                log.write_bytes(data)
                if legacy:
                    part.write_bytes(b"old partial")
                competed = []

                def compete(fd):
                    competed.append(os.fstat(fd).st_size)
                    if lost:
                        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
                        part.write_bytes(b"new writer")
                    else:
                        with self.assertRaises(BlockingIOError):
                            os.close(os.open(part, os.O_RDWR | os.O_NONBLOCK))

                def compete_in_copy(source, packed):
                    if stage == "stall":
                        packed.write(source.read(len(data) // 2))
                        packed.flush()
                    if stage != "sync":
                        compete(packed.fileobj.fileno())
                    copy(source, packed)

                def compete_in_sync(fd):
                    sync(fd)
                    if stage == "sync" and not competed:
                        compete(fd)

                with patch.object(retention, "_supports_anonymous", return_value=False):
                    with patch.object(shutil, "copyfileobj", compete_in_copy), \
                            patch.object(os, "fsync", compete_in_sync):
                        self.assertFalse(retention.compress(log, retention.fingerprint(log)))
                    self.assertEqual([size > 0 for size in competed], [stage != "start"])
                    self.assertEqual((log.read_bytes(), dest.exists()), (data, False))
                    if lost:
                        self.assertEqual(part.read_bytes(), b"new writer")
                    self.assertTrue(retention.compress(log, retention.fingerprint(log)))
                self.assertEqual(gzip.decompress(dest.read_bytes()), data)
                self.assertFalse(log.exists() or part.exists())

    def test_named_archive_refuses_competing_partials(self):
        log, part = self.root / "log", self.root / "log.gz.part"
        log.write_bytes(b"original")

        def competitor(*args):
            part.write_bytes(b"arrived during fallback")

        with patch.object(retention, "_compress_anonymous", competitor):
            self.assertFalse(retention.compress(log, retention.fingerprint(log)))
        self.assertEqual(part.read_bytes(), b"arrived during fallback")

        with part.open("wb") as writer:
            for chunk in (b"", b"another writer"):
                writer.write(chunk)
                writer.flush()
                self.assertFalse(retention.compress(log, retention.fingerprint(log)))
                self.assertEqual(part.read_bytes(), chunk)
                self.assertEqual(log.read_bytes(), b"original")

    def test_named_archive_refuses_without_leases(self):
        data, real_fcntl = os.urandom(65536), fcntl.fcntl
        for scope in ("all", "write"):
            def no_lease(fd, op, *args, _scope=scope):
                if op == fcntl.F_SETLEASE and (_scope == "all" or args == (fcntl.F_WRLCK,)):
                    raise OSError(errno.EOPNOTSUPP, "no leases")
                return real_fcntl(fd, op, *args)

            for chunk in (b"other writer", b""):
                with self.subTest(scope=scope, size=len(chunk)):
                    work = self.root / f"nolease-{scope}-{len(chunk)}"
                    work.mkdir()
                    log, part, dest = (work / ("log" + s) for s in ("", ".gz.part", ".gz"))
                    log.write_bytes(data)
                    with (part.open("w+b", buffering=0) as writer,
                          patch.object(retention, "_supports_anonymous", return_value=False),
                          patch.object(fcntl, "fcntl", no_lease),
                          patch.object(os, "fsync", side_effect=OSError(errno.ENOSPC, "full"))):
                        writer.write(chunk)
                        with self.assertRaises(OSError) as caught:
                            retention.compress(log, retention.fingerprint(log))
                        self.assertEqual(caught.exception.errno, errno.EOPNOTSUPP)
                        writer.seek(0)
                        self.assertEqual(writer.read(), chunk)
                    self.assertFalse(dest.exists())
                    self.assertEqual(log.read_bytes(), data)

        # Without leases, the fresh named fallback declines before creating .gz.part.
        work = self.root / "nolease-fresh"
        work.mkdir()
        log, part, dest = (work / ("log" + s) for s in ("", ".gz.part", ".gz"))
        log.write_bytes(data)
        def no_any_lease(fd, op, *args):
            if op == fcntl.F_SETLEASE:
                raise OSError(errno.EOPNOTSUPP, "no leases")
            return real_fcntl(fd, op, *args)
        with (patch.object(retention, "_supports_anonymous", return_value=False),
              patch.object(fcntl, "fcntl", no_any_lease),
              self.assertRaises(OSError) as caught):
            retention.compress(log, retention.fingerprint(log))
        self.assertEqual(caught.exception.errno, errno.EOPNOTSUPP)
        self.assertEqual((list(work.iterdir()), log.read_bytes()), ([log], data))

    def test_archive_fallback_when_anonymous_unsupported_and_for_legacy_part(self):
        work = self.root / "fallback-archive"
        work.mkdir()
        data = b"legacy archive payload\n" * 200
        real_open = os.open

        # Unsupported O_TMPFILE errnos fall back to the existing .part path.
        if retention._supports_anonymous():
            for code in (errno.EOPNOTSUPP, errno.EISDIR, errno.EINVAL):
                log, dest = work / f"err-{code}.txt", work / f"err-{code}.txt.gz"
                log.write_bytes(data)
                def unsupported(path, flags, *args, _code=code, **kwargs):
                    if (flags & os.O_TMPFILE) == os.O_TMPFILE:
                        raise OSError(_code, "unsupported")
                    return real_open(path, flags, *args, **kwargs)
                with patch.object(retention.os, "open", side_effect=unsupported):
                    self.assertTrue(retention.compress(log, retention.fingerprint(log)))
                self.assertFalse(log.exists() or work.joinpath(log.name + ".gz.part").exists())
                self.assertEqual(gzip.decompress(dest.read_bytes()), data)

        # Hosts without os.O_TMPFILE use the existing .part path cleanly.
        log, dest = work / "no-flag.txt", work / "no-flag.txt.gz"
        log.write_bytes(data)
        with ExitStack() as stack:
            if hasattr(os, "O_TMPFILE"):
                stack.enter_context(patch.object(os, "O_TMPFILE", create=True))
                del os.O_TMPFILE
            self.assertTrue(retention.compress(log, retention.fingerprint(log)))
        self.assertFalse(log.exists())
        self.assertEqual(gzip.decompress(dest.read_bytes()), data)

        # Pre-existing .gz.part stays on the legacy path without invoking O_TMPFILE.
        log, dest, part = work / "part.txt", work / "part.txt.gz", work / "part.txt.gz.part"
        log.write_bytes(data)
        part.write_bytes(b"interrupted partial")
        tmpfile = getattr(os, "O_TMPFILE", 0)
        def forbid_tmpfile(path, flags, *args, **kwargs):
            self.assertFalse(tmpfile and (flags & tmpfile) == tmpfile)
            return real_open(path, flags, *args, **kwargs)
        with patch.object(retention.os, "open", side_effect=forbid_tmpfile):
            self.assertTrue(retention.compress(log, retention.fingerprint(log)))
        self.assertFalse(log.exists() or part.exists())
        self.assertEqual(gzip.decompress(dest.read_bytes()), data)

        # Pre-existing symlink .gz.part is still refused without touching target.
        log, part, target = work / "sym.txt", work / "sym.txt.gz.part", work / "target"
        log.write_bytes(data)
        target.write_bytes(b"keep")
        part.symlink_to(target)
        self.assertFalse(retention.compress(log, retention.fingerprint(log)))
        self.assertEqual((log.read_bytes(), target.read_bytes()), (data, b"keep"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
