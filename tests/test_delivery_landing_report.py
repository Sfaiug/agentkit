"""`ak run status --tests` shows this checkout's last 24h of landing checks and retry waits."""

import os, sqlite3, sys, time, unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from agentkit import deliver, history, landing_history, landing_report
from fixtures.akbin import Home
from fixtures.gitrig import Rig

SCHEMA = landing_history.SCHEMA + """; CREATE TABLE runs (run_id TEXT, repo TEXT);
CREATE TABLE checks (run_id TEXT, kind TEXT, tree TEXT, command TEXT, requested_at REAL,
                     started_at REAL, finished_at REAL, narrow INTEGER, rerun INTEGER, exit INTEGER);
CREATE INDEX checks_run_id ON checks(run_id);
CREATE TABLE test_reds (run_id TEXT, round INTEGER, kind TEXT, tree TEXT, test TEXT, flaky INTEGER, at REAL);"""


class LandingFixture(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(Home())
        self.rig = Rig(self.home)
        self.rig.git("config", "ak.repository", "0123456789ab")
        self.home.write(".agentkit/state/test-times-0123456789ab.json", {"tests/test_slow.py": 200, "tests/test_ok.py": 5})
        self.db, self.now = self.home.path / ".agentkit/history.db", time.time()
        with self.connect() as db:
            db.executescript(SCHEMA)
            db.executemany("INSERT INTO runs VALUES (?, ?)", [("fix-a", "widgets"), ("fix-b", "widgets"), ("fix-other", "widgets")])

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.db)) as db:
            yield db
            db.commit()

    def line(self, target="origin/main"):
        return deliver.merge_lock_path(self.rig.git("remote", "get-url", "origin"), target).name

    def run_cli(self, cwd=None, columns=120):
        done = self.home.ak("run", "status", "--tests", cwd=cwd or self.rig.path, env={"COLUMNS": str(columns)})
        self.assertEqual(done.code, 0, done.err)
        return done.out

    def add_check(self, db, run="fix-a", tree="h1", kind="landing", cmd="AK_SHARD=1/8 suite",
                  req=None, start=None, end=None, narrow=0, rerun=0):
        return db.execute("INSERT INTO checks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
                          (run, kind, tree, cmd, req, start, end, narrow, rerun)).lastrowid

    def add_dec(self, db, line, run="fix-a", head="h1", members='["fix-a"]', batch=1,
                decision="check", start=None, end=None, outcome="pass", after=0, through=0):
        db.execute("INSERT INTO landing_decisions VALUES (?, ?, 'tree', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (line, run, head, members, batch, decision, start, end, outcome, after, through))


class LandingReport(LandingFixture):
    def test_after_merge_only_counts_batches_on_this_line_in_the_last_day(self):
        t, line = self.now - 600, self.line()
        with self.connect() as db:
            for start, end, outcome, batch in (
                    (t, t + 120, "pass", 4), (t, t + 240, "fail", 5),
                    ("bad", t + 30, "fail", 0), (t, None, None, 6), (t, t + 60, None, 7),
                    (t - 86400, t - 86300, "pass", 500), (t, t + 86400, "fail", 500)):
                self.add_dec(db, line, decision="behind", start=start, end=end, outcome=outcome, batch=batch)
            self.add_dec(db, self.line("origin/elsewhere"), decision="behind", start=t, end=t + 10, batch=500)
        for width in (40, 120):
            out = self.run_cli(columns=width)
            self.assertTrue(all(len(row) <= width and row == row.rstrip() for row in out.splitlines()), out)
            flat = " ".join(out.split())
            self.assertIn("Landing (last 24h) origin/main after merge 3 completed (1 pass, 2 fail); "
                          "2 lacking outcome elapsed median 3m, p90 4m (n=2/3; 1 unknown) "
                          "batch size 9 attempts covered, median 4.5, max 5 (n=2/3; 1 unknown)", flat)
            self.assertIn("tests/test_slow.py", flat)
            self.assertNotIn("\nretries", out)
            for text in ("0 completed", "covered runs"):
                self.assertNotIn(text, flat)

    def test_before_and_after_merge_keep_separate_samples_retries_and_covered_runs(self):
        t, line = self.now - 600, self.line()
        with self.connect() as db:
            self.add_dec(db, line, start=t, end=t + 10, outcome="over")
            row = self.add_check(db, "fix-b", narrow=1, rerun=1, req=t, start=t + 120)
            self.add_dec(db, line, "fix-b", members='["fix-b","fix-other"]', batch=2, decision="behind",
                         start=t, end=t + 180, through=row)
            self.add_dec(db, line, decision="probe", start=t)
        flat = " ".join(self.run_cli().split())
        self.assertIn("before merge 1 completed (0 pass, 0 fail, 1 over (known target)) "
                      "elapsed median 10s, p90 10s (n=1) batch size 1 attempt covered, median 1, max 1 (n=1) "
                      "retries 0 recorded", flat)
        self.assertIn("after merge 1 completed (1 pass, 0 fail) elapsed median 3m, p90 3m (n=1) "
                      "batch size 2 attempts covered, median 2, max 2 (n=1) other 1 probe", flat)
        self.assertIn("covered runs 1 distinct run, 1 without a recorded live time "
                      "per run Final passing check before merge (pass or over)", flat)

    def test_unresolved_after_merge_without_completed_checks(self):
        t, line = self.now - 600, self.line()
        with self.connect() as db:
            for outcome, end in (("short", t + 2), ("pass", "bad"), ("over", t + 3), (None, None)):
                self.add_dec(db, line, decision="behind", start=t, end=end, outcome=outcome)
        flat = " ".join(self.run_cli(columns=40).split())
        self.assertIn("after merge 0 completed; 1 short (out of memory); 2 lacking outcome; "
                      "1 unknown completion time", flat)

    def test_shared_batch_interleaving_other_branch_nested_widths_and_readonly(self):
        self.rig.git("checkout", "-q", "-b", "release"); self.rig.git("push", "-q", "-u", "origin", "release")
        self.rig.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/release")
        other = deliver.merge_lock_path(str(self.home.root / "remotes/other/widgets.git"), "origin/release").name
        t, rel, main = self.now - 5000, self.line("origin/release"), self.line()
        with self.connect() as db:
            after = self.add_check(db, cmd="AK_SHARD=1/2 suite", start=t - 200, end=t - 100)
            self.add_check(db, cmd="AK_SHARD=2/2 suite", start=t - 200, end=t - 180)
            for i in range(1, 9): self.add_check(db, cmd=f"AK_SHARD={i}/8 suite", start=t, end=t + 30)
            self.add_check(db, "fix-other", narrow=1, rerun=1, req=t, start=t + 500)
            self.add_check(db, kind="chosen", narrow=1, rerun=1, req=t, start=t + 500)
            th1 = self.add_check(db, narrow=1, rerun=1, req=t, start=t + 3720, end=t + 3724)
            # Shared batch of 3 with 4 members (prefix ignored); 61m elapsed, 62m retry wait (not 4s runtime)
            self.add_dec(db, rel, members='["fix-prev","fix-a","fix-b","fix-c"]', batch=3, start=t, end=t + 3660, after=after, through=th1)
            self.add_check(db, "fix-b", "h2", narrow=1, rerun=1, req=t, start=t + 4, end=t + 5)
            th2 = self.add_check(db, "fix-b", "h2", narrow=1, rerun=1, req=t + 10, start=t + 9)
            self.add_dec(db, rel, "fix-b", "h2", start=t + 10, end=t + 55, outcome="fail", after=th1, through=th2)
            self.add_dec(db, rel, batch=2, start=t, end=t + 300, outcome="over", after=th2, through=th2)
            for s, e, o in ((t, t + 120, "short"), (t + 20, None, None), (t + 30, t + 40, None),
                            (None, t + 10, None), ("bad", t + 20, None), (t + 40, "bad", "pass"), (t + 50, "bad", "short")):
                self.add_dec(db, rel, start=s, end=e, outcome=o)
            for kind in ("probe", "narrow", "narrow", "hold"):
                self.add_dec(db, rel, decision=kind, start=t, end=t + 5, outcome=None)
            for other_line, at in ((main, t), (other, t), (rel, self.now - 100000)):
                self.add_dec(db, other_line, batch=9, start=at, end=at + 9999, outcome="fail")
        nested = self.rig.path / "src/sub"; nested.mkdir(parents=True)
        self.rig.git("config", "remote.origin.uploadpack", str(self.home.refuse("upload-pack")))
        before, outs = self.home.tree(), {cols: self.run_cli(nested, columns=cols) for cols in (120, 40)}
        self.assertEqual(self.home.tree(), before)
        self.assertEqual(self.home.calls("gh") + self.home.calls("ssh") + self.home.calls("upload-pack"), [])
        for cols, out in outs.items():
            self.assertTrue(all(len(l) <= cols and l == l.rstrip() for l in out.splitlines()), out)
            flat = " ".join(out.split())
            self.assertLess(flat.index("Landing (last 24h) origin/release"), flat.index("tests/test_slow.py"))
            tail = " 0 0 0 split" if cols == 120 else " 0 flakes 0 catches 0 main red split"
            for text in ("3 completed (1 pass, 1 fail, 1 over (known target)); 2 short (out of memory); "
                         "2 lacking outcome; 2 unknown completion time",
                         "median 5m, p90 1h 1m (n=3)", "6 attempts covered, median 2, max 3 (n=3)",
                         "3 recorded; wait median 31m 2s, p90 1h 2m (n=2/3; 1 unknown)",
                         "1 probe, 2 narrow, 1 hold", "tests/test_slow.py 200.0s" + tail):
                self.assertIn(text, flat)
            self.assertNotIn("running", flat.lower())

    def test_bad_times_zero_vs_unavailable_retries_snapshot_and_absent_or_unencodable(self):
        t, line = self.now - 600, self.line()
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            self.add_check(db, cmd="AK_SHARD=1/2 suite", start=t, end="soon")
            for req in (t, -1e308, -1e308):
                row = self.add_check(db, narrow=1, rerun=1, req=req, start=t + 4, end=t + 5)
            self.add_dec(db, line, batch=0, start=-1e308, end=t + 5, through=row)
            self.add_dec(db, line, batch=0, start=-1e308, end=t + 6)
        flat = " ".join(self.run_cli().split())
        for text in ("Landing (last 24h) origin/main", "elapsed unknown (n=0/2)", "batch size unknown (n=0/2)",
                     "3 recorded; wait median 4.0s, p90 4.0s (n=1/3; 2 unknown)", "tests/test_slow.py"):
            self.assertIn(text, flat)
        real = landing_report.retries
        def race(db, window):
            self.assertTrue(db.in_transaction)
            with self.connect() as w: w.execute("DELETE FROM checks")
            return real(db, window)
        with patch.object(history, "path", return_value=self.db), patch.object(landing_report, "retries", race):
            self.assertIn("3 recorded", " ".join(landing_report.render(self.rig.path, 120, self.now)))
        self.assertIn("retries 0 recorded", " ".join(self.run_cli().split()))
        with self.connect() as db: db.execute("DROP INDEX checks_run_id")
        self.assertIn("retries unavailable", " ".join(self.run_cli().split()))
        zw = "release\u200b-candidate"
        self.rig.git("branch", zw); self.rig.git("push", "-q", "origin", zw)
        self.rig.git("symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{zw}")
        with self.connect() as db: self.add_dec(db, self.line(f"origin/{zw}"), start=t, end=t + 4)
        zw_out = self.run_cli()
        self.assertNotIn("Landing (last 24h) origin/release-candidate", zw_out); self.assertIn(r"\u200b", zw_out)
        orig_url = self.rig.git("remote", "get-url", "origin")
        self.rig.git("remote", "set-url", "origin", "https://[example.invalid/acme/widgets")
        out = self.run_cli()
        self.assertIn("tests/test_slow.py", out); self.assertNotIn("Landing (last 24h)", out)
        self.rig.git("remote", "set-url", "origin", orig_url)
        self.rig.git("symbolic-ref", "-d", "refs/remotes/origin/HEAD")
        self.assertNotIn("Landing (last 24h)", self.run_cli())
        self.assertNotEqual(self.home.run("git", "-C", str(self.rig.path), "symbolic-ref", "-q", "refs/remotes/origin/HEAD").code, 0)
        bad = self.home.path / "code" / os.fsdecode(b"widgets-\xff")
        self.home.run("git", "clone", "-q", str(self.rig.bare), str(bad))
        self.home.run("git", "-C", str(bad), "symbolic-ref", "refs/remotes/origin/HEAD", os.fsdecode(b"refs/remotes/origin/dev-\xff"))
        self.assertNotIn("Landing (last 24h)", self.run_cli(bad))
        with self.connect() as db: db.execute("DROP TABLE landing_decisions")
        self.rig.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.assertNotIn("Landing (last 24h)", self.run_cli())
        with closing(sqlite3.connect(":memory:")) as mem: self.assertIsNone(landing_report.snapshot(mem, "bad-\udcff", 0, 10))


if __name__ == "__main__":
    unittest.main()
