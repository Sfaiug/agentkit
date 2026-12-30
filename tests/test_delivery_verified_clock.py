"""A merged change is timed live when its first passing health probe finishes.

Offline: `HealthAfterMerge` with temporary HOME, fake seats, and an injected clock.
"""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from test_health_after_merge import NOW, PR, HealthAfterMerge
from fixtures.clock import Clock
from agentkit import history, record, watch


class DeliveryVerifiedClock(HealthAfterMerge):
    def follow_clock(self, sleeps):
        clock = Clock(lambda seconds: (sleeps.append(seconds),
                                       setattr(self, "now", self.now + seconds)))
        clock.time = lambda: self.now
        return clock

    def test_first_proof_and_repeated_calls_reuse_cached_completion_and_keep_deployed_independent(self):
        sha = self.declare("health-probe", deployed="deploy-probe")
        first = self.merged(sha)
        second = self.merged(sha, name="run-b", seat="fix-ui")
        self.rows.append({"name": "fix-ui", "created": 200, "exited": False})
        key = watch.after_merge_repo(PR)[3]

        def probe(_repo, _sha, command, **_kw):
            self.now += 17 if command == "health-probe" else 5
            return True, ""

        self.probes.side_effect = probe
        probes = {}
        st_a = record.read_state(first)
        self.assertEqual(
            watch.after_merge_health(first, st_a, key, sha, PR, NOW, False,
                                     self.logs.append, probes),
            ("passed", None, None))
        # Later work before another caller uses the same cached proof must not move live_at.
        self.now += 11
        st_b = record.read_state(second)
        self.assertEqual(
            watch.after_merge_health(second, st_b, key, sha, PR, NOW, False,
                                     self.logs.append, probes),
            ("passed", None, None))
        self.assertEqual([call.args[2] for call in self.probes.call_args_list],
                         ["health-probe", "deploy-probe"])
        self.assertEqual(probes[(*watch._probe_key(key, st_a, sha, "health"), "at")], NOW + 17)
        self.assertEqual(probes[(*watch._probe_key(key, st_a, sha, "deployed"), "at")], NOW + 22)
        for directory in (first, second):
            st = record.read_state(directory)
            self.assertEqual((st["live_at"], st["deployed_at"]), (NOW + 17, NOW + 22))
            self.assertEqual(history.get(directory.name)["live_at"], NOW + 17)

        # Later passing and failing probes on a deployed project keep the first live proof.
        self.tick(now=NOW + 60)
        self.probes.side_effect = lambda _repo, _sha, command, **_kw: (
            setattr(self, "now", self.now + 9) or (command == "deploy-probe", "down"))
        self.tick(now=NOW + 120)
        for directory in (first, second):
            st = record.read_state(directory)
            self.assertEqual((st["live_at"], st["deployed_at"]), (NOW + 17, NOW + 22))
            self.assertEqual(history.get(directory.name)["live_at"], NOW + 17)

    def test_watcher_delayed_pass_and_failed_then_delayed_pass_record_completion(self):
        sha_pass = self.declare("pass-probe")
        first = self.merged(sha_pass)
        self.probes.side_effect = lambda *_a, **_kw: (
            setattr(self, "now", self.now + 17) or (True, ""))
        self.tick(now=NOW)
        self.assertEqual(record.read_state(first)["live_at"], NOW + 17)
        self.assertEqual(history.get("run-a")["live_at"], NOW + 17)
        self.tick(now=NOW + 60)
        self.assertEqual(self.probes.call_count, 1)
        self.assertEqual(record.read_state(first)["live_at"], NOW + 17)

        # Failed-then-delayed pass: failed first tick leaves no live_at; second records completion.
        sha_retry = self.declare("retry-probe")
        second = self.merged(sha_retry, name="run-b", age=500)
        results = iter([(False, "starting"), (True, "")])

        def retry_probe(*_a, **_kw):
            self.now += 17
            return next(results)

        self.probes.reset_mock()
        self.probes.side_effect = retry_probe
        self.tick(now=NOW + 120)
        self.assertNotIn("live_at", record.read_state(second))
        self.assertIsNone(history.get("run-b")["live_at"])
        self.tick(now=NOW + 180)
        self.assertEqual(record.read_state(second)["live_at"], NOW + 197)
        self.assertEqual(history.get("run-b")["live_at"], NOW + 197)
        self.tick(now=NOW + 240)
        self.assertEqual(self.probes.call_count, 2)

    def test_watcher_shared_proof_in_a_batch_gives_each_run_the_probe_completion_time(self):
        sha = self.declare("health-probe")
        first = self.merged(sha)
        second = self.merged(sha, name="run-b", seat="fix-ui")
        self.rows.append({"name": "fix-ui", "created": 200, "exited": False})

        def probe(*_a, **_kw):
            self.now += 17
            return True, ""

        real_passed = watch.live_passed

        def slow_delivery(*args, **kwargs):
            self.now += 40      # delivery work after the probe must not shift the second run
            return real_passed(*args, **kwargs)

        self.probes.side_effect = probe
        with patch.object(watch, "live_passed", side_effect=slow_delivery):
            self.tick(now=NOW)
        self.assertEqual(self.probes.call_count, 1)
        for directory in (first, second):
            self.assertEqual(record.read_state(directory)["live_at"], NOW + 17)
            self.assertEqual(history.get(directory.name)["live_at"], NOW + 17)

    def test_follower_delayed_pass_and_failed_then_delayed_pass_record_completion(self):
        cases = (
            ("delayed_pass", [(17, True)], NOW + 17, []),
            ("failed_then_delayed_pass", [(10, False), (17, True)],
             NOW + 10 + 10 + 17, [10]),     # a wait as long as the look took
        )
        for label, outcomes, expected, expected_sleeps in cases:
            with self.subTest(label=label):
                self.setUp()
                directory = self.merged(self.declare("probe"), age=0)
                with record.record(directory) as current:
                    current["health"] = {"command": "probe"}
                steps = iter(outcomes)
                sleeps = []

                def probe(*_a, **_kw):
                    took, ok = next(steps)
                    self.now += took
                    return ok, "" if ok else "deploying"

                self.probes.side_effect = probe
                with patch.object(watch, "time", self.follow_clock(sleeps)):
                    self.assertEqual(watch.follow_live(directory), 0)
                self.assertEqual(self.probes.call_count, len(outcomes))
                self.assertEqual(sleeps, expected_sleeps)
                self.assertEqual(record.read_state(directory)["live_at"], expected)
                self.assertEqual(history.get("run-a")["live_at"], expected)

    def test_a_follower_waits_a_tenth_of_what_it_has_waited_from_three_seconds_to_the_interval(self):
        directory = self.merged(self.declare("probe"), age=0)
        with record.record(directory) as current:
            current["health"] = {"command": "probe"}
        self.probes.side_effect = lambda *_a, **_kw: (self.now >= NOW + 300, "deploying")
        sleeps, waited = [], 0
        with patch.object(watch, "time", self.follow_clock(sleeps)):
            self.assertEqual(watch.follow_live(directory), 0)
        for slept in sleeps:
            self.assertAlmostEqual(slept, min(watch.LIVE_INTERVAL, max(3, waited / 10)), 3)
            waited += slept
        self.assertEqual((sleeps[0], sleeps[-1]), (3, watch.LIVE_INTERVAL))

    def test_late_failure_and_delayed_pass_keep_an_earlier_published_live_proof(self):
        for competing_passes in (False, True):
            with self.subTest(competing_passes=competing_passes):
                self.setUp()
                directory = self.merged(self.declare("probe"))

                def racing_probe(*_a, **_kw):
                    with record.record(directory) as current:
                        current["live_at"] = NOW + 5
                        current.pop("health", None)
                    self.now += 17
                    return competing_passes, "" if competing_passes else "late failure"

                self.probes.side_effect = racing_probe
                self.tick(now=NOW)
                st = record.read_state(directory)
                self.assertEqual(st["live_at"], NOW + 5)
                self.assertNotIn("health", st)
                self.assertEqual(history.get("run-a")["live_at"], NOW + 5)
                self.tick(now=NOW + 60)
                self.assertEqual(self.probes.call_count, 1)

    def test_clock_jumping_back_never_records_live_earlier_than_start(self):
        for mode in ("first", "watcher_delayed", "follower_delayed"):
            with self.subTest(mode=mode):
                self.setUp()
                if mode == "watcher_delayed":
                    self.merged(self.declare("earlier-probe"))
                name = "run-b" if mode == "watcher_delayed" else "run-a"
                directory = self.merged(self.declare("passing-probe"), name=name, age=500)
                expected = NOW if mode == "first" else NOW + 25

                def probe(_repo, _sha, command, **_kw):
                    self.now += 25 if command == "earlier-probe" else -10
                    return True, ""

                self.probes.side_effect = probe
                if mode == "follower_delayed":
                    with record.record(directory) as current:
                        current["health"] = {"command": "passing-probe"}
                    actual_sha = watch.after_merge_sha

                    def delayed_sha(*args, **kwargs):
                        self.now += 25
                        return actual_sha(*args, **kwargs)

                    with patch.object(watch, "after_merge_sha", side_effect=delayed_sha):
                        self.assertEqual(watch.follow_live(directory), 0)
                else:
                    self.tick(now=NOW)
                self.assertEqual(record.read_state(directory)["live_at"], expected)
                self.assertEqual(history.get(name)["live_at"], expected)


def load_tests(loader, tests, pattern):
    """Only this file's own cases: `HealthAfterMerge`'s run from their own file."""
    return unittest.TestSuite(
        DeliveryVerifiedClock(name)
        for name in loader.getTestCaseNames(DeliveryVerifiedClock)
        if name in vars(DeliveryVerifiedClock))


if __name__ == "__main__":
    unittest.main()
