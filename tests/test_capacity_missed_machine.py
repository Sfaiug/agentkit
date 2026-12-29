"""A missed check holds new offers until the next answer or the next check is overdue."""

from contextlib import nullcontext
import json
import subprocess
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, gitcall, helper, machines

ANSWER = ("system Linux\nprocessor x86_64\ncores 4\nmemory_mb 8192\nfree_mb 4096\n"
          "load 0\ndisk_free_mb 8192\nbattery 0\npower 1\n")


class MissedMachine(Sandbox):
    def setUp(self):
        super().setUp()
        (config.HOME / config.CONFIG_NAME).write_text(
            '[machines.peer]\nwork = ["tests"]\n[machines.acme]\nwork = ["turns", "tests"]\n')
        self.clock = self.enterContext(patch.object(machines.time, "time", return_value=100))

    def tick(self, answer):
        def asking(commands):
            self.assertEqual(commands, [machines.HERE, "peer", "acme"])
            return nullcontext(([(ANSWER, ""), (ANSWER, ""), (answer, None)], 0))

        with patch.object(machines, "_probe", lambda name: name), patch.object(machines, "_asking", asking), \
                patch.object(machines, "_backing", return_value=None):
            machines.check()

    def places(self, names):
        reply = subprocess.CompletedProcess([], 0, "cpus 4\nload 0\nroom_mb 8192\n")
        with patch.object(gitcall, "repository_id", return_value="widgets"), \
                patch.object(helper, "_recipe", return_value=True), \
                patch.object(helper, "_remote", return_value=reply) as remote:
            self.assertEqual(helper.places(2, 1024, self.root), 2 * len(names))
            self.assertEqual([call.args for call in remote.call_args_list],
                             [(name, "probe") for name in names])

    def test_only_the_tick_asks_the_missed_machine_until_it_answers(self):
        self.tick(None)
        self.places(["peer"])
        self.assertEqual(helper._takers("turns"), [])
        self.assertEqual(machines.work("acme"), ["turns", "tests"])
        self.clock.return_value += 180
        self.tick(ANSWER)
        self.places(["peer", "acme"])
        self.assertEqual(helper._takers("turns"), ["acme"])

    def test_bad_history_does_not_hide_a_recovery(self):
        path = config.STATE / "machines.json"
        path.write_text(json.dumps({
            machines.HERE: {"checks": None},
            "peer": {"checks": [[], [80, True], ["old", True], [90, 0], [91.5, False]]},
            "acme": {"checks": [[99, False]], "said": {"lid_closed": 1}},
            "gone": {"checks": [None, [100 - machines.KEPT, True]]},
        }))
        self.tick(ANSWER)
        record = json.loads(path.read_text())
        self.assertEqual(record[machines.HERE]["checks"], [[100, True]])
        self.assertEqual(record["peer"]["checks"], [[80, True], [91.5, False], [100, True]])
        self.assertEqual(record["acme"]["checks"], [[99, False], [100, True]])
        self.assertEqual(record["acme"]["said"]["at"], 100)
        self.assertNotIn("gone", record)
        self.assertEqual(machines.helpers(), ["peer", "acme"])

    def test_direct_probes_resume_when_the_next_tick_could_have_finished(self):
        self.tick(None)
        self.clock.return_value += 180 + machines.TIMEOUT - 0.5
        self.places(["peer"])
        self.clock.return_value += 0.5
        self.places(["peer", "acme"])

    def test_a_miss_keeps_the_last_power_reading_even_after_the_hold_expires(self):
        self.tick(ANSWER.replace("battery 0\npower 1", "battery 1\npower 0"))
        self.clock.return_value += 180
        self.tick(None)
        self.clock.return_value += 200
        self.assertEqual(machines.helpers(), ["peer"])

    def test_only_a_recent_explicit_failure_in_the_last_row_counts(self):
        path = config.STATE / "machines.json"
        self.assertEqual(machines.helpers(), ["peer", "acme"])
        invalid = (None, "99", True, 0, -1, 101, float("nan"), float("inf"), 10 ** 400)
        for checks in (None, {}, "bad", [], [None], [[99]], [[99, False, 0]],
                       [[99, False], [100, True]], [[99, False], []], [[99, 0]], [[99, None]],
                       *([[at, False]] for at in invalid)):
            with self.subTest(checks=checks):
                path.write_text(json.dumps({"acme": {"checks": checks}}))
                self.assertEqual(machines.helpers(), ["peer", "acme"])

    def test_only_a_newer_answer_supersedes_a_miss(self):
        for at in (99, 100, 101, "bad"):
            with self.subTest(at=at):
                record = {"acme": {"checks": [[99.5, False]], "said": {"at": at}}}
                (config.STATE / "machines.json").write_text(json.dumps(record))
                self.assertEqual(machines.helpers(), ["peer", "acme"] if at == 100 else ["peer"])


if __name__ == "__main__":
    unittest.main()
