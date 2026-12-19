"""A green delivery takes its turn as soon as the one ahead has left the line: each delivery, as
it ends, however it ends, wakes the next.

Offline: real Git and checks, sandbox records, fake processes and wakes, an injected clock.
"""

import fcntl
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_lander import LanderFixture, land, record, run, gate
from fixtures.clock import Clock
from agentkit import config, deliver as delivery, gitcall, roundloop


class GreenDeliveryTurn(LanderFixture, unittest.TestCase):
    def test_the_first_two_ask_for_the_lock_and_neither_sleeps_a_poll(self):
        members = [self.member(f"member-{n}", joined=n, **{f"member-{n}.txt": f"{n}\n"})
                   for n in range(1, 5)]
        self.advance()
        land.check_line(self.turn)
        loops = {}
        for directory in members:
            state = record.read_state(directory)
            state.update(state="running")
            lp = SimpleNamespace(state=state, wt=self.repo, run_dir=directory,
                                 base_sha=self.base, target="main", log=lambda _: None)
            lp.write = lambda lp=lp: record.save_state(lp.run_dir, lp.state)
            lp.write()
            loops[directory] = lp
        asking = members[::-1]      # the last asks first, the first last, each while the next sleeps
        asked, holders, sleeps, merged = [], [], [], []
        flock = fcntl.flock

        def place(directory):
            return [d for d, _ in land.line(self.turn)].index(directory)

        def lock(file, operation):
            flock(file, operation)
            if getattr(file, "name", None) == str(self.turn) and operation & fcntl.LOCK_EX:
                holders.append((asked[-1].name, place(asked[-1])))

        def sleep(seconds):
            sleeper = asked[-1]
            sleeps.append((sleeper.name, place(sleeper), seconds))
            if asking:
                attempt(asking.pop(0))
            run.git(self.repo, "checkout", loops[sleeper].state["branch"])

        def attempt(directory):
            asked.append(directory)
            lp = loops[directory]
            run.git(self.repo, "checkout", lp.state["branch"])

            def deliver():
                run.git(self.repo, "push", "origin", "HEAD:main")
                lp.state.update(state="pass", merged=True)
                merged.append(directory)
                return True

            self.assertTrue(delivery.land_from_line(lp, "origin/main", deliver))
            asked.pop()

        with patch.object(gate, "SLOT_POLL", 30), patch.object(delivery, "time", Clock(sleep)), \
                patch.object(delivery.fcntl, "flock", side_effect=lock):
            attempt(asking.pop(0))
        self.assertEqual(merged, members)
        # further back, five seconds for each member ahead; the second asks again after a second
        self.assertEqual(sleeps, [("member-4", 3, 15), ("member-3", 2, 10), ("member-2", 1, 1)])
        self.assertEqual(holders, [("member-2", 1), ("member-1", 0), ("member-2", 0),
                                   ("member-3", 0), ("member-4", 0)])
        self.assertEqual(run.git(self.repo, "rev-parse", "origin/main^{tree}"),
                         loops[members[-1]].state["final_check"]["tested"])
        self.assertEqual(land.line(self.turn), [])
        for directory in members:
            self.assertNotIn("delivery_wait", record.read_state(directory))

    def delivering(self, directory, said):
        """`directory`'s run as it delivers, its branch checked out."""
        state = record.read_state(directory)
        state.update(state="running")
        lp = SimpleNamespace(state=state, wt=self.repo, run_dir=directory, base_sha=self.base,
                             target="main", log=said.append)
        lp.write = lambda: record.save_state(lp.run_dir, lp.state)
        lp.write()
        run.git(self.repo, "checkout", state["branch"])
        return lp

    def test_each_delivery_as_it_ends_wakes_the_next(self):
        members = [self.member(f"member-{n}", joined=n, **{f"member-{n}.txt": f"{n}\n"})
                   for n in range(1, 4)]
        self.advance()
        land.check_line(self.turn)
        said = []
        for n, ending in enumerate(("merged", "red"), 1):
            lp = self.delivering(members[n - 1], said)

            def deliver(lp=lp, ending=ending):
                if ending == "red":
                    lp.state["waiting_on"] = {**lp.state["waiting_on"], "fix": {"line": "red", "log": "x"}}
                    return False
                run.git(self.repo, "push", "origin", "HEAD:main")
                lp.state.update(state="pass", merged=True)
                return True

            self.assertEqual(delivery.land_from_line(lp, "origin/main", deliver), ending == "merged")
            self.assertEqual([call.args[0] for call in self.wake.call_args_list],
                             [m.name for m in members[:n + 1]])
            self.assertEqual(said[-1], f"{members[n].name} delivers next in {self.turn.name}, "
                                       f"{2 - n} waiting behind it")

    def assert_hands_on(self, ending):
        """The head's delivery, ending unmerged as `ending`, wakes the one behind it."""
        first, second = [self.member(f"member-{n}", joined=n, **{f"member-{n}.txt": f"{n}\n"})
                         for n in (1, 2)]
        self.advance()
        land.check_line(self.turn)
        said = []
        lp = self.delivering(first, said)
        self.wake.reset_mock()

        def deliver():
            if ending == "raised":
                raise config.Error("gh: acme/widget unreachable")
            return roundloop.note(lp, "gh pr merge failed for acme/widget", failed=True)

        if ending == "raised":
            with self.assertRaises(config.Error):
                delivery.land_from_line(lp, "origin/main", deliver)
        else:
            self.assertFalse(delivery.land_from_line(lp, "origin/main", deliver))
        # its record still reads as delivering, till its run writes how it ended
        self.assertEqual([directory for directory, _ in land.line(self.turn)], [first, second])
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [second.name])
        self.assertEqual(said[-1], f"{second.name} delivers next in {self.turn.name}, "
                                   "0 waiting behind it")

    def test_a_delivery_that_fails_wakes_the_next_too(self):
        self.assert_hands_on("failed")

    def test_a_delivery_that_raises_wakes_the_next_too(self):
        self.assert_hands_on("raised")

    def same_tree_clone(self):
        """A second bare local clone with the identical main tree as `self.remote`."""
        other = self.root / "other.git"
        run.git(self.root, "clone", "--bare", str(self.remote), str(other))
        self.assertEqual(run.git(other, "rev-parse", "main^{tree}"),
                         run.git(self.remote, "rev-parse", "main^{tree}"))
        other_turn = delivery.merge_lock_path(str(other), "origin/main")
        self.assertNotEqual(other_turn, self.turn)
        return other, other_turn

    def test_integration_keeps_its_line(self):
        first = self.member("first")
        covered = self.member("covered", joined=2)
        last = self.member("last", joined=3, **{"extra.txt": "branch\n"})
        self.advance()
        land.check_line(self.turn)
        other, other_turn = self.same_tree_clone()
        git_out = gitcall.git_out

        def refuse(lp):
            verdict = self.wait(lp.run_dir)
            self.wake.reset_mock()
            self.assertFalse(delivery.land_from_line(
                lp, "origin/main", lambda: self.fail("delivered on a different line")))
            saved = record.read_state(lp.run_dir)
            self.assertTrue(saved["merge_failed"])
            self.assertIn(self.turn.name, saved["merge_note"])
            self.assertIn(other_turn.name, saved["merge_note"])
            self.assertEqual(saved["waiting_on"], verdict)
            self.assertNotIn("final_check", saved)
            self.assertFalse(saved.get("on_target"))
            run.git(self.repo, "remote", "set-url", "origin", str(self.remote))
            lp.state.update(merge_failed=False, merge_note=None)
            lp.write()

        def refuse_after(lp, command, *, conflict=False):
            def change_origin(wt, *args, **kw):
                result = git_out(wt, *args, **kw)
                if args[0] == command and "--abort" not in args:
                    self.assertEqual(bool(result[0]), conflict)
                    run.git(wt, "remote", "set-url", "origin", str(other))
                return result

            with patch.object(gitcall, "git_out", side_effect=change_origin):
                refuse(lp)

        lp = self.delivering(first, [])
        head = lp.state["review"]["head_sha"]
        refuse_after(lp, "fetch")
        self.assertEqual(run.git(self.repo, "rev-parse", "HEAD"), head)
        self.assertEqual(self.wake.call_args.args[0], covered.name)
        refuse_after(lp, "rebase")

        def deliver():
            run.git(self.repo, "push", "origin", "HEAD:main")
            lp.state.update(state="pass", merged=True)
            return True

        self.assertTrue(delivery.land_from_line(lp, "origin/main", deliver))
        self.assertEqual(record.read_state(first)["final_check"]["outcome"], "passed")

        lp = self.delivering(covered, [])
        refuse_after(lp, "diff")
        self.assertFalse(delivery.land_from_line(lp, "origin/main", lambda: self.fail("covered")))
        self.assertTrue(lp.state["on_target"])

        # The last member reads its tested tree from the saved check receipt.
        passed = land.passed

        def read_pass(turn, tree):
            evidence = passed(turn, tree)
            self.assertIsNotNone(evidence)
            run.git(self.repo, "remote", "set-url", "origin", str(other))
            return evidence

        with patch.object(land, "passed", side_effect=read_pass):
            refuse(self.delivering(last, []))

        run.git(self.repo, "checkout", "main")
        run.git(self.repo, "merge", "--ff-only", "origin/main")
        self.advance(**{"moved.txt": "new\n"})
        refuse_after(self.delivering(last, []), "rebase")
        self.advance(**{"extra.txt": "target\n"})
        lp = self.delivering(last, [])
        refuse_after(lp, "rebase", conflict=True)
        self.assertFalse(gitcall.in_progress(self.repo, "rebase"))
        self.assertFalse(delivery.land_from_line(lp, "origin/main", lambda: self.fail("conflict")))
        self.assertEqual(self.wait(last), {"line": self.turn.name, "joined": 3})

    def test_verdict_belongs_to_checked_destination(self):
        first, second = [self.member(f"member-{n}", joined=n, **{f"member-{n}.txt": f"{n}\n"})
                         for n in (1, 2)]
        self.advance()
        land.check_line(self.turn)
        other, other_turn = self.same_tree_clone()
        other_before = run.git(other, "rev-parse", "main")
        said, locked, delivered = [], [], []
        lp = self.delivering(first, said)
        verdict = dict(lp.state["waiting_on"])
        self.wake.reset_mock()
        run.git(self.repo, "remote", "set-url", "origin", str(other))
        flock = fcntl.flock

        def record_lock(file, operation):
            if operation & fcntl.LOCK_EX:
                locked.append(getattr(file, "name", None))
            return flock(file, operation)

        with patch.object(delivery.fcntl, "flock", side_effect=record_lock), \
                patch.object(gitcall, "fetch", side_effect=AssertionError("fetch on wrong line")):
            self.assertFalse(delivery.land_from_line(
                lp, "origin/main", lambda: delivered.append(True) or True))
        self.assertEqual(delivered, [])
        self.assertIn(str(self.turn), locked)
        self.assertNotIn(str(other_turn), locked)
        self.assertFalse(other_turn.exists())
        self.assertEqual(run.git(self.repo, "remote").splitlines(), ["origin"])
        self.assertEqual(run.git(self.repo, "remote", "get-url", "origin"), str(other))
        saved = record.read_state(first)
        self.assertTrue(saved["merge_failed"])
        self.assertIn(self.turn.name, saved["merge_note"])
        self.assertIn(other_turn.name, saved["merge_note"])
        self.assertNotIn("final_check", saved)
        self.assertFalse(saved.get("merged"))
        self.assertEqual(saved["waiting_on"], verdict)
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [second.name])
        self.assertEqual(said[-1], f"{second.name} delivers next in {self.turn.name}, "
                                   "0 waiting behind it")
        # Restoring origin lets the kept verdict deliver normally on the original line.
        run.git(self.repo, "remote", "set-url", "origin", str(self.remote))
        lp.state.update(merge_failed=False, merge_note=None)
        lp.write()

        def finish():
            run.git(self.repo, "push", "origin", "HEAD:main")
            lp.state.update(state="pass", merged=True)
            return True

        self.assertTrue(delivery.land_from_line(lp, "origin/main", finish))
        self.assertTrue(record.read_state(first)["merged"])
        self.assertNotIn("waiting_on", record.read_state(first))
        self.assertEqual(run.git(other, "rev-parse", "main"), other_before)

    def test_origin_change_while_waiting_for_lock_refuses_admission(self):
        first, second, third = [self.member(f"member-{n}", joined=n, **{f"member-{n}.txt": f"{n}\n"})
                                for n in (1, 2, 3)]
        self.advance()
        land.check_line(self.turn)
        other, other_turn = self.same_tree_clone()
        said, fetches, locked, delivered = [], [], [], []
        lp1 = self.delivering(first, [])
        lp2 = self.delivering(second, said)
        verdict = dict(lp2.state["waiting_on"])
        self.wake.reset_mock()
        real_fetch, flock = gitcall.fetch, fcntl.flock

        def tracked_fetch(wt, *args, **kw):
            url = run.git(wt, "remote", "get-url", "origin")
            fetches.append(url)
            self.assertEqual(url, str(self.remote))
            return real_fetch(wt, *args, **kw)

        def record_lock(file, operation):
            if operation & fcntl.LOCK_EX:
                locked.append(getattr(file, "name", None))
            return flock(file, operation)

        def sleep(_seconds):
            run.git(self.repo, "checkout", lp1.state["branch"])

            def deliver_first():
                run.git(self.repo, "push", "origin", "HEAD:main")
                lp1.state.update(state="pass", merged=True)
                return True

            self.assertTrue(delivery.land_from_line(lp1, "origin/main", deliver_first))
            run.git(self.repo, "remote", "set-url", "origin", str(other))
            run.git(self.repo, "checkout", lp2.state["branch"])

        with patch.object(delivery, "time", Clock(sleep)), \
                patch.object(delivery.fcntl, "flock", side_effect=record_lock), \
                patch.object(gitcall, "fetch", side_effect=tracked_fetch):
            self.assertFalse(delivery.land_from_line(
                lp2, "origin/main", lambda: delivered.append(True) or True))
        self.assertEqual(delivered, [])
        self.assertEqual(fetches, [str(self.remote)])
        self.assertNotIn(str(other_turn), locked)
        self.assertFalse(other_turn.exists())
        saved = record.read_state(second)
        self.assertTrue(saved["merge_failed"])
        self.assertNotIn("final_check", saved)
        self.assertEqual(saved["waiting_on"], verdict)
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [third.name])
        self.assertEqual(said[-1], f"{third.name} delivers next in {self.turn.name}, "
                                   "0 waiting behind it")

    def test_malformed_origin_url_during_lock_wait_fails_cleanly_for_retry(self):
        first, second = [self.member(f"member-{n}", joined=n, **{f"member-{n}.txt": f"{n}\n"})
                         for n in (1, 2)]
        self.advance()
        land.check_line(self.turn)
        said, delivered = [], []
        lp = self.delivering(first, said)
        verdict = dict(lp.state["waiting_on"])
        self.wake.reset_mock()
        flock = fcntl.flock
        changed = []

        def set_malformed_while_waiting(file, operation):
            if getattr(file, "name", None) == str(self.turn) and operation & fcntl.LOCK_EX and not changed:
                changed.append(True)
                run.git(self.repo, "remote", "set-url", "origin",
                        "https://[example.invalid/acme/widgets")
            return flock(file, operation)

        with patch.object(delivery.fcntl, "flock", side_effect=set_malformed_while_waiting), \
                patch.object(gitcall, "fetch", side_effect=AssertionError("fetch on malformed origin")):
            self.assertFalse(delivery.land_from_line(
                lp, "origin/main", lambda: delivered.append(True) or True))
        self.assertEqual(delivered, [])
        saved = record.read_state(first)
        self.assertTrue(saved["merge_failed"])
        self.assertIn(self.turn.name, saved["merge_note"])
        self.assertNotIn("final_check", saved)
        self.assertEqual(saved["waiting_on"], verdict)
        self.assertEqual([call.args[0] for call in self.wake.call_args_list], [second.name])
        self.assertEqual(said[-1], f"{second.name} delivers next in {self.turn.name}, "
                                   "0 waiting behind it")

    def test_non_genuine_saved_line_is_refused_without_touching_runs(self):
        first = self.member("member-1", joined=1, **{"member-1.txt": "1\n"})
        self.advance()
        land.check_line(self.turn)
        lp = self.delivering(first, [])
        verdict = dict(lp.state["waiting_on"])
        for bad in ("../escape.lock", f"sub/{self.turn.name}", "fixture",
                    ".merge-acme.lock", f"{self.turn.name}\n", "", None):
            with self.subTest(bad=bad):
                lp.state.update(merge_failed=False, merge_note=None,
                                waiting_on={**verdict, "line": bad})
                lp.state.pop("final_check", None)
                lp.write()
                before = set(config.RUNS.iterdir())
                with patch.object(delivery, "merge_lock", side_effect=AssertionError("merge_lock")), \
                        patch.object(gitcall, "fetch", side_effect=AssertionError("fetch")), \
                        patch.object(land, "deliver_next", side_effect=AssertionError("deliver_next")), \
                        patch.object(land, "start_line", side_effect=AssertionError("start_line")):
                    self.assertFalse(delivery.land_from_line(
                        lp, "origin/main", lambda: self.fail("callback ran")))
                with self.assertRaises(config.Error):
                    with delivery.merge_lock(lp, "origin/main"):
                        self.fail("merge_lock entered")
                saved = record.read_state(first)
                self.assertTrue(saved["merge_failed"])
                self.assertNotIn("final_check", saved)
                self.assertEqual(set(config.RUNS.iterdir()), before)
                self.assertFalse((config.RUNS.parent / "escape.lock").exists())
                self.assertFalse((config.RUNS / "sub").exists())


if __name__ == "__main__":
    unittest.main()
