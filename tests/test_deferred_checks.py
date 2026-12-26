"""Suite commands deferred to landing are explained to reviewers and in result.md."""

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.hand_in import submitting
from agentkit import config, run, transitions, turns, worker


class DeferredChecks(unittest.TestCase):
    def review_fixture(self, once=()):
        root = Path(tempfile.mkdtemp(prefix=".ak-test-deferred-checks-", dir=REPO))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(root), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0",
            "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": ""}))
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.enterContext(patch.object(config, name, root / name.lower()))
        workspace = root / "workspace"
        workspace.mkdir()
        run.git(workspace, "init", "-b", "main")
        run.git(workspace, "config", "user.name", "fixture")
        run.git(workspace, "config", "user.email", "fixture@localhost")
        run.git(workspace, "commit", "--allow-empty", "-m", "fixture")
        round_dir = root / "round-1"
        round_dir.mkdir()

        class Fixture:
            def __init__(self):
                self.cfg = {"models": {name: {"harness": "test", "model": name, "effort": "high",
                                             "provider": provider}
                                       for name, provider in (("executor", "acme"), ("reviewer", "beta"))},
                            "providers": {"acme": {}, "beta": {}}}
                self.run_dir = root
                self.wt = workspace
                self.body = "# Fixture task"
                self.cmds = ["true", *once]
                self.every = ["true"]
                self.scratch = False
                self.base = "main"
                self.upstream = "origin/main"
                self.base_sha = run.git(workspace, "rev-parse", "HEAD")
                self.state = {"round_summaries": [], "executor": "executor", "reviewer": "reviewer"}
                self.rnd = 1
                self.round_dir = round_dir
                self.reviewer = "reviewer"
                self.executor = "executor"
                self.review_sid = None
                self.findings = ""
                self.artifacts = set()
                self.validation = run.commit_identity(workspace)
                self.once = list(once)
                self.turn_limit = 1

            def save(self):
                pass

            def log(self, _message):
                pass

            def role(self, name):
                return name

            def dir(self, name):
                return self.round_dir / name

        return root, Fixture()

    def reviewer_prompt(self, once=()):
        _root, lp = self.review_fixture(once)
        with patch.object(turns, "call_retrying",
                          side_effect=submitting((0, "VERDICT: PASS\n## Findings\n- none", None, False))) as call:
            self.assertEqual(run.review(lp, "Fixture summary", True, "$ true\n[exit 0]"), "PASS")
        return call.call_args.args[2]

    def test_reviewer_body_lists_each_deferred_command_and_explanation(self):
        prompt = self.reviewer_prompt(("bash tests/smoke.sh", "python3 tests/test_extra.py"))
        first = "runs once at landing on the commit to be merged: bash tests/smoke.sh"
        second = ("runs once at landing on the commit to be merged: "
                  "python3 tests/test_extra.py")
        sentence = ("These run at landing; their absence here is by design "
                    "and is never a finding.")
        self.assertIn(first, prompt)
        self.assertIn(second, prompt)
        self.assertIn(sentence, prompt)
        self.assertNotIn("the project's own tests", prompt)     # it declares no `tests:` to run
        output = prompt.index("## Done-when output")
        self.assertLess(prompt.index(first), prompt.index("```", output))
        self.assertLess(prompt.index(second), prompt.index(sentence))

    def test_review_without_deferred_commands_adds_no_deferred_note(self):
        prompt = self.reviewer_prompt()
        self.assertNotIn("runs once at landing", prompt)
        self.assertNotIn("Their absence here is by design", prompt)

    def test_reviewer_preambles_explain_deferred_commands(self):
        clause = "the repository's `tests:` suite, and checks marked deferred"
        self.assertIn(clause, worker.PREAMBLES["reviewer"])
        self.assertNotIn("landing", worker.PREAMBLES["reviewer-scratch"])
        self.assertNotIn("deferred", worker.PREAMBLES["reviewer-scratch"])

    def test_result_marks_once_command_as_final_check(self):
        root = Path(tempfile.mkdtemp(prefix=".ak-test-deferred-result-", dir=REPO))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        for where, suffix, line in (
                ({"outcome": "passed", "sha": "abc123", "where": "round", "round": 2},
                 "(once, in round 2)", "final check: passed in round 2 on abc123"),
                ({"outcome": "passed", "sha": "abc123", "where": "landing"},
                 "(once, at landing)", "final check: passed at landing on abc123")):
            with self.subTest(where=where["where"]):
                state = {"title": "Fixture", "verdict": "PASS", "round_summaries": [],
                         "rounds": 1, "scratch": True, "worktree": str(root),
                         "executor": "executor", "reviewer": "reviewer",
                         "final_check": dict(where)}
                with patch.object(transitions, "delivery", return_value="PASS, delivered"):
                    run.write_result(root, state, ["true", "bash tests/smoke.sh # once"])
                result = (root / "result.md").read_text()
                self.assertIn(f"true\nbash tests/smoke.sh {suffix}", result)
                self.assertIn(line, result)
                self.assertNotIn("bash tests/smoke.sh # once", result)


if __name__ == "__main__":
    unittest.main()
