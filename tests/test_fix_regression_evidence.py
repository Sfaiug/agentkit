"""A fix's regression shown to fail on base is believed for that base, script and tests alone.

Offline: the real gate (`verify_work`, `settled_gate`) on the fixture of `test_fix_run_regression`.
"""

import unittest
from unittest.mock import patch

import test_fix_run_regression as fixture
from agentkit import deliver, handback, prompts, record, roundloop, run, turns

FIXED = "def first(items):\n    return items[0] if items else None\n"


class RegressionEvidence(unittest.TestCase):
    loop, commit = fixture.RegressionFailsBefore.loop, fixture.RegressionFailsBefore.commit

    def setUp(self):
        fixture.RegressionFailsBefore.setUp(self)

    def fix(self):
        """A committed fix, its gate passed: its regression runs a file beside it and a test."""
        (self.wt / "tests/check.py").write_text("from broken import first\nassert first([]) is None\n")
        (self.wt / "broken.py").write_text(FIXED)
        self.beside = self.script.with_name("beside.sh")
        self.beside.write_text("PYTHONPATH=. python3 tests/check.py\n")
        self.script.write_text(f'. "{self.beside}"\n')
        self.commit("Handle empty input")
        ok, text = self.gate()
        self.assertTrue(ok, text)

    def gate(self):
        """The next round's gate of the run as its record stands, left as before its review."""
        lp = self.loop(state=record.read_state(self.directory))
        answer = run.verify_work(lp)
        lp.step("reviewer")
        return answer

    def assert_shown_again(self):
        self.assertIsNone(roundloop.settled_gate(self.loop(state=record.read_state(self.directory))))
        ok, text = self.gate()
        self.assertFalse(ok, "an old failure stood for what base passes")
        self.assertIn(f"passes on base {record.read_state(self.directory)['base_sha']}", text)

    def test_the_same_base_script_and_tests_are_shown_once(self):
        self.fix()
        (self.wt / "broken.py").write_text(FIXED + "\n\ndef last(items):\n    return items[-1]\n")
        self.commit("Only code")
        with patch.object(prompts, "proof_on") as proof_on:
            ok, text = self.gate()
        self.assertTrue(ok, text)
        proof_on.assert_not_called()
        self.assertEqual(roundloop.settled_gate(self.loop(state=record.read_state(self.directory))),
                         (True, text))

    def test_a_changed_test_is_shown_again(self):
        self.fix()
        (self.wt / "tests/check.py").write_text("print('no longer looks')\n")
        self.commit("Weaken the test")
        self.assert_shown_again()

    def test_landing_never_takes_base_passing_for_a_red_target(self):
        self.fix()
        reviewed = run.git(self.wt, "rev-parse", "HEAD")
        (self.wt / "tests/check.py").write_text("print('no longer looks')\n")
        self.commit("A landing fixer weakens the test")
        ok, text = self.gate()
        self.assertFalse(ok)
        lp = self.loop(state=record.read_state(self.directory))
        lp.state["review"] = {"verdict": "PASS", "done_when": True, "head_sha": reviewed}
        with patch.object(handback, "start_followups") as repair:
            self.assertEqual(roundloop.target_fails(lp, "main", text), "")
        repair.assert_not_called()

    def test_a_changed_script_is_shown_again(self):
        self.fix()
        self.script.write_text("true\n")
        self.assert_shown_again()

    def test_a_changed_file_beside_the_script_is_shown_again(self):
        self.fix()
        self.beside.write_text("true\n")
        self.assert_shown_again()

    def test_a_saved_pass_stands_only_for_the_script_its_review_saw(self):
        self.fix()
        lp = self.loop(state=record.read_state(self.directory))
        ok, text = run.verify_work(lp)
        passing = fixture.submitting((0, "VERDICT: PASS", None, False))
        with patch.object(turns, "call_retrying", side_effect=passing):
            self.assertEqual(run.review(lp, "Summary", ok, text), "PASS")
        deliver.require_review_pass(lp)
        self.beside.write_text("PYTHONPATH=. python3 tests/check.py; exit $?\n")
        self.assertTrue(run.verify_work(lp)[0])       # landing's own gate takes the new script
        with self.assertRaises(turns.Exhausted):
            deliver.require_review_pass(lp)
        del lp.state["review"]["script_sha256"]       # as an older ak saved it
        deliver.require_review_pass(lp)

    def test_a_changed_base_is_shown_again(self):
        self.fix()
        state = record.read_state(self.directory)
        run.git(self.wt, "checkout", "-q", "main")
        (self.wt / "broken.py").write_text(FIXED)
        self.commit("The target's own fix")
        state["base_sha"] = run.git(self.wt, "rev-parse", "HEAD")
        run.git(self.wt, "checkout", "-q", "ak/fix-api")
        run.git(self.wt, "rebase", "-q", "main")
        record.save_state(self.directory, state)
        self.assert_shown_again()

    def test_a_script_that_did_not_end_by_itself_on_base_shows_nothing(self):
        (self.wt / "keep.txt").write_text("fixed\n")
        self.commit("The fix")
        for ends in ("exec timeout 1 sleep 9", "exec acme-none", "exec ./keep.txt", "kill -TERM $$"):
            with self.subTest(ends):
                self.script.write_text(f"grep -qx base keep.txt || exit 0\n{ends}\n")
                ok, text = self.gate()
                self.assertFalse(ok, "base never said")
                self.assertIn("did not finish on base", text)
                self.assertFalse(record.read_state(self.directory).get("regression_checked"))

    def test_a_script_that_is_gone_passes_no_gate(self):
        self.fix()
        self.script.unlink()
        for place in ("missing", "a folder"):
            with self.subTest(place):
                if place == "a folder":
                    self.script.mkdir()
                self.assertIsNone(
                    roundloop.settled_gate(self.loop(state=record.read_state(self.directory))))
                self.assertFalse(self.gate()[0])


if __name__ == "__main__":
    unittest.main()
