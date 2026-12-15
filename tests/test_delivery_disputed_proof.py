"""A concession leaves independent proofs at the same line to ak's replay."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import test_blocking_gate as gate
from agentkit import hand_in, prompts


CONCEDE = ["concede", "api.py:2", "The flag is correct."]


class DisputeIdentity(unittest.TestCase):
    def test_only_a_unique_proof_can_be_inferred_from_a_site(self):
        site = {"path": "api.py", "line": 2}
        a, b = [{**site, "evidence": {"run": command}} for command in ("check a", "check b")]
        self.assertEqual(prompts.disputed_proofs([a], [site]), {hand_in.site_proof(a)})
        self.assertEqual(prompts.disputed_proofs([a, b], [site]), set())
        dispute = {**site, "finding": {**b, "what": "earlier wording"}}
        self.assertEqual(prompts.disputed_proofs([a, b], [dispute]), {hand_in.site_proof(b)})

    def test_a_symlink_changes_the_dispute_path_but_not_the_handed_proof(self):
        findings = [dict(path="api.py", line=2, what=name, evidence={"run": f"check {name}"})
                    for name in ("flag", "mode")]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "settings.py").write_text('mode = "fixed"\nflag = "branch"\n')
            (root / "api.py").symlink_to("settings.py")
            dispute = hand_in.checked(["dispute", "api.py:2", "Intentional", "--quote", 'flag = "branch"'],
                                      root, role="fixer", findings=findings)
        self.assertEqual(dispute["path"], "settings.py")
        self.assertEqual(prompts.disputed_proofs(findings, [dispute]), {hand_in.site_proof(findings[0])})


class DisputedProof(unittest.TestCase):
    setUp = gate.BlockingGate.setUp
    commit = gate.BlockingGate.commit
    review = gate.BlockingGate.review
    write = gate.BlockingGate.write
    dispute = gate.BlockingGate.dispute
    disputed = gate.BlockingGate.disputed
    prompt = gate.BlockingGate.prompt

    def test_the_other_proof_still_blocks_once(self):
        self.disputed(gate.finding("api.py:2", "flag needs fixed mode", self.mode_fixed))
        self.assertEqual(self.review(CONCEDE), "FAIL")
        [blocker] = [row for row in self.lp.state["review_records"] if row["kind"] == "finding"]
        self.assertEqual(blocker["evidence"]["run"], self.mode_fixed)
        prompt = self.prompt()
        self.assertIn("api.py:2 - flag needs fixed mode - still fails (exit 7)", prompt)
        self.assertIn("api.py:2 - flag is wrong - disputed by the fixer", prompt)
        self.assertNotIn("flag needs fixed mode - disputed", prompt)
        [conceded] = self.lp.state["disputes"]
        self.assertTrue(conceded.startswith("Conceded: api.py:2 - flag is wrong"), conceded)

    def test_the_other_proof_passes_where_the_fix_moved_the_line(self):
        self.disputed(gate.finding("api.py:2", "flag needs fixed mode", self.mode_fixed))
        self.write('# settings\nmode = "fixed"\nflag = "branch"\nextra = 1\n', "Fix the mode")
        self.assertEqual(self.review(CONCEDE), "PASS")
        self.assertIn("api.py:3 - flag needs fixed mode - fixed", self.prompt())
        self.assertEqual(self.lp.state["round_summaries"][-1]["replay_passed"], 1)

    def test_a_single_disputed_proof_is_left_to_the_reviewer(self):
        self.disputed()
        self.assertEqual(self.review(CONCEDE), "PASS")
        self.assertIn("api.py:2 - flag is wrong - disputed by the fixer", self.prompt())
        self.assertFalse((self.lp.round_dir / "replay-1.log").exists())


if __name__ == "__main__":
    unittest.main()
