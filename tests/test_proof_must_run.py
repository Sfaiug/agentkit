"""A proof that could not start establishes no defect on either commit."""

import shlex
import shutil
import sys
import unittest
from unittest.mock import patch

import test_proof_weighed as proof
from fixtures.akbin import SYSTEM
from agentkit import config, gate, gitcall, hand_in, run


class ProofMustRun(unittest.TestCase):
    setUp = proof.ProofWeighed.setUp
    commit = proof.ProofWeighed.commit
    review = proof.ProofWeighed.review
    rounds = proof.ProofWeighed.rounds
    assert_restored = proof.ProofWeighed.assert_restored

    def test_missing_command_is_a_note_even_on_a_changed_line(self):
        self.assertEqual(self.review(proof.finding("api.py:1", "cannot start", "./absent")), "PASS")
        self.assertEqual(self.lp.state["followups"], [])
        self.assertIn("[exit 127]", self.lp.state["notes"][0])

    def test_unexecutable_file_is_a_note(self):
        self.assertEqual(self.review(proof.finding("api.py:1", "cannot execute", "./keep.txt")), "PASS")
        self.assertEqual(self.lp.state["followups"], [])
        self.assertIn("[exit 126]", self.lp.state["notes"][0])

    def test_launch_exit_codes_are_notes_even_without_diagnostics(self):
        self.assertEqual(self.review(*(proof.finding("api.py:1", "reserved exit", f"exit {code}")
                                       for code in (126, 127))), "PASS")
        self.assertEqual(self.lp.state["followups"], [])
        self.assertEqual(len(self.lp.state["notes"]), 2)

    def test_a_missing_script_blocks_when_the_interpreter_exits_two(self):
        self.assertEqual(self.review(proof.finding(
            "api.py:1", "missing script", "python3 absent.py")), "FAIL")
        self.assertEqual(self.lp.state["followups"], [])
        self.assertEqual(self.lp.state["notes"], [])
        self.assertIn("[exit 2]", self.lp.findings)
        self.assertIn("can't open file", self.lp.findings)

    def test_missing_file_diagnostics_still_fail_on_commit_base_and_followups(self):
        diagnostics = (
            ("sh", 2, "sh: 0: cannot open probe.sh: No such file"),
            ("perl", 2, 'Can\'t open perl script "probe.pl": No such file or directory'),
            ("head", 1, "head: cannot open 'absent' for reading: No such file or directory"))
        for name, code, diagnostic in diagnostics:
            with self.subTest(program=name):
                # Keep diagnostic text independent of installed interpreters and locale.
                program = self.root / name
                program.write_text(f"#!{sys.executable}\nimport sys\n"
                                   f"print({diagnostic!r}, file=sys.stderr)\nsys.exit({code})\n")
                program.chmod(0o755)
                command = shlex.quote(str(program)) + " probe"
                self.assertEqual(self.review(
                    proof.finding("api.py:1", "missing changed-line proof", command),
                    proof.finding("legacy.py:1", "missing base proof", command),
                    proof.finding("api.py:2", "missing follow-up proof", command,
                                  kind="follow-up", before=self.base)), "FAIL")
                # the same loop reviewed again: the earlier programs' findings are ak's replays
                rows = [row for row in self.lp.state["review_records"] if not row.get("replayed")]
                self.assertEqual([row["kind"] for row in rows], ["finding", "follow-up", "follow-up", "done"])
                # the follow-ups are kept whatever the verdict; a later program's are those same
                # defects, kept as it proved them
                self.assertEqual(self.lp.state["followups"],
                                 [hand_in.item_text(row) for row in rows if row["kind"] == "follow-up"])
                self.assertEqual(self.lp.state["notes"], [])
                self.assertEqual(rows[0]["evidence"]["returncode"], code)
                self.assertEqual(rows[1]["evidence"]["base"]["returncode"], code)
                for row in rows[:-1]:
                    self.assertIn(diagnostic, hand_in.item_text(row))

    def test_a_missing_sourced_script_blocks_when_bash_exits_one(self):
        self.assertEqual(self.review(proof.finding("api.py:1", "missing source", "source absent.sh")), "FAIL")
        self.assertEqual(self.lp.state["followups"], [])
        self.assertEqual(self.lp.state["notes"], [])
        self.assertIn("[exit 1]", self.lp.findings)

    def test_a_missing_or_unexecutable_shell_is_a_note_and_restores_the_checkout(self):
        bindir = self.root / "proof-bin"
        bindir.mkdir()
        for name in ("git", "bwrap"):
            # not ak's own shim of either, first on a worker's PATH, which needs a shell itself
            (bindir / name).symlink_to(shutil.which(name, path=":".join(SYSTEM)))
        # Only replay lacks a shell; the reviewer still submits its real proof.
        env = {**gate.suite_env(), "PATH": str(bindir)}
        for code in (127, 126):
            with self.subTest(code=code):
                if code == 126:
                    (bindir / "bash").write_text("unexecutable shell\n")
                    (bindir / "bash").chmod(0o644)
                with patch.object(gate, "suite_env", return_value=env):
                    verdict = self.review(proof.finding("api.py:1", "no shell", self.fails))
                self.assertEqual(verdict, "PASS", self.lp.findings)
                self.assertEqual(self.lp.state["followups"], [])
                evidence = self.lp.state["review_records"][0]["evidence"]
                for result in (evidence, evidence["base"]):
                    self.assertEqual((result["returncode"], result["killed"]), (code, False))
                    self.assertIn("bash", result["output"])
                    self.assertNotIn("Traceback", result["output"])
                self.assertIn(f"[exit {code}]", self.lp.state["notes"][0])

    def test_a_proof_failing_otherwise_on_the_commit_is_a_note(self):
        # the reviewer's own file, one git ignores, fails with exit 1 where it ran; it never lands, so
        # on the reviewed commit python3 exits 2 for want of it, which shows no defect of the change,
        # though base, where the file is never reached, passes
        command = "if grep -q branch api.py; then python3 reviewer-only; fi"
        self.assertEqual(self.review(
            proof.finding("api.py:1", "reviewer script", command),
            ["follow-up", "api.py:2", "reviewer follow-up", "breaks callers", "--run", command],
            edits={"reviewer-only": "raise AssertionError('fixture defect')\n"}), "PASS")
        self.assertEqual(self.lp.state["followups"], [])
        self.assertEqual(len(self.lp.state["notes"]), 2)
        for note in self.lp.state["notes"]:
            self.assertIn("[exit 2]", note)

    def test_a_test_only_the_reviewers_checkout_held_shows_no_defect_though_its_exit_is_the_same(self):
        probe = "import unittest\nclass Total(unittest.TestCase):\n def test_both(self): self.assertEqual(35, 70)\n"
        run_it = "python3 -m unittest probe"
        alone = f"printf %s {shlex.quote(probe)} > probe.py; {run_it}; code=$?; rm probe.py; exit $code"
        with gitcall.reviewer_checkout(self.wt, self.directory / "kept/reviewer", self.logs.append) as copy, \
                patch.dict("os.environ", {hand_in.ENV: hand_in.start(self.directory, copy)}):
            (copy / "probe.py").write_text(probe)
            with self.assertRaisesRegex(config.Error, "^probe.py changed in this copy since the review began"):
                hand_in.main(proof.finding("api.py:1", "wrong total", run_it))
            (copy / "probe.py").unlink()
            for site in ("api.py:1", "api.py:2"):       # as told, as often as it takes
                hand_in.main(proof.finding(site, "wrong total", alone))
        self.assertEqual(self.review(proof.finding("api.py:1", "wrong total", alone)), "FAIL")
        self.assertIn("35 != 70", self.lp.findings)

    def test_only_a_reviewers_command_is_refused_and_names_are_escaped(self):
        with gitcall.reviewer_checkout(self.wt, self.directory / "kept/reviewer", self.logs.append) as copy:
            for name in ("a\nb", "b\x1b", "c", "d"):
                (copy / name).touch()
            with self.assertRaises(config.Error) as refused:
                hand_in.checked(proof.finding("api.py:1", "wrong total", "touch ran", kind="follow-up"), copy)
            self.assertTrue(str(refused.exception).startswith(r"'a\nb', 'b\x1b', c changed in this copy"))
            self.assertFalse((copy / "ran").exists())
            note = hand_in.checked(proof.finding("api.py:1", "wrong total", quote='mode = "branch"'), copy)
            hand_in.checked(["dispute", "api.py:1", "right total", "--run", "true"], copy, "fixer", [note])

    def test_a_proof_that_cannot_start_on_base_does_not_prove_an_old_defect(self):
        for command, code in (("./keep.txt", 126), ("./absent", 127)):
            with self.subTest(code=code):
                command = "if grep -q branch api.py; then exit 7; fi; " + command
                self.assertEqual(self.review(proof.finding("legacy.py:1", "no base proof", command)), "PASS")
                self.assertEqual(self.lp.state["followups"], [])
                self.assertIn(f"[exit {code}]", self.lp.state["notes"][0])

    def test_a_running_proof_of_a_missing_application_file_still_blocks(self):
        command = "python3 -c " + shlex.quote("from pathlib import Path; Path('absent').read_text()")
        self.assertEqual(self.review(proof.finding("api.py:1", "missing application file", command)), "FAIL")
        self.assertEqual(self.lp.state["round_summaries"][0]["finding_count"], 1)
        self.assertIn("FileNotFoundError", self.lp.findings)

    def test_completed_unittest_failures_can_report_child_launch_errors_on_commit_and_base(self):
        (self.wt / "tests/test_app.py").write_text(
            # a clock that stands still: a time only base's run prints would be another failure
            "import subprocess, time, unittest\ntime.perf_counter = lambda: 0\n"
            "class App(unittest.TestCase):\n"
            "    def test_checks_pass(self):\n"
            "        for command in (['bash', '-c', './check.sh'],\n"
            "                        ['bash', '-c', './keep.txt'], ['python3', 'absent.py']):\n"
            "            with self.subTest(command=command):\n"
            "                p = subprocess.run(command, capture_output=True, text=True)\n"
            "                self.assertEqual(p.returncode, 0, '\\n' + p.stderr)\n"
            "unittest.main()\n")
        self.commit("Check that application commands succeed")
        self.head = run.git(self.wt, "rev-parse", "HEAD")
        self.lp.validation = run.commit_identity(self.wt)
        command = "python3 tests/test_app.py"
        self.assertEqual(self.review(
            proof.finding("api.py:1", "failing application check", command),
            proof.finding("api.py:2", "old application failure", command),
            # its own site: the same proof at the same site is handed in once (`hand_in.checked`)
            proof.finding("api.py:3", "submitted old failure", command,
                          kind="follow-up", before=self.base)), "FAIL")
        rows = self.lp.state["review_records"]
        self.assertEqual([row["kind"] for row in rows], ["finding", "follow-up", "follow-up", "done"])
        self.assertEqual(self.lp.state["notes"], [])
        for row in rows[:-1]:
            evidence = row["evidence"]
            self.assertIn("Ran 1 test", evidence["output"])
            self.assertIn("No such file or directory", evidence["output"])
            self.assertIn("Permission denied", evidence["output"])
            self.assertEqual(evidence["returncode"], 1)
            self.assertTrue(hand_in.proof_failed(evidence))

    def test_a_completed_proof_can_quote_a_launch_error_and_exit_with_its_own_failure(self):
        command = "echo 'bash: line 1: ./check.sh: No such file or directory'; exit 7"
        self.assertEqual(self.review(proof.finding("api.py:1", "application failure", command)), "FAIL")
        self.assertEqual(self.lp.state["notes"], [])


if __name__ == "__main__":
    unittest.main()
