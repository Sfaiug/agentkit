"""History, and the small integrations that consume it."""

import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, history, run, status, transitions, turns, usage  # noqa: E402
from agentkit import gitcall, hand_in, prompts, record, roundloop, seat_tokens, staffing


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

    def test_step_seconds_are_summed(self):
        history.start_run("r1", started_at=10)
        history.add_seconds("r1", "executor", 2)
        history.add_seconds("r1", "executor", 3)
        self.assertEqual(self.row()[9], 5)

    def test_write_failure_does_not_raise(self):
        with patch.object(history, "_connect", side_effect=OSError("read only")):
            history.start_run("r1", log=lambda _: None)
            history.update_run("r1", verdict="FAIL", log=lambda _: None)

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
                self.assertTrue(history.check_passed("r1", "chosen", tree))
                self.assertEqual(history.test_audit("acme")[0]["tests/test_acme.py"]["catches"], 1)

    def test_ended_runs_check_only_the_window_for_suite_runs(self):
        with closing(history._connect()) as db, db:
            db.executemany("INSERT INTO runs (run_id, repo, finished_at) VALUES (?, 'acme', ?)",
                           (("old", 9), ("now", 10), ("later", 21), ("going", None)))
        with patch.object(record, "saved", return_value=None) as saved:
            rows = history.ended_runs(10, 20)
        self.assertEqual([row["run_id"] for row in rows], ["now"])
        self.assertEqual([Path(call.args[0]).name for call in saved.call_args_list], ["now"])

    def test_slot_waits_check_only_the_window_for_suite_runs(self):
        with closing(history._connect()) as db, db:
            db.executemany("INSERT INTO runs (run_id, repo, session, started_at, finished_at) "
                           "VALUES (?, 'acme', 'seat', 0, ?)",
                           (("old", 9), ("now", 10), ("later", 21), ("going", None)))
        with patch.object(record, "saved", return_value=None) as saved:
            self.assertEqual(history.slot_waits(10, 20), [("seat", 0, 10, 0)])
        self.assertEqual([Path(call.args[0]).name for call in saved.call_args_list], ["now"])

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
        history.start_run("smoke", repo="/x/agentkit-smoke", started_at=1)
        history.start_run("tmp", started_at=1)
        history.start_run("tmp", repo="/home/u/.agentkit/tmp/smoke-1/repo-retry", started_at=1)
        run.history_start({"run_id": "sink", "repo": "/tmp/project", "notify_sink": "dry-run"})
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
        self.assertEqual(json.loads(out.getvalue())[0]["final_state"], "pass")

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

    def test_an_earlier_turn_counted_late_trims_only_its_models_counts_from_the_later_turn(self):
        def turn(name, began, models):
            out = self.home / "runs" / "fix-api" / "round-1" / name
            out.mkdir(parents=True)
            (out / "harness").write_text("claude")
            (out / "account").write_text(config.DEFAULT_ACCOUNT)
            os.utime(out / "harness", (began, began))
            (out / "events.jsonl").write_text(json.dumps({
                "type": "result", "subtype": "success", "session_id": "session-acme",
                "usage": {"input_tokens": sum(models.values())},
                "modelUsage": {m: {"inputTokens": n} for m, n in models.items()}}))
            os.utime(out / "events.jsonl", (began + 10, began + 10))
            history.add_turn_tokens("fix-api", "executor", [out], harness="claude")
            return str(out.resolve())

        history.start_run("fix-api")
        later = turn("executor-2", 200, {"anvil-1": 2_000_000, "easel-2": 3_000_000})
        earlier = turn("executor-1", 100, {"anvil-1": 1_000_000})
        self.assertEqual(self.kept(earlier), {"anvil-1": 1_000_000})
        self.assertEqual(self.kept(later), {"anvil-1": 1_000_000, "easel-2": 3_000_000})

    def test_review_proof_and_citation_observations(self):
        # Legacy database from before `base_comparison` and `citation_status` existed.
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute(history.REVIEWS_SCHEMA)
            db.execute(history.FINDINGS_SCHEMA)
            db.execute("INSERT INTO runs (run_id) VALUES ('r1')")
            db.execute("INSERT INTO reviews (run_id, review_id) VALUES ('r1', 'legacy')")
            db.execute("INSERT INTO findings (run_id, review_id, round, path, line, handed, kind, "
                       "proof, commit_exit, base_exit, at) VALUES "
                       "('r1', 'legacy', 1, 'api.py', 1, 'finding', 'finding', 'old-cmd', 1, 0, 1)")
            columns = {row[1] for row in db.execute("PRAGMA table_info(findings)")}
        self.assertNotIn("base_comparison", columns)
        self.assertNotIn("citation_status", columns)
        before = history.path().read_bytes()
        self.assertEqual([(row["proof"], row["base_comparison"], row["citation_status"])
                          for row in history.run_findings("r1")], [("old-cmd", None, None)])
        self.assertEqual(history.path().read_bytes(), before)

        wt = self.home / "repo"
        wt.mkdir()
        gitcall.git(wt, "init", "-qb", "main")
        gitcall.git(wt, "config", "user.name", "Fixture")
        gitcall.git(wt, "config", "user.email", "fixture@example.invalid")
        (wt / "api.py").write_text("unchanged = 1\nchanged = 'base'\n")
        gitcall.git(wt, "add", ".")
        gitcall.git(wt, "commit", "-qm", "base")
        base = gitcall.git(wt, "rev-parse", "HEAD")
        (wt / "api.py").write_text("unchanged = 1\nchanged = 'branch'\n")
        gitcall.git(wt, "add", ".")
        gitcall.git(wt, "commit", "-qm", "branch")
        head = gitcall.git(wt, "rev-parse", "HEAD")

        asked = "Keep the mode as base has it."
        missing_cite = "Not in the task."
        unusable_cite = "Unverified line."
        run_dir = self.home / "runs" / "r1"
        (run_dir / "round-2").mkdir(parents=True)
        (run_dir / "task.md").write_text(
            f"---\nrounds: 2\n---\n# Fix API\n\n## Goal\n{asked}\n\n## Done when\n```bash\ntrue\n```\n")
        lp = run.Loop({}, run_dir, {"run_id": "r1", "base": "main", "base_sha": base, "rounds": 2,
                                    "executor": "opus", "reviewer": "astra", "round_summaries": []},
                      {}, lambda _: None, wt, "", [], "")
        lp.rnd = 2

        outcomes = {
            ("cmd-clean", head): (2, False), ("cmd-clean", base): (0, False),
            ("cmd-same", head): (3, False), ("cmd-same", base): (3, False),
            ("cmd-diff", head): (4, False), ("cmd-diff", base): (1, False),
            ("cmd-killed-base", head): (5, False), ("cmd-killed-base", base): (0, True),
            ("cmd-unusable-base", head): (6, False), ("cmd-unusable-base", base): (127, False),
            ("cmd-note-same", head): (8, False), ("cmd-note-same", base): (8, False),
            ("cmd-preexisting", base): (2, False),
            ("cmd-promoted", head): (2, False), ("cmd-promoted", base): (0, False),
        }

        def fake_proof(_lp, command, _log, revision=None, _tests_from=None, **_kw):
            code, killed = outcomes[(command, revision)]
            return {"returncode": code, "output": "", "killed": killed}

        def rec(kind, line, cmd=None, rc=None, *, quote=None, req=None, before_proof=None):
            ev = {"quote": quote} if quote is not None else {"run": cmd, "returncode": rc, "output": ""}
            row = {"kind": kind, "path": "api.py", "line": line, "what": "w", "why": "y", "evidence": ev}
            if req is not None:
                row["requirement"] = req
            if before_proof is not None:
                row["before"] = before_proof
            return row

        submitted_rows = [
            rec("finding", 2, "cmd-clean", 2, req=asked),
            rec("finding", 1, "cmd-same", 3, req=missing_cite),
            rec("finding", 2, "cmd-diff", 4),
            rec("finding", 1, "cmd-killed-base", 5, req=asked),
            rec("finding", 2, "cmd-unusable-base", 6, req=unusable_cite),
            rec("finding", 2, "cmd-note-same", 7),
            rec("finding", 2, quote="changed = 'branch'"),
            rec("follow-up", 1, "cmd-preexisting", 2, before_proof="unchanged = 1"),
            rec("follow-up", 2, "cmd-promoted", 2),
            {"kind": "done"},
        ]
        replayed = [
            (rec("finding", 2, "cmd-replay-fail", 2, req=asked),
             {"run": "cmd-replay-fail", "commit": head, "returncode": 2, "output": "", "killed": False}, True),
            (rec("finding", 2, "cmd-replay-fixed", 2, req=asked),
             {"run": "cmd-replay-fixed", "commit": head, "returncode": 0, "output": "", "killed": False}, False),
        ]
        with patch.object(prompts, "proof_on", side_effect=fake_proof):
            weighed = prompts.weigh_review(lp, hand_in.Review(submitted_rows), head, replayed=replayed)
            uncited = prompts.weigh_review(
                lp, hand_in.Review([{k: v for k, v in r.items() if k != "requirement"}
                                    for r in submitted_rows]),
                head, replayed=[(
                    {k: v for k, v in r.items() if k != "requirement"}, now, failing)
                    for r, now, failing in replayed])

        own = hand_in.Review([r for r in weighed.records if not r.get("replayed")])
        uncited_own = hand_in.Review([r for r in uncited.records if not r.get("replayed")])
        self.assertEqual(weighed.verdict, "FAIL")
        self.assertEqual((len(own.findings), len(own.preexisting), len(own.notes)), (4, 2, 3))
        self.assertEqual(weighed.verdict, uncited.verdict)
        self.assertEqual((len(own.findings), len(own.preexisting), len(own.notes)),
                         (len(uncited_own.findings), len(uncited_own.preexisting), len(uncited_own.notes)))
        self.assertEqual([(r.get("handed", r["kind"]), r["kind"]) for r in weighed.records],
                         [(r.get("handed", r["kind"]), r["kind"]) for r in uncited.records])

        dispute = {"kind": "dispute", "path": "api.py", "line": 2, "what": "w", "why": "y",
                   "evidence": {"run": "true", "commit": head, "returncode": 0, "output": ""},
                   "outcome": "conceded", "conceded": "agreed"}
        review = {"harness": "codex", "model": "crux", "effort": "medium"}
        history.record_review("r1", "rev-2", **review, blocking=len(own.findings),
                              followup=len(own.preexisting), note=len(own.notes), round=2,
                              verdict=weighed.verdict, records=[*weighed.records, dispute])
        # Repeated receipt keeps the original counts, verdict, and finding rows.
        history.record_review("r1", "rev-2", **review, blocking=99, followup=99, note=99,
                              round=2, verdict="PASS", records=[dispute])
        # Interrupted, incomplete, killed, and unusable comparisons stay unknown independently.
        edge_rows = [
            {"kind": "finding", "path": "api.py", "line": 2, "requirement": asked, "cited": "present",
             "evidence": {"run": "cand-killed", "returncode": 1, "killed": True,
                          "base": {"sha": base, "returncode": 0, "killed": False}}},
            {"kind": "finding", "path": "api.py", "line": 2,
             "evidence": {"run": "cand-pass", "returncode": 0, "killed": False,
                          "base": {"sha": base, "returncode": 0, "killed": False}}},
            {"kind": "finding", "path": "api.py", "line": 2,
             "evidence": {"run": "cand-126", "returncode": 126, "killed": False,
                          "base": {"sha": base, "returncode": 0, "killed": False}}},
            {"kind": "finding", "path": "api.py", "line": 2, "requirement": asked, "cited": "present",
             "evidence": {"run": "no-base", "returncode": 1, "killed": False}},
            {"kind": "finding", "path": "api.py", "line": 2, "requirement": asked,
             "cited": "ak could not read the task",
             "evidence": {"run": "base-incomplete", "returncode": 1, "killed": False,
                          "base": {"sha": base}}},
            {"kind": "finding", "path": "api.py", "line": 2,
             "evidence": {"run": "base-126", "returncode": 2, "killed": False,
                          "base": {"sha": base, "returncode": 126, "killed": False}}},
            {"kind": "finding", "path": "api.py", "line": 2,
             "evidence": {"run": "base-signal", "returncode": 2, "killed": False,
                          "base": {"sha": base, "returncode": -15, "killed": False}}},
            {"kind": "finding", "path": "api.py", "line": 2,
             "evidence": {"run": "base-killed-fail", "returncode": 2, "killed": False,
                          "base": {"sha": base, "returncode": 2, "killed": True}}},
        ]
        history.record_review("r1", "rev-3", **review, blocking=0, followup=0, note=len(edge_rows),
                              round=3, verdict="PASS", records=edge_rows)
        # Observations survive run cleanup without storing task text.
        shutil.rmtree(run_dir)

        saved_reviews = {row["review_id"]: row for row in history.reviews()["r1"]}
        self.assertEqual((saved_reviews["rev-2"]["blocking"], saved_reviews["rev-2"]["followup"],
                          saved_reviews["rev-2"]["note"], saved_reviews["rev-2"]["verdict"]),
                         (4, 2, 3, "FAIL"))
        rows = history.run_findings("r1")
        self.assertEqual(
            [(row["review_id"], row["handed"], row["kind"], row["proof"],
              row["base_comparison"], row["citation_status"]) for row in rows],
            [
                ("legacy", "finding", "finding", "old-cmd", None, None),
                ("rev-2", "finding", "finding", "cmd-clean", "base_exit_0", "present"),
                ("rev-2", "finding", "follow-up", "cmd-same", "both_failed_same_exit", "unverified"),
                ("rev-2", "finding", "finding", "cmd-diff", "both_failed_different_exit", "absent"),
                ("rev-2", "finding", "note", "cmd-killed-base", None, "present"),
                ("rev-2", "finding", "finding", "cmd-unusable-base", None, "unverified"),
                ("rev-2", "finding", "note", "cmd-note-same", "both_failed_same_exit", "absent"),
                ("rev-2", "finding", "note", "changed = 'branch'", None, "absent"),
                ("rev-2", "follow-up", "follow-up", "cmd-preexisting", None, None),
                ("rev-2", "follow-up", "finding", "cmd-promoted", None, None),
                ("rev-2", "finding", "finding", "cmd-replay-fail", None, None),
                ("rev-2", "finding", "note", "cmd-replay-fixed", None, None),
                ("rev-2", "dispute", "dispute", "true", None, None),
                ("rev-3", "finding", "finding", "cand-killed", None, "present"),
                ("rev-3", "finding", "finding", "cand-pass", None, "absent"),
                ("rev-3", "finding", "finding", "cand-126", None, "absent"),
                ("rev-3", "finding", "finding", "no-base", None, "present"),
                ("rev-3", "finding", "finding", "base-incomplete", None, "unverified"),
                ("rev-3", "finding", "finding", "base-126", None, "absent"),
                ("rev-3", "finding", "finding", "base-signal", None, "absent"),
                ("rev-3", "finding", "finding", "base-killed-fail", None, "absent"),
            ])
        stored_text = " ".join(str(value) for row in rows for value in row.values() if value is not None)
        for text in (asked, missing_cite, unusable_cite):
            self.assertNotIn(text, stored_text)

    def test_failing_excerpts(self):
        # Pre-column database from after `base_comparison` and `citation_status`, before `same_failure_excerpt`.
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute(history.REVIEWS_SCHEMA)
            db.execute(history.FINDINGS_SCHEMA)
            for name, kind in (("inside_fix", "INTEGER"), ("base_comparison", "TEXT"),
                               ("citation_status", "TEXT")):
                db.execute(f"ALTER TABLE findings ADD COLUMN {name} {kind}")
            db.execute("INSERT INTO runs (run_id) VALUES ('r1')")
            db.execute("INSERT INTO reviews (run_id, review_id) VALUES ('r1', 'pre')")
            db.execute("INSERT INTO findings (run_id, review_id, round, path, line, handed, kind, "
                       "proof, commit_exit, base_exit, base_comparison, citation_status, at) VALUES "
                       "('r1', 'pre', 1, 'api.py', 1, 'finding', 'finding', 'old-both', 2, 2, "
                       "'both_failed_same_exit', 'present', 1)")
            columns = {row[1] for row in db.execute("PRAGMA table_info(findings)")}
        self.assertNotIn("same_failure_excerpt", columns)
        before = history.path().read_bytes()
        self.assertEqual(
            [(row["proof"], row["base_comparison"], row["citation_status"], row["same_failure_excerpt"])
             for row in history.run_findings("r1")],
            [("old-both", "both_failed_same_exit", "present", None)])
        self.assertEqual(history.path().read_bytes(), before)

        omit = object()

        def rec(cmd, cand_rc, base_rc, cand_out, base_out, *, kind="finding", handed=None,
                cand_killed=False, base_killed=False, replayed=None, outcome=None):
            base = {"sha": "base123", "returncode": base_rc, "killed": base_killed}
            if base_out is not omit:
                base["output"] = base_out
            ev = {"run": cmd, "returncode": cand_rc, "killed": cand_killed, "base": base}
            if cand_out is not omit:
                ev["output"] = cand_out
            row = {"kind": kind, "path": "api.py", "line": 2, "evidence": ev}
            if handed is not None:
                row["handed"] = handed
            if replayed is not None:
                row["replayed"] = replayed
            if outcome is not None:
                row["outcome"] = outcome
            return row

        same, cand, base_text, crlf, lf = (
            "same-marker\n", "cand-marker\n", "base-marker\n", "line-marker\r\n", "line-marker\n")
        records = [
            rec("same-exact", 2, 2, same, same),
            rec("same-diff", 2, 2, cand, base_text),
            rec("same-crlf", 2, 2, crlf, lf),
            rec("diff-exit-same", 3, 1, same, same),
            rec("diff-exit-diff", 3, 1, cand, base_text),
            rec("diff-exit-blank", 3, 1, cand, " \t\n"),
            rec("down-followup", 2, 2, same, same, kind="follow-up", handed="finding"),
            rec("down-note", 3, 1, cand, base_text, kind="note", handed="finding"),
            rec("blank-cand", 2, 2, "", base_text),
            rec("blank-both", 2, 2, " \n\t", " \n\t"),
            rec("missing-cand", 2, 2, omit, base_text),
            rec("missing-base", 2, 2, cand, omit),
            rec("nontext-cand", 2, 2, b"same-marker\n", same),
            rec("nontext-base", 2, 2, same, 123),
            rec("base-pass", 2, 0, same, same),
            rec("base-killed", 2, 2, same, same, base_killed=True),
            rec("cand-killed", 2, 2, same, same, cand_killed=True),
            rec("base-127", 2, 127, same, same),
            {"kind": "note", "handed": "finding", "path": "api.py", "line": 2,
             "evidence": {"quote": "unchanged = 1"}},
            rec("replay-fail", 2, 2, same, same, replayed="still failing; it blocks until its proof passes"),
            rec("followup-handed", 2, 2, same, same, kind="follow-up"),
            rec("followup-promoted", 2, 2, same, same, kind="finding", handed="follow-up"),
            rec("dispute-row", 2, 2, same, same, kind="dispute", outcome="conceded"),
        ]
        review = {"harness": "codex", "model": "crux", "effort": "medium"}
        with patch.object(history, "_base_comparison", wraps=history._base_comparison) as checked:
            history.record_review("r1", "rev-2", **review, blocking=6, followup=2, note=2,
                                  round=2, verdict="FAIL", records=records)
        # Existing eligibility check runs once per newly submitted finding, never for controls.
        self.assertEqual(checked.call_count, 19)
        # Duplicate receipt keeps the original counts, verdict, and finding rows.
        history.record_review("r1", "rev-2", **review, blocking=99, followup=99, note=99,
                              round=2, verdict="PASS",
                              records=[rec("same-exact", 2, 2, cand, base_text)])

        saved = {row["review_id"]: row for row in history.reviews()["r1"]}
        self.assertEqual((saved["rev-2"]["blocking"], saved["rev-2"]["followup"],
                          saved["rev-2"]["note"], saved["rev-2"]["verdict"]), (6, 2, 2, "FAIL"))
        rows = history.run_findings("r1")
        self.assertEqual(
            [(row["review_id"], row["handed"], row["kind"], row["proof"],
              row["base_comparison"], row["same_failure_excerpt"]) for row in rows],
            [
                ("pre", "finding", "finding", "old-both", "both_failed_same_exit", None),
                ("rev-2", "finding", "finding", "same-exact", "both_failed_same_exit", 1),
                ("rev-2", "finding", "finding", "same-diff", "both_failed_same_exit", 0),
                ("rev-2", "finding", "finding", "same-crlf", "both_failed_same_exit", 0),
                ("rev-2", "finding", "finding", "diff-exit-same", "both_failed_different_exit", 1),
                ("rev-2", "finding", "finding", "diff-exit-diff", "both_failed_different_exit", 0),
                ("rev-2", "finding", "finding", "diff-exit-blank", "both_failed_different_exit", None),
                ("rev-2", "finding", "follow-up", "down-followup", "both_failed_same_exit", 1),
                ("rev-2", "finding", "note", "down-note", "both_failed_different_exit", 0),
                ("rev-2", "finding", "finding", "blank-cand", "both_failed_same_exit", None),
                ("rev-2", "finding", "finding", "blank-both", "both_failed_same_exit", None),
                ("rev-2", "finding", "finding", "missing-cand", "both_failed_same_exit", None),
                ("rev-2", "finding", "finding", "missing-base", "both_failed_same_exit", None),
                ("rev-2", "finding", "finding", "nontext-cand", "both_failed_same_exit", None),
                ("rev-2", "finding", "finding", "nontext-base", "both_failed_same_exit", None),
                ("rev-2", "finding", "finding", "base-pass", "base_exit_0", None),
                ("rev-2", "finding", "finding", "base-killed", None, None),
                ("rev-2", "finding", "finding", "cand-killed", None, None),
                ("rev-2", "finding", "finding", "base-127", None, None),
                ("rev-2", "finding", "note", "unchanged = 1", None, None),
                ("rev-2", "finding", "finding", "replay-fail", None, None),
                ("rev-2", "follow-up", "follow-up", "followup-handed", None, None),
                ("rev-2", "follow-up", "finding", "followup-promoted", None, None),
                ("rev-2", "dispute", "dispute", "dispute-row", None, None),
            ])
        for row in rows:
            if row["same_failure_excerpt"] is not None:
                self.assertIs(type(row["same_failure_excerpt"]), int)
        stored_text = " ".join(str(value) for row in rows for value in row.values() if value is not None)
        for marker in ("same-marker", "cand-marker", "base-marker", "line-marker"):
            self.assertNotIn(marker, stored_text)

    def test_submission_excerpt(self):
        # Pre-column database from after `same_failure_excerpt`, before `same_submission_excerpt`.
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute(history.REVIEWS_SCHEMA)
            db.execute(history.FINDINGS_SCHEMA)
            for name, kind in (("inside_fix", "INTEGER"), ("base_comparison", "TEXT"),
                               ("citation_status", "TEXT"), ("same_failure_excerpt", "INTEGER")):
                db.execute(f"ALTER TABLE findings ADD COLUMN {name} {kind}")
            db.execute("INSERT INTO runs (run_id) VALUES ('r1')")
            db.execute("INSERT INTO reviews (run_id, review_id) VALUES ('r1', 'pre')")
            db.execute("INSERT INTO findings (run_id, review_id, round, path, line, handed, kind, "
                       "proof, commit_exit, base_exit, base_comparison, same_failure_excerpt, at) "
                       "VALUES ('r1', 'pre', 1, 'api.py', 1, 'finding', 'finding', 'old-both', 2, 2, "
                       "'both_failed_same_exit', 1, 1)")
            columns = {row[1] for row in db.execute("PRAGMA table_info(findings)")}
        self.assertNotIn("same_submission_excerpt", columns)
        before = history.path().read_bytes()
        self.assertEqual(
            [(row["proof"], row["base_comparison"], row["same_failure_excerpt"],
              row["same_submission_excerpt"]) for row in history.run_findings("r1")],
            [("old-both", "both_failed_same_exit", 1, None)])
        self.assertEqual(history.path().read_bytes(), before)

        wt = self.home / "repo"
        wt.mkdir()
        gitcall.git(wt, "init", "-qb", "main")
        gitcall.git(wt, "config", "user.name", "Fixture")
        gitcall.git(wt, "config", "user.email", "fixture@example.invalid")
        revs = []
        for label, text in (("base", "unchanged = 1\nolder = 'base'\nchanged = 'base'\n"),
                            ("r1", "unchanged = 1\nolder = 'r1'\nchanged = 'base'\n"),
                            ("r2", "unchanged = 1\nolder = 'r1'\nchanged = 'r2'\n")):
            (wt / "api.py").write_text(text)
            gitcall.git(wt, "add", ".")
            gitcall.git(wt, "commit", "-qm", label)
            revs.append(gitcall.git(wt, "rev-parse", "HEAD"))
        base, prev, head = revs

        run_dir = self.home / "runs" / "r1"
        (run_dir / "round-2").mkdir(parents=True)
        lp = run.Loop({}, run_dir, {"run_id": "r1", "base": "main", "base_sha": base, "rounds": 2,
                                    "executor": "opus", "reviewer": "astra", "round_summaries": []},
                      {}, lambda _: None, wt, "", [], "")
        lp.rnd = 2
        omit = object()
        h_only, c_only, b_only, shared, ws_lf, ws_crlf, ws_pad = (
            "handed-only-marker\n", "cand-only-marker\n", "base-only-marker\n",
            "shared-marker\n", "ws-marker\n", "ws-marker\r\n", "  ws-marker \r\n")
        ok = (0, "ok\n", False)
        # (cmd, line, handed, cand, base, expected_kind, base_cmp, same_fail, same_sub)
        finding_cases = [
            ("base-pass-eq", 3, (2, shared, False), (2, shared, False), ok, "finding", "base_exit_0", None, 1),
            ("base-pass-ne", 3, (2, h_only, False), (2, c_only, False), ok, "finding", "base_exit_0", None, 0),
            ("agree-1-1", 3, (2, shared, False), (2, shared, False), (2, shared, False), "finding", "both_failed_same_exit", 1, 1),
            ("agree-0-0", 3, (2, h_only, False), (2, c_only, False), (2, b_only, False), "finding", "both_failed_same_exit", 0, 0),
            ("disagree-1-0", 3, (2, c_only, False), (2, c_only, False), (2, b_only, False), "finding", "both_failed_same_exit", 0, 1),
            ("disagree-0-1", 3, (2, h_only, False), (2, shared, False), (2, shared, False), "finding", "both_failed_same_exit", 1, 0),
            ("diff-base-exit", 3, (3, shared, False), (3, shared, False), (1, shared, False), "finding", "both_failed_different_exit", 1, 1),
            ("base-killed-eq", 3, (2, shared, False), (2, shared, False), (2, shared, True), "finding", None, None, 1),
            ("base-127-ne", 3, (2, h_only, False), (2, c_only, False), (127, shared, False), "finding", None, None, 0),
            ("ws-crlf", 3, (2, ws_crlf, False), (2, ws_lf, False), ok, "finding", "base_exit_0", None, 0),
            ("ws-trail", 3, (2, "ws-marker \n", False), (2, ws_lf, False), ok, "finding", "base_exit_0", None, 0),
            ("ws-same-pad", 3, (2, ws_pad, False), (2, ws_pad, False), ok, "finding", "base_exit_0", None, 1),
            ("down-followup", 1, (2, shared, False), (2, shared, False), (2, b_only, False), "follow-up", "both_failed_same_exit", 0, 1),
            ("down-outside", 2, (2, shared, False), (2, shared, False), ok, "note", "base_exit_0", None, 1),
            ("diff-cand-exit", 3, (2, shared, False), (3, shared, False), (3, shared, False), "note", "both_failed_same_exit", 1, None),
            ("cand-pass", 3, (2, shared, False), (0, shared, False), (0, shared, False), "note", None, None, None),
            ("cand-killed", 3, (2, shared, False), (2, shared, True), ok, "note", None, None, None),
            ("cand-127", 3, (2, shared, False), (127, shared, False), ok, "note", None, None, None),
            ("handed-killed", 3, (2, shared, True), (2, shared, False), ok, "finding", "base_exit_0", None, None),
            ("handed-127", 3, (127, shared, False), (127, shared, False), ok, "note", None, None, None),
            ("blank-handed", 3, (2, " \t\n", False), (2, shared, False), ok, "finding", "base_exit_0", None, None),
            ("blank-cand", 3, (2, shared, False), (2, " \t\n", False), ok, "finding", "base_exit_0", None, None),
            ("missing-handed", 3, (2, omit, False), (2, shared, False), ok, "finding", "base_exit_0", None, None),
            ("missing-cand", 3, (2, shared, False), (2, omit, False), ok, "finding", "base_exit_0", None, None),
            ("nontext-handed", 3, (2, b"shared-marker\n", False), (2, shared, False), ok, "finding", "base_exit_0", None, None),
            ("nontext-cand", 3, (2, shared, False), (2, 123, False), ok, "finding", "base_exit_0", None, None),
        ]
        outcomes = {
            ("down-outside", prev): (2, shared, False),
            ("followup-kept", base): (2, shared, False),
            ("followup-promoted", head): (2, shared, False), ("followup-promoted", base): ok,
            ("scratch-eq", None): (2, shared, False), ("scratch-ne", None): (2, c_only, False),
        }
        for cmd, _, _, cand, on_base, *_ in finding_cases:
            outcomes[(cmd, head)] = cand
            outcomes[(cmd, base)] = on_base
        proof_calls = []

        def fake_proof(_lp, command, _log, revision=None, _tests_from=None, **_kw):
            proof_calls.append((command, revision))
            code, out, killed = outcomes[(command, revision)]
            return {"returncode": code, "killed": killed, **({} if out is omit else {"output": out})}

        def rec(kind, line, cmd=None, sample=None, *, quote=None, before_proof=None, extra=None):
            if quote is not None:
                ev = {"quote": quote}
            else:
                rc, out, killed = sample
                ev = {"run": cmd, "returncode": rc, **({} if out is omit else {"output": out}),
                      **({"killed": True} if killed else {})}
            row = {"kind": kind, "path": "api.py", "line": line, "what": "w", "why": "y", "evidence": ev}
            if before_proof is not None:
                row["before"] = before_proof
            return {**row, **(extra or {})}

        submitted_rows = [
            {"kind": "concede", "path": "api.py", "line": 3, "why": "agreed"},
            *(rec("finding", line, cmd, handed,
                  extra={"same_submission_excerpt": 1} if cmd == "blank-cand" else None)
              for cmd, line, handed, *_ in finding_cases),
            rec("finding", 3, quote="changed = 'r2'"),
            rec("follow-up", 1, "followup-kept", (2, shared, False), before_proof="unchanged = 1"),
            rec("follow-up", 3, "followup-promoted", (2, shared, False)),
            {"kind": "done"},
        ]
        replayed = [
            (rec("finding", 3, "replay-fail", (2, shared, False), extra={"same_submission_excerpt": 1}),
             {"run": "replay-fail", "commit": head, "returncode": 2, "output": shared, "killed": False}, True),
            (rec("finding", 3, "replay-fixed", (2, shared, False), extra={"same_submission_excerpt": 1}),
             {"run": "replay-fixed", "commit": head, "returncode": 0, "output": "ok\n", "killed": False}, False),
        ]
        with patch.object(prompts, "proof_on", side_effect=fake_proof):
            weighed = prompts.weigh_review(lp, hand_in.Review(submitted_rows), head,
                                           since=prev, replayed=replayed)
        # Candidate+base per command finding, plus since for down-outside and follow-up checks only.
        self.assertEqual(len(proof_calls), len(finding_cases) * 2 + 1 + 1 + 2)
        self.assertTrue(all("same_submission_excerpt" not in row for row in weighed.records))
        # Direct `Review.history_records` also clears any carried value absent from `submission_excerpts`.
        stale = rec("finding", 3, "blank-cand", (2, shared, False), extra={"same_submission_excerpt": 1})
        self.assertIsNone(hand_in.Review([stale]).history_records[0]["same_submission_excerpt"])
        with patch.object(prompts, "proof_on", side_effect=fake_proof):
            same_verdict = prompts.weigh_review(
                lp, hand_in.Review([rec("finding", 3, "base-pass-ne", (2, c_only, False)), {"kind": "done"}]), head)
            diff_verdict = prompts.weigh_review(
                lp, hand_in.Review([rec("finding", 3, "base-pass-ne", (2, h_only, False)), {"kind": "done"}]), head)
        self.assertEqual((same_verdict.verdict, same_verdict.text()),
                         (diff_verdict.verdict, diff_verdict.text()))
        self.assertEqual(same_verdict.records, diff_verdict.records)
        self.assertNotIn(h_only.strip(), json.dumps(weighed.records, default=str))
        # The observation stays out of findings.json, run.json review_records, and fixer handoff.
        review_dir, fixer_dir = run_dir / "round-2" / "reviewer", run_dir / "round-3" / "fixer"
        fixer_dir.mkdir(parents=True)
        prompts.record_findings(lp, review_dir, diff_verdict)
        record.save_state(run_dir, lp.state)
        exported = review_dir / hand_in.FINDINGS_FILE
        fixer = hand_in.start(fixer_dir, wt, role="fixer", findings=exported)
        for saved in (json.loads(exported.read_text())[0],
                      record.read_state(run_dir)["review_records"][0],
                      hand_in.read(fixer, strict=True).handed_findings[0]):
            self.assertNotIn("same_submission_excerpt", saved)

        dispute = {"kind": "dispute", "path": "api.py", "line": 3, "what": "w", "why": "y",
                   "evidence": {"run": "dispute-cmd", "commit": head, "returncode": 0, "output": "ok\n"},
                   "outcome": "conceded", "conceded": "agreed", "same_submission_excerpt": 1}
        review = {"harness": "codex", "model": "crux", "effort": "medium"}
        own = hand_in.Review([row for row in weighed.records if not row.get("replayed")])
        history.record_review("r1", "rev-2", **review, blocking=len(own.findings),
                              followup=len(own.preexisting), note=len(own.notes), round=2,
                              verdict=weighed.verdict, records=[*weighed.history_records, dispute])
        history.record_review("r1", "rev-2", **review, blocking=99, followup=99, note=99,
                              round=2, verdict="PASS", records=[dispute])
        lp.scratch = True
        with patch.object(prompts, "proof_on", side_effect=fake_proof):
            scratch_weighed = prompts.weigh_review(lp, hand_in.Review([
                rec("finding", 3, "scratch-eq", (2, shared, False)),
                rec("finding", 3, "scratch-ne", (2, h_only, False)),
                {"kind": "done"},
            ]))
        history.record_review("r1", "rev-3", **review, blocking=2, followup=0, note=0, round=3,
                              verdict=scratch_weighed.verdict,
                              records=scratch_weighed.history_records)
        shutil.rmtree(run_dir)

        rows = history.run_findings("r1")
        expected = [
            ("pre", "finding", "finding", "old-both", "both_failed_same_exit", 1, None),
            *(("rev-2", "finding", kind, cmd, cmp_val, same_fail, same_sub)
              for cmd, _, _, _, _, kind, cmp_val, same_fail, same_sub in finding_cases),
            ("rev-2", "finding", "note", "changed = 'r2'", None, None, None),
            ("rev-2", "follow-up", "follow-up", "followup-kept", None, None, None),
            ("rev-2", "follow-up", "finding", "followup-promoted", None, None, None),
            ("rev-2", "finding", "finding", "replay-fail", None, None, None),
            ("rev-2", "finding", "note", "replay-fixed", None, None, None),
            ("rev-2", "dispute", "dispute", "dispute-cmd", None, None, None),
            ("rev-3", "finding", "finding", "scratch-eq", None, None, 1),
            ("rev-3", "finding", "finding", "scratch-ne", None, None, 0),
        ]
        self.assertEqual(
            [(row["review_id"], row["handed"], row["kind"], row["proof"], row["base_comparison"],
              row["same_failure_excerpt"], row["same_submission_excerpt"]) for row in rows],
            expected)
        for row in rows:
            for key in ("same_failure_excerpt", "same_submission_excerpt"):
                if row[key] is not None:
                    self.assertIs(type(row[key]), int)
        stored_text = " ".join(str(value) for row in rows for value in row.values() if value is not None)
        for marker in ("handed-only-marker", "cand-only-marker", "base-only-marker",
                       "shared-marker", "ws-marker"):
            self.assertNotIn(marker, stored_text)


if __name__ == "__main__":
    unittest.main()
