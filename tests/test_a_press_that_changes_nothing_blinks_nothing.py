"""A press that changes nothing blinks nothing (the owner, 28 Nov 2026).

In-process on tests/test_hover.py's `run` and `Screens`, with `menu.blink` recorded."""

from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_hover import DOWN, ESC, RIGHT, Screens, at, menu, no_frame_passes, run, terminal, texts
from test_key_features_screen import ROWS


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

    def test_space_on_a_locked_switch_blinks_nothing(self):
        checkout = self.root / "code" / "ACME"
        entry = {"rows": list(ROWS), "error": "", "asked": None, "going": False, "set": 0,
                 "flips": {}}
        hold = threading.Event()
        self.addCleanup(hold.set)
        with patch.object(menu, "switches", return_value=entry["rows"]), \
                patch.dict(menu._SWITCHES, {str(checkout): entry}), \
                patch.object(menu, "features_flip",
                             side_effect=lambda *_, **__: hold.wait() and ""), \
                patch.object(menu, "blink") as blinked, no_frame_passes():
            screens = run(lambda: menu.show_features(checkout), DOWN + DOWN + b" " + ESC)[1]
            self.assertEqual(blinked.call_args_list, [])
            row = at(screens[0], "Dark mode")[1]
            # the second Space lands while the first flip is still waited on: blinked once
            run(lambda: menu.show_features(checkout), b" ", b" ", ESC)
        self.assertEqual(blinked.call_count, 1)
        (cells,), _ = blinked.call_args
        self.assertEqual([cell[0] for cell in cells], [row])


    def test_picking_the_model_already_picked_blinks_nothing(self):
        with patch.object(menu, "blink") as blinked, no_frame_passes():
            run(lambda: menu.config_done_check(self.cfg), b"", DOWN, b"\r", b"\r", ESC)
            self.assertEqual(blinked.call_args_list, [])
            screens = run(lambda: menu.config_done_check(self.cfg),
                          b"", DOWN, b"\r", DOWN, b"\r", ESC)[1]
        self.assertEqual(blinked.call_count, 1)
        (cells,), _ = blinked.call_args
        row = next(number for screen in screens
                   for number, line in enumerate(texts(screen), 1) if line.startswith("›   ○ "))
        self.assertEqual([cell[0] for cell in cells], [row])

    def catalog(self, pick, marked=lambda: False, asked=lambda: None):
        """`Models`, a list of several of one choice, `Bolt`, whose pick is `pick`, Space on it:
        what `blink` was given.  `asked()` runs each time the list is asked."""
        def choices():
            asked()
            return [([("■" if marked() else "□", "dim"), ("Bolt", None)], pick, marked())]
        with patch.object(menu, "blink") as blinked, no_frame_passes():
            run(lambda: menu.config_page("catalog", lambda: ([("Models", "", (choices, True))], "")),
                b"", b"\r", b" ", ESC, ESC)
        return blinked.call_args_list

    def test_a_pick_that_says_something_or_draws_a_screen_blinks_nothing(self):
        self.assertEqual(self.catalog(lambda: "the config needs one model"), [])
        saved = []

        def drawing():          # a screen of its own, which the list asked again puts back
            saved.extend((terminal.on_screen(), terminal._SPOTS))
            terminal.frame("catalog wait", ["  asking Acme"])
        self.assertEqual(self.catalog(drawing, asked=lambda: saved and terminal.show(*saved)), [])
        on = []
        self.assertEqual(len(self.catalog(lambda: on.append(1), lambda: bool(on))), 1)

def load_tests(loader, tests, pattern):
    """Only this file's own cases: Screens' own run in tests/test_hover.py."""
    return unittest.TestSuite([
        APressThatChangesNothingBlinksNothing(name)
        for name in APressThatChangesNothingBlinksNothing.__dict__ if name.startswith("test_")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
