"""A seat or turn on a named OpenCode account runs on `opencode-<account>.db` once stored there.

Black-box: `adapters/opencode.sh` with a fake `opencode` on PATH keeping each database's sessions
(`session_v2`, `session_message`) and stored credentials apart (`OPENCODE_DB`), recording every
launch and any non-`--standalone` call."""
import contextlib, json, shlex, sqlite3, subprocess, tempfile, unittest
from pathlib import Path
REPO, SID, ADAPTER = Path(__file__).resolve().parents[1], "ses_acmeMove01", str(Path(__file__).resolve().parents[1] / "adapters/opencode.sh")
SCHEMA = ("PRAGMA journal_mode=WAL;CREATE TABLE IF NOT EXISTS session_v2 (id TEXT PRIMARY KEY, parent_id TEXT,"
          " directory TEXT NOT NULL, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL);"
          "CREATE TABLE IF NOT EXISTS session_message (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, type TEXT NOT NULL,"
          " seq INTEGER NOT NULL, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL, data TEXT NOT NULL);"
          "CREATE TABLE IF NOT EXISTS fake_cred (provider TEXT NOT NULL, kind TEXT NOT NULL, key TEXT, active INTEGER NOT NULL);")
FAKE_OPENCODE = f"""#!/usr/bin/env python3
import contextlib, json, os, sqlite3, sys, time
from pathlib import Path
args, db_name = sys.argv[1:], os.environ.get("OPENCODE_DB", "opencode.db")
data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "opencode"; db = data / db_name
if "--standalone" not in args and os.environ.get("FAKE_SHARED_LOG"):
    open(os.environ["FAKE_SHARED_LOG"], "a", encoding="utf-8").write(json.dumps({{"db": db_name, "argv": args}}) + "\\n")
opt = lambda f: args[args.index(f) + 1] if f in args else None
pos = [a for i, a in enumerate(args) if a not in ("--standalone", "--auto") and not a.startswith("-")
       and (i == 0 or args[i - 1] not in ("--directory", "--session", "--format", "-m", "--title", "--file", "--method"))]
ro = lambda: contextlib.closing(sqlite3.connect(f"{{db.absolute().as_uri()}}?mode=ro", uri=True))
if pos[:2] == ["auth", "list"]:
    rows = []
    if db.exists():
        with ro() as c: rows = c.execute("SELECT provider, kind FROM fake_cred").fetchall()
    print(json.dumps([{{"id": p, "connections": [{{"type": "credential", "id": f"cred_{{p}}", "method": kind}}]}} for p, kind in rows]))
elif pos[:2] == ["auth", "export"]:
    if os.environ.get("FAKE_EXPORT_RC"): sys.exit(int(os.environ["FAKE_EXPORT_RC"]))
    rows = []
    if db.exists():
        with ro() as c: rows = c.execute("SELECT provider, kind, key, active FROM fake_cred").fetchall()
    print(json.dumps([{{"id": f"cred_{{p}}", "integrationID": p, "label": p, "active": bool(a),
        "value": {{"type": "key", "key": k}} if kind == "key" else {{"type": kind, "methodID": "browser"}}}} for p, kind, k, a in rows]))
elif pos[:2] == ["session", "export"] and len(pos) >= 3:
    if not db.exists(): sys.exit(1)
    with ro() as c:
        c.row_factory = sqlite3.Row; row = c.execute("SELECT * FROM session_v2 WHERE id = ?", (pos[2],)).fetchone()
        if not row: sys.exit(1)
        msgs = [dict(r) for r in c.execute("SELECT * FROM session_message WHERE session_id = ? ORDER BY seq", (pos[2],))]
    print(json.dumps({{"info": {{"id": row["id"], "parentID": row["parent_id"], "directory": row["directory"],
        "time": {{"created": row["time_created"], "updated": row["time_updated"]}},
        "tokens": {{"input": 10, "output": 5, "reasoning": 2, "cache": {{"read": 0, "write": 0}}}}}}, "messages": msgs}}))
elif pos[:2] == ["session", "import"] and len(pos) >= 3:
    folder = opt("--directory") or os.getcwd(); doc = json.loads(Path(pos[2]).read_text(encoding="utf-8"))
    info, msgs = doc["info"], doc["messages"]; data.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(db)) as c:
        c.executescript({SCHEMA!r})
        if c.execute("SELECT 1 FROM session_v2 WHERE id = ?", (info["id"],)).fetchone(): sys.exit(0)
        c.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?, ?)", (info["id"], info.get("parentID"), folder, info["time"]["created"], int(time.time() * 1000)))
        c.executemany("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)", [(m["id"], info["id"], m["type"], m["seq"], m["time_created"], m["time_updated"], m["data"]) for m in msgs]); c.commit()
elif pos[:2] == ["session", "delete"] and len(pos) >= 3:
    with contextlib.closing(sqlite3.connect(db)) as c:
        c.executescript({SCHEMA!r}); c.execute("DELETE FROM session_message WHERE session_id = ?", (pos[2],)); c.execute("DELETE FROM session_v2 WHERE id = ?", (pos[2],)); c.commit()
elif pos[:1] == ["run"] or "--auto" in args:
    sid, msgs = opt("--session"), []
    if db.exists() and sid:
        with ro() as c: msgs = [(t, json.loads(d)["text"]) for t, d in c.execute("SELECT type, data FROM session_message WHERE session_id = ? ORDER BY seq", (sid,))]
    if os.environ.get("FAKE_RUN_LOG"):
        open(os.environ["FAKE_RUN_LOG"], "a", encoding="utf-8").write(json.dumps({{"has_db": "OPENCODE_DB" in os.environ, "db": db_name, "sid": sid, "msgs": msgs, "prog": sys.argv[0]}}) + "\\n")
    if pos[:1] == ["run"]: print(json.dumps({{"type": "text", "sessionID": sid or "ses_new", "part": {{"messageID": "m1", "text": "done"}}}}))
else: sys.exit(2)
"""

class NamedOpenCodeLaunch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix=".ak-test-oc-named-run-", dir=REPO); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name); self.home, self.ws, self.out = self.root / "home", self.root / "work", self.root / "out"
        self.data, self.cfg, self.bin = self.home / ".local/share/opencode", self.home / ".config/opencode/opencode.json", self.root / "bin"
        for d in (self.data, self.cfg.parent, self.bin, self.ws): d.mkdir(parents=True)
        self.install_fake(self.bin); self.pf, self.rb = self.root / "prompt.md", self.root / "rules.md"
        self.pf.write_text("Continue.\n", encoding="utf-8"); self.rb.write_text("Follow the task.\n", encoding="utf-8")
        self.run_log, self.shared_log = self.root / "runs.jsonl", self.root / "shared.jsonl"
        self.env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "FAKE_RUN_LOG": str(self.run_log), "FAKE_SHARED_LOG": str(self.shared_log), "AGENTKIT_RULEBOOK": str(self.rb)}
    def install_fake(self, folder):
        folder.mkdir(parents=True, exist_ok=True); fake = folder / "opencode"; fake.write_text(FAKE_OPENCODE, encoding="utf-8"); fake.chmod(0o755)
    def seed(self, name, creds=(), msgs=()):
        with contextlib.closing(sqlite3.connect(self.data / name)) as c:
            c.executescript(SCHEMA)
            for item in creds: c.execute("INSERT INTO fake_cred VALUES (?, ?, ?, ?)", (item, "key", "k-dummy", 1) if isinstance(item, str) else item)
            if msgs:
                c.execute("INSERT INTO session_v2 VALUES (?, NULL, ?, 100, 2000)", (SID, str(self.ws)))
                for seq, (kind, text) in enumerate(msgs, 1): c.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)", (f"m{seq}", SID, kind, seq, 100 + seq, 100 + seq, json.dumps({"text": text})))
            c.commit()
    def read_msgs(self, name, sid=SID):
        if not (p := self.data / name).exists(): return []
        with contextlib.closing(sqlite3.connect(f"{p.absolute().as_uri()}?mode=ro", uri=True)) as c:
            return [(t, json.loads(d)["text"]) for t, d in c.execute("SELECT type, data FROM session_message WHERE session_id = ? ORDER BY seq", (sid,))]
    def adapter(self, *args, env=None, cwd=None):
        return subprocess.run(["/bin/bash", ADAPTER, *args], capture_output=True, text=True, cwd=cwd, env={**self.env, **(env or {})}, stdin=subprocess.DEVNULL)
    def assert_all_standalone(self):
        self.assertFalse(self.shared_log.exists(), self.shared_log.read_text() if self.shared_log.exists() else "")

    def test_seat_moved_to_named_account_carries_session_and_runs_tui_on_account_db(self):
        msgs = [("user", "first ask"), ("assistant", "first reply"), ("user", "second ask")]
        self.seed("opencode.db", creds=("acme",), msgs=msgs); self.seed("opencode-second.db", creds=("acme",))
        printed = self.adapter("interactive", "acme/flash", "high", SID, env={"AGENTKIT_ACCOUNT": "second", "OPENCODE_DB": "opencode-other.db"})
        self.assertEqual((printed.returncode, str(self.data) in printed.stdout, self.run_log.exists(), self.read_msgs("opencode-second.db")), (0, False, False, []), printed.stderr)
        ran = subprocess.run(shlex.split(printed.stdout), capture_output=True, text=True, cwd=self.ws, env={**self.env, "OPENCODE_DB": "opencode-other.db"}, stdin=subprocess.DEVNULL)
        self.assertEqual(ran.returncode, 0, ran.stderr); launched = json.loads(self.run_log.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((launched["has_db"], launched["db"], launched["sid"], launched["msgs"], self.read_msgs("opencode-second.db"), self.read_msgs("opencode.db")),
                         (True, "opencode-second.db", SID, [list(m) for m in msgs], msgs, msgs))
        self.assertEqual(self.adapter("interactive", "acme/flash", "high", SID, "new", env={"AGENTKIT_ACCOUNT": "second"}).returncode, 3)
        for p in self.data.glob("opencode-second.db*"): p.unlink()
        self.seed("opencode-second.db", creds=(("acme", "oauth", None, 1),))
        self.assertEqual(self.adapter("interactive", "acme/flash", "high", env={"AGENTKIT_ACCOUNT": "second"}).returncode, 0)
        self.assert_all_standalone()

    def test_run_on_named_account_uses_workspace_path_and_carries_to_account_db(self):
        msgs = [("user", "task"), ("assistant", "progress")]; self.seed("opencode.db", creds=("acme",), msgs=msgs); self.seed("opencode-second.db", creds=("acme",)); self.install_fake(self.ws / "wsbin")
        proc = self.adapter("run", "acme/flash", "high", str(self.ws), str(self.pf), "rel-out", SID, cwd=self.root, env={"AGENTKIT_ACCOUNT": "second", "PATH": "wsbin:/usr/bin:/bin"})
        self.assertEqual(proc.returncode, 0, proc.stderr); launched, out = json.loads(self.run_log.read_text(encoding="utf-8").splitlines()[-1]), self.root / "rel-out"
        self.assertEqual((launched["has_db"], launched["db"], launched["sid"], launched["msgs"], launched["prog"], (out / "final.md").read_text(encoding="utf-8").strip(), (out / "session_id").read_text(encoding="utf-8").strip()),
                         (True, "opencode-second.db", SID, [list(m) for m in msgs], "wsbin/opencode", "done", SID))
        self.assert_all_standalone()

    def test_run_and_interactive_refuse_without_stored_login_leaving_files_untouched(self):
        self.cfg.write_text(json.dumps({"provider": {"acme": {"options": {"apiKey": "cfg-dummy"}}}}), encoding="utf-8")
        self.seed("opencode.db", creds=("acme",), msgs=[("user", "only in usual")]); base = {"AGENTKIT_ACCOUNT": "second", "ACME_API_KEY": "env-dummy"}
        prior = {"events.jsonl": '{"type":"text"}\n', "final.md": "keep\n", "session_id": "ses_prev", "stderr.log": "prev\n"}
        cases = (("absent", None, "acme/flash", {}), ("empty", (), "acme/flash", {}), ("blank-key", (("acme", "key", "  \t\n", 1),), "acme/flash", {}),
                 ("bom-key", (("acme", "key", "\ufeff", 1),), "acme/flash", {}), ("inactive", (("acme", "key", "k-dummy", 0),), "acme/flash", {}), ("other-provider", ("other",), "acme/flash", {}),
                 ("no-provider", ("acme",), "flash", {}), ("leading-slash", ("acme",), "/flash", {}), ("unreadable", ("acme",), "acme/flash", {"FAKE_EXPORT_RC": "2"}))
        for label, creds, model, extra in cases:
            with self.subTest(case=label):
                for p in self.data.glob("opencode-second.db*"): p.unlink()
                if creds is not None: self.seed("opencode-second.db", creds=creds)
                if label == "blank-key":
                    self.out.mkdir(exist_ok=True); [((self.out / n).write_text(b, encoding="utf-8")) for n, b in prior.items()]
                for args in (("run", model, "high", str(self.ws), str(self.pf), str(self.out), SID), ("interactive", model, "high", SID)):
                    proc = self.adapter(*args, env={**base, **extra})
                    self.assertEqual((proc.returncode, bool(proc.stderr.strip()), str(self.data) in proc.stderr, proc.stdout, self.run_log.exists(), self.read_msgs("opencode-second.db")),
                                     (1, True, False, "", False, []), (label, args[0], proc.stderr))
                if label == "blank-key":
                    self.assertEqual({n: (self.out / n).read_text(encoding="utf-8") for n in prior}, prior)
                    [(self.out / n).unlink() for n in prior]; self.out.rmdir()
                else: self.assertFalse(self.out.exists())
                if creds is None: self.assertFalse((self.data / "opencode-second.db").exists())
        self.seed("opencode-second.db", creds=("acme",))
        for extra, needle in (({"XDG_DATA_HOME": "rel"}, "plain absolute path"), ({}, "auth.json")):
            if needle == "auth.json": (self.data / "auth.json").write_text("{}", encoding="utf-8")
            for args in (("run", "acme/flash", "high", str(self.ws), str(self.pf), str(self.out), SID), ("interactive", "acme/flash", "high", SID)):
                proc = self.adapter(*args, env={**base, **extra})
                self.assertEqual((proc.returncode, needle in proc.stderr, str(self.data) in proc.stderr, self.run_log.exists()), (1, True, False, False))
        if Path("/proc/self/cwd").is_dir():
            caller_data, ws_data = self.root / "share/opencode", self.ws / "share/opencode"; caller_data.mkdir(parents=True); ws_data.mkdir(parents=True)
            (ws_data / "opencode-second.db").write_bytes((self.data / "opencode-second.db").read_bytes()); (ws_data / "auth.json").write_text("{}", encoding="utf-8")
            proc = self.adapter("run", "acme/flash", "high", str(self.ws), str(self.pf), str(self.out), cwd=self.root, env={**base, "XDG_DATA_HOME": "/proc/self/cwd/share"})
            self.assertEqual((proc.returncode, "auth.json" in proc.stderr, self.run_log.exists(), self.out.exists()), (1, True, False, False), proc.stderr)
            (ws_data / "auth.json").unlink(); (caller_data / "auth.json").write_text("{}", encoding="utf-8")
            ok = self.adapter("run", "acme/flash", "high", str(self.ws), str(self.pf), str(self.out), cwd=self.root, env={**base, "XDG_DATA_HOME": "/proc/self/cwd/share"})
            self.assertEqual((ok.returncode, json.loads(self.run_log.read_text(encoding="utf-8").splitlines()[-1])["db"]), (0, "opencode-second.db"), ok.stderr)
        self.assert_all_standalone()

if __name__ == "__main__": unittest.main()
