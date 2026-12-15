"""First-only multi-pack-index bootstrap for busy repositories with many small packs."""

from contextlib import contextmanager, redirect_stdout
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
        directory = config.RUNS / name; directory.mkdir(exist_ok=True)
        record.save_state(directory, {"repo": str(tree or repo), "worktree": str(tree or repo), "state": "running", "pid": nbg.PID})
        self.running()
    def clear_entries(self, *paths):
        for e in paths:
            if e.exists() or e.is_symlink(): shutil.rmtree(e) if e.is_dir() and not e.is_symlink() else e.unlink()

    def test_busy_linked_project_bootstraps_verified_midx_without_repacking(self):
        tree = self.worktree()
        for target, path, text in ((self.repo, "main.txt", "m1\n"), (tree, "feat.txt", "f1\n")):
            (target / path).write_text(text)
            for args in (("add", path), ("commit", "-qm", path), ("repack", "-d", "-q")): self.git(target, *args)
        self.make_packs(self.repo, 49); self.make_busy(self.repo, tree)  # 2 + 49 = 51 (> default 50)
        state = lambda: (self.pack_bytes(), self.git(self.repo, "rev-parse", "main"),
                         self.git(tree, "rev-parse", "ak/fix-api"), self.git(tree, "rev-list", "--all", "--objects"),
                         self.git(tree, "merge-base", "main", "ak/fix-api"),
                         self.git(tree, "show", "main:main.txt"), self.git(self.repo, "show", "ak/fix-api:feat.txt"))
        before = state(); self.tick()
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
        self.make_packs(self.repo, 3); self.make_busy(self.repo); self.tick()
        self.assertFalse((pdir / "multi-pack-index").exists())
        for key, value in (("gc.autoPackLimit", "3"), ("gc.autoPackLimit", "0"), ("gc.autoPackLimit", "-2"),
                           ("gc.autoPackLimit", "bogus"), ("core.multiPackIndex", "false"), ("core.multiPackIndex", "bogus")):
            for k, v in (("gc.autoPackLimit", "2"), ("core.multiPackIndex", "true"), (key, value)): self.git(self.repo, "config", k, v)
            self.tick(); self.assertFalse((pdir / "multi-pack-index").exists(), f"{key}={value}")
        self.git(self.repo, "config", "gc.autoPackLimit", "2"); self.git(self.repo, "config", "core.multiPackIndex", "true")
        with only_passes(self.root, "git housekeeping"), redirect_stdout(io.StringIO()): self.assertEqual(watch.main(["--dry-run"]), 0)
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
        self.git(self.repo, "config", "gc.autoPackLimit", "2"); self.make_packs(self.repo, 3); self.make_busy(self.repo); self.tick()
        common, pdir = orch.git_dirs(self.repo)[0], self.pack_dir()
        midx = pdir / "multi-pack-index"; before = (midx.lstat().st_ino, midx.read_bytes())
        self.make_packs(self.repo, 4, prefix="more")
        with patch.object(gitcall, "tool_run", side_effect=AssertionError("unexpected git")):
            self.assertFalse(pack_index.bootstrap(self.repo, common))
        self.assertEqual((midx.lstat().st_ino, midx.read_bytes()), before); self.git(self.repo, "fsck", "--full")
        for setup, check in (
            (lambda: os.symlink(self.root / "missing", midx), lambda: midx.is_symlink()),
            (lambda: (pdir / "multi-pack-index.lock").write_bytes(b"lk"), lambda: (pdir / "multi-pack-index.lock").read_bytes() == b"lk"),
            (lambda: (pdir / "multi-pack-index.d").mkdir(), lambda: (pdir / "multi-pack-index.d").is_dir()),
            (lambda: (pdir / "multi-pack-index-deadbeef.bitmap").write_bytes(b"bm"), lambda: (pdir / "multi-pack-index-deadbeef.bitmap").read_bytes() == b"bm"),
        ):
            self.clear_entries(*pdir.glob("multi-pack-index*")); setup()
            with patch.object(gitcall, "tool_run", side_effect=AssertionError("unexpected git")): self.assertFalse(pack_index.bootstrap(self.repo, common))
            self.assertTrue(check())

    def test_busy_lock_and_concurrent_changes_skip_without_clobbering(self):
        self.git(self.repo, "config", "gc.autoPackLimit", "2"); self.make_packs(self.repo, 3)
        common, pdir, parked = orch.git_dirs(self.repo)[0], self.pack_dir(), self.root / "parked-pack"
        with gitcall.repository_lock(self.repo, exclusive=True): self.assertFalse(pack_index.bootstrap(self.repo, common))
        tree = self.worktree(); alt = self.repository(self.root / "replacement")
        real_tool, real_link, real_lstat, one = gitcall.tool_run, os.link, os.lstat, next(pdir.glob("*.pack"))
        one_idx, orig_gitfile = one.with_suffix(".idx"), (tree / ".git").read_text()
        actions = {
            "competing-midx": lambda: (pdir / "multi-pack-index").write_bytes(b"competitor"),
            "competing-lock": lambda: (pdir / "multi-pack-index.lock").write_bytes(b"writer"),
            "mutated-pack": lambda: os.chmod(one, one.lstat().st_mode ^ 0o200), "link-race": lambda: None,
            "pack-replaced": lambda: (pdir.rename(parked), shutil.copytree(parked, pdir)),
            "scan-lock": lambda: (pdir / "multi-pack-index.lock").write_bytes(b"writer"),
            "scan-chain": lambda: (pdir / "multi-pack-index.d").mkdir(),
            "scan-keep": lambda: one.with_suffix(".keep").write_bytes(b"k"),
            "scan-alternates": lambda: (common / "objects/info/alternates").write_text(f"{self.root}\n"),
            "scan-pointer": lambda: (tree / ".git").write_text(f"gitdir: {alt / '.git'}\n"),
            "layout-chmod-pack": lambda: one.chmod(0), "layout-chmod-idx": lambda: one_idx.chmod(0),
        }
        for kind, action in actions.items():
            self.clear_entries(*pdir.glob("multi-pack-index*"), *pdir.glob("*.keep"), common / "objects/info/alternates", parked)
            fired, verified, target_repo = [], [], (tree if kind == "scan-pointer" else self.repo)
            def intercept(cmd, *a, _k=kind, _act=action, **kw):
                if _k == "pack-replaced" and verified and not fired and "--git-path" in cmd: fired.append(True); _act()
                res = real_tool(cmd, *a, **kw)
                if "multi-pack-index" in cmd and "write" in cmd and not fired:
                    self.assertNotEqual(kw["env"]["GIT_OBJECT_DIRECTORY"], str(common / "objects"))
                    if _k in ("competing-midx", "competing-lock", "mutated-pack", "link-race"): fired.append(True); _act()
                if "multi-pack-index" in cmd and "verify" in cmd and res[0] == 0: verified.append(True)
                return res
            def intercept_lstat(path, *a, _k=kind, _act=action, **kw):
                if verified and not fired and kw.get("dir_fd") is not None and (
                        (_k.startswith("scan-") and os.fsdecode(path).startswith("pack-"))
                        or (_k.startswith("layout-") and path == "alternates")): fired.append(True); _act()
                return real_lstat(path, *a, **kw)
            def race_link(*a, **kw): (pdir / "multi-pack-index").write_bytes(b"raced"); return real_link(*a, **kw)
            try:
                with patch.object(gitcall, "tool_run", side_effect=intercept), patch.object(os, "lstat", side_effect=intercept_lstat), \
                        patch.object(pack_index.os, "link", side_effect=race_link if kind == "link-race" else real_link):
                    self.assertFalse(pack_index.bootstrap(target_repo, common), kind)
            finally: one.chmod(0o444); one_idx.chmod(0o444); (tree / ".git").write_text(orig_gitfile)
            self.assertTrue(fired, kind)
            if kind in ("competing-midx", "link-race"):
                self.assertEqual((pdir / "multi-pack-index").read_bytes(), b"raced" if kind == "link-race" else b"competitor")
            else:
                self.assertFalse(any((d / "multi-pack-index").exists() for d in (pdir, parked)), kind)
                if kind == "competing-lock": self.assertEqual((pdir / "multi-pack-index.lock").read_bytes(), b"writer")
                if kind == "scan-lock": self.assertEqual((pdir / "multi-pack-index.lock").read_bytes(), b"writer")
        self.clear_entries(*pdir.glob("multi-pack-index*"), *pdir.glob("*.keep"), common / "objects/info/alternates", parked)
        self.git(alt, "config", "gc.autoPackLimit", "2"); self.make_packs(alt, 3); self.make_busy(self.repo)
        real_lock, swapped, published = gitcall.repository_lock, False, False
        @contextmanager
        def swap_lock(work, *, exclusive=False, blocking=True):
            nonlocal swapped, published
            with real_lock(work, exclusive=exclusive, blocking=blocking) as held:
                if work != self.repo or exclusive or blocking or swapped: yield held; return
                common.rename(self.root / "old-git"); (alt / ".git").rename(common); swapped = True
                with real_lock(self.repo, exclusive=True): yield held; published = (pdir / "multi-pack-index").exists()
        with patch.object(gitcall, "repository_lock", side_effect=swap_lock): self.tick()
        self.assertTrue(swapped and not published)

    def test_failed_or_timed_out_git_reaches_next_project_and_idle_gc(self):
        other = self.repository(config.CODE / "widgets")
        for repo in (self.repo, other): self.git(repo, "config", "gc.autoPackLimit", "2"); self.make_packs(repo, 3)
        self.make_busy(other, name="busy-widgets"); real_tool = gitcall.tool_run
        def fail_acme(cmd, *a, **kw):
            return (None, "", "timeout") if str(self.repo) in cmd and "multi-pack-index" in cmd else real_tool(cmd, *a, **kw)
        with patch.object(gitcall, "tool_run", side_effect=fail_acme): self.tick()
        self.assertTrue(self.mark(self.repo).exists() and not self.mark(other).exists()
                        and (self.pack_dir(other) / "multi-pack-index").is_file())
        self.git(other, "multi-pack-index", "verify")

def load_tests(_loader, _tests, _pattern):
    return unittest.TestSuite(DeliveryPackLookup(n) for n in DeliveryPackLookup.__dict__ if n.startswith("test_"))

if __name__ == "__main__": unittest.main()
