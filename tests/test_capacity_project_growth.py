"""Each new and starting run is priced from its own exact checkout peak."""

from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import unittest
from unittest.mock import call, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.clock import Clock  # noqa: E402
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, gate, history, host, launch_marker, launch_memory, memory_comparison  # noqa: E402
from agentkit import memory_forecast, orch, record, stuck, turns, waiter, worker  # noqa: E402

NOW = 20 * 86400
BIRTH = {"boot": "acme", "ticks": 1}
SMALL_REPO = "/home/fixture/team-a/acme"
LARGE_REPO = "/home/fixture/team-b/acme"
OTHER_REPO = "/home/fixture/team-c/acme"
FOURTH_REPO = "/home/fixture/team-d/beta"


class CapacityProjectGrowth(Sandbox):
    def setUp(self):
        super().setUp()
        for var in ("AK_MIN_FREE_MB", "AK_MAX_LOAD", "AK_MAX_RUNS", "AK_HOST_READINGS"):
            os.environ.pop(var, None)
        for ctx in (patch.object(history.time, "time", return_value=NOW),
                    patch.object(record, "process_owner", return_value={"pid": 10}),
                    patch.object(host, "alive", return_value=True),
                    patch.object(host, "process_identity", return_value=BIRTH),
                    patch.object(gate, "SLOT_POLL", 0),
                    patch.object(gate, "STARTING", 180)):
            self.enterContext(ctx)
        with closing(history._connect()):
            pass
        self.seq = 0

    def _sql(self, query, params=()):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(query, params)

    def add_history(self, peak, repo_path, *, repo="acme", finished=NOW - 60):
        self.seq += 1
        run_id = f"hist-{self.seq:02d}"
        self._sql("INSERT INTO runs (run_id, repo, final_state, finished_at, peak_rss_mb) "
                  "VALUES (?, ?, 'pass', ?, ?)", (run_id, repo, finished, peak))
        if repo_path is not None:
            run_dir = config.RUNS / run_id
            run_dir.mkdir(exist_ok=True)
            record.save_state(run_dir, {"run_id": run_id, "repo": repo_path, "state": "pass"})
        return run_id

    def seed_mixed_history(self):
        # N=12 -> k=4: global median 1024; SMALL_REPO=320, LARGE_REPO=2304; OTHER_REPO unpriced (3 < 4).
        for _ in range(4):
            self.add_history(320.0, SMALL_REPO)
            self.add_history(2304.0, LARGE_REPO)
        for _ in range(3):
            self.add_history(1024.0, OTHER_REPO)
        self.add_history(1024.0, FOURTH_REPO, repo="beta")

    def add_holder(self, run_id, repo, *, measured=None, settled=False):
        run_dir = config.RUNS / run_id
        run_dir.mkdir(exist_ok=True)
        state = {"run_id": run_id, "state": "running", "pid": 20 + self.seq,
                 "process_identity": BIRTH, "slot_waiting": False,
                 "slot_started_at": NOW - 400 if settled else NOW - 60}
        if repo is not ...:
            state["repo"] = repo
        self.seq += 1
        record.save_state(run_dir, state)
        if settled:
            launched = run_dir / worker.LAUNCHED
            launched.touch()
            os.utime(launched, (NOW - 300, NOW - 300))
        if measured is not None:
            self._sql("INSERT OR REPLACE INTO runs (run_id, repo, final_state, peak_rss_mb) "
                      "VALUES (?, 'acme', 'running', ?)", (run_id, measured))
        return state

    def drop_holders(self, *run_ids):
        for run_id in run_ids:
            run_dir = config.RUNS / run_id
            if (run_dir / "run.json").exists():
                record.save_state(run_dir, {"run_id": run_id, "state": "pass"})

    def probe(self, repo, readings, *, extra=None):
        state = {"run_id": "caller", "run_depth": 0, "state": "queued", "slot_waiting": True}
        if repo is not ...:
            state["repo"] = repo
        if extra:
            state.update(extra)
        with gate.admission():
            admitted = gate.claim_slot(state, readings)
        return admitted, state

    def unit_readings(self, room, *, cpus=8, shared=False, free_mb=32768, total_mb=65536):
        base = {"cpus": cpus, "mem_total_mb": total_mb, "free_mb": free_mb,
                "slice_memory_pressure": 0}
        if shared:
            base["memory_groups"] = [["/parent.slice", room, 16384]]
        else:
            base.update(slice_memory_used_mb=16384 - room, slice_memory_high_mb=16384)
        return base

    def test_both_directions_exact_paths_cores_and_shared_caps(self):
        self.seed_mixed_history()
        prices = {}
        self.assertEqual(history.recent_peak_rss_mb(prices), 1024.0)
        self.assertEqual(prices, {SMALL_REPO: 320.0, LARGE_REPO: 2304.0})

        # Prove old global-1024 failures in both directions, across 1/many cores and unit/shared caps:
        # 1) Small + small fits at 640 (old global needed 2048); 2) Large + large holds at 4607
        # (old global admitted at 2048); 3) Large + small@150 needs 2474 (old global admitted at 1898).
        cases = (
            (SMALL_REPO, None, None, 320),
            (LARGE_REPO, None, None, 2304),
            (OTHER_REPO, None, None, 1024),
            (SMALL_REPO, SMALL_REPO, None, 640),
            (LARGE_REPO, LARGE_REPO, None, 4608),
            (LARGE_REPO, SMALL_REPO, 150.0, 2474),
            # Preserve global 1024 for unknown/unpriced peers even when caller has a forecast.
            (SMALL_REPO, OTHER_REPO, None, 1344),
            (LARGE_REPO, OTHER_REPO, None, 3328),
            # Unknown caller uses global 1024 while known peer keeps its own forecast.
            (OTHER_REPO, SMALL_REPO, None, 1344),
            (OTHER_REPO, LARGE_REPO, None, 3328),
            # Exact checkout path only: trailing slash is unrecognized -> global 1024.
            (SMALL_REPO + "/", SMALL_REPO, None, 1344),
        )
        for cpus, shared in ((1, False), (32, False), (8, True)):
            for idx, (caller_repo, holder_repo, measured, exact) in enumerate(cases):
                hid = f"h-{cpus}-{int(shared)}-{idx}"
                if holder_repo is not None:
                    self.add_holder(hid, holder_repo, measured=measured)
                try:
                    with self.subTest(cpus=cpus, shared=shared, caller=caller_repo,
                                      holder=holder_repo, measured=measured):
                        ok_low, low_state = self.probe(
                            caller_repo, self.unit_readings(exact - 1, cpus=cpus, shared=shared))
                        self.assertFalse(ok_low)
                        self.assertEqual(low_state["slot_wait_kind"], "unit memory")
                        ok_fit, _ = self.probe(
                            caller_repo, self.unit_readings(exact, cpus=cpus, shared=shared))
                        self.assertTrue(ok_fit)
                finally:
                    if holder_repo is not None:
                        self.drop_holders(hid)

    def test_per_holder_clamping_settled_exclusion_unhashable_and_single_query(self):
        self.seed_mixed_history()
        # Small starter measured above its 320 peak (400) contributes 0 (never subtracts from large).
        self.add_holder("small-over", SMALL_REPO, measured=400.0)
        self.add_holder("large-start", LARGE_REPO)
        self.add_holder("large-settled", LARGE_REPO, settled=True)
        self.add_holder("bad-list", ["acme"])
        self.add_holder("bad-dict", {"path": SMALL_REPO})
        self.add_holder("missing", ...)
        real_peak, real_peaks = history.recent_peak_rss_mb, history.peaks_so_far
        with patch.object(history, "recent_peak_rss_mb", wraps=real_peak) as spy_peak, \
                patch.object(history, "peaks_so_far", wraps=real_peaks) as spy_peaks, \
                patch.object(history, "_writing", side_effect=AssertionError("must not lock")), \
                patch.object(history.waiter, "writing", side_effect=AssertionError("must not lock")):
            # Caller has unhashable repo -> global 1024.
            # Starters growth: small-over=0, large-start=2304, bad-list/bad-dict/missing=3*1024.
            # Total needed = 1024 + 2304 + 3072 = 6400; settled holder excluded.
            ok_low, st = self.probe(["acme"], self.unit_readings(6399))
            self.assertFalse(ok_low)
            self.assertIn("4 starting runs", st["slot_wait_reason"])
            spy_peak.assert_called_once()
            self.assertIsInstance(spy_peak.call_args.args[0], dict)
            spy_peaks.assert_called_once()
            self.assertCountEqual(spy_peaks.call_args.args[0],
                                  ["small-over", "large-start", "bad-list", "bad-dict", "missing"])
        self.assertTrue(self.probe({"path": LARGE_REPO}, self.unit_readings(6400))[0])

        # _starting called without forecasts keeps legacy uniform-peak behavior.
        holders = [self.add_holder("legacy-s", SMALL_REPO, measured=150.0)]
        self.assertEqual(gate._starting({"run_id": "caller"}, 1024.0, holders), (874.0, 1))
        self.assertEqual(gate._starting({"run_id": "caller"}, 1024.0, holders,
                                        {SMALL_REPO: 320.0}), (170.0, 1))

    def test_physical_reserve_and_other_gates_stay_intact(self):
        self.seed_mixed_history()
        # 4096 MiB host -> 20% physical reserve is 819.2 MiB.
        # Large caller (2304) + small holder@150 (170 growth) needs 2474 + 819.2 = 3293.2 MiB free.
        self.add_holder("small-m", SMALL_REPO, measured=150.0)
        base = {"cpus": 1, "mem_total_mb": 4096, "slice_memory_pressure": 0}
        ok, st = self.probe(LARGE_REPO, {**base, "free_mb": 3292.0})
        self.assertFalse(ok)
        self.assertIn("above 0.8 G reserve", st["slot_wait_reason"])
        self.assertTrue(self.probe(LARGE_REPO, {**base, "free_mb": 3293.2})[0])

        # Single-caller physical free: large needs its 2304 peak; small still respects 819.2 reserve.
        self.drop_holders("small-m")
        self.assertFalse(self.probe(LARGE_REPO, {**base, "free_mb": 2303.0})[0])
        self.assertTrue(self.probe(LARGE_REPO, {**base, "free_mb": 2304.0})[0])
        self.assertFalse(self.probe(SMALL_REPO, {**base, "free_mb": 819.0})[0])
        self.assertTrue(self.probe(SMALL_REPO, {**base, "free_mb": 819.2})[0])

        # Small caller + small holder@0 needs 640 + 819.2 = 1459.2 (would fail at 2867.2 globally).
        self.add_holder("small-0", SMALL_REPO)
        self.assertFalse(self.probe(SMALL_REPO, {**base, "free_mb": 1458.0})[0])
        self.assertTrue(self.probe(SMALL_REPO, {**base, "free_mb": 1459.2})[0])

        # Load, CPU starvation, pressure, count cap, --first and stall escape stay intact.
        roomy = self.unit_readings(8192, cpus=4)
        with patch.dict(os.environ, {"AK_MAX_LOAD": "2"}):
            self.assertEqual(self.probe(SMALL_REPO, {**roomy, "load": 3})[1]["slot_wait_kind"], "load")
            self.assertTrue(self.probe(SMALL_REPO, {**roomy, "load": 3}, extra={"first": True})[0])
        self.assertEqual(self.probe(SMALL_REPO, {**roomy, "building_cpu_used": 1,
                                                 "building_cpu_waited": 2})[1]["slot_wait_kind"], "cpu")
        self.assertEqual(self.probe(SMALL_REPO, {**roomy, "slice_memory_pressure": 15})[1]["slot_wait_kind"],
                         "unit memory")
        with patch.object(stuck, "slot_stall", return_value="caller"):
            ok, st = self.probe(LARGE_REPO, self.unit_readings(1000))
            self.assertTrue(ok)
            self.assertIn("went in on a stall", st["slot_stall"])

    def add_launch(self, name, role, first, at, slot, peak, observed=0):
        self._sql("INSERT INTO launch_memory VALUES (?, 'acme', ?, ?, ?, ?, ?, 100, ?)",
                  (name, slot, at, observed, role, first, peak))

    def seed_launch_history(self, lifetime=512, startup=256, growth=0):
        self._sql(launch_memory.SCHEMA)
        for i in range(4):
            name = self.add_history(lifetime, SMALL_REPO)
            self.add_launch(name, "executor", 1, (NOW - 200 + i) * 10**9, NOW - 300, startup)
            self.add_launch(name, "reviewer", 0, (NOW - 100 + i) * 10**9, NOW - 300, 100 + growth)

    def add_starting_worker(self, name, role, first, measured, stamp, observed=0):
        holder = self.add_holder(name, SMALL_REPO, measured=measured)
        directory = config.RUNS / name
        record.save_state(directory, dict(holder, step=role, prompt="private"))
        (directory / worker.LAUNCHED).touch()
        os.utime(directory / worker.LAUNCHED, ns=(stamp, stamp))
        self.add_launch(name, role, first, stamp, holder["slot_started_at"], measured, observed)

    def rows(self):
        with closing(sqlite3.connect(history.path())) as db:
            db.row_factory = sqlite3.Row
            return list(db.execute("SELECT rowid, * FROM memory_comparisons ORDER BY rowid"))

    def launch_readings(self, run_id, observed_ns):
        with closing(sqlite3.connect(history.path())) as db:
            return db.execute("SELECT sampled_ns, mb FROM launch_samples WHERE run_id=? AND observed_ns=? "
                              "ORDER BY sampled_ns", (run_id, observed_ns)).fetchall()

    def strip_cutoffs(self, *rows):
        for row in rows:
            self._sql("UPDATE memory_comparisons SET starters=? WHERE rowid=?", (json.dumps([
                {k: v for k, v in s.items() if k != "cutoff_ns"} for s in json.loads(row["starters"])]), row["rowid"]))

    @staticmethod
    def since_sample(peak, sample_mb, sample_ns, later_mb, later_ns, estimate, observed, shortfall):
        return dict(basis="since_sample", peak_at_poll_mb=peak, sample_at_poll_mb=sample_mb, sample_at_poll_ns=sample_ns,
                    later_peak_mb=later_mb, later_peak_ns=later_ns, estimate_mb=estimate, observed_mb=observed, shortfall_mb=shortfall)

    def test_forecast_comparison_leaves_real_admission_unchanged(self):
        self.enterContext(patch.object(gate, "SLOT_POLL", 30))
        self.seed_launch_history()
        stamp, observed = (NOW - 10) * 10**9 + 1, 2**58 + 1
        self.enterContext(patch.object(gate.time, "monotonic_ns", return_value=observed + 1))
        self.add_starting_worker("first", "executor", True, 100, stamp, observed)
        self.add_starting_worker("retry", "reviewer", False, 150, stamp, observed)
        (config.RUNS / "latest").symlink_to("first")
        self.add_holder("missing", SMALL_REPO)

        prior = dict(queued_at=NOW - 10, slot_started_at=NOW - 900, process_identity={"boot": "prior", "ticks": 2})
        ok, state = self.probe(SMALL_REPO, self.unit_readings(1300), extra=prior)
        self.assertFalse(ok)
        self.assertEqual((state["slot_wait_kind"], gate.slot_queue()[2]), ("unit memory", ["caller"]))
        row, = self.rows()
        self.assertEqual((row["run_id"], row["at"], row["queue_since"], row["incoming_boot"],
                          row["slot_started_at"], row["slot_boot"]), ("caller", NOW, NOW - 10, "prior", None, None))
        self.assertEqual((row["admitted"], row["trial_admitted"], row["free_mb"], row["min_free_mb"]),
                         (0, 1, 32768, 65536 * .2))
        # Live prices count the alias. Projection counts each run once, even around unknowns.
        self.assertEqual((row["peak_mb"], row["starting_mb"], row["starting_count"]), (512, 1698, 4))
        self.assertEqual((row["trial_peak_mb"], row["trial_starting_mb"], row["trial_starting_count"],
                          row["startup_mb"]), (337, 911, 3, 337))
        key = dict(boot="acme", launched_ns=stamp, observed_ns=observed)
        self.assertEqual(json.loads(row["starters"]), [
            dict(run_id="first", role="executor", slot_started_at=NOW - 60, remaining_mb=412, measured_mb=100,
                 cutoff_ns=observed + 1, projection=dict(key, run_id="first", startup_mb=337, peak_at_poll_mb=100)),
            dict(run_id="missing", role=None, slot_started_at=None, remaining_mb=512, measured_mb=None,
                 projection=None),
            dict(run_id="retry", role="reviewer", slot_started_at=NOW - 60, remaining_mb=362, measured_mb=150,
                 cutoff_ns=observed + 1, projection=dict(key, run_id="retry", growth_mb=162, peak_at_poll_mb=150))])

        roomy = self.unit_readings(4096)
        ok, state = self.probe(OTHER_REPO, dict(roomy, building_cpu_used=1, building_cpu_waited=2))
        self.assertFalse(ok)
        self.assertEqual(state["slot_wait_kind"], "cpu")
        cpu = self.rows()[-1]
        self.assertEqual((cpu["admitted"], cpu["trial_admitted"], cpu["startup_mb"]), (0, 0, None))

        def owner():
            clock.return_value = NOW + 2.25
            return {"pid": 10, "process_identity": BIRTH}

        with patch.object(gate.time, "time", return_value=NOW + 2) as clock, \
                patch.object(record, "process_owner", side_effect=owner):
            ok, state = self.probe(SMALL_REPO, roomy, extra=prior)
        self.assertTrue(ok)
        self.assertEqual((state["state"], state["slot_started_at"], gate.slot_queue()[2]), ("running", NOW + 2.25, []))
        _, _, grant = self.rows()
        self.assertEqual((grant["at"], grant["queue_since"], grant["incoming_boot"], grant["admitted"],
                          grant["trial_admitted"], grant["slot_started_at"], grant["slot_boot"]),
                         (NOW + 2, NOW - 10, "prior", 1, 1, state["slot_started_at"], "acme"))

        with patch.object(waiter, "writing", side_effect=BlockingIOError) as busy, \
                patch.object(memory_comparison.time, "sleep") as nap, \
                patch.object(launch_memory, "granted") as granted:
            self.assertTrue(self.probe(SMALL_REPO, roomy)[0])
        self.assertEqual(busy.call_args_list,
                         [call(history.path(), wait=False)] * (len(memory_comparison._WRITE_BACKOFF) + 1))
        self.assertEqual([c.args[0] for c in nap.call_args_list], list(memory_comparison._WRITE_BACKOFF))
        granted.assert_not_called()
        with patch.object(memory_forecast, "project", side_effect=RuntimeError):
            self.assertFalse(self.probe(SMALL_REPO, self.unit_readings(1300))[0])
        self.assertEqual(len(self.rows()), 3)

    def test_trial_records_grant_after_brief_contention(self):
        self.seed_launch_history(500, 180)
        directory = config.RUNS / "peer"
        directory.mkdir()
        history.time.time.return_value = at = NOW + 0.125

        def owner():
            history.time.time.return_value += 0.0625
            return dict(pid=10, process_identity=BIRTH)

        # 1) Brief real waiter.writing contention on a grant retries without recomputing or duplicating.
        sleeps = []
        with ExitStack() as lock_stack:
            lock_stack.enter_context(waiter.writing(history.path()))

            def release_writer(delay):
                sleeps.append(delay)
                history.time.time.return_value += 5
                if len(sleeps) == 2:
                    lock_stack.close()

            review = dict(run_id="peer", queued_at=at - 1, review_pr="acme/fixture#1", trial_repo=SMALL_REPO)
            with patch.object(record, "process_owner", side_effect=owner), \
                    patch.object(waiter, "writing", wraps=waiter.writing) as spy_writing, \
                    patch.object(memory_forecast, "project", wraps=memory_forecast.project) as spy_project, \
                    patch.object(launch_memory, "granted", wraps=launch_memory.granted) as spy_granted, \
                    patch.object(memory_comparison.time, "sleep", side_effect=release_writer):
                ok, peer = self.probe(None, self.unit_readings(650), extra=review)
        self.assertTrue(ok)
        self.assertEqual(sleeps, list(memory_comparison._WRITE_BACKOFF[:2]))
        self.assertEqual(spy_writing.call_args_list, [call(history.path(), wait=False)] * 3)
        spy_project.assert_called_once()
        grant, = self.rows()
        self.assertEqual((grant["run_id"], grant["at"], grant["queue_since"], grant["slot_started_at"],
                          grant["admitted"], grant["trial_admitted"], grant["trial_peak_mb"]),
                         ("peer", at, at - 1, at + 0.0625, 1, 1, 281.25))
        self.assertEqual(peer["slot_started_at"], at + 0.0625)
        spy_granted.assert_called_once()
        self.assertEqual(spy_granted.call_args.args[1:], (grant["rowid"], at - 1))
        self.assertEqual((spy_granted.call_args.args[0].run_id, spy_granted.call_args.args[0].admitted),
                         ("peer", True))

        # 2) Next 650 MiB poll survives a busy SQLite BEGIN IMMEDIATE, releasing the file lock while sleeping.
        del peer["trial_repo"]
        record.save_state(directory, peer)
        history.time.time.return_value = poll_at = at + 1
        sql_sleeps = []
        with closing(sqlite3.connect(history.path(), timeout=0)) as blocker:
            blocker.execute("BEGIN IMMEDIATE")

            def release_sqlite(delay):
                sql_sleeps.append(delay)
                with waiter.writing(history.path(), wait=False):
                    pass
                blocker.commit()

            with patch.object(memory_forecast, "project", wraps=memory_forecast.project) as spy_project, \
                    patch.object(launch_memory, "granted", wraps=launch_memory.granted) as spy_granted, \
                    patch.object(memory_comparison.time, "sleep", side_effect=release_sqlite):
                ok_next, held_state = self.probe(SMALL_REPO, self.unit_readings(650))
        self.assertFalse(ok_next)
        self.assertEqual(held_state["slot_wait_kind"], "unit memory")
        self.assertEqual(sql_sleeps, [memory_comparison._WRITE_BACKOFF[0]])
        spy_project.assert_called_once()
        spy_granted.assert_not_called()
        _, poll = self.rows()
        self.assertEqual((poll["at"], poll["admitted"], poll["trial_admitted"], poll["starting_mb"],
                          poll["starting_count"], poll["trial_peak_mb"], poll["trial_starting_mb"],
                          poll["trial_starting_count"]), (poll_at, 0, 1, 500, 1, 281.25, 281.25, 1))
        self.assertEqual(json.loads(poll["starters"]), [
            dict(run_id="peer", role=None, slot_started_at=peer["slot_started_at"], remaining_mb=500,
                 measured_mb=None, projection=dict(run_id="peer", boot="acme", pending=True,
                                                   grant_id=grant["rowid"], grant_at=at, queue_since=at - 1,
                                                   kind="startup", estimate_mb=281.25, fallback=False))])

        # 3) Persistent SQLite busy contention stops after bounded retries; permanent and post-BEGIN errors never retry.
        roomy = self.unit_readings(4096)
        with closing(sqlite3.connect(history.path(), timeout=0)) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            with patch.object(waiter, "writing", wraps=waiter.writing) as spy_writing, \
                    patch.object(memory_comparison.time, "sleep") as nap, \
                    patch.object(launch_memory, "granted") as spy_granted:
                self.assertTrue(self.probe(SMALL_REPO, roomy)[0])
            blocker.rollback()
        self.assertEqual(spy_writing.call_args_list,
                         [call(history.path(), wait=False)] * (len(memory_comparison._WRITE_BACKOFF) + 1))
        self.assertEqual([c.args[0] for c in nap.call_args_list], list(memory_comparison._WRITE_BACKOFF))
        spy_granted.assert_not_called()

        with patch.object(waiter, "writing", side_effect=PermissionError) as perm, \
                patch.object(memory_comparison.time, "sleep") as nap, \
                patch.object(launch_memory, "granted") as spy_granted:
            self.assertTrue(self.probe(SMALL_REPO, roomy)[0])
        perm.assert_called_once_with(history.path(), wait=False)
        nap.assert_not_called()
        spy_granted.assert_not_called()

        real_connect = sqlite3.connect
        readonly = sqlite3.OperationalError("attempt to write a readonly database")
        readonly.sqlite_errorcode = sqlite3.SQLITE_READONLY
        late_busy = sqlite3.OperationalError("database is locked")
        late_busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        for fail_on, err in (("BEGIN IMMEDIATE", readonly),
                             ("DELETE FROM memory_comparisons", late_busy),
                             ("DELETE FROM memory_comparisons", BlockingIOError("after insert"))):
            hits = []

            class Failing(sqlite3.Connection):
                def execute(self, sql, *args):
                    if fail_on in sql:
                        hits.append(fail_on)
                        raise err
                    return super().execute(sql, *args)

            with patch.object(sqlite3, "connect", lambda *a, **kw: real_connect(*a, factory=Failing, **kw)), \
                    patch.object(waiter, "writing", wraps=waiter.writing) as spy_writing, \
                    patch.object(memory_comparison.time, "sleep") as nap, \
                    patch.object(launch_memory, "granted") as spy_granted:
                self.assertTrue(self.probe(SMALL_REPO, roomy)[0])
            self.assertEqual(hits, [fail_on])
            spy_writing.assert_called_once_with(history.path(), wait=False)
            nap.assert_not_called()
            spy_granted.assert_not_called()
        self.assertEqual(len(self.rows()), 2)

    def test_trial_survives_checkout_writer_burst(self):
        self.seed_launch_history(500, 180)
        room = self.unit_readings(650)

        def probe(busy_for=.486, **extra):
            sleeps = []
            with ExitStack() as writer:
                writer.enter_context(waiter.writing(history.path()))

                def sleep(delay):
                    sleeps.append(delay)
                    history.time.time.return_value += delay
                    if sum(sleeps) >= busy_for:
                        writer.close()

                with patch.object(memory_comparison, "time", Clock(sleep)):
                    result = self.probe(SMALL_REPO, room, extra=extra)
            self.assertEqual(sleeps[:5], [.001, .002, .004, .008, .016])
            self.assertLessEqual(max(sleeps), .032)
            self.assertLessEqual(sum(sleeps), 2)
            self.assertGreaterEqual(sum(sleeps), min(busy_for, 2 - .032))
            return result

        with patch.object(launch_memory, "granted", wraps=launch_memory.granted) as granted:
            ok, peer = probe(run_id="peer", queued_at=NOW - 1, process_identity=BIRTH)
            self.assertTrue(ok)
            directory = config.RUNS / "peer"
            directory.mkdir()
            record.save_state(directory, peer)
            poll_at = history.time.time()
            self.assertFalse(probe()[0])
            self.assertFalse(probe(busy_for=3)[0])

        granted.assert_called_once()
        grant, poll = self.rows()
        self.assertEqual((grant["at"], grant["trial_peak_mb"], grant["admitted"], grant["trial_admitted"]),
                         (NOW, 281.25, 1, 1))
        self.assertEqual(poll["at"], poll_at)
        self.assertEqual((poll["starting_mb"], poll["trial_starting_mb"], poll["admitted"], poll["trial_admitted"]),
                         (500, 281.25, 0, 1))
        starter, = json.loads(poll["starters"])
        projection = starter["projection"]
        self.assertEqual((projection["pending"], projection["grant_id"], projection["grant_at"],
                          projection["estimate_mb"]), (True, grant["rowid"], NOW, 281.25))

    def test_trial_keeps_grant_price_until_launch(self):
        self.seed_launch_history(500, 180)
        directory = config.RUNS / "peer"
        directory.mkdir()

        def owner():
            history.time.time.return_value += .0625
            return dict(pid=10, process_identity=BIRTH)

        for i, (startup, price, room, live, trial) in enumerate((
                (180, 281.25, 650, False, True), (900, 900, 1500, True, False))):
            self._sql("UPDATE launch_memory SET peak_mb=? WHERE first=1", (startup,))
            history.time.time.return_value = at = NOW + i + .125
            review = dict(run_id="peer", queued_at=at - 1, review_pr="acme/fixture#1", trial_repo=SMALL_REPO)
            with patch.object(record, "process_owner", side_effect=owner):
                ok, peer = self.probe(None, self.unit_readings(room), extra=review)
            self.assertTrue(ok)
            slot = peer["slot_started_at"]
            del peer["trial_repo"]
            record.save_state(directory, peer)
            history.time.time.return_value += .12
            self.assertEqual(self.probe(SMALL_REPO, self.unit_readings(room))[0], live)
            grant, poll = self.rows()[-2:]
            self.assertEqual((grant["trial_peak_mb"], poll["trial_peak_mb"]), (price, price))
            self.assertEqual((poll["starting_mb"], poll["starting_count"], poll["admitted"]), (500, 1, live))
            self.assertEqual((poll["trial_starting_mb"], poll["trial_starting_count"], poll["trial_admitted"]),
                             (price, 1, trial))
            self.assertEqual(json.loads(poll["starters"]), [
                dict(run_id="peer", role=None, slot_started_at=slot, remaining_mb=500, measured_mb=None,
                     projection=dict(run_id="peer", boot="acme", pending=True, grant_id=grant["rowid"],
                                     grant_at=at, queue_since=at - 1, kind="startup", estimate_mb=price,
                                     fallback=False))])

        def fallback():
            history.time.time.return_value += .125
            self.assertTrue(self.probe(SMALL_REPO, self.unit_readings(1500))[0])
            row = self.rows()[-1]
            self.assertEqual((row["at"], row["starting_mb"]), (history.time.time(), 500))
            self.assertEqual((row["trial_starting_mb"], row["trial_starting_count"], row["trial_admitted"]),
                             (500, 1, 1))
            self.assertIsNone(json.loads(row["starters"])[0]["projection"])

        # A current stamp needs its own marker or sample, even with a matching grant.
        stamp = directory / worker.LAUNCHED
        stamp.touch()
        os.utime(stamp, (slot, slot))
        fallback()
        stat = Path.stat

        def unreadable(path, *args, **kw):
            if path == stamp:
                raise OSError("unreadable launch stamp")
            return stat(path, *args, **kw)

        with patch.object(Path, "stat", unreadable):
            fallback()
        stamp.unlink()
        grant_id = grant["rowid"]
        self._sql("INSERT INTO memory_comparisons SELECT * FROM memory_comparisons WHERE rowid=?", (grant_id,))
        self._sql("UPDATE memory_comparisons SET starters='{' WHERE rowid=?", (grant_id,))
        fallback()    # a damaged duplicate still conflicts
        self._sql("DELETE FROM memory_comparisons WHERE run_id='peer' AND rowid>?", (grant_id,))
        fallback()    # the damaged grant alone
        self._sql("UPDATE memory_comparisons SET starters='[]', trial_peak_mb=800 WHERE rowid=?", (grant_id,))
        fallback()
        self._sql("UPDATE memory_comparisons SET trial_peak_mb=900, slot_boot='other' WHERE rowid=?", (grant_id,))
        fallback()
        self._sql("DELETE FROM memory_comparisons WHERE rowid=?", (grant_id,))
        fallback()    # only a previous slot of this run remains

    def test_trial_matches_a_grant_after_priority_work_goes_first(self):
        self.seed_launch_history()
        self.enterContext(patch.object(gate, "SLOT_POLL", 30))
        clock = self.enterContext(patch.object(gate.time, "time", return_value=NOW))
        tight, roomy = self.unit_readings(400), self.unit_readings(4096)
        caller = dict(pid=10, process_identity=BIRTH, started_at=NOW - 10)
        for episode in (dict(queued_at=NOW - 10), {}, dict(queued_at=str(NOW))):
            self.assertFalse(self.probe(SMALL_REPO, tight, extra=caller | episode)[0])

        ok, waiting = self.probe(SMALL_REPO, tight, extra=dict(caller, queued_at=NOW))
        self.assertFalse(ok)
        self.assertEqual(waiting["slot_wait_kind"], "unit memory")
        (config.RUNS / "caller").mkdir()
        record.save_state(config.RUNS / "caller", waiting)
        self.assertEqual(gate.slot_queue()[2:4], (["caller"], NOW))

        clock.return_value = NOW + 1
        priority = dict(run_id="urgent", first=True, queued_at=NOW + 1, process_identity=BIRTH)
        self.assertTrue(self.probe(SMALL_REPO, roomy, extra=priority)[0])
        self.assertEqual(gate.slot_queue()[2:4], (["caller"], NOW + 1))
        clock.return_value = NOW + 2
        with gate.admission():
            self.assertTrue(gate.claim_slot(waiting, roomy))

        clock.return_value = NOW + 4
        self._sql("INSERT INTO runs (run_id, started_at, final_state, finished_at) VALUES ('caller', ?, 'pass', ?)",
                  (caller["started_at"], NOW + 4))
        self.add_launch("caller", "executor", 1, (NOW + 3) * 10**9, waiting["slot_started_at"], 450)
        previous, missing, invalid, held, urgent, grant = memory_comparison.evaluate(NOW)
        self.assertEqual((held["admitted"], held["trial_admitted"], urgent["run_id"]), (0, 1, "urgent"))
        self.assertEqual((held["startup"]["delayed"], held["startup"]["grant_at"],
                          held["startup"]["observed_mb"]), (True, NOW + 2, 450))
        self.assertFalse(grant["startup"]["delayed"])
        self.assertEqual((missing["queue_since"], invalid["queue_since"]), (None, None))
        for poll in (previous, missing, invalid):
            self.assertIsNone(poll["startup"])

    def local_unit(self, name):
        unit = self.root / f"runs.slice/agentkit-run-{name}.scope"
        unit.mkdir(parents=True)
        self.addCleanup(launch_memory.clear_launch)
        self.enterContext(patch.dict(os.environ, AK_CGROUP_ROOT=str(self.root)))
        self.enterContext(patch.object(orch, "run_slice_cgroup", return_value=unit.parent))
        self.enterContext(patch.object(host, "process_cgroup", return_value=f"/runs.slice/{unit.name}"))
        return unit.stem, self.enterContext(patch.object(host, "held_mb"))

    def starting_peer(self, peak=500):
        self.seed_launch_history(500, 180, 20)
        held, launch, poll = self.peer_launches(SMALL_REPO)
        launch("executor", 80, NOW - 40)
        held.return_value = peak
        self.assertEqual(history.sample_rss("peer"), peak)
        return held, launch, poll

    def peer_launches(self, repo):
        scope, held = self.local_unit("peer")
        peer = dict(self.add_holder("peer", repo), pid=os.getpid(), scope=scope, scratch=repo is None)
        history.start_run("peer", started_at=peer["slot_started_at"])
        directory = config.RUNS / "peer"
        touch = Path.touch

        def launch(role, baseline, at, *, step_at=None):
            def stamp(path):
                touch(path)
                ns = at * 10**9 + 1
                os.utime(path, ns=(ns, ns))

            record.save_state(directory, dict(peer, step=role, step_at=at if step_at is None else step_at))
            held.return_value = baseline
            with patch.object(Path, "touch", stamp):
                launch_memory.launch(directory, role)
            return launch_memory.snapshot()

        def poll(room=400):
            with patch.object(launch_memory, "_current", None):
                ok, _ = self.probe(SMALL_REPO, self.unit_readings(room), extra=dict(process_identity=BIRTH))
            self.assertFalse(ok)

        return held, launch, poll

    def test_trial_keeps_the_sample_when_the_peer_advances(self):
        held, launch, poll = self.starting_peer(200)
        first = launch_memory.snapshot()
        saved = []
        with patch.object(gate, "observe_admission", saved.append):
            poll()

        read = launch_marker.read

        def before_scan(owner, stamp):
            launch("reviewer", 110, NOW - 10)
            return read(owner, stamp)

        # A distinct stamp can arrive either during the lookup or before observation.
        with patch.object(launch_marker, "read", before_scan):
            poll()
        with patch.object(launch_memory, "_current", None):
            memory_comparison.observe(saved[0])

        reviewer = launch("reviewer", 110, NOW - 6)
        held.return_value = 500
        self.assertEqual(history.sample_rss("peer"), 500)

        def advance(owner, stamp):
            found = read(owner, stamp)
            launch("reviewer", 150, NOW - 1)
            return found

        def lose_scope(owner, stamp):
            found = advance(owner, stamp)
            scope.return_value = None
            return found

        with patch.object(launch_marker, "read", lose_scope), \
                patch.object(host, "process_cgroup", wraps=host.process_cgroup) as scope:
            poll()

        # A retry reusing the reviewer's stamp disagrees with that sample even if
        # another launch replaces its marker before the observer finishes reading.
        for peaks in ({"peer": 500}, {}):
            retry = launch("reviewer", 120, NOW - 6)
            self.assertEqual(retry.stamp, reviewer.stamp)
            with patch.object(launch_marker, "read", advance), \
                    patch.object(history, "peaks_so_far", return_value=peaks):
                poll()
        history.time.time.return_value += 1
        history.finish_run("peer", final_state="pass")
        during, before, review, *retries = memory_comparison.evaluate(NOW)
        self.assertEqual([(r["trial_starting_mb"], r["trial_admitted"], r["starters"][0].get("observed_ns"))
                          for r in (during, before, review)],
                         [(81.25, 1, first.observed_ns)] * 2 + [(171.875, 0, reviewer.observed_ns)])
        self.assertEqual([(r["trial_starting_mb"], r["trial_admitted"], r["starters"][0]["kind"])
                          for r in retries], [(0, 1, "fallback"), (500, 0, "fallback")])

    def test_trial_rejects_conflicting_launch_evidence(self):
        held, launch, poll = self.starting_peer()
        reviewer = launch("reviewer", 110, NOW - 6, step_at=NOW - 10)
        slot = reviewer.identity.slot_started_at
        for role, at in (("reviewer", slot + 1), ("executor", slot)):
            self.add_launch("peer", role, 0, reviewer.stamp[1], at, 960, reviewer.observed_ns)
            poll()
            self._sql("DELETE FROM launch_memory WHERE run_id='peer' AND observed_ns=?", (reviewer.observed_ns,))

        held.return_value = 273
        self.assertEqual(history.sample_rss("peer"), 273)
        # A retry can reuse the stamp even across a step or role change.
        saved = []
        with patch.object(gate, "observe_admission", saved.append), \
                patch.object(history, "peaks_so_far", return_value={}):
            poll()
        for role, step_at in (("reviewer", NOW - 10), ("reviewer", NOW - 6), ("executor", NOW - 6)):
            retry = launch(role, 120, NOW - 6, step_at=step_at)
            self.assertEqual(retry.stamp, reviewer.stamp)
            with patch.object(launch_memory, "_current", None):
                memory_comparison.observe(saved[0])

        # The stamp is one nanosecond past the poll, already visible at the history read.
        launch("reviewer", 110, NOW)
        recent = history.recent_peak_rss_mb

        def later(prices):
            history.time.time.return_value += .1
            return recent(prices)

        with patch.object(history, "recent_peak_rss_mb", later):
            poll()
        history.finish_run("peer", final_state="pass")
        cases = (("wrong slot", 0), ("wrong role", 0), ("same-time retry", 500),
                 ("fresh step", 500), ("changed role", 500), ("late launch", 0))
        for row, (case, live) in zip(memory_comparison.evaluate(NOW), cases, strict=True):
            with self.subTest(case=case):
                self.assertEqual((row["trial_starting_mb"], row["trial_admitted"]), (live, live == 0))
                self.assertEqual(row["starters"], [dict(run_id="peer", role="reviewer", kind="fallback",
                                                        remaining_mb=live)])

    def test_trial_reserves_growth_before_the_first_sample(self):
        held, launch, poll = self.starting_peer()
        previous = launch("reviewer", 110, NOW - 6)
        saved = []
        with patch.object(gate, "observe_admission", saved.append):
            poll()
        # A retry can replace the marker after unlock without changing even the stamp's low bits.
        reviewer = launch("reviewer", 110, NOW - 6)
        self.assertEqual(previous.stamp, reviewer.stamp)
        self.assertNotEqual(previous.observed_ns, reviewer.observed_ns)
        old, = saved
        with patch.object(launch_memory, "_current", None):
            memory_comparison.observe(old)
        stale, = self.rows()
        self.assertEqual((stale["trial_starting_mb"], stale["trial_admitted"]), (0, 1))
        self.assertIsNone(json.loads(stale["starters"])[0]["projection"])

        poll()
        with patch.object(history, "peaks_so_far", return_value={}):
            poll()
        self.assertEqual(memory_comparison.evaluate(NOW)[-1]["starters"], [None])
        with closing(history._connect(readonly=True)) as db:
            self.assertEqual(db.execute("SELECT role, peak_mb FROM launch_memory WHERE run_id='peer'").fetchall(),
                             [("executor", 500)])
        history.time.time.return_value += 30
        held.return_value = 273
        self.assertEqual(history.sample_rss("peer"), 273)
        # Even a unique sampler row cannot identify a launch that postdates the poll.
        with patch.object(launch_memory, "_current", None):
            _, _, details = memory_forecast.project(old.prices, old.state, old.peak, old.starters)
        self.assertEqual(details["starters"], [None])
        poll()
        key = dict(run_id="peer", boot="acme", launched_ns=reviewer.stamp[1], observed_ns=reviewer.observed_ns)
        for row, measured, live, poll_peak in zip(
                self.rows()[1:], (500, None, 500), (0, 500, 0), (None, None, 273), strict=True):
            self.assertEqual((row["admitted"], row["starting_mb"], row["trial_admitted"],
                              row["trial_peak_mb"], row["trial_starting_mb"], row["trial_starting_count"]),
                             (0, live, 0, 281.25, 171.875, 1))
            projection = dict(key, growth_mb=171.875)
            item, = json.loads(row["starters"])
            self.assertIs(type(item.get("cutoff_ns")), int)
            self.assertGreaterEqual(item["cutoff_ns"], reviewer.observed_ns)
            if poll_peak is not None:
                projection["peak_at_poll_mb"] = poll_peak
            self.assertEqual(item, dict(
                run_id="peer", role="reviewer", slot_started_at=reviewer.identity.slot_started_at,
                measured_mb=measured, remaining_mb=live, cutoff_ns=item["cutoff_ns"], projection=projection))
        self.assertEqual([r["starters"] for r in memory_comparison.evaluate(NOW)[1:]], [[None]] * 3)
        history.time.time.return_value += 1
        history.finish_run("peer", final_state="pass")
        score = dict(key, role="reviewer", kind="growth", estimate_mb=171.875, observed_mb=163, shortfall_mb=0)
        self.assertEqual([r["starters"] for r in memory_comparison.evaluate(NOW)[1:]],
                         [[score], [score], [score]])
        # An older peak-only record without cutoff_ns keeps its existing since_poll comparison.
        self.strip_cutoffs(self.rows()[-1])
        measured_score = dict(score, after_poll=dict(
            basis="since_poll", peak_at_poll_mb=273, estimate_mb=171.875, observed_mb=0, shortfall_mb=0))
        self.assertEqual([r["starters"] for r in memory_comparison.evaluate(NOW)[1:]],
                         [[score], [score], [measured_score]])
        self._sql("UPDATE launch_memory SET slot_started_at=slot_started_at+1 WHERE run_id='peer'")
        self.assertEqual([r["starters"] for r in memory_comparison.evaluate(NOW)[1:]], [[None]] * 3)

    def test_scratch_fallback_before_and_after_the_first_sample(self):
        self.add_history(500, SMALL_REPO)
        held, launch, poll = self.peer_launches(None)
        first = launch("executor", 80, NOW - 6)
        poll(650)
        saved = []
        with patch.object(gate, "observe_admission", saved.append):
            poll(650)

        # The sampler creates launch_memory just as the observer reads its absence.
        samples = []

        class Reader(sqlite3.Connection):
            def execute(self, sql, *args):
                try:
                    return super().execute(sql, *args)
                finally:
                    if "launch_memory" in sql and not samples:
                        samples.append(history.sample_rss("peer"))

        connect = sqlite3.connect

        def interleave(path, *args, **kw):
            if "mode=ro" in str(path):
                kw["factory"] = Reader
            return connect(path, *args, **kw)

        held.return_value = 180
        with patch.object(sqlite3, "connect", interleave):
            memory_comparison.observe(saved[0])
        self.assertEqual(samples, [180])
        poll(650)
        history.time.time.return_value += 1
        held.return_value = 700
        self.assertEqual(history.sample_rss("peer"), 700)
        history.finish_run("peer", final_state="pass")

        (t1, _), (t2, _) = self.launch_readings("peer", first.observed_ns)
        before, during, after = memory_comparison.evaluate(NOW)
        score = dict(run_id="peer", boot="acme", role="executor", launched_ns=first.stamp[1],
                     observed_ns=first.observed_ns, kind="fallback", first=True, peak_mb=700, growth_mb=620)
        self.assertEqual(before["starters"], [dict(score, basis="launch_growth", peak_at_poll_mb=None,
                                                   estimate_mb=500, observed_mb=620, shortfall_mb=120)])
        self.assertEqual(during["starters"], before["starters"])
        self.assertEqual(after["starters"], [dict(
            score, **self.since_sample(180, 180, t1, 700, t2, 320, 520, 200))])
        self.strip_cutoffs(self.rows()[-1])
        self.assertEqual(memory_comparison.evaluate(NOW)[-1]["starters"], [dict(
            score, basis="since_poll", peak_at_poll_mb=180, estimate_mb=320, observed_mb=520, shortfall_mb=200)])

    def test_fallback_holder_reports_subsequent_growth(self):
        held, launch, poll = self.starting_peer(500)
        first = launch_memory.snapshot()
        self._sql("DELETE FROM launch_memory WHERE run_id='hist-01'")
        poll()
        # Restore the fourth startup sample for the caller, leaving just three prior increases.
        self.add_launch("hist-01", "executor", 1, (NOW - 200) * 10**9, NOW - 300, 180)
        reviewer = launch("reviewer", 110, NOW - 6)
        poll()    # marker only, even though the executor already reached 500
        held.return_value = 180
        self.assertEqual(history.sample_rss("peer"), 180)
        stamp = reviewer.stamp[1]
        self.add_starting_worker("other", "reviewer", False, 180, stamp, 7)
        saved = []
        with patch.object(gate, "observe_admission", saved.append):
            poll(650)

        # Both reviewers advance between the gate's batch read and observation after unlock.
        held.return_value = 700
        self.assertEqual(history.sample_rss("peer"), 700)
        self._sql("UPDATE launch_memory SET peak_mb=700 WHERE run_id='other'")
        decision, = saved
        with patch.object(launch_memory, "_current", None):
            memory_comparison.observe(decision)
        before, missing, sampled = self.rows()
        self.assertEqual((sampled["admitted"], sampled["trial_admitted"], sampled["trial_peak_mb"]), (0, 1, 281.25))
        for row, live, count in ((before, 0, 0), (missing, 0, 0), (sampled, 320, 1)):
            self.assertEqual((row["starting_mb"], row["starting_count"], row["trial_starting_mb"],
                              row["trial_starting_count"]), (live, count, live, count))
        other, peer = json.loads(sampled["starters"])
        self.assertEqual((other["measured_mb"], peer["measured_mb"]), (180, 500))
        # The global price alone suffices. A different sample at the same stamp cannot stand in.
        decision.prices.runs.clear()
        holder, second = decision.starters
        conflict = second._replace(launch_peak=holder.launch_peak)
        with patch.object(launch_memory, "_current", None):
            _, starting, details = memory_forecast.project(
                decision.prices, decision.state, decision.peak, [holder, conflict], at=decision.at)
        self.assertEqual((starting, details["starters"]), ((320, 1), [other["projection"], None]))
        self.assertEqual([row["starters"] for row in memory_comparison.evaluate(NOW)],
                         [[None], [None], [None, None]])

        history.time.time.return_value += 1
        other_after = other["cutoff_ns"] + 1
        self._sql("INSERT INTO launch_samples VALUES ('other', 'acme', ?, 7, 7, 180), "
                  "('other', 'acme', ?, 7, ?, 700)", (stamp, stamp, other_after))
        history.finish_run("peer", final_state="pass")
        history.finish_run("other", final_state="pass", started_at=NOW - 60, peak_rss_mb=700)
        (p1, _), (p2, _) = self.launch_readings("peer", reviewer.observed_ns)
        before, missing, sampled = memory_comparison.evaluate(NOW)
        self.assertEqual(before["starters"], [None])
        base = dict(run_id="peer", boot="acme", role="reviewer", launched_ns=stamp, observed_ns=reviewer.observed_ns,
                    kind="fallback", first=False, peak_mb=700, growth_mb=590, estimate_mb=0)
        score = dict(base, basis="since_sample", peak_at_poll_mb=180, sample_at_poll_mb=180, sample_at_poll_ns=p1,
                     later_peak_mb=700, later_peak_ns=p2, observed_mb=520, shortfall_mb=520)
        self.assertEqual(sampled["starters"], [
            dict(score, run_id="other", observed_ns=7, sample_at_poll_ns=7, later_peak_ns=other_after,
                 growth_mb=600, estimate_mb=320, shortfall_mb=200), score])
        self.assertEqual(missing["starters"], [
            dict(base, basis="launch_growth", peak_at_poll_mb=None, observed_mb=590, shortfall_mb=590)])

        projection = peer["projection"]
        wrong_kind = dict(projection, startup_mb=None)
        del wrong_kind["growth_mb"]
        bad = [dict(peer, slot_started_at=NOW - 59), dict(peer, remaining_mb=-1),
               dict(peer, projection=wrong_kind),
               dict(peer, projection=dict(projection, observed_ns=7)),
               dict(peer, projection=dict(projection, peak_at_poll_mb=701))]
        self._sql("UPDATE memory_comparisons SET starters=? WHERE starting_count=1", (json.dumps(bad + [peer]),))
        self.assertEqual(memory_comparison.evaluate(NOW)[-1]["starters"], [None] * len(bad) + [score])
        self.strip_cutoffs(*self.rows())
        before_old, missing_old, sampled_old = memory_comparison.evaluate(NOW)
        self.assertEqual((before_old["starters"], sampled_old["starters"], missing_old["starters"]), (
            [dict(run_id="peer", boot="acme", role="executor", launched_ns=first.stamp[1], observed_ns=first.observed_ns, kind="fallback", first=True, basis="since_poll", peak_at_poll_mb=500, peak_mb=500, growth_mb=420, estimate_mb=0, observed_mb=0, shortfall_mb=0)],
            [None] * len(bad) + [dict(base, basis="since_poll", peak_at_poll_mb=180, observed_mb=520, shortfall_mb=520)],
            [dict(base, basis="launch_growth", peak_at_poll_mb=None, observed_mb=590, shortfall_mb=590)]))

    def test_resumed_first_worker_only_credits_its_own_peak(self):
        held, _, poll = self.starting_peer(500)
        directory = config.RUNS / "peer"
        new_unit = self.root / "runs.slice/agentkit-run-peer-2.scope"
        new_unit.mkdir()
        self.enterContext(patch.object(host, "process_cgroup", return_value=f"/runs.slice/{new_unit.name}"))
        resumed = dict(record.read_state(directory), scope=new_unit.stem, slot_started_at=NOW - 30)
        touch = Path.touch

        def start(role, baseline, at):
            def stamp(path):
                touch(path)
                os.utime(path, ns=(at * 10**9 + 1, at * 10**9 + 1))

            record.save_state(directory, dict(resumed, step=role, step_at=at))
            held.return_value = baseline
            with patch.object(Path, "touch", stamp):
                launch_memory.launch(directory, role)
            return launch_memory.snapshot()

        def capture_poll():
            saved = []
            with patch.object(gate, "observe_admission", saved.append):
                poll()
            return saved[0]

        first = start("executor", 80, NOW - 10)
        self.assertTrue(first.first)
        key = dict(run_id="peer", boot="acme", launched_ns=first.stamp[1], observed_ns=first.observed_ns)

        # 1) Before sampling: no proven credit; a post-poll sample cannot reduce this reservation.
        with patch.object(launch_marker, "read", side_effect=AssertionError("no marker read under lock")), \
                patch.object(history, "_writing", side_effect=AssertionError("must not lock")), \
                patch.object(history.waiter, "writing", side_effect=AssertionError("must not lock")):
            before_sample = capture_poll()
        self.assertIsNone(before_sample.starters[0].launch_peak)
        self.assertEqual((before_sample.admitted, before_sample.starting), (False, (0, 0)))
        held.return_value = 110
        self.assertEqual(history.sample_rss("peer"), 110)
        with patch.object(launch_memory, "_current", None):
            memory_comparison.observe(before_sample)

        # 2) After 110 MiB sample: one readonly SQL statement reads runs + launch_memory; post-poll 270 cannot credit.
        real_connect, reads = history._connect, []

        def trace_connect(*args, **kw):
            db = real_connect(*args, **kw)
            db.set_trace_callback(reads.append)
            return db

        with patch.object(history, "peaks_so_far", wraps=history.peaks_so_far) as spy_peaks, \
                patch.object(history, "_connect", side_effect=trace_connect) as spy_connect, \
                patch.object(launch_marker, "read", side_effect=AssertionError("no marker read under lock")), \
                patch.object(history, "_writing", side_effect=AssertionError("must not lock")):
            after_sample = capture_poll()
        spy_peaks.assert_called_once()
        self.assertEqual((spy_connect.call_count, len(reads)), (2, 2))
        expected_peak = launch_memory.LaunchPeak(
            "peer", "acme", NOW - 30, first.stamp[1], first.observed_ns, "executor", 1, 110)
        self.assertEqual(after_sample.starters[0].launch_peak, expected_peak)
        held.return_value = 270
        self.assertEqual(history.sample_rss("peer"), 270)
        with patch.object(launch_memory, "_current", None):
            memory_comparison.observe(after_sample)

        for row, decision, expected_starting, poll_peak in zip(
                self.rows(), (before_sample, after_sample), (281.25, 171.25), (None, 110), strict=True):
            self.assertEqual((row["admitted"], row["starting_mb"], row["starting_count"], row["trial_admitted"],
                              row["trial_peak_mb"], row["trial_starting_mb"], row["trial_starting_count"]),
                             (0, 0, 0, 0, 281.25, expected_starting, 1))
            projection = dict(key, startup_mb=281.25)
            if poll_peak is not None:
                projection["peak_at_poll_mb"] = poll_peak
            self.assertEqual(json.loads(row["starters"]), [
                dict(run_id="peer", role="executor", slot_started_at=NOW - 30,
                     measured_mb=500, remaining_mb=0, cutoff_ns=decision.starters[0].cutoff_ns,
                     projection=projection)])

        # 3) Exact 7-field snapshot match; direct 6-arg call preserves explicit measured input.
        starter = after_sample.starters[0]
        for field, bad in (("run_id", "other"), ("boot", "other"), ("slot_started_at", NOW - 31),
                           ("launched_ns", first.stamp[1] + 1), ("observed_ns", first.observed_ns + 1),
                           ("role", "reviewer"), ("first", 0)):
            mismatched = starter._replace(launch_peak=expected_peak._replace(**{field: bad}))
            with self.subTest(mismatch=field), patch.object(launch_memory, "_current", None):
                _, starting, details = memory_forecast.project(
                    after_sample.prices, after_sample.state, after_sample.peak, [mismatched], at=after_sample.at)
                self.assertEqual((starting, details["starters"]), ((281.25, 1), [dict(key, startup_mb=281.25)]))
        explicit = gate.StartingHolder(starter.state, starter.launched_ns, 80, 420, starter.inode, starter.cutoff_ns)
        with patch.object(launch_memory, "_current", None):
            self.assertEqual(memory_forecast.project(
                after_sample.prices, after_sample.state, after_sample.peak, [explicit], at=after_sample.at)[1],
                (201.25, 1))
            memory_comparison.observe(after_sample._replace(starters=[explicit]))
        saved_explicit, = json.loads(self.rows()[-1]["starters"])
        self.assertEqual((saved_explicit["cutoff_ns"], saved_explicit["credit_mb"]), (starter.cutoff_ns, 80))

        # 4) Damaged numeric TEXT isolates per launch; a malformed second row makes its launch ambiguous.
        self.add_starting_worker("damaged", "executor", 1, 500, first.stamp[1] + 1, 8)
        self._sql("UPDATE launch_memory SET baseline_mb=CAST(x'ff' AS TEXT) WHERE run_id='damaged'")
        self._sql("UPDATE launch_memory SET peak_mb=110 WHERE run_id='peer' AND observed_ns=?", (first.observed_ns,))
        by_id = {h.state["run_id"]: h.launch_peak for h in capture_poll().starters}
        self.assertEqual((by_id["peer"], by_id["damaged"]), (expected_peak, None))
        self._sql("INSERT INTO launch_memory VALUES ('peer','acme',?,?,?,'executor',1,CAST(x'ff' AS TEXT),120)",
                  (NOW - 30, first.stamp[1], first.observed_ns + 1))
        self.assertIsNone({h.state["run_id"]: h.launch_peak for h in capture_poll().starters}["peer"])
        self._sql("DELETE FROM launch_memory WHERE run_id='peer' AND observed_ns=?", (first.observed_ns + 1,))
        self.drop_holders("damaged")

        # 5) Later worker keeps full growth (171.875); both kinds capture peaks even if price is unknown.
        unpriced_stamp = (NOW - 8) * 10**9 + 1
        self.add_starting_worker("unpriced", "executor", 1, 95, unpriced_stamp, 7)
        self._sql("UPDATE runs SET peak_rss_mb=400 WHERE run_id='unpriced'")
        unpriced = dict(record.read_state(config.RUNS / "unpriced"), repo=OTHER_REPO)
        record.save_state(config.RUNS / "unpriced", unpriced)
        reviewer = start("reviewer", 120, NOW - 5)
        self.assertFalse(reviewer.first)
        held.return_value = 150
        self.assertEqual(history.sample_rss("peer"), 150)
        later = capture_poll()
        by_id = {h.state["run_id"]: h.launch_peak for h in later.starters}
        self.assertEqual(by_id["peer"], launch_memory.LaunchPeak(
            "peer", "acme", NOW - 30, reviewer.stamp[1], reviewer.observed_ns, "reviewer", 0, 150))
        self.assertEqual(by_id["unpriced"], launch_memory.LaunchPeak(
            "unpriced", "acme", unpriced["slot_started_at"], unpriced_stamp, 7, "executor", 1, 95))
        with patch.object(launch_memory, "_current", None):
            self.assertEqual(memory_forecast.project(
                later.prices, later.state, later.peak,
                [h for h in later.starters if h.state["run_id"] == "peer"], at=later.at)[1], (171.875, 1))

        # 6) Older DB without launch_memory or bad optional evidence never loses ordinary run highs.
        self.assertEqual(history.peaks_so_far(["peer"], "bad"), {"peer": 500})
        self.assertEqual(history.peaks_so_far(["peer"], launch_memory.PeakQuery((("bad",),))), {"peer": 500})
        self._sql("DROP TABLE launch_memory")
        query = launch_memory.peak_query([(0, starter.state, starter.launched_ns)], starter.cutoff_ns)
        self.assertEqual(history.peaks_so_far(["peer"], query), {"peer": 500})
        self.assertEqual(query, {})

    def test_learned_reservation_scored_at_each_poll(self):
        self.seed_launch_history(500, 180, 20)
        held, launch, poll = self.peer_launches(SMALL_REPO)

        def capture(room=400):
            saved = []
            with patch.object(gate, "observe_admission", saved.append):
                poll(room)
            return saved[0]

        def sample(mb):
            held.return_value = mb
            self.assertEqual(history.sample_rss("peer"), mb)

        def observe_after(decision):
            with patch.object(launch_memory, "_current", None):
                memory_comparison.observe(decision)

        # First worker: unsampled, below startup forecast, then past startup forecast (reservation clamps to 0).
        first = launch("executor", 80, NOW - 40)
        first_unsampled = capture()
        sample(110)
        observe_after(first_unsampled)
        first_low = capture()
        sample(300)
        observe_after(first_low)
        poll()
        sample(500)

        # Later reviewer after a 500 MiB executor: unsampled, then 180, 410 and 430 MiB.
        reviewer = launch("reviewer", 135, NOW - 6)
        poll()
        sample(180)
        review_first = capture()
        sample(410)
        observe_after(review_first)
        poll()
        sample(430)
        poll()

        history.time.time.return_value += 1
        history.finish_run("peer", final_state="pass")

        rows = self.rows()
        self.assertEqual([(r["admitted"], r["trial_admitted"], r["starting_mb"], r["trial_starting_mb"])
                          for r in rows], [
            (0, 0, 500, 281.25), (0, 0, 390, 171.25), (0, 1, 200, 0),
            (0, 0, 0, 171.875), (0, 0, 0, 171.875), (0, 0, 0, 171.875), (0, 0, 0, 171.875)])
        self.assertEqual([json.loads(r["starters"])[0]["projection"].get("peak_at_poll_mb") for r in rows],
                         [None, 110, 300, None, 180, 410, 430])

        first_score = dict(run_id="peer", boot="acme", role="executor", launched_ns=first.stamp[1],
                           observed_ns=first.observed_ns, kind="startup",
                           estimate_mb=281.25, observed_mb=500, shortfall_mb=218.75)
        review_score = dict(run_id="peer", boot="acme", role="reviewer", launched_ns=reviewer.stamp[1],
                            observed_ns=reviewer.observed_ns, kind="growth",
                            estimate_mb=171.875, observed_mb=295, shortfall_mb=123.125)

        (f1, _), (f2, _), (f3, _) = self.launch_readings("peer", first.observed_ns)
        (r1, _), (r2, _), (r3, _) = self.launch_readings("peer", reviewer.observed_ns)
        after = self.since_sample
        evaluated = memory_comparison.evaluate(NOW)
        self.assertEqual([row["starters"] for row in evaluated], [
            [first_score],
            [dict(first_score, after_poll=after(110, 110, f1, 500, f3, 171.25, 390, 218.75))],
            [dict(first_score, after_poll=after(300, 300, f2, 500, f3, 0, 200, 200))],
            [review_score],
            [dict(review_score, after_poll=after(180, 180, r1, 430, r3, 171.875, 250, 78.125))],
            [dict(review_score, after_poll=after(410, 410, r2, 430, r3, 171.875, 20, 0))],
            [review_score],
        ])

        # Old records and missing measurements keep their full-launch or peak-only score;
        # inconsistent poll peaks, cutoffs or missing slot stamps cannot earn a per-poll score.
        item = json.loads(rows[4]["starters"])[0]
        projection = item["projection"]
        old = {k: v for k, v in item.items() if k not in ("slot_started_at", "cutoff_ns")}
        old["projection"] = {k: v for k, v in projection.items() if k != "peak_at_poll_mb"}
        peak_only = {k: v for k, v in item.items() if k != "cutoff_ns"}
        missing = dict(peak_only, projection=dict(projection, peak_at_poll_mb=None))
        no_slot = {k: v for k, v in item.items() if k != "slot_started_at"}
        first_item = json.loads(rows[1]["starters"])[0]
        first_over = dict(first_item, projection=dict(first_item["projection"], peak_at_poll_mb=501))
        bad = [first_over, dict(item, projection=dict(projection, peak_at_poll_mb=431)),
               dict(item, projection=dict(projection, peak_at_poll_mb=0)),
               dict(item, projection=dict(projection, peak_at_poll_mb=-1)),
               dict(item, projection=dict(projection, peak_at_poll_mb=True)),
               dict(item, projection=dict(projection, peak_at_poll_mb="180")),
               dict(item, cutoff_ns="bad"), dict(item, cutoff_ns=True),
               dict(item, cutoff_ns=reviewer.observed_ns - 1), dict(item, credit_mb=10),
               no_slot, dict(item, slot_started_at=item["slot_started_at"] + 1)]
        self._sql("UPDATE memory_comparisons SET starters=? WHERE rowid=5",
                  (json.dumps([old, missing, peak_only, *bad, item]),))
        def legacy_after(p, e, o, s):
            return dict(basis="since_poll", peak_at_poll_mb=p, estimate_mb=e, observed_mb=o, shortfall_mb=s)
        self.assertEqual(memory_comparison.evaluate(NOW)[4]["starters"], [
            review_score, review_score, dict(review_score, after_poll=legacy_after(180, 171.875, 250, 78.125)),
            *([None] * len(bad)), dict(review_score, after_poll=after(180, 180, r1, 430, r3, 171.875, 250, 78.125))])
        self.strip_cutoffs(rows[1], rows[2], rows[5], rows[6])
        legacy_eval = memory_comparison.evaluate(NOW)
        self.assertEqual([legacy_eval[i]["starters"] for i in (1, 2, 5, 6)], [
            [dict(first_score, after_poll=legacy_after(110, 171.25, 390, 218.75))],
            [dict(first_score, after_poll=legacy_after(300, 0, 200, 200))],
            [dict(review_score, after_poll=legacy_after(410, 171.875, 20, 0))],
            [dict(review_score, after_poll=legacy_after(430, 171.875, 0, 0))]])

    def test_after_poll_counts_memory_used_again(self):
        self.seed_launch_history(500, 180, 20)
        held, launch, poll = self.peer_launches(SMALL_REPO)
        def sample(mb, *, also_poll=False):
            held.return_value = mb
            self.assertEqual(history.sample_rss("peer"), mb)
            if also_poll:
                poll(465)

        def tied(*mbs):
            with patch.object(time, "monotonic_ns", return_value=time.monotonic_ns()):
                for mb in mbs:
                    sample(mb)
        # First worker: delayed-write sample before cutoff, sample between cutoff and peaks_so_far,
        # dip past startup estimate (0 reserved), later peak < previous high, and no later sample.
        first = launch("executor", 80, NOW - 40)
        pending = []
        with patch.object(history, "_write", lambda *a, **kw: pending.append((a, kw))):
            sample(120)
        poll(465)
        with patch.object(memory_forecast, "forecast", return_value=(None, None)):
            poll(465)
        for a, kw in pending:
            history._write(*a, **kw)
        read_peaks = history.peaks_so_far
        def mid_sample(*a, **kw):
            with patch.object(launch_memory, "_current", first):
                sample(300)
            return read_peaks(*a, **kw)
        with patch.object(history, "peaks_so_far", mid_sample):
            poll(465)
        for mb in (120, 250, 200):
            sample(mb, also_poll=True)
        # Reproduced reviewer dip: 443, 120 (via 6-arg replay), 121, 445 MiB; middle decisions reserve 171.875.
        reviewer = launch("reviewer", 135, NOW - 6)
        sample(443, also_poll=True)
        sample(120)
        saved_dip = []
        with patch.object(gate, "observe_admission", saved_dip.append):
            poll(465)
        with patch.object(launch_memory, "_current", None):
            memory_comparison.observe(saved_dip[0]._replace(starters=[gate.StartingHolder(*saved_dip[0].starters[0][:6])]))
        sample(121, also_poll=True)
        with patch.object(memory_forecast, "forecast", return_value=(281.25, 0)):
            poll(465)
        sample(445, also_poll=True)
        tied(200, 210)    # later conflict cannot beat proven 445 launch peak
        retry = launch("reviewer", 135, NOW - 6)
        self.assertEqual(retry.stamp, reviewer.stamp)
        sample(490)    # same-stamp retry stays isolated
        # Fallback reviewer (dip, later peak < high, no later sample) + conflict at one instant.
        self._sql("DELETE FROM launch_memory WHERE first=0 AND run_id='hist-01'")
        fallback = launch("reviewer", 100, NOW - 4)
        sample(443)
        for mb in (120, 350):
            sample(mb, also_poll=True)
        conflict = launch("reviewer", 100, NOW - 2)
        sample(443)
        tied(120, 121)
        with patch.object(memory_forecast, "forecast", return_value=(281.25, 171.875)):
            poll(465)
        poll(465)
        sample(350)
        history.time.time.return_value += 1
        history.finish_run("peer", final_state="pass")
        rows = self.rows()
        for row in (*rows[6:9], rows[10]):
            self.assertEqual((row["admitted"], row["trial_admitted"], row["trial_peak_mb"], row["trial_starting_mb"]), (0, 1, 281.25, 171.875))
        self.assertEqual((rows[9]["trial_admitted"], rows[9]["trial_starting_mb"]), (1, 0))
        real_connect, queries = history._connect, []
        with patch.object(history, "_connect", side_effect=lambda *a, **kw: (db := real_connect(*a, **kw), db.set_trace_callback(queries.append), db)[0]):
            evaluated = memory_comparison.evaluate(NOW)
        self.assertEqual((len(queries), sum("launch_samples" in q for q in queries)), (6, 1))
        (f120a, _), (f300, _), (f120b, _), (f250, _), (f200, _) = self.launch_readings("peer", first.observed_ns)
        (r443, _), (r120, _), (r121, _), (r445, _), _ = self.launch_readings("peer", reviewer.observed_ns)
        (_, _), (b120, _), (b350, _) = self.launch_readings("peer", fallback.observed_ns)
        since = self.since_sample
        def mk(obs, role, **kw):
            return dict(run_id="peer", boot="acme", role=role, launched_ns=obs.stamp[1], observed_ns=obs.observed_ns, **kw)
        first_score = mk(first, "executor", kind="startup", estimate_mb=281.25, observed_mb=300, shortfall_mb=18.75)
        first_fb = mk(first, "executor", kind="fallback", first=True, peak_mb=300, growth_mb=220)
        review_score = mk(reviewer, "reviewer", kind="growth", estimate_mb=171.875, observed_mb=310, shortfall_mb=138.125)
        fb_base = mk(fallback, "reviewer", kind="fallback", first=False, peak_mb=443, growth_mb=343)
        conflict_score = mk(conflict, "reviewer", kind="growth", estimate_mb=171.875, observed_mb=343, shortfall_mb=171.125)
        self.assertEqual([row["starters"] for row in evaluated], [
            [dict(first_score, after_poll=since(None, 120, f120a, 300, f300, 281.25, 180, 0))],
            [dict(first_fb, **since(None, 120, f120a, 300, f300, 500, 180, 0))],
            [dict(first_score, after_poll=since(300, 120, f120a, 300, f300, 0, 180, 180))],
            [dict(first_score, after_poll=since(300, 120, f120b, 250, f250, 0, 130, 130))],
            [dict(first_score, after_poll=since(300, 250, f250, 200, f200, 0, 0, 0))], [first_score],
            [dict(review_score, after_poll=since(443, 443, r443, 445, r445, 171.875, 2, 0))],
            [dict(review_score, after_poll=since(None, 120, r120, 445, r445, 171.875, 325, 153.125))],
            [dict(review_score, after_poll=since(443, 121, r121, 445, r445, 171.875, 324, 152.125))],
            [dict(review_score, estimate_mb=0, shortfall_mb=310, after_poll=since(443, 121, r121, 445, r445, 0, 324, 324))],
            [review_score], [dict(fb_base, **since(443, 120, b120, 350, b350, 10, 230, 220))], [None],
            [conflict_score], [None]])
        # Exact cutoff boundary, pre/post cutoffs, old peak-only records, and missing gate highs.
        dip_item, fb_item = json.loads(rows[8]["starters"])[0], json.loads(rows[11]["starters"])[0]
        self._sql("UPDATE memory_comparisons SET starters=? WHERE rowid=?", (json.dumps([
            dict(dip_item, cutoff_ns=r121), dict(dip_item, cutoff_ns=reviewer.observed_ns), dict(dip_item, cutoff_ns=r445)]), rows[8]["rowid"]))
        self.assertEqual(memory_comparison.evaluate(NOW)[8]["starters"], [
            dict(review_score, after_poll=since(443, 121, r121, 445, r445, 171.875, 324, 152.125)), review_score, review_score])
        for row, item in ((rows[8], dip_item), (rows[11], fb_item)):
            self._sql("UPDATE memory_comparisons SET starters=? WHERE rowid=?", (json.dumps([{k: v for k, v in item.items() if k != "cutoff_ns"}, item]), row["rowid"]))
        self._sql("DELETE FROM launch_samples WHERE run_id='peer' AND mb=443")
        checked = memory_comparison.evaluate(NOW)
        self.assertEqual((checked[8]["starters"], checked[11]["starters"]), (
            [dict(review_score, after_poll=dict(basis="since_poll", peak_at_poll_mb=443, estimate_mb=171.875, observed_mb=2, shortfall_mb=0)), review_score],
            [dict(fb_base, basis="since_poll", peak_at_poll_mb=443, estimate_mb=10, observed_mb=0, shortfall_mb=0), None]))

    def retry_caller(self):
        directory = config.RUNS / "caller"
        directory.mkdir()
        (directory / "log.txt").touch()
        scope, held = self.local_unit("caller")
        owner = dict(pid=os.getpid(), process_identity=BIRTH)
        roomy = self.unit_readings(4096)

        def advance(delay):
            history.time.time.return_value += delay

        for ctx in (patch.object(host, "boot_id", return_value=BIRTH["boot"]),
                    patch.object(host, "proc_stat", return_value=host.ProcStat("S", 1, BIRTH["ticks"], 0)),
                    patch.object(record, "process_owner", return_value=owner),
                    patch.object(gate, "SLOT_POLL", 30), patch.object(gate, "time", Clock(advance)),
                    patch.object(turns, "time", Clock(advance))):
            self.enterContext(ctx)
        history.start_run("caller")
        ok, state = self.probe(SMALL_REPO, roomy, extra=dict(
            owner, scope=scope, queued_at=NOW, step="reviewer", step_at=NOW))
        self.assertTrue(ok)
        record.save_state(directory, state)

        touch = Path.touch

        def stamp(path):
            touch(path)
            now = history.time.time()
            os.utime(path, (now, now))

        def launch(baseline, peak=None, *, path=directory):
            held.return_value = baseline
            with patch.object(Path, "touch", stamp):
                launch_memory.launch(path, "reviewer")
            if peak:
                held.return_value = peak
                self.assertEqual(history.sample_rss("caller"), peak)
            return launch_memory.snapshot()

        def backoff(*readings):
            with patch.object(host, "host_readings", side_effect=readings):
                turns.transient_wait(directory / "round-1" / "reviewer", 60)

        return directory, held, advance, launch, backoff

    def test_pending_grant_matches_its_worker(self):
        self.seed_launch_history(500, 900, 20)
        owner, roomy, touch = dict(pid=os.getpid(), process_identity=BIRTH), self.unit_readings(4096), Path.touch

        def advance(delay):
            history.time.time.return_value += delay

        for ctx in (patch.object(host, "boot_id", return_value=BIRTH["boot"]),
                    patch.object(host, "proc_stat", return_value=host.ProcStat("S", 1, BIRTH["ticks"], 0)),
                    patch.object(record, "process_owner", return_value=owner),
                    patch.object(gate, "SLOT_POLL", 30), patch.object(gate, "time", Clock(advance)),
                    patch.object(turns, "time", Clock(advance))):
            self.enterContext(ctx)

        def start_pending(name, repo, *, extra=None, wait=0.25):
            directory = config.RUNS / name
            directory.mkdir()
            (directory / "log.txt").touch()
            scope, held = self.local_unit(name)
            grant_at = history.time.time()
            history.start_run(name, started_at=grant_at)
            ok, state = self.probe(repo, roomy, extra=dict(
                owner, run_id=name, scope=scope, queued_at=grant_at - 1, **(extra or {})))
            self.assertTrue(ok)
            state.pop("trial_repo", None)
            record.save_state(directory, state)
            grant = self.rows()[-1]
            advance(wait)
            self.assertTrue(self.probe(SMALL_REPO, roomy, extra=dict(owner, run_id="waiter"))[0])
            return directory, state, held, grant, self.rows()[-1]

        def run_worker(directory, state, held, role, baseline, peak, launch_ns):
            record.save_state(directory, dict(state, step=role, step_at=state["slot_started_at"]))
            held.return_value = baseline
            with patch.object(Path, "touch", lambda p: (touch(p), os.utime(p, ns=(launch_ns, launch_ns)))):
                launch_memory.launch(directory, role)
            held.return_value = peak
            self.assertEqual(history.sample_rss(state["run_id"]), peak)
            return launch_memory.snapshot()

        # 1) Learned 900 MiB startup still preparing checkout (> STARTING before poll) -> 880 MiB, 0 shortfall.
        prep_dir, prep_state, prep_held, prep_grant, prep_poll = start_pending(
            "prep", None, extra=dict(review_pr="acme/fixture#1", trial_repo=SMALL_REPO),
            wait=gate.STARTING + 10)
        self.assertIsNone(json.loads(prep_poll["starters"])[0]["role"])
        self.assertEqual(memory_comparison.evaluate(NOW)[-1]["starters"], [None])
        advance(1)
        prep_launch = run_worker(
            prep_dir, prep_state, prep_held, "executor", 100, 880, int(history.time.time() * 10**9))
        self.assertEqual(memory_comparison.evaluate(NOW)[-1]["starters"], [None])
        advance(1)
        history.finish_run("prep", final_state="pass")
        self.drop_holders("prep")

        # 2) Fallback 500 MiB startup -> 880 MiB at the exact poll instant -> 380 MiB miss, fallback=True.
        fb_dir, fb_state, fb_held, fb_grant, fb_poll = start_pending("fb", OTHER_REPO)
        fb_launch = run_worker(
            fb_dir, fb_state, fb_held, "executor", 100, 880, launch_memory._ns(fb_poll["at"], round_up=True))
        history.finish_run("fb", final_state="pass")
        self.drop_holders("fb")

        # 3) A worker launched 1 ns before the pending poll cannot prove a pending start.
        advance(1)
        early_dir, early_state, early_held, _, early_poll = start_pending("early", SMALL_REPO)
        run_worker(early_dir, early_state, early_held, "executor", 100, 880,
                   launch_memory._ns(early_poll["at"], round_up=True) - 1)
        history.finish_run("early", final_state="pass")
        self.drop_holders("early")

        # 4) Continuing retries (learned 15, zero 0, fallback 500) match their own worker's increase,
        # not the 880 MiB startup peak or a subsequent worker in the same slot.
        advance(1)
        _, _, _, retry_launch, backoff = self.retry_caller()
        retry_launch(100, 880)
        retry_cases = []
        for growth, expected, is_fallback in ((15, 15, False), (0, 0, False), (None, 500, True)):
            with patch.object(memory_forecast, "forecast", return_value=(900, growth)):
                backoff(roomy)
            grant = self.rows()[-1]
            advance(0.125)
            self.assertFalse(self.probe(
                SMALL_REPO, self.unit_readings(400), extra=dict(owner, run_id="peer"))[0])
            poll = self.rows()[-1]
            advance(0.25)
            obs = retry_launch(135, 155)
            retry_launch(160, 400)    # second worker in the same slot must not replace the grant's worker
            retry_cases.append((grant, poll, obs, expected, is_fallback))
        advance(1)
        history.finish_run("caller", final_state="pass")

        # One read transaction and one batch grant lookup regardless of how many pending polls exist.
        real_connect, queries = history._connect, []
        with patch.object(history, "_connect", side_effect=lambda *a, **kw: (
                db := real_connect(*a, **kw), db.set_trace_callback(queries.append), db)[0]):
            all_rows = memory_comparison.evaluate(NOW)
        self.assertEqual(len(queries), 5)
        by_at = {row["at"]: row for row in all_rows}

        prep_score = dict(
            run_id="prep", boot="acme", role="executor", launched_ns=prep_launch.stamp[1],
            observed_ns=prep_launch.observed_ns, kind="startup", estimate_mb=900, observed_mb=880,
            shortfall_mb=0, pending=True, fallback=False, grant_at=prep_grant["at"])
        fb_score = dict(
            run_id="fb", boot="acme", role="executor", launched_ns=fb_launch.stamp[1],
            observed_ns=fb_launch.observed_ns, kind="startup", estimate_mb=500, observed_mb=880,
            shortfall_mb=380, pending=True, fallback=True, grant_at=fb_grant["at"])
        self.assertEqual((by_at[prep_poll["at"]]["starters"], by_at[fb_poll["at"]]["starters"],
                          by_at[early_poll["at"]]["starters"]), ([prep_score], [fb_score], [None]))
        self.assertEqual(memory_comparison.evaluate(prep_poll["at"])[0]["starters"], [prep_score])
        self.assertEqual(memory_comparison.evaluate(fb_poll["at"])[0]["starters"], [fb_score])

        for grant, poll, obs, expected, is_fallback in retry_cases:
            score = dict(
                run_id="caller", boot="acme", role="reviewer", launched_ns=obs.stamp[1],
                observed_ns=obs.observed_ns, kind="growth", estimate_mb=expected, observed_mb=20,
                shortfall_mb=max(0, 20 - expected), pending=True, fallback=is_fallback,
                grant_at=grant["at"])
            self.assertEqual(by_at[poll["at"]]["starters"], [score])
            self.assertEqual(memory_comparison.evaluate(poll["at"])[0]["starters"], [score])

        # Ambiguous measurements, repeated-slot grants and earlier conflicting retry links score None.
        self.add_launch("prep", "executor", 1, int((prep_grant["slot_started_at"] + 1) * 10**9),
                        prep_grant["slot_started_at"], 700, 99)
        self.assertEqual(memory_comparison.evaluate(prep_poll["at"])[0]["starters"], [None])
        self._sql("DELETE FROM launch_memory WHERE run_id='prep' AND observed_ns=99")
        self._sql("INSERT INTO memory_comparisons SELECT * FROM memory_comparisons WHERE rowid=?",
                  (prep_grant["rowid"],))
        self.assertEqual(memory_comparison.evaluate(prep_poll["at"])[0]["starters"], [None])
        self._sql("DELETE FROM memory_comparisons WHERE run_id='prep' AND admitted=1 AND rowid>?",
                  (prep_grant["rowid"],))

        retry_grant, retry_poll, retry_obs, _, _ = retry_cases[0]
        self._sql("INSERT INTO retry_launches SELECT run_id, boot, slot_started_at - 1, launched_ns, ?, "
                  "grant_id, queue_since FROM retry_launches WHERE grant_id=?",
                  (retry_obs.observed_ns + 1, retry_grant["rowid"]))
        self.assertEqual(next(r for r in memory_comparison.evaluate(NOW)
                              if r["at"] == retry_poll["at"])["starters"], [None])
        self.assertEqual(memory_comparison.evaluate(retry_poll["at"])[0]["starters"], [None])
        self._sql("DELETE FROM retry_launches WHERE grant_id=? AND observed_ns=?",
                  (retry_grant["rowid"], retry_obs.observed_ns + 1))

        # Contradictions against the original grant score None even when the grant precedes since.
        for grant, poll, expected_score, extra_bad in (
            (prep_grant, prep_poll, prep_score, [
                dict(grant_id=prep_poll["rowid"]), dict(queue_since=prep_grant["queue_since"] - 1),
                dict(grant_at=prep_grant["at"] - 1, queue_since=prep_grant["queue_since"] - 1)]),
            (retry_grant, retry_poll, dict(
                run_id="caller", boot="acme", role="reviewer", launched_ns=retry_obs.stamp[1],
                observed_ns=retry_obs.observed_ns, kind="growth", estimate_mb=15, observed_mb=20,
                shortfall_mb=5, pending=True, fallback=False, grant_at=retry_grant["at"]), [
                dict(grant_id=retry_grant["rowid"] + 999), dict(queue_since=None), dict(kind="startup")]),
        ):
            item, = json.loads(poll["starters"])
            proj = item["projection"]
            bad = [
                dict(item, slot_started_at=item["slot_started_at"] + 0.01),
                dict(item, slot_started_at=poll["at"] + 1), dict(item, run_id="other"),
                *(dict(item, projection=dict(proj, **c)) for c in (
                    dict(boot="other"), dict(pending=False), dict(extra=1), dict(grant_id=0),
                    dict(grant_id=True), dict(grant_at=poll["at"]), dict(fallback=1),
                    dict(fallback=True), dict(estimate_mb=1100), dict(estimate_mb=0), *extra_bad)),
            ]
            self._sql("UPDATE memory_comparisons SET starters=? WHERE rowid=?",
                      (json.dumps(bad + [item]), poll["rowid"]))
            self.assertEqual(memory_comparison.evaluate(poll["at"])[0]["starters"],
                             [None] * len(bad) + [expected_score])

    def test_pending_retry_keeps_growth_despite_a_previous_high(self):
        self.seed_launch_history()
        _, _, advance, launch, backoff = self.retry_caller()
        for growth in (15, 0, None):
            launch(80, 200)
            with patch.object(memory_forecast, "forecast", return_value=(337, growth)):
                backoff(self.unit_readings(4096))
            advance(.125)
            self.assertFalse(self.probe(SMALL_REPO, self.unit_readings(400), extra=dict(run_id="peer"))[0])
            grant, poll = self.rows()[-2:]
            price = 512 if growth is None else growth
            self.assertEqual((poll["starting_mb"], poll["starting_count"]), (312, 1))
            self.assertEqual((poll["trial_starting_mb"], poll["trial_starting_count"], poll["trial_admitted"]),
                             (price, price > 0, price + 337 <= 400))
            item, = json.loads(poll["starters"])
            self.assertEqual(item["slot_started_at"], grant["slot_started_at"])
            self.assertEqual(item["projection"], dict(
                run_id="caller", boot="acme", pending=True, grant_id=grant["rowid"], grant_at=grant["at"],
                queue_since=grant["queue_since"], kind="growth", estimate_mb=price, fallback=growth is None))

    def test_pending_retry_rejects_an_earlier_queue_episode(self):
        self.seed_launch_history()
        directory, _, advance, launch, backoff = self.retry_caller()
        roomy = self.unit_readings(4096)
        launch(80, 200)
        backoff(self.unit_readings(400), roomy)
        grant = self.rows()[-1]
        advance(-60)
        launch(120, 200)
        with patch.object(memory_comparison, "_keep", side_effect=sqlite3.OperationalError("busy")):
            backoff(roomy)
        receipt = record.read_state(directory)
        self.assertEqual(grant["slot_started_at"], receipt["slot_started_at"])
        self.assertNotEqual(grant["queue_since"], receipt["queued_at"])
        advance(.125)
        self.assertFalse(self.probe(SMALL_REPO, self.unit_readings(550), extra=dict(run_id="peer"))[0])
        poll = self.rows()[-1]
        self.assertEqual((poll["starting_mb"], poll["trial_starting_mb"], poll["trial_admitted"]), (312, 312, 0))
        self.assertIsNone(json.loads(poll["starters"])[0]["projection"])

    def test_retry_grant_uses_its_own_increment(self):
        self.seed_launch_history()
        directory, held, advance, launch, backoff = self.retry_caller()
        tight, roomy = self.unit_readings(400), self.unit_readings(4096)

        launch(80, 200)
        with patch.object(host, "process_cgroup", return_value=None):
            self.assertIsNone(launch(120))    # still in the old slot
        with patch.object(memory_forecast, "forecast", side_effect=[(337, 0), (337, 15)]):
            backoff(tight, roomy)
        retry = launch(135, 155)
        other = launch(160, 400)    # same stamp and role, different observation
        advance(-60)        # the next grant reuses the slot timestamp in a different episode
        backoff(roomy)
        held.return_value = 900
        self.assertEqual(history.sample_rss("caller"), 900)    # between the grant and the new worker
        advance(1)
        launch(140)         # no sample before the next worker
        (directory / worker.LAUNCHED).unlink()
        later = launch(170, 500)
        advance(-61)        # even the queue entry time can repeat
        backoff(roomy)
        measured = launch(170, 210)
        # A clock correction can put an unreadable first attempt before its own grant.
        for path in (directory, None):
            backoff(roomy)
            advance(-1)
            with patch.object(host, "_read_regular", return_value=None):
                self.assertIsNone(launch(140, path=path))
            advance(10)
            self.assertIsNotNone(launch(180, 600))
        # A failed scope lookup at the grant can change its price without changing the episode.
        with patch.object(launch_memory, "continuing", side_effect=[True, False]):
            backoff(tight, roomy)
        launch(150, 180)
        self.assertIsNone(memory_comparison.evaluate(NOW)[2]["growth"])
        history.finish_run("caller", final_state="pass")

        polls = memory_comparison.evaluate(NOW)
        startup, waiting, grant, missing, repeated, no_receipt, no_dir, held_poll, repriced = polls
        self.assertEqual(startup["startup"]["observed_mb"], 200)
        self.assertIsNone(startup["growth"])
        self.assertEqual(grant["slot_started_at"], missing["slot_started_at"])
        self.assertNotEqual(grant["queue_since"], missing["queue_since"])
        self.assertEqual(repeated["queue_since"], missing["queue_since"])
        self.assertEqual(repeated["growth"]["observed_ns"], measured.observed_ns)
        for poll, estimate, delayed in ((waiting, 0, True), (grant, 15, False)):
            self.assertIsNone(poll["startup"])
            self.assertEqual(poll["starters"], [])
            self.assertEqual(poll["growth"], dict(
                run_id="caller", boot="acme", role="reviewer", kind="growth",
                launched_ns=retry.stamp[1], observed_ns=retry.observed_ns, fallback=False,
                estimate_mb=estimate, observed_mb=20, shortfall_mb=20 - estimate,
                delayed=delayed, grant_at=NOW + 90))
        for poll in (missing, no_receipt, no_dir):
            self.assertIsNone(poll["growth"])
        self.assertTrue(held_poll["growth"]["delayed"])
        self.assertEqual(held_poll["growth"]["observed_mb"], 30)
        self.assertEqual(repriced["startup_mb"], 337)
        self.assertIsNone(repriced["startup"])
        self.assertIsNone(repriced["growth"])
        with closing(history._connect(readonly=True)) as db:
            _, launches = launch_memory.completed(db, NOW)
        self.assertEqual(launches["caller", "acme", other.stamp[1], other.observed_ns]["peak_mb"], 400)
        self.assertEqual(launches["caller", "acme", later.stamp[1], later.observed_ns]["growth_mb"], 330)
        self._sql("UPDATE memory_comparisons SET queue_since=at-1 WHERE admitted=0")
        self.assertIsNone(memory_comparison.evaluate(NOW)[1]["growth"])
        self._sql("DELETE FROM launch_memory WHERE observed_ns=?", (retry.observed_ns,))
        self.assertIsNone(memory_comparison.evaluate(NOW)[2]["growth"])
        # A conflicting link is ambiguous even if only one of the measurements survived.
        self._sql("INSERT INTO retry_launches SELECT run_id, boot, slot_started_at, launched_ns, ?, "
                  "grant_id, queue_since FROM retry_launches WHERE observed_ns=?",
                  (other.observed_ns, retry.observed_ns))
        self.assertIsNone(memory_comparison.evaluate(NOW)[2]["growth"])

    def test_retry_fallback_scores_measured_growth(self):
        self.seed_launch_history(500, 180, 20)
        # Keep only 3 prior increases where 4 are needed, so a retry falls back to live peak_mb.
        self._sql("DELETE FROM launch_memory WHERE first=0 AND run_id='hist-01'")
        directory, _, _, launch, _ = self.retry_caller()
        launch(80, 200)
        self.add_starting_worker("peer", "executor", True, 180, (NOW - 10) * 10**9)

        def reprice(*_args, **_kw):
            if len(self.rows()) == 1:
                return self.unit_readings(650)
            for _ in range(2):
                self.add_history(600, SMALL_REPO, finished=NOW)
            return self.unit_readings(4096)

        with patch.object(host, "host_readings", side_effect=reprice):
            turns.transient_wait(directory / "round-1" / "reviewer", 60)
        retry = launch(135, 835)
        history.finish_run("caller", final_state="pass")

        _, held, grant = memory_comparison.evaluate(NOW)
        self.assertEqual((held["admitted"], held["trial_admitted"]), (0, 1))
        for poll, price, delayed in ((held, 500, True), (grant, 600, False)):
            self.assertIsNone(poll["startup"])
            self.assertEqual((poll["startup_mb"], poll["peak_mb"], poll["trial_peak_mb"]), (None, price, price))
            self.assertEqual(poll["growth"], dict(
                run_id="caller", boot="acme", role="reviewer", kind="growth",
                launched_ns=retry.stamp[1], observed_ns=retry.observed_ns, fallback=True,
                estimate_mb=price, observed_mb=700, shortfall_mb=700 - price,
                delayed=delayed, grant_at=NOW + 90))

        for change in ("peak_mb=499", "peak_mb=0, trial_peak_mb=0",
                       "peak_mb=500, trial_peak_mb=500, startup_mb=500"):
            self._sql(f"UPDATE memory_comparisons SET {change} WHERE admitted=0")
            poll = memory_comparison.evaluate(NOW)[1]
            self.assertIsNone(poll["growth"])
            self.assertIsNone(poll["startup"])
        learned_zero = json.dumps({"incoming": {"kind": "growth", "growth_mb": 0}, "starters": []})
        self._sql("UPDATE memory_comparisons SET peak_mb=500, trial_peak_mb=0, startup_mb=NULL, starters=? "
                  "WHERE admitted=0", (learned_zero,))
        _, held, grant = memory_comparison.evaluate(NOW)
        self.assertEqual((held["growth"]["fallback"], held["growth"]["estimate_mb"],
                          held["growth"]["shortfall_mb"]), (False, 0, 700))
        self.assertEqual((grant["growth"]["fallback"], grant["growth"]["estimate_mb"]), (True, 600))
        self._sql("DELETE FROM retry_launches")
        for poll in memory_comparison.evaluate(NOW)[1:]:
            self.assertIsNone(poll["growth"])
            self.assertIsNone(poll["startup"])

    def test_trial_reports_a_delayed_fallback_shortfall(self):
        self.seed_launch_history()
        for _ in range(4):
            self.add_history(500, OTHER_REPO)
        self.add_starting_worker("peer", "executor", True, 192, (NOW - 10) * 10**9)
        clock = self.enterContext(patch.object(gate.time, "time", return_value=NOW))
        caller = dict(pid=10, process_identity=BIRTH, queued_at=NOW)
        ok, waiting = self.probe(OTHER_REPO, self.unit_readings(650), extra=caller)
        self.assertFalse(ok)
        clock.return_value += 1
        with gate.admission():
            self.assertTrue(gate.claim_slot(waiting, self.unit_readings(900)))

        clock.return_value += 3
        slot = waiting["slot_started_at"]
        self._sql("INSERT INTO runs (run_id, started_at, final_state, finished_at) VALUES ('caller', ?, 'pass', ?)",
                  (NOW, NOW + 4))
        self.add_launch("caller", "reviewer", 0, (NOW + 3) * 10**9, slot, 1000)
        held, grant = memory_comparison.evaluate(NOW)
        self.assertEqual((held["admitted"], held["trial_admitted"], held["starting_mb"],
                          held["trial_starting_mb"]), (0, 1, 320, 145))
        self.assertIsNone(held["startup"])
        self.assertIsNone(grant["startup"])

        self.add_launch("caller", "executor", 1, (NOW + 2) * 10**9, slot, 700)
        held, grant = memory_comparison.evaluate(NOW)
        for poll, delayed in ((held, True), (grant, False)):
            self.assertEqual((poll["startup_mb"], poll["peak_mb"], poll["trial_peak_mb"]), (None, 500, 500))
            score = poll["startup"]
            self.assertEqual((score["fallback"], score["delayed"], score["grant_at"]), (True, delayed, NOW + 1))
            self.assertEqual((score["estimate_mb"], score["observed_mb"], score["shortfall_mb"]), (500, 700, 200))

        for change in ("startup_mb=0", "startup_mb=499", "startup_mb=CAST(X'FF' AS TEXT)",
                       "startup_mb=NULL, peak_mb=499"):
            self._sql(f"UPDATE memory_comparisons SET {change} WHERE admitted=0")
            self.assertIsNone(memory_comparison.evaluate(NOW)[0]["startup"])
        self._sql("UPDATE memory_comparisons SET peak_mb=500, startup_mb=500 WHERE admitted=0")
        held, grant = memory_comparison.evaluate(NOW)
        self.assertFalse(held["startup"]["fallback"])
        self.assertTrue(grant["startup"]["fallback"])

        # A clock correction can repeat the slot in another queue episode. Neither
        # grant nor the poll waiting for one of them can claim the only measurement.
        self._sql("INSERT INTO memory_comparisons SELECT * FROM memory_comparisons WHERE admitted=1")
        self._sql("UPDATE memory_comparisons SET queue_since=? WHERE rowid=3", (NOW - 2,))
        self.assertEqual([row["startup"] for row in memory_comparison.evaluate(NOW)], [None] * 3)
        # Even a damaged grant outside the report window makes the slot ambiguous.
        self._sql("UPDATE memory_comparisons SET at=?, starters='{' WHERE rowid=3", (NOW - 1,))
        self.assertEqual([row["startup"] for row in memory_comparison.evaluate(NOW)], [None, None])

    def test_recorded_decisions_are_compared_with_later_memory(self):
        at = NOW - 300
        self.assertEqual(memory_comparison.evaluate(at), [])

        def poll(offset, *, run="caller", boot="acme", queue=at, slot=None, slot_boot=None, startup=200,
                 starters="[]", free=500, reserve=100):
            memory_comparison._keep((run, queue, at + offset, boot, slot, (slot_boot or boot) if slot else None,
                                     slot is not None, True, free, reserve, 400, 300, 1, startup, 50, 1,
                                     startup, starters))

        stamp, observed = (at - 10) * 10**9 + 1, 2**58 + 1
        key = dict(run_id="peer", boot="acme", launched_ns=stamp, observed_ns=observed)

        def growth(**changes):
            projection = dict(key, growth_mb=50)
            return dict(run_id="peer", role="reviewer", projection=dict(projection, **changes))

        retry = growth()
        first = dict(run_id="peer", role="executor",
                     projection=dict(key, observed_ns=observed - 1, startup_mb=250))
        bad = [dict(retry, role="executor"), dict(retry, projection=dict(key, startup_mb=50)),
               dict(retry, run_id="other"), dict(growth(run_id="\ud800"), run_id="\ud800"), 1,
               growth(observed_ns=2**90), growth(boot=[]), growth(growth_mb=True), growth(startup_mb=20),
               growth(launched_ns=(at - gate.STARTING) * 10**9), growth(launched_ns=at * 10**9 + 1)]
        fallback = dict(run_id="other", role=None, remaining_mb=300, projection=None)
        poll(-1)
        poll(0, starters=json.dumps([first, retry, fallback, *bad]))
        self.assertIsNone(memory_comparison.evaluate(at)[0]["starters"][0])
        conflict = json.dumps(retry).replace('"observed_ns":', f'"observed_ns": {observed - 1}, "observed_ns":')
        poll(0, run="same-time", free=0, starters=f'[{conflict}, {json.dumps(first)}]')
        poll(1, slot=at + 1, slot_boot="other", free=0, starters=json.dumps([retry]))
        poll(2, boot="other", free=130)
        poll(2, starters=json.dumps([retry]), free=-1)
        poll(3, starters="[" * 20000, free=None)
        poll(4, starters="{", reserve="bad")
        poll(5, slot=at + 5.25, startup=310, starters=json.dumps([retry]))
        poll(gate.STARTING, run="dip", free=150, reserve=175)
        poll(gate.STARTING + 1, queue=at + 100, slot=at + 200, free=1)
        self._sql("UPDATE memory_comparisons SET starters=CAST(X'FF' AS TEXT) WHERE run_id='dip'")

        self._sql(launch_memory.SCHEMA)
        for run in ("peer", "caller"):
            self._sql("INSERT INTO runs (run_id, started_at, final_state, finished_at) VALUES (?, ?, 'pass', ?)",
                      (run, at - 500, at + 4 if run == "peer" else NOW))

        def launch(ns, obs, peak, first=False, run="peer", slot=at - 300):
            self.add_launch(run, "executor" if first else "reviewer", first, ns, slot, peak, obs)

        launch(stamp, observed - 1, 220, True)
        launch(stamp, observed, 260)
        launch((at - gate.STARTING) * 10**9, observed, 900)
        launch(at * 10**9 + 1, observed, 900)
        launch((at + 6) * 10**9, 0, 300, True, "caller", at + 5.25)
        held, same, restart, other, again, deep, broken, grant, dip, last = memory_comparison.evaluate(at)
        self.assertEqual((held["admitted"], held["trial_admitted"], held["peak_mb"], held["trial_peak_mb"]),
                         (0, 1, 400, 200))
        self.assertEqual((held["sample_count"], held["min_headroom_mb"]), (2, -25))
        self.assertEqual((restart["sample_count"], restart["min_headroom_mb"]), (1, 30))
        self.assertEqual((other["sample_count"], other["min_headroom_mb"]), (0, None))
        self.assertEqual((dip["sample_count"], dip["min_headroom_mb"]), (1, -99))
        self.assertIsNone(dip["starters"])
        self.assertEqual((held["startup"]["delayed"], held["startup"]["grant_at"],
                          held["startup"]["shortfall_mb"]), (True, at + 5, 100))
        self.assertEqual((grant["startup"]["delayed"], grant["startup"]["shortfall_mb"]), (False, 0))
        self.assertEqual((same["startup"], last["startup"], deep["starters"], broken["starters"]), (None,) * 4)
        start, growth, live, *unknown = held["starters"]
        self.assertEqual(same["starters"], [None, start])
        self.assertEqual(restart["starters"], [None])
        self.assertEqual(grant["starters"], [None])   # the peer finished after the repeated poll
        self.assertEqual((start["kind"], start["observed_mb"], start["observed_ns"]), ("startup", 220, observed - 1))
        self.assertEqual(growth, dict(key, role="reviewer", kind="growth", estimate_mb=50,
                                      observed_mb=160, shortfall_mb=110))
        self.assertEqual(again["starters"], [growth])
        self.assertEqual(live["kind"], "fallback")
        self.assertEqual(unknown, [None] * len(bad))

        poll(7, slot=at + 7)
        self._sql("UPDATE runs SET final_state='running' WHERE run_id='peer'")
        held = memory_comparison.evaluate(at)[0]
        self.assertIsNone(held["startup"])    # two grants, even though only one has a measurement
        self.assertIsNone(held["starters"][1])

        # Typed retry objects keep evaluating starters and are never scored as startup or fallback.
        retry_at = at + gate.STARTING + 10
        peer_ns = (retry_at - 10) * 10**9
        self.add_launch("caller", "executor", 1, peer_ns, retry_at - 20, 220, 9)
        self.add_launch("caller", "executor", 1, (retry_at + 1) * 10**9, retry_at, 450, 10)
        active = dict(run_id="caller", role="executor",
                      projection=dict(run_id="caller", boot="acme", launched_ns=peer_ns,
                                      observed_ns=9, startup_mb=250))
        for offset, trial_peak, detail in (
                (0, 50, json.dumps({"incoming": {"kind": "growth", "growth_mb": 50},
                                    "starters": [active, fallback]})),
                (1, 0, json.dumps({"incoming": {"kind": "growth", "growth_mb": 0}, "starters": [fallback]})),
                (2, 400, json.dumps({"incoming": {"kind": "growth", "growth_mb": None}, "starters": [fallback]})),
                (3, 50, '{"incoming":{"kind":"growth","growth_mb":50,"growth_mb":60},"starters":[]}'),
                (4, 50, json.dumps({"incoming": {"kind": "growth", "growth_mb": -1}, "starters": []})),
                (5, 50, json.dumps({"incoming": {"kind": "growth", "growth_mb": True}, "starters": []})),
                (6, 50, json.dumps({"incoming": {"kind": "startup", "growth_mb": 50}, "starters": []})),
                (7, 50, json.dumps({"incoming": {"kind": "growth", "growth_mb": 50}, "starters": {}}))):
            memory_comparison._keep(("caller", retry_at, retry_at + offset, "acme", retry_at, "acme",
                                     1, 1, 500, 100, 400, 300, 1, trial_peak, 50, 1, None, detail))
        evaluated = memory_comparison.evaluate(retry_at)
        self.assertEqual(len(evaluated), 8)
        for row in evaluated:
            self.assertIsNone(row["startup"])
        self.assertEqual(evaluated[0]["starters"], [
            dict(run_id="caller", boot="acme", role="executor", launched_ns=peer_ns, observed_ns=9,
                 kind="startup", estimate_mb=250, observed_mb=220, shortfall_mb=0), live])
        self.assertEqual((evaluated[1]["starters"], evaluated[2]["starters"]), ([live], [live]))
        for malformed in evaluated[3:]:
            self.assertIsNone(malformed["starters"])

    def test_sparse_history_and_missing_evidence(self):
        # Missing evidence: 75% unit cap, no peaks_so_far call, steady-readings poll spacing.
        self.add_holder("h0", SMALL_REPO)
        with patch.object(history, "peaks_so_far", side_effect=AssertionError("no peaks without history")), \
                patch.object(gate, "SLOT_POLL", 30):
            self.assertFalse(self.probe(SMALL_REPO, self.unit_readings(3000))[0])   # 13384/16384 > 75%
            self.assertTrue(self.probe(SMALL_REPO, self.unit_readings(5000))[0])    # 11384/16384 <= 75%
            ok, st = self.probe(SMALL_REPO, self.unit_readings(5000))
            self.assertFalse(ok)
            self.assertIn("waiting for steady readings", st["slot_wait_reason"])

        # Sparse history: 3 small (320) + 3 large (2304) -> k=4, neither priced, global median 1312.
        for _ in range(3):
            self.add_history(320.0, SMALL_REPO)
            self.add_history(2304.0, LARGE_REPO)
        self.assertFalse(self.probe(SMALL_REPO, self.unit_readings(2623))[0])
        self.assertTrue(self.probe(SMALL_REPO, self.unit_readings(2624))[0])
        self.assertFalse(self.probe(LARGE_REPO, self.unit_readings(2623))[0])
        self.assertTrue(self.probe(LARGE_REPO, self.unit_readings(2624))[0])


if __name__ == "__main__":
    unittest.main()
