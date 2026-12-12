"""Move acme from OpenCode to Claude mid-turn through the popup.  Its handover keeps each call
OpenCode dates no earlier than the owner's last message, oldest first, wherever its session holds
the call."""

from contextlib import closing
import json, sqlite3, time, unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
import test_key_a_handover_ends_on_what_its_owner_said as owner_said
from test_key_a_cut_turn_s_handover_holds_what_was_done_since_the_owner_last_wrote import calls_text
from test_key_an_answered_opencode_turn_unparks_its_login import SCHEMA
from test_key_an_opencode_answer_kept_in_its_parts_table_is_read import PARTS, SESSION, text
from test_key_seat_switches_in_place import KEYS, OFFLINE, key_line

FIRST, STEER = "Find the upload page.", "Run its tests too."
START = int(time.time() * 1000) - 60_000
LIST, READ, GREP, TEST = ({"command": command, "timeout": 60000} for command in (
    "ls templates", "cat templates/upload.html", "grep -rn upload tests", "python3 test_upload.py"))
STREAMED = '{"path": "templates/upl'


def call(name, given, at=None, status="completed"):
    """A tool part as OpenCode 2.4.6 keeps one, made `at` milliseconds in, or undated."""
    return {"type": "tool", "id": f"call_{name}", "name": name,
            "state": {"status": status, "input": given},
            **({} if at is None else {"time": {"created": START + at}})}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ACutOpencodeTurnsHandoverHoldsWhatItDid(unittest.TestCase):
    ends_on = owner_said.AHandoverEndsOnWhatItsOwnerSaid.ends_on

    def moved(self, *messages):
        """Moved mid-turn, its session holding `messages`: (type, milliseconds in, data, the
        parts it keeps in `session_part`)."""
        self.home = home = Home()
        self.addCleanup(home.close)
        path = home.path / ".local/share/opencode/opencode.db"
        path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(SCHEMA + PARTS)
            db.execute("INSERT INTO session_v2 VALUES (?, 'prj_acme', NULL, 'acme', '/acme',"
                       " '2.4.6', ?, ?)", (SESSION, START, START))
            for seq, (kind, at, data, *parts) in enumerate(messages):
                at += START
                db.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (f"msg_{seq}", SESSION, kind, seq, at, at, json.dumps(data)))
                db.executemany("INSERT INTO session_part VALUES (?, ?, ?, ?, NULL, ?, ?, ?)", (
                    (f"msg_{seq}", SESSION, n, part["type"], at, at, json.dumps(part))
                    for n, part in enumerate(parts)))
        fakeadapter.install(home, opencode="pass", claude="pass")
        akconfig.write(home, ["mimo", "opus"], workers=["mimo"])
        Seat(home, "acme", model="mimo", screen="opencode-working-pane.txt",
             record={"conversation": SESSION})
        term = Terminal(home, "attach", "--overlay", size=(100, 30),
                        env={"NO_COLOR": "1", "AGENTKIT_SESSION": "acme", **OFFLINE})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400", server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait(lambda screen: key_line(screen) == KEYS)
        term.keys("Down", "Space")
        term.wait("Restart acme on Opus 5.5?")
        term.keys("Down", "Enter")
        state = home.path / ".agentkit/state"
        term.wait(lambda screen: key_line(screen) == KEYS and
                  json.loads((state / "session-acme.json").read_text())["orchestrator"] == "opus")
        self.handed = state / "handover-acme.md"

    def test_only_calls_since_the_owners_last_message(self):
        self.moved(
            ("user", 0, {"text": FIRST}),
            # the owner wrote while this step ran: its last call alone was made after their message
            ("assistant", 10, {"content": [
                {**call("shell", LIST), "time": {"created": None}}, call("shell", LIST, 99),
                call("shell", READ, 101)]}),
            ("user", 100, {"text": STEER}),
            ("assistant", 100, {"content": [call("shell", GREP, 100)]}),   # their millisecond
            ("shell", 110, {"command": "git status"}),
            ("assistant", 120, {"content": []}, text("Now its tests."), call("shell", TEST),
             call("read", STREAMED, 130, "streaming")))
        self.assertEqual(
            self.ends_on(FIRST, STEER), f"## Its conversation on mimo\n\n**user:** {FIRST}\n\n"
            f"**user:** {STEER}\n\n**mimo:** Now its tests.\n\n" + calls_text(
                ("shell", GREP), ("shell", READ), ("shell", TEST), ("read", STREAMED)))

    def test_with_no_message_of_the_owners_every_call(self):
        self.moved(("assistant", 0, {"content": [call("shell", LIST, 1)]}),
                   ("assistant", 10, {"content": []}, call("shell", READ)))
        self.assertTrue(self.handed.read_text().endswith(
            calls_text(("shell", LIST), ("shell", READ))))


if __name__ == "__main__":
    unittest.main()
