"""A lit row changes no other line of Subscriptions and moves no mark on Machines from 40 cells."""

import io
import itertools
import json
import os
import re
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, machines_page, menu, table, terminal


class RowsKeepTheirSize(Sandbox):
    def test_a_row_lit_changes_no_other_line_and_shows_every_word(self):
        head, priced, day = "plan new week", "plan $ a month new week", 86400
        week = {"name": "weekly", "used": 4, "resets_at": 10000 + day, "window_secs": 7 * day}
        (config.STATE / "usage.json").write_text(json.dumps({"providers": {"openai": {
            "meters": [week, {**week, "scope": "Fable", "used": 83},
                       {**week, "name": "session", "used": 60, "window_secs": 5 * 3600}],
            "resets": 2, "plan": "X Premium"}, "anthropic": {"plan": "found", "meters": [
                {**week, "window_secs": 30 * day}], "resets": 1, "reset_kinds": [
                {"kind": "c" * 40, "left": 1, "usable": True}]},
            "meta": {"plan": "pro", "meters": [{**week, "used": 100, "window_secs": None}]}}}))
        (config.STATE / "logins.json").write_text('{"openai": {"default": {"ends": 96400}}}')
        paid = {"openai": {"X Premium": 1172.9}, "meta": {"pro": 23.02}}
        self.cfg["money"] = {"paid": {"USD": paid}}
        config.save(self.cfg)
        for width, cols in ((120, priced), (88, priced), (87, head), (60, head), (40, head)):
            pages = []
            def matrix_key(_title, body, places, rows, here, top, *_a, **_kw):
                self.assertEqual(len(places), len(rows))    # one line each: a press moves one row
                pages.append([terminal.plain(line, spaced=True) for line in body])
                self.assertLessEqual(max(map(terminal.cells, body)), width)
                at = rows.index(here) + 1
                return (None, rows[at], None, top) if at < len(rows) else ("back", here, None, top)
            with patch.object(menu, "matrix_key", matrix_key), patch.multiple(
                    terminal, colour_depth=lambda: 24 if width == 40 else 0, width=lambda: width):
                menu.config_subscriptions(self.cfg, None)
            *lit, rest = pages
            self.assertEqual(rest[0].split(), cols.split(), rest)
            at = rest[0].find("$ a month")    # what each plan costs, over a rule and their sum
            self.assertEqual([line[at:at + 9] for line in rest[1:9]] if at > 0 else rest[7:8], [
                "        ?", " 1,172.90", "    23.02", *["        –"] * 3, "─" * 9, " 1,195.92"]
                if cols == priced else [""])
            self.assertFalse(any(line.endswith(" ") for line in rest[1:len(pages)]))
            # row `at` lit, its name where it was, and where there is room its price
            stays = rest[0].index("new week") if width > 100 else 9
            for at, page in enumerate(lit, 1):
                row = "› " + rest[at][2:stays]
                if cols == priced:      # Claude's and Meta's price lit, in the blanks beside it
                    row = re.sub(r" (\?|23\.02) ", r"[\1]", row)
                self.assertEqual(page[at][:stays].rstrip(), row.rstrip())
                self.assertEqual([*page[:at], len(page), *page[at + 1:len(pages)]],
                                 [*rest[:at], len(rest), *rest[at + 1:len(pages)]])
            self.assertRegex(lit[1][2].rstrip(), "^› ChatGPT .*sign in.* reset  remove$")
            self.assertIn("2 resets saved · Fable 17% left · 5h 40% left",
                          terminal.plain(" ".join(lit[1])))
        self.assertTrue(table.laid(("", "x"), (), [(1, ("a", "b"))], 40, 1)[0][1].startswith("› a"))

    def test_a_lit_machine_s_marks_stand_where_every_other_row_s_do(self):
        whole = "■ builds", "□ tests", "rename", "make home", "remove"
        cells = "━" * 10 + "  124%", "━" * 10 + "  48%", "111 GB", "11 min", *whole[:2], ""
        for name, width, on in itertools.product(("acme", "a" * 20), range(40, 121), range(5)):
            rows = [((n,), (name + str(n), *cells)) for n in range(2)]      # a name cut to a third
            lines, places = table.laid(
                machines_page.COLUMNS, machines_page.NARROWER, rows, width, (0,),
                {(0,): [(word, word) for word in whole]}, on, own=(5, 6), runs=True)
            lit, other = (terminal.plain(line, True).ljust(width) for line in lines[1:])
            with self.subTest(name=name, width=width, on=on):
                self.assertEqual(lit.index("builds"), other.index("builds"))
                self.assertTrue(name in other or "…" in other)
                # both marks and the lit word, each whole where a click does it
                spots = sorted(places[1][1][:-1])
                stood = [(what, lit[start - 1:end].strip(" []"))
                         for start, end, cell, _, what in spots if isinstance(cell, int)]
                self.assertEqual([what for what, _ in stood], [text for _, text in stood])
                self.assertLessEqual({*whole[:2], whole[on]}, {text for _, text in stood})
                # past the others an arrow to the next, both where the row has the cells for them
                words = [whole.index(text) for _, text in stood]
                ends = {("←", words[2] - 1), ("→", words[-1] + 1)} - {("←", 1), ("→", 5)}
                arrows = {(cell, what) for *_, cell, _, what in spots if not isinstance(cell, int)}
                self.assertTrue(arrows == ends or arrows < ends and
                                spots[2][0] - spots[1][1] - 1 < table.ARROW, lit)

    def test_a_price_and_the_sum_take_no_other_column_or_line_off_the_page(self):
        accounts = ["default", "two", "three"]
        self.cfg["providers"] = {"anthropic": {"mode": "subscription", "accounts": accounts}}
        config.save(self.cfg)
        week = {"name": "weekly", "used": 40, "resets_at": 96400, "window_secs": 7 * 86400}
        (config.STATE / "usage.json").write_text(json.dumps({"providers": {"anthropic": {
            "accounts": {account: {"meters": [week]} for account in accounts}}}}))
        for plan, width, height, price, total in (
                ("pro", 100, 16, True, True), ("pro", 100, 15, True, False),
                ("pro", 100, 12, True, False), (None, 40, 16, True, False)):
            (config.STATE / "logins.json").write_text(json.dumps({"anthropic": {
                account: {"plan": plan, "email": "owner@acme.test"} for account in accounts}}))
            with self.subTest(plan=plan, width=width, height=height), patch.multiple(
                    terminal, width=lambda: width, height=lambda: height,
                    read_key=lambda *_a, **_kw: terminal.Key("esc")), \
                    patch.object(terminal, "frame", return_value={}) as frame:
                menu.config_subscriptions(self.cfg, None)
                shown = terminal.plain("\n".join(frame.call_args[0][1]), spaced=True)
                self.assertEqual([text in shown for text in (
                    "$ a month", "─" * 9, "new week", "owner@acme.test")],
                    [price, total, True, True], shown)

    def test_pointing_at_a_standing_word_keeps_the_words_in_place(self):
        words = [("reset weekly", "w"), ("reset Fable", "f"), ("remove", "r")]
        rows = [(1, ("Claude", "max", "60%", "Sun"))]
        draw = lambda width, on, was=None: table.laid(
            ("", "plan", "left this week", "new week"), (3, 1), rows, width, 1, {1: words}, on, was)
        with patch.object(terminal, "colour_depth", return_value=0):
            _, places = draw(40, None)
            self.assertEqual([cell[4] for cell in places[1][1][:-1]], ["w", "f", 2])
            _, at_remove = draw(40, 2, places)
            self.assertEqual([cell[4] for cell in at_remove[1][1][:-1]], [0, "f", "r"])
            # lighting an already-standing word keeps both words in the same columns
            lines, hovered = draw(40, 1, at_remove)
            self.assertEqual(hovered[1], at_remove[1])
            self.assertIn("[reset Fable] remove", lines[1])
            # moving left brings the hidden word back; widening restores them all
            _, left = draw(40, 0, hovered)
            self.assertEqual([cell[4] for cell in left[1][1][:-1]], ["w", "f", 2])
            _, wide = draw(80, 1, hovered)
            self.assertEqual([cell[4] for cell in wide[1][1][:-1]], ["w", "f", "r"])
            # beside a word with room for one arrow alone stands the one to the next
            self.assertEqual([cell[4] for cell in draw(27, 1)[1][1][1][:-1]], ["f", 2])
            with patch.object(terminal, "utf8", return_value=False):
                self.assertIn(" < [reset Fable] remove", draw(40, 1, at_remove)[0][1])
                self.assertIn("[reset weekly] reset Fable  >", draw(40, 0, hovered)[0][1])
            # The last word fits in the space its arrow leaves. Hovering keeps it there.
            words = [(word, word) for word in (
                "sign in", "reset standard", "reset Fable", "reset 5h", "remove")]
            lines, places = draw(44, 2)
            self.assertIn("← [reset Fable] reset 5h  remove", lines[1])
            self.assertEqual(draw(44, 3, places)[1], places)
        # hovering the left of `reset Fable` after moving to `remove`, then clicking, spends Fable
        (config.STATE / "usage.json").write_text(json.dumps({"providers": {"anthropic": {
            "resets": 4, "reset_kinds": [{"kind": "weekly", "left": 1, "usable": True},
                                         {"kind": "Fable", "left": 3, "usable": True}]}}}))
        reader, writer = os.pipe()
        self.addCleanup(os.close, writer)
        stdin = self.stack.enter_context(os.fdopen(reader, "rb", buffering=0))
        spent, read_key = [], terminal.read_key

        def send(data):
            os.write(writer, data)
            return read_key(0)

        def screen_row():
            return next((n, plain) for n, drawn in enumerate(terminal.on_screen(), 1)
                        if (plain := terminal.plain(drawn, spaced=True)).startswith("› Claude"))

        def keys():
            for _ in range(3):
                yield send(b"\x1b[C")
            # the arrow before them lights the word it leads to, and spends nothing
            row, line = screen_row()
            col = line.index("←") + 1
            yield send(f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode())
            self.assertIn("[reset weekly] →", screen_row()[1])
            self.assertEqual(spent, [])
            for _ in range(2):
                yield send(b"\x1b[C")
            row, line = screen_row()
            self.assertIn("reset Fable [remove]", line)
            col = line.index("reset Fable") + 2
            yield send(f"\x1b[<35;{col};{row}M".encode())
            self.assertIn("[reset Fable] remove", screen_row()[1])
            click = f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode()
            yield send(click)
            self.assertIn("spend it?  yes [no]", screen_row()[1])
            os.write(writer, click + b"\x1b[D\r\x1b")     # the question itself takes no press
            while True:         # one read more where the pointer, over what came up, is due first
                yield read_key(0)

        with patch.object(sys, "stdin", stdin), redirect_stdout(io.StringIO()), \
                patch.multiple(terminal, width=lambda: 40, utf8=lambda: True,
                               colour_depth=lambda: 0, _KEYED=b"", _POINTER=None,
                               _SPOTS={}, _POINTED=terminal.Spot(), _MOVED=0.0, _NEXT=None,
                               _HELD=None), \
                patch.object(terminal, "read_key", side_effect=keys()), \
                patch.object(menu, "config_spend_reset",
                             side_effect=lambda cfg, picked, kind, on: spent.append(kind)):
            menu.config_subscriptions(self.cfg, None, ("anthropic", "default"))
        self.assertEqual(spent, ["Fable"])


if __name__ == "__main__":
    unittest.main()
