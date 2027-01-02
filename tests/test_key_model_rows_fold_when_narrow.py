"""On `c`, a terminal where a model's role cells do not fit beside even one cell of its label draws
each role on a line of its own under the label, named there instead of over a column, so no row
wraps; the keys and the pointer act on the role whose line they are on, a page too short for the
row stays on that line, ↑/↓ take the lines in turn, ←/→ stay on theirs, and a wider terminal
has its columns back.
Black-box: `AK_BIN` as the menu over an akseat.py seat in an akterm.py terminal, its harnesses
fakeadapter.py's; it fails against `/bin/false`."""

import json
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import models_page

EFFORTS = {"effort": "medium", "exec_effort": "medium", "review_effort": "medium"}
FOLDED = ["› Opus 5.5",
          "    orchestrates  [●]medium",
          "    builds         ■ medium",
          "    reviews        ■ medium"]


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def opus(screen):
    """The lines from Opus 5.5's label through its last role's, and the label's terminal row
    from 1; none under a screen that has no such label yet."""
    shown = lines(screen)
    at = next((row for row, line in enumerate(shown) if line.lstrip("› ") == "Opus 5.5"), None)
    return (shown[at:at + 4], at + 1) if at is not None else ([], 0)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ModelRowsFold(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        akconfig.write(self.home, ["opus", "astra"], workers=["opus"])
        fakeadapter.install(self.home, claude="pass", codex="pass")
        self.home.metered("anthropic", "openai")        # over the first line of the first model
        Seat(self.home, "acme-fix", record={"reviewers": ["opus"], "efforts": {"opus": EFFORTS}})
        self.term = models_page(self, self.home, "acme-fix", env={"NO_COLOR": "1"})
        self.term.wait("esc back")
        self.term.resize(32, 60)        # narrower than a row's options are drawn for
        self.term.wait(lambda screen: opus(screen)[0] == FOLDED)

    def high_in(self, role):
        """Waits for the seat's record to hold high alone for `role`, EFFORTS as they were."""
        path = self.home.path / ".agentkit/state/session-acme-fix.json"
        deadline = time.monotonic() + 30
        while [(now := json.loads(path.read_text())).get(key) for key in (
                "role_choices", "efforts")] != [{role: {"opus": ["high"]}}, {"opus": EFFORTS}]:
            self.assertLess(time.monotonic(), deadline, now)
            time.sleep(0.05)

    def test_the_keys_walk_the_folded_cells_and_tick_the_role_they_are_on(self):
        self.term.keys("Down")
        self.term.wait(lambda screen: opus(screen)[0][2:] == ["    builds        [■]medium",
                                                              "    reviews        ■ medium"])
        self.term.keys("Right")
        self.term.tick("high", "medium")
        self.high_in("executor")
        self.term.wait(lambda screen: opus(screen)[0][1:] == ["    orchestrates   ● medium",
                                                              "    builds         ■ high",
                                                              "    reviews        ■ medium"])

    def test_a_click_on_a_folded_effort_opens_that_role_and_space_ticks_it_alone(self):
        shown, label = opus(self.term.screen())
        column = shown[3].index("medium") + 1
        row = label + 3
        # The resize put this cell under the click that opened models. Leave it before returning.
        self.term.type(f"\x1b[<35;{column};{row - 1}M")
        self.term.wait("⏎ efforts")
        self.term.type(f"\x1b[<0;{column};{row}M\x1b[<0;{column};{row}m")
        self.term.wait("│[■]medium")       # its list dropped open
        self.term.keys("Escape")
        self.term.wait(lambda screen: "│[■]medium" not in screen)
        self.term.tick("high", "medium")
        self.high_in("reviewer")
        self.term.wait(lambda screen: opus(screen)[0][1:] == ["    orchestrates   ● medium",
                                                              "    builds         ■ medium",
                                                              "    reviews        ■ high"])

    def test_an_arrow_goes_where_it_points_line_by_line(self):
        for keys, lit in ((("Up", "Up", "Down", "Down", "Right", "Right", "Left"),  # stays on its line,
                           "    orchestrates  [●]medium"),          # as back from two rows of meters
                          (("Down",), "    builds        [■]medium"),
                          (("Down",), "    reviews       [■]medium"),
                          (("Down",), "    orchestrates  [○]"),        # the next model's first
                          (("Up", "Up"), "    builds        [■]medium"),
                          (("Right", "Down", "Left"), "    reviews       [■]medium"),   # by the efforts
                          (("Down",), "    orchestrates  [○]")):
            self.term.keys(*keys)
            self.term.wait(lambda screen: lit in lines(screen))
        self.term.type("\x1b[<35;5;4M")         # the meter over the models under the pointer
        self.term.wait("resets")
        self.term.keys("Down")
        self.term.wait("    orchestrates  [●]medium")

    def test_a_page_too_short_for_the_row_stays_on_the_cell_the_keys_are_on(self):
        self.term.resize(32, 12)
        self.term.wait("    orchestrates  [●]medium")
        self.term.keys("Down", "Down")                          # to the review mark, the last line
        self.term.wait("    reviews       [■]medium")
        for keys, shown in ((("Right", "Space"), "│[■]medium"),  # its list, cut to the page too
                            (("Down", "Space"), "    reviews        ■ 2 efforts"),
                            (("Up", "Space"), "    reviews        ■ high")):
            self.term.keys(*keys)
            self.term.wait(lambda screen: shown in screen)
        self.high_in("reviewer")
        self.term.keys("Escape", "Left", "Down")                # the review mark, onto the next row
        self.term.wait("    orchestrates  [○]")
        self.term.keys("Up")                                    # and back, whatever line it is on
        self.term.wait("    reviews       [■]high")
        self.term.keys("Up", "Up")
        self.term.wait("    orchestrates  [●]medium")

    def test_a_wider_terminal_has_the_columns_back(self):
        self.term.resize(100, 60)
        wide = self.term.wait(lambda screen: "builds" in screen and any(
            line.split() == ["orchestrates", "builds", "reviews"] for line in lines(screen)))
        row = next(line for line in lines(wide) if line.lstrip("› ").startswith("Opus 5.5"))
        self.assertEqual([word for word in row.replace("]", "] ").split() if word == "medium"], ["medium"] * 3, wide)
        self.term.resize(32, 60)
        self.term.wait(lambda screen: opus(screen)[0] == FOLDED)


if __name__ == "__main__":
    unittest.main()
