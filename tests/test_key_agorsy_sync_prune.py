import concurrent.futures, fcntl, os, pathlib, runpy, stat, subprocess, threading, unittest.mock
import test_key_agorsy_site as site


class SyncPrune(unittest.TestCase):
    git, commit = site.AgorsySync.git, site.AgorsySync.commit

    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o022))
        site.AgorsySync.setUp(self)
        self.releases, self.mirror = pathlib.Path(f"{self.web}.releases"), self.web / "agentkit.git"

    def publish(self):
        subprocess.run([site.SYNC, self.work, self.web], env=self.env, check=True, timeout=30)
        for p in (cur := self.web.readlink(), *cur.rglob("*")):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o755 if p.is_dir() else 0o644, p)
        return cur

    def test_keep_two_previous_and_prune_even_on_reuse(self):
        history = []
        for i in range(5):
            self.commit({"other": str(i)})
            history.append(self.publish())
        self.assertEqual(len(set(history)), 5)
        self.assertEqual(set(self.releases.glob("rel-*")), set(history[-3:]))
        (link := self.releases / "rel-link").symlink_to(self.work)
        (self.releases / "keep").touch()
        (old := self.releases / "rel-stale").mkdir()
        os.utime(old, (1, 1))
        (self.releases / "rel-.sync-pack-aborted").mkdir(0o700)
        self.assertEqual(self.publish(), history[-1])
        self.assertEqual(set(self.releases.iterdir()), {*history[-3:], link, self.releases / "keep", self.releases / ".sync.lock"})
        self.assertEqual(link.readlink(), self.work)

    def test_repack_and_zero_padded_date(self):
        data = f"commit refs/heads/main\ncommitter Acme <acme@example.com> 0123456789 +0000\ndata 1\nx\nfrom {self.main}\n\n"
        subprocess.run(["git", "-C", self.work, "fast-import", "--quiet", "--date-format=raw-permissive"],
                       input=data.encode(), env=self.env, check=True)
        self.assertEqual(cur := self.publish(), self.publish())
        self.git(f"--git-dir={self.mirror}", "repack", "-ad")
        self.git(f"--git-dir={self.mirror}", "update-server-info")
        self.assertEqual(self.publish(), cur)
        for p in (self.mirror / "objects/pack").glob("pack-*"):
            p.rename(p.with_name("archive-" + p.name[5:]))
        self.git(f"--git-dir={self.mirror}", "update-server-info")
        self.assertNotEqual(cur, new := self.publish())
        self.git(f"--git-dir={self.mirror}", "repack", "-ad")
        self.git("clone", "--bare", "--local", self.mirror, backup := self.tmp / "backup.git")
        self.assertEqual(self.publish(), new)
        self.assertEqual(stat.S_IMODE(next(backup.rglob("*.pack")).stat().st_mode), 0o444)
        next((self.mirror / "objects/pack").glob("*.idx")).unlink()
        self.assertNotEqual(self.publish(), new)

    def test_damage_rebuilds(self):
        tree = self.git("-C", self.work, "rev-parse", "live^{tree}")
        cur = self.publish()
        for path, damage in [
            ("get.sh", pathlib.Path.unlink), ("get.sh", lambda p: p.write_bytes(b"x" * p.stat().st_size)),
            ("agentkit.git/info/refs", lambda p: p.write_bytes(b"stale")),
            ("agentkit.git/objects/info/packs", lambda p: p.write_bytes(b"P gone.pack\n\n")),
            (f"agentkit.git/objects/{tree[:2]}/{tree[2:]}", pathlib.Path.unlink),
            ("agentkit.git/shallow", pathlib.Path.touch), ("agentkit.git/objects/info/alternates", pathlib.Path.touch),
            ("agentkit.git/HEAD", lambda p: p.write_bytes(b"ref: refs/heads/main\xc2\xa0\n")),
            ("agentkit.git/HEAD", lambda p: p.write_bytes(b"ref: refs/heads/main\xff\n")),
            ("agentkit.git/HEAD", lambda p: p.write_bytes(b"ref:  refs/heads/main\n")),
            ("", lambda p: p.chmod(0o700)), ("index.html", lambda p: p.chmod(0o600)),
            ("agentkit.git/refs/tags", lambda p: p.chmod(0)),
            ("agentkit.git/info/refs", lambda p: (p.unlink(), os.mkfifo(p))),
            ("agentkit.git/objects/pack/\udcff.pack", pathlib.Path.touch),
        ]:
            with self.subTest(path=path, damage=damage):
                damage(cur / path)
                self.assertNotEqual(cur, new := self.publish())
                cur = new
        (old := self.releases / "rel-old-0").mkdir()
        self.web.unlink()
        self.web.symlink_to(old / ".." / cur.name)
        self.assertNotEqual(cur, self.publish())

    def test_replace_and_invalid_source(self):
        (bad := self.work / "host:repo").mkdir()
        for i in range(3):
            (self.releases / f"rel-{i}").mkdir(parents=True)
        self.assertNotEqual(site.AgorsySync.sync(self, bad, self.web).returncode, 0)
        self.assertCountEqual(os.listdir(self.releases), ["rel-0", "rel-1", "rel-2"])
        self.git("-C", self.work, "replace", self.live, self.main)
        cur = self.publish()
        self.assertEqual((cur / "get.sh").read_text(), "live get.sh\n")
        self.assertEqual(self.git(f"--git-dir={self.mirror}", "show", "live:get.sh"), "live get.sh")

    def test_publishers_refresh_under_lock_and_tolerate_prune_failure(self):
        barrier = threading.Barrier(2, action=lambda: self.commit({"get.sh": "new"}), timeout=30)
        flock, scandir = fcntl.flock, os.scandir
        def lock(fd, flags):
            barrier.wait()
            flock(fd, flags)
        def scan(path):
            if path == self.releases:
                with (path / ".sync.lock").open() as f, self.assertRaises(BlockingIOError):
                    flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                raise OSError("prune failed")
            return scandir(path)
        with unittest.mock.patch.dict(os.environ, self.env), concurrent.futures.ThreadPoolExecutor(2) as pool:
            main = runpy.run_path(str(site.SYNC))["main"]
            with unittest.mock.patch("fcntl.flock", lock), unittest.mock.patch("os.scandir", scan):
                list(pool.map(lambda _: main(self.work, self.web), range(2)))
        self.assertEqual(list(self.releases.glob("rel-*")), [self.web.readlink()])
        self.assertEqual((self.web / "get.sh").read_text(), "new")


if __name__ == "__main__":
    unittest.main()
