"""A launch carries an OpenCode session's newest copy without ever deleting a newest copy.
Black-box: `adapters/opencode.sh` with a fake `opencode` on PATH keeping each database's sessions
in WAL-mode SQLite (`session_v2`, `session_message`) matching 2.4.3's CLI."""
import contextlib, json, shlex, sqlite3, subprocess, tempfile, unittest
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
ADAPTER, ROOT, CHILD, GRAND = str(REPO / "adapters/opencode.sh"), "ses_acmeRoot01", "ses_acmeChild02", "ses_acmeGrand03"
SCHEMA = ("PRAGMA journal_mode=WAL;CREATE TABLE IF NOT EXISTS session_v2 (id TEXT PRIMARY KEY, parent_id TEXT,"
          " directory TEXT NOT NULL, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL);"
          "CREATE TABLE IF NOT EXISTS session_message (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, type TEXT NOT NULL,"
          " seq INTEGER NOT NULL, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL, data TEXT NOT NULL);")
FAKE_OPENCODE = f"""#!/usr/bin/env python3
import contextlib, json, os, sqlite3, sys, time
from pathlib import Path
args, db_name = sys.argv[1:], os.environ.get("OPENCODE_DB", "opencode.db")
data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "opencode"; db = data / db_name
if os.environ.get("FAKE_LOG"): open(os.environ["FAKE_LOG"], "a", encoding="utf-8").write(json.dumps({{"db": db_name, "argv": args}}) + "\\n")
opt = lambda f: args[args.index(f) + 1] if f in args else None
pos = [a for i, a in enumerate(args) if a not in ("--standalone", "--auto") and not a.startswith("-") and (i == 0 or args[i - 1] not in ("--directory", "--session", "--format", "-m", "--title", "--file"))]
ro = lambda: contextlib.closing(sqlite3.connect(f"{{db.absolute().as_uri()}}?mode=ro", uri=True))
if pos[:2] == ["session", "export"] and len(pos) >= 3:
    if os.environ.get("FAKE_FAIL_EXPORT") == pos[2] or not db.exists(): sys.exit(1)
    with ro() as c:
        c.row_factory = sqlite3.Row; row = c.execute("SELECT * FROM session_v2 WHERE id = ?", (pos[2],)).fetchone()
        if not row: sys.exit(1)
        msgs = [dict(r) for r in c.execute("SELECT * FROM session_message WHERE session_id = ? ORDER BY seq", (pos[2],))]
    print(json.dumps({{"info": {{"id": row["id"], "parentID": row["parent_id"], "directory": row["directory"], "time": {{"created": row["time_created"], "updated": row["time_updated"]}}}}, "messages": msgs}}))
elif pos[:2] == ["session", "import"] and len(pos) >= 3:
    folder = opt("--directory") or os.getcwd()
    if not os.path.isdir(folder): sys.exit(1)
    try:
        doc = json.loads(Path(pos[2]).read_text(encoding="utf-8")); info, msgs = doc["info"], doc["messages"]; sid, pid, created = info["id"], info.get("parentID"), info["time"]["created"]
        if not isinstance(msgs, list): raise ValueError("messages")
    except Exception: sys.exit(1)
    if os.environ.get("FAKE_FAIL_IMPORT") == sid: sys.stderr.write("injected import error\\n"); sys.exit(1)
    data.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(db)) as c:
        c.executescript({SCHEMA!r})
        if c.execute("SELECT 1 FROM session_v2 WHERE id = ?", (sid,)).fetchone(): sys.stderr.write("Session already exists\\n"); sys.exit(0)
        if pid and not c.execute("SELECT 1 FROM session_v2 WHERE id = ?", (pid,)).fetchone(): sys.exit(1)
        c.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?, ?)", (sid, pid, folder, created, int(time.time() * 1000))); c.executemany("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)", [(m["id"], sid, m["type"], m["seq"], m["time_created"], m["time_updated"], m["data"]) for m in msgs]); c.commit()
elif pos[:2] == ["session", "delete"] and len(pos) >= 3:
    if os.environ.get("FAKE_FAIL_DELETE") == pos[2] or not db.exists(): sys.stderr.write("injected delete error\\n"); sys.exit(1)
    with contextlib.closing(sqlite3.connect(db)) as c:
        c.executescript({SCHEMA!r})
        if not c.execute("SELECT 1 FROM session_v2 WHERE id = ?", (pos[2],)).fetchone(): sys.exit(1)
        f = "WITH RECURSIVE t(id) AS (SELECT id FROM session_v2 WHERE id = ? UNION SELECT s.id FROM session_v2 s JOIN t ON s.parent_id = t.id) "
        c.execute(f + "DELETE FROM session_message WHERE session_id IN (SELECT id FROM t)", (pos[2],)); c.execute(f + "DELETE FROM session_v2 WHERE id IN (SELECT id FROM t)", (pos[2],)); c.commit()
elif pos[:1] == ["run"] or "--session" in args:
    sid, msgs = opt("--session"), []
    if db.exists() and sid:
        with ro() as c: msgs = [json.loads(r[0])["text"] for r in c.execute("SELECT data FROM session_message WHERE session_id = ? ORDER BY seq", (sid,))]
    if os.environ.get("FAKE_RUN_LOG"): open(os.environ["FAKE_RUN_LOG"], "a", encoding="utf-8").write(json.dumps({{"db": db_name, "sid": sid, "cwd": os.getcwd(), "msgs": msgs}}) + "\\n")
    if pos[:1] == ["run"]: print(json.dumps({{"type": "text", "sessionID": sid or "ses_new", "part": {{"messageID": "m1", "text": "ok"}}}}))
else: sys.exit(2)
"""
class LaunchCarriesNewestOpenCodeSession(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix=".ak-test-oc-carry-", dir=REPO); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name); self.home, self.ws, self.out = self.root / "home", self.root / "work", self.root / "out"
        self.data, bin_dir = self.home / ".local/share/opencode", self.root / "bin"
        for d in (self.data, bin_dir, self.ws): d.mkdir(parents=True)
        fake = bin_dir / "opencode"; fake.write_text(FAKE_OPENCODE, encoding="utf-8"); fake.chmod(0o755)
        self.pf, self.rb = self.root / "prompt.md", self.root / "rules.md"; self.pf.write_text("Continue.\n", encoding="utf-8"); self.rb.write_text("Follow the task.\n", encoding="utf-8")
        self.log, self.run_log = self.root / "calls.jsonl", self.root / "runs.jsonl"; self.env = {"HOME": str(self.home), "PATH": f"{bin_dir}:/usr/bin:/bin", "FAKE_LOG": str(self.log), "FAKE_RUN_LOG": str(self.run_log)}
    def seed(self, name, sessions, encoding=None):
        with contextlib.closing(sqlite3.connect(self.data / name)) as c:
            if encoding: c.execute(f"PRAGMA encoding = '{encoding}'")
            c.executescript(SCHEMA)
            for sid, pid, folder, cr, upd, msg in sessions: c.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?, ?)", (sid, pid, folder, cr, upd)); c.execute("INSERT INTO session_message VALUES (?, ?, 'user', 1, ?, ?, ?)", (f"msg_{sid}_{upd}", sid, cr + 1, cr + 1, json.dumps({"text": msg})))
            c.commit()
    def dump(self, name, with_updated=False):
        if not (p := self.data / name).exists(): return {}
        with contextlib.closing(sqlite3.connect(f"{p.absolute().as_uri()}?mode=ro", uri=True)) as c:
            return {s: ((pid, d, cr, upd) if with_updated else (pid, d, cr)) + ([(tc, tu, json.loads(m)["text"]) for tc, tu, m in c.execute("SELECT time_created, time_updated, data FROM session_message WHERE session_id = ? ORDER BY seq", (s,))],)
                    for s, pid, d, cr, upd in c.execute("SELECT id, parent_id, directory, time_created, time_updated FROM session_v2")}
    def seed_pair(self, launch_rows=None, second_rows=None):
        for p in (*self.data.glob("*.db*"), self.log, self.run_log, *(self.out / n for n in ("events.jsonl", "final.md", "session_id", "stderr.log"))): p.unlink(missing_ok=True)
        self.seed("opencode-second.db", [(ROOT, None, "/gone/old", 100, 2000, "new root"), (CHILD, ROOT, "/gone/old", 110, 2000, "new child"), (GRAND, CHILD, "/gone/old", 120, 2000, "new grand")] if second_rows is None else second_rows)
        self.seed("opencode.db", [(ROOT, None, "/gone/a", 100, 1000, "old root"), (CHILD, ROOT, "/gone/a", 110, 1000, "old child")] if launch_rows is None else launch_rows)
    def run_turn(self, env=None, sid=ROOT, adapter=ADAPTER): return subprocess.run(["/bin/bash", adapter, "run", "acme/flash", "high", str(self.ws), str(self.pf), str(self.out), sid], capture_output=True, text=True, env={**self.env, **(env or {})}, stdin=subprocess.DEVNULL)
    def print_interactive(self, cwd): return subprocess.run(["/bin/bash", ADAPTER, "interactive", "acme/flash", "high", ROOT], capture_output=True, text=True, cwd=cwd, stdin=subprocess.DEVNULL, env={**self.env, "AGENTKIT_RULEBOOK": str(self.rb)})
    def calls(self): return [json.loads(ln)["argv"] for ln in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []
    def last_run(self): return json.loads(self.run_log.read_text(encoding="utf-8").splitlines()[-1])
    def outputs_clean(self): return all(not (p := self.out / n).exists() or p.read_text(encoding="utf-8") == "" for n in ("events.jsonl", "final.md", "session_id", "stderr.log"))
    def assert_carried_and_ran(self, before_second=None, check_stream=False):
        self.assertEqual(self.dump("opencode.db"), {ROOT: (None, str(self.ws), 100, [(101, 101, "new root")]), CHILD: (ROOT, str(self.ws), 110, [(111, 111, "new child")]), GRAND: (CHILD, str(self.ws), 120, [(121, 121, "new grand")])})
        self.assertEqual(self.last_run(), {"db": "opencode.db", "sid": ROOT, "cwd": str(self.ws), "msgs": ["new root"]})
        if before_second is not None: self.assertEqual(self.dump("opencode-second.db", True), before_second)
        if check_stream: self.assertTrue(any(json.loads(ln).get("type") == "text" and json.loads(ln).get("sessionID") == ROOT for ln in (self.out / "events.jsonl").read_text(encoding="utf-8").splitlines()))
    def test_run_carries_later_copy_with_child_and_grandchild(self):
        self.seed_pair(); before = self.dump("opencode-second.db", True); proc = self.run_turn(); self.assertEqual(proc.returncode, 0, proc.stderr); self.assert_carried_and_ran(before, check_stream=True)
        long_id = "ses_" + "a" * 252
        self.seed_pair(second_rows=[(long_id, None, "/gone/old", 100, 2000, "long new")], launch_rows=[(long_id, None, "/gone/a", 100, 1000, "long old")])
        proc = self.run_turn(sid=long_id); self.assertEqual((proc.returncode, self.last_run()["sid"], self.last_run()["msgs"]), (0, long_id, ["long new"]), proc.stderr)
    def test_failed_session_import_or_delete_exits_1_clears_outputs_and_retry_carries(self):
        self.seed_pair(); before = self.dump("opencode-second.db", True); self.out.mkdir(parents=True, exist_ok=True)
        for name, body in (("events.jsonl", '{"type":"text","sessionID":"stale"}\n'), ("final.md", "stale\n"), ("session_id", "ses_acmeOld00"), ("stderr.log", "old err\n")): (self.out / name).write_text(body, encoding="utf-8")
        failed = self.run_turn(env={"FAKE_FAIL_IMPORT": ROOT})
        self.assertEqual((failed.returncode, ROOT in failed.stderr, self.run_log.exists(), self.outputs_clean(), self.dump("opencode-second.db", True)), (1, True, False, True, before))
        retried = self.run_turn(); self.assertEqual(retried.returncode, 0, retried.stderr); self.assert_carried_and_ran(before, check_stream=True)
        self.seed_pair(); before_both = (self.dump("opencode.db", True), self.dump("opencode-second.db", True)); failed = self.run_turn(env={"FAKE_FAIL_DELETE": ROOT})
        self.assertEqual((failed.returncode, ROOT in failed.stderr, self.run_log.exists(), self.outputs_clean(), (self.dump("opencode.db", True), self.dump("opencode-second.db", True))), (1, True, False, True, before_both))
    def test_failed_descendant_import_runs_and_skips_below_it(self):
        self.seed_pair(); before = self.dump("opencode-second.db", True); proc = self.run_turn(env={"FAKE_FAIL_IMPORT": GRAND})
        self.assertEqual((proc.returncode, GRAND in proc.stderr, set(self.dump("opencode.db")), self.dump("opencode-second.db", True), self.last_run()), (0, True, {ROOT, CHILD}, before, {"db": "opencode.db", "sid": ROOT, "cwd": str(self.ws), "msgs": ["new root"]}), proc.stderr)
        self.seed_pair(); proc = self.run_turn(env={"FAKE_FAIL_IMPORT": CHILD}); self.assertEqual((proc.returncode, CHILD in proc.stderr, set(self.dump("opencode.db"))), (0, True, {ROOT}), proc.stderr)
        self.assertEqual(sum(a[:2] == ["session", "import"] for a in self.calls()), 2)
    def test_only_copy_grandchild_or_bad_ids_refuse_without_deleting(self):
        self.seed_pair(second_rows=[(ROOT, None, "/gone/old", 100, 2000, "new root"), (CHILD, ROOT, "/gone/old", 110, 2000, "new child")],
                       launch_rows=[(ROOT, None, "/gone/a", 100, 1000, "old root"), (CHILD, ROOT, "/gone/a", 110, 1000, "old child"), (GRAND, CHILD, "/gone/a", 120, 1000, "only grand")])
        before = self.dump("opencode.db", True); proc = self.run_turn()
        self.assertEqual((proc.returncode, GRAND in proc.stderr, self.run_log.exists(), self.outputs_clean(), self.dump("opencode.db", True)), (1, True, False, True, before))
        for dbn, sql, args in (("opencode-second.db", "INSERT INTO session_v2 VALUES ('bad-id', ?, '/gone/old', 130, 2000)", (ROOT,)), ("opencode-second.db", "INSERT INTO session_v2 VALUES (CAST(X'FF' AS TEXT), ?, '/gone/old', 130, 2000)", (ROOT,)), ("opencode-second.db", "UPDATE session_v2 SET parent_id = 'ses_bad-parent' WHERE id = ?", (ROOT,)), ("opencode.db", "UPDATE session_v2 SET parent_id = 'ses_bad-parent' WHERE id = ?", (ROOT,)), ("opencode-second.db", "UPDATE session_message SET data = CAST(X'FF' AS TEXT) WHERE session_id = ?", (CHILD,))):
            self.seed_pair()
            with contextlib.closing(sqlite3.connect(self.data / dbn)) as c, c: c.execute(sql, args)
            before = self.dump("opencode.db", True); proc = self.run_turn(); self.assertEqual((proc.returncode, bool(proc.stderr.strip()), self.run_log.exists(), self.dump("opencode.db", True)), (1, True, False, before))
        self.seed_pair()
        with contextlib.closing(sqlite3.connect(self.data / "opencode-second.db")) as c, c: c.execute("INSERT INTO session_message VALUES ('m_bad', ?, 'user', 2, 102, 102, CAST(X'FF' AS TEXT))", (ROOT,))
        proc = self.run_turn(); self.assertEqual((proc.returncode, self.last_run()["msgs"]), (0, ["old root"]), proc.stderr)
        self.seed_pair(second_rows=[(ROOT, None, "/gone/old", 100, 2000, "new root"), (CHILD, None, "/gone/old", 110, 2000, "new child")])
        with contextlib.closing(sqlite3.connect(self.data / "opencode-second.db")) as c, c: c.execute("INSERT INTO session_message VALUES ('m_sys', ?, 'system', 2, 112, 112, CAST(X'FF' AS TEXT))", (CHILD,)); c.execute("UPDATE session_message SET seq = CAST(X'FF' AS TEXT) WHERE session_id = ?", (CHILD,))
        proc = self.run_turn(); self.assertEqual((proc.returncode, self.last_run()["msgs"]), (0, ["new root"]), proc.stderr)
    def test_utf16_stray_late_symlink_cdpath_and_workspace_modules(self):
        self.seed_pair(second_rows=[]); (self.data / "opencode-second.db").unlink()
        self.seed("opencode-second.db", [(ROOT, None, "/gone/old", 100, 2000, "new root"), (CHILD, ROOT, "/gone/old", 110, 2000, "new child"), (GRAND, CHILD, "/gone/old", 120, 2000, "new grand")], encoding="UTF-16le")
        with contextlib.closing(sqlite3.connect(self.data / "opencode-second.db")) as c: self.assertTrue(c.execute("PRAGMA encoding").fetchone()[0].startswith("UTF-16"))
        before = self.dump("opencode-second.db", True); proc = self.run_turn(); self.assertEqual(proc.returncode, 0, proc.stderr); self.assert_carried_and_ran(before, check_stream=True)
        self.seed_pair(); before = self.dump("opencode-second.db", True); (self.data / "stray.db").write_text("not sqlite", encoding="utf-8"); (self.data / "loop.db").symlink_to("loop.db")
        with contextlib.closing(sqlite3.connect(self.data / "late.db")) as c, c: c.execute("CREATE TABLE session_v2 (id TEXT PRIMARY KEY, parent_id TEXT, time_updated INTEGER)"); c.execute("INSERT INTO session_v2 VALUES (?, NULL, 9000)", (ROOT,))
        marks = [self.root / "ran-json", self.root / "ran-sqlite3"]
        for mod, mark in zip(("json.py", "sqlite3.py"), marks): (self.ws / mod).write_text(f"open({str(mark)!r}, 'w').write('x')\n", encoding="utf-8")
        (self.ws / "agentkit.py").write_text("raise RuntimeError('ws')\n", encoding="utf-8")
        loc = self.root / "linked\n"; loc.mkdir(); (loc / "opencode.sh").symlink_to(ADAPTER); alias = self.root / "alias"; alias.symlink_to(loc, target_is_directory=True)
        proc = self.run_turn(env={"CDPATH": "."}, adapter=str(alias / "opencode.sh")); self.assertEqual(proc.returncode, 0, proc.stderr); self.assert_carried_and_ran(before, check_stream=True); self.assertEqual([m.exists() for m in marks], [False, False])
    def test_interactive_carries_when_run_not_when_printed(self):
        self.seed_pair(); before = self.dump("opencode-second.db", True); marks = [self.root / "ran-i-json", self.root / "ran-i-sqlite3"]
        for mod, mark in zip(("json.py", "sqlite3.py"), marks): (self.ws / mod).write_text(f"open({str(mark)!r}, 'w').write('x')\n", encoding="utf-8")
        printed = self.print_interactive(self.root); self.assertEqual((printed.returncode, self.log.exists(), self.run_log.exists(), self.dump("opencode.db")[ROOT][3]), (0, False, False, [(101, 101, "old root")]), printed.stderr)
        ran = subprocess.run(shlex.split(printed.stdout), capture_output=True, text=True, cwd=self.ws, env=self.env, stdin=subprocess.DEVNULL); self.assertEqual((ran.returncode, [m.exists() for m in marks]), (0, [False, False]), ran.stderr); self.assert_carried_and_ran(before)
    def test_newest_copy_in_launch_db_or_absent_makes_no_carry_calls(self):
        self.seed("opencode.db", [(ROOT, None, str(self.ws), 100, 3000, "latest"), (CHILD, ROOT, str(self.ws), 110, 3000, "latest child"), (GRAND, CHILD, str(self.ws), 120, 3000, "latest grand")])
        self.seed("opencode-second.db", [(ROOT, None, "/gone/old", 100, 2000, "older"), (CHILD, ROOT, "/gone/old", 110, 2000, "older child"), (GRAND, CHILD, "/gone/old", 120, 2000, "older grand")])
        printed = self.print_interactive(self.ws); ran = subprocess.run(shlex.split(printed.stdout), capture_output=True, text=True, cwd=self.ws, env=self.env, stdin=subprocess.DEVNULL); self.assertEqual((printed.returncode, ran.returncode), (0, 0), printed.stderr + ran.stderr); self.assertFalse(any(a[:1] == ["session"] for a in self.calls()))
        for sid in (ROOT, "ses_acmeAbsent99"):
            self.log.unlink(); proc = self.run_turn(sid=sid); self.assertEqual(proc.returncode, 0, proc.stderr); self.assertEqual(self.calls()[:next(i for i, a in enumerate(self.calls()) if a[:1] == ["run"])], [])
if __name__ == "__main__": unittest.main()
