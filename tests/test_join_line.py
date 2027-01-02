"""Passed runs leave a durable line position and no worker; callers follow the record. Offline."""

from contextlib import closing, nullcontext, redirect_stdout
import copy
import fcntl
import io
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import (config, deliver, gate, gitcall, handback, history, job, land, menu, record,  # noqa: E402
                      roundloop, run, scoreboard, transitions, turns, watch)
from test_merge_step import make_loop, make_repos
from fixtures.sandbox import Sandbox


class JoinLine(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AGENTKIT_SESSION": "",
            "AGENTKIT_RUN_DIR": "", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1"}))
        _, self.owner, self.wt = make_repos(self.root)
        self.lp, self.directory, _ = make_loop(config.RUNS, self.wt)
        self.lp.state.update(run_id=self.directory.name, **record.process_owner())
        self.lp.write()
        (self.directory / "task.md").write_text(
            "# Fix API\n\n## Done when\n```bash\ntrue\n```\n")
        self.start = self.stack.enter_context(patch.object(land, "start_line", return_value=False))
        # Only gh is a fixture: the worker box finds its own git with the real lookup.
        which = deliver.shutil.which
        self.stack.enter_context(patch.object(deliver.shutil, "which", side_effect=lambda name, **kw: (
            "/fixture/gh" if name == "gh" else which(name, **kw))))
        self.rights = self.stack.enter_context(patch.object(
            run, "rights", return_value=("acme/widget", "WRITE")))
        self.stack.enter_context(patch.object(deliver, "rights", self.rights))
        self.stop = self.stack.enter_context(patch.object(run, "stop_run_tree"))
        self.stack.enter_context(patch.object(turns, "stop_run_tree", self.stop))
        self.stack.enter_context(patch.object(run.history, "Sampler"))
        self.stack.enter_context(patch.object(run.history, "sample_rss", return_value=None))

    def saved(self):
        return record.read_state(self.directory)

    def test_merge_joins_without_delivering(self):
        before = copy.deepcopy(self.lp.state)
        with patch.object(run, "push", side_effect=AssertionError("push")), patch.object(deliver, "push", side_effect=AssertionError("push")), \
                patch.object(deliver, "merge_lock", side_effect=AssertionError("delivery lock")):
            self.assertFalse(run.merge(self.lp))
        state = self.saved()
        self.assertEqual(state["state"], "waiting")
        self.assertEqual(state["waiting_on"]["line"], deliver.turn_path(self.lp, "origin/main").name)
        self.assertIsInstance(state["waiting_on"]["joined"], (int, float))
        self.assertEqual(state["review"], before["review"])
        self.assertEqual(state["round_summaries"], before["round_summaries"])
        self.assertEqual(state["verdict"], "PASS")
        self.assertIsNone(state["finished_at"])
        self.start.assert_called_once()

    def test_drive_releases_the_worker_without_an_ending(self):
        def work():
            run.merge(self.lp)
            return self.lp.state

        with patch.object(run, "run_slot", return_value=nullcontext()), \
                patch.object(run, "finish", side_effect=AssertionError("ending")):
            self.assertEqual(run.drive(self.cfg, self.directory, {}, self.lp.log, job=work), 0)
        state = self.saved()
        self.assertEqual(state["state"], "waiting")
        self.assertFalse(record.process_active(state))
        self.stop.assert_called_once()
        self.assertIsNone(state["pid"])
        self.assertEqual(state["verdict"], "PASS")

    def test_released_member_keeps_its_seat_working_and_its_fix_open(self):
        self.lp.state.update(launched_session="acme", started_at=1)
        self.lp.write()
        run.merge(self.lp)
        run.release_line(self.directory, self.lp.log)
        state = self.saved()
        self.assertFalse(record.process_active(state))
        self.assertEqual(transitions.tick_admission(state), "in line to land")
        self.assertEqual(menu.run_state_word(state), "waiting")
        self.assertEqual(handback.seat_tallies([state]), {"acme": (1, 0, 0)})
        self.assertTrue(handback.followup_open(state))
        found = watch.session_state(
            "acme", now=3 * 86400, session={"name": "acme", "attached": False},
            cfg=self.cfg, records=[(self.directory, state)], live={}, harness="claude",
            auth_out={}, gh_out={}, token_out={}, previous={})
        self.assertEqual(found["word"], "working")

        with record.record(self.directory) as current:
            current["state"] = "stopped"
        stopped = self.saved()
        self.assertEqual(menu.run_state_word(stopped), "done")
        self.assertFalse(handback.followup_open(stopped))

    def retry(self, pr=False):
        self.lp.state.update(state="pass", merge_failed=True, merge_note="push stopped")
        if pr:
            self.lp.state["pr"] = "https://github.com/acme/widget/pull/7"
        self.lp.write()
        (config.ENV / f"{self.wt.name}.env").write_text(
            "WIDGET_MODE=test\n" + "".join(f"{key}=other\n" for key in gitcall.REDIRECTS))
        before = {key: os.environ.get(key) for key in gitcall.REDIRECTS}

        def rights(lp):
            # Another job's submission can already be running raw Git during this lookup.
            self.assertEqual(os.environ["WIDGET_MODE"], "test")
            self.assertEqual({key: os.environ.get(key) for key in gitcall.REDIRECTS}, before)
            return self.rights.return_value

        self.rights.side_effect = rights
        info = {"headRefOid": self.lp.state["delivery_sha"], "baseRefName": "main", "state": "OPEN"}
        with patch.object(run, "pr_view", return_value=info), \
                patch.object(run, "finish", side_effect=AssertionError("ending")):
            self.assertEqual(run.cmd_merge([self.directory.name]), 0)
        self.rights.assert_called_once()
        self.assertEqual(self.saved()["state"], "waiting")
        self.assertIsNone(self.saved()["pid"])
        self.assertEqual(self.saved()["review"], self.lp.state["review"])

    def test_merge_retry_with_pr_joins(self):
        self.retry(pr=True)

    def test_merge_retry_without_pr_joins(self):
        self.retry()

    def _seed_finished_pass(self, run_id=None, **updates):
        run_id = run_id or self.directory.name
        history.start_run(
            run_id, repo="acme", started_at=9000, change="first",
            executor="opus", reviewer="astra", orchestrator="opus",
            orchestrator_effort="high", orchestrator_harness="claude",
            orchestrator_model="claude-opus")
        history.approved(run_id, 9050, "a" * 40)
        with history.check((self.directory, 1, "done-when", "a" * 40), "true", 9010) as chk:
            chk["exit"] = 0
        history.finish_run(
            run_id, final_state="pass", verdict="PASS", finished_at=9100,
            executor="opus", reviewer="astra",
            executor_effort="medium", executor_harness="claude", executor_model="claude-opus",
            reviewer_effort="high", reviewer_harness="codex", reviewer_model="gpt-5",
            landing_breaks=1, landing_flakes=0)
        with closing(history._connect()) as db:
            db.execute("UPDATE runs SET broke_after_merge='ci' WHERE run_id=?", (run_id,))
            if updates:
                cols = ", ".join(f"{key}=?" for key in updates)
                db.execute(f"UPDATE runs SET {cols} WHERE run_id=?", (*updates.values(), run_id))
            db.commit()

    def _history_row(self, run_id=None):
        with closing(history._connect()) as db:
            row = db.execute("SELECT * FROM runs WHERE run_id=?",
                             (run_id or self.directory.name,)).fetchone()
            if row is None:
                return None
            return dict(zip((col[0] for col in db.execute("SELECT * FROM runs LIMIT 0").description), row))

    def _assert_retry_reopens_history(self, pr):
        roles = dict(
            executor="opus", reviewer="astra",
            executor_effort="medium", executor_harness="claude", executor_model="claude-opus",
            reviewer_effort="high", reviewer_harness="codex", reviewer_model="gpt-5",
        )
        preserved = (
            "started_at", "first_approved_at", "first_approved_head",
            "landing_breaks", "landing_flakes", "broke_after_merge", "change",
            "orchestrator", "orchestrator_effort", "orchestrator_harness", "orchestrator_model",
            *roles,
        )
        self.lp.state.update(started_at=9000, notify_sink=None, **roles)
        self.lp.write()
        self._seed_finished_pass()
        before = self._history_row()
        self.assertEqual(before["total_seconds"], 100.0)

        self.retry(pr=pr)

        self.assertFalse(self.saved().get("finished_at"))
        after = self._history_row()
        self.assertEqual((after["final_state"], after["verdict"],
                          after["finished_at"], after["total_seconds"]),
                         ("running", None, None, None))
        self.assertIn(self.directory.name, history.running())
        for key in preserved:
            self.assertEqual(after[key], before[key], key)
        with closing(history._connect()) as db:
            checks = db.execute("SELECT kind, command, exit FROM checks WHERE run_id=?",
                                (self.directory.name,)).fetchall()
        self.assertEqual(checks, [("done-when", "true", 0)])

        # The parked retry stays open until its real ending updates the row.
        with record.record(self.directory) as state:
            state.update(state="pass", verdict="PASS", finished_at=15000, merged=True)
            state.pop("waiting_on", None)
        run.history_finish(self.saved())
        ended = self._history_row()
        self.assertEqual((ended["final_state"], ended["verdict"],
                          ended["finished_at"], ended["total_seconds"]),
                         ("pass", "PASS", 15000, 6000.0))
        self.assertEqual(ended["change"], "first")
        self.assertEqual(ended["first_approved_at"], 9050)

    def test_merge_retry_with_pr_reopens_history_and_preserves_evidence(self):
        self._assert_retry_reopens_history(pr=True)

    def test_merge_retry_without_pr_reopens_history_and_preserves_evidence(self):
        self._assert_retry_reopens_history(pr=False)

    def test_merge_retry_keeps_refusals_merged_work_and_notify_sink_untouched(self):
        self.lp.state.update(started_at=9000, state="pass", merge_failed=True,
                             pr="https://github.com/acme/widget/pull/7")
        self.lp.write()
        self._seed_finished_pass()
        before = self._history_row()

        # Refused retry (missing delivery_sha) leaves history untouched.
        with record.record(self.directory) as state:
            state["delivery_sha"] = None
        with self.assertRaises(config.Error):
            run.cmd_merge([self.directory.name])
        self.assertEqual(self._history_row(), before)

        # Already-merged record returns 0 and leaves history untouched.
        with record.record(self.directory) as state:
            state.update(delivery_sha=self.lp.state["delivery_sha"], merged=True)
        merged_before = self._history_row()
        self.assertEqual(run.cmd_merge([self.directory.name]), 0)
        self.assertEqual(self._history_row(), merged_before)

        # Already-merged or non-PASS history rows stay untouched by reopen_delivery.
        for label, extra in (
                ("merge_sha", {"merge_sha": "b" * 40}),
                ("merge_observed_at", {"merge_observed_at": 9090}),
                ("changed_lines", {"changed_lines": 12}),
                ("live_at", {"live_at": 9110}),
                ("stopped", {"final_state": "stopped", "verdict": "STOPPED"}),
                ("fail", {"final_state": "fail", "verdict": "FAIL"})):
            with self.subTest(row=label):
                rid = f"row-{label}"
                self._seed_finished_pass(rid, **extra)
                expected = self._history_row(rid)
                history.reopen_delivery(rid)
                self.assertEqual(self._history_row(rid), expected)

        # A test run using notify_sink leaves both an existing row's ending and a missing row untouched.
        with closing(history._connect()) as db:
            db.execute("DELETE FROM runs WHERE run_id=?", (self.directory.name,))
            db.commit()
        self._seed_finished_pass()
        self.lp.state.update(started_at=9000, merged=False, notify_sink="sink")
        record.save_state(self.directory, self.lp.state)
        self.lp.written = copy.deepcopy(self.lp.state)
        self.retry(pr=True)
        after_sink = self._history_row()
        self.assertEqual((after_sink["final_state"], after_sink["verdict"],
                          after_sink["finished_at"], after_sink["total_seconds"]),
                         ("pass", "PASS", 9100, 100.0))

        with closing(history._connect()) as db:
            db.execute("DELETE FROM runs WHERE run_id=?", (self.directory.name,))
            db.commit()
        self.rights.reset_mock()
        self.lp.state.update(started_at=9000, merged=False, notify_sink="sink")
        record.save_state(self.directory, self.lp.state)
        self.lp.written = copy.deepcopy(self.lp.state)
        self.retry(pr=True)
        self.assertIsNone(self._history_row())

    def test_merge_retry_handles_missing_unavailable_history_and_stopped_attempts(self):
        # Missing row does not block delivery and inserts no row.
        self.lp.state.update(started_at=9000, notify_sink=None)
        self.lp.write()
        self.retry(pr=True)
        self.assertIsNone(self._history_row())

        # Unavailable history does not interfere with ordinary delivery or later final update.
        self.rights.reset_mock()
        self._seed_finished_pass()
        self.lp.state.update(started_at=9000, merged=False, notify_sink=None)
        record.save_state(self.directory, self.lp.state)
        self.lp.written = copy.deepcopy(self.lp.state)
        with patch.object(history, "_connect", side_effect=OSError("unavailable")):
            self.retry(pr=True)
        with record.record(self.directory) as state:
            state.update(state="pass", verdict="PASS", finished_at=15000, merged=True)
            state.pop("waiting_on", None)
        run.history_finish(self.saved())
        self.assertEqual(self._history_row()["finished_at"], 15000)

        # A stop landing before the merge step aborts without reopening history.
        with closing(history._connect()) as db:
            db.execute("DELETE FROM runs WHERE run_id=?", (self.directory.name,))
            db.commit()
        self._seed_finished_pass()
        before = self._history_row()
        self.lp.state.update(started_at=9000, state="pass", merged=False, merge_failed=True,
                             pr="https://github.com/acme/widget/pull/7", notify_sink=None)
        record.save_state(self.directory, self.lp.state)
        real_step = roundloop.Loop.step

        def stopped_at_step(lp_self, name):
            with record.record(self.directory) as cur:
                cur.update(state="stopped", verdict="STOPPED")
            return real_step(lp_self, name)

        with patch.object(roundloop.Loop, "step", stopped_at_step), \
                self.assertRaises(record.StopRequested):
            run.cmd_merge([self.directory.name])
        run._RUN_CONTEXT.state = {}
        history.close_step(self.directory.name)
        self.assertEqual(self._history_row(), before)

        # A stopped delivery attempt (gh error) still records its final history update cleanly,
        # and history_agree recovers a reopened row whose run stopped without calling finish.
        self.lp.state.update(started_at=9000, state="pass", merged=False, merge_failed=True,
                             pr="https://github.com/acme/widget/pull/7", notify_sink=None)
        record._write_state(self.directory, copy.deepcopy(self.lp.state))
        with patch.object(run, "pr_view", side_effect=config.Error("gh down")):
            self.assertEqual(run.cmd_merge([self.directory.name]), 1)
        row = self._history_row()
        self.assertEqual((row["final_state"], row["verdict"], row["change"], row["first_approved_at"],
                          row["finished_at"], row["total_seconds"]),
                         ("pass", "PASS", "first", 9050, 10000.0, 1000.0))

        history.reopen_delivery(self.directory.name)
        self.assertEqual(self._history_row()["final_state"], "running")
        with record.record(self.directory) as cur:
            cur.update(state="stopped", verdict="STOPPED", finished_at=16000)
        transitions.history_agree()
        recovered = self._history_row()
        self.assertEqual((recovered["final_state"], recovered["verdict"], recovered["finished_at"]),
                         ("stopped", "STOPPED", 16000))

    def test_fork_target_waits_keep_their_recovery_timestamp_in_loop_and_merge_retry(self):
        self.rights.return_value = ("acme/widget", "READ")
        self.lp.state.update(state="pass", merge_failed=True, pr="https://github.com/acme/widget/pull/7",
                             launched_session="acme")
        self.lp.write()
        config.session_path("acme").write_text("{}")
        before = copy.deepcopy(self.saved())
        info = {"headRefOid": before["delivery_sha"], "baseRefName": "main", "state": "OPEN"}

        def park(lp, upstream, verify, deliver):
            return roundloop.park_waiting(lp, "the target changed since verification", upstream, "f" * 40)

        for attempt in ("loop", "merge"):
            with self.subTest(attempt=attempt):
                record.save_state(self.directory, copy.deepcopy(before))
                with patch.object(run, "land", side_effect=park), patch.object(deliver, "land", side_effect=park), patch.object(run, "pr_view", return_value=info), \
                        patch.object(run, "collect_usage", return_value={}), patch.object(run, "rounds"), patch.object(run, "join_session_project"), patch.object(handback, "join_session_project"), \
                        patch.object(run, "finish", return_value=1):
                    if attempt == "loop":
                        run.loop(self.cfg, self.directory, self.directory / "task.md",
                                 {"--exec": None, "--review": None}, self.lp.log,
                                 prior=record.read_state(self.directory))
                    else:
                        self.assertEqual(run.cmd_merge([self.directory.name]), 1)
                state = self.saved()
                self.assertEqual(state["waiting_on"]["ref"], "origin/main")
                self.assertTrue(transitions.tick_admission(state))
                self.assertEqual(menu.run_state_word(state), "waiting")
                with patch.object(transitions, "upstream_sha", return_value="a" * 40), \
                        patch.object(run, "spawn_bg") as spawn:
                    watch.resume_waiting(log=self.lp.log, run=self.directory)
                spawn.assert_called_once()

    def test_a_delivery_retrys_suite_wait_waits_for_its_ending(self):
        """The heavy-turn wait of a retried delivery is its new attempt's, not its last ending's."""
        clock, polls, real_sleep = [1070.0], [], time.sleep

        def sleep(seconds):
            if seconds != 600:
                return real_sleep(seconds)
            # the board never divides the new wait by the ended attempt's run time
            self.assertEqual(scoreboard.compute(clock[0])["waits"], [None, None])
            if polls:
                raise SystemExit("stopped waiting")
            polls.append(seconds)
            clock[0] += seconds

        for module, name, options in (
                (time, "time", {"side_effect": lambda: clock[0]}),
                (time, "monotonic", {"side_effect": lambda: clock[0]}),
                (time, "sleep", {"side_effect": sleep}),
                (config, "REPO", {"new": self.root / "agentkit"}),
                (config, "load", {"return_value": self.cfg}),
                (config, "max_gates", {"return_value": 1}),
                (gate, "GATE_POLL", {"new": 600}),
                (handback, "redress_seat", {}),
                (roundloop, "integrate", {"return_value": True})):
            self.stack.enter_context(patch.object(module, name, **options))
        self.stack.enter_context(patch.dict(os.environ, {"AK_MAX_RUNS": "1"}))
        self.rights.return_value = ("acme/widget", "READ")
        (self.directory / "task.md").write_text(
            "# Fix API\n\n## Done when\n```bash\ntrue  # once\n```\n")
        self.lp.state.update(state="pass", merge_failed=True, started_at=1000.0,
                             finished_at=1060.0, merge_note="push stopped")
        self.lp.write()
        history.start_run(self.directory.name, repo=self.wt, started_at=1000.0)
        history.finish_run(self.directory.name, final_state="pass", finished_at=1060.0)
        with gate.gate_lock(self.wt, 0).open("a") as holder, self.assertRaises(SystemExit):
            fcntl.flock(holder, fcntl.LOCK_EX)
            run.cmd_merge([self.directory.name])
        self.assertEqual(history.get(self.directory.name)["suite_wait_seconds"], 600.0)
        # the retry ends as cmd_merge does: its record first, its row after; the board reads
        # between them and after every commit the row takes
        with record.record(self.directory) as state:
            state.update(state="pass", finished_at=clock[0])
        boards, commit = [scoreboard.compute(clock[0])["waits"][0]], history._write

        def observed(fn, log=None):
            result = commit(fn, log)
            boards.append(scoreboard.compute(clock[0])["waits"][0])
            return result

        with patch.object(history, "_write", side_effect=observed):
            run.history_finish(record.read_state(self.directory))
        shares = [board and round(board["compute"], 9) for board in boards]
        self.assertEqual(shares[0], None)
        self.assertEqual(shares[-1], round(600 / 670, 9))
        self.assertLessEqual(set(shares), {None, round(600 / 670, 9)})

    def test_foreground_merge_retry_follows_a_fast_success_or_failure(self):
        self.lp.state.update(state="pass", merge_failed=True, pr="https://github.com/acme/widget/pull/7")
        self.lp.write()
        before = copy.deepcopy(self.saved())
        info = {"headRefOid": before["delivery_sha"], "baseRefName": "main", "state": "OPEN"}
        for word, expected in (("pass", 0), ("error", 2)):
            with self.subTest(state=word):
                record.save_state(self.directory, copy.deepcopy(before))
                log = self.directory / "log.txt"
                log.write_text("Earlier attempt already shown\n")

                def land_now(*_args):
                    current = self.saved()
                    if current.get("state") == "waiting" and current.get("pid") is None:
                        with record.record(self.directory) as state:
                            state.update(state=word, merged=word == "pass")
                            state.pop("waiting_on")
                        with log.open("a") as output:
                            output.write(f"Delivery ending: {word}\n")

                def view(_url, **_kw):
                    run.logger(self.directory)("Merge retry already shown")
                    return info

                with patch.object(sys, "argv", [str(REPO / "bin" / "ak"), "run", "merge",
                                               self.directory.name]), \
                        patch.object(run, "pr_view", side_effect=view), \
                        patch.object(land, "start_line", side_effect=land_now), \
                        redirect_stdout(io.StringIO()) as shown:
                    self.assertEqual(run.cmd_merge([self.directory.name]), expected)
                self.assertEqual(self.saved()["state"], word)
                self.assertIn(f"Delivery ending: {word}\n", shown.getvalue())
                self.assertNotIn("Earlier attempt already shown", shown.getvalue())
                self.assertEqual(shown.getvalue().count("Merge retry already shown"), 1)

    def test_resume_without_a_verdict_keeps_its_place_and_pass(self):
        run.merge(self.lp)
        wait = copy.deepcopy(self.saved()["waiting_on"])
        self.lp.state["state"] = "running"
        self.lp.write()
        self.assertFalse(run.merge(self.lp))
        self.assertEqual(self.saved()["waiting_on"], wait)
        self.assertEqual(self.saved()["verdict"], "PASS")

    def test_release_stops_old_children_before_a_new_owner_can_be_woken(self):
        run.merge(self.lp)
        events = []

        def stop(state, log):
            self.assertTrue(record.process_active(self.saved()))
            events.append("stop")

        def start(turn, *args):
            self.assertIsNone(self.saved()["pid"])
            events.append("start")

        with patch.object(run, "stop_run_tree", side_effect=stop), \
                patch.object(turns, "stop_run_tree", side_effect=stop), \
                patch.object(land, "start_line", side_effect=start):
            run.release_line(self.directory, self.lp.log)
        self.assertEqual(events, ["stop", "start"])

    def test_fork_delivers_without_joining(self):
        self.rights.return_value = ("acme/widget", "READ")
        with patch.object(deliver, "fork_and_pr", return_value=True) as fork:
            self.assertTrue(run.merge(self.lp))
        fork.assert_called_once_with(self.lp, "main", "acme/widget", "READ")
        self.assertNotIn("waiting_on", self.saved())
        self.start.assert_not_called()

    def test_neither_a_release_branch_nor_a_stale_ref_can_supply_the_defaults_health(self):
        self.rights.return_value = ("acme/widget", "READ")
        configured = self.lp.base_sha
        run.git(self.owner, "push", "origin", "main:release")
        (self.owner / "AGENTS.md").write_text("---\nusers: none\n---\n")
        run.git(self.owner, "commit", "-am", "remove health")
        run.git(self.owner, "push", "origin", "main")
        run.git(self.wt, "fetch", "origin")
        missing = run.git(self.wt, "rev-parse", "origin/main")
        run.git(self.wt, "replace", missing, configured)
        # A configured release branch cannot supply the default's missing contract.
        # A stale tracking ref cannot supply the verified target's missing contract either.
        for target, rules in (("release", missing), ("main", configured)):
            self.lp.target = target
            run.git(self.wt, "update-ref", config.RULES_REF, rules)
            with self.subTest(target=target), self.assertRaisesRegex(run.Blocked, "health:"), \
                    patch.object(deliver, "fork_and_pr", side_effect=AssertionError("fork")):
                run.merge(self.lp)

    def test_retrying_an_open_pr_cannot_skip_health_on_an_unchanged_head(self):
        self.rights.return_value = ("acme/widget", "READ")
        self.lp.state.update(state="pass", merge_failed=True, pr="https://github.com/acme/widget/pull/7")
        self.lp.write()
        info = {"headRefOid": self.lp.state["delivery_sha"], "baseRefName": "main", "state": "OPEN"}
        run.git(self.wt, "symbolic-ref", "--delete", config.RULES_REF)
        with patch.object(run, "pr_view", return_value=info), patch.object(run, "finish", return_value=1), \
                patch.object(run, "wait_checks", side_effect=AssertionError("delivery")):
            self.assertEqual(run.cmd_merge([self.directory.name]), 1)
        self.assertEqual(self.saved()["state"], "blocked")
        self.assertIn("health:", self.saved()["error"])

    def test_review_pr_joins_without_taking_the_delivery_lock(self):
        self.lp.state["own_orchestrator"] = "opus"
        with patch.object(gitcall, "gh", side_effect=AssertionError("delivery")), \
                patch.object(deliver, "merge_lock", side_effect=AssertionError("delivery lock")):
            self.assertFalse(run.merge_own_pr(self.lp, "https://github.com/acme/widget/pull/7"))
        self.assertEqual(self.saved()["waiting_on"]["line"], deliver.turn_path(self.lp, "origin/main").name)
        self.assertFalse(list(config.RUNS.glob("*.wait")))

    def test_job_and_foreground_follow_the_processless_line_to_its_ending(self):
        run.merge(self.lp)
        run.release_line(self.directory, self.lp.log)
        polls = []

        def tick():
            polls.append(self.saved()["state"])
            if len(polls) == 2:
                with record.record(self.directory) as state:
                    state.update(state="pass", merged=True)
                    state.pop("waiting_on")
                with (self.directory / "log.txt").open("a") as log:
                    log.write("PASS, merged -> result.md\n")

        with patch.object(job.time, "sleep", side_effect=lambda _: tick()):
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(run.follow_run(self.directory, self.cfg), 0)
        self.assertEqual(polls, ["waiting", "waiting"])
        self.assertIn("PASS, merged -> result.md", output.getvalue())

    def test_a_front_wait_receipt_does_not_move_the_terminal_back(self):
        log = self.directory / "log.txt"
        start = "Starting · acme\n"
        log.write_text(start)
        waiting = start + "waiting for the runs' CPU · 10 cores waiting, 0 running\n"
        receipt = "waited 0 min for a slot (cpu)\n"
        admitted = waiting + receipt + "Building · acme\n"
        roomy = dict(free_mb=50000, mem_total_mb=65536, cpus=8, load=1)
        busy = dict(roomy, building_cpu_waited=10, building_cpu_used=0)
        with record.record(self.directory) as state:
            state.update(state="queued", slot_waiting=True, queued_at=time.time())

        def await_run(directory, poll):
            def waiting_poll(*_args):
                with redirect_stdout(shown):
                    poll()
                self.assertEqual(shown.getvalue(), waiting)

            with log.open("a") as child, redirect_stdout(child), \
                    patch.dict(os.environ, {"AK_MAX_RUNS": "1"}), \
                    patch.object(gate.host, "host_readings", side_effect=[busy, roomy]), \
                    patch.object(gate, "_sleep_poll", side_effect=waiting_poll):
                gate.wait_for_slot(directory)
                print("Building · acme")
            poll()
            self.assertEqual(shown.getvalue(), admitted)
            # A second admission and the ending both land between the last poll and exit.
            gate._prepend_wait_receipt(log, receipt)
            with log.open("a") as child:
                child.write(receipt + "PASS, merged\n")
            return {"state": "pass", "merged": True}

        with patch.object(job, "job_await", side_effect=await_run), redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(run.follow_run(self.directory, self.cfg), 0)
        expected = admitted + receipt + "PASS, merged\n"
        self.assertEqual(shown.getvalue(), expected)
        self.assertEqual(log.read_text(), receipt * 2 + expected)

    def test_foreground_cli_starts_the_worker_then_follows_its_record(self):
        task = self.directory / "task.md"
        task.write_text(f"---\nrepo: {self.wt}\n---\n# Fix API\n\n## Done when\n```bash\ntrue\n```\n")

        def preflight(directory, _opts, log, **_kw):
            log("Preflight already shown")
            record.save_state(directory, {**self.saved(), "run_id": directory.name, "pid": None})

        def finish_now(directory, _args):
            with record.record(directory) as state:
                state.update(state="pass", merged=True)
            with (directory / "log.txt").open("a") as log:
                log.write("PASS, merged -> result.md\n")

        with patch.object(sys, "argv", [str(REPO / "bin" / "ak")]), \
                patch.object(run, "already_under_way", return_value=[]), \
                patch.object(run, "preflight", side_effect=preflight), \
                patch.object(run, "spawn_bg", side_effect=finish_now) as spawn, \
                patch.object(run, "place_here", side_effect=AssertionError("parent scope")), \
                redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(run.main([str(task)]), 0)
        spawn.assert_called_once()
        self.assertEqual(shown.getvalue().count("Preflight already shown"), 1)
        self.assertEqual(shown.getvalue().count("PASS, merged -> result.md"), 1)

    def test_foreground_resume_starts_a_worker_and_follows_the_saved_place(self):
        run.merge(self.lp)
        run.release_line(self.directory, self.lp.log)
        with record.record(self.directory) as state:
            state["waiting_on"]["land"] = state["review"]["tree_sha"]
        before = self.saved()
        offset = (self.directory / "log.txt").stat().st_size
        with patch.object(sys, "argv", [str(REPO / "bin" / "ak")]), \
                patch.object(run, "spawn_bg") as spawn, \
                patch.object(run, "follow_run", return_value=0) as follow, \
                patch.object(run, "place_here", side_effect=AssertionError("parent scope")):
            self.assertEqual(run.resume_run([self.directory.name]), 0)
        spawn.assert_called_once_with(self.directory, ["resume", self.directory.name],
                                      expected=before)
        follow.assert_called_once_with(self.directory, self.cfg, offset)
        self.assertEqual(self.saved()["waiting_on"], before["waiting_on"])

    def test_foreground_resume_follows_only_new_lines_even_when_delivery_finishes_at_launch(self):
        run.merge(self.lp)
        run.release_line(self.directory, self.lp.log)
        with record.record(self.directory) as state:
            state["waiting_on"]["land"] = state["review"]["tree_sha"]
        log = self.directory / "log.txt"
        receipt = "waited 0 min for a slot (count)\n"
        log.write_text(receipt + "Earlier attempt already shown\n")

        def finish_now(directory, _args, **_kw):
            with record.record(directory) as state:
                state.update(state="pass", merged=True)
                state.pop("waiting_on")
            gate._prepend_wait_receipt(log, receipt)
            with log.open("a") as output:
                output.write(receipt + "PASS, merged -> result.md\n")

        with patch.object(sys, "argv", [str(REPO / "bin" / "ak"), "run", "resume",
                                       self.directory.name]), \
                patch.object(run, "spawn_bg", side_effect=finish_now), \
                redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(run.resume_run([self.directory.name]), 0)
        self.assertEqual(shown.getvalue(), receipt + "PASS, merged -> result.md\n")

    def test_detached_resumes_run_once_without_following_their_own_log(self):
        run.merge(self.lp)
        run.release_line(self.directory, self.lp.log)
        parked = self.saved()
        log = self.directory / "log.txt"
        for word in ("waiting", "exhausted", "waiting_login", "interrupted", "stalled", "error"):
            with self.subTest(state=word):
                state = {**copy.deepcopy(parked), "state": word}
                if word == "waiting":
                    state["waiting_on"]["land"] = "tree"
                else:
                    state.pop("waiting_on")
                record.save_state(self.directory, state)
                log.write_text("MARKER\n")
                with patch.object(sys, "argv", [str(REPO / "bin" / "ak"), "run", "resume",
                                               self.directory.name]), \
                        patch.object(run, "spawn_bg", side_effect=AssertionError("second worker")), \
                        patch.object(run, "follow_run", side_effect=AssertionError("follower")), \
                        patch.object(run, "place_here"), patch.object(run, "drive", return_value=0) as drive, \
                        log.open("a") as output, redirect_stdout(output):
                    self.assertEqual(run.resume_run([self.directory.name]), 0)
                drive.assert_called_once()
                contents = log.read_text()
                self.assertEqual(contents.count("MARKER"), 1)
                self.assertEqual(contents.count(f"resume {self.directory.name}:"), 1)

    def test_foreground_follow_preserves_noncompletion_exits_with_a_saved_pass(self):
        for word, expected in (("waiting", 1), ("exhausted", 1), ("waiting_login", 1),
                               ("interrupted", 1), ("stalled", 1), ("blocked", 1),
                               ("stopped", 1), ("error", 2), ("pass", 0), ("not_needed", 0)):
            with self.subTest(state=word):
                state = {**self.saved(), "state": word, "merge_failed": False}
                with patch.object(job, "job_await", return_value=state), redirect_stdout(io.StringIO()):
                    self.assertEqual(run.follow_run(self.directory, self.cfg), expected)

    def test_foreground_follow_passes_a_merge_reviewed_under_a_mark_renamed_while_it_waited(self):
        state = {**self.saved(), "state": "pass", "merged": True, "reviewer": "nova"}
        state["review"] = {**state["review"], "reviewer": "nova"}
        models = self.cfg["models"]
        renamed = {**self.cfg, "models": {**models, "nova": models["astra"]}}
        self.assertTrue(run.review_pass(state, renamed))
        # what the terminal loaded at launch: no nova, or a nova on another provider
        for launch in (self.cfg, {**self.cfg, "models": {**models, "nova": models["opus"]}}):
            with self.subTest(nova=launch["models"].get("nova")), \
                    patch.object(job, "job_await", return_value=state), redirect_stdout(io.StringIO()):
                self.assertEqual(run.follow_run(self.directory, launch), 0)

    def test_job_task_exits_and_the_ladder_follows_its_line(self):
        def work(*args, **_kw):
            run.merge(self.lp)
            run.release_line(self.directory, self.lp.log)
            return 0

        box = {}
        with patch.object(run, "drive", side_effect=work), \
                patch.object(job, "job_await", side_effect=AssertionError("task waits")):
            job.job_drive(self.cfg, self.directory, {}, box)
        self.assertEqual(box["state"]["state"], "waiting")
        self.assertEqual(box["rc"], 0)
        finished = {**box["state"], "state": "pass", "merged": True}
        finished.pop("waiting_on")
        with patch.object(job, "job_await", return_value=finished) as follow, \
                patch.object(job, "job_settle") as settle, \
                patch.object(transitions, "tick_admission", return_value=False):
            job.job_ladder(self.cfg, config.JOBS / "job", {}, {"name": "fix-api"},
                           self.directory, box["state"], box["rc"], lambda _: None, None)
        follow.assert_called_once_with(self.directory)
        self.assertEqual(settle.call_args.args[5], finished)

    def test_a_follower_starts_the_lander_again_where_no_tick_runs(self):
        # the lander a run starts on leaving can die with that run's unit
        run.merge(self.lp)
        run.release_line(self.directory, self.lp.log)
        line = config.RUNS / self.saved()["waiting_on"]["line"]
        clock = [1000.0]

        class Waited(Exception):
            pass

        def sleep(seconds):
            clock[0] += seconds
            if clock[0] > 1000 + job.JOB_TICK + 2 * job.JOB_PICKER_INTERVAL:
                raise Waited

        for follower, args in (
                (job.job_await, (self.directory,)),
                (job.job_follow_waiting, (self.directory, self.saved(), self.lp.log))):
            with self.subTest(follower=follower.__name__):
                self.start.reset_mock()
                clock[0] = 1000.0
                with patch.object(job.time, "time", side_effect=lambda: clock[0]), \
                        patch.object(job.time, "sleep", side_effect=sleep), self.assertRaises(Waited):
                    follower(*args)
                self.assertEqual([call.args for call in self.start.call_args_list],
                                 [(line,), (line,)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
