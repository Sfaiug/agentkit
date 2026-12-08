"""`ak standby ALIAS` sends history.db and its WAL while a read transaction holds the home's
history.db: a checkpoint asked meanwhile, which would begin its WAL anew, answers busy, one asked
after the pass does not, and the copy opens holding every row the home committed before the pass,
rows only in the home's WAL among them.  A pass from a home with no history.db, or one that is no
database, ends as before, and one whose history.db is the empty file a first write leaves holds no
lock that write waits on to turn it WAL.  Black-box, through tests/fixtures/twohomes.py.
"""

import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import SYSTEM, boxable
from fixtures.twohomes import Machines

DB = ".agentkit/history.db"
ROWS = [("fix-api",), ("add-docs",)]
REAL = shutil.which("rsync", path=os.pathsep.join(SYSTEM))    # past any fake of it
PYTHON = shlex.quote(sys.executable)
ASK = ("import sqlite3, sys; "
       "print(sqlite3.connect(sys.argv[1], timeout=0).execute(sys.argv[2]).fetchone()[0])")
CHECKPOINT = "PRAGMA wal_checkpoint(TRUNCATE)"     # beginning the WAL anew: 1 for busy
TO_WAL = "PRAGMA journal_mode=WAL"      # a first write's, on the empty file it left: wal once done


def asking(pragma):
    """The home's rsync: each sender of ak's folder after the runs' and the rest's (history.db and
    its WAL) writes down what `pragma` answers on it, then sends."""
    return f"""#!/bin/sh
for last; do :; done
if [ "$last" = "$HOME/.agentkit/" ]; then
    [ -e /tmp/rest ] && {PYTHON} -c "{ASK}" "$HOME/{DB}" "{pragma}" >>/tmp/answer
    [ -e /tmp/runs ] && : >>/tmp/rest
    : >>/tmp/runs
fi
exec {REAL} "$@"
"""


@unittest.skipUnless(boxable(), "no bwrap able to build a machine here")
class APassReadsTheHomesHistoryInsideAReadTransaction(unittest.TestCase):
    def setUp(self):
        machines = Machines("acme-mini", "acme-vm")
        self.addCleanup(machines.close)
        self.home, self.here = home, here = machines
        here.client_of(home)

    def test_a_checkpoint_during_the_transfer_is_busy_and_the_copy_holds_every_row(self):
        home, here = self.home, self.here
        # open through the pass, as each ak process on a home keeps one: no close of another's
        # is the last, which would move the WAL into the database
        db = sqlite3.connect(home.path / DB, isolation_level=None)
        self.addCleanup(db.close)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("CREATE TABLE said (name TEXT)")
        db.executemany("INSERT INTO said VALUES (?)", ROWS)
        home.fake("rsync", asking(CHECKPOINT))
        done = here.ak("standby", home.name)
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual((home.root / "tmp/answer").read_text().split(), ["1"])
        self.assertEqual(db.execute(CHECKPOINT).fetchone()[0], 0)
        copy = sqlite3.connect(here.path / DB)
        self.addCleanup(copy.close)
        self.assertEqual(copy.execute("SELECT name FROM said").fetchall(), ROWS)

    def test_a_home_with_no_history_or_one_that_is_no_database_passes_as_before(self):
        home, here = self.home, self.here
        for data in (None, "no database\n"):
            with self.subTest(history=data):
                if data is not None:
                    home.write(DB, data)
                done = here.ak("standby", home.name)
                self.assertEqual(done.code, 0, done.out + done.err)
                self.assertEqual(here.tree().get(DB), home.tree().get(DB))

    def test_an_empty_history_is_never_held_from_the_homes_first_write(self):
        home, here = self.home, self.here
        home.write(DB, "")
        home.fake("rsync", asking(TO_WAL))
        done = here.ak("standby", home.name)
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual((home.root / "tmp/answer").read_text().split(), ["wal"])


if __name__ == "__main__":
    unittest.main()
