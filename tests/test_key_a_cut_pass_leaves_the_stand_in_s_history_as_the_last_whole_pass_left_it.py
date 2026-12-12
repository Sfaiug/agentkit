"""A pass cut once `history.db` waits in its transfer's folder and before `history.db-wal` has
arrived leaves `history.db` on the stand-in intact (bytes and mode) with the last whole pass's rows
and removes the transfer's folder once the pass ends; the next whole pass brings the home's rows,
and no pass, from a home in WAL mode or one that has left it, leaves `history.db-wal` here.
Black-box, through tests/fixtures/twohomes.py with the real rsync.
"""

import contextlib, os, shutil, signal, sqlite3, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import SYSTEM, boxable
from fixtures.twohomes import Machines

DB, WAL = ".agentkit/history.db", ".agentkit/history.db-wal"
REAL = shutil.which("rsync", path=os.pathsep.join(SYSTEM))    # past any fake of it
BEFORE = [("fix-api",), ("add-docs",)]
AFTER = [*BEFORE, ("fix-cli",), ("add-tests",)]
CUT = 512 * 1024    # past history.db and pipe buffers, well before the ~2 MiB random WAL ends
# Forward the home's sender past CUT (`select` before each write, as ssh's pipe is non-blocking),
# then record the real rsync's pid and hold until killed.
HOLD = f"""#!{sys.executable} -I
import os, pathlib, select, subprocess, sys
pid = pathlib.Path(%r)
proc = subprocess.Popen([{REAL!r}, *sys.argv[1:]], stdout=subprocess.PIPE)
sent = 0
while chunk := os.read(proc.stdout.fileno(), 4096):
    view = memoryview(chunk)
    while view:
        select.select([], [1], [])
        try: view = view[os.write(1, view):]
        except BlockingIOError: pass
    if (sent := sent + len(chunk)) >= {CUT}:
        tmp = pid.with_suffix(".tmp")
        tmp.write_text(str(proc.pid)); tmp.replace(pid)
        proc.wait(); sys.exit(255)
sys.exit(proc.wait())
"""


@unittest.skipUnless(boxable(), "no bwrap able to build a machine here")
class ACutPassLeavesTheStandInsHistory(unittest.TestCase):
    def setUp(self):
        machines = Machines("acme-mini", "acme-vm")
        self.addCleanup(machines.close)
        self.home, self.here = home, here = machines
        here.client_of(home)
        self.db = sqlite3.connect(home.path / DB, isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.executescript(
            "PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;"
            "CREATE TABLE said (name TEXT); CREATE TABLE pad (data BLOB);"
            "INSERT INTO said VALUES ('fix-api'); PRAGMA wal_checkpoint(TRUNCATE);"
            "INSERT INTO said VALUES ('add-docs');")

    def pass_ok(self):
        done = self.here.ak("standby", self.home.name)
        self.assertEqual(done.code, 0, done.out + done.err)

    def check_db(self, expected):
        with contextlib.closing(sqlite3.connect(self.here.path / DB)) as copy:
            self.assertEqual(copy.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(copy.execute("SELECT name FROM said").fetchall(), expected)

    def cut_pass(self):
        home, here = self.home, self.here
        self.db.executemany("INSERT INTO pad VALUES (randomblob(8192))", [()] * 256)
        pid_file, ak = home.root / "sender.pid", here.path / ".agentkit"
        home.fake("rsync", HOLD % str(home.at / pid_file.name))
        db_file = here.path / DB
        before_db, before_mode = db_file.read_bytes(), db_file.stat().st_mode
        before_dirs = {p.name for p in ak.iterdir() if p.is_dir()}
        proc, staged = here.spawn("standby", home.name), None
        while proc.poll() is None:
            if pid_file.exists():
                found = [p / "history.db" for p in ak.iterdir() if p.is_dir()
                         and p.name not in before_dirs and (p / "history.db").is_file()]
                if found:
                    staged = found[0]; break
                if db_file.read_bytes() != before_db or db_file.stat().st_mode != before_mode:
                    break
            time.sleep(0.01)
        if staged is not None:
            self.assertFalse((staged.parent / "history.db-wal").exists())
        if pid_file.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid_file.read_text()), signal.SIGKILL)
        self.assertNotEqual(proc.wait(), 0)
        self.assertIsNotNone(staged, "history.db did not wait in a transfer folder")
        self.assertEqual({p.name for p in ak.iterdir() if p.is_dir()}, before_dirs)
        self.assertEqual(db_file.stat().st_mode, before_mode)

    def test_a_cut_pass_keeps_the_last_whole_pass_and_the_next_brings_the_homes_rows(self):
        self.pass_ok()
        self.db.executescript("INSERT INTO said VALUES ('fix-cli'); PRAGMA wal_checkpoint(TRUNCATE);"
                              "INSERT INTO said VALUES ('add-tests');")
        self.cut_pass(); self.check_db(BEFORE)
        (self.home.bin / "rsync").unlink(); self.pass_ok(); self.check_db(AFTER)

    def test_a_cut_pass_keeps_an_unchanged_databases_mode_writable(self):
        self.pass_ok()
        (self.home.path / DB).chmod(0o444)
        self.db.execute("INSERT INTO said VALUES ('fix-cli')")
        self.cut_pass(); self.check_db(BEFORE)
        with contextlib.closing(sqlite3.connect(self.here.path / DB)) as copy:
            copy.execute("INSERT INTO said VALUES ('page')")

    def test_a_pass_from_a_home_in_wal_mode_or_that_left_it_leaves_no_wal(self):
        self.pass_ok()
        self.assertFalse((self.here.path / WAL).exists())
        self.assertEqual(self.db.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        self.pass_ok()
        self.assertFalse((self.here.path / WAL).exists()); self.check_db(BEFORE)


if __name__ == "__main__":
    unittest.main()
