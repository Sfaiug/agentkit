"""A version is installed on a bare machine before it goes live, where docker answers.

tests/live.sh holds check 52, which starts tests/bare-install.sh before the other live checks and
passes or fails at the shared result as it exits, run in the checkout with the docker config of
the HOME the run started in, only where `docker` and `timeout` are on PATH and
`timeout -k 5 20 docker info` exits 0, asked once as the run chooses its checks.  Anywhere else it
leaves 52 out by name, as AK_LIVE_NO_MODEL_CALLS=1 leaves the model calls, no skip, so the run
passes under AGENTKIT_ACCEPTANCE_REQUIRED=1.  A failed 52 is named in the file AK_LIVE_FAILED
names.  However the run ends, its sandbox settles only once the install has.  Offline: the entry
runs on a stand-in suite, the real sandbox and its trap, 52's real block, a fixture per other
check and the real shared result, in a temporary checkout whose bare-install.sh, retention, host,
and the PATH's docker and timeout, are fakes that say what they did.
"""

from contextlib import ExitStack, contextmanager
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
import suite_shares as suite

SMOKE = (REPO / "tests/smoke.sh").read_text()
BLOCKS = suite.smoke_blocks(SMOKE)
ENTRY = SMOKE[:SMOKE.index('export PATH="$REPO/bin:$PATH"')]
SANDBOX = SMOKE[SMOKE.index('WORK="$HOME/.agentkit/tmp/'):SMOKE.index("# --- the suite's own tmux")]
RESULT = SMOKE[SMOKE.index("# --- shared result"):]
# The install says it ran, and where RELEASE names a pipe says on UP's that it started and takes
# its verdict from it; KILLED is the kernel killing it.
INSTALLER = '''echo "bare-install $PWD $DOCKER_CONFIG" >>"$CALLS"
[ -z "${RELEASE:-}" ] || { echo up >&"$UP"; read -r VERDICT <&"$RELEASE"; }
echo installed >>"$EVENTS"; echo "the installer's log"
[ "$VERDICT" != KILLED ] || kill -9 $$
[ "$VERDICT" = PASS ]
'''
FAKES = {
    "agentkit/__init__.py": "",     # else an installed agentkit would come before these
    "agentkit/retention.py":
        'import os, sys\nopen(os.environ["EVENTS"], "a").write(sys.argv[1] + "\\n")\n',
    # a count of the kernel's memory kills that differs each time it is read
    "agentkit/host.py":
        "import os\nprocess_cgroup = str\n_oom_kill_count = lambda _: os.getpid()\n",
    "tests/bare-install.sh": INSTALLER,
}
PROBE, INFO = "timeout -k 5 20 docker info", "docker info"
INSTALL = "bare-install {root} {root}/.docker"
DOCKER = {"docker": "exit 0", "timeout": 'shift 3; exec "$@"'}     # docker answers, in time
# a host: what its docker and timeout do, none where it has none; whether the run makes no model
# calls; the calls made; 52's verdict, as bare-install.sh exits, None where the run leaves it out
HOSTS = (
    ("docker answers", DOCKER, False, [PROBE, INFO, INSTALL], "PASS"),
    ("bash in POSIX mode", DOCKER, False, [PROBE, INFO, INSTALL], "PASS", {"POSIXLY_CORRECT": "1"}),
    ("the install fails", DOCKER, False, [PROBE, INFO, INSTALL], "FAIL"),
    ("no model calls", DOCKER, True, [PROBE, INFO, INSTALL], "PASS"),
    ("no docker", {"timeout": "exit 0"}, False, [], None),
    ("no timeout", {"docker": "exit 0"}, False, [], None),
    ("docker info exits 1", {**DOCKER, "docker": "exit 1"}, False, [PROBE, INFO], None),
    ("docker info runs out of time", {**DOCKER, "timeout": "exit 124"}, False, [PROBE], None),
    ("no docker, no model calls", {"timeout": "exit 0"}, True, [], None),
)
VERDICTS = r"(?m)^(PASS|FAIL|SKIP)  (\w+)"
LOG_LIMIT = 1 << 20     # bounded snapshot of a log file: handles noisy stderr without unbounded reads


class BareInstallIsALiveCheck(unittest.TestCase):
    def setUp(self):
        # what the caller's shell setup would do, were any stand-in process to run it
        caller = tempfile.TemporaryDirectory(prefix=".ak-test-caller-", dir=REPO)
        self.addCleanup(caller.cleanup)
        hook, hooked = Path(caller.name, "hook"), Path(caller.name, "hooked")
        hook.write_text(f"echo \"$0\" >>'{hooked}'\n")
        self.enterContext(patch.dict(os.environ, BASH_ENV=str(hook)))
        self.addCleanup(lambda: self.assertFalse(hooked.exists(), "the caller's BASH_ENV ran"))

    def stand_in(self, stack, fakes, no_model_calls, other="ok '2'", first=""):
        """The stand-in checkout, whose checks follow `first` and whose check 2 is `other`, and the
        whole private environment it runs in."""
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(
            prefix=".ak-test-bare-", dir=REPO)))
        for name in ("tests", "agentkit", "bin"):
            (root / name).mkdir()
        for name in ("live.sh", "suite_shares.py", "acceptance.sh"):
            shutil.copy(REPO / "tests" / name, root / "tests")
        for name, text in FAKES.items():
            (root / name).write_text(text)
        # the real entry and sandbox, HOME then the sandbox's own as smoke_home makes it, a fixture
        # per real check but 52, whose block is the real one, and the real shared result
        stub = ENTRY + SANDBOX + ('HOME="$WORK/home"; mkdir -p "$HOME"\n'
                                  '. "$REPO/tests/acceptance.sh"\n') + first
        stub += "".join(body if name == "52" else
                        f"# --- {name}: fixture\n{other if name == '2' else f'ok {name!r}'}\n"
                        for name, body in BLOCKS if name is not None)
        (root / "tests/smoke.sh").write_text(stub + RESULT)
        # a PATH of the tools the stand-in runs, and of this host's fakes
        tools = root / "bin"
        for tool in ("bash", "cat", "date", "dirname", "mkdir", "mv", "rm"):
            (tools / tool).symlink_to(shutil.which(tool))
        (tools / "python3").symlink_to(sys.executable)
        for fake, does in fakes.items():
            (tools / fake).write_text(f'#!/bin/sh\necho "{fake} $*" >>"$CALLS"; {does}\n')
            (tools / fake).chmod(0o755)
        for name in ("calls", "events", "smoke-failed"):
            (root / name).touch()
        # BARE_INSTALL_* and SMOKE_RC in the environment must never be inherited by smoke.sh
        return root, {"HOME": str(root), "PATH": str(tools), "CALLS": str(root / "calls"),
                      "EVENTS": str(root / "events"), "AK_LIVE_FAILED": str(root / "failed"),
                      "AK_SMOKE_FAILED": str(root / "smoke-failed"),
                      "AGENTKIT_ACCEPTANCE_REQUIRED": "1",
                      "AK_LIVE_NO_MODEL_CALLS": str(int(no_model_calls)),
                      "BARE_INSTALL_PID": "999999", "BARE_INSTALL_BLOCK": "tests/smoke.sh#52",
                      "BARE_INSTALL_SIGNAL": "TERM", "SMOKE_RC": "99"}

    @contextmanager
    def start(self, root, env, pass_fds=()):
        """tests/live.sh, from tests/ so 52 must find the checkout itself, in a process group led by
        a `cat` of the stand-in's own: no shell, nothing of the caller's.  Stdout and stderr go to
        separate files in `root`.  Cleanup signals the group while the anchor is still unreaped (so
        its PGID cannot be reused), then reaps bash and last the anchor."""
        out_path, err_path = root / "stdout", root / "stderr"
        with ExitStack() as stack:
            anchor = stack.enter_context(subprocess.Popen(
                [root / "bin/cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, cwd=root, env=env, process_group=0))
            try:
                with out_path.open("wb") as out, err_path.open("wb") as err:
                    proc = stack.enter_context(subprocess.Popen(
                        [root / "bin/bash", "live.sh"], stdin=subprocess.DEVNULL, stdout=out,
                        stderr=err, cwd=root / "tests", env=env, pass_fds=pass_fds,
                        process_group=anchor.pid))
                yield proc, out_path, err_path
            finally:
                try:
                    os.killpg(anchor.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def snapshot(self, path):
        with path.open("rb") as fh:
            data = fh.read(LOG_LIMIT + 1)
        self.assertLessEqual(len(data), LOG_LIMIT, f"{path.name} exceeded {LOG_LIMIT} bytes")
        return data.decode(errors="replace")

    @staticmethod
    def pipe(stack):
        r, w = os.pipe()
        stack.callback(os.close, r)
        stack.callback(os.close, w)
        return r, w

    def logs(self, out, err):
        stdout, stderr = self.snapshot(out), self.snapshot(err)
        self.assertEqual(re.findall(VERDICTS, stderr), [], stderr)
        return stdout, stderr

    def test_a_live_run_holds_52_where_docker_answers(self):
        for host, fakes, no_model_calls, calls, verdict, *settings in HOSTS:
            with self.subTest(host), ExitStack() as stack:
                root, env = self.stand_in(stack, fakes, no_model_calls)
                env.update(*settings, VERDICT=str(verdict))
                with self.start(root, env) as (proc, out_p, err_p):
                    rc = proc.wait(timeout=60)
                    out, err = self.logs(out_p, err_p)
                self.assertEqual(rc, int(verdict == "FAIL"), out + err)
                self.assertEqual((root / "calls").read_text().splitlines(),
                                 [call.format(root=root) for call in calls])
                # every verdict printed on stdout, a skip's too, each check's once, none on stderr
                ran = sorted(re.findall(VERDICTS, out))
                held = suite.LIVE_CHECKS - {"52"} - (suite.MODEL_CALLS if no_model_calls else set())
                want = [("PASS", name) for name in held] + ([(verdict, "52")] if verdict else [])
                self.assertEqual(ran, sorted(want), out + err)
                self.assertIn(", 0 skipped", out)
                failed = ["52"] if verdict == "FAIL" else []
                self.assertEqual((root / "failed").read_text().split(), failed)
                self.assertEqual((root / "events").read_text().split(),
                                 ["begin", *(["installed"] if verdict else []), "settle"])

    def test_the_install_and_the_other_live_checks_overlap(self):
        # A two-way barrier: 2 ends only once the install has started, and the install only as the
        # test lets it, once the run waits for it.  However the run ends, it waits for the install,
        # not for a job of another check (even one retaining stderr), and only then settles.
        held = suite.LIVE_CHECKS - {"52"}
        live_order = [name for name, _ in BLOCKS if name in held]
        before_2 = live_order[:live_order.index("2")]
        # the first command after the launch, before its PID is kept, finds the run stopped
        at_launch = """trap '[ "$!" = "$OTHER" ] || { trap - DEBUG; kill -TERM $$; }' DEBUG\n"""
        # Bash traces the first EXIT command in the enclosing eval, before it saves $?.
        trace = """PS4='+ $(if [[ %s && ! -e "$EVENTS.sig" ]]; then
            : >"$EVENTS.sig"; kill -HUP $$; kill -INT $$; kill -TERM $$; fi) '; set -x"""
        sig_in_exit = trace % r"$BASH_COMMAND == eval\ *"
        # A shell error or TERM can bypass both an explicit exit and errexit.
        after_status = trace % "-n $SMOKE_RC"
        # None for the failed checks means an early exit, with another TERM during cleanup.
        for case, other, seen, verdict, code, failed, *first in (
                ("both pass", "ok '2'", held, "PASS", 0, []),
                ("both fail", "no '2 acme'", held, "FAIL", 1, ["2", "52"]),
                ("the kernel kills the install", "ok '2'", held, "KILLED", 137, ["52"]),
                ("a check exits early", f"set -e; {sig_in_exit}; exit 7", before_2, "FAIL", 7, None),
                ("errexit", f"set -e; {sig_in_exit}; (exit 7)", before_2, "FAIL", 7, None),
                ("nounset", f'{after_status}; : "$ACME_NOT_SET"', before_2, "FAIL", 1, None),
                ("TERM", f"{after_status}; kill -TERM $$", before_2, "FAIL", -signal.SIGTERM, None),
                ("the run is stopped during a check", "stalled", before_2, "PASS",
                 -signal.SIGTERM, None),
                ("the run is stopped at join", f"{sig_in_exit}; ok '2'", held, "PASS",
                 -signal.SIGTERM, None),
                ("the run is stopped at the launch", "", (), "PASS", -signal.SIGTERM, None,
                 sig_in_exit + "\n" + at_launch)):
            with self.subTest(case), ExitStack() as stack:
                up, release, never, waited = (self.pipe(stack) for _ in range(4))
                if other == "stalled":
                    other = f"bash -c 'kill -TERM $PPID; read -r _ <&{never[0]}'"
                setup = (f'wait() {{ echo "acme waits"; echo >&{waited[1]}; builtin wait "$@"; }}\n'
                         # Another check's job holds stdout and stderr until group cleanup.
                         f"read -r _ <&{never[0]} & OTHER=$!\n")
                root, env = self.stand_in(stack, DOCKER, False, f"read -r _ <&{up[0]}; {other}",
                                          setup + "".join(first))
                env.update(UP=str(up[1]), RELEASE=str(release[0]), DOCKER_CONFIG="/acme/docker")
                proc, out_p, err_p = stack.enter_context(self.start(
                    root, env, pass_fds=(*up, release[0], never[0], waited[1])))
                if not select.select([waited[0]], [], [], 10)[0] or not os.read(waited[0], 1):
                    self.fail("never reached wait:\n" + "".join(self.logs(out_p, err_p)))
                self.assertRaises(subprocess.TimeoutExpired, proc.wait, 0.5)
                held_out, _ = self.logs(out_p, err_p)
                if failed is None:      # by now inside the wait, which the signal would cut short
                    proc.terminate()
                    self.assertRaises(subprocess.TimeoutExpired, proc.wait, 0.5)
                # nothing yet but the expected checks' verdicts: no 52, no stderr verdicts, no settle
                self.assertEqual([line for line in held_out.splitlines()
                                  if not re.match(VERDICTS, line)], ["acme waits"])
                self.assertTrue(held_out.endswith("acme waits\n"), held_out)
                want_held = sorted((("FAIL" if n in (failed or ()) else "PASS"), n) for n in seen)
                self.assertEqual(sorted(re.findall(VERDICTS, held_out)), want_held, held_out)
                self.assertFalse((root / "failed").exists(), held_out)
                self.assertEqual((root / "events").read_text().split(), ["begin"])
                os.write(release[1], f"{verdict}\n".encode())
                rc = proc.wait(timeout=30)
                final_out, final_err = self.logs(out_p, err_p)
                self.assertEqual(rc, code, final_out + final_err)
                self.assertTrue(final_out.startswith(held_out), final_out)
                after = final_out[len(held_out):]
                self.assertEqual((root / "calls").read_text().splitlines(),
                                 [PROBE, INFO, f"bare-install {root} /acme/docker"])
                self.assertEqual((root / "events").read_text().split(),
                                 ["begin", "installed", "settle"])
                if first or sig_in_exit in other or after_status in other:
                    self.assertTrue((root / "events.sig").exists())
                if failed is None:
                    self.assertEqual(re.findall(VERDICTS, after), [], after)
                    self.assertFalse((root / "failed").exists(), after)
                    continue
                # 52's verdict is the next line and the only remaining verdict, counted beside 2's
                verdict_52 = "FAIL" if "52" in failed else "PASS"
                self.assertTrue(after.startswith(f"{verdict_52}  52 "), after)
                self.assertEqual(re.findall(VERDICTS, after), [(verdict_52, "52")], after)
                passed = len(held) + 1 - len(failed)
                self.assertIn(f"\n{passed} passed, {len(failed)} failed, 0 skipped\n", after)
                self.assertEqual((root / "failed").read_text().split(), failed)
                self.assertEqual((root / "smoke-failed").read_text().split(),
                                 [f"tests/smoke.sh#{name}" for name in failed])
                self.assertEqual("the installer's log" in after, "52" in failed)


if __name__ == "__main__":
    unittest.main()
