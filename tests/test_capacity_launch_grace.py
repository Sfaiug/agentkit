"""A new background handoff of a queued run gets its own launch grace and keeps its place in line."""

from contextlib import redirect_stdout
import io
import math
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import Sandbox
from agentkit import config, handback, host, record, run, stop, watch

DEAD, STAMP, GRACE, REAL_OWNER, READINGS = 2 ** 30, 20000.0, handback.QUEUED_GRACE, record.process_owner, host.host_readings
PLACE = STAMP - 3600
STARTED = PLACE - 60
TASK = "---\nrepo: none\nrounds: 1\n---\n# Fix task\n\n## Done when\n```bash\ntrue\n```\n"


class Died(BaseException):
    """The launcher dying inside its handoff, before its child is on the receipt."""


class LaunchSandbox(Sandbox):
    def setUp(self):
        super().setUp()
        boot = host.boot_id()
        self.launcher = {"boot": boot, "ticks": 1, "started_at": STAMP - 60}
        self.child = self.child_id = {"boot": boot, "ticks": 2, "started_at": STAMP - 0.5}
        self.owner = {"pid": DEAD, "process_identity": self.launcher}
        owner = lambda pid=None: dict(self.owner) if pid is None else {"pid": pid, "process_identity": self.child_id}
        for target, name, kw in ((record, "process_owner", {"side_effect": owner}), (run, "run_placement", {"return_value": ("acme", None, {})}),
                                 (run, "update_scope_line", {}), (run.box, "check", {})):
            self.enterContext(patch.object(target, name, **kw))
        self.launched = []

    def receipt(self, name, **fields):
        directory = config.RUNS / name
        directory.mkdir()
        (directory / "log.txt").touch()
        (directory / "task.md").write_text(TASK)
        state = {
            "run_id": name, "title": f"Fix {name}", "state": "queued", "slot_waiting": True, "resume_from": "interrupted",
            "pid": DEAD, "process_identity": None, "started_at": STARTED, "queued_at": PLACE,
            "launched_session": None, "repo": None, "scratch": True, "no_merge": True, "run_depth": 0, **fields}
        record.save_state(directory, {k: v for k, v in state.items() if v is not ...})
        return directory

    def handoff(self, directory, child=None, *, now=STAMP, fail=None, park_as=False, expected=None):
        start = {"side_effect": fail} if fail else {"return_value": child} if child else {"side_effect": Died}
        with patch.object(run.orch, "start_in_slice", **start), patch.object(time, "time", return_value=now), redirect_stdout(io.StringIO()):
            try:
                run.spawn_bg(directory, ["resume", directory.name], expected=expected, park_as=park_as)
            except Died:
                pass
        return record.read_state(directory)

    def foreground(self, directory, owner=None, *, now=STAMP + 1, as_child=False):
        with patch.dict(os.environ, {config.RUN_DIR_ENV: str(directory) if as_child else ""}), \
                patch.object(record, "process_owner", **({"new": REAL_OWNER} if owner is None else {"return_value": owner})), \
                patch.object(time, "time", return_value=now), patch.object(run, "drive", return_value=0), \
                patch.object(run, "judge_queued", return_value=0), patch.object(run, "foreground_cli", return_value=False), redirect_stdout(io.StringIO()):
            self.assertEqual(run.resume_run([directory.name]), 0)
        return record.read_state(directory)

    def tick(self, now):
        self.launched.clear()
        with patch.object(run, "spawn_bg", side_effect=lambda d, *_a, **_kw: self.launched.append(d.name)):
            watch.recover_runs(cfg=self.cfg, log=lambda _line: None, now=now)
        return self.launched

    def reap(self, directory, now):
        with patch.object(time, "time", return_value=now):
            return run.reap(directory, {})["state"]

    def assertNoHandoff(self, state, *keys):
        self.assertEqual(set(keys or ("launch_owner", "launch_started_at", "launch_pending")) & set(state), set())

    def assertNoRevive(self, directory, state, now):
        self.assertEqual((state["queued_at"], state.get("launch_pending")), (PLACE, False))
        self.assertNoHandoff(state, "launch_owner", "launch_started_at")
        record.save_state(directory, {**state, "process_identity": None})
        self.assertIsNotNone(watch.dead_loop(record.read_state(directory), directory, now))

    def lone_handoff(self, name, *, now=STAMP, **fields):
        directory = self.receipt(name, slot_waiting=False, **fields)
        record.save_state(directory, {**self.handoff(directory, now=now), "slot_waiting": False})
        return directory


class LaunchGrace(LaunchSandbox):
    def test_a_new_handoff_clock_can_precede_its_queue_position(self):
        handoff, place = 10000.0, 10020.0
        waiter = self.receipt("20261218-1205-acme-waiter", queued_at=place, started_at=handoff - 60)
        written = self.handoff(waiter, now=handoff)
        self.assertEqual((written["queued_at"], written["launch_started_at"], written["launch_pending"]),
                         (place, handoff, True))
        lone = self.lone_handoff("20261218-1205-acme-lone", now=handoff, queued_at=place, started_at=handoff - 60)
        repaired = self.receipt("20261218-1205-acme-repaired", queued_at=handoff - 1000, started_at=handoff - 1060)
        record.save_state(repaired, {**self.handoff(repaired, now=handoff), "queued_at": place + 20})
        self.child_id = None
        unverified = self.receipt("20261218-1205-acme-unverified", queued_at=place, started_at=handoff - 60)
        unverified_state = self.handoff(unverified, child=DEAD + 1, now=handoff)
        self.assertEqual((unverified_state["queued_at"], unverified_state["launch_started_at"],
                          unverified_state["launch_pending"], unverified_state["process_identity"]),
                         (place, handoff, False, None))
        waiters = {waiter.name, repaired.name, unverified.name}
        resumed = []
        with patch.object(watch, "launch_resume", side_effect=lambda name, _log: resumed.append(name)):
            for now in (handoff, handoff + GRACE - 1, handoff + GRACE):
                ends = now >= handoff + GRACE
                self.assertEqual(set(self.tick(now)), waiters if ends else set(), now)
                for directory in (waiter, lone, repaired, unverified):
                    self.assertEqual(watch.dead_loop(record.read_state(directory), directory, now) is not None,
                                     ends, (directory.name, now))
                self.assertEqual(self.reap(lone, now), "interrupted" if ends else "queued", now)
                watch.resume_dead_loops(cfg=self.cfg, log=lambda _line: None, now=now)
                self.assertEqual(set(resumed), waiters if ends else set(), now)
        for directory, expected_place in ((waiter, place), (lone, place), (repaired, place + 20), (unverified, place)):
            saved = record.read_state(directory)
            self.assertEqual((saved["queued_at"], saved["launch_started_at"]), (expected_place, handoff), directory.name)
        base = {"state": "queued", "launch_pending": True, "pid": DEAD, "process_identity": self.launcher,
                "launch_owner": {"pid": DEAD, "process_identity": self.launcher}}
        nonpos = (0, -1, -0.5)
        for bad in (None, False, "soon", True, math.nan, math.inf, -math.inf, 10 ** 400, *nonpos):
            is_nonpos = not isinstance(bad, bool) and bad in nonpos
            self.assertFalse(handback.launch_grace({**base, "launch_started_at": bad, "queued_at": None, "started_at": "soon"}, 10), bad)
            if not is_nonpos:
                self.assertFalse(handback.launch_grace({**base, "launch_started_at": bad, "queued_at": bad, "started_at": bad}, 10), bad)
            fallbacks = ({"queued_at": place, "started_at": handoff - 60},
                         {"queued_at": None, "started_at": place},
                         {"queued_at": "soon", "started_at": place},
                         *(() if is_nonpos else ({"queued_at": bad, "started_at": place},)))
            for fallback in fallbacks:
                receipt = {**base, "launch_started_at": bad, **fallback}
                self.assertTrue(handback.launch_grace(receipt, handoff + GRACE), (bad, fallback))
                self.assertTrue(handback.launch_grace(receipt, place + GRACE - 1), (bad, fallback))
                self.assertFalse(handback.launch_grace(receipt, place + GRACE), (bad, fallback))
        for stamp in nonpos:
            self.assertFalse(handback.launch_grace({**base, "queued_at": stamp, "started_at": place}, place + 1), stamp)
            self.assertTrue(handback.launch_grace({**base, "queued_at": stamp}, 10), stamp)
            self.assertTrue(handback.launch_grace({**base, "queued_at": None, "started_at": stamp}, 10), stamp)

    def test_a_long_queued_waiter_whose_new_launcher_died_is_not_launched_again_at_once(self):
        directory = self.receipt("20261218-1200-acme-waiter")
        state = self.handoff(directory)
        self.assertEqual((self.tick(STAMP + 1), watch.dead_loop(state, directory, STAMP + 1)), ([], None))
        self.assertEqual((self.tick(STAMP + GRACE), watch.dead_loop(state, directory, STAMP + GRACE)[0]), ([directory.name], "resume"))
        self.assertEqual((state["pid"], state["launch_pending"], state["queued_at"], state["launch_started_at"], state["launch_owner"]),
                         (DEAD, True, PLACE, STAMP, {"pid": DEAD, "process_identity": self.launcher}))

    def test_both_recovery_passes_and_reap_wait_out_one_grace(self):
        waiter, lone = self.receipt("20261218-1201-acme-waiter"), self.lone_handoff("20261218-1201-acme-lone")
        self.handoff(waiter)
        for after in (1, GRACE - 1, GRACE):
            now, ends = STAMP + after, after >= GRACE
            self.assertEqual(self.tick(now), [waiter.name] if ends else [], after)
            for directory in (waiter, lone):
                self.assertEqual(watch.dead_loop(record.read_state(directory), directory, now) is not None, ends, (directory.name, after))
            self.assertEqual(self.reap(lone, now), "interrupted" if ends else "queued", after)
        reaped = record.read_state(lone)
        self.assertEqual((reaped["launch_owner"], reaped["launch_started_at"], record.read_state(waiter)["queued_at"]),
                         ({"pid": DEAD, "process_identity": self.launcher}, STAMP, PLACE))
        for directory in (self.receipt("20261218-1201-acme-ordered", stall_resume_at=STAMP),
                          self.receipt("20261218-1201-acme-live", pid=os.getpid(), process_identity=host.process_identity(os.getpid()))):
            self.assertIsNone(watch.dead_loop(record.read_state(directory), directory, STAMP + GRACE), directory.name)
        self.assertEqual(self.tick(STAMP + GRACE), [waiter.name])
        with self.assertRaisesRegex(config.Error, "changed while choosing recovery"):
            self.handoff(waiter, child=DEAD + 1, expected={"run_id": waiter.name})

    def test_damaged_legacy_verified_and_taken_over_receipts(self):
        launcher = {"pid": DEAD, "process_identity": self.launcher}
        pending = {"launch_pending": True, "launch_started_at": STAMP, "launch_owner": launcher, **launcher}
        taker = {**pending, "pid": DEAD + 1, "process_identity": self.child}
        rows = [
            ("pending", pending, True),
            ("pending-rounded-start", {**pending, "process_identity": {**self.launcher, "started_at": STAMP - 59}}, True),
            *((f"damaged-{i}", {**pending, "launch_started_at": bad}, False)
              for i, bad in enumerate(("soon", True, math.nan, math.inf, 10 ** 400))),
            ("damaged-fresh-place", {**pending, "launch_started_at": "soon", "queued_at": STAMP}, True),
            ("damaged-place", {**pending, "queued_at": "soon"}, True),
            ("taken-over", taker, False),
            ("taken-over-fresh-place", {**taker, "queued_at": STAMP}, False),
            ("taken-over-same-pid-after-reboot", {**pending, "process_identity": {**self.launcher, "boot": "acme"}}, False),
            ("taken-over-same-pid-recycled-ticks", {**pending, "process_identity": {**self.launcher, "ticks": 99}}, False),
            ("taken-over-from-unknown-owner", {**taker, "launch_owner": {"pid": DEAD, "process_identity": None}}, False),
            ("damaged-owner", {**pending, "launch_owner": {}}, True),
            ("taken-over-unverified", {**taker, "process_identity": None}, True),
            ("legacy", {"queued_at": STAMP}, True),
            ("legacy-pending", {"launch_pending": True, "process_identity": self.launcher, "queued_at": STAMP}, True),
            ("legacy-start", {"queued_at": None, "started_at": STAMP}, True),
            ("legacy-damaged-place", {"queued_at": "soon", "started_at": STAMP}, True),
            ("legacy-no-pid", {"pid": None, "queued_at": STAMP}, True),
            ("legacy-old", {}, False),
            ("failed", {"pid": None, "launch_pending": False, "queued_at": STAMP}, False),
            ("verified", {**taker, "launch_pending": False, "queued_at": STAMP}, False),
            ("unverified", {**taker, "launch_pending": False, "process_identity": None}, True),
        ]
        for name, fields, grace in rows:
            directory = self.receipt(f"20261218-1202-{name}", slot_waiting=False, **fields)
            self.assertEqual(watch.dead_loop(record.read_state(directory), directory, STAMP + 1) is None, grace, name)
            self.assertEqual(self.reap(directory, STAMP + 1), "queued" if grace else "interrupted", name)
        for status in ("running", "pass"):
            self.assertFalse(handback.launch_grace({**pending, "state": status}, STAMP + 1), status)

    def test_known_takeover_retires_clock_and_unverified_child_keeps_it(self):
        verified = self.receipt("20261218-1203-bg-verified")
        self.assertNoRevive(verified, self.handoff(verified, child=DEAD + 1), STAMP + 1)
        self.assertEqual(self.tick(STAMP + 1), [verified.name])
        # A freshly queued child whose birth was verified keeps it if a later identity read fails.
        fresh = self.receipt("20261218-1203-bg-fresh", queued_at=STAMP - 1, started_at=STAMP - 1)
        child = {**self.child, "started_at": STAMP}
        self.child_id = child
        self.assertEqual(self.handoff(fresh, child=os.getpid())["process_identity"], child)
        with patch.object(host, "process_identity", side_effect=[child, None]):
            adopted = self.foreground(fresh, as_child=True)
        self.assertEqual((adopted["queued_at"], adopted["process_identity"]), (STAMP - 1, child))
        with patch.object(host, "alive", return_value=False):
            self.assertEqual((fresh.name in self.tick(STAMP + 2), watch.dead_loop(adopted, fresh, STAMP + 2) is not None), (True, True))
        self.child_id = None
        unverified = self.receipt("20261218-1203-bg-unverified")
        state = self.handoff(unverified, child=DEAD + 2)
        self.assertEqual((state["queued_at"], state["launch_pending"], state["launch_started_at"], state["launch_owner"]),
                         (PLACE, False, STAMP, {"pid": DEAD, "process_identity": self.launcher}))
        self.assertEqual((unverified.name in self.tick(STAMP + GRACE - 1), unverified.name in self.tick(STAMP + GRACE)), (False, True))
        self.assertNoRevive(unverified, self.foreground(unverified, {"pid": DEAD + 2, "process_identity": self.child}, now=STAMP + 2), STAMP + 2)
        fg_known = self.receipt("20261218-1203-fg-known")
        self.handoff(fg_known)
        self.assertNoRevive(fg_known, self.foreground(fg_known, {"pid": DEAD + 3, "process_identity": self.child}), STAMP + 2)

    def test_unidentified_foreground_keeps_its_grace_until_its_slot_clears_it(self):
        # Alone, as the count cap holds a waiter behind any earlier one; the real host reader, as Sandbox's ignores AK_HOST_READINGS.
        (worktree := config.WORK / "acme").mkdir()
        fg_unknown = self.receipt("20261218-1203-fg-unknown", worktree=str(worktree), rounds=1, round_summaries=[])
        self.handoff(fg_unknown)
        unknown = self.foreground(fg_unknown, {"pid": os.getpid(), "process_identity": None}, now=STAMP + 5)
        self.assertEqual((unknown["queued_at"], unknown.get("launch_pending"), unknown.get("launch_started_at")), (PLACE, False, STAMP))
        self.assertNotIn("launch_owner", unknown)
        with patch.object(host, "alive", return_value=False):
            self.assertEqual((watch.dead_loop(unknown, fg_unknown, STAMP + GRACE - 1) is None,
                              watch.dead_loop(unknown, fg_unknown, STAMP + GRACE) is not None), (True, True))
        with patch.object(record, "process_owner", return_value={"pid": os.getpid(), "process_identity": self.child}), \
                patch.dict(os.environ, {"AK_MAX_RUNS": "4", "AK_HOST_READINGS": '{"cpus": 8, "free_mb": 20000, "load": 0}'}), \
                patch.object(time, "time", return_value=STAMP + 2), patch.object(run.jobs, "forget_owner_words"), patch.object(run, "history_start"), \
                patch.object(host, "host_readings", new=READINGS), patch.object(run, "join_session_project", side_effect=Died):
            with run.run_slot(fg_unknown, unknown), self.assertRaises(Died):
                self.assertNoHandoff(record.read_state(fg_unknown))
                run.loop(self.cfg, fg_unknown, fg_unknown / "task.md", {}, lambda _: None, unknown)
        self.assertNoHandoff(record.read_state(fg_unknown))

    def test_refusal_abandonment_stop_and_existing_queue_place_rule(self):
        waiter, lone = self.receipt("20261218-1204-refused-waiter"), self.lone_handoff("20261218-1204-refused-lone")
        self.handoff(waiter)
        parked = self.receipt("20261218-1204-park-as", state="running", slot_waiting=False, resume_after=STAMP + 60)
        before = record.read_state(parked)
        for directory, park_as in ((waiter, False), (lone, False), (parked, True)):
            with self.assertRaises(config.Error):
                self.handoff(directory, fail=OSError("no bus"), park_as=park_as, now=STAMP + 2)
        refused = record.read_state(waiter)
        self.assertEqual((refused["pid"], refused["process_identity"], refused["launch_pending"],
                          handback.launch_grace(refused, STAMP + 2)), (None, None, False, False))
        self.assertNoHandoff(refused, "launch_owner", "launch_started_at")
        self.assertNoHandoff(record.read_state(lone))
        self.assertEqual(record.read_state(parked), before)
        for name, end in (("stopped", lambda d: stop.end(d, keep=True, why="cancelled")),
                          ("errored", lambda d: run.mark_state(d, "error", "abandoned"))):
            directory = self.receipt(f"20261218-1204-{name}")
            self.handoff(directory)
            end(directory)
            self.assertNoHandoff(record.read_state(directory))
        reaped = self.lone_handoff("20261218-1204-reaped")
        self.assertEqual((self.reap(reaped, STAMP + GRACE), self.handoff(reaped, child=DEAD + 5, now=STAMP + 100)["queued_at"]),
                         ("interrupted", PLACE))


if __name__ == "__main__":
    unittest.main()
