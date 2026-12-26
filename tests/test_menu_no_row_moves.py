"""On the main screen the arrows and the pointer move only the highlight."""

import os
import unittest
from unittest.mock import patch

import test_menu_keys as pty
from agentkit import menu, terminal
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
        self.assertEqual(self.start[-4:-1], ["", "", ""])

    def check(self, lines, name):
        self.assertIn(name, self.menu.highlighted(lines))
        self.assertEqual([row(lines, seat) for seat in CREWS],
                         list(range(self.first, self.first + len(CREWS))))
        self.assertEqual((len(lines), lines[-1]), (len(self.start), self.start[-1]))
        self.assertEqual(lines[-4:-2], ["       ¶ Deploy?" if name == "acme-api" else "",
                                        f"       build and review: {CREWS[name]} xhigh"])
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
        self.menu.click(10, len(self.start) - 2)
        self.menu.after_key(b"i")
        self.menu.leave()
        self.assertNotIn("<opened", self.menu.text())


class Compact(Sandbox):
    CREW = "build: opus   review: astra"

    def setUp(self):
        super().setUp()
        del self.cfg["providers"]["mimo"]       # five readings are one line at these widths
        self.metered()

    def screen(self, width, height, count, number=1, drafts=(), names=()):
        seats = [seat(n, names[n - 1] if names else f"seat-{n:02}", "idle",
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

    def test_details_touching_another_seat_name_the_highlighted_one(self):
        self.assertEqual(self.screen(62, 8, 2)[-2], f"       seat-01  {self.CREW}")
        self.assertEqual(self.screen(62, 9, 2, drafts=["Deploy?"])[-3:-1],
                         ["       seat-01 ¶ Deploy?", f"       {self.CREW}"])
        # alone on its page, no other seat's
        self.assertEqual(self.screen(44, 11, 2, drafts=["Deploy?"])[-4:-2],
                         ["       ¶ Deploy?", f"       {self.CREW}"])
        names = ["billing-migration-reconcile-east", "billing-migration-reconcile-west"]
        self.assertEqual(self.screen(68, 8, 2, names=names)[-2], f"       {names[0]}  {self.CREW}")
        self.assertRegex(self.screen(62, 8, 2, names=names)[-2], f"^       1 .*…  {self.CREW}$")
        # A name wrapping a draft leaves room for the crew, even on a full page.
        draft = "word " * 17 + "end"
        lines = self.screen(100, 30, 20, drafts=[draft])
        self.assertEqual(" ".join(line.strip() for line in lines[-5:-3]), f"seat-01 ¶ {draft}")
        self.assertEqual(lines[-3].strip(), self.CREW)
        lines = self.screen(62, 10, 3, drafts=["word " * 10, "", "more " * 80])
        self.assertEqual(lines[-4:-2], ["       ¶" + " word" * 10, f"       {self.CREW}"])

    def test_a_wider_page_count_moves_nothing_and_leaves_the_crew_its_line(self):
        nine, ten = [self.screen(66, 10, 30, n) for n in (27, 28)]
        self.assertEqual(nine[-2:], [ten[-2].replace("10 /", " 9 /"), ten[-1]])
        self.assertIn(self.CREW, self.screen(67, 8, 200)[-3])


if __name__ == "__main__":
    unittest.main()
