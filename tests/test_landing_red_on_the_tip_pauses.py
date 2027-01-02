"""A red landing suite runs again on the target's tip alone before anyone is blamed: whole,
where its red piece named no test.

Red there pauses the line on the retry ladder: nobody is woken, no repair starts, and at each
step it runs there again; green there is the change's own red and goes to its fixer, whatever
pass the target has on record; red through the whole ladder is the target's own and gets its
one repair as before.  A piece that named the tests failing it, red again alone, has those alone
run there first: passing, each named as run, the red is the member's own; failing again, each
named as run and as failed by a run that ended in a failing exit, the target's own, repaired at
once, the line landing over them while the repair is under way; anything else proves nothing,
and the piece runs.  Offline: local Git, the fixture's shell
suites, fake launches and wakes, a stopped clock.
"""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import ANY, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_lander as fixture
import test_lander_red_main as red_main
from fixtures.landing import proven
from agentkit import config, gate, gitcall, history, land, record, run, turns, verification_result

FLAKY = "test ! -f ../flake"     # red on every checkout while the host holds the flag
# Piece 2/2 runs each test_*.sh, or those AK_ONLY lists that it holds, naming each it runs and
# each that fails; 1/2 none.
NAMING = ('if [ -n "$AK_ONLY" ]; then tests=$(cat "$AK_ONLY"); else case "$AK_SHARD" in '
          '2/*) tests=$(ls test_*.sh);; *) tests=;; esac; fi; code=0; for t in $tests; do '
          '[ -f "$t" ] || continue; echo "$t" >> "${AK_RAN:-/dev/null}"; '
          'bash "$t" || { echo "$t" >> "${AK_FAILED:-/dev/null}"; code=1; }; done; exit $code')


class RedOnTheTip(unittest.TestCase):
    setUp = red_main.RedMain.setUp
    prepare = red_main.RedMain.prepare
    member = red_main.RedMain.member
    assert_parked = red_main.RedMain.assert_parked
    commit = fixture.Lander.commit
    advance = fixture.Lander.advance
    check = fixture.Lander.check
    wait = fixture.Lander.wait
    assert_cleaned = fixture.Lander.assert_cleaned

    def declare(self, suite):
        (self.repo / "AGENTS.md").write_text(f"---\ntests: {suite}\n---\n")
        self.commit("declare the suite")
        run.git(self.repo, "push", "origin", "main")
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        if gate.names_shard(suite):
            proven(self.repo, self.turn.name, suite)

    def flag(self):
        config.WT.mkdir(parents=True, exist_ok=True)
        flake = config.WT / "flake"
        flake.write_text("the host is in no state to run a suite\n")
        return flake

    def clock(self, now=1_000_000):
        held = [now]
        patcher = patch.object(land.time, "time", side_effect=lambda: held[0])
        patcher.start()
        self.addCleanup(patcher.stop)
        return held

    def red(self):
        tree = run.git(self.repo, "rev-parse", "origin/main^{tree}")
        return land._trees(self.turn, "red")[1].get(tree)

    def commands(self):
        return [cmds for cmds, _, _ in self.checks]

    def probes(self):
        return [(kw["shard"], kw.get("only")) for _, _, kw in self.checks if kw.get("shard")]

    def test_red_on_the_tip_alone_pauses_the_line_until_the_ladder_says_again(self):
        self.declare(FLAKY)
        first, later = self.member(), self.member("later", joined=2)
        self.advance()
        flake = self.flag()
        held = self.clock()
        before = {d: (d / "run.json").read_bytes() for d in (first, later)}
        said = []
        land.check_line(self.turn, said.append)
        self.assertEqual(self.commands(), [["true", FLAKY], [FLAKY]])
        self.assert_parked(before)
        self.wake.assert_not_called()
        self.assertEqual(self.prepared, [])
        self.assertEqual((self.red()["probes"], self.red()["probe"]["piece"]), (1, ""))
        self.assertIn("Tree: ", (first / "target-probe.log").read_text())
        self.assertIn("fails its suite alone: the line waits, nobody is blamed; probed again in 1 min",
                      said[-1])
        # not due yet: a pass does nothing
        land.check_line(self.turn, said.append)
        self.assertEqual(len(self.checks), 2)
        # due: the piece alone runs on the tip, still red, and the next step is longer
        held[0] += turns.TRANSIENT_BACKOFF[0]
        land.check_line(self.turn, said.append)
        self.assertEqual(self.commands()[2:], [[FLAKY]])
        self.assertEqual(self.red()["probes"], 2)
        self.assert_parked(before)
        self.wake.assert_not_called()
        self.assertIn("probed again in 5 min", said[-1])
        # the host recovers: the piece passes on the tip, the stack is checked and lands
        flake.unlink()
        held[0] += turns.TRANSIENT_BACKOFF[1]
        land.check_line(self.turn, said.append)
        self.assertEqual(self.commands()[3:], [[FLAKY], ["true", FLAKY]])
        self.assertIsNone(self.red())
        self.assertEqual(self.wait(later)["land"], self.wait(first)["land"])
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [first.name])
        self.assertEqual(self.prepared, [])
        self.assert_cleaned()

    def test_a_pause_lifted_by_a_green_probe_runs_no_second_probe_for_the_members_own_red(self):
        suite = f"{FLAKY} && test ! -f broken.txt"
        self.declare(suite)
        first = self.member(**{"broken.txt": "the branch's own breakage\n"})
        self.advance()
        flake = self.flag()
        held = self.clock()
        land.check_line(self.turn)          # red on the tip alone: the line pauses
        self.assertEqual(self.commands(), [["true", suite], [suite]])
        flake.unlink()
        held[0] += turns.TRANSIENT_BACKOFF[0]
        land.check_line(self.turn)          # the piece passes on the tip; the stack is red by its own
        self.assertEqual(self.commands()[2:], [[suite], ["true", suite]])
        self.assertIn(suite, self.wait(first)["fix"]["line"])
        self.wake.assert_called_once_with(first.name, ANY)
        self.assertIsNone(self.red())

    def test_a_sharded_suites_red_that_named_no_test_runs_whole_on_the_tip(self):
        suite = 'case "$AK_SHARD" in 2/*) echo piece-two-broke; test ! -f ../flake;; *) true;; esac'
        self.declare(suite)
        first = self.member()
        self.advance()
        self.flag()
        self.clock()
        said = []
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn, said.append)
        # on the tip, without the stack's own test files, the red piece's number holds others:
        # the suite runs there whole, split as anywhere, a project's suite line setting
        # AK_SHARD itself included
        self.assertEqual(self.commands(), [["true", suite], [suite]])
        self.assertIsNone(self.checks[-1][2].get("shard"))
        self.assertTrue(gate.names_shard("export AK_SHARD=${AK_SHARD:-1/1}; make test"))
        self.assertEqual(self.red()["probe"]["piece"], "")
        # what the suite printed on the tip is what a repair or a PR's fixer is told
        self.assertIn("piece-two-broke", (first / "target-probe.log").read_text())
        self.assertIn(f"`{suite}` fails on origin/main at", self.red()["probe"]["text"])
        self.assertIn("    piece-two-broke", self.red()["probe"]["text"])
        self.assertIn("fails its suite alone", said[-1])
        self.wake.assert_not_called()
        self.assertEqual(self.prepared, [])

    def test_a_piece_failing_once_by_chance_on_the_tip_runs_again(self):
        # piece 2 fails on the member every time, and on the tip only its first run
        suite = ('case "$AK_SHARD" in 2/*) test ! -f broken.txt && '
                 '{ test -f ../once || { touch ../once; false; }; };; *) true;; esac')
        self.declare(suite)
        first = self.member(**{"broken.txt": "own\n"})
        self.advance()
        self.clock()
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        self.assertEqual(self.commands(), [["true", suite], [suite]])
        self.assertIsNone(self.red())
        self.assertIn("flaky:", (first / "target-probe.log").read_text())
        self.wake.assert_called_once_with(first.name, ANY)

    def own_red(self, change, suite=NAMING):
        """The tip's probes, as (piece, tests), for a member whose `change` fails the tests its
        piece names on a tip where test_tax.sh passes: the red its own, woken with them."""
        (self.repo / "test_tax.sh").write_text("exit 0\n")
        self.declare(suite)
        first = self.member(**change)
        self.advance()
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        self.assertEqual(self.wait(first)["fix"]["tests"], list(change))
        self.wake.assert_called_once_with(first.name, ANY)
        self.assertIsNone(self.red())
        return self.probes()

    def test_the_failed_tests_passing_alone_on_the_tip_make_the_red_the_members(self):
        self.assertEqual(self.own_red({"test_tax.sh": "exit 1\n"}), [("2/2", ["test_tax.sh"])])

    def test_tests_passing_alone_unnamed_as_run_leave_the_tip_to_its_whole_piece(self):
        # a runner naming no test as run, as one may skip a name it does not know and exit 0
        silent = NAMING.replace('echo "$t" >> "${AK_RAN:-/dev/null}"; ', "")
        self.assertEqual(self.own_red({"test_tax.sh": "exit 1\n"}, silent),
                         [("2/2", ["test_tax.sh"]), ("2/2", None)])

    def test_a_branch_the_tests_alone_checked_out_on_the_tip_keeps_its_commit(self):
        # ... and their red there, where test_tax.sh fails, repeats nothing of the tip
        run.git(self.repo, "checkout", "-b", "kept")
        (self.repo / "test_tax.sh").write_text("exit 1\n")
        self.commit("test_tax.sh fails on another branch")
        run.git(self.repo, "checkout", "main")
        kept = run.git(self.repo, "rev-parse", "kept")
        # Run alone where test_tax.sh passes, on the tip, the tests check out `kept`.
        moving = '[ -z "$AK_ONLY" ] || grep -q "exit 1" test_tax.sh || git checkout -q kept; '
        self.assertEqual(self.own_red({"test_tax.sh": "exit 1\n"}, moving + NAMING),
                         [("2/2", ["test_tax.sh"]), ("2/2", None)])
        self.assertEqual(run.git(self.repo, "rev-parse", "kept"), kept)

    def test_a_test_the_member_added_leaves_the_tip_to_its_whole_piece_for_the_pass(self):
        (self.repo / "test_tax.sh").write_text("exit 0\n")
        self.declare(NAMING)
        first = self.member(**{"test_new.sh": "exit 1\n"})
        later = self.member("later", joined=2, **{"test_later.sh": "exit 1\n"})
        self.advance()
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        # the narrowing first runs the deeper red's tests alone on the first stack: red there,
        # they prove nothing, and its whole check follows; the whole piece passing on the tip
        # answers for the later member's red in it too, which those tests, run alone on the
        # stack rebuilt without the first, find
        self.assertEqual(self.probes(), [("2/2", ["test_later.sh", "test_new.sh"]),
                                         ("2/2", ["test_new.sh"]), ("2/2", None),
                                         ("2/2", ["test_later.sh", "test_new.sh"])])
        self.assertEqual([call.args[0] for call in self.wake.call_args_list],
                         [first.name, later.name])
        self.assertIsNone(self.red())

    def test_the_failed_tests_red_on_the_tip_too_start_the_targets_repair_at_once(self):
        self.declare(NAMING)
        first = self.member()
        self.advance(**{"test_tax.sh": "exit 1\n"})
        self.clock()
        said = []
        blame_tip = land._blame_tip

        def after_launch(*args, **kw):
            self.assertEqual(len(self.prepared), 1)     # no repair waits on the walk
            return blame_tip(*args, **kw)

        with (patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(verification_result, "tip_repeats") as reader,
              patch.object(land, "_blame_tip", side_effect=after_launch) as walk):
            land.check_line(self.turn, said.append)
            reader.assert_not_called()
            walk.assert_called_once()
            # a red that repeats: no step of the ladder would clear it, nor the piece add to it;
            # the walk for its first red commit runs them alone, and an earlier commit, without
            # them and not naming them as not there, proves nothing
            self.assertEqual(self.probes(), [("2/2", ["test_tax.sh"])] * 2)
            self.assertIn("fails test_tax.sh of its piece AK_SHARD=2/2 again, run alone: the "
                          "target's own red, repaired", "\n".join(said))
            self.assertEqual(len(self.prepared), 1)
            self.assertEqual(self.red()["run"], self.prepared[0][0].name)
            # kept as the ladder climbed, whoever takes it: a PR's fixer notes no repair run
            self.assertEqual(self.red()["probes"], len(turns.TRANSIENT_BACKOFF) + 1)
            land.check_line(self.turn)      # the repair under way, the line lands over its red
        self.assertEqual((len(self.probes()), len(self.prepared)), (2, 1))
        self.assertEqual(self.wait(first)["over"], ["test_tax.sh"])
        self.wake.assert_called_once_with(first.name, ANY)

    def ladder(self, suite):
        """Under `suite`, a member red on test_tax.sh, red on the tip too, where those tests
        alone prove no repeat: the piece runs there, the line waits on the ladder, and the
        ladder's next step runs the piece itself."""
        self.declare(suite)
        first = self.member()
        self.advance(**{"test_tax.sh": "exit 1\n"})
        held = self.clock()
        before = (first / "run.json").read_bytes()
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
            self.assertEqual(self.probes(), [("2/2", ["test_tax.sh"]), ("2/2", None)])
            self.assertNotIn("tests", self.red()["probe"])
            self.assertIn("its piece AK_SHARD=2/2, fails on", self.red()["probe"]["text"])
            self.assert_parked({first: before})
            held[0] += turns.TRANSIENT_BACKOFF[0]
            land.check_line(self.turn)      # the ladder runs the piece itself
        self.assertEqual(self.probes()[2:], [("2/2", None)])
        self.assertEqual(self.red()["probes"], 2)
        self.assertEqual(self.prepared, [])
        self.wake.assert_not_called()

    def test_the_failed_tests_red_on_the_tip_unnamed_as_run_wait_on_the_ladder(self):
        self.ladder(NAMING.replace('echo "$t" >> "${AK_RAN:-/dev/null}"; ', ""))

    def test_the_failed_tests_dead_by_a_signal_on_the_tip_wait_on_the_ladder(self):
        # run alone on the tip (no work.txt), each is named as run and as failed before the runner dies
        self.ladder(NAMING.replace("exit $code",
                                   '[ -z "$AK_ONLY" ] || [ -f work.txt ] || kill -9 $$; exit $code'))

    def red_piece(self, suite):
        """The red piece of `suite` on a member adding broken.txt, the tip passing it whole."""
        self.declare(suite)
        first = self.member(**{"broken.txt": "own\n"})
        self.advance()
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        self.assertIsNone(self.red())
        return self.wait(first)["fix"]["piece"]

    def test_the_red_piece_is_read_from_its_exit_never_from_what_a_piece_printed(self):
        # piece 1 prints a red piece's record lines and passes; piece 2 fails on the member
        self.assertEqual(self.red_piece(
            'case "$AK_SHARD" in 1/*) echo "--- AK_SHARD=1/2 ---"; echo "[exit 1]";; '
            '*) test ! -f broken.txt;; esac'), "2/2")

    def test_a_piece_killed_by_a_signal_is_the_red_piece(self):
        self.assertEqual(self.red_piece(
            'case "$AK_SHARD" in 2/*) test ! -f broken.txt || kill -9 $$;; *) true;; esac'),
            "2/2")

    def test_red_through_the_ladder_is_the_targets_own_and_gets_its_repair(self):
        self.declare(FLAKY)
        self.member()
        self.advance()
        self.flag()
        held = self.clock()
        land.check_line(self.turn)
        for step in range(1, len(turns.TRANSIENT_BACKOFF) + 1):
            held[0] += turns.transient_delay(step)
            land.check_line(self.turn)
            self.assertEqual(self.red()["probes"], step + 1)
        # the member's check, then each probe of the tip: a red that named no test walks no
        # earlier commit
        self.assertEqual(len(self.checks), 2 + len(turns.TRANSIENT_BACKOFF))
        self.assertEqual(len(self.prepared), 1)
        directory, opts = self.prepared[0]
        self.assertTrue(opts["--first"])
        repair = record.read_state(directory)
        self.assertEqual(repair["repair"], {"target": "main", "command": FLAKY})
        self.assertIn("target's own tip", (directory / "task.md").read_text())
        self.assertEqual(self.red()["run"], directory.name)
        self.wake.assert_not_called()
        land.check_line(self.turn)       # the repair holds the line from here, as before
        self.assertEqual(len(self.checks), 2 + len(turns.TRANSIENT_BACKOFF))
        self.assertEqual(len(self.prepared), 1)

    def test_green_on_the_tip_is_the_members_own_red_whatever_pass_the_target_has(self):
        first = self.member(**{"broken.txt": "branch breakage\n"})
        self.advance()
        run.fetch(self.repo, "origin")
        land.note(self.turn, [run.git(self.repo, "rev-parse", "origin/main^{tree}")], "earlier",
                  checks=[red_main.SUITE])
        land.check_line(self.turn)
        self.assertEqual(self.commands(), [["true", red_main.SUITE], [red_main.SUITE]])
        self.assertIn(red_main.SUITE, self.wait(first)["fix"]["line"])
        self.wake.assert_called_once_with(first.name, ANY)
        self.assertIsNone(self.red())
        self.assertEqual(self.prepared, [])

    def test_a_red_check_of_the_members_own_runs_no_probe(self):
        first = fixture.Lander.member(self, "first", 1, once="test -f absent.txt")
        self.advance()
        land.check_line(self.turn)
        self.assertEqual(self.commands(), [["test -f absent.txt", red_main.SUITE]])
        self.assertIn("test -f absent.txt", self.wait(first)["fix"]["line"])
        self.assertFalse((first / "target-probe.log").exists())
        self.assertIsNone(self.red())

    def killed(self, piece):
        """Piece 2 goes silent on both its goes while the host holds the flag, `piece` 1
        running to its end beside it, and is killed: the suite whole runs on the tip and nobody
        is woken."""
        suite = f'case "$AK_SHARD" in 1/*) {piece};; *) if test -f ../flake; then sleep 30; fi;; esac'
        self.declare(suite)
        first = self.member()
        with record.record(first) as state:
            state["silence_minutes"] = 0.05
        self.advance()
        self.flag()
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        self.assertEqual(self.commands(), [["true", suite], [suite]])
        self.assertEqual(self.red()["probe"]["piece"], "")
        self.wake.assert_not_called()

    def test_a_killed_piece_runs_the_suite_whole_on_the_tip(self):
        # piece 1 talks and passes
        self.killed("for i in 1 2 3 4 5 6; do echo tick; sleep 1; done")

    def test_a_red_piece_beside_a_killed_one_runs_the_suite_whole_on_the_tip(self):
        # piece 1 fails each go, yet beside a killed piece it is not named the red one
        self.killed("exit 1")

    def test_a_red_that_stopped_its_check_asks_the_tip_its_tests_then_the_suite_whole(self):
        # The landing check started no piece past 1/4's test failing again alone, then 2/4 was
        # killed beside it (`gate.run_suite`'s `blamed`): that test, not on the tip, says nothing
        # there, and the suite whole finds the target's own red.
        self.declare(NAMING)
        self.member(**{"test_new.sh": "exit 1\n"})
        self.advance(**{"test_target.sh": "exit 1\n"})
        gate_run = self.gate_run

        def stopped(cmds, cwd, log_path, *args, **kw):
            if kw["checked"][2] != "landing":
                return gate_run(cmds, cwd, log_path, *args, **kw)
            kw["marks"].extend([0, None])
            kw["pieces"][cmds[-1]] = {"1/4": 1, "2/4": None}
            kw["confirmed"][cmds[-1]] = {"1/4": ["test_new.sh"]}
            return False, "not started: AK_SHARD=3/4 AK_SHARD=4/4"
        self.gate_run = stopped
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        self.assertEqual([(kw["shard"], kw["only"]) for _, _, kw in self.checks
                          if kw["checked"][2] == "tip"], [("1/4", ["test_new.sh"]), (None, None)])
        self.assertIsNotNone(self.red())
        self.wake.assert_not_called()

    def test_a_target_suite_that_changes_its_checkout_blames_no_member(self):
        self.declare("printf more >> base.txt")
        self.member()
        self.advance()
        land.check_line(self.turn)
        self.assertEqual(self.red()["probes"], 1)
        self.wake.assert_not_called()

    def test_a_checkout_hook_cannot_skip_a_tracked_test(self):
        self.check_omission("git update-index --skip-worktree test_tax.sh")

    def test_a_filesystem_monitor_that_missed_a_deletion_cannot_clear_a_check(self):
        monitor = self.root / "monitor"
        monitor.write_text("#!/bin/sh\nprintf 'clock\\000'\n")
        monitor.chmod(0o755)
        run.git(self.repo, "config", "core.fsmonitor", str(monitor))
        run.git(self.repo, "config", "core.fsmonitorHookVersion", "2")
        self.check_omission("git status --porcelain")

    def check_omission(self, refresh):
        self.declare("test ! -f test_tax.sh || bash test_tax.sh")
        first = self.member(**{"test_tax.sh": "exit 1\n"})
        hook = self.repo / ".git/hooks/post-checkout"
        hook.write_text("#!/bin/sh\nif test -f test_tax.sh; then "
                        f"{refresh} && rm test_tax.sh; fi\n")
        hook.chmod(0o755)
        land.check_line(self.turn)
        self.assertEqual(self.checks[0][2]["marks"], [0, 0])
        self.assertIn("Checkout changed during", self.wait(first)["fix"]["line"])

    def test_only_paths_outside_the_sparse_rules_may_be_missing_on_entry(self):
        for folder in ("docs", "src"):
            (self.repo / folder).mkdir()
        name = os.fsdecode(b"test_\xff\r\n.sh")
        included, excluded = "src/" + name, "docs/" + name
        first = self.member(**{included: "exit 1\n", excluded: "example\n"})
        state = record.read_state(first)
        run.git(self.repo, "sparse-checkout", "set", "--cone", "src")
        wt, error = land._scratch(self.repo, state["review"]["head_sha"], self.stack)
        self.assertFalse(error)
        command = "git sparse-checkout reapply"

        def check():
            return land._check(first, state, wt, [command], first / "check.log", lambda _: None)[0]

        self.assertFalse((wt / excluded).exists())
        self.assertTrue(check())
        run.git(wt, "update-index", "--skip-worktree", included)
        (wt / included).unlink()
        self.assertFalse(check())
        self.assertEqual(self.checks[-1][2]["marks"], [0])
        self.assertTrue((wt / included).is_file())    # only the entry check could catch it
        run.git(wt, "config", "--worktree", "core.sparseCheckout", "false")
        self.assertFalse(land._absent_sparse(wt, gitcall.reset_env(wt)))

    def test_a_green_command_cannot_hide_worktree_or_index_changes(self):
        self.advance()
        library = self.root / "library"
        run.git(self.root, "clone", "-q", str(self.remote), str(library))
        add = ("-c", "protocol.file.allow=always", "submodule", "add", "-q")
        run.git(library, *add, str(self.remote), "vendor")
        run.git(library, "config", "-f", ".gitmodules", "submodule.vendor.ignore", "all")
        run.git(library, "-c", "user.name=fixture", "-c", "user.email=fixture@localhost",
                "commit", "-qam", "add vendor")
        run.git(self.repo, *add, str(library), "lib")
        run.git(self.repo, "config", "-f", ".gitmodules", "submodule.lib.ignore", "all")
        self.commit("add library")
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        first = self.member()
        state = record.read_state(first)

        def rejected(command):
            wt, error = land._scratch(self.repo, state["review"]["head_sha"], self.stack)
            self.assertFalse(error)
            ok, text, _ = land._check(first, state, wt, [command], first / "check.log", lambda _: None)
            self.assertEqual(self.checks[-1][2]["marks"], [0], text)
            self.assertFalse(ok, text)
            self.assertIn("Checkout changed during", text)
            return wt

        rejected("git update-index --assume-unchanged base.txt && echo more >> base.txt")
        rejected("echo more >> base.txt && git add base.txt && git show HEAD:base.txt > base.txt")
        init = "git -c protocol.file.allow=always submodule update --init -q"
        move = init + " && git -C lib checkout -q HEAD^"
        rejected(move)
        rejected(move + " && rm lib/.git")
        rejected(move + " && git add lib && git -C lib checkout -q -")
        wt = rejected(init + " --recursive && git -C lib/vendor checkout -q HEAD^")
        vendor = wt / "lib/vendor"
        run.git(vendor, "checkout", "-q", "-")
        env = gitcall.reset_env(wt)
        self.assertTrue(land._clean_checkout(wt, env))
        run.git(vendor, "sparse-checkout", "set", "--no-cone", "/base.txt")
        self.assertFalse(land._clean_checkout(wt, env))
        self.assertTrue(land._clean_checkout(wt, env, land._absent_sparse(wt, env)))

    def test_a_sparse_gitlink_without_gitmodules_must_be_inside_the_checkout(self):
        (self.repo / "docs").mkdir()
        self.advance(**{"docs/help": "example\n"})
        pin = run.git(self.repo, "rev-parse", "HEAD")
        run.git(self.repo, "update-index", "--add", "--cacheinfo", "160000", pin, "deps/lib")
        run.git(self.repo, "commit", "-qm", "build-managed dependency")
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        wt, error = land._scratch(self.repo, self.base, self.stack)
        self.assertFalse(error)
        env = gitcall.reset_env(wt)
        self.assertTrue(land._clean_checkout(wt, env))    # empty, uninitialized
        run.git(wt, "clone", "--sparse", "-q", str(self.remote), "deps/lib")
        excused = land._absent_sparse(wt, env)
        self.assertEqual(excused, {"deps/lib/docs/help"})
        self.assertTrue(land._clean_checkout(wt, env, excused))

        for path in (wt / "deps/lib", wt / "deps"):
            sibling = path.rename(self.root / path.name)
            path.symlink_to(sibling)
            with patch.object(land, "_scratch_env", side_effect=AssertionError("followed link")):
                self.assertRaises(config.Error, land._absent_sparse, wt, env)
                self.assertFalse(land._clean_checkout(wt, env, excused))
            path.unlink()
            sibling.rename(path)

    def test_a_branch_the_members_check_checked_out_keeps_its_commit(self):
        run.git(self.repo, "branch", "kept")
        kept = run.git(self.repo, "rev-parse", "kept")
        self.declare("test ! -f member.txt || git checkout -q kept")
        first = self.member(**{"member.txt": "the member's\n"})
        self.advance()
        land.check_line(self.turn)
        # The suite passes on the tip it was put back to: the changed checkout is the member's.
        self.assertIn("Checkout changed during", self.wait(first)["fix"]["line"])
        self.assertEqual(run.git(self.repo, "rev-parse", "kept"), kept)

    def test_with_no_suite_a_check_that_changes_its_checkout_is_the_members(self):
        (self.repo / "AGENTS.md").write_text("# acme\n")
        self.commit("no declared suite")
        run.git(self.repo, "push", "origin", "main")
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        first = fixture.Lander.member(self, "first", 1, once="printf changed >> work.txt")
        self.advance()
        land.check_line(self.turn)
        self.assertIn("Checkout changed during", self.wait(first)["fix"]["line"])
        self.wake.assert_called_once_with(first.name, ANY)
        self.assertIsNone(self.red())

    def test_a_red_entry_an_earlier_lander_kept_is_the_targets_own(self):
        self.member()
        self.advance(**{"broken.txt": "target breakage\n"})
        run.fetch(self.repo, "origin")
        tip = run.git(self.repo, "rev-parse", "origin/main")
        land.note(self.turn, [], "earlier", red={
            run.git(self.repo, "rev-parse", "origin/main^{tree}"): {"probe": {
                "command": red_main.SUITE, "check": f"{red_main.SUITE}  # once", "sha": tip,
                "text": "fails"}}})
        land.check_line(self.turn)
        self.assertEqual(len(self.prepared), 1)
        self.assertEqual(self.checks, [])

    def moved_target(self, move, *, suite=NAMING):
        """A parked fix and an unchecked member on an old target failing test_tax.sh; `move`
        updates origin/main as `_probe_tip` starts."""
        self.declare(suite)
        first, parked = self.member(), self.member("parked", joined=2)
        with record.record(parked) as state:
            state["waiting_on"].update(
                after={first.name: "0" * 40},
                fix={"command": suite, "tests": ["test_other.sh"], "line": "old"})
        before = (first / "run.json").read_bytes()
        self.advance(**{"test_tax.sh": "exit 1\n"})
        self.clock()
        old = self.base = run.git(self.repo, "rev-parse", "HEAD")
        old_tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        probe, moved, said = land._probe_tip, [], []

        def on_probe(*args, **kw):
            if not moved:
                moved.append(True)
                move()
            return probe(*args, **kw)

        with (patch.object(gate, "derived_heavy_limit", return_value=2),
              patch.object(land, "_blame_tip") as walk,
              patch.object(land, "_probe_tip", side_effect=on_probe)):
            land.check_line(self.turn, said.append)
        return first, parked, before, old, old_tree, said, walk

    def test_a_newer_target_passing_the_named_tests_skips_the_obsolete_repair(self):
        first, parked, before, old, old_tree, said, walk = self.moved_target(
            lambda: self.advance(**{"test_tax.sh": "exit 0\n"}))
        new = run.git(self.repo, "rev-parse", "HEAD")
        new_tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        self.assertNotEqual(old, new)
        self.assertEqual((self.prepared, walk.call_count, walk.call_args.args[3],
                          land.red_tests(self.turn, old_tree), land.passed(self.turn, new_tree)),
                         ([], 1, old, ["test_tax.sh"], None))
        self.wake.assert_not_called()
        self.assertTrue(any(q.get("only") == ["test_tax.sh"] and q["checked"][-1] == new
                            and q.get("night") for _, _, q in self.checks))
        self.assertNotIn("run", land._red(self.turn, old_tree)[1])
        self.assertNotIn("excused", self.wait(parked)["fix"])
        logged = "\n".join(said)
        for token in (old[:12], new[:12], "test_tax.sh"):
            self.assertIn(token, logged)
        self.assert_parked({first: before})
        self.assert_cleaned()
        land.check_line(self.turn)
        self.assertTrue(self.wait(first).get("land") and not self.prepared)
        self.wake.assert_called_once_with(first.name, ANY)

    def test_a_newer_target_still_failing_the_named_tests_starts_the_repair(self):
        first, parked, before, old, old_tree, _, walk = self.moved_target(
            lambda: self.advance(**{"other.txt": "moved\n", "test_tax.sh": "exit 1\n"}))
        new = run.git(self.repo, "rev-parse", "HEAD")
        self.assertTrue(any(q.get("only") == ["test_tax.sh"] and q["checked"][-1] == new
                            for _, _, q in self.checks))
        self.assertEqual((len(self.prepared), walk.call_count, walk.call_args.args[3],
                          land._red(self.turn, old_tree)[1]["run"], self.wait(parked)["fix"]["excused"]),
                         (1, 1, old, self.prepared[0][0].name, ["test_tax.sh"]))
        self.assertIn(old, (first / "target-probe.log").read_text())
        self.assert_parked({first: before})
        self.assert_cleaned()

    def test_non_ordinary_and_held_paths_do_not_recheck_a_newer_target(self):
        self.declare(NAMING)
        first = self.member()
        self.advance(**{"test_tax.sh": "exit 1\n"})
        run.fetch(self.repo, "origin")
        tip, tree = run.git(self.repo, "rev-parse", "origin/main"), run.git(self.repo, "rev-parse", "origin/main^{tree}")
        base_state = record.read_state(first)

        def fake_check(mark, code):
            def run_fake(*_a, marks=None, exits=None, **_kw):
                marks is not None and marks.append(mark)
                exits is not None and exits.append(code)
                return False, "fail", {"tests": ["test_tax.sh"]}
            return run_fake

        with (patch.object(land, "_passed_on_newer_target", side_effect=AssertionError("rechecked")),
              patch.object(land, "_put_back"), patch.object(land, "_repair", return_value="repair-1"),
              patch.object(land, "_excuse"), patch.object(land, "_blame_tip")):
            for label, state, over, cut, mark, code in (
                    ("review_pr", {**base_state, "review_pr": "https://github.com/acme/app/pull/7"}, (), False, 1, [1, 1]),
                    ("repair", {**base_state, "repair": {"command": "test_other.sh", "target": "main", "flaky": 1.0}},
                     (), False, 1, [1, 1]),
                    ("over", base_state, ("test_other.sh",), False, 1, [1, 1]),
                    ("interrupted", base_state, (), True, 1, [1, 1]),
                    ("interrupted_tip_probe", base_state, (), False, None, [None])):
                with self.subTest(label), patch.object(land, "_check", side_effect=fake_check(mark, code)):
                    land.note(self.turn, [], first.name, red={tree: None})
                    self.assertFalse(land._probe_tip(
                        self.turn, first, state, self.repo, tip, "origin/main", tree, NAMING,
                        "2/2", lambda _: None, set(), ["test_tax.sh"], over=over, cut=cut))
            # Even a named hang cannot confirm a sibling's lead.
            for mark, code, kept in ((1, [1, 1], ["test_tax.sh"]), (None, [None], []),
                                     (1, [None, 1], []), (1, [1], [])):
                def gate_run(cmds, _cwd, _log, *_a, marks, exits, pieces, confirmed, blamed, **_kw):
                    self.assertTrue(blamed)     # so the gate itself keeps none of its reds
                    marks.append(mark)
                    exits.append(code)
                    pieces[cmds[0]], confirmed[cmds[0]] = {"2/2": mark}, {"2/2": ["test_tax.sh"]}
                    return False, "fail"

                with (self.subTest("lead", code=code),
                      patch.object(gate, "run_done_when", side_effect=gate_run),
                      patch.object(history, "test_reds") as reds):
                    self.turn.with_suffix(".flakes").unlink(missing_ok=True)
                    land.note(self.turn, [], first.name, red={tree: {"tests": ["test_other.sh"]}})
                    before, ended = land._red(self.turn, tree), []
                    run.git(self.repo, "checkout", "--detach", tip)
                    self.assertEqual(land._probe_tip(
                        self.turn, first, base_state, self.repo, tip, "origin/main", tree, NAMING,
                        "2/2", lambda _: None, set(), ["test_tax.sh"], lead=True, ended=ended),
                        not kept)
                    self.assertEqual(ended, kept)
                    self.assertEqual(land.red_tests(self.turn, tree), ["test_other.sh", *kept])
                    self.assertEqual([c.args[0][2:] + (c.args[1],) for c in reds.call_args_list],
                                     [("tip", tip, {"2/2": kept})] if kept else [])
                    self.assertEqual(self.turn.with_suffix(".flakes").exists(), bool(kept))
                    if not kept:
                        self.assertEqual(land._red(self.turn, tree), before)
            for label, red_entry, recheck in (
                    ("existing_hold", {"probe": {"sha": tip, "command": NAMING, "piece": "2/2",
                                                 "check": NAMING, "text": "fail"},
                                       "probes": 1, "tests": ["test_other.sh"]}, True),
                    ("post_merge_default", None, False)):
                with self.subTest(label):
                    land.note(self.turn, [], first.name, red={tree: red_entry})
                    self.assertFalse(land._red_tip(
                        self.turn, first, base_state, self.repo, tip, "origin/main", tree, NAMING,
                        "2/2", "fail", ["test_tax.sh"], lambda _: None, recheck=recheck))

    def test_inconclusive_newer_target_checks_return_none_and_propagate_stops(self):
        self.declare(NAMING)
        parent, first = run.git(self.repo, "rev-parse", "HEAD"), self.member()
        self.advance(**{"test_tax.sh": "exit 1\n"})
        run.fetch(self.repo, "origin")
        old = self.base = run.git(self.repo, "rev-parse", "origin/main")
        tree, state = run.git(self.repo, "rev-parse", "origin/main^{tree}"), record.read_state(first)

        def reset_old():
            for args in (("checkout", "main"), ("reset", "--hard", old), ("push", "--force", "origin", "main"),
                         ("update-ref", "refs/remotes/origin/main", old)):
                run.git(self.repo, *args)

        def recheck(suite=NAMING, tip=old, tip_tree=tree):
            return land._passed_on_newer_target(
                first, state, tip, "origin/main", tip_tree, suite, ["test_tax.sh"], lambda _: None)

        for label, move, suite in (
                ("same_tree", lambda: (run.git(self.repo, "commit", "--allow-empty", "-m", "empty"),
                                       run.git(self.repo, "push", "origin", "main")), NAMING),
                ("diverged", lambda: (run.git(self.repo, "reset", "--hard", parent),
                                      (self.repo / "test_tax.sh").write_text("exit 0\n"),
                                      self.commit("diverged"), run.git(self.repo, "push", "--force", "origin", "main")), NAMING),
                ("changed_suite", lambda: self.advance(
                    **{"AGENTS.md": f"---\ntests: {NAMING} # changed\n---\n", "test_tax.sh": "exit 0\n"}), NAMING),
                ("old_suite_mismatch", lambda: self.advance(
                    **{"AGENTS.md": f"---\ntests: {NAMING} # changed\n---\n", "test_tax.sh": "exit 0\n"}),
                 f"{NAMING} # changed"),
                ("removed_suite", lambda: self.advance(**{"AGENTS.md": "# acme\n", "test_tax.sh": "exit 0\n"}), NAMING)):
            with self.subTest(label):
                reset_old(); self.checks.clear(); move()
                self.assertEqual((recheck(suite), self.checks), (None, []))

        once = self.root / "retry-once"
        for label, script in (
                ("skipped", ': > "$AK_RAN"\nexit 0\n'), ("extra_ran", 'echo test_setup.sh >> "$AK_RAN"\nexit 0\n'),
                ("failed_on_zero", 'echo test_tax.sh >> "$AK_FAILED"\nexit 0\n'),
                ("absent_on_zero", 'echo test_tax.sh >> "$AK_NOT_THERE"\nexit 0\n'),
                ("flaky_on_first", 'echo test_tax.sh >> "$AK_FLAKY"\nexit 0\n'),
                ("retry", f'test -f "{once}" && exit 0; touch "{once}"; exit 1\n'),
                ("moved_checkout", 'printf more >> base.txt\nexit 0\n')):
            with self.subTest(label):
                reset_old(); self.checks.clear()
                self.advance(**{"test_tax.sh": script})
                self.assertEqual((recheck(), len(self.checks)), (None, 1))
                self.assert_cleaned()

        reset_old()
        self.advance(**{"test_tax.sh": "exit 0\n"})
        passing = run.git(self.repo, "rev-parse", "HEAD")
        self.advance(**{"test_tax.sh": "exit 1\n", "other.txt": "regressed\n"})
        run.git(self.repo, "tag", "origin/main", passing)
        try:
            self.assertIsNone(recheck())
        finally:
            run.git(self.repo, "tag", "-d", "origin/main")
        real_check = land._check
        self.checks.clear()
        for change in (("checkout", "--detach", passing),
                       ("sparse-checkout", "set", "--no-cone", "/test_tax.sh")):
            with patch.object(land, "_check", side_effect=lambda d, st, wt, *a, **kw: (
                    run.git(wt, *change), real_check(d, st, wt, *a, **kw))[1]):
                self.assertIsNone(recheck())
            self.assertEqual(self.checks, [])
        for label, suite, flag in (
                ("busy_failed", NAMING.replace("|| { echo", "|| { code=$?; echo").replace("; code=1;", ";"), "tried"),
                ("busy_partial", NAMING.replace("|| { echo", "|| { test $? = 75 && exit 75; echo"), "cache")):
            with self.subTest(label), patch.object(gate, "GATE_POLL", 0):
                self.declare(suite)
                run.fetch(self.repo, "origin")
                b_old = self.base = run.git(self.repo, "rev-parse", "origin/main")
                b_tree = run.git(self.repo, "rev-parse", "origin/main^{tree}")
                self.advance(**{"test_tax.sh": f'test -f {flag} && exit 0; touch {flag}; exit 75\n'})
                self.assertIsNone(recheck(suite, b_old, b_tree))
        reset_old()
        self.advance(**{"test_tax.sh": "exit 0\n"})
        (config.ENV / "acme.env").write_text("ACME_CHECK=on\n", encoding="utf-16")
        self.assertIsNotNone(recheck())
        for mod, attr, exc in ((run, "fetch", config.Error("offline")), (gate, "run_done_when", None)):
            with patch.object(mod, attr, **({"side_effect": exc} if exc else {"return_value": (True, "")})):
                self.assertIsNone(recheck())
        for mod, attr, exc in ((run, "fetch", gitcall.Stopped("stopped")),
                               (gate, "run_done_when", record.StopRequested("stop"))):
            with patch.object(mod, attr, side_effect=exc), self.assertRaises(type(exc)):
                recheck()
        self.assert_cleaned()

    def test_a_same_named_tag_does_not_shadow_the_fetched_target_branch(self):
        self.declare(NAMING)
        first = self.member()
        run.git(self.repo, "tag", "origin/main", self.base)
        self.advance(**{"test_tax.sh": "exit 1\n"})
        with patch.object(gate, "derived_heavy_limit", return_value=2), patch.object(land, "_blame_tip"):
            land.check_line(self.turn)
        branch = run.git(self.repo, "show-ref", "--verify", "--hash", "refs/remotes/origin/main")
        self.assertNotEqual(branch, self.base)
        self.assertNotIn("land", self.wait(first))
        self.assertEqual(len(self.prepared), 1)
        self.assertEqual(record.read_state(self.prepared[0][0])["repair_tip"], branch)
        state = record.read_state(first)
        self.assertEqual(land._fetch_target(state)[2], branch)
        self.assertEqual(land._fetch_target(state, merged=True)[2], branch)
        self.assert_cleaned()

    def test_newer_target_probe_uses_own_checkout_despite_inherited_git_env(self):
        self.declare(NAMING)
        first = self.member()
        state = record.read_state(first)
        wrong = self.root / "wrong"
        run.git(self.root, "clone", str(self.remote), str(wrong))
        (wrong / "base.txt").write_text("sibling local edit\n")
        other_tip = run.git(wrong, "rev-parse", "refs/remotes/origin/main")
        other_index = (wrong / ".git" / "index").read_bytes()
        self.advance(**{"test_tax.sh": "exit 1\n"})
        old = run.git(self.repo, "rev-parse", "HEAD")
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        self.advance(**{"test_tax.sh": (
            'test "$(git rev-parse HEAD:test_tax.sh)" = "$(git hash-object test_tax.sh)" || exit 1\n')})
        expected = run.git(self.repo, "rev-parse", "HEAD")
        inherited = {
            "GIT_DIR": str(wrong / ".git"),
            "GIT_COMMON_DIR": str(wrong / ".git"),
            "GIT_WORK_TREE": str(wrong),
            "GIT_INDEX_FILE": str(wrong / ".git" / "index"),
            "GIT_OBJECT_DIRECTORY": str(wrong / ".git" / "objects"),
        }
        seen_env, real_gate = [], self.gate_run

        def observe(*args, **kw):
            seen_env.append({k: os.environ.get(k) for k in inherited})
            return real_gate(*args, **kw)

        self.gate_run = observe
        with patch.dict(os.environ, **inherited):
            actual = land._passed_on_newer_target(
                first, state, old, "origin/main", tree, NAMING, ["test_tax.sh"], lambda _: None)
            self.assertEqual({k: os.environ.get(k) for k in inherited}, inherited)
        self.assertEqual(actual, expected)
        self.assertEqual(seen_env, [inherited])
        self.assertEqual(len(self.checks), 1)
        self.assertNotEqual(self.checks[0][1], wrong)
        self.assertEqual(run.git(wrong, "rev-parse", "refs/remotes/origin/main"), other_tip)
        self.assertEqual((wrong / ".git" / "index").read_bytes(), other_index)
        self.assertEqual((wrong / "base.txt").read_text(), "sibling local edit\n")
        self.assert_cleaned()

    def test_newer_target_probe_rejects_dirty_test_and_repairs_under_inherited_git_env(self):
        self.declare(NAMING)
        first = self.member()
        state = record.read_state(first)
        wrong = self.root / "wrong"
        run.git(self.root, "clone", str(self.remote), str(wrong))
        other_tip = run.git(wrong, "rev-parse", "refs/remotes/origin/main")
        other_index = (wrong / ".git" / "index").read_bytes()
        self.advance(**{"test_tax.sh": "exit 1\n"})
        old = run.git(self.repo, "rev-parse", "HEAD")
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        self.advance(**{"test_tax.sh": (
            'test "$(git rev-parse HEAD:test_tax.sh)" = "$(git hash-object test_tax.sh)" || exit 1\n'
            'echo changed >> test_tax.sh\nexit 0\n')})
        inherited = {
            "GIT_DIR": str(wrong / ".git"),
            "GIT_WORK_TREE": str(wrong),
            "GIT_INDEX_FILE": str(wrong / ".git" / "index"),
        }
        with patch.dict(os.environ, **inherited), patch.object(land, "_blame_tip"):
            self.assertFalse(land._red_tip(
                self.turn, first, state, self.repo, old, "origin/main", tree, NAMING,
                "2/2", "fail", ["test_tax.sh"], lambda _: None, recheck=True))
            self.assertEqual({k: os.environ.get(k) for k in inherited}, inherited)
        self.assertEqual(len(self.checks), 1)
        self.assertEqual(len(self.prepared), 1)
        self.assertEqual(run.git(wrong, "rev-parse", "refs/remotes/origin/main"), other_tip)
        self.assertEqual((wrong / ".git" / "index").read_bytes(), other_index)
        self.assert_cleaned()

    def test_newer_target_probe_keeps_url_rewrites_and_no_replace_objects(self):
        self.declare(NAMING)
        first = self.member()
        state = record.read_state(first)
        wrong = self.root / "wrong"
        run.git(self.root, "clone", str(self.remote), str(wrong))
        other_tip = run.git(wrong, "rev-parse", "refs/remotes/origin/main")
        self.advance(**{"test_tax.sh": "exit 1\n"})
        old = run.git(self.repo, "rev-parse", "HEAD")
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        self.advance(**{"test_tax.sh": (
            'test "$GIT_NO_REPLACE_OBJECTS" = "1" || exit 1\n'
            'test "$(git rev-parse HEAD:test_tax.sh)" = "$(git hash-object test_tax.sh)" || exit 1\n')})
        expected = run.git(self.repo, "rev-parse", "HEAD")
        run.git(self.repo, "replace", expected, old)
        run.git(self.repo, "remote", "set-url", "origin", "https://acme.invalid/app.git")
        inherited = {
            "GIT_DIR": str(wrong / ".git"),
            "GIT_WORK_TREE": str(wrong),
            "GIT_INDEX_FILE": str(wrong / ".git" / "index"),
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{self.remote}.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://acme.invalid/app.git",
        }
        with patch.dict(os.environ, **inherited):
            actual = land._passed_on_newer_target(
                first, state, old, "origin/main", tree, NAMING, ["test_tax.sh"], lambda _: None)
            self.assertEqual({k: os.environ.get(k) for k in inherited}, inherited)
        self.assertEqual(actual, expected)
        self.assertEqual(run.git(wrong, "rev-parse", "refs/remotes/origin/main"), other_tip)
        self.assert_cleaned()

    def test_newer_target_probe_rejects_ignore_stat_and_staged_only_dirty_checkouts(self):
        self.declare(NAMING)
        first = self.member()
        state = record.read_state(first)
        wrong = self.root / "wrong"
        run.git(self.root, "clone", str(self.remote), str(wrong))
        self.advance(**{"test_tax.sh": "exit 1\n"})
        old = run.git(self.repo, "rev-parse", "HEAD")
        tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        inherited = {
            "GIT_DIR": str(wrong / ".git"),
            "GIT_WORK_TREE": str(wrong),
            "GIT_INDEX_FILE": str(wrong / ".git" / "index"),
        }
        cases = (
            ("ignore_stat_dirty", "true", 'echo "# changed" >> test_tax.sh\nexit 0\n', False),
            ("ignore_stat_clean", "true", "exit 0\n", True),
            ("staged_only", "false",
             "echo sample >> base.txt; git add base.txt; git show HEAD:base.txt > base.txt\n", False),
            ("assume_unchanged", "false",
             'git update-index --assume-unchanged test_tax.sh; echo "# hidden" >> test_tax.sh\n', False),
            ("skip_worktree_delete", "false",
             "git update-index --skip-worktree test_tax.sh; rm test_tax.sh\n", False),
        )
        for label, ignore_stat, script, passes in cases:
            with self.subTest(label):
                run.git(self.repo, "config", "core.ignoreStat", "false")
                run.git(self.repo, "checkout", "main")
                run.git(self.repo, "reset", "--hard", old)
                run.git(self.repo, "push", "--force", "origin", "main")
                run.git(self.repo, "update-ref", "refs/remotes/origin/main", old)
                self.advance(**{"test_tax.sh": script})
                expected = run.git(self.repo, "rev-parse", "HEAD")
                run.git(self.repo, "config", "core.ignoreStat", ignore_stat)
                with patch.dict(os.environ, **inherited):
                    actual = land._passed_on_newer_target(
                        first, state, old, "origin/main", tree, NAMING, ["test_tax.sh"], lambda _: None)
                self.assertEqual(actual, expected if passes else None)
                self.assert_cleaned()
        with gate.checkout_artifacts(self.repo, set()):
            pass
        run.git(self.repo, "config", "core.ignoreStat", "false")
        (self.repo / "docs").mkdir()
        self.advance(**{"docs/guide.txt": "Guide\n", "test_tax.sh": "exit 1\n"})
        sparse_old = run.git(self.repo, "rev-parse", "HEAD")
        sparse_tree = run.git(self.repo, "rev-parse", "HEAD^{tree}")
        self.advance(**{"test_tax.sh": "test -f base.txt\n"})
        sparse_new = run.git(self.repo, "rev-parse", "HEAD")
        run.git(self.repo, "sparse-checkout", "set", "--cone", "src")
        with patch.dict(os.environ, **inherited):
            self.assertEqual(land._passed_on_newer_target(
                first, state, sparse_old, "origin/main", sparse_tree, NAMING, ["test_tax.sh"],
                lambda _: None), sparse_new)
        hook = self.repo / ".git/hooks/post-checkout"
        hook.write_text("#!/bin/sh\ngit update-index --skip-worktree tip.txt && rm tip.txt\n")
        hook.chmod(0o755)
        self.checks.clear()
        self.assertIsNone(land._passed_on_newer_target(
            first, state, sparse_old, "origin/main", sparse_tree, NAMING, ["test_tax.sh"],
            lambda _: None))
        self.assertEqual(self.checks, [])
        self.assert_cleaned()

    def test_mixed_malformed_shard_keeps_valid_failures_in_landing_history(self):
        from agentkit import history
        cmd = (
            'if [ ! -f broken.txt ]; then if [ -f "$AK_ONLY" ]; then cp "$AK_ONLY" "$AK_RAN"; '
            'fi; exit 0; fi; case "$AK_SHARD" in 1/*) ;; *) exit 0;; esac; '
            'printf "cas\\303\\251.py\\ntest_\\357\\277\\275.py\\n" >"$AK_FAILED"; '
            'cp "$AK_FAILED" "$AK_RAN"; if [ -f "$AK_ONLY" ]; then '
            'printf "cas\\303\\251.py::bad_\\377\\n" >>"$AK_FAILED"; fi; exit 1')
        self.declare(cmd)
        member = self.member(**{"broken.txt": "breaks both\n"})
        history.start_run(member.name, repo=self.repo)
        self.advance()
        with patch.object(gate, "derived_heavy_limit", return_value=2):
            land.check_line(self.turn)
        with history._connect(readonly=True) as db:
            rows = {r[0] for r in db.execute(
                "SELECT test FROM test_reds WHERE run_id=? AND kind='landing' AND flaky=0",
                (member.name,))}
        self.assertEqual(rows, {"cas\xe9.py", "test_\ufffd.py"})
        self.assertNotIn("tests", self.wait(member)["fix"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
