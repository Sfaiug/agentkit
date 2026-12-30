"""One `ak run status` opens each run's record once for its listing, however many runs other
seats hold, and the history under it opens none again: on a home of thousands of runs each extra
pass over them is seconds.  Black-box: the program runs from outside through
tests/fixtures/akbin.py, every open it makes logged by an audit hook."""

from collections import Counter
import os
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import AK, REPO, Home, owner

DAY = 86400
SEAT, OTHER = "fix-api", "tidy-logs"
# the program under a hook logging each run.json it opens
AUDIT = r"""
import os, runpy, sys
def _opened(event, args, log=os.open(os.environ["RUN_OPENS"], os.O_WRONLY | os.O_APPEND)):
    if event == "open" and isinstance(args[0], (str, os.PathLike)):
        path = os.fspath(args[0])
        if path.endswith("/run.json") and "/.agentkit/runs/" in path:
            os.write(log, (path + "\n").encode())
sys.addaudithook(_opened)
del sys.argv[0]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class ReadsEachRecordOnce(unittest.TestCase):
    def status(self, home, run_id, *args):
        opens = home.write("opens.log", "")
        done = home.run(sys.executable, "-c", AUDIT, AK, "run", "status", run_id, *args,
                        env={"AGENTKIT_SESSION": SEAT, "RUN_OPENS": str(opens)})
        self.assertEqual(done.code, 0, done.err)
        self.assertIn(run_id, done.out)
        return done.out, {Path(line).parent.name for line in opens.read_text().splitlines()}

    def test_one_active_run_needs_no_supersession_search(self):
        with Home() as home:
            target, other = "20261203-0900-api", "20261204-0900-api"
            now = time.time()
            home.write(f".agentkit/runs/{other}/run.json", {
                "run_id": other, "title": "fix api", "launched_session": OTHER,
                "state": "pass", "verdict": "PASS", "merged": True, "finished_at": now})
            for kind in ("queued", "running", "pass", "stopped"):
                with self.subTest(kind=kind):
                    home.write(f".agentkit/runs/{target}/run.json", {
                        "run_id": target, "title": "fix api", "launched_session": SEAT,
                        "state": kind, "started_at": now - DAY, **owner(os.getpid())})
                    _, opened = self.status(home, target)
                    self.assertEqual(opened, {target})

            # Reaping can turn the same running record into an interruption before display.
            home.write(f".agentkit/runs/{target}/run.json", {
                "run_id": target, "title": "fix api", "launched_session": SEAT,
                "state": "running", "started_at": now - DAY, "pid": 0})
            out, opened = self.status(home, target)
            self.assertIn(other, opened)
            self.assertIn("✓ done", next(line for line in out.splitlines() if line.startswith(target)))

    def test_one_merged_run_needs_no_supersession_search(self):
        with Home() as home:
            failed, merged = "20261203-0900-api", "20261204-0900-api"
            now = time.time()
            home.write(f".agentkit/runs/{failed}/run.json", {
                "run_id": failed, "title": "fix api", "launched_session": SEAT,
                "state": "fail", "verdict": "FAIL", "finished_at": now - DAY})
            home.write(f".agentkit/runs/{merged}/run.json", {
                "run_id": merged, "title": "fix api", "launched_session": OTHER,
                "state": "pass", "verdict": "PASS", "merged": True, "finished_at": now})

            for view in ((), ("--plain",), ("--why",), ("--json",)):
                with self.subTest(view=view):
                    _, opened = self.status(home, merged, *view)
                    self.assertEqual(opened, {merged})

            # The first look at a failure reads done only because another seat replaced it.
            out, opened = self.status(home, failed)
            self.assertIn(merged, opened)
            self.assertIn("✓ done", next(line for line in out.splitlines() if line.startswith(failed)))

    def test_another_seats_runs_are_each_opened_once(self):
        with Home() as home:
            now = time.time()

            def run(run_id, seat, ago, **fields):
                home.write(f".agentkit/runs/{run_id}/run.json", {
                    "run_id": run_id, "title": run_id[14:], "launched_session": seat,
                    "executor": "opus", "reviewer": "astra", "rounds": 3,
                    "started_at": now - ago - 1800, "finished_at": now - ago, **fields})
                return run_id

            running = run("20261204-0900-fix-api-retry", SEAT, 0, state="running",
                          finished_at=None, **owner(os.getpid()))
            failed = run("20261203-0900-fix-api-timeout", SEAT, DAY, state="fail",
                         verdict="FAIL")
            run("20261104-0900-fix-api-docs", SEAT, 30 * DAY, state="pass", verdict="PASS",
                merged=True)
            others = [run(f"20261104-0900-acme-cleanup-{n:02d}", OTHER, 30 * DAY, state="pass",
                          verdict="PASS", merged=True) for n in range(40)]
            opens = home.write("opens.log", "")
            done = home.run(sys.executable, "-c", AUDIT, AK, "run", "status",
                            env={"AGENTKIT_SESSION": SEAT, "RUN_OPENS": str(opens)})
            self.assertEqual(done.code, 0, done.err)
            counted = Counter(Path(line).parent.name for line in opens.read_text().splitlines())
            self.assertEqual({run_id: counted[run_id] for run_id in others
                              if counted[run_id] > 1}, {})
            self.assertIn(running, done.out)
            self.assertIn(failed, done.out)
            for run_id in others:
                self.assertNotIn(run_id, done.out)

    def test_the_history_under_the_listing_opens_no_record_again(self):
        with Home() as home:
            run_id, repo = "20261204-0900-acme-cleanup", str(home.path / "acme")
            home.write(f".agentkit/runs/{run_id}/run.json", {
                "run_id": run_id, "launched_session": OTHER, "state": "pass", "merged": True,
                "repo": repo, "finished_at": time.time() - 10})
            # its history row, which the scoreboard and the repository summaries ask its record of
            done = home.run(sys.executable, "-c", HISTORY_ROW, run_id, repo,
                            env={"PYTHONPATH": str(REPO)})
            self.assertEqual(done.code, 0, done.err)
            opens = home.write("opens.log", "")
            done = home.run(sys.executable, "-c", AUDIT, AK, "run", "status", "--history",
                            env={"AGENTKIT_SESSION": SEAT, "RUN_OPENS": str(opens)})
            self.assertEqual(done.code, 0, done.err)
            self.assertIn("1 runs ended", done.out)
            self.assertEqual(opens.read_text().splitlines(),
                             [str(home.path / f".agentkit/runs/{run_id}/run.json")])


HISTORY_ROW = """
import sys
from agentkit import history
run_id, repo = sys.argv[1:]
history.start_run(run_id, repo=repo, kind="task")
history.finish_run(run_id, final_state="pass", verdict="PASS", rounds_used=1)
"""


if __name__ == "__main__":
    unittest.main()
