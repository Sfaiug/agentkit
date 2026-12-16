"""Per-run delivery times in the last day of `ak run status --tests`."""

import json, sqlite3, unittest
from unittest.mock import patch

from test_delivery_landing_report import LandingFixture
from agentkit import deliver, delivery_intervals, history, landing_report


class DeliveryTimeRows(LandingFixture):
    def test_final_passing_check_per_run_at_both_widths(self):
        t, line = self.now - 600, self.line()
        other = deliver.merge_lock_path(str(self.home.root / "remotes/other/widgets.git"), "origin/main").name
        with self.connect() as db:
            db.executescript("""
                ALTER TABLE runs ADD COLUMN live_at REAL;
                ALTER TABLE runs ADD COLUMN merge_observed_at REAL;
                CREATE TABLE reviews (run_id TEXT, approved_at REAL, reviewed_head_sha TEXT);
            """)
            # Twenty measured runs distinguish both nearest ranks from the maximum.
            members = ["context"]
            for i in range(1, 21):
                run = f"run-{i}"
                members.append(run)
                merged = t + 9 + i if i <= 2 else None
                db.execute("INSERT INTO runs VALUES (?, 'widgets', ?, ?)", (run, t + 10 + 2 * i, merged))
                db.executemany("INSERT INTO reviews VALUES (?, ?, ?)",
                               [(run, t - 40, "a" * 40), (run, t - i, "b" * 40)])
            self.add_dec(db, line, "run-20", members='["run-20"]', start=t - 30, end=t - 25)
            self.add_dec(db, line, "run-20", members=json.dumps(members), batch=20, start=t, end=t + 10)
            db.execute("UPDATE runs SET merge_observed_at=? WHERE run_id='fix-b'", (t + 10,))
            self.add_dec(db, line, "fix-b", members='["fix-b"]', start=t, end=t + 10, outcome="over")
            self.add_dec(db, line, start=t, end=t + 30, outcome="fail")
            self.add_dec(db, other, "fix-other", members='["fix-other"]', start=t, end=t + 10)
            self.add_dec(db, line, start=t - 86400, end=t - 86390)
        for width in (40, 120):
            out = self.run_cli(columns=width)
            self.assertTrue(all(len(row) <= width and row == row.rstrip() for row in out.splitlines()), out)
            self.assertIn("first timed approval → recorded live" + ("\n  " if width == 40 else "  ") + "median", out)
            flat = " ".join(out.split())
            for row in (
                    "4 completed (2 pass, 1 fail, 1 over (known target))",
                    "covered runs 21 distinct runs, 1 without a recorded live time",
                    "per run Final passing full check (pass or over). Intervals overlap.",
                    "first timed approval → recorded live median 1m 11s, p90 1m 26s, p95 1m 28s, max 1m 30s (n=20/21; 1 unknown)",
                    "last timed approval → check start median 10s, p90 18s, p95 19s, max 20s (n=20/21; 1 unknown)",
                    "check end → observed merge median 0.0s, p90 1.0s, p95 1.0s, max 1.0s (n=3/21; 18 unknown)",
                    "observed merge → recorded live median 2.5s, p90 3.0s, p95 3.0s, max 3.0s (n=2/21; 19 unknown)",
                    "check end → recorded live median 21s, p90 36s, p95 38s, max 40s (n=20/21; 1 unknown)"):
                self.assertIn(row, flat)

    def test_legacy_live_without_observed_merges(self):
        t = self.now - 600
        with self.connect() as db:
            db.execute("ALTER TABLE runs ADD COLUMN live_at REAL")
            db.execute("ALTER TABLE runs ADD COLUMN finished_at REAL")
            db.execute("UPDATE runs SET finished_at=?", (t + 15,))
            db.execute("UPDATE runs SET live_at=? WHERE run_id='fix-a'", (t + 34,))
            self.add_dec(db, self.line(), members='["fix-a","fix-b"]', batch=2, start=t, end=t + 10)
        flat = " ".join(self.run_cli(columns=40).split())
        for label in ("first timed approval → recorded live", "last timed approval → check start",
                      "check end → observed merge", "observed merge → recorded live"):
            self.assertIn(f"{label} n=0/2; 2 unknown", flat)
        self.assertIn("check end → recorded live median 24s, p90 24s, p95 24s, max 24s (n=1/2; 1 unknown)", flat)

    def test_unavailable_optional_read_keeps_the_same_landing_snapshot(self):
        t, line = self.now - 600, self.line()
        with self.connect() as db:
            self.add_dec(db, line, start=t, end=t + 10)

        def unavailable(db, *window):
            self.assertTrue(db.in_transaction)
            self.assertEqual(window, (line, self.now - 86400, self.now))
            raise sqlite3.OperationalError("read refused")

        with patch.object(history, "path", return_value=self.db):
            with patch.object(landing_report, "retries", wraps=landing_report.retries) as retries, \
                    patch.object(delivery_intervals, "samples", side_effect=unavailable) as samples:
                rows = landing_report.render(self.rig.path, 120, self.now)
                db, window = retries.call_args.args
                samples.assert_called_once_with(db, *window)
            with patch.object(delivery_intervals, "samples", return_value=[]):
                self.assertEqual(rows, landing_report.render(self.rig.path, 120, self.now))
        self.assertIn("1 completed", " ".join(rows))
        self.assertNotIn("covered runs", " ".join(rows))


if __name__ == "__main__":
    unittest.main()
