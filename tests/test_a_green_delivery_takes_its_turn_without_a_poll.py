"""A green delivery takes its turn as soon as the one ahead has left the line: each delivery, as
it ends, however it ends, wakes the next.

Offline: real Git and checks, sandbox records, fake processes and wakes, an injected clock.
"""

import fcntl
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_lander import LanderFixture, land, record, run, gate
from fixtures.clock import Clock
from agentkit import config, deliver as delivery, gitcall, local_clone, roundloop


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
                             target=state["target"], log=said.append)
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

    def test_push_destination_stays_with_queued_run(self):
        cfg = config.load()
        exec_p, rev_p = run.review_providers(cfg, "opus", "astra")
        git_out = gitcall.git_out

        def bare(name):
            path = self.root / f"{name}.git"
            run.git(self.root, "clone", "--bare", str(self.remote), str(path))
            return path

        def branch_tip(remote_path, branch):
            return run.git(remote_path, "rev-parse", "--verify", "--quiet",
                           f"refs/heads/{branch}", check=False)

        def make_run(name, *, join=True, receipt_digest=None, **files):
            branch = f"ak/{name}"
            base = run.git(self.repo, "rev-parse", "origin/main")
            run.git(self.repo, "checkout", "-b", branch, base)
            for path, text in {"work.txt": "work\n", **files}.items():
                (self.repo / path).write_text(text)
            self.commit(name)
            identity = run.commit_identity(self.repo)
            directory = config.RUNS / name
            directory.mkdir()
            (directory / "task.md").write_text(
                f"# {name}\n\n## Done when\n```bash\ntrue\n```\n")
            said = []
            state = {
                "run_id": name, "title": name, "state": "running", "verdict": "PASS", "rounds": 3,
                "repo": str(self.repo), "worktree": str(self.repo), "branch": branch,
                "base": "origin/main", "target": "main", "base_sha": base,
                "executor": "opus", "reviewer": "astra", "merge_method": "squash",
                "merged": False, "merge_failed": False, "merge_note": None,
                "review": {"executor": "opus", "executor_provider": exec_p,
                           "reviewer": "astra", "reviewer_provider": rev_p,
                           "returncode": 0, "verdict": "PASS", "done_when": True,
                           "passed_head_sha": identity["head_sha"], **identity},
                "round_summaries": [{"round": 1, "verdict": "PASS", "done_when": True,
                                     "summary": "work", **identity}],
                **({"origin_digest": receipt_digest} if receipt_digest else {}),
                **({} if join else {"state": "waiting",
                                    "waiting_on": {"line": self.turn.name, "joined": 9}}),
            }
            record.save_state(directory, state)
            lp = run.Loop(cfg, directory, state, {}, said.append, self.repo, "", ["true"], "")
            if join:
                with patch.object(local_clone, "origin_digests", wraps=local_clone.origin_digests) as reads:
                    self.assertFalse(delivery.join_line(lp, "origin/main", lambda: delivery.push(lp)))
                reads.assert_called_once_with(self.repo)
                self.assertEqual(lp.state["waiting_on"]["line"], self.turn.name)
                self.assertRegex(lp.state["delivery_origin_digest"], r"^[0-9a-f]{64}$")
                self.assertRegex(lp.state["delivery_fetch_digest"], r"^[0-9a-f]{64}$")
            return lp, said

        def deliver_ready(lp, deliver=None):
            lp.state = record.read_state(lp.run_dir)
            lp.state.update(state="running", merge_failed=False, merge_note=None)
            lp.write()
            run.git(self.repo, "checkout", lp.state["branch"])
            return delivery.land_from_line(lp, "origin/main", deliver or (lambda: delivery.push(lp)))

        second = bare("secret-redirect")
        lp, said = make_run("redirected", receipt_digest="a" * 64, **{"redirected.txt": "r\n"})
        initial_digest = lp.state["delivery_origin_digest"]
        self.assertEqual(initial_digest, local_clone.origin_digest(self.repo))
        self.assertEqual(record.read_state(lp.run_dir)["origin_digest"], "a" * 64)
        self.advance()
        land.check_line(self.turn)
        # A line retry (moved target -> rejoin_line) preserves the join-time digest.
        self.advance(**{"moved.txt": "moved\n"})
        self.assertFalse(deliver_ready(lp))
        self.assertEqual(record.read_state(lp.run_dir)["delivery_origin_digest"], initial_digest)
        land.check_line(self.turn)

        def assert_refused(case, mutate, restore, *, deliver=None):
            with self.subTest(case=case):
                pushes = []

                def track(wt, *args, **kw):
                    if args and args[0] == "push":
                        pushes.append(args)
                    return git_out(wt, *args, **kw)

                verdict = self.wait(lp.run_dir)
                said.clear()
                mutate()
                try:
                    self.assertEqual(delivery.turn_path(lp, "origin/main"), self.turn)
                    with patch.object(gitcall, "git_out", side_effect=track):
                        self.assertFalse(deliver_ready(lp, deliver))
                finally:
                    restore()
                saved = record.read_state(lp.run_dir)
                self.assertEqual(pushes, [])
                self.assertTrue(saved["merge_failed"])
                self.assertTrue(saved["merge_note"])
                self.assertEqual(saved["waiting_on"], verdict)
                self.assertEqual(saved["delivery_origin_digest"], initial_digest)
                self.assertEqual(saved["origin_digest"], "a" * 64)
                self.assertFalse(saved.get("delivery_sha"))
                self.assertEqual(branch_tip(self.remote, "ak/redirected"), "")
                self.assertEqual(branch_tip(second, "ak/redirected"), "")
                for text in (saved["merge_note"], (lp.run_dir / "run.json").read_text(), *said):
                    self.assertNotIn("secret-redirect", text)

        assert_refused(
            "replace-pushurl",
            lambda: run.git(self.repo, "remote", "set-url", "--push", "origin", str(second)),
            lambda: run.git(self.repo, "config", "--unset-all", "remote.origin.pushurl", check=False))
        assert_refused(
            "add-pushurl",
            lambda: (run.git(self.repo, "remote", "set-url", "--push", "origin", str(self.remote)),
                     run.git(self.repo, "remote", "set-url", "--add", "--push", "origin", str(second))),
            lambda: run.git(self.repo, "config", "--unset-all", "remote.origin.pushurl", check=False))
        assert_refused(
            "pushInsteadOf",
            lambda: run.git(self.repo, "config", f"url.{second}.pushInsteadOf", str(self.remote)),
            lambda: run.git(self.repo, "config", "--unset-all",
                            f"url.{second}.pushInsteadOf", check=False))

        legacy_origin = self.repo / ".git" / "remotes" / "origin"

        def unreadable_before_push():
            run.git(self.repo, "config", "--unset-all", "remote.origin.url")
            legacy_origin.mkdir(parents=True)
            try:
                return delivery.push(lp)
            finally:
                legacy_origin.rmdir()
                run.git(self.repo, "config", "remote.origin.url", str(self.remote))

        assert_refused("unreadable-origin", lambda: None, lambda: None, deliver=unreadable_before_push)

        # Malformed origin config on a green wake reports unreadable settings via both paths.
        cfg_path = self.repo / ".git" / "config"
        raw_cfg = cfg_path.read_bytes()
        run.git(self.repo, "checkout", lp.state["branch"])
        head_before = run.git(self.repo, "rev-parse", "HEAD")
        lp.state = record.read_state(lp.run_dir)
        lp.state.update(state="running", merge_failed=False, merge_note=None)
        lp.write()
        cfg_path.write_bytes(raw_cfg + b'\n[remote "origin"]\n\tpushurl\n')
        try:
            self.assertFalse(delivery.land_from_line(lp, "origin/main", lambda: delivery.push(lp)))
            direct_note = record.read_state(lp.run_dir)["merge_note"]
            with patch.object(delivery.shutil, "which", return_value="/fixture/gh"), \
                    patch.object(delivery, "rights", return_value=("acme/widget", "WRITE")):
                self.assertFalse(delivery.merge(lp))
            merge_note = record.read_state(lp.run_dir)["merge_note"]
        finally:
            cfg_path.write_bytes(raw_cfg)
        self.assertIn("cannot read origin", direct_note.lower())
        self.assertIn("cannot read origin", merge_note.lower())
        self.assertEqual(run.git(self.repo, "rev-parse", "HEAD"), head_before)

        # A push retry inside git_push rechecks before sending to origin again.
        pushes = []

        def reject_once(wt, *args, **kw):
            if args and args[0] == "push":
                pushes.append(args)
                return 1, "! [remote rejected] ak/redirected -> ak/redirected (failed)"
            return git_out(wt, *args, **kw)

        def redirect_during_retry(_seconds):
            run.git(self.repo, "remote", "set-url", "--push", "origin", str(second))

        said.clear()
        with patch.object(gitcall, "git_out", side_effect=reject_once), \
                patch.object(delivery, "time", Clock(redirect_during_retry)):
            self.assertFalse(deliver_ready(lp))
        run.git(self.repo, "config", "--unset-all", "remote.origin.pushurl", check=False)
        saved = record.read_state(lp.run_dir)
        self.assertEqual(len(pushes), 1)
        self.assertTrue(saved["merge_failed"])
        self.assertFalse(saved.get("delivery_sha"))
        self.assertEqual(branch_tip(second, "ak/redirected"), "")
        for text in (saved["merge_note"], (lp.run_dir / "run.json").read_text(), *said):
            self.assertNotIn("secret-redirect", text)

        # A timeout retry inside gitcall.tool_run also rechecks before retrying git push.
        timeout_pushes = []
        real_run_capped = gitcall.run_capped

        def timeout_once(cmd, **kw):
            if cmd[:4] == ["git", "-C", str(self.repo), "push"]:
                timeout_pushes.append(cmd)
                if len(timeout_pushes) == 1:
                    raise subprocess.TimeoutExpired(cmd, kw["timeout"])
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return real_run_capped(cmd, **kw)

        said.clear()
        with patch.object(gitcall, "run_capped", side_effect=timeout_once), \
                patch.object(gitcall, "time", Clock(redirect_during_retry)):
            self.assertFalse(deliver_ready(lp))
        run.git(self.repo, "config", "--unset-all", "remote.origin.pushurl", check=False)
        saved = record.read_state(lp.run_dir)
        self.assertEqual(len(timeout_pushes), 1)
        self.assertTrue(saved["merge_failed"])
        self.assertFalse(saved.get("delivery_sha"))
        for text in (saved["merge_note"], (lp.run_dir / "run.json").read_text(), *said):
            self.assertNotIn("secret-redirect", text)

        # Restoring the original origin settings lets the queued run push normally.
        self.assertTrue(deliver_ready(lp))
        self.assertEqual(branch_tip(self.remote, "ak/redirected"),
                         record.read_state(lp.run_dir)["delivery_sha"])
        self.assertEqual(branch_tip(second, "ak/redirected"), "")
        self.assertEqual(record.read_state(lp.run_dir)["origin_digest"], "a" * 64)

        # A changed fetch URL on the same line (case-distinct mirror or query token) is refused
        # before fetch across green delivery, landing repair, and fresh join without leaking URLs.
        file_url = "file://localhost" + str(self.remote)
        run.git(self.repo, "remote", "set-url", "origin", file_url)
        file_turn = delivery.turn_path(lp, "origin/main")
        q_lp, q_said = make_run("query-check", join=False, **{"query.txt": "q\n"})
        q_lp.state.pop("waiting_on", None)
        q_lp.state["state"] = "running"
        q_lp.write()
        self.assertFalse(delivery.join_line(q_lp, "origin/main", lambda: delivery.push(q_lp)))
        self.assertEqual(q_lp.state["waiting_on"]["line"], file_turn.name)
        q_head, q_base = run.git(self.repo, "rev-parse", "HEAD"), q_lp.state["base_sha"]
        land.check_line(file_turn)
        mirror = self.remote.with_name("Origin.git")
        run.git(self.root, "clone", "--bare", str(self.remote), str(mirror))
        run.git(mirror, "fetch", str(self.repo), "ak/query-check:main")
        try:
            run.git(self.repo, "remote", "set-url", "origin", "file://localhost" + str(mirror))
            self.assertEqual(delivery.turn_path(q_lp, "origin/main"), file_turn)
            self.assertFalse(deliver_ready(q_lp, lambda: self.fail("mirror pushed")))
            m_saved = record.read_state(q_lp.run_dir)
            self.assertTrue(m_saved["merge_failed"] and not m_saved.get("on_target"))
            self.assertEqual((run.git(self.repo, "rev-parse", "HEAD"), m_saved["base_sha"]),
                             (q_head, q_base))

            run.git(self.repo, "remote", "set-url", "origin", file_url + "?token=secret-query-token")
            self.assertEqual(delivery.turn_path(q_lp, "origin/main"), file_turn)
            self.assertFalse(deliver_ready(q_lp))
            check_log = q_lp.run_dir / "pr-checks.log"
            check_log.write_text("required checks failed: fixture\n")
            for waiting_on in ({**self.wait(q_lp.run_dir), "fix": {"line": "red", "log": str(check_log)}},
                               None):
                q_lp.state = record.read_state(q_lp.run_dir)
                q_lp.state.update(state="running", merge_failed=False, merge_note=None)
                if waiting_on is None:
                    q_lp.state.pop("waiting_on", None)
                else:
                    q_lp.state["waiting_on"] = waiting_on
                q_lp.write()
                with patch.object(delivery.shutil, "which", return_value="/fixture/gh"), \
                        patch.object(delivery, "rights", return_value=("acme/widget", "WRITE")):
                    self.assertFalse(delivery.merge(q_lp))
                q_saved = record.read_state(q_lp.run_dir)
                self.assertTrue(q_saved["merge_failed"])
                for text in (q_saved["merge_note"], (q_lp.run_dir / "run.json").read_text(), *q_said):
                    self.assertNotIn("secret-query-token", text)
        finally:
            run.git(self.repo, "remote", "set-url", "origin", str(self.remote))

        # Failed integration before joining does not pin a stale digest; a separate push
        # destination configured before the first actual join is honored.
        separate = bare("separate-push")
        sep_lp, _ = make_run("separate", join=False, receipt_digest="b" * 64,
                             **{"separate.txt": "s\n"})
        sep_lp.state.pop("waiting_on", None)
        sep_lp.state["state"] = "running"
        sep_lp.write()
        offline = self.root / "offline.git"
        self.remote.rename(offline)
        try:
            self.assertFalse(delivery.join_line(sep_lp, "origin/main", lambda: delivery.push(sep_lp)))
            self.assertNotIn("delivery_origin_digest", record.read_state(sep_lp.run_dir))
        finally:
            offline.rename(self.remote)
        run.git(self.repo, "remote", "set-url", "--push", "origin", str(separate))
        sep_lp.state = record.read_state(sep_lp.run_dir)
        sep_lp.state.update(state="running", merge_failed=False, merge_note=None)
        sep_lp.write()
        self.assertFalse(delivery.join_line(sep_lp, "origin/main", lambda: delivery.push(sep_lp)))
        land.check_line(self.turn)
        self.assertTrue(deliver_ready(sep_lp))
        self.assertEqual(branch_tip(separate, "ak/separate"),
                         record.read_state(sep_lp.run_dir)["delivery_sha"])
        self.assertEqual(branch_tip(self.remote, "ak/separate"), "")
        self.assertEqual(record.read_state(sep_lp.run_dir)["origin_digest"], "b" * 64)
        run.git(self.repo, "config", "--unset-all", "remote.origin.pushurl", check=False)

        # Compatibility: an older saved run without delivery_origin_digest still pushes.
        old_lp, _ = make_run("legacy", join=False, **{"legacy.txt": "old\n"})
        land.check_line(self.turn)
        self.assertTrue(deliver_ready(old_lp))
        self.assertEqual(branch_tip(self.remote, "ak/legacy"),
                         record.read_state(old_lp.run_dir)["delivery_sha"])

        # A push-only origin change does not block already-covered work or fork delivery, and a
        # refused head via delivery.merge still wakes the next green member immediately.
        covered_lp, _ = make_run("covered", **{"covered.txt": "c\n"})
        land.check_line(self.turn)
        run.git(self.repo, "push", "origin", "ak/covered:main")
        run.git(self.repo, "remote", "set-url", "--push", "origin", str(second))
        try:
            self.assertFalse(deliver_ready(covered_lp, lambda: self.fail("covered pushed")))
            cov = record.read_state(covered_lp.run_dir)
            self.assertTrue(cov["on_target"] and not cov["merge_failed"] and "waiting_on" not in cov)
        finally:
            run.git(self.repo, "config", "--unset-all", "remote.origin.pushurl", check=False)

        fork_lp, _ = make_run("forked", **{"forked.txt": "f\n"})
        land.check_line(self.turn)
        fork_remote = bare("fork-dest")
        run.git(self.repo, "remote", "add", "fork", str(fork_remote))
        run.git(self.repo, "remote", "set-url", "--push", "origin", str(second))
        try:
            def fake_gh(_cwd, *args, **_kw):
                return (0, "contributor") if args[:2] == ("api", "user") else (
                    0, "https://github.com/acme/widget/pull/42")

            fork_lp.state = record.read_state(fork_lp.run_dir)
            fork_lp.state["state"] = "running"
            fork_lp.write()
            run.git(self.repo, "checkout", "ak/forked")
            with patch.object(delivery.shutil, "which", return_value="/fixture/gh"), \
                    patch.object(delivery, "rights", return_value=("acme/widget", "READ")), \
                    patch.object(gitcall, "gh", side_effect=fake_gh):
                self.assertFalse(delivery.merge(fork_lp))
            fork_saved = record.read_state(fork_lp.run_dir)
            self.assertFalse(fork_saved["merge_failed"])
            self.assertEqual(fork_saved["pr"], "https://github.com/acme/widget/pull/42")
            self.assertEqual(branch_tip(fork_remote, "ak/forked"),
                             run.git(self.repo, "rev-parse", "ak/forked"))
            self.assertEqual(branch_tip(self.remote, "ak/forked"), "")
            self.assertEqual(branch_tip(second, "ak/forked"), "")
            fork_lp.state = record.read_state(fork_lp.run_dir)
            fork_lp.state.pop("waiting_on", None)
            fork_lp.state["state"] = "pass"
            fork_lp.write()
        finally:
            run.git(self.repo, "config", "--unset-all", "remote.origin.pushurl", check=False)
            run.git(self.repo, "remote", "remove", "fork", check=False)

        head_lp, _ = make_run("head-refused", **{"head.txt": "h\n"})
        tail_lp, _ = make_run("tail-next", **{"tail.txt": "t\n"})
        land.check_line(self.turn)
        run.git(self.repo, "remote", "set-url", "--push", "origin", str(second))
        try:
            self.wake.reset_mock()
            head_lp.state = record.read_state(head_lp.run_dir)
            head_lp.state["state"] = "running"
            head_lp.write()
            run.git(self.repo, "checkout", "ak/head-refused")
            with patch.object(delivery.shutil, "which", return_value="/fixture/gh"), \
                    patch.object(delivery, "rights", return_value=("acme/widget", "WRITE")):
                self.assertFalse(delivery.merge(head_lp))
            self.assertTrue(record.read_state(head_lp.run_dir)["merge_failed"])
            self.assertEqual([c.args[0] for c in self.wake.call_args_list], [tail_lp.run_dir.name])
        finally:
            run.git(self.repo, "config", "--unset-all", "remote.origin.pushurl", check=False)

    def advance_release(self):
        tip = gitcall.git(self.remote, "commit-tree", "release^{tree}", "-p", "release",
                          "-m", "advance release", env=gitcall.STAMP)
        run.git(self.remote, "update-ref", "refs/heads/release", tip)
        return tip

    def test_narrow_clone_follows_advanced_target(self):
        mapping = "+refs/heads/main:refs/remotes/origin/main"
        run.git(self.repo, "config", "remote.origin.fetch", mapping)
        run.git(self.remote, "update-ref", "refs/heads/release", self.base)
        self.assertEqual(run.fetch_branches(self.repo)[0], 0)
        turn = delivery.merge_lock_path(str(self.remote), "origin/release")
        member = self.member(once="true")
        state = record.read_state(member)
        state.update(base="origin/release", target="release")
        state["waiting_on"]["line"] = turn.name
        record.save_state(member, state)
        land.check_line(turn)
        checked = self.wait(member)["land"]

        tip = self.advance_release()
        self.advance()
        main = run.git(self.remote, "rev-parse", "main")
        lp = self.delivering(member, [])
        run.git(self.repo, "config", "rebase.updateRefs", "true")
        run.git(self.repo, "branch", "backup")
        run.git(self.repo, "config", f"branch.{state['branch']}.remote", "origin")
        run.git(self.repo, "config", f"branch.{state['branch']}.merge", "refs/heads/main")

        def deliver():
            self.assertEqual(run.git(self.repo, "rev-parse", "HEAD^"), tip)
            self.assertEqual(lp.state["final_check"]["tree_sha"], checked)
            lp.state.update(state="pass", merged=True)
            return True

        with patch.object(gitcall, "fetch", wraps=gitcall.fetch) as fetch:
            self.assertTrue(delivery.land_from_line(lp, "origin/release", deliver))
        self.assertEqual(fetch.call_count, 2)
        self.assertIn("--no-recurse-submodules", fetch.call_args.args)
        self.assertEqual(record.read_state(member)["target_sha"], tip)
        self.assertEqual(run.git(self.repo, "rev-parse", "backup"), state["review"]["head_sha"])
        self.assertEqual(run.git(self.repo, "rev-parse", "origin/release"), self.base)
        self.assertEqual(run.git(self.repo, "rev-parse", "origin/main"), main)
        self.assertEqual(run.git(self.repo, "rev-parse", "FETCH_HEAD"), main)
        self.assertEqual(run.git(self.repo, "config", "--get-all", "remote.origin.fetch"), mapping)

    def test_sibling_fetch_cannot_change_delivery_tip(self):
        first = self.member("first", joined=1, **{"first.txt": "1\n"})
        second = self.member("second", joined=2, **{"second.txt": "2\n"})
        self.advance()
        origin_tip = run.git(self.remote, "rev-parse", "refs/heads/main")
        land.check_line(self.turn)

        # A second local bare clone whose main has a different commit with the identical tree.
        other, other_turn = self.same_tree_clone()
        other_tip = gitcall.git(other, "commit-tree", run.git(other, "rev-parse", "main^{tree}"),
                                "-p", self.base, "-m", "unrelated main", env=gitcall.STAMP)
        self.assertNotEqual(other_tip, origin_tip)
        run.git(other, "update-ref", "refs/heads/main", other_tip)

        # 1. Sibling worktree fetches `other` into refs/remotes/origin/main after every fetch,
        #    including across land_from_line and do_merge's initial and HTTP 502 retry gates.
        sibling = self.root / "sibling"
        run.git(self.repo, "worktree", "add", "--detach", str(sibling), self.base)
        real_fetch = gitcall.fetch
        raced = []

        def fetch_then_sibling(wt, *args, **kw):
            res = real_fetch(wt, *args, **kw)
            raced.append(args)
            run.git(sibling, "fetch", str(other), "+refs/heads/main:refs/remotes/origin/main")
            return res

        url = "https://github.com/acme/widget/pull/1"
        lp = self.delivering(first, [])
        delivered_parent, merge_calls = [], []

        def deliver_first():
            self.assertEqual(run.git(self.repo, "rev-parse", "refs/remotes/origin/main"), other_tip)
            delivered_parent.append(run.git(self.repo, "rev-parse", "HEAD^"))
            lp.state["delivery_sha"] = run.git(self.repo, "rev-parse", "HEAD")

            def fake_gh(_cwd, *args, **_kw):
                self.assertEqual(args[:2], ("pr", "merge"))
                merge_calls.append(args)
                return (1, "HTTP 502") if len(merge_calls) == 1 else (0, "")

            def fake_merged(*_args):
                run.git(self.repo, "push", "origin", "HEAD:main")
                lp.state.update(state="pass", merged=True)
                return True

            pr_info = {"state": "open", "mergeable": True,
                       "head": {"sha": lp.state["delivery_sha"]}, "base": {"ref": "main"}}
            with patch.object(delivery, "require_review_pass"), \
                    patch.object(delivery, "merge_body", return_value=[]), \
                    patch.object(delivery, "pr_head", return_value=pr_info), \
                    patch.object(delivery, "merged", side_effect=fake_merged), \
                    patch.object(delivery.history, "close_step"), \
                    patch.object(delivery.history, "open_step"), \
                    patch.object(delivery.time, "sleep"), \
                    patch.object(gitcall, "gh", side_effect=fake_gh):
                return delivery.do_merge(lp, url, "origin/main")

        try:
            with patch.object(gitcall, "fetch", side_effect=fetch_then_sibling):
                self.assertTrue(delivery.land_from_line(lp, "origin/main", deliver_first))
        finally:
            run.git(self.repo, "worktree", "remove", "--force", str(sibling))
        self.assertGreaterEqual(len(raced), 4)
        self.assertEqual(len(merge_calls), 2)
        self.assertEqual(delivered_parent, [origin_tip])
        self.assertEqual(record.read_state(first)["base_sha"], origin_tip)
        self.assertEqual(record.read_state(first)["target_sha"], origin_tip)
        main_tip = run.git(self.remote, "rev-parse", "refs/heads/main")
        self.assertEqual(run.git(self.remote, "rev-parse", f"{main_tip}^"), origin_tip)

        # 2. A custom fetch refspec mapping origin/main to decoy still integrates and merges onto main.
        decoy_tip = gitcall.git(self.remote, "commit-tree",
                                run.git(self.remote, "rev-parse", f"{main_tip}^{{tree}}"),
                                "-p", origin_tip, "-m", "decoy branch", env=gitcall.STAMP)
        self.assertNotEqual(decoy_tip, main_tip)
        run.git(self.remote, "update-ref", "refs/heads/decoy", decoy_tip)
        lp = self.delivering(second, [])
        custom_parent, custom_merges = [], []

        def deliver_second():
            self.assertEqual(run.git(self.repo, "rev-parse", "refs/remotes/origin/main"), decoy_tip)
            custom_parent.append(run.git(self.repo, "rev-parse", "HEAD^"))
            lp.state["delivery_sha"] = run.git(self.repo, "rev-parse", "HEAD")

            def fake_gh(_cwd, *args, **_kw):
                self.assertEqual(args[:2], ("pr", "merge"))
                custom_merges.append(args)
                return 0, ""

            def fake_merged(*_args):
                run.git(self.repo, "push", "origin", "HEAD:main")
                lp.state.update(state="pass", merged=True)
                return True

            with patch.object(delivery, "require_review_pass"), \
                    patch.object(delivery, "merge_body", return_value=[]), \
                    patch.object(delivery, "merged", side_effect=fake_merged), \
                    patch.object(gitcall, "gh", side_effect=fake_gh):
                return delivery.do_merge(lp, url, "origin/main")

        run.git(self.repo, "config", "remote.origin.fetch", "+refs/heads/decoy:refs/remotes/origin/main")
        try:
            self.assertTrue(delivery.land_from_line(lp, "origin/main", deliver_second))
        finally:
            run.git(self.repo, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
        self.assertEqual(len(custom_merges), 1)
        self.assertEqual(custom_parent, [main_tip])
        self.assertEqual(record.read_state(second)["target_sha"], main_tip)

        # 3. Line change during remote_tip and lookup failure both stop delivery and hand off.
        race_a = self.member("race-a", joined=3, **{"race-a.txt": "a\n"})
        race_b = self.member("race-b", joined=4, **{"race-b.txt": "b\n"})
        land.check_line(self.turn)
        real_tip = delivery.remote_tip

        def assert_stopped(lp_run, next_name, patch_ctx=None):
            verdict = self.wait(lp_run.run_dir)
            head = run.git(lp_run.wt, "rev-parse", "HEAD")
            self.wake.reset_mock()
            if patch_ctx is not None:
                with patch_ctx:
                    ok = delivery.land_from_line(
                        lp_run, f"origin/{lp_run.target}", lambda: self.fail("delivered"))
            else:
                ok = delivery.land_from_line(
                    lp_run, f"origin/{lp_run.target}", lambda: self.fail("delivered"))
            self.assertFalse(ok)
            saved = record.read_state(lp_run.run_dir)
            self.assertTrue(saved["merge_failed"])
            self.assertEqual(saved["waiting_on"], verdict)
            self.assertNotIn("final_check", saved)
            self.assertEqual(run.git(lp_run.wt, "rev-parse", "HEAD"), head)
            self.assertEqual([c.args[0] for c in self.wake.call_args_list], [next_name])
            return saved

        def switch_during_lookup(cwd, source, ref, **kw):
            res = real_tip(cwd, source, ref, **kw)
            run.git(cwd, "remote", "set-url", "origin", str(other))
            return res

        lp = self.delivering(race_a, [])
        try:
            saved = assert_stopped(lp, race_b.name,
                                   patch.object(delivery, "remote_tip", side_effect=switch_during_lookup))
            self.assertIn(self.turn.name, saved["merge_note"])
            self.assertIn(other_turn.name, saved["merge_note"])
        finally:
            run.git(self.repo, "remote", "set-url", "origin", str(self.remote))

        offline = self.root / "offline.git"

        def hide_origin_after_fetch(wt, *args, **kw):
            res = real_fetch(wt, *args, **kw)
            self.remote.rename(offline)
            return res

        lp = self.delivering(race_a, [])
        try:
            saved = assert_stopped(lp, race_b.name,
                                   patch.object(gitcall, "fetch", side_effect=hide_origin_after_fetch))
            self.assertIn("refs/heads/main", saved["merge_note"])
        finally:
            if offline.exists():
                offline.rename(self.remote)

        # 4. Single-branch partial clone: non-default target available locally, absent commit
        #    (must not trigger a promisor lazy fetch), and deleted remote branch with stale ref.
        release_tip = run.git(self.remote, "rev-parse", "refs/heads/main")
        run.git(self.remote, "update-ref", "refs/heads/release", release_tip)
        run.git(self.remote, "config", "uploadpack.allowFilter", "true")
        run.git(self.remote, "config", "uploadpack.allowAnySHA1InWant", "true")
        single = self.root / "single"
        run.git(self.root, "clone", "--single-branch", "--branch", "main", "--filter=blob:none",
                self.remote.as_uri(), str(single))
        run.git(single, "config", "user.name", "fixture")
        run.git(single, "config", "user.email", "fixture@localhost")
        release_turn = delivery.merge_lock_path(self.remote.as_uri(), "origin/release")

        def release_member(name, joined, base_commit, **files):
            branch = f"ak/{name}"
            run.git(single, "checkout", "-b", branch, base_commit)
            for path, text in files.items():
                (single / path).write_text(text)
            run.git(single, "add", ".")
            run.git(single, "commit", "-m", name)
            identity = run.commit_identity(single)
            tree = run.git(single, "merge-tree", "--write-tree", release_tip, "HEAD")
            directory = config.RUNS / name
            directory.mkdir()
            state = {
                "run_id": name, "state": "waiting", "rounds": 3, "scope": "none",
                "repo": str(single), "worktree": str(single), "branch": branch,
                "base": "origin/release", "target": "release", "base_sha": base_commit,
                "merge_method": "squash",
                "review": {"verdict": "PASS", "done_when": True,
                           "passed_head_sha": identity["head_sha"], **identity},
                "waiting_on": {"line": release_turn.name, "joined": joined,
                               "land": tree, "tested": tree},
            }
            record.save_state(directory, state)
            return directory

        def release_lp(directory):
            state = record.read_state(directory)
            state.update(state="running", merge_failed=False, merge_note=None)
            lp_rel = SimpleNamespace(state=state, wt=single, run_dir=directory,
                                     base_sha=state["base_sha"], target="release", log=lambda _: None)
            lp_rel.write = lambda: record.save_state(directory, lp_rel.state)
            lp_rel.write()
            run.git(single, "checkout", state["branch"])
            return lp_rel

        rel_a = release_member("rel-a", 1, self.base, **{"rel-a.txt": "a\n"})
        rel_b = release_member("rel-b", 2, self.base, **{"rel-b.txt": "b\n"})
        rel_c = release_member("rel-c", 3, self.base, **{"rel-c.txt": "c\n"})
        self.assertEqual(run.git(single, "rev-parse", "--verify", "--quiet",
                                 "refs/remotes/origin/release", check=False), "")
        lp_a = release_lp(rel_a)
        rel_parent = []

        def deliver_rel():
            rel_parent.append(run.git(single, "rev-parse", "HEAD^"))
            lp_a.state.update(state="pass", merged=True)
            return True

        with patch.object(gitcall, "fetch", wraps=gitcall.fetch) as fetch:
            self.assertTrue(delivery.land_from_line(lp_a, "origin/release", deliver_rel))
        fetch.assert_called_once_with(single, "origin", "--prune", check=True)
        self.assertEqual(rel_parent, [release_tip])
        self.assertEqual(record.read_state(rel_a)["target_sha"], release_tip)

        # Release moves back after advertising a new commit. A successful fetch of the old
        # tip cannot substitute for that commit, nor may a local probe lazily fetch it.
        advanced_tip = self.advance_release()
        run.git(single, "update-ref", "refs/remotes/origin/release", release_tip)

        def rewind_after_lookup(cwd, source, ref, **kw):
            res = real_tip(cwd, source, ref, **kw)
            run.git(self.remote, "update-ref", ref, release_tip, advanced_tip)
            return res

        saved = assert_stopped(release_lp(rel_b), rel_c.name,
                               patch.object(delivery, "remote_tip", side_effect=rewind_after_lookup))
        self.assertIn("not locally available", saved["merge_note"])
        self.assertEqual(gitcall.git(single, "rev-parse", "--verify", "--quiet",
                                     f"{advanced_tip}^{{commit}}", check=False,
                                     env=delivery._LOCAL_OBJECT_ENV), "")

        # Delete release on origin while single still keeps its stale tracking ref.
        run.git(self.remote, "update-ref", "-d", "refs/heads/release")
        saved = assert_stopped(release_lp(rel_b), rel_c.name)
        self.assertIn("refs/heads/release", saved["merge_note"])
        self.assertEqual(run.git(single, "rev-parse", "--verify", "--quiet",
                                 "refs/remotes/origin/release", check=False), release_tip)


if __name__ == "__main__":
    unittest.main()
