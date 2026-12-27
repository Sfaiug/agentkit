"""`config · your runs` opens at once on the count ak keeps hourly (`agentkit/kept_count.py`)."""

from contextlib import ExitStack, closing
from fractions import Fraction
import fcntl, json, os, sqlite3, subprocess, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import REPO, Sandbox  # noqa: E402
from agentkit import config, history, kept_count, ledger, live_sync, matrix, menu, money, own, terminal, warm, week_meters  # noqa: E402


def sample_count(cfg, tasks=20, points=Fraction(100, 3)):
    opus, astra, prov = cfg["models"]["opus"], cfg["models"]["astra"], config.model(cfg, "opus")["provider"]
    who = lambda n, m, **kw: {"name": n, "effort": "xhigh", "harness": m["harness"], "model": m["model"], **kw}
    team = {**ledger._team({"orchestrator": who("opus", opus), "executor": who("opus", opus), "reviewer": who("astra", astra, reviewed=True)}),
            "tasks": tasks, "live": tasks, "first_pass": 10, "reviews": 25, "issues": 5, "disputed": 2, "taken_back": 1,
            "hours": {"build": Fraction(20, 3), "review": Fraction(10, 3), "checks": 0, "waiting": None},
            "outcomes": {("s1", "l1"): (who("opus", opus), True)}, **{v: [{"k": 1}] for v, *_ in ledger.VIEWS}}
    team["usage"]["executor"].points[prov, "pro", opus["model"]] = points
    team["usage"]["executor"].unrated[None] = Fraction(5, 3)
    team["usage_own"]["orchestrator"].points[prov, "pro", opus["model"]] = Fraction(1, 3)
    return prov, {prov: {"pro": {"points": 10}}}, [team], {("opus", "xhigh", opus["harness"], opus["model"]): ([12.5, 30.0] * 10, [0, 1] * 10)}


class KeptCountAndOpen(Sandbox):
    def open_page(self, *patches):
        with ExitStack() as stack:
            for ctx in (*patches, patch.object(warm, "subscribe", return_value=None), patch.object(terminal, "read_key", return_value=terminal.Key("esc"))):
                stack.enter_context(ctx)
            frame = stack.enter_context(patch.object(terminal, "frame", return_value={}))
            menu.your_runs_screen(self.cfg)
            return frame.call_args.args[1]

    def test_kept_count_round_trip_schedule_lock_failure_priority_and_open(self):
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        config.save(self.cfg)
        prov, plans, teams, worked = sample_count(self.cfg)
        os.utime(config.STATE, (1, 1))
        tracker = live_sync.ChangeTracker()
        tracker.poll()
        kept_count.write(plans, teams, worked, at=1000.0)
        raw = json.loads(kept_count.path().read_text())
        self.assertEqual((tracker.poll()["runs"], raw["version"], raw["plans"], any(v in raw["teams"][0] for v, *_ in ledger.VIEWS)),
                         (True, kept_count.VERSION, {prov: ["pro"]}, False))
        (r_plans, r_teams, r_worked), _ = kept_count.read()
        self.assertLess(abs(r_teams[0]["hours"]["build"] - Fraction(20, 3)), Fraction(1, 10**9))
        self.assertEqual((r_teams[0]["hours"]["waiting"], None in r_teams[0]["usage"]["executor"].unrated), (None, True))
        now, opened = menu.team_over(self.cfg, self.cfg["defaults"])
        self.cfg.setdefault("money", {}).setdefault("paid", {}).setdefault("USD", {})[prov] = {"pro": 130}
        self.cfg["models"]["opus"]["label"] = "Renamed"
        a = self.cfg["models"]["astra"]
        flipped = own.flip(opened, "reviewer", own.model_row((a["harness"], a["model"], None, "xhigh")))
        for marks in (opened, flipped):
            kept = own.lines(own.by_role(r_teams, marks, r_worked, self.cfg, now), self.cfg, 120, money.month(self.cfg, r_plans))[0]
            self.assertEqual(kept, own.lines(own.by_role(teams, marks, worked, self.cfg, now), self.cfg, 120, money.month(self.cfg, plans))[0])
            self.assertTrue(marks is flipped or any("Renamed" in line and "$0.50" in line for line in kept))
        before = kept_count.path().read_bytes()
        with patch.object(os, "replace", side_effect=OSError("full")), self.assertRaises(OSError):
            kept_count.write({}, [], {}, at=2000.0)
        self.assertEqual((kept_count.path().read_bytes(), list(config.STATE.glob(".*.tmp"))), (before, []))
        self.assertTrue(any("20" in line for line in self.open_page(
            patch.object(matrix, "counted", side_effect=AssertionError("counted")), patch.object(menu, "waited", side_effect=AssertionError("waited")))))
        kept_count.path().write_text('{"version": 999}')
        calls = []
        for _ in range(2):
            self.open_page(patch.object(matrix, "counted", lambda _c, with_own=False: calls.append(1) or (None, plans, {}, teams, worked)))
        self.assertEqual((len(calls), json.loads(kept_count.path().read_text())["version"]), (1, kept_count.VERSION))
        kept_count.write({"acme": ["pro"]}, [], {}, at=10_000)
        self.assertEqual([kept_count.due(t) for t in (10_000 + kept_count.AGE - 1, 10_000 + kept_count.AGE, 9_999)], [False, True, True])
        with patch.object(matrix, "counted", side_effect=OSError("db")), self.assertRaises(OSError):
            kept_count.refresh(self.cfg, now=15_000)
        self.assertEqual((kept_count.read()[0][0], kept_count.due(15_000 + kept_count.AGE - 1), kept_count.due(15_000 + kept_count.AGE)), ({"acme": ["pro"]}, False, True))
        with open(kept_count.lock_path(), "r+") as lock, patch.object(subprocess, "Popen", side_effect=AssertionError("spawned")):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            kept_count.schedule(print)
            self.assertFalse(kept_count.refresh(self.cfg, now=25_000))
        (sub := self.root / "sub").mkdir()
        ran = subprocess.run([sys.executable, "-c", "import os, runpy; runpy.run_module('agentkit.kept_count', run_name='__main__'); print(os.nice(0))"],
                             cwd=REPO, capture_output=True, text=True, timeout=60, env={**os.environ, "HOME": str(sub)})
        self.assertEqual((ran.returncode, int(ran.stdout.strip()) > 0, json.loads((sub / ".agentkit/state" / kept_count.FILE).read_text())["version"],
                          (sub / ".agentkit/history.db").exists()), (0, True, kept_count.VERSION, False), ran.stderr)
        with closing(sqlite3.connect(db_path := sub / ".agentkit/history.db")) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            db.execute("CREATE TABLE notes (body TEXT)")
            db.commit()
            before_db = db_path.read_bytes()
            (sub / ".agentkit/state" / kept_count.FILE).unlink()
            ran = subprocess.run([sys.executable, "-m", "agentkit.kept_count"],
                                 cwd=REPO, capture_output=True, text=True, timeout=60, env={**os.environ, "HOME": str(sub)})
            self.assertEqual((ran.returncode, db_path.read_bytes() == before_db), (0, True), ran.stderr)

    def test_the_ticks_count_keeps_how_full_each_of_the_four_weeks_before_got(self):
        (prov, plans, teams, worked), now, day, kept = sample_count(self.cfg), 2_000_000_000, 86400, []
        cases = {                   # probes (at, used, reset), in days from now, of so many days
            "reset early twice, one unread": (7, ((-27, 61, -21), (-9, 85, -6), (-4, 100, -2.05), (-2.1, 90, 1), (-1, 6, 5)), [61, None, 85, 100]),
            "not read since": (7, ((-10, 27, -8),), [None, None, 27, None]),
            "an hour off, undated, late": (7, ((-9, 60, -7.96), (-8.5, 70, -8), (-8.2, 99, None), (-7.9, 72, -8), (0, 3, 6)), [None, None, 72, None]),
            "hours off each way, one unread": (7, ((-16, 33, -15.04), (-1.9, 50, -1), (-1.5, 60, -1.06), (-1.2, 95, -0.94)), [None, 33, None, 95]),
            "an hour later each week": (7, ((-23, 41, -22.12), (-16, 52, -15.08), (-9, 33, -8.04), (-2, 95, -1.04), (0, 3, 6)), [41, 52, 33, 95]),
            "corrected at last": (7, ((-8, 33, -7.08), (-1.5, 60, -0.02), (-1, 70, 0.04), (-0.1, 95, -0.08)), [None, None, 33, 95]),
            "begun days late": (7, ((-15, 33, -14), (-8, 95, -7), *((-at / 20, 0, 7 - at / 20) for at in range(5, 140)), (0, 8, 6.97)), [None, None, 33, 95]),
            "unused, then hours off": (7, ((-8, 95, -7), (-6.6, 0, -0.04), (-0.3, 0, 0.01), (0, 5, 6.83)), [None, None, 95, 0]),
            "unused, read once": (7, ((-8, 95, -7), (-6.98, 0, -0.01), (0, 3, 6.98)), [None, None, 95, 0]),
            "unused": (7, [(-at / 20, 0, 7 - at / 20) for at in range(600)], [0, 0, 0, 0]),
            "new": (7, ((0, 8, 4),), None), "not begun": (7, [(-at / 20, 0, 7 - at / 20) for at in range(6, 142)], None), "monthly": (30, ((-20, 50, -4), (0, 25, 3)), None)}
        with patch.object(history.time, "time", return_value=now), patch.object(matrix, "counted", return_value=(None, plans, {}, teams, worked)), \
                patch.object(week_meters, "shared_weeks", return_value={(prov, login): ("weekly_all", None) for login in cases}):
            history.keep_readings([(prov, login, "weekly_all", used, reset and now + reset * day, spans * day, now + at * day, "probe", None, None)
                                   for login, (spans, probes, _) in cases.items() for at, used, reset in probes])
            for quiet in (False, True):         # a page's own count reads none, as it waits for that: the tick's is due
                kept_count.build(self.cfg, quiet=quiet)
                kept.append((json.loads(kept_count.path().read_text())["before"], kept_count.due()))
        self.assertEqual(kept, [({prov: {login: took for login, (*_, took) in cases.items() if took}}, False), ({}, True)])


if __name__ == "__main__":
    unittest.main()
