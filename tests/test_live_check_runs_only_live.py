"""A live check runs only what needs the outside world, and the landing suite everything else.

tests/live.sh runs the checks tests/suite_shares.py's LIVE_CHECKS names, with their declared
dependencies and the shared setup; the landing suite runs every other check; so each check runs
in exactly one of the two, a landing even when started in the live mode.  Offline: smoke.sh is
read and chosen from as its entry chooses, and that entry runs, from tests/live.sh and
tests/landing.py, on a stand-in suite with a fixture per real check, in a temporary checkout.
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
import suite_shares as suite

SMOKE = (REPO / "tests/smoke.sh").read_text()
BLOCKS = suite.smoke_blocks(SMOKE)
NAMED = {name for name, _ in BLOCKS if name is not None}
# a check's verdict, or the labels a helper or a loop gives it: `ok "4b ...`, `skip_spent 4/4b`
VERDICT = re.compile(r'\b(?:ok|no|skip)\s+"(\d+[a-z]?)[\s:]')
LABELS = re.compile(r'\b(?:skip_checks|skip_unavailable|skip_spent|skip_refused|CHECKS=)\s*"?'
                    r'(\d+[a-z]?(?:/\d+[a-z]?)*)[\s":;]')


def labels(source):
    """Every check label a verdict in the source names."""
    found = set()
    for line in source.splitlines():
        found.update(VERDICT.findall(line))
        found.update(one for group in LABELS.findall(line) for one in group.split("/"))
    return found


class LiveCheckRunsOnlyLive(unittest.TestCase):
    def test_each_check_is_chosen_by_exactly_one_mode(self):
        live = set(suite.smoke_owners(BLOCKS, REPO, 1, live=True))
        landing = set(suite.smoke_owners(BLOCKS, REPO, 1))
        self.assertEqual(live, suite.LIVE_CHECKS)
        self.assertEqual(live & landing, set())
        self.assertEqual(live | landing, NAMED)
        # what a live check depends on runs beside it, never left to the landing suite alone
        for group in suite.DEPENDENCIES:
            if live & set(group):
                self.assertLessEqual(set(group), live, group)

    def test_every_check_label_runs_in_one_mode(self):
        live = labels(suite.smoke_source(SMOKE, REPO, (1, 1), live=True))
        landing = labels(suite.smoke_source(SMOKE, REPO, (1, 1)))
        # check 0 is the tmux guard every mode and piece runs before anything else
        self.assertEqual(live & landing, {"0"})
        self.assertEqual(live | landing, labels(SMOKE))
        # no check reads the mode itself, so none hides a live branch inside a landing check
        self.assertEqual([line for line in SMOKE.splitlines() if "AGENTKIT_SMOKE_LIVE" in line
                          and not line.lstrip().startswith("#")], [])

    def test_the_entry_runs_its_modes_checks_alone(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-live-only-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "tests").mkdir()
        for name in ("live.sh", "landing.py", "suite_shares.py", "acceptance.sh"):
            (root / "tests" / name).write_text((REPO / "tests" / name).read_text())
        # the landing's other parts, which pass saying nothing
        for name in (*suite.STATIC_CHECKS, "every_file", "gate_contract"):
            (root / "tests" / f"{name}.py").write_text("")
        # the real entry, setup and offline exit, then one fixture per real check that says it ran
        stub = SMOKE[:SMOKE.index('export PATH="$REPO/bin:$PATH"')]
        for first, end in (('if [ "${AGENTKIT_SMOKE_OFFLINE', "# --- offline_slots:"),
                           ("# --- shared offline result", "WORK=")):
            stub += SMOKE[SMOKE.index(first):SMOKE.index(f"\n{end}") + 1]
        stub += "".join(f"# --- {name}: fixture\necho 'ran {name}'\n" for name in sorted(NAMED))
        (root / "tests/smoke.sh").write_text(stub)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AK_", "AGENTKIT_"))}
        # a host where docker answers (`timeout -k 5 20 docker info` exits 0) runs check 52 too
        for fake in ("docker", "timeout"):
            (root / fake).write_text("#!/bin/sh\n")
            (root / fake).chmod(0o755)
        # each started in the live mode, which a landing leaves, as a live check the offline one
        env.update(HOME=str(root), PATH=f"{root}:{env['PATH']}", AGENTKIT_SMOKE_LIVE="1")
        ran = {}
        for command in (["env", "AGENTKIT_SMOKE_OFFLINE=1", "bash", "tests/live.sh"],
                        [sys.executable, "tests/landing.py"]):
            proc = subprocess.run(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            out = proc.stdout
            if command[-1] == "tests/landing.py":
                prefix = re.compile("".join(rf"\nPASS  tests/{re.escape(n)}\.py \(\d+(?:\.\d+)?s\)\n"
                                            for n in suite.STATIC_CHECKS)).match(out)
                self.assertIsNotNone(prefix, out)
                out = out[prefix.end():]
                suffix = re.compile(
                    r"\nPASS  tests/smoke\.sh \(\d+(?:\.\d+)?s\)\n"
                    r"\nPASS  tests/gate_contract\.py \(\d+(?:\.\d+)?s\)\n\Z").search(out)
                self.assertIsNotNone(suffix, out)
                out = out[:suffix.start()]
            ran[command[-1]] = [line.removeprefix("ran ") for line in out.splitlines()]
        self.assertCountEqual(ran["tests/live.sh"], suite.LIVE_CHECKS)
        self.assertCountEqual(ran["tests/landing.py"], NAMED - suite.LIVE_CHECKS)

    def test_landing_rule_reads_the_one_list(self):
        rule = " ".join((REPO / "tests/test_repo_suite.py").read_text().split())
        self.assertIn("(`LIVE_CHECKS` in `tests/suite_shares.py`, run by `tests/live.sh`)", rule)


if __name__ == "__main__":
    unittest.main()
