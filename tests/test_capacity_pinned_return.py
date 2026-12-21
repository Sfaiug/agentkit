"""A returning resume pins the checkout only for the slot it won, on its receipt as it stands (offline)."""

from contextlib import contextmanager
import fcntl, os, sys, unittest
from unittest.mock import patch

from test_capacity_returning_resume import ReturningResume
from agentkit import config, gate, record, run, versions, waiter, watch

REPLACEMENTS = ("dead replacement", "live replacement", "same pid, other start ticks", "same pid, other boot",
                "other run id", "other slot start", "receipt gone")


class PinnedReturn(ReturningResume):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(run, "lone_run", return_value=True))
        self.enterContext(patch.object(sys, "orig_argv", [sys.executable, *sys.argv]))
        self.pins = []    # the receipt as the launch enters its checkout
        self.enter = self.enterContext(patch.object(versions, "enter", side_effect=lambda _p, **_kw: self.pins.append(record.read_state(self.target))))
        self.queue = config.RUNS / ".slots.queue"
        self.saved = self.path.read_bytes(), self.log_path.read_bytes(), self.queue.read_bytes()

    def resume(self, granted=None, obtaining=None, failure=None):
        """`granted` runs once the slot is won, `obtaining` while the checkout is obtained."""
        wait, checkout, self.obtained, self.seen = gate.wait_for_slot, versions.checkout, [], []
        for path, data in zip((self.path, self.log_path, self.queue), self.saved):
            path.write_bytes(data)
        (self.target / "result.md").unlink(missing_ok=True)

        def won(*args, **kwargs):
            state = wait(*args, **kwargs)
            granted and granted()
            return state

        @contextmanager
        def obtain(code):
            self.obtained.append(code)
            obtaining and obtaining()
            if failure:
                raise failure
            with checkout(code) as path:
                yield path

        with patch.dict(os.environ, {waiter.SLOT_WAIT_ENV: self.counted}), \
                patch.object(gate, "wait_for_slot", side_effect=won), patch.object(versions, "checkout", obtain):
            return run.cmd_resume(self.argv)

    def take(self, case):
        if case == "receipt gone":
            self.path.unlink()
        else:
            with record.record(self.target) as state:
                birth = state["process_identity"]
                state.update({"dead replacement": dict(pid=self.other_pid + 1), "live replacement": self.other_owner,
                              "same pid, other start ticks": dict(process_identity={**birth, "ticks": birth["ticks"] + 1}),
                              "same pid, other boot": dict(process_identity={**birth, "boot": "another-boot"}),
                              "other run id": dict(run_id="other"),
                              "other slot start": dict(slot_started_at=state["slot_started_at"] + 1)}[case])
        self.seen.append((self.path.read_bytes() if self.path.exists() else None, self.log_path.read_bytes()))

    def rival(self):
        """A replacement in another process waits on the receipt's lock while the checkout is obtained."""
        with (self.target / record.RECOVERY_LOCK).open("a") as lock, self.assertRaises(BlockingIOError):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_a_slot_taken_before_its_pin_is_left_as_found(self):
        for case in REPLACEMENTS:
            with self.subTest(case=case):
                self.assertEqual(self.resume(granted=lambda: self.take(case)), 1)
                self.untouched(*self.seen[0])
                self.assertEqual((self.obtained, self.pins), ([], []))

    def test_its_own_checkout_failure_is_reported_and_releases_the_slot(self):
        with self.assertRaisesRegex(config.Error, "cannot check out ak"):
            self.resume(obtaining=self.rival, failure=config.Error("cannot check out ak 0123456789ab: fatal"))
        state = record.read_state(self.target)
        self.assertEqual((state["state"], state["slot_waiting"], "ak_checkout" in state, len(self.stops), self.pins),
                         ("error", False, False, 1, []))
        self.assertIn("cannot check out ak", (self.target / "result.md").read_text())

    def test_its_own_slot_is_pinned_through_freeze_and_thaw(self):
        now = float(self.counted.split()[1])
        notes = lambda: [watch.note_freeze(self.target, frozen, now + i) for i, frozen in enumerate((True, False, True))]
        self.assertEqual(self.resume(granted=notes, obtaining=self.rival), 0)
        self.passed()
        self.assertEqual([(pin["ak_checkout"], pin["frozen_since"], pin["thawed_at"]) for pin in self.pins], [(str(config.REPO), now + 2, now + 1)])
        self.enter.assert_called_once_with(config.REPO, granted=None)

    def test_a_rival_waits_for_either_lock_holding_neither(self):
        """The receipt's lock is held through the checkout: a poll or a launch waiting for it under the
        host's slot lock held every other launch until that checkout was done, and one waiting for the
        slot lock holding the receipt deadlocks a process of a version taking the slot lock first."""
        flock, waited = fcntl.flock, []
        locks = config.RUNS / ".slots.lock", self.target / record.RECOVERY_LOCK

        def observed(fd, operation):
            if not operation & fcntl.LOCK_NB:
                lock = os.fstat(fd if isinstance(fd, int) else fd.fileno())
                for path, other in (locks, locks[::-1]):
                    if path.exists() and os.path.samestat(lock, path.stat()):
                        with other.open("a") as free:
                            flock(free, fcntl.LOCK_EX | fcntl.LOCK_NB)   # BlockingIOError: waited holding it
                        waited.append(path.name)
            return flock(fd, operation)

        def stopped(_state):
            raise record.StopRequested
        before = self.path.read_bytes()
        with patch.object(fcntl, "flock", observed):
            with self.assertRaises(record.StopRequested):
                gate.wait_for_slot(self.target, validate=stopped)
            with self.assertRaisesRegex(config.Error, "the run changed"):
                run.spawn_bg(self.target, ["resume", self.target.name], expected={})
        self.assertEqual(waited, [record.RECOVERY_LOCK, ".slots.lock"] * 2)
        self.untouched(before)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(PinnedReturn(n) for n in loader.getTestCaseNames(PinnedReturn) if n in vars(PinnedReturn))


if __name__ == "__main__":
    unittest.main(verbosity=2)
