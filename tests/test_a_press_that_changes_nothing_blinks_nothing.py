"""A press on a `c` page that changes nothing blinks nothing (the owner, 28 Nov 2026).

In-process on tests/test_hover.py's `run` and `Screens`, with `menu.blink` recorded."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_hover import ESC, RIGHT, Screens, at, menu, no_frame_passes, run


class APressThatChangesNothingBlinksNothing(Screens):
    def test_left_at_first_value_blinks_nothing(self):
        self.cfg["review_rounds"] = 0
        with patch.object(menu, "blink") as blinked, no_frame_passes():
            screens = run(lambda: menu.config_limits(self.cfg), b"", b"\x1b[D", ESC)[1]
            self.assertEqual(blinked.call_args_list, [])
            row = at(screens[0], "Review rounds")[1]
            run(lambda: menu.config_limits(self.cfg), b"", RIGHT, ESC)
        self.assertEqual(blinked.call_count, 1)
        (cells,), _ = blinked.call_args
        self.assertEqual([cell[0] for cell in cells], [row])


def load_tests(loader, tests, pattern):
    """Only this file's own case: Screens' own run in tests/test_hover.py."""
    return unittest.TestSuite([APressThatChangesNothingBlinksNothing(
        "test_left_at_first_value_blinks_nothing")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
