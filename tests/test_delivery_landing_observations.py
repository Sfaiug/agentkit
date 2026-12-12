"""The lander's decisions, their actual checks and later attribution in a sandbox history.db."""

from contextlib import closing
import json
import os
import sqlite3
import unittest
from unittest.mock import patch

from test_lander import LanderFixture, ONCE, gate, land, record, run
from test_landing_red_on_the_tip_pauses import NAMING
from agentkit import history


class LandingObservations(LanderFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(gate, "derived_heavy_limit", return_value=2))
        history.start_run("first", repo=self.repo)
        history.start_run("last", repo=self.repo)

    def rows(self, sql):
        with closing(sqlite3.connect(history.path())) as db:
            return db.execute(sql).fetchall()

    def test_one_hold_then_two_checks_of_the_same_commit_each_with_its_own_retry(self):
        first = self.member("first", **{"a.txt": "a"})
        last = self.member("last", joined=2, **{"b.txt": "b"})
        self.advance(**{"AGENTS.md": f"---\ntests: {NAMING}\n---\n",
                        "test_api.sh": 'seen=$(git rev-parse --git-dir)/seen\n'
                                       'test -f "$seen" || { touch "$seen"; exit 1; }\n'})
        # Identical rebases and clocks, even across a fresh pass.
        self.stack.enter_context(patch.dict(os.environ, {"GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z"}))
        self.stack.enter_context(patch.object(land.time, "time", return_value=100))
        with (patch.dict(os.environ, {"AK_MAX_RUNS": "1"}),
              patch.object(gate, "green_seconds", return_value=600),
              patch.object(gate, "fits_whole", return_value=False),
              patch.object(land, "_idle_mean", return_value=None)):
            land.check_line(self.turn)
            land.check_line(self.turn)
        self.assertEqual(self.rows("SELECT decision, outcome, after_check, through_check "
                                   "FROM landing_decisions"), [("hold", None, None, None)])
        self.assertEqual(self.rows("SELECT * FROM checks"), [])

        waiting = [self.wait(first), self.wait(last)]
        land.check_line(self.turn)
        tree = self.wait(last)["land"]
        self.assertEqual(self.wait(first)["tested"], tree)
        for member, original in zip((first, last), waiting):
            with record.record(member) as state:
                state["waiting_on"] = original
        self.turn.with_suffix(".green").unlink()
        land.check_line(self.turn)
        decisions = self.rows("SELECT decision, outcome, run_id, tree_sha, members, batch_size, "
                              "started_at, finished_at FROM landing_decisions ORDER BY rowid")
        self.assertEqual(decisions, [(kind, outcome, "last", tree, json.dumps(["first", "last"]),
                                      2, 100, 100) for kind, outcome in
                                     [("hold", None), ("check", "pass"), ("check", "pass")]])
        (head,), = self.rows("SELECT DISTINCT head_sha FROM landing_decisions WHERE decision='check'")
        self.assertEqual(run.git(self.repo, "rev-parse", f"{head}^{{tree}}"), tree)
        pieces = self.rows(
            "SELECT d.rowid, c.command, c.exit FROM landing_decisions d JOIN checks c "
            "ON c.kind='landing' AND c.run_id=d.run_id AND c.tree=d.head_sha "
            "AND c.rowid>d.after_check AND c.rowid<=d.through_check ORDER BY c.rowid")
        for attempt in (2, 3):
            checks = [(command, code) for n, command, code in pieces if n == attempt]
            self.assertCountEqual(checks[:3], [(ONCE, 0), (f"AK_SHARD=1/2 {NAMING}", 0),
                                               (f"AK_SHARD=2/2 {NAMING}", 1)])
            # First just its failed test passes, then the whole piece.
            self.assertEqual(checks[3:], [(f"AK_SHARD=2/2 {NAMING}", 0)] * 2)
        self.assertEqual(self.rows("SELECT run_id, tree, test, flaky FROM test_reds"),
                         [("last", head, "test_api.sh", 1)] * 2)

    def test_a_failed_stack_is_not_attribution_to_its_deciding_run(self):
        first = self.member("first", **{"broken.txt": "broken"})
        last = self.member("last", joined=2, **{"b.txt": "b"})
        self.advance(**{"AGENTS.md": f"---\ntests: {NAMING}\n---\n",
                        "test_api.sh": "test ! -f broken.txt\n"})
        land.check_line(self.turn)
        self.assertIn("fix", self.wait(first))
        self.assertIn("land", self.wait(last))
        self.assertEqual(self.rows("SELECT run_id, batch_size, outcome FROM landing_decisions "
                                   "ORDER BY rowid"), [("last", 2, "fail"), ("last", 1, "pass")])
        self.assertEqual(self.rows("SELECT run_id, test FROM test_reds WHERE kind='landing'"),
                         [("first", "test_api.sh")])

    def test_an_interruption_keeps_the_start_and_no_outcome(self):
        self.member("first")
        self.advance()

        def interrupt(*_args, **_kw):
            self.assertEqual(self.rows("SELECT decision, outcome, finished_at FROM landing_decisions"),
                             [("check", None, None)])
            raise RuntimeError("interrupted")

        with patch.object(gate, "run_done_when", side_effect=interrupt), self.assertRaises(RuntimeError):
            land.check_line(self.turn)
        self.assertEqual(self.rows("SELECT outcome FROM landing_decisions"), [(None,)])

    def test_unwritable_history_cannot_stop_a_check(self):
        member = self.member("first")
        self.advance()
        with patch.object(history, "path", return_value=history.path().parent):
            land.check_line(self.turn)
        self.assertIn("land", self.wait(member))


if __name__ == "__main__":
    unittest.main()
