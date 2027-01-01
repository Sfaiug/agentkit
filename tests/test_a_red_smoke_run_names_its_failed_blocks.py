"""A red smoke.sh run names each block a check failed in and the block it ended in, once, as
`tests/smoke.sh#<block>`, or as the listed blocks of its group it ran for that smoke.sh has, and
cut short in a block, listed whole, itself; where it ends red with no block named, each block
AK_ONLY lists that started, with none listed each block of its share, or else itself whole.  A
listed block is named as run where it started itself or failed.

Offline: the real tests/landing.py, every_file.py, suite_shares.py and acceptance.sh run on a
temporary checkout whose smoke.sh is a shared setup and three blocks that each note their start
and fail as told, or two of smoke.sh's own offline blocks; the host readings are injected.
"""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
from suite_shares import SETUP, STATIC_CHECKS, smoke_blocks

# Like smoke.sh: suite_shares.py chooses the blocks, acceptance.sh counts and names what fails.
ENTRY = '''set -uo pipefail
if [ $# = 0 ]; then
  SMOKE_BODY=$(python3 tests/suite_shares.py tests/smoke.sh) || exit $?
  eval "$SMOKE_BODY"
  exit $?
fi
''' + SETUP + "WORK=$HOME; . tests/acceptance.sh\n"
# A check notes its start and fails where ACME_FAILS names it; beta checks twice.
SMOKE = ENTRY + '''\
check() {
  echo "$1" >>"$ACME_LOG"
  case " $ACME_FAILS " in *" $1 "*) no "$1" ;; *) ok "$1" ;; esac
}
check setup
[ -z "${ACME_EXIT:-}" ] || exit "$ACME_EXIT"
# --- alpha: a suite sourced inside a block is one of its own, as check 5d's
check alpha
( . tests/acceptance.sh; no "a notification was aimed at the configured webhook" )
# --- beta: the fix-api screen
check beta
check beta
# --- gamma: the widget screen
check gamma
# --- shared result
[ -z "${ACME_LATE_EXIT:-}" ] || exit "$ACME_LATE_EXIT"
finish
'''
# smoke.sh's own offline blocks run queue and provider meters, the run queue's check failing.
OFFLINE = (ENTRY + "REPO=$PWD; python3() { return 1; }\nusage_fresh_check() { :; }\n"
           + "".join(body for name, body in smoke_blocks((REPO / "tests/smoke.sh").read_text())
                     if name in ("offline_slots", "offline_usage"))
           + "# --- shared offline result\nfinish\n")


class ARedSmokeRunNamesItsFailedBlocks(unittest.TestCase):
    def landing(self, fails="", only=None, smoke=SMOKE, **extra):
        """landing.py's exit, the checks that started, and the tests it named as failed and as
        run; `extra` is the environment's besides."""
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-smoke-blocks-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        tests = root / "tests"
        tests.mkdir()
        for name in ("landing.py", "suite_shares.py", "acceptance.sh"):
            (tests / name).write_text((REPO / "tests" / name).read_text())
        # The real runner, on this checkout: left to its default it would sweep the repository.
        (tests / "every_file.py").write_text(
            'import os, sys\nos.execv(sys.executable, [sys.executable, '
            f'{str(REPO / "tests/every_file.py")!r}, os.getcwd(), *sys.argv[2:]])\n')
        for name in (*STATIC_CHECKS, "gate_contract"):
            (tests / f"{name}.py").write_text("")
        (tests / "smoke.sh").write_text(smoke)
        files = {name: root / name for name in ("log", "failed", "ran", "only")}
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTKIT_", "AK_"))}
        env.update(HOME=str(root), ACME_LOG=str(files["log"]), ACME_FAILS=fails,
                   AK_FAILED=str(files["failed"]), AK_RAN=str(files["ran"]), AK_SHARD="1/1",
                   AK_CGROUP_FILE=str(root / "no-cgroup"),
                   AK_HOST_READINGS='{"cpu_pressure": 0, "free_mb": 4096}')
        env.update(extra)
        if only is not None:
            files["only"].write_text("".join(f"{test}\n" for test in only))
            env["AK_ONLY"] = str(files["only"])
        proc = subprocess.run([sys.executable, "tests/landing.py"], cwd=root, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=120)
        read = lambda path: path.read_text().splitlines() if path.exists() else []
        return proc, read(files["log"]), read(files["failed"]), read(files["ran"])

    def test_setup_stopping_before_a_listed_block_leaves_it_unstarted(self):
        listed = [f"tests/{STATIC_CHECKS[0]}.py", "tests/gate_contract.py", "tests/smoke.sh"]
        block = "tests/smoke.sh#beta"
        with tempfile.TemporaryDirectory() as tmp:
            for stop in ("3", ""):
                report = Path(tmp) / f"started{stop}"
                proc, _, _, _ = self.landing(only=[*listed, block], AK_STARTED=str(report),
                                              ACME_EXIT=stop)
                self.assertEqual(proc.returncode, int(stop or 0), proc.stdout + proc.stderr)
                seen = report.read_text().splitlines()
                self.assertTrue(set(listed) <= set(seen))
                self.assertEqual(block in seen, not stop)

    def test_a_failed_check_names_its_block_once(self):
        proc, log, failed, _ = self.landing(fails="beta")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(log, ["setup", "alpha", "beta", "beta", "gamma"])
        self.assertEqual(failed, ["tests/smoke.sh#beta"])

    def test_the_named_block_runs_alone_and_is_named_again(self):
        proc, log, failed, ran = self.landing(fails="beta", only=["tests/smoke.sh#beta"])
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(log, ["setup", "beta", "beta"])
        self.assertEqual((failed, ran), (["tests/smoke.sh#beta"], ["tests/smoke.sh#beta"]))

    def test_of_the_listed_blocks_only_the_failed_one_is_named(self):
        proc, log, failed, ran = self.landing(
            fails="beta", only=["tests/smoke.sh#alpha", "tests/smoke.sh#beta"])
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(log, ["setup", "alpha", "beta", "beta"])
        self.assertEqual(ran, ["tests/smoke.sh#alpha", "tests/smoke.sh#beta"])
        self.assertEqual(failed, ["tests/smoke.sh#beta"])

    def test_the_block_it_ended_in_is_named_as_what_it_runs_for(self):
        # beta's check fails and gamma ends the run, or as 7 and 7b, a group
        # (suite_shares.DEPENDENCIES): 7b where only 7 is listed, or 7 where only 7b is, which
        # 7b fails by, unless this smoke.sh has no 7b, or which ends the run green before 7b
        # starts.  A re-run of what failed and what never ran takes the block that ended it, and
        # listed whole, smoke.sh, which ran none after it; a failure in a block of a smoke.sh
        # listed whole is that block's.
        ended = SMOKE.replace("check gamma\n", "check gamma\nexit 7\n")
        grouped = ended.replace("# --- beta:", "# --- 7:").replace("# --- gamma:", "# --- 7b:")
        early = grouped.replace("check beta\ncheck beta\n", "check beta\nexit 7\n")
        lacking = early.replace("# --- 7b:", "# --- gamma:")
        green = grouped.replace("check beta\ncheck beta\n", "exit 0\n")
        whole, beta, gamma, seven, later = ("tests/smoke.sh", *(
            f"tests/smoke.sh#{name}" for name in ("beta", "gamma", "7", "7b")))
        for source, only, code, named in (
                (ended, [beta, gamma], 7, ([beta, gamma], [beta, gamma])),
                (ended, [whole, gamma], 7, ([beta, gamma, whole], [gamma, whole])),
                (grouped, [seven], 7, ([seven], [seven])),
                (grouped, [whole, later], 7, ([seven, later, whole], [later, whole])),
                (early, [later], 7, ([later], [later])),
                (lacking, [later], 7, ([seven], [])),
                (green, [later], 0, ([], []))):
            with self.subTest(only=only, code=code):
                proc, _, failed, ran = self.landing(fails="beta", only=only, smoke=source)
                self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
                self.assertEqual((failed, ran), named)

    def test_a_red_in_no_block_names_smoke_sh_whole(self):
        # A fourth share of three blocks owns none; a listed block that never started is no name.
        for fails, only, extra in (("setup", None, {"AK_SHARD": "4/4"}),
                                   ("", None, {"AK_SHARD": "4/4", "ACME_EXIT": "3"}),
                                   ("", ["tests/smoke.sh#alpha"], {"ACME_EXIT": "3"})):
            with self.subTest(fails=fails, only=only, **extra):
                proc, _, failed, _ = self.landing(fails=fails, only=only, **extra)
                self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertEqual(failed, ["tests/smoke.sh"])

    def test_a_red_before_any_block_names_the_shares_blocks(self):
        # Two shares split the three blocks: the first owns those its green run starts.
        _, owned, _, _ = self.landing(AK_SHARD="1/2")
        share = [f"tests/smoke.sh#{name}" for name in owned[1:]]
        proc, log, failed, _ = self.landing(AK_SHARD="1/2", ACME_EXIT="3")
        self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
        self.assertEqual((log, failed), (["setup"], share))
        proc, log, _, ran = self.landing(only=share)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual((log, ran), (owned, share))

    def test_a_red_no_check_named_names_each_listed_block_that_started(self):
        listed = ["tests/smoke.sh#alpha", "tests/smoke.sh#gamma"]
        # gate.run_suite's re-run of a red piece's named tests asks for no AK_RAN.
        for asked in ({}, {"AK_RAN": ""}):
            with self.subTest(**asked):
                proc, log, failed, ran = self.landing(only=listed, ACME_LATE_EXIT="3", **asked)
                self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
                self.assertEqual((log, failed), (["setup", "alpha", "gamma"], listed))
                self.assertEqual(ran, [] if asked else listed)

    def test_an_offline_check_names_its_block(self):
        ids = ["tests/smoke.sh#offline_slots", "tests/smoke.sh#offline_usage"]
        for only in (None, ids):
            with self.subTest(only=only):
                proc, _, failed, _ = self.landing(only=only, smoke=OFFLINE,
                                                  AGENTKIT_SMOKE_OFFLINE="1")
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertEqual(failed, ids[:1])


if __name__ == "__main__":
    unittest.main()
