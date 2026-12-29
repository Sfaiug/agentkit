"""A first build is told, before it writes, the added lines its `ak hand-in done` counts to.

Black-box through AK_BIN and fakeadapter, reading the prompt each harness was handed: with
`executor_lines = 40` the executor's says 40, with what its branch's commits already add, and so does a fixer's
before the first review; a later fixer's and the reviewers' say no number, nor does an executor's under `no limit`
or in a scratch workspace.  In-process, an interrupted first build
whose session is gone starts fresh told the same number.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent)]
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig
from agentkit import change_rules, config, turns, worker

SAID = "A first review takes at most"
# the count is the hand-in's own (`hand_in.oversize`), whatever it leaves out
COUNTED = "40 added lines as `ak hand-in done` counts them before you finish, tests included"
PROSE, CEILING = "`ak hand-in done` refuses prose that grows: ", "refuses more test files than the change takes out"


class DeliveryBuildBudget(unittest.TestCase):
    def prompts(self, limit, repo=True, claude="work", codex="pass", held=None):
        """Every turn's (role, prompt), once a run under `executor_lines = limit` has passed: where
        given, from a branch that adds the text `held` to a target that went on since its base."""
        home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, ["opus", "astra"], settings={"executor_lines": limit})
        fakes = fakeadapter.install(home, claude=claude, codex=codex)
        rig, front = repo and Rig(home, "widgets"), {}
        if held:
            rig.git("push", "origin", "main:stable")
            rig.commit({"other.txt": "landed\n" * 50})
            rig.branch("started", {"started.txt": held})
            front = {"from": "started", "base": "stable", "target": "main"}
        task = taskfile.write(home, rig.path if repo else "none", front=front)
        done = home.ak("run", str(task), "--no-merge", timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        return [(turn["role"], Path(turn["argv"][3]).read_text())
                for fake in fakes.values() for turn in fake.runs()]

    def test_the_executor_is_told_the_configured_number_and_the_fixer_after_its_review_none(self):
        fixed = {"write": {"fixed.txt": "x\n"}, "commit": "fix", "final": "## Summary\nfixed",
                 "hand_in": [["done"]]}
        finding = {"final": "Found one.", "hand_in": [
            ["finding", "retry.txt:1", "not fixed", "the fixture says so", "--run", "test -f fixed.txt"],
            ["done"]]}
        said = self.prompts(40, claude=["work", fixed], codex=[finding, "pass"])
        self.assertEqual(sorted(role for role, _ in said), ["executor", "fixer", "reviewer", "reviewer"])
        for role, prompt in said:
            with self.subTest(role=role):
                self.assertEqual((PROSE in prompt, CEILING in prompt), (role != "reviewer", False))
                if role == "executor":
                    for text in (f"{SAID} {COUNTED}", "formatted as the project",
                                 "drops no asked-for behaviour"):
                        self.assertIn(text, prompt)
                    self.assertIn("commits already add 0.", prompt)
                else:
                    self.assertNotIn(SAID, prompt)

    def test_each_attempt_of_a_first_build_is_told_what_its_branch_adds_by_then(self):
        part = {"write": {"part.txt": "row\n" * 35}, "commit": "first part", "exit": -9}
        red = {"write": {"more.txt": "row\n"}, "commit": "its check still fails", "final": "## Summary\nmore"}
        said = self.prompts(40, claude=[part, red, "work"], held="a\nb\nc\n")
        self.assertEqual([(role, re.findall("commits already add ([0-9]+)[.] ", prompt)) for role, prompt in said],
                         [("executor", ["3"]), ("executor", ["38"]), ("fixer", ["39"]), ("reviewer", [])])

    def test_no_limit_and_scratch_say_no_number(self):
        for limit, repo in (("no limit", True), (40, False)):
            with self.subTest(limit=limit, repo=repo):
                said = self.prompts(limit, repo)
                self.assertIn("executor", [role for role, _ in said])
                for _role, prompt in said:
                    self.assertNotIn(SAID, prompt)

    def test_an_interrupted_first_build_that_starts_fresh_is_told_it_too(self):
        tmp = tempfile.TemporaryDirectory(prefix="ak-build-budget-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, key, root / key.lower()))
        stack.enter_context(patch.dict(os.environ, {
            "HOME": str(root), "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "", "AGENTKIT_RUN": ""}))
        config.ensure_dirs()
        bodies = []

        def call(_cfg, _model, body, _workspace, out, _role, session, **_kw):
            bodies.append((session, body))
            out.mkdir(parents=True, exist_ok=True)
            # the conversation the host ended is gone: its resume exits at once, saying nothing
            return (1, "", None, False) if session else (0, "## Summary\nbuilt", "fresh-sid", False)

        with patch.object(worker, "call", side_effect=call):
            turns.call_retrying(config.load(), "opus", turns.host_ended_prompt({}), root,
                                root / "run/round-1/executor", "executor", "lost-sid", lambda _line: None,
                                fresh_body="Build the widgets.",
                                checks={"lines": 40, "base": "HEAD", "at_ceiling": True})
        self.assertEqual([session for session, _ in bodies], ["lost-sid", None])
        self.assertIn("Build the widgets.", bodies[1][1])
        for _session, body in bodies:
            for text in (f"{SAID} {COUNTED}", PROSE, CEILING):
                self.assertIn(text, body)
            self.assertNotIn("commits already add", body)  # no repository to count
        self.assertNotIn(CEILING, change_rules.told({"at_ceiling": True, "reverts": "HEAD"}))


if __name__ == "__main__":
    unittest.main()
