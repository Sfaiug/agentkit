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

    def try_lock(self):
        with (self.target / record.RECOVERY_LOCK).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def rival(self):
        self.assertRaises(BlockingIOError, self.try_lock)

    def work(self, *args, **kwargs):
        self.try_lock()
        return super().work(*args, **kwargs)

    def test_a_slot_taken_before_its_pin_is_left_as_found(self):
        for case in REPLACEMENTS:
            with self.subTest(case=case):
                self.assertEqual(self.resume(granted=lambda: self.take(case)), 1)
                self.untouched(*self.seen[0])
                self.assertEqual((self.obtained, self.pins), ([], []))

    @contextmanager
    def locked_ending(self):
        def locked(call):
            def check(*args, **kwargs):
                self.rival()
                return call(*args, **kwargs)
            return check

        run.announce.side_effect = lambda *_a, **_kw: self.rival()
        with patch.object(run, "mark_state", locked(run.mark_state)), \
                patch.object(run, "record_result", locked(run.record_result)), \
                patch.object(run.history, "close_step", locked(run.history.close_step)), \
                patch.object(run.worktrees, "settle_run", side_effect=locked(run.worktrees.settle_run)) as settle:
            yield
        settle.assert_called_once()
        run.announce.assert_called_once()
        self.assertEqual([s["pid"] for s in self.stops], [os.getpid()])
        self.try_lock()

    def test_its_own_checkout_failure_is_reported_and_releases_the_slot(self):
        def obtaining():
            self.rival()
            # Even a release followed by immediate reacquisition would let a successor in.
            self.assertTrue(record.after_release(self.target, run.announce.assert_called_once))

        with self.locked_ending(), self.assertRaisesRegex(config.Error, "cannot check out ak"):
            self.resume(obtaining=obtaining, failure=config.Error("cannot check out ak 0123456789ab: fatal"))
        state = record.read_state(self.target)
        self.assertEqual((state["state"], state["slot_waiting"], "ak_checkout" in state, self.pins),
                         ("error", False, False, []))
        self.assertIn("cannot check out ak", (self.target / "result.md").read_text())

    def failed_final_save(self, checkout=None):
        save = record.save_state
        def full(directory, state):
            if directory == self.target and state.get("peak_rss_mb") == 17:
                self.rival()
                raise OSError("final sample failed")
            return save(directory, state)

        with self.locked_ending(), patch.object(run.history, "sample_rss", return_value=17), \
                patch.object(record, "save_state", full), \
                self.assertRaisesRegex(OSError, "final sample failed"):
            self.resume(failure=checkout)

    def test_a_failed_final_save_cannot_skip_the_checkout_error_notice_or_cleanup(self):
        self.failed_final_save(OSError("cannot create checkout"))
        self.assertIn("cannot create checkout", (self.target / "result.md").read_text())

    def test_a_worker_error_holds_the_receipt_through_a_failed_final_save(self):
        with patch.object(run, "loop", side_effect=config.Error("git diff failed")):
            self.failed_final_save()
        self.assertIn("git diff failed", (self.target / "result.md").read_text())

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

    def test_only_an_untouched_conflict_of_an_approved_task_leaves_its_version(self):
        fix = {"line": "git rebase", "log": "lander.log", "conflict": True}
        wait = {"line": ".merge-acme.lock", "joined": 7, "fix": fix}
        state = {"state": "waiting", "ak_checkout": "/old", "waiting_on": wait,
                 "review": {"verdict": "PASS", "done_when": True}, "verdict": "PASS"}
        for change in ({}, {"state": "queued", "resume_from": "waiting"}, {"landing_conflicts": 1},
                       {"waiting_on": {**wait, "joined": 0}}, {"waiting_on": {**wait, "joined": 7.5}},
                       {"waiting_on": {"line": wait["line"], "land": "a" * 40}}, {"state": "error"}):
            self.assertIsNone(versions.pinned({**state, **change}), change)
        for change in (
                {"state": "running"}, {"state": "pass"}, {"state": "waiting_login"},
                {"state": "interrupted"}, {"state": "stopped"}, {"state": "queued"},
                {"state": "queued", "resume_from": "interrupted"},
                {"landing_reds": 1}, {"review_pending": {"round": 1}}, {"review_pr": "acme"},
                {"verdict": "FAIL"}, {"review": None}, {"review": ["bad"]}, {"review": "x"},
                {"review": {"verdict": "FAIL"}},
                {"review": {"verdict": "PASS", "done_when": False}},
                {"waiting_on": ["bad"]}, {"waiting_on": "bad"}, {"waiting_on": "land"},
                {"waiting_on": 1},
                *({"waiting_on": {**wait, **more}} for more in (
                    {"fixing": True}, {"fixed": True}, {"land": "c" * 40},
                    {"line": None}, {"line": True}, {"line": "   "},
                    {"joined": False}, {"joined": True}, {"joined": -1},
                    {"joined": float("nan")}, {"joined": float("inf")}, {"joined": "7"},
                    {"fix": None}, {"fix": ["bad"]}, {"fix": {**fix, "conflict": 1}},
                    {"fix": {**fix, "conflict": "yes"}}, {"fix": {**fix, "moved": True}},
                    {"fix": {**fix, "line": "  "}}, {"fix": {**fix, "log": None}},
                    {"fix": {**fix, "log": ""}}, {"fix": {**fix, "tests": ["test_api"]}},
                    {"fix": {"line": "red", "log": "x"}}))):
            self.assertEqual(versions.pinned({**state, **change}), "/old", change)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(PinnedReturn(n) for n in loader.getTestCaseNames(PinnedReturn) if n in vars(PinnedReturn))


if __name__ == "__main__":
    unittest.main(verbosity=2)
