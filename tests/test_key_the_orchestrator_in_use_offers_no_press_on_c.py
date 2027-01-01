"""On a seat's `c`, the orchestrator mark drawn in use lights nothing under the pointer; new seats'
last one lights, as a click on it says why it stays.  With the keys on either the key line names
neither Space nor `w`.

The owner, 10 Nov 2026: "when hoverign here, it looks and feels like you can press it, but you
cant."  And 28 Nov 2026: "A press that changes nothing blinks nothing".  `docs/cli-design.md`:
"The pointer lights what a click acts on".

Black-box: `AK_BIN` in a terminal in every colour, pointer moves and clicks typed as
`tests/test_key_one_highlight.py` types them, over `c` with new seats' marks and with a seat's.
Fails on main and against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import looks, plain
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal, models_page
from test_key_one_highlight import BLACK, SELECTION, click, grounds, lit_rows, point, starts
from test_key_the_pointer_lights_nothing_a_click_ignores import unclocked

SEAT = "acme-fix"
MODELS = {"fable": {"harness": "claude", "effort": "xhigh"}, "astra": "codex"}
NEW_TAIL = "a apply to current sessions   esc back"
SEAT_TAIL = "esc back"


def last_line(shown):
    """The last non-blank line of `shown`, its cells plain and trailing blanks stripped."""
    return ([line for line in (plain(row).rstrip() for row in shown) if line] or [""])[-1]


def calm(term, ready):
    """The screen's cell looks once `ready(shown)` holds at rest with no fade mid-frame."""
    seen = []

    def settled(_):
        shown = looks(term.screen(colours=True, blank=True))
        if not (grounds(shown) <= {BLACK, SELECTION} and ready(shown)):
            seen.clear()
            return False
        seen.append(shown)
        return len(seen) >= 2 and seen[-1] == seen[-2]
    term.wait(settled)
    return seen[-1]


def row_of(shown, text):
    """(column, row), from 1, where `text` starts in `shown`."""
    for row, line in enumerate(shown, 1):
        at = plain(line).find(text)
        if at != -1:
            return at + 1, row
    raise AssertionError(f"{text!r} not in screen:\n" + "\n".join(plain(line) for line in shown))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheOrchestratorInUseOffersNoPressOnC(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass", codex="pass")
        self.config = akconfig.write(self.home, MODELS, workers=["fable"], reviewers=["astra"])
        self.seat = Seat(self.home, SEAT, model="fable",
                         record={"workers": ["fable"], "reviewers": ["astra"]})
        self.record = self.home.path / f".agentkit/state/session-{SEAT}.json"

    def open_c(self):
        """`c` drawn in every colour on 100 by 30 cells."""
        term = Terminal(self.home, size=(100, 30), env={"COLORTERM": "truecolor"})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("Your runs")
        return term

    calm, row_of = staticmethod(calm), staticmethod(row_of)

    def check_c(self, term, tail, saved, opens="", marks=("■", "□"), says="", down=("Down",)):
        on, off = marks
        no_press = f"  ↑↓←→ move   {opens}{tail}"
        mark_keys = f"  ↑↓←→ move   ␣ main   w ▒ continue with   {tail}"
        orch_step_keys = f"  ↑↓←→ move   {'␣ step   ' if opens else ''}⏎ efforts   {tail}"
        before = [path.read_bytes() for path in saved]

        # Opens on Fable 5.1's orchestrator mark (in use): key line offers neither Space nor `w`.
        first = self.calm(term, lambda s: starts(s, "› Fable 5.1") and last_line(s) == no_press)
        fable_row = self.row_of(first, "Fable 5.1")[1]
        astra_row = self.row_of(first, "6 Astra")[1]
        orch_col = plain(first[fable_row - 1]).index(on) + 1
        self.assertEqual(plain(first[astra_row - 1])[orch_col - 1], off)
        keys_row = self.row_of(first, "esc back")[1]
        blank_row = keys_row - 1
        self.assertEqual(plain(first[blank_row - 1]).strip(), "")
        self.assertIn(orch_col, lit_rows(first)[fable_row])
        self.assertNotIn("␣", plain(first[keys_row - 1]))
        self.assertNotIn("w ", plain(first[keys_row - 1]))

        # Keys still stop on it and move on: Right onto its effort offers its list, no `w`.
        term.keys("Right")
        on_effort = self.calm(term, lambda s: starts(s, "› Fable 5.1")
                              and last_line(s) == orch_step_keys)
        self.assertEqual(last_line(on_effort), orch_step_keys)

        # Down onto another model's orchestrator mark (6 Astra's ○): key line offers Space and `w`.
        term.keys("Left", *down)
        on_astra = self.calm(term, lambda s: starts(s, "› 6 Astra")
                             and orch_col in lit_rows(s).get(astra_row, []))
        self.assertEqual(last_line(on_astra), mark_keys)

        # Pointer on another model's orchestrator mark lights it, as today.
        term.keys(*["Up"] * len(down))
        self.calm(term, lambda s: starts(s, "› Fable 5.1") and last_line(s) == no_press)
        term.type(point(orch_col, astra_row))
        lit_astra = self.calm(term, lambda s: starts(s, "› 6 Astra")
                              and orch_col in lit_rows(s).get(astra_row, []))
        self.assertEqual(last_line(lit_astra), mark_keys)

        # Capture the blank-space reference screen from the same active highlight.
        term.type(point(1, blank_row))
        blank = self.calm(term, lambda s: not starts(s, "›") and not lit_rows(s))
        self.assertLessEqual(grounds(blank), {BLACK})

        # Pointer on the orchestrator mark in use: lit where a click `says` why it stays, else
        # nothing lit, no highlight on any row.
        term.type(point(orch_col, astra_row))
        self.calm(term, lambda s: orch_col in lit_rows(s).get(astra_row, []))
        term.type(point(orch_col, fable_row))
        if says:
            self.calm(term, lambda s: lit_rows(s) == lit_rows(first)      # and nothing else
                      and last_line(s) == no_press)
        else:
            hovered = self.calm(term, lambda s: not starts(s, "›") and not lit_rows(s))
            self.assertEqual(unclocked(hovered), unclocked(blank))

        # Clicking it changes nothing on disk, nor on screen but for what it says.
        term.type(click(orch_col, fable_row))
        if says:
            clicked = self.calm(term, lambda s: any(says in plain(line) for line in s)
                                and lit_rows(s) == lit_rows(first)
                                and plain(s[fable_row - 1])[orch_col - 1] == on)    # shaken, back
            self.assertEqual(last_line(clicked), no_press)
            term.keys(*down)        # off it, as a click that lights nothing leaves the keys
        else:
            clicked = self.calm(term, lambda s: not starts(s, "›") and not lit_rows(s))
            self.assertEqual(unclocked(clicked), unclocked(blank))
        self.assertEqual([path.read_bytes() for path in saved], before)

        # Keys back on it: Space and `w` change nothing.
        term.keys(*["Up"] * len(down))
        back = self.calm(term, lambda s: starts(s, "› Fable 5.1")
                         and orch_col in lit_rows(s).get(fable_row, []))
        self.assertEqual(last_line(back), no_press)
        term.keys("Space", "w", *down)
        after = self.calm(term, lambda s: starts(s, "› 6 Astra")
                          and orch_col in lit_rows(s).get(astra_row, []))
        self.assertEqual(plain(after[fable_row - 1])[orch_col - 1], on)
        self.assertEqual([path.read_bytes() for path in saved], before)

    def test_new_seats_c_orchestrator_in_use_neither_lights_nor_offers_space_or_w(self):
        """It lights now, as a click on it says why it stays; still no Space or `w` is offered."""
        self.check_c(self.open_c(), NEW_TAIL, (self.config,), opens="⏎ efforts   ",
                     says="Keep an orchestrator selected.", down=("Down",) * 2)   # past Codex

    def test_seat_c_orchestrator_in_use_neither_lights_nor_offers_space_or_w(self):
        term = models_page(self, self.home, SEAT, env={"COLORTERM": "truecolor"})
        term.wait(f"agentkit · {SEAT} · models ")     # past the main screen, which stamps the record
        self.check_c(term, SEAT_TAIL, (self.config, self.record), marks=("●", "○"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
