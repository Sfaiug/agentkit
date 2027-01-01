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
from agentkit import change_rules, config, hand_in, record, roundloop, run, turns, worker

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
        rig.commit({"widget": "theirs\n", "theirs.txt": "row\n" * 60})     # theirs count for no turn
        red = {"write": {"part.txt": "row\n" * 5}, "commit": "its check still fails", "final": "## Summary\npart"}
        clash = {**fakeadapter.WORK, "write": {"widget": "mine\n", "retry.txt": "x\n"}}
        solved = {**fakeadapter.PASS, "write": {"widget": "both\n"}, "sh": "git add -A; GIT_EDITOR=true git rebase --continue"}
        fake = fakeadapter.install(home, claude=[red, clash, solved], codex="pass")["claude"]
        task = taskfile.write(home, rig.path, front={"base": "stable", "target": "main"})
        done = home.ak("run", str(task), "--no-merge", timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        said = [Path(turn["argv"][3]).read_text() for turn in fake.runs()]
        self.assertEqual([[handed["code"] for handed in turn["hand_ins"]] for turn in fake.runs()], [[], [0], [0]])
        for text in said:
            self.assertIn(f"{SAID} 40 added lines", text)
        self.assertEqual([re.findall(r"branch's commits added ([0-9]+)[.] A change", text) for text in said],
                         [["0"], ["5"], ["7"]])     # the build, its red check's repair, the rebase's conflict

    def test_a_conflict_turn_is_counted_against_the_target_its_base_diverged_from(self):
        merge, rebase = "git commit --no-edit", "GIT_EDITOR=true git rebase --continue"
        newer = (f"{merge} && git update-ref refs/remotes/origin/main origin/next"
                 " && git merge --no-edit origin/main")     # the target moved on, and the fixer took that in too
        for how, ours, theirs, finish, code in (("rebase", 1, 60, rebase, 0), ("merge", 60, 1, merge, 2),
                                                ("merge", 1, 60, "true", 0),      # staged, not committed
                                                ("merge", 1, 1, newer, 0)):
            with self.subTest(how=how, finish=finish), Home() as home:
                akconfig.write(home, ["opus", "astra"], settings={"executor_lines": 40})
                rig = Rig(home, "widgets", files={"widget": "old\n"})
                rig.branch("feature", {"feature.txt": "feature\n" * ours})
                rig.commit({"widget": "theirs\n", "theirs.txt": "row\n" * theirs})
                rig.branch("next", {"next.txt": "row\n" * 60})
                clash = {**fakeadapter.WORK, "write": {"widget": "mine\n", "retry.txt": "x\n"}}
                solved = {**fakeadapter.PASS, "write": {"widget": "both\n"}, "sh": f"git add -A; {finish}"}
                fake = fakeadapter.install(home, claude=[clash, solved], codex="pass")["claude"]
                task = taskfile.write(home, rig.path, front={"base": "feature", "target": "main", "merge": how})
                done = home.ak("run", str(task), "--no-merge", timeout=300)
                self.assertEqual(fake.runs()[1]["hand_ins"][0]["code"], code, done.out + done.err)

    def test_a_merge_not_committed_yet_is_counted_as_the_loop_will_leave_it(self):
        rows = {"data.txt": "row\n" * 60}
        gone = {"data.txt": None}
        for name, start, theirs, work, sides, kept, code in (
                ("kept what they removed", rows, gone, {}, ["origin/main"], True, 2),
                ("took in what they added", {}, rows, {}, ["origin/main"], False, 0),
                ("kept, their side second", rows, gone, {}, ["origin/side", "origin/main"], True, 2),
                ("took in, their side second", {}, rows, {}, ["origin/side", "origin/main"], False, 0),
                ("took in by an annotated tag", {}, rows, {}, ["v2"], False, 0),
                ("nothing left to commit, so the loop commits no merge", {}, rows, rows, ["origin/main"], False, 2)):
            with self.subTest(name), Home() as home:
                rig = Rig(home, "widgets", files={"widget": "old\n", **start})
                base = rig.head()
                rig.branch("side", {"side.txt": "x\n"})
                rig.commit(theirs)
                rig.git("tag", "-a", "v2", "-m", "release")
                rig.git("checkout", "-q", "-b", "work", base)
                for path, text in {"retry.txt": "x\n", **work}.items():
                    (rig.path / path).write_text(text)
                rig.git("add", "-A")
                rig.git("commit", "-q", "-m", "work")
                rig.git("merge", "--no-commit", *sides)
                if kept:
                    rig.git("restore", "--source=HEAD", "--staged", "--worktree", "data.txt")
                    (rig.path / "retry.txt").write_text("y\n")
                files = ["retry.txt", "side.txt", *(["data.txt"] if code else [])]
                channel = hand_in.start(Path(tempfile.mkdtemp(dir=home.root)), rig.path, role="fixer", checks={
                    "base": base, "upstream": "origin/main", "lines": 40, "files": files})
                done = home.ak("hand-in", "done", cwd=rig.path, env={hand_in.ENV: channel})
                self.assertEqual((done.code, "split it" in done.err, "outside files" in done.err),
                                 (code, bool(code), False), done.err)

    def test_done_refuses_each_turn_told_the_ceiling_and_uncountable_repo_still_runs(self):
        with Home() as home:
            rig = Rig(home, "widgets", files={"widget": "old\n"})
            (rig.path / "extra.txt").write_text("row\n" * 6)
            for role, limit, code in ("executor", 5, 2), ("fixer", 5, 2), ("fixer", 6, 0), ("fixer", "no limit", 0):
                with self.subTest(role=role, limit=limit):
                    channel = hand_in.start(Path(tempfile.mkdtemp(dir=home.root)), rig.path, role=role,
                                            checks={"base": rig.head(), "lines": limit})
                    done = home.ak("hand-in", "done", cwd=rig.path, env={hand_in.ENV: channel})
                    self.assertEqual((done.code, "split it" in done.err), (code, bool(code)), done.err)

        tmp = tempfile.TemporaryDirectory(prefix="ak-build-budget-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, key, root / key.lower()))
        stack.enter_context(patch.dict(os.environ, {
            "HOME": str(root), "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        config.ensure_dirs()
        not_git = root / "not-a-repo"
        not_git.mkdir()

        def run_exec(label, role, branch, **extra):
            run_dir = config.RUNS / f"20260101-0900-{label}"
            run_dir.mkdir(parents=True, exist_ok=True)
            state = {"run_id": run_dir.name, "title": "Fix", "state": "running", "repo": str(not_git),
                     "worktree": str(not_git), "base": "main", "base_sha": "0" * 40, "branch": branch,
                     "executor": "opus", "reviewer": "astra", "rounds": 3, "round_summaries": [],
                     "policy": {**config.policy(), "executor_lines": 40}, **extra}
            record.save_state(run_dir, state)
            lp = run.Loop(config.load(), run_dir, state, {}, lambda _s: None, not_git, "# Fix", ["true"], "Do it.")
            lp.rnd = 1
            seen = {}

            def fake_call(_cfg, _model, _body, _wt, out, _role, _sid, _log, _lim, **kw):
                out.mkdir(parents=True, exist_ok=True)
                seen.update(kw["checks"])
                return 0, "## Summary\nok", None, False

            with patch.object(turns, "call_retrying", side_effect=fake_call):
                roundloop.execute(lp, role, "Do it.", role)
            return seen

        for label, branch in (("uncountable", "ak/fix"), ("no-branch", None)):
            with self.subTest(label=label):
                seen = run_exec(label, "executor", branch)
                self.assertEqual((seen["lines"], seen["adds"]), (40, None))
        # A landing fixer on a no-review run has no first review left to count for.
        landing = run_exec("landing", "fixer", "ak/fix", review_pending={"round": 1, "record": False})
        self.assertEqual((landing["lines"], landing["adds"]), ("no limit", None))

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
            self.assertNotIn("Before this turn", body)
        self.assertNotIn(CEILING, change_rules.told({"at_ceiling": True, "reverts": "HEAD"}))


if __name__ == "__main__":
    unittest.main()
