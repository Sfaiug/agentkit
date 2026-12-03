"""An OpenCode seat relaunched on its conversation is typed its line, with no launch prompt.

OpenCode 2.4.3 leaves `--prompt` unsent in the composer when paired with `--session`, so
`adapters/opencode.toml` declares no `[launch] first_prompt` and `adapters/opencode.sh` passes no
`--prompt`.  Black-box (`AK_BIN`, tests/fixtures/akbin.py), on the fixtures
tests/test_key_a_seat_its_look_moved_is_told_to_go_on.py builds its Muse seat with, running no tick.
"""

import contextlib, json, os, shlex, sqlite3, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import BOXED, REAL_TMUX, Home, rerun_boxed
from fixtures.akpane import compose
from fixtures.akseat import FIXTURES, PANE
from fixtures.akterm import Terminal
from fixtures.hookdrive import ROOT, _drained
from test_key_a_limit_menu_is_dismissed import FINE
from test_key_a_seat_its_look_moved_is_told_to_go_on import ACCOUNT_LINE

SID = "ses_0fa1c2d3e4ffAcmeMove01"
SCHEMA = ("PRAGMA journal_mode=WAL;"
          "CREATE TABLE IF NOT EXISTS session_v2 (id TEXT PRIMARY KEY, parent_id TEXT, directory TEXT NOT NULL, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL);"
          "CREATE TABLE IF NOT EXISTS session_message (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, type TEXT NOT NULL, seq INTEGER NOT NULL, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL, data TEXT NOT NULL);")
FAKE_OPENCODE = """#!/usr/bin/env python3
import contextlib, json, os, sqlite3, sys, time
from pathlib import Path
args = sys.argv[1:]
db = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "opencode" / os.environ.get("OPENCODE_DB", "opencode.db")
if args[:2] == ["auth", "list"]: print(json.dumps([{"id": "acme", "connections": [{"type": "credential"}]}] if db.exists() else []))
elif args[:2] == ["auth", "export"]: print(json.dumps([{"id": "cred_acme", "integrationID": "acme", "active": True, "value": {"type": "key", "key": "second-key"}}] if db.exists() else []))
elif args[:2] == ["session", "export"]:
    with contextlib.closing(sqlite3.connect(f"{db.absolute().as_uri()}?mode=ro", uri=True)) as c:
        c.row_factory = sqlite3.Row; row = c.execute("SELECT * FROM session_v2 WHERE id = ?", (args[-1],)).fetchone()
        if not row: sys.exit(1)
        msgs = [dict(r) for r in c.execute("SELECT * FROM session_message WHERE session_id = ? ORDER BY seq", (args[-1],))]
    print(json.dumps({"info": {"id": row["id"], "parentID": row["parent_id"], "directory": row["directory"], "time": {"created": row["time_created"], "updated": row["time_updated"]}}, "messages": msgs}))
elif args[:2] == ["session", "import"]:
    doc = json.loads(Path(args[-1]).read_text(encoding="utf-8")); info = doc["info"]; db.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(db)) as c:
        c.executescript(SCHEMA)
        if not c.execute("SELECT 1 FROM session_v2 WHERE id = ?", (info["id"],)).fetchone():
            c.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?, ?)", (info["id"], info.get("parentID"), args[args.index("--directory") + 1] if "--directory" in args else os.getcwd(), info["time"]["created"], int(time.time() * 1000)))
            c.executemany("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)", [(m["id"], info["id"], m["type"], m["seq"], m["time_created"], m["time_updated"], m["data"]) for m in doc["messages"]]); c.commit()
elif "--auto" in args:
    rec = {"argv": args, "db": os.environ.get("OPENCODE_DB", ""), "env": {k: os.environ.get(k, "") for k in ("TMUX", "TMUX_PANE", "AGENTKIT_SESSION", "AGENTKIT_OPENCODE_RECEIPT")}}
    out = Path(ROOT_DIR) / f"argv-{os.environ.get('AGENTKIT_SESSION', 'acme')}.json"
    out.write_text(json.dumps(rec)); open(f"{out}.launches", "a").write(json.dumps(rec) + "\\n")
    os.execv(PYTHON, [PYTHON, PANE_PY, f"{ROOT_DIR}/screen.txt", f"{ROOT_DIR}/{os.environ['AGENTKIT_SESSION']}.typed", "┃  Ask anything…"])
else: sys.exit(2)
"""


def ready(home, argv, term, name="acme"):
    """Wait until fake opencode wrote its launch record and drew its empty composer."""
    deadline = time.monotonic() + 60
    while True:
        if argv.exists():
            try: loaded = json.loads(argv.read_text())
            except ValueError: loaded = None
            screen = home.tmux("capture-pane", "-p", "-t", f"={name}:").out
            if loaded is not None and "Ask anything" in screen and "ctrl+p commands" in screen: return loaded
        if time.monotonic() > deadline: raise AssertionError(f"opencode never drew its prompt:\n{term.screen()}")
        time.sleep(0.05)


def fire(home, env, payload):
    """Send one seat-state event as OpenCode's plugin sends it, waiting for its look to end."""
    end, held = os.pipe()
    try:
        done = home.run("bash", str(ROOT / "hooks/seat-state.sh"), input=json.dumps(payload), env={k: v for k, v in env.items() if v}, keep=(held,))
        assert done.code == 0, done.err
    finally: os.close(held)
    _drained(end)


class AnOpenCodeSeatRelaunchedOnItsConversationIsTypedItsLine(unittest.TestCase):
    @unittest.skipUnless(BOXED and REAL_TMUX, "no tmux, or no bwrap able to box the test here")
    def test_an_opencode_seat_moved_by_its_look_is_relaunched_once_without_prompt_and_typed_once(self):
        with Home() as home:
            home.env["AK_HOST_READINGS"] = json.dumps(FINE)
            akconfig.write(home, {"flash": {"harness": "opencode", "provider": "acme", "model": "acme/flash", "effort": "high"}},
                           providers={"acme": {"mode": "subscription", "accounts": ["default", "second"]}})
            home.fake("opencode", FAKE_OPENCODE.replace("SCHEMA", repr(SCHEMA)).replace("ROOT_DIR", repr(str(home.root)))
                      .replace("PYTHON", repr(sys.executable)).replace("PANE_PY", repr(str(PANE))))
            (home.root / "screen.txt").write_text((FIXTURES / "opencode-prompt-pane.txt").read_text())
            home.write(".config/opencode/opencode.json", {"provider": {"acme": {"options": {"apiKey": "acme-key"}}}})
            data = home.path / ".local/share/opencode"; data.mkdir(parents=True)
            for name in ("opencode.db", "opencode-second.db"):
                with contextlib.closing(sqlite3.connect(data / name)) as conn, conn: conn.executescript(SCHEMA)
            now = time.time()
            reading = {"provider": "acme", "error": None, "fetched_at": now, "meters": [], "none": "no meter"}
            for cache in ("usage-acme-probe.json", "usage-acme.second-probe.json"): home.write(f".agentkit/state/{cache}", reading)
            home.write(".agentkit/state/usage.json", {"fetched_at": now, "reset_checked_at": now, "providers": {"acme": {**reading, "accounts": {"default": reading, "second": reading}}}})
            home.write(".agentkit/state/gc.json", {"started_at": now})
            argv = home.root / "argv-acme.json"
            term = Terminal(home, "orch", "acme", "--model", "flash", "--workers", "flash", size=(120, 40))
            first = ready(home, argv, term)
            (Path(first["env"]["AGENTKIT_OPENCODE_RECEIPT"]) / "session").write_text(SID)
            at = int(time.time() * 1000) - 5_000
            err = {"type": "provider.quota", "status": 429, "message": "You've hit your usage limit.", "retryAfterMs": 3_600_000}
            with contextlib.closing(sqlite3.connect(data / "opencode.db")) as conn, conn:
                conn.execute("INSERT INTO session_v2 VALUES (?, NULL, ?, ?, ?)", (SID, str(home.path), at, at))
                for seq, (kind, body) in enumerate((("user", {"text": "go"}), ("idle", {"outcome": "failed", "error": err})), 1):
                    conn.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)", (f"msg_{seq}", SID, kind, seq, at + seq, at + seq, json.dumps(body)))
            argv.unlink()
            fire(home, first["env"], {"hook_event_name": "UserPromptSubmit", "session_id": SID, "prompt": "go"})
            fire(home, first["env"], {"hook_event_name": "StopFailure", "session_id": SID})
            ready(home, argv, term)
            lines_file, watch_state = home.root / "acme.typed.lines", home.path / ".agentkit/state/watch.json"
            log, deadline = home.path / ".agentkit/tmp/watch.log", time.monotonic() + 60
            while True:
                lines = [json.loads(r) for r in lines_file.read_text().splitlines() if r] if lines_file.exists() else []
                try: tick = json.loads(watch_state.read_text()).get("tick") or {}
                except (OSError, ValueError): tick = {}
                if lines and tick.get("ended_at"): break
                self.assertLess(time.monotonic(), deadline, log.read_text(errors="replace") if log.exists() else "no watch.log")
                time.sleep(0.1)
            launches = [json.loads(r) for r in (home.root / "argv-acme.json.launches").read_text().splitlines()]
            self.assertEqual(len(launches), 2, launches)
            self.assertEqual((launches[1]["db"], launches[1]["argv"]), ("opencode-second.db", ["--session", SID, "--standalone", "--auto"]))
            self.assertEqual(json.loads((home.path / ".agentkit/state/session-acme.json").read_text()).get("account"), "second")
            done = home.ak("usage", "--json")
            self.assertEqual(done.code, 0, done.out + done.err)
            accounts = json.loads(done.out)["providers"]["acme"]["accounts"]
            self.assertEqual({k: bool(v.get("exhausted")) for k, v in accounts.items()}, {"default": True, "second": False})
            self.assertEqual(lines, [ACCOUNT_LINE])
            typed = (home.root / "acme.typed").read_bytes()
            self.assertEqual(compose(typed.decode("utf-8", errors="replace"))[:2], ("", [ACCOUNT_LINE]))
            self.assertEqual((typed.count(ACCOUNT_LINE.encode()), typed.count(b"\r") + typed.count(b"\n")), (1, 1), typed)

    def test_interactive_hands_opencode_no_prompt_when_first_prompt_is_set(self):
        with Home() as home:
            recorded = home.root / "recorded-argv.json"
            home.fake("opencode", f"#!/usr/bin/env python3\nimport json, sys\njson.dump(sys.argv[1:], open({str(recorded)!r}, 'w'))\n")
            rules = home.write("rules.md", "Follow the task.\n")
            env = {"AGENTKIT_RULEBOOK": str(rules), "AGENTKIT_FIRST_PROMPT": ACCOUNT_LINE}
            printed = home.run("bash", str(ROOT / "adapters/opencode.sh"), "interactive", "acme/flash", "high", SID, env=env)
            self.assertEqual(printed.code, 0, printed.err)
            ran = home.run(*shlex.split(printed.out), env=env)
            self.assertEqual(ran.code, 0, ran.out + ran.err)
            self.assertEqual(json.loads(recorded.read_text()), ["--session", SID, "--standalone", "--auto"])


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()
