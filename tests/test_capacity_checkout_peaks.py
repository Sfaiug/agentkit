"""Recent peak RSS read also prices each well-sampled checkout in one pass."""

from contextlib import closing
from pathlib import Path
import sqlite3
from statistics import median
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, history, record  # noqa: E402
from agentkit.memory_forecast import forecast  # noqa: E402

NOW = 20 * 86400
WINDOW_START = NOW - 7 * 86400
TEAM_A = "/home/fixture/team-a/acme"
TEAM_B = "/home/fixture/team-b/acme"
SUITE_PATH = "/home/fixture/.agentkit/tmp/suite-1/acme"


class CapacityCheckoutPeaks(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(
            tempfile.TemporaryDirectory(prefix=".ak-test-checkout-peaks-", dir=REPO)))
        for name in ("HOME", "RUNS"):
            target = self.root / name.lower()
            target.mkdir()
            self.enterContext(patch.object(config, name, target))
        self.enterContext(patch.object(history.time, "time", return_value=NOW))
        with closing(history._connect()) as db:
            self.assertIn("finished_runs_by_repo", {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='index'")})

    def _sql(self, query, params=()):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(query, params)

    def write_receipt(self, run_id, repo_path=None, *, raw=None):
        run_dir = config.RUNS / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        if raw is not None:
            (run_dir / "run.json").write_text(raw)
        else:
            record.save_state(run_dir, {"run_id": run_id, "repo": repo_path})

    def add_run(self, run_id, *, peak=512.0, finished=NOW - 60, state="pass",
                repo="acme", receipt_repo=None, raw_receipt=None):
        self._sql("INSERT INTO runs (run_id, repo, final_state, finished_at, peak_rss_mb) "
                  "VALUES (?, ?, ?, ?, ?)", (run_id, repo, state, finished, peak))
        if raw_receipt is not None or receipt_repo is not None:
            self.write_receipt(run_id, receipt_repo, raw=raw_receipt)
        return peak

    def check(self, expected_median, expected_prices):
        prices = {}
        peak = history.recent_peak_rss_mb(prices)
        self.assertEqual(peak, expected_median)
        self.assertEqual(peak, history.recent_peak_rss_mb())
        self.assertEqual(prices, expected_prices)

    def test_startup_and_later_growth_adjust_separately(self):
        starts = [180] * 4
        growth = [20] * 3
        self.assertEqual(forecast(500, 4, [], []), (None, None))
        self.assertEqual(forecast(500, 4, starts, growth), (281.25, None))
        self.assertEqual(forecast(500, 4, starts + [700], growth + [0]), (700, 166.875))

        early = [700, 180, 180, 180]
        late = early[::-1]
        self.assertEqual(forecast(500, 4, early, late), (399.375, 700))
        self.assertEqual(forecast(500, 4, late, early), (700, 399.375))

        # At k=5 the fourth value by rank (300) acts as a lower bound without repricing earlier steps.
        self.assertEqual(forecast(400, 5, [350, 300, 200, 250, 100], starts), (300, None))
        for seq_s, seq_g, next_k in (([180] * 14 + [185, 180, 183], [20] * 14 + [28, 20, 25], 5),
                                     ([180] * 4 + [260, 250], [20] * 4 + [140, 130], 4)):
            prev = forecast(500, 4, seq_s[:-1], seq_g[:-1])
            curr = forecast(500, next_k, seq_s, seq_g)
            for reading, now, old in zip((seq_s[-1], seq_g[-1]), curr, prev):
                self.assertLessEqual(reading, now)
                self.assertLess(now, old)

        invalid = [None, True, False, "700", -1, float("nan"), float("inf"), float("-inf")]
        for lifetime in [0, *invalid]:
            with self.subTest(lifetime=lifetime):
                self.assertEqual(forecast(lifetime, 4, starts, late), (None, None))
        for bad_k in (0, -1, True, 4.0):
            with self.subTest(k=bad_k):
                self.assertEqual(forecast(500, bad_k, starts, late), (None, None))
        self.assertEqual(forecast(500, 4, [0] + growth + invalid, growth + invalid), (None, None))
        noisy = [9000, 180, *invalid, 180, 180, 180]
        self.assertEqual(forecast(500, 4, noisy + [0], noisy), (2970.703125, 2970.703125))
        self.assertEqual(forecast(500, 4, [], [0] * 4), (None, 158.203125))
        sixteen = forecast(500, 4, [180] * 16, [0] * 16)
        seventeen = forecast(500, 5, [180] * 17, [0] * 17)
        self.assertAlmostEqual(seventeen[0], sixteen[0] - (sixteen[0] - 180) / 5)
        self.assertAlmostEqual(seventeen[1], sixteen[1] * 4 / 5)

        largest = sys.float_info.max
        self.assertEqual(forecast(largest, 4, [largest] * 4, [largest] * 4), (largest, largest))

    def test_same_basename_checkouts_stay_separate_and_median_stays_intact(self):
        peaks = [self.add_run(f"a-{i}", peak=p, finished=NOW - 100 + i, receipt_repo=TEAM_A)
                 for i, p in enumerate((100.0, 200.0, 300.0, 400.0))]
        peaks += [self.add_run(f"b-{i}", peak=p, finished=NOW - 100 + i, receipt_repo=TEAM_B)
                  for i, p in enumerate((700.0, 800.0, 900.0, 1000.0))]
        # Two checkouts sharing basename "beta", 2 runs each: never merged to reach k=4.
        for tag, path in (("c", "/home/fixture/team-c/beta"), ("d", "/home/fixture/team-d/beta")):
            peaks += [self.add_run(f"{tag}-{i}", peak=500.0 + i, finished=NOW - 50 + i,
                                   repo="beta", receipt_repo=path) for i in range(2)]
        self.check(median(peaks), {TEAM_A: 300.0, TEAM_B: 900.0})

    def test_recent_window_tracks_changes_and_grows_with_sqrt_n(self):
        # N=25 -> k=max(4, ceil(sqrt(25)))=5, nearest-rank ceil(3*5/4)=4th of 5.
        peaks = [self.add_run(f"old-{i:02d}", peak=2000.0, finished=NOW - 5000 + i,
                              receipt_repo=TEAM_A) for i in range(15)]
        peaks += [self.add_run(f"new-{i}", peak=p, finished=NOW - 500 + i * 10, receipt_repo=TEAM_A)
                  for i, p in enumerate((100.0, 500.0, 300.0, 400.0, 200.0))]
        peaks += [self.add_run(f"b-{i}", peak=p, finished=NOW - 400 + i * 10, receipt_repo=TEAM_B)
                  for i, p in enumerate((300.0, 700.0, 400.0, 600.0, 500.0))]
        self.check(median(peaks), {TEAM_A: 400.0, TEAM_B: 600.0})

        # 26th qualifying run (vanished receipt) raises k to 6, rank to 5th of 6:
        # TEAM_A pulls in one older 2000.0 peak and TEAM_B (5 < 6) drops out.
        peaks.append(self.add_run("vanished-26", peak=150.0, finished=NOW - 10))
        self.check(median(peaks), {TEAM_A: 500.0})

        # Rewriting two recent receipts to suite paths updates the next call immediately (no cache).
        self.write_receipt("new-1", SUITE_PATH)
        self.write_receipt("new-3", SUITE_PATH)
        peaks.remove(500.0)
        peaks.remove(400.0)
        self.check(median(peaks), {TEAM_A: 2000.0, TEAM_B: 600.0})

    def test_ties_break_by_run_id_descending_after_finished_at(self):
        # Strictly newest run has smallest run_id; 4 older runs share finished_at.
        runs_a = [("run-0", NOW - 5, 800.0), ("run-1", NOW - 10, 100.0), ("run-2", NOW - 10, 200.0),
                  ("run-3", NOW - 10, 500.0), ("run-4", NOW - 10, 600.0)]
        runs_b = [(f"tie-{c}", NOW - 20, p) for c, p in zip("abcde", (100, 200, 500, 600, 700))]
        peaks = [self.add_run(rid, peak=p, finished=fin, receipt_repo=TEAM_A)
                 for rid, fin, p in runs_a]
        peaks += [self.add_run(rid, peak=p, finished=fin, receipt_repo=TEAM_B)
                  for rid, fin, p in runs_b]
        self.check(median(peaks), {TEAM_A: 600.0, TEAM_B: 600.0})

    def test_few_samples_vanished_receipts_and_malformed_paths(self):
        peaks = [self.add_run(f"a-{i}", peak=p, finished=NOW - 100 + i, receipt_repo=TEAM_A)
                 for i, p in enumerate((100.0, 200.0, 300.0))]
        self.check(200.0, {})
        peaks.append(self.add_run("a-3", peak=400.0, finished=NOW - 90, receipt_repo=TEAM_A))
        self.check(250.0, {TEAM_A: 300.0})

        # 13 unidentifiable, malformed or missing paths stay in N (17 -> k=5) and median,
        # pushing TEAM_A (4 < 5) out while none of those paths enter the map.
        bad = [("vanished", None, None), ("broken-json", None, "{"), ("missing-key", None, "{}"),
               ("null-repo", None, '{"repo": null}'), ("list-repo", ["acme"], None),
               ("int-repo", 123, None), ("empty", "", None), ("spaces", "   ", None),
               ("rel-name", "acme", None), ("rel-dot", "./acme", None), ("root", "/", None),
               ("dotdot", "/..", None), ("nul", "/home/fixture/code/acme\0evil", None)]
        for i, (name, receipt_repo, raw) in enumerate(bad):
            peaks.append(self.add_run(name, peak=1000.0 + i * 10, finished=NOW - 80 + i,
                                      receipt_repo=receipt_repo, raw_receipt=raw))
        self.check(median(peaks), {})

        peaks.append(self.add_run("a-4", peak=500.0, finished=NOW - 5, receipt_repo=TEAM_A))
        self.check(median(peaks), {TEAM_A: 400.0})

    def test_space_named_checkout_priced_and_repeated_malformed_paths_excluded(self):
        # Each path gets 7 runs (N=42 -> k=7, rank=6th of 7) so any accepted malformed path prices.
        space_repo = "/home/fixture/team-a/   "
        peaks = [self.add_run(f"space-{i}", peak=100.0 * (i + 1), finished=NOW - 20 + i,
                              receipt_repo=space_repo) for i in range(7)]
        for tag, path in (("surrogate", "/home/fixture/code/acme\ud800"),
                          ("nul", "/home/fixture/code/acme\0evil"),
                          ("rel", "acme"), ("root", "/"), ("dotdot", "/..")):
            peaks += [self.add_run(f"{tag}-{i}", peak=900.0 + i, finished=NOW - 10 + i,
                                   receipt_repo=path) for i in range(7)]
        self.check(median(peaks), {space_repo: 600.0})

    def test_excludes_legacy_suite_old_and_bad_rows_with_one_read_and_no_second_pass(self):
        for i in range(10):
            self.add_run(f"old-{i}", peak=9000 + i, finished=WINDOW_START - 3600 - i,
                         receipt_repo=TEAM_A)
        for name, kw in (("old-edge", {"peak": 9500, "finished": WINDOW_START - 1}),
                         ("future-edge", {"peak": 9800, "finished": NOW + 1}),
                         ("running", {"peak": 9900, "finished": None, "state": "running"}),
                         ("text-fin", {"peak": 9950, "finished": "bad"}),
                         ("stopped", {"peak": 8000, "state": "stopped"}),
                         ("unknown", {"peak": 8100, "state": history.UNKNOWN})):
            self.add_run(name, receipt_repo=TEAM_A, **kw)
        for name, peak in (("none", None), ("zero", 0), ("neg", -5.0), ("inf", float("inf")),
                           ("ninf", float("-inf")), ("nan", float("nan")),
                           ("text", "bad"), ("blob", b"raw")):
            self.add_run(f"bad-{name}", peak=peak, receipt_repo=TEAM_A)
        for i in range(5):
            self.add_run(f"smoke-{i}", peak=8200 + i, repo=history.SANDBOX_REPO,
                         receipt_repo="/home/fixture/code/agentkit-smoke")
            self.add_run(f"legacy-suite-{i}", peak=8300 + i, repo="acme", receipt_repo=SUITE_PATH)

        self.add_run("a-start", peak=200.0, finished=WINDOW_START, receipt_repo=TEAM_A)
        self.add_run("a-fail", peak=400.0, finished=NOW - 100, state="fail", receipt_repo=TEAM_A)
        self.add_run("a-null", peak=600.0, finished=NOW - 50, state=None, receipt_repo=TEAM_A)
        self.add_run("a-now", peak=800.0, finished=NOW, receipt_repo=TEAM_A)
        self.add_run("vanished", peak=1000.0, finished=NOW - 20)
        self._sql("PRAGMA user_version = 0")

        expected_opened = {f"legacy-suite-{i}" for i in range(5)} | {
            "a-start", "a-fail", "a-null", "a-now", "vanished"}
        for analyzed in (False, True):
            if analyzed:
                self._sql("ANALYZE")
            with self.subTest(analyzed=analyzed):
                before = history.path().read_bytes()
                opened, connects, queries, locks = [], [], [], []
                real_saved_repo, real_connect = record.saved_repo, history._connect

                def track_saved_repo(run_dir):
                    opened.append(Path(run_dir).name)
                    return real_saved_repo(run_dir)

                def track_connect(*args, **kwargs):
                    conn = real_connect(*args, **kwargs)
                    conn.set_trace_callback(queries.append)
                    connects.append(kwargs)
                    return conn

                prices = {"stale": 1.0}
                with patch.object(record, "saved_repo", side_effect=track_saved_repo), \
                        patch.object(record, "run_paths", side_effect=AssertionError), \
                        patch.object(history, "_connect", side_effect=track_connect), \
                        patch.object(history, "Path", wraps=Path) as paths, \
                        patch.object(history, "_writing", side_effect=locks.append), \
                        patch.object(history.waiter, "writing", side_effect=locks.append):
                    peak = history.recent_peak_rss_mb(prices)

                self.assertEqual(peak, 600.0)
                self.assertEqual(peak, history.recent_peak_rss_mb())
                self.assertEqual(prices, {TEAM_A: 600.0})
                self.assertEqual(connects, [{"readonly": True}])
                self.assertEqual(len(queries), 1)
                self.assertEqual(len(opened), len(expected_opened))
                self.assertEqual(set(opened), expected_opened)
                self.assertEqual(locks, [])
                self.assertEqual(history.path().read_bytes(), before)
                self.assertFalse({"acme", TEAM_A} & {c.args[0] for c in paths.call_args_list})

    def test_missing_malformed_or_empty_history_leaves_map_empty_without_locking(self):
        self.add_run("old-only", peak=512.0, finished=WINDOW_START - 1, receipt_repo=TEAM_A)
        self.add_run("stopped-only", peak=512.0, state="stopped", receipt_repo=TEAM_A)

        def other_table():
            history.path().unlink()
            self._sql("CREATE TABLE other (x INTEGER)")

        for label, prepare in (("excluded-only", lambda: None),
                               ("missing-db", lambda: history.path().unlink()),
                               ("malformed-db", lambda: history.path().write_text("not sqlite")),
                               ("missing-table", other_table)):
            with self.subTest(case=label):
                prepare()
                prices, locks = {"stale": 1.0}, []
                with patch.object(history, "_writing", side_effect=locks.append), \
                        patch.object(history.waiter, "writing", side_effect=locks.append):
                    self.assertIsNone(history.recent_peak_rss_mb(prices))
                self.assertEqual(prices, {})
                self.assertEqual(locks, [])
                if label == "missing-db":
                    self.assertFalse(history.path().exists())


if __name__ == "__main__":
    unittest.main()
