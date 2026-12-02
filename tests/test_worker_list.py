"""The session's worker list binds every role of a run's picks.

Entirely offline. Usage providers are fake dicts, worker turns are fake callables, the
reset policy and the exhausted mark are fakes of their real contract, and no real
adapter, pid or model call appears anywhere in here. What is pinned is that a run picks
its executor, its reviewer, every handover and every fixer only from the `workers` list
its session held at launch -- never a wider list from the process's own seat, never one
the session record grew later -- parks `exhausted` with the reason when that list holds
nobody eligible, and re-picks both roles as one pair on a handover, in the run's draw (with no
draw, as here, as marked).
"""

from contextlib import ExitStack, contextmanager, nullcontext, redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import (config, gitcall, hand_in, host, matrix, notify, prompts, record,
                      roundloop, run, staffing, status, turns, usage, watch, worker)
from fixtures.hand_in import submitting


class WorkerList(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-worker-list-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        # Fake turns have no children: a refusal must never sweep the hosting run's
        # inherited marker, and parking must never stop a real scope.
        self.stack.enter_context(patch.object(run.worker, "kill_marked", return_value=True))
        self.stack.enter_context(patch.object(run.orch, "stop_scope"))
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "", "AK_RUN_DEPTH": "0",
            "AK_MAX_RUNS": "0", "AK_PICK_DRAW": "",
            "AGENTKIT_DISCORD_WEBHOOK": "off", "PYTHONDONTWRITEBYTECODE": "1"}))
        # the park test drives a whole run: what the host reads must not decide whether
        # its launch is admitted, or a loaded machine parks the test instead of the run
        self.stack.enter_context(patch.object(host, "host_readings", return_value={
            "free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
            "unit_memory_current_mb": 100, "unit_memory_high_mb": 1000}))
        # the process doing a pick may speak for a wider seat than the run's own list
        self.wide = {"name": "wide", "orchestrator": "seat",
                     "workers": ["alpha", "beta", "gamma", "delta"]}
        self.stack.enter_context(patch.object(config, "active_session", return_value=self.wide))
        # what each harness says when a pick asks whether it can run: nothing, unless a
        # test logs one out; no real adapter is ever asked from here
        self.why = {}
        self.stack.enter_context(patch.object(usage, "harness_unready",
                                              side_effect=lambda harness, **_kw: self.why.get(harness)))
        config.ensure_dirs()
        self.cfg = {"defaults": {"orchestrator": "seat",
                                 "workers": ["alpha", "beta", "gamma", "delta"]},
                    "models": {}, "providers": {"a": {}, "b": {}, "c": {}}}
        for name, provider in (("seat", "a"), ("alpha", "a"), ("beta", "b"),
                               ("gamma", "b"), ("delta", "c")):
            self.cfg["models"][name] = {"harness": "claude", "model": name,
                                        "effort": "high", "provider": provider}
        self.now = time.time()
        self.logs = []

    def providers(self, **used):
        def meter(provider):
            spent = used.get(provider, 10)
            return {"name": "weekly", "used": spent, "pace": spent - 50, "elapsed": 50,
                    "window_secs": 604800, "resets_at": self.now + 302400}
        return {name: {"meters": [meter(name)], "resets": 0} for name in self.cfg["providers"]}

    def loop(self, executor, reviewer, workers):
        directory = self.root / "run"
        directory.mkdir(exist_ok=True)
        workspace = self.root / "work"
        workspace.mkdir(exist_ok=True)
        state = {"run_id": "fixture", "state": "running", "verdict": None,
                 "executor": executor, "reviewer": reviewer, "repo": None,
                 "scratch": True, "worktree": str(workspace), "base": None,
                 "rounds": 2, "round_summaries": [], "findings": "", "workers": list(workers)}
        lp = run.Loop(self.cfg, directory, state, {}, self.logs.append, workspace,
                      "Fix the work.", [], "Fixture")
        lp.rnd = 1
        lp.round_dir.mkdir(exist_ok=True)
        return lp

    def turn(self, answers):
        """A fake worker.call: `answers` maps a model to its (code, summary, session)."""
        calls = []

        def fake(cfg, name, body, workspace, out_dir, role, session, env=None, limit=None, **_kw):
            calls.append(name)
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            return answers.get(name, (0, "## Summary\nDone.", f"s-{name}", False))
        return calls, submitting(fake)

    @contextmanager
    def refused(self, providers):
        """The fake usage layer beside a refusal: no probes, no reset, a mark of its own."""
        with patch.object(usage, "collect", return_value=providers), \
                patch.object(usage, "replenish", return_value=(False, 0.0)), \
                patch.object(usage, "mark_exhausted", return_value=self.now + 3600):
            yield

    def test_the_launch_list_survives_a_session_record_change(self):
        # the record can grow while the run lives; what launch recorded is what binds
        state = {"workers": ["alpha", "gamma"], "launched_session": "wide"}
        with patch.object(config, "load_session",
                          return_value={"workers": ["alpha", "beta", "gamma", "delta"]}):
            self.assertEqual(run.run_workers(self.cfg, state), ["alpha", "gamma"])

    def lagging_fable(self):
        self.cfg["models"]["fable"] = {**self.cfg["models"]["seat"], "model": "fable",
                                        "meter": "weekly_scoped"}
        self.cfg["defaults"]["orchestrator"] = "fable"
        providers = self.providers(a=80, b=50, c=55)
        shared = providers["a"]["meters"][0]
        shared["name"] = "weekly_all"
        providers["a"]["meters"].append({**shared, "name": "weekly_scoped", "used": 53})
        return providers

    def test_lagging_fable_omitted_is_never_picked(self):
        providers = self.lagging_fable()
        workers = ["alpha", "beta", "delta"]
        session = {"name": "fable-seat", "orchestrator": "fable", "workers": workers}
        with patch.object(config, "active_session", return_value=session):
            for bound in (None, workers):
                with self.subTest(bound=bound):
                    for role in ("executor", "reviewer"):
                        self.assertNotIn("fable", usage.pick_order(self.cfg, providers, bound,
                                                                  role=role))
                    self.assertEqual(run.pick_models(self.cfg, providers, None, None,
                                                     self.logs.append, workers=bound),
                                     ("alpha", "beta"))
            # A wider current seat cannot admit a model the launch receipt omitted,
            # even as an explicit executor on resume.
            session["workers"] = [*workers, "fable"]
            for resuming in (False, True):
                for executor, reviewer in (("fable", "beta"), ("beta", "fable")):
                    with self.assertRaisesRegex(config.Error, "not a worker"):
                        run.pick_models(self.cfg, providers, executor, reviewer,
                                        self.logs.append, workers=workers, resuming=resuming)
            lp = self.loop("beta", "delta", workers)
            with patch.object(staffing, "collect_usage", return_value=providers):
                self.assertEqual(staffing.hand_executor(lp, "ran dry", "refused", set()), "alpha")
            self.assertEqual(lp.reviewer, "delta")

    def test_lagging_fable_listed_takes_its_place_as_marked(self):
        providers = self.lagging_fable()
        workers = ["alpha", "beta", "delta", "fable"]
        session = {"name": "fable-seat", "orchestrator": "fable", "workers": workers}
        with patch.object(config, "active_session", return_value=session):
            for bound in (None, workers):
                with self.subTest(bound=bound):
                    self.assertEqual(run.pick_models(self.cfg, providers, None, None,
                                                     self.logs.append, workers=bound),
                                     ("alpha", "beta"))

    def test_status_and_log_name_the_bound_workers(self):
        lp = self.loop("alpha", "gamma", ["alpha", "gamma"])
        record.save_state(lp.run_dir, lp.state)
        (lp.run_dir / "task.md").write_text(
            "---\nrepo: none\nrounds: 1\n---\n# Fixture\n\n## Done when\n```bash\ntrue\n```\n")
        opts = {"--review-pr": None, "--no-merge": True, "--no-worktree": True}
        with redirect_stdout(io.StringIO()):
            run.preflight(lp.run_dir, opts, run.logger(lp.run_dir))
        self.assertIn("workers: alpha, gamma", (lp.run_dir / "log.txt").read_text())
        self.assertIn("  workers: alpha, gamma", status.status_details(lp.run_dir, lp.state))

    def test_a_handover_never_leaves_the_workers_list(self):
        # delta sits in this process's session, but the run's own list left it out: the
        # stalled turn's handover lands inside the list all the same
        lp = self.loop("alpha", "gamma", ["alpha", "gamma", "beta"])
        state = {**lp.state, "review_session": "saved-review"}
        with patch.object(staffing, "collect_usage", return_value=self.providers(a=100)), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(staffing.handover_executor(state, self.cfg, "stalled"), "gamma")
        self.assertIn(state["executor"], ["alpha", "gamma", "beta"])
        self.assertNotEqual(state["executor"], "delta")
        self.assertEqual((state["reviewer"], state["review_session"]), ("beta", None))
        run.review_providers(self.cfg, state["executor"], state["reviewer"])

    def test_a_stall_handover_reads_a_renamed_mark_as_the_run_recorded_it(self):
        # old, alpha's lab, can review beta: renamed since launch, it still does, so beta may
        # take the stalled build over
        self.cfg["models"]["old"] = {**self.cfg["models"]["alpha"], "model": "old"}
        state = {"executor": "alpha", "reviewer": "beta", "workers": ["alpha", "beta"],
                 "reviewers": ["beta", "old"], "models": dict(self.cfg["models"])}
        self.cfg["models"]["renamed"] = self.cfg["models"].pop("old")
        with patch.object(staffing, "collect_usage", return_value=self.providers()), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(staffing.handover_executor(state, self.cfg, "stalled"), "beta")

    def test_a_review_off_stall_handover_reads_the_config_of_now(self):
        # with no review to pair, the handover is main's: beta, renamed since, is no worker
        state = {"executor": "alpha", "reviewer": None, "policy": {"review_rounds": 0},
                 "workers": ["alpha", "beta", "delta"], "models": dict(self.cfg["models"])}
        self.cfg["models"]["renamed"] = self.cfg["models"].pop("beta")
        with patch.object(staffing, "collect_usage", return_value=self.providers(b=10, c=80)):
            self.assertEqual(staffing.handover_executor(state, self.cfg, "stalled"), "delta")

    def test_a_fixer_never_leaves_the_workers_list(self):
        # the fixer's turn refuses and hands over mid-fix: the model that finishes the
        # fix is the next marked in the list, never delta from outside it
        lp = self.loop("alpha", "gamma", ["alpha", "gamma", "beta"])
        calls, fake = self.turn({"alpha": (1, "usage limit reached", "s-alpha", False)})
        bodies = {}

        def remember(cfg, name, body, workspace, out_dir, role, session, env=None, limit=None, **_kw):
            bodies[name] = body
            return fake(cfg, name, body, workspace, out_dir, role, session, env=env, limit=limit)

        with patch.object(run.worker, "call", side_effect=remember), \
                self.refused(self.providers()), \
                patch.object(run.time, "sleep",
                             side_effect=AssertionError("quota waits on nothing")), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(run.execute(lp, "fixer", "Fix every finding.", "fixer"),
                             "## Summary\nDone.")
        self.assertEqual(calls, ["alpha", "gamma"])
        self.assertEqual(lp.executor, "gamma")
        self.assertIn("Another model started this round", bodies["gamma"])
        self.assertIn("Fix every finding.", bodies["gamma"])

    def test_a_fixer_never_hands_over_to_a_harness_it_cannot_run(self):
        # delta is marked, but its harness is logged out: the fix goes on with the next
        # mark that can run, and delta is given no role at all
        lp = self.loop("alpha", "gamma", ["alpha", "gamma", "beta", "delta"])
        calls, fake = self.turn({"alpha": (1, "usage limit reached", "s-alpha", False)})
        self.cfg["models"]["delta"]["harness"] = "codex"
        self.why["codex"] = "codex is not logged in"
        with patch.object(run.worker, "call", side_effect=fake), \
                self.refused(usage.Readings(self.providers())), \
                patch.object(run.time, "sleep",
                             side_effect=AssertionError("quota waits on nothing")), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(run.execute(lp, "fixer", "Fix every finding.", "fixer"),
                             "## Summary\nDone.")
        self.assertEqual(calls, ["alpha", "gamma"])
        self.assertEqual((lp.executor, lp.reviewer), ("gamma", "beta"))
        self.assertEqual([line for line in self.logs if line.startswith("skipped")],
                         ["skipped delta: codex is not logged in"])

    def test_a_launch_its_skipped_harnesses_leave_with_nobody_is_refused(self):
        # every harness is logged out, so no worker can run: the launch says so in one
        # sentence and ends, rather than parking for a window
        run_dir = self.root / "refused"
        run_dir.mkdir()
        (run_dir / "task.md").write_text(
            "---\nrepo: none\nrounds: 1\n---\n# Fixture\n\n## Done when\n```bash\ntrue\n```\n")
        (run_dir / "log.txt").touch()
        record.save_state(run_dir, {"run_id": run_dir.name, "workers": ["alpha", "beta"]})
        self.cfg["models"]["beta"]["harness"] = "codex"
        self.why["codex"] = "codex is not logged in"
        self.why["claude"] = "claude is not logged in"
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        refusal = ("none of the workers alpha, beta and reviewers alpha, beta can run here "
                   "(alpha: claude is not logged in; beta: codex is not logged in); "
                   "log in to another harness or add another model to the groups")
        with patch.object(run.worker, "call", side_effect=AssertionError("no turn")), \
                self.refused(usage.Readings(self.providers())), \
                patch.object(notify, "shaped", return_value=0), \
                redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            with self.assertRaises(config.Error) as refused:
                run.drive(self.cfg, run_dir, opts, run.logger(run_dir))
        self.assertEqual(str(refused.exception), refusal)
        saved = record.read_state(run_dir)
        self.assertEqual((saved["state"], saved["error"]), ("error", refusal))
        self.assertNotIn("quota_dry", saved)
        self.assertIn("skipped beta: codex is not logged in", (run_dir / "log.txt").read_text())

    def test_a_background_launch_with_no_runnable_worker_is_refused_before_its_child(self):
        # every harness is logged out: the parent says so in one sentence and ends the
        # run it prepared, and no background child is ever started
        task = self.root / "bg.md"
        task.write_text("---\nrepo: none\nrounds: 1\n---\n# Background fixture\n\n"
                        "## Done when\n```bash\ntrue\n```\n")
        for name in ("beta", "gamma", "delta"):
            self.cfg["models"][name]["harness"] = "codex"
        self.why["codex"] = "codex is not logged in"
        self.why["claude"] = "claude is not logged in"
        with patch.object(config, "load", return_value=self.cfg), \
                patch.object(usage, "collect", return_value=usage.Readings(self.providers())), \
                patch.object(run, "spawn_bg", side_effect=AssertionError("child started")), \
                patch.object(notify, "shaped", return_value=0), \
                redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            with self.assertRaises(config.Error) as refused:
                run.main([str(task), "--bg"])
        self.assertTrue(str(refused.exception).startswith(
            "none of the workers alpha, beta, gamma, delta and reviewers alpha, beta, gamma, delta "
            "can run here (alpha: claude is not logged in; beta: codex is not logged in;"),
            refused.exception)
        (run_dir,) = record.run_dirs()
        saved = record.read_state(run_dir)
        self.assertEqual((saved["state"], saved["error"]), ("error", str(refused.exception)))
        self.assertIn("skipped beta: codex is not logged in", (run_dir / "log.txt").read_text())

    def test_a_resume_hands_a_saved_executor_that_cannot_run_within_its_provider(self):
        # gamma's harness is logged out, and only its harness: beta, on the same provider
        # and another harness, is marked first and takes the work
        self.cfg["models"]["gamma"]["harness"] = "codex"
        self.why["codex"] = "codex is not logged in"
        run_dir = self.root / "resumed"
        run_dir.mkdir()
        (run_dir / "task.md").write_text(
            "---\nrepo: none\nrounds: 1\n---\n# Fixture\n\n## Done when\n```bash\ntrue\n```\n")
        (run_dir / "log.txt").touch()
        workspace = self.root / "resume-work"
        workspace.mkdir()
        state = {"run_id": run_dir.name, "title": "Fixture", "state": "interrupted",
                 "verdict": None, "executor": "gamma", "reviewer": "alpha", "rounds": 1,
                 "round_summaries": [], "repo": None, "worktree": str(workspace),
                 "branch": None, "base": None, "base_sha": None, "scratch": True,
                 "no_merge": True, "findings": "", "workers": ["beta", "alpha", "gamma"]}
        record.save_state(run_dir, state)
        calls = []

        def fake(cfg, name, body, workspace, out_dir, role, session, env=None, limit=None, **_kw):
            calls.append(name)
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            text = ("VERDICT: PASS\n\n## Findings\n- none\n" if role.startswith("reviewer")
                    else "## Summary\nDone.")
            return 0, text, f"s-{name}", False
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        with patch.object(run.worker, "call", side_effect=submitting(fake)), \
                self.refused(usage.Readings(self.providers())), \
                patch.object(notify, "shaped", return_value=0), \
                redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            run.drive(self.cfg, run_dir, opts, run.logger(run_dir), prior=state)
        saved = record.read_state(run_dir)
        self.assertEqual((saved["executor"], saved["reviewer"]), ("beta", "alpha"))
        self.assertEqual(calls[0], "beta")
        self.assertIn("saved executor gamma cannot run: codex is not logged in",
                      (run_dir / "log.txt").read_text())

    def test_the_tick_never_hands_a_waiting_run_to_a_harness_that_cannot_run(self):
        # delta is marked, but its harness is logged out: the tick's resume of a run
        # waiting on a window picks the provider whose models can run
        self.cfg["models"]["delta"]["harness"] = "codex"
        self.why["codex"] = "codex is not logged in"
        run_dir = config.RUNS / "20260924-0000-waiting"
        run_dir.mkdir(parents=True)
        workspace = self.root / "waiting-work"
        workspace.mkdir()
        record.save_state(run_dir, {"run_id": run_dir.name, "state": "exhausted",
                                 "quota_dry": True, "executor": "alpha", "reviewer": "gamma",
                                 "worktree": str(workspace),
                                 "workers": ["alpha", "beta", "gamma", "delta"]})
        logs = []
        watch.resume_exhausted(self.cfg, usage.Readings(self.providers(a=100)),
                               dry_run=True, log=logs.append, now=self.now)
        self.assertIn(f"would resume {run_dir.name}: b window refilled", logs)
        self.assertFalse((run_dir / "log.txt").exists())
        # the pick that resumes it tells the run's own log what it skipped, once: the next
        # tick, still inside the resume's throttle, picks nothing and says nothing
        with patch.object(run, "spawn_bg") as spawn:
            for _ in range(2):
                watch.resume_exhausted(self.cfg, usage.Readings(self.providers(a=100)),
                                       log=logs.append, now=self.now)
        spawn.assert_called_once()
        lines = (run_dir / "log.txt").read_text().splitlines()
        self.assertEqual([line.split("] ", 1)[1] for line in lines],
                         ["skipped delta: codex is not logged in"])

    def test_a_quota_refusal_from_the_last_reviewer_resumes_after_refill(self):
        for kind in ("task", "task, its executor spent", "pr", "own-pr"):
            with self.subTest(kind=kind):
                lp = self.loop("alpha" if kind.startswith("task") else None, "gamma",
                               [] if kind == "own-pr" else ["alpha"])
                lp.state["reviewers"] = ["gamma"]
                if not kind.startswith("task"):
                    lp.state["review_pr"] = "https://github.com/acme/api/pull/7"
                if kind == "own-pr":
                    lp.state.update(own_pr=True, own_orchestrator="seat")
                record.save_state(lp.run_dir, lp.state)
                refusal = turns.RanDry("gamma", "b", 1, "usage limit reached", None,
                                     self.now + 3600, "usage limit reached", True)
                with patch.object(turns, "call_retrying", side_effect=refusal), \
                        patch.object(staffing, "collect_usage",
                                     return_value=usage.Readings(self.providers(b=100))), \
                        redirect_stderr(io.StringIO()):
                    with self.assertRaises(run.Exhausted) as parked:
                        run.review(lp, "Review the work.", None, "")
                run.park_exhausted(lp.state, parked.exception)
                record.save_state(lp.run_dir, lp.state)
                # the review waits on its reviewer alone: an executor whose window is spent
                # since has nothing left to do for it
                refilled = usage.Readings(self.providers(
                    b=10, **({"a": 100} if kind.endswith("spent") else {})))
                with patch.object(record, "run_dirs", return_value=[lp.run_dir]), \
                        patch.object(usage, "readiness", return_value=refilled), \
                        patch.object(run, "spawn_bg", return_value=0) as spawn:
                    watch.resume_exhausted(self.cfg, refilled, log=self.logs.append,
                                           now=self.now + 3601)
                self.assertEqual(spawn.call_count, 1,
                                 "a reviewer quota refusal must resume after refill")
                saved = record.read_state(lp.run_dir)
                self.assertTrue(saved["quota_dry"])
                self.assertEqual(saved["review_pending"]["round"], 1)
                self.assertEqual(saved["round_summaries"], [])

    def test_a_quota_refusal_of_the_verdict_ask_resumes_after_refill(self):
        # the first turn answers without a verdict, and the one extra ask is what the
        # provider refuses: a spent window all the same, never a second silence
        lp = self.loop("alpha", "gamma", ["alpha"])
        lp.state["reviewers"] = ["gamma"]
        record.save_state(lp.run_dir, lp.state)
        asked = []

        def fake(cfg, name, body, workspace, out_dir, role, session, env=None, limit=None, **_kw):
            asked.append(body)
            out = Path(out_dir)
            out.mkdir(parents=True, exist_ok=True)
            code, text = (1, "usage limit reached") if asked[1:] else (0, "I have read the diff.")
            (out / "final.md").write_text(text)
            (out / "stderr.log").write_text(text if code else "")
            return code, text, "review-session", False

        with patch.object(run.worker, "call", side_effect=fake), \
                patch.object(run.worker, "marked_pids", return_value=[]), \
                patch.object(run.worker.box, "leftovers", return_value=[]), \
                self.refused(usage.Readings(self.providers(b=100))), \
                patch.object(run.time, "sleep",
                             side_effect=AssertionError("quota waits on nothing")), \
                redirect_stderr(io.StringIO()):
            with self.assertRaises(run.Exhausted) as parked:
                run.review(lp, "Review the work.", None, "")
        self.assertEqual(len(asked), 2)
        self.assertTrue(asked[1].endswith(turns.NO_VERDICT_ASK))
        run.park_exhausted(lp.state, parked.exception)
        record.save_state(lp.run_dir, lp.state)
        refilled = usage.Readings(self.providers(b=10))
        with patch.object(record, "run_dirs", return_value=[lp.run_dir]), \
                patch.object(usage, "readiness", return_value=refilled), \
                patch.object(run, "spawn_bg", return_value=0) as spawn:
            watch.resume_exhausted(self.cfg, refilled, log=self.logs.append, now=self.now + 3601)
        self.assertEqual(spawn.call_count, 1,
                         "a quota refusal of the verdict ask must resume after refill")
        saved = record.read_state(lp.run_dir)
        self.assertTrue(saved["quota_dry"])
        self.assertNotIn("gave no verdict twice", saved["error"])
        self.assertEqual(saved["review_pending"]["round"], 1)
        self.assertEqual(saved["round_summaries"], [])

    def resumed_review(self, closed):
        """A finding, then a refused verdict ask that had said `done` or not, then the resume.

        The resumed session only says `done`, which closes the review it began.  The
        re-review after that saved verdict starts clean, though the host ended the loop the
        moment it was saved and the re-review parked before its own first turn.
        """
        lp = self.loop("alpha", "gamma", ["alpha"])
        lp.state["reviewers"] = ["gamma"]
        (lp.wt / "api.py").write_text("wrong answer\n")
        record.save_state(lp.run_dir, lp.state)
        turns, logged_out = [], []

        def fake(cfg, name, body, workspace, out_dir, role, session, env=None, limit=None, **_kw):
            if logged_out:
                raise run.worker.LoginExpired("claude", logged_out.pop())
            out = Path(out_dir)
            out.mkdir(parents=True, exist_ok=True)
            channel = hand_in.start(out, workspace, (env or {}).get(hand_in.CONTINUE), role=role)
            turns.append((session, len(hand_in.read(channel).findings)))
            with patch.dict(os.environ, {hand_in.ENV: channel}):
                if len(turns) == 1:
                    hand_in.main(["finding", "api.py:1", "wrong result", "breaks callers",
                                  "--run", "grep -n 'wrong answer' api.py; exit 7"])
                elif len(turns) > 2 or closed:
                    hand_in.main(["done"])
            code, text = (1, "usage limit reached") if len(turns) == 2 else (0, "Handed in.")
            (out / "final.md").write_text(text)
            (out / "stderr.log").write_text(text if code else "")
            (out / "session_id").write_text("review-session")
            return code, text, "review-session", False

        def reloaded():
            again = run.Loop(self.cfg, lp.run_dir, record.read_state(lp.run_dir), {},
                             self.logs.append, lp.wt, lp.body, [], "Fixture")
            again.rnd = 1
            return again

        save = run.Loop.save

        def stopped(loop):
            save(loop)
            if loop.state["verdict"]:
                raise record.StopRequested

        with patch.object(run.worker, "call", side_effect=fake), \
                patch.object(run.worker, "marked_pids", return_value=[]), \
                patch.object(run.worker.box, "leftovers", return_value=[]), \
                self.refused(usage.Readings(self.providers(b=100))), \
                redirect_stderr(io.StringIO()):
            with self.assertRaises(run.Exhausted) as parked:
                run.review(lp, "Review the work.", None, "")
            run.park_exhausted(lp.state, parked.exception)
            record.save_state(lp.run_dir, lp.state)
            with patch.object(run.Loop, "save", stopped), \
                    self.assertRaises(record.StopRequested):
                run.review(reloaded(), "Review the work.", None, "")
            resumed = reloaded()
            self.assertEqual(resumed.state["verdict"], "FAIL")
            self.assertEqual(resumed.state["round_summaries"][-1]["finding_count"], 1)
            logged_out.append("not logged in")
            with self.assertRaises(run.worker.LoginExpired):
                run.review(resumed, "Review the work.", None, "")
            self.assertEqual(run.review(resumed, "Review the work.", None, ""), "PASS")
        self.assertEqual(turns, [(None, 0), ("review-session", 1), ("review-session", 1),
                                 ("review-session", 0)])

    def test_a_review_resumed_after_its_park_keeps_the_finding_it_handed_in(self):
        self.resumed_review(closed=False)

    def test_a_review_parked_after_done_keeps_its_finding_until_a_verdict_is_recorded(self):
        # a `done` the refused turn handed in is no verdict: the loop never recorded one
        self.resumed_review(closed=True)

    def test_a_re_review_a_writer_left_pending_starts_clean(self):
        # landing writes a re-review's pending record before its first turn: the turn before
        # it on the session is the review whose verdict is recorded, and hands on nothing
        lp = self.loop("alpha", "gamma", ["alpha"])
        lp.state["reviewers"] = ["gamma"]
        (lp.wt / "api.py").write_text("wrong answer\n")
        record.save_state(lp.run_dir, lp.state)
        turns = []

        def fake(cfg, name, body, workspace, out_dir, role, session, env=None, limit=None, **_kw):
            out = Path(out_dir)
            out.mkdir(parents=True, exist_ok=True)
            channel = hand_in.start(out, workspace, (env or {}).get(hand_in.CONTINUE), role=role)
            turns.append(len(hand_in.read(channel).findings))
            with patch.dict(os.environ, {hand_in.ENV: channel}):
                if len(turns) == 1:
                    hand_in.main(["finding", "api.py:1", "wrong result", "breaks callers",
                                  "--run", "grep -n 'wrong answer' api.py; exit 7"])
                hand_in.main(["done"])
            (out / "final.md").write_text("Handed in.")
            (out / "session_id").write_text("review-session")
            return 0, "Handed in.", "review-session", False

        with patch.object(run.worker, "call", side_effect=fake), \
                patch.object(run.worker, "marked_pids", return_value=[]), \
                patch.object(run.worker.box, "leftovers", return_value=[]), \
                self.refused(usage.Readings(self.providers(b=100))), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(run.review(lp, "Review the work.", None, ""), "FAIL")
            lp.state["review_pending"] = {"round": lp.rnd, "summary": "", "record": False,
                                          "reason": "Re-review after the final check."}
            run.review(lp, "Review the work.", None, "")
        self.assertEqual(turns, [0, 0])

    def _git_repo(self, lp):
        lp.scratch = lp.state["scratch"] = False

        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=acme", "-c", "user.email=acme@example.com", *args],
                cwd=lp.wt, text=True).strip()

        git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "base")
        lp.state["base_sha"] = git("rev-parse", "HEAD")
        (lp.wt / "api.py").write_text("value = 1\n")
        git("add", "api.py")
        git("commit", "-qm", "build")
        lp.validation = gitcall.commit_identity(lp.wt)
        return git

    def test_landing_re_review_after_done_without_final_md_receives_changed_diff(self):
        lp = self.loop("alpha", "beta", ["alpha"])
        lp.state["reviewers"] = ["beta"]
        git = self._git_repo(lp)
        calls = []

        def fake_turn(cfg, name, body, workspace, out, role, session, env=None, **_kw):
            calls.append((name, session, body))
            out.mkdir(exist_ok=True)
            sid = session or "beta-session"
            (out / "session_id").write_text(sid)
            (out / "events.jsonl").write_text('{"type": "complete"}\n')
            channel = hand_in.start(out, workspace, (env or {}).get(hand_in.CONTINUE), role=role)
            with patch.dict(os.environ, {hand_in.ENV: channel}):
                hand_in.main(["done"])
            return 0, "", sid, False, False

        record.save_state(lp.run_dir, lp.state)
        with patch.object(matrix, "listed", return_value=([], {})), \
                patch.object(staffing, "collect_usage", return_value=self.providers()), \
                patch.object(worker, "turn", side_effect=fake_turn):
            self.assertEqual(roundloop.review(lp, "Build.", True, ""), "PASS")
            (lp.wt / "api.py").write_text("value = 2\n")
            git("commit", "-qam", "landing fix")
            lp.validation = gitcall.commit_identity(lp.wt)
            roundloop.pending_review(lp, "Re-review after the final check.")
            self.assertEqual(roundloop.review(lp, "Fixed at landing.", True, "", record=False), "PASS")

        self.assertEqual([(m, s) for m, s, _ in calls], [("beta", None), ("beta", "beta-session")])
        self.assertIn("+value = 2", calls[1][2])
        self.assertNotIn("Continue this turn and finish it", calls[1][2])
        self.assertIsNone(lp.state.get("resume_notice"))

    def test_resumed_review_after_done_without_final_md_keeps_session_and_finding(self):
        class HostCut(Exception):
            pass

        lp = self.loop("alpha", "beta", ["alpha"])
        lp.state["reviewers"] = ["beta"]
        (lp.wt / "api.py").write_text("value = 1\n")
        record.save_state(lp.run_dir, lp.state)
        received = []

        def fake_turn(cfg, name, body, workspace, out, role, session, env=None, **_kw):
            previous = (env or {}).get(hand_in.CONTINUE)
            received.append((session, bool(previous)))
            out.mkdir(exist_ok=True)
            sid = session or f"session-{len(received)}"
            (out / "session_id").write_text(sid)
            (out / "events.jsonl").write_text('{"type": "complete"}\n')
            channel = hand_in.start(out, workspace, previous, role=role)
            with patch.dict(os.environ, {hand_in.ENV: channel}):
                if len(received) == 1:
                    hand_in.main(["finding", "api.py:1", "Value is still one",
                                  "The task requires value two", "--run", "grep -qFx 'value = 2' api.py"])
                hand_in.main(["done"])
            return 0, "", sid, False, False

        with patch.object(matrix, "listed", return_value=([], {})), \
                patch.object(staffing, "collect_usage", return_value=self.providers()), \
                patch.object(worker, "turn", side_effect=fake_turn):
            with patch.object(prompts, "weigh_review", side_effect=HostCut), \
                    self.assertRaises(HostCut):
                roundloop.review(lp, "Build.", True, "")
            state = record.read_state(lp.run_dir)
            self.assertFalse(state.get("review_session"))
            reloaded = roundloop.Loop(lp.cfg, lp.run_dir, state, {}, self.logs.append, lp.wt,
                                      lp.body, [], lp.context)
            self.assertEqual(roundloop.resume_review(reloaded, verified=(True, "")), "FAIL")
        self.assertEqual(received, [(None, False), ("session-1", True)])

    def test_landing_re_review_repicked_reviewer_ignores_open_dir_from_earlier_landing_review(self):
        lp = self.loop("alpha", "beta", ["alpha"])
        lp.state["reviewers"] = ["beta", "delta"]
        git = self._git_repo(lp)
        calls = []

        def fake_turn(cfg, name, body, workspace, out, role, session, env=None, **_kw):
            calls.append((name, session, body))
            out.mkdir(exist_ok=True)
            sid = session or f"{name}-session"
            (out / "session_id").write_text(sid)
            (out / "events.jsonl").write_text('{"type": "complete"}\n')
            channel = hand_in.start(out, workspace, (env or {}).get(hand_in.CONTINUE), role=role)
            if name == "delta" and not any(m == "delta" for m, _, _ in calls[:-1]):
                (out / "pending").touch()
                raise turns.RanDry(name, "quota", 1, "", sid, self.now + 3600, "spent", True)
            with patch.dict(os.environ, {hand_in.ENV: channel}):
                hand_in.main(["done"])
            return 0, "", sid, False, False

        record.save_state(lp.run_dir, lp.state)
        with patch.object(matrix, "listed", return_value=([], {})), \
                patch.object(staffing, "collect_usage", return_value=self.providers()), \
                patch.object(worker, "turn", side_effect=fake_turn):
            self.assertEqual(roundloop.review(lp, "Build.", True, ""), "PASS")
            (lp.wt / "api.py").write_text("value = 2\n")
            git("commit", "-qam", "first landing fix")
            lp.validation = gitcall.commit_identity(lp.wt)
            roundloop.pending_review(lp, "Re-review after the first landing fix.")
            staffing.replace_reviewer(lp.state, "delta")
            lp.reviewer, lp.review_sid = lp.state["reviewer"], lp.state["review_session"]
            self.assertEqual(roundloop.review(lp, "First fix.", True, "", record=False), "PASS")
            self.assertEqual(lp.reviewer, "beta")
            (lp.wt / "api.py").write_text("value = 3\n")
            git("commit", "-qam", "second landing fix")
            validation = gitcall.commit_identity(lp.wt)
            roundloop.pending_review(lp, "Re-review after the second landing fix.")
            _, reviewer = staffing.resume_models(lp.cfg, self.providers(b=100), lp.state)
            self.assertEqual(reviewer, "delta")
            staffing.replace_reviewer(lp.state, reviewer)
            record.save_state(lp.run_dir, lp.state)
            reloaded = roundloop.Loop(lp.cfg, lp.run_dir, record.read_state(lp.run_dir), {},
                                      self.logs.append, lp.wt, lp.body, [], lp.context)
            reloaded.validation = validation
            self.assertEqual(roundloop.review(reloaded, "Second fix.", True, "", record=False), "PASS")

        reviewer, session, prompt = calls[-1]
        self.assertEqual((reviewer, session), ("delta", None))
        self.assertIn("+value = 3", prompt)
        self.assertNotIn("Continue this turn and finish it", prompt)

    def test_landing_re_review_after_target_conflict_receives_new_diff_not_killed_turn(self):
        lp = self.loop("alpha", "beta", ["alpha"])
        lp.scratch = lp.state["scratch"] = False
        lp.state.update(reviewers=["beta"], branch="feature", base="origin/main")
        lp.target = "main"

        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=acme", "-c", "user.email=acme@example.com",
                 "-c", "core.editor=true", *args],
                cwd=lp.wt, env={**os.environ, "GIT_EDITOR": "true"}, text=True).strip()

        git("init", "-q", "-b", "feature")
        (lp.wt / "api.py").write_text("value = 0\n")
        git("add", "api.py")
        git("commit", "-qm", "base")
        base = lp.state["base_sha"] = git("rev-parse", "HEAD")
        (lp.wt / "api.py").write_text("value = 1\n")
        git("commit", "-qam", "build")
        lp.validation = gitcall.commit_identity(lp.wt)
        seen = []

        def fake_turn(cfg, name, body, workspace, out, role, session, env=None, **_kw):
            out.mkdir(exist_ok=True)
            sid = session or f"{name}-session"
            (out / "session_id").write_text(sid)
            (out / "events.jsonl").write_text('{"type": "complete"}\n')
            channel = hand_in.start(out, workspace, (env or {}).get(hand_in.CONTINUE), role=role)
            answer = ""
            if role.startswith("reviewer"):
                seen.append(body)
                if len(seen) == 1:
                    answer = "I reviewed the build."
                    (out / "final.md").write_text(answer)
                if len(seen) == 2:
                    (out / "pending").touch()
                    raise turns.Killed("host ended the review", sid)
            else:
                (lp.wt / "api.py").write_text("value = 3\n")
                git("add", "api.py")
                git("rebase", "--continue")
            with patch.dict(os.environ, {hand_in.ENV: channel}):
                hand_in.main(["done"])
            return 0, answer, sid, False, False

        def verified(loop):
            loop.validation = gitcall.commit_identity(loop.wt)
            return True, ""

        record.save_state(lp.run_dir, lp.state)
        with patch.object(matrix, "listed", return_value=([], {})), \
                patch.object(staffing, "collect_usage", return_value=self.providers()), \
                patch.object(worker, "turn", side_effect=fake_turn), \
                patch.object(roundloop, "released_gate_turn", nullcontext), \
                patch.object(roundloop, "verify_work", side_effect=verified), \
                patch.object(gitcall, "fetch", return_value=(0, "")):
            self.assertEqual(roundloop.review(lp, "Build.", True, ""), "PASS")
            (lp.wt / "api.py").write_text("value = 2\n")
            git("commit", "-qam", "landing fix")
            git("reset", "--soft", base)
            git("commit", "-qm", "repair")
            lp.validation = gitcall.commit_identity(lp.wt)
            roundloop.pending_review(lp, "Re-review after the final check.")
            with self.assertRaises(turns.Killed):
                roundloop.review(lp, "Landing fix.", True, "", record=False)
            self.assertIn("+value = 2", seen[1])
            git("checkout", "-qb", "target", base)
            (lp.wt / "api.py").write_text("value = 9\n")
            git("commit", "-qam", "advance target")
            git("update-ref", "refs/remotes/origin/main", "HEAD")
            git("checkout", "-q", "feature")
            self.assertTrue(roundloop.integrate(lp, "origin/main"))

        self.assertIn("+value = 3", seen[-1])
        self.assertNotIn("Continue this turn and finish it", seen[-1])

    def test_interrupted_landing_re_review_keeps_findings_across_rebase_and_unrelated_conflict(self):
        for conflict in (False, True):
            with self.subTest(conflict=conflict):
                lp = self.loop("alpha", "beta", ["alpha"])
                lp.run_dir = self.root / f"run-keep-{int(conflict)}"
                lp.wt = self.root / f"work-keep-{int(conflict)}"
                lp.run_dir.mkdir()
                lp.wt.mkdir()
                lp.round_dir.mkdir()
                lp.scratch = lp.state["scratch"] = False
                lp.state.update(reviewers=["beta"], branch="feature", base="origin/main",
                                worktree=str(lp.wt))
                lp.target = "main"

                def git(*args):
                    return subprocess.check_output(
                        ["git", "-c", "user.name=acme", "-c", "user.email=acme@example.com", *args],
                        cwd=lp.wt, env={**os.environ, "GIT_EDITOR": "true"}, text=True).strip()

                git("init", "-q", "-b", "feature")
                git("config", "user.name", "acme")
                git("config", "user.email", "acme@example.com")
                if conflict:
                    (lp.wt / "config.txt").write_text("baseline\n")
                    git("add", "config.txt")
                    git("commit", "-qm", "base")
                else:
                    git("commit", "-q", "--allow-empty", "-m", "base")
                base = lp.state["base_sha"] = git("rev-parse", "HEAD")
                (lp.wt / "api.py").write_text("value = 1\n")
                git("add", "api.py")
                git("commit", "-qm", "build")
                lp.validation = gitcall.commit_identity(lp.wt)
                calls = []

                def fake_turn(cfg, name, body, workspace, out, role, session, env=None, **_kw):
                    if role == "fixer":
                        out.mkdir(exist_ok=True)
                        (lp.wt / "config.txt").write_text("resolved\n")
                        git("add", "config.txt")
                        git("rebase", "--continue")
                        channel = hand_in.start(out, workspace, role=role)
                        with patch.dict(os.environ, {hand_in.ENV: channel}):
                            hand_in.main(["done"])
                        return 0, "Conflict resolved.", "fixer-session", False, False
                    previous = (env or {}).get(hand_in.CONTINUE)
                    calls.append((session, bool(previous), body))
                    out.mkdir(exist_ok=True)
                    sid = session or "beta-session"
                    (out / "session_id").write_text(sid)
                    (out / "events.jsonl").write_text('{"type": "complete"}\n')
                    channel = hand_in.start(out, workspace, previous, role=role)
                    with patch.dict(os.environ, {hand_in.ENV: channel}):
                        if len(calls) == 2:
                            hand_in.main(["finding", "api.py:1", "Value was changed to two",
                                          "Landing must retain the required value of one",
                                          "--run", "grep -qFx 'value = 1' api.py"])
                            (out / "pending").touch()
                            raise turns.Killed("host ended the review", sid)
                        hand_in.main(["done"])
                    answer = "I reviewed the build."
                    (out / "final.md").write_text(answer)
                    return 0, answer, sid, False, False

                def verified(loop):
                    loop.validation = gitcall.commit_identity(loop.wt)
                    return True, ""

                record.save_state(lp.run_dir, lp.state)
                with patch.object(matrix, "listed", return_value=([], {})), \
                        patch.object(staffing, "collect_usage", return_value=self.providers()), \
                        patch.object(worker, "turn", side_effect=fake_turn), \
                        patch.object(roundloop, "released_gate_turn", nullcontext), \
                        patch.object(roundloop, "verify_work", side_effect=verified), \
                        patch.object(roundloop, "fix_after_failed_review", return_value=False), \
                        patch.object(gitcall, "fetch", return_value=(0, "")):
                    self.assertEqual(roundloop.review(lp, "Build.", True, ""), "PASS")
                    (lp.wt / "api.py").write_text("value = 2\n")
                    if conflict:
                        (lp.wt / "config.txt").write_text("branch change\n")
                    git("commit", "-qam", "landing fix")
                    lp.validation = gitcall.commit_identity(lp.wt)
                    roundloop.pending_review(lp, "Re-review after the final check.")
                    with self.assertRaises(turns.Killed):
                        roundloop.review(lp, "Landing fix.", True, "", record=False)

                    git("checkout", "-qb", "target", base)
                    if conflict:
                        (lp.wt / "config.txt").write_text("target change\n")
                        git("commit", "-qam", "advance target with a conflict")
                    else:
                        git("commit", "-q", "--allow-empty", "-m", "advance target")
                    git("update-ref", "refs/remotes/origin/main", "HEAD")
                    git("checkout", "-q", "feature")
                    resumed = roundloop.Loop(lp.cfg, lp.run_dir, record.read_state(lp.run_dir), {},
                                             self.logs.append, lp.wt, lp.body, [], lp.context)
                    self.assertFalse(roundloop.integrate(resumed, "origin/main"))
                    self.assertEqual(resumed.state["verdict"], "FAIL")

                self.assertTrue(calls[-1][1])
                self.assertIn("+value = 2", calls[-1][2])
                self.assertNotIn("Continue this turn and finish it", calls[-1][2])

    def test_landing_re_review_resumes_its_own_cut_off_turn_and_keeps_pending_done_open(self):
        lp = self.loop("alpha", "beta", ["alpha"])
        lp.state["reviewers"] = ["beta"]
        git = self._git_repo(lp)
        calls = []

        def fake_turn(cfg, name, body, workspace, out, role, session, env=None, **_kw):
            calls.append((name, session, body))
            out.mkdir(exist_ok=True)
            sid = session or "beta-session"
            (out / "session_id").write_text(sid)
            (out / "events.jsonl").write_text('{"type": "complete"}\n')
            channel = hand_in.start(out, workspace, (env or {}).get(hand_in.CONTINUE), role=role)
            with patch.dict(os.environ, {hand_in.ENV: channel}):
                hand_in.main(["done"])
            return 0, "", sid, False, False

        record.save_state(lp.run_dir, lp.state)
        with patch.object(matrix, "listed", return_value=([], {})), \
                patch.object(staffing, "collect_usage", return_value=self.providers()), \
                patch.object(worker, "turn", side_effect=fake_turn):
            self.assertEqual(roundloop.review(lp, "Build.", True, ""), "PASS")
            (lp.wt / "api.py").write_text("value = 2\n")
            git("commit", "-qam", "landing fix")
            lp.validation = gitcall.commit_identity(lp.wt)
            # Simulate a landing re-review whose own attempt was killed after handing in done.
            roundloop.pending_review(lp, "Re-review after the final check.")
            lp.state["review_pending"]["since"] = str(lp.round_dir / "reviewer")
            cut = lp.round_dir / "reviewer-attempt2"
            cut.mkdir()
            (cut / "session_id").write_text("beta-session")
            (cut / "pending").touch()
            channel = hand_in.start(cut, lp.wt, role="reviewer")
            with patch.dict(os.environ, {hand_in.ENV: channel}):
                hand_in.main(["done"])
            self.assertEqual(turns.open_turn(lp.round_dir, "reviewer"), ("resume", "beta-session"))
            self.assertEqual(roundloop.review(lp, "Fixed at landing.", True, "", record=False), "PASS")

        self.assertIn("Continue this turn and finish it", calls[1][2])
        self.assertEqual(calls[1][1], "beta-session")

    def test_landing_re_review_replacement_ignores_stale_open_dir_from_earlier_review(self):
        lp = self.loop("alpha", "seat", ["alpha"])
        lp.state["reviewers"] = ["seat", "beta"]
        git = self._git_repo(lp)
        calls = []

        def fake_turn(cfg, name, body, workspace, out, role, session, env=None, **_kw):
            calls.append((name, session, body))
            out.mkdir(exist_ok=True)
            sid = session or f"{name}-session"
            (out / "session_id").write_text(sid)
            (out / "events.jsonl").write_text('{"type": "complete"}\n')
            channel = hand_in.start(out, workspace, (env or {}).get(hand_in.CONTINUE), role=role)
            with patch.dict(os.environ, {hand_in.ENV: channel}):
                hand_in.main(["done"])
            return 0, "", sid, False, False

        record.save_state(lp.run_dir, lp.state)
        with patch.object(matrix, "listed", return_value=([], {})), \
                patch.object(worker, "turn", side_effect=fake_turn):
            with patch.object(staffing, "collect_usage", return_value=self.providers(b=100)):
                self.assertEqual(roundloop.review(lp, "Build.", True, ""), "PASS")
            # An unfinished/refused reviewer-beta directory left over from the earlier review.
            stale = lp.round_dir / "reviewer-beta"
            stale.mkdir()
            (stale / "session_id").write_text("stale-beta-session")
            (stale / "pending").touch()
            (lp.wt / "api.py").write_text("value = 2\n")
            git("commit", "-qam", "landing fix")
            lp.validation = gitcall.commit_identity(lp.wt)
            roundloop.pending_review(lp, "Re-review after the final check.")
            with patch.object(staffing, "collect_usage", return_value=self.providers(b=10)):
                self.assertEqual(roundloop.review(lp, "Fixed at landing.", True, "", record=False), "PASS")

        self.assertEqual([(m, s) for m, s, _ in calls], [("seat", None), ("beta", None)])
        self.assertIn("+value = 2", calls[1][2])
        self.assertNotIn("Continue this turn and finish it", calls[1][2])

    def test_a_tick_no_run_waits_on_asks_no_harness(self):
        # asking runs each harness's `auth`: a pass with nothing to pick asks nobody
        watch.resume_exhausted(self.cfg, usage.Readings(self.providers()),
                               log=self.logs.append, now=self.now)
        usage.harness_unready.assert_not_called()

    def test_a_stall_handover_logs_its_skips_in_the_run(self):
        # a stalled worker turn is handed over by the tick; delta, marked and logged out, is
        # passed over, and the run's own log -- not the tick's -- says so
        self.cfg["models"]["delta"]["harness"] = "codex"
        self.why["codex"] = "codex is not logged in"
        run_dir = config.RUNS / "20260924-0000-stalled"
        run_dir.mkdir(parents=True)
        record.save_state(run_dir, {"run_id": run_dir.name, "state": "running", "pid": 4242,
                                 "executor": "alpha", "reviewer": "gamma", "round_summaries": [],
                                 "stalls": [{"time": 0, "round": 1, "step": "executor turn",
                                             "action": "killed step"}],
                                 "workers": ["alpha", "beta", "gamma", "delta"]})
        logs = []
        with patch.object(usage, "collect",
                          return_value=usage.Readings(self.providers(a=50))), \
                patch.object(record, "process_active", return_value=True), \
                patch.object(host, "frozen_cgroup", return_value=None), \
                patch.object(watch, "stall_clock", return_value=0), \
                patch.object(watch, "step_for_run",
                             return_value=("worker", "executor turn", 4243, ["claude"])), \
                patch.object(watch, "stop_run_scope", return_value=True), \
                patch.object(watch, "launch_resume") as resume:
            watch.recover_runs(self.cfg, log=logs.append, now=self.now)
        resume.assert_called_once()
        self.assertEqual(record.read_state(run_dir)["executor"], "beta")
        text = (run_dir / "log.txt").read_text()
        self.assertEqual(text.count("skipped delta: codex is not logged in"), 1)
        self.assertFalse([line for line in logs if line.startswith("skipped")])

    def test_an_empty_eligible_list_parks_exhausted(self):
        # the run's list holds only one provider's models and that provider refuses: the
        # run parks exhausted with the reason and borrows nobody from the wider seat
        self.cfg["models"]["beta"]["provider"] = "a"
        run_dir = self.root / "parked"
        run_dir.mkdir()
        (run_dir / "task.md").write_text(
            "---\nrepo: none\nrounds: 1\n---\n# Fixture\n\n## Done when\n```bash\ntrue\n```\n")
        (run_dir / "log.txt").touch()
        workspace = self.root / "park-work"
        workspace.mkdir()
        state = {"run_id": run_dir.name, "title": "Fixture", "state": "exhausted",
                 "verdict": None, "executor": "alpha", "reviewer": "beta", "rounds": 1,
                 "round_summaries": [], "repo": None, "worktree": str(workspace),
                 "branch": None, "base": None, "base_sha": None, "scratch": True,
                 "no_merge": True, "findings": "", "workers": ["alpha", "beta"],
                 "error": "every provider is out of budget"}
        record.save_state(run_dir, state)
        calls, fake = self.turn({"alpha": (1, "usage limit reached", "s", False),
                                 "beta": (1, "usage limit reached", "s", False)})
        sent = []
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        with patch.object(run.worker, "call", side_effect=fake), \
                self.refused(self.providers()), \
                patch.object(run.time, "sleep"), \
                patch.object(notify, "shaped",
                             side_effect=lambda *a, **k: sent.append((a, k)) or 0), \
                redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            self.assertEqual(run.drive(self.cfg, run_dir, opts, run.logger(run_dir),
                                       prior=state), 1)
        saved = record.read_state(run_dir)
        self.assertEqual(saved["state"], "exhausted")
        self.assertIn("no other provider can execute", saved["error"])
        self.assertTrue(saved["quota_dry"])
        self.assertEqual(calls, ["alpha"])
        self.assertEqual(sent, [])

    def test_a_handover_repicks_the_pair_as_one(self):
        # the 2026-09-22 repro in miniature: a refusal with the reviewer's own model the next
        # marked. Keeping the reviewer would hand the work to a later mark; both roles are
        # re-picked instead, so the first legal pair runs
        lp = self.loop("alpha", "gamma", ["alpha", "gamma", "delta"])
        lp.review_sid = "saved-review"
        with patch.object(staffing, "collect_usage", return_value=self.providers()), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(staffing.hand_executor(lp, "ran dry", "refused", set()), "gamma")
        self.assertEqual((lp.executor, lp.reviewer), ("gamma", "delta"))
        self.assertIsNone(lp.review_sid)
        self.assertTrue(any("reviewer re-picked for executor gamma: gamma -> delta"
                            in line for line in self.logs), self.logs)


if __name__ == "__main__":
    unittest.main()
