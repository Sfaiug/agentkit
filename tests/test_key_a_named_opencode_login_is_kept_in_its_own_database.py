"""A named OpenCode account keeps its login in `opencode-<account>.db` (`--standalone`).

Black-box: `adapters/opencode.sh` with a fake `opencode` on PATH that keeps each database's
credentials apart (`OPENCODE_DB`), lists an env key as `env`, copies legacy `auth.json` into
fresh DBs as 2.4.3 does, and records calls made without `--standalone` with their database.
"""

import json, os, shutil, subprocess, tempfile, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ADAPTER = str(REPO / "adapters/opencode.sh")

FAKE_OPENCODE = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args, db_name = sys.argv[1:], os.environ.get("OPENCODE_DB", "opencode.db")
data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "opencode"
db = data / db_name
for k, r in (("FAKE_CALLS_LOG", {"db": db_name, "argv": args}),
             ("FAKE_SHARED_LOG", {"db": db_name, "argv": args} if "--standalone" not in args else None)):
    if r and os.environ.get(k):
        with open(os.environ[k], "a", encoding="utf-8") as fh: fh.write(json.dumps(r) + "\\n")
pos, skip = [], False
for a in args:
    if skip: skip = False
    elif a in ("--format", "--method"): skip = True
    elif a != "--standalone": pos.append(a)
try:
    if not db.exists() and (data / "auth.json").exists():
        creds = {p: [f"legacy_{p}"] for p in json.loads((data / "auth.json").read_text(encoding="utf-8"))}
        data.mkdir(parents=True, exist_ok=True); db.write_text(json.dumps(creds), encoding="utf-8")
    else: creds = json.loads(db.read_text(encoding="utf-8"))
except (FileNotFoundError, ValueError): creds = {}
if pos[:2] == ["auth", "list"]:
    if os.environ.get("FAKE_LIST_RC"): sys.exit(int(os.environ["FAKE_LIST_RC"]))
    if "FAKE_LIST_OUT" in os.environ: sys.stdout.buffer.write(os.environ["FAKE_LIST_OUT"].encode("latin1") + b"\\n"); sys.exit(0)
    if os.environ.get("FAKE_LIST_NUL"): sys.stdout.buffer.write(b"[\\x00]"); sys.exit(0)
    em = bool(os.environ.get("MIMO_API_KEY"))
    provs = list(creds) + (["mimo"] if em and "mimo" not in creds else [])
    print(json.dumps([{"id": p, "name": p.title(), "connections": [
        *({"type": "credential", "id": c, "label": p.title(), "method": "key"} for c in creds.get(p, [])),
        *([{"type": "env", "name": "MIMO_API_KEY"}] if p == "mimo" and em else []),
    ]} for p in provs if creds.get(p) or (p == "mimo" and em)]))
elif pos[:2] == ["auth", "export"]:
    if os.environ.get("FAKE_EXPORT_RC"): sys.exit(int(os.environ["FAKE_EXPORT_RC"]))
    if "FAKE_EXPORT_OUT" in os.environ: sys.stdout.buffer.write(os.environ["FAKE_EXPORT_OUT"].encode("latin1") + b"\\n"); sys.exit(0)
    if os.environ.get("FAKE_EXPORT_NUL"): sys.stdout.buffer.write(b"[\\x00]"); sys.exit(0)
    if "FAKE_EXPORT_ROWS" in os.environ: print(os.environ["FAKE_EXPORT_ROWS"]); sys.exit(0)
    print(json.dumps([{"id": c, "integrationID": p, "label": p.title(), "active": True, "value": {"type": "key", "key": f"key_{c}"}} for p, cs in creds.items() for c in cs]))
elif pos[:2] == ["auth", "login"]:
    t = pos[2] if len(pos) > 2 else "mimo"; creds[t] = list(dict.fromkeys([*creds.get(t, []), f"cred_{t}"]))
    data.mkdir(parents=True, exist_ok=True); db.write_text(json.dumps(creds), encoding="utf-8")
elif pos[:2] == ["auth", "logout"] and len(pos) >= 4:
    creds[pos[2]] = [c for c in creds.get(pos[2], []) if c != pos[3]]
    if not creds[pos[2]]: del creds[pos[2]]
    db.write_text(json.dumps(creds), encoding="utf-8")
elif pos[:2] == ["api", "integration.list"]: print(json.dumps({"data": [{"id": p, "name": p.title(), "methods": [{"type": "key"}]} for p in ("mimo", "opencode")]}))
elif pos[:2] == ["api", "provider.list"]: print(json.dumps({"data": [{"id": "opencode", "activation": "enabled"}]}))
elif pos[:2] == ["api", "config.get"]: print("[]")
else: sys.stderr.write(f"fake opencode: {args}\\n"); sys.exit(2)
"""


class NamedOpencodeLoginDatabase(unittest.TestCase):
    def setUp(self):
        for d in (os.environ.get("TMPDIR", ""), tempfile.gettempdir(), "/tmp", "/var/tmp", str(REPO)):
            if d.startswith("/") and len(d) < 3500 and not {".", ".."}.intersection(d.split("/")) and all(32 <= ord(c) <= 126 and c != ":" for c in d):
                try: self.tmp = tempfile.TemporaryDirectory(prefix="ak-test-oc-acct-", dir=d); break
                except OSError: pass
        else: self.tmp = tempfile.TemporaryDirectory(prefix="ak-test-oc-acct-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name); self.home = self.root / "home"; self.home.mkdir()
        self.data, self.cfg = self.home / ".local/share/opencode", self.home / ".config/opencode/opencode.json"
        bin_dir = self.root / "bin"; bin_dir.mkdir(); fake = bin_dir / "opencode"
        fake.write_text(FAKE_OPENCODE, encoding="utf-8"); fake.chmod(0o755)
        self.shared_log = self.root / "shared.jsonl"
        self.env = {"HOME": str(self.home), "PATH": f"{bin_dir}:/usr/bin:/bin", "AGENTKIT_PROVIDER": "mimo", "FAKE_SHARED_LOG": str(self.shared_log)}

    def run_adapter(self, *args, env=None, tty=False):
        merged = {**self.env, **(env or {})}
        if not tty: return subprocess.run(["/bin/bash", ADAPTER, *args], capture_output=True, text=True, env=merged, stdin=subprocess.DEVNULL)
        master, slave = os.openpty()
        try: return subprocess.run(["/bin/bash", ADAPTER, *args], capture_output=True, text=True, env=merged, stdin=slave)
        finally: os.close(master); os.close(slave)

    def assert_no_shared_account_call(self):
        calls = [json.loads(ln) for ln in self.shared_log.read_text(encoding="utf-8").splitlines()] if self.shared_log.exists() else []
        self.assertEqual([c for c in calls if c["db"] == "opencode-second.db"], [])

    def test_login_auth_and_logout(self):
        self.data.mkdir(parents=True); usual = self.data / "opencode.db"
        usual.write_text(json.dumps({"other": ["cred_other"]}), encoding="utf-8"); before = usual.read_bytes()
        no_oc = self.root / "no-oc"; no_oc.mkdir(); (no_oc / "jq").symlink_to(shutil.which("jq"))
        calls = self.root / "logout-missing.jsonl"
        for extra in ({"FAKE_CALLS_LOG": str(calls)}, {"PATH": str(no_oc)}):
            self.assertEqual(self.run_adapter("logout", env={"AGENTKIT_ACCOUNT": "second", **extra}).returncode, 0, extra)
        self.assertFalse(calls.exists() or (self.data / "opencode-second.db").exists())
        self.assertEqual(self.run_adapter("login", env={"AGENTKIT_ACCOUNT": "second"}, tty=True).returncode, 0)
        self.assertEqual((json.loads((self.data / "opencode-second.db").read_text(encoding="utf-8")), usual.read_bytes(),
                          self.run_adapter("auth", env={"AGENTKIT_ACCOUNT": "second"}).returncode, self.run_adapter("auth").returncode), ({"mimo": ["cred_mimo"]}, before, 0, 1))
        for extra in ({"FAKE_LIST_RC": "2"}, {"FAKE_LIST_OUT": "not json"}, {"FAKE_LIST_OUT": '{"error":"down"}'}, {"FAKE_LIST_OUT": ""}, {"FAKE_LIST_NUL": "1"}, {"PATH": str(no_oc)}):
            bad_log = self.root / "bad-login.jsonl"; bad_log.unlink(missing_ok=True)
            e = {"AGENTKIT_ACCOUNT": "second", "FAKE_CALLS_LOG": str(bad_log), **extra}
            hl, tt = self.run_adapter("login", env=e), self.run_adapter("login", env=e, tty=True)
            self.assertEqual((self.run_adapter("auth", env=e).returncode, hl.returncode, tt.returncode), (2, 2, 2), extra)
            self.assertNotIn("not logged in", hl.stderr)
            self.assertFalse(bad_log.exists() and any("login" in json.loads(ln)["argv"] for ln in bad_log.read_text(encoding="utf-8").splitlines()))
        usual.write_text(json.dumps({"mimo": ["cred_mimo"]}), encoding="utf-8")
        self.assertEqual((self.run_adapter("logout", env={"AGENTKIT_ACCOUNT": "second"}).returncode,
                          self.run_adapter("auth", env={"AGENTKIT_ACCOUNT": "second"}).returncode, self.run_adapter("auth").returncode), (0, 1, 0))
        self.assert_no_shared_account_call()

    def test_a_login_is_known_by_the_end_of_its_key(self):
        self.data.mkdir(parents=True); self.cfg.parent.mkdir(parents=True)
        for db, cred in (("opencode.db", "mine"), ("opencode-second.db", "mine"), ("opencode-third.db", "other")):
            (self.data / db).write_text(json.dumps({"mimo": [cred]}), encoding="utf-8")
        whose = lambda **env: self.run_adapter("login-end", env={f"AGENTKIT_{k}": v for k, v in env.items()})
        said = [json.loads(whose(ACCOUNT=account).stdout) for account in ("", "second", "third")]
        self.assertEqual(said, [{"email": f"key …{end}", "ends": None, "plan": None} for end in ("mine", "mine", "ther")])
        self.cfg.write_text(json.dumps({"provider": {"acme": {"options": {"apiKey": "key_conf"}}}}), encoding="utf-8")
        self.assertEqual(json.loads(whose(PROVIDER="acme").stdout)["email"], "key …conf")
        # a named account sends no key of the config's, and a sign-in names nobody
        self.assertEqual(whose(PROVIDER="acme", ACCOUNT="second").returncode, 1)
        signed_in = [{"integrationID": "acme", "active": True, "value": {"type": "oauth", "methodID": "browser"}}]
        self.assertEqual(self.run_adapter("login-end", env={"AGENTKIT_PROVIDER": "acme", "AGENTKIT_ACCOUNT": "second",
                                                            "FAKE_EXPORT_ROWS": json.dumps(signed_in)}).returncode, 1)
        self.assert_no_shared_account_call()

    def test_empty_blank_or_inactive_stored_credentials_are_not_logged_in(self):
        self.data.mkdir(parents=True); db = self.data / "opencode-second.db"
        db.write_text(json.dumps({"acme": ["cred_acme"]}), encoding="utf-8")
        unusable = (
            ({}, [{"integrationID": "acme", "active": True, "value": {"type": "key", "key": ""}}]),
            ({}, [{"integrationID": "acme", "active": True, "value": {"type": "key", "key": "  \t\n"}}]),
            ({}, [{"integrationID": "acme", "active": True, "value": {"type": "key", "key": "\ufeff"}}]),
            ({}, [{"integrationID": "acme", "active": False, "value": {"type": "key", "key": "k-dummy"}}]),
            ({}, [{"integrationID": "acme", "active": True, "value": {"type": "key", "key": ""}},
                  {"integrationID": "removed", "active": True, "value": {"type": "key", "key": "k-dummy"}}]),
            ({"FAKE_LIST_OUT": "[]"}, [{"integrationID": "acme", "active": True, "value": {"type": "key", "key": "k-dummy"}}]),
        )
        for extra, rows in unusable:
            env = {"AGENTKIT_ACCOUNT": "second", "AGENTKIT_PROVIDER": "acme", "FAKE_EXPORT_ROWS": json.dumps(rows), **extra}
            auth, seat, any_auth, login = (self.run_adapter("auth", env=env), self.run_adapter("auth", "seat", env=env),
                                           self.run_adapter("auth", env={**env, "AGENTKIT_PROVIDER": ""}), self.run_adapter("login", env=env))
            usage, models = json.loads(self.run_adapter("usage", env=env).stdout), self.run_adapter("models", env=env)
            self.assertEqual((auth.returncode, seat.returncode, any_auth.returncode, login.returncode, models.returncode), (1, 1, 1, 1, 1), (extra, rows))
            self.assertNotIn("already logged in", login.stdout)
            self.assertTrue("no login" in usage["error"] and "none" not in usage, (extra, rows, usage))
        for bad in ({"FAKE_EXPORT_RC": "2"}, {"FAKE_EXPORT_OUT": "not json"}, {"FAKE_EXPORT_NUL": "1"}):
            e = {"AGENTKIT_ACCOUNT": "second", "AGENTKIT_PROVIDER": "acme", **bad}
            self.assertEqual((self.run_adapter("auth", env=e).returncode, self.run_adapter("login", env=e).returncode), (2, 2), bad)
        oauth = [{"integrationID": "acme", "active": True, "value": {"type": "oauth", "methodID": "browser"}}]
        env = {"AGENTKIT_ACCOUNT": "second", "AGENTKIT_PROVIDER": "acme", "FAKE_EXPORT_ROWS": json.dumps(oauth)}
        self.assertEqual((self.run_adapter("auth", env=env).returncode, self.run_adapter("login", env=env).returncode), (0, 0))
        self.data.chmod(0o000)
        try:
            try: db.stat(); enforced = False
            except PermissionError: enforced = True
            if enforced:
                e = {"AGENTKIT_ACCOUNT": "second", "AGENTKIT_PROVIDER": "acme"}
                self.assertEqual((self.run_adapter("auth", env=e).returncode, self.run_adapter("login", env=e).returncode), (2, 2))
                for p in ("acme", "mimo"):
                    self.assertIn("could not read credentials", json.loads(self.run_adapter("usage", env={**e, "AGENTKIT_PROVIDER": p}).stdout)["error"])
        finally:
            self.data.chmod(0o755)
        self.assert_no_shared_account_call()

    def test_config_env_free_and_legacy_auth_json(self):
        self.cfg.parent.mkdir(parents=True); self.data.mkdir(parents=True)
        self.cfg.write_text(json.dumps({"provider": {"mimo": {"options": {"apiKey": "cfg-dummy"}}}}), encoding="utf-8")
        for env in ({"AGENTKIT_ACCOUNT": "second", "MIMO_API_KEY": "env-dummy"}, {"AGENTKIT_ACCOUNT": "second", "AGENTKIT_PROVIDER": "opencode"}):
            auth, login = self.run_adapter("auth", env=env), self.run_adapter("login", env=env)
            self.assertEqual((auth.returncode, login.returncode, len(auth.stderr.splitlines()), len(login.stderr.splitlines())), (1, 1, 1, 1))
            self.assertNotIn("already logged in", login.stdout)
            self.assertFalse(any(c in out for out in (auth.stderr, login.stderr) for c in ("opencode auth", "OPENCODE_DB=", "run ", "`")))
        (self.data / "auth.json").write_text(json.dumps({"anthropic": {"type": "api", "key": "legacy-dummy"}}), encoding="utf-8")
        calls = self.root / "auth-json.jsonl"
        for verb in ("login", "logout", "auth", "forget", "usage"):
            proc = self.run_adapter(verb, env={"AGENTKIT_ACCOUNT": "second", "FAKE_CALLS_LOG": str(calls)}, tty=(verb == "login"))
            lines = (proc.stdout + proc.stderr).splitlines(); self.assertEqual(len(lines), 1, (verb, lines))
            if verb == "usage": self.assertEqual((proc.returncode, proc.stderr), (0, "")); msg = json.loads(lines[0])["error"]
            else: self.assertEqual((proc.returncode, proc.stdout), (1, ""), verb); msg = lines[0]
            self.assertTrue("auth.json" in msg and "move" in msg.lower(), (verb, msg))
        self.assertFalse(calls.exists() or (self.data / "opencode-second.db").exists())
        self.assertTrue((self.data / "auth.json").exists())
        self.assertEqual((self.run_adapter("auth").returncode, self.run_adapter("auth", env={"AGENTKIT_PROVIDER": "opencode"}).returncode), (0, 0))
        self.assert_no_shared_account_call()

    def test_forget_and_bad_names(self):
        self.data.mkdir(parents=True); (self.data / "opencode-x").mkdir()
        usual, second = [self.data / f"opencode.db{s}" for s in ("", "-wal", "-shm")], [self.data / f"opencode-second.db{s}" for s in ("", "-wal", "-shm")]
        for path in usual + second: path.write_text("data", encoding="utf-8")
        self.assertEqual(self.run_adapter("forget").returncode, 2)
        for args in (("login",), ("logout",), ("auth",), ("forget",), ("usage",), ("models",), ("providers",), ("install",), ("hooks",),
                     ("variants", "mimo/mimo-v2.6-pro"), ("lend", str(self.root / "lent")), ("interactive", "mimo/mimo-v2.6-pro", "high"),
                     ("run", "mimo/mimo-v2.6-pro", "high", str(self.root), "/dev/null", str(self.root / "out"))):
            proc = self.run_adapter(*args, env={"AGENTKIT_ACCOUNT": "x/../opencode"})
            lines = (proc.stdout + proc.stderr).splitlines(); self.assertEqual(len(lines), 1, (args, lines))
            if args == ("usage",): self.assertEqual(proc.returncode, 0); self.assertIn("refused", json.loads(lines[0])["error"])
            else: self.assertEqual(proc.returncode, 1, args)
        self.assertEqual((all(p.exists() for p in usual + second), self.run_adapter("forget", env={"AGENTKIT_ACCOUNT": "second"}).returncode), (True, 0))
        self.assertTrue(all(p.exists() for p in usual) and not any(p.exists() for p in second))
        self.assert_no_shared_account_call()

if __name__ == "__main__": unittest.main()
