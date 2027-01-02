"""One `ak run status` opens each run's record once for its listing, however many runs other
seats hold, and the history under it opens none again: on a home of thousands of runs each extra
pass over them is seconds.  Black-box: the program runs from outside through
tests/fixtures/akbin.py, every open it makes logged by an audit hook."""

from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import AK, REPO, Home, owner

DAY = 86400
SEAT, OTHER = "fix-api", "tidy-logs"
# the program under a hook logging record, history lock and database opens
AUDIT = r"""
import os, runpy, sys
def _opened(event, args, log=os.open(os.environ["RUN_OPENS"], os.O_WRONLY | os.O_APPEND)):
    if event == "sqlite3.connect" and "/history.db" in str(args[0]):
        os.write(log, (str(args[0]) + "\n").encode())
    elif event == "open" and isinstance(args[0], (str, os.PathLike)):
        path = os.fspath(args[0])
        if path.endswith("/.agentkit/history.lock") or (
                path.endswith("/run.json") and "/.agentkit/runs/" in path):
            os.write(log, (path + "\n").encode())
sys.addaudithook(_opened)
del sys.argv[0]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class ReadsEachRecordOnce(unittest.TestCase):
    def audited(self, home, *args):
        opens = home.write("opens.log", "")
        done = home.run(sys.executable, "-c", AUDIT, AK, "run", "status", *args,
                        env={"AGENTKIT_SESSION": SEAT, "RUN_OPENS": str(opens)})
        self.assertEqual(done.code, 0, done.err)
        records, history = [], []
        for line in opens.read_text().splitlines():
            (records if line.endswith("/run.json") else history).append(line)
        return done.out, records, history

    def status(self, home, run_id, *args):
        out, records, _ = self.audited(home, run_id, *args)
        self.assertIn(run_id, out)
        return out, {Path(line).parent.name for line in records}

    def test_one_active_run_needs_no_supersession_search(self):
        with Home() as home:
            target, other = "20261203-0900-api", "20261204-0900-api"
            now = time.time()
            home.write(f".agentkit/runs/{other}/run.json", {
                "run_id": other, "title": "fix api", "launched_session": OTHER,
                "state": "pass", "verdict": "PASS", "merged": True, "finished_at": now,
                "health": {"command": "true"}})
            # its job's result waits on that merge: read for that job's own line alone
            home.write(".agentkit/jobs/job-acme/job.json", {
                "job_id": "job-acme", "seat": OTHER, "finished_at": now, "handback_pending": "done",
                "opts": {"--in-order": True}, "tasks": [{"name": "a.md", "state": "merged", "run_id": other}]})
            _, records, _ = self.audited(home)
            self.assertEqual([Path(line).parent.name for line in records], [other])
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
            out, records, _ = self.audited(home)
            counted = Counter(Path(line).parent.name for line in records)
            self.assertEqual({run_id: counted[run_id] for run_id in others
                              if counted[run_id] > 1}, {})
            self.assertIn(running, out)
            self.assertIn(failed, out)
            for run_id in others:
                self.assertNotIn(run_id, out)

    def history_rows(self, home, repo, *ids):
        done = home.run(sys.executable, "-c", HISTORY_ROWS, repo, *ids, env={"PYTHONPATH": str(REPO)})
        self.assertEqual(done.code, 0, done.err)

    def test_the_history_under_the_listing_opens_no_record_again(self):
        with Home() as home:
            run_id, repo = "20261204-0900-acme-cleanup", str(home.path / "acme")
            home.write(f".agentkit/runs/{run_id}/run.json", {
                "run_id": run_id, "launched_session": OTHER, "state": "pass", "merged": True,
                "repo": repo, "finished_at": time.time() - 10})
            # its history row, which the scoreboard and the repository summaries ask its record of
            self.history_rows(home, repo, run_id)
            out, records, _ = self.audited(home, "--history")
            self.assertIn("1 runs ended", out)
            self.assertEqual(records, [str(home.path / f".agentkit/runs/{run_id}/run.json")])

    def test_one_history_reader_per_json_listing(self):
        with Home() as home:
            db = home.path / ".agentkit/history.db"
            ids = [f"20261204-0900-acme-{n:02d}" for n in range(40)]
            self.history_rows(home, str(home.path / "acme"), *ids[:-1])
            reader = db.as_uri() + "?mode=ro"
            now = time.time()
            for count in (0, 1, len(ids)):
                for n, run_id in enumerate(ids[:count]):
                    home.write(f".agentkit/runs/{run_id}/run.json", {
                        "run_id": run_id, "launched_session": SEAT, "state": "pass",
                        "merged": True, "finished_at": now - n})
                out, _, history = self.audited(home, "--history", "--json")
                rows = json.loads(out)
                self.assertEqual([row["run_id"] for row in rows], ids[:count])
                self.assertEqual([row.get("rounds_used") for row in rows],
                                 [*range(1, len(ids)), None][:count])
                self.assertEqual(history, [reader] if count else [])
            self.assertNotIn("rounds_used", rows[-1])

    def test_a_long_json_history_reaches_stdout_in_pieces(self):
        limited = r"""
import runpy, sys
send = sys.stdout.write
def write(text):
    if text.count('"run_id":') > 11:
        raise AssertionError("most of the history in one write")
    return send(text)
sys.stdout.write = write
del sys.argv[0]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        with Home() as home:
            ids = [f"20261204-0900-acme-{n:02d}" for n in range(23)]
            now = time.time()
            for n, run_id in enumerate(ids):
                home.write(f".agentkit/runs/{run_id}/run.json", {
                    "run_id": run_id, "launched_session": SEAT, "state": "pass", "merged": True,
                    "finished_at": now - n, "tree_stopped": [None, None],
                    "details": ["a\nb", {"name": "☀"}]})
            done = home.run(sys.executable, "-c", limited, AK, "run", "status", "--history", "--json",
                            env={"AGENTKIT_SESSION": SEAT})
            self.assertEqual(done.code, 0, done.err)
            rows = json.loads(done.out)
            self.assertEqual([row["run_id"] for row in rows], ids)
            self.assertEqual(rows[-1]["details"], ["a\nb", {"name": "☀"}])
            self.assertEqual(done.out, json.dumps(rows, indent=2) + "\n")

            # A damaged history field in the last row cannot leave a partial array.
            self.history_rows(home, str(home.path / "acme"), ids[-1])
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
                db.execute("UPDATE runs SET kind=? WHERE run_id=?", (b"broken", ids[-1]))
            broken = home.ak("run", "status", "--history", "--json")
            self.assertNotEqual(broken.code, 0)
            self.assertEqual(broken.out, "")

    def test_json_keeps_the_highest_measured_memory(self):
        with Home() as home:
            # History samples the busy worker. Its record can hold only the last, smaller reading.
            cases = [(381.25, 82, 381.25), (70, 200, 200), (None, 42, 42), (10, None, 10),
                     ("bad", 10, 10), (24, "bad", 24), (0.25, True, 0.25), (0, 0, 0)]
            ids = [f"20261204-0900-acme-{n:02d}" for n in range(len(cases))]
            self.history_rows(home, str(home.path / "acme"), *ids)
            now = time.time()
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
                for n, (run_id, (peak, last, _)) in enumerate(zip(ids, cases)):
                    db.execute("UPDATE runs SET peak_rss_mb=? WHERE run_id=?", (peak, run_id))
                    home.write(f".agentkit/runs/{run_id}/run.json", {
                        "run_id": run_id, "launched_session": SEAT, "state": "pass", "merged": True,
                        "finished_at": now - n, "peak_rss_mb": last, "rounds_used": 20})
            for args, selected in ((("--history",), cases), ((ids[0],), cases[:1])):
                rows = json.loads(self.audited(home, *args, "--json")[0])
                self.assertEqual([(r["peak_rss_mb"], r["rounds_used"]) for r in rows],
                                 [(expected, 20) for _, _, expected in selected])


HISTORY_ROWS = """
import sys
from agentkit import history
for n, run_id in enumerate(sys.argv[2:], 1):
    history.start_run(run_id, repo=sys.argv[1], kind="task")
    history.finish_run(run_id, final_state="pass", verdict="PASS", rounds_used=n)
"""


if __name__ == "__main__":
    unittest.main()
