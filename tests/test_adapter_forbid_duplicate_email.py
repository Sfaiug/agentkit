"""Guarded staged login email verification for grokbuild, muse, and antigravity adapters."""

import base64, json, os, pty, signal, stat, subprocess, sys, tempfile, time, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
FAKE_CLI = r'''#!/usr/bin/env python3
import json, os, signal, stat, sys, time
from pathlib import Path
prog = Path(sys.argv[0]).name
if prog == "grok": base = Path(os.environ.get("GROK_HOME") or Path.home() / ".grok"); target = base / "auth.json"
elif prog == "muse": base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"); target = base / "muse/auth.json"
else:
    dd = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--app_data_dir=")), "antigravity-cli")
    base = Path.home() / ".gemini" / dd; target = base / "antigravity-oauth-token"
mode = stat.S_IMODE(base.stat().st_mode) if base.exists() else None
with open(os.environ["FAKE_LOG"], "a") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "base": str(base), "mode": mode, "dbus": os.environ.get("DBUS_SESSION_BUS_ADDRESS")}) + "\n")
if os.environ.get("FAKE_WAIT") == "1":
    signal.signal(signal.SIGTERM, lambda *_: (Path.home() / "term").touch())
    (Path.home() / "ready").touch(); end = time.monotonic() + 8
    while not (Path.home() / "finish").exists() and time.monotonic() < end: time.sleep(0.01)
payload = os.environ.get("FAKE_PAYLOAD")
if payload is not None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.environ.get("FAKE_TWO_WRITE") == "1":
        mid = len(payload) // 2
        with open(target, "w") as fh: fh.write(payload[:mid]); fh.flush(); time.sleep(0.25); fh.write(payload[mid:]); fh.flush()
    else: target.write_text(payload)
if os.environ.get("FAKE_HOLD") == "1": signal.signal(signal.SIGTERM, lambda *_: sys.exit(0)); time.sleep(10)
sys.exit(int(os.environ.get("FAKE_RC", "0")))
'''

def jwt(email):
    b = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJub25lIn0.{b}.sig"

def grok_json(email): return json.dumps({"xai": {"key": "k", "email": email}})
def muse_json(email): return json.dumps({"providers": {"meta": {"api_key": "k", "user_email": email}}})
def agy_json(*, email=..., rt="ref", id_token=None):
    d = {"token": {"refresh_token": rt}} if rt is not None else {}
    if email is not ...: d["id_token_email"] = email
    if id_token is not None: d["id_token"] = id_token
    return json.dumps(d)

class AdapterForbidDuplicateEmail(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="adapter-forbid-"); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name); self.home, self.log = self.root / "home", self.root / "calls.jsonl"
        self.home.mkdir(); (self.root / "bin").mkdir()
        for name in ("grok", "muse", "agy"): p = self.root / "bin" / name; p.write_text(FAKE_CLI); p.chmod(0o755)
        drop = ("GROK_HOME", "XDG_CONFIG_HOME", "GEMINI_API_KEY", "DBUS_SESSION_BUS_ADDRESS")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("AK_", "AGENTKIT_")) and k not in drop}
        self.env.update(HOME=str(self.home), FAKE_LOG=str(self.log), PATH=f"{self.root / 'bin'}:{os.path.dirname(sys.executable)}:{os.environ['PATH']}")

    def login(self, adapter, *args, forbid=None, payload=None, account=None, extra=None, tty=True):
        self.log.unlink(missing_ok=True); env = dict(self.env)
        for k, v in (("AGENTKIT_FORBID_EMAILS", forbid), ("FAKE_PAYLOAD", payload), ("AGENTKIT_ACCOUNT", account)):
            if v is not None: env[k] = v
        if extra: env.update(extra)
        cmd = ["bash", str(REPO / "adapters" / adapter), "login", *args]
        if not tty: proc = subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        else:
            p, s = pty.openpty()
            try: proc = subprocess.run(cmd, env=env, stdin=s, capture_output=True, text=True, timeout=30)
            finally: os.close(p); os.close(s)
        return proc, [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_grok_and_muse_guarded_and_unguarded(self):
        forbid = "Owner@Acme.Test\tmain"
        cases = (
            ("grokbuild.sh", "grok", self.home / ".grok/auth.json", self.home / ".grok-two/auth.json",
             grok_json, '{"xai":{"key":"k","email":123}}', '{"xai":{"key":"plain"}}'),
            ("muse.sh", "muse", self.home / ".config/muse/auth.json", self.home / ".muse-two/muse/auth.json",
             muse_json, '{"providers":{"meta":{"user_email":123}}}', '{"providers":{"meta":{"api_key":"plain"}}}'),
        )
        for adapter, prefix, auth, acct_auth, mk, bad, plain in cases:
            with self.subTest(adapter=adapter):
                auth.parent.mkdir(parents=True, exist_ok=True); auth.write_text(mk("owner@acme.test"))
                p, calls = self.login(adapter, forbid=forbid, tty=False)
                self.assertEqual((p.returncode, calls, p.stdout), (1, [], ""))
                self.assertIn(f"{prefix}: owner@acme.test is already added as main", p.stderr)
                auth.write_text(mk("ok@acme.test"))
                p, calls = self.login(adapter, forbid=forbid, tty=False)
                self.assertEqual((p.returncode, calls, p.stdout), (0, [], f"{prefix}: already logged in\n"))
                auth.unlink()
                p, calls = self.login(adapter, forbid=forbid, payload=mk("OWNER@ACME.TEST"))
                self.assertEqual((p.returncode, auth.exists(), calls[0]["mode"], Path(calls[0]["base"]).exists()), (1, False, 0o700, False))
                self.assertEqual((self.login(adapter, forbid=forbid, payload=bad)[0].returncode, auth.exists()), (1, False))
                p, calls = self.login(adapter, forbid=forbid, payload=mk("fresh@acme.test"))
                self.assertEqual((p.returncode, auth.read_text(), stat.S_IMODE(auth.stat().st_mode), Path(calls[0]["base"]).exists()),
                                 (0, mk("fresh@acme.test"), 0o600, False))
                p, _ = self.login(adapter, forbid=forbid, payload=mk("acct@acme.test"), account="two")
                self.assertEqual((p.returncode, acct_auth.read_text()), (0, mk("acct@acme.test")))
                auth.unlink()
                p, calls = self.login(adapter, forbid="", payload=plain)
                self.assertEqual((p.returncode, auth.read_text(), "login." in calls[0]["base"]), (0, plain, False))

    def test_antigravity_guarded_and_unguarded(self):
        forbid, tok = "Owner@Acme.Test\tmain", self.home / ".gemini/antigravity-cli/antigravity-oauth-token"
        p, calls = self.login("antigravity.sh", forbid=forbid, extra={"GEMINI_API_KEY": "k"}, tty=False)
        self.assertEqual((p.returncode, calls, p.stdout), (1, [], ""))
        tok.parent.mkdir(parents=True, exist_ok=True)
        null_tok = agy_json(email=None, id_token=jwt("ok@acme.test"))
        for saved, needle in ((agy_json(email="owner@acme.test"), "agy: owner@acme.test is already added as main"), (null_tok, "agy: cannot verify")):
            tok.write_text(saved)
            for args in ((), ("again",)):
                p, calls = self.login("antigravity.sh", *args, forbid=forbid, tty=False)
                self.assertEqual((p.returncode, calls, p.stdout), (1, [], "")); self.assertIn(needle, p.stderr)
        tok.write_text(agy_json(email="ok@acme.test"))
        for args in ((), ("again",)):
            p, calls = self.login("antigravity.sh", *args, forbid=forbid, tty=False)
            self.assertEqual((p.returncode, calls, p.stdout), (0, [], "agy: already logged in\n"))
        tok.unlink()
        for payload, extra in (
            (agy_json(email="OWNER@ACME.TEST", id_token=jwt("ok@acme.test")), {"FAKE_HOLD": "1"}),
            (agy_json(email=123, id_token=jwt("ok@acme.test")), {"FAKE_HOLD": "1"}),
            (null_tok, {"FAKE_HOLD": "1"}),
            (agy_json(id_token=jwt("Owner@Acme.Test")), {"FAKE_HOLD": "1"}),
            (agy_json(email="ok@acme.test", rt=""), {}),
            (agy_json(email="ok@acme.test"), {"FAKE_RC": "1"}),
        ):
            p, calls = self.login("antigravity.sh", forbid=forbid, payload=payload, extra=extra)
            self.assertNotEqual(p.returncode, 0, payload); self.assertFalse(tok.exists(), payload)
            self.assertEqual((calls[0]["mode"], calls[0]["dbus"], Path(calls[0]["base"]).exists()), (0o700, "disabled:", False))
        good = agy_json(email="fresh@acme.test")
        p, calls = self.login("antigravity.sh", forbid=forbid, payload=good, extra={"FAKE_TWO_WRITE": "1", "FAKE_HOLD": "1"})
        self.assertEqual((p.returncode, tok.read_text(), stat.S_IMODE(tok.stat().st_mode), Path(calls[0]["base"]).exists()),
                         (0, good, 0o600, False))
        acct_tok = self.home / ".gemini/antigravity-cli-two/antigravity-oauth-token"
        acct_tok.parent.mkdir(parents=True, exist_ok=True); acct_tok.write_text(agy_json(email="owner@acme.test"))
        jwt_good = agy_json(id_token=jwt("jwt@acme.test"))
        p, _ = self.login("antigravity.sh", "again", forbid=forbid, payload=jwt_good, account="two", extra={"FAKE_HOLD": "1"})
        self.assertEqual((p.returncode, acct_tok.read_text()), (0, jwt_good))
        # Ctrl-C kills the staged agy child before deleting the stage dir so it cannot recreate it.
        tok.unlink(); m, s = pty.openpty()
        env = {**self.env, "AGENTKIT_FORBID_EMAILS": forbid, "FAKE_WAIT": "1", "FAKE_PAYLOAD": agy_json(email="owner@acme.test")}
        proc = subprocess.Popen(["bash", str(REPO / "adapters/antigravity.sh"), "login"], env=env, stdin=s,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, process_group=0, umask=0o022)
        try:
            end = time.monotonic() + 5
            while not (self.home / "ready").exists() and proc.poll() is None and time.monotonic() < end: time.sleep(0.01)
            self.assertTrue((self.home / "ready").exists()); os.killpg(proc.pid, signal.SIGINT)
            while not (self.home / "term").exists() and proc.poll() is None and time.monotonic() < end: time.sleep(0.01)
            if proc.poll() is None: os.killpg(proc.pid, signal.SIGINT)
            self.assertNotEqual(proc.wait(timeout=5), 0); (self.home / "finish").touch(); proc.communicate(timeout=5)
            self.assertEqual(list((self.home / ".gemini").glob("antigravity-cli-stage.*")), [])
        finally:
            try: os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            proc.wait(timeout=5); os.close(s); os.close(m)
        p, calls = self.login("antigravity.sh", forbid="", extra={"GEMINI_API_KEY": "k"}, tty=False)
        self.assertEqual((p.returncode, calls, p.stdout), (0, [], "agy: already logged in\n"))
        plain = agy_json()
        p, calls = self.login("antigravity.sh", forbid="", payload=plain, extra={"FAKE_HOLD": "1"})
        self.assertEqual((p.returncode, tok.read_text(), calls[0]["argv"]), (0, plain, []))

if __name__ == "__main__":
    unittest.main()
