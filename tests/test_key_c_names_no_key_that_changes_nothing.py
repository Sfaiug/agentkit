"""On `c` (new seats', a seat's, and New session's model grid), a one-effort model's word at its
one effort lights nothing under the pointer and names no Space, and the orchestrator in use's
effort names no `w`.

The owner, 10 Nov 2026: "when hoverign here, it looks and feels like you can press it, but you
cant."  And 28 Nov 2026: "A press that changes nothing blinks nothing".

Black-box: `AK_BIN` in a terminal in every colour, pointer moves and clicks typed as
`tests/test_key_one_highlight.py` types them, with Haiku 4.5 as
`tests/test_key_a_word_with_no_bar_sits_beside_its_mark.py` writes it.
Fails on main and against `/bin/false`.
"""

import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import plain
from fixtures.akseat import Seat
from fixtures.akterm import models_page
from fixtures.measured import measured, measured_menu
from test_key_one_highlight import BLACK, click, grounds, lit_rows, point, starts
from test_key_the_orchestrator_in_use_offers_no_press_on_c import calm, last_line, row_of
from test_key_the_pointer_lights_nothing_a_click_ignores import unclocked

SEAT = "acme-fix"
OPUS_EFFORTS = {"effort": "xhigh", "exec_effort": "xhigh", "review_effort": "xhigh"}
HAIKU_EFFORTS = {"effort": "none", "exec_effort": "none", "review_effort": "xhigh"}
MODELS = {
    "opus": {"harness": "claude", "effort": "xhigh"},
    "haiku": {"harness": "claude", "model": "claude-haiku-4-5", **HAIKU_EFFORTS},
    "astra": "codex",
}
NEW_TAIL = "a apply to current sessions   esc back"
SEAT_TAIL = "esc back"
BORN_TAIL = "⏎ start   esc back"
OPENS = "⏎ efforts   "


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class CNamesNoKeyThatChangesNothing(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass", codex="pass")
        week = {"meters": [{"name": "weekly", "used": 40, "window_secs": 604800}], "error": None}
        self.home.write(".agentkit/state/usage.json", {"fetched_at": time.time(), "providers": {
            "anthropic": week, "openai": week}})
        self.config = akconfig.write(self.home, MODELS, orchestrator="opus",
                                     workers=["opus", "haiku"], reviewers=["opus", "haiku"])
        self.seat = Seat(self.home, SEAT, model="opus", record={
            "orchestrator": "opus", "workers": ["opus", "haiku"], "reviewers": ["opus", "haiku"],
            "efforts": {"opus": OPUS_EFFORTS, "haiku": HAIKU_EFFORTS}})
        self.record = self.home.path / f".agentkit/state/session-{SEAT}.json"

    def open_term(self):
        return measured_menu(self, self.home, size=(100, 30), env={"COLORTERM": "truecolor"})

    def open_c(self):
        term = self.open_term()
        term.keys("c")
        term.wait("Version ")       # git's answer landed: whole screens are compared
        return term

    def open_born(self):
        term = self.open_term()
        term.keys("n")
        term.wait("tab models")
        term.keys("Tab")
        term.wait("⏎ start")
        return term

    def wait_until(self, check, detail):
        deadline = time.monotonic() + 30
        while not check():
            self.assertLess(time.monotonic(), deadline, detail())
            time.sleep(0.05)

    def check_grid(self, term, tail, saved, marks=True, opens="", orch="●"):
        orch_opens = opens if orch == "■" else ""       # a seat's orchestrator: not on its mark
        no_press = f"  ↑↓←→ move   {orch_opens}{tail}"
        orch_keys = "␣ step   " * (orch == "■") + (opens or "␣ efforts   ")
        orch_step = f"  ↑↓←→ move   {orch_keys}{tail}"
        w_tail = f"w ▒ continue with   {tail}" if marks else tail
        mark_keys = f"  ↑↓←→ move   ␣ {'main' if marks else 'mark'}   {w_tail}"
        ticked_keys = mark_keys.replace(w_tail, opens + w_tail)      # with a list to open
        step_keys = f"  ↑↓←→ move   ␣ step   {opens}{w_tail}"
        one_effort_keys = f"  ↑↓←→ move   {w_tail}"
        before = [path.read_bytes() for path in saved]

        # Opens on Opus 5.5's orchestrator mark (●, in use).
        first = calm(term, lambda s: starts(s, "› Opus 5.5") and last_line(s) == no_press)
        opus_row = row_of(first, "Opus 5.5")[1]
        haiku_row = row_of(first, "Haiku 4.5")[1]
        opus_line, haiku_line = plain(first[opus_row - 1]), plain(first[haiku_row - 1])
        orch_col = opus_line.index(orch) + 1
        haiku_builds_mark, haiku_reviews_mark = haiku_line.index("■") + 1, haiku_line.rindex("■") + 1
        haiku_none_col, haiku_xhigh_col = haiku_line.index("none") + 1, haiku_line.index("xhigh") + 1
        blank_row = row_of(first, "esc back")[1] - 1
        self.assertEqual(plain(first[blank_row - 1]).strip(), "")

        # Keys on the orchestrator in use's effort: key line names its keys and no `w`, and `w`
        # changes nothing on disk or on screen.
        term.keys("Right")
        on_orch_effort = calm(term, lambda s: starts(s, "› Opus 5.5") and last_line(s) == orch_step)
        self.assertNotIn("w ", last_line(on_orch_effort))
        term.keys("w", "Right")
        after_w = calm(term, lambda s: starts(s, "› Opus 5.5") and last_line(s) == ticked_keys)
        self.assertEqual(plain(after_w[opus_row - 1])[orch_col - 1], orch)
        self.assertEqual([path.read_bytes() for path in saved], before)
        term.keys("Left")
        back_on_orch = calm(term, lambda s: starts(s, "› Opus 5.5") and last_line(s) == orch_step)
        self.assertEqual(unclocked(back_on_orch), unclocked(on_orch_effort))

        # Capture the blank-space reference screen from an active highlight on Haiku's builds mark.
        term.type(point(haiku_builds_mark, haiku_row))
        calm(term, lambda s: starts(s, "› Haiku 4.5")
             and haiku_builds_mark in lit_rows(s).get(haiku_row, []))
        term.type(point(1, blank_row))
        blank = calm(term, lambda s: not starts(s, "›") and not lit_rows(s))
        self.assertLessEqual(grounds(blank), {BLACK})

        # Pointer on Haiku's builds effort word at `none`: nothing lit, no highlight on any row.
        term.type(point(haiku_builds_mark, haiku_row))
        calm(term, lambda s: haiku_builds_mark in lit_rows(s).get(haiku_row, []))
        term.type(point(haiku_none_col + 1, haiku_row))
        hovered = calm(term, lambda s: not starts(s, "›") and not lit_rows(s))
        self.assertEqual(unclocked(hovered), unclocked(blank))

        # A click on Haiku's `none` changes nothing on screen or on disk.
        term.type(click(haiku_none_col + 1, haiku_row))
        clicked = calm(term, lambda s: not starts(s, "›") and not lit_rows(s))
        self.assertEqual(unclocked(clicked), unclocked(blank))
        self.assertEqual([path.read_bytes() for path in saved], before)

        # Keys on Haiku's `none`: key line names no `␣` key, Space changes nothing, ←/→ move on.
        term.type(point(haiku_builds_mark, haiku_row))
        calm(term, lambda s: starts(s, "› Haiku 4.5")
             and haiku_builds_mark in lit_rows(s).get(haiku_row, []))
        term.keys("Right")
        on_none = calm(term, lambda s: starts(s, "› Haiku 4.5")
                       and haiku_none_col in lit_rows(s).get(haiku_row, []))
        self.assertEqual(last_line(on_none), one_effort_keys)
        self.assertNotIn("␣", last_line(on_none))
        term.keys("Space", "Left")
        back_left = calm(term, lambda s: starts(s, "› Haiku 4.5")
                         and haiku_builds_mark in lit_rows(s).get(haiku_row, []))
        self.assertEqual(last_line(back_left), mark_keys)
        self.assertEqual([path.read_bytes() for path in saved], before)
        term.keys("Right", "Right")
        moved_right = calm(term, lambda s: starts(s, "› Haiku 4.5")
                           and haiku_reviews_mark in lit_rows(s).get(haiku_row, []))
        self.assertEqual(last_line(moved_right), ticked_keys)

        # One-effort word at an effort it does not take (`xhigh`): lights under the pointer, key
        # line names `␣ step`, and Space steps it onto `none`, as a click opens its efforts.
        term.type(point(haiku_xhigh_col + 1, haiku_row))
        lit_xhigh = calm(term, lambda s: starts(s, "› Haiku 4.5")
                         and haiku_xhigh_col in lit_rows(s).get(haiku_row, []))
        self.assertEqual(last_line(lit_xhigh), step_keys)
        self.assertIn("␣ step", last_line(lit_xhigh))
        term.keys("Space")
        stepped = calm(term, lambda s: plain(s[haiku_row - 1]).count("none") == 2)
        self.assertNotIn("xhigh", plain(stepped[haiku_row - 1]))

    def test_new_seats_c(self):
        term = self.open_c()
        self.check_grid(term, NEW_TAIL, (self.config,), opens=OPENS, orch="■")
        self.wait_until(lambda: "review_effort" not in akconfig.read(self.home)["models"]["haiku"],
                        self.config.read_text)
        self.assertEqual(akconfig.read(self.home)["models"]["haiku"]["effort"], "none")
        # Space on the orchestrator in use's effort still steps it.
        shown = calm(term, lambda s: True)
        opus_row = row_of(shown, "Opus 5.5")[1]
        orch_xhigh = plain(shown[opus_row - 1]).index("xhigh") + 1
        term.type(point(orch_xhigh, opus_row))
        calm(term, lambda s: starts(s, "› Opus 5.5") and orch_xhigh in lit_rows(s).get(opus_row, []))
        term.keys("Space")
        calm(term, lambda s: "max" in plain(s[opus_row - 1]))
        self.wait_until(lambda: akconfig.read(self.home)["models"]["opus"]["effort"] == "max",
                        self.config.read_text)

    def test_seat_c(self):
        term = models_page(self, self.home, SEAT, env={"COLORTERM": "truecolor"},
                           menu=measured(self.home))
        term.wait(f"agentkit · {SEAT} · models ")     # past the main screen, which stamps the record
        self.check_grid(term, SEAT_TAIL, (self.config, self.record), opens=OPENS)
        term.keys("Escape")
        term.wait("esc leave")
        self.wait_until(lambda: json.loads(self.record.read_text())["efforts"]["haiku"] == {
            "effort": "none", "exec_effort": "none"}, self.record.read_text)

    def test_new_session_model_grid(self):
        self.check_grid(self.open_born(), BORN_TAIL, (self.config, self.record), marks=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
