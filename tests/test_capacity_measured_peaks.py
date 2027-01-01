"""Recent peak RSS admission reads stay read-only and skip older or unusable run records."""

from contextlib import ExitStack, closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, history, launch_memory, memory_forecast, record  # noqa: E402

NOW = 20 * 86400
WINDOW_START = NOW - 7 * 86400


class CapacityMeasuredPeaks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix=".ak-test-capacity-peaks-", dir=REPO)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("HOME", "RUNS"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        config.HOME.mkdir()
        config.RUNS.mkdir()
        self.stack.enter_context(patch.object(history.time, "time", return_value=NOW))
        # Initialize the real schema, migrations, and partial finished_runs_by_repo index.
        with closing(history._connect()) as db:
            indexes = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='index'")}
            self.assertIn("finished_runs_by_repo", indexes)

    def add_run(self, run_id, *, peak=512.0, finished=NOW - 60, state="pass",
                repo="acme", receipt_repo=None):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(
                "INSERT INTO runs (run_id, repo, final_state, finished_at, peak_rss_mb) "
                "VALUES (?, ?, ?, ?, ?)",
                (run_id, repo, state, finished, peak))
        if receipt_repo is not None:
            self.write_receipt(run_id, receipt_repo)

    def write_receipt(self, run_id, repo_path):
        run_dir = config.RUNS / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        record.save_state(run_dir, {"run_id": run_id, "repo": repo_path})

    def read_with_probes(self):
        opened, suite_checked, writer_locks = [], [], []
        real_read_state = record.read_state
        real_suite_run = history.suite_run
        real_writing = history._writing
        real_waiter_writing = history.waiter.writing

        def track_read_state(run_dir, *args, **kwargs):
            opened.append(Path(run_dir).name)
            return real_read_state(run_dir, *args, **kwargs)

        def track_suite(run_id, repo, *args, **kwargs):
            suite_checked.append(run_id)
            return real_suite_run(run_id, repo, *args, **kwargs)

        def track_writing(*args, **kwargs):
            writer_locks.append("_writing")
            return real_writing(*args, **kwargs)

        def track_waiter_writing(*args, **kwargs):
            writer_locks.append("waiter.writing")
            return real_waiter_writing(*args, **kwargs)

        with patch.object(record, "read_state", side_effect=track_read_state), \
                patch.object(history, "suite_run", side_effect=track_suite), \
                patch.object(history, "_writing", side_effect=track_writing), \
                patch.object(history.waiter, "writing", side_effect=track_waiter_writing):
            value = history.recent_peak_rss_mb()
        return value, opened, suite_checked, writer_locks

    def test_skips_old_and_unusable_records_and_never_takes_writer_lock(self):
        # Meaningful older rows with receipts on disk, including legacy suite data.
        for i in range(40):
            self.add_run(f"old-real-{i}", peak=9000 + i, finished=WINDOW_START - 3600 - i,
                         receipt_repo="/home/fixture/code/acme")
        self.add_run("old-edge", peak=9500, finished=WINDOW_START - 1,
                     receipt_repo="/home/fixture/code/acme")
        self.add_run("old-smoke", peak=9600, finished=WINDOW_START - 10,
                     repo=history.SANDBOX_REPO)
        self.add_run("old-tmp-suite", peak=9700, finished=WINDOW_START - 20,
                     receipt_repo="/home/fixture/.agentkit/tmp/suite-old/acme")
        self.add_run("future-edge", peak=9800, finished=NOW + 1,
                     receipt_repo="/home/fixture/code/acme")
        self.add_run("still-running", peak=9900, finished=None, state="running",
                     receipt_repo="/home/fixture/code/acme")
        self.add_run("text-finished", peak=9950, finished="not-a-timestamp",
                     receipt_repo="/home/fixture/code/acme")

        # Recent rows with bad peaks or excluded states must not open receipts either.
        for name, peak in (
            ("bad-none", None), ("bad-zero", 0), ("bad-neg", -42.5),
            ("bad-inf", float("inf")), ("bad-ninf", float("-inf")),
            ("bad-nan", float("nan")), ("bad-text", "bad"), ("bad-blob", b"raw"),
        ):
            self.add_run(name, peak=peak, receipt_repo="/home/fixture/code/acme")
        self.add_run("recent-stopped", peak=8000, state="stopped",
                     receipt_repo="/home/fixture/code/acme")
        self.add_run("recent-unknown", peak=8100, state=history.UNKNOWN,
                     receipt_repo="/home/fixture/code/acme")

        # Recent suite runs: one by repo name, one identifiable only via saved .agentkit/tmp path.
        self.add_run("recent-smoke", peak=8200, repo=history.SANDBOX_REPO,
                     receipt_repo="/home/fixture/code/agentkit-smoke")
        self.add_run("recent-tmp-suite", peak=8300, repo="acme",
                     receipt_repo="/home/fixture/.agentkit/tmp/suite-1/acme")

        # Usable recent real runs, including both inclusive window edges, NULL state, and
        # a collected run whose receipt is gone.
        self.add_run("edge-start", peak=200, finished=WINDOW_START,
                     receipt_repo="/home/fixture/code/acme")
        self.add_run("edge-now", peak=600, finished=NOW, state="fail",
                     receipt_repo="/home/fixture/code/acme")
        self.add_run("recent-null-state", peak=400, finished=NOW - 100, state=None,
                     receipt_repo="/home/fixture/code/acme")
        self.add_run("recent-no-receipt", peak=800, finished=NOW - 200)

        # Even on an un-recounted DB (user_version=0), peak reads must not take the writer lock,
        # both before and after ANALYZE populates index statistics.
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("PRAGMA user_version = 0")

        expected_opened = {
            "recent-tmp-suite", "edge-start", "edge-now", "recent-null-state", "recent-no-receipt",
        }
        expected_suite = expected_opened | {"recent-smoke"}
        for analyzed in (False, True):
            if analyzed:
                with closing(sqlite3.connect(history.path())) as db, db:
                    db.execute("ANALYZE")
            with self.subTest(analyzed=analyzed):
                before = history.path().read_bytes()
                peak, opened, suite_checked, writer_locks = self.read_with_probes()
                self.assertEqual(peak, 500.0)
                self.assertEqual(history.path().read_bytes(), before)
                self.assertEqual(writer_locks, [])
                self.assertEqual(len(opened), len(expected_opened))
                self.assertEqual(set(opened), expected_opened)
                self.assertEqual(len(suite_checked), len(expected_suite))
                self.assertEqual(set(suite_checked), expected_suite)

    def test_checkout_prices_resolve_the_runs_folder_once_per_sample(self):
        from test_capacity_select_paths import count_paths
        with patch.object(config, "RUNS"):
            del config.RUNS   # follow HOME as on an installed copy
            root = config.RUNS
            root.mkdir()
            for i in range(12):
                self.add_run(f"r{i}", peak=i + 1, receipt_repo="/work/acme")
            self.add_run("suite", peak=1000, receipt_repo="/work/.agentkit/tmp/acme")
            prices = history.PeakPrices()
            with count_paths() as made:
                self.assertEqual(history.recent_peak_rss_mb(prices), 6.5)
            self.assertEqual(len(prices.runs), 12)
            self.assertIn("/work/acme", prices)
            self.assertLessEqual(made.count(root), 1)
            with count_paths() as made:
                self.assertEqual(history.recent_peak_rss_mb(), 6.5)
            self.assertLessEqual(made.count(root), 1)
        self.write_receipt("suite", "/work/acme")
        self.assertEqual(history.recent_peak_rss_mb(prices), 7)
        self.assertEqual(set(prices.runs), {"suite"})

    def test_admission_prices_recent_runs_from_the_index_alone(self):
        checkout = "/work/acme"
        for i in range(4):
            self.add_run(f"r{i}", peak=100 + i, finished=WINDOW_START + i, receipt_repo=checkout)
        self.add_run("old", peak=900, finished=WINDOW_START - 1, receipt_repo=checkout)
        self.add_run("stopped", peak=800, state="stopped", receipt_repo=checkout)
        self.add_run("suite", peak=700, receipt_repo="/work/.agentkit/tmp/acme")

        def price_plan():
            plan = []

            class Reader(sqlite3.Connection):
                def execute(self, sql, *args):
                    rows = super().execute("EXPLAIN QUERY PLAN " + sql, *args)
                    plan.extend(row[3] for row in rows)
                    return super().execute(sql, *args)

            connect = sqlite3.connect
            by_repo = history.PeakPrices()
            with patch.object(sqlite3, "connect", lambda *a, **kw: connect(*a, factory=Reader, **kw)):
                self.assertEqual(history.recent_peak_rss_mb(by_repo), 101.5)
            self.assertEqual(by_repo, {checkout: 102})
            self.assertEqual(len(plan), 1)
            return plan[0]

        covering = "SEARCH runs USING COVERING INDEX measured_peaks (finished_at>? AND finished_at<?)"
        self.assertIn(covering, price_plan())
        with closing(sqlite3.connect(history.path())) as db:
            db.execute("DROP INDEX measured_peaks")
            db.execute("CREATE INDEX measured_peaks ON runs(finished_at) "
                       "WHERE finished_at IS NOT NULL AND peak_rss_mb > 0")
            before = db.execute("PRAGMA schema_version").fetchone()
            price_plan()
            self.assertEqual(db.execute("PRAGMA schema_version").fetchone(), before)

        history.update_run("r0", rounds_used=2)
        self.assertIn(covering, price_plan())

    def test_admission_skips_old_rows_as_the_archive_grows(self):
        self.add_run("edge", finished=WINDOW_START)
        connect = history._connect

        def measure():
            steps = []

            def track(**kw):
                db = connect(**kw)
                db.set_progress_handler(lambda: steps.append(1), 10)
                return db

            with patch.object(history, "_connect", side_effect=track):
                self.assertEqual(history.recent_peak_rss_mb(history.PeakPrices()), 512)
            return len(steps)

        with closing(sqlite3.connect(history.path())) as db:
            db.execute("ANALYZE")  # The planner may still know only that first row.
            counts = []
            for n in (100, 2000):
                with db:
                    db.executemany(
                        "INSERT INTO runs (run_id, finished_at, peak_rss_mb) VALUES (?, ?, ?)",
                        ((f"old-{n}-{i}", WINDOW_START - 1, 200) for i in range(n)))
                counts.append(measure())
            self.assertLessEqual(counts[1], 2 * counts[0], counts)

    def test_forecast_inputs_keep_starts_and_retries_with_their_checkout(self):
        a, b = "/home/fixture/team-a/acme", "/home/fixture/team-b/acme"
        for i in range(6):
            self.add_run(f"a-{i}", peak=600 + i, finished=NOW - 100 + i, receipt_repo=a)
        self.add_run("b", receipt_repo=b)
        self.add_run("unwanted", receipt_repo="/home/fixture/team-c/acme")
        # Vanished receipts still count towards N=17 and k=5.
        for i in range(9):
            self.add_run(f"gone-{i}")
        self.add_run("old", finished=WINDOW_START - 1, receipt_repo=b)
        self.add_run("stopped", state="stopped", receipt_repo=b)
        self.add_run("suite", receipt_repo="/home/fixture/.agentkit/tmp/suite-1/acme")
        self.add_run("unmeasured", peak=None, receipt_repo=b)
        self.add_run("running", finished=None, receipt_repo=b)

        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(launch_memory.SCHEMA)
            db.execute("UPDATE runs SET executor_start_mb=800, reviewer_start_mb=900")

            def launch(run, at, first, peak, baseline=100, role="executor", observed=1, boot="boot"):
                db.execute("INSERT INTO launch_memory VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (run, boot, at - 1, at * 10**9, observed, role, first, baseline, peak))

            # Launch order reverses finish order. The oldest finish still supplies launches.
            for i in range(6):
                launch(f"a-{i}", NOW - 200 - i, 1, 200 + i, role="reviewer" if i % 2 else "executor")
            for i in range(4):
                launch("a-0", NOW - 150 + i, 0, 110 + i)
            launch("a-0", NOW - 100, 0, 90, observed=3)
            launch("a-0", NOW - 100, 0, 151, role="reviewer", observed=2)
            launch("b", WINDOW_START, 1, 300)
            launch("b", NOW - 60, 0, 130)
            launch("b", WINDOW_START - 1, 1, 999)
            launch("b", NOW - 59, 0, 999)
            for run in ("old", "stopped", "suite", "unmeasured", "running", "gone-0", "unwanted"):
                launch(run, NOW - 120, 1, 999)
            for i, bad in enumerate((None, -1, 0, "bad", float("inf"))):
                launch("b", NOW - 110 + i, 1, bad)
                launch("b", NOW - 100 + i, 0, 110, baseline=bad)
                launch("b", NOW - 90 + i, 0, bad)
            launch("b", NOW - 80, 2, 999)
            launch("b", NOW - 79, 1, 999, role="merge")
            launch("b", NOW - 78, 1, 999, boot=" \t ")

        queries = []
        connect = history._connect

        def trace(*, readonly):
            self.assertTrue(readonly)
            db = connect(readonly=readonly)
            db.set_trace_callback(queries.append)
            return db

        prices = history.PeakPrices()
        with patch.object(history, "_connect", side_effect=trace) as opened, \
                patch.object(record, "saved_repo", wraps=record.saved_repo) as receipts:
            self.assertEqual(history.recent_peak_rss_mb(prices), 512)
            self.assertEqual(prices, {a: 604})
            self.assertEqual((prices.k, prices.since, prices.until), (5, WINDOW_START, NOW))
            self.assertEqual(set(prices.runs), {f"a-{i}" for i in range(6)} | {"b", "unwanted"})
            opened.assert_called_once_with(readonly=True)
            self.assertEqual(len(queries), 1)
            self.assertNotIn("launch_memory", queries[0])
            self.assertEqual(receipts.call_count, 18)
            receipts.reset_mock()
            self.write_receipt("b", a)
            with patch.object(history.time, "time", return_value=NOW + 86400):
                self.assertEqual(history.forecast_inputs(prices, {a, b}), {
                    a: ([205, 204, 203, 202, 201, 200], [10, 11, 12, 13, 51, 0]),
                    b: ([300], [30])})
            receipts.assert_not_called()
            self.assertEqual(len(queries), 2)
            self.assertIn("launch_memory", queries[1])

        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("DROP TABLE launch_memory")
            db.execute("DELETE FROM runs WHERE run_id='b'")
        self.assertEqual(history.recent_peak_rss_mb(prices), 512)
        self.assertNotIn("b", prices.runs)
        self.assertEqual(prices.k, 4)
        self.assertEqual(history.forecast_inputs(prices, {a}), {})
        history.path().unlink()
        self.assertEqual(history.forecast_inputs(prices, {a}), {})
        self.assertIsNone(history.recent_peak_rss_mb(prices))
        self.assertEqual(prices, {})
        self.assertEqual(prices.runs, {})
        self.assertFalse(history.path().exists())

    def test_trial_learns_past_the_first_window(self):
        repo = "/home/fixture/team-a/acme"
        sparse = "/home/fixture/team-b/acme"
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(launch_memory.SCHEMA)

        def add_measured(index, start_mb, growth_mb, *, checkout=repo, with_growth=True):
            run_id = f"{'a' if checkout == repo else 'b'}-{index:02d}"
            slot = NOW - 5000 + index * 20
            finished = slot + 10
            self.add_run(run_id, peak=500.0, finished=finished, receipt_repo=checkout)
            with closing(sqlite3.connect(history.path())) as db, db:
                db.execute("INSERT INTO launch_memory VALUES (?, 'boot', ?, ?, 1, 'executor', 1, 100, ?)",
                           (run_id, slot, (slot + 1) * 10**9, start_mb))
                if with_growth:
                    db.execute("INSERT INTO launch_memory VALUES (?, 'boot', ?, ?, 2, 'reviewer', 0, 100, ?)",
                               (run_id, slot, (slot + 2) * 10**9, 100 + growth_mb))

        def read_trial(checkout=repo):
            prices = history.PeakPrices()
            peak = history.recent_peak_rss_mb(prices)
            inputs = history.forecast_inputs(prices, {checkout})
            streams = inputs.get(checkout, ([], []))
            lifetime = prices.get(checkout, prices.global_peak)
            return prices, peak, memory_forecast.forecast(lifetime, prices.k, *streams)

        # Missing evidence before k=4 observations leaves both streams unknown.
        prices, peak, pair = read_trial()
        self.assertIsNone(peak)
        self.assertEqual(pair, (None, None))
        for i in range(1, 4):
            add_measured(i, 180, 20)
        prices, peak, pair = read_trial()
        self.assertEqual((peak, prices.k, pair), (500.0, 4, (None, None)))
        self.assertEqual(memory_forecast.project(prices, {"repo": repo}, 500.0, [])[:2], (500.0, (0, 0)))

        # Repeated low starts (180) and growth (20) from lifetime 500 keep falling across k=4..7.
        seen = {}
        prev_start = prev_growth = None
        for i in range(4, 38):
            add_measured(i, 180, 20)
            prices, _, (start, growth) = read_trial()
            seen[i] = (prices.k, start, growth)
            self.assertGreater(start, 180.0)
            self.assertGreater(growth, 20.0)
            if prev_start is not None:
                self.assertLess(start, prev_start)
                self.assertLess(growth, prev_growth)
            prev_start, prev_growth = start, growth

        self.assertEqual(seen[4], (4, 281.25, 171.875))
        self.assertEqual(seen[16][0], 4)
        self.assertLess(seen[16][1], 184.0)
        self.assertLess(seen[16][2], 25.0)
        self.assertEqual(seen[17][0], 5)
        self.assertLess(seen[17][1], seen[16][1])
        self.assertLess(seen[17][2], seen[16][2])
        self.assertEqual(seen[37][0], 7)
        self.assertLess(seen[37][1], seen[36][1])
        self.assertLess(seen[37][2], seen[36][2])
        self.assertLess(seen[37][1], 181.0)
        self.assertLess(seen[37][2], 21.0)

        # Repeated polls without new launches return identical estimates and never reread receipts.
        with patch.object(record, "saved_repo", wraps=record.saved_repo) as receipts:
            first_prices, _, first_pair = read_trial()
            receipt_reads = receipts.call_count
            again_inputs = history.forecast_inputs(first_prices, {repo})
            self.assertEqual(receipts.call_count, receipt_reads)
        self.assertEqual(memory_forecast.forecast(first_prices[repo], first_prices.k, *again_inputs[repo]),
                         first_pair)
        self.assertEqual(read_trial()[2], first_pair)
        self.assertEqual(memory_forecast.project(first_prices, {"repo": repo}, 500.0, [])[0], first_pair[0])

        # A new high startup observation raises startup immediately while growth keeps falling.
        add_measured(38, 350, 20)
        prices, _, (start_38, growth_38) = read_trial()
        self.assertEqual(start_38, 350.0)
        self.assertGreater(growth_38, 20.0)
        self.assertLess(growth_38, seen[37][2])

        # A new high growth observation raises growth immediately while startup steps back down.
        add_measured(39, 180, 140)
        prices, _, (start_39, growth_39) = read_trial()
        self.assertAlmostEqual(start_39, 350.0 - (350.0 - 180.0) / 7)
        self.assertEqual(growth_39, 140.0)

        # A reading still below the estimate keeps reducing it even when the newest quartile rises.
        add_measured(40, 250, 110)
        prices, _, (start_40, growth_40) = read_trial()
        self.assertGreaterEqual(start_40, 250.0)
        self.assertLess(start_40, start_39)
        self.assertGreaterEqual(growth_40, 110.0)
        self.assertLess(growth_40, growth_39)

        # Another checkout stays unknown until k launches per stream; missing table falls back cleanly.
        for i in range(1, 4):
            add_measured(i, 180, 0, checkout=sparse, with_growth=False)
        self.assertEqual(read_trial(sparse)[2], (None, None))
        for i in range(4, 8):
            add_measured(i, 180, 0, checkout=sparse, with_growth=i <= 6)
        sparse_start, sparse_growth = read_trial(sparse)[2]
        self.assertIsNotNone(sparse_start)
        self.assertIsNone(sparse_growth)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("DROP TABLE launch_memory")
        self.assertEqual(read_trial()[2], (None, None))

    def test_forecast_inputs_skip_damaged_text_without_losing_other_launches(self):
        repo = "/home/fixture/code/acme"
        self.add_run("good", receipt_repo=repo)
        prices = history.PeakPrices()
        history.recent_peak_rss_mb(prices)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(launch_memory.SCHEMA)
            for i, column in enumerate(("run_id", "boot", "slot_started_at", "baseline_mb", "peak_mb")):
                db.execute("INSERT INTO launch_memory VALUES ('good', 'boot', ?, ?, ?, 'executor', 1, 50, 999)",
                           (NOW - 120, (NOW - 100) * 10**9, i))
                db.execute(f"UPDATE launch_memory SET {column}=CAST(X'FF' AS TEXT) WHERE observed_ns=?", (i,))
            db.execute("INSERT INTO launch_memory VALUES ('good', 'boot', ?, ?, 9, 'executor', 1, 50, 200)",
                       (NOW - 120, (NOW - 90) * 10**9))
        self.assertEqual(history.forecast_inputs(prices, {repo}), {repo: ([200], [])})

    def test_forecast_inputs_compare_nanosecond_stamps_to_exact_seconds(self):
        repo = "/home/fixture/code/acme"
        start = 1_800_000_000
        # Both fractions are exact in seconds but round in opposite directions at nanosecond scale.
        self.add_run("first", finished=start + 2.125, receipt_repo=repo)
        self.add_run("last", finished=start + 3.375, receipt_repo=repo)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(launch_memory.SCHEMA)
            for run, slot, offset, peak in (
                    ("first", 0, 375_000_000, 200),
                    ("first", 1.375, 1_375_000_000, 210),
                    ("first", 2, 2_125_000_000, 220),
                    ("last", 3, 3_375_000_001, 999)):
                db.execute("INSERT INTO launch_memory VALUES (?, 'boot', ?, ?, 1, 'executor', 1, 50, ?)",
                           (run, start + slot, start * 10**9 + offset, peak))
        prices = history.PeakPrices()
        with patch.object(history.time, "time", return_value=start + 7 * 86400 + .375):
            history.recent_peak_rss_mb(prices)
        self.assertEqual(history.forecast_inputs(prices, {repo}), {repo: ([200, 210, 220], [])})

    def test_corrected_recent_receipt_counts_immediately(self):
        self.add_run("real-1", peak=200.0, receipt_repo="/home/fixture/code/acme")
        self.add_run("real-2", peak=400.0, receipt_repo="/home/fixture/code/acme")
        self.add_run("flip", peak=1000.0,
                     receipt_repo="/home/fixture/.agentkit/tmp/suite-2/acme")

        self.assertEqual(history.recent_peak_rss_mb(), 300.0)

        self.write_receipt("flip", "/home/fixture/code/acme")
        self.assertEqual(history.recent_peak_rss_mb(), 400.0)

        self.write_receipt("flip", "/home/fixture/.agentkit/tmp/suite-2/acme")
        self.assertEqual(history.recent_peak_rss_mb(), 300.0)

    def test_missing_malformed_or_empty_history_returns_none_without_locking(self):
        # Only excluded rows -> None.
        self.add_run("old-only", peak=512.0, finished=WINDOW_START - 1,
                     receipt_repo="/home/fixture/code/acme")
        self.add_run("stopped-only", peak=512.0, state="stopped")
        self.add_run("zero-only", peak=0)
        peak, opened, suite_checked, writer_locks = self.read_with_probes()
        self.assertIsNone(peak)
        self.assertEqual(opened, [])
        self.assertEqual(suite_checked, [])
        self.assertEqual(writer_locks, [])

        # Missing database -> None and does not create a file.
        history.path().unlink()
        peak, _, _, writer_locks = self.read_with_probes()
        self.assertIsNone(peak)
        self.assertEqual(writer_locks, [])
        self.assertFalse(history.path().exists())

        # Malformed database -> None.
        history.path().write_text("not a sqlite database")
        peak, _, _, writer_locks = self.read_with_probes()
        self.assertIsNone(peak)
        self.assertEqual(writer_locks, [])

        # Valid SQLite file missing the runs table -> None.
        history.path().unlink()
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("CREATE TABLE other (x INTEGER)")
        peak, _, _, writer_locks = self.read_with_probes()
        self.assertIsNone(peak)
        self.assertEqual(writer_locks, [])


if __name__ == "__main__":
    unittest.main()
