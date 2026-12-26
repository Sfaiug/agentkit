"""`Subscriptions` is one table: a row lit changes no other line, at any width from 40 up."""

import json
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu, terminal

HEAD, DAY = "plan left this week new week", 86400


class RowsKeepTheirSize(Sandbox):
    def test_a_row_lit_changes_no_other_line_and_shows_every_word(self):
        week = {"name": "weekly", "used": 4, "resets_at": 10000 + DAY, "window_secs": 7 * DAY}
        (config.STATE / "usage.json").write_text(json.dumps({"providers": {"openai": {
            "meters": [week, {**week, "scope": "Fable", "used": 83},
                       {**week, "name": "session", "used": 60, "window_secs": 5 * 3600}],
            "resets": 2}, "anthropic": {"meters": [{**week, "window_secs": 30 * DAY}],
                                        "reset_kinds": [{"kind": "c" * 60, "left": 1}]}}}))
        (config.STATE / "logins.json").write_text('{"openai": {"default": {"ends": 96400}}}')
        for width, head in ((120, HEAD), (60, HEAD), (44, HEAD[:19]), (40, HEAD[:19])):
            pages = []

            def matrix_key(_title, body, places, rows, here, top, *_a, **_kw):
                self.assertEqual(len(places), len(rows))    # one line each: a press moves one row
                pages.append([terminal.plain(line, spaced=True).rstrip() for line in body])
                self.assertLessEqual(max(map(terminal.cells, body)), width)
                at = rows.index(here) + 1
                return (None, rows[at], None, top) if at < len(rows) else ("back", here, None, top)
            with patch.object(menu, "matrix_key", matrix_key), \
                    patch.object(terminal, "width", return_value=width):
                menu.config_subscriptions(self.cfg, None)
            *lit, rest = pages
            self.assertEqual(rest[0].split(), head.split(), rest)
            for at, page in enumerate(lit, 1):        # row `at` lit, its name where it was
                self.assertEqual(page[at][:9], "› " + rest[at][2:9])
                self.assertEqual([*page[:at], len(page), *page[at + 1:len(pages)]],
                                 [*rest[:at], len(rest), *rest[at + 1:len(pages)]])
            self.assertRegex(lit[1][2], "^› ChatGPT .*sign in.* reset  remove$")
            self.assertIn("2 resets saved · Fable 17% left · 5h 40% left",
                          " ".join(" ".join(lit[1]).split()))
            self.assertIn("96% this month", rest[1])


if __name__ == "__main__":
    unittest.main()
