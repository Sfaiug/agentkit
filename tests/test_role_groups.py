"""Role selections survive every pick; all homes, meters, harnesses and turns are fake."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
import os
import shutil
import unittest
from unittest.mock import patch

import test_worker_list as fixtures
from fixtures.hand_in import smoke, submitting
from agentkit import (box, config, gate, gc, gitcall, matrix, nightly, roundloop, run,
                      staffing, status, transitions, turns, usage, watch)
from agentkit import record as run_record

@contextmanager
def patched_on_both(first, second, name, **kw):
    """One patch for a name both modules read, run's own code and the leaf's; yields run's."""
    with patch.object(first, name, **kw) as mock, patch.object(second, name, **kw):
        yield mock



class RoleGroups(unittest.TestCase):
    # Reuse the offline sandbox, not its tests: it also clears the hosting run's markers.
    setUp = fixtures.WorkerList.setUp
    providers = fixtures.WorkerList.providers
    loop = fixtures.WorkerList.loop
    turn = fixtures.WorkerList.turn
    refused = fixtures.WorkerList.refused

    def groups(self, workers=("alpha", "beta"), reviewers=("gamma", "delta")):
        self.wide.update(workers=list(workers), reviewers=list(reviewers))
        self.cfg["defaults"].update(workers=list(workers), reviewers=list(reviewers))

    def pick(self, executor=None, reviewer=None, **kwargs):
        return run.pick_models(self.cfg, self.providers(a=30, b=10, c=0),
                               executor, reviewer, self.logs.append, **kwargs)

    def capture(self, name="fixture", job_id=None):
        directory = config.RUNS / name
        directory.mkdir()
        with patch.object(run, "redress_seat"), \
                patch.object(run, "history_start"), patch.object(gate, "claim_slot"):
            run.capture_launch(directory, cfg=self.cfg, job_id=job_id)
        return directory, run_record.read_state(directory)

    def test_defaults_and_session_round_trip_without_adding_an_omitted_field(self):
        config.save(self.cfg)
        before = (config.HOME / config.CONFIG_NAME).read_bytes()
        loaded = config.load()
        self.assertNotIn("reviewers", loaded["defaults"])
        config.save(loaded)
        self.assertEqual((config.HOME / config.CONFIG_NAME).read_bytes(), before)
        old = config.save_session(self.cfg, "old", "seat", ["alpha", "beta"])
        self.assertNotIn("reviewers", old)
        self.groups()
        config.save(self.cfg, self.cfg["defaults"])       # as a creation writes them
        self.assertEqual(config.load()["defaults"]["reviewers"], ["gamma", "delta"])
        config.save_session(self.cfg, "new", "seat", ["alpha"], {"reviewers": ["delta"]})
        self.assertEqual(config.load_session(self.cfg, "new")["reviewers"], ["delta"])
        for name, extra in (("named", {}), ("unnamed", {"unnamed": True}),
                            ("automatic", {"conversation": "fixture"})):
            config.save_session(self.cfg, name, "seat", ["alpha"], extra)
            self.assertEqual(config.load_session(self.cfg, name)["reviewers"], ["gamma", "delta"])
        with patch.object(config, "active_session", return_value=old):
            self.assertEqual(config.reviewers(self.cfg), ["alpha", "beta"])
        with patch.object(config, "active_session", return_value=None):
            self.assertEqual(config.reviewers(self.cfg), ["gamma", "delta"])

    def test_no_reviewer_is_kept_in_both_records(self):
        config.save(self.cfg)
        path = config.HOME / config.CONFIG_NAME
        path.write_text(path.read_text().replace("[defaults]", "[defaults]\nreviewers = []"))
        self.assertEqual(config.load()["defaults"]["reviewers"], [])      # new seats' none
        record = {"orchestrator": "seat", "workers": ["alpha"], "reviewers": []}
        config.session_path("none").write_text(json.dumps(record))
        self.assertEqual(config.load_session(self.cfg, "none")["reviewers"], [])
        self.assertEqual(config.save_session(self.cfg, "none", "seat", ["alpha"],
                                             {"reviewers": []})["reviewers"], [])

    def test_invalid_reviewers_are_rejected_in_both_records(self):
        config.save(self.cfg)
        path = config.HOME / config.CONFIG_NAME
        original = path.read_text()
        for bad in (None, "alpha", ["missing"], ["alpha", "alpha"], [3], [{}]):
            with self.subTest(reviewers=bad):
                if bad is not None:  # TOML has no null; each of these is valid TOML.
                    path.write_text(original.replace(
                        "[defaults]", f"[defaults]\nreviewers = {json.dumps(bad)}"))
                    if bad == ["missing"]:    # a model removed since the creation: passed over
                        self.assertNotIn("missing", config.load()["defaults"]["reviewers"])
                    else:
                        with self.assertRaisesRegex(config.Error, r"\[defaults\].reviewers"):
                            config.load()
                record = {"orchestrator": "seat", "workers": ["alpha"], "reviewers": bad}
                config.session_path("bad").write_text(json.dumps(record))
                if bad == ["missing"]:    # a model removed since: passed over, as in [defaults]
                    self.assertNotIn("missing",
                                     config.load_session(self.cfg, "bad")["reviewers"])
                    with self.assertRaises(config.Error):
                        config.save_session(self.cfg, "bad", "seat", ["alpha"], {"reviewers": bad})
                else:
                    with self.assertRaises(config.Error):
                        config.load_session(self.cfg, "bad")
                    with self.assertRaises(config.Error):
                        config.save_session(self.cfg, "bad", "seat", ["alpha"], {"reviewers": bad})

    def test_new_seats_with_no_reviewer_leave_a_run_outside_any_seat_as_where_none_is_named(self):
        night = self.root / "night"
        night.mkdir()
        with patch.object(config, "active_session", return_value=None):
            for workers in (["alpha", "beta"], []):    # none: the first model builds
                bound = []
                for none in ({}, {"reviewers": []}):
                    config.save(self.cfg, {"orchestrator": "seat", "workers": workers, **none})
                    self.cfg = config.load()
                    name = f"{len(workers)}-{len(none)}"
                    states = [self.capture(f"{name}-{job}", job)[1] for job in (None, "batch")]
                    with patch.object(config, "load", return_value=self.cfg), \
                            patch.object(nightly.handback, "free_run_dir",
                                         return_value=night / name), \
                            patch.object(run, "launch_policy", return_value={"review_rounds": 3}), \
                            patch.object(run, "already_under_way", return_value=[]), \
                            patch.object(run, "launch_for_seat") as launch:
                        nightly._start(night, "night", ["check.sh"], "false")
                    bound.append(([(state.get("workers"), state.get("reviewers"))
                                   for state in states], config.reviewers(self.cfg),
                                  config.role_groups(self.cfg), config.pair_marks(self.cfg),
                                  launch.call_args.args[1]))
                with self.subTest(workers=workers):
                    self.assertEqual(bound[1], bound[0])

    def test_removed_models_leave_valid_explicit_defaults(self):
        self.groups(reviewers=("delta",))
        config.remove_model(self.cfg, "delta")
        config.save(self.cfg)
        self.assertEqual(config.load()["defaults"]["reviewers"], ["seat"])

    def test_each_group_keeps_its_order_marked_and_the_reviewer_is_another_model(self):
        self.groups()
        self.assertEqual(self.pick(), ("alpha", "gamma"))
        self.assertEqual(usage.pick_order(self.cfg, self.providers(), role="reviewer"),
                         ["gamma", "delta"])
        # The executor's own model is the one reviewer that comes last: beta reviews alpha.
        self.wide["reviewers"] = ["alpha", "beta"]
        self.assertEqual(self.pick(), ("alpha", "beta"))
        # A reviewer on another provider beats the executors' order: alpha executes, though beta
        # is marked first, so gamma, on beta's provider, reviews another provider's work.
        self.wide.update(workers=["beta", "alpha"], reviewers=["gamma"])
        self.assertEqual(self.pick(), ("alpha", "gamma"))
        self.cfg["models"]["gamma"]["reviews_own_provider"] = False
        self.assertEqual(self.pick(), ("alpha", "gamma"))

    def test_overlapping_groups_prefer_another_company_over_self_review(self):
        self.groups(workers=("beta", "alpha"), reviewers=("beta",))
        self.assertEqual(self.pick(), ("alpha", "beta"))
        self.assertEqual(self.pick(reviewer="beta"), ("alpha", "beta"))
        self.cfg["models"]["alpha"].update(provider="b", model="beta")
        self.assertEqual(self.pick(), ("beta", "beta"))

    def test_explicit_models_stay_in_their_groups_even_on_resume_or_without_a_seat(self):
        self.groups()
        for session in (self.wide, None):
            with patch.object(config, "active_session", return_value=session):
                for resuming in (False, True):
                    for executor, reviewer, role in (("delta", None, "worker"),
                                                      (None, "alpha", "reviewer"),
                                                      ("seat", "gamma", "worker")):
                        with self.subTest(session=session, resuming=resuming, role=role):
                            with self.assertRaisesRegex(config.Error, f"not a {role}") as error:
                                self.pick(executor, reviewer, resuming=resuming)
                            self.assertNotIn("\n", str(error.exception))

    def test_empty_group_names_its_side_but_spent_groups_wait(self):
        self.groups(workers=("beta",), reviewers=("gamma",))
        self.assertIsNone(staffing.pair_refusal(self.cfg, self.providers(b=100), None))
        self.cfg["models"]["gamma"]["reviews_own_provider"] = False
        self.assertIsNone(staffing.pair_refusal(self.cfg, self.providers(), None))
        self.cfg["models"]["gamma"]["reviews_own_provider"] = True
        readings = usage.Readings(self.providers())
        self.cfg["models"]["gamma"]["harness"] = "codex"
        self.why["codex"] = "codex is not logged in"
        readings = usage.readiness(self.cfg, readings)
        self.assertEqual(staffing.pair_refusal(self.cfg, readings, None),
                         "none of the reviewers gamma can run here "
                         "(gamma: codex is not logged in); log in to another harness "
                         "or add another model to the groups")

    def test_launch_freezes_session_and_standalone_default_groups(self):
        self.groups()
        for seat in ("wide", ""):
            with patch.dict(os.environ, {"AGENTKIT_SESSION": seat}), \
                    patch.object(config, "active_session",
                                 return_value=self.wide if seat else None):
                directory, state = self.capture(seat or "defaults")
                self.assertEqual(state["workers"], ["alpha", "beta"])
                self.assertEqual(state["reviewers"], ["gamma", "delta"])
            self.cfg["defaults"]["reviewers"] = ["seat"]
            self.wide["reviewers"] = ["seat"]
            self.assertEqual(staffing.run_reviewers(self.cfg, state), ["gamma", "delta"])
            self.groups()
        legacy = {"workers": ["alpha", "beta"], "launched_session": "wide"}
        self.assertEqual(staffing.run_reviewers(self.cfg, legacy), ["alpha", "beta"])

    def test_legacy_launch_receipt_omits_reviewers(self):
        for seat in ("wide", ""):
            with patch.dict(os.environ, {"AGENTKIT_SESSION": seat}):
                _, state = self.capture(seat or "defaults")
            self.assertNotIn("reviewers", state)
            self.assertEqual("workers" in state, bool(seat))

    def test_legacy_unbound_explicit_and_saved_models_ignore_default_worker_changes(self):
        lp = self.loop("gamma", "delta", ["gamma", "delta"])
        lp.state.pop("workers")
        lp.state.update(title="Legacy", no_merge=True, branch=None, base_sha=None)
        task = lp.run_dir / "task.md"
        task.write_text("---\nrepo: none\nrounds: 1\n---\n# Legacy\n\n"
                        "## Done when\n```bash\ntrue\n```\n")
        self.cfg["defaults"]["workers"] = ["alpha", "beta"]
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        with patch.object(config, "active_session", return_value=None), \
                patch.object(run, "rounds"), \
                patch.object(gc, "disk_pressure", return_value=False), \
                patched_on_both(run, staffing, "collect_usage", return_value=self.providers()), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(self.pick("gamma", "delta"), ("gamma", "delta"))
            self.assertIsNone(staffing.pair_refusal(self.cfg, self.providers(), None, "gamma", "delta"))
            run_record.save_state(lp.run_dir, lp.state)
            self.assertEqual(run.preset_models(
                self.cfg, {**opts, "--exec": "gamma", "--review": "delta"},
                self.logs.append, lp.run_dir), ("gamma", "delta"))
            state = run.loop(self.cfg, lp.run_dir, task, opts, self.logs.append, prior=lp.state)
            self.assertEqual(state["executor"], "gamma")
            self.assertNotIn("workers", state)
            self.assertNotIn("reviewers", state)

    def test_legacy_review_flag_alone_steps_past_its_own_model(self):
        self.cfg["defaults"]["workers"] = ["delta", "alpha", "beta", "gamma"]
        with patch.object(config, "active_session", return_value=None):
            self.assertEqual(self.pick(reviewer="delta"), ("alpha", "delta"))

    def test_legacy_task_review_override_names_the_sessions_workers(self):
        self.wide["workers"] = ["alpha", "beta"]
        with patch.dict(os.environ, {"AGENTKIT_SESSION": "wide"}):
            directory, _ = self.capture()
        task = directory / "task.md"
        task.write_text("---\nrepo: none\nrounds: 1\n---\n# Legacy\n\n"
                        "## Done when\n```bash\ntrue\n```\n")
        opts = {"--rounds": None, "--exec": None, "--review": "delta", "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        message = "'delta' is not a worker of session 'wide'"
        with patched_on_both(run, staffing, "collect_usage", return_value=self.providers()), \
                patch.object(gc, "disk_pressure", return_value=False), \
                patch.object(run, "refused"), redirect_stdout(io.StringIO()):
            for pick in (lambda: self.pick(reviewer="delta"),
                         lambda: run.loop(self.cfg, directory, task, opts, self.logs.append),
                         lambda: run.preset_models(self.cfg, opts, self.logs.append, directory)):
                with self.assertRaises(config.Error) as error:
                    pick()
                self.assertEqual(str(error.exception), message)

    def test_status_and_preflight_show_saved_reviewers_only_when_present(self):
        for separate in (False, True):
            if separate:
                self.groups()
            directory, state = self.capture(f"status-{separate}")
            (directory / "task.md").write_text(
                "---\nrepo: none\nrounds: 1\n---\n# Status\n\n"
                "## Done when\n```bash\ntrue\n```\n")
            opts = {"--review-pr": None, "--no-merge": True, "--no-worktree": True}
            with redirect_stdout(io.StringIO()):
                run.preflight(directory, opts, run.logger(directory))
            with patch.object(status, "alive_line", return_value=""):
                details = "\n".join(status.status_details(directory, state))
            for output in ((directory / "log.txt").read_text(), details):
                if separate:
                    self.assertIn("workers: alpha, beta", output)
                    self.assertIn("reviewers: gamma, delta", output)
                else:
                    self.assertNotIn("reviewers:", output)

    def test_background_preset_uses_frozen_groups_and_allows_a_self_review_pair(self):
        self.groups(workers=("alpha",), reviewers=("gamma",))
        directory, state = self.capture()
        self.groups()
        opts = {"--exec": None, "--review": None}
        with patched_on_both(run, staffing, "collect_usage", return_value=self.providers()):
            self.assertEqual(run.preset_models(self.cfg, opts, self.logs.append, directory),
                             ("alpha", "gamma"))
            self.cfg["models"]["gamma"].update(provider="a", model="alpha")
            with patch.object(run, "refused") as refused:
                self.assertEqual(run.preset_models(self.cfg, opts, self.logs.append, directory),
                                 ("alpha", "gamma"))
            refused.assert_not_called()

    def test_handover_and_refusal_keep_each_role_in_its_own_group(self):
        self.groups()
        lp = self.loop("alpha", "gamma", ["alpha", "beta"])
        lp.state["reviewers"] = ["gamma", "delta"]
        with patched_on_both(run, staffing, "collect_usage", return_value=self.providers(c=0)):
            self.assertEqual(staffing.handover_executor(lp.state, self.cfg, "stalled"), "beta")
            self.assertEqual(lp.state["reviewer"], "delta")
            self.assertEqual(staffing.hand_executor(lp, "refused", "transport", set()), "beta")
            self.assertEqual(lp.reviewer, "delta")
        lp.executor = "alpha"
        calls, fake = self.turn({"alpha": (1, "usage limit reached", "old", False)})
        with patch.object(run.worker, "call", side_effect=fake), \
                self.refused(self.providers(c=0)), \
                patch.object(run.time, "sleep"), redirect_stderr(io.StringIO()):
            self.assertEqual(run.execute(lp, "fixer", "Fix it.", "fixer"), "## Summary\nDone.")
        self.assertEqual(calls, ["alpha", "beta"])
        self.assertEqual(lp.reviewer, "delta")

    def test_first_pick_and_resume_use_the_snapshot_for_review(self):
        self.groups(workers=("alpha", "beta"), reviewers=("gamma", "delta"))
        directory, _ = self.capture()
        task = directory / "task.md"
        task.write_text("---\nrepo: none\nrounds: 1\n---\n# Fix API\n\n"
                        "## Done when\n```bash\ntrue\n```\n")
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        self.groups(workers=("seat",), reviewers=("seat",))
        with patch.object(run, "rounds") as rounds, \
                patch.object(gc, "disk_pressure", return_value=False), \
                patch.object(run, "collect_usage", return_value=self.providers(c=0)) as collect, patch.object(staffing, "collect_usage", return_value=self.providers(c=0)), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            state = run.loop(self.cfg, directory, task, opts, self.logs.append)
            self.assertEqual((state["executor"], state["reviewer"]), ("alpha", "gamma"))
            collect.return_value = self.providers(a=100, c=0)
            state = run.loop(self.cfg, directory, task, opts, self.logs.append, prior=state)
            self.assertEqual((state["executor"], state["reviewer"]), ("beta", "delta"))

    def test_tick_repicks_with_both_saved_groups_after_quota_or_transport_failure(self):
        for quota in (True, False):
            with self.subTest(quota=quota):
                directory = config.RUNS / f"20260928-0000-recovery-{quota}"
                directory.mkdir()
                state = {"run_id": directory.name, "state": "exhausted", "executor": "alpha",
                         "reviewer": "gamma", "worktree": str(self.root), "quota_dry": quota,
                         "workers": ["alpha", "beta"] if quota else ["alpha"],
                         "reviewers": ["gamma", "delta"],
                         "error": "reviewer gamma died on API/transport errors and no eligible "
                                  "reviewer is left to review; waiting for review"}
                run_record.save_state(directory, state)
                with patch.object(run, "spawn_bg") as spawn:
                    watch.resume_exhausted(self.cfg, self.providers(a=100 if quota else 10, c=0),
                                           log=self.logs.append, now=self.now)
                spawn.assert_called_once()
                saved = run_record.read_state(directory)
                if quota:
                    self.assertEqual((saved["executor"], saved["reviewer"]), ("beta", "delta"))
                else:
                    self.assertIn(f"resumed {directory.name}: reviewer gamma eligible again",
                                  self.logs)

    def test_tick_resumes_a_seats_own_pr_on_the_model_that_wrote_it(self):
        """Its fixer is its writer, a model no worker list holds (`run.review_pr`): refused for
        usage, the run goes on with it once it has room.  On 12 Nov 2026 seven such reviews
        waited eleven hours on a refilled window, each tick refusing them as `not a worker`."""
        directory = config.RUNS / "20260928-0000-own-pr"
        directory.mkdir()
        run_record.save_state(directory, {
            "run_id": directory.name, "state": "exhausted", "quota_dry": True, "step": "executor",
            "review_pr": "https://github.com/acme/fix-api/pull/7", "own_pr": True,
            "own_orchestrator": "seat", "executor": "seat", "reviewer": "gamma",
            "worktree": str(self.root), "workers": ["alpha"], "reviewers": ["gamma", "delta"]})
        with patch.object(run, "spawn_bg") as spawn:
            watch.resume_exhausted(self.cfg, self.providers(a=10, c=0), log=self.logs.append,
                                   now=self.now)
        spawn.assert_called_once()
        saved = run_record.read_state(directory)
        self.assertEqual((saved["executor"], saved["reviewer"]), ("seat", "gamma"))

    def test_tick_handover_prefers_a_better_tier_over_a_self_marked_first(self):
        directory = config.RUNS / "20260928-0000-recovery-tier"
        directory.mkdir()
        state = {"run_id": directory.name, "state": "exhausted", "executor": "delta",
                 "reviewer": "beta", "worktree": str(self.root), "quota_dry": True,
                 "workers": ["beta", "alpha", "delta"], "reviewers": ["beta"],
                 "error": "every worker has a gate meter at 100% used"}
        run_record.save_state(directory, state)
        with patch.object(run, "spawn_bg") as spawn:
            watch.resume_exhausted(self.cfg, self.providers(a=30, b=10, c=100),
                                   log=self.logs.append, now=self.now)
        spawn.assert_called_once()
        saved = run_record.read_state(directory)
        self.assertEqual((saved["executor"], saved["reviewer"]), ("alpha", "beta"))

    def test_resume_steps_aside_from_self_review_when_a_better_pair_is_ready(self):
        lp = self.loop("beta", "beta", ["beta", "alpha"])
        lp.state["reviewers"] = ["beta"]
        lp.state.update(title="Resume", no_merge=True, branch=None, base_sha=None)
        task = lp.run_dir / "task.md"
        task.write_text("---\nrepo: none\nrounds: 1\n---\n# Resume\n\n"
                        "## Done when\n```bash\ntrue\n```\n")
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        with patch.object(run, "rounds"), \
                patch.object(gc, "disk_pressure", return_value=False), \
                patched_on_both(run, staffing, "collect_usage",
                             return_value=self.providers(a=30, b=10, c=0)), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            run_record.save_state(lp.run_dir, lp.state)
            state = run.loop(self.cfg, lp.run_dir, task, opts, self.logs.append,
                             prior=dict(lp.state))
        self.assertEqual((state["executor"], state["reviewer"]), ("alpha", "beta"))

    def test_best_pair_beats_than_only_below_its_tier(self):
        with patch.object(matrix, "listed", return_value=([], {})):
            def pick(than):
                return staffing.best_pair(self.cfg, ["alpha", "beta"], ["seat"], than=than)
            self.assertEqual(pick(("alpha", "seat")), ("beta", "seat"))
            self.assertIsNone(pick(("beta", "seat")))

    def test_resume_weighs_a_pair_of_one_lab_only_where_no_handover_left_it(self):
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}

        def resumed(history):
            lp = self.loop("alpha", "seat", ["alpha", "beta"])
            lp.state.update(title="Resume", no_merge=True, branch=None, base_sha=None,
                            reviewers=["seat"], executor_history=history)
            task = lp.run_dir / "task.md"
            task.write_text("---\nrepo: none\nrounds: 1\n---\n# Resume\n\n"
                            "## Done when\n```bash\ntrue\n```\n")
            with patch.object(run, "rounds"), \
                    patch.object(gc, "disk_pressure", return_value=False), \
                    patch.object(matrix, "listed", return_value=([], {})), \
                    patched_on_both(run, staffing, "collect_usage",
                                    return_value=self.providers()), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                run_record.save_state(lp.run_dir, lp.state)
                state = run.loop(self.cfg, lp.run_dir, task, opts, self.logs.append,
                                 prior=dict(lp.state))
            return state["executor"], state["reviewer"]

        self.assertEqual(resumed([]), ("beta", "seat"))
        self.assertEqual(resumed([{"from": "beta", "to": "alpha", "reason": "dry"}]),
                         ("alpha", "seat"))

    def test_resume_with_pending_review_keeps_executor_and_repicks_reviewer(self):
        lp = self.loop("alpha", "alpha", ["alpha", "beta"])
        lp.state.update(title="Resume", no_merge=True, branch=None, base_sha=None,
                        review_pending={"round": 1, "summary": "work"})
        task = lp.run_dir / "task.md"
        task.write_text("---\nrepo: none\nrounds: 1\n---\n# Resume\n\n"
                        "## Done when\n```bash\ntrue\n```\n")
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        with patch.object(run, "rounds"), \
                patch.object(gc, "disk_pressure", return_value=False), \
                patched_on_both(run, staffing, "collect_usage",
                             return_value=self.providers(a=30, b=10, c=0)), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            run_record.save_state(lp.run_dir, lp.state)
            state = run.loop(self.cfg, lp.run_dir, task, opts, self.logs.append,
                             prior=dict(lp.state))
        self.assertEqual((state["executor"], state["reviewer"]), ("alpha", "beta"))
        self.assertNotIn("executor_history", state)

    def test_a_reviewer_repicked_on_resume_does_not_continue_its_predecessors_review(self):
        lp = self.loop("alpha", "alpha", ["alpha", "beta"])
        lp.state.update(title="Resume", no_merge=True, branch=None, base_sha=None,
                        review_session="alpha-session",
                        review_pending={"round": 1, "summary": "work"})
        # alpha's review of its own work, cut off mid-turn
        (lp.round_dir / "reviewer").mkdir()
        (lp.round_dir / "reviewer" / "session_id").write_text("alpha-session")
        task = lp.run_dir / "task.md"
        task.write_text("---\nrepo: none\nrounds: 1\n---\n# Resume\n\n"
                        "## Done when\n```bash\ntrue\n```\n")
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        calls = []

        class Called(Exception):
            pass

        def call(cfg, model, body, workspace, out, role, session, *args, **_kw):
            calls.append((model, out.name, session))
            raise Called

        def review(resumed):
            resumed.rnd = 1
            return run.review(resumed, "work", True, "")
        with patch.object(run, "rounds", side_effect=review), \
                patch.object(gc, "disk_pressure", return_value=False), \
                patched_on_both(run, staffing, "collect_usage",
                             return_value=self.providers(a=30, b=10, c=0)), \
                patch.object(turns, "call_retrying", side_effect=call), \
                patch.object(transitions, "history_role_tokens"), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            run_record.save_state(lp.run_dir, lp.state)
            with self.assertRaises(Called):
                run.loop(self.cfg, lp.run_dir, task, opts, self.logs.append,
                         prior=dict(lp.state))
            # parked before beta's turn began, the next resume still leaves alpha's alone
            with self.assertRaises(Called):
                run.loop(self.cfg, lp.run_dir, task, opts, self.logs.append,
                         prior=run_record.read_state(lp.run_dir))
        self.assertEqual(calls, [("beta", "reviewer-beta", None)] * 2)

    def test_resume_with_pending_review_keeps_self_when_same_executor_has_none_better(self):
        lp = self.loop("beta", "beta", ["beta", "alpha"])
        lp.state["reviewers"] = ["beta"]
        lp.state.update(title="Resume", no_merge=True, branch=None, base_sha=None,
                        review_pending={"round": 1, "summary": "work"})
        task = lp.run_dir / "task.md"
        task.write_text("---\nrepo: none\nrounds: 1\n---\n# Resume\n\n"
                        "## Done when\n```bash\ntrue\n```\n")
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        with patch.object(run, "rounds"), \
                patch.object(gc, "disk_pressure", return_value=False), \
                patched_on_both(run, staffing, "collect_usage",
                             return_value=self.providers(a=30, b=10, c=0)), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            run_record.save_state(lp.run_dir, lp.state)
            state = run.loop(self.cfg, lp.run_dir, task, opts, self.logs.append,
                             prior=dict(lp.state))
        self.assertEqual((state["executor"], state["reviewer"]), ("beta", "beta"))

    def test_resume_with_answered_executor_keeps_self_when_same_has_none_better(self):
        lp = self.loop("beta", "beta", ["beta", "alpha"])
        lp.state["reviewers"] = ["beta"]
        lp.state.update(title="Resume", no_merge=True, branch=None, base_sha=None)
        answered = lp.run_dir / "round-1" / "executor"
        answered.mkdir(parents=True, exist_ok=True)
        (answered / "final.md").write_text("## Summary\nwork")
        smoke(answered, lp.wt)
        task = lp.run_dir / "task.md"
        task.write_text("---\nrepo: none\nrounds: 1\n---\n# Resume\n\n"
                        "## Done when\n```bash\ntrue\n```\n")
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        with patch.object(run, "rounds"), \
                patch.object(gc, "disk_pressure", return_value=False), \
                patched_on_both(run, staffing, "collect_usage",
                             return_value=self.providers(a=30, b=10, c=0)), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            run_record.save_state(lp.run_dir, lp.state)
            state = run.loop(self.cfg, lp.run_dir, task, opts, self.logs.append,
                             prior=dict(lp.state))
        self.assertEqual((state["executor"], state["reviewer"]), ("beta", "beta"))

    def test_resume_self_review_reads_its_round_as_continuation_does(self):
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}

        def resumed(setup):
            lp = self.loop("beta", "beta", ["beta", "alpha"])
            lp.state["reviewers"] = ["beta"]
            lp.state.update(title="Resume", no_merge=True, branch=None, base_sha=None)
            shutil.rmtree(lp.round_dir)
            lp.round_dir.mkdir()
            setup(lp.round_dir)
            task = lp.run_dir / "task.md"
            task.write_text("---\nrepo: none\nrounds: 1\n---\n# Resume\n\n"
                            "## Done when\n```bash\ntrue\n```\n")
            with patch.object(run, "rounds"), \
                    patch.object(gc, "disk_pressure", return_value=False), \
                    patched_on_both(run, staffing, "collect_usage",
                                    return_value=self.providers(a=30, b=10, c=0)), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                run_record.save_state(lp.run_dir, lp.state)
                state = run.loop(self.cfg, lp.run_dir, task, opts, self.logs.append,
                                 prior=dict(lp.state))
            return state["executor"], state["reviewer"]

        def refusal_beside_open_handover(rd):
            refused = rd / "executor"
            refused.mkdir()
            (refused / "final.md").write_text("usage limit reached\n")
            (refused / box.PROCESSES).write_text(json.dumps({"returncode": 1}))
            (refused / "harness").write_text("claude\n")
            opened = rd / "executor-beta"
            opened.mkdir()
            (opened / "session_id").write_text("beta-session\n")
            os.utime(refused, (1000, 1000))
            os.utime(opened, (2000, 2000))

        def answered_handover_alone(rd):
            answered = rd / "executor-beta"
            answered.mkdir()
            (answered / "final.md").write_text("## Summary\nwork\n")

        def answered_executor_beside_open_fixer(rd):
            answered = rd / "executor"
            answered.mkdir()
            (answered / "final.md").write_text("## Summary\nwork\n")
            opened = rd / "fixer"
            opened.mkdir()
            (opened / "session_id").write_text("beta-session\n")
            os.utime(answered, (1000, 1000))
            os.utime(opened, (2000, 2000))

        self.assertEqual(resumed(refusal_beside_open_handover), ("alpha", "beta"))
        self.assertEqual(resumed(answered_handover_alone), ("beta", "beta"))
        self.assertEqual(resumed(answered_executor_beside_open_fixer), ("alpha", "beta"))

    def test_a_second_interruption_after_a_fixer_handover_still_starts_fresh(self):
        class Interrupted(Exception):
            pass

        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        for with_markers in (True, False):
            with self.subTest(with_markers=with_markers):
                lp = self.loop("beta", "beta", ["beta", "alpha"])
                lp.state.update(title="Resume", no_merge=True, branch=None, base_sha=None,
                                reviewers=["beta"], step="executor", step_round=1)
                shutil.rmtree(lp.round_dir)
                lp.round_dir.mkdir()
                executor = lp.round_dir / "executor"
                executor.mkdir()
                (executor / "final.md").write_text("## Summary\nwork\n")
                fixer = lp.round_dir / "fixer"
                fixer.mkdir()
                (fixer / "session_id").write_text("beta-session\n")
                if with_markers:
                    (fixer / "harness").write_text("claude\n")
                    (fixer / "model").write_text("beta\n")
                os.utime(executor, (1000, 1000))
                os.utime(fixer, (2000, 2000))
                task = lp.run_dir / "task.md"
                task.write_text("---\nrepo: none\nrounds: 1\n---\n# Resume\n\n"
                                "## Done when\n```bash\nfalse\n```\n")
                run_record.save_state(lp.run_dir, lp.state)

                calls = []

                def entered(cfg, model, body, workspace, out, role, session, *args, **_kw):
                    calls.append((model, out.name, session, body))
                    if len(calls) == 1:
                        out.mkdir(parents=True, exist_ok=True)
                        (out / "session_id").write_text("alpha-session\n")
                        if with_markers:
                            (out / "harness").write_text("claude\n")
                            (out / "model").write_text("alpha\n")
                        os.utime(out, (3000, 3000))
                    raise Interrupted

                def resume():
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        run.loop(self.cfg, lp.run_dir, task, opts, self.logs.append,
                                 prior=run_record.read_state(lp.run_dir))

                with patch.object(gc, "disk_pressure", return_value=False), \
                        patched_on_both(run, staffing, "collect_usage",
                                        return_value=self.providers(a=30, b=10, c=0)):
                    # First resume hands over and dies before execute begins.
                    with patch.object(run, "rounds", side_effect=Interrupted), \
                            self.assertRaises(Interrupted):
                        resume()
                    # Second resume starts alpha fresh on the handover prompt, never beta's session.
                    with patch.object(turns, "call_retrying", side_effect=entered), \
                            self.assertRaises(Interrupted):
                        resume()
                    # Third resume, after alpha's own attempt opened, resumes alpha's own session.
                    with patch.object(turns, "call_retrying", side_effect=entered), \
                            self.assertRaises(Interrupted):
                        resume()

                self.assertEqual([(m, n, s) for m, n, s, _ in calls],
                                 [("alpha", "fixer-attempt2", None),
                                  ("alpha", "fixer-attempt3", "alpha-session")])
                self.assertIn("beta began this round", calls[0][3])
                self.assertIn("done-when commands failed", calls[0][3])
                self.assertNotIn("do not start over.", calls[0][3])
                self.assertIn("do not start over.", calls[1][3])

    def test_a_post_check_fixer_never_resumes_a_superseded_refused_fixer(self):
        class Interrupted(Exception):
            pass

        lp = self.loop("beta", "beta", ["beta", "alpha", "gamma"])
        entry = self.cfg["models"]["alpha"]
        self.cfg["models"]["gamma"].update(provider="c", model=entry["model"])
        lp.state.update(title="Resume", no_merge=True, branch=None, base_sha=None,
                        reviewers=["beta"], step="executor", step_round=1,
                        executor_history=[{"from": "gamma", "to": "beta", "rounds": [1]}])
        shutil.rmtree(lp.round_dir)
        lp.round_dir.mkdir()

        def turn(name, mtime, **files):
            out = lp.round_dir / name
            out.mkdir()
            for key, value in files.items():
                (out / key).write_text(value)
            os.utime(out, (mtime, mtime))

        turn("executor", 1000, **{"final.md": "## Summary\nwork\n"})
        turn("fixer", 2000, harness=entry["harness"], model=entry["model"],
             session_id="gamma-session", **{"final.md": "usage limit reached\n",
                                            box.PROCESSES: '{"returncode": 1}'})
        turn("fixer-beta", 3000, harness="claude", model="beta", session_id="beta-session")
        (lp.round_dir / "donewhen.log").write_text("first failure")
        task = lp.run_dir / "task.md"
        task.write_text("---\nrepo: none\nrounds: 1\n---\n# Resume\n\n"
                        "## Done when\n```bash\nfalse\n```\n")
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        run_record.save_state(lp.run_dir, lp.state)
        calls = []

        def entered(cfg, model, body, workspace, out, role, session, *args, **_kw):
            calls.append((model, out.name, session, body))
            if len(calls) == 1:
                turn(out.name, 4000, harness=entry["harness"], model=entry["model"],
                     session_id="alpha-session", **{"final.md": "## Summary\nfirst fix\n"})
                return 0, "## Summary\nfirst fix\n", "alpha-session", False
            raise Interrupted

        with patch.object(gc, "disk_pressure", return_value=False), \
                patched_on_both(run, staffing, "collect_usage",
                                return_value=self.providers(a=30, b=10, c=100)), \
                patch.object(roundloop, "verify_work", return_value=(False, "failure remains")), \
                patch.object(turns, "call_retrying", side_effect=entered), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                self.assertRaises(Interrupted):
            run.loop(self.cfg, lp.run_dir, task, opts, self.logs.append,
                     prior=run_record.read_state(lp.run_dir))

        self.assertEqual([(m, n, s) for m, n, s, _ in calls],
                         [("alpha", "fixer-beta-attempt2", None),
                          ("alpha", "fixer-attempt2", "alpha-session")])
        self.assertIn("failure remains", calls[1][3])
        self.assertNotIn("do not start over.", calls[1][3])

    def test_resume_self_review_fallback_weighs_earlier_writers(self):
        self.cfg["providers"]["d"] = {}
        self.cfg["models"]["extra"] = {**self.cfg["models"]["delta"],
                                       "model": "extra", "provider": "d"}
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}

        def resumed(answered, *, payg_beta=False, failed=(),
                    workers=("beta", "delta", "extra", "alpha")):
            if payg_beta:
                self.cfg["models"]["beta"]["mode"] = "payg"
            else:
                self.cfg["models"]["beta"].pop("mode", None)
            lp = self.loop("extra", "extra", list(workers))
            lp.state.update(title="Resume", no_merge=True, branch=None, base_sha=None,
                            reviewers=["seat", "beta", "extra"],
                            executor_history=[{"from": "alpha", "to": "extra", "reason": "dry"}])
            attempt = lp.round_dir / "executor"
            if answered:
                attempt.mkdir(exist_ok=True)
                (attempt / "final.md").write_text("Built.\n")
            elif (attempt / "final.md").exists():
                (attempt / "final.md").unlink()
            if failed:
                lp.state["review_pending"] = {"round": 1, "summary": "Built.",
                                              "failed": list(failed)}
            task = lp.run_dir / "task.md"
            task.write_text("---\nrepo: none\nrounds: 1\n---\n# Resume\n\n"
                            "## Done when\n```bash\ntrue\n```\n")
            with patch.object(run, "rounds"), \
                    patch.object(gc, "disk_pressure", return_value=False), \
                    patch.object(matrix, "listed", return_value=([], {})), \
                    patched_on_both(run, staffing, "collect_usage",
                                    return_value=self.providers()), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                run_record.save_state(lp.run_dir, lp.state)
                state = run.loop(self.cfg, lp.run_dir, task, opts, self.logs.append,
                                 prior=dict(lp.state))
            return state["executor"], state["reviewer"]

        self.assertEqual(resumed(False), ("delta", "beta"))
        self.assertEqual(resumed(False, payg_beta=True,
                                 workers=("gamma", "delta", "extra", "alpha")), ("delta", "beta"))
        self.assertEqual(resumed(True), ("extra", "beta"))
        self.assertEqual(resumed(True, payg_beta=True), ("extra", "beta"))
        self.assertEqual(resumed(True, failed=["beta"]), ("extra", "seat"))

    def test_resume_self_review_fallback_keeps_builder_when_only_writer_is_another_lab(self):
        entries = {"mist": "default", "reef": "acme/reef-1", "nova": "beta/nova-1"}
        self.cfg["models"].update({name: {"harness": "opencode", "model": model,
                                          "provider": "a", "effort": "high"}
                                   for name, model in entries.items()})
        lineup = [{"maker": maker, "yours": [{"harness": "opencode", "model": entries[name]}]}
                  for name, maker in (("reef", "Acme"), ("nova", "Beta Lab"))]
        lp = self.loop("mist", "mist", ["mist", "reef", "nova"])
        lp.state.update(title="Resume", no_merge=True, branch=None, base_sha=None,
                        reviewers=["mist", "reef", "nova"],
                        executor_history=[{"from": "nova", "to": "mist", "reason": "dry"}],
                        refusal_retry={"model": "nova", "at": self.now + 300})
        task = lp.run_dir / "task.md"
        task.write_text("---\nrepo: none\nrounds: 2\n---\n# Resume\n\n"
                        "## Done when\n```bash\ntrue\n```\n")
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        with patch.object(run, "rounds"), \
                patch.object(gc, "disk_pressure", return_value=False), \
                patch.object(matrix, "listed", return_value=(lineup, {})), \
                patched_on_both(run, staffing, "collect_usage", return_value=self.providers()), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            run_record.save_state(lp.run_dir, lp.state)
            state = run.loop(self.cfg, lp.run_dir, task, opts, self.logs.append,
                             prior=dict(lp.state))
        self.assertEqual((state["executor"], state["reviewer"]), ("mist", "reef"))

    def test_reviewer_silence_transient_and_quota_fallback_stay_with_the_marked_reviewers(self):
        self.groups()
        for failure in ("silence", "transient", "quota"):
            with self.subTest(failure=failure):
                lp = self.loop("alpha", "gamma", ["alpha", "beta"])
                lp.state["reviewers"] = ["gamma", "delta"]
                calls = []

                def call(cfg, name, *args, **kwargs):
                    calls.append(name)
                    if name == "gamma":
                        if failure == "transient":
                            new = kwargs["handover"]("transport")
                            raise turns.TransientHandover(name, new, None, "transport")
                        if failure == "quota":
                            raise turns.RanDry(name, "b", 1, "usage limit reached", None,
                                             self.now + 3600, "quota", True)
                        return 0, "No verdict.", None, False
                    return 0, "VERDICT: PASS\n\n## Findings\n- none", None, False

                with patch.object(turns, "call_retrying", side_effect=submitting(call)), \
                        patch.object(run.worker, "call", side_effect=submitting(call)), \
                        patched_on_both(run, staffing, "collect_usage", return_value=self.providers(c=0)):
                    self.assertEqual(run.review(lp, "Done.", True, "passed"), "PASS")
                self.assertEqual(lp.reviewer, "delta")
                self.assertNotIn("beta", calls)
                self.assertEqual(calls[-1], "delta")

    def test_tick_and_child_use_new_default_reviewers_when_no_groups_were_saved(self):
        self.cfg["defaults"].update(workers=["alpha", "beta"], reviewers=["delta"])
        with patch.object(config, "active_session", return_value=None):
            for quota in (False, True):
                for spent in (0, 100):
                    with self.subTest(quota=quota, spent=spent):
                        directory = config.RUNS / f"20260928-0000-defaults-{quota}-{spent}"
                        directory.mkdir()
                        state = {"run_id": directory.name, "state": "exhausted",
                                 "executor": "alpha", "reviewer": "delta",
                                 "worktree": str(self.root), "quota_dry": quota,
                                 "error": "reviewer delta died on API/transport errors and no "
                                          "eligible reviewer is left to review; waiting for review"}
                        run_record.save_state(directory, state)
                        providers = self.providers(a=100 if quota else 10, c=spent)
                        with patch.object(run, "spawn_bg") as spawn, \
                                patch.object(run_record, "run_dirs", return_value=[directory]):
                            watch.resume_exhausted(self.cfg, providers, workers=["alpha", "beta"],
                                                   log=self.logs.append, now=self.now)
                        args = (self.cfg, providers, None if quota else "alpha", None,
                                self.logs.append)
                        if spent:
                            spawn.assert_not_called()
                            with redirect_stderr(io.StringIO()), self.assertRaises(run.QuotaDry):
                                run.pick_models(*args)
                        else:
                            spawn.assert_called_once()
                            with redirect_stderr(io.StringIO()):
                                pair = run.pick_models(*args)
                            self.assertEqual(pair, ("beta" if quota else "alpha", "delta"))

    def test_review_pr_parent_and_child_use_only_bound_reviewers(self):
        self.groups(workers=("alpha",), reviewers=("gamma", "delta"))
        url = "https://github.com/acme/fix-api/pull/1"
        opts = {"--review": None, "--review-pr": url}
        directory, _ = self.capture()
        wt = self.root / "checkout"
        wt.mkdir()
        info = {"state": "OPEN", "title": "Fix API", "author": "contributor",
                "baseRefName": "main", "headRefOid": "abc123"}
        with patched_on_both(run, staffing, "collect_usage", return_value=self.providers(c=0)), \
                patch.object(run, "pr_view", return_value=info), \
                patch.object(run, "own_pr_orchestrator", return_value=(False, None)), \
                patch.object(run, "checkout_for", return_value=wt), \
                patch.object(run, "git", return_value=""), \
                patch.object(gitcall, "git", return_value=""), \
                patch.object(run, "fetch", return_value=(0, "")), \
                patch.object(run, "git_out", side_effect=AssertionError("real Git in a fake checkout")), \
                patch.object(gitcall, "git_out", side_effect=AssertionError("real Git in a fake checkout")), \
                patch.object(run, "make_worktree", return_value=(wt, "ak/fix-api")), \
                patch.object(run, "exclude_junk"), \
                patch.object(gc, "disk_pressure", return_value=False), \
                patch.object(run, "post_review", return_value=True), \
                patch.object(run, "review", return_value="FAIL") as review, patch.object(run, "restore_review_checkout"), redirect_stdout(io.StringIO()):
            self.assertEqual(run.preset_review_model(
                self.cfg, opts, reviewers=["gamma", "delta"]), "gamma")
            with self.assertRaisesRegex(config.Error, "not a reviewer"):
                run.preset_review_model(self.cfg, {**opts, "--review": "alpha"},
                                       reviewers=["gamma", "delta"])
            self.wide["reviewers"] = ["alpha"]
            state = run.review_pr(self.cfg, directory, url, opts, self.logs.append)
            self.assertEqual(state["reviewer"], "gamma")
            with self.assertRaisesRegex(config.Error, "not a reviewer"):
                run.review_pr(self.cfg, directory, url, {**opts, "--review": "alpha"},
                              self.logs.append)
            # Legacy PR overrides were unrestricted by workers, with or without a seat.
            self.cfg["defaults"].pop("reviewers")
            self.wide.pop("reviewers")
            self.wide["workers"] = ["alpha", "beta"]
            for seat in ("", "wide"):
                with patch.dict(os.environ, {"AGENTKIT_SESSION": seat}), \
                        patch.object(config, "active_session",
                                     return_value=self.wide if seat else None):
                    legacy, receipt = self.capture(f"legacy-review-{seat}")
                    self.assertNotIn("reviewers", receipt)
                    self.assertEqual("workers" in receipt, bool(seat))
                    explicit = {**opts, "--review": "delta"}
                    self.assertEqual(run.preset_review_model(
                        self.cfg, explicit, run.run_workers(self.cfg, receipt)), "delta")
                    state = run.review_pr(self.cfg, legacy, url, explicit, self.logs.append)
                    self.assertEqual(state["reviewer"], "delta")


if __name__ == "__main__":
    unittest.main()
