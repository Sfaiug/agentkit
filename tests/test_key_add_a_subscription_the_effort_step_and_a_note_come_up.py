"""`+ add a subscription`, the effort step of adding an OpenCode model and a note each come up as
a page `c` opens does (motion.Clock.rise): written first in the background's colour, half way
through the motion part way to its colour, and at rest once a key that changes nothing is read.
The owner (10 Nov 2026): "Every single page must be color consistent, and also while you are at
it make it animation consistent."

Black-box: `AK_BIN`'s menu judged as tests/test_key_every_screen_comes_up.py judges every screen,
its OpenCode's model offering efforts `none` and `high`; a note is a job's result
(tests/test_key_a_notice_has_ak_s_frame.py) left while `c` is open, so the menu shows it as Esc
brings it back.  Fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_every_screen_comes_up import Screens
from test_key_menu_notices import NOTICE


class AddASubscriptionTheEffortStepAndANoteComeUp(Screens):
    def adding(self):
        """`+ add a subscription`, highlighted on `c`'s Subscriptions."""
        self.term.keys("c")
        self.term.wait("r your runs")
        self.term.keys(*["Down"] * 4, "Enter")       # past the three models and `Models`
        self.term.wait("+ add a subscription")
        self.term.keys("Down", "Down")          # past ChatGPT
        self.term.wait("› + add a subscription")

    def test_add_a_subscription_comes_up(self):
        self.adding()
        self.comes_up(["Enter"], "Claude II", lit=True)     # its first row, highlighted

    def test_the_effort_step_of_an_opencode_model_comes_up(self):
        self.adding()
        self.term.keys("Enter")
        self.term.wait("Claude II")
        self.term.keys(*["Down"] * 5)           # OpenCode's, the last
        self.term.wait("› another provider")
        self.term.keys("Enter")
        self.term.wait("MiMo V2.6 Pro")         # its model, highlighted first
        self.comes_up(["Enter"], "high")

    def test_a_note_comes_up(self):
        self.term.keys("c")
        self.term.wait("r your runs")
        self.home.write(NOTICE + ".part", "update: install.sh passed\n").replace(
            self.home.path / NOTICE)            # whole, as orch.py leaves it
        self.comes_up(["Escape"], "install.sh passed")


if __name__ == "__main__":
    unittest.main()
