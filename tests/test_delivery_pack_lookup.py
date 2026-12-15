"""First-only multi-pack-index bootstrap for busy repositories with many small packs."""

from contextlib import redirect_stdout
import hashlib, io, os, shutil, subprocess, unittest
from unittest.mock import patch

from fixtures.tick import only_passes
import test_no_background_git as nbg
from agentkit import config, gitcall, orch, pack_index, record, watch


class DeliveryPackLookup(nbg.NoBackgroundGit):
    def pack_dir(self, repo=None): return orch.git_dirs(repo or self.repo)[0] / "objects" / "pack"

    def make_packs(self, repo, count, prefix="p"):
        pack_prefix = str(self.pack_dir(repo) / "pack")
        for i in range(count):
            blob = self.git(repo, "hash-object", "-w", "--stdin", input=f"{prefix}-{i}\n")
            done = subprocess.run(["git", "-C", str(repo), "pack-objects", "-q", pack_prefix],
                                  input=f"{blob}\n", capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)

    def pack_bytes(self, repo=None):
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(self.pack_dir(repo).iterdir()) if p.suffix in (".pack", ".idx")}

    def make_busy(self, repo, tree=None, name="fix-api"):
        directory = config.RUNS / name
        directory.mkdir(exist_ok=True)
        record.save_state(directory, {"repo": str(tree or repo), "worktree": str(tree or repo),
                                      "state": "running", "pid": nbg.PID})
        self.running()

    def test_busy_linked_project_bootstraps_verified_midx_without_repacking(self):
        tree = self.worktree()
        for target, path, text in ((self.repo, "main.txt", "m1\n"), (tree, "feat.txt", "f1\n")):
            (target / path).write_text(text)
            for args in (("add", path), ("commit", "-qm", path), ("repack", "-d", "-q")):
                self.git(target, *args)
        self.make_packs(self.repo, 49)      # 2 commit packs + 49 blob packs = 51 (> default 50)
        self.make_busy(self.repo, tree)
        state = lambda: (self.pack_bytes(), self.git(self.repo, "rev-parse", "main"),
                         self.git(tree, "rev-parse", "ak/fix-api"), self.git(tree, "rev-list", "--all", "--objects"),
                         self.git(tree, "merge-base", "main", "ak/fix-api"),
                         self.git(tree, "show", "main:main.txt"), self.git(self.repo, "show", "ak/fix-api:feat.txt"))
        before = state()
        self.tick()
        midx = self.pack_dir() / "multi-pack-index"
        self.assertTrue(midx.is_file() and not midx.is_symlink() and not self.mark().exists())
        self.assertEqual(list(orch.git_dirs(self.repo)[0].glob(".ak-midx-*")), [])
        for target in (self.repo, tree): self.git(target, "multi-pack-index", "verify")
        self.git(self.repo, "fsck", "--full")
        self.assertEqual((state(), before[5:]), (before, ("m1", "f1")))

    def test_empty_small_opt_outs_unusual_layouts_and_dry_run_skip(self):
        common, pdir = orch.git_dirs(self.repo)[0], self.pack_dir()
        with patch.object(gitcall, "tool_run", side_effect=AssertionError("unexpected git")):
            self.assertFalse(pack_index.bootstrap(self.repo, common))
        self.make_packs(self.repo, 3); self.make_busy(self.repo); self.tick()  # 3 <= default 50
        self.assertFalse((pdir / "multi-pack-index").exists())
        for key, value in (("gc.autoPackLimit", "3"), ("gc.autoPackLimit", "0"), ("gc.autoPackLimit", "-2"),
                           ("gc.autoPackLimit", "bogus"), ("core.multiPackIndex", "false"), ("core.multiPackIndex", "bogus")):
            for k, v in (("gc.autoPackLimit", "2"), ("core.multiPackIndex", "true"), (key, value)):
                self.git(self.repo, "config", k, v)
            self.tick(); self.assertFalse((pdir / "multi-pack-index").exists(), f"{key}={value}")
        self.git(self.repo, "config", "gc.autoPackLimit", "2")
        self.git(self.repo, "config", "core.multiPackIndex", "true")
        with only_passes(self.root, "git housekeeping"), redirect_stdout(io.StringIO()):
            self.assertEqual(watch.main(["--dry-run"]), 0)
        self.assertFalse((pdir / "multi-pack-index").exists())
        one = next(pdir.glob("*.pack"))
        for marker in (one.with_suffix(".keep"), one.with_suffix(".bitmap"), one.with_suffix(".promisor"),
                       one.with_suffix(".mtimes"), pdir / "pack-0123456789abcdef0123456789abcdef01234567.pack",
                       common / "objects" / "info" / "alternates"):
            marker.parent.mkdir(parents=True, exist_ok=True); marker.write_bytes(b"x")
            self.assertFalse(pack_index.bootstrap(self.repo, common), marker.name); marker.unlink()
        for target, moved in ((one, self.root / one.name), (pdir, self.root / "real-pack")):
            shutil.move(str(target), str(moved)); os.symlink(moved, target)
            self.assertFalse(pack_index.bootstrap(self.repo, common), target.name)
            target.unlink(); shutil.move(str(moved), str(target))

    def test_existing_midx_layout_untouched_on_pack_growth_with_no_extra_git(self):
        self.git(self.repo, "config", "gc.autoPackLimit", "2")
        self.make_packs(self.repo, 3); self.make_busy(self.repo); self.tick()
        common, pdir = orch.git_dirs(self.repo)[0], self.pack_dir()
        midx = pdir / "multi-pack-index"
        before = (midx.lstat().st_ino, midx.read_bytes())
        self.make_packs(self.repo, 4, prefix="more")
        with patch.object(gitcall, "tool_run", side_effect=AssertionError("unexpected git")):
            self.assertFalse(pack_index.bootstrap(self.repo, common))
        self.assertEqual((midx.lstat().st_ino, midx.read_bytes()), before)
        self.git(self.repo, "fsck", "--full")
        for setup, check in (
            (lambda: os.symlink(self.root / "missing", midx), lambda: midx.is_symlink()),
            (lambda: (pdir / "multi-pack-index.lock").write_bytes(b"lk"), lambda: (pdir / "multi-pack-index.lock").read_bytes() == b"lk"),
            (lambda: (pdir / "multi-pack-index.d").mkdir(), lambda: (pdir / "multi-pack-index.d").is_dir()),
            (lambda: (pdir / "multi-pack-index-deadbeef.bitmap").write_bytes(b"bm"), lambda: (pdir / "multi-pack-index-deadbeef.bitmap").read_bytes() == b"bm"),
        ):
            for e in list(pdir.glob("multi-pack-index*")):
                shutil.rmtree(e) if e.is_dir() and not e.is_symlink() else e.unlink()
            setup()
            with patch.object(gitcall, "tool_run", side_effect=AssertionError("unexpected git")):
                self.assertFalse(pack_index.bootstrap(self.repo, common))
            self.assertTrue(check())

    def test_busy_lock_and_concurrent_changes_skip_without_clobbering(self):
        self.git(self.repo, "config", "gc.autoPackLimit", "2"); self.make_packs(self.repo, 3)
        common, pdir = orch.git_dirs(self.repo)[0], self.pack_dir()
        with gitcall.repository_lock(self.repo, exclusive=True):
            self.assertFalse(pack_index.bootstrap(self.repo, common))
        real_tool, real_link, one = gitcall.tool_run, os.link, next(pdir.glob("*.pack"))
        for kind in ("competing-midx", "competing-lock", "mutated-pack", "link-race"):
            for e in list(pdir.glob("multi-pack-index*")): e.unlink()
            fired = []
            def intercept(cmd, *a, _k=kind, **kw):
                res = real_tool(cmd, *a, **kw)
                if "multi-pack-index" in cmd and "write" in cmd and not fired:
                    self.assertNotEqual(kw["env"]["GIT_OBJECT_DIRECTORY"], str(common / "objects"))
                    fired.append(True)
                    if _k == "competing-midx": (pdir / "multi-pack-index").write_bytes(b"competitor")
                    elif _k == "competing-lock": (pdir / "multi-pack-index.lock").write_bytes(b"writer")
                    elif _k == "mutated-pack": os.chmod(one, one.lstat().st_mode ^ 0o200)
                return res
            def race_link(*a, **kw):
                (pdir / "multi-pack-index").write_bytes(b"raced"); return real_link(*a, **kw)
            with patch.object(gitcall, "tool_run", side_effect=intercept), \
                    patch.object(pack_index.os, "link", side_effect=race_link if kind == "link-race" else real_link):
                self.assertFalse(pack_index.bootstrap(self.repo, common), kind)
            self.assertTrue(fired, kind)
            if kind in ("competing-midx", "link-race"):
                self.assertEqual((pdir / "multi-pack-index").read_bytes(), b"raced" if kind == "link-race" else b"competitor")
            else:
                self.assertFalse((pdir / "multi-pack-index").exists())
                if kind == "competing-lock": self.assertEqual((pdir / "multi-pack-index.lock").read_bytes(), b"writer")

    def test_failed_or_timed_out_git_reaches_next_project_and_idle_gc(self):
        other = self.repository(config.CODE / "widgets")
        for repo in (self.repo, other):
            self.git(repo, "config", "gc.autoPackLimit", "2"); self.make_packs(repo, 3)
        self.make_busy(other, name="busy-widgets")
        real_tool = gitcall.tool_run
        def fail_acme(cmd, *a, **kw):
            return (None, "", "timeout") if str(self.repo) in cmd and "multi-pack-index" in cmd else real_tool(cmd, *a, **kw)
        with patch.object(gitcall, "tool_run", side_effect=fail_acme): self.tick()
        self.assertTrue(self.mark(self.repo).exists())          # idle acme still got git gc
        self.assertTrue((self.pack_dir(other) / "multi-pack-index").is_file())
        self.git(other, "multi-pack-index", "verify")
        self.assertFalse(self.mark(other).exists())             # busy widgets skipped idle gc


def load_tests(_loader, _tests, _pattern):
    return unittest.TestSuite(DeliveryPackLookup(n) for n in DeliveryPackLookup.__dict__ if n.startswith("test_"))


if __name__ == "__main__":
    unittest.main()
