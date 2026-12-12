"""A seat moved off an OpenCode model hands over every answer of its session, those OpenCode 2.4
keeps as rows of `session_part` beside the ones held in their own row.  Black-box: `AK_BIN`'s
popup moves a seat on its `c` page to Grok, its session written as OpenCode 2.4.6 writes one; a
store from before 2.4 has no such table."""

from contextlib import closing
import json
import shlex
import sqlite3
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import FIXTURES, PANE, Seat
from fixtures.akterm import SERVER, Terminal
from test_key_an_answered_opencode_turn_unparks_its_login import SCHEMA
from test_key_seat_switches_in_place import KEYS, OFFLINE, key_line, rows

SEAT, SESSION = "acme", "ses_0fa1c2d3e4ffAcmeParts"
PARTS = """CREATE TABLE `session_part` (`message_id` text NOT NULL, `session_id` text NOT NULL,
  `ordinal` integer NOT NULL, `type` text NOT NULL, `call_id` text, `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL, `data` text NOT NULL, PRIMARY KEY (`message_id`, `ordinal`))"""
FIRST, INLINE = "Add a retry button.", "The button is on the upload page."
SECOND, KEPT = "Email me a receipt too.", ("Receipts go out", "after every upload.")


def text(said):
    return {"type": "text", "text": said}


def store(home, name="opencode.db", *, kept=(), updated=0):
    """That database holding the session: `kept` the (ordinal, part) rows of its second answer,
    None for a store with no `session_part`."""
    path = home.path / ".local/share/opencode" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    at = int(time.time() * 1000) - 60_000
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO session_v2 VALUES (?, 'prj_acme', NULL, 'acme', '/acme', '2.4.6',"
                   " ?, ?)", (SESSION, at, at + updated))
        for seq, (kind, data) in enumerate((
                ("user", {"text": FIRST}), ("assistant", {"content": [text(INLINE)]}),
                ("user", {"text": SECOND}), ("assistant", {"content": []}))):
            db.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (f"msg_{seq}", SESSION, kind, seq, at + seq, at + seq, json.dumps(data)))
        if kept is not None:
            db.execute(PARTS)
            # an answer held in its own row is read there alone, and a part Python cannot read
            # (no UTF-8, nested past its recursion limit) costs only itself
            for seq, ordinal, data in ((1, 0, json.dumps(text("Elsewhere."))),
                                       (1, 1, b'{"type": "text", "text": "\xff"}'),
                                       (3, 3, "[" * 100_000 + "]" * 100_000),
                                       *((3, n, json.dumps(part)) for n, part in kept)):
                db.execute("INSERT INTO session_part VALUES (?, ?, ?, 'text', NULL, ?, ?,"
                           " CAST(? AS TEXT))", (f"msg_{seq}", SESSION, ordinal, at, at, data))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AnOpencodeAnswerKeptInItsPartsTableIsRead(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)

    def handed(self):
        """The conversation section of the handover the seat's move to Grok writes."""
        home = self.home
        grok = fakeadapter.install(home, opencode="pass", grokbuild="pass")["grokbuild"]
        screen = home.write("grok.txt", (FIXTURES / "grok-prompt-pane.txt").read_text())
        grok.answer("interactive", shlex.join([sys.executable, str(PANE), str(screen),
                                               str(screen.with_suffix(".typed")), "│ ❯"]))
        akconfig.write(home, ["mimo", "grok"], workers=["mimo"])
        Seat(home, SEAT, model="mimo", screen="opencode-prompt-pane.txt",
             composer="┃  Ask anything…", record={"conversation": SESSION})
        term = Terminal(home, "attach", "--overlay", size=(100, 30),
                        env={"NO_COLOR": "1", "AGENTKIT_SESSION": SEAT, **OFFLINE})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait(lambda screen: key_line(screen) == KEYS)
        term.keys("Down", "Space")
        term.wait(lambda screen: "  × Restart" in rows(screen))
        term.keys("Down", "Enter")
        state = home.path / ".agentkit/state"
        term.wait(lambda _: json.loads((state / f"session-{SEAT}.json").read_text())
                  ["orchestrator"] == "grok")
        return (state / f"handover-{SEAT}.md").read_text().partition("## What your owner said")[0]

    def said(self, *turns):
        return "## Its conversation on mimo\n\n" + "".join(
            f"**{who}:** {what}\n\n" for who, what in turns)

    def test_both_answers_follow_the_messages_they_answered_from_the_newest_copy(self):
        store(self.home, "opencode-second.db", kept=None)       # an older copy, from before 2.4
        store(self.home, updated=1000, kept=[
            (2, text(KEPT[1])), (1, {"type": "reasoning", "text": "Which uploads?"}),
            (0, text(KEPT[0]))])
        self.assertEqual(self.handed(), self.said(
            ("user", FIRST), ("mimo", INLINE), ("user", SECOND), ("mimo", "\n".join(KEPT))))

    def test_with_no_parts_table_the_inline_answer_alone_is_read(self):
        store(self.home, kept=None)
        self.assertEqual(self.handed(), self.said(
            ("user", FIRST), ("mimo", INLINE), ("user", SECOND)))


if __name__ == "__main__":
    unittest.main()
