"""A history transfer that rsync ends with an error (including exit 24 for a vanished file) leaves
`history.db` and `history.db-wal` on the stand-in as they were before the pass (same bytes and
inodes, or absent), removes the transfer folders, and keeps the last whole pass's rows intact;
once the fault clears, the next pass brings the home's rows.  Black-box, through
tests/fixtures/twohomes.py with the real rsync.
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
mode = os.stat(target).st_mode; os.chmod(target, 0)
try: sys.exit(subprocess.call([{REAL!r}, *sys.argv[1:]]))
finally: os.chmod(target, mode)
"""
# On the history transfer (`-I` / `--ignore-times`), move the WAL aside once rsync is partway
# through streaming the padded database (after listing both files) so real rsync exits 24.
VANISH = f"""#!{sys.executable} -I
import os, pathlib, select, subprocess, sys
if not any(a.startswith("-") and "I" in a for a in sys.argv[1:]):
    sys.exit(subprocess.call([{REAL!r}, *sys.argv[1:]]))
home = os.environ["HOME"]
target, aside = os.path.join(home, %r), os.path.join(home, "wal.gone")
proc = subprocess.Popen([{REAL!r}, *sys.argv[1:]], stdout=subprocess.PIPE)
sent, moved = 0, False
try:
    while chunk := os.read(proc.stdout.fileno(), 4096):
        view = memoryview(chunk)
        while view:
            select.select([], [1], [])
            try: view = view[os.write(1, view):]
            except BlockingIOError: pass
        if not moved and (sent := sent + len(chunk)) >= 65536:
            os.rename(target, aside); moved = True
    rc = proc.wait()
finally:
    if moved: os.rename(aside, target)
pathlib.Path(home, "vanish.rc").write_text(str(rc))
sys.exit(rc)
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

    def pass_ok(self):
        done = self.here.ak("standby", self.home.name)
        self.assertEqual(done.code, 0, done.out + done.err)

    def check_db(self, expected):
        with contextlib.closing(sqlite3.connect(self.here.path / DB)) as copy:
            self.assertEqual(copy.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(copy.execute("SELECT name FROM said").fetchall(), expected)

    def snapshot(self, path):
        return (path.read_bytes(), path.stat().st_ino) if os.path.lexists(path) else None

    def fail_and_recover(self, fake, expect_wal=True):
        db_file, wal_file = self.here.path / DB, self.here.path / WAL
        ak = self.here.path / ".agentkit"
        before_db, before_wal = self.snapshot(db_file), self.snapshot(wal_file)
        self.assertIsNotNone(before_db)
        self.assertEqual(before_wal is not None, expect_wal)
        before_dirs = {p.name for p in ak.iterdir() if p.is_dir()}
        self.db.executescript(
            "INSERT INTO said VALUES ('fix-cli'); PRAGMA wal_checkpoint(TRUNCATE);"
            "INSERT INTO said VALUES ('add-tests');")
        self.home.fake("rsync", fake)
        self.assertNotEqual(self.here.ak("standby", self.home.name).code, 0)
        self.assertEqual(self.snapshot(db_file), before_db)
        self.assertEqual(self.snapshot(wal_file), before_wal)
        self.assertEqual({p.name for p in ak.iterdir() if p.is_dir()}, before_dirs)
        self.check_db(BEFORE)
        (self.home.bin / "rsync").unlink(); self.pass_ok(); self.check_db(AFTER)

    def test_unreadable_wal_leaves_prior_database_and_wal_intact(self):
        self.pass_ok()
        self.fail_and_recover(UNREADABLE % WAL)

    def test_unreadable_database_leaves_prior_database_and_no_wal(self):
        self.assertEqual(self.db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        self.assertFalse(os.path.lexists(self.home.path / WAL))
        self.pass_ok()
        self.db.executescript("PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;")
        self.fail_and_recover(UNREADABLE % DB, expect_wal=False)

    def test_vanished_wal_leaves_prior_database_and_wal_intact(self):
        self.pass_ok()
        self.db.execute("CREATE TABLE pad (data BLOB)")
        self.db.executemany("INSERT INTO pad VALUES (randomblob(8192))", [()] * 128)
        self.fail_and_recover(VANISH % WAL)
        self.assertEqual((self.home.path / "vanish.rc").read_text(), "24")


if __name__ == "__main__":
    unittest.main()
