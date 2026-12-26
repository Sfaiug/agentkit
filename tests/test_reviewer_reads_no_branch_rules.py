"""A model whose harness loads the checkout's own instruction files reviews like any other.

Its turn gets the files its harness's manifest names (`[instructions] workspace`) as the base has
them (tests/test_reviewer_workspace_instructions.py).  A malformed entry leaves unsaid what that
harness loads: no pick takes one of its models to review -- a task's and an own pull request's
alike -- a `--review` naming one is refused, and so is a selection whose every reviewer is one.
It still executes: the branch's instructions are its own.

Offline: invented models on two invented providers, two invented harnesses in a temporary
adapter directory, fake budgets and a temporary HOME; the shipped manifests are only read.
"""

import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, done_check, run, staffing, turns, watch
from fixtures.sandbox import Sandbox

MALFORMED = "its harness's manifest has a malformed [instructions] workspace entry"


class ReviewerReadsNoBranchRules(Sandbox):
    def setUp(self):
        super().setUp()
        adapters = self.root / "adapters"
        adapters.mkdir()
        self.manifest = adapters / "readsrules.toml"
        self.manifest.write_text('[instructions]\nworkspace = ["AGENTS.md", ".rules"]\n')
        (adapters / "plain.toml").write_text("")
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_ADAPTER_DIR": str(adapters), "AGENTKIT_RUN": "", "AK_PARENT_RUN": "",
            "AK_RUN_LOG": "", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        # the rule-reading model is marked first, so only a malformed entry keeps it from reviewing
        self.cfg = {"defaults": {"orchestrator": "acme-reads", "workers": ["acme-reads", "beta-plain"]},
                    "models": {"acme-reads": {"harness": "readsrules", "model": "reads", "effort": "high",
                                              "provider": "acme"},
                               "beta-plain": {"harness": "plain", "model": "plain", "effort": "high",
                                              "provider": "beta"}},
                    "providers": {"acme": {}, "beta": {}}}
        self.providers = {name: {"meters": [{"name": "weekly", "used": used, "pace": used - 50,
                                             "elapsed": 50, "window_secs": 604800,
                                             "resets_at": time.time() + 302400}], "resets": 0}
                          for name, used in (("acme", 5), ("beta", 60))}

    def malformed(self):
        self.manifest.write_text('[instructions]\nworkspace = "AGENTS.md, .rules"\n')
        os.utime(self.manifest, (1, 1))     # read again however soon: manifests are kept by mtime

    def pick(self, executor=None, reviewer=None, workers=None, reviewers=None):
        return staffing.pick_models(self.cfg, self.providers, executor, reviewer, lambda _: None,
                                    workers=workers, reviewers=reviewers)

    def test_the_shipped_manifests_name_grok_builds_and_antigravitys_files(self):
        with patch.dict(os.environ, {"AGENTKIT_ADAPTER_DIR": ""}):
            found = {name: config.workspace_rules(name) for name, _ in config.manifests()
                     if config.workspace_rules(name)}
        self.assertEqual(found, {"grokbuild": ["AGENTS.md", "CLAUDE.md", "CLAUDE.local.md",
                                               ".grok"],
                                 "antigravity": ["AGENTS.md", "GEMINI.md", ".agents", ".agent"]})

    def test_every_reviewer_pick_may_take_it(self):
        both = ["acme-reads", "beta-plain"]
        for marks in ({"workers": ["beta-plain"], "reviewers": both},
                      {"workers": ["beta-plain"], "reviewers": ["acme-reads"]},
                      {"executor": "beta-plain", "reviewer": "acme-reads"}):
            self.assertEqual(self.pick(**marks), ("beta-plain", "acme-reads"))
        self.assertIsNone(staffing.pair_refusal(self.cfg, self.providers, ["acme-reads"]))
        # another reviewer dropped out
        self.assertEqual([name for name, _ in staffing.reviewable_models(
            self.cfg, self.providers, both, time.time())], both)

    def test_the_tick_continues_with_it_and_the_done_check_takes_it(self):
        self.cfg["defaults"]["continue_with"] = {"reviewers": ["acme-reads"]}
        self.providers["beta"]["meters"][0]["used"] = 100
        state = {"step": "reviewer", "executor": "beta-plain", "workers": ["beta-plain"],
                 "reviewers": ["beta-plain"]}
        def picked():
            return watch.parked_pick(self.cfg, self.providers, ["beta-plain"], state, time.time())
        with patch.object(staffing, "resume_needs_executor", return_value=False), \
                patch.object(staffing, "collect_usage", return_value=self.providers), \
                patch.object(config, "selection", return_value={
                    "workers": ["beta-plain"], "reviewers": ["acme-reads"]}):
            self.assertEqual(picked()[1]["reviewers"], ["acme-reads"])
            self.assertEqual(done_check.checkers(self.cfg, "fix-api"), [["acme-reads"]])
            self.malformed()
            self.assertIsNone(picked())
            self.assertRaises(config.Error, done_check.checkers, self.cfg, "fix-api")

    def test_no_reviewer_pick_takes_one_whose_entry_is_malformed(self):
        self.malformed()
        self.assertEqual(self.pick(), ("acme-reads", "beta-plain"))     # it still executes
        self.assertEqual([name for name, _ in staffing.reviewable_models(
            self.cfg, self.providers, ["acme-reads", "beta-plain"], time.time())], ["beta-plain"])

    def test_a_review_naming_one_malformed_is_refused_in_one_sentence(self):
        named = {"--review": "acme-reads", "--review-pr": None}
        with patch.object(run, "collect_usage", return_value=self.providers):
            run.preset_review_model(self.cfg, named)
            self.malformed()
            # an own pull request's review names its reviewer through the same refusal
            for refused in (lambda: self.pick(reviewer="acme-reads"),
                            lambda: run.preset_review_model(self.cfg, named)):
                with self.assertRaises(config.Error) as caught:
                    refused()
                self.assertEqual(str(caught.exception), f"acme-reads cannot review: {MALFORMED}")

    def test_a_selection_whose_only_reviewers_are_malformed_is_refused(self):
        self.malformed()
        refusal = staffing.pair_refusal(self.cfg, self.providers, ["beta-plain"],
                                        reviewers=["acme-reads"])
        self.assertEqual(refusal, "none of the reviewers acme-reads may review: acme-reads: "
                         f"{MALFORMED}; mark a reviewer on another harness")
        # the one worker left can no longer review its own work either
        self.assertIsNotNone(staffing.pair_refusal(self.cfg, self.providers, ["acme-reads"]))
        with self.assertRaises(turns.QuotaDry):
            self.pick(workers=["beta-plain"], reviewers=["acme-reads"])
        self.assertIsNone(staffing.pair_refusal(self.cfg, self.providers, ["acme-reads"],
                                                reviewers=["acme-reads", "beta-plain"]))

    def test_an_own_pull_request_is_reviewed_by_it_and_refused_where_malformed(self):
        receipt = {"workers": ["acme-reads"], "reviewers": ["acme-reads"]}
        checkout = Path(os.environ["HOME"]) / "checkout"
        checkout.mkdir()
        values = {"launch_session": None, "collect_usage": self.providers, "saved_findings": "",
                  "pr_view": {"state": "OPEN", "author": "owner", "title": "Mend fence",
                              "baseRefName": "main", "headRefOid": "a" * 40},
                  "pr_writer": (True, "acme-reads", "high"), "own_pr_budget": (3, None),
                  "checkout_for": checkout, "origin_default": "main", "git": "a" * 40, "plan_context": "",
                  "make_worktree": (checkout, "ak/pr-7"),
                  "own_pr_first_review": None, "unanswered_head": None,
                  "rules_check": None, "fixer_words": "", "review": "PASS", "settle_pr_round": None}
        values.update(dict.fromkeys(("fetch_pr", "join_session_project", "history_start",
                                     "exclude_junk", "Loop"), Mock()))
        with patch.multiple(run, stamp_origin=lambda state: state,
                            **{name: Mock(return_value=value) for name, value in values.items()}), \
                patch.multiple(run.run_record, process_owner=lambda *_: {},
                               read_state=lambda _: dict(receipt),
                               save_state=lambda _, state: receipt.update(state)), \
                patch.object(run.jobs, "forget_owner_words"), \
                patch.object(run.gitcall, "declared_suite", return_value=None), \
                patch.object(config, "repo_env", return_value={}):
            def review():
                run.review_pr_round(self.cfg, checkout, "https://github.com/acme/widget/pull/7",
                                    {"--review": None}, lambda _: None)
            review()
            self.assertEqual(receipt["reviewer"], "acme-reads")
            self.malformed()
            with self.assertRaises(config.Error) as caught:
                review()
        self.assertEqual(str(caught.exception), staffing.barred_refusal(self.cfg, ["acme-reads"]))


if __name__ == "__main__":
    unittest.main()
