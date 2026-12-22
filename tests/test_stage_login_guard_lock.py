"""Fresh duplicate checks at the point a login becomes live."""

import concurrent.futures, fcntl, json, os, runpy, signal, subprocess, sys, threading, unittest
from pathlib import Path
from unittest import mock
import test_stage_login_guard_lock_base as base

MAIL = "owner@acme.test"
CLI = [sys.executable, "-I", str(base.STAGE)]

class FreshGuard(unittest.TestCase):
    def setUp(self):
        base.StageLoginGuardLockBase.setUp(self)
        self.adapter, self.cache = self.root / "adapter", self.root / "logins.json"
        self.src, self.dst = self.root / "src", self.root / "dst"
        self.src.write_text(json.dumps({"email": MAIL, "acct": {"emailAddress": MAIL}}))
        self.commit = ["commit", str(self.src), str(self.dst), "--json", "email"]
        self.configure(["a", "b"])
        os.environ.update(AGENTKIT_PROVIDER="acme", AGENTKIT_ACCOUNT="a", AGENTKIT_GUARD_CONFIG=str(self.cfg),
                          AGENTKIT_GUARD_ADAPTER=str(self.adapter), AGENTKIT_GUARD_STATE=str(self.root))
        self.script('live = root / acc / "auth"\nprint(live.read_text() if live.exists() else "{}")')

    def configure(self, accounts):
        self.cfg.write_text('[providers.acme]\nname = "Team"\naccounts = ' + json.dumps(accounts))

    def script(self, body):
        self.adapter.write_text(f"""#!{sys.executable}
import os, signal, sys
from pathlib import Path
root, env = Path(__file__).parent, os.environ
acc = env["AGENTKIT_ACCOUNT"]
with (root / "calls").open("a") as log: print(acc, file=log)
assert sys.argv[1:] == ["login-end"] and env["AGENTKIT_PROVIDER"] == "acme"
{body}
""")
        self.adapter.chmod(0o700)

    def test_five_commits(self):
        slots = list("abcde")
        self.configure(slots)
        procs = []
        for i, acc in enumerate(slots):
            live, profile = self.root / acc, self.root / f"{acc}.json"
            profile.write_text("{}")
            args = ["commit", self.src, live / "auth", "--json", "email"] if i % 2 == 0 else [
                "commit-pair", self.src, live / "auth", "email", self.src, profile, "acct"]
            procs.append(self.enterContext(subprocess.Popen(CLI + args, env=dict(os.environ, AGENTKIT_ACCOUNT=acc),
                                                            stderr=subprocess.PIPE, text=True)))
        errors = [p.communicate(timeout=30)[1] for p in procs]
        winner, = [i for i, p in enumerate(procs) if p.returncode == 0]
        label = ("I", "II", "III", "IV", "V")[winner]
        for i, p in enumerate(procs):
            live = self.root / slots[i]
            if i == winner:
                self.assertEqual((live / "auth").read_bytes(), self.src.read_bytes())
            else:
                self.assertEqual((p.returncode, live.exists()), (1, False))
                self.assertEqual(live.with_suffix(".json").read_text(), "{}")
                self.assertEqual(errors[i].strip(), f"stage_login: {MAIL} is already added as Team {label}")
        self.assertCountEqual((self.root / "calls").read_text().splitlines(), slots * 4)

    def test_config_read_after_lock(self):
        self.configure(["a"])
        waiting, flock = threading.Event(), fcntl.flock
        def enter(fd, op):
            waiting.set()
            flock(fd, op)
        with concurrent.futures.ThreadPoolExecutor(1) as pool, self.g["_kc_lock"](*self.g["_provider_guard"]()):
            with mock.patch.object(fcntl, "flock", enter):
                result = pool.submit(self.g["main"], ["", *self.commit])
                self.assertTrue(waiting.wait(5))
            self.configure(["a", "b"])
            (self.root / "b").mkdir()
            (self.root / "b/auth").write_bytes(self.src.read_bytes())
        self.assertEqual((result.result(), self.dst.exists()), (1, False))
        with mock.patch.dict(self.g, _kc_read=mock.Mock(side_effect=AssertionError)):
            self.assertEqual(self.g["commit_keychain"]("s", "t", "me", str(self.root), "email",
                                                       str(self.src), str(self.dst), "acct"), 1)
        self.assertFalse((self.root / ".stage-pair.lock").exists())

    def test_homes_and_standalone_checks(self):
        self.configure(["a", "default", "default"])
        homes = dict(LIVE_HOME="home", LIVE_DIR="dir", AGENTKIT_GUARD_X="x", AGENTKIT_LOGIN_HOMES="x", AGENTKIT_FORBID_EMAILS="x")
        os.environ.update(LIVE_HOME="stage", STAGE_DIR="stage", AGENTKIT_LOGIN_HOMES=json.dumps(homes),
                          AGENTKIT_GUARD_NAME=" New \n Team ", AGENTKIT_FORBID_EMAILS="other")
        self.script("""assert env["LIVE_HOME"] == "home" and env["LIVE_DIR"] == "dir" and "STAGE_DIR" not in env
assert not any(k.startswith("AGENTKIT_GUARD_") or k in ("AGENTKIT_LOGIN_HOMES", "AGENTKIT_FORBID_EMAILS") for k in env)
print('{"email":" OWNER@acme.test "}')""")
        self.assertEqual(self.g["_fresh_forbid"](), {MAIL: "New Team II"})
        self.assertEqual((self.root / "calls").read_text(), "\n")
        self.cfg.write_text("[providers.acme]")
        self.assertEqual(self.g["main"](["", "check-json", "test", str(self.src), "email"]), 1)
        self.cache.write_text(json.dumps({"acme": {"default": {"email": MAIL}}}))
        for invalid in ([], {"bad\0": 1}, {"ok": 1, "bad": "x\0"}):
            os.environ["AGENTKIT_LOGIN_HOMES"] = json.dumps(invalid)
            self.assertEqual(self.g["_fresh_forbid"](), {MAIL: "New Team"})
        self.assertEqual((self.root / "calls").read_text(), "\n\n")

    def test_cache_only_on_failure(self):
        self.cache.write_text(json.dumps({"acme": {"b": {"email": MAIL}}}))
        check = lambda: self.g["check"]("test", MAIL)
        for body, want in (('print(\'{"email":null}\')', 0), ('print(\'{"email":" "}\')', 1), ("sys.exit(1)", 1)):
            self.script(body)
            self.assertEqual(check(), want)
        with mock.patch("subprocess.Popen") as popen:
            popen.return_value.returncode = 0
            popen.return_value.communicate.return_value = None, None
            self.assertEqual(check(), 1)
        self.script("signal.pause()")
        with mock.patch.dict(self.g, PROBE_TIMEOUT=0), mock.patch("os.killpg", wraps=os.killpg) as kill:
            self.assertEqual(check(), 1)
            pid, sig = kill.call_args.args
            self.assertEqual(sig, signal.SIGKILL)
            self.assertRaises(ProcessLookupError, os.killpg, pid, 0)

    def test_signals(self):
        self.dst.write_text("old")
        lock_path = runpy.run_path(str(base.STAGE))["_kc_lock_path"](*self.g["_provider_guard"]())
        for sig in (signal.SIGTERM, signal.SIGINT):
            self.script(f'(root / "pid").write_text(str(os.getpid()))\nos.kill(os.getppid(), {int(sig)})\nsignal.pause()')
            p = subprocess.run(CLI + self.commit, timeout=10)
            self.assertEqual((p.returncode, self.dst.read_text()), (128 + sig, "old"))
            self.assertRaises(ProcessLookupError, os.killpg, int((self.root / "pid").read_text()), 0)
            with open(lock_path) as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_overlap_and_static_refusal(self):
        with mock.patch.dict(os.environ, AGENTKIT_FORBID_EMAILS=MAIL):
            self.assertEqual(self.g["main"](["", *self.commit]), 1)
            self.assertFalse(self.locks.exists() or (self.root / "calls").exists())
        self.script("sys.exit(1)")
        lock = Path(self.g["_kc_lock_path"](*self.g["_provider_guard"]()))
        self.g["_kc_lock_root"]()
        lock.write_bytes(b"keep")
        lock.chmod(0o600)
        self.cache.symlink_to(lock)
        read = mock.Mock(wraps=self.g["read_reg_mode"])
        with mock.patch.dict(self.g, read_reg_mode=read):
            with mock.patch.dict(os.environ, AGENTKIT_GUARD_CONFIG=str(lock)):
                self.assertEqual(self.g["_fresh_forbid"](), {})
            self.assertEqual(self.g["_fresh_forbid"](), {})
        read.assert_called_once_with(str(self.cfg))
        self.dst.symlink_to(self.root / "old")
        self.script('os.replace(root / "logins.json", root / "dst")\nprint("{}")')
        self.assertEqual(self.g["main"](["", *self.commit]), 1)
        self.assertTrue(self.dst.samefile(lock))
        self.assertEqual(lock.read_bytes(), b"keep")

if __name__ == "__main__":
    unittest.main()
