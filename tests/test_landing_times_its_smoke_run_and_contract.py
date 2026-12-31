"""tests/landing.py prints `PASS  tests/smoke.sh (<seconds>s)` and
`PASS  tests/gate_contract.py (<seconds>s)` on lines of their own when it ran each check as itself
and it passed, and none when it failed, a later share or AK_ONLY left it out, or smoke.sh ran only
for listed blocks; a closed stdout ends nothing early, and keeping those times lets a round's
quick set pick an edited `tests/smoke.sh`. Offline: stand-in checks and a Sandbox checkout."""

import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from agentkit import gitcall, round_tests, suite_times
from fixtures.sandbox import Sandbox
from suite_shares import SETUP, SMOKE, STATIC_CHECKS

CONTRACT = "tests/gate_contract.py"


def stand_ins(root, bodies=None, smoke="true\n"):
    """Populate `root/tests/` with stand-in static, file, contract and smoke checks."""
    tests = root / "tests"
    tests.mkdir(exist_ok=True)
    for name in (*STATIC_CHECKS, "every_file", "gate_contract"):
        (tests / f"{name}.py").write_text((bodies or {}).get(name, ""))
    (tests / "smoke.sh").write_text(smoke)


def run_landing(root, only=None, shard="1/2", stdout=subprocess.PIPE, **extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENTKIT_", "AK_"))}
    env.update(AK_SHARD=shard, **extra)
    if only is not None:
        (root / "only").write_text("\n".join(only) + "\n")
        env["AK_ONLY"] = str(root / "only")
    proc = subprocess.run([sys.executable, str(REPO / "tests/landing.py")], cwd=root, env=env,
                          stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.PIPE,
                          timeout=60)
    passed = [m[1] for line in (proc.stdout or b"").split(b"\n")
              if (m := suite_times.PASSED.match(line.decode(errors="replace")))]
    return proc, passed


class LandingTimesItsSmokeRunAndContract(unittest.TestCase):
    def landing(self, bodies=None, smoke="true\n", only=None, shard="1/2",
                stdout=subprocess.PIPE, **extra):
        self.root = Path(self.enterContext(
            tempfile.TemporaryDirectory(prefix=".ak-test-smoke-contract-times-", dir=REPO)))
        stand_ins(self.root, bodies, smoke)
        return run_landing(self.root, only=only, shard=shard, stdout=stdout, **extra)

    def test_passing_smoke_and_contract_print_one_pass_line_even_without_trailing_newline(self):
        bodies = {"gate_contract": 'import sys; sys.stdout.write("contract-end")\n'}
        smoke = "printf 'end'\n"
        first_expected = [*(f"tests/{n}.py" for n in STATIC_CHECKS), SMOKE, CONTRACT]
        for shard, expected, ran_contract in (("1/1", first_expected, True),
                                              ("1/2", first_expected, True),
                                              ("2/2", [SMOKE], False),
                                              ("3/3", [SMOKE], False)):
            with self.subTest(shard=shard):
                proc, passed = self.landing(bodies, smoke=smoke, shard=shard)
                self.assertEqual((proc.returncode, passed, b"contract-end" in proc.stdout),
                                 (0, expected, ran_contract), proc.stdout + proc.stderr)

    def test_failing_smoke_or_contract_prints_no_pass_line(self):
        static = [f"tests/{n}.py" for n in STATIC_CHECKS]
        read = lambda name: sorted((self.root / name).read_text().splitlines()) \
            if (self.root / name).exists() else []
        proc, passed = self.landing(smoke=SETUP + "exit 1\n", shard="1/2")
        self.assertEqual((proc.returncode, passed), (1, [*static, CONTRACT]),
                         proc.stdout + proc.stderr)
        proc, passed = self.landing({"gate_contract": "raise SystemExit(1)\n"}, shard="1/2",
                                    AK_FAILED="f", AK_RAN="r")
        self.assertEqual((proc.returncode, passed, read("f"), read("r")),
                         (1, [*static, SMOKE], [CONTRACT], []), proc.stdout + proc.stderr)
        proc, passed = self.landing(smoke=SETUP + "exit 1\n", shard="2/2")
        self.assertEqual((proc.returncode, passed), (1, []), proc.stdout + proc.stderr)
        proc, passed = self.landing({"gate_contract": "raise SystemExit(1)\n"}, shard="2/2",
                                    AK_FAILED="f", AK_RAN="r")
        self.assertEqual((proc.returncode, passed, read("f"), read("r")),
                         (0, [SMOKE], [], []), proc.stdout + proc.stderr)

    def test_ak_only_prints_a_pass_line_only_for_each_check_run_as_itself(self):
        static = f"tests/{STATIC_CHECKS[0]}.py"
        for only, expected in (([SMOKE], [SMOKE]),
                               ([CONTRACT], [CONTRACT]),
                               ([SMOKE, CONTRACT], [SMOKE, CONTRACT]),
                               ([static], [static]),
                               ([f"{SMOKE}#alpha"], []),
                               ([f"{SMOKE}#alpha", CONTRACT], [CONTRACT]),
                               ([SMOKE, f"{SMOKE}#alpha"], [SMOKE])):
            with self.subTest(only=only):
                proc, passed = self.landing(smoke="printf 'block'\n", only=only)
                self.assertEqual((proc.returncode, passed), (0, expected), proc.stdout + proc.stderr)
        read = lambda name: sorted((self.root / name).read_text().splitlines()) \
            if (self.root / name).exists() else []
        for shard in ("1/1", "1/3", "2/3"):
            with self.subTest(shard=shard, listed=CONTRACT):
                proc, passed = self.landing({"gate_contract": 'print("contract")\n'},
                                            shard=shard, only=[CONTRACT], AK_RAN="r", AK_FAILED="f")
                self.assertEqual((proc.returncode, passed, b"contract" in proc.stdout,
                                  read("r"), read("f")),
                                 (0, [CONTRACT], True, [CONTRACT], []), proc.stdout + proc.stderr)
                proc, passed = self.landing({"gate_contract": "raise SystemExit(7)\n"},
                                            shard=shard, only=[CONTRACT], AK_RAN="r", AK_FAILED="f")
                self.assertEqual((proc.returncode, passed, read("r"), read("f")),
                                 (7, [], [CONTRACT], [CONTRACT]), proc.stdout + proc.stderr)
            with self.subTest(shard=shard, listed=SMOKE):
                proc, passed = self.landing({"gate_contract": "raise SystemExit(7)\n"},
                                            shard=shard, only=[SMOKE], AK_RAN="r", AK_FAILED="f")
                self.assertEqual((proc.returncode, passed, read("r"), read("f")),
                                 (0, [SMOKE], [SMOKE], []), proc.stdout + proc.stderr)

    def test_later_share_closes_files_stdin_without_running_contract(self):
        bodies = {"gate_contract": "import time; time.sleep(60)\n",
                  "every_file": 'import sys; sys.stdin.read(); print("files done")\n'}
        proc, passed = self.landing(bodies, shard="2/3")
        self.assertEqual((proc.returncode, passed, b"files done" in proc.stdout),
                         (0, [SMOKE], True), proc.stdout + proc.stderr)
        proc, _ = self.landing(
            {"every_file": "import os, signal; os.kill(os.getpid(), signal.SIGKILL)\n"},
            shard="2/3")
        self.assertEqual(proc.returncode, 128 + signal.SIGKILL, proc.stdout + proc.stderr)

    def test_closed_stdout_ends_nothing_early(self):
        cases = (
            ({"every_file": 'print("files done")\n', "gate_contract": 'print("contract done")\n'},
             "true\n", [SMOKE, CONTRACT], 0, [], [CONTRACT, SMOKE]),
            ({"every_file": 'print("files done")\n',
              "gate_contract": 'print("contract failed")\nraise SystemExit(7)\n'},
             "true\n", [SMOKE, CONTRACT], 7, [CONTRACT], [CONTRACT, SMOKE]),
            ({"every_file": 'print("files failed")\nraise SystemExit(7)\n',
              "gate_contract": 'print("contract done")\n'},
             "true\n", [CONTRACT], 7, [], [CONTRACT]),
        )
        for bodies, smoke, only, code, failed, ran in cases:
            with self.subTest(only=only, code=code):
                r, w = os.pipe()
                os.close(r)
                with os.fdopen(w, "wb") as closed:
                    proc, _ = self.landing(bodies, smoke=smoke, only=only, stdout=closed,
                                           AK_FAILED="f", AK_RAN="r")
                read = lambda name: sorted((self.root / name).read_text().splitlines()) \
                    if (self.root / name).exists() else []
                self.assertEqual((proc.returncode, read("f"), read("r")),
                                 (code, failed, ran), proc.stderr)

    def test_full_stdout_fails_on_buffered_output_but_not_on_silent_timing_lines(self):
        for shard, bodies in (("2/2", {"every_file": 'print("files done")\n'}),
                              ("1/2", {"gate_contract": 'print("contract done")\n'})):
            with self.subTest(shard=shard, buffered=list(bodies)), open("/dev/full", "wb") as full:
                proc, _ = self.landing(bodies, shard=shard, stdout=full)
                self.assertNotEqual(proc.returncode, 0, proc.stderr)
        static, red = (f"tests/{name}.py" for name in STATIC_CHECKS[:2])
        for only, bodies, failed in (
                ([static, red], {STATIC_CHECKS[1]: "raise SystemExit(7)\n"}, [red]),
                ([SMOKE, CONTRACT], {"gate_contract": "raise SystemExit(7)\n"}, [CONTRACT]),
                ([CONTRACT], {"every_file": "raise SystemExit(7)\n"}, [])):
            with self.subTest(only=only), open("/dev/full", "wb") as full:
                proc, _ = self.landing(bodies, only=only, stdout=full, AK_RAN="r", AK_FAILED="f")
                read = lambda name: sorted((self.root / name).read_text().splitlines()) \
                    if (self.root / name).exists() else []
                self.assertEqual((proc.returncode, read("r"), read("f")),
                                 (7, sorted(only), failed), proc.stderr)


class QuickSetPicksTimedSmokeAndContract(Sandbox):
    def test_round_tests_chosen_hands_edited_smoke_sh_from_landing_output(self):
        repo = self.root / "acme"
        repo.mkdir()
        suite_line = ': "$AK_SHARD"; python3 tests/landing.py'
        (repo / "AGENTS.md").write_text(f"---\ntests: {suite_line}\n---\n")
        stand_ins(repo, smoke="true\n")
        gitcall.git(repo, "init", "-q")
        gitcall.git(repo, "add", ".")
        gitcall.git(repo, "-c", "user.name=Acme", "-c", "user.email=acme@localhost", "commit",
                    "-qm", "base")
        base = gitcall.git(repo, "rev-parse", "HEAD")

        proc, _ = run_landing(repo, shard="2/2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        log = self.root / "landing-2.log"
        log.write_bytes(proc.stdout)
        suite_times.keep(repo, log)
        self.assertEqual(sorted(suite_times.read(suite_times.handed(repo))), [SMOKE])

        proc, _ = run_landing(repo, shard="1/2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        log = self.root / "landing.log"
        log.write_bytes(proc.stdout)
        suite_times.keep(repo, log)
        times = suite_times.read(suite_times.handed(repo))
        self.assertEqual(sorted(times),
                         sorted([*(f"tests/{n}.py" for n in STATIC_CHECKS), CONTRACT, SMOKE]))

        (repo / SMOKE).write_text("true # edited\n")
        gitcall.git(repo, "add", SMOKE)
        gitcall.git(repo, "-c", "user.name=Acme", "-c", "user.email=acme@localhost", "commit",
                    "-qm", "edit smoke")
        lp = SimpleNamespace(wt=repo, state={"repo": str(self.root / "origin/acme"),
                                             "worktree": str(repo), "target_sha": base},
                             scratch=False, upstream="HEAD", base_sha=base)
        line, picked = round_tests.chosen(lp)
        self.assertEqual((line, picked[0]), (suite_line, SMOKE))
        self.assertCountEqual(picked, times)

        (repo / CONTRACT).write_text("# edited\n")
        gitcall.git(repo, "add", CONTRACT)
        gitcall.git(repo, "-c", "user.name=Acme", "-c", "user.email=acme@localhost", "commit",
                    "-qm", "edit contract")
        line, picked = round_tests.chosen(lp)
        self.assertEqual((line, picked[:2]), (suite_line, [CONTRACT, SMOKE]))
        self.assertCountEqual(picked, times)


if __name__ == "__main__":
    unittest.main()
