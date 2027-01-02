"""The log names a quick set's go by what it was handed: its whole go, first and last, its chosen
tests, and only the go handed just the tests the first named failed those failed tests alone; one
handed too those the first never ran, its failed and unrun tests.

Offline: Sandbox HOME, a stand-in shell command driven through real `gate.run_done_when` with
`chosen=True`, the gate log read as each go ends, before the check's text takes it. A clean first
go also leaves what each of its tests took.
"""

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import zlib

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from fixtures.sandbox import Sandbox
from agentkit import config, gate, gitcall, history, suite_times
from agentkit import record as run_record

ALONE, UNRUN = "its failed tests alone", "its failed and unrun tests"
CHOSEN = "--- AK_SHARD=1/1, its chosen tests ---"


class TheLogNamesAQuickSetsGoByWhatItWasHanded(Sandbox):
    def setUp(self):
        super().setUp()
        # a worker running this file carries its run's marker, which the gate's end sweeps;
        # AK_MAX_RUNS=0 takes no gate turn
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        self.stack.enter_context(patch.object(gitcall, "dirty_paths", return_value=[]))
        config.RUNS.mkdir(parents=True, exist_ok=True)
        self.run_dir = config.RUNS / "20260101-0900-acme"
        self.run_dir.mkdir()
        run_record.save_state(self.run_dir, {
            "run_id": self.run_dir.name, "title": "acme", "state": "running", "verdict": None,
            "repo": "/home/fixture/code/acme", **run_record.process_owner(),
            "started_at": 10000.0, "round_summaries": []})
        history.start_run(self.run_dir.name, repo="acme")

    def run_quick(self, ran, only):
        """The quick set of `only` over a suite red whenever handed both `a` and `b`, naming `b`
        failed and as run those of what it was handed `ran` lists, green otherwise: the check's
        text, each go's head in the gate log, and each go's line saying where it runs."""
        (self.root / "suite.sh").write_text(
            'if grep -qx a "$AK_ONLY" && grep -qx b "$AK_ONLY"; then\n'
            f'  grep -x "{ran}" "$AK_ONLY" >"$AK_RAN"; echo b >"$AK_FAILED"\n'
            '  echo "FAIL: b needs a"; exit 1\n'
            'fi\ncp "$AK_ONLY" "$AK_RAN"\n')
        gate_log, seen, said, real = self.run_dir / "donewhen.log", [], [], gate.run_suite

        def run_suite(*args, **kwargs):
            result = real(*args, **kwargs)
            seen.append(gate_log.read_text())   # the whole gate log so far, every go's head
            return result

        with patch.object(gate, "run_suite", side_effect=run_suite):
            ok, text = gate.run_done_when(
                ["exec bash suite.sh"], self.root, gate_log, set(), limit=30,
                run_dir=self.run_dir, shard="1/1", only=only, log=said.append,
                checked=(self.run_dir, 1, "chosen", "a" * 40), chosen=True)
        self.assertFalse(ok, text)
        heads = [line for line in seen[-1].splitlines() if line.startswith("--- AK_SHARD=")]
        return text, heads, [line for line in said if " runs here: " in line]

    def test_only_the_go_handed_its_failed_tests_is_headed_so(self):
        text, heads, here = self.run_quick(".*", ["a", "b"])
        self.assertEqual(heads, [CHOSEN, f"--- AK_SHARD=1/1, {ALONE} ---", CHOSEN])
        self.assertEqual([ALONE in line for line in here], [False, True, False], here)
        self.assertIn(f"[exit 1]\n{gate.NEEDS_BEFORE}\n{CHOSEN}\n", text)
        self.assertNotIn(ALONE, text)

    def test_a_go_handed_too_the_tests_the_first_never_ran_says_so(self):
        # the first go stops at `b`, never reaching `c`: the second is handed `b` and `c`
        text, heads, here = self.run_quick("[ab]", ["a", "b", "c"])
        self.assertEqual(heads, [CHOSEN, f"--- AK_SHARD=1/1, {UNRUN} ---", CHOSEN])
        self.assertEqual([UNRUN in line for line in here], [False, True, False], here)
        self.assertIn(f"[exit 1]\n{gate.PASSED_WITH_UNRUN}\n{CHOSEN}\n", text)
        self.assertNotIn(gate.NEEDS_BEFORE, text)
        self.assertNotIn(ALONE, "\n".join(here))

    def measured(self, script, *, kind="chosen", cmds=("exec bash suite.sh",), shard="1/1",
                 only=("a", "b"), chosen=True):
        """Whether the check of `script` passed, and what each go left as `selected`."""
        (self.root / "suite.sh").write_text(script)
        left, real = [], history.check

        @contextmanager
        def check(*args, **kwargs):
            with real(*args, **kwargs) as ended:
                yield ended
                left.append(ended.get("selected", "absent"))

        with patch.object(history, "check", check):
            ok, _ = gate.run_done_when(
                list(cmds), self.root, self.run_dir / "donewhen.log", set(), limit=30,
                run_dir=self.run_dir, shard=shard, only=list(only),
                checked=(self.run_dir, 1, kind, "a" * 40), chosen=chosen)
        return ok, left

    RAN = 'cp "$AK_ONLY" "$AK_RAN"\n'
    A, B = (f"echo '{suite_times.passed(*each)}'\n" for each in (("a", 2), ("b", 5.4)))
    CLEAN = RAN + A + "printf '%42000s\\n' .\n" + B

    def test_each_clean_first_go_leaves_what_its_tests_took(self):
        self.assertEqual(self.measured(self.CLEAN), (True, [{"a": 2, "b": 5.4}]))
        self.assertEqual(self.measured(self.RAN + self.B, only=("b",)), (True, [{"b": 5.4}]))
        with closing(history._connect(readonly=True)) as db:
            rows = db.execute("SELECT rerun, selected_times FROM checks ORDER BY rowid")
            self.assertEqual([(rerun, json.loads(zlib.decompress(blob))) for rerun, blob in rows],
                             [(0, {"a": 2, "b": 5.4}), (1, {"b": 5.4})])
        # the command's own header is no report
        command = "exec bash suite.sh\n" + suite_times.passed("a", 9)
        self.assertEqual(self.measured(self.CLEAN, cmds=[command]), (True, [{"a": 2, "b": 5.4}]))

    def test_anything_but_a_clean_first_go_leaves_nothing(self):
        once = "[ -e once ] || { touch once; %s; }\n"
        for script, ok, goes in (
                (self.CLEAN + 'echo a >"$AK_FLAKY"\n', True, 1),
                (self.CLEAN + 'echo a >"$AK_NOT_THERE"\n', True, 1),
                (self.CLEAN + 'echo c >>"$AK_RAN"\n', True, 1),
                (self.CLEAN + 'echo b >>"$AK_RAN"\n', True, 1),
                (self.RAN + 'echo b >>"$AK_RAN"\n' + self.A, True, 1),    # b twice, without a time
                (self.CLEAN + self.A, True, 1),
                (self.RAN + self.A + "echo 'PASS  b (fast)'\n", True, 1),
                (self.CLEAN + "printf 'PASS  c (1.0s)'\n", True, 1),
                (self.CLEAN + 'echo a >"$AK_FAILED"\n', False, 2),
                (once % f"exit {gate.SUITE_BUSY}" + self.CLEAN, True, 2),
                (once % 'cp "$AK_ONLY" "$AK_RAN"; echo a >"$AK_FAILED"; exit 1' + self.CLEAN,
                 True, 3)):
            with self.subTest(script=script), \
                    patch.object(gate, "busy_turn", return_value=0):
                (self.root / "once").unlink(missing_ok=True)
                self.assertEqual(self.measured(script), (ok, ["absent"] * goes))

    def test_other_checks_are_never_read(self):
        with patch.object(suite_times, "selected") as read:
            for other in ({"kind": "chosen-rest"}, {"shard": "1/2"}, {"chosen": False},
                          {"cmds": ("exec bash suite.sh", "exec bash ./suite.sh")}):
                with self.subTest(other=other):
                    ok, left = self.measured(self.CLEAN, **other)
                    self.assertTrue(ok)
                    self.assertEqual(set(left), {"absent"})
            read.assert_not_called()

    def test_file_timings_survive_clean_case_lines_in_ran_and_reject_bad_ones(self):
        files = ("tax.py", "fee.py")
        cases = ("fee.py::Rates::test_zero[EUR]", "tax.py", "tax.py::test_import", "fee.py")
        report = "PASS  fee.py (2.5s)\nPASS  tax.py (1s)\n"
        def script(ran, out, extra_raw=""):
            lines = "".join(f"{name}\n" for name in ran)
            return (f"printf '%s' '{lines}' >\"$AK_RAN\"\n" + extra_raw
                    + f"printf '%s' '{out}'\n")

        self.assertEqual(self.measured(script(cases, report), only=files),
                         (True, [{"tax.py": 1, "fee.py": 2.5}]))
        mixed = ("tax.py", "fee.py::test_a")
        mixed_out = "PASS  tax.py (1s)\nPASS  fee.py::test_a (0.5s)\n"
        self.assertEqual(
            self.measured(script(("tax.py", "tax.py::test_import", "fee.py::test_a"), mixed_out),
                          only=mixed),
            (True, [{"tax.py": 1, "fee.py::test_a": 0.5}]))
        self.assertEqual(
            self.measured(script(("tax.py::test_a",), "PASS  tax.py::test_a (0.5s)\n"),
                          only=("tax.py::test_a",)),
            (True, [{"tax.py::test_a": 0.5}]))

        # Case lines alone never prove a missing requested file ran.
        missing_file = ("tax.py", "tax.py::test_import", "fee.py::Rates::test_zero[EUR]")
        self.assertEqual(self.measured(script(missing_file, report), only=files),
                         (False, ["absent", "absent"]))

        # A file that ran without a time has none; a time nobody asked for leaves nothing.
        for out, left in (("PASS  tax.py (1s)\n", {"tax.py": 1, "fee.py": None}),
                          (report + "PASS  tax.py::test_import (0.2s)\n", "absent")):
            with self.subTest(out=out):
                self.assertEqual(self.measured(script(cases, out), only=files), (True, [left]))

        # Explicit case requests allow no parent, sibling or deeper case extras.
        for extra in ("tax.py", "tax.py::test_b", "tax.py::test_a::more"):
            with self.subTest(case_extra=extra):
                self.assertEqual(
                    self.measured(script(("tax.py::test_a", extra), "PASS  tax.py::test_a (0.5s)\n"),
                                  only=("tax.py::test_a",)),
                    (True, ["absent"]))

        # Unrelated, prefix-only, malformed or damaged extras leave nothing.
        for extra in ("tax.py#block", "x.py::test", "tax.py::", "tax.py::::case",
                      "tax.py:::case", "tax.py::case::", "tax.py2::test", "./tax.py::test",
                      "tax.py:: "):
            with self.subTest(extra=extra):
                self.assertEqual(self.measured(script((*files, extra), report), only=files),
                                 (True, ["absent"]))
        for raw in ("printf 'tax.py::bad\\377\\n' >>\"$AK_RAN\"\n",
                    "printf 'tax.py::bad\\000x\\n' >>\"$AK_RAN\"\n"):
            with self.subTest(raw=raw):
                self.assertEqual(self.measured(script(files, report, raw), only=files),
                                 (True, ["absent"]))

        for names, ran in (
                (files, (*files, "tax.py")),
                (files, (*files, "tax.py::test_import", "tax.py::test_import")),
                (("tax.py", "tax.py"), ("tax.py",)),
                (files, (*files, "tax.py::bad\ufffd")),
                (files, (*files, "tax.py::bad\nline"))):
            with self.subTest(names=names, ran=ran):
                self.assertFalse(suite_times.selected_ran(names, ran))


if __name__ == "__main__":
    unittest.main()
