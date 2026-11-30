"""An OpenCode turn is dated by its last model step so a login parked mid-turn unparks on Stop.

Black-box: the seat, database, plugin driver and parking of
`test_key_an_answered_opencode_turn_unparks_its_login`, with the clock moments written into the
`session_message` rows and the parking; what stays parked is read back from `ak usage --json`.
"""

from contextlib import closing
import json, os, sqlite3, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.hookdrive import ROOT, _drained
from test_key_an_answered_opencode_turn_unparks_its_login import (
    DRIVER, MARK, NODE, OTHER, SCHEMA, SID, TESTS, turn_events,
)

BEFORE, MARKED, AFTER, LATER = 10, 60, 120, 180


@unittest.skipUnless(NODE, "no node installed")
class AnOpencodeTurnIsDatedByItsLastModelStep(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, ["mimo"], providers={"mimo": {"mode": "subscription"}})
        fakeadapter.install(home, opencode="pass")
        home.write(".agentkit/state/session-acme.json", {
            "orchestrator": "mimo", "workers": ["mimo"], "conversation": SID, "cwd": str(home.path)})
        self.db = home.path / ".local/share/opencode/opencode.db"
        self.db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executescript(SCHEMA)
            conn.executemany(
                "INSERT INTO session_v2 VALUES (?, 'prj_acme', NULL, ?, '/acme', '2.4.2', 0, 0)",
                [(SID, "acme"), (OTHER, "other")])

    def insert(self, *rows):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executemany("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)", rows)

    def park(self, at):
        room = {"provider": "mimo", "resets": 0, "meters": [
            {"name": "plan", "used": 25, "window_secs": 2592000, "resets_at": at + 86400}]}
        self.home.write(".agentkit/state/usage.json", {"fetched_at": at, "providers": {"mimo": room}})
        done = self.home.run(sys.executable, "-c", MARK, str(TESTS.parent), str(TESTS),
                             "mimo", repr(at))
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

    def ran(self, after=lambda _t, _ms: ()):
        """Prompt, an assistant row before the parking (updated after it), the login parked,
        any `after(turn, ms)` rows plus the succeeded `idle` row, then the answered turn's events."""
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("DELETE FROM session_message")
        events = turn_events()
        self.drive(events[:1])
        turn = json.loads((self.home.path / ".agentkit/state/stop-acme.json").read_text())["turn"]
        ms = lambda offset: int((turn + offset) * 1000)
        self.insert(
            ("msg_u", SID, "user", 0, ms(0), ms(0), json.dumps({"text": "say ready"})),
            ("msg_a1", SID, "assistant", 1, ms(BEFORE), ms(AFTER), "{}"),
        )
        self.park(turn + MARKED)
        self.insert(
            *after(turn, ms),
            ("msg_i", SID, "idle", 9, ms(LATER), ms(LATER), json.dumps({"outcome": "succeeded"})),
        )
        self.drive(events[1:])

    def test_a_model_step_after_the_parking_unparks_the_login(self):
        self.ran(lambda _t, ms: [("msg_a2", SID, "assistant", 2, ms(AFTER), ms(AFTER), "not json")])
        self.assertFalse(self.parked())

    def test_a_parking_after_every_model_step_stays_parked(self):
        self.ran()
        self.assertTrue(self.parked())

    def test_a_model_step_in_another_conversation_leaves_it_parked(self):
        self.ran(lambda _t, ms: [("msg_o", OTHER, "assistant", 1, ms(AFTER), ms(AFTER), "{}")])
        self.assertTrue(self.parked())

    def test_a_user_row_after_the_model_step_leaves_it_parked(self):
        self.ran(lambda _t, ms: [
            ("msg_a2", SID, "assistant", 2, ms(AFTER), ms(AFTER), "{}"),
            ("msg_u2", SID, "user", 3, ms(LATER), ms(LATER), json.dumps({"text": "again"})),
        ])
        self.assertTrue(self.parked())

    def test_a_malformed_timestamp_leaves_a_later_parking(self):
        for bad in ("bad", -1000, float("inf")):
            with self.subTest(bad=bad):
                self.ran(lambda _t, _ms, val=bad: [("msg_a2", SID, "assistant", 2, val, 0, "{}")])
                self.assertTrue(self.parked())


if __name__ == "__main__":
    unittest.main()
