"""An agy seat's turns are kept.

agy's store of a conversation (tests/test_key_an_agy_seats_usage_is_kept.py) cuts into
executions, one per turn: a step's `metadata` 12 is its execution's id, an error step's perhaps
none, and an execution's steps follow each other.  Its turn began at its first step's `metadata`
1 and ended at its last step's 8, though another of its steps finished later, as a background
tool's may.  `executor_metadata` keeps one message per execution, its id at 9 and how it ended at
1: 4 completed, 1 error, 2 cancelled, any other value a turn still going.  A tick files each
execution that ended in history.db's `seat_turns` as `antigravity:<execution id>`, once: its
end, its seconds, under the seat's project, login, and the model and effort it orchestrates
with.  One still going files none, and the tick that finds it ended files it.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, each
tick in the box `home.tick()` builds, over a seat of tests/fixtures/akseat.py whose store is
written as agy writes one, under invented ids.
"""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from test_key_an_agy_seats_usage_is_kept import T0, TABLES, nested, number, stamp, tick

CONVERSATION = "7c1e9a3b-5d2f-4b8e-9a6c-2e4f8b1d3a05"
ANSWERED, NOTIFIED = "3f8a1c5e-9b2d-4e7f-8c1a-6d3b5e9f2a07", "a2d6e8f1-4c3b-4a9e-b7d5-1f8c3e6a9b04"
EXECUTORS = "CREATE TABLE `executor_metadata` (`idx` integer,`data` blob,PRIMARY KEY (`idx`))"


def step(execution, began, finished):
    """A step's metadata: when it began (1) and finished (8), in that execution (12)."""
    return stamp(1, T0 + began) + stamp(8, T0 + finished) + nested(12, execution.encode())


def ended(execution, how=0):
    """An execution's `executor_metadata`: its id (9) and how it ended (1), 0 left out."""
    return nested(9, execution.encode()) + number(1, how)


def filed(home):
    """Every turn row, as (event, project, seconds past T0, seconds, login, orchestrator,
    effort)."""
    with closing(sqlite3.connect((home.path / ".agentkit/history.db").as_uri() + "?mode=ro",
                                 uri=True)) as db:
        return [(event, repo, round(at - T0, 3), round(seconds, 3), *kept)
                for event, repo, at, seconds, *kept in db.execute(
                    "SELECT event, repo, at, seconds, account, orchestrator, effort "
                    "FROM seat_turns ORDER BY at")]


# (step_type, metadata) of each step of acme's store: the first execution answers the owner,
# the second a notification
STEPS = [(14, step(ANSWERED, 0.25, 0.5)),
         (21, step(ANSWERED, 2, 300)),          # a background tool, done after the answer
         (15, step(ANSWERED, 3, 42.5)),         # the answer
         (17, stamp(1, T0 + 50) + stamp(8, T0 + 51)),    # an error, in no execution
         (101, step(NOTIFIED, 100, 100.5)),
         (15, step(NOTIFIED, 101, 130.75))]
TURNS = [(f"antigravity:{ANSWERED}", "acme", 42.5, 42.25, "second", "gemini", "low"),
         (f"antigravity:{NOTIFIED}", "acme", 130.75, 30.75, "second", "gemini", "low")]


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class AnAgySeatsTurnIsKept(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, ["gemini"])  # no audit, which opens a seat of its own
        Seat(home, "acme", model="gemini", composer=">", screen="antigravity-prompt-pane.txt",
             record={"conversation": CONVERSATION, "repo": str(home.path / "code/acme"),
                     "account": "second", "home_account": "second",
                     "efforts": {"gemini": {"effort": "low"}}})
        store = home.path / ".gemini/antigravity-cli/conversations" / f"{CONVERSATION}.db"
        store.parent.mkdir(parents=True)
        with closing(sqlite3.connect(store)) as db, db:
            db.execute(TABLES[0])
            db.execute(EXECUTORS)
            db.executemany("INSERT INTO steps VALUES (?, ?, ?, X'')",
                           ((n, *kept) for n, kept in enumerate(STEPS)))
            db.executemany("INSERT INTO executor_metadata VALUES (?, ?)",
                           enumerate([ended(ANSWERED, 4), ended(NOTIFIED)]))
        cls.seen = []
        for _ in range(2):
            tick(home)
            cls.seen.append(filed(home))
        with closing(sqlite3.connect(store)) as db, db:
            db.execute("UPDATE executor_metadata SET data = ? WHERE idx = 1",
                       (ended(NOTIFIED, 4),))
        for _ in range(2):
            tick(home)
            cls.seen.append(filed(home))

    def test_a_completed_execution_is_filed_with_its_seconds_to_its_last_steps_end(self):
        self.assertEqual(self.seen[0], TURNS[:1])

    def test_one_still_going_is_filed_by_the_tick_that_finds_it_completed(self):
        self.assertEqual(self.seen[2], TURNS)

    def test_a_tick_after_files_nothing_twice(self):
        self.assertEqual((self.seen[1], self.seen[3]), (self.seen[0], self.seen[2]))


if __name__ == "__main__":
    unittest.main()
