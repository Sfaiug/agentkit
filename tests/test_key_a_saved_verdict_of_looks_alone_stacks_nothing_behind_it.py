"""A saved verdict of looks alone stacks nothing behind it.

A verdict of looks alone an older lander saved for a member (`waiting_on` holding `land` and
`looks`) stands on a tree no whole suite passed, so no member behind it is checked on that tree:
the pass that finds it ahead of members waiting ends there, and its delivery rejoins the line
(tests/test_key_every_change_lands_through_the_whole_suite.py).  An image so saved that breaks
the target's test leaves an unrelated change behind it waiting, unblamed, no suite run.

Black-box: one lander pass of `AK_BIN` over a line read through tests/fixtures/akline.py.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akline import Line


class ASavedVerdictOfLooksAloneStacksNothingBehindIt(unittest.TestCase):
    def test_a_change_behind_it_waits_with_no_suite_run(self):
        line = Line({"t/ok.sh": "test ! -f logo.png\n"})
        self.addCleanup(line.close)
        line.member({"logo.png": "blink\n"})
        line.member({"widget.py": "value = 1\n"})
        receipt = line.members[0] / "run.json"
        state = json.loads(receipt.read_text())
        state["waiting_on"].update(land=state["review"]["tree_sha"], looks=True, after={})
        receipt.write_text(json.dumps(state))
        done = line.land()
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual((line.runs(), line.verdict(2)), ([], {"line": line.line, "joined": 2}))


if __name__ == "__main__":
    unittest.main()
