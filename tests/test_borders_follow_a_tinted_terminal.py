"""On a tinted terminal the border follows the terminal's colour, as the highlight does.

The owner, 7 Dec 2026, asked whether borders, the header's rule and a meter's empty part keep the
palette's exact grey there or follow the terminal: "do as you recommend", which was to follow.
On a terminal of the theme's own background the border is the palette's exactly; on Nord,
Dracula and Solarized it stands from the terminal's colour at least as the palette's stands
from its own background, where the palette's grey itself would all but vanish.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import reads
from agentkit.themes import BLACK, ROLES, WHITE


class BordersFollowATintedTerminal(unittest.TestCase):
    def test_the_border_is_the_palettes_on_its_own_background_and_follows_a_tinted_one(self):
        for theme in (BLACK, WHITE):
            own, grey = ROLES["background"][theme], ROLES["border"][theme]
            self.assertEqual(reads.look(own, theme)["border"], grey)
        grey = ROLES["border"][BLACK]
        stands = reads.contrast(grey, ROLES["background"][BLACK])
        for tinted in ("2e3440", "282a36", "002b36"):
            with self.subTest(terminal=tinted):
                border = reads.look(tinted, BLACK)["border"]
                self.assertGreaterEqual(reads.contrast(border, tinted), stands)
                self.assertLess(reads.contrast(grey, tinted), stands)


if __name__ == "__main__":
    unittest.main()
