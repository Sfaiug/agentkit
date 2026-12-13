"""site/sync.sh publishes agorsy.com: `live`'s committed files and a dumb-HTTP `agentkit.git` of
`main` and `live`, flipped in by one rename, or nothing when the source or web root is unsafe."""
import http.server, os, pathlib, shutil, stat, subprocess, tempfile, threading, unittest

SYNC = pathlib.Path(__file__).resolve().parents[1] / "site" / "sync.sh"
SERVED = {"site/index.html": "index.html", "get.sh": "get.sh", "install.ps1": "install.ps1", "tools/join.sh": "join.sh"}


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_): pass


class AgorsySync(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.tmp, self.work, self.web = (pathlib.Path(tmp.name) / p for p in ("", "work", "www/agorsy"))
        # explicit: a bare source is read only because sync.sh says safe.bareRepository=all.
        (self.tmp / ".gitconfig").write_text("[user]\nname = acme\nemail = acme@example.com\n[safe]\nbareRepository = explicit\n")
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, "HOME": str(self.tmp), "XDG_CONFIG_HOME": str(self.tmp), "no_proxy": "*"}
        self.web.parent.mkdir()
        self.git("init", "-q", "-b", "main", self.work)
        self.main = self.commit({p: f"main {p}\n" for p in SERVED})
        self.git("-C", self.work, "checkout", "-q", "-b", "live")
        self.live = self.commit({p: f"live {p}\n" for p in SERVED})

    def git(self, *args):
        return subprocess.run(["git", *map(str, args)], env=self.env, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files):
        for path, text in files.items():
            (self.work / path).parent.mkdir(parents=True, exist_ok=True)
            if text is None: shutil.rmtree(self.work / path) if (self.work / path).is_dir() else (self.work / path).unlink()
            else: (self.work / path).write_text(text)
        self.git("-C", self.work, "add", "-A", "--", *files); self.git("-C", self.work, "commit", "-qm", "c")
        return self.git("-C", self.work, "rev-parse", "HEAD")

    def sync(self, src, web, **env):
        return subprocess.run([SYNC, src, web], cwd=self.tmp, env={**self.env, **env}, capture_output=True, text=True, umask=0o077)

    def test_script_compiles_and_is_executable(self):
        self.assertIsNotNone(py311 := shutil.which("python3.11"), "python3.11 is required")
        subprocess.run([py311, "-c", "import py_compile, sys; py_compile.compile(sys.argv[1], cfile=sys.argv[2], doraise=True)", SYNC, self.tmp / "c"], check=True)
        self.assertTrue(os.access(SYNC, os.X_OK) and SYNC.read_text().startswith("#!/usr/bin/env python3\n"))

    def test_publishes_committed_live_and_a_cloneable_mirror(self):
        (self.work / "get.sh").write_text("uncommitted\n"); (self.work / "tools/windows-machine.ps1").write_text("untracked\n")
        self.assertEqual(self.sync(self.work, self.web).returncode, 0)
        first = pathlib.Path(os.readlink(self.web))
        self.assertEqual({p.name: p.read_text() for p in self.web.iterdir() if p.is_file()}, {n: f"live {p}\n" for p, n in SERVED.items()})
        self.assertEqual({(p.is_dir(), stat.S_IMODE(p.stat().st_mode)) for p in (first, *first.rglob("*"))}, {(True, 0o755), (False, 0o644)})
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *a: Quiet(*a, directory=str(self.web)))
        threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        self.git("clone", "-q", f"http://127.0.0.1:{srv.server_port}/agentkit.git", self.tmp / "clone")
        self.assertEqual(self.git("-C", self.tmp / "clone", "rev-parse", "HEAD", "origin/main", "origin/live").split(), [self.main, self.main, self.live])
        # A newer origin/live wins over the stale local live, and what it dropped leaves the site.
        self.git("-C", self.work, "update-ref", "refs/remotes/origin/live", self.commit({"install.ps1": None}))
        self.git("-C", self.work, "update-ref", "refs/heads/live", self.live)
        self.assertEqual(self.sync(self.work, self.web).returncode, 0)
        self.assertEqual(sorted(p.name for p in self.web.iterdir()), ["agentkit.git", "get.sh", "index.html", "join.sh"])
        self.assertTrue(first.is_dir() and first != pathlib.Path(os.readlink(self.web)))

    def test_bare_source_under_explicit_safe_bare_repository(self):
        # Relative, a name fetch would take for an option and an ssh host.
        self.git("clone", "-q", "--bare", self.work, self.tmp / "-acme:bare.git")
        done = self.sync("-acme:bare.git", self.web, GIT_CONFIG_PARAMETERS="'safe.bareRepository=explicit'")
        self.assertEqual((done.returncode, (self.web / "index.html").read_text()), (0, "live site/index.html\n"), done.stderr)

    def test_refusals_leave_the_published_root_untouched(self):
        self.assertEqual(self.sync(self.work, self.web).returncode, 0)
        releases = pathlib.Path(f"{self.web}.releases")
        published = lambda: (os.readlink(self.web), sorted(os.listdir(releases)))
        expected, origin = published(), self.work / ".git/refs/remotes/origin/live"
        self.git("clone", "-q", "--depth", "1", "--no-single-branch", f"file://{self.work}", self.tmp / "shallow")
        self.assertEqual(self.git("-C", self.tmp / "shallow", "rev-parse", "origin/main", "origin/live").split(), [self.main, self.live])
        for src in (self.tmp / "shallow", self.work / "missing/.."):
            self.assertNotEqual(self.sync(src, self.web).returncode, 0)
        # A broken origin/live refuses; neither the valid local live nor a tag named like it stands in.
        self.git("-C", self.work, "symbolic-ref", "refs/remotes/origin/live", "refs/remotes/origin/gone")
        self.git("-C", self.work, "tag", "refs/remotes/origin/live", self.live)
        self.assertNotEqual(self.sync(self.work, self.web).returncode, 0)
        for text in ("1" * 40, "broken"):  # a ref to a missing object, a malformed ref
            origin.unlink(); origin.write_text(text + "\n")
            self.assertNotEqual(self.sync(self.work, self.web).returncode, 0)
        origin.unlink()
        self.commit({"get.sh": None, "get.sh/x": "tree\n"})
        self.assertNotEqual(self.sync(self.work, self.web).returncode, 0)
        self.assertEqual(published(), expected)
        (plain := self.tmp / "plain").mkdir(); (plain / "keep").write_text("k")
        (elsewhere := self.tmp / "elsewhere").mkdir(); (self.tmp / "www/other.releases").symlink_to(elsewhere)
        self.git("-C", self.work, "reset", "-q", "--hard", self.live)
        for web in (plain, self.tmp / "www/other"):
            self.assertNotEqual(self.sync(self.work, web).returncode, 0)
        self.assertEqual(([p.name for p in plain.iterdir()], list(elsewhere.iterdir())), (["keep"], []))
        self.assertFalse((self.tmp / "plain.releases").exists() or (self.tmp / "www/other").exists())


if __name__ == "__main__":
    unittest.main()
