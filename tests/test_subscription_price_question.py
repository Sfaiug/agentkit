"""A subscription whose plan changed to one `money.price` cannot price asks for its price beside
its meter, opens `Subscriptions` lit on its price, typed in its own cell, and goes quiet on every
login of that plan once priced; on drawn screens with invented readings.
"""

from contextlib import redirect_stdout
import io
import itertools
import json
import os
import re
import sys
import time
import unittest
from unittest.mock import Mock, patch

from fixtures.sandbox import Sandbox
from fixtures.subscriptions import number
from agentkit import config, history, kept_count, logins, menu, money, terminal, usage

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
        self.assertIn("Max 40x ━", terminal.plain(sub[1][0]))      # typed where the `?` stood
        self.assertIn("needs you:", sub[4][0])       # Esc kept the cue, its acts and the price lit
        self.assertRegex(terminal.plain(sub[4][0]), "› Claude II .* remove Claude III")
        self.assertIn("⏎ change the price", sub[4][1])
        self.assertNotIn(self.amber, sub[-1][0])
        self.assertIn(terminal.styled("?", "amber"), sub[0][0])
        self.assertNotIn("needs you:", terminal.plain(sub[-1][0]))
        saved = config.load()
        self.assertEqual(saved["money"]["paid"], {"EUR": {"anthropic": {"Max 40x": 360}}})
        self.assertNotIn(self.amber, self.cell(saved, "Claude II") + self.cell(saved, "Claude III"))
        self.assertIn(" 738 ", terminal.plain(sub[-1][0]))      # with €18 for pro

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
        self.assertIn("⏎ save", frames[3][1])

    def test_a_price_asked_for_is_a_word_of_its_row_where_its_column_has_no_room(self):
        self.write_state({"default": ("pro", None), "second": ("Max 40x", 10000 + 2 * DAY)},
                         [("second", 9000, "pro")])
        keys = iter(map(terminal.Key, ("down", "right", "enter", "esc")))
        with patch.multiple(terminal, width=lambda: 40, colour_depth=lambda: 0,
                            read_key=lambda *_a, **_kw: next(keys)), \
                patch.object(menu, "price_field",
                             side_effect=lambda *args: args[3]("36") and "") as field, \
                patch.object(terminal, "frame", return_value={}) as frame:
            menu.config_subscriptions(self.cfg, None)
        first, _, asked, typed = ("\n".join(call.args[1]) for call in frame.call_args_list[:4])
        self.assertRegex(asked, r"› Claude II .* sign in \[price\] remove")
        self.assertRegex(typed, r"(?m)^ +€ a month$(.*\n)+› Claude II +\[36\]")
        self.assertEqual((first.count("price"), field.call_args.args[2]), (0, "Max 40x"))

    def test_a_price_typed_says_it_changed_only_where_its_save_changed_it(self):
        path, plan = config.HOME / config.CONFIG_NAME, "Max\x7f 40x"
        base, changed = path.read_text(), menu.New()
        self.addCleanup(sys.set_int_max_str_digits, sys.get_int_max_str_digits())
        sys.set_int_max_str_digits(640)             # an int of more digits is never written out
        for kept, typed, said, left in (
                ("180", None, "", 180), ("180", "", changed, None), ("180.0", "180", "", 180),
                ("180", "180.0", "", 180), ("true", "1", changed, 1),
                (hex(10 ** 640), None, "", None), (hex(10 ** 640), "19.50", changed, 19.5),
                ("", "", "", None), ("", "0", changed, 0), ("", "10,92", changed, 10.92),
                ("10.92", "10,92 €", "", 10.92),
                *(("", bad, "a price is a number like 180 or 180.50", None)
                  for bad in ("abc", " 180", "1.234", "1,234", "1,2.3", "1000001"))):
            with self.subTest(kept=kept[:30], typed=typed):
                path.write_text(base + (kept and "\n[money.paid.EUR.anthropic]\n"
                                                 f'"Max\\u007f 40x" = {kept}\n'))
                cfg = config.load()
                with patch.object(terminal, "field", return_value=typed):
                    answer = menu.price_field(cfg, "anthropic", plan, None, 6)
                self.assertEqual((answer, type(answer)), (said, type(said)))
                self.assertEqual(money.typed(config.load(), "anthropic", plan, "EUR"), left)

    def test_a_login_just_added_asks_only_whether_its_price_is_right(self):
        self.stack.enter_context(patch.object(kept_count, "used_before", return_value={
            "anthropic": {"default": [94, 100, None, 88]}}))
        asks, first = "is what I pay another price", {"default": ("pro", None)}
        buttons = {"add": "+ add a subscription", "keep": "is what I pay", "other": "another price"}

        def add(c, _):
            accounts = c["providers"]["anthropic"]["accounts"]
            if "new" not in accounts:       # back out of a second add
                accounts.append("new")
                config.save(c)

        self.cfg["providers"]["anthropic"]["accounts"] = [*first]
        for wide, (plan, cost, keys, paid, waits) in itertools.product((80, 110), (
                ("max 5x", 90, "enter", None, None), ("max 5x", 90, "right enter 9 5 enter", 95, None),
                ("free", 0, "enter", None, None), ("pro", 18, "enter", None, None),
                ("max 5x", 90, "left enter right enter", None, None),
                ("max 5x", 90, "down up enter", None, None),
                ("max 5x", 90, "add keep", None, None),
                ("pro", 18, "up other 1 5 enter", 15, None),
                ("pro", 18, "down other esc", None, None),
                ("pro", 18, "+ other esc", None, None),
                ("pro", 18, "120 up enter 95 esc down enter", None, None),  # resized as one is typed
                ("Max 40x", None, "", None, None),              # a plan of no known price
                ("max 5x", None, "", None, "claude"))):         # a run waits for its security key
            config.save(self.cfg)
            self.write_state(first, [])
            lines, frame = [], terminal.frame

            def drawn(title, body, keys, *args, **kw):
                lines[:] = [terminal.plain(line, spaced=True) for line in [*body, keys]]
                return frame(title, body, keys, *args, **kw)

            def shown():
                return terminal.plain(" ".join(lines))

            def keyed():
                nonlocal wide
                yield from map(terminal.Key, ("down", "enter"))
                if paid:                            # its plan named by its first reading alone
                    self.assertNotIn(asks, shown())
                    yield from map(terminal.Key, ("right", "enter"))    # keep it on the removal card
                    path = config.STATE / "usage.json"
                    reading = json.loads(path.read_text())
                    reading["providers"]["anthropic"]["accounts"]["new"]["plan"] = plan
                    path.write_text(json.dumps(reading))
                    yield terminal.Key("resize")
                if keys:
                    self.assertIn(f"€{cost} {asks}", shown())
                    self.assertIn(f"⏎ €{cost} is what I pay", shown())
                else:
                    self.assertNotIn("is what I pay", shown())
                self.assertIn("€ a month", shown())       # what is asked about
                self.assertEqual("% used before" in shown(), wide > 80 and not keys)     # nor covered by it
                for k in f"{keys} esc".split():
                    if k in ("120", "95"):
                        wide = int(k)
                        yield terminal.Key("resize")
                        self.assertEqual("% used before" in shown(), wide == 120)
                    elif k in buttons:
                        word = buttons[k]
                        yield next(terminal.Key("click", col=line.index(word) + 1, row=row)
                                   for row, line in enumerate(lines, 3) if word in line)
                    else:
                        yield terminal.Key("char", k) if len(k) == 1 else terminal.Key(k)
                    if k == "left":
                        self.assertNotIn("⏎", lines[-1])     # on the login itself
                    if k in ("up", "down", "add", "right"):
                        self.assertIn(asks, shown())
                    if k == "other":
                        self.assertIn("› Claude II", shown())
                        self.assertIn("⏎ save", shown())
                        self.assertIn("  + add a subscription", lines)
            with self.subTest(wide=wide, plan=plan, keys=keys, waits=waits), redirect_stdout(io.StringIO()), \
                    patch.multiple(terminal, frame=drawn, read_key=Mock(side_effect=keyed()),
                                   width=lambda: wide), \
                    patch.object(menu, "config_add_provider", add), \
                    patch.object(menu, "config_remove_provider", return_value=""), \
                    patch.object(menu, "key_harness", lambda login, _: waits if login == (
                        "anthropic", "new") else None), \
                    patch.object(logins, "renewed", lambda *_: self.write_state(
                        {**first, "new": (None if paid else plan, None)}, [])):
                menu.config_subscriptions(self.cfg, None)
                self.assertNotIn(asks, shown())
                self.assertIn("⏎ sign in" if waits else "⏎ change the price", shown())
                self.assertEqual(config.load()["money"].get("paid"),
                                 paid and {"EUR": {"anthropic": {plan: paid}}})

    def test_config_s_row_counts_one_login_and_a_plan_that_costs_nothing(self):
        self.write_state({"default": ("free", None)}, [])
        rows = menu.usage_rows(self.cfg)
        self.assertEqual(menu.subscriptions_value(self.cfg, rows[:1]),
                         [[("1 login", "muted")], [("€0 a month", "muted")]])

    def test_a_table_however_deep_under_money_loads(self):
        with (config.HOME / config.CONFIG_NAME).open("a") as file:
            file.write("\n[money." + ".".join(["deep"] * 650) + "]\nvalue = 1\n")
        self.assertIn("deep", config.load()["money"])

    def test_a_currency_is_read_off_the_price_typed_with_it(self):
        for typed, read in (("$200", ("USD", "200")), ("180 €", ("EUR", "180")),
                            ("eur 180.5", ("EUR", "180.5")), ("180", (None, "180")),
                            ("€", ("EUR", "")), ("£9", ("GBP", "9"))):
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
