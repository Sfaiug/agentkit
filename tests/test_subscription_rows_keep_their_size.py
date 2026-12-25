"""`Subscriptions` is one table: a row lit changes no other line, at any width from 40 up."""

import json
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, history, menu, terminal

HEAD, DAY = "plan left this week new week % used before", 86400


class RowsKeepTheirSize(Sandbox):
    def test_a_row_lit_changes_no_other_line_and_shows_every_word(self):
        week = {"name": "weekly", "used": 4, "resets_at": 10000 + DAY, "window_secs": 7 * DAY}
        (config.STATE / "usage.json").write_text(json.dumps({"providers": {"openai": {
            "meters": [week, {**week, "scope": "Fable", "used": 83}], "resets": 2}}}))
        (config.STATE / "logins.json").write_text('{"openai": {"default": {"ends": 96400}}}')
        history.keep_readings([
            ("openai", "default", "weekly", used, 10000 + (1 - 7 * back) * DAY, 7 * DAY,
             10000 - 7 * back * DAY + at, "probe", None, None) for at, (back, used) in enumerate((
                 (4, 60), (4, 97), (2, 88), (2, 85), (1, 96), (0, 4)))])
        for width, head, ends in ((120, HEAD, " 97    –   88   96"), (60, HEAD[:28], ""),
                                  (44, HEAD[:19], "96%"), (40, HEAD[:19], "96%")):
            pages = []

            def matrix_key(_title, body, _places, rows, here, top, *_a, **_kw):
                pages.append([terminal.plain(line, spaced=True).rstrip() for line in body])
                self.assertLessEqual(max(map(terminal.cells, body)), width)
                at = rows.index(here) + 1
                return (None, rows[at], None, top) if at < len(rows) else ("back", here, None, top)
            with patch.object(menu, "matrix_key", matrix_key), \
                    patch.object(terminal, "width", return_value=width):
                menu.config_subscriptions(self.cfg, None)
            *lit, rest = pages
            self.assertEqual((rest[0].split(), rest[2].endswith(ends)), (head.split(), True), rest)
            for at, page in enumerate(lit, 1):        # row `at` lit
                self.assertEqual([*page[:at], len(page), *page[at + 1:len(pages)]],
                                 [*rest[:at], len(rest), *rest[at + 1:len(pages)]])
            self.assertRegex(lit[1][2], "^› ChatGPT .*sign in.* reset  remove$")
            self.assertIn("2 resets saved · Fable 17% left", " ".join(" ".join(lit[1]).split()))


if __name__ == "__main__":
    unittest.main()
