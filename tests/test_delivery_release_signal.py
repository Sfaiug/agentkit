"""A confirmed after-merge alert records when ak detected it apart from when ak marked it told.

Offline: `HealthAfterMerge` with temporary HOME, fake seats, and an injected clock.
"""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from test_health_after_merge import NOW, PR, SEAT, HealthAfterMerge
from agentkit import history, record, release_history, watch

KEY = watch.after_merge_repo(PR)[3]


class ReleaseSignal(HealthAfterMerge):
    def broken(self, deployed=None):
        """A merge past its window whose last probe failed: the next tick alerts."""
        sha = self.declare("exit 1", deployed)
        directory = self.merged(sha, age=watch.AFTER_MERGE_WINDOW + 60)
        with record.record(directory) as current:
            current["deployed"] = deployed
        self.fail(directory)
        return directory, sha

    def fail(self, directory):
        with record.record(directory) as current:
            current.pop("live_at", None)
            current["health"] = {"command": "exit 1", "output": "down"}

    def test_a_waiting_then_typed_notice_across_a_restart_is_one_alert(self):
        _, sha = self.broken()
        self.rows = []
        late = NOW + history.REWRITE_WINDOW + 60
        for at in (NOW, NOW + 60, late):
            self.tick(at)      # no seat at its prompt: the same notice polled, carried past the window
        self.rows = [{"name": SEAT, "created": 100, "exited": False}]

        def compose(seat, line, log, typed=None, receipt=lambda mark: None, **_kw):
            if typed is None:
                receipt({"line": line, "seat": seat["created"]})
                return False
            return self.send(seat, line, log)

        with patch.object(watch, "type_at_prompt", compose):
            self.tick(late + 60)                # typed into a busy composer
            self.state = watch.load_state()     # a restart
            self.tick(late + 120)               # its Enter lands
        self.tick(late + 180)
        [alert] = release_history.alerts(watch.load_state(), "run-a")
        self.assertEqual(alert, {"alert_id": alert["alert_id"], "run_id": "run-a", "merge_sha": sha,
                                 "detected_at": NOW, "handback_recorded_at": late + 120,
                                 "deployment_at_detection": None})
        self.assertEqual(len(self.lines), 1)
        self.assertEqual(history.get("run-a")["broke_after_merge"], "health")
        self.tick(late + 120 + history.REWRITE_WINDOW)
        self.assertEqual(self.state["release_alerts"], {})

    def test_an_alert_whose_save_was_lost_rides_the_next_save(self):
        self.broken()
        self.rows = []
        with patch.object(watch, "save_state", side_effect=OSError("disk full")):
            self.tick()
        saved = watch.load_state()
        self.assertEqual((saved["after_merge"], saved.get("release_alerts")), ({}, None))
        self.rows = [{"name": SEAT, "created": 100, "exited": False}]
        self.tick(NOW + 60)
        [alert] = release_history.alerts(watch.load_state(), "run-a")
        self.assertEqual((alert["detected_at"], alert["handback_recorded_at"]), (NOW, NOW + 60))
        self.assertEqual(len(self.lines), 1)

    def test_two_episodes_of_one_run_and_merge_are_two_alerts(self):
        directory, sha = self.broken()
        for at in (NOW, NOW + 120):
            self.fail(directory)
            self.tick(at)
            with record.record(directory) as current:   # seen green again: the episode ends
                current.update(live_at=at + 30, live_notified=at + 30, health={"command": "exit 1"})
            self.tick(at + 60)
        saved = json.loads(json.dumps(watch.load_state(), sort_keys=True))
        first, second = release_history.alerts(saved, "run-a")
        self.assertNotEqual(first["alert_id"], second["alert_id"])
        self.assertEqual([(alert["merge_sha"], alert["detected_at"], alert["handback_recorded_at"])
                          for alert in (first, second)], [(sha, NOW, NOW), (sha, NOW + 120, NOW + 120)])
        self.assertEqual(len(self.lines), 2)

    def test_a_notice_without_its_own_whole_record_is_told_unattributed(self):
        # legacy, another run's, another merge's, incomplete, absurdly late, reversed, blank
        for link in (None, "other", "w", "e", "g", "f", ""):
            with self.subTest(link=link):
                self.setUp()
                _, sha = self.broken()
                entry = {"alert_id": "z", "run_id": "run-a", "merge_sha": sha, "detected_at": NOW - 2,
                         "handback_recorded_at": None, "deployment_at_detection": None}
                store = {"z": entry, "a": {**entry, "alert_id": "a", "detected_at": NOW - 1,
                                           "handback_recorded_at": NOW},
                         "w": {**entry, "alert_id": "w", "merge_sha": "1" * 40, "detected_at": NOW - 3},
                         "old": {**entry, "alert_id": "old", "detected_at": NOW - history.REWRITE_WINDOW},
                         "other": {**entry, "alert_id": "other", "run_id": "run-b",
                                   "detected_at": NOW - history.REWRITE_WINDOW},
                         "b": {**entry, "alert_id": "b", "detected_at": "soon"}, "c": "junk",
                         "d": {**entry, "alert_id": "d", "deployment_at_detection": 1},
                         "e": {**entry, "alert_id": "e"}, "g": {**entry, "alert_id": "g", "detected_at": 10 ** 309},
                         "f": {**entry, "alert_id": "f", "handback_recorded_at": NOW - 3},
                         "": {**entry, "alert_id": ""}}
                del store["e"]["handback_recorded_at"]
                stored = json.loads(json.dumps({"release_alerts": store}, sort_keys=True))
                self.assertEqual([alert["alert_id"] for alert in release_history.alerts(stored, "run-a")],
                                 ["old", "w", "z", "a"])
                watch.save_state({**stored, "after_merge": {KEY: {"pending": {
                    "sha": sha, "line": "health: exit 1 failed on main after this merge.", "typed": None,
                    "run": "run-a", "check": "health: exit 1", "source": "health", "finished": NOW - 600,
                    "target": "main", "session": SEAT, **({} if link is None else {"alert": link})}}}})
                self.state = watch.load_state()
                self.tick()
                saved = watch.load_state()
                self.assertEqual((len(self.lines), saved["after_merge"][KEY]["notified"]), (1, sha))
                self.assertEqual(history.get("run-a")["broke_after_merge"], "health")
                # nothing is marked from a bare run or merge commit: z and w, of other episodes, stay untold
                self.assertEqual(saved["release_alerts"], {key: store[key] for key in "zaw"})

    def test_deployment_at_detection_is_the_runs_last_recorded_reading(self):
        for deployed, reading in (("exit 0", True), ("exit 1", False), (None, None)):
            with self.subTest(deployed=deployed):
                self.setUp()
                directory, _ = self.broken(deployed)
                with record.record(directory) as current:
                    current["deployed_passed"] = True   # without a declaration, no reading
                self.tick(dry_run=True)
                self.assertNotIn("release_alerts", self.state)
                self.tick()
                [alert] = release_history.alerts(self.state, "run-a")
                self.assertIs(alert["deployment_at_detection"], reading)
                self.assertIs(record.read_state(directory)["deployed_passed"], True if deployed is None else reading)


def load_tests(loader, tests, pattern):
    """Only this file's own cases: the stage's run from their own file."""
    return unittest.TestSuite(ReleaseSignal(name) for name in loader.getTestCaseNames(ReleaseSignal)
                              if name in vars(ReleaseSignal))


if __name__ == "__main__":
    unittest.main()
