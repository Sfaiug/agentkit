"""`pause` on the lit row pauses its seat, and `play` has it go on at once."""

import itertools
import re
import unittest
from unittest.mock import patch

import test_menu_keys as pty
from agentkit import menu, orch, seat_options, statusbar, terminal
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

ROW = dict(number="1", name="acme-api", orchestrator="Opus 5.5", tasks=("t1",), unsent="draft")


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
    def lines(self, word, width, others, bar):
        """A session's row on the menu beside `others`, its bar and its row in `ak orch list`."""
        with patch.object(orch, "state_word", return_value=word):
            _, [listed] = orch.list_table([dict(name="acme-api", repo=None, created=0)], {}, {}, width,
                                          {"acme-api": None})
        row = {**ROW, "word": word, "count": word, "bar": bar}
        last = menu.last_column(word, *bar, 36, narrow=True, tmux=True, unsent="draft")
        return [terminal.plain(line, spaced=True) for line in (
            *menu.v5o_seat_blocks([row, *others], width, most=2)[0],
            re.sub(r"#\[.*?\]", "", statusbar.lines("acme-api", word, last)[0]
                   + seat_options.on_bar({**row, "paused": word == "paused"})), *listed)]

    @patch.object(terminal, "utf8", lambda: True)
    @patch.object(orch.time, "time", lambda: 1000)
    def test_it_takes_one_cell_like_every_sign_and_pausing_moves_no_word(self):
        for others in [], [{**ROW, "count": "out of usage"}]:
            for width, bar in itertools.product(range(40, 121), ((3, 8), (0, 0))):
                paused = self.lines("paused", width, others, bar)
                self.assertEqual(self.lines("working", width, others, bar), [
                    re.sub("║ paused ?", "● working", line).replace("▸ play ", "║ pause")
                    for line in paused], (width, bar))
        # in its bar the name stands behind the state, in one place at each a press of `pause` turns
        self.assertEqual(len({self.lines(word, 120, [], (3, 8))[1].index("acme-api")
                              for word in ("working", "done", "idle", "paused")}), 1)
        # every state has one place on a row, so pausing from any moves its word nowhere either
        for width in range(40, 121):
            self.assertEqual(len({next((at, line.index(word)) for at, line in enumerate(
                self.lines(word, width, [], (3, 8))) if word in line) for word in terminal.STATES}), 1, width)

    @patch.object(terminal, "utf8", lambda: True)
    def test_one_that_needs_its_owner_says_so_and_that_it_is_paused_in_its_states_place(self):
        for width in range(40, 121):
            asks, held = ([terminal.plain(line, spaced=True) for line in menu.v5o_seat_blocks(
                [{**ROW, "word": "needs you", "count": "needs you", "bar": (3, 8), "paused": paused}],
                width)[0]] for paused in (False, True))
            self.assertEqual(held, [line.replace("! needs you  ", "! needs you ║") for line in asks])
            self.assertIn("! needs you ║  ", held[-1])


if __name__ == "__main__":
    unittest.main()
