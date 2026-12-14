"""A task can spend its remaining review rounds at the threshold while fixes make progress."""

import unittest

import test_blocking_gate as gate
import test_key_one_finding_left_gets_extra_rounds as extra
from test_key_many_findings_end_a_run_for_rescoping import FIX, WORK, review
from agentkit import record, transitions


class FixLoop(unittest.TestCase):
    def run_fixes(self, first, threshold=1, rounds=3):
        # All earlier proofs pass, but the fix introduces one new blocker.
        partial = {**FIX, "write": {**FIX["write"], "other.txt": "wrong\n"}}
        one = {"final": "Found one.", "hand_in": [extra.finding("other.txt"), ["done"]]}
        last = {**FIX, "write": {"other.txt": "ready\n"}, "commit": "fix other.txt"}
        extra.run(self, [WORK, partial, last], [review(first), one, "pass"],
                  {"rescope_findings": threshold, "review_rounds": rounds}, "--no-merge")
        rows = self.state["round_summaries"]
        self.assertEqual([(r["verdict"], r["proof_count"], r["replay_passed"]) for r in rows[:2]],
                         [("FAIL", first, 0), ("FAIL", 1, 1)], self.done.out + self.done.err)
        self.assertIsNone(rows[0]["rescope"])
        return rows

    def test_fewer_proofs_and_a_passing_replay_earn_the_last_fix(self):
        rows = self.run_fixes(2)
        self.assertEqual([r["rescope"] for r in rows], [None, None, None])
        self.assertEqual((self.done.code, self.state["rounds"], rows[-1]["verdict"]), (0, 3, "PASS"))

    def test_a_passing_replay_alone_stops_unless_the_threshold_is_off(self):
        rows = self.run_fixes(1)
        self.assertEqual((self.done.code, self.state["rounds"], len(rows)), (1, 2, 2))
        self.assertEqual(rows[-1]["rescope"], self.state["error"])
        rows = self.run_fixes(1, threshold=0)
        self.assertEqual((self.done.code, rows[-1]["verdict"]), (0, "PASS"))

    def test_progress_at_the_threshold_cannot_open_an_extra_round(self):
        rows = self.run_fixes(2, rounds=2)
        self.assertEqual((self.done.code, len(rows)), (1, 2))
        self.assertTrue(rows[-1]["rescope"])


class RecordedReviews(unittest.TestCase):
    commit = gate.BlockingGate.commit
    review = gate.BlockingGate.review
    write = gate.BlockingGate.write

    def setUp(self):
        gate.BlockingGate.setUp(self)
        self.lp.state["policy"] = {"rescope_findings": 1}
        self.mode = gate.finding("api.py:1", "wrong mode", self.mode_fixed)
        self.flag = gate.finding("api.py:2", "wrong flag", self.flag_fixed)

    def test_round_two_cannot_take_the_first_fix_when_round_one_left_no_summary(self):
        self.assertEqual(self.review(self.flag, record=False), "FAIL")
        self.assertEqual(self.review(), "FAIL")
        only, = record.read_state(self.directory)["round_summaries"]
        self.assertEqual((only["round"], only["proof_count"], only["replay_passed"]), (2, 1, 0))
        self.assertTrue(only["rescope"])
        self.assertFalse(transitions.round_allowed(self.lp))

    def test_round_three_cannot_measure_progress_against_round_one(self):
        self.lp.state["policy"]["review_rounds"] = 4
        self.lp.rounds = self.lp.state["rounds"] = 4
        self.assertEqual(self.review(self.mode, self.flag), "FAIL")
        self.assertEqual(self.review(self.mode, record=False), "FAIL")
        self.write('mode = "fixed"\nflag = "new"\nextra = 1\n', "Fix the mode and change the flag")
        self.assertEqual(self.review(self.flag), "FAIL")
        rows = record.read_state(self.directory)["round_summaries"]
        self.assertEqual([(r["round"], r["proof_count"], r["replay_passed"]) for r in rows],
                         [(1, 2, 0), (3, 1, 1)])
        self.assertTrue(rows[-1]["rescope"])
        self.assertFalse(transitions.round_allowed(self.lp))

    def test_a_missing_previous_measurement_cannot_prove_a_decrease(self):
        self.assertEqual(self.review(self.mode, self.flag), "FAIL")
        del self.lp.state["round_summaries"][0]["proof_count"]
        self.write('mode = "fixed"\nflag = "branch"\nextra = 1\n', "Fix the mode")
        self.assertEqual(self.review(), "FAIL")
        last = record.read_state(self.directory)["round_summaries"][-1]
        self.assertEqual((last["proof_count"], last["replay_passed"]), (1, 1))
        self.assertTrue(last["rescope"])

    def test_fewer_proofs_without_a_passing_replay_stop(self):
        shared = gate.finding("api.py:1", "mode depends on flag", self.flag_fixed)
        self.assertEqual(self.review(self.mode, self.flag, shared), "FAIL")
        # Removing the mode changes its proof's exit code from 7 to 1.
        self.write('flag = "branch"\nextra = 1\n', "Remove the mode")
        self.assertEqual(self.review(), "FAIL")
        last = record.read_state(self.directory)["round_summaries"][-1]
        self.assertEqual((last["proof_count"], last["replay_passed"]), (1, 0))
        self.assertIn("2 blocking findings with 1 distinct proof", last["rescope"])

    def test_only_a_recorded_pass_switches_from_proofs_to_findings(self):
        self.lp.state["policy"] = {"review_rounds": 5, "rescope_findings": 2}
        self.lp.rounds = self.lp.state["rounds"] = 5
        shared = gate.finding("api.py:2", "flag depends on mode", self.mode_fixed)
        self.assertEqual(self.review(self.mode, shared), "FAIL")
        self.assertEqual(self.review(record=False), "PASS")
        self.lp.rnd -= 1     # the landing review spent no round
        self.assertEqual(self.review(self.mode, shared), "FAIL")
        self.assertTrue(transitions.round_allowed(self.lp))
        self.write('mode = "fixed"\nflag = "branch"\nextra = 1\n', "Fix the mode")
        self.assertEqual(self.review(), "PASS")
        self.assertEqual(self.review(ok=False), "FAIL")
        self.write('mode = "branch"\nflag = "branch"\nextra = 1\n', "Undo the fix")
        self.assertEqual(self.review(self.mode, shared), "FAIL")
        rows = record.read_state(self.directory)["round_summaries"]
        self.assertEqual([(r["verdict"], r["finding_count"], r["proof_count"], bool(r["rescope"]))
                          for r in rows], [("FAIL", 2, 1, False), ("FAIL", 2, 1, False),
                                          ("PASS", 0, 0, False), ("FAIL", 0, 0, False),
                                          ("FAIL", 2, 1, True)])


if __name__ == "__main__":
    unittest.main()
