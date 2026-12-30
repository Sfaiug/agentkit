"""A crowded pass checks the deepest stack and narrows failures; deliveries lead the stack.

Offline: real Git and checks, sandbox records, fake process ownership and wakes.
"""

from concurrent.futures import Future
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_lander import LanderFixture, config, gate, land, record, run
from agentkit import activity, helper, menu, release_batch, status, update, worker


class QueuedCheck(Future):
    def __init__(self, check, *args, **kw):
        super().__init__()
        self.check = lambda: check(*args, **kw)

    def finish(self):
        if not self.done():
            try:
                self.set_result(self.check())
            except BaseException as exc:
                self.set_exception(exc)
        return self

    def result(self, timeout=None):
        # The lander's cleanup also drains checks the completion iterator never reached.
        self.finish()
        return super().result(timeout)


class LanderPassDepth(LanderFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.capacity = self.stack.enter_context(patch.object(
            gate, "derived_heavy_limit", return_value=2))
        self.checked = []

    def finish_checks_in_order(self):
        # Finish the head with suffix checks pending, regardless of the host's speed.
        pool = self.stack.enter_context(patch.object(land, "ThreadPoolExecutor"))
        pool.return_value.__enter__.return_value.submit.side_effect = QueuedCheck
        self.stack.enter_context(patch.object(land, "as_completed", side_effect=lambda futures:
            (check.finish() for check in futures)))

    def check(self, cmds, cwd, log_path, *args, **kw):
        self.checked.append((run.git(cwd, "rev-parse", "HEAD^{tree}"),
                             set(run.git(cwd, "ls-tree", "--name-only", "HEAD").splitlines())))
        return super().check(cmds, cwd, log_path, *args, **kw)

    def members(self, *, red=None, count=5):
        members = [self.member(f"member-{n}", joined=n, **{
            f"member-{n}.txt": f"{n}\n", **({"broken.txt": "broken\n"} if n == red else {})})
            for n in range(1, count + 1)]
        self.advance()
        return members

    def checked_prefix(self, *, red=3):
        members = self.members(count=2)
        land.check_line(self.turn)
        members.extend(self.member(f"member-{n}", joined=n, **{
            f"member-{n}.txt": f"{n}\n", **({"broken.txt": "broken\n"} if n == red else {})})
            for n in range(3, 6))
        return members

    def checked_members(self):
        return {frozenset(name for name in files if name.startswith("member-"))
                for _, files in self.checked}

    def hints(self, trees, now):
        return [release_batch.pending(tree, self.turn, now) for tree in trees]

    def resume_writes(self, name, _log):
        with record.record(config.RUNS / name) as current:
            current.update(state="running", scope=f"agentkit-run-{name}-2", pid=5678,
                           process_identity={"boot": "fixture", "ticks": 2})
            if "fix" in current["waiting_on"]:
                current["waiting_on"] = {**current["waiting_on"], "fixing": True}
        return 999

    def test_two_turns_check_the_deepest_of_five_and_keep_a_woken_prefix(self):
        members = self.members()
        self.capacity.side_effect = [2, 2]
        land.check_line(self.turn)
        self.assertEqual(len(self.checks), 1)
        self.capacity.assert_called_once_with()
        self.assertEqual(self.checked_members(), {frozenset(f"member-{n}.txt" for n in range(1, 6))})
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [members[0].name])
        second_tree = self.wait(members[1])["land"]
        deepest = self.checked[0][0]
        for index, member in enumerate(members):
            wait = self.wait(member)
            self.assertEqual(land.passed(self.turn, wait["land"])["tested"], deepest)
            self.assertEqual(wait["after"], {m.name: self.wait(m)["land"] for m in members[:index]})

        # An explicit resume keeps the old parked death while its fresh loop delivers.
        with record.record(members[0]) as current:
            current.update(state="running", pid=5678, deaths=[{"parked": True}])
        self.checked.clear()
        self.wake.reset_mock()
        with patch.object(record, "process_active", side_effect=lambda state: state.get("pid") == 5678):
            land.check_line(self.turn)
        self.assertEqual(self.wait(members[1])["land"], second_tree)
        self.wake.assert_not_called()   # the head delivers: the rest wait for its turn to end
        self.assertEqual(self.checked_members(), set())
        self.assertEqual(len(self.checks), 1)
        self.capacity.assert_called_once_with()
        self.assert_cleaned()

    def test_the_head_gets_its_verdict_and_wake_before_the_second_check_finishes(self):
        self.finish_checks_in_order()
        self.capacity.return_value = 5
        members = self.members()
        woken = threading.Event()

        def check(cmds, cwd, log_path, *args, **kw):
            files = run.git(cwd, "ls-tree", "--name-only", "HEAD").splitlines()
            if "member-2.txt" in files:
                self.assertTrue(woken.is_set(), "the head waited for the suffix check")
            return self.check(cmds, cwd, log_path, *args, **kw)

        def wake(name, _log):
            self.assertIn(name, [member.name for member in members])
            self.assertIn("land", self.wait(config.RUNS / name))
            if name == members[0].name:
                woken.set()
            return 999

        self.wake.side_effect = wake
        with patch.object(gate, "run_done_when", side_effect=check):
            land.check_line(self.turn)
        self.assertTrue(woken.is_set())
        self.assertEqual(len(self.checks), 5)
        self.assert_cleaned()

    def test_a_queued_check_covers_its_saved_twins_without_the_stack_ahead(self):
        self.finish_checks_in_order()
        ahead = self.member("ahead", once="")
        first = self.member("first", 2, once="true", more="yes")
        twin = self.member("twin", 3, once="true", more="yes")
        saved = [(d, record.read_state(d)) for d in (ahead, first, twin)]
        self.advance(**{"AGENTS.md": "# acme\n"})

        def wake(name, _log):
            # Both checks were submitted. The second hasn't started yet.
            with record.record(twin) as state:
                state.update(pid=5678)
            return 999

        def observe():
            self.moving(lambda: menu.own_tasks(saved[1:]), 2)
            self.assertEqual(menu.own_tasks(saved[:1]), [(2, "waiting")])
            self.assertEqual(menu.task_projection(record.read_state(twin), run_dir=twin),
                             (2, "waiting"))

        def boxed(cmd, limit, *, on_child, **_kw):
            # The pipe holds the child until communicate closes its input after on_spawn.
            return worker.limited(["cat"], limit, stdin=subprocess.PIPE, on_child=on_child,
                                  on_spawn=observe)

        self.wake.side_effect = wake
        with patch.object(worker, "boxed", side_effect=boxed) as commands:
            land.check_line(self.turn)
        commands.assert_called_once()
        self.assertIn("land", self.wait(first))
        self.assertNotIn("land", self.wait(twin))

    def test_rebuilding_after_a_red_stack_continues_in_the_same_pass(self):
        members = self.members(red=2)
        land.check_line(self.turn)
        # the deepest, two halfway steps whole, red then green just below it, then the rebuilt one
        self.assertEqual(len(self.checks), 4)
        self.assertIn("land", self.wait(members[0]))
        self.assertIn("fix", self.wait(members[1]))
        self.assertTrue(all("land" in self.wait(member) and "fix" not in self.wait(member)
                            for member in members[2:]))
        self.capacity.assert_called_once_with()
        self.assert_cleaned()

    def test_a_red_member_gets_its_verdict_after_the_head_records_its_new_owner_and_scope(self):
        self.finish_checks_in_order()
        self.capacity.return_value = 5
        members = self.members(red=2)
        woken = threading.Event()

        def wake(name, log):
            self.resume_writes(name, log)
            woken.set()
            return 999

        def check(cmds, cwd, log_path, *args, **kw):
            if "member-2.txt" in run.git(cwd, "ls-tree", "--name-only", "HEAD").splitlines():
                self.assertTrue(woken.is_set())
            return self.check(cmds, cwd, log_path, *args, **kw)

        self.wake.side_effect = wake
        with patch.object(record, "process_active", side_effect=lambda state: state.get("pid") == 5678), \
                patch.object(gate, "run_done_when", side_effect=check):
            land.check_line(self.turn)
        self.assertIn("land", self.wait(members[0]))
        # red only on top of the head, it waits for the head to leave the line
        self.assertEqual(list(self.wait(members[1])["after"]), [members[0].name])
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [members[0].name])
        self.assert_cleaned()

    def test_a_red_member_gets_its_verdict_while_the_prefix_saves_its_rebase_and_final_check(self):
        self.prefix_delivery()

    def test_a_red_member_gets_its_verdict_after_the_prefix_finishes_landing(self):
        self.prefix_delivery(landed=True)

    def prefix_delivery(self, *, landed=False):
        members = self.checked_prefix()
        first = record.read_state(members[0])
        run.git(self.repo, "checkout", first["branch"])
        run.git(self.repo, "rebase", "origin/main")
        identity = run.commit_identity(self.repo)
        run.git(self.repo, "checkout", "main")
        self.assertEqual(identity["tree_sha"], first["waiting_on"]["land"])
        self.assertNotEqual(identity["head_sha"], first["review"]["head_sha"])
        with record.record(members[0]) as current:
            current.update(state="running", pid=5678)
        self.wake.reset_mock()

        def check(cmds, cwd, log_path, *args, **kw):
            if "member-3.txt" in run.git(cwd, "ls-tree", "--name-only", "HEAD").splitlines():
                with record.record(members[0]) as current:
                    current["base_sha"] = run.git(self.repo, "rev-parse", "origin/main")
                    current["review"] = {**first["review"], **identity,
                                         "rebased_from": first["review"]["head_sha"]}
                    current["final_check"] = {"outcome": "passed", "where": "landing",
                                              "sha": identity["head_sha"],
                                              "tree_sha": identity["tree_sha"]}
                    if landed:
                        current.update(state="pass", merged=True)
                        current.pop("waiting_on", None)
            return self.check(cmds, cwd, log_path, *args, **kw)

        with patch.object(record, "process_active", side_effect=lambda state: state.get("pid") == 5678), \
                patch.object(gate, "run_done_when", side_effect=check):
            land.check_line(self.turn)
        self.assertEqual(list(self.wait(members[2])["after"]), [m.name for m in members[:2]])
        self.assertNotIn(members[2].name, [call.args[0] for call in self.wake.call_args_list])
        self.assertEqual(record.read_state(members[0])["review"]["head_sha"], identity["head_sha"])
        self.assert_cleaned()

    def test_a_red_member_starting_its_fixer_does_not_block_the_next_red_verdict(self):
        self.capacity.return_value = 9
        members = [self.member(f"member-{n}", joined=n, **{
            f"member-{n}.txt": f"{n}\n", **({"broken.txt": "broken\n"} if n in (1, 3) else {})})
            for n in range(1, 6)]
        self.advance()
        self.wake.side_effect = self.resume_writes
        with patch.object(record, "process_active", side_effect=lambda state: state.get("pid") == 5678):
            land.check_line(self.turn)
        self.assertTrue(self.wait(members[0])["fixing"])
        # red only on top of member 2, member 3 waits for it to leave the line
        self.assertEqual(list(self.wait(members[2])["after"]), [members[1].name])
        self.assertCountEqual([call.args[0] for call in self.wake.call_args_list],
                              [members[0].name, members[1].name])
        for member in (members[1], members[3], members[4]):
            self.assertIn("land", self.wait(member))
        self.assert_cleaned()

    def test_a_changed_or_stopped_prefix_still_invalidates_the_red_verdict(self):
        members = self.checked_prefix()
        first = record.read_state(members[0])
        first.update(state="running", pid=5678)
        for change in ({"review": {**first["review"], "passed_head_sha": "f" * 40}},
                       {"review": {**first["review"], "tree_sha": "f" * 40}},
                       {"waiting_on": {"line": self.turn.name, "joined": 1}},
                       {"state": "stalled"},
                       {"state": "interrupted", "deaths": [{"parked": True}]},
                       {"state": "interrupted", "deaths": []},
                       {"worktree": str(self.root / "gone"), "pid": None},
                       {"state": "stopped"}):
            with self.subTest(change=change):
                with record.record(members[0]) as current:
                    current.clear()
                    current.update(first)
                land.note(self.turn, [], members[0].name, red_stacks={})
                self.wake.reset_mock()
                changed = threading.Event()

                def check(cmds, cwd, log_path, *args, **kw):
                    if "member-3.txt" in run.git(cwd, "ls-tree", "--name-only", "HEAD").splitlines():
                        with record.record(members[0]) as current:
                            current.update(change)
                        changed.set()
                    return self.check(cmds, cwd, log_path, *args, **kw)

                with patch.object(record, "process_active", side_effect=lambda state: state.get("pid") == 5678), \
                        patch.object(gate, "run_done_when", side_effect=check):
                    land.check_line(self.turn)
                self.assertTrue(changed.is_set())
                self.assertNotIn("fix", self.wait(members[2]))
                self.assertNotIn(members[2].name, [call.args[0] for call in self.wake.call_args_list])
                self.assert_cleaned()

    def test_a_parked_green_member_leaves_later_members_on_trees_that_can_land(self):
        members = [self.member(f"member-{n}", joined=n, **{f"member-{n}.txt": f"{n}\n"})
                   for n in (1, 2)]
        self.advance()
        land.check_line(self.turn)
        first = record.read_state(members[0])
        for change in ({"state": "interrupted", "deaths": [{"parked": True}],
                        "recovery_pending": True, "interruption_reason": "loop process gone"},
                       {"state": "stalled"},
                       {"state": "running", "worktree": str(self.root / "gone")},
                       {"state": "interrupted", "deaths": []}):
            with self.subTest(change=change):
                with record.record(members[0]) as current:
                    current.clear()
                    current.update(first, pid=None, process_identity=None, **change)
                # Delivery reparks the follower when its tested prefix leaves the line.
                with record.record(members[1]) as current:
                    current["waiting_on"].pop("land", None)
                    current["waiting_on"].pop("after", None)
                for _ in range(3):
                    self.wake.reset_mock()
                    land.check_line(self.turn)
                    tree = self.wait(members[1])["land"]
                    self.assertNotIn("member-1.txt",
                                     run.git(self.repo, "ls-tree", "--name-only", tree).splitlines())
                    self.wake.assert_called_once_with(members[1].name, unittest.mock.ANY)
                    with record.record(members[1]) as current:
                        current["waiting_on"].pop("land")
                        current["waiting_on"].pop("after")
                self.assert_cleaned()

    def test_a_live_rejoiner_behind_a_green_prefix_is_omitted_from_later_stacks(self):
        members = self.members()
        self.capacity.return_value = 5
        land.check_line(self.turn)
        self.capacity.return_value = 2
        with record.record(members[0]) as current:
            current.update(state="running", pid=5678)
        for member in members[1:]:
            with record.record(member) as current:
                if member == members[1]:
                    current.update(pid=4321)
                current["waiting_on"].pop("land")
                current["waiting_on"].pop("after")
        self.checked.clear()
        self.checks.clear()
        self.wake.reset_mock()
        with patch.object(record, "process_active", side_effect=lambda state: state.get("pid") in (5678, 4321)):
            land.check_line(self.turn)
        self.assertTrue(self.checks)
        self.wake.assert_not_called()   # the head delivers: the rest wait for its turn to end
        self.assertNotIn("land", self.wait(members[1]))
        for member in members[2:]:
            self.assertIn("land", self.wait(member))
            self.assertNotIn(members[1].name, self.wait(member)["after"])
        self.assertEqual(self.checked_members(), {frozenset(
            f"member-{n}.txt" for n in (1, 3, 4, 5))})
        self.assert_cleaned()

    def test_candidate_stacks_skip_a_live_rejoiner(self):
        members = self.members()
        with record.record(members[1]) as current:
            current.update(pid=4321)
        with patch.object(record, "process_active", side_effect=lambda state: state.get("pid") == 4321):
            land.check_line(self.turn)
        self.assertEqual(self.checked_members(), {frozenset(
            f"member-{n}.txt" for n in (1, 3, 4, 5))})
        self.assertNotIn("land", self.wait(members[1]))
        for member in (members[0], *members[2:]):
            self.assertIn("land", self.wait(member))
            self.assertNotIn(members[1].name, self.wait(member)["after"])
        self.assert_cleaned()

    def test_cached_green_and_red_suffixes_cover_the_unanswered_prefix(self):
        members = self.members(red=5)
        self.capacity.return_value = 5
        with patch.object(record, "record", side_effect=RuntimeError("before verdict")):
            with self.assertRaisesRegex(RuntimeError, "before verdict"):
                land.check_line(self.turn)
        self.assertEqual(len(self.checks), 5)
        cache = self.turn.with_suffix(".green")
        evidence = json.loads(cache.read_text())
        for tree, files in self.checked:
            if "member-4.txt" not in files:
                evidence["trees"].pop(tree)
        checked_at = next(iter(evidence["trees"].values()))["at"]
        # Seed a stale delivery hint on the cached tree: ordinary promotion must drop it.
        next(iter(evidence["trees"].values()))["delivery"] = {"members": ["stale"], "trees": ["stale"]}
        cache.write_text(json.dumps(evidence))
        self.checked.clear()
        self.checks.clear()
        self.capacity.return_value = 2
        with patch.object(land.time, "time", return_value=checked_at + land.KEEP - 1):
            land.check_line(self.turn)
            self.assertEqual([land.passed(self.turn, self.wait(m)["land"])["at"]
                              for m in members[:4]], [checked_at] * 4)
            self.assertEqual([land.passed(self.turn, self.wait(m)["land"]).get("delivery")
                              for m in members[:4]], [None] * 4)
        self.assertEqual(self.checks, [])
        self.assertEqual(self.checked_members(), set())
        self.assertIn("land", self.wait(members[0]))
        self.assertIn("fix", self.wait(members[4]))
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [members[0].name])
        for member in members[:4]:
            self.assertIn("land", self.wait(member))
        # Reusing a check does not buy another day of suite evidence.
        with patch.object(land.time, "time", return_value=checked_at + land.KEEP + 1):
            for member in members[:4]:
                self.assertIsNone(land.passed(self.turn, self.wait(member)["land"]))
        self.assert_cleaned()

    def assert_a_departed_tested_tip_is_rechecked(self, count, *, crash=False):
        suite = "test -f base.txt && { test ! -f a.txt || test -f b.txt; }"
        members = [self.member(f"member-{n}", joined=n, once="true", **{
            "a.txt" if n == 1 else "b.txt" if n == count else f"member-{n}.txt": f"{n}\n"})
            for n in range(1, count + 1)]
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n"})
        self.capacity.return_value = 1

        def stop_tip():
            with record.record(members[-1]) as current:
                current.update(state="stopped")
                current.pop("waiting_on", None)

        def check(cmds, cwd, log_path, *args, **kw):
            result = self.check(cmds, cwd, log_path, *args, **kw)
            stop_tip()
            return result

        if crash:
            with patch.object(record, "record", side_effect=RuntimeError("before verdict")):
                with self.assertRaisesRegex(RuntimeError, "before verdict"):
                    land.check_line(self.turn)
            stop_tip()
            tested = self.checked[0][0]
            self.assertTrue(all("land" not in self.wait(m) for m in members[:-1]))
            self.assertTrue(all(land.passed(self.turn, tree)["tested"] == tested
                                for tree in land._trees(self.turn)[1]))
            self.checked.clear()
            self.checks.clear()
            # the next pass, its stacks all fitting, answers each from the evidence it can
            self.capacity.return_value = 9
            land.check_line(self.turn)
        else:
            # the same pass, crowded, checks the members ahead of it again without it
            with patch.object(gate, "run_done_when", side_effect=check):
                land.check_line(self.turn)
            tested = self.checked[0][0]
        self.assertTrue(self.checks)
        self.assertIn("fix", self.wait(members[0]))
        self.assertNotIn("land", self.wait(members[0]))
        for member in members[1:-1]:
            wait = self.wait(member)
            self.assertIn("land", wait)
            self.assertNotEqual(wait.get("tested", wait["land"]), tested)
            self.assertNotIn("a.txt", run.git(self.repo, "ls-tree", "--name-only", wait["land"]).splitlines())
            self.assertIn(land.passed(self.turn, wait["land"])["tested"],
                          [tree for tree, _ in self.checked])
        self.assert_cleaned()

    def test_a_tip_stopped_during_the_check_cannot_supply_cached_batch_coverage(self):
        self.assert_a_departed_tested_tip_is_rechecked(5)

    def test_a_tip_departing_after_a_crash_cannot_answer_stacks_that_all_fit(self):
        self.assert_a_departed_tested_tip_is_rechecked(3, crash=True)

    def test_a_cached_batch_is_reused_while_its_tested_tip_remains(self):
        members = self.members()
        self.capacity.return_value = 1
        with patch.object(record, "record", side_effect=RuntimeError("before verdict")):
            with self.assertRaisesRegex(RuntimeError, "before verdict"):
                land.check_line(self.turn)
        tested = self.checked[0][0]
        self.checks.clear()
        self.capacity.return_value = 9
        land.check_line(self.turn)
        self.assertEqual(self.checks, [])
        for member in members:
            wait = self.wait(member)
            self.assertEqual(wait.get("tested", wait["land"]), tested)
        self.assert_cleaned()

    def test_covered_evidence_still_owes_a_replacement_members_own_checks(self):
        suite = "test -f base.txt && { test ! -f a.txt || test -f b.txt; }"
        first = self.member("first", once="true", **{"a.txt": "a\n"})
        second = self.member("second", joined=2, once="true", **{"c.txt": "c\n"})
        third = self.member("third", joined=3, once="true", **{"b.txt": "b\n"})
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n"})
        self.capacity.return_value = 1
        with patch.object(record, "record", side_effect=RuntimeError("before verdict")):
            with self.assertRaisesRegex(RuntimeError, "before verdict"):
                land.check_line(self.turn)
        tested = self.checked[0][0]
        with record.record(third) as state:
            state.update(state="stopped")
            state.pop("waiting_on")
        replacement = self.member("replacement", joined=4, once="test -f acceptance.txt",
                                  **{"b.txt": "b\n"})
        self.checked.clear()
        self.checks.clear()
        land.check_line(self.turn)
        self.assertEqual(self.checked[0][0], tested)
        for member in (first, replacement):
            self.assertIn("fix", self.wait(member))
            self.assertNotIn("land", self.wait(member))
        tree = self.wait(second)["land"]
        self.assertNotIn("a.txt", run.git(self.repo, "ls-tree", "--name-only", tree).splitlines())
        self.assertIn(tree, [checked for checked, _ in self.checked])
        self.assert_cleaned()

    def test_the_deepest_stack_covers_every_member_when_only_one_check_fits(self):
        members = self.members()
        with patch.object(gate, "whole_checks_that_fit", return_value=1), \
                patch.object(land.time, "time", return_value=1_000_000):
            land.check_line(self.turn)
            trees = [self.wait(member)["land"] for member in members]
            entries = [land.passed(self.turn, tree) for tree in trees]
        self.assertEqual(len(self.checks), 1)
        self.assertEqual(len(set(trees)), 5)
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [members[0].name])
        self.assertEqual(self.checked_members(), {frozenset(f"member-{n}.txt" for n in range(1, 6))})
        expected = {"at": 1_000_000, "tested": trees[-1], "leader": members[0].name,
                    "checks": self.checks[0][0], "code": land._code()}
        self.assertEqual(entries[:-1], [expected] * 4)
        self.assertEqual(entries[-1], {**expected, "delivery": {
            "members": [member.name for member in members], "trees": trees}})
        self.assertLessEqual({p.name for p in self.turn.parent.glob(f"{self.turn.name}.*")},
                             {f"{self.turn.name}{s}" for s in (".green", ".green.lock",
                                                               ".lander.lock", ".passes")})
        self.assert_cleaned()

    def test_batch_delivery_keeps_conflicted_leader_out_of_batch(self):
        self.stack.enter_context(patch.object(land, "_code", return_value="d" * 40))
        conflict = self.member("member-1", joined=1, **{"tip.txt": "ours\n"})
        batch = [self.member(f"member-{n}", joined=n, **{f"member-{n}.txt": f"{n}\n"})
                 for n in (2, 3)]
        self.advance()
        with patch.object(gate, "whole_checks_that_fit", return_value=1), \
                patch.object(land.time, "time", return_value=1_000_000):
            land.check_line(self.turn)
            trees = [self.wait(member)["land"] for member in batch]
            entries = [land.passed(self.turn, tree) for tree in trees]
            # The batch's first tree still delivers under a leader that is no member of it.
            self.assertEqual(self.hints(trees, 1_000_001), [(1, 2, 1_000_000), None])
        self.assertEqual(len(self.checks), 1)
        self.assertEqual(self.checked_members(), {frozenset({"member-2.txt", "member-3.txt"})})
        self.assertTrue(self.wait(conflict)["fix"]["conflict"])
        self.assertNotIn("land", self.wait(conflict))
        self.assertCountEqual([call.args[0] for call in self.wake.call_args_list],
                              [conflict.name, batch[0].name])
        expected = {"at": 1_000_000, "tested": trees[-1], "leader": conflict.name,
                    "checks": self.checks[0][0], "code": land._code()}
        self.assertEqual(entries, [expected, {**expected, "delivery": {
            "members": [member.name for member in batch], "trees": trees}}])
        self.assert_cleaned()

    def test_a_delivering_prefix_needs_whole_agreeing_evidence_and_its_waiting_tail(self):
        self.stack.enter_context(patch.object(land, "_code", return_value="d" * 40))
        members = self.members(count=3)
        with patch.object(land.time, "time", return_value=1_000_000):
            land.check_line(self.turn)
            kept = land._trees(self.turn)[1]
        trees = [self.wait(member)["land"] for member in members]
        names = [member.name for member in members]
        tail = record.read_state(members[-1])
        wait, after, delivery = tail["waiting_on"], tail["waiting_on"]["after"], {
            "members": names, "trees": trees}
        self.assertEqual(kept[trees[-1]]["delivery"], delivery)

        def hint(kept=kept, now=1_000_001, state=tail, tree=trees[0]):
            reads = []
            result = release_batch.prefix(tree, self.turn.name, now, kept,
                                          lambda name: reads.append(name) or state)
            return result, reads

        def present(entry, fields):     # None removes a field
            return {key: value for key, value in {**entry, **fields}.items() if value is not None}

        def edit(*entries, **fields):     # no tree named edits every batch entry alike
            edited = {tree: present(kept[tree], fields) for tree in entries or trees}
            return {"kept": {**kept, **edited}}

        def recorded(beside=None, **fields):    # the tested tree's delivery, entries beside it
            edited = edit(trees[-1], delivery={**delivery, **fields})["kept"]
            return {"kept": {**edited, **(beside or {})}}

        def waits(**fields):
            return {**tail, "waiting_on": present(wait, fields)}

        def underneath(name, tree):
            return waits(after={name: tree, **after})

        self.assertEqual(hint(), ((1, 3, 1_000_000), [names[-1]]))
        # A fresh interpreter, lazy imports and all, opens no file but through `read`.
        probe = ("import json, sys\nfrom agentkit.release_batch import prefix\n"
                 "kept, tail, args = json.load(sys.stdin)\nopened = []\n"
                 "sys.addaudithook(lambda event, args: event == 'open' and opened.append(args))\n"
                 "print(json.dumps([prefix(*args, kept, lambda name: tail), opened]))")
        fresh = subprocess.run([sys.executable, "-c", probe], cwd=config.REPO, check=True,
                               capture_output=True, text=True, input=json.dumps(
                                   [kept, tail, [trees[0], self.turn.name, 1_000_001]]))
        self.assertEqual(json.loads(fresh.stdout), [[1, 3, 1_000_000], []])
        older = {"older-1": "c" * 40, "older-2": "c" * 40, **after}
        for case in ({"tree": trees[1]}, {"now": 1_000_000}, edit(code="d" * 64),
                     {"state": waits(tested=trees[-1], after=older)}):
            with self.subTest(case=case):
                self.assertEqual(hint(**case)[0][1:], (3, 1_000_000))
        wide, other = "e" * 64, "e" * 40
        for index, case in enumerate([
                {"tree": trees[-1]}, {"tree": trees[0].upper()}, edit(trees[-1], delivery=None),
                recorded(members=names[:2]), recorded(members=[names[0]] * 2 + names[2:]),
                recorded(members=[names[0], *names]), recorded(members=["../x", *names[1:]]),
                recorded(members=names[:2], trees=[trees[0], *trees[::2]]),
                recorded(trees=[trees[0]] * 2 + trees[2:]),
                recorded({wide: kept[trees[1]]}, trees=[trees[0], wide, trees[2]]),
                recorded({other: kept[trees[1]]}, trees=[*trees[:2], other]),
                {"kept": {tree: entry for tree, entry in kept.items() if tree != trees[1]}},
                edit(trees[1], delivery=delivery), edit(trees[0], at=999_999),
                edit(trees[1], leader=names[1]), edit(trees[1], tested=trees[1]), edit(code=None),
                {"kept": {**edit(at=1)["kept"], trees[0]: {**kept[trees[0]], "at": True}},
                 "now": 2}, {**edit(at=0), "now": 1}, edit(at=float("nan")),
                {**edit(at=0.5), "now": True}, {"now": 999_999}, {"now": 1_000_000 + land.KEEP},
                {"now": float("inf")}, edit(leader="a/b"),
                edit(checks=[]), edit(checks=[" "]), edit(checks=["true\0"]), edit(checks="true"),
                edit(code="D" * 40), edit(code="0" * 40), edit(code="d" * 39)]):
            with self.subTest(evidence=index):     # refused before the tail is ever read
                self.assertEqual(hint(**case), (None, []))
        for index, state in enumerate([
                None, {**tail, "state": "running"}, {**tail, "state": "stopped"},
                {**tail, "merged": True}, {**tail, "run_id": names[0]}, waits(fix={}),
                waits(line="other.lock"), waits(land=trees[1], tested=trees[-1]),
                waits(tested=trees[1]), waits(joined=None), waits(after=None),
                waits(after=dict(reversed(after.items()))), waits(after={names[0]: trees[0]}),
                waits(after={**after, "older": "c" * 40}), underneath("a/b", "c" * 40),
                underneath(names[-1], "c" * 40), underneath("older", "c" * 64),
                underneath("older", "C" * 40)]):
            with self.subTest(tail=index):
                self.assertEqual(hint(state=state), (None, [names[-1]]))

    def test_batch_delivery_excludes_an_earlier_green_prefix_and_keeps_prior_code(self):
        self.stack.enter_context(patch.object(land, "_code", return_value="d" * 40))
        prefix = self.members(count=2)
        with patch.object(gate, "whole_checks_that_fit", return_value=1), \
                patch.object(land.time, "time", return_value=1_000_000):
            land.check_line(self.turn)
            prefix_trees = [self.wait(member)["land"] for member in prefix]
            prefix_entries = {tree: dict(land.passed(self.turn, tree)) for tree in prefix_trees}
        with record.record(prefix[0]) as current:
            current.update(state="running", pid=5678)
        batch = [self.member(f"member-{n}", joined=n, **{f"member-{n}.txt": f"{n}\n"})
                 for n in range(3, 6)]
        self.wake.reset_mock()
        with patch.object(gate, "whole_checks_that_fit", return_value=1), \
                patch.object(record, "process_active", side_effect=lambda s: s.get("pid") == 5678), \
                patch.object(land.time, "time", return_value=1_000_100):
            land.check_line(self.turn)
            batch_trees = [self.wait(member)["land"] for member in batch]
            batch_entries = [land.passed(self.turn, tree) for tree in batch_trees]
            kept_prefix = {tree: land.passed(self.turn, tree) for tree in prefix_trees}
            hints = self.hints(batch_trees, 1_000_101)
        self.assertEqual(len(self.checks), 2)
        self.wake.assert_not_called()
        self.assertEqual(kept_prefix, prefix_entries)
        expected = {"at": 1_000_100, "tested": batch_trees[-1], "leader": batch[0].name,
                    "checks": self.checks[1][0], "code": land._code()}
        self.assertEqual(batch_entries[:-1], [expected] * 2)
        self.assertEqual(batch_entries[-1], {**expected, "delivery": {
            "members": [member.name for member in batch], "trees": batch_trees}})
        # The earlier green prefix stays ahead of the batch's tail, underneath its own pairs.
        self.assertEqual(hints, [(1, 3, 1_000_100), (2, 3, 1_000_100), None])
        tail = record.read_state(batch[-1])
        after = tail["waiting_on"]["after"]
        after[prefix[1].name] = after[prefix[0].name]
        record.save_state(batch[-1], tail)
        self.assertEqual(self.hints(batch_trees, 1_000_101), hints)
        after[batch[0].name] = after.pop(batch[0].name)
        record.save_state(batch[-1], tail)
        self.assertEqual(self.hints(batch_trees, 1_000_101), [None] * 3)
        # Replacing an earlier code's tree entry retains it in `passed` alongside fresh delivery.
        cache = self.turn.with_suffix(".green")
        data = json.loads(cache.read_text())
        for tree in batch_trees:
            data["trees"][tree].update(at=1_000_050, code="older-code", checks=[])
        cache.write_text(json.dumps(data))
        for member in batch:
            with record.record(member) as current:
                for key in ("land", "tested", "after"):
                    current["waiting_on"].pop(key, None)
        with patch.object(gate, "whole_checks_that_fit", return_value=1), \
                patch.object(record, "process_active", side_effect=lambda s: s.get("pid") == 5678), \
                patch.object(land.time, "time", return_value=1_000_200):
            land.check_line(self.turn)
            self.assertEqual(land.passed(self.turn, batch_trees[-1])["delivery"], {
                "members": [member.name for member in batch], "trees": batch_trees})
        self.assertEqual(json.loads(cache.read_text())["passed"]["older-code"]["at"], 1_000_050)
        self.assert_cleaned()

    def live_batch(self):
        (self.repo / "tests").mkdir()
        (self.repo / "tests/live.sh").write_text("exit 0\n")
        self.commit("release gate")
        members = self.members(count=4)
        with patch.object(land, "_code", return_value="d" * 40):
            land.check_line(self.turn)
        trees = [self.wait(member)["land"] for member in members]
        self.green = land.passed(self.turn, trees[-1])["at"]
        self.tips = [run.git(self.repo, "commit-tree", tree, "-p", "HEAD", "-m", "delivered")
                     for tree in trees]
        self.measurement = config.STATE / "live-check-passed"
        changed = self.stack.enter_context
        changed(patch.object(update, "agentkit_dir", return_value=self.repo))
        changed(patch.object(update, "may_push", return_value=True))
        self.lapse = changed(patch.object(update.lend, "first_lapse", return_value=None))
        self.launch = changed(patch.object(update.orch, "start_in_slice"))
        self.clock = changed(patch.object(update, "time", wraps=time)).monotonic
        self.clock.return_value, update.time.time.return_value = 0, self.green

    def starts_live(self, position=1, age=15):
        tip = self.tips[position - 1]
        run.git(self.repo, "update-ref", "refs/remotes/origin/main", tip)
        run.git(self.repo, "update-ref", "--no-deref", "HEAD", tip)
        self.launch.reset_mock()
        self.logs = []
        update.live_tick(self.logs.append, self.green + age, fetched=True)
        if self.launch.called:
            argv = self.launch.call_args.args[0]
            self.assertEqual(argv[5], tip)
            os.rmdir(argv[3])
        return self.launch.called

    def starts_hooked(self, *, on_read=None, on_pread=None, on_scan=None, on_lstat=None, on_listdir=None, age=15):
        git, read, pread, lstat, listdir = update._git, os.read, os.pread, os.lstat, os.listdir
        scans, fired, same = 0, False, lambda fd: os.path.samestat(os.fstat(fd), self.measurement.stat())
        def fire(fn, *args):
            nonlocal fired
            fired = fired or (bool(fn) and bool(fn(scans, *args)))
        def w_git(cmd, *a, **kw):
            nonlocal scans
            scans += cmd == "for-each-ref"
            on_scan and scans == 2 and on_scan()
            return git(cmd, *a, **kw)
        with patch.object(update, "_git", side_effect=w_git), \
                patch.object(os, "read", lambda fd, n: (raw := read(fd, n), same(fd) and fire(on_read))[0]), \
                patch.object(os, "pread", lambda fd, *a: (same(fd) and fire(on_pread), pread(fd, *a))[1]), \
                patch.object(os, "lstat", lambda p, *a, **kw: (fire(on_lstat, p), lstat(p, *a, **kw))[1]), \
                patch.object(os, "listdir", lambda fd, *a, **kw: (
                    isinstance(fd, int) and fire(on_listdir, fd), listdir(fd, *a, **kw))[1]):
            return self.starts_live(age=age), fired

    def test_a_new_live_check_waits_only_within_budgets_holds_and_recovery(self):
        self.live_batch()
        self.assertTrue(self.starts_live())
        valid = json.dumps([self.green, update.LIVE_CAP])
        for raw in (*(json.dumps([e, t]) for e, t in (
                (0, 360), (True, 360), (self.green + 16, 360), (1, "360"),
                (1, float("inf")), (1, update.LIVE_CAP + 1), (1, 200))), valid.ljust(4096)):
            self.measurement.write_text(raw)
            self.assertTrue(self.starts_live())
        other = self.root / "other"
        other.write_text(valid)
        self.measurement.unlink()
        self.measurement.symlink_to(other)
        self.assertTrue(self.starts_live())
        other.replace(self.measurement)
        self.assertFalse(self.starts_live())
        for began, ended in ((self.green - 119, self.green + 1), (self.green - 361, self.green - 1)):
            self.measurement.write_text(json.dumps([self.green - 21, 360]))
            self.lapse.side_effect = lambda b=began, e=ended: update._note_pass("live", b, e)
            self.assertTrue(self.starts_live())
        self.lapse.side_effect = None
        for took, pos, age, starts in ((360, 1, 15, False), (360, 4, 15, True), (360, 3, 15, True),
                                       (360, 1, -1, True), (360, 1, 89, False), (360, 1, 90, True),
                                       (480, 2, 59, False), (480, 2, 60, True)):
            self.measurement.write_text(json.dumps([self.green - 1, took]))
            self.assertEqual(self.starts_live(pos, age), starts)
        self.lapse.side_effect = lambda: setattr(self.clock, "return_value", 1)
        self.assertTrue(self.starts_live(2, age=59))
        pending, held, now = release_batch.pending, config.STATE / "live-check-held", self.green + 59
        pending_file, put_back = config.STATE / update.PENDING, config.TMP / update.PUT_BACK
        keep, tmp_mode = update.versions.keep_link(), config.TMP.stat().st_mode
        keep.parent.mkdir(parents=True, exist_ok=True)
        git, ref = update._git, update.FAILED + self.tips[0]
        path = self.repo / ".git" / ref
        path.parent.mkdir(parents=True, exist_ok=True)
        def clean():
            self.lapse.side_effect, self.lapse.return_value, self.clock.return_value = None, None, 0
            for folder, mode in ((config.TMP, tmp_mode), (path.parent.parent, 0o700), (path.parent, 0o700)):
                folder.chmod(mode)
            for item in (held, pending_file, keep, path):
                item.unlink(missing_ok=True)
            if os.path.lexists(put_back):
                (update.shutil.rmtree if put_back.is_dir() else put_back.unlink)(put_back)
        clean()
        def changed(*args):
            hint = pending(*args)
            self.clock.return_value += 1
            update.time.time.return_value, self.lapse.return_value = now + 1, (now + lifetime, "acme")
            update._note_pass("live", now - 1 - took, now - 1)
            return hint
        for position, before, lifetime, took, starts in (
                (2, 60, 3600, 480, True), (2, 960, 960, 480, False),
                (1, 3600, 60, 480, False), (1, 1000, 1000, 1200, False)):
            self.measurement.write_text(json.dumps([self.green, 480]))
            update.time.time.return_value, self.lapse.return_value = now, (now + before, "acme")
            with patch.object(release_batch, "pending", side_effect=changed):
                self.assertEqual(self.starts_live(position, age=59), starts)
            if not starts:
                self.assertTrue(self.logs == [held.read_text()] and "acme" in self.logs[0])
                self.lapse.return_value = None
                self.assertTrue(self.starts_live(age=60) and not held.exists())
            clean()
        # Any slow post-probe lookup must re-evaluate login margin before launching.
        later = self.green + 89
        delay = lambda: (setattr(self.clock, "return_value", 2), setattr(update.time.time, "return_value", later + 2))
        self.measurement.write_text(json.dumps([self.green - 1, 360]))
        for hooks in ({"on_scan": delay}, {"on_read": lambda s: s == 1 and (delay() or True)},
                      *({"on_lstat": lambda s, p, fn=fn: s == 1 and p == put_back and (delay() or fn() or True)}
                        for fn in (lambda: None, put_back.mkdir))):
            update.time.time.return_value, self.lapse.return_value = later, (later + 721, "acme")
            self.assertFalse(self.starts_hooked(age=89, **hooks)[0])
            self.assertEqual(self.logs, [held.read_text()])
            clean()
        self.measurement.write_text(json.dumps([self.green, 480]))
        def mutate_ref(kind):
            if kind == "corrupt":
                path.write_text("truncated\n")
            else:
                run.git(self.repo, "update-ref", ref, self.tips[0])
                if kind != "mark":
                    (path.parent if kind == "failed" else path.parent.parent).chmod(0o300)
        for during_probe, mutate in (
                *((True, fn) for fn in (pending_file.touch, put_back.touch, put_back.mkdir,
                    lambda: (put_back.mkdir(), config.TMP.chmod(0o600)) and None,
                    lambda: (keep.symlink_to(self.repo), config.TMP.chmod(0o600)) and None)),
                *((m, lambda k=k: mutate_ref(k)) for m in (False, True)
                  for k in ("mark", "corrupt", "failed", "release"))):
            try:
                self.lapse.side_effect = mutate if during_probe else mutate()
                self.assertTrue(self.starts_live())
            finally:
                clean()
        with patch.object(update, "_git", side_effect=lambda c, *a, **kw: (1, "") if c == "for-each-ref" else git(c, *a, **kw)):
            self.assertTrue(self.starts_live())
        # Changes during final read, pread, recovery check or ref-dir scan must disable deferral.
        faster = lambda: update._note_pass("live", self.green - 121, self.green - 1)
        for hooks in (*({"on_read": lambda s, fn=fn: s == 2 and (fn() or True)}
                        for fn in (faster, pending_file.touch, put_back.mkdir)),
                      *({"on_pread": lambda s, fn=fn: s == 2 and (fn() or True)}
                        for fn in (pending_file.touch, put_back.mkdir, lambda: keep.symlink_to(self.repo))),
                      {"on_lstat": lambda s, p: s == 2 and p == keep and (faster() or True)},
                      {"on_listdir": lambda s, fd: s == 2 and os.path.samestat(
                          os.fstat(fd), path.parent.stat()) and (mutate_ref("mark") or True)}):
            self.measurement.write_text(json.dumps([self.green - 21, 1200]))
            self.assertEqual(self.starts_hooked(**hooks), (True, True))
            clean()
        check = config.STATE / update.LIVE / f"{self.tips[0]}-{int(self.green) - 100}"
        check.mkdir()
        (check / "exit").write_text("0")
        os.utime(check / "exit", (self.green - 1, self.green - 1))
        with patch.object(update, "_alive", return_value=False):
            self.assertTrue(self.starts_live(2))
        run.git(self.repo, "update-ref", "refs/remotes/origin/main", self.tips[-1])
        waits = lambda tip, up="origin/main": bool(
            (f := release_batch.wait_budget(self.repo, up, tip, 360, 180, self.green + 15)) and f(0))
        self.assertEqual((waits(self.tips[0]), waits(self.tips[0], "origin/other"), waits("origin/main")),
                         (True, False, False))
        with patch.object(release_batch, "pending", side_effect=record.StopRequested), \
                self.assertRaises(record.StopRequested):
            waits(self.tips[0])
        run.git(self.repo, "remote", "remove", "origin")
        self.assertFalse(waits(self.tips[0]))

    def delivery_records(self):
        members = self.members(count=3)
        with patch.object(land, "_code", return_value="d" * 40):
            land.check_line(self.turn)
        tree = self.wait(members[0])["land"]
        at = land.passed(self.turn, tree)["at"]

        def hint():
            return release_batch.pending(tree, self.turn, at + 1)

        self.assertEqual(hint(), (1, 3, at))
        return self.turn.with_suffix(".green"), members[-1] / "run.json", hint

    def test_pending_needs_two_private_bounded_unambiguous_records(self):
        green, last, hint = self.delivery_records()
        for path in (green, last):
            raw = path.read_bytes()
            for bad in (b"{", b'{"trees":[]}', b'{"extra":{"x":1,"x":2},' + raw[1:],
                        b'{"extra":NaN,' + raw[1:], raw.ljust((8 << 20) + 1)):
                with self.subTest(path=path.name, start=bad[:25]):
                    path.write_bytes(bad)
                    self.assertIsNone(hint())
            path.write_bytes(raw.ljust(8 << 20))
            self.assertIsNotNone(hint())
            path.write_bytes(raw)
            link = self.root / "other"
            link.hardlink_to(path)
            self.assertIsNone(hint())
            link.unlink()

        for path in (green, last, last.parent, self.turn.parent):
            path.chmod(0o755 if path.is_dir() else 0o644)
        self.assertIsNone(hint())
        green.chmod(0o600)
        self.assertIsNone(hint())
        last.parent.chmod(0o700)
        self.assertIsNotNone(hint())
        last.parent.chmod(0o755)
        last.chmod(0o600)
        self.assertIsNotNone(hint())

    def test_pending_never_follows_links_or_waits_for_a_writer(self):
        green, last, hint = self.delivery_records()
        aside = self.root / "aside"
        original = os.open

        def nonblocking(name, flags, **kw):
            self.assertTrue(flags & os.O_NONBLOCK)
            return original(name, flags, **kw)

        for path in (green, last, last.parent):
            path.rename(aside)
            self.assertIsNone(hint())
            path.symlink_to(aside)
            self.assertIsNone(hint())
            path.unlink()
            os.mkfifo(path)
            with patch.object(os, "open", nonblocking):
                self.assertIsNone(hint())
            path.unlink()
            aside.rename(path)
        with patch.object(os, "read", side_effect=record.StopRequested):
            with self.assertRaises(record.StopRequested):
                hint()

    def test_pending_rechecks_both_records_and_their_directories_after_the_last_read(self):
        green, last, hint = self.delivery_records()
        read, stat = os.read, os.stat

        def during(change):
            def after_read(fd, size):
                raw = read(fd, size)
                if os.path.samestat(os.fstat(fd), last.stat()):
                    change()
                return raw

            with patch.object(os, "read", after_read):
                return hint()

        def replace(path):
            fresh = self.root / "fresh"
            fresh.write_bytes(path.read_bytes())
            fresh.replace(path)

        def swap_folder():
            moved = last.parent.rename(self.root / "moved")
            last.parent.symlink_to(moved)

        expected = hint()
        for path in (green, last):
            with self.subTest(path=path.name):
                os.utime(path.parent, (1, 1))
                self.assertEqual(during(lambda: (path.parent / "other").mkdir()), expected)
                self.assertIsNone(during(lambda: replace(path)))
                self.assertIsNone(during(lambda: os.utime(path, (1, 1))))

                # An in-place write can land in the same timestamp tick as the original.
                before, raw = path.stat(), path.read_bytes()

                def same_tick(name, **kw):
                    return before if name == path.name else stat(name, **kw)

                with patch.object(os, "stat", same_tick):
                    changed = during(lambda: path.write_bytes(b" " * len(raw)))
                path.write_bytes(raw)
                self.assertIsNone(changed)
        self.assertEqual(hint(), expected)
        self.assertIsNone(during(swap_folder))

    def test_batch_delivery_omits_single_unbatched_suiteless_failed_and_over_red(self):
        # Single member
        alone = self.members(count=1)
        with patch.object(gate, "whole_checks_that_fit", return_value=1):
            land.check_line(self.turn)
        self.assertNotIn("delivery", land.passed(self.turn, self.wait(alone[0])["land"]))
        self.assert_cleaned()

        # Unbatched (all fit side by side)
        self.doCleanups()
        self.setUp()
        pair = self.members(count=2)
        with patch.object(gate, "whole_checks_that_fit", return_value=2):
            land.check_line(self.turn)
        self.assertEqual(len(self.checks), 2)
        self.assertTrue(all("delivery" not in land.passed(self.turn, self.wait(m)["land"])
                            for m in pair))
        self.assert_cleaned()

        # No declared suite
        self.doCleanups()
        self.setUp()
        suiteless = [self.member(f"member-{n}", joined=n, **{f"member-{n}.txt": f"{n}\n"})
                     for n in range(1, 4)]
        self.advance(**{"AGENTS.md": "# no declared suite\n"})
        with patch.object(gate, "whole_checks_that_fit", return_value=1):
            land.check_line(self.turn)
        self.assertEqual(len(self.checks), 1)
        self.assertTrue(all("delivery" not in land.passed(self.turn, self.wait(m)["land"])
                            for m in suiteless))
        self.assert_cleaned()

        # Later member introduces the first declared suite on a suiteless target
        self.doCleanups()
        self.setUp()
        self.advance(**{"AGENTS.md": "# Project rules\n"})
        self.base = run.git(self.repo, "rev-parse", "HEAD")
        added_suite = "test -f first.txt && test -f last.txt"
        introduced = [
            self.member("first", once="true", **{"first.txt": "first\n"}),
            self.member("suite", joined=2, once="true",
                        **{"AGENTS.md": f"---\ntests: {added_suite}\n---\n"}),
            self.member("last", joined=3, once="true", **{"last.txt": "last\n"}),
        ]
        with patch.object(gate, "whole_checks_that_fit", return_value=1):
            land.check_line(self.turn)
        trees = [self.wait(m)["land"] for m in introduced]
        self.assertEqual(len(self.checks), 1)
        self.assertEqual(self.checks[0][0], ["true", added_suite])
        self.assertEqual([land.passed(self.turn, t).get("delivery") for t in trees],
                         [None, None, {"members": [m.name for m in introduced], "trees": trees}])
        self.assert_cleaned()

        # Failed whole stack (red head blamed; remaining member lands alone)
        self.doCleanups()
        self.setUp()
        red_pair = self.members(count=2, red=1)
        with patch.object(gate, "whole_checks_that_fit", return_value=1):
            land.check_line(self.turn)
        self.assertIn("fix", self.wait(red_pair[0]))
        self.assertIn("land", self.wait(red_pair[1]))
        self.assertTrue(all("delivery" not in entry for entry in land._trees(self.turn)[1].values()))
        self.assert_cleaned()

        # Landed over the target's named red
        self.doCleanups()
        self.setUp()
        over_pair = self.members(count=2)
        repair = config.RUNS / "repair-red"
        repair.mkdir()
        record.save_state(repair, {"run_id": repair.name, "state": "running"})
        tip = run.git(self.repo, "rev-parse", "main")
        target_tree = run.git(self.repo, "rev-parse", "main^{tree}")
        land.note(self.turn, [], "earlier", red={target_tree: {
            "run": repair.name, "tests": ["t_red"], "probe": {"sha": tip}}})

        def over_check(cmds, cwd, log_path, *args, **kw):
            self.checks.append((list(cmds), cwd, kw))
            kw["marks"].extend([0] * (len(cmds) - 1) + [1])
            kw["pieces"][cmds[-1]] = {"1/1": 1}
            kw["confirmed"][cmds[-1]] = {"1/1": ["t_red"]}
            return False, "FAIL t_red"

        with patch.object(gate, "whole_checks_that_fit", return_value=1), \
                patch.object(gate, "run_done_when", side_effect=over_check):
            land.check_line(self.turn)
        self.assertEqual([self.wait(m)["over"] for m in over_pair], [["t_red"]] * 2)
        self.assertEqual([land.passed(self.turn, self.wait(m)["land"]) for m in over_pair],
                         [None, None])
        self.assert_cleaned()

    def test_batch_delivery_omits_duplicate_trees_and_shared_keys(self):
        # Duplicate trees within covered_stacks
        first = self.member("member-1", joined=1, **{"member-1.txt": "1\n"})
        dup = self.member("member-2", joined=2)
        third = self.member("member-3", joined=3, **{"member-3.txt": "3\n"})
        self.advance()
        with patch.object(gate, "whole_checks_that_fit", return_value=1):
            land.check_line(self.turn)
        trees = [self.wait(m)["land"] for m in (first, dup, third)]
        self.assertEqual(len(self.checks), 1)
        self.assertEqual(len(set(trees)), 2)
        self.assertTrue(all("delivery" not in entry for entry in land._trees(self.turn)[1].values()))
        self.assert_cleaned()

        # Later member shares an answer key with a covered stack
        self.doCleanups()
        self.setUp()
        m1 = self.member("member-1", joined=1, **{"member-1.txt": "1\n"})
        m2 = self.member("member-2", joined=2, **{"member-2.txt": "2\n"})
        m3 = self.member("member-3", joined=3)
        m4 = self.member("member-4", joined=4, **{"broken.txt": "broken\n"})
        self.advance()
        with patch.object(gate, "whole_checks_that_fit", return_value=1):
            land.check_line(self.turn)
        self.assertIn("fix", self.wait(m4))
        self.assertEqual(self.wait(m2)["land"], self.wait(m3)["land"])
        self.assertTrue(all("land" in self.wait(m) for m in (m1, m2, m3)))
        self.assertTrue(all("delivery" not in entry for entry in land._trees(self.turn)[1].values()))
        self.assert_cleaned()

    def test_a_helper_probe_lights_only_its_prefix_and_leaves_delivery_to_the_whole_check(self):
        narrowed = self.members(count=3, red=3)
        saved = [(d, record.read_state(d)) for d in narrowed]
        seen = {"probed": [], "narrowed": [], "green_before_rebuilt_whole": None}
        launch = worker.limited

        def probe(cmd, limit, *, cwd, on_child, **_kw):
            count = len(list(Path(cwd).glob("member-*.txt")))

            def observe():
                active = self.moving(lambda: menu.own_tasks(saved[:count], now=1120), count)
                for task in active:
                    self.assertEqual((task.reason, task.age), ("isolating a failure on acme-linux", "2m"))
                self.assertEqual(menu.own_tasks(saved[count:]), [(2, "waiting")] * (3 - count))
                seen["probed"].append(count)

            self.assertEqual(menu.own_tasks(saved), [(2, "waiting")] * 3)
            result = launch(cmd, limit, stdin=subprocess.PIPE, on_child=on_child, on_spawn=observe)
            self.assertEqual(menu.own_tasks(saved), [(2, "waiting")] * 3)
            self.assertFalse(land._trees(self.turn)[1])
            return result

        def named_check(cmds, cwd, log_path, *args, **kw):
            files = set(run.git(cwd, "ls-tree", "--name-only", "HEAD").splitlines())
            if kw.get("only"):
                seen["narrowed"].append((files, dict(land._trees(self.turn)[1])))
            elif "broken.txt" not in files:
                seen["green_before_rebuilt_whole"] = dict(land._trees(self.turn)[1])
            if "broken.txt" in files:
                kw["marks"].extend([0] * (len(cmds) - 1) + [1])
                kw["pieces"][cmds[-1]] = {"1/1": 1}
                kw["confirmed"][cmds[-1]] = {"1/1": ["t_fail"]}
                return False, "FAIL t_fail"
            kw["marks"].extend([0] * len(cmds))
            return True, "PASS"

        with (patch.object(gate, "whole_checks_that_fit", return_value=1),
              patch.object(helper, "places", return_value=1),
              patch.object(helper, "start", return_value=(SimpleNamespace(alias="acme-linux"), "")),
              patch.object(helper, "finish"), patch.object(helper, "piece", return_value=["cat"]),
              patch.object(helper, "report_names", return_value=dict(ran=["t_fail"], failed=[], absent=[])),
              patch.object(activity, "time") as display, patch.object(worker, "limited", probe),
              patch.object(gate, "run_done_when", side_effect=named_check)):
            display.time.return_value = 1000
            land.check_line(self.turn)
        self.assertEqual(seen["probed"], [1, 2])
        self.assertTrue(seen["narrowed"])
        self.assertEqual(seen["green_before_rebuilt_whole"], {})
        self.assertIn("fix", self.wait(narrowed[2]))
        kept = [self.wait(m)["land"] for m in narrowed[:2]]
        self.assertEqual([land.passed(self.turn, t).get("delivery") for t in kept],
                         [None, {"members": [m.name for m in narrowed[:2]], "trees": kept}])
        self.assert_cleaned()

    def test_a_pinned_turn_count_selects_the_deepest_stack(self):
        members = self.members()
        self.capacity.return_value = 3
        with patch.object(config, "max_gates", return_value=1):
            land.check_line(self.turn)
        self.assertEqual(len(self.checks), 1)
        self.assertTrue(all("land" in self.wait(member) for member in members))
        self.assert_cleaned()

    def test_a_batch_runs_each_covered_members_once_commands(self):
        members = [self.member(f"member-{n}", joined=n, once=f"test -f member-{n}.txt",
                               **{f"member-{n}.txt": f"{n}\n"}) for n in range(1, 4)]
        self.advance()
        self.capacity.return_value = 1
        land.check_line(self.turn)
        self.assertEqual(len(self.checks), 1)
        self.assertTrue(all("land" in self.wait(member) for member in members))
        for n in range(1, 4):
            self.assertIn(f"test -f member-{n}.txt", self.checks[0][0])
        self.assert_cleaned()

    def test_a_batch_keeps_once_commands_in_order_and_runs_the_suite_last(self):
        first = self.member("first", once="true")
        second = self.member("second", joined=2, once="touch acceptance.txt")
        third = self.member("third", joined=3, once="test -f acceptance.txt")
        self.advance(**{"AGENTS.md": "---\ntests: test -f acceptance.txt && test -f tip.txt\n---\n"})
        self.capacity.return_value = 1
        land.check_line(self.turn)
        self.assertEqual(len(self.checks), 1)
        self.assertEqual(self.checks[0][0], ["true", "touch acceptance.txt", "test -f acceptance.txt",
                                          "test -f acceptance.txt && test -f tip.txt"])
        self.assertTrue(all("land" in self.wait(member) for member in (first, second, third)))
        self.assert_cleaned()

    def test_a_sharded_suite_checks_the_deepest_stack_to_cover_every_member(self):
        members = [self.member(f"member-{n}", joined=n, **{f"member-{n}.txt": f"{n}\n"})
                   for n in range(1, 4)]
        self.advance(**{"AGENTS.md": "---\ntests: test -f base.txt  # AK_SHARD\n---\n"})
        self.capacity.return_value = 3
        land.check_line(self.turn)
        self.assertEqual(self.checked_members(), {frozenset(f"member-{n}.txt" for n in range(1, 4))})
        self.assertTrue(all("land" in self.wait(member) for member in members))
        self.assert_cleaned()

    def test_a_red_suffix_is_not_blamed_while_a_stack_ahead_is_unanswered(self):
        suite = "test ! -f bad.txt || { test -f mitigation.txt && test ! -f tail.txt; }"
        head = self.member("head", joined=1, once="true", **{"bad.txt": "bad\n"})
        mitigation = self.member("mitigation", joined=2, once="true", **{"mitigation.txt": "ok\n"})
        tail = self.member("tail", joined=3, once="true", **{"tail.txt": "ok\n"})
        self.advance(**{"AGENTS.md": f"---\ntests: {suite}\n---\n"})
        self.capacity.return_value = 6

        def suffixes_first(futures):
            futures = list(futures)
            # The shorter suffix checks finish while the head's own check still runs.
            return iter([futures[1], futures[2], futures[0]] if len(futures) == 3 else futures)

        with patch.object(land, "as_completed", side_effect=suffixes_first):
            land.check_line(self.turn)
        self.assertIn("fix", self.wait(head))
        self.assertNotIn("fix", self.wait(tail))
        self.assertEqual([call.args[0] for call in self.wake.call_args_list],
                         [head.name, mitigation.name])
        self.assertIn("land", self.wait(mitigation))
        self.assertIn("land", self.wait(tail))
        self.assert_cleaned()

    def test_a_green_delivery_stays_ahead_of_earlier_waiting_members(self):
        earlier = self.member("earlier", joined=5, **{"earlier.txt": "earlier\n"})
        green = self.member("green", joined=30, **{"green.txt": "green\n"})
        with record.record(green) as state:
            state["waiting_on"] = {**state["waiting_on"], "land": "tree"}
        self.assertEqual([directory for directory, _ in land.line(self.turn)], [green, earlier])
        self.assertEqual(status.parked_line(record.read_state(earlier)),
                         "waiting · 2nd in line to land on main")

    def test_two_green_deliveries_leave_the_next_pass_to_the_member_behind_them(self):
        head = self.member("head", joined=1, **{"head.txt": "head\n"})
        self.advance()
        land.check_line(self.turn)
        second = self.member("second", joined=2, **{"second.txt": "second\n"})
        tail = self.member("tail", joined=3, **{"tail.txt": "tail\n"})
        land.check_line(self.turn)
        self.assertIn("land", self.wait(head))
        self.assertIn("land", self.wait(second))
        for member in (head, second):
            with record.record(member) as state:
                state.update(state="running", pid=5678)
        with patch.object(record, "process_active",
                          side_effect=lambda state: state.get("pid") == 5678):
            self.assertEqual([directory for directory, _ in land.line(self.turn)],
                             [head, second, tail])
            land.check_line(self.turn)
        self.assertIn("land", self.wait(tail))
        self.assert_cleaned()

    def test_a_green_member_leaves_the_line_after_landing_or_stopping(self):
        members = self.members()
        land.check_line(self.turn)
        for change in ({"state": "queued", "slot_waiting": True},
                       {"state": "running", "slot_waiting": False},
                       {"state": "interrupted", "pid": 5678, "deaths": [{"pid": 5678}]}):
            with self.subTest(change=change):
                with record.record(members[0]) as current:
                    current.update(**change)
                self.assertEqual(land.line(self.turn)[0][0], members[0])
        for change in ({"state": "pass"}, {"state": "running", "merged": True},
                       {"state": "stopped", "merged": False}):
            with self.subTest(change=change):
                with record.record(members[0]) as current:
                    current.update(**change)
                self.assertNotIn(members[0], [member for member, _ in land.line(self.turn)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
