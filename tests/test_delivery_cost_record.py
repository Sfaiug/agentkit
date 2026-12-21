"""A full landing saves only the costs of the suite its checked tree declares."""

import hashlib
import json
import math
import os
import time
import unittest
from unittest.mock import patch

from test_delivery_landing_observations import LandingHistoryFixture, NAMING, ONCE, PIECES
from test_delivery_local_objects import git
from fixtures.akline import rules
from fixtures.clock import Clock
from fixtures.sandbox import Sandbox
from agentkit import config, gate, gitcall, land, record, run, suite_maintenance, suite_times, worker
from agentkit.verification_admission import source

PROJECT = "abcd1234abcd"
TARGET = """if [ "$AK_SHARD" = 1/2 ]; then echo 'PASS  base.txt (180.0s)'; fi"""
NEW = TARGET.replace("180.0", "22.0")


class CostSource(Sandbox):
    def project(self, name, store=None):
        repo = self.root / name
        apart = ("--separate-git-dir", str(store)) if store else ()
        git(self.root, "init", "-q", *apart, str(repo))
        git(repo, "commit", "--allow-empty", "-qm", "base", env=gitcall.STAMP)
        return repo

    def test_exact_command_and_decimal_measurements_on_a_non_utf8_path(self):
        repo = self.project(os.fsdecode(b"acme-\xff"))
        store = (repo / ".git").resolve()
        found = store.stat()
        bound = [os.fsencode(store).hex(), found.st_dev, found.st_ino, TARGET, "11/10", "2"]
        key = hashlib.sha256(json.dumps(bound).encode()).hexdigest()
        self.assertEqual(source(repo, TARGET, 1.1, 2), key)
        self.assertEqual(source(repo, TARGET, 1.1, 2.0), key)
        for command, seconds, cpus in ((TARGET + " ", 1.1, 2), (TARGET, 1.2, 2), (TARGET, 1.1, 3)):
            other = source(repo, command, seconds, cpus)
            self.assertRegex(other, "^[0-9a-f]{64}$")
            self.assertNotEqual(other, key)
        self.assertNotEqual(source(repo, TARGET, 2**53, 2), source(repo, TARGET, 2**53 + 1, 2))

    def during(self, repo, change=lambda: None, restore=lambda: None, name="_checkout_env", plain=False):
        read = getattr(gitcall, name)

        def changed(*args, **kwargs):
            env = kwargs.get("env") or {}
            if plain and (env.get("GIT_COMMON_DIR") or env.get("GIT_DIR") != str(repo / ".git")):
                return read(*args, **kwargs)
            change()
            try:
                return read(*args, **kwargs)
            finally:
                restore()

        with patch.object(gitcall, name, side_effect=changed):
            return source(repo, TARGET, 4, 2)

    def test_linked_worktrees_share_a_source_only_with_their_own_store(self):
        repo, other, linked = self.project("acme"), self.project("other"), self.root / "linked"
        key = source(repo, TARGET, 4, 2)
        self.assertIsNotNone(key)
        advance = lambda: git(repo, "commit", "--allow-empty", "-qm", "next", env=gitcall.STAMP)
        self.assertEqual(self.during(repo, advance, name="_git_stdout"), key)
        add = lambda: git(repo, "worktree", "add", "-q", "--detach", str(linked))
        self.assertEqual(self.during(repo, add), key)
        directory = self.ended("linked", repo=str(linked))
        saved = hashlib.sha256(os.fsencode(f"{linked.resolve()}\n{TARGET}")).hexdigest()
        self.assertEqual(gate.suite_cost(TARGET, linked, directory)[0].name, f"suite-{saved}.json")
        self.assertEqual(self.during(linked, lambda: git(repo, "config", "ak.unrelated", "new")), key)
        self.assertEqual(source(linked, TARGET, 4, 2), key)
        directory = str(other / ".git")
        with patch.dict(os.environ, GIT_DIR=directory, GIT_COMMON_DIR=directory,
                        GIT_WORK_TREE=str(other)):
            self.assertEqual(source(linked, TARGET, 4, 2), key)
            self.assertIsNone(source(self.root, TARGET, 4, 2))

        link, target = gitcall.git_dir(linked) / "commondir", self.root / "location"
        link.unlink()
        link.symlink_to(target)
        point = lambda checkout: target.write_bytes(os.fsencode(checkout / ".git") + b"\n")
        point(other)
        self.assertIsNone(source(linked, TARGET, 4, 2))
        self.assertIn(self.during(linked, lambda: point(repo), lambda: point(other)), (key, None))

    def old_cost(self, stores, **extra):
        # Older landings keyed the record on the parent of the separate Git directory.
        key = hashlib.sha256(os.fsencode(f"{stores.resolve()}\n{TARGET}")).hexdigest()
        gate.write_suite_cost(config.STATE / f"suite-{key}.json", {
            "cpus": 1.8, "mem_mb": 970, "green_seconds": 180, "green_cpus": 1.8, **extra})

    def test_a_separate_store_keeps_its_old_landing_measurements(self):
        stores = self.root / "stores"
        stores.mkdir()
        repo = self.project("acme", stores / "acme.git")
        self.old_cost(stores)
        gate.inherit_suite_cost(ONCE, TARGET, repo)
        self.assertEqual(gate.suite_cost(ONCE, repo, None)[1:], (1.8, 970))
        self.assertEqual(gate.suite_cost(TARGET, repo, None)[1:], (1.8, 970))
        self.assertEqual((gate.green_seconds(TARGET, repo), gate.green_cpus(TARGET, repo)), (180, 1.8))

    def test_only_the_recorded_store_can_take_a_shared_parents_measurements(self):
        alpha, beta = (self.project(name, self.root / f"{name}.git") for name in ("alpha", "beta"))
        self.old_cost(self.root)
        default = gate.HEAVY_CPUS, gate.HEAVY_MEM_MB
        self.assertEqual(gate.suite_cost(TARGET, alpha, None)[1:], default)
        self.old_cost(self.root, green_source=source(alpha, TARGET, 180, 1.8))
        self.assertEqual(gate.suite_cost(TARGET, beta, None)[1:], default)
        self.assertEqual(gate.suite_cost(TARGET, alpha, None)[1:], (1.8, 970))

    def test_sibling_stores_have_distinct_costs_and_sources_even_after_a_move(self):
        alpha, beta = (self.project(name, self.root / f"{name}.git") for name in ("alpha", "beta"))
        gate.write_suite_cost(gate.suite_cost(TARGET, alpha, None)[0], {"cpus": 1.8, "mem_mb": 970})
        gate.inherit_suite_cost(ONCE, TARGET, beta)
        self.assertEqual(gate.suite_cost(ONCE, beta, None)[1:], (gate.HEAVY_CPUS, gate.HEAVY_MEM_MB))
        gate.write_suite_cost(gate.suite_cost(TARGET, beta, None)[0], {"cpus": 0.9, "mem_mb": 510})
        first, second = (self.ended(repo.name, repo=str(repo)) for repo in (alpha, beta))
        self.assertNotEqual(gate.suite_cost(TARGET, alpha, first)[0],
                            gate.suite_cost(TARGET, beta, second)[0])
        key = source(beta, TARGET, 4, 2)
        self.assertIsNotNone(key)
        self.assertNotEqual(source(alpha, TARGET, 4, 2), key)
        git(beta, "init", "-q", "--separate-git-dir", str(self.root / "gamma.git"))
        git(alpha, "init", "-q", "--separate-git-dir", str(self.root / "beta.git"))
        self.assertEqual(gate.suite_cost(TARGET, alpha, None)[1:], (1.8, 970))
        self.assertEqual(gate.suite_cost(TARGET, beta, None)[1:], (0.9, 510))
        for repo in (alpha, beta):
            moved = source(repo, TARGET, 4, 2)
            self.assertIsNotNone(moved)
            self.assertNotEqual(moved, key)

    def test_only_the_store_verified_for_this_checkout_can_supply_its_identity(self):
        active, spare, pending = (self.root / name for name in ("active", "spare", "pending"))
        active.mkdir()
        spare.mkdir()
        store, neighbor = active / "repo.git", spare / "repo.git"
        repo, other = self.project("acme", store), self.project("other", neighbor)
        git(other, "config", "core.worktree", str(other))
        key = source(repo, TARGET, 4, 2)
        self.assertIsNotNone(key)
        pointer = repo / ".git"
        original, foreign = pointer.read_bytes(), (other / ".git").read_bytes()
        for name, initial, temporary in (("common_dir", original, foreign),
                                         ("_checkout_env", foreign, original)):
            pointer.write_bytes(initial)
            observed = self.during(repo, lambda: pointer.write_bytes(temporary),
                                   lambda: pointer.write_bytes(initial), name)
            self.assertIn(observed, (key, None))

        def swap(left=active, right=spare):
            left.rename(pending)
            right.rename(left)
            pending.rename(right)

        pointer.write_bytes(original)
        swap()
        for name, plain in (("_checkout_env", False), ("_git_stdout", False), ("_git_stdout", True)):
            self.assertIn(self.during(repo, swap, swap, name, plain), (key, None))
        swap()
        observed = self.during(repo, restore=lambda: swap(store, neighbor), name="common_dir")
        self.assertIn(observed, (key, None))
        swap(store, neighbor)
        git(other, "config", "--unset", "core.worktree")
        git(other, "tag", "-a", "candidate", "-m", "annotated", env=gitcall.STAMP)
        git(other, "symbolic-ref", "HEAD", "refs/tags/candidate")
        self.assertIn(self.during(repo, restore=swap, name="common_dir"), (key, None))

    def test_invalid_inputs_and_unavailable_checkout(self):
        repo = self.project("acme")
        for bad in (True, False, None, "2", 0, -1, math.inf, -math.inf, math.nan):
            with self.subTest(bad=bad):
                self.assertIsNone(source(repo, TARGET, bad, 2))
                self.assertIsNone(source(repo, TARGET, 4, bad))
        for command in ("", None, 1):
            self.assertIsNone(source(repo, command, 4, 2))
        self.assertIsNone(source("", TARGET, 4, 2))    # git -C "" would use the caller's checkout
        with patch.object(gitcall, "common_dir", side_effect=gitcall.Stopped), self.assertRaises(gitcall.Stopped):
            source(repo, TARGET, 4, 2)
        git(repo, "symbolic-ref", "HEAD", "refs/heads/unborn")
        self.assertIsNone(source(repo, TARGET, 4, 2))


class CostRecord(LandingHistoryFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        run.git(self.repo, "config", "ak.repository", "123456789abc")
        run.git(self.repo, "config", "ak.suiteRepository", PROJECT)
        self.advance(**{"AGENTS.md": rules(TARGET)})
        self.base = run.git(self.repo, "rev-parse", "main")

    def assert_report(self, command, files):
        (raw,), = self.rows("SELECT maintenance FROM landing_decisions")
        self.assertEqual(json.loads(raw), {
            "repository_id": PROJECT, "suite": hashlib.sha256(command.encode()).hexdigest(),
            "total": 22.0, "pieces": 2, "files": files})

    def test_both_suites_run_but_only_the_new_price_belongs_to_the_tree(self):
        member = self.member("first", **{"AGENTS.md": rules(NEW)})
        land.check_line(self.turn)
        tree = self.wait(member)["land"]
        (head,), = self.rows("SELECT head_sha FROM landing_decisions")
        self.assertEqual(run.git(self.repo, "rev-parse", f"{head}^{{tree}}"), tree)
        self.assertEqual(self.rows("SELECT run_id, decision, tree_sha, outcome, after_check, "
                                   "through_check FROM landing_decisions"),
                         [("first", "check", tree, "pass", 0, 5)])
        self.assertCountEqual(self.rows("SELECT c.command, c.exit, c.repository_id" + PIECES),
                              [(ONCE, 0, None)] + [(f"AK_SHARD={k}/2 {cmd}", 0, PROJECT)
                                                   for cmd in (TARGET, NEW) for k in (1, 2)])
        self.assertEqual(suite_times.read(suite_times.handed(self.repo)), {"base.txt": 22.0})
        blob = run.git(self.repo, "rev-parse", f"{tree}:base.txt")
        self.assert_report(NEW, [["base.txt", blob, 22.0]])

    def test_a_missing_sample_never_falls_back_to_the_clean_target(self):
        member = self.member("first", **{"AGENTS.md": rules(NEW.replace("22.0", "unknown"))})
        land.check_line(self.turn)
        self.assertIn("land", self.wait(member))
        self.assertEqual(self.rows("SELECT outcome, through_check FROM landing_decisions"),
                         [("pass", 5)])
        self.assert_no_maintenance()

    def test_a_passing_split_refused_for_a_new_slow_file_keeps_its_failure(self):
        command = TARGET.replace("base.txt", "work.txt")
        member = self.member("first", **{"AGENTS.md": rules(command)})
        with patch.object(suite_maintenance, "expensive") as read:
            land.check_line(self.turn)
        read.assert_not_called()
        self.assertIn("fix", self.wait(member))
        self.assertEqual(self.rows("SELECT c.exit" + PIECES), [(0,)] * 5)
        self.assertEqual(self.rows("SELECT outcome, through_check FROM landing_decisions"),
                         [("fail", 5)])
        self.assert_no_maintenance()

    def test_a_known_empty_list_is_a_record(self):
        command = NEW.replace("base.txt", "base.txt::part")
        member = self.member("first", **{"AGENTS.md": rules(command)})
        land.check_line(self.turn)
        self.assertIn("land", self.wait(member))
        self.assert_report(command, [])

    def clone(self, **files):
        member = self.member("first", **files)
        state = record.read_state(member)
        scratch = self.root / "check"
        gitcall.clone_borrowing(self.repo, scratch, "--branch", state["branch"])
        return member, state, scratch, state["review"]["tree_sha"]

    def test_inventory_time_does_not_change_which_named_retries_fit(self):
        stack = self.clone(**{"AGENTS.md": rules(NAMING), "test_api.sh": "exit 1\n"})
        clock = Clock(time.sleep)
        for seconds, fits in ((4, True), (40, False)):
            suite_times._path(PROJECT).write_text(json.dumps({"test_api.sh": seconds}))
            with (self.subTest(seconds=seconds), patch.object(gate, "time", clock),
                  patch.object(land, "time", clock),
                  patch.object(worker, "boxed", wraps=worker.boxed) as piece,
                  patch.object(suite_times, "inventory", wraps=suite_times.inventory) as read):
                # Five seconds of checks, fifty more to read the first suite's timings.
                clock.monotonic = lambda: 100 + piece.call_count + 50 * read.call_count
                answer = land._check_tree(*stack, [TARGET, NAMING], lambda _: None, TARGET)
                read.assert_called_once()
                self.assertEqual(answer["fix"]["tests"], ["test_api.sh"])
                self.assertEqual(bool(answer["parts"]), fits)

    def test_an_unreadable_suite_key_cannot_charge_the_helper_repository(self):
        stack = self.clone()
        tool_run = gitcall.tool_run

        def timeout(cmd, **kw):
            if green.called and cmd[-1] == "ak.suiteRepository":
                return None, "", "git config timed out"
            return tool_run(cmd, **kw)

        with (patch.object(gate, "checked_green", wraps=gate.checked_green) as green,
              patch.object(gitcall, "tool_run", side_effect=timeout)):
            self.assertEqual(land._check_tree(*stack, [TARGET], lambda _: None, TARGET),
                             {"land": stack[3]})
        self.assertEqual(self.rows("SELECT c.repository_id, c.exit" + PIECES), [(PROJECT, 0)] * 2)
        self.assert_no_maintenance()

    def test_only_a_full_pass_with_a_successful_lookup_in_a_check_clone(self):
        member, state, scratch, tree = self.clone()

        def check(over=()):
            return land._check_tree(member, state, scratch, tree, [TARGET], lambda _: None,
                                    TARGET, over)

        self.assertEqual(check(), {"land": tree})
        with patch.object(suite_maintenance, "expensive", side_effect=RuntimeError("disk")) as read:
            self.assertEqual(check(("known",)), {"land": tree})
            read.assert_not_called()
            self.assertEqual(check(), {"land": tree})
            read.assert_called_once_with(scratch, tree, ({"base.txt": 180.0}, {}, 180.0, 2))
        with patch.object(suite_maintenance, "expensive", return_value=None):
            self.assertEqual(check(), {"land": tree})
        with patch.object(suite_maintenance, "expensive", side_effect=record.StopRequested):
            with self.assertRaises(record.StopRequested):
                check()
        rows = self.rows("SELECT outcome, through_check - after_check, maintenance "
                         "FROM landing_decisions ORDER BY rowid")
        self.assertEqual(json.loads(rows[0][2])["repository_id"], PROJECT)
        self.assertEqual(rows[1:], [("pass", 2, None)] * 3 + [(None, 2, None)])


if __name__ == "__main__":
    unittest.main()
