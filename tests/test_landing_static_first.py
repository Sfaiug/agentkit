"""The landing suite runs its static checks first in its first share alone, and stops when one
fails; the gate contract also belongs to the first share after the static checks pass, and later
shares run none of them.

Offline: tests/landing.py runs in a temporary checkout of stand-ins that note they started.
"""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from suite_shares import STATIC_CHECKS as STATIC

REPO = Path(__file__).resolve().parents[1]
EVERY_SHARE = ("smoke.sh", "every_file.py")
REST = (*EVERY_SHARE, "gate_contract.py")
NOTE = ('import os, pathlib\n'
        'with open(os.environ["ACME_LOG"], "a") as fh:\n'
        '    fh.write(pathlib.Path(__file__).name + "\\n")\n')


class LandingStaticFirst(unittest.TestCase):
    def landing(self, boundaries, shard="1/1", contract=""):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-static-first-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "tests").mkdir()
        for name in STATIC:
            (root / "tests" / f"{name}.py").write_text(NOTE)
        (root / "tests/test_boundaries.py").write_text(NOTE + boundaries)
        (root / "tests/every_file.py").write_text(NOTE)
        (root / "tests/gate_contract.py").write_text(NOTE + contract)
        (root / "tests/smoke.sh").write_text('echo smoke.sh >>"$ACME_LOG"\n')
        log = root / "ran.log"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTKIT_", "AK_"))}
        env.update(ACME_LOG=str(log), AK_SHARD=shard)
        proc = subprocess.run([sys.executable, str(REPO / "tests/landing.py")], cwd=root,
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=60)
        return proc, log.read_text().splitlines() if log.exists() else []

    def test_a_failing_static_check_ends_the_share_before_the_rest_starts(self):
        proc, ran = self.landing('print("provider failure words: 61 lines, max 59")\n'
                                 'raise SystemExit(1)\n')
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("provider failure words: 61 lines, max 59", proc.stdout)
        self.assertIn("test_boundaries.py", ran)
        for part in REST:
            self.assertNotIn(part, ran)

    def test_passing_static_checks_start_the_rest(self):
        for shard in ("1/1", "1/3"):
            with self.subTest(shard=shard):
                proc, ran = self.landing("", shard=shard)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertCountEqual(ran[:len(STATIC)], [f"{name}.py" for name in STATIC])
                self.assertCountEqual(ran[len(STATIC):], REST)

    def test_a_later_share_runs_none_of_them(self):
        for shard in ("2/3", "3/3"):
            with self.subTest(shard=shard):
                proc, ran = self.landing("raise SystemExit(1)\n", shard=shard,
                                         contract="raise SystemExit(1)\n")
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertCountEqual(ran, EVERY_SHARE)

    def test_smoke_runs_none_of_them(self):
        smoke = (REPO / "tests/smoke.sh").read_text()
        for name in STATIC:
            self.assertNotIn(name, smoke)


if __name__ == "__main__":
    unittest.main()
