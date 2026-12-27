"""A subscription whose plan changed to one `money.price` cannot price asks for its price beside
its meter, opens `Subscriptions` lit on `→ enter its price` into `Money`'s shared field, and goes
quiet on every login of that plan once priced; on drawn screens with invented readings.
"""

from contextlib import redirect_stdout
import io
import json
import os
import re
import sys
import time
import unittest
from unittest.mock import Mock, patch

from fixtures.sandbox import Sandbox
from fixtures.subscriptions import number
from agentkit import config, history, menu, money, terminal, usage

DAY = 86400
WEEK = {"name": "weekly", "resets_at": 10000 + 3 * DAY, "window_secs": 604800, "used": 50}


class SubscriptionPriceQuestion(Sandbox):
    def setUp(self):
        super().setUp()
        self.cfg["providers"] = {"anthropic": {"mode": "subscription",
                                               "accounts": ["default", "second", "third"]}}
        self.cfg["money"] = {"currency": "EUR"}
        config.save(self.cfg)
        self.write_state({"default": ("pro", None), "second": ("Max 40x", None),
                          "third": ("Max 40x", None)},
                         [("default", 9000, "max 5x"), ("second", 8000, "pro"),
                          ("second", 9000, "max 20x"), ("third", 9000, "pro")])
        self.addCleanup(time.tzset)
        for patcher in (patch.object(terminal, "colour_depth", return_value=24),
                        patch.object(terminal, "width", return_value=120),
                        patch.dict(os.environ, {"TZ": "UTC", "LANG": "C.UTF-8", "LC_ALL": ""}),
                        patch.dict(money._BEFORE, clear=True)):
            self.stack.enter_context(patcher)
        time.tzset()
        self.amber = terminal.styled("━", "amber")[:-4]     # a bar in amber, however long

    def write_state(self, accounts, readings):
        (config.STATE / "usage.json").write_text(json.dumps({"fetched_at": 10000, "providers": {
            "anthropic": {"accounts": {a: {"meters": [WEEK]} for a in accounts}}}}))
        (config.STATE / "logins.json").write_text(json.dumps({"anthropic": {
            a: {"email": f"{a}@acme.test", "ends": ends, "plan": plan, "checked_at": 10000}
            for a, (plan, ends) in accounts.items()}}))
        history.path().unlink(missing_ok=True)
        history.keep_readings([("anthropic", a, "weekly", 50.0, 10000 + 3 * DAY, 604800.0,
                                float(at), "probe", plan, None) for a, at, plan in readings])

    def cell(self, cfg, label):
        return next(line for line in menu.usage_lines(cfg, 60)
                    if terminal.plain(line).startswith(label + " "))

    def amber_bar(self, line):
        """The whole amber-filled and border-empty bar expected for `line`'s 50% reading."""
        bar = re.search(r"  ([━╸─]+)  +50% left", terminal.ANSI.sub("", line))
        self.assertIsNotNone(bar, line)
        n = len(bar[1])
        full, rest = "━" * (n // 2) + "╸" * (n % 2), "─" * (n // 2)
        return "  " + terminal.styled(full, "amber") + terminal.styled(rest, "border") + "  "

    def test_cue_on_drawn_grid_quiet_neighbor_and_cached_across_draws(self):
        self.assertNotIn(self.amber, self.cell(self.cfg, "Claude I"))
        for name in ("Claude II", "Claude III"):
            shown = self.cell(self.cfg, name)
            self.assertIn(self.amber_bar(shown), shown)
        self.assertNotIn("needs you", terminal.plain(
            menu.usage_detail(self.cfg, number(self.cfg, "Claude I"), 120)))
        detail_ii = menu.usage_detail(self.cfg, number(self.cfg, "Claude II"), 120)
        asked = "needs you: enter its price"
        self.assertIn(terminal.styled(asked, "amber"), detail_ii)
        self.assertIn(f"Claude II  {asked} · plan changed from ULTRA to Max 40x · resets ",
                      terminal.plain(detail_ii, True))
        # on a phone the reason gives way, never what is asked
        self.assertEqual(f"Claude II  {asked}", terminal.plain(
            menu.usage_detail(self.cfg, number(self.cfg, "Claude II"), 44), True))
        with patch.object(history, "_connect", wraps=history._connect) as connect:
            for n in range(3):
                history.keep_readings([("openai", "default", "weekly", 5.0, 1.0, 604800.0,
                                        9100.0 + n, "probe", "plus", None)])
                menu.usage_lines(self.cfg, 120)
                menu.usage_detail(self.cfg, number(self.cfg, "Claude II"), 120)
            self.assertEqual([c for c in connect.call_args_list if c.kwargs.get("readonly")], [])
        cells = menu.usage_cells(self.cfg)
        self.assertTrue(menu.usage_lines(self.cfg, 120, rows=[],
                                         ending=[(None, None, None)] * len(cells), cells=cells))

    def test_click_opens_act_esc_keeps_cue_and_price_clears_every_login_and_counts(self):
        draws, frames, real_draw, real_frame = [], [], menu.draw, terminal.frame
        cell = ("usage", ("anthropic", "second"))
        click_ii = lambda: next(terminal.Key("click", col=(a + b) // 2, row=r)
                                for r, (_, ps, *_) in draws[-1]["spots"].items()
                                for a, b, at, *_ in ps if at == cell)
        key = lambda name, ch="": (lambda: terminal.Key(name, ch))
        script = iter([click_ii, key("enter"), *(key("char", c) for c in "99"), key("esc"),
                       key("enter"), *(key("char", c) for c in "360"), key("enter"),
                       key("esc"), key("esc")])
        for target, name, value in ((menu.orch, "listing", []), (menu.orch, "job_notices", []),
                                    (menu.Live, "probe", False), (sys.stdin, "isatty", True),
                                    (menu.usage, "collect", {}),
                                    (terminal, "Keyboard", Mock(**{"take.return_value": True}))):
            self.stack.enter_context(patch.object(target, name, return_value=value))
        for target, name in ((menu.Live, "watch"), (terminal, "sense")):
            self.stack.enter_context(patch.object(target, name))
        with patch.object(menu, "draw", side_effect=lambda *a, **kw: (
                draws.append(a[5]) or real_draw(*a, **kw))), \
                patch.object(terminal, "frame", side_effect=lambda t, b, k, *a, **kw: (
                    frames.append((t, "\n".join(b), terminal.plain(k)))
                    or real_frame(t, b, k, *a, **kw))), \
                patch.object(menu, "moving", side_effect=lambda *_a, **_kw: next(script)()), \
                patch.object(terminal, "read_key", side_effect=lambda *_a, **_kw: next(script)()), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(menu.loop(self.cfg, dry_run=True), 0)

        sub = [(b, k) for t, b, k in frames if t == "config · subscriptions"]
        self.assertIn("needs you: plan changed from ULTRA to Max 40x, no price in euros",
                      " ".join(terminal.plain(sub[0][0]).split()))
        self.assertIn("⏎ change the price", sub[0][1])
        self.assertIn("a month · empty: the list price", terminal.plain(sub[1][0]))
        self.assertIn("needs you:", sub[4][0])       # Esc kept the cue, its acts and the price lit
        self.assertRegex(terminal.plain(sub[4][0]), "› Claude II .* remove Claude III")
        self.assertIn("⏎ change the price", sub[4][1])
        self.assertNotIn(self.amber, sub[-1][0])
        self.assertIn(terminal.styled("?", "amber"), sub[0][0])
        self.assertNotIn("needs you:", terminal.plain(sub[-1][0]))
        saved = config.load()
        self.assertEqual(saved["money"]["paid"], {"EUR": {"anthropic": {"Max 40x": 360}}})
        self.assertNotIn(self.amber, self.cell(saved, "Claude II") + self.cell(saved, "Claude III"))
        rows = menu.plan_rows(saved, {("anthropic", "pro"): 1, ("anthropic", "Max 40x"): 2},
                              {}, lambda *_: "")
        self.assertEqual(rows[-1][:2], ("In all", "€738 a month"))

    def test_ending_soon_comes_first_and_offers_both_acts(self):
        self.cfg["providers"]["anthropic"]["accounts"] = ["default", "second"]
        config.save(self.cfg)
        self.write_state({"default": ("pro", None), "second": ("Max 40x", 10000 + 2 * DAY)},
                         [("second", 9000, "pro")])
        detail = terminal.plain(menu.usage_detail(self.cfg, number(self.cfg, "Claude II")))
        self.assertLess(detail.index("ends "), detail.index("needs you: enter its price"))
        frames, real_frame = [], terminal.frame
        keys = iter(map(terminal.Key, ("down", "left", "enter", "esc", "esc")))
        with patch.object(terminal, "frame", side_effect=lambda t, b, k, *a, **kw: (
                frames.append((terminal.plain("\n".join(b)), terminal.plain(k)))
                or real_frame(t, b, k, *a, **kw))), \
                patch.object(terminal, "read_key", side_effect=lambda *_a, **_kw: next(keys)), \
                redirect_stdout(io.StringIO()):
            menu.config_subscriptions(self.cfg, None)
        self.assertLess(frames[1][0].index("ends "), frames[1][0].index("needs you: plan changed"))
        self.assertTrue("⏎ sign in" in frames[1][1] and "⏎ change" in frames[2][1])
        self.assertIn("a month · empty: the list price", frames[3][0])

    def test_a_press_on_a_price_opens_it_unless_another_currency_stands_there_by_then(self):
        self.write_state({"second": ("Max 40x", 10000 + 2 * DAY)}, [])      # opens lit on `sign in`
        for way, opened in ("point", 1), ("click", 1), ("click", 0):
            def keys():
                row, line = next((n, line) for n, text in enumerate(frame.call_args.args[1], 3)
                                 if "Claude II " in (line := terminal.plain(text, spaced=True)))
                if not opened:                      # another window's change, before the next draw
                    config.save({**self.cfg, "money": {"currency": "USD"}})
                yield terminal.Key(way, col=line.index("?") + 1, row=row)
                yield from map(terminal.Key, ("enter", "esc") if way == "point" else ("esc",))
            script = keys()
            with patch.object(terminal, "read_key", side_effect=lambda *_a, **_kw: next(script)), \
                    patch.object(menu, "price_field", return_value="") as field, \
                    patch.object(terminal, "frame", wraps=terminal.frame) as frame, \
                    redirect_stdout(io.StringIO()):
                menu.config_subscriptions(self.cfg, None)
            self.assertEqual(field.call_count, opened, way)

    def test_a_price_asked_for_is_a_word_of_its_row_where_its_column_has_no_room(self):
        self.write_state({"default": ("pro", None), "second": ("Max 40x", 10000 + 2 * DAY)},
                         [("second", 9000, "pro")])
        keys = iter(map(terminal.Key, ("down", "right", "enter", "esc")))
        with patch.multiple(terminal, width=lambda: 40, colour_depth=lambda: 0,
                            read_key=lambda *_a, **_kw: next(keys)), \
                patch.object(menu, "price_field", return_value="") as field, \
                patch.object(terminal, "frame", return_value={}) as frame:
            menu.config_subscriptions(self.cfg, None)
        first, _, asked = ("\n".join(call.args[1]) for call in frame.call_args_list[:3])
        self.assertRegex(asked, r"› Claude II .* sign in \[price\] remove")
        self.assertEqual((first.count("price"), field.call_args.args[2]), (0, "Max 40x"))

    def test_a_price_typed_says_it_changed_only_where_its_save_changed_it(self):
        path, plan = config.HOME / config.CONFIG_NAME, "Max\x7f 40x"
        base, changed = path.read_text(), menu.New()
        self.addCleanup(sys.set_int_max_str_digits, sys.get_int_max_str_digits())
        sys.set_int_max_str_digits(640)             # an int of more digits is never written out
        for kept, typed, said, left in (
                ("180", None, "", 180), ("180", "", changed, None), ("180.0", "180", "", 180),
                ("180.0000000000000000000001", "180", changed, 180), ("true", "1", changed, 1),
                (hex(10 ** 640), None, "", None), (hex(10 ** 640), "19.50", changed, 19.5),
                ("", "", "", None), ("", "0", changed, 0),
                *(("", bad, "a price is a number like 180 or 180.50", None)
                  for bad in ("abc", " 180", "1.234", "1000001"))):
            with self.subTest(kept=kept[:30], typed=typed):
                path.write_text(base + (kept and "\n[money.paid.EUR.anthropic]\n"
                                                 f'"Max\\u007f 40x" = {kept}\n'))
                cfg = config.load()
                write = menu.setting(cfg, "subscriptions", "money", money.currency)[2]
                with patch.object(terminal, "field", return_value=typed):
                    answer = menu.price_field(cfg, "anthropic", plan, write, None)
                self.assertEqual((answer, type(answer)), (said, type(said)))
                self.assertEqual(money.typed(config.load(), "anthropic", plan, "EUR"), left)

    def test_a_table_however_deep_under_money_loads(self):
        with (config.HOME / config.CONFIG_NAME).open("a") as file:
            file.write("\n[money." + ".".join(["deep"] * 650) + "]\nvalue = 1\n")
        self.assertIn("deep", config.load()["money"])

    def test_a_currency_is_read_off_the_price_typed_with_it(self):
        for typed, read in (("$200", ("USD", "200")), ("180 €", ("EUR", "180")),
                            ("eur 180.5", ("EUR", "180.5")), ("180", (None, "180")),
                            ("€", ("EUR", "")), ("£9", (None, "£9"))):
            self.assertEqual(usage.amount_typed(typed), read)

    def test_never_asked_cases_stay_quiet_and_priced_skips_history(self):
        self.cfg["providers"]["anthropic"]["accounts"] = ["first", "same", "free", "none"]
        config.save(self.cfg)
        self.write_state({"first": ("Max 40x", None), "same": ("Max 40x", None),
                          "free": ("free", None), "none": (None, None)},
                         [("other", 9000, "pro"), ("same", 9000, "Max 40x"),
                          ("same", 8000, None), ("free", 9000, "pro"), ("none", 9000, "pro")])
        self.assertNotIn(self.amber, "\n".join(menu.usage_lines(self.cfg, 120)))
        for idx in range(1, 5):
            self.assertNotIn("needs you", terminal.plain(menu.usage_detail(self.cfg, idx, 120)))
        with patch.object(history, "_connect", side_effect=AssertionError("history queried")):
            self.assertIsNone(money.plan_before(self.cfg, "anthropic", "free"))
            self.assertIsNone(money.plan_before(self.cfg, "anthropic", "none"))


if __name__ == "__main__":
    unittest.main()
