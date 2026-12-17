"""A full landing saves only the costs of the suite its checked tree declares."""

import hashlib
import json
import time
import unittest
from unittest.mock import patch

from test_delivery_landing_observations import LandingHistoryFixture, NAMING, ONCE, PIECES
from fixtures.akline import rules
from fixtures.clock import Clock
from agentkit import gate, gitcall, land, record, run, suite_maintenance, suite_times, worker

PROJECT = "abcd1234abcd"
TARGET = """if [ "$AK_SHARD" = 1/2 ]; then echo 'PASS  base.txt (180.0s)'; fi"""
NEW = TARGET.replace("180.0", "22.0")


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
