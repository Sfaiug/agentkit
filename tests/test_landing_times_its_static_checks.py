"""tests/landing.py prints `PASS  tests/<name>.py (<seconds>s)` on its own line for each passing
static check it runs, and none for one that fails or that AK_ONLY skips. Offline: stand-in checks."""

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
    def landing(self, bodies=None, only=None, stdout=subprocess.PIPE, **extra):
        self.root = Path(self.enterContext(
            tempfile.TemporaryDirectory(prefix=".ak-test-static-times-", dir=REPO)))
        (self.root / "tests").mkdir()
        for name in (*STATIC_CHECKS, "every_file", "gate_contract"):
            (self.root / "tests" / f"{name}.py").write_text((bodies or {}).get(name, ""))
        (self.root / "tests/smoke.sh").write_text("true\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTKIT_", "AK_"))}
        env.update(AK_SHARD="1/2", **extra)
        if only is not None:
            (self.root / "only").write_text("\n".join(only) + "\n")
            env["AK_ONLY"] = str(self.root / "only")
        proc = subprocess.run([sys.executable, str(REPO / "tests/landing.py")], cwd=self.root,
                              env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.PIPE,
                              timeout=60)
        return proc, [m[1] for line in (proc.stdout or b"").split(b"\n")
                      if (m := suite_times.PASSED.match(line.decode(errors="replace")))]

    def test_passing_static_checks_print_one_pass_line_even_without_trailing_newline(self):
        proc, passed = self.landing({STATIC_CHECKS[0]: 'import sys; sys.stdout.write("end")\n',
                                     STATIC_CHECKS[1]: 'print("line")\n'})
        self.assertEqual((proc.returncode, passed),
                         (0, [*(f"tests/{n}.py" for n in STATIC_CHECKS),
                              "tests/smoke.sh", "tests/gate_contract.py"]),
                         proc.stdout + proc.stderr)

    def test_failing_static_check_prints_no_pass_line(self):
        proc, passed = self.landing({STATIC_CHECKS[1]: "raise SystemExit(1)\n"})
        self.assertEqual((proc.returncode, passed),
                         (1, [f"tests/{n}.py" for n in STATIC_CHECKS if n != STATIC_CHECKS[1]]))

    def test_ak_only_prints_a_pass_line_only_for_the_listed_static_check(self):
        chosen = f"tests/{STATIC_CHECKS[2]}.py"
        proc, passed = self.landing(only=[chosen])
        self.assertEqual((proc.returncode, passed), (0, [chosen]))

    def test_closed_stdout_does_not_skip_later_static_checks(self):
        passing, failing = STATIC_CHECKS[:2]
        r, w = os.pipe()
        os.close(r)
        with os.fdopen(w, "wb") as closed:
            proc, _ = self.landing({failing: "raise SystemExit(7)\n"}, stdout=closed,
                                   only=[f"tests/{passing}.py", f"tests/{failing}.py"], AK_FAILED="f")
        self.assertEqual((proc.returncode, (self.root / "f").read_text().splitlines()),
                         (7, [f"tests/{failing}.py"]), proc.stderr)


if __name__ == "__main__":
    unittest.main()
