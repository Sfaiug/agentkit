"""Staged login email guard and commit helper for adapters/codex.sh and tools/stage_login.py."""

import base64, json, os, pty, stat, subprocess, sys, tempfile, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ADAPTER, STAGE = REPO / "adapters/codex.sh", REPO / "tools/stage_login.py"
FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, stat, sys
from pathlib import Path
home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
with open(os.environ["FAKE_LOG"], "a") as fh:
    fh.write(json.dumps({"home": os.environ.get("CODEX_HOME"),
                         "mode": stat.S_IMODE(home.stat().st_mode) if home.exists() else None}) + "\n")
if "login" in sys.argv[1:] and "FAKE_PAYLOAD" in os.environ:
    home.mkdir(parents=True, exist_ok=True)
    (home / "auth.json").write_text(os.environ["FAKE_PAYLOAD"])
'''

def auth_json(email):
    body = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).decode().rstrip("=")
    return json.dumps({"tokens": {"access_token": "tok", "id_token": f"eyJhbGciOiJub25lIn0.{body}.sig"}})

class CodexForbidEmail(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="codex-forbid-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home, self.log = self.root / "home", self.root / "calls.jsonl"
        self.home.mkdir(); (self.root / "bin").mkdir()
        (self.root / "bin/codex").write_text(FAKE_CODEX); (self.root / "bin/codex").chmod(0o755)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("AK_", "AGENTKIT_")) and k != "CODEX_HOME"}
        self.env.update(HOME=str(self.home), FAKE_LOG=str(self.log),
                        PATH=f"{self.root / 'bin'}:{os.path.dirname(sys.executable)}:{os.environ['PATH']}")

    def run_cmd(self, cmd, *, forbid=None, payload=None, account=None, umask=None, tty=False, preexec=None):
        env = dict(self.env)
        for k, v in (("AGENTKIT_FORBID_EMAILS", forbid), ("FAKE_PAYLOAD", payload), ("AGENTKIT_ACCOUNT", account)):
            if v is not None: env[k] = v
        pre = preexec or ((lambda: os.umask(umask)) if umask is not None else None)
        if not tty:
            return subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, preexec_fn=pre, timeout=30)
        p, s = pty.openpty()
        try: return subprocess.run(cmd, env=env, stdin=s, capture_output=True, text=True, preexec_fn=pre, timeout=30)
        finally: os.close(p); os.close(s)

    def stage(self, *args, **kw): return self.run_cmd([sys.executable, "-I", str(STAGE), *args], **kw)

    def login(self, *args, tty=True, **kw):
        self.log.unlink(missing_ok=True)
        proc = self.run_cmd(["bash", str(ADAPTER), "login", *args], tty=tty, **kw)
        return proc, [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_checks_and_strict_json(self):
        forbid = "Alice@Acme.Test\twork\nbob@acme.test\t\nfoo\u2028carol@acme.test\tsep"
        p = self.stage("check", "app", "alice@acme.test", forbid=forbid)
        self.assertEqual((p.returncode, p.stderr.strip()), (1, "app: alice@acme.test is already added as work"))
        p = self.stage("check", "app", "BOB@ACME.TEST", forbid=forbid)
        self.assertEqual((p.returncode, p.stderr.strip()), (1, "app: BOB@ACME.TEST is already added on another subscription"))
        self.assertEqual((self.stage("check", "app", "carol@acme.test", forbid=forbid).returncode,
                          self.stage("check", "app", " ", forbid="").returncode), (0, 1))
        f, ok = self.root / "doc.json", auth_json("ok@acme.test")
        h, b, s = json.loads(ok)["tokens"]["id_token"].split(".")
        bad_b64 = json.dumps({"tokens": {"id_token": f"{h}.{b[:4]}!!!!{b[4:]}.{s}"}})
        for bad in (ok + "{}", ok[:-1] + ',"x":NaN}', ok[:-1] + ',"x":1e500}', bad_b64):
            f.write_text(bad)
            self.assertEqual(self.stage("check-jwt", "app", str(f), "tokens.id_token", "email", forbid=forbid).returncode, 1)
        f.write_text('{"u":{"e":"Alice@Acme.Test"}}')
        self.assertEqual(self.stage("check-json", "app", str(f), "u.e", forbid=forbid).returncode, 1)
        f.write_text('[{"m":"none"},{"m":"bob@acme.test"}]')
        self.assertEqual(self.stage("check-entry", "app", str(f), "m", forbid=forbid).returncode, 1)
        f.write_text('{"k":{"m":"ok@acme.test"}}')
        self.assertEqual(self.stage("check-entry", "app", str(f), "m", forbid=forbid).returncode, 0)

    def test_guarded_and_unguarded_codex_login(self):
        forbid, auth = "Owner@Acme.Test\tmain", self.home / ".codex/auth.json"
        auth.parent.mkdir(parents=True); auth.write_text(auth_json("owner@acme.test"))
        p, calls = self.login(forbid=forbid, tty=False)
        self.assertEqual((p.returncode, calls, p.stdout), (1, [], ""))
        self.assertIn("codex: owner@acme.test is already added as main", p.stderr)
        auth.write_text(auth_json("fresh@acme.test"))
        self.assertEqual(self.login(forbid=forbid, tty=False)[0].stdout, "codex: already logged in\n")
        auth.unlink(); target = self.root / "real-auth.json"; auth.symlink_to(target)
        p, calls = self.login(forbid=forbid, payload=auth_json("OWNER@ACME.TEST"))
        self.assertEqual((p.returncode, target.exists(), auth.is_symlink(), calls[0]["mode"]), (1, False, True, 0o700))
        self.assertFalse(Path(calls[0]["home"]).exists())
        self.assertEqual((self.login(forbid=forbid, payload=auth_json("new@acme.test") + "{}", umask=0o200)[0].returncode,
                          target.exists()), (1, False))
        p, _ = self.login(forbid=forbid, payload=auth_json("new@acme.test"), umask=0o200)
        self.assertEqual((p.returncode, target.read_text(), stat.S_IMODE(target.stat().st_mode)),
                         (0, auth_json("new@acme.test"), 0o600))
        p, _ = self.login(forbid=forbid, payload=auth_json("acct@acme.test"), account="two")
        self.assertEqual((p.returncode, (self.home / ".codex-two/auth.json").read_text()), (0, auth_json("acct@acme.test")))
        auth.unlink()
        p, calls = self.login(forbid="", payload='{"tokens":{"access_token":"plain"}}')
        self.assertEqual((p.returncode, calls[0]["home"], auth.read_text()), (0, None, '{"tokens":{"access_token":"plain"}}'))

    def test_commit_paths_and_symlinks(self):
        src = self.root / "src.json"; src.write_text('{"ok":true}')
        nested = self.root / "u/a/b/auth.json"
        p = self.stage("commit", str(src), str(nested), umask=0o200)
        self.assertEqual((p.returncode, stat.S_IMODE(nested.stat().st_mode), stat.S_IMODE(nested.parent.stat().st_mode)), (0, 0o600, 0o700))
        loop, saved, un = self.root / "loop", self.root / "saved", self.root / "unsearchable"
        loop.symlink_to(loop); saved.write_text("keep"); un.mkdir(mode=0o000)
        self.addCleanup(lambda: un.chmod(0o700))
        for bad in (str(loop), f"{self.root}/missing/../saved", f"{un}/../saved", "", f"{self.root}/d/", f"{self.root}/.", f"{self.root}/.."):
            self.assertEqual(self.stage("commit", str(src), bad).returncode, 1, bad)
        self.assertEqual(self.stage("commit", os.devnull, str(saved)).returncode, 1)   # a device is no staged login
        self.assertEqual(saved.read_text(), "keep")
        real = self.root / "chain-real"; real.write_text("old"); prev = real
        for i in range(41):
            nxt = self.root / f"l{i}"; nxt.symlink_to(prev.name); prev = nxt
        # Linux follows 40 links a lookup, but a rename elsewhere can restart one without resetting that count:
        # only a chain well under half of it is always followed, and one over it never is.
        self.assertEqual((self.stage("commit", str(src), str(self.root / "l9")).returncode, real.read_text()), (0, '{"ok":true}'))
        self.assertEqual(self.stage("commit", str(src), str(prev)).returncode, 1)
        gone = self.root / "gone"; gone.mkdir()
        self.assertEqual(self.stage("commit", str(src), str(self.root / "abs-out"),
                                    preexec=lambda: (os.chdir(gone), os.rmdir(gone))).returncode, 0)

if __name__ == "__main__":
    unittest.main()
