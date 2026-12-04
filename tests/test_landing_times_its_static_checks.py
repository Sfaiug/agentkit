"""tests/landing.py prints a `PASS  tests/<name>.py (<seconds>s)` line for each passing static
check it runs, on a line of its own, and none for one that fails or that AK_ONLY skips.

Offline: the real tests/landing.py runs on a temporary checkout of stand-in static checks.
"""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from agentkit import suite_times
from suite_shares import STATIC_CHECKS


class LandingTimesItsStaticChecks(unittest.TestCase):
    def landing(self, bodies=None, only=None, shard="1/2"):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-static-times-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        tests = root / "tests"
        tests.mkdir()
        bodies = bodies or {}
        for name in (*STATIC_CHECKS, "every_file", "gate_contract"):
            (tests / f"{name}.py").write_text(bodies.get(name, ""))
        (tests / "smoke.sh").write_text("true\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTKIT_", "AK_"))}
        env["AK_SHARD"] = shard
        if only is not None:
            listed = root / "only"
            listed.write_text("".join(f"{item}\n" for item in only))
            env["AK_ONLY"] = str(listed)
        proc = subprocess.run([sys.executable, str(REPO / "tests/landing.py")], cwd=root,
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=60)
        passed = [match[1] for line in proc.stdout.splitlines()
                  if (match := suite_times.PASSED.match(line))]
        return proc, passed

    def test_each_passing_static_check_prints_one_pass_line_even_without_trailing_newline(self):
        proc, passed = self.landing({
            STATIC_CHECKS[0]: 'import sys; sys.stdout.write("trailing without newline")\n',
            STATIC_CHECKS[1]: 'print("trailing with newline")\n',
        })
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(passed, [f"tests/{name}.py" for name in STATIC_CHECKS])

    def test_a_failing_static_check_prints_no_pass_line(self):
        failing = STATIC_CHECKS[1]
        proc, passed = self.landing({failing: "raise SystemExit(1)\n"})
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(passed, [f"tests/{name}.py" for name in STATIC_CHECKS if name != failing])

    def test_ak_only_prints_a_pass_line_only_for_the_listed_static_check(self):
        chosen = f"tests/{STATIC_CHECKS[2]}.py"
        proc, passed = self.landing(only=[chosen])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(passed, [chosen])


if __name__ == "__main__":
    unittest.main()
