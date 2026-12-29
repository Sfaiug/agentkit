"""An expired health sample is the run as it stands once its deployment was checked.

Offline: `HealthAfterMerge` with temporary HOME, fake seats, and an injected clock.
"""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from test_health_after_merge import NOW, PR, HealthAfterMerge
from agentkit import config, handback, history, record, watch

DEPLOYED = "exit 0"
KEY = watch.after_merge_repo(PR)[3]
FAILS = f"{PR}; this merge is live and its health fails; "


class ExpiredSample(HealthAfterMerge):
    def expired(self, output, name="run-a", age=watch.AFTER_MERGE_WINDOW + 60, deployed=DEPLOYED,
                **extra):
        """A merge past its window, deployed long ago where `deployed`, its last probe failing;
        `extra` recorded too."""
        directory = self.merged(self.declare("exit 1", deployed), name=name, age=age)
        with record.record(directory) as current:
            current.update(health={"command": "exit 1", "output": output}, **extra)
            if deployed:
                current.update(deployed=deployed, deployed_passed=True, deployed_at=NOW - age)
        return directory

    def during_deployment(self, directory, passes=True, **replacement):
        """The follower records `replacement` while the tick checks that run's deployment, which
        `passes` or not; any other passes."""
        def probe(_repo, _sha, command, checked, **_kw):
            if checked[0] != directory:
                return True, ""
            self.probes.side_effect = None      # once, later probes run for real
            with record.record(directory) as current:
                current.update(replacement)
            return passes, ""

        self.probes.side_effect = probe

    def newer(self, unobserved=False):
        """An older red and a newer deployed release sampled failing at startup, or `unobserved`:
        no probe seen and its deployment still to be found, which the tick then checks."""
        older = self.expired("old red", deployed=None)
        newer = self.expired("stale-502", name="run-b", age=watch.AFTER_MERGE_WINDOW + 30)
        if unobserved:
            with record.record(newer) as current:
                current["health"] = {"command": "exit 1"}
                current.pop("deployed_at")
        return older, newer

    def test_an_ordinary_expiry_tells_the_oldest_red_once_and_consumes_each_members_evidence(self):
        older, newer = self.newer()
        self.tick()
        self.assertEqual(len(self.lines), 1)
        self.assertIn(f"{PR}; old red.", self.lines[0][1])
        self.assertEqual(self.state["after_merge"][KEY]["run"], "run-a")
        for directory in (older, newer):
            self.assertNotIn("health", record.read_state(directory))
        self.assertEqual([call.args[2] for call in self.probes.call_args_list], [DEPLOYED])
        self.assertEqual(history.get("run-a")["broke_after_merge"], "health")
        self.tick(NOW + 1)
        self.assertEqual(len(self.lines), 1)

    def test_a_pass_recorded_during_deployment_counts_as_passed_and_reverts_nothing(self):
        _, newer = self.newer()
        with record.record(newer) as current:
            current["health_failures"] = watch.REVERT_FAILURES
        self.during_deployment(newer, live_at=NOW - 5, health={"command": "exit 1"},
                               health_failures=0)
        self.tick()
        self.assertEqual((self.lines, self.state["after_merge"]), ([], {}))
        self.launch.assert_not_called()
        self.assertEqual(record.read_state(newer)["health"], {"command": "exit 1"})
        self.assertEqual(history.get("run-b")["live_at"], NOW - 5)
        self.assertEqual(history.get("run-a")["broke_after_merge"], "")
        self.assertEqual(self.probes.call_count, 1)

    def test_a_failure_recorded_during_deployment_supplies_the_one_diagnostic_told(self):
        for output, told in (("500 after restart", "500 after restart"),
                             ("", "command exited nonzero without output")):
            with self.subTest(output=output):
                self.setUp()
                directory = self.expired("stale-502")
                self.during_deployment(directory, health={"command": "exit 1", "output": output})
                self.tick()
                self.tick(NOW + 1)
                self.assertEqual(len(self.lines), 1)
                self.assertIn(f"{FAILS}{told}.", self.lines[0][1])
                self.assertNotIn("health", record.read_state(directory))
                self.assertEqual(history.get("run-a")["broke_after_merge"], "health")

    def test_evidence_that_is_not_this_samples_own_holds_every_red_and_revert_back(self):
        for unobserved, sample, replacement in (
                (False, {}, {"pid": 4242}),                 # resumed meanwhile
                (False, {}, {"merge_sha": "b" * 40}),
                (False, {}, {"health": {"command": "exit 3", "output": "another probe"}}),
                (False, {}, {"health": {"output": "a probe of no command"}}),
                (False, {}, {"health": {"command": "exit 1"}}),     # its red gone without a pass
                (False, {"live_at": NOW - 100}, {"health": None}),  # an earlier live mark: no pass
                (True, {}, {"health": {"command": "exit 1", "output": "first red"}}),
                (True, {}, {"pid": 4242})):
            with self.subTest(unobserved=unobserved, sample=sample, replacement=replacement):
                self.setUp()
                older, newer = self.newer(unobserved)
                with record.record(newer) as current:
                    current.update(health_failures=watch.REVERT_FAILURES, **sample)
                self.during_deployment(newer, **replacement)
                self.tick()
                self.assertEqual((self.lines, self.state["after_merge"]), ([], {}))
                self.launch.assert_not_called()
                self.assertIn("output", record.read_state(older)["health"])

    def test_a_newer_release_unknown_at_expiry_holds_an_older_revert_back(self):
        self.declare(None)      # a parent to revert to
        self.expired("old red", health_failures=watch.REVERT_FAILURES)
        newer = self.expired("stale-502", name="run-b", age=watch.AFTER_MERGE_WINDOW + 30,
                             deployed="exit 3")
        # moved to another merge while its old one, not deployed, was checked
        self.during_deployment(newer, passes=False, merge_sha="b" * 40)
        self.tick()
        self.assertTrue(record.read_state(newer)["deployed_passed"])
        self.assertEqual((self.lines, self.state["after_merge"]), ([], {}))
        self.launch.assert_not_called()
        self.assertEqual(history.get("run-a")["broke_after_merge"], "")

    def test_a_resume_during_rollback_selection_blocks_an_older_revert(self):
        self.declare(None)
        self.expired("old red", health_failures=watch.REVERT_FAILURES)
        newer = self.merged(self.declare(None, "exit 3"), name="run-b")
        self.during_deployment(newer, passes=False, pid=4242, merged=False, deployed_passed=True)
        self.tick()
        self.assertTrue(record.read_state(newer)["deployed_passed"])
        self.launch.assert_not_called()

    def test_a_record_gone_after_the_deployment_check_holds_an_older_red_back(self):
        older, newer = self.newer(unobserved=True)
        check = watch.after_merge_deployed

        def gone(directory, *args):
            passed = check(directory, *args)
            (newer / "run.json").unlink(missing_ok=True)
            return passed

        with patch.object(watch, "after_merge_deployed", gone):
            self.tick()
        self.assertEqual((self.lines, self.state["after_merge"]), ([], {}))
        self.assertIn("output", record.read_state(older)["health"])

    def two_projects(self):
        first = self.expired("first project expired", deployed=None, pid=1234)
        self.expired("second project expired", name="run-b", age=watch.AFTER_MERGE_WINDOW + 30,
                     pr="https://github.com/acme/z-tool/pull/8")
        return first

    def test_a_fallback_hears_the_notice_once_and_leaves_the_merge_owed(self):
        first = self.two_projects()
        with record.record(first) as current:
            current.update(launched_session="damaged", handed_back=None, reported=False,
                           handback_pending=True)
        config.session_path("damaged").write_text("{")
        self.merged(current["merge_sha"], name="older", age=watch.AFTER_MERGE_WINDOW + 900)

        self.tick()
        self.state = watch.load_state()
        self.tick(NOW + 1)
        self.assertEqual(len(self.lines), 2)
        self.assertIn("first project expired", self.lines[0][1])
        self.assertIn("second project expired", self.lines[1][1])
        self.assertTrue(handback.owes_ending(record.read_state(first)))

    def test_a_sent_notice_marks_only_the_merge_its_seat_heard(self):
        for change in ("directory", "missing", "broken", {"pid": 4242}, {"run_id": "run-c"},
                       {"process_identity": {"boot": "other", "ticks": 42}},
                       {"merged": False}, {"merge_sha": "a" * 40}, {"delivery_sha": "b" * 40},
                       {"launched_session": "other"}, {"launched_session": "damaged"}, None):
            with self.subTest(change=change):
                self.setUp()
                first = self.two_projects()
                config.session_path("damaged").write_text("{")
                path = first / "run.json"
                with record.record(first) as current:
                    current.pop("handed_back")
                    current.pop("reported")
                    current["handback_pending"] = True

                def answer(*args, **kwargs):
                    sent = self.send(*args, **kwargs)
                    if len(self.lines) == 1:
                        if change == "directory":
                            first.rename(self.root / "archived")
                        elif change == "missing":
                            path.unlink()
                        elif change == "broken":
                            path.write_text("{")
                        elif change:
                            with record.record(first) as replacement:
                                replacement.update(change)
                    return sent

                with patch.object(watch, "type_at_prompt", answer):
                    self.tick()
                self.assertEqual(len(self.lines), 2)
                self.assertIn("first project expired", self.lines[0][1])
                self.assertIn("second project expired", self.lines[1][1])
                self.state = watch.load_state()
                self.assertEqual(self.state["after_merge"][KEY]["notified"], current["merge_sha"])
                self.tick(NOW + 1)
                self.assertEqual(len(self.lines), 2)
                if change == "directory":
                    self.assertFalse(first.exists())
                elif change == "missing":
                    self.assertFalse(path.exists())
                elif change == "broken":
                    self.assertEqual(path.read_text(), "{")
                elif change:
                    saved = record.read_state(first)
                    self.assertEqual({key: saved[key] for key in change}, change)
                    self.assertNotIn("handed_back", saved)
                    self.assertNotIn("reported", saved)
                    self.assertTrue(saved["handback_pending"])
                else:
                    saved = record.read_state(first)
                    self.assertEqual(saved["handed_back"], NOW)
                    self.assertTrue(saved["reported"])
                    self.assertNotIn("handback_pending", saved)

    def test_a_pending_notice_settles_the_ending_when_its_seat_is_renamed(self):
        for confirming in (False, True):    # before its seat is found, or as its Enter is confirmed
            with self.subTest(confirming=confirming):
                self.setUp()
                directory = self.expired("site is down", deployed=None, handed_back=None,
                                         reported=False, handback_pending=True)
                with patch.object(watch, "type_at_prompt", return_value=False):
                    self.tick()
                self.assertIn("pending", self.state["after_merge"][KEY])

                def rename():
                    # A rename moves the seat before it rewrites each run's receipt.
                    config.rename_session("fix-api", "fix-web")
                    self.rows[0] = dict(self.rows[0], name="fix-web")

                def typing(seat, line, log, confirming=confirming, rename=rename,
                           directory=directory, **_kw):
                    sent = self.send(seat, line, log)
                    if confirming:
                        rename()
                    with record.record(directory) as current:
                        current["launched_session"] = "fix-web"
                    return sent

                if not confirming:
                    rename()
                with patch.object(watch, "type_at_prompt", typing):
                    self.tick(NOW + 1)
                self.assertEqual([seat for seat, _ in self.lines],
                                 ["fix-api" if confirming else "fix-web"])
                saved = record.read_state(directory)
                self.assertEqual(saved["handed_back"], NOW + 1)
                self.assertNotIn("handback_pending", saved)
                self.assertFalse(handback.owes_ending(saved))

    def test_a_record_archived_after_its_notice_holds_no_other_repository_back(self):
        for archive in ("run.json", ""):    # the record alone, or its whole directory
            with self.subTest(archive=archive):
                self.setUp()
                first = self.two_projects()
                deliver = watch.after_merge_deliver

                def archived(directory, *args, first=first, archive=archive, **kwargs):
                    told = deliver(directory, *args, **kwargs)
                    if directory == first:
                        (first / archive).rename(self.root / "archived")
                    return told

                with patch.object(watch, "after_merge_deliver", archived):
                    self.tick()
                self.assertEqual(len(self.lines), 2)
                self.assertIn("second project expired", self.lines[1][1])

    def test_a_probe_recorded_after_the_notice_is_never_erased(self):
        directory = self.expired("stale-502")
        replacement = {"command": "exit 1", "output": "a newer probe"}

        def typing(seat, line, log, **_kw):
            with record.record(directory) as current:
                current["health"] = replacement
            return self.send(seat, line, log)

        with patch.object(watch, "type_at_prompt", typing):
            self.tick()
        self.assertEqual(len(self.lines), 1)
        self.assertIn(f"{FAILS}stale-502.", self.lines[0][1])
        self.assertEqual(record.read_state(directory)["health"], replacement)

    def test_unreadable_health_stays_unknown_during_monitoring(self):
        def damage(directory, **fields):
            path = directory / "run.json"
            path.write_text(json.dumps({**json.loads(path.read_text()), "health": "true", **fields}))

        self.declare(None)
        self.merged(self.declare("exit 1", "exit 0"), age=1200)
        newer = self.merged(self.declare("test -f ready", "exit 0"), name="run-b")
        for elapsed in (0, 60, 120):
            self.tick(NOW + elapsed)
        self.assertEqual(record.read_state(newer)["health_failures"], 3)
        self.assertFalse(self.launch.called)
        (self.repo / "ready").touch()
        damage(newer)
        self.tick(NOW + watch.REVERT_GRACE + 1)
        self.assertFalse(self.launch.called)

        for case in ("unreadable", "lookup failed", "prior pass"):
            with self.subTest(case=case):
                self.setUp()
                self.expired("old red", deployed=None)
                if case == "prior pass":
                    self.rows = []
                    self.tick()
                    self.assertIn("pending", self.state["after_merge"][KEY])
                    newer = self.merged(self.declare("test -f ready", "exit 0"), name="run-b", age=0)
                    damage(newer, deployed="exit 0", deployed_at=NOW + 10,
                           live_at=NOW + 20, live_notified=NOW + 21, health_failures=2)
                    self.tick(NOW + 150)
                    self.assertIn("pending", self.state["after_merge"].get(KEY, {}))
                else:
                    newer = self.merged(self.declare("exit 0"), name="run-b")
                    if case == "lookup failed":
                        damage(newer)
                        with patch.object(watch, "merge_record", side_effect=OSError("unavailable")):
                            self.tick()
                    else:
                        damage(newer, deployed=None)
                        self.tick()
                    self.assertEqual(self.lines, [])


def load_tests(loader, tests, pattern):
    """Only this file's own cases: the stage's run from their own file."""
    return unittest.TestSuite(ExpiredSample(name) for name in loader.getTestCaseNames(ExpiredSample)
                              if name in vars(ExpiredSample))


if __name__ == "__main__":
    unittest.main()
