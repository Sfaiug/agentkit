"""Multi-pack-index bootstrap skips cruft (.mtimes) packs while indexing ordinary packs."""

from contextlib import nullcontext
import hashlib, os, shutil, struct, subprocess, unittest
from unittest.mock import patch
import test_delivery_pack_lookup as dpl
from agentkit import gitcall, orch, pack_index


class DeliveryPackCruft(dpl.DeliveryPackLookup):
    def make_cruft(self, repo=None, text="unreachable cruft\n"):
        target = repo or self.repo
        blob = self.git(target, "hash-object", "-w", "--stdin", input=text)
        done = subprocess.run(["git", "-C", str(target), "repack", "-d", "--cruft", "-q"],
                              capture_output=True, text=True)
        if done.returncode != 0:
            if "cruft" in done.stderr.lower() and os.environ.get("AGENTKIT_ACCEPTANCE_REQUIRED") != "1":
                self.skipTest(f"git lacks repack --cruft: {done.stderr.strip()}")
            self.fail(done.stderr)
        mtimes = sorted(self.pack_dir(target).glob("*.mtimes"))
        self.assertEqual(len(mtimes), 1, mtimes)
        return blob, mtimes[0]

    def all_pack_bytes(self, repo=None):
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(self.pack_dir(repo).iterdir()) if not p.name.startswith("multi-pack-index")}

    def midx_packs(self, midx):
        raw = midx.read_bytes()
        magic, ver, _hash_ver, nchunks, _nbases, npacks = struct.unpack_from(">4sBBBBI", raw, 0)
        self.assertEqual((magic, ver), (b"MIDX", 1))
        chunks = [struct.unpack_from(">4sQ", raw, 12 + 12 * i) for i in range(nchunks + 1)]
        for (cid, start), (_, end) in zip(chunks, chunks[1:]):
            if cid == b"PNAM":
                names = [n.decode("ascii") for n in raw[start:end].split(b"\0") if n]
                self.assertEqual(len(names), npacks)
                return names
        self.fail("MIDX missing PNAM chunk")

    def test_busy_project_with_cruft_pack_indexes_only_ordinary_packs(self):
        tree = self.worktree()
        for target, path, text in ((self.repo, "main.txt", "m1\n"), (tree, "feat.txt", "f1\n")):
            (target / path).write_text(text)
            self.git(target, "add", path); self.git(target, "commit", "-qm", path)
        main_blob = self.git(self.repo, "rev-parse", "main:main.txt")
        feat_blob = self.git(tree, "rev-parse", "ak/fix-api:feat.txt")
        cruft_blob, mtimes = self.make_cruft(self.repo, "unreachable cruft payload\n")
        self.make_packs(self.repo, 50)  # 1 packed + 50 = 51 ordinary (> default 50) + 1 cruft
        common, pdir, cruft_stem = orch.git_dirs(self.repo)[0], self.pack_dir(), mtimes.stem
        ordinary = sorted({p.stem for p in pdir.glob("*.pack")} - {cruft_stem})
        self.assertEqual(len(ordinary), 51)
        self.make_busy(self.repo, tree)
        mstat = lambda: (mtimes.lstat().st_ino, mtimes.lstat().st_size, mtimes.lstat().st_mtime_ns)
        state = lambda: (self.all_pack_bytes(), mstat(), self.git(self.repo, "rev-parse", "main"),
                         self.git(tree, "rev-parse", "ak/fix-api"),
                         self.git(tree, "merge-base", "main", "ak/fix-api"),
                         self.git(tree, "rev-list", "--all", "--objects"),
                         self.git(self.repo, "cat-file", "-p", main_blob),
                         self.git(tree, "cat-file", "-p", feat_blob),
                         self.git(self.repo, "cat-file", "-p", cruft_blob),
                         self.git(tree, "cat-file", "-p", cruft_blob))
        before = state(); self.tick()
        midx = pdir / "multi-pack-index"
        self.assertTrue(midx.is_file() and not midx.is_symlink() and not self.mark().exists())
        self.assertEqual(list(common.glob(".ak-midx-*")), [])
        self.assertEqual(self.midx_packs(midx), [f"{s}.idx" for s in ordinary])
        self.assertNotIn(cruft_stem.encode(), midx.read_bytes())
        for target in (self.repo, tree): self.git(target, "multi-pack-index", "verify")
        self.git(self.repo, "fsck", "--full")
        self.assertEqual((state(), before[6:]), (before, ("m1", "f1", "unreachable cruft payload", "unreachable cruft payload")))
        with patch.object(gitcall, "tool_run", side_effect=AssertionError("unexpected git")):
            self.assertFalse(pack_index.bootstrap(self.repo, common))
        self.processes.clear(); self.tick()
        self.assertTrue(self.mark().exists())

    def test_threshold_counts_only_ordinary_pairs_not_cruft(self):
        self.git(self.repo, "config", "gc.autoPackLimit", "3")
        _blob, mtimes = self.make_cruft(self.repo)
        mtimes.with_suffix(".rev").unlink(missing_ok=True)  # also cover cruft pack without .rev
        self.make_packs(self.repo, 2)  # 3 ordinary + 1 cruft: at threshold, not above
        common, pdir, cruft_stem = orch.git_dirs(self.repo)[0], self.pack_dir(), mtimes.stem
        self.make_busy(self.repo); self.tick()
        self.assertFalse((pdir / "multi-pack-index").exists())
        # Adding one ordinary pack crosses the limit and indexes only the 4 ordinary stems.
        self.make_packs(self.repo, 1, prefix="tip"); self.tick()
        midx = pdir / "multi-pack-index"
        self.assertTrue(midx.is_file())
        ordinary = sorted({p.stem for p in pdir.glob("*.pack")} - {cruft_stem})
        self.assertEqual(self.midx_packs(midx), [f"{s}.idx" for s in ordinary])
        self.git(self.repo, "multi-pack-index", "verify")
        # A store with only a cruft pack (zero ordinary pairs) skips before running Git.
        midx.unlink()
        for p in list(pdir.iterdir()):
            if p.stem != cruft_stem: p.unlink()
        with patch.object(gitcall, "tool_run", side_effect=AssertionError("unexpected git")):
            self.assertFalse(pack_index.bootstrap(self.repo, common))

    def test_orphan_and_symlinked_mtimes_skip(self):
        self.git(self.repo, "config", "gc.autoPackLimit", "2")
        _blob, mtimes = self.make_cruft(self.repo)
        self.make_packs(self.repo, 3)  # 4 ordinary + 1 cruft (> limit 2)
        common, pdir, cruft_stem = orch.git_dirs(self.repo)[0], self.pack_dir(), mtimes.stem
        orphan_stem = "pack-0123456789abcdef0123456789abcdef01234567"
        for extra in ((pdir / f"{orphan_stem}.mtimes",),
                      (pdir / f"{orphan_stem}.mtimes", pdir / f"{orphan_stem}.pack"),
                      (pdir / f"{orphan_stem}.mtimes", pdir / f"{orphan_stem}.idx"),
                      (pdir / "stray.mtimes",)):
            for path in extra: path.write_bytes(b"x")
            with patch.object(gitcall, "tool_run", side_effect=AssertionError("unexpected git")):
                self.assertFalse(pack_index.bootstrap(self.repo, common), extra[0].name)
            self.clear_entries(*extra)
        moved = self.root / mtimes.name
        shutil.move(str(mtimes), str(moved)); os.symlink(moved, mtimes)
        try:
            with patch.object(gitcall, "tool_run", side_effect=AssertionError("unexpected git")):
                self.assertFalse(pack_index.bootstrap(self.repo, common))
        finally:
            mtimes.unlink(); shutil.move(str(moved), str(mtimes))
        self.assertTrue(pack_index.bootstrap(self.repo, common))
        self.assertNotIn(f"{cruft_stem}.idx", self.midx_packs(pdir / "multi-pack-index"))
        self.git(self.repo, "multi-pack-index", "verify")

    def test_mtimes_replacement_or_mutation_during_staging_skips(self):
        self.git(self.repo, "config", "gc.autoPackLimit", "2")
        _blob, mtimes = self.make_cruft(self.repo)
        self.make_packs(self.repo, 3)  # 4 ordinary + 1 cruft (> limit 2)
        common, pdir, cruft_stem = orch.git_dirs(self.repo)[0], self.pack_dir(), mtimes.stem
        ordinary_pack = next(p for p in sorted(pdir.glob("*.pack")) if p.stem != cruft_stem)
        real_tool, orig_bytes, orig_mode = gitcall.tool_run, mtimes.read_bytes(), mtimes.lstat().st_mode

        def replace_mtimes():
            old = mtimes.lstat()
            tmp = common / "swap.mtimes"
            tmp.write_bytes(orig_bytes)
            os.chmod(tmp, orig_mode)
            os.utime(tmp, ns=(old.st_atime_ns, old.st_mtime_ns))
            os.replace(tmp, mtimes)

        cases = (
            ("replace-mtimes", replace_mtimes, False),
            ("replace-mtimes-same-dir-time", replace_mtimes, True),
            ("chmod-mtimes", lambda: os.chmod(mtimes, mtimes.lstat().st_mode ^ 0o200), False),
            ("new-mtimes-on-ordinary", lambda: ordinary_pack.with_suffix(".mtimes").write_bytes(orig_bytes), False),
        )
        for kind, action, mask_dir_time in cases:
            fired = []
            def intercept(cmd, *a, _act=action, **kw):
                res = real_tool(cmd, *a, **kw)
                if "multi-pack-index" in cmd and "write" in cmd and not fired:
                    fired.append(True); _act()
                return res
            dir_patch = patch.object(pack_index, "_same_dir_time", return_value=True) if mask_dir_time else nullcontext()
            try:
                with patch.object(gitcall, "tool_run", side_effect=intercept), dir_patch:
                    self.assertFalse(pack_index.bootstrap(self.repo, common), kind)
            finally:
                os.chmod(mtimes, orig_mode)
                self.clear_entries(common / "swap.mtimes", ordinary_pack.with_suffix(".mtimes"), pdir / "multi-pack-index")
            self.assertTrue(fired, kind)
            self.assertFalse((pdir / "multi-pack-index").exists(), kind)
        self.assertTrue(pack_index.bootstrap(self.repo, common))
        self.git(self.repo, "multi-pack-index", "verify")


def load_tests(_loader, _tests, _pattern):
    return unittest.TestSuite(DeliveryPackCruft(n) for n in DeliveryPackCruft.__dict__ if n.startswith("test_"))


if __name__ == "__main__": unittest.main()
