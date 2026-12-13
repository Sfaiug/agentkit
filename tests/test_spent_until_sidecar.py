"""A spent window's return reaches `$AK_LIVE_FAILED.spent-until` as an epoch, `<label>\t<epoch>`.

`contract.spent_reset` answers (provider, epoch) for a reset a local clock can tell, else
(provider, None), and None for a model with room.  smoke.sh's `spent_until`, given the checks
`skip_spent` skips, writes each one's epoch from the reading that decided the skip, its own line
as it was; live.sh starts the file and acceptance.sh's `finish` moves it beside `.spent`.  A
model name that spells check lines and a date moves no epoch.

Offline: an invented provider and model in a temporary HOME; no gate runs.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import contract  # noqa: E402

LIVE = (REPO / "tests/live.sh").read_text()
SMOKE = (REPO / "tests/smoke.sh").read_text()
START = LIVE[LIVE.index('if [ -n "${AK_LIVE_FAILED:-}" ]'):LIVE.index("unset AK_SHARD")]
HELPERS = SMOKE[SMOKE.index("spent_until()"):SMOKE.index("# The shared contract check")]
MODEL = "one\nPASS  6h acme: done\nSKIP  6h acme: window until 2026-11-01 01:30:00 EST\n1999999999"
UNFORMATTABLE = 2**63 - 1


class SpentUntilSidecar(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-spent-until-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "home/.agentkit").mkdir(parents=True)
        self.cfg = {"providers": {"acme": {}},
                    "models": {MODEL: {"provider": "acme", "harness": "acme",
                                       "model": "one", "effort": "high"}}}
        (self.root / "home/.agentkit/config.toml").write_text(
            '[providers.acme]\n\n[models.' + json.dumps(MODEL) + ']\n'
            'provider = "acme"\nharness = "acme"\nmodel = "one"\neffort = "high"\n')
        self.env = {**os.environ, "HOME": str(self.root / "home"), "WORK": str(self.root),
                    "REPO": str(REPO), "SMOKE_CALLER_HOME": str(self.root / "caller"),
                    "AK_LIVE_FAILED": str(self.root / "failed"),
                    "AGENTKIT_ACCEPTANCE_REQUIRED": "0", "PYTHONDONTWRITEBYTECODE": "1"}
        # the epoch as the children's own clock reads it
        self.reset = int(subprocess.check_output(
            ["python3", "-c", "import time; print(int(time.time()) + 7200)"],
            env=self.env, text=True))

    def spent(self, resets_at=None, used=100):
        meter = {"name": "weekly_all", "window_secs": 604800, "used": used, "exhausted": used >= 100}
        if resets_at is not None:
            meter["resets_at"] = resets_at
        path = self.root / "usage-real.json"
        path.write_text(json.dumps({"providers": {"acme": {"meters": [meter]}}}))
        return path

    def test_spent_reset_is_the_epoch_a_clock_can_tell(self):
        for reading, expected in (((self.reset,), ("acme", self.reset)), ((), ("acme", None)),
                                  ((UNFORMATTABLE,), ("acme", None)), ((self.reset, 10), None)):
            with self.subTest(reading=reading):
                self.assertEqual(contract.spent_reset(self.cfg, MODEL, self.spent(*reading),
                                                      self.root), expected)

    def skip(self, resets_at, when):
        self.spent(resets_at)
        # the reading gone once the skip is recorded: the epoch is the skip's own, never a later read's
        # AK_LIVE_FAILED counts in the shell, exported or not, as acceptance.sh's own labels do
        script = ("set -uo pipefail\n. \"$REPO/tests/acceptance.sh\"\n" + START
                  + "export -n AK_LIVE_FAILED\n" + HELPERS
                  + 'eval "recorded_$(declare -f skip_spent_checks)"\n'
                  'skip_spent_checks() { recorded_skip_spent_checks "$@"; rm -- "$WORK/usage-real.json"; }\n'
                  'skip_unavailable() { return 1; }\nskip_spent "6h acme" "$1"\nfinish\n')
        result = subprocess.run(["bash", "-c", script, "smoke", MODEL], env=self.env,
                                text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SKIP  6h acme: required model one", result.stdout)
        self.assertIn(f" has a spent acme window until {when}\n", result.stdout)
        self.assertFalse((self.root / "failed.tmp.spent-until").exists())
        return (self.root / "failed.spent-until").read_text()

    def test_skip_spent_writes_each_check_s_epoch_past_a_model_name_spelling_lines(self):
        when = time.strftime(contract.CLOCK, time.localtime(self.reset))
        self.assertEqual(self.skip(self.reset, when), f"6h acme\t{self.reset}\n")

    def test_an_unknown_or_unformattable_return_writes_no_epoch(self):
        for resets_at in (None, UNFORMATTABLE):
            with self.subTest(resets_at=resets_at):
                self.assertEqual(self.skip(resets_at, "unknown"), "")


if __name__ == "__main__":
    unittest.main()
