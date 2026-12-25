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
        history.keep_readings([       # (days ago, weeks ago its window is, used)
            ("openai", "default", "weekly", used, 10000 + (1 - 7 * back) * DAY, 7 * DAY,
             10000 - ago * DAY, "probe", None, None) for ago, back, used in (
                 (28.1, 4, 60), (28, 4, 97), (14.1, 2, 88), (14, 2, 85),
                 (13.01, 2, 0),       # fallen before its end moves: one reset, not two
                 (7, 1, 96), (5, 0, 4), (4.9, 1, 96))])       # the last a late echo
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

    def test_a_press_moves_a_row_on_a_short_screen_too_and_the_lines_under_stay_seen(self):
        self.cfg["providers"]["openai"]["accounts"] = logins = ["default", *"bcdef"]
        config.save(self.cfg)
        (config.STATE / "logins.json").write_text(json.dumps({"openai": {
            login: {"email": f"{login}@acme.test"} for login in logins}}))
        frames, keys = [], iter(map(terminal.Key, [*["down"] * 5, "esc"]))
        with patch.object(terminal, "frame", lambda _title, lines, *_a, **_kw: frames.append(
                terminal.plain("\n".join(lines)))), \
                patch.object(terminal, "read_key", lambda *_a, **_kw: next(keys)), \
                patch.object(terminal, "height", return_value=12):
            menu.config_subscriptions(self.cfg, None, ("openai", "default"))
        for login, shown in zip(logins, frames, strict=True):
            self.assertIn(f"{login}@acme.test", shown)


if __name__ == "__main__":
    unittest.main()
