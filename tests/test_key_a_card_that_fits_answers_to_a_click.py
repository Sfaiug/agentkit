"""A yes-or-no card is answered by the pointer as every screen is: a click on `✓ Keep` keeps
and a click on `× Stop` stops.

On 20 Nov 2026 the owner kept this over a card only the keys answer; why is at
`terminal.confirm`.

Black-box: the program `AK_BIN` names, its menu in a person's terminal that holds the card of
tests/test_key_menu_stop_card.py, judged by what the terminal shows; this test fails against
`/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_menu_stop_card import StopCard


class ACardThatFits(unittest.TestCase):
    setUp, asked = StopCard.setUp, StopCard.asked

    def test_a_click_on_keep_keeps_and_a_click_on_stop_stops(self):
        for answer, first in ("✓ Keep", "atoll-fix"), ("× Stop", "atoll-ask"):    # the list's then
            row, line = next(at for at in enumerate(self.asked(), 1) if answer in at[1])
            at = f"{line.index(answer) + 1};{row}"
            self.menu.type(f"\x1b[<0;{at}M\x1b[<0;{at}m")
            self.menu.wait(lambda text: "✓ Keep" not in text and f"›  1   {first}  " in text)


if __name__ == "__main__":
    unittest.main()
