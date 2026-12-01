"""A blink's start is read before it shows (menu.blink): whoever sees it and moves the motion
clock past `motion.FADE` from the moment it was drawn at ends it, however late its program reads
the clock after writing it -- as a test holding the clock (AK_MOTION_CLOCK) moves it, once."""

from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentkit import menu, motion, terminal


class ABlinkStartsBeforeItShows(unittest.TestCase):
    def test_a_clock_moved_past_its_fade_once_it_shows_ends_it(self):
        now = [1000.0]

        def shown(*_args, **_kw):       # its frame is up: one who saw it moves the clock
            now[0] = 1000.0 + motion.FADE
        with patch.object(motion, "moment", lambda: now[0]), \
                patch.object(motion, "movable", return_value=True), \
                patch.object(terminal, "on_screen", return_value=["  Opus 5.5"]), \
                patch.object(terminal, "over", side_effect=shown), \
                patch.object(terminal, "resized", return_value=False), \
                patch.object(terminal, "sent", side_effect=lambda _: time.sleep(0.001)):
            blinking = threading.Thread(target=menu.blink, args=([(1, 1, 10)],), daemon=True)
            blinking.start()
            blinking.join(5)
            ended, now[0] = not blinking.is_alive(), 1e9      # let it go either way
            blinking.join(5)
        self.assertTrue(ended, "the blink stood on past the clock moved after it showed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
