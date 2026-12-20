"""A whole landing check green as the lander reads it keeps, on each command's cost, how long
that command took (`gate.green_seconds`): its own last go, a wait for a turn aside, as one asked
for again after its suite said busy.  One the lander finds red keeps the length as it was,
though its suite passed: on a checkout it changed, or with a new test file over the piece
target; so does a piece alone.  Each green price names the Git store that measured it when known.
Black-box: test_key_a_line_waits_for_company_by_its_own_checks_length.

In-process: `land._check` on a scratch checkout of test_landing_red_on_the_tip_pauses's
repository, a green length of 40 minutes on record before; where lengths are read, the clock
stands still but for each command's box and each turn asked for again.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.clock import Clock
import test_lander as fixture
import test_landing_red_on_the_tip_pauses as tip
from test_suite_on_a_helper import Turn
from agentkit import gate, gitcall, land, record, verification_admission, worker

KEPT = 40 * 60
QUEUED = 3600       # a turn asked for again after the first
SLOW = 'case "$AK_SHARD" in 1/*) echo "PASS  test_new.py (900s)";; esac'
SUITE, REWRITTEN, ONCE = "printf suite", "printf rewritten", "printf once"


class ALandingCheckKeepsEachCommandsGreenLength(unittest.TestCase):
    # that test's repository, through its class: its tests are not this file's
    setUp, prepare, commit, check, declare = (
        vars(tip.RedOnTheTip)[name] for name in ("setUp", "prepare", "commit", "check", "declare"))

    def checked(self, suite, commands=None, *, once="true", shard=None, files=None):
        """Whether the lander's check passes a member adding `files`, its task's once command
        `once`, where the target declares `suite`, and each command's green length after: the
        member's landing checks, or `commands`, each with KEPT on record before."""
        self.declare(suite)
        directory = fixture.Lander.member(self, "first", 1, once=once, **(files or {}))
        state = record.read_state(directory)
        with ExitStack() as opened, patch.object(gate, "derived_heavy_limit", return_value=3):
            checkout, error = land._scratch(self.repo, state["review"]["head_sha"], opened)
            self.assertFalse(error)
            commands = commands or list(land._landing_checks(directory, state, checkout,
                                                             self.base))
            gate.checked_green(self.repo, dict.fromkeys(commands, (KEPT, 0)))
            ok = land._check(directory, state, checkout, commands, directory / "check.log",
                             lambda _: None, suite=suite, shard=shard)[0]
        return ok, {command: gate.green_seconds(command, self.repo) for command in commands}

    def test_each_command_keeps_its_own_last_go_its_waits_for_a_turn_aside(self):
        took, tick, turns = {SUITE: 120, REWRITTEN: 240, ONCE: 2400}, [0], []
        clock = Clock(lambda _seconds: None)
        clock.monotonic = lambda: tick[0]

        def box(argv, *_args, **_kw):
            if argv[-1] == SUITE and len(turns) < 2:    # busy on its first go
                return gate.SUITE_BUSY, "", False
            tick[0] += took[argv[-1]]
            return 0, "", False

        def turn(*_args, context=None, **_kw):
            tick[0] += QUEUED if turns else 0
            turns.append(Turn(1))
            turns[-1].context = context
            return turns[-1]

        with patch.object(worker, "boxed", side_effect=box), \
                patch.object(gate, "_acquire_gate_turn", side_effect=turn), \
                patch.object(land, "time", clock), patch.object(gate, "time", clock):
            self.assertEqual(self.checked(SUITE, once=ONCE, files={
                "AGENTS.md": f"---\ntests: {REWRITTEN}\n---\n"}), (True, took))
        self.assertEqual(len(turns), 2)

    def test_a_check_on_a_checkout_its_suite_changed_keeps_the_length(self):
        suite = "printf more >> base.txt"
        self.assertEqual(self.checked(suite, [suite]), (False, {suite: KEPT}))

    def test_a_check_refused_for_a_slow_new_test_keeps_the_length(self):
        self.assertEqual(self.checked(SLOW, [SLOW], files={"test_new.py": "x\n"}),
                         (False, {SLOW: KEPT}))

    def test_a_piece_alone_keeps_the_length(self):
        suite = ': "$AK_SHARD"; true'
        self.assertEqual(self.checked(suite, [suite], shard="1/2"), (True, {suite: KEPT}))

    def kept(self, command=SUITE):
        cost = gate.read_suite_cost(gate.suite_cost(command, self.repo, None)[0])
        return cost["green_seconds"], cost["green_cpus"], cost["green_source"]

    def test_a_linked_worktree_names_the_main_store_until_a_green_write_cannot(self):
        with ExitStack() as opened:
            linked = land._scratch(self.repo, self.base, opened)[0]
            gate.checked_green(linked, dict.fromkeys((SUITE, ONCE), (6, 12)))
            seconds, cpus, source = self.kept()
            self.assertEqual((seconds, cpus), (6, 2))
            self.assertRegex(source, "^[0-9a-f]{64}$")
            self.assertEqual(verification_admission.source(self.repo, SUITE, seconds, cpus),
                             source)
            gate.write_suite_cost(gate.suite_cost(ONCE, self.repo, None)[0], {"cpus": 7})
            gate.inherit_suite_cost(SUITE, ONCE, self.repo)
            self.assertEqual(self.kept(), (6, 2, source))
            self.assertEqual(gate.suite_cost(SUITE, self.repo, None)[1], 7)
            self.assertEqual(self.kept(ONCE), (6, 2, verification_admission.source(
                self.repo, ONCE, seconds, cpus)))
            with patch.object(verification_admission, "source", return_value=None):
                gate.checked_green(linked, {SUITE: (8, 4), ONCE: (5, 5)})
            self.assertEqual((self.kept(), self.kept(ONCE)), ((8, 0.5, None), (5, 1, None)))

    def test_a_failed_source_lookup_clears_the_marker_and_keeps_the_new_price(self):
        for error in (OSError(), RuntimeError("symlink loop")):
            with self.subTest(error=error):
                gate.checked_green(self.repo, {SUITE: (6, 12)})
                with patch.object(verification_admission, "source", side_effect=error):
                    gate.checked_green(self.repo, {SUITE: (8, 4)})
                self.assertEqual(self.kept(), (8, 0.5, None))

    def test_a_git_stop_raises_after_saving_every_price(self):
        for second in (None, gitcall.Stopped("second lookup stopped")):
            with self.subTest(second=second):
                gate.checked_green(self.repo, dict.fromkeys((SUITE, ONCE), (6, 12)))
                first = gitcall.Stopped("first lookup stopped")
                with (patch.object(verification_admission, "source", side_effect=[first, second]),
                      self.assertRaises(gitcall.Stopped) as raised):
                    gate.checked_green(self.repo, {SUITE: (8, 4), ONCE: (5, 5)})
                self.assertIs(raised.exception, second or first)
                self.assertEqual((self.kept(), self.kept(ONCE)), ((8, 0.5, None), (5, 1, None)))

    def test_a_run_stop_during_source_lookup_propagates(self):
        with patch.object(verification_admission, "source", side_effect=record.StopRequested):
            with self.assertRaises(record.StopRequested):
                gate.checked_green(self.repo, {SUITE: (6, 12)})

    def test_a_non_utf8_checkout_keeps_its_green_price_and_store_marker(self):
        repo = self.repo.parent / os.fsdecode(b"acme-\xff")
        gitcall.git(self.repo.parent, "init", "-q", str(repo))
        gitcall.git(repo, "commit", "--allow-empty", "-qm", "base", env=gitcall.STAMP)
        expected = verification_admission.source(repo, SUITE, 6, 2)
        self.assertIsNotNone(expected)
        gate.checked_green(repo, {SUITE: (6, 12)})
        self.assertEqual((gate.green_seconds(SUITE, repo), gate.green_cpus(SUITE, repo)), (6, 2))
        cost = gate.read_suite_cost(gate.suite_cost(SUITE, repo, None)[0])
        self.assertEqual(cost["green_source"], expected)


if __name__ == "__main__":
    unittest.main()
