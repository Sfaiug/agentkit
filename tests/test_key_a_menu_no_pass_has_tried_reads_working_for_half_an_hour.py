"""A menu ak answers itself that no pass has seen reads `working` until `TICK_HUNG`.

Black-box on `LimitSeat` of `tests/test_key_a_limit_menu_is_dismissed.py`, with `session_state`
given `now` where it needs the clock: a menu no pass has tried reads `working` ten minutes after
its `began` and a moment before `TICK_HUNG`, and `needs you` at `TICK_HUNG`.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.hookdrive import ROOT
from test_key_a_limit_menu_is_dismissed import LimitSeat, MENU

ASK_AT = (
    "import json, sys; sys.path.insert(0, sys.argv[1]); from agentkit import watch\n"
    "name = sys.argv[2]\n"
    "began = watch.seat_read(name)['began']\n"
    "print(json.dumps({\n"
    "    'ten_min': watch.session_state(name, now=began + 600),\n"
    "    'before': watch.session_state(name, now=began + watch.TICK_HUNG - 0.5),\n"
    "    'at_ceiling': watch.session_state(name, now=began + watch.TICK_HUNG),\n"
    "}))\n"
)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MenuNoPassHasTriedReadsWorkingForHalfAnHour(LimitSeat, unittest.TestCase):
    def test_a_menu_no_pass_has_seen_reads_working_until_tick_hung_then_needs_you(self):
        seat = self.seat(MENU)
        self.fire("StopFailure", {"error": "rate_limit"})
        self.assertEqual(self.word(), "working")
        self.assertEqual(seat.typed(), "")

        asked = self.home.run(sys.executable, "-c", ASK_AT, str(ROOT), "acme")
        self.assertEqual(asked.code, 0, asked.err)
        states = json.loads(asked.out)
        for label in ("ten_min", "before"):
            with self.subTest(at=label):
                self.assertEqual(states[label]["word"], "working")
                self.assertEqual(states[label]["reason"], "closing a menu ak answers itself")
                self.assertNotIn("question", states[label])
        self.assertEqual(states["at_ceiling"]["word"], "needs you")
        self.assertIs(states["at_ceiling"].get("question"), True)
        self.assertEqual(seat.typed(), "")


if __name__ == "__main__":
    unittest.main()
