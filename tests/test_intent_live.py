"""An intent is live once each run its seat started for it, from the owner's first message to
the done, has ended and each that passed is verified live as the approval clock verifies it
(`delivery_latency.PROVEN`): the last of them.  It is not live while one runs, is parked, or ends
only after the moment asked, while one that passed is not verified (no merge yet, or no passing
`health` probe of that run and merge after its finish) or where none passed.  The board shows the median
hours from the owner's first message to live beside those to done, and the weekly loss reads them
right after.

Offline: a sandbox HOME with its own history database, a fake seat harness and run records,
git answering nothing.
"""

from contextlib import closing
import math
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, history, menu, notify, orch, record, scoreboard, terminal, transitions

NOW = 1_800_000_000
HOUR = 3600
MERGE = "c" * 40


class Harness:
    name = "claude"
    answers = lambda *_args: ()     # no question card

    def conversation(self, record, cwd):
        return "c1"

    def seat_token_sources(self, record):
        return None

    def user_messages(self, record, cwd, conversation, *, seat=None, **_kw):
        return [{"at": NOW - 10 * HOUR, "text": "words"}]


class IntentLive(Sandbox):
    def setUp(self):
        super().setUp()
        self.seats = {"fix-api": {"cwd": "/acme"}, "parser": {"cwd": "/acme"}}
        # (run, seat, started): before the message, two for it, another seat's, after the done
        self.runs = [("r-before", "fix-api", NOW - 11 * HOUR), ("r1", "fix-api", NOW - 9 * HOUR),
                     ("r2", "fix-api", NOW - 8 * HOUR), ("r-other", "parser", NOW - 8 * HOUR),
                     ("r-after", "fix-api", NOW - HOUR)]
        for target, name, value in ((orch, "seat_plugin", lambda record, **_kw: Harness()),
                                    (config, "session_records", lambda: self.seats),
                                    (menu, "run_records", lambda **_kw: [
                                        (Path(run), {"launched_session": seat, "started_at": at})
                                        for run, seat, at in self.runs]),
                                    (scoreboard, "_git", lambda *args, **kw: None),
                                    (terminal, "content_width", lambda: 400)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for run, _, at in self.runs:
            history.start_run(run, repo="acme", started_at=at)
        with notify.session_lock("fix-api") as name:
            notify._intent(name, NOW - 2 * HOUR)

    def live(self):
        return history.dones(0, NOW)[0][2]

    def probe(self, run, started, finished, *, tree=MERGE, exit=0):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("INSERT INTO checks (run_id, kind, command, tree, exit, started_at, finished_at) "
                       "VALUES (?, 'health', 'curl -f https://acme.example/health', ?, ?, ?, ?)",
                       (run, tree, exit, started, finished))

    def proven(self, run, finished, live):
        """`run` passed at `finished`, merged and live at `live` by its own probe since."""
        history.finish_run(run, final_state="pass", finished_at=finished)
        history.update_run(run, live_at=live, merge_sha=MERGE)
        self.probe(run, finished, live)

    def test_live_is_the_last_of_its_passed_runs_once_each_has_ended(self):
        self.assertIsNone(self.live())                                   # both still run
        history.finish_run("r1", final_state="fail", finished_at=NOW - 7 * HOUR)
        history.finish_run("r2", final_state="pass", finished_at=NOW - 6 * HOUR)
        self.assertIsNone(self.live())                                   # passed, not live yet
        history.update_run("r2", live_at=NOW - 5 * HOUR, merge_sha=MERGE)
        self.assertIsNone(self.live())                                   # received live, never probed
        self.probe("r2", NOW - 6 * HOUR, NOW - 5 * HOUR)
        for run in ("r-before", "r-other", "r-after"):                  # none of them is its
            history.finish_run(run, final_state="pass", finished_at=NOW - 3 * HOUR)
        self.assertEqual(self.live(), NOW - 5 * HOUR)
        with patch.object(scoreboard.time, "time", return_value=NOW):
            self.assertEqual(scoreboard.compute(NOW)["intent"][0],
                             {"measured": 1, "hours": 8.0, "live": 1, "live_hours": 5.0, "answer_share": 0})
            row = [line for line in scoreboard.render() if line.startswith("intent")][0]
        self.assertIn("1 intents measured, median 8.0 hours from the owner's first message to done; "
                      "1 live, median 5.0 hours to live", row)

    def test_a_pass_is_live_once_a_passing_probe_of_its_run_and_merge_after_its_finish_ends(self):
        self.proven("r1", NOW - 7 * HOUR, NOW - 6 * HOUR)
        history.finish_run("r2", final_state="pass", finished_at=NOW - 5 * HOUR)
        history.update_run("r2", live_at=NOW - 4 * HOUR, merge_sha=MERGE)
        for run, started, finished, tree, exit in (
                ("r2", NOW - 6 * HOUR, NOW - 3 * HOUR, MERGE, 0),       # begun before its finish
                ("r2", NOW - 4 * HOUR, NOW - 3 * HOUR, "d" * 40, 0),    # of another merge
                ("r2", NOW - 4 * HOUR, NOW - 3 * HOUR, MERGE, 1),       # failing
                ("r2", NOW - 4 * HOUR, None, MERGE, 0),                 # still running
                ("r-other", NOW - 4 * HOUR, NOW - 3 * HOUR, MERGE, 0)):
            self.probe(run, started, finished, tree=tree, exit=exit)
        self.assertIsNone(self.live())                  # r1's proof leaves r2 unverified
        self.probe("r2", NOW - 4 * HOUR, NOW + HOUR)    # late: it ends after the moment asked
        self.assertIsNone(self.live())
        self.assertEqual(history.dones(0, NOW + HOUR)[0][2], NOW + HOUR)
        for start, finish in ((NOW - 8 * HOUR, NOW - 9 * HOUR),     # finished before it started
                              (-math.inf, NOW - 5 * HOUR)):         # its start overflowed
            history.update_run("r2", started_at=start, finished_at=finish)
            self.assertIsNone(history.dones(0, NOW + HOUR)[0][2])

    def test_a_lost_run_keeps_the_intent_from_counting_as_live(self):
        self.proven("r1", NOW - 7 * HOUR, NOW - 6 * HOUR)
        self.assertIsNone(self.live())
        transitions.history_agree()    # r2 has no run directory, so its ending is unknown
        self.assertIsNone(self.live())
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("DELETE FROM runs WHERE run_id = 'r2'")      # nor a row
        self.assertIsNone(self.live())

    def test_a_parked_or_unfinished_run_keeps_the_intent_from_counting_as_live(self):
        self.proven("r1", NOW - 7 * HOUR, NOW - 6 * HOUR)
        for state, fields in (("waiting", {"waiting_on": {"ref": "origin/main"}}),
                              ("waiting_login", {"waiting_for": "claude"}),
                              ("exhausted", {"quota_dry": True}),
                              ("stalled", {}),
                              ("interrupted", {}),
                              ("queued", {}),
                              ("running", {})):
            with self.subTest(state=state):
                history.finish_run("r2", **transitions.history_ending(
                    {"state": state, "finished_at": NOW - 5 * HOUR, **fields}))
                self.assertIsNone(self.live())
        for state in (state for state in record.ENDED if state != "pass"):
            with self.subTest(ended=state):
                history.finish_run("r2", final_state=state, finished_at=NOW - 5 * HOUR)
                self.assertEqual(self.live(), NOW - 6 * HOUR)

    def test_a_run_ending_after_the_moment_asked_keeps_the_intent_from_counting_as_live(self):
        self.proven("r1", NOW - 7 * HOUR, NOW - 6 * HOUR)
        history.finish_run("r2", final_state="fail", finished_at=NOW + HOUR)
        self.assertIsNone(self.live())
        self.assertEqual(history.dones(0, NOW + HOUR)[0][2], NOW - 6 * HOUR)

    def test_an_intent_none_of_whose_runs_passed_is_not_live(self):
        for run in ("r1", "r2"):
            history.finish_run(run, final_state="fail", finished_at=NOW - 7 * HOUR)
        history.update_run("r1", live_at=NOW - 6 * HOUR, merge_sha=MERGE)    # merged, then erred finishing
        self.probe("r1", NOW - 7 * HOUR, NOW - 6 * HOUR)
        self.assertIsNone(self.live())

    def test_a_history_from_before_done_runs_merges_or_probes_keeps_its_dones(self):
        self.proven("r1", NOW - 7 * HOUR, NOW - 6 * HOUR)
        history.finish_run("r2", final_state="fail", finished_at=NOW - 7 * HOUR)
        for change, live in (("DROP INDEX checks_run_id", NOW - 6 * HOUR),     # read before a write indexes
                             ("ALTER TABLE checks RENAME TO probes", None),
                             ("ALTER TABLE probes RENAME TO checks", NOW - 6 * HOUR),
                             ("ALTER TABLE runs RENAME COLUMN merge_sha TO sha", None),
                             ("ALTER TABLE runs RENAME COLUMN sha TO merge_sha", NOW - 6 * HOUR),
                             ("DROP TABLE done_runs", None)):
            with closing(sqlite3.connect(history.path())) as db, db:
                db.execute(change)
            self.assertEqual(history.dones(0, NOW), [(NOW - 2 * HOUR, NOW - 10 * HOUR, live, 0)], change)


if __name__ == "__main__":
    unittest.main()
