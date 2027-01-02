"""A failed assertion alone cannot tell the fixer what the change broke."""

import os
import shutil
import unittest
from unittest.mock import patch

import test_proof_weighed as proof
from agentkit import hand_in, prompts, record, turns, worker


class ReviewScope(unittest.TestCase):
    def test_reviewers_explain_what_makes_a_failure_matter(self):
        for role in ("reviewer", "reviewer-pr", "reviewer-scratch"):
            with self.subTest(role=role):
                for words in ("realistic case", "expected and actual results", "impact",
                              "task requirement or concrete correctness risk",
                              "Design preferences, complexity, scope and naming are what a note is for"):
                    self.assertIn(words, worker.PREAMBLES[role])


class FixerReport(unittest.TestCase):
    setUp = proof.ProofWeighed.setUp
    commit = proof.ProofWeighed.commit
    review = proof.ProofWeighed.review
    assert_restored = proof.ProofWeighed.assert_restored

    def test_one_warning_names_only_blocking_sites_with_two_failures_even_after_reload(self):
        on_branch = "if grep -q branch api.py; then exit 7; fi; "
        self.assertEqual(self.review(
            proof.finding("api.py:1", "fails on both", self.fails),
            proof.finding("api.py:1", "another proof", r"printf 'Checking...\r## Notes\n'; exit 1"),
            proof.finding("api.py:3", "different exits", on_branch + "exit 2"),
            proof.finding("legacy.py:1", "regression", self.regression),
            proof.finding("same.py:1", "unavailable on base", on_branch + "exit 127"),
            proof.finding("api.py:2", "old follow-up", self.fails),
            proof.finding("api.py:5", "design note", quote="tail = True")), "FAIL")
        state = record.read_state(self.directory)
        report = prompts.saved_findings(self.directory, state)
        self.assertEqual(report, self.lp.findings)
        self.assertEqual([row["kind"] for row in state["review_records"]],
                         ["finding"] * 5 + ["follow-up", "note", "done"])
        fixer = prompts.without_followups(report)
        self.assertIn("Checking...\r## Notes", fixer)
        self.assertNotIn("old follow-up", fixer)
        self.assertNotIn("design note", fixer)
        findings, warning = fixer.split("## For the fixer\n")
        self.assertIn("legacy.py:1 - regression", findings)
        self.assertIn("same.py:1 - unavailable on base", findings)
        self.assertIn("both the reviewed commit and base at api.py:1, api.py:3.", warning)
        for words in ("may include changed tests", "alone cannot establish a regression",
                      "task requirement or concrete correctness risk", "Dispute", "with evidence"):
            self.assertIn(words, warning)

    def test_identical_captured_output_once(self):
        trace = r"printf 'frame %d in handler\n' {1..40}; "
        on_branch = "if grep -q branch api.py; then exit 7; fi"
        endings = (r"if grep -q branch api.py; then printf 'frame %d\r\n' {1..40}; "
                   r"else printf 'frame %d\n' {1..40}; fi; exit 1")
        padded = r"printf 'export failed'; printf '\n%.0s' {1..60}; exit 1"
        self.assertEqual(self.review(
            proof.finding("api.py:1", "repeated trace", trace + "exit 1"),
            proof.finding("api.py:3", "own exits", trace + on_branch),
            proof.finding("api.py:4", "line endings", endings),
            proof.finding("same.py:1", "padded", padded)), "FAIL")
        state = record.read_state(self.directory)
        fixer = prompts.without_followups(prompts.saved_findings(self.directory, state))
        self.assertTrue(fixer.startswith("VERDICT: FAIL\n"))
        self.assertIn("both the reviewed commit and base at api.py:1, api.py:4, same.py:1.", fixer)
        repeated, exits, differ, trimmed = fixer.split("## For the fixer")[0].split("\n- ")[1:]
        same = "[captured output identical to the commit's above]"
        for item, command, status in ((repeated, trace + "exit 1", "exit 1"),
                                      (exits, trace + on_branch, "exit 0")):
            self.assertIn(f"$ {command}\n  Commit {self.head}:\n", item)
            self.assertEqual(item.count("frame 40 in handler"), 1)
            self.assertIn(f"\n  Base {self.base}:\n  [{status}]\n  {same}", item)
        self.assertIn("[exit 7]", exits)
        self.assertNotIn(same, differ)
        self.assertIn("frame 39\r\n", differ)
        self.assertIn("frame 39\n", differ)
        # 73 characters stored, 13 shown: the item's end trims its line feeds
        self.assertEqual(trimmed.count("\n  export failed"), 2)
        for row in state["review_records"][:2]:
            self.assertIn("frame 40 in handler", row["evidence"]["base"]["output"])
            self.assertEqual(row["evidence"]["base"]["output"], row["evidence"]["output"])

    def test_base_restored_path(self):
        check = """python3 -c 'import api; print("checking"); assert api.mode == "base"'"""
        said = f"Base {self.base} (cited path restored from the reviewed commit):"
        silent = f"Base {self.base}:"
        # base keeps its own api.py where the task names it, and is given the change's new test
        for cmds, path, check, exits, restored in (
                (["python3 api.py"], "api.py", check, (1, 0), False),
                (["python3 api.py"], "api.py", "exit 1", (1, 1), False),
                (["true"], "tests/proof [1].py", "exit 1", (1, 1), True),
                (["python3 tests/proof [1].py"], "same.py", "exit 1", (1, 1), False),
                (["true"], "api.py", check, (1, 0), False)):
            with self.subTest(cmds=cmds, path=path, check=check):
                self.lp.cmds, self.lp.state["review_records"] = cmds, []     # each a first review
                self.review(proof.finding(f"{path}:1", "mode changed", check))
                state = record.read_state(self.directory)
                evidence = state["review_records"][0]["evidence"]
                self.assertEqual((evidence["returncode"], evidence["base"]["returncode"]), exits)
                self.assertIs(evidence["base"]["cited_path_restored"], restored)
                fixer = prompts.without_followups(prompts.saved_findings(self.directory, state)).split("\n- ")[1]
                self.assertIn(said if restored else silent, fixer)
                self.assertNotIn(silent if restored else said, fixer)
                del evidence["base"]["cited_path_restored"]
                self.assertIn(silent, hand_in.item_text(state["review_records"][0]))
        with patch.dict(os.environ, {"GIT_LITERAL_PATHSPECS": "1"}):    # git then takes ak's `:(literal)` for a name
            removed = prompts.proof_on(self.lp, "test ! -e tests/removed.py", self.directory / "proof.log",
                                       self.base, self.head, cited="tests/removed.py")
        self.assertEqual((removed["returncode"], removed["cited_path_restored"]), (0, True))

    def test_promoted_follow_up_names_the_test_restored_on_base(self):
        follow_up = ["follow-up", "tests/proof [1].py:5", "mode changed", "breaks callers", "--run", self.regression]
        self.assertEqual(self.review(follow_up), "FAIL")
        self.assertIn(f"Base {self.base} (cited path restored from the reviewed commit):\n  [exit 0]", self.lp.findings)
        self.assertIn("its proof passes on base", self.lp.findings)

    def test_base_keeps_its_product_beside_a_new_test_differing_only_in_case(self):
        product = self.wt / "Test_report.py"
        product.write_text("ready = True\n")
        self.commit("Report ready")
        base = proof.run.git(self.wt, "rev-parse", "HEAD")
        product.write_text("ready = False\n")
        (self.wt / "test_report.py").write_text("import Test_report\nassert Test_report.ready\n")
        self.commit("Break the report and add its test")
        head = proof.run.git(self.wt, "rev-parse", "HEAD")
        with patch.dict(os.environ, GIT_ICASE_PATHSPECS="1"):
            tried = prompts.proof_before(self.lp, "python3 test_report.py", self.directory / "proof.log", base, head)
        self.assertEqual(tried["returncode"], 0, tried["output"])

    def test_a_test_folder_become_one_file_is_laid_over_either_way_round(self):
        data, commits = self.wt / "tests/data", []
        for path in data / "input.txt", data:
            shutil.rmtree(data, ignore_errors=True)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\n")
            path.chmod(0o755)
            self.commit(f"Keep the input in {path.name}")
            commits.append(proof.run.git(self.wt, "rev-parse", "HEAD"))
        for (older, newer), held in (commits, "tests/data"), (commits[::-1], "tests/data/input.txt"):
            with self.subTest(held=held):
                laid = prompts.proof_before(self.lp, held, self.directory / "proof.log", older, newer)
                self.assertEqual(laid["returncode"], 0)

    def test_a_test_split_into_a_folder_or_joined_again_is_laid_over_as_the_test_it_was(self):
        runner, commits = self.wt / "test_runner", []
        for path, said in ((runner, "whole"), (runner / "driver.py", "split"),
                           (runner / "driver.py", "mended"), (runner, "joined")):
            shutil.rmtree(runner, ignore_errors=True)
            runner.unlink(missing_ok=True)
            path.parent.mkdir(exist_ok=True)
            path.write_text(f"#!/bin/sh\necho {said}\n")
            path.chmod(0o644 if said == "split" else 0o755)
            self.commit(said)
            commits.append(proof.run.git(self.wt, "rev-parse", "HEAD"))
        self.lp.state["base_sha"], split, mended, joined = commits
        # neither starts on the older commit: its driver is not executable, then its runner is a folder
        for older, newer, command, said in ((split, mended, "test_runner/driver.py", "mended"),
                                            (mended, joined, "./test_runner", "joined")):
            with self.subTest(said=said):
                tried = prompts.proof_before(self.lp, command, self.directory / "proof.log", older, newer)
                self.assertEqual(tried["output"], said + "\n")

    def test_a_program_still_starts_on_base_where_the_change_has_a_folder_with_tests_in_its_place(self):
        tool, commits = self.wt / "bin/export", []
        for path in tool, tool / "test_export.py":
            tool.unlink(missing_ok=True)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("print('Ready')\n")
            self.commit(f"Export from {path.name}")
            commits.append(proof.run.git(self.wt, "rev-parse", "HEAD"))
        tried = prompts.proof_before(self.lp, "python3 bin/export", self.directory / "proof.log", *commits)
        self.assertEqual(tried["returncode"], 0)
        # Laying the new test over a failure would replace the program with a directory.
        tried = prompts.proof_before(self.lp, "test -d bin/export", self.directory / "proof.log", *commits)
        self.assertEqual(tried["returncode"], 1)

    def test_base_keeps_a_program_folder_where_the_change_has_one_file_a_check_names(self):
        tool, commits = self.wt / "bin/export", []
        for path, said in (tool / "__main__.py", "no export yet"), (tool, "export broke"):
            shutil.rmtree(tool, ignore_errors=True)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"raise SystemExit({said!r})\n")
            self.commit(said)
            commits.append(proof.run.git(self.wt, "rev-parse", "HEAD"))
        self.lp.cmds = ["python3 bin/export"]
        tried = prompts.proof_before(self.lp, "python3 bin/export", self.directory / "proof.log", *commits)
        self.assertEqual(tried["output"], "no export yet\n")

    def test_a_folder_named_as_a_commit_is_no_path_to_compare(self):
        (self.wt / self.base).mkdir()
        (self.wt / self.base / "kept.txt").write_text("kept")
        self.commit("Keep what base said")
        head = proof.run.git(self.wt, "rev-parse", "HEAD")
        self.assertIn("api.py", prompts.changed_paths(self.lp, head, since=self.base))
        self.assertEqual(prompts.inside_fix(self.lp, {"path": "api.py", "line": 1}, self.base, head), 1)

    def test_a_check_base_cannot_start_is_read_from_the_run_that_could(self):
        check, test, commits = self.wt / "check.sh", self.wt / "tests/check.sh", []
        check.write_text("#!/bin/sh\nexit 3\n")
        test.write_text("#!/bin/sh\ncat default.conf || exit 2\nkill -TERM $$\n")
        for mode in 0o644, 0o755:
            check.chmod(mode)
            test.chmod(mode)
            if commits:
                (self.wt / "default.conf").write_text("retries=3\n")
            self.commit(f"Mode {mode:o}")
            commits.append(proof.run.git(self.wt, "rev-parse", "HEAD"))
        self.lp.cmds = ["./check.sh", "test -s default.conf"]
        # the last reads the new file as well, and is the one to report though it does not finish
        for command, exits, restored, said in (("./check.sh", 3, True, ""), ("./none.sh", 127, False, ""),
                                               ("exec tests/check.sh", -15, False, "retries=3\n")):
            tried = prompts.proof_before(self.lp, command, self.directory / "proof.log", *commits, cited="check.sh")
            self.assertEqual((tried["returncode"], tried["cited_path_restored"]), (exits, restored))
            self.assertIn(said, tried["output"])

    def test_a_long_proof_with_crlf_reloads_the_whole_finding_and_warning(self):
        command = r"printf 'request %d failed\r\n' {1..500}; exit 1"
        self.assertEqual(self.review(proof.finding("api.py:1", "requests fail", command)), "FAIL")
        state = record.read_state(self.directory)
        self.assertNotIn("api.py:1 - requests fail", state["findings"])
        self.assertEqual(prompts.saved_findings(self.directory, state), self.lp.findings)
        del state["findings_file"]
        self.assertEqual(prompts.saved_findings(self.directory, state), self.lp.findings)

    def test_what_a_review_could_not_prove_stays_in_a_later_ones_result_once(self):
        note, other = (proof.finding(f"api.py:{line}", "design note", quote=quote) for line, quote in ((5, "tail = True"), (1, "mode")))
        defect, proven = (proof.finding(*where, self.fails) for where in (("api.py:1", "defect"), ("api.py:5", "design note")))
        for commands, kept in ((note, other, defect), 2), ((), 2), ((note,), 1), ((), 1), ((proven,), 0):
            self.review(*commands)
            self.assertNotIn("design note", prompts.without_followups(self.lp.findings))    # its fixer never hears it
            self.assertEqual(["design note" in text for text in self.lp.state["notes"]].count(True), kept)

    def test_legacy_answers_match_the_tail_the_worker_read_from_final_md(self):
        answer = self.lp.round_dir / "reviewer" / "final.md"
        answer.parent.mkdir(parents=True)
        answer.write_text("## Findings\n- api.py:1 - requests fail\n" + "  request failed\n" * 500,
                          newline="\r\n")
        report = turns.read_answer(answer)
        state = {"findings": report.strip()[-8000:], "round_summaries": [{}]}
        self.assertNotIn("api.py:1", state["findings"])
        self.assertEqual(prompts.saved_findings(self.directory, state), report)
        self.assertEqual(prompts.saved_findings(None, {**state, "findings_file": str(answer)}), report)

    def test_a_regression_gets_no_warning_and_a_replay_keeps_its_own(self):
        site = "tests/proof [1].py:1"
        self.assertEqual(self.review(proof.finding(site, "earlier defect", self.fails)), "FAIL")
        self.assertEqual(self.review(proof.finding("legacy.py:1", "regression", self.regression, kind="follow-up")[:-2]), "FAIL")
        self.assertIn(f"{site} - earlier defect", self.lp.findings)
        self.assertIn(f"proof fail on both the reviewed commit and base at {site}. This", self.lp.findings)
        self.assertIn("its proof passes on base", self.lp.findings)
        # main moved: what its older commit did tells nothing of base now
        proof.run.git(self.wt, "checkout", "-q", "main")
        (self.wt / "api.py").write_text('mode = "other"\n')
        self.commit("Main breaks the mode too")
        self.lp.state["base_sha"] = moved = proof.run.git(self.wt, "rev-parse", "HEAD")
        proof.run.git(self.wt, "checkout", "-q", "ak/fix-api")
        self.assertEqual(self.review(), "FAIL")
        self.assertIn(f"{site} - earlier defect", self.lp.findings)
        self.assertIn(f"\n  Base {moved} (cited path restored from the reviewed commit):\n  [exit 7]\n", self.lp.findings)
        self.assertNotIn(self.base, self.lp.findings)
        self.assertNotIn("its proof passes on base", self.lp.findings)
        self.assertIn(f"proof fail on both the reviewed commit and base at legacy.py:1, {site}. This", self.lp.findings)


if __name__ == "__main__":
    unittest.main()
