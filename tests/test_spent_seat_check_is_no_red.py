"""A spent seat check whose reset the gate dated counts no red and hands nothing back.

On the fixtures of test_update_waits_for_spent_seat_check.py (offline, fake clock): a moved
harness whose only unproven check is `6h <harness>`, skipped for a dated spent window, puts
the release before back and records `spent_until` without calling `harness_gate_result`.  A
failed seat check, one skipped with no dated reset, an unlabeled gate failure, a failed
revert, or another check that fails on the new release only still counts a red.
"""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_update_waits_for_spent_seat_check import RESET, WaitsForSpentSeatCheck  # noqa: E402
from agentkit import config, update  # noqa: E402


class SpentSeatCheckIsNoRed(WaitsForSpentSeatCheck):
    def run_upgrade(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            code = update.main([])
        return code, err.getvalue()

    def handed(self, name="acme"):
        path = config.STATE / update.HARNESS_GATES / name / "handed"
        return json.loads(path.read_text()) if path.exists() else None

    def clear_gate_state(self, name="acme"):
        for leaf in ("handed", "spent_until"):
            (config.STATE / update.HARNESS_GATES / name / leaf).unlink(missing_ok=True)

    def test_dated_spent_seat_check_counts_no_red_and_hands_nothing_back(self):
        for _ in range(2):
            code, err = self.run_upgrade()
            self.assertEqual(code, 1, err)
            self.assertEqual((self.root / "acme.installed").read_text(), "1.0.0\n")
            self.assertEqual(self.until.read_text(), f"{RESET:.0f}")
            self.assertIsNone(self.handed("acme"))
            self.assertIsNone(self.handed("beta"))

    def test_failed_or_undated_skipped_seat_check_hands_back_after_two_reds(self):
        cases = (
            ("failed", dict(failed="6h acme", spent="", until="", exit="1"), False),
            ("all_spent_promoted_to_failed",
             dict(failed="6h acme", spent="6h acme", until=f"6h acme\t{RESET}", exit="2"), True),
            ("spent_without_reset", dict(failed="", spent="6h acme", until="", exit="0"), False),
            ("skipped_without_reset",
             {"agentkit/tests/live.sh": 'echo "6h acme" >>"$AK_LIVE_FAILED.skipped"; exit 0'},
             False),
        )
        for label, files, expects_until in cases:
            with self.subTest(label=label):
                self.clear_gate_state("acme")
                self.write(**files)
                for _ in range(2):
                    code, err = self.run_upgrade()
                    self.assertEqual(code, 1, err)
                    self.assertEqual((self.root / "acme.installed").read_text(), "1.0.0\n")
                record = self.handed("acme")
                self.assertIsNotNone(record)
                self.assertEqual(record["reds"], 2)
                self.assertIn("6h acme", record["line"])
                self.assertEqual(self.until.exists(), expects_until)
                if expects_until:
                    self.assertEqual(self.until.read_text(), f"{RESET:.0f}")

    def test_spent_seat_check_beside_new_only_failure_still_counts_a_red(self):
        self.write(**{"agentkit/tests/live.sh": f"""
if [ "$(cat {self.root}/acme.installed)" = "2.0.0" ]; then
  echo "6d" >>"$AK_LIVE_FAILED"
  echo "6h acme" >>"$AK_LIVE_FAILED.spent"
  printf '6h acme\\t{RESET}\\n' >>"$AK_LIVE_FAILED.spent-until"
  exit 1
fi
exit 0
"""})
        for _ in range(2):
            code, err = self.run_upgrade()
            self.assertEqual(code, 1, err)
            self.assertEqual((self.root / "acme.installed").read_text(), "1.0.0\n")
        self.assertEqual(self.until.read_text(), f"{RESET:.0f}")
        record = self.handed("acme")
        self.assertIsNotNone(record)
        self.assertEqual(record["reds"], 2)
        self.assertIn("6d", record["line"])
        self.assertNotIn("6h acme", record["line"])

    def test_standing_fault_beside_spent_seat_check_counts_no_red(self):
        self.write(failed="6d", spent="6h acme", until=f"6h acme\t{RESET}", exit="1")
        for _ in range(2):
            code, err = self.run_upgrade()
            self.assertEqual(code, 1, err)
            self.assertEqual((self.root / "acme.installed").read_text(), "1.0.0\n")
        self.assertEqual(self.until.read_text(), f"{RESET:.0f}")
        self.assertIsNone(self.handed("acme"))

    def test_unlabeled_gate_failure_beside_spent_seat_check_still_counts_a_red(self):
        self.write(failed="", spent="6h acme", until=f"6h acme\t{RESET}", exit="1")
        for _ in range(2):
            code, err = self.run_upgrade()
            self.assertEqual(code, 1, err)
            self.assertEqual((self.root / "acme.installed").read_text(), "1.0.0\n")
        record = self.handed("acme")
        self.assertIsNotNone(record)
        self.assertEqual(record["reds"], 2)
        self.assertEqual(self.until.read_text(), f"{RESET:.0f}")


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(SpentSeatCheckIsNoRed(n)
                              for n in loader.getTestCaseNames(SpentSeatCheckIsNoRed)
                              if n in vars(SpentSeatCheckIsNoRed))


if __name__ == "__main__":
    unittest.main()
