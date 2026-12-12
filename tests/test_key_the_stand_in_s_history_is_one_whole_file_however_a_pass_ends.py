"""A clean pass installs one whole history file. A failed transfer, a kill before the rename or
a lock that stops a checkpoint leaves the previous rows readable, including rows in the WAL.
Black-box: tests/fixtures/twohomes.py, real rsync and SQLite.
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
OWN = [*BEFORE, ("own-notes",)]     # the last, in the stand-in's WAL alone
NEWER = ("INSERT INTO said VALUES ('fix-cli'); PRAGMA wal_checkpoint(TRUNCATE);"
         "INSERT INTO said VALUES ('add-tests');")    # AFTER's, the last in the home's WAL alone
# The stand-in's rsync, SIGKILLing its pass as the history's transfer exits with an error.
KILL = f"""#!{sys.executable} -I
import os, signal, subprocess, sys
code = subprocess.call([{REAL!r}, *sys.argv[1:]])
if code and "--filter=+ /history.db" in sys.argv: os.kill(os.getppid(), signal.SIGKILL)
sys.exit(code)
"""
# On PYTHONPATH: the stand-in's ak SIGKILLs itself as it renames a file over history.db.
RENAME = """import os, signal, sys
def kill(event, args):
    if event == "os.rename" and os.fspath(args[1]).endswith("/history.db"):
        os.kill(os.getpid(), signal.SIGKILL)
sys.addaudithook(kill)
"""


@unittest.skipUnless(boxable(), "no bwrap able to build a machine here")
class StandbyHistory(unittest.TestCase):
    def setUp(self):
        machines = Machines("acme-mini", "acme-vm")
        self.addCleanup(machines.close)
        self.home, self.here = home, here = machines
        here.client_of(home)
        self.db = sqlite3.connect(home.path / DB, isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.executescript(
            "PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0; CREATE TABLE said (name TEXT);"
            "INSERT INTO said VALUES ('fix-api'); PRAGMA wal_checkpoint(TRUNCATE);"
            "INSERT INTO said VALUES ('add-docs');")
        self.path, self.wal = here.path / DB, here.path / WAL

    def standby(self, ok=True, hook=None):
        env = {}
        if hook:
            self.here.write("hook/sitecustomize.py", hook)
            env["PYTHONPATH"] = str(Path(self.here.env["HOME"], "hook"))
        done = self.here.ak("standby", self.home.name, env=env)
        self.assertEqual(done.code == 0, ok, done.out + done.err)
        return done.err

    def holds(self, rows, whole=True):
        """history.db, read only lest a close fold a WAL in, is sound and holds `rows`; `whole`,
        it has no WAL with bytes beside it."""
        if whole:
            self.assertEqual(self.wal.stat().st_size if self.wal.exists() else 0, 0)
        with contextlib.closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("SELECT name FROM said").fetchall(), rows)

    def strand(self):
        """Have the stand-in's WAL hold OWN's last row, which no database file holds."""
        kept = self.path.read_bytes()
        with contextlib.closing(sqlite3.connect(self.path, isolation_level=None)) as db:
            db.executescript("PRAGMA wal_autocheckpoint=0; INSERT INTO said VALUES ('own-notes');")
            written = self.wal.read_bytes()
        self.path.write_bytes(kept)
        self.wal.write_bytes(written)


class TheStandInsHistoryIsOneWholeFile(StandbyHistory):
    def drawn(self):
        return {path for path in self.path.parent.iterdir() if path.is_dir()}

    def test_a_read_only_database_and_wal_arrive_as_one_file_holding_all_rows(self):
        for name in (DB, WAL):
            (self.home.path / name).chmod(0o444)
        self.standby()
        self.holds(BEFORE)

    def test_a_live_local_writer_reads_and_appends_to_the_larger_copy(self):
        self.standby()
        with contextlib.closing(sqlite3.connect(self.path, isolation_level=None)) as writer:
            writer.execute("INSERT INTO said VALUES ('own-notes')")
            self.db.executescript(NEWER + "CREATE TABLE pad (data BLOB);"
                                  "INSERT INTO pad VALUES (zeroblob(131072));")
            self.standby()
            self.holds(AFTER)
            writer.execute("INSERT INTO said VALUES ('after-pass')")
        self.holds([*AFTER, ("after-pass",)])

    def test_a_reader_of_the_database_alone_keeps_the_old_rows_on_a_blocked_pass(self):
        self.standby()
        self.db.executescript(NEWER)
        with contextlib.closing(sqlite3.connect(self.path)) as reader:
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT name FROM said").fetchall(), BEFORE)
            self.assertIn("a reader holds", self.standby(ok=False))
            self.holds(BEFORE, whole=False)
        self.standby()
        self.holds(AFTER)

    def test_a_faulty_or_killed_pass_leaves_the_last_whole_pass_and_a_clean_one_the_homes(self):
        self.standby()
        before = self.drawn()
        self.db.executescript(NEWER)
        (self.home.path / WAL).chmod(0)     # the history's sender exits 23
        killing = self.here.fake("rsync", KILL)
        for _ in range(2):
            self.standby(ok=False)
            self.holds(BEFORE)
        killing.unlink()
        (self.home.path / WAL).chmod(0o644)
        cut = self.drawn()
        self.assertEqual(len(cut - before), 1)      # the last kill's; the first's went
        self.standby(ok=False, hook=RENAME)    # the received pair made whole first
        self.assertEqual([os.listdir(path) for path in self.drawn() - cut], [["history.db"]])
        self.holds(BEFORE)
        self.strand()
        self.standby(ok=False, hook=RENAME)
        self.holds(OWN)
        self.standby()
        self.holds(AFTER)
        self.assertEqual(self.drawn(), before)

    def test_a_reader_or_exclusive_lock_stops_the_pass_and_keeps_the_rows(self):
        for mode, begin, why in (
                ("ro", "BEGIN", "a reader holds ~/.agentkit/history.db-wal"),
                ("rw", "PRAGMA locking_mode=EXCLUSIVE; BEGIN EXCLUSIVE", "database is locked")):
            with self.subTest(mode=mode):
                self.standby()
                self.strand()
                with contextlib.closing(sqlite3.connect(f"{self.path.as_uri()}?mode={mode}",
                                                        uri=True)) as held:
                    held.executescript(begin)
                    self.assertEqual(held.execute("SELECT name FROM said").fetchall(), OWN)
                    self.assertIn(why, self.standby(ok=False))
                    self.assertTrue(self.wal.is_file())
                self.holds(OWN, whole=False)
        self.standby()
        self.holds(BEFORE)

    def test_a_wal_beside_a_damaged_or_missing_database_gives_way_to_the_home(self):
        self.standby()
        for damaged in (True, False):
            with self.subTest(damaged=damaged):
                self.strand()
                if damaged:
                    self.path.write_text("not a database")
                else:
                    self.path.unlink()
                self.standby()
                self.holds(BEFORE)

    def test_an_unreadable_home_database_keeps_the_rows_and_a_wal_alone_removes_them(self):
        self.standby()
        self.strand()
        self.db.close()
        source = self.home.path / DB
        source.write_text("not a database")
        self.assertIn("file is not a database", self.standby(ok=False))
        self.holds(OWN, whole=False)
        source.unlink()
        (self.home.path / WAL).write_bytes(self.wal.read_bytes())
        with contextlib.closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True)) as held:
            held.executescript("BEGIN; SELECT name FROM said")
            self.standby()
        self.assertFalse(self.path.exists())
        self.assertFalse(self.wal.exists())

if __name__ == "__main__":
    unittest.main()
