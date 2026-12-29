"""One claim decides queue order, growth and frozen load from the same live owners."""

from contextlib import ExitStack
import fcntl
import json
import os
import socket
import threading
from pathlib import Path
import unittest
from unittest.mock import Mock, call, patch

from fixtures.sandbox import Sandbox
from agentkit import config, gate, gc, gitcall, history, host, land, look, machine_setup, record, stuck, transitions, worker

SMALL = {"cpus": 2, "mem_total_mb": 5120, "free_mb": 2048, "load": 1}
LARGE = {"cpus": 32, "mem_total_mb": 65536, "free_mb": 32768, "load": 2}
BIRTH = {"boot": "acme", "ticks": 1}


class ClaimOnce(Sandbox):
    def setUp(self):
        super().setUp()
        os.environ.pop("AK_MIN_FREE_MB", None)
        os.environ.update(AK_MAX_RUNS="8", AK_MAX_LOAD="2", AK_CGROUP_ROOT=str(self.root))
        for ctx in (patch.object(record, "process_owner", return_value={"pid": 10}),
                    patch.object(host, "alive", return_value=True),
                    patch.object(host, "process_identity", return_value=BIRTH),
                    patch.object(host, "process_cgroup", side_effect=lambda pid: f"/{pid}/worker"),
                    patch.object(gate, "STARTING", 180)):
            self.enterContext(ctx)
        self.peak = self.enterContext(patch.object(history, "recent_peak_rss_mb", return_value=1024))
        self.peaks = self.enterContext(patch.object(history, "peaks_so_far", return_value={"new": 256}))
        self.frozen = self.enterContext(patch.object(host, "frozen_cgroup", wraps=host.frozen_cgroup))
        (self.root / "1").mkdir()
        host.freezer(self.root / "1").write_text("1")
        self.me = self.put("me", 10, state="queued", queued_at=1, launched_session="acme")

    def put(self, name, pid, **fields):
        directory = config.RUNS / name
        directory.mkdir(exist_ok=True)
        state = {"run_id": name, "state": "running", "pid": pid, "process_identity": BIRTH,
                 "slot_waiting": True, **fields}
        record.save_state(directory, state)
        return state

    def holders(self):
        self.put("new", 2)
        self.put("old", 1)
        launched = config.RUNS / "old" / worker.LAUNCHED
        launched.touch()
        os.utime(launched, (100, 100))

    def test_growth_and_parent_freeze_on_small_and_large_hosts(self):
        self.holders()
        with gate.admission():
            self.assertFalse(gate.claim_slot(self.me, SMALL))
            self.assertEqual(self.me["slot_wait_reason"],
                             "waiting for memory · 2 G free, 1 starting run may take 0.8 G more, "
                             "a run needs 1 G above 1 G reserve")
            self.assertFalse(gate.claim_slot(self.me, LARGE))
            self.assertEqual(self.me["slot_wait_reason"],
                             "waiting for the host to calm · load 2 + 1 frozen run, limit 2")
            self.assertTrue(gate.claim_slot(self.me, dict(SMALL, free_mb=2816)))
            self.assertNotIn("slot_wait_reason", self.me)
            self.assertEqual(gate.slot_queue()[1:3], (3, []))

    def test_saved_turn_gives_dead_waiter_priority_over_the_same_seats_second(self):
        self.put("old", 1)
        second = self.put("second", 11, state="queued", queued_at=2, launched_session="acme")
        self.put("dead", 12, state="queued", queued_at=3, launched_session="docs",
                 process_identity=dict(BIRTH, ticks=2))
        with gate.admission():
            self.assertEqual(gate.slot_counts(self.me), (1, 0, ["dead", "second"]))
            self.assertTrue(gate.claim_slot(self.me, dict(LARGE, load=1)))
            record.save_state(config.RUNS / "me", self.me)
            self.assertEqual(gate.slot_queue()[1:3], (2, ["dead", "second"]))
            self.assertEqual(sorted(gate.slot_queue()[5].values()), [(0, ("dead",)), (1, ("second",))])
            self.assertFalse(gate.claim_slot(second, LARGE))
            self.assertEqual(second["slot_wait_reason"], "waiting for a slot · 1 ahead")
            self.peak.assert_called_once_with({})

    def test_same_lock_and_menu_look_still_see_arrivals_reused_pids_and_departures(self):
        with look.one_look(), gate.admission():
            record.runs()
            with patch.object(record, "unended", wraps=record.unended) as census:
                self.assertFalse(gate.claim_slot(self.me, LARGE, launch=True))
                census.assert_called_once_with()
            self.assertNotIn("slot_wait_reason", self.me)
            self.put("old", 1)
            with patch.object(history, "recent_peak_rss_mb", side_effect=RuntimeError), \
                    self.assertRaises(RuntimeError):
                gate.claim_slot(self.me, LARGE)
            with patch.object(host, "process_identity", return_value=dict(BIRTH, ticks=2)):
                self.assertFalse(gate.claim_slot(self.me, LARGE, launch=True))
                self.assertEqual(gate.slot_queue()[1], 0)
            self.assertFalse(gate.claim_slot(self.me, LARGE))
            self.assertEqual(self.me["slot_wait_kind"], "load")
            self.put("old", 1, state="pass")
            self.assertTrue(gate.claim_slot(self.me, LARGE))

    def test_one_locked_read_and_membership_check_per_record(self):
        self.put("dead", 3, process_identity=dict(BIRTH, ticks=2))
        self.put("nested", 4, run_depth=1)
        self.put("wait", 5, state="queued", queued_at=2)
        self.put("done", 6, state="pass")
        lock = gate.slot_lock

        def arriving(run_dir):
            prewarm.assert_called_once_with()
            census.assert_not_called()
            active.assert_not_called()
            self.holders()
            return lock(run_dir)

        with patch.object(record, "prewarm_unended", wraps=record.prewarm_unended) as prewarm, \
                patch.object(record, "unended", wraps=record.unended) as census, \
                patch.object(record, "process_active", wraps=record.process_active) as active, \
                patch.object(gate, "slot_lock", arriving), gate.admission(), \
                patch.object(record, "read_matching", wraps=record.read_matching) as reads, \
                patch.object(gate, "slot_place", wraps=gate.slot_place) as places:
            self.assertFalse(gate.claim_slot(self.me, LARGE))
            self.assertEqual(self.me["slot_wait_kind"], "load")
            self.assertEqual(gate.slot_queue()[1:3], (2, ["me", "wait"]))
            self.assertEqual([Path(c.args[0]).name for c in reads.call_args_list],
                             ["dead", "done", "me", "nested", "new", "old", "wait"])
            census.assert_called_once_with()
            self.assertEqual([c.args[0]["run_id"] for c in places.call_args_list],
                             ["dead", "nested", "new", "old", "wait"])
            self.assertEqual([c.args[0]["run_id"] for c in active.call_args_list], ["dead", "new", "old"])
            self.peaks.assert_called_once_with(["new"])
            self.assertEqual(self.frozen.call_args_list, [call(2), call(1)])

    def test_a_run_and_a_landing_check_wait_for_the_first_try_of_the_project_s_setup(self):
        repo, room = config.CODE / "acme", dict(LARGE, load=1)
        gitcall.git(self.root, "init", "-qb", "main", str(repo))
        (repo / "AGENTS.md").write_text("---\nsetup: ready\n---\n")
        (repo / "ready").write_text("#!/bin/sh\nexit 1\n")
        for line in ("add .", "update-index --chmod=+x ready", "-c user.name=a -c user.email=a commit -qm a",
                     "update-ref refs/remotes/origin/HEAD @"):
            gitcall.git(repo, *line.split())
        self.me["repo"], said = str(repo), []
        other = self.put("other", 11, state="queued", queued_at=2, launched_session="docs")
        with patch.object(machine_setup, "tick") as start, gate.admission():
            self.assertFalse(gate.claim_slot(self.me, room))
            self.assertEqual(self.me["slot_wait_reason"], "waiting for acme's setup on this machine")
            record.save_state(config.RUNS / "me", self.me)
            self.assertEqual(gate.slot_queue()[2], ["other"])   # it holds no other project's run
            self.assertTrue(gate.claim_slot(other, room))
            with patch.object(machine_setup, "HOLD", 0):    # one that hangs
                self.assertFalse(machine_setup.pending(repo))
            # its own `time`: a git waited for sleeps too
            with patch.object(land, "time", Mock(sleep=lambda _: machine_setup.run(repo))), \
                    self.assertRaises(KeyError), \
                    patch.object(gitcall, "commit_identity", side_effect=KeyError):
                land._check(None, self.me, None, (), None, said.append)
            self.assertEqual(said, ["waiting for acme's setup on this machine"])
            self.assertTrue(gate.claim_slot(self.me, room))
            start.assert_called_once_with([repo])
            with patch.object(socket, "gethostname", return_value="acme-mac"), \
                    patch.object(Path, "exists", lambda path: path.name != "machine-id"):   # on a Mac
                start.side_effect = config.Error("git never answered")
                self.assertFalse(machine_setup.pending(repo))
                self.assertTrue(machine_setup.pending(repo))    # asked: the next tick starts it
                self.assertEqual(machine_setup._last(repo)["version"][0], "acme-mac")

    def test_reentrant_claim_sees_a_departure_without_changing_the_outer_owners(self):
        self.put("old", 1)

        def during_peak(by_repo=None):
            self.put("old", 1, state="pass")
            with patch.object(history, "recent_peak_rss_mb", return_value=1024):
                self.assertTrue(gate.claim_slot(dict(self.me), LARGE))
            return 1024

        with gate.admission(), patch.object(history, "recent_peak_rss_mb", during_peak):
            self.assertFalse(gate.claim_slot(self.me, LARGE))
            self.assertEqual(self.me["slot_wait_kind"], "load")
            self.peaks.assert_called_with(["old"])
            self.assertEqual(gate.frozen_runs(self.me), 0)
            self.assertEqual(gate._starting(self.me, 1024), (0, 0))

    def test_cold_and_overloaded_skips(self):
        self.holders()
        self.peak.return_value = None
        with gate.admission():
            self.assertFalse(gate.claim_slot(self.me, dict(LARGE, load=3)))
            self.assertEqual(self.me["slot_wait_reason"], "waiting for the host to calm · load 3, limit 2")
            self.assertTrue(gate.claim_slot(dict(self.me, first=True), LARGE))
        self.frozen.assert_not_called()
        self.peaks.assert_not_called()

    def test_reprice_after_admission_uses_the_same_readings(self):
        now = 1_700_000_000.0
        self.holders()
        self.put("zero", 3, slot_started_at=now - 20)
        self.put("stale", 4, slot_started_at=now - 10)
        new_stamp, stale_stamp = (config.RUNS / name / worker.LAUNCHED for name in ("new", "stale"))
        new_stamp.touch()
        os.utime(new_stamp, ns=(int(now - 30) * 10**9, int(now - 30) * 10**9 + 123_456_789))
        stale_stamp.touch()
        os.utime(stale_stamp, (now - 25, now - 25))
        new_ns, self.peaks.return_value, seen, unlocked = new_stamp.stat().st_mtime_ns, {"new": 256, "zero": 1200}, [], []

        def record_decision(decision):
            with (config.RUNS / ".slots.lock").open("a") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fh, fcntl.LOCK_UN)
            unlocked.append(True)
            seen.append(decision)

        def poll(state, readings, **kw):
            with gate.admission():
                return gate.claim_slot(state, readings, **kw)

        no_reread = AssertionError("comparison reread config or host state")
        reread_guards = ((config, "min_free_mb"), (config, "max_load"), (config, "max_load_is_set"),
                         (config, "seat_first"), (transitions, "launched_first"), (gate, "_shows_nothing_yet"),
                         (host, "frozen_cgroup"), (history, "recent_peak_rss_mb"), (history, "peaks_so_far"))
        with patch.object(gate.time, "time", return_value=now), \
                patch.object(gate, "observe_admission", record_decision):
            # 1) Refused -> replacement admits; captures PeakPrices, queue identity & all starters.
            live_readings = dict(SMALL)
            self.assertFalse(poll(self.me, live_readings))
            self.assertEqual((len(seen), unlocked), (1, [True]))
            self.peak.assert_called_once()
            self.peaks.assert_called_once()
            d = seen[-1]
            self.assertIsInstance(d.prices, history.PeakPrices)
            self.assertEqual((d.run_id, d.at, d.queue_since, d.admitted, d.global_peak,
                              d.state["state"], d.state["slot_waiting"]),
                             ("me", now, now, False, 1024, "queued", True))
            self.assertEqual((d.peak, d.starting, d.free_mb, d.min_free_mb), (1024, (1792, 2), 2048, 1024))
            self.assertEqual({st["run_id"]: (ns, m, r) for st, ns, m, r in d.starters},
                             {"new": (new_ns, 256, 768), "zero": (None, 1200, 0), "stale": (None, 0, 1024)})
            live_readings["free_mb"] = 1
            with ExitStack() as guards:
                guards.enter_context(patch.dict(os.environ, {"AK_MIN_FREE_MB": "99999", "AK_MAX_LOAD": "0.1"}))
                for target, attr in reread_guards:
                    guards.enter_context(patch.object(target, attr, side_effect=no_reread))
                self.assertEqual((d.admits(d.peak, d.starting), d.admits(512, (256, 1))), (False, True))

            # 2) Admitted -> replacement refuses; incoming state & queue_since stay pre-grant.
            admit_me = dict(self.me)
            self.assertTrue(poll(admit_me, dict(SMALL, free_mb=3840)))
            d2 = seen[-1]
            self.assertEqual((d2.admitted, d2.state["state"], admit_me["state"], d2.queue_since,
                              d2.admits(d2.peak, d2.starting), d2.admits(1025, d2.starting)),
                             (True, "queued", "running", now, True, False))

            # 3) Masked CPU, frozen load, pressure, shared ceiling & thread limits hold; priority wins CPU.
            masked_cpu = dict(SMALL, building_cpu_used=1, building_cpu_waited=2)
            self.assertFalse(poll(self.me, masked_cpu))
            self.assertEqual((self.me["slot_wait_kind"], seen[-1].admits(128, (0, 0))), ("memory", False))
            config.save_session(self.cfg, "acme", "opus", ["opus"])
            config.set_seat_first("acme", True)
            with patch.object(history, "recent_peak_rss_mb",
                              lambda _=None: (gate.slot_counts(dict(self.me, run_id="other", launched_session=None)), 1024)[1]):
                self.assertFalse(poll(self.me, masked_cpu))
            self.assertTrue(seen[-1].admits(128, (0, 0)))
            config.set_seat_first("acme", False)
            for masked in (dict(SMALL, load=2), dict(SMALL, slice_memory_pressure=15),
                           dict(SMALL, task_room=(20, 2, [(40, [i]) for i in range(4)]))):
                self.assertFalse(poll(self.me, masked))
                with patch.object(gate, "_shows_nothing_yet", side_effect=no_reread):
                    self.assertFalse(seen[-1].admits(128, (0, 0)))
            self.assertFalse(poll(self.me, dict(SMALL, memory_groups=[["/p.slice", 200, 4096]])))
            self.assertEqual((seen[-1].admits(128, (0, 0)), seen[-1].admits(256, (0, 0))), (True, False))

            # Live thread check seeing a holder settle between _starting and _task_room_reason stays consistent.
            for drop in ("zero", "stale"):
                self.put(drop, 3, state="pass")
            os.utime(new_stamp, (now - 179.99, now - 179.99))
            clock = [now]
            with patch.object(gate.time, "time", lambda: clock[0]), \
                    patch.object(history, "peaks_so_far", side_effect=lambda _ids: (clock.__setitem__(0, clock[0] + 0.02), {"new": 256})[1]):
                holders = gate._slot_census(self.me)[0]
                rows = [(10 if h["run_id"] == "new" else 48, [i]) for i, h in enumerate(holders)]
                self.assertTrue(poll(dict(self.me), dict(LARGE, load=1, task_room=(20, 2, rows))))
            self.assertTrue(seen[-1].admits(seen[-1].peak, seen[-1].starting))
            os.utime(new_stamp, ns=(int(now - 30) * 10**9, int(now - 30) * 10**9 + 123_456_789))
            self.put("zero", 3, slot_started_at=now - 20)
            self.put("stale", 4, slot_started_at=now - 10)

            # 4) Skipped polls, failed claim, cancelled context, independent polls & reentrancy.
            before = len(seen)
            for st, kw, ctx in (
                (dict(self.me), {"launch": True}, None), (dict(self.me, run_id="behind", queued_at=99), {}, None),
                (dict(self.me), {}, patch.object(history, "recent_peak_rss_mb", return_value=None)),
                (dict(self.me, run_depth=1), {}, None), (dict(self.me), {}, patch.dict(os.environ, {"AK_MAX_RUNS": "0"})),
                (dict(self.me, waiting_on={"land": "tree"}), {}, None),
                (dict(self.me), {}, patch.object(gc, "disk_short", return_value=(100, 1024))),
                (dict(self.me, repo="/tmp/acme"), {}, patch.object(machine_setup, "pending", return_value=True)),
                (dict(self.me), {}, patch.object(stuck, "slot_stall", return_value="me")),
            ):
                with ExitStack() as stack:
                    if ctx is not None:
                        stack.enter_context(ctx)
                    poll(st, SMALL, **kw)
            with gate.admission(), patch.object(history, "recent_peak_rss_mb", side_effect=RuntimeError), \
                    self.assertRaises(RuntimeError):
                gate.claim_slot(self.me, SMALL)
            with self.assertRaises(RuntimeError), gate.admission():
                gate.claim_slot(self.me, SMALL)
                raise RuntimeError("cancelled")
            self.assertEqual(len(seen), before)

            def reenter(by_repo=None):
                with patch.object(history, "recent_peak_rss_mb", return_value=1024):
                    gate.claim_slot(dict(self.me, run_id="inner"), dict(SMALL, free_mb=3840))
                return 1024

            with patch.object(history, "recent_peak_rss_mb", reenter):
                self.assertFalse(poll(self.me, SMALL))
            self.assertEqual([d.run_id for d in seen[before:]], ["me"])

        # 5) Failing/mutating/reentrant callback & uncopyable records leave state, hints & live claims intact.
        def failing(decision):
            decision.state["state"] = decision.starters[0].state["state"] = "corrupted"
            poll(dict(self.me, run_id="second", queued_at=0.5),
                 dict(LARGE, load=1, building_cpu_used=1, building_cpu_waited=2), launch=True)
            raise RuntimeError("observer failed")

        live_me, gate._REFUSAL.kind, gate._REFUSAL.bound = dict(self.me), None, None
        with patch.object(gate, "observe_admission", failing):
            self.assertFalse(poll(live_me, dict(SMALL, free_mb=500)))
        self.assertEqual((live_me["state"], live_me["slot_wait_kind"], gate._REFUSAL.kind, gate._REFUSAL.bound,
                          record.read_state(config.RUNS / "new")["state"]),
                         ("queued", "memory", "memory", None, "running"))

        deep = json.loads("[" * 550 + "0" + "]" * 550)
        deep_seen = []
        with patch.object(gate, "observe_admission", deep_seen.append):
            self.assertTrue(poll(dict(self.me, extra=deep), dict(LARGE, load=1)))
            self.assertTrue(poll(dict(self.me), dict(LARGE, load=1, extra=deep)))
            self.put("deep", 5, extra=deep)
            self.assertTrue(poll(dict(self.me), dict(LARGE, load=1)))
            (config.RUNS / "deep" / "run.json").unlink()
        self.assertEqual(deep_seen, [])

        wait_dir, waited = config.RUNS / "me", []
        self.put("me", os.getpid(), state="queued", queued_at=1, launched_session="acme")
        (wait_dir / "log.txt").write_text("")
        with patch.object(record, "process_owner", return_value={"pid": os.getpid(), "process_identity": BIRTH}), \
                patch.object(gate, "_run_readings", return_value=dict(SMALL, free_mb=3840)), \
                patch.object(gate, "observe_admission", lambda d: (waited.append(d), (_ for _ in ()).throw(RuntimeError()))):
            final = gate.wait_for_slot(wait_dir)
        self.assertEqual((final["state"], len(waited), waited[0].admitted, waited[0].admits(1025, waited[0].starting)),
                         ("running", 1, True, False))

        by_thread = {}
        with patch.object(gate, "observe_admission", lambda d: by_thread.setdefault(threading.get_ident(), []).append(d.free_mb)):
            threads = [threading.Thread(target=poll, args=(dict(self.me), dict(SMALL, free_mb=mb))) for mb in (2000, 2100)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertCountEqual(by_thread.values(), [[2000], [2100]])


if __name__ == "__main__":
    unittest.main()
