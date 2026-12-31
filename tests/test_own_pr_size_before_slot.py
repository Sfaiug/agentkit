"""A PR too large for the seat is refused at launch, before it waits for a slot.

`ak run --review-pr` checks the PR's size in its preflight, beside its round budget: at the
seat's task threshold (`orchestrator_lines`, moved lines aside) or mostly a budget-failed PR's
lines, the launch is refused with the same sentence the review would end on, so the seat is told
to write a task at once instead of after the queue (16 Oct 2026: refused PRs had waited 34 hours in
all for a slot first).  A PR one a review already judged and somebody else's PR launch
whatever their size.  A new launch takes its seat's turn, as a task's does.
Offline, on the `fixtures.own_pr` stage.
"""

from contextlib import closing, redirect_stdout
import io
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.own_pr import OwnPr, URL, end_runs_going
from agentkit import (config, gate, history, host, launch_memory, machine_setup, memory_forecast,
                      orch, record, run)


class OwnPrSizeBeforeSlot(OwnPr):
    def test_a_pr_past_the_ceiling_is_refused_before_any_slot(self):
        self.hand_push(1)                               # 5000 added lines of fence.txt
        why, spawned, state = self.launch()
        self.assertIn("PR #7 adds 5000 lines", why)
        self.assertIn("Write it as a task", why)
        self.assertEqual(spawned, 0)
        self.assertEqual(state["state"], "error")
        self.assertNotIn("repo", state)
        self.assertIn("Write it as a task", state["error"])

    def test_a_pr_within_the_ceiling_is_launched(self):
        why, spawned, _ = self.launch()                 # one changed line
        self.assertEqual((why, spawned), (None, 1))

    def test_review_uses_the_checked_checkout_price(self):
        os.environ.pop("AK_MAX_RUNS")
        os.environ["AK_HOST_READINGS"] = "{}"
        for name in (".slots.lock", ".slots.queue"):
            (config.RUNS / name).touch()
        why, spawned, state = self.launch()
        self.assertEqual((why, spawned, state["state"]), (None, 1, "queued"))
        self.assertNotIn("own_pr", state)

        prior = str(self.root / "other" / self.repo.name)
        prices = {prior: 2200, str(self.repo): 350}

        def measured(forecasts):
            forecasts.update(prices)
            return 1000

        def admits(candidate, room, first=False, holders=()):
            readings = {"slice_memory_used_mb": 4096 - room, "slice_memory_high_mb": 4096}
            return gate._gates_admit(candidate.copy(), readings, first, holders)

        with patch.object(gate.history, "recent_peak_rss_mb", measured):
            self.assertTrue(admits(state, 350))
            self.assertFalse(admits(state, 349))
            self.assertTrue(admits({"run_id": "next"}, 1350, holders=[state]))
            self.assertFalse(admits({"run_id": "next"}, 1349, holders=[state]))
            del prices[str(self.repo)]
            self.assertFalse(admits(state, 999))
            self.assertTrue(admits(state, 1000))
            prices[str(self.repo)] = 2200
            self.assertFalse(admits(state, 2199))
            self.assertFalse(admits(state, 2199, first=True))
            self.assertTrue(admits(state, 2200))

        directory = config.RUNS / state["run_id"]
        with record.record(directory) as saved:
            saved["repo"] = prior
        run.preflight(directory, {"--review-pr": URL}, lambda _: None, validate=self.assertIsNotNone)
        self.assertEqual(record.read_state(directory)["repo"], prior)

    def test_a_new_launch_takes_its_seats_turn(self):
        task = {"run_id": "task", "queued_at": 1}       # launched before both, not started yet
        new = self.launch()[2]
        config.save_session(self.cfg, "fix-api", "opus", ["opus"], {"reviewers": []})
        unreviewed = self.launch()[2]                   # nothing to review: it only lands
        self.assertEqual([(record.review_off(state), gate.slot_order(state) < gate.slot_order(task))
                          for state in (new, unreviewed)], [(False, False), (True, False)])

    def test_its_review_marks_it_and_the_mark_stays(self):
        def marked():                                   # at launch, and once each version it waits on
            run.preflight(self.run_dir, {"--review-pr": URL}, lambda _: None)
            return "own_pr" in record.read_state(self.run_dir)
        launched = marked(), marked()
        with patch.object(run, "viewer_login", side_effect=AssertionError("asked again")):
            self.assertTrue(self.review(["PASS"])["own_pr"])
        self.assertEqual((launched, marked()), ((False, False), True))

    def test_a_reviewed_pr_and_somebody_elses_launch_whatever_their_size(self):
        self.hand_push(1)
        earlier = config.RUNS / "own-pr-earlier"        # an earlier run spent round 1 on this PR
        earlier.mkdir()
        record.save_state(earlier, {"run_id": earlier.name, "state": "fail", "review_pr": URL, "pr": URL,
                                    "launched_session": "fix-api", "own_pr": True,
                                    "round_summaries": [{"round": 1, "verdict": "FAIL", "summary": ""}]})
        self.assertEqual(self.launch()[:2], (None, 1))
        record.save_state(earlier, {"run_id": earlier.name, "state": "stopped"})
        self.pr.update(author="stranger")
        with patch.object(run, "checkout_for", side_effect=AssertionError("external checkout")):
            why, spawned, state = self.launch()
        self.assertEqual((why, spawned), (None, 1))
        self.assertNotIn("repo", state)

    def _make_checkout(self, folder, slug, *, rounds=None):
        config.CODE.mkdir(parents=True, exist_ok=True)
        path = config.CODE / folder
        subprocess.run(["git", "clone", "-q", str(self.repo), str(path)], check=True)
        subprocess.run(["git", "-C", str(path), "checkout", "-q", "main"], check=True)
        subprocess.run(["git", "-C", str(path), "remote", "set-url", "origin",
                        f"https://github.com/{slug}.git"], check=True)
        if rounds is not None:
            subprocess.run(["git", "-C", str(path), "config", "user.name", "Fixture"], check=True)
            subprocess.run(["git", "-C", str(path), "config", "user.email", "fixture@localhost"], check=True)
            (path / "AGENTS.md").write_text(
                f"---\nusers: real\ntests: test -f fence.txt\nhealth: none\nreview_rounds: {rounds}\n---\n")
            subprocess.run(["git", "-C", str(path), "commit", "-qam", "Policy"], check=True)
            tip = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], check=True,
                                 capture_output=True, text=True).stdout.strip()
            subprocess.run(["git", "-C", str(path), "update-ref", "refs/remotes/origin/main", tip], check=True)
        subprocess.run(["git", "-C", str(path), "symbolic-ref", config.RULES_REF,
                        "refs/remotes/origin/main"], check=True)
        return path

    def _launch_external(self, *, session=None, seat=False, state_name="queued"):
        env = {} if session is None else {"AGENTKIT_SESSION": session}
        with patch.dict(os.environ, env), \
                patch.object(run, "checkout_for", side_effect=AssertionError("external checkout")):
            if not seat:
                why, spawned, state = self.launch()
                self.assertEqual((why, spawned, state["state"]), (None, 1, state_name))
                return state
            end_runs_going()
            directory = config.RUNS / f"seat-ext-{len(list(config.RUNS.iterdir()))}"
            directory.mkdir()
            (directory / "log.txt").touch()
            with patch.object(run, "spawn_bg", return_value=0) as spawned:
                run.launch_for_seat(directory, {"launched_session": "fix-api"},
                                    {"followup": {"run": "own-pr-rounds", "text": "Review PR",
                                                  "place": "fence.txt:1"}},
                                    self.cfg, {"--review-pr": URL})
            self.assertEqual(spawned.call_count, 1)
            return record.read_state(directory)

    def test_trial_prices_another_authors_review_at_its_checkout(self):
        now = 20 * 86400
        birth = {"boot": "acme", "ticks": 1}
        os.environ.pop("AK_MAX_RUNS")
        os.environ["AK_HOST_READINGS"] = "{}"
        for name in (".slots.lock", ".slots.queue"):
            (config.RUNS / name).touch()
        for ctx in (patch.object(history.time, "time", return_value=now),
                    patch.object(gate.time, "time", return_value=now),
                    patch.object(record, "process_owner", return_value={"pid": 10, "process_identity": birth}),
                    patch.object(host, "alive", return_value=True),
                    patch.object(host, "process_identity", return_value=birth),
                    patch.object(gate, "SLOT_POLL", 30)):
            self.enterContext(ctx)
        with closing(history._connect()) as db, db:
            db.execute(launch_memory.SCHEMA)

        seq = [0]

        def seed(checkout, lifetime, startup):
            with closing(sqlite3.connect(history.path())) as db, db:
                for i in range(4):
                    seq[0] += 1
                    run_id = f"hist-{seq[0]:02d}"
                    db.execute("INSERT INTO runs (run_id, repo, final_state, finished_at, peak_rss_mb) "
                               "VALUES (?, ?, 'pass', ?, ?)", (run_id, checkout.name, now - 60, lifetime))
                    db.execute("INSERT INTO launch_memory VALUES (?, 'acme', ?, ?, 0, 'reviewer', 1, 100, ?)",
                               (run_id, now - 300, (now - 200 + i) * 10**9, startup))
                    run_dir = config.RUNS / run_id
                    run_dir.mkdir(exist_ok=True)
                    record.save_state(run_dir, {"run_id": run_id, "repo": str(checkout), "state": "pass"})

        def poll(candidate, room):
            readings = {"cpus": 8, "mem_total_mb": 65536, "free_mb": 32768,
                        "slice_memory_pressure": 0, "slice_memory_used_mb": 16384 - room,
                        "slice_memory_high_mb": 16384}
            copy = candidate.copy()
            with patch.object(run, "local_checkout", side_effect=AssertionError("discovered on poll")), \
                    patch.object(run, "checkout_for", side_effect=AssertionError("cloned on poll")), \
                    patch.object(run, "pr_view", side_effect=AssertionError("github on poll")), \
                    patch.object(run, "gh_json", side_effect=AssertionError("github on poll")), \
                    patch.object(orch, "checkouts", side_effect=AssertionError("scanned on poll")), \
                    patch.object(record, "save_state", side_effect=AssertionError("wrote on poll")), \
                    patch.object(machine_setup, "pending", return_value=False) as setup:
                with gate.admission():
                    admitted = gate.claim_slot(copy, readings)
            with closing(sqlite3.connect(history.path())) as db:
                db.row_factory = sqlite3.Row
                row = dict(db.execute("SELECT * FROM memory_comparisons ORDER BY rowid DESC LIMIT 1").fetchone())
            return admitted, copy, row, [call.args for call in setup.call_args_list]

        self.pr.update(author="stranger")
        # Same-named checkout for another owner, plus launch cwd inside it: never borrowed.
        impostor = self._make_checkout("widget", "other/widget")
        seed(impostor, 2048.0, 1800.0)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(impostor)
        unknown = self._launch_external(session="")
        unknown_seat = self._launch_external(seat=True)
        for state in (unknown, unknown_seat):
            self.assertNotIn("repo", state)
            self.assertNotIn(memory_forecast.TRIAL_REPO, state)
        ok, _, row, setup_calls = poll(unknown, 1900)
        self.assertFalse(ok)
        self.assertEqual(setup_calls, [(None,)])
        self.assertEqual((row["admitted"], row["trial_admitted"], row["peak_mb"],
                          row["trial_peak_mb"], row["startup_mb"]), (0, 0, 2048.0, 2048.0, None))

        # Exact local checkout for acme/widget (different folder name, custom policy).
        matched = self._make_checkout("acme-widget", "acme/widget", rounds=2)
        seed(matched, 512.0, 256.0)
        cli = self._launch_external(session="")
        seat_cli = self._launch_external(session="fix-api")
        seat_tick = self._launch_external(seat=True)
        for state, expected_session in ((cli, None), (seat_cli, "fix-api"), (seat_tick, "fix-api")):
            self.assertNotIn("repo", state)
            self.assertEqual(state["launched_session"], expected_session)
            self.assertFalse(state["own_pr"])
            self.assertEqual(state[memory_forecast.TRIAL_REPO], str(matched))
            self.assertEqual(state["policy"]["review_rounds"], 2)
            ok, polled, row, setup_calls = poll(state, 600)
            self.assertFalse(ok)
            self.assertEqual(polled["slot_wait_kind"], "unit memory")
            self.assertEqual(setup_calls, [(None,)])
            self.assertEqual((row["admitted"], row["trial_admitted"], row["peak_mb"],
                              row["trial_peak_mb"], row["startup_mb"]), (0, 1, 1280.0, 337.0, 337.0))

        # Live admission keeps the global default boundary (1280), unaffected by 512 or 337.
        self.assertFalse(poll(cli, 1279)[0])
        ok, _, grant, _ = poll(cli, 1280)
        self.assertTrue(ok)
        self.assertEqual((grant["admitted"], grant["trial_admitted"], grant["peak_mb"],
                          grant["trial_peak_mb"], grant["startup_mb"]), (1, 1, 1280.0, 337.0, 337.0))
        # Queue order stays a fresh launch (no own-PR priority boost).
        self.assertGreater(gate.slot_order(seat_cli), gate.slot_order({"run_id": "task", "queued_at": 1}))
        # Resume receipt validation and queued re-preflight preserve the hint and keep repo absent.
        self.assertTrue(run._valid_resume_receipt(seat_tick))
        seat_dir = config.RUNS / seat_tick["run_id"]
        with patch.object(run, "checkout_for", side_effect=AssertionError("external checkout")):
            run.preflight(seat_dir, {"--review-pr": URL}, lambda _: None, inherit_cwd=False,
                          validate=self.assertIsNotNone)
        rejudged = record.read_state(seat_dir)
        self.assertNotIn("repo", rejudged)
        self.assertEqual(rejudged[memory_forecast.TRIAL_REPO], str(matched))

        # CLI outside a seat treats even the viewer's PR as non-own (hint only); a seat publishes repo.
        self.pr.update(author="owner")
        cli_owner = self._launch_external(session="")
        self.assertNotIn("repo", cli_owner)
        self.assertEqual(cli_owner[memory_forecast.TRIAL_REPO], str(matched))
        with patch.dict(os.environ, {"AGENTKIT_SESSION": "fix-api"}):
            _, _, own_state = self.launch()
        self.assertEqual(own_state["repo"], str(self.repo))
        self.assertNotIn(memory_forecast.TRIAL_REPO, own_state)

        # Settled repo always wins over the trial hint.
        ok, _, settled, setup_calls = poll({**cli, "repo": str(impostor)}, 1900)
        self.assertFalse(ok)
        self.assertEqual(setup_calls, [(str(impostor),)])
        self.assertEqual((settled["admitted"], settled["trial_admitted"], settled["peak_mb"],
                          settled["trial_peak_mb"], settled["startup_mb"]),
                         (0, 1, 2048.0, 1878.46875, 1878.46875))

        # Unknown, invalid, non-exact, non-PR or invalid settled repo stay on the normal fallback.
        for variant in (
                {**cli, memory_forecast.TRIAL_REPO: str(self.root / "unknown")},
                {**cli, memory_forecast.TRIAL_REPO: str(matched) + "/"},
                {**cli, memory_forecast.TRIAL_REPO: "acme-widget"},
                {**cli, memory_forecast.TRIAL_REPO: [str(matched)]},
                {**cli, "review_pr": None},
                {**cli, "repo": "relative"}):
            ok, _, fallback, _ = poll(variant, 600)
            self.assertFalse(ok)
            self.assertEqual((fallback["admitted"], fallback["trial_admitted"], fallback["peak_mb"],
                              fallback["trial_peak_mb"], fallback["startup_mb"]),
                             (0, 0, 1280.0, 1280.0, None))

    def test_trial_hint_cannot_refuse_a_review_launch(self):
        self.pr.update(author="stranger")
        flushes, writes, txs = {}, {}, {}
        real_flush, real_write, real_record = record.Record.flush, record._write_state, record.record

        def counting_record(run_dir):
            txs[Path(run_dir).name] = txs.get(Path(run_dir).name, 0) + 1
            return real_record(run_dir)

        def guarded_flush(rec):
            changed = {k for k, v in rec.items() if k not in rec.written or rec.written[k] != v}
            removed = rec.written.keys() - rec.keys()
            if changed == {memory_forecast.TRIAL_REPO} and not removed:
                raise OSError("hint-only record flush failed")
            flushes.setdefault(rec.run_dir.name, []).append((changed, removed))
            return real_flush(rec)

        def guarded_write(run_dir, state, temp=record._RUN_TEMP, onto=None):
            before = record.read_state(run_dir) or {}
            wrote = real_write(run_dir, state, temp=temp, onto=onto)
            if wrote:
                after = record.read_state(run_dir) or {}
                changed = {k for k, v in after.items() if k not in before or before[k] != v}
                removed = before.keys() - after.keys()
                if changed == {memory_forecast.TRIAL_REPO} and not removed:
                    raise OSError("hint-only state write failed")
                writes.setdefault(Path(run_dir).name, []).append((changed, removed))
            return wrote

        def launch_counted(**kw):
            state = self._launch_external(**kw)
            run_id = state["run_id"]
            return state, txs.get(run_id, 0), list(flushes.get(run_id, ())), list(writes.get(run_id, ()))

        with patch.object(record, "record", counting_record), \
                patch.object(record.Record, "flush", guarded_flush), \
                patch.object(record, "_write_state", guarded_write):
            base_cli, base_cli_txs, base_cli_flushes, base_cli_writes = launch_counted(
                session="", state_name="running")
            base_seat, base_seat_txs, base_seat_flushes, base_seat_writes = launch_counted(seat=True)
            self.assertNotIn("repo", base_cli)
            self.assertNotIn(memory_forecast.TRIAL_REPO, base_cli)
            self.assertNotIn("repo", base_seat)
            self.assertNotIn(memory_forecast.TRIAL_REPO, base_seat)

            matched = self._make_checkout("acme-widget", "acme/widget")
            cli, cli_txs, cli_flushes, cli_writes = launch_counted(session="", state_name="running")
            seat_cli, seat_cli_txs, seat_cli_flushes, seat_cli_writes = launch_counted(
                session="fix-api", state_name="running")
            seat_tick, seat_tick_txs, seat_tick_flushes, seat_tick_writes = launch_counted(seat=True)

        for state, got_txs, got_flushes, got_writes, exp_txs, exp_flushes, exp_writes in (
                (cli, cli_txs, cli_flushes, cli_writes, base_cli_txs, base_cli_flushes, base_cli_writes),
                (seat_cli, seat_cli_txs, seat_cli_flushes, seat_cli_writes,
                 base_cli_txs, base_cli_flushes, base_cli_writes),
                (seat_tick, seat_tick_txs, seat_tick_flushes, seat_tick_writes,
                 base_seat_txs, base_seat_flushes, base_seat_writes)):
            self.assertNotIn("repo", state)
            self.assertEqual(state[memory_forecast.TRIAL_REPO], str(matched))
            self.assertTrue(state.get("judged_on"))
            self.assertEqual(got_txs, exp_txs)
            self.assertEqual(len(got_flushes), len(exp_flushes))
            self.assertEqual(len(got_writes), len(exp_writes))
            hint_writes = [changed for changed, _ in got_writes
                           if memory_forecast.TRIAL_REPO in changed]
            self.assertEqual(len(hint_writes), 1)
            self.assertIn("judged_on", hint_writes[0])

        # Recheck without a new hint preserves trial_repo, keeps repo absent, and does no discovery.
        seat_dir = config.RUNS / seat_tick["run_id"]
        with patch.object(run, "local_checkout", side_effect=AssertionError("discovered on recheck")), \
                patch.object(run, "checkout_for", side_effect=AssertionError("cloned on recheck")):
            run.preflight(seat_dir, {"--review-pr": URL}, lambda _: None, inherit_cwd=False,
                          validate=self.assertIsNotNone)
        rechecked = record.read_state(seat_dir)
        self.assertNotIn("repo", rechecked)
        self.assertEqual(rechecked[memory_forecast.TRIAL_REPO], str(matched))

        # Stop protection still guards preflight's validated final save and direct launches.
        stopped_dir = config.RUNS / "stopped-before-final-save"
        stopped_dir.mkdir()
        (stopped_dir / "log.txt").touch()
        run.capture_launch(stopped_dir, {"--review-pr": URL})

        def stop_at_banner(message):
            if message == "--- preflight":
                with record.record(stopped_dir) as saved:
                    saved["state"] = "stopped"

        def reject_stopped(current):
            if not current or current.get("state") == "stopped":
                raise record.StopRequested("stopped")

        with self.assertRaises(record.StopRequested):
            run.preflight(stopped_dir, {"--review-pr": URL}, stop_at_banner,
                          validate=reject_stopped, trial_checkout=matched)
        stopped_validated = record.read_state(stopped_dir)
        self.assertEqual(stopped_validated["state"], "stopped")
        self.assertNotIn("judged_on", stopped_validated)
        self.assertNotIn(memory_forecast.TRIAL_REPO, stopped_validated)

        real_pr_writer = run.pr_writer

        def stop_during_pr_writer(*args, **kw):
            for directory in record.run_dirs():
                state = record.read_state(directory) or {}
                if state.get("state") not in record.ENDED:
                    with record.record(directory) as saved:
                        saved["state"] = "stopped"
            return real_pr_writer(*args, **kw)

        with patch.dict(os.environ, {"AGENTKIT_SESSION": ""}), \
                patch.object(run, "pr_writer", side_effect=stop_during_pr_writer):
            why, spawned, stopped = self.launch()
        self.assertEqual((why, spawned, stopped["state"]), (None, 0, "stopped"))
        self.assertNotIn(memory_forecast.TRIAL_REPO, stopped)

        real_save = record.save_state

        def fail_final_save(run_dir, state):
            if "judged_on" in state and state.get("state") != "error":
                raise OSError("disk full")
            return real_save(run_dir, state)

        with patch.dict(os.environ, {"AGENTKIT_SESSION": ""}), \
                patch.object(record, "save_state", side_effect=fail_final_save):
            end_runs_going()
            before = set(config.RUNS.iterdir())
            with patch.object(run, "spawn_bg", return_value=0) as spawned, \
                    self.assertRaisesRegex(OSError, "disk full"):
                run.review_pr_main(self.cfg, {"--review-pr": URL, "--review": None},
                                   {"--bg": True}, ["--review-pr", URL, "--bg"], None)
        failed = record.read_state((set(config.RUNS.iterdir()) - before).pop())
        self.assertEqual((spawned.call_count, failed["state"]), (0, "error"))
        self.assertIn("disk full", failed["error"])

        # Own-PR launches still publish repo and omit trial_repo.
        self.pr.update(author="owner")
        with patch.dict(os.environ, {"AGENTKIT_SESSION": "fix-api"}):
            why, spawned, own_state = self.launch()
        self.assertEqual((why, spawned, own_state["state"]), (None, 1, "running"))
        self.assertEqual(own_state["repo"], str(self.repo))
        self.assertNotIn(memory_forecast.TRIAL_REPO, own_state)

    def test_a_queued_review_shows_the_files_seen_at_preflight(self):
        os.environ.pop("AK_MAX_RUNS")
        os.environ["AK_HOST_READINGS"] = "{}"
        for name in (".slots.lock", ".slots.queue"):
            (config.RUNS / name).touch()
        config.CODE.mkdir(parents=True, exist_ok=True)
        (config.CODE / "acme").symlink_to(self.repo)
        config.save_session(self.cfg, "design", "opus", ["opus"])
        base_sha = self.git("rev-parse", "origin/main")

        def project(seat="design"):
            with patch.dict(os.environ, {"COLUMNS": "80"}), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(orch.main(["project", seat, "acme"]), 0)
            return out.getvalue().splitlines()

        why, spawned, state = self.launch()
        self.assertEqual((why, spawned, state["state"]), (None, 1, "queued"))
        self.assertTrue({"own_pr", "base_sha", "head_sha"}.isdisjoint(state))
        self.assertEqual(state["repo"], str(self.repo))
        self.assertEqual(state[record.PREFLIGHT_PR_COMMITS],
                         {"base_sha": base_sha, "head_sha": self.heads[0]})
        heading = ["filed design under acme", "in flight on acme, plan around it:", "  fix-api"]
        empty = ["filed design under acme", "nothing else in flight on acme"]
        self.assertEqual(project(), heading + ["    PR files at preflight: fence.txt"])
        self.assertEqual(project("fix-api"),
                         ["filed fix-api under acme", "nothing else in flight on acme"])

        # Running before its worktree still shows the preflight snapshot.
        directory = config.RUNS / state["run_id"]
        with record.record(directory) as saved:
            saved.update(state="running", own_pr=True)
        self.assertEqual(project(), heading + ["    PR files at preflight: fence.txt"])

        # A later push keeps the last preflight snapshot until rejudgement updates it.
        self.git("checkout", "-q", self.heads[0])
        (self.repo / "later.txt").write_text("added\n")
        self.git("add", "later.txt")
        self.git("commit", "-qm", "Later push")
        later = self.git("rev-parse", "HEAD")
        self.git("push", "-q", "--force", "origin", f"{later}:refs/heads/fix-api")
        with record.record(directory) as saved:
            saved["state"] = "queued"
        self.assertEqual(project(), heading + ["    PR files at preflight: fence.txt"])
        run.preflight(directory, {"--review-pr": URL}, lambda _: None, validate=self.assertIsNotNone)
        self.assertEqual(record.read_state(directory)[record.PREFLIGHT_PR_COMMITS],
                         {"base_sha": base_sha, "head_sha": later})
        self.assertEqual(project(), heading + ["    PR files at preflight: fence.txt, later.txt"])

        # Rejudgement via a symlink alias to the same checkout keeps repo and updates the hint.
        remote = self.root / "mirrors/acme/widget.git"
        remote.parent.mkdir(parents=True)
        remote.symlink_to(self.remote)
        self.git("remote", "set-url", "origin", str(remote))
        original, alias = config.CODE / "acme", config.CODE / "a-new-alias"
        alias.symlink_to(self.repo)
        with record.record(directory) as saved:
            saved["repo"] = str(original)
        with patch.object(run, "checkout_for", side_effect=lambda name, _log: run.local_checkout(name)):
            run.preflight(directory, {"--review-pr": URL}, lambda _: None,
                          validate=self.assertIsNotNone)
        aliased = record.read_state(directory)
        self.assertEqual((aliased["repo"], aliased[record.PREFLIGHT_PR_COMMITS]),
                         (str(original), {"base_sha": base_sha, "head_sha": later}))
        self.assertEqual(project(), heading + ["    PR files at preflight: fence.txt, later.txt"])

        # Replacement refs (caller namespace or local git replace) never alter the saved snapshot.
        self.git("update-ref", f"refs/local-history/{later}", base_sha)
        with patch.dict(os.environ, {"GIT_REPLACE_REF_BASE": "refs/local-history/"}):
            self.assertEqual(project(), heading + ["    PR files at preflight: fence.txt, later.txt"])
        self.git("replace", later, base_sha)
        self.assertEqual(project(), heading + ["    PR files at preflight: fence.txt, later.txt"])
        self.git("replace", "-d", later)

        # Rejudgement with a pre-existing different repo preserves it and drops stale commits.
        prior = str(self.root / "other" / self.repo.name)
        with record.record(directory) as saved:
            saved["repo"] = prior
        run.preflight(directory, {"--review-pr": URL}, lambda _: None, validate=self.assertIsNotNone)
        rejudged = record.read_state(directory)
        self.assertEqual((rejudged["repo"], record.PREFLIGHT_PR_COMMITS in rejudged), (prior, False))

        # Missing, broken or inconsistent hints and identities are ignored cleanly.
        for fields in ({record.PREFLIGHT_PR_COMMITS: None},
                       {record.PREFLIGHT_PR_COMMITS: {"base_sha": base_sha, "head_sha": "0" * 40}},
                       {record.PREFLIGHT_PR_COMMITS: {"base_sha": "bad"}},
                       {"review_pr": "not-a-pr"}, {"review_pr": URL[:-1] + "8"},
                       {"own_pr": None}, {"own_pr": 0}):
            with record.record(directory) as saved:
                saved.update(repo=str(self.repo), review_pr=URL,
                             **{record.PREFLIGHT_PR_COMMITS: {"base_sha": base_sha, "head_sha": later}})
                saved.pop("own_pr", None)
                saved.update(fields)
                if saved.get(record.PREFLIGHT_PR_COMMITS) is None:
                    saved.pop(record.PREFLIGHT_PR_COMMITS, None)
            self.assertEqual(project(), empty)
        with record.record(directory) as saved:
            saved.update(review_pr=URL)
            saved.pop("own_pr", None)

        # Once the run has a worktree, use the ordinary view alone, even when clean.
        wt = self.root / "wt-pr"
        self.git("worktree", "add", "-q", "--detach", str(wt), base_sha)
        with record.record(directory) as saved:
            saved.update(state="running", worktree=str(wt), base_sha=base_sha,
                         **{record.PREFLIGHT_PR_COMMITS: {"base_sha": base_sha, "head_sha": later}})
        self.assertEqual(project(), empty)
        (wt / "fence.txt").write_text("edited\n")
        self.assertEqual(project(), heading + ["    changing: fence.txt"])

        # An external PR review gets no preflight hint.
        self.pr.update(author="stranger")
        self.assertNotIn(record.PREFLIGHT_PR_COMMITS, self._launch_external(session="fix-api"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
