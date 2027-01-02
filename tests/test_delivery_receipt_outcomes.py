"""A done keeps all its attempts, including those that cannot prove a delivery, a run's own
record says whether its delivery can seed test maintenance, and its recorded suite pieces whether
they are one whole check."""

from contextlib import closing
import hashlib
import itertools
import json
import os
import sqlite3
import sys
import unittest
from unittest.mock import patch
import zlib

from fixtures.sandbox import Sandbox
from agentkit import (batch_replay, config, gate, history, landing_history, verification_patterns,
                      verification_result, verification_selection)

SUITE = "python3 tests/landing.py"
PIECE = "repository_id, split_id, command, exit, rerun, narrow, requested_at, started_at, finished_at"


def digest(suite):
    return hashlib.sha256(json.dumps([suite], separators=(",", ":")).encode()).hexdigest()


class DeliveryReceipts(Sandbox):
    def attempt(self, run_id, state="pass", *, change=None, **fields):
        history.start_run(run_id, repo="acme", started_at=2, change=change)
        history.update_run(run_id, final_state=state, finished_at=5, **fields)

    def test_retries_and_pieces_count_each_run_once_and_take_the_last_pass_to_go_live(self):
        self.attempt("first", "fail", change="api", live_at=30)
        self.attempt("retry", change="api", live_at=25)
        self.attempt("parser", live_at=9)
        history.done("seat:a", 10, 0, ["first", "retry", "retry", "parser"])
        receipt, = history.delivery_receipts(10, 10)
        runs = receipt["runs"]
        self.assertEqual(set(runs), {"first", "retry", "parser"})
        self.assertEqual(runs["first"]["final_state"], "fail")
        self.assertEqual(runs["first"]["change"], runs["retry"]["change"])
        self.assertEqual(runs["retry"], {"final_state": "pass", "finished_at": 5, "change": "api",
                                         "merge_sha": None, "changed_lines": None, "merged": True, "live_at": 25,
                                         "executor_tokens": None, "reviewer_tokens": None,
                                         "turn_usage": [], "reviews": []})
        self.assertEqual(runs["parser"]["change"], "parser")
        self.assertEqual(receipt["live_at"], 25)

    def test_merge_evidence_alone_does_not_confirm_a_pass(self):
        self.attempt("live", live_at=9)
        self.attempt("sha", merge_sha="abc123")
        self.attempt("empty", changed_lines=0)
        self.attempt("open")
        history.done("seat:a", 10, 1, ["live", "sha", "empty", "open"])
        receipt, = history.delivery_receipts(0, 10)
        self.assertEqual({name for name, run in receipt["runs"].items() if run["merged"]},
                         {"live", "sha", "empty"})
        for name in ("open", "empty", "sha"):
            self.assertIsNone(receipt["live_at"])
            history.update_run(name, live_at=12)
            receipt, = history.delivery_receipts(0, 10)
        self.assertEqual(receipt["live_at"], 12)

    def test_a_missing_unfinished_or_unknown_attempt_prevents_verification(self):
        self.attempt("live", live_at=9)
        history.done("seat:a", 10, 1, ["live", "other"])
        receipt, = history.delivery_receipts(0, 10)
        self.assertIsNone(receipt["live_at"])
        self.assertIsNone(receipt["runs"]["other"]["final_state"])
        self.assertEqual(receipt["runs"]["other"]["change"], "other")
        history.start_run("other", repo="acme", started_at=3)
        for state, end in (("fail", None), ("running", 7), (history.UNKNOWN, 7), (None, 7), ("novel", 7)):
            with self.subTest(state=state):
                history.update_run("other", final_state=state, finished_at=end)
                self.assertIsNone(history.delivery_receipts(0, 10)[0]["live_at"])
        history.finish_run("other", final_state="stopped", finished_at=7)
        self.assertEqual(history.delivery_receipts(0, 10)[0]["live_at"], 9)

    def test_exact_conversation_and_completion_within_inclusive_bounds(self):
        self.attempt("live", live_at=9)
        self.attempt("error", "error", live_at=8)
        history.done("seat:a", 9, 1, ["error"])
        history.done("seat:a", 10, 1, ["live"])
        history.done("seat:b", 10, 2, ["error"])
        history.done("seat:a", 10.01, 10)
        history.done("seat:a", 11, None, ["live"])
        history.done("seat:a", 12, 11)
        receipts = history.delivery_receipts(10, 11)
        self.assertCountEqual([(r["conversation"], r["began"], r["at"], set(r["runs"]), r["live_at"])
                               for r in receipts],
                              [("seat:a", 1, 10, {"live"}, 9), ("seat:b", 2, 10, {"error"}, None),
                               ("seat:a", 10, 10.01, set(), None), ("seat:a", None, 11, {"live"}, None)])

    def test_unidentified_conversations_keep_attempts_without_proving_delivery(self):
        self.attempt("live", live_at=9)
        for conversation in (None, "", " "):
            history.done(conversation, 10, 1, ["live"])
        history.done(" ", 11, 1, ["live", "missing"])
        receipts = history.delivery_receipts(0, 11)
        self.assertCountEqual([(r["conversation"], r["at"], set(r["runs"]), r["live_at"]) for r in receipts],
                              [(None, 10, {"live"}, None), ("", 10, {"live"}, None),
                               (" ", 10, {"live"}, None), (" ", 11, {"live", "missing"}, None)])

    def test_reading_an_old_history_does_not_add_links(self):
        self.assertIsNone(history.delivery_receipts(0, 20))
        with closing(sqlite3.connect(history.path())) as db:
            db.execute(history.DONES_SCHEMA)
            db.execute("INSERT INTO dones VALUES ('seat:a', 10, 1)")
            db.commit()
            old = {"conversation": "seat:a", "began": 1, "at": 10, "runs": {}, "live_at": None,
                   "usage": {"orchestrator": {"reported_tokens": None}, "checker": {"reported_tokens": None, "turn_tokens": None},
                             **{role: {"reported_tokens": None, "reporting_runs": 0, "linked_runs": 0}
                                for role in ("executor", "reviewer")}}}
            self.assertEqual(history.delivery_receipts(0, 20), [old])
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='done_runs'").fetchone())
        self.attempt("live", live_at=15)
        history.done("seat:a", 20, 11, ["live"])
        before, after = history.delivery_receipts(0, 20)
        self.assertEqual(before, old)
        self.assertEqual(after["live_at"], 15)

    def test_a_commit_between_reads_is_visible_only_to_the_next_query(self):
        self.attempt("live", live_at=9)
        history.done("seat:a", 10, 1, ["live"])
        reader = history._connect(readonly=True)
        with closing(sqlite3.connect(history.path())) as writer:
            reads = 0

            def commit_between_reads(sql):
                nonlocal reads
                if sql.startswith("SELECT"):
                    reads += 1
                    if reads == 2:
                        with writer:
                            writer.execute("UPDATE dones SET began=2")
                            writer.execute("UPDATE runs SET live_at=12, reviewer_tokens=3")
                            writer.execute("INSERT INTO turn_usage (run_id, turn, role, input) "
                                           "VALUES ('live', 'review', 'reviewer', 3)")

            reader.set_trace_callback(commit_between_reads)
            with patch.object(history, "_connect", return_value=reader) as connect:
                during, = history.delivery_receipts(0, 10)
            connect.assert_called_once_with(readonly=True)
        after, = history.delivery_receipts(0, 10)
        self.assertEqual((during["began"], during["live_at"]), (1, 9))
        self.assertEqual((after["began"], after["live_at"]), (2, 12))
        self.assertIsNone(during["usage"]["reviewer"]["reported_tokens"])
        self.assertEqual(during["runs"]["live"]["turn_usage"], [])
        self.assertEqual(after["usage"]["reviewer"]["reported_tokens"], 3)
        self.assertEqual(after["runs"]["live"]["turn_usage"][0]["input"], 3)

    def record_pieces(self, shares, requested=10000, kind="landing"):
        for share in shares:
            with history.check(("land", None, kind, "c" * 40), f"AK_SHARD={share} {SUITE}",
                               requested) as ended:
                ended.update(exit=0, repository_id="a" * 12, split_id="b" * 24)

    def pieces(self, *shares):
        """One split's pieces as the gate records them, read back as SQLite gives them: the
        sandbox's clock starts and ends each at 10000."""
        self.attempt("land")
        self.record_pieces(shares, 9000)
        with closing(sqlite3.connect(history.path())) as db:
            return db.execute(f"SELECT {PIECE} FROM checks").fetchall()

    def sealed_split(self, tips=0, *, evidence=None, outcome="pass"):
        self.pieces("1/3")  # same run and head before the decision
        state = {"waiting_on": {"line": "main"}}
        identity = {"tree_sha": "b" * 40, "head_sha": "c" * 40}
        shadow = ("a" * 40, identity["tree_sha"], (SUITE,))
        with landing_history.check(self.root / "land", state, identity, "check", None,
                                   shadow=shadow) as result:
            if tips:
                with closing(sqlite3.connect(history.path())) as db, db:
                    db.executemany("INSERT INTO checks(run_id, kind) VALUES ('land', 'tip')", [()] * tips)
            self.record_pieces(("2/2", "1/2"))
            result.outcome, result.evidence = outcome, evidence
            result.marks = [codes[-1] for codes in evidence[2]] if evidence else [0, 0]

    def tip_decision(self):
        self.pieces("1/3")
        tree = "b" * 40
        return landing_history.check(self.root / "land", {"waiting_on": {"line": "main"}},
                                     {"tree_sha": tree, "head_sha": "c" * 40}, "behind",
                                     (["older", "land"], 2), shadow=(tree, tree, (SUITE,)))

    def sealed_tip(self, *, evidence=([], [], [[0], [0]]), outcome="pass"):
        with self.tip_decision() as result:
            self.record_pieces(("2/2", "1/2"), kind="tip")
            result.outcome, result.evidence = outcome, evidence
            result.marks = [codes[-1] for codes in evidence[2]]

    def test_one_prior_whole_pass_is_enough_only_on_its_line_in_its_project_for_its_command(self):
        passed = verification_result.suite_passed
        project = "a" * 12
        self.assertFalse(passed("main", project, SUITE))
        self.sealed_split()
        self.assertTrue(passed("main", project, SUITE))
        self.assertFalse(passed("Main", project, SUITE))
        self.assertFalse(passed("main", "b" * 12, SUITE))
        self.assertFalse(passed("main", project, SUITE + " "))
        with closing(sqlite3.connect(history.path())) as db:
            db.execute("DROP INDEX ak_landing_non_probe")
            self.assertTrue(passed("main", project, SUITE))
            db.execute(landing_history._REPLAY_INDEX)
            with db:
                db.execute("INSERT INTO landing_decisions(line,decision) VALUES('main','check')")
            self.assertTrue(passed("main", project, SUITE))
            with db:
                db.execute("UPDATE landing_decisions SET decision='probe' WHERE rowid=1")
            self.assertFalse(passed("main", project, SUITE))
            with db:
                db.execute("UPDATE landing_decisions SET decision='check', through_check=2 WHERE rowid=1")
                db.execute("INSERT INTO landing_decisions SELECT * FROM landing_decisions WHERE rowid=1")
                db.execute("UPDATE landing_decisions SET after_check=2, through_check=3 WHERE rowid=3")
            self.assertFalse(passed("main", project, SUITE))  # two partial decisions

    def test_other_lines_probes_and_oversized_attempts_do_not_hide_a_whole_pass(self):
        self.sealed_tip()
        big = "x" * (4 * verification_result.TEXT + 1)

        def passed():
            return verification_result.suite_passed("main", "a" * 12, SUITE)

        with closing(sqlite3.connect(history.path())) as db:
            add = "INSERT INTO landing_decisions(line, decision) VALUES (?, ?)"
            db.execute("DROP INDEX ak_landing_non_probe")
            db.execute(landing_history._REPLAY_INDEX)
            self.assertTrue(passed())
            db.execute(landing_history._WINDOW_INDEX)
            with db:
                db.executemany(add, [("other", "hold"), ("main", "probe")] * 5000)
                db.execute(add, (big, "check"))
            self.assertTrue(passed())
            with db:
                db.execute("INSERT INTO checks SELECT * FROM checks WHERE rowid=2")
                db.execute("UPDATE checks SET command=? WHERE rowid=4", (big,))
                copy = "INSERT INTO landing_decisions SELECT * FROM landing_decisions WHERE rowid=1"
                row = db.execute(copy).lastrowid
                db.execute("UPDATE landing_decisions SET after_check=3, through_check=4 WHERE rowid=?", (row,))
                for field in ("members", "verification_shadow", "verification_alert"):
                    row = db.execute(copy).lastrowid
                    db.execute(f"UPDATE landing_decisions SET {field}=? WHERE rowid=?", (big, row))
            self.assertTrue(passed())
            with db:
                db.executemany(add, [("main", "hold")] * (batch_replay.LIMIT - 5))
            self.assertTrue(passed())
            with db:
                db.execute(add, ("main", "hold"))
                db.execute("UPDATE landing_decisions SET finished_at=11000 WHERE line='main' AND decision='hold'")
            self.assertFalse(passed())
        # A run resuming after those holds still sees the tip pass at 10000 if it predates start and join.
        for start in (9999, 10001, float("inf")):
            name = f"waiting-{start}"
            history.start_run(name, started_at=start)
            for joined in (9999, 10002):
                self.assertEqual(verification_result.suite_passed(
                    "main", "a" * 12, SUITE, before=(name, joined)), min(start, joined) > 10000)

    def test_suite_pass_reports_split_and_whole_elapsed_seconds(self):
        project = "a" * 12
        self.assertIsNone(verification_result.suite_pass("main", project, SUITE))
        self.sealed_split()
        self.assertEqual(verification_result.suite_pass("main", project, SUITE), {"split": True})
        self.attempt("whole")
        head, tree = "d" * 40, "e" * 40
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("UPDATE runs SET suite_repository_id=? WHERE run_id='whole'", (project,))
        with landing_history.check(self.root / "whole", {"waiting_on": {"line": "main"}},
                                   {"tree_sha": tree, "head_sha": head}, "check", None,
                                   shadow=("a" * 40, tree, (SUITE,))) as result:
            with history.check(("whole", None, "landing", head), SUITE, 10000) as check:
                check.update(exit=0)
            result.outcome, result.marks = "pass", [0]
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("UPDATE landing_decisions SET started_at=finished_at-10 WHERE run_id='whole'")
            db.execute("UPDATE checks SET requested_at=finished_at-9, started_at=finished_at-5 WHERE run_id='whole'")
        self.assertEqual(verification_result.suite_pass("main", project, SUITE), {"split": False, "seconds": 5.0})
        self.assertFalse(verification_result.suite_passed("main", project, SUITE, split_above=5))
        self.assertTrue(verification_result.suite_passed("main", project, SUITE, split_above=4.5))
        self.assertFalse(verification_result.suite_passed("main", project, SUITE, split_above="bad"))

    def test_untrusted_times_refuse_the_newest_pass_and_a_history_without_them_keeps_its_own(self):
        project, head, tree = "a" * 12, "c" * 40, "b" * 40
        self.attempt("land")

        def whole(decision, kind):
            base = tree if decision == "behind" else "a" * 40
            with landing_history.check(self.root / "land", {"waiting_on": {"line": "main"}},
                                       {"tree_sha": tree, "head_sha": head}, decision, None,
                                       shadow=(base, tree, (SUITE,))) as result:
                with history.check(("land", None, kind, head), SUITE, 10000) as check:
                    check.update(exit=0)
                result.outcome, result.marks = "pass", [0]

        def passed():
            return verification_result.suite_passed("main", project, SUITE)

        whole("check", "landing")
        whole("behind", "tip")
        with closing(sqlite3.connect(history.path())) as db:
            with db:
                db.execute("UPDATE runs SET suite_repository_id=?", (project,))
            big = "x" * (4 * verification_result.TEXT + 1)
            for indexes in ((landing_history._WINDOW_INDEX,), (landing_history._REPLAY_INDEX,), ()):
                for name in ("ak_landing_non_probe", "ak_landing_batch_replay"):
                    db.execute(f"DROP INDEX IF EXISTS {name}")
                for index in indexes:
                    db.execute(index)
                for value, trusted in ((None, True), (1, True), (0, False), (2, False), (1.5, False),
                                       ("yes", False), (b"1", False), (big, False)):
                    with self.subTest(indexes=indexes, value=str(value)[:9]), db:
                        db.execute("UPDATE checks SET timings_complete=? WHERE kind='tip'", (value,))
                        db.commit()
                        self.assertEqual(passed(), trusted)
                with db:    # a broken attempt is no pass, so its times refuse nothing
                    db.execute("UPDATE checks SET exit=1 WHERE kind='tip'")
                self.assertTrue(passed())
                with db:
                    db.execute("UPDATE checks SET exit=0 WHERE kind='tip'")

            # An old history, with its line index or without, reads as it did and is not migrated.
            db.execute("ALTER TABLE checks DROP COLUMN timings_complete")
            db.execute(landing_history._WINDOW_INDEX)
            self.assertTrue(passed())
            db.execute("DROP INDEX ak_landing_non_probe")
            db.execute(landing_history._REPLAY_INDEX)
            with db:
                db.executemany("INSERT INTO landing_decisions(line, decision) VALUES (?, 'check')",
                               [("other",)] * 20000)
            self.assertTrue(passed())
            self.assertNotIn("timings_complete", {row[1] for row in db.execute("PRAGMA table_info(checks)")})
            # The first new run adds the column, and the pass is still found behind the other lines.
            self.attempt("next")
            self.assertIn("timings_complete", {row[1] for row in db.execute("PRAGMA table_info(checks)")})
            self.assertTrue(passed())
            with db:
                db.execute("UPDATE checks SET timings_complete=0 WHERE kind='tip'")
            self.assertFalse(passed())

    def test_a_chosen_check_before_the_whole_suite_is_not_a_repeat_inside_it(self):
        self.attempt("land")
        project = "a" * 12
        head, tree = "c" * 40, "b" * 40
        with history.check(("land", 1, "chosen", head), SUITE, 10000) as chosen:
            chosen.update(exit=0)
        with landing_history.check(self.root / "land", {"waiting_on": {"line": "main"}},
                                   {"tree_sha": tree, "head_sha": head}, "check", None,
                                   shadow=("a" * 40, tree, (SUITE,))) as result:
            with history.check(("land", None, "landing", head), SUITE, 10000) as check:
                check.update(exit=0)
            result.outcome, result.marks = "pass", [0]

        def passed():
            return verification_result.suite_passed("main", project, SUITE)

        with closing(sqlite3.connect(history.path())) as db:
            self.assertFalse(passed())  # no repository identity
            with db:
                db.execute("UPDATE runs SET suite_repository_id=?", (project,))
            self.assertEqual(db.execute("SELECT rerun FROM checks WHERE kind='landing'").fetchone(), (1,))
            self.assertTrue(passed())
            with db:    # a run's end is no part of the proof a delivery reads
                db.execute("UPDATE runs SET finished_at=CAST(x'80' AS TEXT)")
            self.assertTrue(passed())
            db.execute("CREATE TEMP TABLE original AS SELECT * FROM checks WHERE rowid=2")
            for change in ("exit=1", "narrow=1", "finished_at=NULL", "started_at=1", "kind='chosen'",
                           "command='other'", "tree='other'", "split_id='piece'", "repository_id='other'"):
                with db:
                    db.execute(f"UPDATE checks SET {change} WHERE rowid=2")
                self.assertFalse(passed(), change)
                with db:
                    db.execute("DELETE FROM checks WHERE rowid=2")
                    db.execute("INSERT INTO checks SELECT * FROM original")
            self.assertTrue(passed())
            with db:
                db.execute("INSERT INTO checks SELECT * FROM checks WHERE rowid=2")
                db.execute("UPDATE landing_decisions SET through_check=3")
            self.assertFalse(passed())

    def repeated_tip(self):
        checked = "land", None, "tip", "c" * 40, "b" * 24
        with patch.object(history.time, "time", return_value=10000) as clock, self.tip_decision() as result:
            for share, narrow, start, end in (
                    (1, False, 1, 5), (2, False, 2, 8), (3, False, 3, 10), (4, False, 4, 20),
                    (2, True, 10, 130), (3, True, 12, 13.25), (3, True, 16, 18), (2, True, 132, 253)):
                clock.return_value = 10000 + start
                with history.check(checked, f"AK_SHARD={share}/4 {SUITE}", 9999 + start,
                                   place="desk" if narrow else "helper", narrow=narrow) as ended:
                    clock.return_value = 10000 + end
                    ended.update(exit=0 if share == 1 else 1, repository_id="a" * 12)
            # The alert counts have no share order. One failed sibling had no retries.
            result.evidence = ([{"tests": ["api.t::bad", "job.t"]}], [], [[1, 1, 1], [0], [1], [1, 1, 1]])
            result.outcome, result.marks = "fail", [1]

    def test_tip_repeats_time_only_the_two_narrow_failures_in_the_original_snapshot(self):
        self.repeated_tip()
        self.record_pieces(("2/4",), kind="tip")
        expected = {"2/4": (120, 121), "3/4": (1.25, 2)}
        prior = verification_result.tip_reference(1)
        with closing(sqlite3.connect(history.path())) as writer:
            with writer:
                writer.execute("UPDATE checks SET kind='tip' WHERE rowid=1")

            def change_before_pieces(sql):
                if "FROM checks" in sql:
                    with writer:
                        writer.execute("UPDATE checks SET exit=0 WHERE rowid=9")

            reader = history._connect(readonly=True)
            reader.set_trace_callback(change_before_pieces)
            with patch.object(history, "_connect", return_value=reader) as connect:
                self.assertEqual(verification_result.tip_repeats(1), expected)
            connect.assert_called_once_with(readonly=True)
            self.assertIsNone(verification_result.tip_repeats(1))
            self.assertEqual(verification_result.tip_reference(1), prior)

    def test_tip_repeats_refuse_a_gap_or_mixed_attempts_anywhere_in_the_split(self):
        self.repeated_tip()
        with closing(sqlite3.connect(history.path())) as db:
            for row, field, value in (
                    (2, "exit", gate.SUITE_BUSY), (3, "exit", 0), (3, "rerun", 1), (4, "narrow", 1),
                    (5, "kind", "landing"), (5, "repository_id", "c" * 12), (5, "requested_at", 9999),
                    (6, "exit", None), (6, "requested_at", 10007), (6, "split_id", "d" * 24),
                    (7, "rerun", 0), (7, "narrow", 0), (7, "exit", 124), (7, "exit", 1.5),
                    (7, "command", f"AK_SHARD=03/4 {SUITE}"), (7, "place", "other"), (7, "place", " "),
                    (8, "place", None), (8, "started_at", 10018), (8, "finished_at", float("inf")),
                    (8, "requested_at", 10012), (7, "finished_at", 10017), (9, "finished_at", 10254),
                    (9, "command", f"AK_SHARD=2/4 {SUITE} -x"), (9, "run_id", "older")):
                with self.subTest(row=row, field=field, value=value):
                    original, = db.execute(f"SELECT {field} FROM checks WHERE rowid=?", (row,)).fetchone()
                    update = f"UPDATE checks SET {field}=? WHERE rowid=?"
                    with db:
                        db.execute(update, (value, row))
                    self.assertIsNone(verification_result.tip_repeats(1))
                    with db:
                        db.execute(update, (original, row))

    def test_tip_repeats_need_a_named_failure_and_matching_counts_for_at_least_two_pairs(self):
        self.repeated_tip()
        with closing(sqlite3.connect(history.path())) as db:
            def read(through=9, **changes):
                alert = dict(v=1, attempts=[3, 1, 3, 1], labels=["a" * 64], flaky=[])
                with db:
                    db.execute("UPDATE landing_decisions SET through_check=?, verification_alert=?",
                               (through, json.dumps({**alert, **changes})))
                return verification_result.tip_repeats(1)

            self.assertEqual(read(), {"2/4": (120, 121), "3/4": (1.25, 2)})
            for changes in (dict(labels=[]), dict(flaky=["b" * 64]), dict(attempts=[3, 3, 3, 1]),
                            dict(attempts=[3, 2, 2, 1])):
                self.assertIsNone(read(**changes), changes)
            # Matching counts cannot rescue a single retry beside two pairs, or a lone pair.
            with db:
                db.execute("INSERT INTO checks SELECT * FROM checks WHERE rowid=9")
                db.execute("UPDATE checks SET command=? WHERE rowid=10", (f"AK_SHARD=4/4 {SUITE}",))
            self.assertIsNone(read(10, attempts=[1, 3, 3, 2]))
            with db:
                db.execute("DELETE FROM checks WHERE rowid=6")
            self.assertIsNone(read(8, attempts=[1, 1, 3, 1]))

    def test_a_tip_and_a_landing_check_are_each_read_only_from_their_own_rows(self):
        self.sealed_tip()
        with closing(sqlite3.connect(history.path())) as db:
            seal, began, ended = db.execute("SELECT verification_shadow, started_at, finished_at "
                                            "FROM landing_decisions").fetchone()
            expected = dict(seal=seal, head_sha="c" * 40, outcome="pass", labels=[], flaky=[], files={},
                            attempts=[1, 1], line="main", started_at=began, finished_at=ended,
                            members=("older", "land"), clean=True)
            self.assertEqual(verification_result.tip_reference(1), expected)
            self.assertTrue(verification_result.suite_passed("main", "a" * 12, SUITE))
            self.attach_trial(["a" * 64])
            for read in (verification_result.clean_split, verification_result.reference,
                         verification_result.split_cost, verification_result.comparison):
                self.assertIsNone(read(1))
            for change in ("kind='landing'", "rerun=1", "narrow=1", "exit=1", "run_id='older'",
                           "tree='" + "d" * 40 + "'", "split_id='" + "d" * 24 + "'",
                           "command=replace(command, 'landing', 'other')", "requested_at=1"):
                with self.subTest(change):
                    db.execute(f"UPDATE checks SET {change} WHERE rowid=3")
                    db.commit()
                    self.assertEqual(verification_result.tip_reference(1), dict(expected, clean=False))
                    self.assertFalse(verification_result.suite_passed("main", "a" * 12, SUITE))
                    db.execute("DELETE FROM checks WHERE rowid=3")
                    db.execute("INSERT INTO checks SELECT * FROM checks WHERE rowid=2")
                    db.execute("UPDATE checks SET command=replace(command, '2/2', '1/2') WHERE rowid=3")
                    db.commit()
                    self.assertEqual(verification_result.tip_reference(1), expected)
            with db:
                db.execute("UPDATE landing_decisions SET decision='check'")
            self.assertIsNone(verification_result.tip_reference(1))
            self.assertIs(verification_result.reference(1)["clean"], False)
            with db:
                db.execute("UPDATE checks SET kind='landing'")
            self.assertIs(verification_result.reference(1)["clean"], True)

    def test_a_red_or_flaky_tip_keeps_its_alert_and_is_never_clean(self):
        case, file, flaky = "tests/test_api.py::test_get", "tests/test_api.py", "tests/test_ui.py"
        self.sealed_tip(evidence=([{"tests": [case]}], [flaky], [[0], [1, 1]]), outcome="fail")
        key, target, other = (hashlib.sha256(name.encode()).hexdigest() for name in (case, file, flaky))
        with closing(sqlite3.connect(history.path())) as db:
            with db:
                db.execute("DELETE FROM checks")
            got = verification_result.tip_reference(1)
            self.assertEqual((got["outcome"], got["labels"], got["files"], got["flaky"], got["attempts"],
                              got["clean"]), ("fail", [key], {key: target}, [other], [1, 2], False))
        self.assertIsNone(verification_result.reference(1))

    def test_a_recovered_tip_is_not_clean_even_with_its_whole_split(self):
        self.sealed_tip(evidence=([], ["tests/test_ui.py"], [[0], [1, 0]]))
        self.assertIs(verification_result.tip_reference(1)["clean"], False)

    def test_a_tip_needs_its_exact_members_its_own_base_and_a_closed_decision(self):
        self.sealed_tip()
        with closing(sqlite3.connect(history.path())) as db:
            seal, = db.execute("SELECT verification_shadow FROM landing_decisions").fetchone()
            for field, value in (
                    ("members", None), ("members", "{"), ("members", '{"older": 1, "land": 2}'),
                    ("members", '["land", "land"]'), ("members", '["older", "other"]'),
                    ("members", '["first", "older", "land"]'), ("members", '["land"]'),
                    ("members", '[1, "land"]'), ("members", '["", "land"]'),
                    ("batch_size", 1), ("batch_size", 3), ("batch_size", None), ("run_id", "other"),
                    ("verification_shadow", seal.replace("b" * 40, "a" * 40, 1)),
                    ("verification_shadow", None), ("verification_alert", None), ("line", "other\0"),
                    ("outcome", None), ("finished_at", None), ("through_check", None), ("decision", "check")):
                with self.subTest(field, value=value):
                    with db:
                        other = db.execute("INSERT INTO landing_decisions SELECT * FROM landing_decisions "
                                           "WHERE rowid=1").lastrowid
                        db.execute(f"UPDATE landing_decisions SET {field}=? WHERE rowid=?", (value, other))
                    self.assertIsNone(verification_result.tip_reference(other))
        for bad in (None, 0, True, "1"):
            self.assertIsNone(verification_result.tip_reference(bad))

    def propose(self, names, run="land", number=1, head="d" * 40, written=20, reason="edited", **fields):
        """The receipt a round keeps of its chosen tests, decided at 20 unless `fields` say otherwise."""
        path = config.RUNS / run / f"round-{number}" / f"selection-{head}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "run_id": run, "round": number, "head_sha": head, "decided_at": 20, "repository_id": "a" * 12,
            "command_fingerprint": hashlib.sha256(SUITE.encode()).hexdigest(), "budget_seconds": 300,
            "tests": [{"name": name, "reason": reason, "estimated_seconds": 3} for name in names], **fields}))
        os.utime(path, (written, written))

    def approve(self, run="land", number=1, head="d" * 40, at=21, verdict="PASS", groups=((None, None),)):
        """A review approved at `at` whose chosen tests ran from 22 to 25, of a change merged at 26."""
        history.start_run(run, repo="acme", started_at=2)
        history.record_review(run, f"review-{number}-{at}", harness="acme", model="model", blocking=0, followup=0,
                              note=0, round=number, verdict=verdict, approved_at=at, reviewed_head_sha=head)
        for split, times in groups:
            with history.check((run, number, "chosen", head, split), SUITE, 20) as ended:
                ended.update(exit=0, selected=times)
        history.observed_merge(run, 26)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("UPDATE checks SET started_at=22, finished_at=25 WHERE kind='chosen'")

    def failed_tip(self):
        self.sealed_tip(evidence=([{"tests": ["fee.t::null", "fee.t::zero", "worker.t", "bad.t", "volatile.t"]}],
                                  ["volatile.t"], [[1, 1], [0]]), outcome="fail")

    def test_a_later_choice_cannot_hide_a_miss_in_one_members_comparison(self):
        self.failed_tip()
        compare = verification_selection.compare
        self.approve("older", groups=[(None, {"fee.t": 2})])
        self.propose(["fee.t"], "older", reference_matches=["worker.t"])
        self.approve()
        self.propose(["worker.t::case", "ok.t"])
        batch = compare(1)
        self.assertEqual((batch["selected"], batch["extra"]["reference_matches"]), (2, 0))
        first = compare(1, member="older", measured=True)
        self.assertEqual(first, dict(batch, members=1, observed=1, choices=1, distinct=1, selected=1,
                                     extra=batch["extra"] | {"reference_matches": 1}))
        self.assertEqual(compare(1, member="land"), dict(batch, members=1, observed=1, choices=2,
                                                         distinct=2, selected=1))
        unknown = compare(1, member="land", measured=True)
        self.assertEqual((unknown["members"], unknown["observed"], unknown["alerts"]), (1, 0, 3))
        self.approve("other")
        self.propose(["bad.t"], "other")
        self.assertIsNone(compare(1, member="other"))
        self.assertEqual(compare(1), batch)

    def test_named_files_are_compared_with_a_tips_alert_by_exact_file(self):
        self.failed_tip()
        self.approve()
        self.propose(["fee.t::a", "fee.t::b", "ok.t"], coedit_matches=["worker.t", "volatile.t", "fee.t"],
                     reference_matches=["worker.t", "bad.t"], removed_reference_matches=["worker.t"],
                     reintroduced_matches=["worker.t"], call_matches=["bad.t"], module_matches=["worker.t"],
                     solo_matches=["worker.t"], argument_matches=["worker.t"], assignment_matches=["worker.t"],
                     message_matches=["worker.t"],
                     path_matches=[{"name": "worker.t::x", "estimated_seconds": 1}])
        extra = dict.fromkeys(verification_selection.PANELS, 0)
        extra.update(coedit_matches=1, path_matches=1, reference_matches=2, removed_reference_matches=1,
                     reintroduced_matches=1, call_matches=1, module_matches=1, solo_matches=1,
                     argument_matches=1, assignment_matches=1, message_matches=1)
        expected = dict(outcome="fail", clean=False, members=2, observed=1, alerts=3, selected=1, extra=extra,
                        choices=2, distinct=2)
        self.assertEqual(verification_selection.compare(1), expected)
        with history.check(("land", 1, "chosen", "d" * 40), SUITE, 20):
            pass    # a retry is no second choice
        self.approve("older")
        self.propose(["fee.t", "./bad.t"], "older", reference_matches=["bad.t"], solo_matches=["bad.t"])
        self.assertEqual(verification_selection.compare(1),
                         dict(expected, observed=2, choices=4, distinct=3,
                              extra=extra | {"solo_matches": 2}))
        with patch.object(verification_selection, "MEMBERS", 1):
            self.assertEqual(verification_selection.compare(1),
                             dict(expected, extra=dict.fromkeys(extra, 0) | {"reference_matches": 1,
                                                                             "solo_matches": 1}))
        # second_matches counts only on receipts proposing a solo_failure.
        self.propose(["fee.t::a", "fee.t::b", "ok.t"],
                     tests=[{"name": "fee.t::a", "reason": "edited", "estimated_seconds": 3},
                            {"name": "fee.t::b", "reason": "edited", "estimated_seconds": 3},
                            {"name": "ok.t", "reason": "solo_failure", "estimated_seconds": 3}],
                     solo_matches=["ok.t"], second_matches=["bad.t"])
        self.propose(["fee.t", "./bad.t"], "older",
                     tests=[{"name": "fee.t", "reason": "edited", "estimated_seconds": 3},
                            {"name": "./bad.t", "reason": "solo_failure", "estimated_seconds": 3}],
                     solo_matches=["./bad.t"], second_matches=["worker.t"])
        self.assertEqual(verification_selection.compare(1)["extra"]["second_matches"], 2)
        with patch.object(verification_selection, "MEMBERS", 1):
            self.assertEqual(verification_selection.compare(1)["extra"]["second_matches"], 1)
        # A runner-up in the roster counts as selected even if its observation did not fit.
        for panels in ({"second_matches": ["bad.t"]}, {}):
            self.propose(["ok.t", "bad.t"],
                         tests=[{"name": "ok.t", "reason": "solo_failure", "estimated_seconds": 3},
                                {"name": "bad.t", "reason": "second_failure", "estimated_seconds": 2}],
                         solo_matches=["ok.t"], **panels)
            got = verification_selection.compare(1)
            self.assertEqual((got["selected"], got["extra"]["second_matches"]), (2, 1))
        # timed_second_matches counts only on receipts proposing solo_failure without second_failure.
        self.propose(["ok.t"], tests=[{"name": "ok.t", "reason": "solo_failure", "estimated_seconds": 3}],
                     solo_matches=["ok.t"], timed_second_matches=["bad.t"])
        self.propose(["fee.t"], "older",
                     tests=[{"name": "fee.t", "reason": "solo_failure", "estimated_seconds": 3}],
                     solo_matches=["fee.t"], timed_second_matches=["worker.t"])
        self.assertEqual(verification_selection.compare(1)["extra"]["timed_second_matches"], 2)
        with patch.object(verification_selection, "MEMBERS", 1):
            self.assertEqual(verification_selection.compare(1)["extra"]["timed_second_matches"], 1)
        # A timed runner-up in the roster counts as selected even if its observation did not fit.
        for panels in ({"timed_second_matches": ["bad.t"]}, {}):
            self.propose(["ok.t", "bad.t"],
                         tests=[{"name": "ok.t", "reason": "solo_failure", "estimated_seconds": 3},
                                {"name": "bad.t", "reason": "timed_second_failure", "estimated_seconds": 2}],
                         solo_matches=["ok.t"], **panels)
            got = verification_selection.compare(1)
            self.assertEqual((got["selected"], got["extra"]["timed_second_matches"]), (2, 1))

    def test_measured_requires_each_exact_case_once_before_counting_files_and_panels(self):
        self.failed_tip()
        a, b = "fee.t::tax", "fee.t#α"
        self.approve(groups=[(None, {b: 0, a: 2.5})])
        self.propose([a, b], reference_matches=["worker.t"])
        expected = verification_selection.compare(1)
        self.assertEqual((expected["choices"], expected["selected"], expected["extra"]["reference_matches"]),
                         (1, 1, 1))
        self.approve("older")
        self.propose(["bad.t"], "older", coedit_matches=["worker.t"])
        self.assertEqual(verification_selection.compare(1, measured=True), expected)
        for names in ([], [a], [a, b, b], [a, "fee.t"], [a, "fee.t#β"], [a, b, "more.t"]):
            with self.subTest(names=names):
                self.propose(names)
                self.assertEqual(verification_selection.compare(1, measured=True)["observed"], 0)
        self.propose([a, b])
        with closing(sqlite3.connect(history.path())) as db:
            with db:
                db.execute("INSERT INTO checks SELECT * FROM checks WHERE kind='chosen' AND run_id='land'")
            self.assertEqual(verification_selection.compare(1, measured=True)["observed"], 0)
            with db:
                db.execute("DELETE FROM checks WHERE rowid=last_insert_rowid()")
            self.assertEqual(verification_selection.compare(1, measured=True)["observed"], 1)
            with db:
                db.execute("ALTER TABLE checks DROP COLUMN selected_times")
            self.assertEqual(verification_selection.compare(1, measured=True)["observed"], 0)
            self.assertEqual(verification_selection.compare(1)["observed"], 2)
            self.assertNotIn("selected_times", {row[1] for row in db.execute("PRAGMA table_info(checks)")})

    def test_omissions_measure_labels_but_lose_alert_files_per_member(self):
        self.failed_tip()
        token = "a" * 24
        self.approve(groups=[(token + ":2/2", {"volatile.t": 4, "worker.t": 2.5}),
                             (token + ":1/2", {"fee.t#kept": 0.5, "bad.t": 0, "fee.t": 10})])
        self.propose(["worker.t", "fee.t", "bad.t", "volatile.t", "fee.t#kept"],
                     reason="ranked", shadow_omissions=[0, 1, 2, 3])
        self.approve("older", groups=[(None, {"ok.t": 11, "worker.t::x": 5})])
        self.propose(["worker.t::x", "ok.t"], "older", shadow_omissions=[])
        # A kept case still names fee.t. Only the other member still names worker.t.
        expected = dict(outcome="fail", clean=False, members=2, observed=2, labels=7, omitted=4,
                        seconds=33, omitted_seconds=16.5, alerts=3, selected=3, retained=2, exposed=2)
        self.assertEqual(verification_selection.compare_omissions(1), expected)
        self.assertIsNone(verification_selection.compare_omissions(2))
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("UPDATE checks SET selected_times=NULL WHERE split_id=?", (token + ":1/2",))
        self.assertEqual(verification_selection.compare_omissions(1),
                         dict(expected, observed=1, labels=2, omitted=0, seconds=16, omitted_seconds=0,
                              selected=1, retained=1, exposed=0))

    def test_only_a_valid_trial_on_a_measured_receipt_counts_towards_omissions(self):
        self.failed_tip()
        self.approve("older", groups=[(None, {"bad.t": 1})])
        self.propose(["bad.t"], "older", shadow_omissions=[])
        expected = verification_selection.compare_omissions(1)
        names = ["worker.t", "fee.t::case", "./other.t", "ok.t"]
        self.approve(groups=[(None, dict.fromkeys(names, 2))])
        self.propose(names, reason="ranked")
        self.assertEqual(verification_selection.compare_omissions(1), expected)
        for positions in (None, False, {}, [False], [-1], [4], [0.0], ["0"], [0, 0], [3, 0], [1], [0, 2]):
            with self.subTest(positions=positions):
                self.propose(names, reason="ranked", shadow_omissions=positions)
                self.assertEqual(verification_selection.compare_omissions(1), expected)
                self.assertEqual(verification_selection.compare(1, measured=True)["observed"], 2)
        for price in (None, True, 0, -1, "1", float("inf"), float("nan"), 10**400):
            with self.subTest(price=price):
                tests = [dict(name=name, reason="ranked", estimated_seconds=price) for name in names]
                self.propose(names, tests=tests, shadow_omissions=[0])
                self.assertEqual(verification_selection.compare_omissions(1), expected)
        self.propose(names, shadow_omissions=[0])
        self.assertEqual(verification_selection.compare_omissions(1), expected)
        self.propose(names, reason="ranked", shadow_omissions=[0], second_matches=["bad.t"])
        self.assertEqual(verification_selection.compare_omissions(1), expected)
        self.propose(names, reason="ranked", shadow_omissions=[0])
        self.assertEqual(verification_selection.compare_omissions(1)["observed"], 2)

    def test_omissions_cannot_report_a_partial_total_on_overflow(self):
        self.sealed_tip()
        for run in ("land", "older"):
            self.approve(run, groups=[(None, {"a.t": 1e308})])
            self.propose(["a.t"], run, shadow_omissions=[])
        self.assertEqual(verification_selection.compare(1, measured=True)["observed"], 2)
        self.assertIsNone(verification_selection.compare_omissions(1))

    def test_a_test_that_ran_without_a_time_leaves_its_proposal_unmeasured(self):
        self.failed_tip()
        self.approve(groups=[(None, {"ok.t": 2, "bad.t": None})])
        self.propose(["ok.t", "bad.t"], reason="ranked", shadow_omissions=[1])
        self.assertEqual(verification_selection.compare(1)["observed"], 1)
        self.assertEqual(verification_selection.compare(1, measured=True)["observed"], 0)
        self.assertEqual(verification_selection.compare_omissions(1)["observed"], 0)
        self.assertEqual(verification_selection.whole_files(config.RUNS / "land", "d" * 40, SUITE),
                         {"ok.t": "ok.t", "bad.t": "bad.t"})

    def test_measured_needs_one_complete_chosen_split_in_any_order(self):
        self.failed_tip()
        token = "a" * 24
        first, second = token + ":1/2", token + ":2/2"
        self.approve(groups=[(second, {"worker.t": 1}), (first, {"fee.t": 3})])
        self.propose(["fee.t", "worker.t"])
        observed = lambda: verification_selection.compare(1, measured=True)["observed"]
        with closing(sqlite3.connect(history.path())) as db, patch.object(verification_selection, "CHECKS", 2):
            row, rerun = db.execute("SELECT rowid, rerun FROM checks WHERE split_id=?", (first,)).fetchone()
            self.assertEqual((rerun, observed()), (1, 1))
            for field, value in (
                    *(("split_id", split) for split in (None, second, token + ":01/2", token + ":1/3",
                                                        token + ":3/2", "b" * 24 + ":1/2")),
                    ("command", "other"), ("exit", None), ("exit", 1), ("narrow", 1), ("narrow", None),
                    ("requested_at", 19), ("requested_at", 23), ("started_at", 26), ("finished_at", 27),
                    ("selected_times", None), ("selected_times", zlib.compress(b'{"fee.t":1,"worker.t":2}')),
                    ("selected_times", zlib.compress(b'{"fee.t":0}'))):
                with self.subTest(field=field, value=value):
                    old, = db.execute(f"SELECT {field} FROM checks WHERE rowid=?", (row,)).fetchone()
                    with db:
                        db.execute(f"UPDATE checks SET {field}=? WHERE rowid=?", (value, row))
                    self.assertEqual(observed(), 0)
                    with db:
                        db.execute(f"UPDATE checks SET {field}=? WHERE rowid=?", (old, row))
            self.assertEqual(observed(), 1)
            # Even an unfinished attempt past the row limit contradicts the complete split.
            with history.check(("land", 1, "chosen", "d" * 40), SUITE, 30):
                pass
            self.assertEqual(observed(), 0)
            self.assertEqual(verification_selection.compare(1)["observed"], 1)

    def test_one_chosen_group_can_have_its_own_helper_split_but_not_be_a_rerun(self):
        self.failed_tip()
        self.approve(groups=[("a" * 24 + ":1/1", {"fee.t": 1})])
        self.propose(["fee.t"])
        self.assertEqual(verification_selection.compare(1, measured=True)["observed"], 1)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("UPDATE checks SET rerun=1 WHERE kind='chosen'")
        self.assertEqual(verification_selection.compare(1, measured=True)["observed"], 0)

    def test_measured_requires_one_bounded_stream_of_valid_times_per_group(self):
        self.failed_tip()
        self.approve()
        self.propose(["a", "b"])
        raw = b'{"a":1,"b":2}'
        good = zlib.compress(raw)
        with closing(sqlite3.connect(history.path())) as db:
            def observe(blob):
                with db:
                    db.execute("UPDATE checks SET selected_times=? WHERE kind='chosen'", (blob,))
                return verification_selection.compare(1, measured=True)["observed"]

            self.assertEqual(observe(good), 1)
            for blob in (good[:-1], good + b"x", good + good, raw, raw.decode(),
                         zlib.compress(raw.decode().encode("utf-16")), zlib.compress(b'{"a":0,"a":1,"b":2}'),
                         zlib.compress(b'["a","b"]'), zlib.compress(b'{"a":1e308,"b":1e308}'),
                         *(zlib.compress(raw.replace(b"1", bad)) for bad in
                           (b"true", b"null", b'"1"', b"-1", b"NaN", b"Infinity", b"1e999"))):
                with self.subTest(blob=blob):
                    self.assertEqual(observe(blob), 0)
            self.propose(["a b"])
            self.assertEqual(observe(zlib.compress(b'{"a b":1}')), 0)

    def test_the_byte_limits_cover_all_groups_together(self):
        self.failed_tip()
        token = "b" * 24
        self.approve(groups=[(token + ":1/2", None), (token + ":2/2", None)])
        self.propose(["a", "b"])
        with closing(sqlite3.connect(history.path())) as db, patch.object(verification_selection, "RECEIPT", 1024):
            # Exactly full expanded, over expanded, then over compressed alone.
            for size, level, expected in ((512, 6, 1), (513, 6, 0), (512, 0, 0)):
                with db:
                    for k, name in enumerate(("a", "b"), 1):
                        blob = zlib.compress(json.dumps({name: 1}).encode().ljust(size), level)
                        db.execute("UPDATE checks SET selected_times=? WHERE split_id=?", (blob, f"{token}:{k}/2"))
                self.assertEqual(verification_selection.compare(1, measured=True)["observed"], expected)

    def test_a_damaged_case_suffix_cannot_turn_into_a_file_match(self):
        self.failed_tip()
        self.approve("older")
        self.propose(["bad.t::good"], "older")
        self.approve()
        for suffix in ("\0tail", "\nworker.t", "\ufffd", "\ud800", "é" * 2048):
            for key in ("tests", "path_matches", "reference_matches"):
                with self.subTest(key=key, suffix=suffix[:10]):
                    name = "fee.t#case" + suffix
                    entry = name if key == "reference_matches" else {"name": name}
                    self.propose(["worker.t"], **{key: [entry]})
                    found = verification_selection.compare(1)
                    self.assertEqual((found["observed"], found["selected"], found["choices"]), (1, 1, 1))
                    self.assertFalse(any(found["extra"].values()))
        self.propose(["fee.t#café", "./worker.t"])
        found = verification_selection.compare(1)
        self.assertEqual((found["observed"], found["selected"], found["choices"]), (2, 2, 3))

    def test_a_receipt_or_check_that_does_not_match_leaves_its_run_unknown(self):
        self.failed_tip()
        self.approve(groups=[(None, {"fee.t": 3})])
        other = "python3 tests/other.py"
        fingerprint = hashlib.sha256(other.encode()).hexdigest()
        observed = lambda: verification_selection.compare(1)["observed"]
        solo_test = [{"name": "fee.t", "reason": "solo_failure", "estimated_seconds": 3}]
        pair_tests = [*solo_test, {"name": "ok.t", "reason": "second_failure", "estimated_seconds": 2}]
        for fields in ({"run_id": "older"}, {"round": 2}, {"round": True}, {"head_sha": "e" * 40},
                       {"decided_at": 22}, {"decided_at": None}, {"decided_at": 10**400}, {"written": 22},
                       {"command_fingerprint": fingerprint}, {"tests": None}, {"tests": ["fee.t"]},
                       {"tests": [{"name": "::null"}]}, {"coedit_matches": [1]}, {"coedit_matches": "fee.t"},
                       {"reintroduced_matches": [None]}, {"module_matches": [None]}, {"module_matches": "fee.t"},
                       {"argument_matches": ["worker.t", "bad.t"]}, {"argument_matches": "bad.t"},
                       {"assignment_matches": ["worker.t", "bad.t"]}, {"assignment_matches": "bad.t"},
                       {"assignment_matches": [None]}, {"message_matches": ["worker.t", "bad.t"]},
                       {"message_matches": "bad.t"}, {"message_matches": [None]},
                       {"solo_matches": [None]}, {"solo_matches": "fee.t"},
                       {"solo_matches": ["worker.t", "bad.t"]}, {"second_matches": ["bad.t"]},
                       {"tests": solo_test, "second_matches": [None]},
                       {"tests": solo_test, "second_matches": "fee.t"},
                       {"tests": solo_test, "second_matches": ["worker.t", "bad.t"]},
                       {"timed_second_matches": ["bad.t"]},
                       {"tests": solo_test, "timed_second_matches": [None]},
                       {"tests": solo_test, "timed_second_matches": "fee.t"},
                       {"tests": solo_test, "timed_second_matches": ["worker.t", "bad.t"]},
                       {"tests": solo_test, "second_matches": ["worker.t"], "timed_second_matches": ["bad.t"]},
                       {"tests": pair_tests, "timed_second_matches": ["bad.t"]}):
            with self.subTest(str(fields)[:60]):
                self.propose(["fee.t"], **fields)
                self.assertEqual(observed(), 0)
        for panel in ("second_matches", "timed_second_matches"):
            self.propose(["fee.t"], solo_matches=["worker.t"], **{panel: ["bad.t"]})
            for measured in (False, True):
                got = verification_selection.compare(1, measured=measured)
                self.assertEqual((got["observed"], got["extra"][panel]), (0, 0))
            self.propose(["fee.t"], tests=solo_test, **{panel: ["bad.t"]})
            for measured in (False, True):
                got = verification_selection.compare(1, measured=measured)
                self.assertEqual((got["observed"], got["extra"][panel]), (1, 1))
        self.propose(["fee.t"])
        with patch.object(verification_selection, "RECEIPT", 100):
            self.assertEqual(observed(), 0)
        with closing(sqlite3.connect(history.path())) as db:
            def set_to(table, column, value):
                where = "run_id='land'" + " AND kind LIKE 'chosen%'" * (table == "checks")
                kept, = db.execute(f"SELECT {column} FROM {table} WHERE {where}").fetchone()
                with db:
                    db.execute(f"UPDATE {table} SET {column}=? WHERE {where}", (value,))
                return kept

            for table, column, value in (
                    ("checks", "tree", "e" * 40), ("checks", "round", 2), ("checks", "kind", "chosen-rest"),
                    ("checks", "command", other), ("checks", "started_at", 19), ("checks", "finished_at", 27),
                    ("checks", "finished_at", 21), ("checks", "finished_at", None), ("runs", "merge_observed_at", None),
                    ("runs", "merge_observed_at", 10001), ("runs", "merge_observed_at", 24),
                    ("reviews", "verdict", "FAIL"), ("reviews", "approved_at", None), ("reviews", "round", 2)):
                with self.subTest(table, column=column, value=value):
                    kept = set_to(table, column, value)
                    self.assertEqual(observed(), 0)
                    set_to(table, column, kept)
                    self.assertEqual(observed(), 1)
            # The change's own evidence agrees, on another command than the tip ran.
            set_to("checks", "command", other)
            self.propose(["fee.t"], command_fingerprint=fingerprint)
            self.assertEqual(observed(), 0)
            # So does all of it on a head that is no commit.
            set_to("checks", "command", SUITE)
            for table, column in (("checks", "tree"), ("reviews", "reviewed_head_sha")):
                set_to(table, column, "d" * 39)
            self.propose(["fee.t"], head="d" * 39)
            self.assertEqual(observed(), 0)

    def test_only_the_last_approval_before_the_merge_names_its_files(self):
        self.failed_tip()
        self.approve()
        self.propose(["fee.t"])
        self.approve(number=2, head="e" * 40, at=22)
        self.assertEqual(verification_selection.compare(1)["observed"], 0)
        self.propose(["worker.t", "bad.t"], number=2, head="e" * 40)
        self.approve(number=3, head="f" * 40, at=23, verdict="FAIL")
        self.approve(number=4, head="f" * 40, at=27)
        found = verification_selection.compare(1)
        self.assertEqual((found["observed"], found["selected"], found["choices"]), (1, 2, 2))
        for at in (22, None):   # as late as the last, or perhaps later
            with self.subTest(at=at):
                self.approve(number=5, head="f" * 40, at=at)
                self.assertEqual(verification_selection.compare(1)["observed"], 0)
                with closing(sqlite3.connect(history.path())) as db, db:
                    db.execute("DELETE FROM reviews WHERE round=5")

    def test_a_failure_that_names_no_test_is_told_from_a_clean_result(self):
        self.sealed_tip()
        self.sealed_tip(evidence=([], [], [[1, 1], [0]]), outcome="fail")
        for decision, outcome, clean in ((1, "pass", True), (2, "fail", False)):
            found = verification_selection.compare(decision)
            self.assertEqual((found["outcome"], found["clean"], found["alerts"], found["observed"]),
                             (outcome, clean, 0, 0))
        self.assertIsNone(verification_selection.compare(3))

    def measure_pieces(self, db):
        with db:
            db.execute("UPDATE landing_decisions SET finished_at=10020")
            db.execute("UPDATE checks SET place='acme', cpu_seconds=1, box_cpu_seconds=2*rowid, "
                       "peak_mb=10*rowid, started_at=10000+rowid, finished_at=10006 WHERE rowid IN (2,3)")

    def test_split_cost_reads_the_sealed_pieces_and_their_measurements_in_one_snapshot(self):
        self.sealed_split(evidence=([], [], [[0], [0]]))
        self.record_pieces(("1/3",))  # another unmeasured share after the sealed range
        with closing(sqlite3.connect(history.path())) as writer:
            self.measure_pieces(writer)
            expected = dict(split=verification_result.clean_split(1), head="c" * 40, commands=digest(SUITE),
                            place="acme", box_cpu_seconds=10, max_box_cpu_seconds=6, max_seconds=4, peak_mb=30)

            def change_before_pieces(sql):
                if "FROM checks" in sql:
                    with writer:
                        writer.execute("UPDATE checks SET box_cpu_seconds=7 WHERE rowid=2")

            reader = history._connect(readonly=True)
            reader.set_trace_callback(change_before_pieces)
            with patch.object(history, "_connect", return_value=reader) as connect:
                self.assertEqual(verification_result.split_cost(1), expected)
            connect.assert_called_once_with(readonly=True)
            self.assertEqual(verification_result.split_cost(1),
                             dict(expected, box_cpu_seconds=13, max_box_cpu_seconds=7))
            with writer:
                writer.execute("UPDATE checks SET rerun=1 WHERE rowid=3")
            self.assertIsNone(verification_result.split_cost(1))

    def test_split_cost_needs_all_measurements_on_one_machine(self):
        self.sealed_split(evidence=([], [], [[0], [0]]))
        with closing(sqlite3.connect(history.path())) as db:
            prior = verification_result.reference(1)
            for change in ("place='other'", "started_at=finished_at", "box_cpu_seconds=NULL",
                           "box_cpu_seconds=0", "box_cpu_seconds=1e999", "box_cpu_seconds='bad'",
                           "peak_mb=NULL", "peak_mb=-1", "peak_mb=1e999", "peak_mb=x'01'"):
                with self.subTest(change):
                    self.measure_pieces(db)
                    with db:
                        db.execute(f"UPDATE checks SET {change} WHERE rowid=2")
                    self.assertIsNone(verification_result.split_cost(1))
            self.measure_pieces(db)
            for place in (None, " \t", "acme\0", b"acme", "x" * (verification_result.TEXT + 1)):
                with self.subTest(str(place)[:20]):
                    with db:
                        db.execute("UPDATE checks SET place=?", (place,))
                    self.assertIsNone(verification_result.split_cost(1))
            with db:
                db.execute("UPDATE checks SET place='acme', box_cpu_seconds=1e308")
            self.assertIsNone(verification_result.split_cost(1))
            with db:
                db.execute("ALTER TABLE checks DROP COLUMN box_cpu_seconds")
            self.assertIsNone(verification_result.split_cost(1))
            self.assertEqual(verification_result.reference(1), prior)

    def test_same_tree_cost_prices_only_the_newest_check_of_that_tree_among_recent_decisions(self):
        self.sealed_split(evidence=([], [], [[0], [0]]))
        tree = "b" * 40

        def newest():
            return verification_result.same_tree_cost("main", tree)

        with closing(sqlite3.connect(history.path())) as db:
            self.measure_pieces(db)
            expected = dict(verification_result.split_cost(1), decision=1)
            self.assertIsNone(newest())  # without the index, unavailable
            db.execute(landing_history._REPLAY_INDEX)
            self.assertEqual(newest(), expected)
            for line, asked in (("Main", tree), ("main", "c" * 40), ("other", tree), ("", tree),
                                (b"main", tree), ("\ud800", tree), ("main", tree[1:]),
                                ("main", tree.upper()), ("main", None)):
                with self.subTest(line=line, tree=asked):
                    self.assertIsNone(verification_result.same_tree_cost(line, asked))
            for read in (verification_result.clean_split, verification_result.reference,
                         verification_result.split_cost, verification_result.comparison):
                self.assertIsNone(read(("main", tree)))
            for rowid, found in ((0, None), (1, expected)):
                with db:
                    db.execute("UPDATE landing_decisions SET rowid=?", (rowid,))
                self.assertEqual(newest(), found)

            def add(*rows):
                with db:
                    db.executemany("INSERT INTO landing_decisions(line, tree_sha, decision) VALUES (?, ?, ?)",
                                   rows)

            def check_again_before_pieces(sql):
                if "FROM checks" in sql:
                    add(("main", tree, "check"))

            reader = history._connect(readonly=True)
            reader.set_trace_callback(check_again_before_pieces)
            with patch.object(history, "_connect", return_value=reader) as connect:
                self.assertEqual(newest(), expected)
            connect.assert_called_once_with(readonly=True)
            self.assertIsNone(newest())  # the open check is the newest: no older one stands in
            with db:
                db.execute("DELETE FROM landing_decisions WHERE rowid>1")
            # Holds count toward the bound; other lines and decisions do not. Neither can a tree too
            # long to load hide the match.
            big = "d" * (4 * verification_result.TEXT + 1)
            add(("other", tree, "check"), ("main", tree, "probe"), ("main", "c" * 40, "check"),
                ("main", big, "check"), ("main", big, "hold"),
                *[("main", tree, "hold")] * (batch_replay.LIMIT - 4))
            self.assertEqual(newest(), expected)
            add(("main", tree, "hold"))
            self.assertIsNone(newest())

    def test_a_recovered_failure_inside_a_passing_piece_is_still_visible(self):
        self.sealed_split(evidence=([], ["test_api"], [[0], [1, 0]]))
        with closing(sqlite3.connect(history.path())) as db:
            self.measure_pieces(db)
            seal, = db.execute("SELECT verification_shadow FROM landing_decisions").fetchone()
            label = hashlib.sha256(b"test_api").hexdigest()
            self.assertEqual(verification_result.clean_split(1), ("a" * 12, "b" * 24, 2))
            self.assertEqual(verification_result.reference(1), {
                "seal": seal, "head_sha": "c" * 40, "outcome": "pass", "labels": [],
                "flaky": [label], "attempts": [1, 2], "clean": False})
            for attempts, flaky in (([1, 2], []), ([1, 1], [label]), ([1], []), ([1, 1, 1], [])):
                with db:
                    raw = json.dumps(dict(v=1, attempts=attempts, labels=[], flaky=flaky))
                    db.execute("UPDATE landing_decisions SET verification_alert=?", (raw,))
                self.assertIs(verification_result.reference(1)["clean"], False)
                self.assertIsNone(verification_result.split_cost(1))

    def test_a_red_alert_survives_incomplete_command_rows_but_requires_a_sealed_decision(self):
        self.sealed_split(evidence=([{"tests": ["test_api"]}], ["test_api"], [[0], [1, 1]]),
                          outcome="fail")
        with closing(sqlite3.connect(history.path())) as db:
            with db:
                db.execute("DELETE FROM checks")
            seal, = db.execute("SELECT verification_shadow FROM landing_decisions").fetchone()
            label = hashlib.sha256(b"test_api").hexdigest()
            self.assertEqual(verification_result.reference(1), {
                "seal": seal, "head_sha": "c" * 40, "outcome": "fail", "labels": [label],
                "flaky": [label], "attempts": [1, 2], "clean": False})
            for change in ("decision='probe'", "run_id=' '", "outcome='short'", "finished_at=NULL",
                           "started_at=0", "finished_at=started_at-1", "through_check=after_check",
                           "after_check=-1", "verification_shadow=NULL", "tree_sha=head_sha"):
                with self.subTest(change):
                    with db:
                        other = db.execute("INSERT INTO landing_decisions SELECT * FROM landing_decisions "
                                           "WHERE rowid=1").lastrowid
                        db.execute(f"UPDATE landing_decisions SET {change} WHERE rowid=?", (other,))
                    self.assertIsNone(verification_result.reference(other))

    def test_the_seal_alert_and_pieces_share_one_snapshot(self):
        self.sealed_split(evidence=([], [], [[0], [0]]))
        reader = history._connect(readonly=True)
        with closing(sqlite3.connect(history.path())) as writer:
            seal, = writer.execute("SELECT verification_shadow FROM landing_decisions").fetchone()
            changed = seal.replace(digest(SUITE), digest("other")) + " "

            def change_before_pieces(sql):
                if "FROM checks" in sql:
                    with writer:
                        writer.execute("UPDATE landing_decisions SET verification_shadow=?", (changed,))
                        writer.execute("UPDATE checks SET rerun=1")

            reader.set_trace_callback(change_before_pieces)
            with patch.object(history, "_connect", return_value=reader) as connect:
                during = verification_result.reference(1)
            connect.assert_called_once_with(readonly=True)
            self.assertEqual((during["seal"], during["clean"]), (seal, True))
            with writer:
                writer.execute("UPDATE checks SET rerun=0")
            after = verification_result.reference(1)
            self.assertEqual((after["seal"], after["clean"]), (changed, False))

    def test_missing_malformed_or_oversized_alerts_have_no_reference(self):
        self.sealed_split()
        self.assertIsNone(verification_result.reference(1))
        a, b = "a" * 64, "b" * 64
        fields = dict(v=1, labels=[], flaky=[], attempts=[1, 1])
        raw = json.dumps(fields)
        invalid = [None, raw.encode(), "{", "[]", raw[:-1] + ', "v":1}', raw + " " * 65536,
                   json.dumps(dict(v=1, labels=[], attempts=[1]))]
        for field, values in (
                ("v", [True, 1.0, 2]), ("extra", [[]]), ("labels", [[a], ""]),
                ("flaky", [[b, a], [a, a], [a.upper()], [a[:-1]], [{}], None]),
                ("attempts", [[], "1", [True], [1.0], [0], [17], [1] * 1025])):
            invalid.extend(json.dumps({**fields, field: value}) for value in values)
        with closing(sqlite3.connect(history.path())) as db:
            db.execute("ALTER TABLE landing_decisions ADD COLUMN verification_alert TEXT")
            for bad in invalid:
                with self.subTest(str(bad)[:100]):
                    with db:
                        db.execute("UPDATE landing_decisions SET verification_alert=?", (bad,))
                    self.assertIsNone(verification_result.reference(1))
            self.assertEqual(verification_result.clean_split(1), ("a" * 12, "b" * 24, 2))

    def attach_trial(self, asked, outcome="pass", labels=(), *, forecast_raw=..., trial_raw=...,
                     trial_changes=None, result_changes=None, late=False, rowid=1):
        with closing(sqlite3.connect(history.path())) as db:
            cols = {col[1] for col in db.execute("PRAGMA table_info(landing_decisions)")}
            for col in ("verification_forecast", "verification_trial"):
                if col not in cols:
                    db.execute(f"ALTER TABLE landing_decisions ADD COLUMN {col} TEXT")
            head, tree, started, ended = db.execute(
                "SELECT head_sha, tree_sha, started_at, finished_at FROM landing_decisions WHERE rowid=?",
                (rowid,)).fetchone()
            forecast = (json.dumps(dict(v=1, sample=dict(files=asked, known_seconds=1)))
                        if forecast_raw is ... else forecast_raw)
            evidence = dict(kind="selected", asked=asked, commit=head, tree=tree, rules="e" * len(head),
                            command_sha256=digest(SUITE), reported=len(set(asked).union(labels)),
                            outcome=outcome, labels=list(labels), flaky=[], absent=[], seconds=0.5,
                            box_cpu_seconds=None, peak_mb=None) | (result_changes or {})
            src = forecast.encode() if type(forecast) is str else b""
            trial = (json.dumps(dict(v=1, forecast=hashlib.sha256(src).hexdigest(), started_at=started,
                                     finished_at=ended, late=late, result=evidence) | (trial_changes or {}))
                     if trial_raw is ... else trial_raw)
            with db:
                db.execute("UPDATE landing_decisions SET verification_forecast=?, verification_trial=? "
                           "WHERE rowid=?", (forecast, trial, rowid))
            return forecast, trial, started, ended

    def test_comparison_scores_clean_passes_failures_late_trials_and_nullable_costs(self):
        a, b, c = landing_history._digests(["tests/a.py", "tests/b.py", "tests/c.py"])
        self.sealed_split(evidence=([], [], [[0], [0]]))
        with closing(sqlite3.connect(history.path())) as db:
            with db:
                db.execute("UPDATE landing_decisions SET started_at=10000, finished_at=10010 WHERE rowid=1")
            self.attach_trial([a], "pass", trial_changes=dict(started_at=10001, finished_at=10004))
            got = verification_result.comparison(1)
            self.assertEqual(got["reference"], verification_result.reference(1))
            self.assertEqual((got["verdict"], got["missed"], got["late"], got["elapsed"], got["whole_seconds"],
                              got["result"]["box_cpu_seconds"], got["result"]["peak_mb"]),
                             ("agree", [], False, 4, 10, None, None))
            self.attach_trial([a], "pass", result_changes=dict(box_cpu_seconds=1.25, peak_mb=64.0))
            res = verification_result.comparison(1)["result"]
            self.assertEqual((res["box_cpu_seconds"], res["peak_mb"]), (1.25, 64.0))
            origins = (1, {}), (2, dict(place="helper"))
            for (v, origin), (outcome, labels, late, finish, expected) in itertools.product(origins, (
                    ("fail", [a], False, 10010, ("extra", [], False, 10)),
                    ("unknown", [a], False, 10010, ("unknown", [], False, 10)),
                    ("pass", [], True, 10010, ("agree", [], True, 10)),
                    ("pass", [], False, 10013, ("agree", [], True, 13)))):
                self.attach_trial([a], outcome, labels, late=late, result_changes=origin,
                                  trial_changes=dict(v=v, started_at=10001, finished_at=finish))
                got = verification_result.comparison(1)
                self.assertEqual((got["verdict"], got["missed"], got["late"], got["elapsed"]), expected)
                self.assertEqual({k: got["result"].get(k) for k in ("place", "box_cpu_seconds", "peak_mb")},
                                 dict(place=None, box_cpu_seconds=None, peak_mb=None) | origin)
            # Named and unnamed failures survive deleted check rows; late results keep their verdict.
            with db:
                db.execute("DELETE FROM checks")
                db.execute("UPDATE landing_decisions SET outcome='fail', verification_alert=? WHERE rowid=1",
                           (json.dumps(dict(v=1, labels=[a, b], flaky=[], attempts=[1, 1])),))
            for (v, origin), (outcome, labels, verdict, missed) in itertools.product(origins, (
                    ("pass", [], "miss", [a, b]), ("fail", [a, b], "caught", []),
                    ("fail", [a], "different", [b]), ("fail", [a, b, c], "different", []),
                    ("fail", [c], "different", [a, b]), ("unknown", [a], "unknown", []))):
                self.attach_trial([a], outcome, labels, late=True, result_changes=origin,
                                  trial_changes=dict(v=v, started_at=10000, finished_at=10012))
                got = verification_result.comparison(1)
                self.assertEqual(got["result"].get("place"), origin.get("place"))
                self.assertEqual((got["verdict"], got["missed"], got["late"]), (verdict, missed, True))
            with db:
                db.execute("UPDATE landing_decisions SET verification_alert=? WHERE rowid=1",
                           (json.dumps(dict(v=1, labels=[], flaky=[], attempts=[1, 1])),))
            for outcome, labels, verdict in (("pass", [], "miss"), ("fail", [a], "different"),
                                             ("unknown", [], "unknown")):
                self.attach_trial([a], outcome, labels)
                got = verification_result.comparison(1)
                self.assertEqual((got["verdict"], got["missed"]), (verdict, []))
            # 64-character SHA-256 repositories require a 64-character rules OID.
            wide = landing_history._shadow_payload("main", "b" * 64, "c" * 64, ("a" * 64, "b" * 64, (SUITE,)))
            with db:
                db.execute("UPDATE landing_decisions SET tree_sha=?, head_sha=?, verification_shadow=? "
                           "WHERE rowid=1", ("b" * 64, "c" * 64, wide))
        self.attach_trial([a], "pass")
        self.assertEqual(verification_result.comparison(1)["verdict"], "miss")
        self.attach_trial([a], "pass", result_changes=dict(rules="e" * 40))
        self.assertIsNone(verification_result.comparison(1))

    def test_comparison_never_counts_recovered_or_incomplete_passes_as_clean(self):
        a = hashlib.sha256(b"tests/a.py").hexdigest()
        self.sealed_split(evidence=([], ["tests/a.py"], [[0], [1, 0]]))
        for outcome, labels in (("pass", []), ("fail", [a])):
            self.attach_trial([a], outcome, labels)
            got = verification_result.comparison(1)
            self.assertEqual((got["reference"]["clean"], got["verdict"], got["missed"]), (False, "unknown", []))
        with closing(sqlite3.connect(history.path())) as db:
            for attempts, flaky in (([1, 2], []), ([1, 1], [a]), ([1], [])):
                with db:
                    db.execute("UPDATE landing_decisions SET verification_alert=?",
                               (json.dumps(dict(v=1, labels=[], flaky=flaky, attempts=attempts)),))
                self.attach_trial([a], "pass")
                got = verification_result.comparison(1)
                self.assertEqual((got["reference"]["clean"], got["verdict"]), (False, "unknown"))
            # Partial failure while reading checks (oversized piece or work limit) still yields unknown.
            with db:
                db.execute("UPDATE landing_decisions SET verification_alert=?",
                           (json.dumps(dict(v=1, labels=[], flaky=[], attempts=[1, 1])),))
                db.execute("UPDATE checks SET command=?", ("x" * (verification_result.TEXT + 1),))
        self.sealed_split(tips=20000, evidence=([], [], [[0], [0]]))
        for rowid in (1, 2):
            self.attach_trial([a], "pass", rowid=rowid)
            got = verification_result.comparison(rowid)
            self.assertEqual((got["reference"]["clean"], got["verdict"], got["missed"]), (False, "unknown", []))

    def test_comparison_reads_forecast_trial_alert_and_pieces_in_one_snapshot(self):
        a = hashlib.sha256(b"tests/a.py").hexdigest()
        self.sealed_split(evidence=([], [], [[0], [0]]))
        self.assertIsNone(verification_result.comparison(1))
        with closing(sqlite3.connect(history.path())) as db:
            self.assertFalse({"verification_forecast", "verification_trial"}
                             & {col[1] for col in db.execute("PRAGMA table_info(landing_decisions)")})
        forecast, _, _, _ = self.attach_trial([a], "pass")
        reader = history._connect(readonly=True)
        with closing(sqlite3.connect(history.path())) as writer:
            seal, = writer.execute("SELECT verification_shadow FROM landing_decisions").fetchone()

            def mutate_before_checks(sql):
                if "FROM checks" in sql:
                    with writer:
                        writer.execute("UPDATE landing_decisions SET verification_forecast=?", (forecast + " ",))
                        writer.execute("UPDATE checks SET rerun=1")

            reader.set_trace_callback(mutate_before_checks)
            with patch.object(history, "_connect", return_value=reader) as connect:
                during = verification_result.comparison(1)
            connect.assert_called_once_with(readonly=True)
            self.assertEqual((during["reference"]["seal"], during["reference"]["clean"], during["verdict"]),
                             (seal, True, "agree"))
            self.assertIsNone(verification_result.comparison(1))
            with writer:
                writer.execute("UPDATE landing_decisions SET verification_forecast=?", (forecast,))
            after = verification_result.comparison(1)
            self.assertEqual((after["reference"]["clean"], after["verdict"]), (False, "unknown"))

    def test_comparison_rejects_missing_stale_malformed_and_oversized_evidence(self):
        a, b = landing_history._digests(["tests/a.py", "tests/b.py"])
        self.sealed_split(evidence=([], [], [[0], [0]]))
        many = sorted(hashlib.sha256(f"t{i}.py".encode()).hexdigest()
                      for i in range(verification_patterns.MAX_OUTPUT + 1))
        self.attach_trial(many[:-1], "pass")
        self.assertEqual(verification_result.comparison(1)["verdict"], "agree")
        forecast, trial, started, _ = self.attach_trial([a], "pass")
        for bad_id in (0, -1, True, "1", 99):
            self.assertIsNone(verification_result.comparison(bad_id))
        parsed = json.loads(trial)
        for raw in (None, forecast.encode(), "{", "[]", forecast[:-1] + ', "v":1}',
                    forecast.replace('"known_seconds": 1', '"known_seconds": NaN'),
                    forecast + " " * landing_history._PAYLOAD_BYTES,
                    json.dumps(dict(v=1, pad="\u00e9" * (landing_history._PAYLOAD_BYTES // 2),
                                    sample=dict(files=[a])), ensure_ascii=False),
                    *(json.dumps(dict(v=v, sample=dict(files=[a]))) for v in (2, True, 1.0)),
                    json.dumps(dict(v=1, sample=[a])),
                    *(json.dumps(dict(v=1, sample=dict(files=files)))
                      for files in ([], many, [b, a], [a, a], [a.upper()], [a[:-1]]))):
            self.attach_trial([a], "pass", forecast_raw=raw)
            self.assertIsNone(verification_result.comparison(1), str(raw)[:60])
        for raw in (None, trial.encode(), "{", "[]", trial[:-1] + ', "v":1}',
                    trial.replace('"seconds": 0.5', '"seconds": Infinity'),
                    trial + " " * landing_history._PAYLOAD_BYTES,
                    json.dumps({k: v for k, v in parsed.items() if k != "late"}),
                    json.dumps({**parsed, "extra": 1}),
                    json.dumps({**parsed, "result": {**parsed["result"], "extra": 1}}),
                    json.dumps({**parsed, "result": {k: v for k, v in parsed["result"].items() if k != "peak_mb"}})):
            self.attach_trial([a], "pass", forecast_raw=forecast, trial_raw=raw)
            self.assertIsNone(verification_result.comparison(1), str(raw)[:60])
        for kw, cases in (
            ("trial_changes", (dict(v=2), dict(v=True), dict(v=1.0), dict(forecast="0" * 64), dict(late=0),
                               dict(late=1), dict(late=None), dict(started_at=0), dict(started_at=True),
                               dict(started_at=started - 1), dict(finished_at=started - 1),
                               dict(started_at=started + 2, finished_at=started + 1), dict(finished_at=10**400))),
            ("result_changes", (dict(kind="whole"), dict(asked=[b]), dict(commit="d" * 40), dict(tree="d" * 40),
                                dict(command_sha256=digest("other")), dict(rules="0" * 40), dict(rules="E" * 40),
                                dict(rules="e" * 39), dict(rules="e" * 64), dict(rules=None), dict(outcome="short"),
                                dict(reported=0), dict(reported=True), dict(seconds=None), dict(seconds=-1),
                                dict(box_cpu_seconds=-0.1), dict(peak_mb=True), dict(flaky=[a]), dict(absent=[a]),
                                dict(labels=[a]), dict(outcome="fail", labels=[]),
                                dict(outcome="fail", labels=[b, a], reported=2)))):
            for changes in cases:
                self.attach_trial([a], "pass", **{kw: changes})
                self.assertIsNone(verification_result.comparison(1), changes)
        for v, changes in ((1, dict(place="helper")), (1, dict(place=None)), (2, dict(place="local")),
                           (2, dict(place=None)), (2, dict(place=["helper"])), (2, dict(place="helper", id="host")),
                           (2.0, dict(place="helper")), (3, dict(place="helper"))):
            self.attach_trial([a], "pass", trial_changes=dict(v=v), result_changes=changes)
            self.assertIsNone(verification_result.comparison(1), (v, changes))
        # Stale forecast bytes and invalid decisions fail without harming reference().
        self.attach_trial([a], "pass")
        with closing(sqlite3.connect(history.path())) as db:
            with db:
                db.execute("UPDATE landing_decisions SET verification_forecast=verification_forecast||' '")
            self.assertIsNone(verification_result.comparison(1))
            self.assertTrue(verification_result.reference(1)["clean"])
            self.attach_trial([a], "pass")
            for change in ("finished_at=NULL", "outcome='short'", "verification_alert='{}'"):
                with db:
                    other = db.execute("INSERT INTO landing_decisions SELECT * FROM landing_decisions "
                                       "WHERE rowid=1").lastrowid
                    db.execute(f"UPDATE landing_decisions SET {change} WHERE rowid=?", (other,))
                self.assertIsNone(verification_result.comparison(other))

    def test_only_the_original_whole_check_in_the_sealed_window_counts(self):
        self.sealed_split()
        with closing(sqlite3.connect(history.path())) as db:
            decision, seal = db.execute("SELECT rowid, verification_shadow FROM landing_decisions").fetchone()
            clean = "a" * 12, "b" * 24, 2
            self.assertEqual(verification_result.clean_split(decision), clean)
            with db:
                db.executemany("INSERT INTO checks SELECT * FROM checks WHERE rowid=2", [()] * 1000)
            self.assertEqual(verification_result.clean_split(decision), clean)

            for field, value in (
                    ("through_check", 4), ("through_check", 2), ("after_check", None),
                    ("head_sha", "d" * 40), ("tree_sha", "d" * 40),
                    ("verification_shadow", seal.replace(digest(SUITE), digest("other"))),
                    ("verification_shadow", None), ("outcome", "fail"), ("decision", "probe")):
                with self.subTest(field, value=value):
                    with db:
                        other = db.execute("INSERT INTO landing_decisions SELECT * FROM landing_decisions "
                                           "WHERE rowid=?", (decision,)).lastrowid
                        db.execute(f"UPDATE landing_decisions SET {field}=? WHERE rowid=?", (value, other))
                    self.assertIsNone(verification_result.clean_split(other))

            # Unrelated checks can also fall inside the bounds.
            with db:
                db.execute("UPDATE landing_decisions SET through_check=6 WHERE rowid=?", (decision,))
                db.execute("UPDATE checks SET tree=? WHERE rowid=4", ("d" * 40,))
                db.execute("UPDATE checks SET kind='tip' WHERE rowid=5")
                db.execute("UPDATE checks SET run_id='other' WHERE rowid=6")
            self.assertEqual(verification_result.clean_split(decision), clean)
            with db:
                db.execute("UPDATE checks SET exit=1 WHERE rowid=3")
            self.assertIsNone(verification_result.clean_split(decision))

    def test_an_oversized_piece_stops_the_read_before_the_rest_are_decoded(self):
        self.sealed_split(evidence=([], [], [[0], [0]]))
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("UPDATE checks SET command=?", ("x" * (verification_result.TEXT + 1),))
        large = 0

        def decode(raw):
            nonlocal large
            if len(raw) > verification_result.TEXT:
                large += 1
            return raw.decode()

        reader = history._connect(readonly=True)
        reader.text_factory = decode
        with patch.object(history, "_connect", return_value=reader):
            self.assertIsNone(verification_result.clean_split(1))
        self.assertLessEqual(large, 1)
        self.assertIs(verification_result.reference(1)["clean"], False)

    def test_the_work_limit_abstains_but_an_interruption_reaches_the_caller(self):
        self.sealed_split(tips=20000, evidence=([], [], [[0], [0]]))
        self.assertIsNone(verification_result.clean_split(1))
        self.assertIs(verification_result.reference(1)["clean"], False)

        # Interrupt at the first Python line once SQLite is searching for checks.
        reader = history._connect(readonly=True)
        statements = []
        reader.set_trace_callback(statements.append)

        def interrupt(frame, event, arg):
            if (event == "line" and frame.f_code.co_filename == verification_result.__file__
                    and statements and "FROM checks" in statements[-1]):
                raise KeyboardInterrupt
            return interrupt

        with patch.object(history, "_connect", return_value=reader), self.assertRaises(KeyboardInterrupt):
            previous = sys.gettrace()
            sys.settrace(interrupt)
            try:
                verification_result.clean_split(1)
            finally:
                sys.settrace(previous)

    def test_the_recorded_pieces_of_one_split_in_any_order_are_one_whole_check(self):
        rows = self.pieces("2/3", "3/3", "1/3")
        for order in (rows, rows[::-1]):
            self.assertEqual(verification_result.complete(order, digest(SUITE), 9000, 10000),
                             ("a" * 12, "b" * 24, 3))

    def test_a_fault_in_any_piece_or_in_the_set_refuses_the_whole(self):
        rows = first, second = self.pieces("1/2", "2/2")

        def having(row, **fields):
            return tuple(fields.get(name, value) for name, value in zip(PIECE.split(", "), row))

        def split(count):
            return [having(first, command=f"AK_SHARD={k}/{count} {SUITE}") for k in range(1, count + 1)]

        whole = digest(SUITE)
        self.assertEqual(verification_result.complete(split(verification_result.PIECES), whole, 9000, 10000),
                         ("a" * 12, "b" * 24, verification_result.PIECES))
        for case in (
                # an extra malformed row
                rows + [()], rows + [having(second, exit=None)], [first, list(second)],
                rows + [having(first, command=f"AK_SHARD=3/2 {SUITE}")],
                # a repeated or respelled share, or one of another count, repository or split
                [first, first], rows + [second], [first, having(second, command=f"AK_SHARD=02/2 {SUITE}")],
                [first, having(second, command=f"AK_SHARD=2/3 {SUITE}")],
                [first, having(second, repository_id="c" * 12)], [first, having(second, split_id="c" * 24)],
                # a changed command, or a moment out of order
                [first, having(second, command=second[2] + " -x")],
                [first, having(second, started_at=8999.0)], [first, having(second, finished_at=float("nan"))],
                # unclean pieces, or no exact SQLite value of a canonical ID
                *([having(row, **{name: value}) for row in rows] for name, value in (
                    ("exit", 1), ("exit", False), ("exit", 0.0), ("rerun", 1), ("narrow", None),
                    ("repository_id", "A" * 12), ("repository_id", b"a" * 12), ("split_id", "b" * 23),
                    ("split_id", None), ("command", second[2].encode()), ("requested_at", "9000"))),
                # no whole, or more than one reads
                [], [having(first, command=f"AK_SHARD=1/1 {SUITE}")], tuple(rows),
                split(verification_result.PIECES + 1)):
            with self.subTest(case[-1:]):
                self.assertIsNone(verification_result.complete(case, whole, 9000, 10000))
        # another digest, a moment outside the decision, or a decision of no finite positive moments
        for args in ((digest("python3 tests/other.py"), 9000, 10000), (whole.upper(), 9000, 10000),
                     (None, 9000, 10000), (type("Text", (str,), {})(whole), 9000, 10000),
                     (whole, 9000.5, 10000), (whole, 9000, 9999), (whole, True, 10000),
                     (whole, 0, 10000), (whole, 9000, float("inf"))):
            with self.subTest(args):
                self.assertIsNone(verification_result.complete(rows, *args))
        # a blank suite, one holding NUL or a newline, or one too long to read
        for suite in (" \t ", SUITE + "\0", SUITE + "\n", SUITE + " " * verification_result.TEXT):
            with self.subTest(suite[:30]):
                self.assertIsNone(verification_result.complete(
                    [having(row, command=row[2].replace(SUITE, suite)) for row in rows], digest(suite),
                    9000, 10000))


class SelectedChecks(unittest.TestCase):
    def test_file_and_case_reports_keep_exact_failures_and_recoveries_separate(self):
        def hashes(*names):
            return sorted(hashlib.sha256(name.encode()).hexdigest() for name in names)

        a, b = "tests/a.py", "tests/b.py"
        case, block = a + "::Example::test one", a + "#two"
        ran = [block, b, case, a]
        result = dict(kind="selected", outcome="pass", reported=4, asked=hashes(a, b),
                      labels=[], flaky=[], absent=[])
        self.assertEqual(verification_result.selected([a, b], ran, [], [], [], 0, False), result)
        self.assertEqual(verification_result.selected([a, b], ran, [case, b], [], [], 2, False),
                         dict(result, outcome="fail", labels=hashes(case, b)))
        self.assertEqual(verification_result.selected([a, b], ran, [case], [block], [b], 1, False),
                         dict(result, outcome="unknown", labels=hashes(case), flaky=hashes(block),
                              absent=hashes(b)))

    def test_incomplete_or_conflicting_reports_have_no_verdict(self):
        a, b, case = "a.py", "b.py", "a.py::case"
        files = [a, b]
        for ran, failed, flaky, absent, code in (
                ([], [], [], [], 0), ([a], [], [], [], 0), ([case, b], [], [], [], 0),
                ([case, b], [case], [], [], 1), ([a, b, "c.py"], [], [], [], 0),
                ([a, b, "c.py#one"], [a], [], [], 1), ([a, b, case], [case], [], [], 0),
                (files, [], [], [], 1), (files, [a, case], [], [], 1),
                (files, [], [b], [], 0), (files, [], [], [a], 0),
                (files, [a], [b], [], 1), (files, [a], [], [b], 1)):
            with self.subTest(ran=ran, failed=failed, flaky=flaky, absent=absent, code=code):
                result = verification_result.selected(files, ran, failed, flaky, absent, code, False)
                self.assertEqual(result["outcome"], "unknown")

    def test_only_the_commands_own_integer_exit_counts(self):
        files = ["a.py"]
        for code, killed in ((0, True), (1, True), (0, 0), (1, None), (False, False), (True, False),
                             (0.0, False), (1.0, False), (None, False), (gate.SUITE_BUSY, False),
                             (-1, False), (124, False), (137, False)):
            with self.subTest(code=code, killed=killed):
                result = verification_result.selected(files, files, files if code else [], [], [], code, killed)
                self.assertEqual(result["outcome"], "unknown")

    def test_each_field_requires_distinct_bounded_names_one_per_line(self):
        a = "a.py"
        for field in ("only", "ran", "failed", "flaky", "absent"):
            for bad in (None, (a,), [a, a], [1], [" \t"], ["a\0b"], ["a\nb"], ["a\r"], ["a\u2028b"],
                        ["\ud800"], ["é" * (landing_history._TEST_BYTES // 2 + 1)]):
                with self.subTest(field, bad=str(bad)[:30]):
                    names = dict(only=[a], ran=[a], failed=[], flaky=[], absent=[])
                    names[field] = bad
                    self.assertIsNone(verification_result.selected(**names, code=0, killed=False))
        for only in ([], ["./a.py"], ["a.py::case"], ["a.py#block"]):
            self.assertIsNone(verification_result.selected(only, only, [], [], [], 0, False))

    def test_file_case_and_combined_alert_limits(self):
        only = [f"{i}.py" for i in range(verification_patterns.MAX_OUTPUT)]
        ran = only + [f"0.py::{i}" for i in range(verification_patterns.MAX_TESTS - len(only))]
        self.assertEqual(verification_result.selected(only, ran, [], [], [], 0, False)["outcome"], "pass")
        self.assertIsNone(verification_result.selected(only + ["more"], ran, [], [], [], 0, False))
        self.assertIsNone(verification_result.selected(only, ran + ["0.py#more"], [], [], [], 0, False))
        self.assertIsNotNone(verification_result.selected(only, ran, ran[:254], ran[254:255],
                                                          ran[255:256], 1, False))
        self.assertIsNone(verification_result.selected(only, ran, ran[:254], ran[254:255],
                                                       ran[255:257], 1, False))


if __name__ == "__main__":
    unittest.main()
