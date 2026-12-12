"""A stand-in's pass meets the local writer's lock before it changes the history in place."""

import fcntl
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_the_stand_in_s_history_is_one_whole_file_however_a_pass_ends import (
    AFTER, NEWER, OWN, StandbyHistory)

# Only probe a blocking exclusive flock. The probe's own audit event carries LOCK_NB.
PROBE = """import fcntl, os, signal, sys
from pathlib import Path
def probe(event, args):
    if event == "fcntl.flock" and args[1] == fcntl.LOCK_EX:
        fd = args[0]
        if os.path.samefile(fd, Path.home() / ".agentkit/history.lock"):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                (Path.home() / "blocked").touch()
                os.kill(os.getpid(), signal.SIGKILL)
sys.addaudithook(probe)
"""


class ThePassWaitsForHistoryWriters(StandbyHistory):
    def test_pass_waits_before_folding_the_local_wal(self):
        self.standby()
        self.strand()
        self.db.executescript(NEWER)
        lock = self.path.with_suffix(".lock")
        with lock.open("a") as writer:
            fcntl.flock(writer, fcntl.LOCK_EX)
            wal = self.wal.read_bytes()
            self.standby(ok=False, hook=PROBE)
            self.assertTrue((self.here.path / "blocked").is_file())
            self.assertEqual(self.wal.read_bytes(), wal)
            self.holds(OWN, whole=False)
        self.home.write(".agentkit/history.lock", "home")
        self.standby()
        self.assertEqual(lock.read_bytes(), b"")
        self.holds(AFTER)


if __name__ == "__main__":
    unittest.main()
