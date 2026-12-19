"""A verified interrupted background launch keeps its place in line while any new or unverified
attempt enters at the back, and damaged times never break queue ordering (offline)."""

from contextlib import redirect_stdout, suppress
import io, math, os, sys, time, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_capacity_launch_grace import DEAD, GRACE, PLACE, STARTED, STAMP as NOW, Died, LaunchSandbox
from agentkit import config, gate, handback, host, record, run, turns, watch

LATER = NOW + 1000
NO_TIME = ("soon", True, math.nan, math.inf, 10 ** 400, 0, -1.0, None)


def fake_owner(pid=DEAD, boot="boot-1", ticks=42):
    return {"pid": pid, "process_identity": None if boot is None else {"boot": boot, "ticks": ticks, "started_at": PLACE}}


VERIFIED = {"launch_pending": True, "launch_owner": fake_owner(), "reservation_pending": True}
WAITING = {"state": "queued", "slot_waiting": True, "resume_from": "interrupted"}


class QueuePosition(LaunchSandbox):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {"AK_RUN_DEPTH": "0", config.RUN_DIR_ENV: ""}))
        self.enterContext(patch.object(run.orch, "start_in_slice", return_value=DEAD + 1))
        self.enterContext(patch.object(turns, "stop_run_tree"))
        self.enterContext(patch.object(handback, "notify_recovery"))
        self.enterContext(patch.object(run.jobs, "answer_job_line", side_effect=Died))

    def receipt(self, name, **fields):
        defaults = dict(state="interrupted", slot_waiting=False, resume_from=..., **fake_owner())
        return super().receipt(name, **{**defaults, **fields})

    def at(self, now, call, *args):
        with patch.object(time, "time", return_value=now), redirect_stdout(io.StringIO()), suppress(Died):
            call(*args)

    def recover(self, directory, background, now=NOW):
        self.at(now, run.cmd_resume, [directory.name, *(["--bg"] if background else [])])
        state = record.read_state(directory)
        self.assertEqual((state["state"], state["slot_waiting"]), ("queued", True), directory.name)
        return state

    def refuse(self, directory, now=NOW, *, task=False):
        with patch.object(run.orch, "start_in_slice", side_effect=OSError("no room")), self.assertRaisesRegex(config.Error, "Could not launch"):
            if task:
                self.at(now, run.spawn_bg, directory, [str(directory / "task.md")])
            else:
                self.at(now, run.cmd_resume, [directory.name, "--bg"])
        return record.read_state(directory)

    def test_verified_handoff_keeps_place_and_legacy_or_invalid_starts_now(self):
        own, unknown = fake_owner(), fake_owner(boot=None)
        legacy = {"launch_pending": True, "reservation_pending": True}
        ident = own["process_identity"]
        def both_id(**kw):
            owner = fake_owner(**kw)
            return dict(VERIFIED, **owner, launch_owner=owner)
        rows = (
            ("legacy-queued", {**legacy, **WAITING}, PLACE),
            ("legacy-interrupted", legacy, NOW),
            ("legacy-running", {**legacy, "state": "running", "stall_resume_at": NOW - 1}, NOW),
            ("reaped-verified", VERIFIED, PLACE),
            ("running-verified", {**VERIFIED, "state": "running", "stall_resume_at": NOW - 1}, PLACE),
            ("rounded-start", {**VERIFIED, "process_identity": {**ident, "started_at": PLACE + 1.0}}, PLACE),
            ("no-start-secs", {**VERIFIED, "process_identity": {"boot": "boot-1", "ticks": 42}}, PLACE),
            ("unknown-birth", {**VERIFIED, **unknown, "launch_owner": unknown}, PLACE),
            ("error-with-witness", {**VERIFIED, "state": "error"}, NOW),
            ("exhausted-with-witness", {**VERIFIED, "state": "exhausted"}, NOW),
            ("unrelated-retry", {}, NOW),
            ("pending-not-true", {**VERIFIED, "launch_pending": "yes"}, NOW),
            ("owner-not-dict", {**VERIFIED, "launch_owner": "bad"}, NOW),
            ("missing-owner-id", {**VERIFIED, **unknown, "launch_owner": {"pid": DEAD}}, NOW),
            ("missing-state-id", {**VERIFIED, "process_identity": ..., "launch_owner": unknown}, NOW),
            ("pid-mismatch", {**VERIFIED, "pid": DEAD + 5}, NOW),
            ("pid-zero", {**VERIFIED, "pid": 0, "launch_owner": {**own, "pid": 0}}, NOW),
            ("pid-bool", {**VERIFIED, "pid": True, "launch_owner": {**own, "pid": True}}, NOW),
            ("boot-mismatch", {**VERIFIED, "process_identity": {**ident, "boot": "boot-2"}}, NOW),
            ("boot-blank", both_id(boot=" "), NOW),
            ("ticks-mismatch", {**VERIFIED, "process_identity": {**ident, "ticks": 43}}, NOW),
            ("ticks-bool", both_id(ticks=True), NOW),
            ("ticks-neg", both_id(ticks=-1), NOW),
            ("ticks-zero", both_id(ticks=0), PLACE),
            ("owner-pid-float", {**VERIFIED, "launch_owner": {**own, "pid": float(DEAD)}}, NOW),
            ("one-sided-none", {**VERIFIED, "process_identity": None}, NOW),
            ("owner-none-only", {**VERIFIED, "launch_owner": unknown}, NOW),
            ("empty-ids", {**VERIFIED, "process_identity": {}, "launch_owner": {**own, "process_identity": {}}}, NOW),
            *((f"no-place-{i}", {**VERIFIED, "queued_at": bad}, STARTED) for i, bad in enumerate(NO_TIME)),
            *((f"no-time-{i}", {**VERIFIED, "queued_at": bad, "started_at": bad}, NOW) for i, bad in enumerate(NO_TIME)))
        for background in (True, False):
            for name, fields, place in rows:
                state = self.recover(self.receipt(f"{name}-{background}", **fields), background)
                self.assertEqual(state["queued_at"], place, (name, background))
                self.assertNotIn("launch_owner", state, (name, background))

    def test_claimed_slot_survives_launcher_death_and_reap(self):
        for background in (True, False):
            for tag, birth, at, place in (("known", "boot-1", PLACE, PLACE), ("unknown", None, PLACE, PLACE),
                                          ("repaired", "boot-1", "soon", STARTED)):
                self.owner = first = fake_owner(boot=birth)
                handoff = self.receipt(f"handoff-{tag}-{background}", state="running", pid=os.getpid(), reservation_pending=True, queued_at=at)
                with patch.object(run.orch, "start_in_slice", side_effect=Died):
                    self.at(PLACE + 5, run.spawn_bg, handoff, [str(handoff / "task.md")])
                saved = record.read_state(handoff)
                self.assertEqual((saved["state"], saved["launch_pending"], saved["pid"], saved["process_identity"], saved["launch_owner"]),
                                 ("running", True, first["pid"], first["process_identity"], first))
                self.owner = fake_owner(DEAD + 10, boot=birth, ticks=55)
                recovered = self.recover(handoff, background)
                self.assertEqual((recovered["queued_at"], recovered["resume_from"]), (place, "interrupted"))
                self.assertNotIn("launch_owner", recovered)

    def test_adoption_ends_the_handoff(self):
        for background in (True, False):
            directory = self.receipt(f"fg-taken-{background}", **VERIFIED, worktree=str(config.WORK), rounds=1)
            state = self.recover(directory, False)
            self.assertNotIn("launch_owner", state)
            with patch.dict(os.environ, AK_MAX_RUNS="0"):
                self.assertTrue(gate.claim_slot(state, 0))
            record.save_state(directory, state)
            self.assertEqual(self.recover(directory, background, LATER)["queued_at"], LATER, background)
        child_died = self.receipt("child-died", **VERIFIED)
        started = self.recover(child_died, True)
        self.assertEqual((started["queued_at"], started["launch_pending"], started.get("launch_owner")), (PLACE, False, None))
        record.save_state(child_died, {**started, "state": "interrupted", "slot_waiting": False, "launch_pending": True})
        self.assertEqual(self.recover(child_died, True, LATER)["queued_at"], LATER)

    def test_another_launcher_dies_during_grace(self):
        for name, fields, kept in (("handoff", VERIFIED, PLACE), ("unrelated", {}, NOW),
                                   ("clock-back", dict(VERIFIED, queued_at=NOW + 20), NOW + 20)):
            directory = self.receipt(f"second-death-{name}", **fields)
            self.owner = fake_owner(DEAD + 20, ticks=77)
            mid = self.handoff(directory)
            self.assertEqual((mid["queued_at"], mid["launch_pending"], mid["launch_started_at"], mid["launch_owner"]),
                             (kept, True, NOW, self.owner))
            self.assertIsNone(watch.dead_loop(mid, directory, NOW + GRACE - 1))
            record.save_state(directory, {**mid, "slot_waiting": False})
            self.assertEqual(self.reap(directory, NOW + GRACE - 1), "queued")
            self.assertEqual(self.reap(directory, NOW + GRACE), "interrupted")
            self.owner = fake_owner(DEAD + 30, ticks=88)
            self.assertEqual(self.recover(directory, True, LATER)["queued_at"], kept, name)

    def test_refusing_a_parked_waiter_keeps_only_verified_evidence(self):
        self.owner, host_own = fake_owner(DEAD + 40, ticks=91), fake_owner(boot=host.boot_id())
        parked = self.receipt("parked-third", **{**VERIFIED, **host_own, "launch_owner": host_own}, state="queued",
                              slot_waiting=True, launch_started_at=PLACE,
                              deaths=[{"at": NOW - 600, "pid": DEAD - 2}, {"at": NOW - 300, "pid": DEAD - 1}])
        with patch.object(time, "time", return_value=NOW):
            watch.resume_dead_loops(cfg=self.cfg, log=lambda _l: None, now=NOW)
        parked_before = record.read_state(parked)
        self.assertEqual((parked_before["state"], parked_before["slot_waiting"], parked_before["launch_owner"]), ("interrupted", True, host_own))
        for attempt in (NOW + 10, NOW + 20):
            self.assertEqual(self.refuse(parked, attempt), parked_before)
        self.assertEqual(self.recover(parked, True, LATER)["queued_at"], PLACE)
        legacy_wait = self.receipt("refused-legacy-wait", slot_waiting=True, launch_pending=True,
                                   interrupted_at=STARTED + 5, interruption_reason="earlier death")
        lw = self.refuse(legacy_wait)
        self.assertEqual((lw["state"], lw["interrupted_at"], lw["interruption_reason"], lw["pid"], lw["process_identity"],
                          lw["launch_pending"], lw.get("launch_owner")), ("interrupted", STARTED + 5, "earlier death", None, None, False, None))
        self.assertIn("no room", lw["launch_error"])
        self.assertEqual(self.recover(legacy_wait, True, LATER)["queued_at"], LATER)

    def test_refused_launch(self):
        for name, fields, place, expect_owner, task in (
            ("error", {**VERIFIED, "state": "error"}, LATER, None, False),
            ("reaped", VERIFIED, PLACE, VERIFIED["launch_owner"], False),
            ("running", {**VERIFIED, "state": "running", "stall_resume_at": NOW - 1}, PLACE, VERIFIED["launch_owner"], False),
            ("claimed", {"state": "running", "pid": os.getpid()}, LATER, None, True),
        ):
            directory = self.receipt(f"refused-{name}", **fields)
            after = self.refuse(directory, task=task)
            self.assertEqual((after["state"], after.get("launch_owner")), ("interrupted", expect_owner), name)
            self.assertEqual(self.recover(directory, True, LATER)["queued_at"], place, name)
        queued = self.receipt("refused-queued", **VERIFIED, **WAITING)
        q_after = self.refuse(queued)
        self.assertEqual((q_after["state"], q_after["launch_pending"], q_after.get("launch_owner")), ("queued", False, None))
        self.assertEqual(self.recover(queued, True, LATER)["queued_at"], PLACE)

    def test_abandonment_retires_the_handoff(self):
        abandoned = self.receipt("preflight-refused", **VERIFIED, state="queued", slot_waiting=True)
        with patch.object(run, "started_on", return_value="now"), patch.object(run, "announce_safely"), \
                patch.object(run, "preflight", side_effect=run.Refused("launch rule changed")):
            self.assertTrue(run.judge_queued(abandoned, {}, lambda _: None, self.cfg))
        self.assertEqual(record.read_state(abandoned)["state"], "error")
        killed = self.receipt("killed-in-drive", **VERIFIED, state="running")
        with patch.object(run, "run_slot"), patch.object(run, "record_result"), patch.object(run, "announce"), \
                patch.object(run, "stop_run_tree"), patch.object(run.worktrees, "settle_run"), \
                patch.object(run, "loop", side_effect=run.Killed("killed twice")):
            self.assertEqual(run.drive(self.cfg, killed, {}, lambda _: None), 1)
        self.assertEqual(record.read_state(killed)["state"], "interrupted")
        for directory in (abandoned, killed):
            self.assertNoHandoff(record.read_state(directory))
            self.assertEqual(self.recover(directory, True, LATER)["queued_at"], LATER)
        capped = self.receipt("capped", **VERIFIED, state="running", scope="agentkit-run-capped", memory_cap_mb=4096)
        with patch.object(handback, "record_result"):
            self.assertEqual(handback.reap(capped, {}, memory_probe=lambda _: ("oom-kill", 1))["state"], "fail")
        self.assertNoHandoff(record.read_state(capped))

    def test_unidentified_foreground_grace(self):
        handoff = dict(VERIFIED, launch_started_at=PLACE + 50)
        queued = dict(WAITING, process_identity=None)
        self.owner = fake_owner(DEAD + 50, boot=None)
        cases = (
            *((dict(handoff, queued_at=at), at, NOW) for at in (PLACE, NOW, NOW + 20)),
            (dict(handoff, queued_at="soon", started_at=None), NOW, NOW),
            (dict(queued, queued_at=NOW + 20, launch_started_at=NOW), NOW + 20, NOW),
            (dict(queued, queued_at="soon", started_at=NOW + 20, launch_started_at=NOW), NOW + 20, NOW),
            (dict(queued, queued_at="soon", started_at=None, launch_started_at=NOW - 20), NOW, NOW - 20),
            (dict(queued, queued_at=None, started_at=None, launch_pending=True, launch_started_at=NOW + 15), NOW, NOW + 15),
            (dict(queued, queued_at=NOW - 5), NOW - 5, None),
            *((dict(queued, queued_at=bad), STARTED, NOW) for bad in NO_TIME),
            *((dict(queued, queued_at=bad, launch_pending=True, launch_started_at=stamp), STARTED, clock)
              for bad in NO_TIME for stamp, clock in ((NOW - 20, NOW - 20), (NOW + 15, NOW + 15), (0, 0), (-1, NOW), ("bad", NOW))))
        for i, (fields, place, clock) in enumerate(cases):
            with self.subTest(fields=fields):
                directory = self.receipt(f"fg-unid-{i}", **fields)
                saved = self.recover(directory, False)
                self.assertEqual((saved["queued_at"], saved.get("launch_started_at"), saved.get("launch_owner")), (place, clock, None))
                end = (clock or place) + GRACE
                self.assertIsNone(watch.dead_loop(saved, directory, end - 1))
                self.assertEqual(watch.dead_loop(saved, directory, end)[0], "resume")

    def test_damaged_owner_takeover(self):
        directory = self.receipt("takeover")
        for owner in (fake_owner(boot=" "), fake_owner(ticks=-1), fake_owner(pid=0), fake_owner(pid=-1)):
            state = dict(WAITING, **fake_owner(DEAD + 1), launch_pending=True, queued_at=PLACE,
                         launch_started_at=NOW, launch_owner=owner)
            self.assertEqual(watch.dead_loop(state, directory, NOW + 1)[0], "resume", owner)

    def test_damaged_times_including_huge_integers_do_not_break_queue_ordering(self):
        self.receipt("ahead", **WAITING, queued_at=7000.0)
        behind = self.receipt("behind", **WAITING, queued_at=8000.0)
        for background in (True, False):
            self.recover(self.receipt(f"damaged-{background}", **WAITING, launch_pending=True, queued_at="soon", started_at=math.nan), background)
            self.recover(self.receipt(f"huge-{background}", **VERIFIED, queued_at=10 ** 400, started_at=10 ** 400), background)
        with patch.object(time, "time", return_value=NOW):
            _, ahead, others = gate.slot_counts(record.read_state(behind))
        self.assertEqual((ahead, others), (1, ["ahead", "damaged-False", "damaged-True", "huge-False", "huge-True"]))


if __name__ == "__main__":
    unittest.main()
