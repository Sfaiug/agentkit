"""One `ak run status` opens each run's record once for its listing, however many runs other
seats hold: on a home of thousands of runs each extra pass over them is seconds.  Black-box: the
program runs from outside through tests/fixtures/akbin.py, every open it makes logged by an audit
hook."""

from collections import Counter
import os
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import AK, Home, owner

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


if __name__ == "__main__":
    unittest.main()
