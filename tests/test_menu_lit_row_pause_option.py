"""`pause` on the lit row pauses its seat, and `play` has it go on at once."""

import itertools
import re
import unittest
from unittest.mock import patch

import test_menu_keys as pty
from agentkit import menu, orch, statusbar, terminal
from test_menu_lit_row_options import LitRow, THERE
from test_pages_turn import RIGHT
from test_unsent_text_whole import seat

CHILD = pty.CHILD.replace("cfg = config.load()\n", """cfg = config.load()
from agentkit import front, watch
watch.start_tick = lambda: print("<tick>", flush=True)
front.once = lambda: print("<weighed>", flush=True)
""")

# Each seat's word is what its last look recorded, and a pass over every seat is going for long.
LOOKS = CHILD.replace("menu.TICK =", """from agentkit import watch
def seat_row_state(cfg, session, look=True, **facts):
    name = session["name"]
    while look and name == "seat-01":
        time.sleep(60)
    if look:
        watch.seat_write(name, word="paused" if config.paused(name) else "working")
    return {"word": watch.seat_read(name).get("word", "working"), "reason": "", "unsent": None,
            "since": None}
menu.seat_row_state = seat_row_state
menu.TICK =""", 1)


class PauseOption(LitRow):
    def test_a_press_pauses_and_the_next_plays_and_starts_a_tick(self):
        with patch.object(pty, "CHILD", CHILD):
            self.open()
        self.menu.send(pty.DOWN + RIGHT)
        self.lit("seat-02", "║ pause", "␣ pause")
        self.menu.send(b" ")
        self.lit("seat-02", "▸ play", "␣ play")
        self.assertIs(self.record("seat-02")["seat_paused"], True)
        self.assertNotIn("<tick>", self.menu.text())
        self.menu.send(pty.ENTER)
        self.lit("seat-02", "║ pause", "␣ pause")
        self.assertNotIn("seat_paused", self.record("seat-02"))
        self.menu.saw("<tick>")
        self.assertNotIn("<opened", self.menu.text())

    def test_a_press_of_first_has_what_runs_weighed_on_and_off(self):
        with patch.object(pty, "CHILD", CHILD):
            self.open()
        self.menu.send(pty.DOWN + RIGHT * THERE)
        for option in "■ first", "□ first":
            page = len(self.menu.text())
            self.menu.send(b" ")
            self.lit("seat-02", option, "␣ first", after=page)
            self.menu.saw("<weighed>", after=page)
        self.assertNotIn("<tick>", self.menu.text())

    def test_the_row_says_its_new_word_while_a_pass_over_every_seat_is_going(self):
        with patch.object(pty, "CHILD", LOOKS):
            self.open()
        self.menu.send(pty.DOWN + RIGHT)
        for word, key in ("║ paused", "␣ play"), ("● working", "␣ pause"):
            page = len(self.menu.text())
            self.menu.send(b" ")
            self.lit("seat-02", word, key, after=page)


class PauseSign(unittest.TestCase):
    def test_it_takes_one_cell_like_every_sign_and_pausing_moves_no_word(self):
        """On a working seat's row and in `ak orch list` at every width, and in its bar."""
        def starts(word, width):
            with patch.object(orch, "state_word", return_value=word):
                listed = orch.list_table([{"name": "acme", "created": 0}], {}, {}, width,
                                         {"acme": {"orchestrator": "opus", "workers": ["astra"]}})[1][0]
            lines = [*menu.v5o_seat_blocks([seat(1, "acme", word, "", bar=(3, 8))], width)[0], *listed,
                     re.sub(r"#\[.*?\]", "", statusbar.lines("acme", "opus", word)[0])]
            return [[found.start() for found in re.finditer(r"\S+", terminal.plain(line, spaced=True))]
                    for line in lines]
        for utf8, width in itertools.product((True, False), range(40, 121)):
            with patch.object(terminal, "utf8", return_value=utf8):
                self.assertEqual({terminal.cells(terminal.state_glyph(word)) for word in terminal.STATES}, {1})
                self.assertEqual(starts("working", width), starts("paused", width), width)


if __name__ == "__main__":
    unittest.main()
