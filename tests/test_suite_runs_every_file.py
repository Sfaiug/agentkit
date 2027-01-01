"""The `tests:` suite runs every test file smoke.sh does not: each once, clean, a failure named.

Offline: isolated suites and the real smoke script's file selection.
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
import every_file
from agentkit import gate

RUNNER = REPO / "tests" / "every_file.py"

# Each fake file notes that it ran; the host readings keep the runner off the real host.
PASSES = ('import os, pathlib\n'
          'with open(os.environ["ACME_LOG"], "a") as fh:\n'
          '    fh.write(pathlib.Path(__file__).stem + "\\n")\n'
          'print("TESTS_RUN=1")\n')
FAILS = 'for n in range(1, 41):\n    print(f"acme line {n}")\nraise SystemExit(1)\n'
CLEAN = ('import os, sys\n'
         'leaked = sorted(k for k in os.environ if k.startswith(("AGENTKIT_", "AK_")))\n'
         'if leaked or os.environ.get("ACME_KEPT") != "1":\n'
         '    sys.exit(f"leaked: {leaked}")\n'
         'print("TESTS_RUN=1")\n')
SMOKE = '''#!/usr/bin/env bash
# test_comment.py is named in a comment only
if [ "${1:-}" = --acme ]; then
  python3 "$REPO/tests/test_argument.py"
  exit $?
fi
python3 "$REPO/tests/test_smoke.py"
lifecycle() {
  python3 - <<'PY'
import test_lifecycle
PY
}
if [ "${AGENTKIT_SMOKE_OFFLINE:-0}" = 1 ]; then
  python3 "$REPO/tests/test_offline.py"
  exit 0
fi
python3 "$REPO/tests/test_plain.py"
# --- 1: a live check
if [ -n "${ACME_HOST:-}" ]; then
  python3 "$REPO/tests/test_live.py"
fi
# --- acme: a check after it
python3 "$REPO/tests/test_after.py"
'''


# Every test file runs, whatever its change touches. [5 Oct, 2 Dec]
class SuiteRunsEveryFile(unittest.TestCase):
    def checkout(self, files, smoke="#!/usr/bin/env bash\n"):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-every-file-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "tests").mkdir()
        (root / "tests" / "smoke.sh").write_text(smoke)
        for name, body in files.items():
            (root / "tests" / f"{name}.py").write_text(body)
        self.log = root / "ran.log"
        return root

    def suite(self, root, offline="0", **env):
        base = {k: v for k, v in os.environ.items() if k not in gate.SUITE_CONTROLS}
        env = {**base, "HOME": str(root), "ACME_LOG": str(self.log), "ACME_KEPT": "1",
               "AGENTKIT_RUN": "acme-run", "AK_RUN_DEPTH": "2", "AK_PARENT_RUN": "acme-parent",
               "AK_RUN_LOG": "/nonexistent",
               "AK_HOST_READINGS": '{"cpu_pressure": 12, "free_mb": 4096}',
               "AK_CGROUP_FILE": str(root / "no-cgroup"),
               "AGENTKIT_SMOKE_OFFLINE": offline, **env}
        return subprocess.run([sys.executable, str(RUNNER), str(root)], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=120)

    def ran(self):
        return sorted(self.log.read_text().split()) if self.log.exists() else []

    def test_a_failing_file_fails_the_suite_named_with_its_last_lines(self):
        root = self.checkout({"test_acme": PASSES, "test_boom": FAILS})
        proc = self.suite(root)
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("FAIL  tests/test_boom.py", proc.stdout)
        self.assertIn("acme line 40", proc.stdout)
        self.assertNotIn("acme line 1\n", proc.stdout)
        self.assertIn("PASS  tests/test_acme.py", proc.stdout)

    def test_all_passing_files_pass(self):
        root = self.checkout({"test_acme": PASSES, "test_fix_api": PASSES})
        proc = self.suite(root)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.ran(), ["test_acme", "test_fix_api"])

    def test_waiting_files_outnumber_cores_despite_high_load(self):
        body = 'import time\ntime.sleep(1)\n' + PASSES
        root = self.checkout({f"test_acme_{n}": body for n in range(6)})
        proc = self.suite(root, AK_HOST_READINGS=(
            '{"cpus": 2, "slice_cpu_quota": 2, "load": 12, '
            '"cpu_pressure": 12, "free_mb": 1000}'))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        jobs = int(re.search(r", (\d+) at once,", proc.stdout)[1])
        self.assertGreater(jobs, 2, proc.stdout)
        self.assertLessEqual(jobs, 4, proc.stdout)  # 1000 MB fits four measured file peaks
        self.assertEqual(self.ran(), [f"test_acme_{n}" for n in range(6)])

    def test_no_run_variable_reaches_a_file(self):
        root = self.checkout({"test_clean": CLEAN})
        proc = self.suite(root)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("PASS  tests/test_clean.py", proc.stdout)

    def test_smoke_starts_no_file_that_can_run_on_its_own(self):
        tests = REPO / "tests"
        smoke = every_file.smoke_runs((tests / "smoke.sh").read_text(), offline=False)
        self.assertEqual(smoke.intersection(path.stem for path in tests.glob("test_*.py")), set())

    def test_every_file_smoke_does_not_run_runs_once(self):
        # smoke.sh's offline mode runs its offline block and exits there; the plain mode skips it,
        # and neither runs a live check, whatever it holds
        names = ("test_smoke", "test_lifecycle", "test_comment", "test_offline", "test_acme",
                 "test_argument", "test_plain", "test_live", "test_after")
        for offline, ran in (
                ("0", ["test_acme", "test_argument", "test_comment", "test_live", "test_offline"]),
                ("1", ["test_acme", "test_after", "test_argument", "test_comment", "test_live",
                       "test_plain"])):
            with self.subTest(offline=offline):
                root = self.checkout(dict.fromkeys(names, PASSES), smoke=SMOKE)
                proc = self.suite(root, offline)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(self.ran(), ran)

    def test_boxable_caches_a_working_probe_and_never_touches_bwrap_otherwise(self):
        ask = ("import os, pathlib\n"
               "from fixtures.akbin import boxable\n"
               "with open(os.environ['ACME_LOG'], 'a') as fh:\n"
               "    fh.write(f'{pathlib.Path(__file__).stem}={boxable()}\\n')\n"
               "print('TESTS_RUN=1')\n")
        root = self.checkout({"test_acme": ask + "#" * 10, "test_fix_api": ask})
        (root / "tests/fixtures").mkdir()
        (root / "tests/fixtures/akbin.py").symlink_to(REPO / "tests/fixtures/akbin.py")
        tools = root / "bin"
        tools.mkdir()
        probes = root / "bwrap.log"
        bwrap = tools / "bwrap"
        bwrap.write_text(f"#!/bin/sh\necho probe >>{str(probes)!r}\nexit 0\n")
        bwrap.chmod(0o755)
        only = root / "only"
        only.write_text("tests/test_acme.py\ntests/test_fix_api.py\n")
        proc = self.suite(root, PATH=f"{tools}:{os.environ.get('PATH', '')}", AK_ONLY=str(only))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(probes.read_text().splitlines(), ["probe"])
        self.assertEqual(self.ran(), ["test_acme=True", "test_fix_api=True"])
        # A transient bwrap failure before the first file must not skip boxing in later files.
        ready = root / "ready"
        first = (f"import os, pathlib\nfrom fixtures.akbin import boxable\n"
                 f"with open(os.environ['ACME_LOG'], 'a') as fh:\n"
                 f"    fh.write(f'first={{boxable()}}\\n')\n"
                 f"pathlib.Path({str(ready)!r}).touch()\nprint('TESTS_RUN=1')\n")
        second = ("import os\nfrom fixtures.akbin import boxable\n"
                  "with open(os.environ['ACME_LOG'], 'a') as fh:\n"
                  "    fh.write(f'second={boxable()}\\n')\nprint('TESTS_RUN=1')\n")
        root = self.checkout({"test_first": first + "#" * len(second), "test_second": second})
        (root / "tests/fixtures").mkdir()
        (root / "tests/fixtures/akbin.py").symlink_to(REPO / "tests/fixtures/akbin.py")
        tools = root / "bin"
        tools.mkdir()
        bwrap = tools / "bwrap"
        bwrap.write_text(f"#!/bin/sh\ntest -f {str(ready)!r}\n")
        bwrap.chmod(0o755)
        only = root / "only"
        only.write_text("tests/test_first.py\ntests/test_second.py\n")
        proc = self.suite(root, PATH=f"{tools}:{os.environ.get('PATH', '')}", AK_ONLY=str(only))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.ran(), ["first=False", "second=True"])
        # A file that never calls boxable() must not invoke bwrap at all.
        root = self.checkout({"test_acme": PASSES})
        tools = root / "bin"
        tools.mkdir()
        bwrap = tools / "bwrap"
        bwrap.write_text(f"#!{root}/missing\n")
        bwrap.chmod(0o755)
        only = root / "only"
        only.write_text("tests/test_acme.py\n")
        proc = self.suite(root, PATH=f"{tools}:{os.environ.get('PATH', '')}", AK_ONLY=str(only))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.ran(), ["test_acme"])


if __name__ == "__main__":
    unittest.main()
