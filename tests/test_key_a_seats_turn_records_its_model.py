"""A seat's turn keeps the harness and model id its orchestrator's own entry names as a tick
first files it, in `seat_turn_models` beside the seven columns of `seat_turns`, through to
`week_meters.seat_usage`; a turn first filed with no such row, as an older collector files it,
keeps none however often its conversation is read again from its start.

On tests/test_key_a_seats_turn_is_kept.py's Home, seat and conversation.
"""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import AK, REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation
from test_key_a_seats_turn_is_kept import CONVERSATION, T0, append, asked, ended, said, tick

TURNS = ("import json, time; from agentkit import config, week_meters; "
         "print(json.dumps(week_meters.seat_usage(config.load(), 0, time.time(), {})[1]))")


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ASeatsTurnRecordsItsModel(unittest.TestCase):
    def test_a_turn_keeps_the_model_its_orchestrators_entry_named_when_first_filed(self):
        home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, ["opus"])      # harness claude, model claude-opus-5-5
        acme = Seat(home, "acme", record={"conversation": CONVERSATION,
                                          "efforts": {"opus": {"effort": "low"}}})
        kept = conversation(home, acme)
        append(kept, asked(T0, "Add a retry"), said("msg_01acme", T0 + 85), ended(T0 + 90, 90_000))
        tick(home)
        history = home.path / ".agentkit/history.db"
        with closing(sqlite3.connect(history)) as db, db:
            self.assertEqual(db.execute("SELECT harness, model FROM seat_turn_models").fetchall(),
                             [("claude", "claude-opus-5-5")])
            db.execute("DELETE FROM seat_turn_models")      # as an older collector files a turn
        copy = kept.with_suffix(".tmp")     # a new file at the path, read again from its start
        copy.write_text(kept.read_text())
        os.replace(copy, kept)
        append(kept, said("msg_02acme", T0 + 148), ended(T0 + 150, 2_000))
        tick(home)
        with closing(sqlite3.connect(history)) as db:
            self.assertEqual(len(db.execute("PRAGMA table_info(seat_turns)").fetchall()), 7)
        read = home.run(sys.executable, "-c", TURNS, cwd=Path(AK).resolve().parents[1])
        self.assertEqual(read.code, 0, read.err)
        self.assertEqual(sorted(json.loads(read.out), key=lambda turn: turn[-1]), [
            ["opus", "low", "claude", "claude-opus-5-5", 2.0], ["opus", "low", None, None, 90.0]])


if __name__ == "__main__":
    unittest.main()
