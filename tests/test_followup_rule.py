"""Every round's follow-ups survive as the run's, whatever its verdict; flaky check evidence only a passing round's.

Temporary HOME, stubbed reviewers and GitHub; shell checks run only in the fixture.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import account_home
from fixtures.hand_in import records, submitting
from agentkit import config, deliver, gate, gitcall, hand_in, land, prompts, run, transitions, turns, worker
from agentkit import record as run_record

DEFECT = "a.py:1 - empty input crashes - base abc123: `parse([])` raises IndexError"
OTHER = "b.py:2 - zero divisor crashes - base abc123: `ratio(0)` raises ZeroDivisionError"


class FollowupRule(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-followup-rule-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(account_home(self.root))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0",
            "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": ""}))
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        self.stack.enter_context(patch.object(transitions, "history_role_tokens"))
        self.stack.enter_context(patch.object(run.history, "update_run"))
        self.stack.enter_context(patch.object(gitcall, "dirty_paths", return_value=[]))
        # These checks cover carrying weighed records; replay is covered by followup_runs.
        self.stack.enter_context(patch.object(prompts, "weigh_review", side_effect=
                                             lambda _lp, submitted, *_args, **_kw: submitted))
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        directory = config.RUNS / "followup-fixture"
        directory.mkdir(parents=True)
        state = {"run_id": directory.name, "title": "Follow-up fixture", "state": "running",
                 "base": "origin/main", "base_sha": "abc123", "branch": "ak/fix-api",
                 "rounds": 3, "round_summaries": [], "executor": "executor",
                 "reviewer": "reviewer", "scratch": True, "repo": str(self.workspace),
                 "worktree": str(self.workspace)}
        cfg = {"models": {name: {"harness": "test", "model": name, "effort": "high",
                                "provider": provider}
                          for name, provider in (("executor", "acme"), ("reviewer", "beta"))},
               "providers": {"acme": {}, "beta": {}}}
        self.lp = run.Loop(cfg, directory, state, {}, lambda _: None, self.workspace,
                           "# Fixture", ["true"], "")
        self.lp.rnd = 1
        self.lp.save()

    def review(self, *items, verdict="PASS", ok=True, output="$ true\n[exit 0]", record=True,
               code=0):
        answer = f"VERDICT: {verdict}\n\n## Findings\n\n"
        if items:
            answer += "## Follow-ups\n" + "\n".join(
                "- " + item.replace("\n", "\n  ") for item in items) + "\n"
        with patch.object(turns, "call_retrying", side_effect=submitting((code, answer, None, False))):
            return run.review(self.lp, "## Summary\nFixture", ok, output, record=record)

    def gate(self):
        command = "if test -f seen; then echo passed; else touch seen; echo broken; exit 1; fi"
        ok, output = gate.run_done_when([command], self.workspace,
                                      self.lp.run_dir / "donewhen.log", set(),
                                      limit=30, run_dir=self.lp.run_dir)
        self.assertTrue(ok, output)
        flake = next(record for record in output.split("\n\n") if record.startswith("flaky: "))
        saved = Path(flake.splitlines()[1].removeprefix("failed output: "))
        self.assertEqual(saved.parent, self.lp.run_dir)
        self.assertEqual(saved.read_text(), "broken\n")
        self.assertEqual(flake.splitlines()[2:], ["broken"])
        return output, flake

    def assert_followups(self, items):
        items = [item if item.startswith("flaky: ") else hand_in.Review(records(
            "VERDICT: PASS\n## Follow-ups\n- " + item.replace("\n", "\n  "))).followups[0]
                 for item in items]
        self.assertEqual(self.lp.state["followups"], items)
        self.assertEqual(run_record.read_state(self.lp.run_dir)["followups"], items)

    def test_every_reviewer_uses_the_same_proven_preexisting_defect_rule(self):
        for role, preamble in worker.PREAMBLES.items():
            if not role.startswith("reviewer"):
                continue
            with self.subTest(role=role):
                self.assertIn(worker.GATE, preamble)
                for words in ("of a kind that would fail a round, with that same evidence",
                              "existed before this task",
                              "prove that with `--before 'base or ancestor commit, or verbatim lines from the named file at base'`",
                              "Hand it in with `ak hand-in follow-up",
                              "however long the follow-ups list is"):
                    self.assertIn(words, preamble)

    def test_a_failed_reviews_follow_ups_are_carried_into_the_pass_its_flakes_not(self):
        output, _ = self.gate()
        self.assertEqual(self.review(DEFECT, verdict="FAIL", output=output), "FAIL")
        self.assert_followups([DEFECT])
        self.lp.rnd += 1
        self.assertEqual(self.review(OTHER), "PASS")
        self.assert_followups([DEFECT, OTHER])

    def test_a_re_review_puts_its_words_in_place_and_an_empty_one_drops_nothing(self):
        self.review(DEFECT, OTHER)
        self.assert_followups([DEFECT, OTHER])
        # the same file and what is the defect kept, in the later words; other words for what is
        # wrong are another defect, even at the same line
        updated = DEFECT + "; also reproduced on main before the task"
        later = "a.py:1 - negative input crashes - base abc123: `parse([-1])` raises ValueError"
        self.review(updated, later, record=False)
        self.assert_followups([updated, OTHER, later])
        self.review(record=False)
        self.assert_followups([updated, OTHER, later])
        self.assertIn("## Follow-ups", deliver.pr_body(self.lp.state))

    def test_a_follow_up_handed_in_again_on_a_new_head_is_kept_once_as_last_proven(self):
        def weighed(n):
            # the fixer's commit moves the head, and with it the line, the why and the proof's
            # command; a landing rebase moves the base its text names
            row = {"kind": "follow-up", "path": "a.py", "line": int(n), "what": "empty input crashes",
                   "why": f"callers crash {n}", "before": f"base {n * 40}: the proof fails there too",
                   "evidence": {"run": f"false {n}", "commit": n * 40, "returncode": int(n),
                                "output": f'File "cli.py", line {n}'}}
            return lambda *_args, **_kw: hand_in.Review([row, {"kind": "done"}])
        for n in "12":
            with patch.object(prompts, "weigh_review", side_effect=weighed(n)):
                self.review()
            self.lp.rnd += 1
        [item] = self.lp.state["followups"]
        self.assertTrue(item.startswith("a.py:2 - empty input crashes - callers crash 2"), item)
        self.assertIn("Commit " + "2" * 40, item)
        self.assertEqual(self.lp.state["followup_checks"], {item: "false 2"})
        # ... while another defect with the same check is another follow-up, kept beside it
        other = {"kind": "follow-up", "path": "b.py", "line": 2, "what": "zero divisor crashes",
                 "why": "callers crash", "evidence": {"run": "false", "commit": "3" * 40,
                                                     "returncode": 1, "output": ""}}
        with patch.object(prompts, "weigh_review",
                          return_value=hand_in.Review([other, {"kind": "done"}])):
            self.review()
        self.assertEqual(len(self.lp.state["followups"]), 2)
        self.assertTrue(any(text.startswith("b.py:2 - zero divisor crashes") for text in self.lp.state["followups"]))

    def test_a_pass_overridden_by_the_loop_keeps_its_followups_too(self):
        self.review(OTHER)
        for ok, code in ((False, 0), (True, 1)):
            with self.subTest(ok=ok, code=code):
                self.assertEqual(self.review(DEFECT, ok=ok, code=code), "FAIL")
                self.assert_followups([OTHER, DEFECT])

    def test_no_number_limit_on_distinct_defects(self):
        items = [DEFECT.replace("empty input", f"input {n}") for n in range(30)]
        self.review(*items)
        self.assert_followups(items)

    def test_indented_evidence_stays_with_its_item(self):
        item = ("a.py:1 - empty input crashes - rejects valid input\n\n"
                "Base abc123:\n```python\nparse([])\n```\nIndexError")
        self.review(item, OTHER)
        self.assert_followups([item, OTHER])
        self.assertIn("- " + item.replace("\n", "\n  "), deliver.pr_body(self.lp.state))

    def test_flaky_evidence_joins_the_passing_review_and_pr_without_shared_files(self):
        output, flake = self.gate()
        self.review(DEFECT, output=output)
        self.assert_followups([DEFECT, flake])
        url = "https://github.com/acme/project/pull/7"
        with patch.object(gitcall, "gh", return_value=(0, url)):
            self.assertEqual(deliver.open_pr(self.lp, "main"), url)
        body = (self.lp.run_dir / "pr-body.md").read_text()
        self.assertIn("- " + DEFECT, body)
        self.assertIn("- " + flake.replace("\n", "\n  "), body)
        self.assertFalse((config.HOME / "followups").exists())

    def test_existing_files_and_archives_are_neither_read_nor_written(self):
        directory = config.HOME / "followups"
        directory.mkdir(parents=True)
        files = {"workspace.md": b"old follow-ups\n", "WORKSPACE.md": b"other case\n",
                 "workspace.archive.md": b"old archive\n"}
        for name, content in files.items():
            (directory / name).write_bytes(content)
        original = Path.open

        def guarded(path, *args, **kwargs):
            self.assertFalse(path.is_relative_to(directory), f"accessed {path}")
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", guarded), \
                patch.object(gitcall, "gh", return_value=(0, "https://github.com/acme/project/pull/7")):
            output, _ = self.gate()
            self.review(DEFECT, output=output)
            deliver.open_pr(self.lp, "main")
            self.review(OTHER, record=False)
            deliver.open_pr(self.lp, "main")
        self.assertEqual({path.name: path.read_bytes() for path in directory.iterdir()}, files)
        self.assertNotIn("followups/", (REPO / "orchestrator.md").read_text())

    def test_final_check_flake_joins_the_saved_passing_review(self):
        self.review(DEFECT)
        output, flake = self.gate()
        self.lp.once = ["fixture check"]
        with patch.object(gitcall, "integration_checkout"), \
                patch.object(gitcall, "git", return_value="abc123"), \
                patch.object(gitcall, "commit_identity", return_value=dict(head_sha="abc123", tree_sha="tree")), \
                patch.object(land, "_absent_sparse", return_value=()), \
                patch.object(land, "_clean_checkout", return_value=True), \
                patch.object(gate, "run_done_when", return_value=(True, output)):
            self.assertTrue(run.final_check(self.lp, "origin/main"))
        self.assert_followups([DEFECT, flake])
        self.assertIn(flake.replace("\n", "\n  "), deliver.pr_body(self.lp.state))

    def test_existing_pr_carries_the_grown_list_and_retries_a_failed_update(self):
        url = "https://github.com/acme/project/pull/7"
        self.review(DEFECT)
        with patch.object(gitcall, "gh", return_value=(0, url)):
            deliver.open_pr(self.lp, "main")
        self.review(OTHER, record=False)          # the list grew: the description follows
        bodies = []

        def gh(_cwd, *args):
            # `gh pr edit` as gh 2.46 answers since GitHub retired Projects (classic): it fails
            # and changes nothing, so the description goes through the REST API
            if args[:2] == ("pr", "edit"):
                return 1, ("GraphQL: Projects (classic) is being deprecated in favor of the new "
                           "Projects experience (repository.pullRequest.projectCards)")
            self.assertEqual(args[:6], ("api", "--hostname", "github.com", "-X", "PATCH", "repos/acme/project/pulls/7"))
            self.assertEqual(args[6], "-F")
            bodies.append(Path(args[7].removeprefix("body=@")).read_text())
            return (1, "update failed") if len(bodies) == 1 else (0, "")

        with patch.object(gitcall, "gh", side_effect=gh):
            self.assertIsNone(deliver.open_pr(self.lp, "main"))
            self.assertEqual(deliver.open_pr(self.lp, "main"), url)
            self.assertEqual(deliver.open_pr(self.lp, "main"), url)
        self.assertEqual(len(bodies), 2)
        self.assertEqual(bodies[0], bodies[1])
        self.assertIn("## Follow-ups", bodies[1])
        self.assertIn("b.py:2 - zero divisor crashes", bodies[1])
        self.assertEqual((self.lp.run_dir / "pr-body.md").read_text(), bodies[1])


if __name__ == "__main__":
    unittest.main()
