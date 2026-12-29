"""A failed assertion alone cannot tell the fixer what the change broke."""

import unittest

import test_proof_weighed as proof
from agentkit import hand_in, prompts, record, run, turns, worker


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
        # the branch's changed tests are restored, and never the api.py the base has, named or not
        long = r"printf 'frame %d in handler\n' {1..40}; exit 1"
        for cmds, path, check, exits, restored in (
                (["python3 api.py"], "api.py", check, (1, 0), False),
                (["true"], "api.py", check, (1, 0), False),
                (["true"], "api.py", long, (1, 1), False),
                (["true"], "tests/proof [1].py", long, (1, 1), True)):
            with self.subTest(cmds=cmds, path=path, check=check):
                self.lp.cmds = cmds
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
        removed = prompts.proof_on(self.lp, "test ! -e tests/removed.py", self.directory / "proof.log",
                                   self.base, self.head, cited="tests/removed.py")
        self.assertEqual((removed["returncode"], removed["cited_path_restored"]), (0, True))

    def test_a_long_proof_with_crlf_reloads_the_whole_finding_and_warning(self):
        command = r"printf 'request %d failed\r\n' {1..500}; exit 1"
        self.assertEqual(self.review(proof.finding("api.py:1", "requests fail", command)), "FAIL")
        state = record.read_state(self.directory)
        self.assertNotIn("api.py:1 - requests fail", state["findings"])
        self.assertEqual(prompts.saved_findings(self.directory, state), self.lp.findings)
        del state["findings_file"]
        self.assertEqual(prompts.saved_findings(self.directory, state), self.lp.findings)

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

    def test_a_replay_keeps_its_warning_and_a_regression_gets_none(self):
        self.assertEqual(self.review(proof.finding("api.py:1", "earlier defect", self.fails)), "FAIL")
        self.assertEqual(self.review(proof.finding("legacy.py:1", "regression", self.regression)), "FAIL")
        self.assertIn("api.py:1 - earlier defect", self.lp.findings)
        self.assertIn("both the reviewed commit and base at api.py:1.", self.lp.findings)

    def test_a_replay_compares_the_corrected_test_with_base(self):
        def expect(expected):
            (self.wt / "tests/proof [1].py").write_text(f'import api\nassert api.mode == "{expected}"\n')
            self.commit(f"Expect {expected}")
            self.head = run.git(self.wt, "rev-parse", "HEAD")
            self.lp.validation = run.commit_identity(self.wt)

        expect("bsae")
        self.assertEqual(self.review(proof.finding("tests/proof [1].py:2", "mode changed", self.regression)), "FAIL")
        self.assertIn("## For the fixer", self.lp.findings)
        expect("base")
        self.assertEqual(self.review(), "FAIL")
        self.assertIn(f"Base {self.base} (cited path restored from the reviewed commit):\n  [exit 0]",
                      self.lp.findings)
        self.assertNotIn("## For the fixer", self.lp.findings)


if __name__ == "__main__":
    unittest.main()
