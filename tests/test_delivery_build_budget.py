"""A first build is told, before it writes, the added lines its `ak hand-in done` counts to.

Black-box through AK_BIN and fakeadapter, reading the prompt each harness was handed: with
`executor_lines = 40` each turn before the first review is told 40 and what its branch adds, a later
fixer's and the reviewers' no number, nor an executor's under `no limit` or in a scratch workspace.
In-process, an interrupted first build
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
    def prompts(self, limit, repo=True, claude="work", codex="pass"):
        """Every turn's (role, prompt), once a run under `executor_lines = limit` has passed."""
        home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, ["opus", "astra"], settings={"executor_lines": limit})
        fakes = fakeadapter.install(home, claude=claude, codex=codex)
        task = taskfile.write(home, Rig(home, "widgets").path if repo else "none")
        done = home.ak("run", str(task), "--no-merge", timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        return [(turn["role"], Path(turn["argv"][3]).read_text())
                for fake in fakes.values() for turn in fake.runs()]

    def test_the_executor_alone_is_told_the_configured_number(self):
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
                else:
                    self.assertNotIn(SAID, prompt)

    def test_each_turn_before_the_first_review_is_told_what_its_branch_adds(self):
        home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, ["opus", "astra"], settings={"executor_lines": 40})
        rig = Rig(home, "widgets", files={"widget": "old\n"})
        rig.git("push", "origin", "main:stable")
        rig.commit({"widget": "theirs\n"})
        killed = {"write": {"begun.txt": "row\n" * 3}, "commit": "begun", "exit": -9}
        red = {"write": {"part.txt": "row\n" * 5}, "commit": "its check still fails", "final": "## Summary\npart"}
        clash = {**fakeadapter.WORK, "write": {"widget": "mine\n", "retry.txt": "x\n"}}
        solved = {**fakeadapter.PASS, "write": {"widget": "both\n"}, "sh": "git add -A; GIT_EDITOR=true git rebase --continue"}
        fake = fakeadapter.install(home, claude=[killed, red, clash, solved], codex="pass")["claude"]
        task = taskfile.write(home, rig.path, front={"base": "stable", "target": "main"})
        done = home.ak("run", str(task), "--no-merge", timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        said = [Path(turn["argv"][3]).read_text() for turn in fake.runs()]
        self.assertEqual([re.findall(r"branch's commits added ([0-9]+)[.] A change", text) for text in said],
                         # the build, its restart once killed, its red check's repair, the rebase's conflict
                         [["0"], ["3"], ["8"], ["10"]])

    def test_a_run_launched_on_a_detached_commit_is_told_what_it_adds(self):
        home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, ["opus", "astra"], settings={"executor_lines": 40})
        rig = Rig(home, "widgets", files={"widget": "old\n"})
        rig.git("push", "origin", "main:stable")
        draft = rig.branch("draft", {"part.txt": "row\n" * 30})
        rig.commit({"widget": "theirs\n"})
        rig.git("checkout", "--detach", draft)
        clash = {**fakeadapter.WORK, "write": {"widget": "mine\n", "retry.txt": "x\n"}}
        solved = {**fakeadapter.PASS, "write": {"widget": "both\n"}, "sh": "git add -A; GIT_EDITOR=true git rebase --continue"}
        fake = fakeadapter.install(home, claude=[clash, solved], codex="pass")["claude"]
        task = taskfile.write(home, rig.path, front={"base": "stable", "target": "main"})
        done = home.ak("run", str(task), "--no-worktree", "--no-merge", timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        for turn, added in zip(fake.runs(), (30, 32), strict=True):     # the build, the rebase's conflict
            self.assertIn(f"branch's commits added {added}. ", Path(turn["argv"][3]).read_text())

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
            # the conversation the host ended is gone: its resume exits at once, saying nothing;
            # then the provider fails once
            return [(1, "", None, False), (1, 'API Error: 500 {"type":"error"}', "fresh-sid", False),
                    (0, "## Summary\nbuilt", "fresh-sid", False)][len(bodies) - 1]

        with patch.object(worker, "call", side_effect=call), patch.object(turns, "transient_wait"):
            turns.call_retrying(config.load(), "opus", turns.host_ended_prompt({}), root,
                                root / "run/round-1/executor", "executor", "lost-sid", lambda _line: None,
                                fresh_body="Build the widgets.",
                                checks={"lines": 40, "base": "HEAD", "at_ceiling": True})
        self.assertEqual([session for session, _ in bodies], ["lost-sid", None, "fresh-sid"])
        self.assertIn("Build the widgets.", bodies[1][1])
        for _session, body in bodies:
            for text in (f"{SAID} {COUNTED}", PROSE, CEILING):
                self.assertIn(text, body)
        self.assertNotIn(CEILING, change_rules.told({"at_ceiling": True, "reverts": "HEAD"}))


if __name__ == "__main__":
    unittest.main()
