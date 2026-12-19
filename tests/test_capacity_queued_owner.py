"""A returning resume still owns its queued receipt at each admission read (offline)."""

import os, unittest
from pathlib import Path
from unittest.mock import patch

from test_capacity_returning_resume import ReturningResume
from fixtures.clock import Clock
from agentkit import box, gate, history, record, run, waiter


class QueuedOwner(ReturningResume):
    def resume(self, *, later=False, **changes):
        admission, expected = gate.admission, 2 if later else 1
        now = float(self.counted.split()[1])
        if later:
            self.receipt("holder", state="running", **self.other_owner)

        def release(delay):
            nonlocal now
            self.assertTrue(later and poll.call_count == 1, "unexpected poll")
            now += delay
            self.promote(now)

        def before_read(*held):
            if poll.call_count == expected and changes:
                with record.record(self.target) as state:
                    state.update(changes)
                    if state["state"] != "queued":
                        state.pop("resume_from")
                self.before = self.path.read_bytes(), self.log_path.read_bytes()
            return admission(*held)

        clock = Clock(release)
        clock.time = clock.monotonic = lambda: now
        with patch.object(gate, "time", clock), patch.object(gate, "admission", side_effect=before_read) as poll, \
                patch.object(run, "installed_head", return_value=None):
            result = run.cmd_resume(self.argv)
        self.assertEqual(poll.call_count, expected)
        self.assertNotIn(waiter.SLOT_WAIT_ENV, os.environ)
        return result

    def refused(self, **changes):
        work = Path(record.read_state(self.target)["worktree"]) / "done"
        work.write_text("successor\n")
        self.assertEqual(self.resume(**changes), 1)
        self.untouched(*self.before)
        self.assertEqual(work.read_text(), "successor\n")

    def test_waiter_cannot_recover_dead_waiting_successor(self):
        self.refused(state="waiting", slot_waiting=False, pid=self.other_pid + 1)

    def test_head_pickup_cannot_reopen_finished_successor(self):
        os.environ[waiter.SLOT_WAIT_ENV] = self.head_marker
        self.refused(state="pass", verdict="PASS", slot_waiting=False, pid=self.other_pid + 1)

    def test_same_pid_different_birth_on_first_read(self):
        self.refused(process_identity=self.other_owner["process_identity"])

    def test_same_pid_different_birth_after_a_count_wait(self):
        self.refused(later=True, process_identity=self.other_owner["process_identity"])

    def test_live_transfer_after_a_count_wait_is_left_alone(self):
        self.refused(later=True, **self.other_owner)

    def test_unchanged_return(self):
        self.assertEqual(self.resume(), 0)
        self.passed()

    def test_freeze_changes_keep_verified_birth_place_and_counted_wait(self):
        began, since = map(float, self.counted.split())
        drop, identity = self.flaky_identity()
        with identity, patch.object(box, "check", side_effect=lambda: drop.extend([True, True])):
            self.assertEqual(self.resume(later=True, frozen_since=since), 0)
        self.passed()
        self.assertEqual(history.get(self.target.name)["slot_wait_seconds"], since + gate.SLOT_POLL - began)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(QueuedOwner(n) for n in loader.getTestCaseNames(QueuedOwner) if n in vars(QueuedOwner))


if __name__ == "__main__":
    unittest.main(verbosity=2)
