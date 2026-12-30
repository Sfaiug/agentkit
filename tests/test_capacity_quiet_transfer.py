"""Only the launch still waiting on its own receipt can count a poll or return to ak."""

import fcntl
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from test_capacity_resume_owner import BASE, REPO, ResumeSandbox
from fixtures.clock import Clock
from agentkit import config, gate, history, record, run, waiter


# Change the receipt after pickup captured it but before the isolated waiter can read it.
# Its return goes to a stand-in for bin/ak so even a rejected reentry is visible.
PICKUP = """
import os, sys
from pathlib import Path
from agentkit import config, gate, record, run

target = Path(os.environ[config.RUN_DIR_ENV])
config.RUNS, config.HOME = target.parent, Path(sys.argv.pop())
config.REPO = config.HOME
gate.SLOT_POLL = 0.01
with record.record(target) as state:
    state.update(record.process_owner())

def enter(path, argv):
    if os.environ.get("TRANSFER"):
        with record.record(target) as state:
            state["process_identity"]["ticks"] += 1
    os.execv(path, argv)

run.pickup_while_queued(target, (10000.0, 0.0), execv=enter)
raise AssertionError("did not enter waiter")
"""


class QuietTransfer(ResumeSandbox):
    def setUp(self):
        super().setUp()
        self.target = self.receipt("acme")
        self.path = self.target / "run.json"
        self.queue = config.RUNS / ".slots.queue"
        self.lock = self.target / record.RECOVERY_LOCK
        self.original = record.read_state(self.target)
        history.start_run(self.target.name, repo="acme", started_at=BASE)
        self.enterContext(patch.dict(os.environ, {config.RUN_DIR_ENV: str(self.target)}))
        self.enterContext(patch.object(sys, "argv", ["ak", "run", "resume", self.target.name]))
        self.enterContext(patch.object(gate, "SLOT_POLL", 30.0))
        self.enterContext(patch.object(run, "_PICKUP_START", "old"))

    def test_isolated_waiter_uses_the_birth_at_pickup_and_returns_under_the_same_pid(self):
        entry = config.HOME / "bin" / "ak"
        entry.parent.mkdir()
        entry.write_text(f"""import json, os
print(json.dumps([os.getpid(), os.environ[{waiter.SLOT_WAIT_ENV!r}], os.getenv({waiter.SLOT_LAUNCH_ENV!r})]))
""")
        for transfer in ("yes", ""):
            with self.subTest(transfer=transfer):
                proc = subprocess.run([sys.executable, "-c", PICKUP, "run", "resume", "acme", config.HOME],
                                      cwd=REPO, env={**os.environ, "TRANSFER": transfer},
                                      check=True, capture_output=True, text=True, timeout=30)
                self.assertEqual(proc.stderr, "")
                charged = history.get("acme")["slot_wait_seconds"]
                if transfer:
                    self.assertEqual((proc.stdout, charged, history.phases("acme")), ("", 0, []))
                else:
                    pid, wait, owner = json.loads(proc.stdout)
                    self.assertEqual((pid, list(map(float, wait.split())), owner),
                                     (record.read_state(self.target)["pid"], [BASE, charged], None))

    def line(self, *ahead):
        self.queue.write_text(json.dumps({"at": self.now, "queue": [*ahead, self.target.name]}))

    def test_launch_without_a_recorded_birth_keeps_polling_until_admitted(self):
        ahead = self.receipt("first", queued_at=BASE - 10)
        with record.record(self.target) as state:
            state.pop("resume_from")
            state["process_identity"] = None
        self.now = BASE
        offers = []

        def sleep(delay):
            self.now += delay
            self.assertLessEqual(len(offers), 1)
            if offers:
                with record.record(ahead) as first:
                    first.update(state="pass", slot_waiting=False)
                self.line()

        def between(counted):
            offers.append(counted)
            run.pickup_while_queued(self.target, counted, current="old")

        clock = Clock(sleep)
        clock.time = clock.monotonic = lambda: self.now
        with patch.object(sys, "argv", ["ak", "run", "task.md"]), patch.object(gate, "time", clock), \
                patch.object(gate, "_host_admits", return_value=True), patch.object(gate.handback, "redress_seat"), \
                patch.object(os, "execv", side_effect=AssertionError("unverified handoff")):
            admitted = gate.wait_for_slot(self.target, between=between)
        self.assertEqual(offers, [(BASE, BASE + 30), None])
        self.assertEqual((admitted["state"], admitted["pid"], admitted["process_identity"]),
                         ("running", os.getpid(), self.own["process_identity"]))
        self.assertEqual(history.get("acme")["slot_wait_seconds"], 60)

    def test_failed_waiter_exec_discards_both_markers(self):
        def fail(*_):
            raise OSError

        self.assertFalse(run.pickup_while_queued(self.target, (BASE, BASE), execv=fail))
        self.assertNotIn(waiter.SLOT_LAUNCH_ENV, os.environ)
        self.assertNotIn(waiter.SLOT_WAIT_ENV, os.environ)

    def locked(self):
        with self.lock.open() as probe, self.assertRaises(BlockingIOError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def wait(self, wake, *, probe=None):
        args, returned = [], []
        self.now = BASE + 5    # second in a pair, a full poll until the ordinary read
        self.line("first")
        self.assertTrue(run.pickup_while_queued(self.target, (BASE, self.now),
                                                execv=lambda _, argv: args.extend(argv)))
        self.assertEqual(args[1:4], ["-I", "-S", waiter.__file__])
        count = waiter.count

        def sleep(delay):
            self.now += delay
            self.assertLessEqual(self.now, BASE + 65, "waiter failed to leave")
            wake()

        def resume(_, argv):
            self.locked()
            self.assertNotIn(waiter.SLOT_LAUNCH_ENV, os.environ)
            returned.append((argv, os.environ[waiter.SLOT_WAIT_ENV]))
            raise SystemExit(0)

        clock = Clock(sleep)
        clock.time = clock.monotonic = lambda: self.now
        with patch.object(waiter, "time", clock), patch.object(waiter.os, "execv", resume), \
                patch.object(waiter, "count", side_effect=lambda *a: (self.locked(), count(*a))[1]), \
                patch.object(waiter, "head", side_effect=probe or AssertionError("unexpected git probe")):
            with self.assertRaises(SystemExit) as exit:
                waiter.main(args[4:])
            self.assertIn(exit.exception.code, (None, 0))
        return returned

    def test_transfer_during_sleep_leaves_receipt_and_history_untouched(self):
        birth = self.own["process_identity"]
        for change in (dict(pid=self.other_pid), dict(process_identity={**birth, "boot": "another"}),
                       dict(process_identity={**birth, "ticks": birth["ticks"] + 1}),
                       dict(process_identity=None), dict(state="stopped"), dict(state="running"),
                       dict(run_id="another"), dict(slot_waiting=False), dict(resume_from=None),
                       dict(launch_pending=True), None):
            with self.subTest(change=change):
                self.path.write_text(json.dumps(self.original))
                before = json.dumps({**self.original, **change}) if change else None

                def transfer():
                    self.path.write_text(before) if before else self.path.unlink()
                    self.line()

                self.assertEqual(self.wait(transfer), [])
                self.assertEqual(self.path.read_text() if self.path.exists() else None, before)
                self.assertEqual((history.get("acme")["slot_wait_seconds"], history.phases("acme")), (0, []))

    def test_transfer_still_behind_skips_git(self):
        def transfer():
            record.save_state(self.target, {**self.original, **self.other_owner})
            self.line("first")

        self.assertEqual(self.wait(transfer), [])
        self.assertEqual(history.get("acme")["slot_wait_seconds"], 0)

    def test_transfer_during_git_probe(self):
        def transfer(repo):
            with record.recovery_lock(self.target, wait=False):
                record.save_state(self.target, {**self.original, **self.other_owner})
            return "new"

        self.assertEqual(self.wait(lambda: self.line("first"), probe=transfer), [])
        self.assertEqual(history.get("acme")["slot_wait_seconds"], 0)

    def test_promotion_counts_once_even_after_a_busy_poll(self):
        with self.lock.open("a") as lock:
            def promote():
                if self.now == BASE + 11:
                    record.save_state(self.target, {**self.original, "frozen_since": self.now})
                    fcntl.flock(lock, fcntl.LOCK_EX)
                else:
                    self.assertEqual(history.get("acme")["slot_wait_seconds"], 0)
                    fcntl.flock(lock, fcntl.LOCK_UN)
                self.line()

            returned = self.wait(promote)
        self.assertEqual(self.now, BASE + 20)
        self.assertEqual(returned, [([sys.executable, str(config.REPO / "bin" / "ak"), *sys.argv[1:]],
                                     f"{BASE} {self.now}")])
        self.assertEqual(history.get("acme")["slot_wait_seconds"], self.now - (BASE + 5))

    def test_promotion_during_handoff(self):
        for case in ("free", "busy", "lost"):
            with self.subTest(case=case):
                self.path.write_text(json.dumps(self.original))
                args, returned, sleeps = [], [], []
                self.now = BASE + 5    # second in a pair; place 0 polls at BASE + 20
                self.line("first")
                self.assertTrue(run.pickup_while_queued(self.target, (BASE, self.now),
                                                        execv=lambda _, argv: args.extend(argv)))
                self.now += 1
                self.line()
                if case == "lost":
                    record.save_state(self.target, {**self.original, **self.other_owner})
                before_wait = history.get("acme")["slot_wait_seconds"]
                before = self.path.read_text()
                count = waiter.count

                with self.lock.open("a") as lock:
                    if case == "busy":
                        fcntl.flock(lock, fcntl.LOCK_EX)

                    def sleep(delay):
                        sleeps.append(delay)
                        self.assertEqual((case, history.get("acme")["slot_wait_seconds"]), ("busy", before_wait))
                        fcntl.flock(lock, fcntl.LOCK_UN)
                        self.now += delay
                        self.line()

                    def resume(_, argv):
                        self.locked()
                        self.assertNotIn(waiter.SLOT_LAUNCH_ENV, os.environ)
                        returned.append((argv, os.environ[waiter.SLOT_WAIT_ENV]))
                        raise SystemExit(0)

                    clock = Clock(sleep)
                    clock.time = clock.monotonic = lambda: self.now
                    with patch.object(waiter, "time", clock), patch.object(waiter.os, "execv", resume), \
                            patch.object(waiter, "count", side_effect=lambda *a: (self.locked(), count(*a))[1]), \
                            patch.object(waiter, "head", side_effect=AssertionError("unexpected git probe")):
                        with self.assertRaises(SystemExit) as exit:
                            waiter.main(args[4:])
                        self.assertIn(exit.exception.code, (None, 0))
                billed = history.get("acme")["slot_wait_seconds"] - before_wait
                if case == "lost":
                    self.assertEqual((sleeps, returned, billed, self.path.read_text()), ([], [], 0, before))
                else:
                    expected_sleeps = [14.0] if case == "busy" else []
                    expected_at = BASE + (20 if case == "busy" else 6)
                    self.assertEqual((sleeps, self.now, billed), (expected_sleeps, expected_at, expected_at - (BASE + 5)))
                    self.assertEqual(returned, [([sys.executable, str(config.REPO / "bin" / "ak"), *sys.argv[1:]],
                                                 f"{BASE} {expected_at}")])


if __name__ == "__main__":
    unittest.main()
