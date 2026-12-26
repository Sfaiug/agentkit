"""`pause` on the lit row pauses its seat, and `play` has it go on at once."""

import re
import unittest
from unittest.mock import patch

import test_menu_keys as pty
from agentkit import menu, orch, statusbar, terminal
from test_menu_lit_row_options import LitRow, THERE
from test_pages_turn import RIGHT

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

ROW = dict(number="1", name="acme-api", orchestrator="Opus 5.5", bar=(3, 8))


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
    def lines(self, word, width, others):
        """A session's row on the menu beside `others`, its bar and its row in `ak orch list`."""
        with patch.object(orch, "state_word", return_value=word):
            _, [listed] = orch.list_table([dict(name="acme-api", repo=None, created=0)], {}, {}, width,
                                          {"acme-api": None})
        return [terminal.plain(line, spaced=True) for line in (
            *menu.v5o_seat_blocks([{**ROW, "word": word, "count": word}, *others], width, most=2)[0],
            re.sub(r"#\[.*?\]", "", statusbar.lines("acme-api", "opus", word)[0]), *listed)]

    @patch.object(terminal, "utf8", lambda: True)
    @patch.object(orch.time, "time", lambda: 1000)
    def test_it_takes_one_cell_like_every_sign_and_pausing_moves_no_word(self):
        # alone, its own word sizes the state's column; beside a longer one, at 40, its state goes
        # under it and, in the two lines a short screen gives it, its progress beside that
        for others in [], [{**ROW, "count": "out of usage"}]:
            for width in range(40, 121):
                paused = self.lines("paused", width, others)
                self.assertEqual(self.lines("working", width, others),
                                 [re.sub("║ paused ?", "● working", line) for line in paused], width)


if __name__ == "__main__":
    unittest.main()
