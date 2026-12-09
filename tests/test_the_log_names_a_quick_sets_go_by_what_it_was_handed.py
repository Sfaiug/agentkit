"""The log names a quick set's go by what it was handed: its whole go, first and last, its chosen
tests, and only the go handed just the tests the first named failed those failed tests alone; one
handed too those the first never ran, its failed and unrun tests.

Offline: Sandbox HOME, a stand-in shell command driven through real `gate.run_done_when` with
`chosen=True`, the gate log read as each go ends, before the check's text takes it.
"""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from fixtures.sandbox import Sandbox
from agentkit import config, gate, gitcall, history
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


if __name__ == "__main__":
    unittest.main()
