import hashlib, os, signal, subprocess, sys, unicodedata, unittest
from unittest import mock
import test_stage_login_keychain as kc

class Reserve(unittest.TestCase):
    setUp = kc.StageLoginKeychain.setUp
    security = kc.StageLoginKeychain.security
    keychain = kc.StageLoginKeychain.keychain

    def test_lock_root(self):
        name = f"agentkit-kc-locks-{os.geteuid()}"
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(self.g["_kc_lock_dir_path"](), f"/tmp/{name}")
        def confstr(key, buf, size):
            self.assertEqual(key, 65537)
            buf.value = os.fsencode(self.root)
            return len(buf.value) + 1
        with mock.patch.object(sys, "platform", "darwin"), mock.patch("ctypes.CDLL") as lib:
            lib.return_value.confstr = confstr
            root = self.root / name
            self.assertEqual(self.g["_kc_lock_root"](), str(root))
            root.chmod(0o755)
            self.assertRaises(OSError, self.g["_kc_lock_root"])
            self.assertEqual(kc.mode(root), 0o755)

    def test_linked_lock_never_changes_a_destination(self):
        self.g["_kc_lock_dir_path"] = lambda: str(self.root / "locks")
        self.g["_kc_lock_root"]()
        self.home.mkdir()
        for dst, lock, cfg in ((self.cfg, self.root / "new", self.cfg), (self.lock, self.home, self.root / "new/cfg")):
            dst.write_bytes(b"{}")
            dst.chmod(0o400)
            os.link(dst, path := self.g["_kc_lock_path"]("live"))
            self.assertRaises(OSError, self.g["_kc_lock_open"], "live")
            self.assertEqual((self.keychain(lock, cfg), (self.root / "new").exists(), dst.read_bytes(), kc.mode(dst)),
                             (1, False, b"{}", 0o400))
            os.unlink(path)

    def test_only_undo_our_write(self):
        self.kc.update({("stage", "me"): (self.root / "a.json").read_bytes(), ("live", "me"): b"other"})
        read = self.g["_kc_read"]   # both live reads saw absence before the other writer won
        with mock.patch.dict(self.g, _kc_read=lambda svc, *a: read(svc, *a) if svc == "stage" else (False, None, None)):
            self.assertEqual((self.keychain(), self.kc["live", "me"]), (1, b"other"))
        with mock.patch("os.replace", side_effect=OSError):
            self.assertEqual((self.keychain(), self.kc["live", "me"]), (1, b"other"))
        self.assertEqual(self.log.count(("add-generic-password", True)), 3)   # duplicate, update, restore

    def test_signal_and_failed_probe_clean_up(self):
        cmd = ["", "kc-exec-locked", "s", "live", "--", "unused"]
        old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGHUP})
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, old)
        handler = signal.getsignal(signal.SIGTERM)
        with mock.patch("tempfile.tempdir", str(self.root)), mock.patch("os.execvp", side_effect=AssertionError):
            with mock.patch("os.set_inheritable", side_effect=lambda *a: os.kill(os.getpid(), signal.SIGTERM)):
                self.assertEqual(self.g["main"](cmd), 143)
            self.fault["find-generic-password"] = (36, "", False)
            self.assertEqual(self.g["main"](cmd), 1)
        self.assertEqual(list(self.root.glob("stage-login.*")), [])
        self.assertEqual(signal.pthread_sigmask(signal.SIG_BLOCK, []), old | {signal.SIGHUP})
        self.assertIs(signal.getsignal(signal.SIGTERM), handler)

    def test_exec_skips_locked_and_occupied_then_commit_and_delete_wait(self):
        exe = self.root / "security"
        exe.write_text("""#!/bin/sh
[ "$1" != -i ] || exec cat >live
[ "$1" != delete-generic-password ] || exec rm -f "$3"
[ ! -f denied ] || exit 36
[ -f "$3" ] || exit 44
echo '"acct"<blob>="me"'
echo 'password: "{"k":"v"}"' >&2
""")
        exe.chmod(0o700)
        self.enterContext(mock.patch.dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}", TMPDIR=str(self.root.parent)))
        a, b, c = ("s" + hashlib.sha256(unicodedata.normalize("NFC", str(self.root.resolve() / f"stage-login.{i}")).encode()).hexdigest()[:8]
                   for i in "abc")
        (self.root / b).touch()
        runner = """import fcntl, runpy, sys, tempfile
tempfile._name_sequence = iter('abc')
flock = fcntl.flock
def wait(fd, flags):
    try: flock(fd, flags | fcntl.LOCK_NB)
    except BlockingIOError:
        if flags & fcntl.LOCK_NB: raise
        print("waiting", flush=True)
        flock(fd, flags)
fcntl.flock = wait
sys.exit(runpy.run_path(sys.argv[1])['main'](sys.argv[1:]))"""
        cmd = [sys.executable, "-c", runner, kc.STAGE]
        with self.g["_kc_lock"](a):
            subprocess.run([*cmd, "kc-exec-locked", "s", "live", "--", "sh", "-c",
                            'test -r /dev/fd/$AGENTKIT_STAGE_LOCK_FD && touch "$AGENTKIT_STAGE_SVC"'],
                           cwd=self.root, env=dict(os.environ, TMPDIR=str(self.root)), umask=0o177, check=True, timeout=10)
        self.assertEqual(kc.mode(self.root / "stage-login.c"), 0o700)
        commit = ["commit-keychain", c, "live", "me", "home", "k", "b.json", "home/cfg", "acct"]
        delete = ["kc-delete", c, "me"]
        for svc, args in (("live", commit), (c, delete)):
            with self.g["_kc_lock"](svc):
                p = subprocess.Popen(cmd + args, stdout=subprocess.PIPE, cwd=self.root)
                self.assertEqual(p.stdout.readline(), b"waiting\n")
            with p: self.assertEqual(p.wait(10), 0)
        self.assertFalse((self.root / c).exists())
        (self.root / "denied").touch()
        self.assertEqual(subprocess.run([sys.executable, kc.STAGE, *delete], cwd=self.root, timeout=10).returncode, 1)

if __name__ == "__main__":
    unittest.main()
