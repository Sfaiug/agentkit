"""An answered OpenCode turn's Stop carries its last text so `turn_end.unpark` clears a wrong parking.

Black-box: the plugin beside `AK_BIN` (or `AK_ROOT`) runs under `node` with a fake `ctx` handing it
OpenCode 2.4.2's events in order, driving `hooks/seat-state.sh` against an OpenCode seat whose login
is parked for a refusal no meter shows; what stays parked is read back from `ak usage --json`.
"""

from contextlib import closing
import json, os, shutil, sqlite3, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.hookdrive import ROOT, _drained

NODE = shutil.which("node")
TESTS = Path(__file__).resolve().parent
SID, OTHER = "ses_1", "ses_2"
SCHEMA = """
CREATE TABLE `session_v2` (`id` text PRIMARY KEY, `project_id` text NOT NULL, `parent_id` text,
  `slug` text NOT NULL, `directory` text NOT NULL, `version` text NOT NULL,
  `time_created` integer NOT NULL, `time_updated` integer NOT NULL);
CREATE TABLE `kv` (`key` text PRIMARY KEY, `value` text NOT NULL,
  `time_created` integer NOT NULL, `time_updated` integer NOT NULL);
CREATE TABLE `session_message` (`id` text PRIMARY KEY, `session_id` text NOT NULL,
  `type` text NOT NULL, `seq` integer NOT NULL, `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL, `data` text NOT NULL);
"""
MARK = ("import sys; sys.path[:0] = sys.argv[1:3]; from agentkit import config, usage; "
        "from fixtures.clock import Clock; usage.time = clock = Clock(None); "
        "clock.time = lambda: float(sys.argv[4]); usage.mark_exhausted("
        "config.load(), sys.argv[3], model=sys.argv[3])")
DRIVER = r"""import { pathToFileURL } from "node:url";
const [plugin, raw] = process.argv.slice(1);
const seat = (await import(pathToFileURL(plugin).href)).default;
let done; const drained = new Promise((resolve) => { done = resolve; });
const events = JSON.parse(raw);
const stop = await seat.setup({ session: { get: async () => ({}) },
  event: { subscribe: async function* () { yield* events; done(); } } });
await drained; stop();"""


def turn_events(sid=SID):
    """OpenCode 2.4.2's events for a turn answered 'ready', in order."""
    return [
        {"type": "session.inbox.enqueued", "data": {"inboxID": "msg_prompt", "sessionID": sid,
            "item": {"type": "user", "delivery": "direct",
                     "payload": {"text": "say ready", "agents": [], "files": []}}}},
        {"type": "session.execution.started", "data": {"sessionID": sid}},
        {"type": "session.inbox.delivered", "data": {"sessionID": sid}},
        {"type": "session.step.started", "data": {
            "agent": "build", "assistantMessageID": "msg_a", "model": {}, "started": 0, "sessionID": sid}},
        {"type": "session.text.started", "data": {"assistantMessageID": "msg_a", "ordinal": 0, "sessionID": sid}},
        {"type": "session.text.delta", "data": {
            "assistantMessageID": "msg_a", "delta": "ready", "ordinal": 0, "sessionID": sid}},
        {"type": "session.text.ended", "data": {
            "assistantMessageID": "msg_a", "ordinal": 0, "sessionID": sid, "text": "ready"}},
        {"type": "session.step.ended", "data": {
            "assistantMessageID": "msg_a", "cost": 0, "finish": "stop", "rawFinish": "stop",
            "tokens": {}, "sessionID": sid}},
        {"type": "session.execution.succeeded", "data": {"sessionID": sid}},
    ]


@unittest.skipUnless(NODE, "no node installed")
class AnAnsweredOpencodeTurnUnparksItsLogin(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, ["mimo"], providers={"mimo": {"mode": "subscription"}})
        fakeadapter.install(home, opencode="pass")
        home.write(".agentkit/state/session-acme.json", {
            "orchestrator": "mimo", "workers": ["mimo"], "conversation": SID, "cwd": str(home.path)})
        db = home.path / ".local/share/opencode/opencode.db"
        db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.executescript(SCHEMA)
            conn.executemany(
                "INSERT INTO session_v2 VALUES (?, 'prj_acme', NULL, ?, '/acme', '2.4.2', 0, 0)",
                [(SID, "acme"), (OTHER, "other")])
            conn.executemany("INSERT INTO session_message VALUES (?, ?, ?, ?, 0, 0, ?)", [
                ("msg_u", SID, "user", 0, json.dumps({"text": "say ready"})),
                ("msg_i", SID, "idle", 1, json.dumps({"outcome": "succeeded"}))])

    def park(self):
        now = time.time()
        room = {"provider": "mimo", "resets": 0, "meters": [
            {"name": "plan", "used": 25, "window_secs": 2592000, "resets_at": now + 86400}]}
        self.home.write(".agentkit/state/usage.json", {"fetched_at": now, "providers": {"mimo": room}})
        done = self.home.run(sys.executable, "-c", MARK, str(TESTS.parent), str(TESTS),
                             "mimo", repr(now - 60))
        self.assertEqual(done.code, 0, done.err)
        self.assertTrue(self.parked())

    def parked(self):
        done = self.home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.out + done.err)
        return json.loads(done.out)["providers"]["mimo"]["exhausted"]

    def drive(self, events):
        end, held = os.pipe()
        try:
            done = self.home.run(
                NODE, "--input-type=module", "-e", DRIVER,
                str(ROOT / "hooks/opencode-seat/index.js"), json.dumps(events),
                env={"AGENTKIT_SESSION": "acme", "AGENTKIT_ACCOUNT": ""}, keep=(held,))
        finally:
            os.close(held)
        _drained(end)
        self.assertEqual(done.code, 0, done.err)

    def test_an_answered_turn_unparks_the_login(self):
        self.park(); self.drive(turn_events())
        self.assertFalse(self.parked())

    def test_a_turn_without_text_ended_stays_parked(self):
        self.park(); self.drive([e for e in turn_events() if e["type"] != "session.text.ended"])
        self.assertTrue(self.parked())
        # its record says it ended on no error, though: what stalled there before is over
        self.assertIn("stall_over", json.loads((self.home.path / ".agentkit/state/seat-acme.json").read_text()))

    def test_text_ended_before_execution_started_stays_parked(self):
        self.park(); events = turn_events()
        ended = next(e for e in events if e["type"] == "session.text.ended")
        events.remove(ended)
        events.insert(next(i for i, e in enumerate(events) if e["type"] == "session.execution.started"), ended)
        self.drive(events)
        self.assertTrue(self.parked())

    def test_text_ended_for_another_session_stays_parked(self):
        self.park()
        self.drive([{**e, "data": {**e["data"], "sessionID": OTHER}}
                    if e["type"] == "session.text.ended" else e for e in turn_events()])
        self.assertTrue(self.parked())

    def test_blank_unicode_stays_parked_and_lone_surrogate_still_stops_and_unparks(self):
        self.park()
        self.drive([{**e, "data": {**e["data"], "text": "\u0085"}}
                    if e["type"] == "session.text.ended" else e for e in turn_events()])
        self.assertTrue(self.parked())
        self.drive([{**e, "data": {**e["data"], "text": "ready\ud800"}}
                    if e["type"] == "session.text.ended" else e for e in turn_events()])
        self.assertEqual(json.loads((self.home.path / ".agentkit/state/hook-acme.json").read_text())["event"], "Stop")
        self.assertFalse(self.parked())


if __name__ == "__main__":
    unittest.main()
