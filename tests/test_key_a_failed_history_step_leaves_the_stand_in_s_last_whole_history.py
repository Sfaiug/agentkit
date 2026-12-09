"""A history transfer that rsync ends with an error leaves `history.db` and `history.db-wal` on
the stand-in as they were before the pass (same bytes and inodes, or absent), removes the transfer
folders, and keeps the last whole pass's rows intact; once the fault clears, the next pass brings
the home's rows.  Black-box, through tests/fixtures/twohomes.py with the real rsync.
"""

import contextlib, os, shutil, sqlite3, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import SYSTEM, boxable
from fixtures.twohomes import Machines

DB, WAL = ".agentkit/history.db", ".agentkit/history.db-wal"
REAL = shutil.which("rsync", path=os.pathsep.join(SYSTEM))    # past any fake of it
BEFORE = [("fix-api",), ("add-docs",)]
AFTER = [*BEFORE, ("fix-cli",), ("add-tests",)]
UNREADABLE = f"""#!{sys.executable} -I
import os, subprocess, sys
target = os.path.join(os.environ["HOME"], %r)
mode = os.stat(target).st_mode
os.chmod(target, 0)
try:
    sys.exit(subprocess.call([{REAL!r}, *sys.argv[1:]]))
finally:
    os.chmod(target, mode)
"""


@unittest.skipUnless(boxable(), "no bwrap able to build a machine here")
class AFailedHistoryStepLeavesTheLastWholeHistory(unittest.TestCase):
    def setUp(self):
        machines = Machines("acme-mini", "acme-vm")
        self.addCleanup(machines.close)
        self.home, self.here = home, here = machines
        here.client_of(home)
        self.db = sqlite3.connect(home.path / DB, isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.executescript(
            "PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;"
            "CREATE TABLE said (name TEXT);"
            "INSERT INTO said VALUES ('fix-api'); PRAGMA wal_checkpoint(TRUNCATE);"
            "INSERT INTO said VALUES ('add-docs');")

    def advance_home(self):
        self.db.executescript(
            "INSERT INTO said VALUES ('fix-cli'); PRAGMA wal_checkpoint(TRUNCATE);"
            "INSERT INTO said VALUES ('add-tests');")

    def pass_ok(self):
        done = self.here.ak("standby", self.home.name)
        self.assertEqual(done.code, 0, done.out + done.err)

    def check_db(self, expected):
        with contextlib.closing(sqlite3.connect(self.here.path / DB)) as copy:
            self.assertEqual(copy.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(copy.execute("SELECT name FROM said").fetchall(), expected)

    def snapshot(self, path):
        return (path.read_bytes(), path.stat().st_ino) if os.path.lexists(path) else None

    def test_unreadable_wal_leaves_prior_database_and_wal_intact(self):
        self.pass_ok()
        db_file, wal_file, ak = self.here.path / DB, self.here.path / WAL, self.here.path / ".agentkit"
        before_db, before_wal = self.snapshot(db_file), self.snapshot(wal_file)
        self.assertIsNotNone(before_db)
        self.assertIsNotNone(before_wal)
        before_dirs = {p.name for p in ak.iterdir() if p.is_dir()}
        self.advance_home()
        self.home.fake("rsync", UNREADABLE % WAL)
        self.assertNotEqual(self.here.ak("standby", self.home.name).code, 0)
        self.assertEqual(self.snapshot(db_file), before_db)
        self.assertEqual(self.snapshot(wal_file), before_wal)
        self.assertEqual({p.name for p in ak.iterdir() if p.is_dir()}, before_dirs)
        self.check_db(BEFORE)
        (self.home.bin / "rsync").unlink()
        self.pass_ok()
        self.check_db(AFTER)

    def test_unreadable_database_leaves_prior_database_and_no_wal(self):
        self.assertEqual(self.db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        self.assertFalse(os.path.lexists(self.home.path / WAL))
        self.pass_ok()
        db_file, wal_file, ak = self.here.path / DB, self.here.path / WAL, self.here.path / ".agentkit"
        before_db = self.snapshot(db_file)
        self.assertIsNotNone(before_db)
        self.assertFalse(os.path.lexists(wal_file))
        before_dirs = {p.name for p in ak.iterdir() if p.is_dir()}
        self.db.executescript("PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;")
        self.advance_home()
        self.home.fake("rsync", UNREADABLE % DB)
        self.assertNotEqual(self.here.ak("standby", self.home.name).code, 0)
        self.assertEqual(self.snapshot(db_file), before_db)
        self.assertFalse(os.path.lexists(wal_file))
        self.assertEqual({p.name for p in ak.iterdir() if p.is_dir()}, before_dirs)
        self.check_db(BEFORE)
        (self.home.bin / "rsync").unlink()
        self.pass_ok()
        self.check_db(AFTER)


if __name__ == "__main__":
    unittest.main()
