"""OpenCode's plugin reads a session from the database holding its copy updated last.

Black-box: the seat, databases, plugin driver and parking of
`test_key_an_opencode_turn_is_dated_by_its_last_model_step`, with the same session written into
`opencode.db` and `opencode-second.db` under OpenCode's data folder; what stays parked is read
back from `ak usage --json`.
"""

from contextlib import closing
import json, sqlite3, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from test_key_an_answered_opencode_turn_unparks_its_login import NODE, SCHEMA, SID, turn_events
import test_key_an_opencode_turn_is_dated_by_its_last_model_step as dated
from test_key_an_opencode_turn_is_dated_by_its_last_model_step import AFTER, BEFORE, LATER, MARKED


@unittest.skipUnless(NODE, "no node installed")
class OpencodeReadsASessionsNewestCopy(unittest.TestCase):
    park = dated.AnOpencodeTurnIsDatedByItsLastModelStep.park
    parked = dated.AnOpencodeTurnIsDatedByItsLastModelStep.parked
    drive = dated.AnOpencodeTurnIsDatedByItsLastModelStep.drive

    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, ["mimo"], providers={"mimo": {"mode": "subscription"}})
        fakeadapter.install(home, opencode="pass")
        home.write(".agentkit/state/session-acme.json", {
            "orchestrator": "mimo", "workers": ["mimo"], "conversation": SID, "cwd": str(home.path)})
        folder = home.path / ".local/share/opencode"
        folder.mkdir(parents=True)
        self.dbs = (folder / "opencode.db", folder / "opencode-second.db")
        for db in self.dbs:
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.executescript(SCHEMA)
                conn.execute(
                    "INSERT INTO session_v2 VALUES (?, 'prj_acme', NULL, 'acme', '/acme', '2.4.3', 0, 0)",
                    (SID,))

    def ran(self, first, second):
        """Write `(updated, step_after)` into `opencode.db` and `opencode-second.db`, park the
        login between `BEFORE` and `AFTER`, and deliver the answered turn's Stop."""
        events = turn_events()
        self.drive(events[:1])
        turn = json.loads((self.home.path / ".agentkit/state/stop-acme.json").read_text())["turn"]
        ms = lambda offset: int((turn + offset) * 1000)
        for db, (updated, after_step) in zip(self.dbs, (first, second)):
            rows = [("msg_u", SID, "user", 0, ms(0), ms(0), json.dumps({"text": "say ready"})),
                    ("msg_a1", SID, "assistant", 1, ms(BEFORE), ms(BEFORE), "{}"),
                    *([("msg_a2", SID, "assistant", 2, ms(AFTER), ms(AFTER), "{}")] if after_step else []),
                    ("msg_i", SID, "idle", 9, ms(updated), ms(updated), json.dumps({"outcome": "succeeded"}))]
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE session_v2 SET time_updated = ? WHERE id = ?", (ms(updated), SID))
                conn.execute("DELETE FROM session_message")
                conn.executemany("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        self.park(turn + MARKED)
        self.drive(events[1:])

    def test_a_newer_copy_in_a_second_database_unparks_the_login(self):
        self.ran((BEFORE, False), (LATER, True))
        self.assertFalse(self.parked())

    def test_swapping_the_two_databases_unparks_from_opencode_db(self):
        self.ran((LATER, True), (BEFORE, False))
        self.assertFalse(self.parked())

    def test_an_older_copy_with_a_step_after_the_parking_does_not_unpark(self):
        for pair in (((BEFORE, True), (LATER, False)), ((LATER, False), (BEFORE, True))):
            with self.subTest(pair=pair):
                self.ran(*pair)
                self.assertTrue(self.parked())


if __name__ == "__main__":
    unittest.main()
