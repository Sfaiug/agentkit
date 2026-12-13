"""A round counts blocking proofs without merging the findings the fixer receives."""

import unittest
from unittest.mock import patch

import test_blocking_gate as gate
from agentkit import record, roundloop, worker


class ProofCounts(unittest.TestCase):
    setUp = gate.BlockingGate.setUp
    commit = gate.BlockingGate.commit
    review = gate.BlockingGate.review
    write = gate.BlockingGate.write
    dispute = gate.BlockingGate.dispute
    disputed = gate.BlockingGate.disputed

    def test_shared_proofs_leave_each_site_and_only_a_passing_replay_counts(self):
        self.assertEqual(self.review(
            gate.finding("api.py:1", "wrong mode", self.mode_fixed),
            gate.finding("api.py:2", "flag depends on mode", self.mode_fixed),
            gate.finding("api.py:2", "wrong flag", self.flag_fixed),
            gate.finding("api.py:3", "old defect", self.never)), "FAIL")
        state = record.read_state(self.directory)
        first, = state["round_summaries"]
        self.assertEqual(first["files"], {"api.py": 3})
        self.assertEqual([(row["line"], row["evidence"]["run"], row["evidence"]["returncode"])
                          for row in state["review_records"] if row["kind"] == "finding"],
                         [(1, self.mode_fixed, 7), (2, self.mode_fixed, 7), (2, self.flag_fixed, 7)])

        self.write('mode = "branch"\nflag = "fixed"\nextra = 1\n', "Fix the flag")
        self.assertEqual(self.review(), "FAIL")
        # Neither a failed launch nor a killed process reporting zero proves the mode fixed.
        with patch.object(worker, "boxed", side_effect=[(127, "", False), (0, "", True)]):
            self.assertEqual(self.review(), "PASS")
        rounds = record.read_state(self.directory)["round_summaries"]
        self.assertEqual([(r["finding_count"], r["proof_count"], r["replay_passed"]) for r in rounds],
                         [(3, 2, 0), (2, 1, 1), (0, 0, 0)])
        self.assertEqual(self.review(record=False), "PASS")
        self.assertEqual(record.read_state(self.directory)["round_summaries"], rounds)

    def test_a_concession_is_not_a_passing_replay(self):
        self.disputed()
        self.assertEqual(self.review(["concede", "api.py:2", "The fix is correct."]), "PASS")
        self.assertEqual(record.read_state(self.directory)["round_summaries"][-1]["replay_passed"], 0)


class ProofIdentity(unittest.TestCase):
    def test_only_exact_commands_with_the_same_proven_failure_count_together(self):
        pairs = [("check", 7), ("check", 7), ("check", 8), ("check ", 7)]
        findings = [{"evidence": {"run": cmd, "returncode": code}} for cmd, code in pairs]
        self.assertEqual(roundloop.proof_count(findings), 3)
        for evidence in ({"quote": "missing"}, {"run": "", "returncode": 7},
                         {"run": "check"}, {"run": "check", "returncode": 0}):
            self.assertEqual(roundloop.proof_count([{"evidence": evidence}] * 2), 2, evidence)


if __name__ == "__main__":
    unittest.main()
