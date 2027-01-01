"""A fix's regression shown to fail on base is believed for that base, script and tests alone.

Offline: the real gate (`verify_work`, `settled_gate`) on the fixture of `test_fix_run_regression`.
"""

import os
import unittest
from unittest.mock import patch

import test_fix_run_regression as fixture
from agentkit import handback, prompts, record, roundloop, run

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

    def test_a_restored_script_is_read_with_its_own_failure(self):
        self.fix()
        kept, shown = record.read_state(self.directory), self.script.read_text()
        self.script.write_text("grep -q 'if items' broken.py || { echo 'missing guard'; exit 1; }\n")
        ok, text = self.gate()
        self.assertTrue(ok, text)
        self.assertRegex(text, r"(?s)\nregression\.sh on base, .*  missing guard\n.*  \[exit 1\]$")
        record.save_state(self.directory, kept)     # as stopped before that proof was saved
        self.script.write_text(shown)
        ok, text = self.gate()
        self.assertTrue(ok, text)
        self.assertRegex(text, r"(?s)\nregression\.sh on base, .*  IndexError: .*  \[exit 1\]$")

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

    def test_a_script_whose_test_is_not_on_base_shows_nothing(self):
        (self.wt / "qa").mkdir()
        (self.wt / "qa/verify.py").write_text("print('ran')\n")
        self.commit("A check outside the test folders")
        self.script.write_text("python3 qa/verify.py\n")
        ok, text = self.gate()
        self.assertFalse(ok, "no test ran on base")
        self.assertIn("ends with exit 2 on base", text)
        self.assertFalse(record.read_state(self.directory).get("regression_checked"))
        # the records of older aks, which did not keep how it ended, on a run resumed by this one
        reads = roundloop.regression_reads(self.loop(state=record.read_state(self.directory)))
        for older in (True, {key: value for key, value in reads.items() if key != "ended"}):
            with self.subTest(older):
                lp = self.loop(state=record.read_state(self.directory))
                lp.state["regression_checked"] = older
                lp.step("reviewer")
                self.assertIsNone(roundloop.settled_gate(lp))
                ok, text = self.gate()
                self.assertFalse(ok, "an older ak's record stood for a test that never ran")
                self.assertIn("ends with exit 2 on base", text)

    def test_a_new_test_the_script_names_runs_on_base_wherever_it_lies(self):
        (self.wt / "broken.py").write_text(f"# Always verify input before indexing\n{FIXED}")
        (self.wt / "qa").mkdir()
        case = ("import broken, unittest\nclass Verify(unittest.TestCase):\n"
                "    def test_it(self):\n        broken.first({})\n")
        for runs, says in (
                ("-m unittest qa.verify", case), ("-m unittest qa/verify.py", case),
                ("-m unittest discover -s qa -p verify.py", case),
                ("qa/verify.py", "from broken import first\nassert not first({})\n"),
                ("qa/verify.py", "import broken\ndef test_it():\n    broken.first({})\ntest_it()\n"),
                ("-m unittest qa.verify qa.wrapper", "from tests.common import *\n" + case.replace(
                    "import broken, unittest", "import broken").replace("unittest.TestCase", "Base"))):
            self.script.write_text(f"PYTHONPATH=. python3 {runs}\n")
            laid = "(qa/verify.py laid over base)"
            if "wrapper" in runs:       # with a second new test and a changed one, both naming it
                laid = "(qa/verify.py, qa/wrapper.py, tests/common.py laid over base)"
                (self.wt / "qa/wrapper.py").write_text("import unittest\nfrom qa.verify import *\n")
                (self.wt / "tests/common.py").write_text("import unittest\nclass Base(unittest.TestCase):\n"
                    "    pass\ndef load():\n    from qa.verify import Verify\n")
            for items, shown in ([0], False), ([], True):
                with self.subTest(runs, says=says, items=items):
                    (self.wt / "qa/verify.py").write_text(says.format(items))
                    self.commit("Handle empty input")
                    ok, text = self.gate()
                    self.assertEqual(ok, shown, text)
                    self.assertEqual(laid in text, not shown)

    def test_a_fix_in_a_new_file_is_not_laid_over_base(self):
        guard = "import sys\nassert sys.version_info >= (3, 10)\n"
        for name, says, code in (("first_of", "# tested by hand\n" + guard, "from first_of import first\n"),
                                 ("reindex", guard, FIXED)):
            (self.wt / f"{name}.py").write_text(says + FIXED)
            (self.wt / "broken.py").write_text(code)
            self.script.write_text(f"python3 -c 'from {name} import first; first([])'\n")
            self.commit("Handle empty input")
            self.assertTrue(self.gate()[0], name)

    def test_a_new_file_that_is_no_test_keeps_the_changed_tests_on_base(self):
        (self.wt / "check.py").write_text("# A command, tested by hand\nassert True\n")
        (self.wt / "tests/check.py").write_text("import broken\nbroken.first([1])\n")
        (self.wt / "tests" / os.fsdecode(b"caf\xe9.py")).write_text("")
        self.script.write_text("PYTHONPATH=. python3 -c 'import tests.check as c; c.broken'\n")
        self.commit("Add a command")
        ok, text = self.gate()
        self.assertFalse(ok, text)
        self.assertIn(r"(tests/caf\xe9.py, tests/check.py laid over base)", text)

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
