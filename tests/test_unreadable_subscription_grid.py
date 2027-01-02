"""Usage grids show only readable subscriptions, while Subscriptions keeps every login; offline."""

from contextlib import redirect_stdout
import io
import json
import time
import unittest
from unittest.mock import Mock, patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu, terminal, usage

NOW, WEEK, DAY = 10000, 604800, 86400
COLLECT = usage.collect


def week(used, resets_at=NOW + WEEK):
    return {"meters": [{"name": "weekly_all", "used": used, "window_secs": WEEK,
                        "resets_at": resets_at}], "fetched_at": NOW}


class UnreadableSubscriptionGrid(Sandbox):
    def setUp(self):
        super().setUp()
        for target, attr, kw in ((menu.time, "localtime", {"side_effect": time.gmtime}),
                                 (menu.time, "time", {"return_value": NOW}),
                                 (terminal, "width", {"return_value": 100}),
                                 (usage, "collect", {"side_effect": AssertionError("probe")})):
            self.stack.enter_context(patch.object(target, attr, **kw))
        self.cfg["providers"] = {"anthropic": {"mode": "subscription",
                                               "accounts": ["default", "second", "third"]},
                                 "openai": {"mode": "subscription"}}
        self.cfg["models"] = {k: self.cfg["models"][k] for k in ("opus", "astra")}
        self.cfg["defaults"] = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["astra"]}

    def cache(self, providers, logins=None):
        (config.STATE / "usage.json").write_text(json.dumps({"fetched_at": NOW, "providers": providers}))
        if logins is not None:
            (config.STATE / "logins.json").write_text(json.dumps(logins))

    def draw(self, height=30, cursor=None, drawn=None, depth=0):
        with patch.object(terminal, "colour_depth", return_value=depth), \
                patch.object(terminal, "height", return_value=height), redirect_stdout(io.StringIO()) as out:
            menu.draw(self.cfg, [], terminal.keys(menu.KEYS, enter="open"), 0, cursor, drawn)
        return out.getvalue()

    def test_middle_login_gone_and_back_folded_and_window_reset(self):
        self.cache({"anthropic": {"accounts": {"default": week(20), "second": {}, "third": week(60)}},
                    "openai": week(100)})
        text = terminal.ANSI.sub("", self.draw())
        self.assertTrue(all(s in text for s in ("Claude I", "Claude III", "ChatGPT", "empty until ")))
        self.assertNotRegex(text, r"\bClaude II\b|no reading yet")
        folded = terminal.ANSI.sub("", self.draw(10))
        self.assertIn("Claude I 80% · Claude III 40% · ChatGPT 0%", folded)
        self.assertNotRegex(folded, r"\bClaude II\b")
        c_meters = terminal.ANSI.sub("", "\n".join(menu.config_meters(self.cfg)[0]))
        self.assertIn("Claude III", c_meters)
        self.assertNotRegex(c_meters, r"\bClaude II\b")
        self.cache({"anthropic": {"accounts": {
            "default": week(20, resets_at=NOW - 1), "second": week(50),
            "third": {"meters": [*week(40, resets_at=NOW - 1)["meters"],
                                 {"name": "weekly_scoped", "used": 5, "window_secs": WEEK,
                                  "resets_at": NOW + 3600, "scope": "Fable"}], "fetched_at": NOW}}},
            "openai": {**week(40, resets_at=NOW - 1), "probe_error": "HTTP 429", "probe_failed_at": NOW}})
        text = terminal.ANSI.sub("", self.draw())
        self.assertTrue(all(s in text for s in ("Claude I", "Claude II", "Claude III",
                                                "window reset", "no shared week")))
        self.assertNotIn("ChatGPT", text)

    def test_a_weekly_reset_keeps_the_cell_till_the_next_reading(self):
        session = {"name": "session", "used": 5, "window_secs": 18000, "resets_at": NOW + DAY}
        openai = {"meters": [session, *week(40, resets_at=NOW + 60)["meters"]], "fetched_at": NOW,
                  "resets": 0}
        self.cache({"openai": openai})
        (config.STATE / "openai-probe.retry").write_text(str(NOW + DAY))      # not due till then
        with patch.object(menu.time, "time", return_value=NOW + 61):
            COLLECT(self.cfg)      # as an open menu does: the week goes, the 5-hour window stays
            held = json.loads((config.STATE / "usage.json").read_text())["providers"]["openai"]
            self.assertEqual([m["name"] for m in held["meters"]], ["session"])
            self.assertRegex(terminal.ANSI.sub("", self.draw()), r"ChatGPT +— ")
            self.cache({"openai": {**held, "probe_error": "HTTP 429", "probe_failed_at": NOW + 60}})
            self.assertNotIn("ChatGPT", self.draw())
            # a spent 5-hour window, gone at its reset from beside the week it did not measure
            spent = usage._kept({**openai, "meters": week(40)["meters"]}, {"meters": [
                {**session, "used": 100, "resets_at": NOW + 60}], "fetched_at": NOW}, NOW)
            # and a week whose answer held a malformed window too, its error the one kept
            odd = {**week(40, resets_at=NOW + 60), "error": "unknown: codex.sh reported a meter "
                   "without a name and a numeric used%"}
            for answer in (spent, odd):
                self.cache({"openai": usage._without_past(answer, NOW + 61, "the cache")})
                self.assertRegex(terminal.ANSI.sub("", self.draw()), r"ChatGPT +— ")

    def test_a_first_answer_with_only_a_malformed_window_draws_no_cell(self):
        self.cache({"openai": usage._kept({}, {"meters": [], "error": "unknown: codex.sh reported "
                    "a meter without a name and a numeric used%"}, NOW)})
        self.assertNotIn("ChatGPT", self.draw())

    def test_a_cell_outlasts_failed_refreshes_for_half_an_hour_but_never_its_plan(self):
        for over in False, True:
            failed = lambda had, now, **said: usage._kept(had, {
                "meters": [], "error": "unknown: timed out", **said}, now)
            self.cache({"openai": failed(failed(week(20), NOW, expired=over), NOW + 600)})
            for at, shown in (1800, not over), (1801, False):
                with self.subTest(over=over, at=at), patch.object(
                        menu.time, "time", return_value=NOW + at):
                    self.assertEqual([shown] * 2, ["ChatGPT" in self.draw() and "80% left" in self.draw(),
                                                   bool(menu.config_meters(self.cfg)[0])])

    def test_none_left_has_no_grid_and_no_gap(self):
        self.cache({"anthropic": {"accounts": {"default": {}, "second": {}, "third": {}}},
                    "openai": {"meters": [], "none": True, "none_reason": "no meter"}})
        for height in (30, 10):
            self.assertNotRegex(terminal.ANSI.sub("", self.draw(height)), r"Claude|ChatGPT")
        self.assertEqual(terminal.ANSI.sub("", self.draw()).splitlines()[2].rstrip(),
                         "  no sessions; n starts one")
        self.assertEqual(menu.config_meters(self.cfg), ([], {}))
        self.assertEqual(len(menu.usage_rows(self.cfg)), 4)

    def test_balance_alone_and_ended_login_with_no_reading(self):
        self.cache(
            {"anthropic": {"accounts": {
                "default": {"meters": [], "credits": 17, "currency": "USD", "credits_at": NOW},
                "second": {"meters": [], "logged_in": False}, "third": week(30)}}, "openai": {}},
            logins={"anthropic": {"second": {"email": "gone@acme.test", "ends": NOW - DAY},
                                  "third": {"email": "soon@acme.test", "ends": NOW + DAY}},
                    "openai": {"default": {"email": "old@acme.test", "ends": NOW + DAY}}})
        raw = self.draw(cursor=("usage", ("anthropic", "default")), drawn={}, depth=8)
        plain = terminal.ANSI.sub("", raw)
        self.assertRegex(plain, r"Claude I +\$17 credits left")
        self.assertIn("  Claude I  $17 credits left", plain)
        self.assertIn("\033[1;33m━━━━━━━", raw)
        self.assertNotRegex(plain, r"\bClaude II\b|ChatGPT|no login|no reading yet")
        self.assertIn("Claude I $17 credits left · Claude III 70%", terminal.ANSI.sub("", self.draw(10)))
        empty = {"meters": [], "error": "unknown: adapter returned no meters", "fetched_at": NOW}
        self.cache({"openai": usage._kept({}, {**empty, "credits": 0, "credits_at": NOW}, NOW),
                    "anthropic": usage._kept({}, empty, NOW)})      # a spent balance is read too
        self.assertRegex(terminal.ANSI.sub("", self.draw()), r"ChatGPT +— ")
        self.assertNotIn("Claude", self.draw())

    def test_enter_and_a_click_open_the_drawn_login(self):
        gone = {"anthropic": {"accounts": {"default": week(20), "second": {}, "third": week(60)}},
                "openai": week(10)}
        opened, drawn_list, real_draw = [], [], menu.draw
        live = Mock(cfg=self.cfg, heard=lambda: [], stuck=lambda: "", wake_fds=lambda: [],
                    drain=lambda: False, drain_hub=lambda: False)

        def run_loop(keys):
            step = iter(keys)
            with patch.multiple(menu, Live=lambda cfg: live,
                    draw=lambda *a, **k: (real_draw(*a, **k), a[5] is not None and drawn_list.append(a[5]))[0],
                    moving=lambda *a, **k: next(step)(drawn_list[-1]),
                    config_subscriptions=lambda cfg, kb, whose=None: opened.append(whose) or ""), \
                    patch.multiple(terminal, Keyboard=lambda: Mock(take=lambda: True), sense=lambda: None,
                                   height=lambda: 30), \
                    patch.object(menu.orch, "job_notices", return_value=[]), redirect_stdout(io.StringIO()):
                menu.loop(self.cfg, dry_run=True)

        def third(name, drawn):
            row, col = next((r, c1 + 1) for r, (_, cells, *_) in drawn["spots"].items()
                            for c1, _, what, *_ in cells if what == ("usage", ("anthropic", "third")))
            return terminal.Key(name, "", col, row)

        def click_third(drawn):
            self.cache({"anthropic": {"accounts": {"default": week(20), "second": week(50),
                                                   "third": week(60)}}, "openai": week(10)})
            return third("click", drawn)

        self.cache(gone)
        run_loop([click_third, lambda _: terminal.Key("esc")])
        self.cache(gone)
        run_loop([lambda _: terminal.Key("up"), lambda _: terminal.Key("enter"), lambda _: terminal.Key("esc")])
        # Reading landing for Claude II while a notice waits keeps Enter on Claude III.
        heard = [[], ["job ended"]]
        live.heard = lambda: heard.pop(0) if heard else []
        self.cache(gone)
        with patch.object(menu, "show_notices", side_effect=lambda _: self.cache(
                {"anthropic": {"accounts": {"default": week(20), "second": week(50),
                                            "third": week(60)}}, "openai": week(10)})):
            run_loop([lambda drawn: third("point", drawn), lambda _: terminal.Key("enter"),
                      lambda _: terminal.Key("esc")])
        self.assertEqual(opened, [("anthropic", "third"), ("openai", "default"),
                                  ("anthropic", "third")])


if __name__ == "__main__":
    unittest.main()
