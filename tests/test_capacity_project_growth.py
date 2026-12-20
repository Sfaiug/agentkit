"""Each new and starting run is priced from its own exact checkout peak."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, gate, history, host, record, stuck, worker  # noqa: E402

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

    def probe(self, repo, readings, *, limit=8, extra=None):
        state = {"run_id": "caller", "run_depth": 0, "state": "queued", "slot_waiting": True}
        if repo is not ...:
            state["repo"] = repo
        if extra:
            state.update(extra)
        with gate.admission():
            admitted = gate.claim_slot(state, limit, readings)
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
        self.assertEqual(self.probe(SMALL_REPO, roomy, limit=1)[1]["slot_wait_kind"], "count")
        self.assertTrue(self.probe(SMALL_REPO, roomy, limit=1, extra={"first": True})[0])
        with patch.object(stuck, "slot_stall", return_value="caller"):
            ok, st = self.probe(LARGE_REPO, self.unit_readings(1000))
            self.assertTrue(ok)
            self.assertIn("went in on a stall", st["slot_stall"])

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
