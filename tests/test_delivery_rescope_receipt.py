"""A recorded review keeps its rescoping decision with its round, a decision to go on too.

Read back off the record, that decision is what spends or refuses the run's next round and
what refuses its resume once it ended, whatever its `rescope_findings` says by then.  An earlier
review's stop never stands for a later review's decision, and a round an older ak recorded,
keeping none, is decided on its blocking findings as ever, whatever proofs it counted.  The real
recorded review (`roundloop.review`) of tests/test_blocking_gate.py, on each side of a kept
`rescope_findings` of two.
"""

import unittest

import test_blocking_gate as gate
from agentkit import record, transitions

STOP = "The review left 2 blocking findings, at or past rescope_findings = 2: rescope the task."


class RescopeReceipt(unittest.TestCase):
    commit = gate.BlockingGate.commit
    review = gate.BlockingGate.review
    write = gate.BlockingGate.write

    def setUp(self):
        gate.BlockingGate.setUp(self)
        self.lp.state["policy"] = {"rescope_findings": 2}      # the number its record keeps

    def mode(self, site="api.py:1", what="mode is wrong"):
        return gate.finding(site, what, self.mode_fixed)

    def flag(self):
        return gate.finding("api.py:2", "flag is wrong", self.flag_fixed)

    def read(self, number=2):
        """The record read back, its `rescope_findings` changed since to `number`."""
        state = record.read_state(self.directory)
        self.lp.state = {**state, "policy": {"rescope_findings": number}}
        return self.lp.state

    def decisions(self):
        return [(row["finding_count"], row["rescope"])
                for row in record.read_state(self.directory)["round_summaries"]]

    def test_a_review_below_the_number_keeps_going_on_under_a_lower_one(self):
        self.assertEqual(self.review(self.mode()), "FAIL")
        self.assertEqual(self.decisions(), [(1, None)])
        state = self.read(1)
        self.assertTrue(transitions.round_allowed(self.lp))
        self.assertEqual((self.lp.rounds, state["rounds"]), (3, 3))
        self.assertIsNone(transitions.rescoped({**state, "state": "fail"}))

    def test_a_review_at_the_number_keeps_its_stop_under_a_higher_one_or_none(self):
        self.assertEqual(self.review(self.mode(), self.flag()), "FAIL")
        self.assertEqual(self.review(), "FAIL")           # neither proof passes
        self.assertEqual(self.decisions(), [(2, None), (2, STOP)])
        self.assertEqual((self.lp.rounds, record.read_state(self.directory)["rounds"]), (2, 2))
        for number in (3, 0):
            with self.subTest(rescope_findings=number):
                state = self.read(number)
                self.assertFalse(transitions.round_allowed(self.lp))
                self.assertEqual(state["error"], STOP)
                self.assertEqual(transitions.rescoped({**state, "state": "fail"}), STOP)

    def test_an_earlier_stop_never_stands_for_a_later_decision(self):
        # an older ak carried the run past its stop: its next review's decision is the run's
        self.lp.rounds = self.lp.state["rounds"] = 1
        self.assertEqual(self.review(self.mode(), self.flag()), "FAIL")
        self.write('mode = "fixed"\nflag = "branch"\nextra = 1\n', "Fix the mode")
        self.assertEqual(self.review(), "FAIL")            # the flag's replay still fails
        self.assertEqual(self.decisions(), [(2, STOP), (1, None)])
        state = self.read()
        self.assertIsNone(transitions.rescoped({**state, "state": "fail"}))
        self.assertEqual(transitions.rescope(state, state["round_summaries"][0]), STOP)

    def test_a_round_an_older_ak_recorded_is_decided_on_its_findings(self):
        # two findings sharing one proof, recorded as an older ak did: no decision kept
        self.assertEqual(self.review(self.mode(), self.mode("api.py:2", "flag depends on mode")), "FAIL")
        state = self.read()
        row = state["round_summaries"][0]
        del row["rescope"]
        self.assertEqual((row["finding_count"], row["proof_count"], row["replay_passed"]), (2, 1, 0))
        self.assertEqual(transitions.rescoped({**state, "state": "fail"}), STOP)
        state["policy"] = {"rescope_findings": 3}
        self.assertIsNone(transitions.rescoped({**state, "state": "fail"}))


if __name__ == "__main__":
    unittest.main()
