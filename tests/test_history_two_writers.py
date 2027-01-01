"""A history write made while another process is writing history.db waits for it and lands.

Runs, the tick and the menu are separate processes; a write that met another's longer than
sqlite's own wait used to be dropped.  Here a second process holds a write open until told to
let go, and this process's sqlite wait is cut to nothing, so only the writers' shared lock can
keep its write.  A completed automatic rollback is kept on the one run it reversed.
"""

import io
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
import test_install_switches_in_one_step as switches  # noqa: E402
from agentkit import back, config, history, update, versions  # noqa: E402

# The other writer: inserts its own row, says so, and holds the write until its stdin closes.
HOLDER = """
import sys
sys.path.insert(0, sys.argv[1])
from agentkit import history

def hold(connection):
    connection.execute("INSERT INTO runs (run_id, repo) VALUES ('other', 'acme')")
    print("held", flush=True)
    sys.stdin.read()

history._write(hold)
"""


class TwoWriters(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="agentkit-history-writers-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / ".agentkit").mkdir()
        self.addCleanup(patch.stopall)
        patch.object(config, "HOME", self.home / ".agentkit").start()
        connect = sqlite3.connect
        patch.object(history.sqlite3, "connect",
                     lambda *args, **kw: connect(*args, **{**kw, "timeout": 0})).start()

    def test_a_write_while_another_process_writes_lands_after_it(self):
        holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(REPO)], text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  env={**os.environ, "HOME": str(self.home)})
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline(), "held\n")

        # Keep a reader open so the holder's exit can't race our zero-timeout write
        # with SQLite's last-close WAL checkpoint outside the writers' lock.
        db = self.enterContext(closing(sqlite3.connect(history.path())))

        def rows():
            return sorted(row[0] for row in db.execute("SELECT run_id FROM runs"))

        self.assertEqual(rows(), [])
        writer = threading.Thread(target=history.start_run, args=("mine",), kwargs={"repo": "acme"})
        writer.start()
        writer.join(1)      # without the lock it meets the held database here and drops its row
        holder.stdin.close()
        self.assertEqual(holder.wait(), 0)
        writer.join()

        self.assertEqual(rows(), ["mine", "other"])
        self.assertFalse((config.HOME / "history.log").exists())

    def merge(self, run_id, sha, repo="acme", started=10, observed=20, live=25, finished=23):
        history.start_run(run_id, repo=repo, started_at=started)
        history.update_run(run_id, merge_sha=sha, live_at=live, finished_at=finished,
                           broke_after_merge="tip")
        history.observed_merge(run_id, observed)

    def rollbacks(self):
        with closing(sqlite3.connect(history.path())) as db:
            return db.execute("SELECT run_id, rolled_back_at, restored_sha, live_at, broke_after_merge "
                              "FROM runs WHERE rolled_back_at IS NOT NULL OR restored_sha IS NOT NULL "
                              "ORDER BY run_id").fetchall()

    def test_a_rollback_is_kept_once_on_the_one_run_observed_merging_it(self):
        bad, good = "a" * 40, "b" * 40
        self.merge("mine", bad)
        self.merge("elsewhere", bad, repo="other")
        self.merge("unmerged", bad, observed=None)
        for sha, restored, at in ((bad, bad, 30), (bad, "b" * 7, 30), (bad, None, 30), (bad, "0" * 40, 30),
                                  (bad, "b" * 64, 30), (bad, 10**39, 30), (10**39, good, 30),
                                  ("c" * 40, good, 30), (bad, good, 24), (bad, good, "19"),
                                  (bad, good, 2**63), (bad, good, float("inf")), (bad, good, float("nan"))):
            history.rolled_back("acme", sha, restored, at)
        for n, times in enumerate(({"started": 21}, {"live": 19}, {"observed": 31, "live": None},
                                   {"finished": 27}, {"finished": 9}, {"finished": 35, "live": None})):
            self.merge(f"disordered{n}", str(n + 1) * 40, **times)
            history.rolled_back("acme", str(n + 1) * 40, good, 30)
        for run_id in ("twin", "twin2"):
            self.merge(run_id, "d" * 40)
        history.rolled_back("acme", "d" * 40, good, 30)
        self.assertEqual(self.rollbacks(), [])
        history.rolled_back("acme", bad, good, 30)
        history.rolled_back("acme", bad, "e" * 40, 40)
        self.assertEqual(self.rollbacks(), [("mine", 30, good, 25, "tip")])

    def test_only_a_completed_automatic_rollback_is_kept(self):
        bad, good = "a" * 40, "b" * 40
        self.merge("mine", bad)
        (self.home / "acme").mkdir()
        (self.home / "agentkit").symlink_to("acme")
        for module, name, answer in ((update, "agentkit_dir", self.home / "agentkit"),
                                     (update, "left_as_is", False), (update, "upgrading", False),
                                     (update, "_published", good), (update, "_git", (0, "")),
                                     (versions, "git", (0, ""))):
            patch.object(module, name, return_value=answer).start()
        for refused, install, kept in (("refused", 0, 0), ("", 1, 0), ("", 0, 1)):
            with patch.object(versions, "switch", return_value=refused), \
                    patch.object(back, "_restored", return_value=install):
                self.assertEqual(back.regression(bad, good, [], "", lambda _line: None),
                                 None if refused else True)
            self.assertEqual(len(self.rollbacks()), kept)
        for error in (sqlite3.OperationalError("locked"), RecursionError("a deeply nested saved event")):
            with patch.object(versions, "switch", return_value=""), \
                    patch.object(back, "_restored", return_value=0), \
                    patch.object(history, "_connect", side_effect=error):
                self.assertTrue(back.regression(bad, good, [], "", Mock(side_effect=BrokenPipeError)))

    def test_only_the_watchdog_s_completed_put_back_on_a_home_is_kept(self):
        def put_back(argv=("--when-broken",), age=back.WAIT + 60, server=False, broken=False,
                     unknown=False, exchange=versions.exchange, connect=history._connect):
            """A real move and `ak back`: its exit code, whether it went back, what was kept.
            No read of a `server` record answers, as where its disk fails."""
            move = switches.InstallSwitchesInOneStep()
            self.addCleanup(move.doCleanups)
            move.setUp()
            move.go_live(final=False)
            move.age_keep(age, time.time())
            self.merge("mine", move.new, repo=move.clone)
            if server:
                (config.STATE / "server").write_text("acme\n")
            if broken:
                (move.root / "broken").touch()
            with patch.dict(os.environ, {"AK_NOTIFY_SINK": "dry-run"}), \
                    patch.object(config, "server_alias", return_value=None), \
                    patch.object(os, "lstat", unsure if unknown else os.lstat), \
                    patch.object(versions, "exchange", exchange), \
                    patch.object(history, "_connect", connect), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                code = back.main(list(argv))
            # a lost measurement is unsaid: history.log could block, and a full stderr fail the exit
            self.assertFalse((config.HOME / "history.log").exists())
            self.assertNotIn("WARN history:", err.getvalue())
            kept = [(run, type(at), sha == move.old, *rest) for run, at, sha, *rest in self.rollbacks()]
            went = switches.git(move.clone, "rev-parse", "HEAD") == move.old
            self.assertEqual((config.TMP / update.PUT_BACK / "handed").exists(),
                             went and not (server or unknown))
            move.doCleanups()
            return code, went, kept

        def unsure(path, *args, real=os.lstat, **kw):
            if Path(path) == config.STATE / "server":
                raise PermissionError(path)
            return real(path, *args, **kw)

        self.assertEqual(put_back(), (0, True, [("mine", float, True, 25, "tip")]))
        for name, case, code, went in (
                ("by hand", {"argv": ()}, 0, True), ("client or standby", {"server": True}, 0, True),
                ("role unknown", {"unknown": True}, 0, True),
                ("too early", {"age": 0}, 0, False), ("failed install", {"broken": True}, 1, True),
                ("failed exchange", {"exchange": Mock(side_effect=OSError("cut"))}, 1, False)):
            with self.subTest(name):
                self.assertEqual(put_back(**case), (code, went, []))
        for error in (sqlite3.OperationalError("locked"), RecursionError("a deeply nested saved event")):
            with self.subTest(error=error):
                self.assertEqual(put_back(connect=Mock(side_effect=error)), (0, True, []))


if __name__ == "__main__":
    unittest.main()
