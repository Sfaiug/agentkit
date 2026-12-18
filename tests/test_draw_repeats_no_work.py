"""A draw repeats no work an earlier one did: each character's width is looked up once a
process, and whether the new row's orchestrator is used up is asked where its reading changes.

The owner's report (18 Oct 2026): every key should answer within a tenth of a second.  A main
screen draw looked up the width of thousands of characters, the same few dozen each time.
Offline: a temporary HOME, fake seats, no terminal; the work is counted, not timed.
"""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, menu, motion, terminal  # noqa: E402


class NoWorkTwice(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        self.stack.enter_context(patch.object(terminal, "colour_depth", return_value=24))
        row = {"word": "working", "reason": "", "since": None}
        self.stack.enter_context(patch.object(menu, "seat_row_state",
                                              side_effect=lambda *_a, **_kw: dict(row)))
        self.seats = [{"name": name, "repo": "", "path": "", "created": 9000}
                      for name in ("acme-api", "acme-docs")]
        for name in ("acme-api", "acme-docs"):
            config.save_session(self.cfg, name, "opus", ["astra"])
            config.plan_path(name).write_text("- [x] a\n- [ ] b — étapes ━ 準備\n")

    def draw(self):
        with patch.object(terminal, "width", return_value=100), \
                patch.object(terminal, "height", return_value=30), \
                redirect_stdout(io.StringIO()) as out:
            menu.draw(self.cfg, self.seats, menu.KEYS, 0, "acme-api", {}, look=False, records=[])
        return out.getvalue()

    def test_a_second_draw_looks_up_no_character_s_width(self):
        first = self.draw()
        widths = self.stack.enter_context(patch.object(
            terminal.unicodedata, "east_asian_width", wraps=terminal.unicodedata.east_asian_width))
        self.assertEqual(self.draw(), first)
        self.assertEqual(widths.call_count, 0)
        texts = ("ab", "\033[1mab\033[0m", "━ é 準", "e\u0301")     # a wide one, a mark
        self.assertEqual([terminal.cells(text) for text in texts], [2, 2, 6, 1])

    def test_a_draw_checks_the_kept_theme_once(self):
        with patch.object(terminal, "THEME", None), \
                patch.object(terminal, "_kept", wraps=terminal._kept) as asked:
            self.draw()
            self.assertEqual(asked.call_count, 1)
            self.draw()
            self.assertEqual(asked.call_count, 2)

    def test_a_draw_after_lines_have_grown_calls_grow_line_no_more(self):
        clock = motion.Clock()
        with patch.object(terminal, "width", return_value=100), \
                patch.object(terminal, "height", return_value=30), \
                redirect_stdout(io.StringIO()):
            with patch.object(motion, "moment", return_value=10.0):
                menu.draw(self.cfg, self.seats, menu.KEYS, 0, "acme-api", {}, look=False,
                          records=[], clock=clock)
            with patch.object(motion, "moment",
                              return_value=10.0 + motion.GROW + motion.STAGGER + 1.0), \
                    patch.object(menu, "grow_line", wraps=menu.grow_line) as grew:
                menu.draw(self.cfg, self.seats, menu.KEYS, 0, "acme-api", {}, look=False,
                          records=[], clock=clock)
                self.assertEqual(grew.call_count, 0)
                self.assertEqual(clock.grows, {})

    def test_the_new_row_is_asked_of_where_its_reading_changes_and_never_at_a_draw(self):
        def week(used):       # Claude's, as a probe landing writes it
            (config.STATE / "usage.json").write_text(json.dumps({
                "fetched_at": 10000, "providers": {"anthropic": {"resets": 0, "meters": [
                    {"name": "weekly_all", "used": used, "resets_at": 10000 + 86400,
                     "window_secs": 604800}]}}}))

        def frame(rows=None):
            with patch.object(terminal, "width", return_value=100), \
                    patch.object(terminal, "height", return_value=30), \
                    redirect_stdout(io.StringIO()) as out:
                menu.draw(self.cfg, [], menu.BORN_KEYS, 0, menu.BORN, {}, look=False,
                          groups=menu.born_groups(([], [], 0, []), new), rows=rows)
            return out.getvalue()

        def said():           # what the row warns of, and whether what Enter starts on is spent
            return new["spent"][:19], menu.usage.model_spent(self.cfg, "opus", new["providers"])[0]

        week(100)
        with patch.object(menu, "waited", side_effect=lambda read, *_a, **_kw: read()):
            new = menu.born([])
        asked = self.stack.enter_context(patch.object(menu, "born_spent", wraps=menu.born_spent))
        reads = self.stack.enter_context(patch.object(
            menu.staffing, "_cached_providers", wraps=menu.staffing._cached_providers))
        self.assertIn("Opus 5.5 is used up", frame())
        week(10)              # its week opens again: a draw alone draws the row as it stands
        self.assertIn("Opus 5.5 is used up", frame())
        self.assertEqual((said(), asked.call_count, reads.call_count),
                         (("Opus 5.5 is used up", True), 0, 2))
        # `loop`'s frame is one read of the cache, the row's and its meters', asked of once
        self.assertIn("90% left", frame(menu.born_rows(self.cfg, new)))
        self.assertEqual((said(), asked.call_count, reads.call_count), (("", False), 1, 3))
        new["typed"] = "a"    # a key a minute on: the cache reads as it did, its budget aside
        with patch.object(menu.time, "time", return_value=10060):
            self.assertIn("90% left", frame(menu.born_rows(self.cfg, new)))
        self.assertEqual((said(), asked.call_count, reads.call_count), (("", False), 1, 4))
        week(100)             # a reading nobody can ask it of, asked of once: the row stays
        with patch.object(menu.usage, "model_spent", side_effect=KeyError("name")):
            menu.born_rows(self.cfg, new)       # on the last it was asked of
            menu.born_rows(self.cfg, new)
        self.assertEqual((said(), asked.call_count), (("", False), 2))
        with patch.object(menu.time, "time", return_value=10000 + 86400):
            menu.born_rows(self.cfg, new)       # its week ran out: news, by the clock alone
        self.assertEqual(asked.call_count, 3)


if __name__ == "__main__":
    unittest.main()
