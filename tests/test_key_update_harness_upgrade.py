"""A real `ak update` upgrades a harness, gates it, and puts the old release back on a red gate.

This is how every seat's harness moves to a new release: ak runs the harness's `[update]
upgrade` command, then the acceptance gates (live, the fresh install), and keeps the new
release only when they pass.  The live gate runs with its model turns also on a host GitHub did
not say may push, as every Home here is: that host's tick checks new agentkit code without them
(tests/test_key_a_host_that_may_not_push_takes_what_passed.py), and only those turns catch a
harness that broke on it; a caller's exported AK_LIVE_NO_MODEL_CALLS=1, AK_ONLY or
AGENTKIT_SMOKE_OFFLINE=1 leaves none out.
On a red gate it reinstalls the release it started from with
`[update] revert` and says so; a reinstall that does not take is named with the command to run
by hand, since a broken revert leaves every seat on a broken harness.  A second red gate in a row
is kept for the tick to hand back, and a green one clears it.  While a seat is working, no
harness moves.  Black-box: the program `AK_BIN` names runs from outside through
tests/fixtures/akbin.py, with a fake `claude` that keeps its installed release in a file and the
gates stood in for by tests/fixtures/akgates.py, which keeps a live gate run without its model
turns (AK_LIVE_NO_MODEL_CALLS=1) as `live-no-model-calls`.
"""

import json
import re
import shlex
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akgates import Gates
from fixtures.akseat import Seat

OLD, NEW = "2.1.0", "2.2.0"
# What `claude install` does: `latest` puts the channel's release in, a version that one.  A
# flag file makes either refuse, as an installer that fails does.
CLAUDE = """#!/bin/sh
case "$1 $2" in
  "--version "*) cat {installed} ;;
  "install latest") [ -f {flags}/latest-fails ] && exit 1
                    echo "$npm_config_cache" >{flags}/cache; touch "$npm_config_cache/release" || exit 1
                    echo "{new} (Claude Code)" >{installed} ;;
  "install "*) [ -f {flags}/reinstall-fails ] && exit 1; echo "$2 (Claude Code)" >{installed} ;;
  *) echo "claude: not scripted in this test" >&2; exit 1 ;;
esac
"""
# smoke.sh as the real tests/live.sh starts it, keeping in HOME/selected the checks
# tests/suite_shares.py chose, run by this test's Python; NEW fails check 3, a model call,
# where it was chosen; the offline mode ends before any live check.  The fresh-install gate passes.
SUITE = """#!/bin/sh
case "$1" in
  */tests/smoke.sh)
    {python} "$(dirname "$1")/suite_shares.py" "$1" >"$HOME/selected" || exit 2
    [ "${{AGENTKIT_SMOKE_OFFLINE:-0}}" != 1 ] || exit 0
    if grep -qxF "SMOKE_BLOCK='tests/smoke.sh#3'" "$HOME/selected" &&
       grep -qF '{new} (Claude Code)' "$HOME/../claude-installed"; then
      exit 1
    fi ;;
  */tests/e2e-fresh.sh) true ;;
  *) exec /bin/bash "$@" ;;
esac
"""
# The fresh-install gate runs only on Linux; elsewhere the report says it was skipped.
GATES = ["live"] + (["e2e-fresh"] if sys.platform.startswith("linux") else [])


def claude(home):
    """A fake claude on OLD; the path of the file holding what it has installed."""
    installed = home.root / "claude-installed"
    installed.write_text(f"{OLD} (Claude Code)\n")
    home.fake("claude", CLAUDE.format(installed=shlex.quote(str(installed)),
                                      flags=shlex.quote(str(home.root)), new=NEW))
    return installed


class HarnessUpgrade(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        akconfig.write(self.home, ["opus"])
        self.installed = claude(self.home)
        self.gates = Gates(self.home)

    def update(self):
        done = self.home.ak("update", env={"AK_LIVE_NO_MODEL_CALLS": "1"}, timeout=120)
        return done.code, done.out + done.err

    def release(self):
        return self.installed.read_text().split()[0]

    def handed(self):
        """What the tick would hand back about claude's gate, or None."""
        path = self.home.path / ".agentkit/state/harness-gates/claude/handed"
        return json.loads(path.read_text()) if path.exists() else None

    def test_a_green_upgrade_runs_every_gate_and_keeps_the_new_release(self):
        code, said = self.update()
        self.assertEqual(code, 0, said)
        self.assertEqual(self.release(), NEW)
        self.assertEqual(self.gates.calls(), [(gate, "1") for gate in GATES])
        self.assertRegex(said, rf"(?m)^update: claude: upgraded\b.*{re.escape(NEW)}")
        cache = Path((self.home.root / "cache").read_text().strip())
        self.assertTrue(cache.is_absolute())
        self.assertFalse(cache.exists(), "the upgrade left its npm downloads behind")

    def test_each_red_gate_puts_the_old_release_back_and_says_so(self):
        for at, gate in enumerate(GATES):
            with self.subTest(gate):
                self.installed.write_text(f"{OLD} (Claude Code)\n")
                self.gates.reset()
                self.gates.exit(gate, 1)
                code, said = self.update()
                self.assertEqual(code, 1, said)
                self.assertEqual(self.release(), OLD)
                # the gates after a red one never run
                self.assertEqual(self.gates.ran(), GATES[:at + 1])
                self.assertRegex(said, rf"(?m)^update: claude: reverted\b.*{re.escape(OLD)}")

    def test_a_reinstall_that_does_not_take_names_the_command_to_run_by_hand(self):
        (self.home.root / "reinstall-fails").touch()
        self.gates.exit("live", 1)
        code, said = self.update()
        self.assertEqual(code, 1, said)
        self.assertEqual(self.release(), NEW)
        self.assertRegex(said, r"(?m)^update: claude: cannot revert\b.*"
                               rf"`claude install {re.escape(OLD)}` by hand")

    def test_an_upgrade_command_that_fails_runs_no_gate(self):
        (self.home.root / "latest-fails").touch()
        code, said = self.update()
        self.assertEqual(code, 1, said)
        self.assertEqual(self.release(), OLD)
        self.assertEqual(self.gates.ran(), [])
        self.assertRegex(said, r"\bclaude\b.*could not be upgraded")

    def test_a_second_red_gate_in_a_row_is_kept_to_hand_back_until_one_passes(self):
        self.gates.exit("live", 1)
        self.assertEqual(self.update()[0], 1)
        self.assertNotIn("line", self.handed() or {})     # one red can be the host's
        self.assertEqual(self.update()[0], 1)
        line = self.handed()["line"]
        self.assertIn("claude", line)
        self.assertIn("live", line)
        self.gates.reset()
        self.assertEqual(self.update()[0], 0)
        self.assertIsNone(self.handed())


class WhateverTheCallerExported(unittest.TestCase):
    def test_the_live_gate_runs_every_live_check(self):
        for exported in (False, True):
            with self.subTest(exported=exported), Home() as home:
                akconfig.write(home, ["opus"])
                installed = claude(home)
                home.fake("bash", SUITE.format(python=shlex.quote(sys.executable), new=NEW))
                only = home.path / "only"
                only.write_text("tests/smoke.sh#6f\n")     # a live check making no model call
                done = home.ak("update", env={"AK_ONLY": str(only), "AGENTKIT_SMOKE_OFFLINE": "1"}
                               if exported else {}, timeout=120)
                self.assertEqual(done.code, 1, done.out + done.err)
                self.assertEqual(installed.read_text().split()[0], OLD)
                self.assertIn("SMOKE_BLOCK='tests/smoke.sh#3'",
                              (home.path / "selected").read_text().splitlines())


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class WhileASeatWorks(unittest.TestCase):
    def test_no_harness_moves_until_the_seat_is_done(self):
        with Home() as home:
            akconfig.write(home, ["opus"])
            installed = claude(home)
            gates = Gates(home)
            seat = Seat(home, "acme", screen="claude-working-pane.txt")
            # a look at the seats, as the menu and the tick take, before the update reads them
            self.assertEqual(home.ak("orch", "list").code, 0)
            done = home.ak("update", timeout=120)
            self.assertEqual(done.code, 0, done.err)
            self.assertIn("1 sessions are working (acme)", done.out + done.err)
            self.assertEqual((installed.read_text().split()[0], gates.ran()), (OLD, []))
            seat.show("claude-prompt-pane.txt")
            self.assertEqual(home.ak("orch", "list").code, 0)
            done = home.ak("update", timeout=120)
            self.assertEqual(done.code, 0, done.err)
            self.assertEqual((installed.read_text().split()[0], gates.ran()), (NEW, GATES))


if __name__ == "__main__":
    unittest.main()
