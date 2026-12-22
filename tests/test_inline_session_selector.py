"""`a` on new seats' `c` opens Choose sessions under the models, and only Enter writes.

The models stay in view to read: with Opus 5.5 right above the disclosure, a click on its empty
builds square once saved it to config.toml and so to the efforts of acme-api.
Black-box over the seats of tests/test_key_apply_to_all_lists_its_sessions.py; this test fails
against `/bin/false`.
"""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from test_key_apply_to_all_lists_its_sessions import PAGE, PAGE_KEYS, Sessions
from test_key_defaults_apply_to_all import MODELS, key_line, lines

ONLY_FABLE = "Choose sessions  2 of 3 selected · Fable 5.1 only"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class InlineSessionSelector(Sessions):
    def click(self, label, text, nth=0):
        """Click the `nth` `text` on the line holding `label`."""
        shown = lines(self.term.screen())
        row = next(n for n, line in enumerate(shown) if label in line)
        col = [found.start() for found in re.finditer(re.escape(text), shown[row])][nth]
        self.term.type("".join(f"\x1b[<0;{col + 1};{row + 1}{end}" for end in "Mm"))

    def unwritten(self):
        self.assertEqual(self.config.read_text(), self.given)
        self.assertEqual(self.records(), self.before)

    def test_no_press_on_a_model_writes_and_esc_twice_returns_to_the_cell(self):
        self.up()
        self.before = self.records()
        self.term.keys("Down", "Right")
        grid = self.term.wait("[□]")
        self.assertRegex(grid, r"› Opus 5\.5 +○ +\[□\]")
        shown = self.asked()
        # the models as they were, under meters whose readings move on their own
        self.assertEqual(shown[3:shown.index("  ↓ Choose sessions  All 3 selected") - 1],
                         [line.replace("› Opus", "  Opus").replace("[□]", " □ ").rstrip()
                          for line in lines(grid)[3:lines(grid).index("  Models") - 1]])
        for press in (("  Opus 5.5 ", "□"), ("  Opus 5.5 ", "□", 1), ("  Opus 5.5 ", "○"),
                      ("  Fable 5.1 ", "━", 1), ("  Fable 5.1 ", "xhigh", 1), ("  6 Astra ", "medium")):
            self.click(*press)
        # each key's draw is waited for, so every press before it was read
        self.term.keys("Up", "Up", "Up", "Right", "Space")
        self.term.wait("› ▸ Choose sessions  All 3 selected")
        self.unwritten()
        self.term.keys("Up", "Right", "Space")
        self.assertIn("  ■ All (3)", lines(self.term.wait("› ↓ Choose sessions  All 3 selected")))
        self.term.keys("Escape")
        self.assertNotIn("All (3)", self.term.wait("› ▸ Choose sessions  All 3 selected"))
        self.term.keys("Escape")
        left = self.term.wait(lambda screen: key_line(screen) == key_line(grid))
        self.assertEqual(lines(left)[3:], lines(grid)[3:])
        self.unwritten()

    def test_an_unticked_seat_stays_out_folded_and_open_and_enter_leaves_it(self):
        self.page()
        self.click("Only Fable 5.1", "Only Fable 5.1")
        self.term.wait(f"  ↓ {ONLY_FABLE}")
        self.term.keys("Escape")
        folded = self.term.wait(f"› ▸ {ONLY_FABLE}")
        self.assertNotIn("acme-docs", folded)
        self.assertEqual(key_line(folded), PAGE_KEYS.replace("mark", "open").replace("3", "2"))
        self.click("Choose sessions", "Choose")
        self.assertIn("    □ acme-docs", lines(self.term.wait(f"› ↓ {ONLY_FABLE}")))
        self.click("Choose sessions", "↓")
        self.term.wait(f"› ▸ {ONLY_FABLE}")
        self.unwritten()
        self.applied("acme-api", "acme-web")

    def test_the_mouse_ticks_a_session_a_group_and_all(self):
        self.page()
        self.click("■ acme-web", "acme-web")
        self.term.wait("↓ Choose sessions  2 of 3 selected")
        self.click("6 Astra low", "6 Astra")
        self.term.wait("↓ Choose sessions  acme-api")
        self.click("All (3)", "All")
        self.assertEqual([line.replace("›", " ") for line in lines(self.term.wait("All 3 selected"))
                          if line[2:] in {row[2:] for row in PAGE}],
                         [row.replace("›", " ") for row in PAGE])
        self.unwritten()

    def test_the_models_follow_config_toml_under_the_list(self):
        self.page()
        akconfig.write(self.home, {**MODELS, "opus": {"harness": "claude", "label": "Opus Nova"}},
                       workers=["fable"], reviewers=["astra"])
        self.term.keys("Down")
        self.assertRegex(self.term.wait("  Opus Nova "), "builds: Opus Nova")

    def test_the_focused_control_stays_in_view_on_a_short_narrow_screen(self):
        self.up(size=(40, 12))
        self.before = self.records()
        self.assertIn("› ↓ Choose sessions  All 3 selected", self.asked())    # one row: no All yet
        self.term.keys("Down")
        self.term.wait("› ■ All (3)")
        self.term.keys("Down", "Right", "Space")
        self.term.wait("› Only Fable 5.1")
        self.term.keys("Escape")
        self.term.wait("› ▸ Choose sessions")
        self.term.keys("Space")
        self.term.wait("› ↓ Choose sessions")
        self.term.resize(40, 16)
        self.term.wait("  − All (3)")
        self.click("Choose sessions", "Choose")
        self.term.wait("› ▸ Choose sessions")
        self.click("Choose sessions", "Choose")
        # opened, the page turns to the list, not to a heading with the list below the screen
        self.assertIn("  − All (3)", lines(self.term.wait("› ↓ Choose sessions")))
        self.unwritten()


if __name__ == "__main__":
    unittest.main()
