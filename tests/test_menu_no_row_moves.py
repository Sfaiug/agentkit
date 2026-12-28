"""On the main screen the arrows and the pointer move only the highlight."""

import itertools
import os
import re
import unittest
from unittest.mock import patch

import test_menu_keys as pty
from agentkit import menu, terminal
from fixtures.akscreen import seat_models
from fixtures.sandbox import Sandbox
from test_hover import move
from test_open_line_only_while_pointed import UP, row
from test_unsent_text_whole import seat

CREWS = {"acme-api": "Opus 5.5", "acme-web": "6 Astra", "acme-docs": "Fable 5.1"}
CHILD = pty.CHILD.replace("cfg = config.load()", """
cfg = config.load()
for name, model in zip(json.loads(SEATS.read_text()), ("opus", "astra", "fable")):
    config.save_session(cfg, name, "opus", [model])
""")


class NoRowMoves(unittest.TestCase):
    def setUp(self):
        with patch.object(pty, "CHILD", CHILD):
            self.menu = pty.Menu(self, list(CREWS), rows=20, drafts={"acme-api": "Deploy?"})
        self.start = self.menu.frame()
        self.first = row(self.start, "acme-api")
        self.assertEqual(seat_models(self.start), ("", ""))
        self.assertEqual(self.start[-3:-1], ["", ""])

    def check(self, lines, name):
        self.assertIn(name, self.menu.highlighted(lines))
        self.assertEqual([row(lines, seat) for seat in CREWS],
                         list(range(self.first, self.first + len(CREWS))))
        self.assertEqual((len(lines), lines[-1]), (len(self.start), self.start[-1]))
        self.assertEqual(seat_models(lines), (
            f"       {name:<14}  build   {CREWS[name]} xhigh",
            f"       Opus 5.5 xhigh  review  {CREWS[name]} xhigh"))
        self.assertEqual(lines[-3], "       ¶ Deploy?" if name == "acme-api" else "")
        self.assertEqual(sum("build" in line for line in lines), 1)

    def test_arrows(self):
        for key, name in zip((UP, pty.DOWN, pty.DOWN), CREWS):
            self.menu.send(key)
            lines = self.menu.frame(lambda lines: name in self.menu.highlighted(lines)
                                    and any("build" in line for line in lines))
            self.check(lines, name)
        self.menu.leave()

    def test_one_line_at_a_time(self):
        for number, name in enumerate(CREWS, self.first):
            self.check(self.menu.after_key(move(10, number)), name)
        self.menu.click(10, self.first - 3)
        self.menu.after_key(b"i")
        self.menu.leave()
        self.assertNotIn("<opened", self.menu.text())


class Compact(Sandbox):
    CREW = ("       seat-01  build   opus", "       opus     review  astra")

    def setUp(self):
        super().setUp()
        del self.cfg["providers"]["mimo"]       # five readings are one line at these widths
        self.metered()

    def screen(self, width, height, count, number=1, drafts=()):
        seats = [seat(n, f"seat-{n:02}", "idle",
                      drafts[n - 1] if n <= len(drafts) else "",
                      crew=(["opus"], ["astra"])) for n in range(1, count + 1)]
        with patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}), \
                patch.object(terminal, "width", return_value=width), \
                patch.object(terminal, "height", return_value=height), \
                patch.object(terminal, "written"):
            menu.draw(self.cfg, [], terminal.keys(menu.KEYS, enter="open"), drawn={}, look=False,
                      groups=([{"name": "acme", "checkout": None, "seats": seats}], seats, 0, 0),
                      cursor=seats[number - 1]["name"])
            return [terminal.plain(line, spaced=True).rstrip() for line in terminal.on_screen()]

    def test_unsent_text_stands_alone_above_the_keys_its_models_at_the_top(self):
        self.assertNotIn("build", "\n".join(self.screen(62, 8, 2)))
        self.assertEqual(self.screen(62, 10, 2, drafts=["Deploy?"])[-2], "       ¶ Deploy?")
        draft = "word " * 17 + "end"
        lines = self.screen(100, 30, 20, drafts=[draft])
        self.assertEqual((seat_models(lines), lines[-3].strip()), (self.CREW, f"¶ {draft}"))
        lines = self.screen(62, 20, 3, drafts=["word " * 10, "", "more " * 80])
        self.assertEqual((seat_models(lines), lines[-3]), (self.CREW, "       ¶" + " word" * 10))

    def test_a_page_keeps_three_rows_where_the_usage_stands_whole(self):
        for width, height in itertools.product((40, 62, 80, 100, 104, 120), range(14, 40)):
            lines = self.screen(width, height, 9)
            self.assertGreaterEqual(sum(re.match(r"[› ]  \d", line) is not None for line in lines), 3,
                                    (width, height))

    def test_a_wider_page_count_moves_nothing_and_leaves_the_crew_its_line(self):
        nine, ten = [self.screen(66, 10, 30, n) for n in (27, 28)]
        self.assertEqual(nine[-2:], [ten[-2].replace("10 /", " 9 /"), ten[-1]])
        self.assertEqual(seat_models(self.screen(67, 20, 200)), (
            "        seat-01   build   opus", "        opus      review  astra"))


if __name__ == "__main__":
    unittest.main()
