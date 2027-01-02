"""`a` on new seats' `c` folds Choose sessions under the draft models, and only Enter writes.

Every click on a model changes only Apply's draft — never config.toml or any session until Enter.
Black-box over the seats of tests/test_key_apply_to_all_lists_its_sessions.py; this test fails
against `/bin/false`.
"""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, meters
from fixtures.akbin import REAL_TMUX
from test_key_apply_to_all_lists_its_sessions import PAGE, PAGE_KEYS, SEATS, Sessions
from test_key_defaults_apply_to_all import MODELS, key_line, lines

ONLY_FABLE = "Choose sessions  2 of 3 selected · Fable 5.1 only"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class InlineSessionSelector(Sessions):
    def setUp(self):
        super().setUp()
        state = self.home.path / ".agentkit/state"
        state.mkdir(parents=True, exist_ok=True)
        meters.read(state, ("anthropic", "openai"))

    def unwritten(self):
        self.assertEqual(self.config.read_text(), self.given)
        self.assertEqual(self.records(), self.before)

    def test_no_press_on_a_model_writes_and_esc_twice_returns_to_the_cell(self):
        self.up()
        self.before = self.records()
        self.term.keys("Down", "Right")
        grid = self.term.wait(lambda screen: re.search(r"› Opus 5\.5 +□ +\[□\]", screen))
        under = next(n for n, line in enumerate(lines(grid)) if line.startswith("  Subscriptions "))
        shown = [line.replace("−", "□") for line in self.asked()]
        # the models as they were, under meters whose readings move on their own
        self.assertEqual(shown[3:shown.index("  ↓ Choose sessions  All 3 selected") - 2],
                         [line.replace("› Opus", "  Opus").replace("[□]", " □ ").rstrip()
                          for line in lines(grid)[3:under - 1]])
        for press, shown in ((("Opus 5.5 ", "−"),
                              lambda s: "■" in next(l for l in lines(s) if "Opus 5.5 " in l)),
                             (("Opus 5.5 ", "−"), "■ reviews"),
                             (("Opus 5.5 ", "□", 0), "■ orchestrates")):
            self.click(*press)
            self.term.wait(shown)
        for press, shown in ((("Fable 5.1 ", "xhigh", 1), "│[■]xhigh"),
                             (("6 Astra ", "medium"), "│[■]medium")):
            self.click(*press)                  # its list, closed again
            self.term.wait(shown)
            self.term.keys("Escape")
            self.term.wait(lambda screen: "│" not in screen)
        # each click changed the draft alone, never config.toml or any session
        self.click("Choose sessions", "Choose")
        self.term.wait("› ▸ Choose sessions  All 3 selected")
        self.unwritten()
        self.term.keys("Space")
        self.assertIn("  ■ All (3)  Current orchestrator", lines(self.term.wait("› ↓ Choose sessions  All 3 selected")))
        self.term.keys("Escape")                # folds sessions
        self.term.wait("› ▸ Choose sessions  All 3 selected")
        self.term.keys("Escape")                # leaves Apply, back to the cell on `c`
        left = self.term.wait(lambda screen: key_line(screen) == key_line(grid))
        self.assertEqual(lines(left)[3:], lines(grid)[3:])
        self.unwritten()
        self.term.keys("Up", "Up", "Up", "a")       # from a meter: the panel has the light
        self.term.wait("  › ■ orchestrates")

    def test_an_unticked_seat_stays_out_folded_and_open_and_enter_leaves_it(self):
        self.page()
        self.click("Only Fable 5.1", "Only Fable 5.1")
        self.term.wait(f"  ↓ {ONLY_FABLE}")
        self.term.keys("Escape")
        folded = self.term.wait(f"› ▸ {ONLY_FABLE}")
        self.assertNotIn("acme-docs", folded)
        self.assertEqual(key_line(folded), PAGE_KEYS.replace("mark", "open").replace("2", "1"))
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

    def test_the_models_and_the_list_follow_config_toml_with_no_key_and_no_server(self):
        self.page()
        akconfig.write(self.home, {**MODELS, "opus": {"harness": "claude", "label": "Opus Nova"}},
                       workers=["fable"], reviewers=["astra"])
        self.assertIn("builds: Opus Nova", self.term.wait("  Opus Nova "))

    def test_the_focused_control_stays_in_view_on_a_short_narrow_screen(self):
        self.up(size=(40, 12))
        self.before = self.records()
        self.assertIn("› ■ All (3)  Current orchestrator", self.asked())
        self.term.keys("Down", "Right", "Space")
        self.term.wait("› Only Fable 5.1")
        self.term.keys("Escape")
        self.term.wait("› ▸ Choose sessions")
        self.term.keys("Space")
        self.term.wait("› ↓ Choose sessions")
        self.term.resize(40, 16)
        self.term.wait(lambda s: "  − All (3)" in s and "effort: xhigh" in s)
        self.click("Choose sessions", "Choose")
        self.term.wait("› ▸ Choose sessions")
        self.click("Choose sessions", "Choose")
        # opened, the page turns to the list, not to a heading with the list below the screen
        self.assertIn("  − All (3)  Current orchestrator", lines(self.term.wait("› ↓ Choose sessions")))
        self.unwritten()

    def test_up_and_down_go_between_a_role_and_the_mark_over_it(self):
        self.up(size=(80, 30))
        self.term.keys("a", "Right", "Right")
        for width in 80, 85:        # at 85 the padding of `builds` is under `reviews` too
            self.term.resize(width, 30)
            self.term.wait(lambda s: "› □ reviews" in s and "─" * width in s.splitlines())
            for key, shown in (("Up", "[■]medium"), ("Down", "› □ reviews"),
                               ("Up", "[■]medium"), ("Down", "› □ reviews")):
                self.term.keys(key)
                self.term.wait(shown)
        self.term.resize(50, 35)        # each role on its own line: over `builds` is an effort
        self.term.wait(lambda s: "› □ reviews" in s and "─" * 50 in s.splitlines())
        self.term.keys("Left", "Up", "Space")
        self.term.wait("│")             # its list

    def test_a_page_of_one_line_over_the_question_takes_every_press(self):
        self.up({f"acme-{n}-tools-of-a-long-name": SEATS["acme-docs"] for n in range(6)}, size=(80, 9))
        self.term.keys("a")
        self.term.wait("apply to 6")
        self.term.keys("Right", "Right")
        self.term.wait("› □ reviews")
        self.click("orchestrates", "□")
        self.term.wait("■ builds")
        self.term.keys("Up", "Left")        # nearest over `builds` is the mark of `reviews`
        self.term.wait("[−]")
        self.term.keys("Space")
        self.term.wait("[■]")


if __name__ == "__main__":
    unittest.main()
