"""An OpenCode seat whose turn fails tells ak `StopFailure`, and its look settles it without a tick.

OpenCode's seat plugin (`hooks/opencode-seat/index.js`) maps `session.execution.failed` to
`StopFailure` with the session id and background work `Stop` carries, and `adapters/opencode.toml`
marks it `failed` so `watch.hook_look` settles the seat at once (26 Nov 2026, OpenCode 2.4.2).
Black-box, no tick run, on the seat and screen `tests/test_key_opencode_free_limit_waits.py` builds.
"""

import json
import os
import shutil
import socket
import sqlite3
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import FIXTURES, Seat
from fixtures.hookdrive import ROOT, _drained, _env

NODE = shutil.which("node")
TOKEN, SESSION, CHILD = "c" * 32, "ses_0fa1c2d3e4ffAcmeFreeLimit", "ses_0fa1c2d3e4ffAcmeChild1"
RETRY_MS = 38_272_000
LIMIT = "You've used today's free messages. They reset at 1:22 AM · 10/31/2026."
FREE = ("Free usage limit reached. Connect a provider or subscribe to OpenCode Go to keep going,"
        " or switch models.")
SCHEMA = """
CREATE TABLE `session_message` (`id` text PRIMARY KEY, `session_id` text NOT NULL,
  `type` text NOT NULL, `seq` integer NOT NULL, `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL, `data` text NOT NULL);
CREATE TABLE `kv` (`key` text PRIMARY KEY, `value` text NOT NULL,
  `time_created` integer NOT NULL, `time_updated` integer NOT NULL);
CREATE TABLE `session_v2` (`id` text PRIMARY KEY, `project_id` text NOT NULL, `parent_id` text,
  `slug` text NOT NULL, `directory` text NOT NULL, `version` text NOT NULL,
  `time_created` integer NOT NULL, `time_updated` integer NOT NULL);
"""
SHELL = {"id": "sh_0fa1c2d3e4ffAcmeBuild", "notificationID": "msg_0fa1c2d3e4ffAcmeShell",
         "recovery": {"kind": "shell", "sessionID": SESSION, "shellID": "sh_0fa1c2d3e4ffAcmeBuild",
                      "command": "make acme"}, "status": "running"}
SUBAGENT = {"id": CHILD, "notificationID": "msg_0fa1c2d3e4ffAcmeAgent",
            "recovery": {"kind": "subagent", "parentSessionID": SESSION, "childSessionID": CHILD,
                         "agent": "general", "description": "Check the acme parser"},
            "status": "running"}
# node:sqlite as Bun offers it, reading through Python's sqlite3, for a Node without its own
SQLITE = r"""import { spawnSync } from "node:child_process";
const READ = `import json, sqlite3, sys
db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True); db.row_factory = sqlite3.Row
print(json.dumps([dict(r) for r in db.execute(sys.argv[2], json.loads(sys.argv[3]))]))`;
export class DatabaseSync {
  constructor(file, o) { if (!o?.readOnly) throw new Error("read-only"); this.file = file; }
  prepare(sql) {
    const all = (...p) => {
      const r = spawnSync(process.env.FAKE_PYTHON, ["-c", READ, this.file, sql, JSON.stringify(p)], { encoding: "utf8" });
      if (r.status !== 0) throw new Error(r.stderr);
      return JSON.parse(r.stdout);
    };
    return { all, get: (...p) => all(...p)[0] };
  }
  close() {}
}"""
DRIVER = r"""import { register } from "node:module";
import { pathToFileURL } from "node:url";
const [plugin, sqlite, type, sid] = process.argv.slice(1);
if (!await import("node:sqlite").then(() => true, () => false)) {
  const url = JSON.stringify(pathToFileURL(sqlite).href);
  register("data:text/javascript," + encodeURIComponent(`export async function resolve(n, c, next) {
    return n === "node:sqlite" ? { url: ${url}, shortCircuit: true } : next(n, c); }`));
}
const mod = await import(pathToFileURL(plugin).href);
const event = { type, data: { sessionID: sid } };
let done; const drained = new Promise((r) => { done = r; });
const stop = await mod.default.setup({ session: { get: async () => ({}) },
  event: { subscribe: async function* () { yield event; done(); } } });
await drained; stop();
console.log(JSON.stringify(mod.seatFact(event)));"""


@unittest.skipUnless(NODE and REAL_TMUX, "no node or no tmux installed")
class OpencodeTellsAkOfAFailedTurn(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        with socket.socket() as probe:     # a port nobody listens on: no provider is reached
            probe.bind(("127.0.0.1", 0))
            dead = f"http://127.0.0.1:{probe.getsockname()[1]}"
        home.env.update(https_proxy=dead, HTTPS_PROXY=dead)
        akconfig.write(home, {"flash": {"harness": "opencode", "provider": "opencode",
                                        "model": "opencode/deepseek-v4.1-flash-free"}})
        now = time.time()
        failed = int(now * 1000) - 60_000
        error = {"type": "provider.free-limit", "status": 429, "message": FREE,
                 "retryAfterMs": RETRY_MS}
        db = home.path / ".local/share/opencode/opencode.db"
        db.parent.mkdir(parents=True)
        self.conn = sqlite3.connect(db)     # held open, as OpenCode holds it while it runs
        self.addCleanup(self.conn.close)
        with self.conn:
            self.conn.executescript(SCHEMA)
            self.conn.executemany(
                "INSERT INTO session_v2 VALUES (?, 'prj_acme', ?, ?, ?, '2.4.2', 0, 0)",
                [(SESSION, None, "acme", "/acme"), (CHILD, SESSION, "acme-child", "/acme")])
            for seq, (kind, data) in enumerate([
                    ("user", {"text": "Rename the acme report."}),
                    ("assistant", {"content": [], "finish": "error", "error": error}),
                    ("idle", {"outcome": "failed", "error": error})]):
                at = failed - 2 + seq
                self.conn.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                                  (f"msg_0fa1c2d3e4ffFree{seq}", SESSION, kind, seq, at, at,
                                   json.dumps({"time": {"created": at}, **data})))
        home.write(f".agentkit/state/opencode-launch-{TOKEN}/session", SESSION)
        screen = (FIXTURES / "opencode-stall-pane.txt").read_text().replace(
            "Error: 429 Too Many Requests", LIMIT)
        self.seat = Seat(home, "acme", model="flash", screen=screen,
                         record={"opencode_launch": TOKEN, "launched": now - 600})
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now,
            "providers": {"opencode": {"provider": "opencode", "meters": [], "resets": 0}}})
        tty = home.tmux("display-message", "-p", "-t", self.seat.pane, "#{pane_tty}").out.strip()
        os.utime(tty, (now - 600, now - 600))
        self.sqlite = home.root / "sqlite.mjs"
        self.sqlite.write_text(SQLITE)
        self.reset = time.strftime("%Y-%m-%d %H:%M", time.gmtime(failed / 1000 + RETRY_MS / 1000))

    def set_jobs(self, *jobs):
        at = int(time.time() * 1000) + 60_000
        with self.conn:
            self.conn.execute("DELETE FROM kv")
            self.conn.executemany("INSERT INTO kv VALUES (?, ?, ?, ?)", [
                (f"job.background/{job['notificationID']}", json.dumps(job), at, at)
                for job in jobs])

    def emit(self, event_type, sid=SESSION, *, pane=True):
        """Run the OpenCode seat plugin on one event (feeding hooks/seat-state.sh), draining any
        background look it starts; return `(seatFact output, standing hook fact)`."""
        env = _env(self.home, "acme", self.seat if pane else None, {"FAKE_PYTHON": sys.executable})
        end, held = os.pipe()
        try:
            done = self.home.run(NODE, "--input-type=module", "-e", DRIVER,
                                 str(ROOT / "hooks/opencode-seat/index.js"), str(self.sqlite),
                                 event_type, sid, env=env, keep=(held,))
        finally:
            os.close(held)
        _drained(end)
        self.assertEqual(done.code, 0, done.err)
        fact = json.loads((self.home.path / ".agentkit/state/hook-acme.json").read_text())
        return json.loads(done.out.splitlines()[-1]), fact

    def why_after(self, event_type):
        """Hear `event_type` in the seat's pane, run the wrapper look, and read `ak orch why`."""
        _, fact = self.emit(event_type)
        look = self.home.run(sys.executable, str(ROOT / "agentkit/looker.py"), "acme", input="",
                             env=_env(self.home, "acme", self.seat, None))
        self.assertEqual(look.code, 0, look.err)
        why = self.home.ak("orch", "why", "acme")
        self.assertEqual(why.code, 0, why.err)
        return fact, why.out

    def test_failed_execution_settles_free_limit_without_a_tick(self):
        fact, out = self.why_after("session.execution.failed")
        self.assertEqual((fact["event"], fact["kind"]), ("StopFailure", ""))
        self.assertIn(f"opencode out of usage until {self.reset}", out)
        self.assertEqual(self.seat.typed(), "")

    def test_plugin_maps_failed_and_succeeded_with_session_and_background_work(self):
        self.set_jobs(SHELL, SUBAGENT)
        for event_type, want in (("session.execution.succeeded", "Stop"),
                                 ("session.execution.failed", "StopFailure")):
            with self.subTest(event=event_type):
                mapped, fact = self.emit(event_type, pane=False)
                self.assertEqual(mapped, {"hook_event_name": want, "session_id": SESSION})
                self.assertEqual((fact["event"], fact["kind"], fact["holds"]),
                                 (want, "background", ["shell", "subagent"]))
        # A subagent's own failure does not replace the seat's standing fact.
        _, after = self.emit("session.execution.failed", sid=CHILD, pane=False)
        self.assertEqual(after, fact)
        # A bare StopFailure (no job list) replaces an earlier at_prompt Stop while keeping held
        # work, and a following subagent failure keeps its words rather than overwriting it.
        self.set_jobs(SHELL)
        _, prev = self.emit("session.execution.succeeded", pane=False)
        self.assertEqual((prev["event"], prev["kind"], prev["holds"]), ("Stop", "", ["shell"]))
        hook = str(ROOT / "hooks/seat-state.sh")
        for payload in ({"hook_event_name": "StopFailure", "error": "rate_limit",
                         "last_assistant_message": LIMIT},
                        {"hook_event_name": "StopFailure", "error": "server_error",
                         "agent_id": "a1", "agent_type": "Explore"}):
            done = self.home.run("bash", hook, input=json.dumps(payload),
                                 env=_env(self.home, "acme", None, None))
            self.assertEqual(done.code, 0, done.err)
        kept = json.loads((self.home.path / ".agentkit/state/hook-acme.json").read_text())
        self.assertEqual((kept["event"], kept["text"], kept["holds"]),
                         ("StopFailure", LIMIT, ["shell"]))
        # Once background work ends, a subsequent StopFailure holds none of it.
        self.set_jobs()
        _, cleared = self.emit("session.execution.failed", pane=False)
        self.assertEqual((cleared["event"], cleared["kind"]), ("StopFailure", ""))
        self.assertNotIn("holds", cleared)

    def test_answered_turn_stop_does_not_read_out_of_usage(self):
        fact, out = self.why_after("session.execution.succeeded")
        self.assertEqual((fact["event"], fact["kind"]), ("Stop", ""))
        self.assertNotIn("out of usage", out)
        self.assertEqual(self.seat.typed(), "")


if __name__ == "__main__":
    unittest.main()
