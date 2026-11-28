"""An OpenCode seat whose turn fails tells ak `StopFailure`, and its look settles it without a tick.

OpenCode's seat plugin (`hooks/opencode-seat/index.js`) maps `session.execution.failed` to
`StopFailure` (with the session id and background work `Stop` carries), and `adapters/opencode.toml`
marks `StopFailure` `failed`.  `watch.hook_look` settles the seat's account under a failed event at
once rather than waiting up to three minutes for the tick (26 Nov 2026, OpenCode 2.4.2 against a
loopback 429 FreeUsageLimitError).  Black-box, no tick run, on the seat and screen
`tests/test_key_opencode_free_limit_waits.py` builds.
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
TOKEN = "c" * 32
SESSION = "ses_0fa1c2d3e4ffAcmeFreeLimit"
CHILD = "ses_0fa1c2d3e4ffAcmeChild1"
RETRY_MS = 38_272_000
LIMIT = "You've used today's free messages. They reset at 1:22 AM · 10/31/2026."
FREE = ("Free usage limit reached. Connect a provider or subscribe to OpenCode Go to keep going,"
        " or switch models.")
MESSAGES = """CREATE TABLE `session_message` (
          `id` text PRIMARY KEY,
          `session_id` text NOT NULL,
          `type` text NOT NULL,
          `seq` integer NOT NULL,
          `time_created` integer NOT NULL,
          `time_updated` integer NOT NULL,
          `data` text NOT NULL
        )"""
KV = """CREATE TABLE `kv` (
          `key` text PRIMARY KEY,
          `value` text NOT NULL,
          `time_created` integer NOT NULL,
          `time_updated` integer NOT NULL
        )"""
SESSIONS = """CREATE TABLE `session_v2` (
          `id` text PRIMARY KEY,
          `project_id` text NOT NULL,
          `parent_id` text,
          `slug` text NOT NULL,
          `directory` text NOT NULL,
          `version` text NOT NULL,
          `time_created` integer NOT NULL,
          `time_updated` integer NOT NULL
        )"""
SHELL = {"id": "sh_0fa1c2d3e4ffAcmeBuild", "notificationID": "msg_0fa1c2d3e4ffAcmeShell",
         "recovery": {"kind": "shell", "sessionID": SESSION, "shellID": "sh_0fa1c2d3e4ffAcmeBuild",
                      "command": "make acme"}, "status": "running"}
SUBAGENT = {"id": CHILD, "notificationID": "msg_0fa1c2d3e4ffAcmeAgent",
            "recovery": {"kind": "subagent", "parentSessionID": SESSION,
                         "childSessionID": CHILD, "agent": "general",
                         "description": "Check the acme parser"}, "status": "running"}
# node:sqlite as Bun offers it, reading through Python's sqlite3, for a Node without its own
SQLITE = r"""
import { spawnSync } from "node:child_process";
const READ = `import json, sqlite3, sys
db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
db.row_factory = sqlite3.Row
print(json.dumps([dict(row) for row in db.execute(sys.argv[2], json.loads(sys.argv[3]))]))`;
export class DatabaseSync {
  constructor(file, options) {
    if (!options?.readOnly) throw new Error("the plugin only reads");
    this.file = file;
  }
  prepare(sql) {
    const all = (...params) => {
      const run = spawnSync(process.env.FAKE_PYTHON,
        ["-c", READ, this.file, sql, JSON.stringify(params)], { encoding: "utf8" });
      if (run.status !== 0) throw new Error(run.stderr);
      return JSON.parse(run.stdout);
    };
    return { all, get: (...params) => all(...params)[0] };
  }
  close() {}
}
"""
DRIVER = r"""
import { register } from "node:module";
import { pathToFileURL } from "node:url";
const [plugin, sqlite, type, sid] = process.argv.slice(1);
if (!await import("node:sqlite").then(() => true, () => false)) {
  const url = JSON.stringify(pathToFileURL(sqlite).href);
  register("data:text/javascript," + encodeURIComponent(`export async function resolve(name,
    c, next) { return name === "node:sqlite" ? { url: ${url}, shortCircuit: true }
      : next(name, c); }`));
}
const seat = (await import(pathToFileURL(plugin).href)).default;
let done;
const drained = new Promise((resolve) => { done = resolve; });
const events = [{ type, data: { sessionID: sid } }];
const ctx = { session: { get: async () => ({}) },
  event: { subscribe: async function* () { yield* events; done(); } } };
const stop = await seat.setup(ctx);
await drained;
stop();
"""
TRANSLATE = r"""
import { pathToFileURL } from "node:url";
const { seatFact } = await import(pathToFileURL(process.argv[1]).href);
const [type, sid] = process.argv.slice(2);
console.log(JSON.stringify(seatFact({ type, data: { sessionID: sid } })));
"""


@unittest.skipUnless(NODE and REAL_TMUX, "no node or no tmux installed")
class OpencodeTellsAkOfAFailedTurn(unittest.TestCase):
    def build_seat(self, *jobs):
        """An OpenCode seat whose record ends on a free-limit refusal and whose pane draws it,
        holding `jobs` in opencode.db's kv table."""
        home = Home()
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
        conn = sqlite3.connect(db)      # held open, as OpenCode holds it while it runs
        self.addCleanup(conn.close)
        with conn:
            conn.execute(MESSAGES)
            conn.execute(KV)
            conn.execute(SESSIONS)
            conn.executemany(
                "INSERT INTO session_v2 VALUES (?, 'prj_acme', ?, ?, ?, '2.4.2', 0, 0)",
                [(SESSION, None, "acme", "/acme"), (CHILD, SESSION, "acme-child", "/acme")])
            for seq, (kind, data) in enumerate([
                    ("user", {"text": "Rename the acme report."}),
                    ("assistant", {"content": [], "finish": "error", "error": error}),
                    ("idle", {"outcome": "failed", "error": error})]):
                at = failed - 2 + seq
                conn.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                             (f"msg_0fa1c2d3e4ffFree{seq}", SESSION, kind, seq, at, at,
                              json.dumps({"time": {"created": at}, **data})))
            at = int(now * 1000) + 60_000
            conn.executemany("INSERT INTO kv VALUES (?, ?, ?, ?)", [
                (f"job.background/{job['notificationID']}", json.dumps(job), at, at)
                for job in jobs])
        home.write(f".agentkit/state/opencode-launch-{TOKEN}/session", SESSION)
        screen = (FIXTURES / "opencode-stall-pane.txt").read_text().replace(
            "Error: 429 Too Many Requests", LIMIT)
        seat = Seat(home, "acme", model="flash", screen=screen,
                    record={"opencode_launch": TOKEN, "launched": now - 600})
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now,
            "providers": {"opencode": {"provider": "opencode", "meters": [], "resets": 0}}})
        tty = home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip()
        os.utime(tty, (now - 600, now - 600))
        reset = time.strftime("%Y-%m-%d %H:%M", time.gmtime(failed / 1000 + RETRY_MS / 1000))
        return home, seat, conn, reset

    def emit(self, home, seat, event_type, sid=SESSION, *, pane=True):
        """Run the OpenCode seat plugin on one event (feeding hooks/seat-state.sh), draining any
        background look it starts; return the standing hook fact."""
        fake = home.root / "sqlite.mjs"
        fake.write_text(SQLITE)
        env = _env(home, "acme", seat if pane else None, {"FAKE_PYTHON": sys.executable})
        end, held = os.pipe()
        try:
            done = home.run(NODE, "--input-type=module", "-e", DRIVER,
                            str(ROOT / "hooks/opencode-seat/index.js"), str(fake), event_type, sid,
                            env=env, keep=(held,))
        finally:
            os.close(held)
        _drained(end)
        self.assertEqual(done.code, 0, done.err)
        return json.loads((home.path / ".agentkit/state/hook-acme.json").read_text())

    def look(self, home, seat):
        """Run the look a seat's wrapper starts (`agentkit/looker.py` with the seat's name)."""
        done = home.run(sys.executable, str(ROOT / "agentkit/looker.py"), "acme", input="",
                        env=_env(home, "acme", seat, None))
        self.assertEqual(done.code, 0, done.err)

    def test_failed_execution_settles_free_limit_without_a_tick(self):
        home, seat, _, reset = self.build_seat()
        fact = self.emit(home, seat, "session.execution.failed")
        self.assertEqual((fact["event"], fact["kind"]), ("StopFailure", ""))
        self.look(home, seat)
        why = home.ak("orch", "why", "acme")
        self.assertEqual(why.code, 0, why.err)
        self.assertIn(f"opencode out of usage until {reset}", why.out)
        self.assertEqual(seat.typed(), "")

    def test_plugin_maps_failed_and_succeeded_with_session_and_background_work(self):
        plugin = str(ROOT / "hooks/opencode-seat/index.js")
        home, seat, conn, _ = self.build_seat(SHELL, SUBAGENT)
        for event_type, want in (("session.execution.failed", "StopFailure"),
                                 ("session.execution.succeeded", "Stop")):
            with self.subTest(event=event_type):
                done = home.run(NODE, "--input-type=module", "-e", TRANSLATE,
                                plugin, event_type, SESSION)
                self.assertEqual(done.code, 0, done.err)
                self.assertEqual(json.loads(done.out),
                                 {"hook_event_name": want, "session_id": SESSION})
                fact = self.emit(home, seat, event_type, pane=False)
                self.assertEqual((fact["event"], fact["kind"], fact["holds"]),
                                 (want, "background", ["shell", "subagent"]))
        # A subagent's own failure does not replace the seat's standing fact.
        before = self.emit(home, seat, "session.execution.failed", pane=False)
        after = self.emit(home, seat, "session.execution.failed", sid=CHILD, pane=False)
        self.assertEqual(after, before)
        # Once background work ends, a subsequent StopFailure holds none of it.
        with conn:
            conn.execute("DELETE FROM kv")
        cleared = self.emit(home, seat, "session.execution.failed", pane=False)
        self.assertEqual((cleared["event"], cleared["kind"]), ("StopFailure", ""))
        self.assertNotIn("holds", cleared)

    def test_answered_turn_stop_does_not_read_out_of_usage(self):
        home, seat, _, _ = self.build_seat()
        fact = self.emit(home, seat, "session.execution.succeeded")
        self.assertEqual((fact["event"], fact["kind"]), ("Stop", ""))
        self.look(home, seat)
        why = home.ak("orch", "why", "acme")
        self.assertEqual(why.code, 0, why.err)
        self.assertNotIn("out of usage", why.out)
        self.assertEqual(seat.typed(), "")


if __name__ == "__main__":
    unittest.main()
