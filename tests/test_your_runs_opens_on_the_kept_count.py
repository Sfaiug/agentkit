"""`config · your runs` opens at once on the count ak keeps hourly (`agentkit/kept_count.py`)."""

from contextlib import ExitStack, closing
from fractions import Fraction
import fcntl, itertools, json, os, sqlite3, subprocess, sys, threading, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import REPO, Sandbox  # noqa: E402
from agentkit import config, history, kept_count, ledger, live_sync, matrix, menu, money, own, rates, terminal, warm  # noqa: E402


def sample_count(cfg, tasks=20, points=Fraction(100, 3)):
    opus, astra, prov = cfg["models"]["opus"], cfg["models"]["astra"], config.model(cfg, "opus")["provider"]
    who = lambda n, m, **kw: {"name": n, "effort": "xhigh", "harness": m["harness"], "model": m["model"], **kw}
    team = {**ledger._team({"orchestrator": who("opus", opus), "executor": who("opus", opus), "reviewer": who("astra", astra, reviewed=True)}),
            "tasks": tasks, "live": tasks, "first_pass": 10, "reviews": 25, "issues": 5, "findings": 2, "false_alarms": 1,
            "hours": {"build": Fraction(20, 3), "review": Fraction(10, 3), "checks": 0, "waiting": None}}
    team["usage"]["executor"].points[prov, "pro", opus["model"]] = points
    team["usage"]["executor"].unrated[None] = Fraction(5, 3)
    team["usage"]["orchestrator"].seconds[opus["harness"], opus["model"]] = Fraction(36000)     # its own turns
    return prov, {prov: {"pro": {"points": 10}}}, [team], {("opus", "xhigh", opus["harness"], opus["model"]): [0, 1] * 10}


class KeptCountAndOpen(Sandbox):
    def open_page(self, *patches):
        with ExitStack() as stack:
            for ctx in (*patches, patch.object(warm, "subscribe", return_value=None), patch.object(terminal, "read_key", return_value=terminal.Key("esc"))):
                stack.enter_context(ctx)
            frame = stack.enter_context(patch.object(terminal, "frame", return_value={}))
            menu.your_runs_page.show(self.cfg)
            return frame.call_args.args[1]

    def test_the_page_opens_on_a_dozen_sums_of_each_task(self):
        """The sums are most of what it waits for to open: made anew for every partner of every row,
        they took it past 150 ms on a month of runs."""
        kept_count.write(*sample_count(self.cfg)[1:])
        with patch.object(rates.Usage, "add", autospec=True, side_effect=rates.Usage.add) as added:
            self.assertIn(" with each ", "\n".join(self.open_page()))
        self.assertLessEqual(added.call_count, 13)

    def test_an_orchestrator_with_its_only_builder_counts_the_tasks_of_its_own_row(self):
        """A reviewer no run recorded the model of (None) is in neither, one never assigned in both."""
        _, _, (team,), _ = sample_count(self.cfg)
        nobody = {**dict.fromkeys(team["reviewer"]), "reviewed": False}
        teams = [team, {**team, "reviewer": None, "tasks": 5, "live": 0}, {**team, "reviewer": nobody, "tasks": 3, "live": 0}]
        unmarked = {role: {} for role in ledger.ROLES}
        (row,) = own.by_role(teams, unmarked, {}, self.cfg)["orchestrator"]
        for marks in (unmarked, {**unmarked, "reviewer": {("codex", "bolt", None, "high"): True}}):     # who read none
            (pair,) = own.partners(teams, marks, self.cfg)["orchestrator", own.mark_of(row)].values()
            self.assertEqual([(of["tasks"], of["live"]) for of in (row, pair)], [(23, 20)] * 2)

    def test_a_page_too_narrow_for_the_money_has_no_note_on_it(self):
        _, _, (team,), worked = sample_count(self.cfg, points=10 ** 9)
        now, marked = menu.team_over(self.cfg, self.cfg["defaults"])
        marked["executor"] = {("codex", "bolt", None, "high"): True}    # so the team's line has none
        mine, paid = own.by_role([{**team, "live": 0}], marked, worked, self.cfg, now), money.month(self.cfg, {})
        laid = lambda cfg, w: "\n".join(menu.your_runs_page.laid(mine, cfg, paid, w)[0])
        folded = laid({**self.cfg, "providers": {**self.cfg["providers"], "anthropic": "bad"}}, 100)
        self.assertEqual([*("no price" in laid(self.cfg, w) for w in (100, 40)), "+ 1 older" in folded and "no price" not in folded], [True, False, True])

    def test_arrows_and_folding_keep_a_wrapped_footer_on_screen(self):
        names, who = ("amber", "bronze", "coral", "dune", "ember"), lambda n: {"harness": "codex", "model": n, "name": n, "effort": "high", "reviewed": True}
        cfg = {"models": {n: {"harness": "codex", "model": n, "provider": "acme", "effort": "high", "label": n.title()} for n in names}, "providers": {"acme": {}},
               "defaults": {"workers": ["amber"], "reviewers": ["bronze"], "orchestrator": names[0], "role_choices": {"orchestrator": {n: ["low", "medium", "high", "xhigh"] for n in names}}}}
        teams = [{**ledger._team({"orchestrator": who(n), "executor": who("amber"), "reviewer": who("bronze")}), "tasks": 20, "live": 20} for n in ("o1", "o2")]
        frames, plus = [], terminal.Key("char", "+")
        with patch.dict(os.environ, {"COLUMNS": "40", "LINES": "8", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "NO_COLOR": "1"}), \
                patch.object(menu, "_reread", return_value=cfg), patch.object(kept_count, "read", side_effect=[(({}, teams, {}), 1), *[(None, 1)] * 30]), \
                patch.object(warm, "subscribe", return_value=None), patch.object(terminal, "read_key", side_effect=[plus, terminal.Key("up"), plus, *map(terminal.Key, ["down"] * 10 + ["up"] * 10 + ["esc"])]), \
                patch.object(terminal, "frame", side_effect=lambda _t, body, *a, **kw: frames.append("\n".join(body)) or {}):
            menu.your_runs_page.show(cfg)
        self.assertTrue("›   + 2 older" in frames[3] and all(any(n.title() in frame for frame in frames[3:]) for n in names))

    def test_kept_count_round_trip_schedule_lock_failure_priority_and_open(self):
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        config.save(self.cfg)
        prov, plans, teams, worked = sample_count(self.cfg)
        os.utime(config.STATE, (1, 1))
        tracker = live_sync.ChangeTracker()
        tracker.poll()
        kept_count.write(plans, teams, worked, at=1000.0)
        raw = json.loads(kept_count.path().read_text())
        self.assertEqual((tracker.poll()["runs"], raw["version"], raw["plans"]),
                         (True, kept_count.VERSION, {prov: ["pro"]}))
        (r_plans, r_teams, r_worked), _ = kept_count.read()
        # every number as exact as it was counted, so no page rounds another way than `ak models`
        self.assertEqual((r_teams[0]["hours"], r_teams[0]["usage"]["executor"].points),
                         ({p: teams[0]["hours"][p] for p in ("build", "review")}, teams[0]["usage"]["executor"].points))
        self.assertEqual(set(raw["teams"][0]["hours"]), {"build", "review"})
        self.assertIn(None, r_teams[0]["usage"]["executor"].unrated)
        now, opened = menu.team_over(self.cfg, self.cfg["defaults"])
        self.cfg.setdefault("money", {}).setdefault("paid", {}).setdefault("USD", {})[prov] = {"pro": 130}
        self.cfg["models"]["opus"]["label"] = "Renamed"
        a = self.cfg["models"]["astra"]
        flipped = own.flip(opened, "reviewer", (a["harness"], a["model"], None, "xhigh"))
        for marks in (opened, flipped):
            kept, counted = (menu.your_runs_page.laid(
                own.by_role(of, marks, did, self.cfg, now), self.cfg, money.month(self.cfg, paid),
                120)[0] for of, did, paid in ((r_teams, r_worked, r_plans), (teams, worked, plans)))
            self.assertEqual(kept, counted)
            self.assertTrue(marks is flipped or any("Renamed" in line and "0.5 h" in line for line in kept)
                            and any("Renamed" in line and "$0.50" in line for line in kept))
        before = kept_count.path().read_bytes()
        with patch.object(os, "replace", side_effect=OSError("full")), self.assertRaises(OSError):
            kept_count.write({}, [], {}, at=2000.0)
        self.assertEqual((kept_count.path().read_bytes(), list(config.STATE.glob(".*.tmp"))), (before, []))
        self.assertTrue(any("20" in line for line in self.open_page(
            patch.object(matrix, "counted", side_effect=AssertionError("counted")), patch.object(menu, "waited", side_effect=AssertionError("waited")))))
        kept_count.path().write_text(json.dumps({**raw, "version": 4}))     # kept as read before
        calls = []
        for _ in range(2):
            self.open_page(patch.object(matrix, "counted", lambda _c, with_own=False: calls.append(1) or (None, plans, {}, teams, worked, [])))
        self.assertEqual((len(calls), json.loads(kept_count.path().read_text())["version"]), (1, kept_count.VERSION))
        self.assertFalse((config.STATE / kept_count.SAME_WORK).exists())      # no page waits for it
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

    def test_the_count_keeps_what_was_used_in_each_of_the_four_weeks_before(self):
        (prov, plans, teams, worked), now, day = sample_count(self.cfg), 2_000_000_000, 86400
        cases = {                   # probes (at, used, reset), in days from now, of so many days
            "reset early, one unread": (7, ((-29, 61, -25), (-9.1, 85, -6), (-2.1, 100, 1), (-1, 6, 5)), [61, None, 85, 100]),
            "not read since": (7, ((-10, 27, -8),), [None, None, 27, None]),
            "an hour off, undated, read as its week began": (7, ((-9, 60, -7.96), (-8.5, 70, -8), (-8.2, 99, None), (-1, 3, 6)), [None, None, 99, None]),
            "hours off each way": (7, ((-9, 33, -8), (-1.9, 50, -1), (-1.5, 60, -1.06), (-1.2, 95, -0.94)), [None, None, 33, 95]),
            "renewed early, its end moved or not": (7, ((-8.9, 40, -2.5), (-6, 100, -2.5), (-5.9, 0, 1.1), (-4, 70, 1.1), (-3, 0, 1.1), (-2.2, 30, 1.1), (-1, 6, 5)), [None, None, None, 200]),
            "another login's week, under way": (7, ((-8.5, 61, -2), (-8.4, 66, -4), (-7, 99, -4), (-3.9, 2, 3)), [None, None, None, 94]),
            "an echo after hours unread": (7, ((-9, 80, -5), (-8, 10, -1), (-7.9, 0, -5), (-7.8, 60, -1), (-0.5, 5, 6)), [None, None, 80, 60]),
            "another plan's name": (7, ((-9, 50, -2.5, "max"), (-8, 50, -2.5, "pro"), (-3, 80, -2.5, "pro"), (-1, 1, 4.5, "pro")), [None, None, None, 80]),
            "an hour later each week": (7, ((-23, 41, -22.12), (-16, 52, -15.08), (-9, 33, -8.04), (-2, 95, -1.04), (0, 3, 6)), [41, 52, 33, 95]),
            "an echo a week later": (7, ((-10, 95, -9), (-8.9, 95, -9), (-3, 40, -2), (0, 5, 5)), [None, None, 95, 40]),
            "last used over five weeks ago": (7, ((-35.5, 80, -33.5), (-8, 0, -1), (-4, 0, 3)), [None, None, 0, 0]),
            "unused for three days": (7, ((-10.5, 33, -10), (-8, 95, -3), *((-at / 20, 0, 7 - at / 20) for at in range(60))), [None, None, 33, 95]),
            "unused": (7, [(-at / 20, 0, 7 - at / 20) for at in range(600)], [0, 0, 0, 0]),
            "new": (7, ((0, 8, 4),), None), "monthly": (30, ((-20, 50, -4), (0, 25, 3)), None)}
        with patch.object(history.time, "time", return_value=now), patch.object(matrix, "counted", return_value=(None, plans, {}, teams, worked, [])):
            # a plan before measured five hours under this name, and a model has a cap of its own
            history.keep_readings([(prov, "not read since", "weekly_all", 85, now - at * day + 9000, spans, now - at * day, "probe", None, scope)
                                   for at, spans, scope in ((34, 18000, None), (9, 18000, None), (11, 7 * day, "Opus"))])
            history.keep_readings([(prov, login, "weekly_all", used, reset and now + reset * day, spans * day, now + at * day, "probe", next(iter(plan), None), None)
                                   for login, (spans, probes, _) in cases.items() for at, used, reset, *plan in probes])
            kept_count.build(self.cfg)
        self.assertEqual(kept_count.used_before(), {prov: {login: took for login, (*_, took) in cases.items() if took}})
        for damaged in ('{"at": 1}', '{"before": [4]}', '{"', *('{"before": {"mac": {"one": [%s]}}}' % weeks for weeks in (
                "1, 2, 3", "null, null, null, null", "1, 2, 3, -1", "1, 2, 3, 1" + "0" * 400))):
            kept_count.path().write_text(damaged)           # one before the key, of no figure, or broken
            self.assertEqual(kept_count.used_before(), {}, damaged)
        kept_count.path().unlink()
        self.assertEqual(kept_count.used_before(), {})

    def test_the_main_menu_reads_both_counts_so_no_page_waits_for_them(self):
        """Settings took up to 160 ms to open on a busy host, most of it to read its count."""
        files, read_bytes, read = {kept_count.FILE, kept_count.SAME_WORK}, Path.read_bytes, []
        poll, before, looked = menu.Live.poll, [], threading.Event()
        kept_count.write(*sample_count(self.cfg)[1:])
        kept_count.write_same_work([], 1)

        def reads(file):
            read.append((file.name, threading.current_thread() is threading.main_thread()))
            return read_bytes(file)

        def look(live):      # at every run: on a busy host the first takes seconds
            before.append({name for name, _ in read})
            looked.set()
            return poll(live)

        live = menu.Live(self.cfg)
        self.addCleanup(live.close)
        with patch.object(menu.orch, "listing", return_value=[]), patch.object(Path, "read_bytes", reads), \
                patch.object(menu.orch, "tmux_out", return_value=(0, "")), patch.object(kept_count.parsed, "FRESH", 0), \
                patch.object(menu.Live, "poll", look):
            live.watch([[], None])
            self.assertTrue(looked.wait(30))
            self.assertLessEqual(files, before[0])
            self.assertIn("20 tasks", "\n".join(self.open_page()))
            with patch.object(terminal, "read_key", return_value=terminal.Key("esc")), \
                    patch.object(terminal, "taken", return_value=True), \
                    patch.object(terminal, "frame", return_value={}):
                menu.settings_page.show(self.cfg)
            live.close()
        self.assertEqual({name for name, drawing in read if name in files and drawing}, set())
        self.assertEqual({name for name, drawing in read if name in files}, files)

    def test_a_count_no_one_can_read_keeps_no_run_back_but_a_menu_left_meanwhile_does(self):
        steps = ["wait", "read", "same_work", "poll"]
        for leave, step in itertools.product(("away", "close"), steps):
            live, took = menu.Live(self.cfg), []
            self.addCleanup(live.close)

            def take(name):
                if name in took:            # the next round: this one is over
                    return live.close()
                took.append(name)
                if name == step:
                    getattr(live, leave)()
                if name in ("read", "same_work"):
                    raise RuntimeError
            with patch.object(live.watching, "wait", lambda: take("wait")), \
                    patch.object(kept_count, "read", lambda: take("read")), \
                    patch.object(kept_count, "same_work", lambda: take("same_work")), \
                    patch.object(live, "poll", lambda: take("poll")):
                live._watch()
            self.assertEqual(took, steps[:steps.index(step) + 1], leave)

    def test_how_long_a_test_takes_each_machine_is_read_by_itself(self):
        with patch.object(matrix, "counted", return_value=(None, {}, {}, [], {}, [])), \
                patch("agentkit.history.test_lengths", return_value={"acme": 420.5}) as asked:
            self.assertEqual(kept_count.tests(), {})
            kept_count.build(self.cfg, until=10_000)
        self.assertEqual((asked.call_args.args, kept_count.tests()),
                         ((10_000 - 86400, 10_000), {"acme": 420.5}))
        for damaged in ('{"at": 1}', '{"tests": [4]}', '{"',
                        json.dumps({"tests": {"mac": 6, "b": "7", "c": 10 ** 400}})):
            kept_count.path().write_text(damaged)       # one before the key, or broken
            self.assertEqual(kept_count.tests(), {"mac": 6} if "mac" in damaged else {}, damaged)

if __name__ == "__main__":
    unittest.main()
