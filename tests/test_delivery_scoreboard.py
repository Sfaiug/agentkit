"""The board shows the owner's delivery targets of 15 Dec 2026 (median approval to live within a
minute, 95 percent within five). One snapshot times each change from its first approval and
from its first handoff, each in its own week. Only approvals have targets.

Offline: a sandbox HOME with its own history database, git answering nothing.
"""

from contextlib import ExitStack, closing, redirect_stdout
import io
import math
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, history, scoreboard, status, terminal

NOW = 1_800_000_000
WEEK = 7 * 86400
MERGE = "c" * 40
TARGET = "target: median 1m, 95% in 5m"
CURRENT = ("6 changes approved, 3 live: median 1m, p90 2m, p95 2m, worst 2m; 3 unfinished, oldest "
           f"10m; in 1m: 2 of 4 live; in 5m: 3 of 4 live; {TARGET}")
BEFORE = ("3 changes approved, 2 live: median 4m, p90 9m, p95 9m, worst 9m; 1 unfinished, oldest "
          f"7d; in 1m: 1 of 3 live; in 5m: 1 of 3 live; {TARGET}")
TIMING = "Timed from first checks or PR receipt, including the wait before approval"


class DeliveryScoreboard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-delivery-board-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {"HOME": str(root), "NO_COLOR": "1"}))
        for target, name, value in ((config, "HOME", root / ".agentkit"), (config, "RUNS", root / ".agentkit/runs"),
                                    (config, "REPO", root / "toolkit"), (scoreboard, "_git", lambda *a, **kw: None),
                                    (scoreboard.time, "time", lambda: NOW),
                                    (gate, "host_status_line", lambda *a, **kw: "host fixture"),
                                    (config, "load", lambda *a, **kw: {"models": {}, "providers": {}})):
            stack.enter_context(patch.object(target, name, value))

    def attempt(self, run_id, started, approved=(), *, live=None, state="pass", change=None, verdict="PASS",
                prove=True, kind="task", checks=None):
        finished = max(approved, default=checks or started) + 1
        history.start_run(run_id, repo="acme", started_at=started, change=change, kind=kind)
        if checks is not None:
            history.open_step(run_id, "executor", started)
            history.open_step(run_id, "done-when", checks)
            history.close_step(run_id, checks + 1)
        history.update_run(run_id, final_state=state, finished_at=finished,
                           merge_sha=MERGE if live is not None and prove else None, live_at=live)
        for at in approved:
            history.record_review(run_id, f"review-{at}", harness="claude", model=None, blocking=0,
                                  followup=0, note=0, round=1, verdict=verdict, approved_at=at,
                                  reviewed_head_sha="a" * 40)
        if live is not None and prove:
            # Complete the probe at `finished` so a future `live` receipt is gated by `live_at <= :now`.
            with closing(sqlite3.connect(history.path())) as db, db:
                db.execute("INSERT INTO checks (run_id, kind, command, tree, exit, started_at, finished_at) "
                           "VALUES (?, 'health', 'curl -f https://acme.example/health', ?, 0, ?, ?)",
                           (run_id, MERGE, finished, finished))

    def two_weeks(self):
        self.attempt("fix-api", NOW - 3600, [NOW - 3000], live=NOW - 2970)
        self.attempt("add-cache", NOW - 7200, [NOW - 7000, NOW - 6990], live=NOW - 6880)
        self.attempt("edge", NOW - WEEK - 10, [NOW - WEEK], live=NOW - WEEK + 60)    # the boundary is this week's
        self.attempt("at-now", NOW, [NOW])
        self.attempt("stuck", NOW - 900, [NOW - 600], live=NOW + 60)     # live only after now: overdue
        self.attempt("young", NOW - 60, [NOW - 30])                      # due at no deadline yet
        # approved, overturned by its round, then repaired and approved again the week after:
        # one change, timed from its first approval to its repair live
        self.attempt("fix-ui", NOW - WEEK - 400, [NOW - WEEK - 300], live=NOW - WEEK - 200,
                     state="fail", verdict="FAIL")
        self.attempt("fix-ui-2", NOW - WEEK + 100, [NOW - WEEK + 200], live=NOW - WEEK + 250, change="fix-ui")
        self.attempt("old-edge", NOW - 2 * WEEK, [NOW - 2 * WEEK], live=NOW - 2 * WEEK + 10)
        self.attempt("older", NOW - 2 * WEEK - 10, [NOW - 2 * WEEK - 1], live=NOW - 2 * WEEK + 5)
        self.attempt("lagging", NOW - WEEK - 2000, [NOW - WEEK - 1000])

    def board(self, width):
        """The board's (this week, the week before) cells by label, as `ak run status --history`
        prints them at that width, each column's wrapped lines joined again."""
        with patch.object(terminal, "content_width", return_value=width), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status(["--history"]), 0)
            lines = scoreboard.render()
        self.assertIn("\n".join(lines) + "\n", out.getvalue())
        self.assertTrue(all(terminal.cells(line) <= width and line == line.rstrip() for line in lines), lines)
        self.assertNotIn("…", "\n".join(lines))
        room, cells, label = (width - 16) // 2, {}, None
        for line in lines[next(i for i, line in enumerate(lines) if line.startswith("products")):]:
            label = line[:12].strip() or label
            for week, at in enumerate((14, 16 + room)):
                cells.setdefault(label, ([], []))[week].append(line[at:at + room].strip())
        return {label: tuple(" ".join(filter(None, words)) for words in weeks) for label, weeks in cells.items()}

    def test_two_weeks_count_each_change_once_by_its_first_approval_through_now(self):
        self.two_weeks()
        self.assertEqual(scoreboard.compute(NOW)["delivery"], [
            {"latencies": [30, 60, 120], "unfinished": [0, 30, 600],
             "completed": {"count": 3, "median": 60, "p90": 120, "p95": 120, "max": 120},
             "deadlines": {60: {"mature": 4, "live": 2}, 300: {"mature": 4, "live": 3}}},
            {"latencies": [10, 550], "unfinished": [WEEK + 1000],
             "completed": {"count": 2, "median": 280, "p90": 550, "p95": 550, "max": 550},
             "deadlines": {60: {"mature": 3, "live": 1}, 300: {"mature": 3, "live": 1}}}])
        for width in (100, 40):
            self.assertEqual(self.board(width)["delivery"], (CURRENT, BEFORE))

    def test_a_week_of_no_timed_approval_and_unfinished_young_work_stay_unknown(self):
        self.attempt("young", NOW - 60, [NOW - 30])
        self.assertEqual(self.board(100)["delivery"], (
            f"1 changes approved, 0 live; 1 unfinished, oldest <1m; in 1m: none due yet; in 5m: none due yet; "
            f"{TARGET}", "no timed approval"))

    def test_first_handoff_keeps_the_wait_and_repair_in_its_own_week(self):
        self.attempt("api", NOW - 900, [NOW - 180], live=NOW - 120, checks=NOW - 420)
        self.attempt("docs", NOW - 480, [NOW - 150], live=NOW - 120, kind="PR")
        self.attempt("cache", NOW - 720, state="stopped", kind="seat PR")
        self.attempt("ui", NOW - WEEK - 900, state="fail", checks=NOW - WEEK - 600)
        self.attempt("repair", NOW - WEEK, [NOW - WEEK + 270], live=NOW - WEEK + 300,
                     checks=NOW - WEEK + 60, change="ui")
        latency = scoreboard.delivery_latency
        with patch.object(latency, "weeks", wraps=latency.weeks) as weeks:
            board = scoreboard.compute(NOW)
        weeks.assert_called_once()
        self.assertEqual(board["delivery"][0]["latencies"], [30, 30, 60])
        current, previous = board["handoff"]
        self.assertEqual((current["latencies"], current["unfinished"]), ([300, 360], [720]))
        self.assertEqual((previous["latencies"], previous["unfinished"]), ([900], []))
        for width in (100, 40):
            self.assertEqual(self.board(width)["code to live"], (
                f"2 of 3 live, median 5m, p90 6m, p95 6m, worst 6m. 1 unfinished, oldest 12m. {TIMING}",
                f"1 of 1 live, median 15m, p90 15m, p95 15m, worst 15m. {TIMING}"))

    def test_handoffs_without_review_history_distinguish_unfinished_from_empty(self):
        self.attempt("api", NOW - 120, kind="PR", state="stopped")
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("DROP TABLE reviews")
        cells = self.board(40)
        self.assertEqual(cells["delivery"], ("not recorded", "not recorded"))
        self.assertEqual(cells["code to live"], (
            f"0 of 1 live. 1 unfinished, oldest 2m. {TIMING}", "no timed handoff"))

    def test_an_older_schema_gives_no_measurement_and_is_never_written_even_migrated_meanwhile(self):
        config.HOME.mkdir(parents=True)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("CREATE TABLE runs (run_id TEXT, started_at REAL, final_state TEXT, live_at REAL, change TEXT)")
            db.execute("CREATE TABLE reviews (run_id TEXT, review_id TEXT)")
            db.execute("INSERT INTO runs VALUES ('fix-api', ?, 'pass', ?, NULL)", (NOW - 120, NOW - 60))
        before = history.path().read_bytes()        # no write-ahead log yet: any write changes the file
        board, cells = scoreboard.compute(NOW), self.board(40)
        for key, label in (("delivery", "delivery"), ("handoff", "code to live")):
            self.assertEqual(board[key], [None, None])
            self.assertEqual(cells[label], ("not recorded", "not recorded"))
        self.assertEqual(history.path().read_bytes(), before)
        with closing(sqlite3.connect(history.path())) as db:
            db.execute("PRAGMA journal_mode=WAL")       # as history's: a migration never waits on a read
        measure, weeks = scoreboard.delivery_latency.measure, []

        def migrating(*args):       # a newer ak migrates history between the two weeks' reads
            weeks.append(measure(*args))
            if len(weeks) == 1:
                with closing(sqlite3.connect(history.path())) as db, db:
                    db.execute("ALTER TABLE reviews ADD COLUMN approved_at REAL")
                    db.execute("ALTER TABLE reviews ADD COLUMN reviewed_head_sha TEXT")
                    db.execute("INSERT INTO reviews VALUES ('fix-api', 'r1', ?, ?)", (NOW - 90, "a" * 40))
            return weeks[-1]
        with patch.object(scoreboard.delivery_latency, "measure", migrating):
            self.assertEqual(scoreboard.compute(NOW)["delivery"], [None, None])
        # the next board's: the migrated schema reads the approval, and keeps the bare receipt unfinished
        board = scoreboard.compute(NOW)
        self.assertEqual(board["handoff"], [None, None])
        found = board["delivery"][0]
        self.assertEqual((found["latencies"], found["unfinished"], found["deadlines"][60]),
                         ([], [90], {"mature": 1, "live": 0}))

    def test_first_message_to_live_omits_unknown_and_invalid_times_and_shows_its_coverage(self):
        self.attempt("idle", NOW - 60)       # a history keeping approval times, none this fortnight
        dones = [(NOW - 60, NOW - 7200, NOW - 3600, 0), (NOW - 50, NOW - 9000, NOW - 300, 0),
                 (NOW - 40, None, NOW - 100, 0),             # its first message unknown
                 (NOW - 30, NOW - 3600, None, 0),            # not confirmed live, never a failure
                 (NOW - 20, NOW - 3600, NOW + 60, 0),        # confirmed after now
                 (NOW - 10, NOW - 100, NOW - 200, 0), (NOW - 5, NOW - 100, math.inf, 0),
                 (NOW - 4, NOW - 2, NOW - 1, 0),             # its first message after its done
                 (NOW - 3, "garbled", NOW - 1, 0), (NOW - 2, NOW - 100, "garbled", 0),
                 (NOW - WEEK, NOW - WEEK - 7200, NOW - WEEK - 3600, 0),
                 (NOW - WEEK - 1, NOW - WEEK - 7200, NOW - WEEK - 60, 0)]
        with patch.object(history, "dones", return_value=dones):
            board = scoreboard.compute(NOW)
            cells = self.board(40)
        self.assertEqual(board["intent_live"], [
            {"done": 11, "count": 3, "median": 3600, "p90": 8700, "p95": 8700, "max": 8700},
            {"done": 1, "count": 1, "median": 7140, "p90": 7140, "p95": 7140, "max": 7140}])
        self.assertEqual(cells["intent live"], (
            "3 of 11 done intents timed from first message to live: median 1h, p90 2h, p95 2h, worst 2h",
            "1 of 1 done intents timed from first message to live: median 1h, p90 1h, p95 1h, worst 1h"))
        self.assertEqual(cells["delivery"], ("no timed approval", "no timed approval"))
        with patch.object(history, "dones", return_value=[(NOW - 30, NOW - 3600, None, 0)]):
            self.assertEqual(self.board(100)["intent live"], ("0 of 1 done intents timed from first message to live", "no intent done"))


if __name__ == "__main__":
    unittest.main()
