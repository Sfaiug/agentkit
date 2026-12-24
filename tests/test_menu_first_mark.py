"""A seat put first has `■ first` beside its name on the main screen, where no word gives way for
any such seat's; else each has its `■` in the gutter after its number, clear of the highlight's `›`."""

import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu, terminal


class FirstMark(Sandbox):
    def rows(self, *first):
        rows = []
        for name in ("fix-api", "acme-documents", *first[1:]):
            config.save_session(self.cfg, name, "opus", ["opus"])
            config.set_seat_first(name, name in first)
            info = menu.v5o_seat_info(self.cfg, 1, {"name": name, "created": 1}, [], {}, {}, 1)
            rows.append(dict(info, word="working", count="working", tasks=[{}]))
        return rows

    def test_the_mark_ends_the_names_column_where_no_word_gives_way(self):
        rows = self.rows("fix-api")
        for utf8, width, drawn in (
                (True, 70, "  1  fix-api  ■ first  Opus 5.5 xhigh  ● working  no plan yet · 1 task"),
                (True, 69, "  1■ fix-api         Opus 5.5 xhigh  ● working  no plan yet · 1 task"),
                (False, 69, "  1  fix-api  # first  Opus 5.5 xhigh  * working  no plan yet, 1 task")):
            with self.subTest(utf8=utf8, width=width), patch.object(terminal, "utf8", return_value=utf8):
                self.assertEqual(terminal.plain(menu.v5o_seat_blocks(rows, width)[0][0], True), drawn)

    def test_every_seat_put_first_shows_it_one_way_at_every_width(self):
        rows, ways = self.rows("fix-api", "acme-billing-exports"), set()
        with patch.object(terminal, "utf8", return_value=True), \
                patch.object(terminal, "colour_depth", return_value=256):
            for width in range(40, 121):
                with self.subTest(width=width):
                    heads = [block[0] for block in menu.v5o_seat_blocks(rows, width)]
                    one, other, two = (terminal.plain(head, True) for head in heads)
                    self.assertNotIn("■", other)
                    self.assertEqual("■ first" in one, "■ first" in two)
                    ways.add("■ first" in one)
                    self.assertEqual((one[3], two[3]), (" ", " ") if "■ first" in one else ("■", "■"))
                    self.assertEqual(terminal.plain(terminal.highlight(heads[0]), True).rstrip(), "›" + one[1:])
        self.assertEqual(ways, {True, False})

    def test_a_name_cut_at_a_word_is_measured_as_drawn(self):
        name = "acme-integration-api checklist"
        config.save_session(self.cfg, name, "opus", ["opus"])
        config.set_seat_first(name, True)
        info = menu.v5o_seat_info(self.cfg, 1, {"name": name, "created": 1}, [], {}, {}, 1)
        info.update(word="working", count="working", bar=(1, 8))
        with patch.object(terminal, "utf8", return_value=True):
            self.assertEqual(terminal.plain(menu.v5o_seat_blocks([info], 70)[0][0], True),
                             "  1  acme-integration-api…  ■ first  Opus 5.5 xhigh  ● working  1 of 8")


if __name__ == "__main__":
    unittest.main()
