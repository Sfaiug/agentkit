"""An OpenCode seat relaunched on its conversation with another model or effort switches it first.

Black-box: runs the command `adapters/opencode.sh interactive` prints with a fake `opencode` first
on PATH recording each call's arguments and `OPENCODE_*` env in order against a SQLite launch DB.
"""
import contextlib, json, shlex, sqlite3, subprocess, tempfile, unittest
from pathlib import Path

REPO, ADAPTER, SID = Path(__file__).resolve().parents[1], str(Path(__file__).resolve().parents[1] / "adapters/opencode.sh"), "ses_acmeSwitch01"
SCHEMA = ("PRAGMA journal_mode=WAL;CREATE TABLE IF NOT EXISTS session_v2 (id TEXT PRIMARY KEY, parent_id TEXT,"
          " directory TEXT NOT NULL, model TEXT, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL);")
ENV_KEYS = ("OPENCODE_DB", "OPENCODE_DISABLE_AUTOUPDATE", "OPENCODE_DISABLE_PROJECT_CONFIG",
            "OPENCODE_CONFIG_PROJECT_DISABLE", "OPENCODE_CONFIG_CONTENT")
FAKE_OPENCODE = f"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if args[:2] == ["auth", "list"]:
    print(json.dumps([{{"id": "opencode", "connections": [{{"type": "credential", "id": "cred_oc", "method": "key"}}]}}])); sys.exit(0)
if args[:2] == ["auth", "export"]:
    print(json.dumps([{{"id": "cred_oc", "integrationID": "opencode", "active": True, "value": {{"type": "key", "key": "k-dummy"}}}}])); sys.exit(0)
env = {{k: os.environ[k] for k in {ENV_KEYS!r} if k in os.environ}}
open(os.environ["FAKE_LOG"], "a", encoding="utf-8").write(json.dumps({{"argv": args, "env": env}}) + "\\n")
if args[:2] == ["api", "session.switchModel"] and os.environ.get("FAKE_SWITCH_RC"): sys.exit(int(os.environ["FAKE_SWITCH_RC"]))
"""


class OpencodeSeatRestartedOnAnotherModel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix=".ak-test-oc-switch-", dir=REPO); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name); self.home, self.ws = self.root / "home", self.root / "work"
        self.data, bin_dir = self.home / ".local/share/opencode", self.root / "bin"
        for d in (self.data, bin_dir, self.ws): d.mkdir(parents=True)
        fake = bin_dir / "opencode"; fake.write_text(FAKE_OPENCODE, encoding="utf-8"); fake.chmod(0o755)
        self.rb = self.root / "rules.md"; self.rb.write_text("Follow the task.\n", encoding="utf-8")
        self.log = self.root / "calls.jsonl"
        self.env = {"HOME": str(self.home), "PATH": f"{bin_dir}:/usr/bin:/bin",
                    "FAKE_LOG": str(self.log), "AGENTKIT_RULEBOOK": str(self.rb)}

    def seed(self, db_path, model, sid=SID, updated=1000):
        path = db_path if isinstance(db_path, Path) else self.data / db_path
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(path)) as conn, conn:
            conn.executescript(SCHEMA)
            conn.execute("INSERT OR REPLACE INTO session_v2 VALUES (?, NULL, ?, ?, ?, ?)",
                         (sid, str(self.ws), model, 100, updated))

    def launch(self, model="opencode/acme-second", effort="none", sid=SID, env=None):
        self.log.unlink(missing_ok=True); full_env = {**self.env, **(env or {})}
        printed = subprocess.run(["/bin/bash", ADAPTER, "interactive", model, effort, sid],
                                 capture_output=True, text=True, cwd=self.ws, env=full_env, stdin=subprocess.DEVNULL)
        self.assertEqual((printed.returncode, self.log.exists()), (0, False), printed.stderr)
        ran = subprocess.run(shlex.split(printed.stdout), capture_output=True, text=True, cwd=self.ws, env=full_env, stdin=subprocess.DEVNULL)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        return [json.loads(ln) for ln in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def assert_switch(self, call, expected_model, sid=SID):
        argv = call["argv"]
        self.assertEqual((argv[:2], "--standalone" in argv, argv[argv.index("--param") + 1], json.loads(argv[argv.index("-d") + 1])),
                         (["api", "session.switchModel"], True, f"sessionID={sid}", {"model": expected_model}))

    def assert_tui(self, call, sid=SID):
        self.assertEqual(call["argv"], ["--session", sid, "--standalone", "--auto"])

    def test_stored_different_model_switches_before_tui_with_tui_env(self):
        self.seed("opencode.db", json.dumps({"id": "acme-first", "providerID": "opencode", "variant": "max"}))
        calls = self.launch(); self.assertEqual(len(calls), 2, calls)
        self.assert_switch(calls[0], {"providerID": "opencode", "id": "acme-second", "variant": "none"})
        self.assert_tui(calls[1]); self.assertEqual(calls[0]["env"], calls[1]["env"]); self.assertNotIn("OPENCODE_DB", calls[0]["env"])

    def test_stored_same_model_and_variant_skips_switch(self):
        self.seed("opencode.db", json.dumps({"id": "acme-second", "providerID": "opencode", "variant": "none"}))
        calls = self.launch(); self.assertEqual(len(calls), 1, calls); self.assert_tui(calls[0])

    def test_failed_switch_still_starts_tui(self):
        self.seed("opencode.db", json.dumps({"id": "acme-first", "providerID": "opencode", "variant": "max"}))
        calls = self.launch(env={"FAKE_SWITCH_RC": "1"}); self.assertEqual(len(calls), 2, calls)
        self.assert_switch(calls[0], {"providerID": "opencode", "id": "acme-second", "variant": "none"}); self.assert_tui(calls[1])

    def test_effort_only_null_missing_and_empty_variant_edges(self):
        for stored in (json.dumps({"id": "acme-second", "providerID": "opencode", "variant": "max"}), None):
            self.seed("opencode.db", stored); calls = self.launch(); self.assertEqual(len(calls), 2, calls)
            self.assert_switch(calls[0], {"providerID": "opencode", "id": "acme-second", "variant": "none"}); self.assert_tui(calls[1])
        calls = self.launch(sid="ses_acmeAbsent99"); self.assertEqual(len(calls), 1, calls); self.assert_tui(calls[0], sid="ses_acmeAbsent99")
        for stored in ({"id": "acme-second", "providerID": "opencode"}, {"id": "acme-second", "providerID": "opencode", "variant": ""}):
            self.seed("opencode.db", json.dumps(stored)); calls = self.launch(effort=""); self.assertEqual(len(calls), 1, calls); self.assert_tui(calls[0])
        self.seed("opencode.db", json.dumps({"id": "acme-second", "providerID": "opencode", "variant": "max"}))
        calls = self.launch(effort=""); self.assertEqual(len(calls), 2, calls)
        self.assert_switch(calls[0], {"providerID": "opencode", "id": "acme-second"}); self.assert_tui(calls[1])
        self.assert_switch(self.launch(model="openrouter/acme/flash", effort="max")[0], {"providerID": "openrouter", "id": "acme/flash", "variant": "max"})
        self.assert_switch(self.launch(model="opencode/acme-second#low", effort="max")[0], {"providerID": "opencode", "id": "acme-second", "variant": "low"})

    def test_named_account_switches_its_own_database(self):
        self.seed("opencode.db", json.dumps({"id": "acme-second", "providerID": "opencode", "variant": "none"}), updated=100)
        self.seed("opencode-second.db", json.dumps({"id": "acme-first", "providerID": "opencode", "variant": "max"}), updated=200)
        calls = self.launch(env={"AGENTKIT_ACCOUNT": "second"}); self.assertEqual(len(calls), 2, calls)
        self.assert_switch(calls[0], {"providerID": "opencode", "id": "acme-second", "variant": "none"}); self.assert_tui(calls[1])
        self.assertEqual((calls[0]["env"].get("OPENCODE_DB"), calls[0]["env"]), ("opencode-second.db", calls[1]["env"]))

    def test_xdg_data_home_collapses_symlink_dotdot_lexically(self):
        logical, physical = self.root / "logical", self.root / "physical"
        (physical / "inner").mkdir(parents=True); logical.mkdir(); (logical / "link").symlink_to(physical / "inner")
        xdg = {"XDG_DATA_HOME": str(logical / "link/../data")}
        self.seed(logical / "data/opencode/opencode.db", json.dumps({"id": "acme-second", "providerID": "opencode", "variant": "none"}))
        self.seed(physical / "data/opencode/opencode.db", json.dumps({"id": "acme-first", "providerID": "opencode", "variant": "max"}))
        calls = self.launch(env=xdg); self.assertEqual(len(calls), 1, calls); self.assert_tui(calls[0])
        self.seed(logical / "data/opencode/opencode.db", json.dumps({"id": "acme-first", "providerID": "opencode", "variant": "max"}))
        self.seed(physical / "data/opencode/opencode.db", json.dumps({"id": "acme-second", "providerID": "opencode", "variant": "none"}))
        calls = self.launch(env=xdg); self.assertEqual(len(calls), 2, calls)
        self.assert_switch(calls[0], {"providerID": "opencode", "id": "acme-second", "variant": "none"}); self.assert_tui(calls[1])


if __name__ == "__main__":
    unittest.main()
