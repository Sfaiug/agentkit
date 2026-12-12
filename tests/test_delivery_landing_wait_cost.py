"""A held suite can finish on the home's spare places before its batch wait ends."""

from fractions import Fraction
import os
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixtures.akline import SUITE
from fixtures.sandbox import Sandbox
from agentkit import config, gate, gitcall, history, host, land, waiter


class LandingWaitCost(Sandbox):
    def setUp(self):
        super().setUp()
        os.environ.pop("AK_MAX_RUNS", None)
        gitcall.git(self.root, "init", "--separate-git-dir", str(self.root / "acme.git"))
        self.turn = config.RUNS / ".merge-acme.lock"
        self.stack.enter_context(patch.object(land, "start_line"))
        self.stack.enter_context(patch.object(waiter, "_keep"))
        # 200 seconds into a 300 second wait.
        self.member = self.ended("fix-api", state="waiting", waiting_on={
            "line": self.turn.name, "joined": time.time() - 200})
        gate.write_suite_cost(gate.suite_cost(SUITE, self.root, None)[0], {
            "cpus": 1.1, "mem_mb": 1000, "green_seconds": 100, "green_cpus": 4})

    def measured(self, seconds=40, place=None):
        _, project = gitcall.repository_ids(self.root)
        history.start_run("earlier", repo="acme")
        checked = config.RUNS / "earlier", None, "landing", "tree"
        with patch.object(history, "time") as clock:
            clock.time.side_effect = (1, 1 + seconds) * 4
            for k in range(1, 5):
                with history.check(checked, f"AK_SHARD={k}/4 {SUITE}", 1, place) as row:
                    row.update(exit=0, repository_id=project, split_id="previous")

    def waits(self, idle=Fraction(22, 10), free_mb=8000, checks=(SUITE,)):
        host.host_readings.return_value = {"cpus": 8, "load": 2, "free_mb": free_mb}
        stacks = [(self.member, {}, self.root, "HEAD")]
        with patch.object(host, "kept_cpu", return_value=None):
            return land._waits_for_company(self.turn, SimpleNamespace(mean=idle), stacks,
                                           checks, SUITE, lambda _: None)

    def test_two_spare_places_finish_in_eighty_seconds(self):
        self.measured()
        self.assertFalse(self.waits())

    def test_only_the_first_sharded_command_selects_the_turn(self):
        self.measured()
        self.assertFalse(self.waits(checks=("true", SUITE)))
        self.assertTrue(self.waits(checks=('sh extra.sh "$AK_SHARD"', SUITE)))

    def test_time_left_after_reading_history_decides_the_hold(self):
        self.measured()
        pace = history.suite_pace

        def slow_read(*args):
            time.time.return_value += 50
            return pace(*args)

        with patch.object(history, "suite_pace", slow_read):
            self.assertTrue(self.waits())    # 50 seconds left for 80 seconds of work
            self.assertFalse(self.waits())   # the deadline passed during the second read

    def test_a_slower_suite_still_waits(self):
        self.measured(60)
        self.assertTrue(self.waits())

    def test_a_tie_still_waits(self):
        self.measured(50)
        self.assertTrue(self.waits())

    def test_current_room_cannot_make_up_for_a_lower_idle_mean(self):
        self.measured()
        self.assertTrue(self.waits(idle=Fraction(21, 10)))

    def test_memory_leaves_only_one_place(self):
        self.measured()
        self.assertTrue(self.waits(free_mb=1500))

    def test_one_place_can_be_enough_but_one_must_fit(self):
        self.measured(20)
        self.assertFalse(self.waits(free_mb=1000))
        self.assertTrue(self.waits(free_mb=999))
        self.assertTrue(self.waits(idle=Fraction(1)))
        self.assertTrue(self.waits(idle=None))

    def test_home_takes_no_tests(self):
        self.measured()
        (config.HOME / config.CONFIG_NAME).write_text('work = ["turns"]\n')
        self.assertTrue(self.waits())

    def test_no_timings(self):
        self.assertTrue(self.waits())

    def test_a_helpers_times_say_nothing_about_home(self):
        self.measured(place="acme-helper")
        self.assertTrue(self.waits())


if __name__ == "__main__":
    unittest.main()
