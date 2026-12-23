"""`pause` on the lit row pauses its seat, and `play` has it go on at once."""

import unittest
from unittest.mock import patch

import test_menu_keys as pty
from test_menu_lit_row_options import LitRow
from test_pages_turn import RIGHT

CHILD = pty.CHILD.replace("cfg = config.load()\n", """cfg = config.load()
from agentkit import watch
watch.start_tick = lambda: print("<tick>", flush=True)
""")


# Each seat's word is what its last look decided, and a pass over every seat is going for long.
LOOKS = CHILD.replace("menu.TICK =", """words = {}
def seat_row_state(cfg, session, look=True, **facts):
    name = session["name"]
    while look and name == "seat-01":
        time.sleep(60)
    if look:
        words[name] = "paused" if config.paused(name) else "working"
    return {"word": words.get(name, "working"), "reason": "", "unsent": None, "since": None}
menu.seat_row_state = seat_row_state
menu.TICK =""", 1)

# ... and the rows are the warm server's, the menu's own first read going for as long.
WARM = LOOKS.replace("sys.exit(menu.loop", """found, _, groups = menu.rows(cfg)
menu.warm.primed = lambda: (found, groups)
menu.rows = lambda *_a, **_kw: time.sleep(60)
sys.exit(menu.loop""", 1)


class PauseOption(LitRow):
    def test_a_press_pauses_and_the_next_plays_and_starts_a_tick(self):
        with patch.object(pty, "CHILD", CHILD):
            self.open()
        self.menu.send(pty.DOWN + RIGHT)
        self.lit("seat-02", "▌▌ pause", "␣ mark")
        self.menu.send(b" ")
        self.lit("seat-02", "▸ play", "␣ mark")
        self.assertIs(self.record("seat-02")["seat_paused"], True)
        self.assertNotIn("<tick>", self.menu.text())
        self.menu.send(pty.ENTER)
        self.lit("seat-02", "▌▌ pause", "␣ mark")
        self.assertNotIn("seat_paused", self.record("seat-02"))
        self.menu.saw("<tick>")
        self.assertNotIn("<opened", self.menu.text())

    def test_the_row_says_its_new_word_while_a_pass_over_every_seat_is_going(self):
        for child in (LOOKS, WARM):
            with self.subTest(warm=child is WARM):
                with patch.object(pty, "CHILD", child):
                    self.open()
                self.menu.send(pty.DOWN + RIGHT)
                for word in ("▌▌ paused", "● working"):
                    page = len(self.menu.text())
                    self.menu.send(b" ")
                    self.lit("seat-02", word, "␣ mark", after=page)


if __name__ == "__main__":
    unittest.main()
