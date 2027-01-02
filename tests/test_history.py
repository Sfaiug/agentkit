"""History, and the small integrations that consume it."""

import errno
import gzip
import io
import itertools
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import closed_stream, config, history, retention, run, status, transitions, turns, usage, watch  # noqa: E402
from agentkit import box, closed_runs, gitcall, record, roundloop, seat_tokens, staffing
from agentkit.harness import claude


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="agentkit-history-")
        self.home = Path(self.tmp.name) / ".agentkit"
        self.home.mkdir()
        self.patch = patch.object(config, "HOME", self.home)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.addCleanup(self.tmp.cleanup)
        # picks as marked, whatever draw the caller's environment holds
        env = patch.dict(os.environ, {"AK_PICK_DRAW": ""})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(history._OPEN.clear)    # the steps this process counts

    def row(self, run_id="r1"):
        with sqlite3.connect(history.path()) as db:
            return db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()

    def test_run_writes_and_updates_its_row(self):
        history.start_run("r1", repo="/tmp/project", executor="opus", reviewer="astra",
                          started_at=10, session="seat")
        history.update_run("r1", rounds_used=2, final_state="pass", verdict="PASS")
        row = self.row()
        self.assertEqual(row[1:7], ("project", "opus", "astra", 2, "pass", "PASS"))

    def test_only_a_successful_start_fills_a_missing_suite_key(self):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute("INSERT INTO runs (run_id, repo) VALUES ('old', 'acme')")
        repo = str(self.home / "acme")
        with patch.object(gitcall, "repository_ids", side_effect=gitcall.Stopped("timeout")):
            transitions.history_start({"run_id": "r1", "repo": repo, "executor": "opus"})
        history.update_run("r1", suite_repository_id="a" * 12)
        with patch.object(gitcall, "repository_ids", side_effect=OSError("cannot fork")):
            transitions.history_start({"run_id": "r1", "repo": repo, "reviewer": "astra"})
        with closing(sqlite3.connect(history.path())) as db:
            rows = "SELECT repo, executor, reviewer, suite_repository_id FROM runs ORDER BY run_id"
            self.assertEqual(db.execute(rows).fetchall(),
                             [("acme", None, None, None), ("acme", "opus", "astra", None)])
            with patch.object(gitcall, "repository_ids", return_value=("a" * 12, "b" * 12)) as read:
                history.start_run("r1", repo=repo)
                read.assert_called_once_with(repo, strict=True)
            history.start_run("r1", repo=repo)    # a missing checkout cannot erase the key
            self.assertEqual(db.execute(rows).fetchall(),
                             [("acme", None, None, None), ("acme", "opus", "astra", "b" * 12)])

    def test_run_cancellation_during_checkout_lookup_propagates(self):
        for stop in (record.StopRequested, KeyboardInterrupt):
            with patch.object(gitcall, "repository_ids", side_effect=stop), self.assertRaises(stop):
                history.start_run("r1", repo=self.home / "acme")

    def test_no_git_for_display_names_and_invalid_paths(self):
        repos = (None, "acme", "other/acme", ".", "/", "/tmp/..", "/a\0b", "/\ud800", ["acme"])
        with patch.object(gitcall, "repository_ids") as read:
            for n, repo in enumerate(repos):
                transitions.history_start({"run_id": f"r{n}", "repo": repo, "executor": "opus"})
            read.assert_not_called()
        with closing(sqlite3.connect(history.path())) as db:
            self.assertEqual(db.execute("SELECT executor, suite_repository_id FROM runs").fetchall(),
                             [("opus", None)] * len(repos))

    def test_the_plan_line_stays_as_it_was_when_the_row_started(self):
        line = "acme api · written 2026-11-03 09:00"
        state = {"run_id": "r1", "plan_line": line}
        transitions.history_start(state)
        self.assertEqual(history.get("r1")["plan_line"], line)
        for later in (None, "acme web · written 2026-11-03 09:01"):
            transitions.history_start({**state, "plan_line": later})
            self.assertEqual(history.get("r1")["plan_line"], line)

    def test_the_orchestrator_effort_is_the_receipt_s_as_the_row_started(self):
        state = self.home / "state"
        state.mkdir()
        (state / "session-seat.json").write_text(json.dumps({"orchestrator": "fable"}))
        (state / "session-numbered.json").write_text(json.dumps({"orchestrator": 1}))
        (state / "session-unnamed.json").write_text(json.dumps({"orchestrator": ""}))
        receipt = {"run_id": "r1", "launched_session": "seat",
                   "efforts": {"fable": {"effort": "max", "exec_effort": "low"}}}
        with patch.object(config, "STATE", state):
            transitions.history_start(receipt)
            self.assertEqual(history.get("r1")["orchestrator_effort"], "max")
            transitions.history_start({**receipt, "efforts": {"fable": {"effort": "low"}}})
            self.assertEqual(history.get("r1")["orchestrator_effort"], "max")   # a resume leaves it
            # an adapter's effort word is kept as written, a joiner and all; none where there
            # is no seat, so no orchestrator; none held for it; none held as a word; none held
            # by name: each still a row naming its orchestrator
            word = "فوق\u200cالعاده"
            for n, (held, orchestrator, effort) in enumerate((
                    ({"efforts": {"fable": {"effort": word}}}, "fable", word),
                    ({"launched_session": None}, None, None), ({"efforts": {}}, "fable", None),
                    ({"efforts": {"opus": {"effort": "max"}}}, "fable", None),
                    ({"efforts": {"fable": {"exec_effort": "max"}}}, "fable", None),
                    *(({"efforts": {"fable": {"effort": effort}}}, "fable", None)
                      for effort in (["max"], "", " ", "\ud800")),
                    ({"efforts": ["fable"]}, "fable", None),
                    *(({"launched_session": "numbered", "efforts": efforts}, "1", None)
                      for efforts in ([], [{}, {"effort": "high"}])),
                    ({"launched_session": "unnamed", "efforts": {"": {"effort": "high"}}}, "",
                     None))):
                transitions.history_start({**receipt, "run_id": f"r{n + 2}", **held})
                row = history.get(f"r{n + 2}")
                self.assertEqual((row["orchestrator"], row["orchestrator_effort"]),
                                 (orchestrator, effort), held)

    def test_the_orchestrator_model_is_the_receipt_s_as_the_row_started(self):
        state = self.home / "state"
        state.mkdir()
        (state / "session-seat.json").write_text(json.dumps({"orchestrator": "fable"}))
        receipt = {"run_id": "r1", "launched_session": "seat",
                   "models": {"fable": {"harness": "claude", "model": "acme-fable-1",
                                        "effort": "high", "provider": "anthropic"}}}
        with patch.object(config, "STATE", state):
            transitions.history_start(receipt)
            row = history.get("r1")
            self.assertEqual((row["orchestrator_harness"], row["orchestrator_model"]),
                             ("claude", "acme-fable-1"))
            transitions.history_start({**receipt, "models": {
                "fable": {"harness": "codex", "model": "acme-fable-2"}}})
            row = history.get("r1")
            # a resume leaves them as at the first write
            self.assertEqual((row["orchestrator_harness"], row["orchestrator_model"]),
                             ("claude", "acme-fable-1"))
            for n, (models, expected) in enumerate((
                    ({"fable": {"harness": "codex", "model": "default"}}, ("codex", None)),
                    ({"fable": {"harness": "codex", "model": ""}}, ("codex", None)),
                    ({"fable": {"harness": "codex", "model": " "}}, ("codex", " ")),
                    ({"fable": {"harness": "codex", "model": "\t"}}, ("codex", "\t")),
                    ({"fable": {"harness": "codex", "model": "\ud800"}}, ("codex", None)),
                    ({"fable": {"harness": "\ud800", "model": "m1"}}, (None, "m1")),
                    ({}, (None, None)),
                    (["fable"], (None, None)),
                    (None, (None, None)))):
                transitions.history_start({**receipt, "run_id": f"m{n}", "models": models})
                row = history.get(f"m{n}")
                self.assertEqual((row["orchestrator_harness"], row["orchestrator_model"]),
                                 expected, models)
        # invalid non-word efforts never drop or abort a history write
        cfg = {"models": {
            "builder": {"harness": "claude", "model": "acme-build-1", "effort": "high",
                        "provider": "p"},
            "judge": {"harness": "codex", "model": " ", "effort": "high", "provider": "q"}},
            "providers": {"p": {}, "q": {}}}
        for bad in (["low"], 2 ** 63, "\ud800", "", " "):
            cfg["models"]["judge"]["review_effort"] = bad
            self.assertIsNone(config.worker_effort(cfg, "judge", "reviewer"), repr(bad))
        self.assertEqual(config.worker_model(cfg, "judge"), ("codex", " "))
        # an older run holding an unbindable effort still records its ending on finish and agree
        runs = self.home / "runs"
        for how in ("finish", "reconcile"):
            for n, bad in enumerate((["high"], {"effort": "high"}, 2 ** 63, "\ud800")):
                run_id = f"{how}-{n}"
                directory = runs / run_id
                directory.mkdir(parents=True)
                with patch.object(config, "RUNS", runs):
                    history.start_run(run_id, started_at=10)
                    saved = {"run_id": run_id, "executor": "builder", "state": "error",
                             "verdict": "ERROR", "started_at": 10, "finished_at": 20,
                             "round_summaries": [], "executor_effort": bad}
                    record.save_state(directory, saved)
                    if how == "finish":
                        transitions.history_finish(saved)
                    else:
                        transitions.history_agree()
                    row = history.get(run_id)
                self.assertEqual((row["final_state"], row["verdict"], row["finished_at"],
                                  row["executor_effort"]), ("error", "ERROR", 20.0, None))
        # a row from before these columns keeps them NULL even after a resume
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("INSERT INTO runs (run_id, orchestrator) VALUES ('old', 'fable')")
        with patch.object(config, "STATE", state):
            transitions.history_start({**receipt, "run_id": "old"})
        row = history.get("old")
        self.assertEqual((row["orchestrator_harness"], row["orchestrator_model"],
                          row["executor_harness"], row["executor_model"],
                          row["reviewer_effort"], row["reviewer_harness"], row["reviewer_model"]),
                         (None,) * 7)

    def test_launch_kind_follows_the_origin_before_review_ownership(self):
        pr = {"review_pr": "https://github.com/acme/widgets/pull/1", "own_pr": True}
        followup = {"followup": {"run": "earlier"}}
        cases = (({}, "task"), ({"restarted": "earlier"}, "task"),
                 ({**pr, "own_pr": False}, "PR"), (pr, "seat PR"),
                 ({**pr, "night": "2026-11-03"}, "night"),
                 ({**pr, "night": "2026-11-03", **followup}, "follow-up"),
                 ({**followup, "split_suite": "python3 checks.py"}, "split"),
                 ({**followup, "split_suite": "python3 checks.py",
                   "repair": {"target": "main", "command": "python3 checks.py"}}, "repair"))
        for n, (origin, expected) in enumerate(cases):
            with self.subTest(expected=expected, origin=origin):
                transitions.history_start({"run_id": f"r{n}", **origin})
                self.assertEqual(history.get(f"r{n}")["kind"], expected)

    def test_size_reads_only_tasks_and_unknown_kinds_before_taking_its_limit(self):
        kinds = ((None, 1), ("task", 3), ("repair", 10), ("split", 10),
                 ("follow-up", 10), ("night", 10), ("seat PR", 10), ("PR", 10))
        for at, (kind, rounds) in enumerate(kinds, 1):
            history.start_run(f"r{at}", repo="acme", kind=kind, started_at=0,
                              task_words=500, task_points=4)
            history.finish_run(f"r{at}", final_state="pass", finished_at=at, rounds_used=rounds)
        self.assertEqual(history.size_summary("acme", limit=2), (2, 2, 2))
        self.assertEqual(history.size_summary("acme", limit=1), (3, 3, 3))

    def test_runs_of_two_projects_in_one_folder_keep_their_own_history(self):
        for name, rounds in (("garden", 1), ("garage", 3)):
            state = {"run_id": name, "repo": "/tmp/checkout", "project": f"/home/acme/code/{name}",
                     "state": "pass", "finished_at": 10, "round_summaries": [{}] * rounds}
            transitions.history_start(state)
            lp = SimpleNamespace(cfg=config.load(), state=state, executor="opus", reviewer=None,
                                 exec_sid=None, review_sid=None, write=lambda: None, log=None)
            roundloop.Loop.save(lp)
            transitions.history_finish(state)
            self.assertEqual(history.size_summary(name)[0], rounds)
            self.assertTrue(history.merge_matches(name, lambda: state))

    def test_live_at_migrates_an_existing_database_without_changing_its_ending(self):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute("INSERT INTO runs (run_id, final_state, finished_at) VALUES (?,?,?)",
                       ("r1", "pass", 20))
            self.assertNotIn("live_at", {row[1] for row in db.execute("PRAGMA table_info(runs)")})
        history.update_run("r1", live_at=30)
        history.update_run("r1", verdict="PASS")
        row = history.get("r1")
        self.assertEqual((row["live_at"], row["finished_at"], row["final_state"]), (30, 20, "pass"))

    def test_a_review_from_before_approvals_reads_unknown_and_a_repeat_keeps_the_first(self):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute(history.REVIEWS_SCHEMA)
            db.execute("INSERT INTO runs (run_id) VALUES ('r1')")
            db.execute("INSERT INTO reviews (run_id, review_id) VALUES ('r1', 'old')")
        review = {"harness": "east", "model": "alpha", "blocking": 0, "followup": 0, "note": 0,
                  "round": 1, "verdict": "FAIL"}
        history.record_review("r1", "caller", **review)    # a caller from before them
        history.record_review("r1", "new", **review, approved_at=5.5, reviewed_head_sha="abc")
        history.record_review("r1", "new", **review, approved_at=9.5, reviewed_head_sha="def")
        self.assertEqual([(row["review_id"], row["verdict"], row["approved_at"],
                           row["reviewed_head_sha"]) for row in history.reviews()["r1"]],
                         [("old", None, None, None), ("caller", "FAIL", None, None),
                          ("new", "FAIL", 5.5, "abc")])

    def test_a_row_from_before_breaks_were_recorded_keeps_them_unknown_through_a_resume(self):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute("INSERT INTO runs (run_id, final_state, started_at, finished_at) "
                       "VALUES (?,?,?,?)", ("r1", "exhausted", 1, 2))
        history.start_run("r1", started_at=3)
        history.finish_run("r1", final_state="pass", finished_at=4)
        row = history.get("r1")
        # its landing failures were never counted: NULL, never the 0 and '' of an unbroken row
        self.assertEqual((row["landing_breaks"], row["landing_flakes"], row["broke_after_merge"]),
                         (None, None, None))

    def test_review_pairs_migrate_as_unknown_and_resolve_the_recorded_pair_at_ending(self):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute("INSERT INTO runs (run_id) VALUES ('old')")
        history.start_run("r1", started_at=1)
        self.assertIsNone(history.get("old")["review_pair"])
        cfg = {"providers": {"acme": {}, "beta": {}}, "models": {
            name: {"provider": provider, "model": model, "harness": "fake", "effort": "high"}
            for name, provider, model in (("cedar", "acme", "cedar"), ("alias", "acme", "cedar"),
                                           ("birch", "acme", "birch"), ("elm", "beta", "elm"))}}
        state = {"run_id": "r1", "executor": "elm", "reviewer": "elm", "state": "pass"}
        with patch.object(config, "load", return_value=cfg):
            for at, (reviewer, expected) in enumerate((("alias", "self"), ("birch", "same provider"),
                                                      ("elm", "other provider"), ("gone", None)), 2):
                state["finished_at"] = at
                state["review"] = {"executor": "cedar", "reviewer": reviewer}
                ending = transitions.history_ending(state)
                history.finish_run("r1", **ending)
                self.assertEqual(history.get("r1")["review_pair"], expected)
                self.assertEqual(staffing.self_reviewed(state, cfg), expected == "self")
            state.update(own_pr=True, own_orchestrator="cedar", executor=None,
                         review={"executor": None, "reviewer": "alias"})
            self.assertEqual(transitions.history_ending(state)["review_pair"], "self")
            self.assertTrue(staffing.self_reviewed(state, cfg))
            for review in (None, {}, {"executor": "gone", "reviewer": "gone"}):
                state["review"] = review
                self.assertIsNone(transitions.history_ending(state)["review_pair"])
        state["review"] = {"executor": "cedar", "reviewer": "alias"}
        with patch.object(config, "load", side_effect=config.Error("unreadable")):
            self.assertIsNone(transitions.history_ending(state)["review_pair"])

    def test_recovering_an_ending_judges_each_red_against_the_merged_patch(self):
        directory = self.home / "runs" / "r1"
        directory.mkdir(parents=True)
        state = {"run_id": "r1", "state": "blocked", "finished_at": 2,
                 "repo": str(self.home / "repo"), "worktree": str(self.home / "gone"),
                 "base_sha": "base", "delivery_sha": "delivered",
                 "landing_red_patches": ["changed", "same", None, "same"]}
        with patch.object(config, "RUNS", directory.parent), \
                patch.object(roundloop, "patch_id", return_value="same") as patch_id:
            history.start_run("r1", started_at=1)
            record.save_state(directory, state)
            transitions.history_agree()
            patch_id.assert_not_called()
            row = history.get("r1")
            self.assertEqual((row["landing_breaks"], row["landing_flakes"]), (0, 0))
            history.start_run("r1", started_at=3)
            state.update(state="pass", merged=True, finished_at=4)
            record.save_state(directory, state)
            transitions.history_agree()
            transitions.history_agree()
            patch_id.assert_called_once_with(state["repo"], "base", "delivered")
            row = history.get("r1")
            self.assertEqual((row["landing_breaks"], row["landing_flakes"]), (2, 2))

    def test_a_timed_out_patch_read_does_not_prevent_a_merged_runs_terminal_receipt(self):
        state = {"run_id": "r1", "state": "pass", "verdict": "PASS", "merged": True,
                 "repo": str(self.home), "base_sha": "base", "delivery_sha": "delivered",
                 "started_at": 1, "finished_at": 2, "landing_red_patches": ["same"]}
        with patch.object(config, "RUNS", self.home / "runs"), \
                patch.dict(os.environ, {"HOME": str(self.home)}):
            history.start_run("r1", started_at=1)
            with patch.object(gitcall, "git_out", side_effect=gitcall.Stopped("git diff timed out")), \
                    patch.object(gitcall, "git", side_effect=gitcall.Stopped("git read timed out")):
                transitions.history_finish(state)
            row = history.get("r1")
        self.assertEqual((row["final_state"], row["verdict"], row["finished_at"], row["total_seconds"]),
                         ("pass", "PASS", 2, 1))
        self.assertEqual((row["landing_breaks"], row["landing_flakes"]), (1, 0))

    def test_review_pair_stays_with_its_ending_even_when_unknown(self):
        for n, pair in enumerate(("other provider", None)):
            name = f"r{n}"
            history.start_run(name, started_at=1)
            history.finish_run(name, final_state="pass", finished_at=2, review_pair=pair)
            for later in ("same provider", None):
                history.finish_run(name, final_state="pass", finished_at=2,
                                   review_pair=later, changed_lines=7)
                self.assertEqual(history.get(name)["review_pair"], pair)
                self.assertEqual(history.get(name)["changed_lines"], 7)
            history.start_run(name)  # resuming allows a new pair, even if the clock has not moved
            history.finish_run(name, final_state="pass", finished_at=2, review_pair="self")
            self.assertEqual(history.get(name)["review_pair"], "self")
            history.finish_run(name, final_state="error", finished_at=3)
            self.assertIsNone(history.get(name)["review_pair"])

    def test_a_lost_ending_lands_only_while_its_run_still_reads_it(self):
        # the tick read a run that failed at 20 (`transitions.history_agree`), and its write
        # lands after the run was resumed, or even ended again
        runs = self.home / "runs"
        (runs / "r1").mkdir(parents=True)

        def saves(**state):
            (runs / "r1" / "run.json").write_text(json.dumps(state))

        def lost():
            history.finish_run("r1", final_state="fail", finished_at=20, saved=("fail", 20))
            row = history.get("r1")
            return row["final_state"], row["finished_at"]
        with patch.object(config, "RUNS", runs):
            history.start_run("r1", started_at=10)
            saves(state="queued")
            self.assertEqual(lost(), ("running", None))
            saves(state="pass", finished_at=30)
            history.finish_run("r1", final_state="pass", finished_at=30)
            self.assertEqual(lost(), ("pass", 30))
            history.start_run("r1")
            saves(state="fail", finished_at=20)
            self.assertEqual(lost(), ("fail", 20))

    def test_a_missing_record_waits_for_its_writer_before_ending_history(self):
        directory = self.home / "runs" / "r1"
        directory.mkdir(parents=True)
        history.start_run("r1", started_at=10)
        waiting = Event()
        lock = record.recovery_lock

        def entering(path):
            self.assertEqual(path, directory)
            waiting.set()
            return lock(path)

        with patch.object(config, "RUNS", directory.parent), ThreadPoolExecutor(1) as pool:
            with lock(directory), patch.object(record, "recovery_lock", entering):
                tick = pool.submit(transitions.history_agree)
                tick.add_done_callback(lambda _: waiting.set())  # also wake if the tick skipped the lock
                self.assertTrue(waiting.wait(10))
                self.assertFalse(tick.done())
                record.save_state(directory, {"run_id": "r1", "state": "queued"})
            tick.result()
        row = history.get("r1")
        self.assertEqual((row["final_state"], row["finished_at"]), ("running", None))

    def test_a_replaced_run_directory_needs_its_own_lock(self):
        directory = self.home / "runs" / "r1"
        directory.mkdir(parents=True)
        history.start_run("r1")
        write = history._write

        def replace_before_write(*args, **kwargs):
            directory.rename(self.home / "backup")
            directory.mkdir()
            (directory / record.RECOVERY_LOCK).touch()
            return write(*args, **kwargs)

        with patch.object(config, "RUNS", directory.parent):
            with patch.object(history, "_write", replace_before_write):
                transitions.history_agree()
            self.assertEqual(history.running(), ["r1"])
            transitions.history_agree()
            self.assertEqual(history.get("r1")["final_state"], history.UNKNOWN)

    def test_an_unknown_ending_still_needs_an_absent_record_and_a_running_row(self):
        directory = self.home / "runs" / "r1"
        directory.mkdir(parents=True)
        receipt = directory / "run.json"
        history.start_run("r1", started_at=10)

        def publish():
            history.finish_run("r1", final_state=history.UNKNOWN, saved=(None, None))
            row = history.get("r1")
            return row["final_state"], row["finished_at"]

        with patch.object(config, "RUNS", directory.parent):
            receipt.write_text("{broken")
            self.assertEqual(publish(), ("running", None))
            receipt.unlink()
            history.finish_run("r1", final_state="pass", finished_at=30)
            self.assertEqual(publish(), ("pass", 30))

    def test_a_failed_turn_count_leaves_no_partial_usage_and_cannot_hold_up_recovery(self):
        directory = self.home / "runs" / "r1"
        executor = directory / "round-1" / "executor"
        reviewer = executor.with_name("reviewer")
        for out, models in ((executor, {"oak": 7, "elm": 2**64 - 1}), (reviewer, {"ash": 11})):
            out.mkdir(parents=True)
            (out / "harness").write_text("claude")
            (out / "events.jsonl").write_text(json.dumps({
                "type": "result", "modelUsage": {m: {"inputTokens": n} for m, n in models.items()}
            }) + "\n")
        record.save_state(directory, {"run_id": "r1", "state": "pass", "verdict": "PASS", "finished_at": 30})
        history.start_run("r1", started_at=10)
        history.start_run("r2", started_at=10)
        with patch.object(config, "RUNS", directory.parent):
            history.add_turn_tokens("r1", "executor", [executor], harness="claude")
            transitions.history_agree()
        row = history.get("r1")
        self.assertEqual((row["final_state"], row["verdict"], row["finished_at"], row["total_seconds"]),
                         ("pass", "PASS", 30, 20))
        self.assertEqual(history.get("r2")["final_state"], history.UNKNOWN)
        self.assertIsNone(row["executor_tokens"])
        self.assertEqual(self.kept(str(executor.resolve())), {})
        self.assertEqual(row["reviewer_tokens"], 11)
        self.assertEqual(json.loads(row["counted_turns"]), [str(reviewer.resolve())])

    def test_history_agree_leaves_ambiguous_records_running(self):
        runs = self.home / "runs"
        for name in ("empty", "broken", "unreadable"):
            (runs / name).mkdir(parents=True)
        (runs / "empty" / "run.json").touch()
        (runs / "broken" / "run.json").symlink_to("missing")
        unreadable = runs / "unreadable" / "run.json"
        unreadable.write_text("{}")
        unreadable.chmod(0)
        if os.geteuid():
            (runs / "inaccessible").mkdir(mode=0)
            self.addCleanup((runs / "inaccessible").chmod, 0o700)
        (runs / "file").touch()
        (runs / "link").symlink_to(self.home)
        (runs / "dangling").symlink_to("missing")
        names = [path.name for path in runs.iterdir()]
        for name in names:
            history.start_run(name)
        with patch.object(config, "RUNS", runs):
            transitions.history_agree()
        self.assertCountEqual(history.running(), names)

    def test_a_failed_lookup_does_not_prove_absence(self):
        error = OSError(errno.EIO, "I/O error")
        history.start_run("r1")
        with patch.object(config, "RUNS", self.home / "runs"), \
                patch.object(Path, "read_text", side_effect=error):
            transitions.history_agree()
        self.assertEqual(history.running(), ["r1"])
        for operation in ("open", "lstat"):
            with self.subTest(operation), patch.object(os, operation, side_effect=error):
                self.assertFalse(record.state_absent(self.home))

    def test_a_running_record_needs_no_absence_check_or_lock(self):
        directory = self.home / "runs" / "r1"
        directory.mkdir(parents=True)
        history.start_run("r1")
        record.save_state(directory, {"state": "running"})
        with patch.object(config, "RUNS", directory.parent), \
                patch.object(record, "state_absent") as absent, patch.object(record, "recovery_lock") as lock:
            transitions.history_agree()
        absent.assert_not_called()
        lock.assert_not_called()

    def test_step_seconds_are_summed(self):
        history.start_run("r1", started_at=10)
        history.add_seconds("r1", "executor", 2)
        history.add_seconds("r1", "executor", 3)
        self.assertEqual(self.row()[9], 5)

    def test_write_failure_does_not_raise(self):
        with patch.object(history, "_connect", side_effect=OSError("read only")):
            history.start_run("r1", log=lambda _: None)
            history.update_run("r1", verdict="FAIL", log=lambda _: None)

    def test_a_current_writer_skips_schema_creation_and_rechecks_after_a_change(self):
        connect, statements = history.waiter.connect, []

        def traced(*args, **kw):
            db = connect(*args, **kw)
            db.set_trace_callback(statements.append)
            return db

        def created(write):
            statements.clear()
            write()
            self.assertTrue(statements)
            return [sql for sql in statements if sql.lstrip().startswith("CREATE")]

        def rounds(number):
            made = created(lambda: history.update_run("r1", rounds_used=number))
            self.assertEqual(history.get("r1")["rounds_used"], number)
            return made

        with closing(sqlite3.connect(history.path())) as db, \
                patch.object(history.waiter, "connect", traced):
            db.execute("VACUUM")      # an empty history, which a read leaves empty
            history._ensure_migrated()
            self.assertEqual(db.execute("SELECT name FROM sqlite_master").fetchall(), [])
            self.assertTrue(created(lambda: history.start_run("r1")))
            self.assertEqual(db.execute("SELECT since FROM kept").fetchall(), [(0,)])
            self.assertEqual(rounds(1), [])
            for number, (change, restored) in enumerate((
                    ("DROP INDEX running_runs",
                     "SELECT 1 FROM sqlite_master WHERE name='running_runs'"),
                    ("DROP TABLE conflicts", "SELECT 1 FROM sqlite_master WHERE name='conflicts'"),
                    ("ALTER TABLE owner RENAME COLUMN conversation TO other",
                     "SELECT 1 FROM pragma_table_info('owner') WHERE name='conversation'"),
                    ("DELETE FROM kept", "SELECT 1 FROM kept")), 2):
                with self.subTest(change=change):
                    with db:
                        db.execute(change)
                    self.assertIsNone(db.execute(restored).fetchone())
                    self.assertTrue(rounds(number))
                    self.assertEqual(db.execute(restored).fetchall(), [(1,)])
                    self.assertEqual(rounds(number), [])

    def test_current_reads_never_queue_behind_a_writer_even_after_a_failed_open(self):
        for name in ("r1", "suite"):
            history.start_run(name, repo="acme", started_at=42)
            history.finish_run(name, finished_at=43, final_state="pass")
        receipts = {name: closed_runs.ReceiptFacts(name == "suite", False) for name in ("r1", "suite")}
        connect = history._connect
        opens = []

        def interrupted(**kw):
            opens.append(kw)
            if len(opens) == 1:
                # SQLite really fails to open the file, then the path is available again.
                with patch.object(config, "HOME", self.home / "missing"):
                    return connect(**kw)
            return connect(**kw)

        with history.waiter.writing(history.path()), \
                patch.object(history.waiter, "writing", side_effect=AssertionError("queued")), \
                patch.object(history, "_connect", interrupted):
            with history.run_reader() as lookup:
                self.assertEqual(lookup("r1")["started_at"], 42)
                self.assertIsNone(lookup("none"))
            self.assertEqual(history.get("r1")["started_at"], 42)
            self.assertEqual(opens, [{"readonly": True}] * 3)
            for read, names in ((lambda: history.ended_runs(43, 43), ["r1", "suite"]),
                                (lambda: history.ended_runs(43, 43, receipts), ["r1"]),
                                (lambda: history.changes_since(43), ["r1", "suite"])):
                opens.clear()
                self.assertCountEqual([row["run_id"] for row in read()], names)
                self.assertEqual(opens, [{"readonly": True}] * 2)
            # A query failing midway is asked again on another connection: the receipts answer there too.
            with patch.object(history, "sandbox", side_effect=[OSError("busy"), False, False]):
                self.assertEqual([row["run_id"] for row in history.ended_runs(43, 43, receipts)], ["r1"])

    def test_reads_retry_an_interrupted_select_on_a_checked_legacy_snapshot(self):
        with closing(history._connect()) as db, db:
            db.execute("PRAGMA user_version=1")
            db.execute("INSERT INTO runs (run_id, reviewer_tokens, finished_at) VALUES ('r1', 150, 2)")
        receipts = {"r1": closed_runs.ReceiptFacts(False, False)}
        connect = history._connect

        def traced(**kw):
            db = connect(**kw)

            def trace(sql):
                if sql.startswith("SELECT * FROM runs WHERE"):
                    reads.append(sql)
                    if len(reads) == 2:
                        db.interrupt()

            db.set_trace_callback(trace)
            return db

        with patch.object(history, "_connect", traced):
            for read in (lambda: history.ended_runs(0, 3, receipts), lambda: history.changes_since(0),
                         lambda: [history.get("r1")]):
                reads = []
                self.assertEqual([row["reviewer_tokens"] for row in read()], [150])
                self.assertGreater(len(reads), 2)

    def test_reads_take_the_version_and_rows_from_one_snapshot(self):
        history.start_run("r1", started_at=10)
        history.finish_run("r1", finished_at=15, final_state="pass")
        connect = history._connect
        reads = []
        with closing(sqlite3.connect(history.path(), timeout=0)) as writer:
            def trace(sql):
                if sql.startswith("SELECT"):
                    reads.append(history._LOCK.locked())
                    if len(reads) == 1:
                        # The WAL writer commits after user_version and before the row.
                        with writer:
                            writer.execute("UPDATE runs SET started_at=20")
                            writer.execute("PRAGMA user_version=1")

            def traced(**kw):
                db = connect(**kw)
                db.set_trace_callback(trace)
                return db

            with patch.object(history, "_connect", traced), history.run_reader() as lookup:
                self.assertEqual(lookup("r1")["started_at"], 10)
                self.assertFalse(history._LOCK.locked())
                self.assertEqual(lookup("r1")["started_at"], 20)
            self.assertTrue(reads and all(reads))
            for read in (lambda: history.ended_runs(15, 15), lambda: history.changes_since(15)):
                with writer:
                    writer.execute("UPDATE runs SET started_at=10")
                    writer.execute("PRAGMA user_version=3")
                reads.clear()
                with patch.object(history, "_connect", traced):
                    self.assertEqual([row["started_at"] for row in read()], [10])
                self.assertEqual([row["started_at"] for row in read()], [20])
                self.assertTrue(reads and all(reads))

    def test_run_reader_follows_replacement_and_removal_even_during_open(self):
        def incoming(number):
            file = self.home / f"snapshot-{number}"
            with closing(sqlite3.connect(file)) as db, db:
                db.execute(history.SCHEMA)
                db.execute("PRAGMA user_version=2")
                db.execute("INSERT INTO runs (run_id, rounds_used) VALUES ('r1', ?)", (number,))
            return file

        connect = history._connect
        first = incoming(1)

        def withdrawn(**kw):
            if not first.exists():
                return connect(**kw)
            first.replace(history.path())
            db = connect(**kw)
            history.path().unlink()
            return db

        with patch.object(history, "_connect", withdrawn), history.run_reader() as lookup:
            lookup("r1")
            self.assertIsNone(lookup("r1"))
            incoming(2).replace(history.path())
            self.assertEqual(lookup("r1")["rounds_used"], 2)
            incoming(3).replace(history.path())
            self.assertEqual(lookup("r1")["rounds_used"], 3)
            history.path().write_bytes(b"damaged history")
            self.assertIsNone(lookup("r1"))

    def test_run_reader_isolates_bad_rows_and_releases_each_read(self):
        # An older database without WAL needs every read to end before a writer can commit.
        with closing(sqlite3.connect(history.path(), timeout=0)) as writer:
            writer.execute("CREATE TABLE runs (run_id TEXT PRIMARY KEY, verdict TEXT)")
            writer.execute("INSERT INTO runs VALUES ('good', 'FAIL'), ('bad', CAST(x'80' AS TEXT))")
            writer.commit()
            with history.run_reader() as lookup:
                self.assertEqual(lookup("good")["verdict"], "FAIL")
                self.assertIsNone(lookup(["bad id"]))
                self.assertIsNone(lookup("bad"))
                writer.execute("UPDATE runs SET verdict='PASS' WHERE run_id='good'")
                writer.commit()
                self.assertEqual(lookup("good")["verdict"], "PASS")

    def test_reads_scan_a_damaged_legacy_history_once_and_keep_good_rows(self):
        with closing(history._connect()) as db, db:
            db.execute("PRAGMA user_version=1")
            db.execute("INSERT INTO runs (run_id, reviewer_tokens, finished_at) VALUES "
                       "('bad', CAST(x'80' AS TEXT), 1), ('first', 10, 2), ('second', 20, 3)")
        with patch.object(history, "_recount_tokens", wraps=history._recount_tokens) as scans, \
                patch.object(history.waiter, "writing", wraps=history.waiter.writing) as writers, \
                history.run_reader() as lookup:
            self.assertIsNone(lookup("bad"))
            writers.assert_not_called()
            self.assertEqual(lookup("first")["reviewer_tokens"], 10)
            self.assertEqual(lookup("second")["reviewer_tokens"], 20)
            scans.assert_called_once()
            writers.assert_called_once()
            for read in (lambda since: history.ended_runs(since, 3), history.changes_since):
                scans.reset_mock()
                self.assertCountEqual([row["reviewer_tokens"] for row in read(2)], [10, 20])
                scans.assert_called_once()
                scans.reset_mock()
                self.assertEqual(read(1), [])
                scans.assert_called_once()

    def test_symlink_loop_history_db_fails_soft_on_reads_and_valid_symlink_reads(self):
        db = history.path()
        db.symlink_to(db.name)
        self.assertEqual(history.test_audit("acme"), ({}, None, 0))
        self.assertIsNone(history.get("r1"))
        self.assertFalse(history.check_passed("r1", "chosen", "a" * 40))
        self.assertEqual(history.landing_checks("acme"), [])
        db.unlink()
        for i in range(1024):
            (self.home / f"link{i}").symlink_to(f"link{(i + 1) % 1024}")
        db.symlink_to("link0")
        self.assertEqual(history.test_audit("acme"), ({}, None, 0))
        self.assertFalse(history.check_passed("r1", "chosen", "a" * 40))
        db.unlink()
        ledger = self.home / "ledger"
        tree = "a" * 40
        with patch.object(config, "HOME", ledger):
            checked = (ledger / "r1", 1, "chosen", tree)
            history.start_run("r1", repo="acme", started_at=10)
            with history.check(checked, "suite", 10) as outcome:
                outcome["exit"] = 0
            history.test_reds(checked, {"1/1": ["tests/test_acme.py"]}, [])
            real = history.path()
        nested = self.home / ("a" * 230) / ("b" * 230) / ("c" * 80)
        nested.mkdir(parents=True)
        home_link = nested / "alias"
        home_link.symlink_to(ledger, target_is_directory=True)
        target_link = nested / "db"
        target_link.symlink_to(real)
        short_home = self.home / "short"
        short_home.mkdir()
        (short_home / "history.db").symlink_to(target_link)
        chain = self.home / "chain"
        chain.mkdir()
        for i in range(300):
            (chain / f"link{i}").symlink_to(real if i == 299 else f"link{i + 1}")
        (chain / "history.db").symlink_to("link0")
        for alias in (home_link, short_home, chain):
            with patch.object(config, "HOME", alias):
                self.assertEqual(history.get("r1")["started_at"], 10)
                self.assertTrue(history.check_passed("r1", "chosen", tree))
                self.assertEqual(history.test_audit("acme")[0]["tests/test_acme.py"]["catches"], 1)

    def test_a_live_probe_leaves_a_row_only_where_its_answer_changed(self):
        history.start_run("r1", repo="acme", started_at=10)
        for turn, said in enumerate((0, 0, 0, 3, 3, 0)):
            if turn == 1:       # the first pass came before its run's end, so proves no merge live
                history.update_run("r1", finished_at=time.time())
            (self.home / "answer").write_text(str(said))
            for kind in ("deployed", "health"):
                self.assertEqual(watch.health_command(
                    self.home, "a" * 40, 'exit "$(cat answer)"',
                    checked=(self.home / "r1", None, kind, "a" * 40))[0], not said)
        with closing(history._connect(readonly=True)) as db:
            for kind in ("deployed", "health"):
                self.assertEqual(db.execute(
                    "SELECT exit, requested_at<=started_at AND started_at<=finished_at FROM checks "
                    "WHERE kind=? ORDER BY rowid", (kind,)).fetchall(), [(0, 1), (0, 1), (3, 1), (0, 1)])

    def test_ended_runs_check_only_the_window_for_suite_runs(self):
        with closing(history._connect()) as db, db:
            db.executemany("INSERT INTO runs (run_id, repo, finished_at) VALUES (?, 'acme', ?)",
                           (("old", 9), ("now", 10), ("later", 21), ("going", None)))
        with patch.object(record, "saved", return_value=None) as saved:
            rows = history.ended_runs(10, 20)
        self.assertEqual([row["run_id"] for row in rows], ["now"])
        self.assertEqual([Path(call.args[0]).name for call in saved.call_args_list], ["now"])

    def test_what_a_test_takes_is_told_by_the_files_the_busiest_machine_ran_too(self):
        for project in "acme", "beta":      # a run of each, still going
            history.start_run(project, repo=project)
        rows = [(run, who, kind, at, times and history._selected_times(times))
                for run, who, kind, at, times in (
            ("acme", "mini", "chosen", 10, {"t/a": 1, "t/b": 2, "t/c": 3}),
            ("acme", "mini", "chosen", 12, {"t/a": 3, "t/b": 2}),
            ("acme", "cloud", "chosen", 11, {"t/b": 4, "t/d": 500}),     # twice as long for b
            ("acme", "cloud", "chosen", 9, {"t/b": 90}),        # asked for before, begun after
            ("acme", "mini", "chosen", 20, {"t/a": 90}), ("acme", "cloud", "chosen", 14, None),
            ("acme", "cloud", "landing", 13, {"t/b": 900}),
            ("acme", "helper", "chosen", 13, {"t/b": None, "t/e": 1}),      # b ran there without a time
            ("beta", "mac", "chosen", 15, {"t/b": 7}))]         # another project's b
        with closing(history._connect()) as db, db:
            db.executemany("INSERT INTO checks (run_id, place, kind, requested_at, selected_times) "
                           "VALUES (?, ?, ?, ?, ?)", rows)
        self.assertEqual(history.test_lengths(10, 20), {"mini": 2, "cloud": 4})
        self.assertEqual(history.test_lengths(30, 40), {})

    def test_ended_runs_read_real_rows_in_an_inclusive_range_without_writing(self):
        self.assertEqual(history.ended_runs(10, 20), [])
        self.assertFalse(history.path().exists())
        for name, finish, state in (("before", 9, "pass"), ("first", 10, "pass"),
                                    ("last", 20, "fail"), ("after", 21, "pass"),
                                    ("stopped", 15, "stopped")):
            history.start_run(name, repo="acme", started_at=1)
            history.finish_run(name, finished_at=finish, final_state=state)
        history.start_run("running", repo="acme", started_at=10)
        before = history.path().read_bytes()
        with patch.object(config, "RUNS", self.home / "runs"):
            rows = history.ended_runs(10, 20)
        self.assertCountEqual([row["run_id"] for row in rows], ["first", "last"])
        self.assertEqual(next(row for row in rows if row["run_id"] == "last"),     # never approved
                         {**history.get("last"), **dict.fromkeys(history.MEASURES)})
        self.assertEqual(history.path().read_bytes(), before)

    def test_suite_runs_are_never_recorded_and_old_ones_never_counted(self):
        # a suite's clone, a repository under some HOME's .agentkit/tmp -- named once the
        # launch's row exists -- and a run launched under the suites' notify sink: no row
        with patch.object(gitcall, "repository_ids") as read:
            history.start_run("smoke", repo="/x/agentkit-smoke", started_at=1)
            history.start_run("tmp", started_at=1)
            history.start_run("tmp", repo="/home/u/.agentkit/tmp/smoke-1/repo-retry", started_at=1)
            run.history_start({"run_id": "sink", "repo": "/tmp/project", "notify_sink": "dry-run"})
            read.assert_not_called()
        for run_id in ("smoke", "tmp", "sink"):
            self.assertIsNone(history.get(run_id))
        # the smoke rows written before this rule are read past by every statistic
        now = time.time()
        with sqlite3.connect(history.path()) as db:
            for n in range(12):
                db.execute("INSERT INTO runs (run_id, repo, executor, rounds_used, final_state, "
                           "verdict, started_at, finished_at, executor_seconds) "
                           "VALUES (?,?,?,?,?,?,?,?,?)",
                           (f"old{n}", "agentkit-smoke", "opus", 1, "pass", "PASS", now - 5,
                            now, 5))
        self.assertIsNone(history.size_summary("agentkit-smoke"))
        self.assertEqual(history.finished_repos(), [])
        self.assertEqual(history.ended_runs(now - 1, now), [])

    def test_steps_count_active_time_only(self):
        # a step closed when its run parked stays closed: the stop days later adds nothing
        history.start_run("parked", repo="ATOLL", started_at=0)
        history.open_step("parked", "executor", 100)
        run.history_finish({"run_id": "parked", "state": "waiting_login", "finished_at": 400})
        run.history_finish({"run_id": "parked", "state": "stopped",
                            "finished_at": 400 + 96 * 3600})
        self.assertEqual(history.get("parked")["executor_seconds"], 300)
        # a retry's sleep is no step's: forty seconds of work, a minute's wait, twenty more
        run_dir = self.home / "runs" / "retried"
        out = run_dir / "round-1" / "executor"
        out.mkdir(parents=True)
        record.save_state(run_dir, {"run_id": "retried", "state": "running", "step": "executor"})
        history.start_run("retried", repo="ATOLL", started_at=0)
        clock = [1000.0]

        def sleep(seconds):
            clock[0] += seconds

        with patch.object(run.time, "time", lambda: clock[0]), \
                patch.object(run.time, "sleep", sleep):
            history.open_step("retried", "executor")
            clock[0] += 40
            turns.transient_wait(out, 60)
            clock[0] += 20
            history.close_step("retried")
        self.assertEqual(history.get("retried")["executor_seconds"], 60)

    def test_a_dead_loop_keeps_its_checkpointed_work_and_a_merge_retry_its_time(self):
        # the sampler counts the open step as the loop goes, so a loop that dies keeps its
        # minute of work, nobody adds the hours it lay dead, and the resume adds its own
        history.start_run("r1", repo="ATOLL", started_at=0)
        history.open_step("r1", "executor", 1000)
        history.close_step("r1", 1060, keep=True)
        history._OPEN.clear()                          # the loop dies with its process
        run.history_finish({"run_id": "r1", "state": "interrupted", "step": "executor",
                            "step_at": 1000, "finished_at": 90000})
        history.open_step("r1", "executor", 90000)     # the resume, the next morning
        history.close_step("r1", 90020)
        self.assertEqual(history.get("r1")["executor_seconds"], 80)
        # ... and the sampler a loop runs beside it is what takes that checkpoint
        history.start_run("r2", repo="ATOLL", started_at=0)
        history.open_step("r2", "executor", time.time() - 5)
        sampler = history.Sampler("r2", interval=0.01)
        sampler.start()
        deadline = time.time() + 5
        while not history.get("r2")["executor_seconds"] and time.time() < deadline:
            time.sleep(0.01)
        sampler.stop()
        sampler.join(timeout=2)
        self.assertGreaterEqual(history.get("r2")["executor_seconds"], 5)
        # `ak run merge` on a finished PASS runs a merge step of its own: its time counts
        run_dir = self.home / "runs" / "merged"
        run_dir.mkdir(parents=True)
        state = {"run_id": "merged", "state": "running", "base": "main", "rounds": 1,
                 "executor": "opus", "reviewer": "astra", "round_summaries": [{}]}
        record.save_state(run_dir, state)
        history.start_run("merged", repo="ATOLL", started_at=0)
        history.add_seconds("merged", "merge", 10)
        history.finish_run("merged", final_state="pass", verdict="PASS", finished_at=100)
        # a row started since breaks are recorded was followed for them: none is 0 and ''
        self.assertEqual((history.get("merged")["landing_breaks"],
                          history.get("merged")["broke_after_merge"]), (0, ""))
        history.update_run("merged", landing_breaks=1, broke_after_merge="health")
        history.finish_run("merged", final_state="pass", verdict="PASS", finished_at=100)
        self.assertEqual((history.get("merged")["landing_breaks"],
                          history.get("merged")["broke_after_merge"]), (1, "health"))
        lp = run.Loop({}, run_dir, state, {}, lambda _: None, run_dir, "", [], "")
        lp.step("merge")
        state["finished_at"] = state["step_at"] + 200
        run.history_finish(state)
        self.assertAlmostEqual(history.get("merged")["merge_seconds"], 210, delta=1)


    def test_rows_from_before_are_read_as_written_and_never_rewritten(self):
        # the host's database as an earlier build of this change left it, and the rows an older
        # agentkit writes into it: steps that counted every retry's wait, the log naming one,
        # a stop days after a park that counted the park again, a repository only ever stopped,
        # and suite runs -- five in a repository under .agentkit/tmp, known by their records
        runs = self.home / "runs"
        (runs / "waited0").mkdir(parents=True)
        (runs / "waited0" / "log.txt").write_text(
            "WARN executor spark transient '500': down (attempt 1); retrying in 600s\n")
        for n in range(5):
            (runs / f"retry{n}").mkdir()
            (runs / f"retry{n}" / "run.json").write_text(json.dumps(
                {"repo": "/home/u/.agentkit/tmp/smoke-1/repo-retry"}))
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute("PRAGMA user_version=1")
            for run_id, repo, state, worked, checked in (
                    *((f"clean{n}", "ATOLL", "pass", 600, 300) for n in range(5)),
                    *((f"waited{n}", "ATOLL", "pass", 30000, 60000) for n in range(3)),
                    ("parked", "ATOLL", "stopped", 350000, 0),
                    ("dropped", "Dropped", "stopped", 60, 0),
                    ("going", "ATOLL", "running", 1000, 0),
                    ("smoke", "agentkit-smoke", "pass", 5, 0),
                    *((f"retry{n}", "repo-retry", "pass", 5, 0) for n in range(5))):
                db.execute("INSERT INTO runs (run_id, repo, executor, rounds_used, final_state, "
                           "verdict, started_at, finished_at, executor_seconds, "
                           "done_when_seconds, peak_rss_mb) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (run_id, repo, "opus", 30 if state == "stopped" else 1, state,
                            state.upper(), 0, None if state == "running" else 86400, worked,
                            checked, 4096 if state == "stopped" else 100))

        with closing(sqlite3.connect(history.path())) as db:   # the columns it was written with
            columns = ",".join(row[1] for row in db.execute("PRAGMA table_info(runs)"))

        def written():
            with closing(sqlite3.connect(history.path())) as db:
                return db.execute(f"SELECT {columns} FROM runs WHERE run_id != 'new' "
                                  "ORDER BY run_id").fetchall()

        before = written()
        with patch.object(config, "RUNS", runs):
            # suite and stopped rows stay, and no statistic reads them
            self.assertIsNone(history.size_summary("Dropped"))
            self.assertEqual(history.finished_repos(), ["ATOLL"])
            history.start_run("new", repo="/x/ATOLL", started_at=1)
            history.finish_run("new", finished_at=2, final_state="pass", verdict="PASS")
            self.assertEqual(written(), before)
            # ... and one this agentkit resumes keeps its steps; its own accounting adds to them
            history.start_run("going", repo="/x/ATOLL", started_at=0)
            self.assertEqual(history.get("going")["executor_seconds"], 1000)

    def test_an_attempt_that_ends_by_exception_still_has_its_tokens_read(self):
        root = self.home / "run"
        (root / "round-1").mkdir(parents=True)
        cfg = {"models": {"opus": {"harness": "claude", "model": "m", "effort": "e",
                                   "provider": "anthropic"}},
               "providers": {"anthropic": {}}}

        class Fixture:
            state = {"run_id": "r1", "round_summaries": []}
            executor, exec_sid, wt, scratch, turn_limit = "opus", None, root, True, 1
            every, done_when_limit = [], 1

            def __init__(self):
                self.cfg = cfg

            def save(self):
                pass

            def log(self, _message):
                pass

            def role(self, name):
                return name

            def dir(self, name):
                return root / "round-1" / name

        def killed_after_spending(*args, **kwargs):
            out = args[4]
            out.mkdir(parents=True)
            (out / "events.jsonl").write_text(json.dumps(
                {"type": "result", "usage": {"input_tokens": 400, "output_tokens": 60}}) + "\n")
            raise run.Killed("executor opus SIGKILL twice within a minute", "sid")

        history.start_run("r1")
        env = {"AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}
        with patch.dict(os.environ, env), \
                patch.object(turns, "call_retrying", side_effect=killed_after_spending):
            for name in ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG"):
                os.environ.pop(name, None)
            with self.assertRaises(run.Killed):
                run.execute(Fixture(), "executor", "the task", "executor")
        self.assertEqual(history.get("r1")["executor_tokens"], 460)

    def test_row_records_every_role_but_status_never_scores_models(self):
        state = self.home / "state"
        state.mkdir()
        (state / "session-seat.json").write_text(json.dumps(
            {"orchestrator": "fable", "workers": ["opus", "astra"]}))
        with patch.object(config, "STATE", state):
            run.history_start({"run_id": "r1", "repo": "/tmp/project", "executor": "opus",
                               "reviewer": "astra", "launched_session": "seat", "started_at": 1})
        history.add_seconds("r1", "executor", 1200)
        history.add_seconds("r1", "reviewer", 600)
        history.finish_run("r1", finished_at=90000, final_state="pass", verdict="PASS",
                           rounds_used=2)
        history.update_run("r1", task_words=500, task_points=4)
        self.assertEqual(history.get("r1")["orchestrator"], "fable")
        runs = self.home / "runs"
        runs.mkdir()
        with patch.object(config, "RUNS", runs), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(status.cmd_status(["--history"]), 0)
        self.assertIn("project: last 20 tasks: median 2 rounds · over 400 words: median 2 rounds · "
                      "over 3 points: median 2 rounds", out.getvalue())
        for role in ("orchestrator", "executor", "reviewer"):
            self.assertNotIn(f": {role}:", out.getvalue())
        self.assertNotIn("% over", out.getvalue())

    def test_muse_tokens_come_from_its_session_store_and_silence_reads_unknown(self):
        out = self.home / "reviewer"
        out.mkdir()
        (out / "events.jsonl").write_text("\n".join(json.dumps(event) for event in (
            {"stream": {"kind": "session", "id": "s-1"}, "payload": {"kind": "command_accepted"}},
            {"stream": {"kind": "session", "id": "s-1"},
             "payload": {"kind": "session_run_linked", "run_stream": {"id": "run-2"}}})) + "\n")

        def usage(run_id, family, spent_in, spent_out):
            return json.dumps({"payload": {"kind": "run", "event": {
                "kind": "goal_usage_attribution", "record": {
                    "usage_family": family, "owner": {"run_id": run_id},
                    "quantity": {"input_tokens": spent_in, "output_tokens": spent_out,
                                 "reported": True}}}}})

        store = self.home / "data" / "muse" / "sessions" / "2026" / "09" / "23" / "s-1"
        store.mkdir(parents=True)
        # the resumed session's earlier turn is another run's, and a tool's usage is no model's
        (store / "session.jsonl").write_text("\n".join((
            usage("run-1", "provider", 1000, 10), usage("run-2", "provider", 300, 20),
            usage("run-2", "tool", 7, 7), usage("run-2", "provider", 500, 30))) + "\n")
        history.start_run("r1")
        cfg = {"models": {"spark": {"harness": "muse", "model": "m", "effort": "e",
                                    "provider": "meta"},
                          "opus": {"harness": "claude", "model": "m", "effort": "e",
                                   "provider": "anthropic"}},
               "providers": {"meta": {}, "anthropic": {}}}
        with patch.dict(os.environ, {"XDG_DATA_HOME": str(self.home / "data")}):
            transitions.history_role_tokens("r1", "reviewer", out, cfg=cfg, model="spark")
            transitions.history_role_tokens("r1", "executor", out, cfg=cfg, model="opus")
        self.assertEqual(history.get("r1")["reviewer_tokens"], 850)
        self.assertIsNone(history.get("r1")["executor_tokens"])

    def test_picker_keeps_list_order_for_every_role(self):
        entry = {"harness": "x", "model": "x", "effort": "x", "meter": None}
        cfg = {"models": {
            "slow": {**entry, "provider": "p"}, "fast": {**entry, "provider": "q"}},
            "providers": {"p": {}, "q": {}}}
        for role in ("executor", "reviewer", "orchestrator"):
            with self.subTest(role=role), \
                    patch.object(usage, "model_exhausted", return_value=(False, None)), \
                    patch.object(usage, "model_pace", return_value=(None, "provider meters")):
                self.assertEqual(usage.pick_order(cfg, {"p": {}, "q": {}}, ["slow", "fast"],
                                                  role=role, repo="project"), ["slow", "fast"])

    def test_usage_render_omits_model_success_rates(self):
        history.start_run("r1", repo="project", executor="opus", reviewer="astra",
                          orchestrator="fable", started_at=1)
        history.finish_run("r1", started_at=1, finished_at=61, verdict="PASS",
                           final_state="pass", executor="opus")
        with patch.object(usage, "rows", return_value=[]), \
                patch.object(usage, "review_pair", return_value=None):
            rendered = usage.render({}, {}, ["opus", "astra", "fable"], repo="project")
        self.assertIn("drawn per run among: opus, astra, fable", rendered)
        for role in ("orchestrator", "executor", "reviewer"):
            self.assertNotIn(f": {role}:", rendered)
        self.assertNotIn("% over", rendered)

    def test_run_status_json_carries_history_fields(self):
        runs = self.home / "runs"
        runs.mkdir()
        directory = runs / "r1"
        directory.mkdir()
        (directory / "run.json").write_text(json.dumps({"run_id": "r1", "state": "pass",
            "verdict": "PASS", "title": "done", "started_at": 1, "finished_at": 2,
            "rounds": 1, "round_summaries": [], "repo": "/tmp/project"}))
        with patch.object(config, "RUNS", runs), redirect_stdout(io.StringIO()) as out:
            history.start_run("r1", repo="project", started_at=1)
            history.finish_run("r1", repo="project", started_at=1, finished_at=2,
                               final_state="pass", verdict="PASS")
            self.assertEqual(status.cmd_status(["--json"]), 0)
        shown, = json.loads(out.getvalue())
        self.assertEqual(shown["final_state"], "pass")
        self.assertNotIn("suite_repository_id", shown)

    def test_event_tokens_prefers_final_usage_and_ignores_content_numbers(self):
        events = self.home / "events.jsonl"
        events.write_text("\n".join((
            json.dumps({"type": "message", "usage": {"input_tokens": 100,
                                                         "output_tokens": 20}}),
            json.dumps({"type": "tool", "arguments": {"total_tokens": 999}}),
            json.dumps({"type": "result", "usage": {"input_tokens": 400,
                                                        "output_tokens": 60}}),
        )))
        self.assertEqual(history.event_tokens(events), 460)

    def test_event_tokens_counts_a_killed_turns_repeated_message_once(self):
        events = self.home / "events.jsonl"
        events.write_text("\n".join(json.dumps({"type": "assistant", "message": {
            "id": message, "usage": {"input_tokens": 100, "output_tokens": output}}})
            for message, output in (("msg_a", 1), ("msg_a", 20), ("msg_b", 5))))
        self.assertEqual(history.event_tokens(events), 225)

    def test_event_tokens_skips_deeply_nested_events_past_decoder_or_envelope_depth(self):
        cases = (
            ("nested-arrays-1200",
             '{"type":"tool","arguments":' + "[" * 1200 + "0" + "]" * 1200 + "}\n"),
            ("nested-arrays-10000",
             '{"type":"tool","arguments":' + "[" * 10000 + "0" + "]" * 10000 + "}\n"),
            ("nested-envelope-1200",
             '{"message":' * 1200 + "{}" + "}" * 1200 + "\n"),
        )
        tail = '{"type":"result","usage":{"total_tokens":37}}\n'
        for name, deep_line in cases:
            raw = (deep_line + tail).encode()
            with self.subTest(case=name):
                turn = self.home / f"deep-{name}"
                turn.mkdir()
                events = turn / "events.jsonl"
                events.write_bytes(raw)
                self.assertEqual(history.event_tokens(events), 37)
                events.unlink()
                (turn / "events.jsonl.gz").write_bytes(gzip.compress(raw))
                self.assertEqual(history.event_tokens(events), 37)

    def test_event_tokens_reads_archived_gzip_with_plain_counting_rules(self):
        synthetic = {"type": "assistant", "is_api_error_message": True, "api_error_status": 429,
                     "message": {"model": "<synthetic>", "usage": {"input_tokens": 0}}}
        cases = (
            ("final", "\n".join((
                json.dumps({"type": "message", "usage": {"input_tokens": 100, "output_tokens": 20}}),
                json.dumps({"type": "tool", "arguments": {"total_tokens": 999}}),
                "not-json",
                json.dumps({"type": "result", "usage": {"input_tokens": 400, "output_tokens": 60}}),
            )).encode() + b"\n\xff\xfe\n", 460),
            ("dedup", ("\n".join(json.dumps({"type": "assistant", "message": {
                "id": message, "usage": {"input_tokens": 100, "output_tokens": output}}})
                for message, output in (("msg_a", 1), ("msg_a", 20), ("msg_b", 5))) + "\n").encode(), 225),
            ("zero", (json.dumps({"type": "result", "usage": {"input_tokens": 0}}) + "\n").encode(), 0),
            ("placeholder", (json.dumps(synthetic) + "\n").encode(), None),
            ("empty", b"", None),
        )
        for name, raw, expected in cases:
            with self.subTest(name=name):
                turn = self.home / f"arch-{name}"
                turn.mkdir()
                events = turn / "events.jsonl"
                events.write_bytes(raw)
                plain = history.event_tokens(events)
                self.assertEqual(plain, expected)
                if expected is not None:
                    self.assertIs(type(plain), int)
                events.unlink()
                (turn / "events.jsonl.gz").write_bytes(gzip.compress(raw))
                archived = history.event_tokens(events)
                self.assertEqual(archived, plain)
                if expected is not None:
                    self.assertIs(type(archived), int)
                self.assertEqual([p.name for p in turn.iterdir()], ["events.jsonl.gz"])

    def test_event_tokens_prefers_original_and_only_falls_back_for_missing_events_jsonl(self):
        def line(n):
            return (json.dumps({"type": "result", "usage": {"total_tokens": n}}) + "\n").encode()

        turn = self.home / "siblings"
        turn.mkdir()
        events = turn / "events.jsonl"
        archive = turn / "events.jsonl.gz"
        self.assertIsNone(history.event_tokens(events))
        # Partial archives alone are ignored.
        part = turn / "events.jsonl.gz.part"
        part.write_bytes(gzip.compress(line(203)))
        self.assertIsNone(history.event_tokens(events))
        # Published archive reads cleanly even if a separate leftover .part sits beside it.
        archive.write_bytes(gzip.compress(line(203)))
        self.assertEqual(history.event_tokens(events), 203)
        part.unlink()
        # Any existing original entry wins over the archive, even if empty, unreadable or broken.
        events.write_bytes(line(61))
        self.assertEqual(history.event_tokens(events), 61)
        events.write_bytes(b"")
        self.assertIsNone(history.event_tokens(events))
        if os.geteuid() != 0:
            events.chmod(0)
            try:
                self.assertIsNone(history.event_tokens(events))
            finally:
                events.chmod(0o600)
        events.unlink()
        events.symlink_to(turn / "missing-target")
        self.assertIsNone(history.event_tokens(events))
        events.unlink()
        events.mkdir()
        self.assertIsNone(history.event_tokens(events))
        events.rmdir()
        # Only a missing events.jsonl falls back to .gz, never other names or .gz itself.
        other = turn / "other.jsonl"
        (turn / "other.jsonl.gz").write_bytes(gzip.compress(line(77)))
        self.assertIsNone(history.event_tokens(other))
        self.assertIsNone(history.event_tokens(archive))
        (turn / "events.jsonl.gz.gz").write_bytes(gzip.compress(line(88)))
        archive.unlink()
        self.assertIsNone(history.event_tokens(archive))
        # Searchable-only directories still allow direct access to plain and archived streams.
        restricted = self.home / "searchable"
        restricted.mkdir()
        plain_r = restricted / "events.jsonl"
        plain_r.write_bytes(line(94))
        restricted.chmod(0o300)
        try:
            self.assertEqual(history.event_tokens(plain_r), 94)
            plain_r.unlink()
            (restricted / "events.jsonl.gz").write_bytes(gzip.compress(line(95)))
            self.assertEqual(history.event_tokens(plain_r), 95)
        finally:
            restricted.chmod(0o700)

    def test_event_tokens_rejects_corrupt_truncated_and_unsafe_archives(self):
        # Multiple buffer chunks ensure early valid lines are yielded before late truncation.
        body = (
            (json.dumps({"type": "result", "usage": {"total_tokens": 11}}) + "\n").encode()
            + (json.dumps({"type": "assistant", "message": {
                "id": "m", "usage": {"input_tokens": 22}}}) + "\n").encode() * 300
            + (json.dumps({"type": "result", "usage": {"total_tokens": 33}}) + "\n").encode()
        )
        buf = io.BytesIO()
        with gzip.GzipFile(filename="events.jsonl", mode="wb", fileobj=buf, mtime=0) as packed_fh:
            packed_fh.write(body)
        packed = buf.getvalue()
        bad_flags = packed[:3] + bytes([packed[3] ^ 0x80]) + packed[4:]
        fname_end = packed.index(b"\0", 10) + 1
        hdr = packed[:3] + bytes([packed[3] | 2]) + packed[4:fname_end]
        bad_hcrc = hdr + ((zlib.crc32(hdr) ^ 1) & 0xffff).to_bytes(2, "little") + packed[fname_end:]
        corrupt = (
            ("empty", b""),
            ("plain", body),
            ("trunc-mid", packed[:len(packed) // 2]),
            ("trunc-8", packed[:-8]),
            ("trunc-4", packed[:-4]),
            ("trunc-1", packed[:-1]),
            ("bad-crc", packed[:-8] + bytes([packed[-8] ^ 0xff]) + packed[-7:]),
            ("bad-isize", packed[:-1] + bytes([packed[-1] ^ 0xff])),
            ("bad-deflate", packed[:fname_end + 2] + bytes([packed[fname_end + 2] ^ 0xff])
             + packed[fname_end + 3:]),
            ("bad-flags", bad_flags),
            ("bad-hcrc", bad_hcrc),
            ("second-bad-flags", packed + bad_flags),
            ("second-bad-hcrc", packed + bad_hcrc),
            ("trailing-junk", packed + b"junk"),
        )
        for label, data in corrupt:
            with self.subTest(corrupt=label):
                turn = self.home / f"bad-{label}"
                turn.mkdir()
                (turn / "events.jsonl.gz").write_bytes(data)
                self.assertIsNone(history.event_tokens(turn / "events.jsonl"))
                self.assertFalse((turn / "events.jsonl").exists())

        outside = self.home / "outside.gz"
        outside.write_bytes(packed)
        # Archive symlink, hard link, directory, FIFO, linked ancestor, and foreign owner are refused.
        for label, setup in (
                ("symlink", lambda d: (d / "events.jsonl.gz").symlink_to(outside)),
                ("hardlink", lambda d: os.link(outside, d / "events.jsonl.gz")),
                ("dir", lambda d: (d / "events.jsonl.gz").mkdir()),
                ("archive-fifo", lambda d: os.mkfifo(d / "events.jsonl.gz")),
                ("plain-fifo", lambda d: (os.mkfifo(d / "events.jsonl"),
                                          (d / "events.jsonl.gz").write_bytes(packed)))):
            with self.subTest(unsafe=label):
                turn = self.home / f"unsafe-{label}"
                turn.mkdir()
                setup(turn)
                self.assertIsNone(history.event_tokens(turn / "events.jsonl"))
        other_run = self.home / "other-run" / "executor"
        other_run.mkdir(parents=True)
        (other_run / "events.jsonl.gz").write_bytes(packed)
        linked_round = self.home / "round-1"
        linked_round.symlink_to(other_run.parent, target_is_directory=True)
        self.assertIsNone(history.event_tokens(linked_round / "executor" / "events.jsonl"))
        # Link-free parent traversal still reads the archive; traversal through a link does not.
        self.assertEqual(history.event_tokens(other_run / ".." / "executor" / "events.jsonl"), 33)
        self.assertIsNone(
            history.event_tokens(linked_round / ".." / "other-run" / "executor" / "events.jsonl"))
        sibling = other_run.parent / "review-checkout"
        sibling.mkdir()
        saved_cwd = os.getcwd()
        os.chdir(sibling)
        try:
            self.assertEqual(history.event_tokens(Path("../executor/events.jsonl")), 33)
        finally:
            os.chdir(saved_cwd)
        turn = self.home / "unsafe-owner"
        turn.mkdir()
        (turn / "events.jsonl.gz").write_bytes(packed)
        with patch.object(os, "geteuid", return_value=os.geteuid() + 1):
            self.assertIsNone(history.event_tokens(turn / "events.jsonl"))

    def test_history_role_tokens_sums_retry_event_logs(self):
        history.start_run("r1")
        first = self.home / "executor"
        retry = self.home / "executor-retry1"
        first.mkdir()
        retry.mkdir()
        for directory, tokens in ((first, 100), (retry, 50)):
            (directory / "events.jsonl").write_text(
                json.dumps({"type": "result", "total_token_usage": {"tokens": tokens}}) + "\n")
        transitions.history_role_tokens("r1", "executor", first)
        self.assertEqual(history.get("r1")["executor_tokens"], 150)

    def test_earlier_db_with_listed_usd_opens_reads_and_writes_no_listed_usd(self):
        out, log = self.home / "executor", self.home / "seat.jsonl"
        out.mkdir()
        (out / "events.jsonl").write_text(json.dumps(
            {"type": "result", "modelUsage": {"m": {"inputTokens": 400, "outputTokens": 60}}}) + "\n")
        log.write_text(json.dumps({"type": "assistant", "timestamp": "2026-11-03T09:00:00Z",
            "message": {"id": "m2", "model": "m", "usage": {"input_tokens": 50}}}) + "\n")
        with closing(sqlite3.connect(history.path())) as db, db:
            db.executescript(";".join([history.TURN_USAGE_SCHEMA,
                *(f"CREATE TABLE {t} ({','.join(c)})" for t, c in seat_tokens.TABLES.items()),
                *(f"ALTER TABLE {t} ADD COLUMN listed_usd REAL" for t in ("turn_usage", "seat_usage")),
                "INSERT INTO turn_usage (turn,run_id,model,input,listed_usd) VALUES ('o','r0','m',9,1.5)",
                "INSERT INTO seat_usage (event,repo,at,tokens,model,listed_usd) VALUES ('claude:m1','a',1,9,'m',1.07)"]))
            db.execute("INSERT INTO seat_sources VALUES (?,'claude','a','{}','default')", (str(log),))
        history.start_run("r1")
        history.add_turn_tokens("r1", "executor", [out], harness="claude")
        with patch.object(config, "STATE", self.home / "state"):
            rows, _ = seat_tokens.read(0, 2_000_000_000)
        with closing(sqlite3.connect(history.path())) as db:
            got = [db.execute(f"SELECT {c}, listed_usd FROM {t} ORDER BY {c}").fetchall()
                   for t, c in (("turn_usage", "run_id"), ("seat_usage", "event"))]
        self.assertEqual((history.get("r1")["executor_tokens"], len(rows), got), (460, 2, [
            [("r0", 1.5), ("r1", None)], [("claude:m1", 1.07), ("claude:m2", None)]]))

    def kept(self, turn):
        with closing(sqlite3.connect(history.path())) as db:
            return dict(db.execute("SELECT model, input FROM turn_usage WHERE turn = ?", (turn,)))

    def record_claude_turn(self, run_id, events):
        out = self.home / run_id
        out.mkdir()
        (out / "harness").write_text("claude")
        (out / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        os.utime(out / "harness", (100, 100))
        os.utime(out / "events.jsonl", (200, 200))
        history.start_run(run_id)
        with patch.dict(os.environ, HOME=str(self.home)):
            history.add_turn_tokens(run_id, "reviewer", [out], harness="claude")
        return str(out.resolve())

    def test_claude_counts_an_explicit_zero_but_leaves_unreported_usage_unknown(self):
        zeros = dict.fromkeys(("input_tokens", "output_tokens", "cache_read_input_tokens",
                               "cache_creation_input_tokens"), 0)
        synthetic = {"type": "assistant", "is_api_error_message": True, "api_error_status": 429,
                     "message": {"model": "<synthetic>", "usage": zeros}}
        call = {"type": "assistant", "message": {"id": "tool-step", "model": "anvil", "usage": zeros}}
        missing = {"type": "result", "is_error": True, "result": "Usage limit reached"}
        error = {"type": "result", "is_error": True, "terminal_reason": "api_error",
                 "api_error_status": 429, "modelUsage": {}}
        after_call = {**error, "usage": zeros, "modelUsage": {"anvil": {"inputTokens": 0}}}
        resumed = {**error, "session_id": "session-acme",
                   "modelUsage": {"anvil": {"inputTokens": 8, "outputTokens": 8}}}
        for run_id, events, total, kept in (
                ("missing", [missing], None, {}),
                ("missing-after-call", [call, missing], 0, {"anvil": 0}),
                ("metrics", [{"type": "result", "usage": {"server_tool_use": {}},
                              "modelUsage": {"m": {"costUSD": 0}}}], None, {}),
                ("refused", [synthetic, {**error, "usage": zeros}], None, {}),
                ("after-call", [call, synthetic, after_call], 0, {"anvil": 0}),
                ("after-resume", [call, synthetic, {**resumed, "usage": zeros}], 0, {"anvil": 0}),
                ("resumed", [synthetic, {**resumed, "usage": zeros}], None, {}),
                ("resumed-missing", [resumed], None, {}),
                ("cut", [{"type": "system", "subtype": "init"}, synthetic], None, {}),
                ("spent", [synthetic, {**error, "usage": {**zeros, "input_tokens": 9}}], 9, {None: 9}),
                ("zero", [{"type": "result", "usage": {"input_tokens": 0}}], 0, {None: 0}),
                ("zeros", [{"type": "result", "usage": zeros}], 0, {None: 0})):
            with self.subTest(run_id=run_id):
                turn = self.record_claude_turn(run_id, events)
                self.assertEqual(history.get(run_id)["reviewer_tokens"], total)
                self.assertEqual(self.kept(turn), kept)

    def test_claude_refusal_uses_latest_init_unless_result_names_another_session(self):
        out = self.home / "turn"
        out.mkdir()
        (out / "harness").write_text("claude")
        os.utime(out / "harness", (100, 100))
        events = out / "events.jsonl"
        events.write_text('{"type":"system","subtype":"init","session_id":"old","cwd":"/old"}\n'
                          '{"type":"result","session_id":"old","usage":{"input_tokens":37}}\n'
                          '{"type":"tool","arguments":' + "[" * 10000 + '\n'
                          '{"type":"system","subtype":"init","session_id":"new","cwd":"/new"}\n'
                          '{"type":"result","is_error":true,"result":"Usage limit"}\n')
        os.utime(events, (200, 200))

        def transcript(session, tokens):
            path = self.home / f".claude/projects/-{session}/{session}.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"type": "assistant", "timestamp": 150, "message": {
                "id": session, "model": "anvil", "usage": {"input_tokens": tokens}}}) + "\n")

        with patch.dict(os.environ, HOME=str(self.home)):
            transcript("old", 11)
            self.assertIsNone(claude.turn_usage(out))
            transcript("new", 19)
            self.assertEqual(claude.turn_usage(out), ("new", False, {"anvil": (19, 0, 0, 0)}))
            with events.open("a") as stream:
                stream.write('{"type":"result","is_error":true,"session_id":"old"}\n')
            os.utime(events, (200, 200))
            self.assertEqual(claude.turn_usage(out), ("old", False, {"anvil": (11, 0, 0, 0)}))

    def test_claude_refusal_keeps_only_the_current_turns_subagent_counts(self):
        transcript = self.home / ".claude/projects/-acme/session-acme/subagents/agent-a.jsonl"
        transcript.parent.mkdir(parents=True)
        child = {"model": "chisel", "usage": {"input_tokens": 13, "output_tokens": 17}}
        transcript.write_text("".join(json.dumps({
            "type": "assistant", "timestamp": at, "message": {**child, "id": str(at)}
        }) + "\n" for at in (50, 150)))
        zeros = {"input_tokens": 0, "output_tokens": 0}
        self.record_claude_turn("r1", [
            {"type": "system", "subtype": "init", "cwd": "/acme", "session_id": "session-acme"},
            {"type": "assistant", "message": {"id": "call", "model": "anvil", "usage": zeros}},
            {"type": "system", "subtype": "task_notification", "usage": {"total_tokens": 30}},
            {"type": "result", "session_id": "session-acme", "terminal_reason": "api_error",
             "is_error": True, "usage": zeros, "modelUsage": {
                 "anvil": {"inputTokens": 0}, "chisel": {"inputTokens": 26, "outputTokens": 34}}}])
        self.assertEqual(history.get("r1")["reviewer_tokens"], 30)
        with closing(sqlite3.connect(history.path())) as db:
            rows = db.execute("SELECT model, input, output FROM turn_usage ORDER BY model").fetchall()
        self.assertEqual(rows, [("anvil", 0, 0), ("chisel", 13, 17)])

    def test_a_new_turn_visits_only_its_runs_history(self):
        earlier, later = self.home / "earlier", self.home / "later"
        for out, total in ((earlier, 20), (later, 40)):
            out.mkdir()
            (out / "harness").write_text("claude")
            os.utime(out / "harness", (total, total))
            (out / "events.jsonl").write_text(json.dumps({
                "type": "result", "session_id": "s", "usage": {"input_tokens": 20},
                "modelUsage": {"anvil": {"inputTokens": total}}}))
        history.start_run("first")
        history.add_turn_tokens("first", "executor", [later], harness="claude")
        with closing(history._connect()) as db, db:
            db.execute("ANALYZE turn_usage")   # statistics still put every turn in one run

        def measure(run_id, more):
            with closing(history._connect()) as db, db:
                db.executemany("INSERT INTO turn_usage (run_id) VALUES (?)",
                               ((f"other-{n}",) for n in more))
            history.start_run(run_id)
            steps = []
            with closing(history._connect()) as db, db:
                db.set_progress_handler(lambda: steps.append(1), 10)
                history._add_turn_tokens(db, run_id, "executor", [later, earlier], "claude")
            self.assertEqual(history.get(run_id)["executor_tokens"], 40)
            return len(steps)

        small = measure("fix-api", range(500))
        self.assertLess(measure("fix-web", range(500, 10000)), 4 * small)
        with closing(history._connect()) as db:
            kept = db.execute("SELECT run_id, input FROM turn_usage WHERE turn=?", (str(later.resolve()),))
            self.assertEqual(dict(kept), {"first": 40, "fix-api": 20, "fix-web": 20})

    def test_an_earlier_turn_counted_late_trims_only_its_models_counts_from_the_later_turn(self):
        def turn(name, began, own, models):
            out = self.home / "runs" / "fix-api" / "round-1" / name
            out.mkdir(parents=True)
            (out / "harness").write_text("claude")
            (out / "account").write_text(config.DEFAULT_ACCOUNT)
            os.utime(out / "harness", (began, began))
            (out / "events.jsonl").write_text(json.dumps({
                "type": "result", "subtype": "success", "session_id": "session-acme",
                "usage": {"input_tokens": own},
                "modelUsage": {m: {"inputTokens": n} for m, n in models.items()}}))
            os.utime(out / "events.jsonl", (began + 10, began + 10))
            history.add_turn_tokens("fix-api", "executor", [out], harness="claude")
            return str(out.resolve())

        history.start_run("fix-api")
        later = turn("executor-2", 200, 4_000_000, {"anvil-1": 2_000_000, "easel-2": 3_000_000})
        earlier = turn("executor-1", 100, 1_000_000, {"anvil-1": 1_000_000})
        self.assertEqual(self.kept(earlier), {"anvil-1": 1_000_000})
        self.assertEqual(self.kept(later), {"anvil-1": 1_000_000, "easel-2": 3_000_000})

    def test_a_killed_turns_tokens_count_once_whether_or_not_its_sessions_total_holds_them(self):
        def counts(turn):
            return dict(zip(("input_tokens", "cache_creation_input_tokens",
                             "cache_read_input_tokens", "output_tokens"), turn))
        # a turn killed between two with results, and one more, whose helper its `usage` leaves out
        spent = ((9, 900, 9000, 90), (28, 2000, 17000, 270), (14, 2300, 14000, 70), (5, 500, 5000, 50))
        helper = (3, 30, 300, 3)
        # with the killed turn's result or without; no total holds one killed after its result
        for held, result in ((True, False), (False, False), (False, True)):
            runs = self.home / "runs" / f"held-{held}-result-{result}"
            total, turns = (0,) * 4, []
            for n, own in enumerate(spent):
                out = runs / f"round-{n}" / "reviewer"
                out.mkdir(parents=True)
                events = [{"type": "system", "subtype": "init", "cwd": "/acme", "session_id": "s1"}]
                if n == 1:
                    call = {"type": "assistant", "timestamp": 1050 + 100 * n,
                            "message": {"id": "m1", "model": "anvil", "usage": counts(own)}}
                    events.append(call)
                    kept = self.home / ".claude/projects/-acme/s1.jsonl"
                    kept.parent.mkdir(parents=True, exist_ok=True)
                    kept.write_text(json.dumps(call) + "\n")
                before, total = total, tuple(map(sum, zip(total, own)))
                if n != 1 or result:
                    events.append({"type": "result", "session_id": "s1", "usage": counts(own), "modelUsage": {
                        model: dict(zip(("inputTokens", "cacheCreationInputTokens", "cacheReadInputTokens",
                                         "outputTokens"), used))
                        for model, used in (("anvil", total), *([("chisel", helper)] if n == 3 else []))}})
                if n == 1 and not held:
                    total = before
                (out / "harness").write_text("claude")
                (out / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
                os.utime(out / "harness", (1000 + 100 * n,) * 2)
                os.utime(out / "events.jsonl", (1090 + 100 * n,) * 2)
                turns.append(out)
            for order in itertools.permutations(range(4)):
                with self.subTest(held=held, result=result, order=order), patch.dict(os.environ, HOME=str(self.home)):
                    run_id = f"{held}-{result}-{order}"
                    history.start_run(run_id)
                    for n in order:
                        history.add_turn_tokens(run_id, "reviewer", [turns[n]], harness="claude")
                    with closing(sqlite3.connect(history.path())) as db:
                        rows = db.execute("SELECT model, input, cache_write, cache_read, output FROM turn_usage "
                                          "WHERE run_id=? ORDER BY began, model", (run_id,)).fetchall()
                    self.assertEqual(rows, [*(("anvil", *own) for own in spent), ("chisel", *helper)])
                    self.assertEqual(history.get(run_id)["reviewer_tokens"], sum(map(sum, (*spent, helper))))

    def test_claude_archived_turns_count_each_share_once_in_mixed_forms_and_orders(self):
        for mask in (0, 1, 2, 3):
            for reverse in (False, True):
                run_id = f"acme-{mask}-{int(reverse)}"
                with self.subTest(mask=mask, reverse=reverse):
                    history.start_run(run_id)
                    outs = []
                    for i, name in enumerate(("executor", "executor-retry1"), 1):
                        out = self.home / run_id / "round-1" / name
                        out.mkdir(parents=True)
                        outs.append(out)
                        (out / "harness").write_text("claude")
                        os.utime(out / "harness", (100 * i, 100 * i))
                        event = out / "events.jsonl"
                        row = {"session_id": "acme", "type": "result",
                               "usage": {"input_tokens": 20, "cache_read_input_tokens": 4,
                                         "output_tokens": 5},
                               "modelUsage": {
                                   "anvil": {"inputTokens": 20 * i, "cacheReadInputTokens": 4 * i,
                                             "outputTokens": 5 * i},
                                   "chisel": {"inputTokens": 3 * i, "cacheCreationInputTokens": i,
                                              "outputTokens": i}}}
                        # Include a large preceding line and an incomplete trailing record.
                        event.write_text(json.dumps({"type": "system", "payload": "x" * 15000})
                                         + "\n" + json.dumps(row) + '\n{"type":"assistant","trunc')
                        before = claude.turn_usage(out)
                        if mask & i:
                            self.assertTrue(retention.compress(event, retention.fingerprint(event)))
                            self.assertFalse(event.exists())
                        self.assertEqual(claude.turn_usage(out), before)
                    ordered = list(reversed(outs)) if reverse else outs
                    for _ in range(2):
                        history.add_turn_tokens(run_id, "executor", ordered, harness="claude")
                    with closing(sqlite3.connect(history.path())) as db:
                        rows = db.execute(
                            "SELECT began, model, input, cache_write, cache_read, output "
                            "FROM turn_usage WHERE run_id=? ORDER BY began, model", (run_id,)
                        ).fetchall()
                    self.assertEqual(history.get(run_id)["executor_tokens"], 68)
                    self.assertEqual(rows, [
                        (100.0, "anvil", 20, 0, 4, 5), (100.0, "chisel", 3, 1, 0, 1),
                        (200.0, "anvil", 20, 0, 4, 5), (200.0, "chisel", 3, 1, 0, 1)])
                    for i, out in enumerate(outs, 1):
                        if mask & i:
                            self.assertFalse((out / "events.jsonl").exists())

    def test_interrupted_claude_archive_keeps_only_the_last_turns_own_messages(self):
        def call(key, model, output):
            return {"type": "assistant", "message": {"id": key, "model": model, "usage": {
                "input_tokens": 11, "cache_creation_input_tokens": 2,
                "cache_read_input_tokens": 3, "output_tokens": output}}}

        init = {"type": "system", "subtype": "init", "cwd": "/acme", "session_id": "acme"}
        entries = [{**init, "session_id": "old"}, call("old", "anvil", 90),
                   {"type": "result", "usage": {"input_tokens": 100}}, init,
                   call("m1", "anvil", 3), call("m1", "anvil", 6), call("m1", "anvil", 4),
                   call("m2", "anvil", 1), call("m3", "chisel", 5)]
        out = self.home / "acme" / "round-1" / "executor"
        out.mkdir(parents=True)
        (out / "harness").write_text("claude")
        os.utime(out / "harness", (100, 100))
        events = out / "events.jsonl"
        events.write_text("".join(json.dumps(e) + "\n" for e in entries)
                          + '{"type":"tool","arguments":' + "[" * 10000)
        os.utime(events, (120, 120))
        report = out / box.PROCESSES
        report.write_text("{}")
        os.utime(report, (130, 130))
        expected = {"anvil": (22, 4, 6, 7), "chisel": (11, 2, 3, 5)}
        with patch.dict(os.environ, HOME=str(self.home)):
            self.assertEqual(claude.turn_usage(out), (None, False, expected))
        self.assertTrue(retention.compress(events, retention.fingerprint(events)))
        history.start_run("acme")
        with patch.object(claude, "seat_token_sources", side_effect=AssertionError("used transcript")):
            self.assertEqual(claude.turn_usage(out), (None, False, expected))
            for _ in range(2):
                history.add_turn_tokens("acme", "executor", [out], harness="claude")
        self.assertEqual(history.get("acme")["executor_tokens"], 60)
        with closing(sqlite3.connect(history.path())) as db:
            rows = db.execute("SELECT model, input, cache_write, cache_read, output FROM turn_usage "
                              "ORDER BY model").fetchall()
        self.assertEqual(rows, [(model, *counts) for model, counts in expected.items()])
        archive = out / "events.jsonl.gz"
        archive.write_bytes(archive.read_bytes()[:-1])
        self.assertIsNone(claude.turn_usage(out))

    def test_claude_new_init_leaves_turn_uncounted_until_usage_arrives(self):
        raw = (b'{"type":"assistant","message":{"usage":{"input_tokens":11}}}\n'
               b'{"type":"result","session_id":"old","usage":{"input_tokens":37}}\n'
               b'{"type":"system","subtype":"init","session_id":"new"}\n')
        later = b'{"type":"result","session_id":"new","usage":{"input_tokens":5}}\n'
        for run_id, name, pack in (("plain", "events.jsonl", bytes),
                                   ("archived", "events.jsonl.gz", gzip.compress)):
            with self.subTest(run_id=run_id):
                out = self.home / run_id
                out.mkdir()
                (out / "harness").write_text("claude")
                (out / box.PROCESSES).write_text("{}")
                history.start_run(run_id)
                for data, expected in ((raw, None), (raw + later, 5)):
                    (out / name).write_bytes(pack(data))
                    history.add_turn_tokens(run_id, "executor", [out], harness="claude")
                    self.assertEqual(history.get(run_id)["executor_tokens"], expected)

    def test_claude_archived_turn_usage_preserves_plain_rules_and_preference(self):
        zeros = {"input_tokens": 0, "output_tokens": 0}
        valid = {"session_id": "s1", "type": "result", "usage": {"input_tokens": 7, "output_tokens": 2},
                 "modelUsage": {"anvil": {"inputTokens": 7, "outputTokens": 2}}}
        init = {"type": "system", "subtype": "init", "session_id": "s1", "cwd": "/acme"}
        api_error = {"type": "result", "is_error": True, "terminal_reason": "api_error"}
        cases = (
            ("last-result", [
                {"session_id": "s1", "type": "result", "usage": {"input_tokens": 1},
                 "modelUsage": {"anvil": {"inputTokens": 1}}},
                valid], ("s1", (7, 0, 0, 2), {"anvil": (7, 0, 0, 2)})),
            ("usage-only", [{"session_id": "s1", "type": "result", "usage": {"input_tokens": 11}}],
             ("s1", False, {None: (11, 0, 0, 0)})),
            ("explicit-zero", [{"type": "result", "usage": {"input_tokens": 0}}],
             (None, False, {None: (0, 0, 0, 0)})),
            ("explicit-zero-model", [{"session_id": "s1", "type": "result", "usage": zeros,
                                      "modelUsage": {"anvil": {"inputTokens": 0}}}],
             ("s1", (0, 0, 0, 0), {"anvil": (0, 0, 0, 0)})),
            ("api-error-real", [{**api_error, "usage": {"input_tokens": 9}}],
             (None, False, {None: (9, 0, 0, 0)})),
            ("stale-before-init", [valid, init], None),
            ("missing-counts", [{"type": "result", "is_error": True, "result": "Usage limit"}], None),
            ("placeholder-zero", [{**api_error, "usage": zeros,
                                   "modelUsage": {"anvil": {"inputTokens": 8}}}], None),
            ("metrics-only", [{"type": "result", "usage": {"server_tool_use": {}},
                               "modelUsage": {"m": {"costUSD": 0}}}], None),
            ("interrupted-init", [init], None),
        )
        for label, entries, expected in cases:
            with self.subTest(case=label):
                out = self.home / f"arch-case-{label}"
                out.mkdir()
                raw = "".join(json.dumps(e) + "\n" for e in entries) + '{"broken'
                events = out / "events.jsonl"
                events.write_text(raw)
                self.assertEqual(claude.turn_usage(out), expected)
                events.unlink()
                (out / "events.jsonl.gz").write_bytes(gzip.compress(raw.encode()))
                self.assertEqual(claude.turn_usage(out), expected)
        # An interrupted archive needs both worker receipts.
        killed = self.home / "arch-killed"
        killed.mkdir()
        (killed / "events.jsonl.gz").write_bytes(gzip.compress((
            json.dumps(init) + "\n" + json.dumps({"type": "assistant", "message": {
                "id": "m1", "model": "anvil", "usage": {"input_tokens": 5}}}) + "\n").encode()))
        self.assertIsNone(claude.turn_usage(killed))
        marker, report = killed / "harness", killed / box.PROCESSES
        report.write_text("{}")
        self.assertIsNone(claude.turn_usage(killed))
        marker.write_text("codex")
        self.assertIsNone(claude.turn_usage(killed))
        marker.write_text("claude")
        report.unlink()
        self.assertIsNone(claude.turn_usage(killed))
        report.touch()
        self.assertIsNone(claude.turn_usage(killed))
        report.unlink()
        report.symlink_to(marker)
        self.assertIsNone(claude.turn_usage(killed))
        # Archived byte framing and JSON decoding match plain `last_entry` on raw byte edge cases.
        good_line = (json.dumps(valid) + "\n").encode()
        raw_cases = (
            ("deep-incomplete-tool", good_line + b'{"type":"tool","arguments":' + b"[" * 10000,
             ("s1", (7, 0, 0, 2), {"anvil": (7, 0, 0, 2)})),
            ("invalid-utf8", good_line + b'{"type":"result","result":"\xff","usage":{"input_tokens":90}}\n',
             ("s1", (7, 0, 0, 2), {"anvil": (7, 0, 0, 2)})),
            ("cr-whitespace", good_line.replace(b', "usage"', b',\r"usage"'),
             ("s1", (7, 0, 0, 2), {"anvil": (7, 0, 0, 2)})),
            ("bom-init", good_line + b'\xef\xbb\xbf' + (json.dumps(init) + "\n").encode(), None),
            ("utf16-result", (json.dumps(valid) + "\r\n").encode("utf-16"),
             ("s1", (7, 0, 0, 2), {"anvil": (7, 0, 0, 2)})),
            ("utf32-init", good_line + (json.dumps(init) + "\r\n").encode("utf-32"), None),
        )
        for label, payload, expected in raw_cases:
            with self.subTest(raw_case=label):
                out = self.home / f"arch-raw-{label}"
                out.mkdir()
                events = out / "events.jsonl"
                events.write_bytes(b'{"type":"system","pad":"' + b"x" * 16000 + b'"}\n' + payload)
                self.assertEqual(claude.turn_usage(out), expected)
                self.assertTrue(retention.compress(events, retention.fingerprint(events)))
                self.assertFalse(events.exists())
                self.assertEqual(claude.turn_usage(out), expected)
                if expected is None:
                    self.assertIsNone(history.event_tokens(events))
        # Plain stream is strictly preferred and keeps its fast path without closed_stream.
        pref = self.home / "arch-pref"
        pref.mkdir()
        events, archive = pref / "events.jsonl", pref / "events.jsonl.gz"
        archive.write_bytes(gzip.compress((json.dumps(valid) + "\n").encode()))
        plain = {"session_id": "s2", "type": "result", "usage": {"input_tokens": 3}}
        events.write_text(json.dumps(plain) + "\n")
        with patch.object(closed_stream, "open_text", side_effect=AssertionError("used archive")):
            self.assertEqual(claude.turn_usage(pref), ("s2", False, {None: (3, 0, 0, 0)}))
        events.write_text("")
        self.assertIsNone(claude.turn_usage(pref))
        if os.geteuid() != 0:
            events.chmod(0)
            try:
                self.assertIsNone(claude.turn_usage(pref))
            finally:
                events.chmod(0o600)
        events.unlink()
        events.symlink_to(pref / "missing")
        self.assertIsNone(claude.turn_usage(pref))
        events.unlink()
        events.mkdir()
        self.assertIsNone(claude.turn_usage(pref))
        events.rmdir()
        self.assertEqual(claude.turn_usage(pref), ("s1", (7, 0, 0, 2), {"anvil": (7, 0, 0, 2)}))

    def test_claude_archived_turn_usage_rejects_damaged_and_unsafe_archives(self):
        # Put a valid result before multiple buffer chunks so late damage must discard it.
        valid = {"session_id": "s1", "type": "result", "usage": {"input_tokens": 12, "output_tokens": 3},
                 "modelUsage": {"anvil": {"inputTokens": 12, "outputTokens": 3}}}
        body = ((json.dumps(valid) + "\n").encode()
                + (json.dumps({"type": "system", "pad": "x" * 200}) + "\n").encode() * 200)
        packed = gzip.compress(body, mtime=0)
        damaged = (
            ("trunc-mid", packed[:len(packed) // 2]),
            ("trunc-1", packed[:-1]),
            ("bad-crc", packed[:-8] + bytes([packed[-8] ^ 0xff]) + packed[-7:]),
            ("bad-isize", packed[:-1] + bytes([packed[-1] ^ 0xff])),
            ("trailing-junk", packed + b"junk"),
        )
        for label, data in damaged:
            with self.subTest(damaged=label):
                out = self.home / f"claude-bad-{label}"
                out.mkdir()
                (out / "harness").write_text("claude")
                (out / "events.jsonl.gz").write_bytes(data)
                self.assertIsNone(claude.turn_usage(out))
                run_id = f"bad-{label}"
                history.start_run(run_id)
                history.add_turn_tokens(run_id, "executor", [out], harness="claude")
                self.assertIsNone(history.get(run_id)["executor_tokens"])
                self.assertEqual(self.kept(str(out.resolve())), {})
                self.assertEqual([p.name for p in sorted(out.iterdir())],
                                 ["events.jsonl.gz", "harness"])
        outside = self.home / "outside-claude.gz"
        outside.write_bytes(packed)
        for label, setup in (
                ("symlink", lambda d: (d / "events.jsonl.gz").symlink_to(outside)),
                ("hardlink", lambda d: os.link(outside, d / "events.jsonl.gz"))):
            with self.subTest(unsafe=label):
                out = self.home / f"claude-unsafe-{label}"
                out.mkdir()
                setup(out)
                self.assertIsNone(claude.turn_usage(out))
        target = self.home / "real-turn"
        target.mkdir()
        (target / "events.jsonl.gz").write_bytes(packed)
        linked = self.home / "linked-turn"
        linked.symlink_to(target, target_is_directory=True)
        self.assertIsNone(claude.turn_usage(linked))

    def test_new_findings_table_omits_dropped_observations(self):
        dropped = {"base_comparison", "citation_status",
                   "same_failure_excerpt", "same_submission_excerpt"}
        history.start_run("r1")
        records = [
            {"kind": "finding", "path": "api.py", "line": 2, "requirement": "Keep mode.",
             "cited": "present", "inside_fix": 1,
             "evidence": {"run": "cmd-break", "returncode": 2, "output": "boom\n",
                          "base": {"sha": "base123", "returncode": 0, "output": "ok\n"}}},
            {"kind": "follow-up", "path": "api.py", "line": 1, "before": "base123",
             "inside_fix": 0,
             "evidence": {"run": "cmd-old", "commit": "base123", "returncode": 3, "output": ""}},
            {"kind": "note", "handed": "finding", "path": "api.py", "line": 4,
             "outside": "the fix delta", "evidence": {"quote": "x = 1"}},
            {"kind": "finding", "path": "api.py", "line": 2, "replayed": "still failing",
             "evidence": {"run": "cmd-replay", "returncode": 1, "output": "err\n"}},
            {"kind": "dispute", "path": "api.py", "line": 2, "outcome": "conceded",
             "conceded": "agreed", "evidence": {"run": "true", "returncode": 0, "output": ""}},
            {"kind": "concede", "path": "api.py", "line": 2, "why": "agreed"},
            {"kind": "done"},
        ]
        history.record_review("r1", "rev-1", harness="codex", model="crux", effort="medium",
                              blocking=2, followup=1, note=1, round=2, verdict="FAIL",
                              records=records)
        with closing(sqlite3.connect(history.path())) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(findings)")}
        self.assertTrue(dropped.isdisjoint(columns))
        self.assertEqual(
            [(row["handed"], row["kind"], row["proof"], row["commit_exit"], row["base_exit"],
              row["replayed"], row["reason"], row["outcome"], row["inside_fix"])
             for row in history.run_findings("r1")],
            [
                ("finding", "finding", "cmd-break", 2, 0, None, None, None, 1),
                ("follow-up", "follow-up", "cmd-old", None, 3, None, None, None, 0),
                ("finding", "note", "x = 1", None, None, None, "the fix delta", None, None),
                ("finding", "finding", "cmd-replay", 1, None, "still failing", None, None, None),
                ("dispute", "dispute", "true", 0, None, None, "agreed", "conceded", None),
            ])

    def test_earlier_db_with_dropped_finding_columns_keeps_them_and_leaves_new_rows_empty(self):
        dropped = (("base_comparison", "TEXT"), ("citation_status", "TEXT"),
                   ("same_failure_excerpt", "INTEGER"), ("same_submission_excerpt", "INTEGER"))
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute(history.REVIEWS_SCHEMA)
            db.execute(history.FINDINGS_SCHEMA)
            for name, kind in (("inside_fix", "INTEGER"), *dropped):
                db.execute(f"ALTER TABLE findings ADD COLUMN {name} {kind}")
            db.execute("INSERT INTO runs (run_id) VALUES ('r1')")
            db.execute("INSERT INTO reviews (run_id, review_id) VALUES ('r1', 'old')")
            db.execute("INSERT INTO findings (run_id, review_id, round, path, line, handed, kind, "
                       "proof, commit_exit, base_exit, inside_fix, base_comparison, "
                       "citation_status, same_failure_excerpt, same_submission_excerpt, at) "
                       "VALUES ('r1', 'old', 1, 'api.py', 1, 'finding', 'finding', 'old-cmd', "
                       "2, 2, 0, 'both_failed_same_exit', 'present', 1, 0, 1)")
        before = history.path().read_bytes()
        self.assertEqual(
            [(row["proof"], row["base_comparison"], row["citation_status"],
              row["same_failure_excerpt"], row["same_submission_excerpt"])
             for row in history.run_findings("r1")],
            [("old-cmd", "both_failed_same_exit", "present", 1, 0)])
        self.assertEqual(history.review_ends(), {("r1", "old"): (1, 1)})
        self.assertEqual(history.path().read_bytes(), before)

        history.record_review(
            "r1", "new", harness="codex", model="crux", effort="medium",
            blocking=1, followup=0, note=0, round=2, verdict="FAIL",
            records=[{"kind": "finding", "path": "api.py", "line": 2, "requirement": "Keep mode.",
                      "cited": "present", "inside_fix": 1,
                      "evidence": {"run": "new-cmd", "returncode": 2, "output": "boom\n",
                                   "base": {"sha": "base123", "returncode": 2, "output": "boom\n"}}}])
        with closing(sqlite3.connect(history.path())) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(findings)")}
        self.assertTrue({name for name, _ in dropped} <= columns)
        self.assertEqual(
            [(row["review_id"], row["proof"], row["commit_exit"], row["base_exit"],
              row["inside_fix"], row["base_comparison"], row["citation_status"],
              row["same_failure_excerpt"], row["same_submission_excerpt"])
             for row in history.run_findings("r1")],
            [
                ("old", "old-cmd", 2, 2, 0, "both_failed_same_exit", "present", 1, 0),
                ("new", "new-cmd", 2, 2, 1, None, None, None, None),
            ])


if __name__ == "__main__":
    unittest.main()
