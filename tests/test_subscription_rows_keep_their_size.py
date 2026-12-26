"""`Subscriptions` is one table: a row lit changes no other line, at any width from 40 up."""

import json
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu, table, terminal


class RowsKeepTheirSize(Sandbox):
    def test_a_row_lit_changes_no_other_line_and_shows_every_word(self):
        head, day = "plan left this week new week", 86400
        week = {"name": "weekly", "used": 4, "resets_at": 10000 + day, "window_secs": 7 * day}
        (config.STATE / "usage.json").write_text(json.dumps({"providers": {"openai": {
            "meters": [week, {**week, "scope": "Fable", "used": 83},
                       {**week, "name": "session", "used": 60, "window_secs": 5 * 3600}],
            "resets": 2, "plan": "X Premium"}, "anthropic": {"meters": [
                {**week, "window_secs": 30 * day}], "resets": 1, "reset_kinds": [
                {"kind": "c" * 60, "left": 1, "usable": True}]},
            "meta": {"meters": [{**week, "used": 100, "window_secs": None}]}}}))
        (config.STATE / "logins.json").write_text('{"openai": {"default": {"ends": 96400}}}')
        for width, cols in ((120, head), (60, head), (46, head[:19]), (40, head[5:19])):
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
            self.assertFalse(any(line.endswith(" ") for line in rest[1:len(pages)]))
            for at, page in enumerate(lit, 1):        # row `at` lit, its name where it was
                self.assertEqual(page[at][:9], "› " + rest[at][2:9])
                self.assertEqual([*page[:at], len(page), *page[at + 1:len(pages)]],
                                 [*rest[:at], len(rest), *rest[at + 1:len(pages)]])
            self.assertRegex(lit[1][2].rstrip(), "^› ChatGPT .*sign in.* reset  remove$")
            self.assertIn("2 resets saved · Fable 17% left · 5h 40% left",
                          terminal.plain(" ".join(lit[1])))
            self.assertIn("96% this month", rest[1])
        self.assertTrue(table.laid(("", "x"), (), [(1, ("a", "b"))], 40, 1)[0][1].startswith("› a"))


if __name__ == "__main__":
    unittest.main()
