"""An expired deployment window reports a health failure only when a probe actually failed.

Offline: `HealthAfterMerge` with temporary HOME, fake seats, and an injected clock.
"""

from pathlib import Path
import sys
import unittest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from test_health_after_merge import NOW, SEAT, HealthAfterMerge
from agentkit import history, record, watch


class ObservedHealth(HealthAfterMerge):
    def declared_merged(self, sha, health, deployed, name="run-a",
                        age=watch.AFTER_MERGE_WINDOW + 60, seat=SEAT, **extra):
        directory = self.merged(sha, name=name, age=age, seat=seat)
        with record.record(directory) as current:
            current.update(health={"command": health}, deployed=deployed, **extra)
        return directory

    def test_expired_declarations_discover_deployment_without_synthesizing_failure(self):
        health_cmd = "echo broken; exit 1"
        deploy_a = f'test -e "{self.root}/deployed-a"'
        (self.root / "deployed-a").touch()
        sha_a = self.declare(health_cmd, deploy_a)
        run_a = self.declared_merged(sha_a, health_cmd, deploy_a)
        before = record.read_state(run_a)

        self.tick(now=NOW, dry_run=True)
        self.probes.assert_not_called()
        self.assertEqual(record.read_state(run_a), before)
        self.assertEqual((self.lines, self.state.get("after_merge", {})), ([], {}))
        self.assertFalse(any("would hand" in line for line in self.logs), self.logs)

        self.tick(now=NOW)
        st_a = record.read_state(run_a)
        self.assertTrue(st_a["deployed_passed"])
        self.assertEqual(st_a["deployed_at"], NOW)
        self.assertEqual(st_a["health"], {"command": health_cmd})
        self.assertNotIn("live_at", st_a)
        self.assertEqual([call.args[2] for call in self.probes.call_args_list], [deploy_a])
        self.assertEqual((self.lines, self.state["after_merge"]), ([], {}))
        self.assertEqual(history.get("run-a")["broke_after_merge"], "")

        # Next tick misses the renewed window too: still no health probe, handback, or failure mark.
        t2 = NOW + watch.AFTER_MERGE_WINDOW + 60
        self.probes.reset_mock()
        self.tick(now=t2)
        st_a = record.read_state(run_a)
        self.assertEqual(st_a["health"], {"command": health_cmd})
        self.assertEqual(st_a["deployed_at"], NOW)
        self.assertNotIn("live_at", st_a)
        self.assertEqual([call.args[2] for call in self.probes.call_args_list], [deploy_a])
        self.assertEqual((self.lines, self.state["after_merge"]), ([], {}))
        self.assertEqual(history.get("run-a")["broke_after_merge"], "")

        # After another release becomes healthy and deployed, later ticks probe only the current one.
        deploy_b = f'test -e "{self.root}/deployed-b"'
        (self.root / "deployed-b").touch()
        sha_b = self.declare("exit 0", deploy_b)
        t3 = t2 + 60
        run_b = self.declared_merged(sha_b, "exit 0", deploy_b, name="run-b",
                                     finished_at=t2 + 10, handed_back=t2 + 10)
        self.tick(now=t3)
        self.assertEqual(record.read_state(run_b)["live_at"], t3)
        self.assertTrue(record.read_state(run_b)["deployed_passed"])

        self.probes.reset_mock()
        self.tick(now=t3 + watch.AFTER_MERGE_WINDOW + 60)
        self.assertEqual([(call.args[1], call.args[2]) for call in self.probes.call_args_list],
                         [(sha_b, deploy_b)])
        self.assertEqual((self.lines, self.state["after_merge"]), ([], {}))
        self.assertEqual(record.read_state(run_a)["health"], {"command": health_cmd})

    def test_remote_merge_deployment_false_then_true_proves_health_without_github(self):
        health_cmd = f'test -e "{self.root}/healthy"'
        deploy_cmd = f'test -e "{self.root}/deployed"'
        sha = self.remote_merge(health_cmd, deployed=deploy_cmd)
        run_a = self.declared_merged(sha, health_cmd, deploy_cmd)
        self.remote.clear()

        self.tick(now=NOW)
        st = record.read_state(run_a)
        self.assertFalse(st["deployed_passed"])
        self.assertNotIn("deployed_at", st)
        self.assertEqual(st["health"], {"command": health_cmd})
        self.assertNotIn("live_at", st)
        self.assertEqual([call.args[2] for call in self.probes.call_args_list], [deploy_cmd])
        self.assertEqual(self.lines, [])
        self.api.assert_not_called()

        (self.root / "deployed").touch()
        self.probes.reset_mock()
        self.tick(now=NOW + 60)
        st = record.read_state(run_a)
        self.assertTrue(st["deployed_passed"])
        self.assertEqual(st["deployed_at"], NOW + 60)
        self.assertEqual(st["health"], {"command": health_cmd})
        self.assertNotIn("live_at", st)
        self.assertEqual([call.args[2] for call in self.probes.call_args_list], [deploy_cmd])
        self.assertEqual(self.lines, [])
        self.api.assert_not_called()

        (self.root / "healthy").touch()
        self.probes.reset_mock()
        self.tick(now=NOW + 120)
        st = record.read_state(run_a)
        self.assertEqual(st["live_at"], NOW + 120)
        self.assertEqual(history.get("run-a")["live_at"], NOW + 120)
        self.assertEqual([call.args[2] for call in self.probes.call_args_list],
                         [health_cmd, deploy_cmd])
        self.assertEqual(self.lines, [])
        self.api.assert_not_called()

    def test_two_records_with_same_sha_share_the_expired_deployment_probe(self):
        health_cmd = "exit 0"
        deploy_cmd = f'test -e "{self.root}/deployed"'
        (self.root / "deployed").touch()
        sha = self.declare(health_cmd, deploy_cmd)
        first = self.declared_merged(sha, health_cmd, deploy_cmd, name="run-a",
                                     age=watch.AFTER_MERGE_WINDOW + 120, seat=SEAT)
        second = self.declared_merged(sha, health_cmd, deploy_cmd, name="run-b",
                                      age=watch.AFTER_MERGE_WINDOW + 60, seat="fix-ui")
        self.rows.append({"name": "fix-ui", "created": 200, "exited": False})

        self.tick(now=NOW)
        self.assertEqual([call.args[2] for call in self.probes.call_args_list], [deploy_cmd])
        self.assertEqual(self.lines, [])
        for directory in (first, second):
            st = record.read_state(directory)
            self.assertTrue(st["deployed_passed"])
            self.assertEqual(st["deployed_at"], NOW)
            self.assertEqual(st["health"], {"command": health_cmd})
            self.assertNotIn("live_at", st)

        self.probes.reset_mock()
        self.tick(now=NOW + 60)
        self.assertEqual([call.args[2] for call in self.probes.call_args_list],
                         [health_cmd, deploy_cmd])
        for directory in (first, second):
            self.assertEqual(record.read_state(directory)["live_at"], NOW + 60)
        self.assertEqual(self.lines, [])

    def test_independently_deployed_branch_does_not_hide_or_infer_other_deployment(self):
        health_main = f'test -e "{self.root}/healthy-main"'
        deploy_main = f'test -e "{self.root}/deployed-main"'
        sha_main = self.declare(health_main, deploy_main)
        run_main = self.declared_merged(sha_main, health_main, deploy_main, name="run-main",
                                        age=watch.AFTER_MERGE_WINDOW + 120, target="origin/main")

        deploy_branch = f'test -e "{self.root}/deployed-branch"'
        (self.root / "deployed-branch").touch()
        sha_branch = self.declare("exit 0", deploy_branch)
        run_branch = self.declared_merged(sha_branch, "exit 0", deploy_branch, name="run-branch",
                                          age=60, target="origin/staging")

        self.tick(now=NOW)
        self.assertEqual(record.read_state(run_branch)["live_at"], NOW)
        self.assertTrue(record.read_state(run_branch)["deployed_passed"])
        st_main = record.read_state(run_main)
        self.assertFalse(st_main["deployed_passed"])
        self.assertNotIn("deployed_at", st_main)
        self.assertNotIn("live_at", st_main)
        self.assertEqual(st_main["health"], {"command": health_main})
        self.assertEqual(self.lines, [])

        # Discovering run-main's own late deployment still runs even with run-branch live.
        (self.root / "deployed-main").touch()
        self.tick(now=NOW + 60)
        st_main = record.read_state(run_main)
        self.assertTrue(st_main["deployed_passed"])
        self.assertEqual(st_main["deployed_at"], NOW + 60)
        self.assertEqual(st_main["health"], {"command": health_main})
        self.assertNotIn("live_at", st_main)
        self.assertEqual(self.lines, [])

        (self.root / "healthy-main").touch()
        self.tick(now=NOW + 120)
        self.assertEqual(record.read_state(run_main)["live_at"], NOW + 120)
        self.assertEqual(record.read_state(run_branch)["live_at"], NOW)
        self.assertEqual(self.lines, [])

    def test_concurrent_follower_diagnostic_or_pass_is_preserved_at_expiry(self):
        for outcome in ("diagnostic", "pass"):
            with self.subTest(outcome=outcome):
                self.setUp()
                health_cmd = "exit 1" if outcome == "diagnostic" else "exit 0"
                deploy_cmd = "exit 0"
                sha = self.declare(health_cmd, deploy_cmd)
                directory = self.declared_merged(sha, health_cmd, deploy_cmd)

                def probe_with_follower(_repo, _sha, command, **_kw):
                    self.assertEqual(command, deploy_cmd)
                    with record.record(directory) as current:
                        if outcome == "diagnostic":
                            current["health"] = {"command": health_cmd,
                                                 "output": "502 from follower"}
                        else:
                            current["live_at"] = NOW - 5
                            current["health"] = {"command": health_cmd}
                    return outcome == "pass", ""

                self.probes.side_effect = probe_with_follower
                self.tick(now=NOW)
                self.assertEqual(self.lines, [])
                st = record.read_state(directory)
                self.probes.side_effect = None
                self.probes.return_value = (outcome == "pass", "")

                if outcome == "diagnostic":
                    self.assertEqual(st["health"], {"command": health_cmd,
                                                    "output": "502 from follower"})
                    self.assertFalse(st["deployed_passed"])
                    self.tick(now=NOW + 60)
                    self.assertEqual(len(self.lines), 1)
                    self.assertIn("502 from follower", self.lines[0][1])
                else:
                    self.assertEqual(st["live_at"], NOW - 5)
                    self.assertEqual(st["health"], {"command": health_cmd})
                    self.assertEqual(st["deployed_at"], NOW)
                    self.tick(now=NOW + watch.AFTER_MERGE_WINDOW + 60)
                    self.assertEqual(record.read_state(directory)["live_at"], NOW - 5)
                    self.assertEqual(history.get("run-a")["live_at"], NOW - 5)
                    self.assertEqual(self.lines, [])

    def test_real_nonzero_health_with_empty_output_still_probes_deployment_and_alerts_once(self):
        deploy_cmd = f'test -e "{self.root}/deployed"'
        sha = self.declare("exit 1", deploy_cmd)
        directory = self.merged(sha, age=watch.AFTER_MERGE_WINDOW - 30)

        self.tick(now=NOW)
        st = record.read_state(directory)
        self.assertEqual(st["health"], {"command": "exit 1", "output": ""})
        self.assertFalse(st["deployed_passed"])
        self.assertEqual(self.lines, [])

        (self.root / "deployed").touch()
        self.probes.reset_mock()
        self.tick(now=NOW + 60, dry_run=True)
        self.probes.assert_not_called()
        self.assertTrue(any("would hand run run-a back" in line for line in self.logs), self.logs)

        self.tick(now=NOW + 60)
        self.assertEqual([call.args[2] for call in self.probes.call_args_list], [deploy_cmd])
        self.assertTrue(record.read_state(directory)["deployed_passed"])
        self.assertEqual(len(self.lines), 1)
        self.assertIn("this merge is live and its health fails", self.lines[0][1])
        self.assertIn("command exited nonzero without output", self.lines[0][1])
        self.assertEqual(history.get("run-a")["broke_after_merge"], "health")

        self.tick(now=NOW + 120)
        self.tick(now=NOW + watch.AFTER_MERGE_WINDOW + 120)
        self.assertEqual(len(self.lines), 1)


def load_tests(loader, tests, pattern):
    """Only this file's own cases: the stage's run from their own file."""
    return unittest.TestSuite(ObservedHealth(name) for name in loader.getTestCaseNames(ObservedHealth)
                              if name in vars(ObservedHealth))


if __name__ == "__main__":
    unittest.main()
