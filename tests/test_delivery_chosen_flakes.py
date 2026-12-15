"""One runner-reported flake tied to the chosen check, its review and its merge."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import chosen_flakes, config, history, record

HEAD, MERGE, OLD = "a" * 40, "b" * 40, "c" * 40
COMMAND = "sh suite.sh --all"
TEST = "tests/café.py::test_order[#2]"
RUN = "fix-api-2"
SEEN = (TEST, RUN, "fix-api", HEAD, MERGE, 10000)


class ChosenFlakes(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "acme"
        self.directory = self.run_check(RUN, self.repo)
        self.db = self.enterContext(closing(history._connect()))

    def run_check(self, run, repo, head=HEAD, merge=MERGE):
        directory = self.ended(run, repo=str(repo), base="origin/main", merged=True,
                               merge_commit=merge, started_at=9950, finished_at=10010,
                               review=dict(verdict="PASS", done_when=True, passed_head_sha=head,
                                           head_sha=OLD), followups=["api.py:4 unrelated issue"])
        history.start_run(run, repo=repo, change="fix-api", started_at=9950, kind="task", no_review=0)
        checked = (directory, 2, "chosen", head)
        with patch.object(history.time, "time", return_value=9990):
            with history.check(checked, COMMAND, 9980) as check:
                check["exit"] = 0
        history.test_reds(checked, {}, [TEST])
        history.update_run(run, merge_sha=merge, final_state="pass", finished_at=10010)
        return directory

    def read(self, since=10000, until=10010, *, command=COMMAND, target="main", db=None):
        return chosen_flakes.sightings(db or self.db, self.repo, target, command, since, until)

    def test_exact_checkout_receipt_and_command_and_inclusive_dates(self):
        self.run_check("elsewhere", self.root / "other" / "acme")
        self.run_check("other", self.root / "beta")
        self.run_check("wide", self.repo, "1" * 64, "2" * 64)
        self.ended("unrelated")
        with closing(history._connect(readonly=True)) as db, patch.object(
                record, "saved", wraps=record.saved) as saved:
            db.row_factory = sqlite3.Row
            self.assertCountEqual(self.read(db=db), [SEEN, (TEST, "wide", "fix-api", "1" * 64, "2" * 64, 10000)])
            self.assertCountEqual([c.args[0].name for c in saved.call_args_list], [RUN, "wide", "elsewhere"])
        self.assertEqual(self.read(command=COMMAND + " "), [])
        self.assertEqual(self.read(target="next"), [])
        self.assertEqual(self.read(10001), [])
        self.assertEqual(self.read(until=10009), [])

    def test_abandoned_review_and_unrelated_checks_cannot_supply_or_obscure_a_pass(self):
        for rnd, kind, tree in ((2, "chosen", OLD), (1, "chosen", HEAD), (2, "done-when", HEAD)):
            attempt = (self.directory, rnd, kind, tree)
            with history.check(attempt, COMMAND, 9995) as check:
                check["exit"] = 0
            history.test_reds(attempt, {"suite": [TEST]}, ["discarded.py"])
        self.assertEqual(self.read(), [SEEN])
        self.db.execute("DELETE FROM checks WHERE kind='chosen' AND tree=? AND round=2", (HEAD,))
        self.assertEqual(self.read(), [])

    def test_another_chosen_command_even_if_unfinished_makes_the_attempt_ambiguous(self):
        for command in (COMMAND, "sh other.sh"):
            with self.subTest(command=command):
                self.db.execute("INSERT INTO checks SELECT * FROM checks")
                self.db.execute("UPDATE checks SET command=?, exit=NULL WHERE rowid=2", (command,))
                self.assertEqual(self.read(), [])
                self.db.rollback()

    def test_deduplication_and_conflicts_are_per_test_and_attempt(self):
        self.db.execute("INSERT INTO test_reds SELECT * FROM test_reds")
        self.db.execute("INSERT INTO test_reds SELECT run_id, round, kind, tree, 'x#1', 1, 10010 FROM test_reds")
        self.db.execute("INSERT INTO test_reds SELECT run_id, round, kind, tree, test, 0, 9999 "
                        "FROM test_reds WHERE test='x#1'")
        with patch.object(record, "saved", wraps=record.saved) as saved:
            self.assertEqual(self.read(), [SEEN])
            saved.assert_called_once_with(config.RUNS / RUN)
        self.db.execute("DELETE FROM test_reds WHERE flaky=0")
        self.assertCountEqual(self.read(), [SEEN, ("x#1", RUN, "fix-api", HEAD, MERGE, 10010)])

    def test_missing_and_replaced_receipts_and_changed_target(self):
        path = self.directory / "run.json"
        state = record.saved(self.directory)
        path.unlink()
        self.assertEqual(self.read(), [])
        path.write_text("{")
        self.assertEqual(self.read(), [])
        for changes in (dict(run_id="elsewhere"), dict(merged=1), dict(state="fail"), dict(on_target=True),
                        dict(merge_sha=OLD), dict(review={"head_sha": HEAD}), dict(review=[]),
                        dict(review={"passed_head_sha": OLD}), dict(checks_only=True), dict(reviewers=[]),
                        dict(repair={"flaky": True}), dict(unattended=True), dict(followup={"run": "fix"}),
                        dict(followups=["flaky: sh check failed, then passed on its re-run"]),
                        dict(followups=[{}]), dict(target="origin/next"), dict(base="origin/origin/main")):
            with self.subTest(changes=changes):
                record.save_state(self.directory, {**state, **changes})
                self.assertEqual(self.read(), [])
        record.save_state(self.directory, dict(state, target="origin/next"))
        self.assertEqual(self.read(), [])
        self.assertEqual(self.read(target="next"), [SEEN])
        record.save_state(self.directory, state)
        self.assertEqual(self.read(), [SEEN])

    def test_unusable_history_never_opens_a_receipt(self):
        bad = {
            "checks": dict(command=[None, "other"], kind=["landing"], tree=[OLD], round=[1],
                           exit=[1, None], narrow=[1, None], rerun=[1, None],
                           started_at=[9991, None, -float("inf")], finished_at=[9989, 10001, None]),
            "runs": dict(change=["", " ", None, b"id"], final_state=["fail", None],
                         merge_sha=[None, "0" * 40, MERGE.upper(), MERGE[:-1], MERGE + "\0"],
                         finished_at=[9999, 10011, "bad", None, float("inf")]),
            "test_reds": dict(kind=["landing"], flaky=[0, None], at=[9999, "bad", None],
                              test=["", " ", "a\0b", "a\rb", "a\n", "a\u2028b", None, b"id"]),
            "test_reds checks": dict(round=[None, -1, 0, 1.5], tree=["HEAD", HEAD.upper(), "0" * 40]),
            "test_reds checks runs": dict(run_id=[".", "..", "a/b", "/abs", "a\\b", "a\0b", " "]),
        }
        with patch.object(record, "saved", side_effect=AssertionError("not a candidate")):
            for tables, columns in bad.items():
                for column, values in columns.items():
                    for value in values:
                        with self.subTest(tables=tables, column=column, value=value):
                            for table in tables.split():
                                self.db.execute(f"UPDATE {table} SET {column}=?", (value,))
                            self.assertEqual(self.read(), [])
                            self.db.rollback()

    def test_malformed_text_does_not_hide_good_rows(self):
        self.db.execute("INSERT INTO test_reds SELECT run_id, round, kind, tree, CAST(X'80' AS TEXT), "
                        "flaky, at FROM test_reds")
        self.assertEqual(self.read(), [SEEN])

    def test_missing_columns_give_no_evidence_or_migration(self):
        for table, field in (("checks", "narrow"), ("runs", "change"), ("test_reds", "round")):
            self.db.execute("BEGIN")
            self.db.execute(f"ALTER TABLE {table} RENAME COLUMN {field} TO legacy")
            self.assertEqual(self.read(), [])
            self.assertNotIn(field, [row[1] for row in self.db.execute(f"PRAGMA table_info({table})")])
            self.db.rollback()
            self.assertEqual(self.read(), [SEEN])


if __name__ == "__main__":
    unittest.main()
