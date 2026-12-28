"""A seat put first has its `■` on the main screen in a cell every row keeps free between its number
and its name, so putting one first, or taking it back, moves no word."""

import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu, terminal

NAMES = "fix-api", "acme-documents", "acme-billing-exports"


class FirstMark(Sandbox):
    def info(self, name, first, **drawn):
        config.save_session(self.cfg, name, "opus", ["opus"])
        config.set_seat_first(name, first)
        info = menu.v5o_seat_info(self.cfg, 1, {"name": name, "created": 1}, [], {}, {}, 1)
        return dict(info, word="working", count="working", **drawn)

    def test_every_word_stands_where_it_did_as_a_seat_is_put_first(self):
        ways = [(first, [self.info(name, name in first, tasks=[{}]) for name in NAMES])
                for first in ((), NAMES[:1], NAMES)]
        for utf8, mark in (True, "■"), (False, "#"):
            for width in range(40, 121):
                with self.subTest(width=width, utf8=utf8), \
                        patch.object(terminal, "utf8", return_value=utf8), \
                        patch.object(terminal, "colour_depth", return_value=256):
                    drawn = []
                    for first, infos in ways:
                        at = menu.v5o_column_widths(infos, width)["names"] - 2
                        blocks = menu.v5o_seat_blocks(infos, width)
                        lines = [[terminal.plain(line, True) for line in block] for block in blocks]
                        self.assertEqual([head[at] for head, *_ in lines],
                                         [mark if name in first else " " for name in NAMES])
                        lit = terminal.plain(terminal.highlight(blocks[0][0]), True).rstrip()
                        self.assertEqual(lit, ("›" if utf8 else ">") + lines[0][0][1:])
                        drawn.append([[head[:at] + " " + head[at + 1:], *under]
                                      for head, *under in lines])
                    self.assertEqual(drawn[1:], drawn[:1] * 2)

    def test_a_name_cut_at_a_word_is_measured_as_drawn(self):
        info = self.info("acme-integration-api checklist", True, bar=(1, 8))
        with patch.object(terminal, "utf8", return_value=True):
            row, under = (terminal.plain(line, True) for line in menu.v5o_seat_blocks([info], 70)[0])
        self.assertEqual(row, "   1 ■ acme-integration-api…     Opus 5.5 xhigh")
        self.assertRegex(under, "^       ● working +1 of 8 +━+╸?─+$")


if __name__ == "__main__":
    unittest.main()
