"""The control stops at the first proof, at latest the last failure on a normal base run."""

from contextlib import nullcontext
from itertools import product
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent))
sys.path.insert(0, str(TESTS))

import test_regression_fails_before as regression
from agentkit import gate, gitcall, hand_in, prompts, record, roundloop, run
from fixtures.akbin import rerun_on_tmpfs


def expected_full_control(cmds, base, on_base, on_head):
    """The original full-control verdict and reason for `fails_on_base`."""
    if all(code == 0 for code in on_base):
        return (f"every check passes on base {base[:12]} with the branch's tests laid over: none "
                "shows the change, or its test lives where ak does not look for one")
    if any(after == 0 and before is not None and hand_in.proof_failed({"returncode": before})
           for before, after in zip(on_base, on_head)):
        return ""
    if any(after != 0 for after in on_head):
        return ("a check fails in a checkout made from git alone even with the branch's changes: "
                "it needs what git does not hold, such as an installed dependency")
    unfinished = [command for command, code in zip(cmds, on_base) if code != 0]
    return f"`{unfinished[0]}` did not finish on base {base[:12]}"


class ControlPrefix(unittest.TestCase):
    setUp = regression.RegressionFailsBefore.setUp
    commit = regression.RegressionFailsBefore.commit
    loop = regression.RegressionFailsBefore.loop
    checked = regression.RegressionFailsBefore.checked
    fixed = regression.RegressionFailsBefore.fixed
    assert_restored = regression.RegressionFailsBefore.assert_restored

    def run_spied(self, cmds):
        """Run the full round gate, review and base proof, recording each `run_done_when` call."""
        self.logs.clear()
        lp = self.loop(cmds)
        lp.state["base_proof"] = "owed"
        calls, real = [], gate.run_done_when

        def wrapped(selected, cwd, log_path, *args, marks=None, **kwargs):
            result = real(selected, cwd, log_path, *args, marks=marks, **kwargs)
            calls.append((Path(log_path).name, list(selected), None if marks is None else list(marks)))
            return result

        with patch.object(gate, "run_done_when", side_effect=wrapped):
            ok, text = self.checked(lp)
        self.assertTrue(ok, text)
        return lp, calls, record.read_state(self.directory), (self.directory / "head.log").read_text()

    def test_first_failure_skips_trailing_passing_checks_in_control_only(self):
        self.fixed()
        head = run.git(self.wt, "rev-parse", "HEAD")
        cmds = ["PYTHONPATH=. python3 tests/check.py", "test -f keep.txt", "echo trailing-only"]
        lp, calls, state, head_log = self.run_spied(cmds)
        self.assertEqual(state["base_proof"], "proven")
        self.assertEqual(calls, [("donewhen.log", cmds, None),
                                 ("base.log", cmds, [1, 0, 0]),
                                 ("head.log", cmds[:1], [0])])
        donewhen = (lp.round_dir / "donewhen.log").read_text()
        for cmd in cmds:
            self.assertIn(f"$ {cmd}\n[exit 0]", donewhen)
        self.assertIn(self.base, head_log)
        self.assertIn(f"$ {cmds[0]}\n[exit 0]", head_log)
        self.assertNotIn("test -f keep.txt", head_log)
        self.assertNotIn("trailing-only", head_log)
        self.assertTrue(any(f"the first check of 3 with {head[:12]}'s changes" in line
                            for line in self.logs), self.logs)
        self.assert_restored(head)

    def test_control_stops_at_first_proof_matching_repeated_checks_by_position(self):
        self.fixed()
        head = run.git(self.wt, "rev-parse", "HEAD")
        in_gate = f'test "$PWD" = {shlex.quote(str(self.wt))}'
        check = "test ! -f setup.tmp || PYTHONPATH=. python3 tests/check.py"
        cmds = [in_gate, check, "touch setup.tmp", check,
                "rm -f setup.tmp && PYTHONPATH=. python3 tests/check.py", "echo trailing-after-last"]
        _, calls, state, head_log = self.run_spied(cmds)
        self.assertEqual(state["base_proof"], "proven")
        self.assertEqual(calls, [("donewhen.log", cmds, None),
                                 ("base.log", cmds, [1, 0, 0, 1, 1, 0]),
                                 ("head.log", cmds[:5], [1, 0, 0, 0])])
        self.assertIn(f"$ {in_gate}\n[exit 1]", head_log)
        self.assertEqual(head_log.count(f"$ {check}\n[exit 0]"), 2)
        for cmd in cmds[4:]:
            self.assertNotIn(f"$ {cmd}", head_log)
        self.assertTrue(any(f"the first 5 of 6 checks with {head[:12]}'s changes, stopping" in line
                            for line in self.logs), self.logs)
        self.assert_restored(head)

    def test_last_check_failing_runs_full_control(self):
        self.fixed()
        head = run.git(self.wt, "rev-parse", "HEAD")
        cmds = ["test -f keep.txt", "PYTHONPATH=. python3 tests/check.py"]
        _, calls, state, _ = self.run_spied(cmds)
        self.assertEqual(state["base_proof"], "proven")
        self.assertEqual(calls, [("donewhen.log", cmds, None),
                                 ("base.log", cmds, [0, 1]),
                                 ("head.log", cmds, [0, 0])])
        self.assertTrue(any(f"the same checks with {head[:12]}'s changes" in line
                            for line in self.logs), self.logs)
        self.assert_restored(head)

    def test_passing_setup_needed_by_later_failure_runs_in_control(self):
        self.fixed()
        head = run.git(self.wt, "rev-parse", "HEAD")
        cmds = ["printf ready > setup.tmp",
                "test -f setup.tmp && rm setup.tmp && PYTHONPATH=. python3 tests/check.py",
                "echo trailing-after-setup"]
        _, calls, state, head_log = self.run_spied(cmds)
        self.assertEqual(state["base_proof"], "proven")
        self.assertEqual(calls, [("donewhen.log", cmds, None),
                                 ("base.log", cmds, [0, 1, 0]),
                                 ("head.log", cmds[:2], [0, 0])])
        self.assertIn(f"$ {cmds[0]}\n[exit 0]", head_log)
        self.assertIn(f"$ {cmds[1]}\n[exit 0]", head_log)
        self.assertNotIn("trailing-after-setup", head_log)
        self.assert_restored(head)

    def test_unproven_failure_in_shortened_control_keeps_reason_and_no_fake_completion(self):
        self.fixed()
        head = run.git(self.wt, "rev-parse", "HEAD")
        in_gate = f'test "$PWD" = {shlex.quote(str(self.wt))}'
        cmds = [in_gate, "echo trailing-unproven"]
        _, calls, state, head_log = self.run_spied(cmds)
        self.assertEqual(state["base_proof"], "owed")
        self.assertEqual(
            state["base_proof_note"],
            "a check fails in a checkout made from git alone even with the branch's changes: "
            "it needs what git does not hold, such as an installed dependency")
        self.assertEqual(calls, [("donewhen.log", cmds, None),
                                 ("base.log", cmds, [1, 0]),
                                 ("head.log", cmds[:1], [1])])
        self.assertIn(f"$ {in_gate}\n[exit 1]", head_log)
        self.assertNotIn("trailing-unproven", head_log)
        self.assertNotIn("[exit 0]", head_log)
        self.assert_restored(head)

    def test_abnormal_base_outcomes_run_full_control(self):
        (self.wt / "probe-tool.sh").write_text("exit 0\n")
        (self.wt / "probe-tool.sh").chmod(0o755)
        self.fixed()
        head = run.git(self.wt, "rev-parse", "HEAD")
        cases = (
            ("not found", ["./probe-tool.sh", "echo trailing-127"], "owed", "did not finish on base"),
            ("proof before abnormal", ["PYTHONPATH=. python3 tests/check.py", "./probe-tool.sh"],
             "proven", ""),
            ("signal", [f"{regression.ON_BASE} && kill -TERM $$; true", "echo trailing-sig"],
             "owed", "did not finish on base"),
            ("compound signal",
             [f"set -e; if {regression.ON_BASE}; then sh -c 'kill -TERM $$'; fi; echo checked",
              "echo trailing-143"], "proven", ""),
        )
        for kind, cmds, proof_state, note_part in cases:
            with self.subTest(kind=kind):
                _, calls, state, head_log = self.run_spied(cmds)
                self.assertEqual(state["base_proof"], proof_state)
                if note_part:
                    self.assertIn(note_part, state["base_proof_note"])
                self.assertEqual([c[1] for c in calls], [cmds, cmds, cmds])
                self.assertEqual(len(calls[2][2]), len(cmds))
                for cmd in cmds:
                    self.assertIn(f"$ {cmd}\n[exit 0]", head_log)
                self.assertTrue(any(f"the same checks with {head[:12]}'s changes" in line
                                    for line in self.logs), self.logs)
                self.assert_restored(head)

    def test_missing_or_ambiguous_base_marks_run_full_control_and_all_green_skips_it(self):
        self.fixed()
        cmds = ["check-one", "check-two", "check-three"]
        ambiguous = (("short", [1]), ("empty", []), ("extra", [1, 0, 0, 0]), ("killed", [1, None]),
                     ("busy", [gate.SUITE_BUSY, 0, 0]), ("not executable", [126, 0, 0]),
                     ("bool", [True, 0, 0]))
        with patch.object(roundloop, "replay_checkout",
                          side_effect=lambda *_a: nullcontext(self.wt)):
            for kind, base_marks in ambiguous:
                with self.subTest(kind=kind):
                    seen = []

                    def fake_gate(selected, *_a, marks=None, **_kw):
                        seen.append(list(selected))
                        marks.extend(base_marks if len(seen) == 1 else [0] * len(selected))
                        return True, ""

                    with patch.object(gate, "run_done_when", side_effect=fake_gate):
                        roundloop.fails_on_base(self.loop(cmds))
                    self.assertEqual(seen, [cmds, cmds])
            seen = []
            (self.directory / "head.log").unlink(missing_ok=True)
            with patch.object(gate, "run_done_when",
                              side_effect=lambda sel, *_a, marks=None, **_kw: (
                                  seen.append(list(sel)) or marks.extend([0] * len(sel)) or (True, ""))):
                note = roundloop.fails_on_base(self.loop(cmds))
            self.assertIn("every check passes on base", note)
            self.assertEqual(seen, [cmds])
            self.assertFalse((self.directory / "head.log").exists())

    def test_interrupted_shortened_control_cleans_up_without_recording_proof(self):
        self.fixed()
        head = run.git(self.wt, "rev-parse", "HEAD")
        cmds = ["PYTHONPATH=. python3 tests/check.py", "echo trailing-interrupted"]
        real, seen = gate.run_done_when, []

        def interrupt_control(selected, cwd, log_path, *args, **kwargs):
            seen.append((Path(log_path).name, list(selected)))
            if Path(log_path).name == "head.log":
                (Path(cwd) / "probe-dirty.tmp").write_text("dirty\n")
                raise run.Stopped("fixture stop")
            return real(selected, cwd, log_path, *args, **kwargs)

        with patch.object(gate, "run_done_when", side_effect=interrupt_control):
            with self.assertRaises(run.Stopped):
                self.checked(self.loop(cmds))
        self.assertEqual(seen, [("donewhen.log", cmds), ("base.log", cmds), ("head.log", cmds[:1])])
        self.assertEqual(record.read_state(self.directory).get("base_proof"), "owed")
        self.assert_restored(head)

    def test_verdicts_and_reasons_match_full_control_across_combinations(self):
        self.fixed()
        # The real replays above check the logs. These simulated gates rewrote them 14,433 times.
        logs = {self.directory / "base.log", self.directory / "head.log"}

        def fake_log(path, text):
            self.assertIn(path, logs)
            return len(text)

        base_codes = (0, 1, gate.SUITE_BUSY, 126, 127, 137, -15, None)
        for count in (1, 2, 3):
            cmds, lp, state = [f"cmd-{i}" for i in range(count)], self.loop([f"cmd-{i}" for i in range(count)]), {}
            head_codes = (0, 1, 127, -15, None) if count <= 2 else (0, 1, None)

            def fake_gate(selected, *_a, marks=None, stop_after=None, **_kw):
                state["calls"].append(list(selected))
                source = state["base"] if len(state["calls"]) == 1 else state["head"][:len(selected)]
                for i, code in enumerate(source):
                    marks.append(code)
                    if stop_after and stop_after(i, code):
                        break
                return all(c == 0 for c in marks), ""

            with patch.object(gitcall, "git", return_value="headsha123456"), \
                    patch.object(prompts, "changed_paths", return_value=["broken.py", "tests/check.py"]), \
                    patch.object(prompts, "changed_test_paths", return_value=["tests/check.py"]), \
                    patch.object(roundloop, "replay_checkout",
                                 side_effect=lambda *_a: nullcontext(self.wt)), \
                    patch.object(Path, "write_text", fake_log), \
                    patch.object(gate, "run_done_when", side_effect=fake_gate):
                for on_base in product(base_codes, repeat=count):
                    if None in on_base and any(c is not None for c in on_base[on_base.index(None):]):
                        continue
                    for on_head in product(head_codes, repeat=count):
                        if None in on_head and any(c is not None for c in on_head[on_head.index(None):]):
                            continue
                        state["base"], state["head"], state["calls"] = on_base, on_head, []
                        got = roundloop.fails_on_base(lp)
                        self.assertEqual(got, expected_full_control(cmds, self.base, on_base, on_head),
                                         (on_base, on_head))
                        calls = state["calls"]
                        if all(c == 0 for c in on_base):
                            self.assertEqual(len(calls), 1)
                        elif all(gate.ran_to_end(c) for c in on_base):
                            last = max(i for i, c in enumerate(on_base) if c != 0)
                            self.assertEqual(calls[1], cmds[:last + 1])
                        else:
                            self.assertEqual(calls[1], cmds)


if __name__ == "__main__":
    # The fixture creates its checkouts under REPO. Keep their Git and log writes
    # on tmpfs so a busy disk doesn't stall the real replays.
    rerun_on_tmpfs(regression.REPO)
    with patch.object(regression, "REPO", Path(tempfile.gettempdir())):
        unittest.main(verbosity=2)
