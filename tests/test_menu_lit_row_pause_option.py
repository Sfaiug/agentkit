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


if __name__ == "__main__":
    unittest.main()
