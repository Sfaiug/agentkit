"""`config · your runs` opens at once on the count ak keeps hourly (`agentkit/kept_count.py`)."""

from contextlib import ExitStack, closing
from fractions import Fraction
import fcntl, json, os, sqlite3, subprocess, sys, time, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import REPO, Sandbox  # noqa: E402
from agentkit import config, history, kept_count, ledger, live_sync, matrix, menu, money, own, terminal, usage, warm, week_meters  # noqa: E402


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

    def test_a_count_keeps_what_the_four_weeks_before_took(self):
        (prov, plans, teams, worked), now, day = sample_count(self.cfg), time.time(), 86400
        # first read 20 days before its week now began, at 40 of 100; reset early 6 days after that
        history.keep_readings([(prov, "new", "weekly_all", 8, now + 4 * day, 7.0 * day, now, "probe", None, None)] + [
            (prov, "default", "weekly_all", used, now + (resets - 3) * day, 7.0 * day, now + (at - 3) * day, "probe", None, None)
            for at, used, resets in ((-20, 40, -17), (-18, 95, -17), (-16, 1, -10), (-15, 60, -10), (-13, 0, -7), (-8, 97, -7), (-6, 2, 0), (-1, 90, 0), (1, 5, 7))])
        with patch.object(matrix, "counted", return_value=(None, plans, {}, teams, worked)):
            kept_count.build(self.cfg, until=now)
        self.assertEqual((json.loads(kept_count.path().read_text())["before"], len(kept_count.read()[0][1])), ({prov: {"default": [None, 155, 97, 90]}}, 1))

    def test_the_weeks_before_are_cut_every_seven_days_from_the_last_reset_named(self):
        (prov, *_), now, day = sample_count(self.cfg), 2_000_000_000, 86400
        # (at, used, resets) in days from now, of a meter `spans` days long
        for account, spans, readings, took in (
                ("reset gone by", 7, ((-10, 27, -8), (-2, 85, -1)), [None, None, 27, 85]),
                ("idle since", 7, ((-10, 27, -8),), [None, None, 27, None]),
                ("first reading undated", 7, ((-2, 85, -1), (-.5, 3, None)), [None, None, None, 85]),
                ("read as each week begins", 7, ((-29, 12, -22), (-22, 14, -15), (-15, 16, -8), (-8, 18, -1), (-1, 20, 6)), [12, 14, 16, 18]),
                ("new as its week begins", 7, ((-1, 7, 6),), None),
                ("a month, new", 30, ((0, 25, 20),), None),
                ("the week over read again", 7, ((-9.1, 90, -9), (-8.9, 100, -9), (-8.8, 6, -2), (-3, 80, -2), (0, 3, 5)), [None, None, 90, 80]),
                ("its new reset named late", 7, ((-9.1, 90, -9), (-8.9, 6, -9), (-8.8, 6, -2), (-3, 80, -2), (0, 3, 5)), [None, None, 90, 80]),
                ("the week over read again after an undated reading", 7, ((-9.1, 90, -9), (-8.9, 6, None), (-8.8, 90, -9), (-8.7, 6, -2), (-3, 80, -2)), [None, None, 90, 80]),
                ("its reset an hour later than first named", 7, ((-2, 50, -1), (-.99, 80, -1), (-.98, 80, -.96), (0, 3, 6.04)), [None, None, None, 80]),
                ("and still open", 7, ((-2, 60, -.03), (-.1, 85, .01), (-.02, 85, None)), None),
                ("undated weeks after a small one", 7, ((-16, 4, -15), (-14, 0, None), (-12, 60, None), (-7, 62, None), (0, 3, 6)), [None, 4, 60, 62]),
                ("reset early at a small use", 7, ((-13, 4, -8), (-12, 3, -5), (-6, 80, -5)), [None, None, 4, 80]),
                ("reset early, its date moving later", 7, ((-14, 95, -9), (-12, 6, -9), (-11.95, 6, -9), (-11.9, 6, -5), (-6, 80, -5)), [None, None, 95, 80]),
                ("reset early, its date never moving", 7, ((-14, 95, -9), (-12, 6, -9), (-10, 50, -9), (-8, 52, -2)), [None, None, 145, 52]),
                ("reset early, the week before read again", 7, ((-14, 95, -9), (-12, 2, -5), (-11.9, 95, -9), (-6, 80, -5)), [None, None, 95, 80]),
                ("an undated reading in an open month", 30, ((-9, 10, 6), (-7, 12, None), (0, 15, 6)), [None, None, 10, 2])):
            with self.subTest(account), patch.object(history.time, "time", return_value=now):
                history.keep_readings([(prov, account, "weekly_all", used, resets and now + resets * day, spans * day, now + at * day, "probe", None, None)
                                       for at, used, resets in readings])
                with patch.object(week_meters, "shared_weeks", return_value={(prov, account): ("weekly_all", None)}):
                    self.assertEqual(week_meters.before(self.cfg, now), {prov: {account: took}} if took else {})
        # a reset spent by hand: the snapshot names the new week before any reading does
        with patch.object(history.time, "time", return_value=now):
            history.keep_readings([(prov, "spent", "weekly_all", 100, now + 2 * day, 7 * day, now - 600, "probe", None, None)])
            usage._patch(prov, {"meters": [{"name": "weekly_all", "used": 0, "window_secs": 7 * day, "resets_at": now - 300 + 7 * day}]}, "spent")
            self.assertEqual(week_meters.before(self.cfg, now)[prov]["spent"], [None, None, None, 100])


if __name__ == "__main__":
    unittest.main()
