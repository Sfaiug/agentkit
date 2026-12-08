"""Every run records the effort each role ran it at, and `ak models --json` splits ak's own
numbers by it.

The executor's turn records its effort for its role (the entry's `exec_effort`, else its
`effort`) on the run's record before the worker runs, which the loop's save keeps whatever the
config says since; the writer of a seat's own pull request is captured with the effort it runs
at, which a restart carries with it (tests/test_review_restart.py) and the finish writes; and
each finished review records its reviewer's (`review_effort`, else `effort`) on its review row.
`ak models --json` then gives a model's own numbers per effort its runs recorded (`opus @ max`,
the strongest first), the name alone for runs that recorded none.

Offline: a throwaway HOME holds the history and run records, the config is the sandbox's, the
boards and catalogs are faked (tests/test_model_rows.py), and the loop's save is driven on a
record without a repository.
"""

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from fixtures.sandbox import Sandbox
from agentkit import config, hand_in, history, ledger, matrix, record, run, transitions, turns
import test_model_rows as rows_test


class LiveByEffort(Sandbox):
    def review(self, run_id, reviewer, effort, verdict="PASS", n=0):
        entry = self.cfg["models"][reviewer]
        history.record_review(run_id, f"{run_id}/review-{n}", harness=entry["harness"],
                              model=entry["model"], blocking=0, followup=0, note=0, round=1,
                              verdict=verdict, effort=effort)

    def test_the_history_keeps_each_role_s_effort(self):
        history.start_run("r1", repo="acme", started_at=1)
        history.update_run("r1", executor_effort="max")
        self.review("r1", "astra", "low")
        self.review("r1", "astra", None, verdict="FAIL", n=1)     # from before efforts were kept
        history.finish_run("r1", finished_at=50, final_state="pass", verdict="PASS", rounds_used=1,
                           own_orchestrator="fable", own_orchestrator_effort="high")
        row, = history.ended_runs(0, 100)
        self.assertEqual((row["executor_effort"], row["own_orchestrator"],
                          row["own_orchestrator_effort"]), ("max", "fable", "high"))
        astra = self.cfg["models"]["astra"]
        self.assertEqual(history.reviewed_runs(astra["harness"], astra["model"]),
                         {"low": (1, 1), None: (1, 0)})

    def test_the_executor_s_turn_and_the_writer_s_capture_record_the_effort_each_runs_at(self):
        self.cfg["models"]["opus"]["exec_effort"] = "max"
        directory = config.RUNS / "fix-api"
        directory.mkdir()
        state = {"run_id": "fix-api", "title": "Fix the API", "state": "running", "started_at": 1,
                 "base": "main", "base_sha": "0" * 40, "branch": "ak/fix-api",
                 "executor": "opus", "reviewer": "astra", "rounds": 3, "round_summaries": []}
        lp = run.Loop(self.cfg, directory, state, {}, lambda _: None, directory, "Fix it.",
                      ["true"], "")
        lp.rnd = 1
        with patch.object(run.history, "update_run") as updated:
            lp.save()
        self.assertIsNone(updated.call_args.kwargs["executor_effort"])    # no executor ran yet
        self.assertIsNone(updated.call_args.kwargs["reviewer_effort"])    # nor recorded yet
        on_record = []      # the record's executor effort as each worker starts

        def turn(_cfg, _model, _body, cwd, out, role, *_args, **_kw):
            on_record.append(record.read_state(directory).get("executor_effort"))
            out.mkdir(parents=True, exist_ok=True)
            with Path(hand_in.start(out, cwd, role=role)).open("a") as output:
                output.write(json.dumps({"kind": "done"}) + "\n")
            (out / "final.md").write_text("Handed in.")
            return 0, "Handed in.", "fixture-session", False
        with patch.object(turns, "call_retrying", side_effect=turn), \
                patch.object(transitions, "history_role_tokens"), \
                patch.object(run.history, "update_run") as updated:
            run.execute(lp, "executor", "Build the API.", "executor")
        self.assertEqual(updated.call_args.kwargs["executor_effort"], "max")
        self.assertEqual(updated.call_args.kwargs["executor_harness"],
                         self.cfg["models"]["opus"]["harness"])
        self.assertEqual(updated.call_args.kwargs["executor_model"],
                         config.model_id(self.cfg["models"]["opus"]))
        self.assertEqual(updated.call_args.kwargs["reviewer_effort"],
                         self.cfg["models"]["astra"]["effort"])
        self.assertEqual(updated.call_args.kwargs["reviewer_harness"],
                         self.cfg["models"]["astra"]["harness"])
        self.assertEqual(updated.call_args.kwargs["reviewer_model"],
                         config.model_id(self.cfg["models"]["astra"]))
        self.assertEqual(on_record, ["max"])    # before the worker ran: a cut-off turn keeps it
        # a review-only resume saves under the config as it stands since: the executor ran at max
        self.cfg["models"]["opus"]["exec_effort"] = "low"
        with patch.object(run.history, "update_run") as updated:
            lp.save()
        self.assertEqual(updated.call_args.kwargs["executor_effort"], "max")
        self.assertEqual(updated.call_args.kwargs["executor_model"],
                         config.model_id(self.cfg["models"]["opus"]))
        # an entry that sets no effort of its own for the role runs at its effort
        lp.executor = "astra"
        with patch.object(turns, "call_retrying", side_effect=turn), \
                patch.object(transitions, "history_role_tokens"), \
                patch.object(run.history, "update_run") as updated:
            run.execute(lp, "executor", "Build the API.", "executor")
        self.assertEqual(updated.call_args.kwargs["executor_effort"],
                         self.cfg["models"]["astra"]["effort"])
        self.assertEqual(on_record[-1], self.cfg["models"]["astra"]["effort"])
        # the writer of a seat's own pull request is captured with the effort it runs at, and a
        # writer the record holds keeps the effort captured with it whatever the config says since
        self.cfg["models"]["opus"]["effort"] = "high"
        with patch.object(run, "own_pr_orchestrator", return_value=(True, "opus")):
            self.assertEqual(run.pr_writer(self.cfg, {}, "seat", "owner"), (True, "opus", "high"))
        self.cfg["models"]["opus"]["effort"] = "low"
        carried = {"own_pr": True, "own_orchestrator": "opus", "own_orchestrator_effort": "high"}
        self.assertEqual(run.pr_writer(self.cfg, carried, "seat", "owner"), (True, "opus", "high"))
        # a writer from before its effort was kept stays unknown; another's pull request has none
        self.assertEqual(run.pr_writer(self.cfg, {"own_pr": True, "own_orchestrator": "opus"},
                                       "seat", "owner"), (True, "opus", None))
        self.assertEqual(run.pr_writer(self.cfg, {"own_pr": False}, "seat", "owner"),
                         (False, None, None))

    def test_ak_models_splits_a_model_s_own_numbers_by_the_effort_it_ran_at(self):
        rows_test.prepare(self)
        clock = iter(range(100, 10000))

        def ended(run_id, executor="opus", effort=None, rounds=1, reviews=(), **fields):
            """A merged run, executed at `effort`, each review as (reviewer, effort); `fields`
            end it (a seat's own pull request names its writer and the writer's effort)."""
            history.start_run(run_id, repo="acme", executor=executor, started_at=next(clock))
            history.update_run(run_id, executor_effort=effort)
            for n, (reviewer, at) in enumerate(reviews):
                self.review(run_id, reviewer, at, n=n)
            history.finish_run(run_id, final_state="pass", rounds_used=rounds,
                               finished_at=next(clock), changed_lines=1, **fields)

        ended("t1", effort="max")
        ended("t2", effort="max", rounds=2)
        ended("t3", effort="high")
        ended("t4")                                           # before efforts were recorded
        ended("t5", executor="astra", reviews=[("opus", "max")])
        ended("p1", executor=None, own_orchestrator="fable", own_orchestrator_effort="high")
        ended("p2", executor=None, own_orchestrator="astra")  # before the writer's effort was kept
        ended("t6", executor="fable", effort="none")
        own = matrix.live(self.cfg, now=10000)
        self.assertEqual([effort for name, effort in own if name == "opus"],
                         ["max", "high", None])   # the strongest first, none last
        self.assertEqual(own["opus", "max"], {"orchestrate": None,
                                              "execute": {"runs": 2, "round_1": 50},
                                              "review": {"runs": 1, "round_1": 100}})
        self.assertEqual(own["opus", "high"]["execute"], {"runs": 1, "round_1": 100})
        self.assertEqual(own["opus", None]["execute"], {"runs": 1, "round_1": 100})
        self.assertEqual(own["fable", "high"]["orchestrate"], {"runs": 1, "round_1": 100})
        self.assertEqual(own["fable", "none"]["execute"], {"runs": 1, "round_1": 100})
        self.assertNotIn(("fable", None), own)
        self.assertEqual(own["astra", None], {"orchestrate": {"runs": 1, "round_1": 100},
                                              "execute": {"runs": 1, "round_1": 100},
                                              "review": None})
        self.assertEqual(own["gemini", None], {"orchestrate": None, "execute": None, "review": None})
        out = io.StringIO()
        with redirect_stdout(out), patch.object(config, "load", return_value=self.cfg):
            self.assertEqual(matrix.main(["--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["live"]["opus @ high"]["execute"],
                         {"runs": 1, "round_1": 100})

    def test_a_resume_handover_replaces_predecessor_metadata_before_any_turn(self):
        directory = config.RUNS / "retry"
        directory.mkdir()
        work = self.root / "acme-work"
        work.mkdir()
        task = directory / "task.md"
        task.write_text("---\nrepo: none\nrounds: 3\n---\n# Acme review\n\n"
                        "## Done when\n```bash\ntrue\n```\n")
        cfg = {"models": {
            "builder": {"harness": "claude", "model": "acme-build-1", "effort": "high", "provider": "p"},
            "replacement": {"harness": "muse", "model": "acme-build-2", "effort": "medium", "provider": "s"},
            "old": {"harness": "codex", "model": "acme-review-1", "effort": "max", "provider": "q"},
            "new": {"harness": "opencode", "model": "acme-review-2", "effort": "low", "provider": "r"},
        }, "providers": {"p": {}, "q": {}, "r": {}, "s": {}}}
        previous = {"run_id": directory.name, "task": str(task), "title": "Acme review",
                    "state": "interrupted", "step": "executor", "started_at": 10,
                    "refusal_retry": {"model": "builder", "at": 10**12},
                    "executor": "builder", "reviewer": "old",
                    "workers": ["replacement"], "reviewers": ["new"],
                    "executor_effort": "high", "executor_harness": "claude",
                    "executor_model": "acme-build-1",
                    "reviewer_effort": "max", "reviewer_harness": "codex",
                    "reviewer_model": "acme-review-1",
                    "round_summaries": [], "rounds": 3, "no_merge": True, "scratch": True,
                    "worktree": str(work), "repo": None, "base": None, "base_sha": None,
                    "branch": None, "verdict": None, "findings": ""}
        record.save_state(directory, previous)
        transitions.history_start(previous)
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": True, "--no-worktree": True, "--bg": False}
        sibling = config.RUNS / "retry-sibling"
        sibling.mkdir()
        record.save_state(sibling, {"run_id": sibling.name, "state": "fail", "change": directory.name,
                                    "round_summaries": [{}] * record.policy_of(previous)["review_rounds"]})
        with patch.object(run, "collect_usage", return_value={}):
            result = run.loop(cfg, directory, task, opts, lambda _: None, prior=previous)
        transitions.history_finish(result)
        row = history.get(directory.name)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual((row["executor"], row["executor_effort"], row["executor_harness"],
                          row["executor_model"]), ("replacement", "medium", "muse", "acme-build-2"))
        self.assertEqual((row["reviewer"], row["reviewer_effort"], row["reviewer_harness"],
                          row["reviewer_model"]), ("new", "low", "opencode", "acme-review-2"))
        team, = ledger.counted()["teams"]
        self.assertEqual(team["reviewer"], {"name": "new", "effort": "low",
                                            "harness": "opencode", "model": "acme-review-2"})

    def test_a_task_blocked_before_its_first_turn_records_its_picked_reviewer(self):
        repo = config.CODE / "widgets"
        repo.mkdir(parents=True)
        for args in (("init", "-qb", "main"), ("config", "user.name", "Fixture"),
                     ("config", "user.email", "fixture@example.invalid")):
            subprocess.run(["git", "-C", str(repo), *args], check=True)
        (repo / "AGENTS.md").write_text("---\nusers: none\ntests: none\nhealth: none\n---\n")
        subprocess.run(["git", "-C", str(repo), "add", "AGENTS.md"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "Base"], check=True)
        subprocess.run(["git", "-C", str(repo), "branch", "ak/original"], check=True)
        original = config.RUNS / "original"
        original.mkdir()
        record.save_state(original, {
            "run_id": original.name, "state": "interrupted", "branch": "ak/original",
            "repo": str(repo), "worktree": str(self.root / "original-worktree"),
            "round_summaries": [{}] * 2})
        directory = config.RUNS / "retry-picked"
        directory.mkdir()
        task = directory / "task.md"
        task.write_text(f"---\nrepo: {repo}\nfrom: ak/original\n---\n# Retry the parser\n\n"
                        "## Done when\n```bash\ntest -f retry.txt\n```\n")
        cfg = {"models": {
            "builder": {"harness": "claude", "model": "acme-build-1", "effort": "high", "provider": "p"},
            "judge": {"harness": "codex", "model": "acme-review-1", "effort": "low", "provider": "q"},
        }, "providers": {"p": {}, "q": {}},
            "defaults": {"orchestrator": "builder", "workers": ["builder"], "reviewers": ["judge"]}}
        opts = {"--rounds": None, "--exec": "builder", "--review": "judge", "--review-pr": None,
                "--no-merge": True, "--no-worktree": False, "--bg": False}

        def spend_last_round(_cfg):
            sibling = config.RUNS / "sibling"
            sibling.mkdir()
            record.save_state(sibling, {"run_id": sibling.name, "state": "stopped",
                                        "change": original.name, "round_summaries": [{}]})
            return {}
        with patch.object(run, "collect_usage", side_effect=spend_last_round):
            result = run.loop(cfg, directory, task, opts, lambda _: None)
        transitions.history_finish(result)
        row = history.get(directory.name)
        self.assertEqual((row["final_state"], row["executor_effort"],
                          row["reviewer"], row["reviewer_harness"], row["reviewer_model"]),
                         ("blocked", None, "judge", "codex", "acme-review-1"))
        team, = ledger.counted()["teams"]
        self.assertEqual(team["reviewer"], {"name": "judge", "effort": "low",
                                            "harness": "codex", "model": "acme-review-1"})


if __name__ == "__main__":
    unittest.main()
