"""Apply (`a` on new seats' `c`) says what Enter will change and to whom, and starts on the roles
this visit to `c` changed.  Black-box: `AK_BIN` in a person's terminal over `Sessions`
(tests/test_key_apply_to_all_lists_its_sessions.py); fails on main, which only counts."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agentkit import apply_panel, terminal
from agentkit.current_roles import SessionChanges
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import models_page
from test_key_apply_to_all_lists_its_sessions import Sessions
from test_key_defaults_apply_to_all import CALM, MODELS, key_line, lines

NAMES = ("acme-a", "acme-b", "acme-c")
BOTH = {**CALM, "workers": ["opus", "fable"]}


def seat(model="fable", effort="xhigh", **record):
    return {"model": model, **({"screen": "codex-prompt-pane.txt"} if model == "astra" else {}),
            "record": {**CALM, "efforts": {model: {"effort": effort}, "opus": {"effort": "xhigh"}}, **record}}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplySaysWhatItWillChange(Sessions):
    def says(self, line):
        return self.term.wait(lambda screen: "  " + line in lines(screen))

    def roles(self, *names):
        """Apply with its list open and the roles `names` ticked in place of `orch`."""
        self.asked()
        for name in ("■ orchestrates", *(f"□ {name}" for name in names)):
            self.click("Apply to current", name)
            self.term.wait(name.translate({ord("■"): "□", ord("□"): "■"}))

    def test_a_builder_added_to_three_and_taken_out_again(self):
        self.up({name: {"model": "fable", "record": CALM} for name in NAMES})
        self.roles("builds")
        self.says("3 sessions  + Fable 5.1 xhigh")
        self.term.keys("Enter")
        self.term.wait("3 sessions updated")
        self.click("Fable 5.1 ", "■", 1)
        self.says("3 sessions  − Fable 5.1 xhigh")

    def test_a_builder_one_of_three_has(self):
        self.up({"acme-a": {"model": "fable", "record": BOTH},
                 **{name: {"model": "fable", "record": CALM} for name in NAMES[1:]}})
        self.roles("builds")
        self.says("2 of 3 sessions  + Fable 5.1 xhigh")

    def test_two_sessions_that_change_differently_are_counted(self):
        self.up({"acme-a": {"model": "fable", "record": CALM}, "acme-b": seat(
            workers=["fable"], role_choices={"executor": {"fable": ["high"]}}),
                 "acme-c": seat(workers=["fable"])})
        self.roles("builds")
        self.click("Opus 5.5 ", "−", 0)     # some build with it: given to all
        self.says("3 of 3 sessions will change")

    def test_builds_beside_reviews_are_counted(self):
        self.up({name: {"model": "fable", "record": CALM} for name in NAMES[:2]})
        self.roles("builds", "reviews")
        self.says("2 of 2 sessions will change")

    def test_orchestrators_and_the_words_of_the_list(self):
        self.up({**{name: seat("astra", "low") for name in NAMES[:2]}, "acme-opus": seat("opus")})
        self.asked()
        self.says("3 sessions  → Fable 5.1 xhigh")
        self.term.wait("› ■ All (3)  Current orchestrator")
        self.click("■ acme-opus", "acme-opus")
        shown = lines(self.says("2 sessions  6 Astra low → Fable 5.1 xhigh"))
        self.assertIn("  ↓ Choose sessions  2 of 3 selected · 6 Astra only", shown)
        self.assertIn("  ■ 6 Astra low (2)  Only 6 Astra", shown)
        self.assertIn("  □ Opus 5.5 xhigh (1)  Only Opus 5.5", shown)
        self.click("■ acme-b", "acme-b")
        shown = lines(self.says("1 session  6 Astra low → Fable 5.1 xhigh"))
        self.assertIn("  − 6 Astra low (1 of 2)  Only 6 Astra", shown)
        self.assertIn("  ↓ Choose sessions  acme-a", shown)
        self.click("Only Opus 5.5", "Only")
        self.assertIn("  ↓ Choose sessions  acme-opus · Opus 5.5 only",
                      lines(self.says("1 session  Opus 5.5 xhigh → Fable 5.1 xhigh")))

    def test_no_line_is_wider_than_a_narrow_screen(self):
        self.up({name: seat("astra", "medium") for name in NAMES}, size=(40, 40))
        shown = self.asked()
        self.assertIn("› ■ All (3)  Current orchestrator", shown)
        self.assertIn("  3 of 3 sessions will change", shown)      # its name would not fit beside it
        self.click("■ acme-c", "acme-c")
        fewer = lines(self.says("2 of 2 sessions will change"))
        self.assertIn("  − 6 Astra medium (3)  Only 6 Astra", fewer)       # nor would `2 of 3`
        self.assertEqual(fewer.index(key_line("\n".join(fewer))), shown.index(key_line("\n".join(shown))))
        self.assertLessEqual(max(map(terminal.cells, shown + fewer)), 40)

    def test_two_releases_with_one_name_are_counted(self):
        akconfig.write(self.home, {**MODELS, "opus": {"harness": "claude", "label": "Fable 5.1"}},
                       workers=["fable"], reviewers=["astra"])
        self.up({name: seat("opus") for name in NAMES[:2]})
        self.asked()
        self.says("2 of 2 sessions will change")

    def test_a_starts_on_the_role_last_worked_in(self):
        self.up({"acme-a": {"model": "fable", "record": CALM}})
        self.term.keys("Right", "Right", "a")       # only the highlight moved: orchestrators
        self.term.wait("■ orchestrates   □ builds   □ reviews")
        self.term.keys("Escape")
        self.term.wait("a apply to current sessions")
        self.opus("□", 2, 1)
        self.term.keys(*["Down"] * 5, "a")
        self.term.wait("□ orchestrates   □ builds › ■ reviews")

    def opus(self, mark, nth, ticked, row="Opus 5.5 "):     # click its `nth` `mark`, until `row` has `ticked` on
        self.click(row, mark, nth)
        self.term.wait(lambda s: [n.count("■") for n in lines(s) if n[2:].startswith(row)] == [ticked])

    def enter(self):        # apply to the one session, and back to new seats' page
        self.term.keys("Enter")
        self.term.wait("1 session updated")
        self.term.keys("Escape")
        self.term.wait("a apply to current sessions")

    def test_a_starts_on_every_role_this_visit_changed(self):
        marks = {"workers": ["opus", "fable"], "reviewers": ["astra"]}
        akconfig.write(self.home, MODELS, **marks)
        self.up({"acme-a": {"model": "fable", "record": {**CALM, **marks}},       # and one Apply cannot read
                 "acme-b": {"model": "fable", "record": {**CALM, "continue_with": ["opus"]}}}, own=False)
        for clicks, builds in (((("■", 0, 0), ("□", 2, 1)), "■"),     # Opus from builds to reviews
                               ((), "■"),       # still, as an Enter may leave a session out
                               ((("□", 1, 2), ("■", 1, 1)), "■"),     # put back, but not in the session
                               ((("□", 1, 2),), "□")):                # and there too
            for click in clicks:
                self.opus(*click)
            self.term.keys("a")
            self.term.wait(f"□ orchestrates   {builds} builds › ■ reviews")
            self.term.keys("Enter")
            self.term.wait(lambda screen: "1 session updated" in screen or "Already up to date" in screen)
            self.term.keys("Escape")
            self.term.wait("a apply to current sessions")

    def test_a_role_put_back_is_not_ticked_for_a_session_that_had_it_already(self):
        self.up({"acme-a": seat("opus", workers=["astra"])})      # new seats orchestrate with Fable
        self.opus("□", 0, 1)
        self.opus("□", 0, 2)            # Opus orchestrates and builds
        self.term.keys("a")
        self.term.wait("■ orchestrates › ■ builds   □ reviews")
        self.enter()                    # changes its builders alone
        self.opus("■", 0, 1)            # orchestrates put back
        self.opus("□", 1, 2)            # and Opus reviews
        self.term.keys("a")
        self.term.wait("□ orchestrates   ■ builds › ■ reviews")

    def test_a_role_put_back_is_not_ticked_for_what_a_sessions_owner_picked_since(self):
        self.up({"acme-a": {"model": "fable", "record": CALM}})
        fable = "Fable 5.1 "
        for clicks in ((("□", 0, 1), ("■", 0, 1, fable)),       # Opus orchestrates in Fable's place
                       (("□", 0, 2, fable), ("■", 0, 0))):     # and Fable again, each given to acme-a
            for click in clicks:
                self.opus(*click)
            self.term.keys("a")
            self.term.wait("■ orchestrates   □ builds   □ reviews")
            self.enter()
        page, self.term = self.term, models_page(self, self.home, "acme-a", env={"NO_COLOR": "1"})
        self.term.wait("acme-a · models")       # in another window its owner moves it to Opus
        self.click("Opus 5.5 ", "○")
        self.term.wait("Move acme-a to Opus 5.5?")
        self.term.keys("Down", "Enter")
        self.term.wait(lambda _: self.records()["acme-a"]["orchestrator"] == "opus")
        self.term = page
        self.opus("□", 2, 1)
        self.term.keys("a")
        self.term.wait("□ orchestrates   □ builds › ■ reviews")

    def test_a_role_changed_in_apply_alone_is_not_ticked_again(self):
        self.up({"acme-a": {"model": "fable", "record": CALM}})
        self.term.keys("a")
        self.term.wait("■ orchestrates   □ builds   □ reviews")
        self.opus("□", 0, 1)
        self.opus("■", 0, 1, "Fable 5.1 ")
        self.term.wait("→ Opus 5.5")
        self.enter()                    # acme-a gets Opus, new seats keep Fable
        self.opus("□", 2, 1)
        self.term.keys("a")
        self.term.wait("□ orchestrates   □ builds › ■ reviews")

    def test_a_builder_an_enter_gave_is_taken_back_beside_one_its_owner_added(self):
        self.up({"acme-a": {"model": "fable", "record": {
            **CALM, "workers": ["fable"], "reviewers": ["astra"]}}}, own=False)
        self.opus("□", 1, 1)
        self.term.keys("a")
        self.term.wait("□ orchestrates › ■ builds   □ reviews")
        self.enter()
        page, self.term = self.term, models_page(self, self.home, "acme-a", env={"NO_COLOR": "1"})
        self.term.wait("acme-a · models")
        self.click("6 Astra ", "□", 0)
        self.term.wait(lambda _: "astra" in self.records()["acme-a"]["workers"])
        self.term = page
        self.opus("■", 0, 0)            # Opus moves from builds
        self.opus("□", 2, 1)            # to reviews
        self.term.keys("a")
        self.term.wait("□ orchestrates   ■ builds › ■ reviews")
        self.enter()
        self.assertEqual(self.records()["acme-a"]["workers"], ["fable", "astra"])


class TheWords(unittest.TestCase):
    def test_several_marks_and_what_only_a_count_can_say(self):
        labels = {"neon": "4 Neon", "opus": "Opus 5.5", "cafe": "Café"}
        swap = {"opus": ["high"]}, {"neon": ["high", "xhigh"]}
        builds, reviews = ([SessionChanges(marks={role: swap})] for role in ("executor", "reviewer"))
        for utf8, minus, arrow in ((True, "−", "→"), (False, "-", "->")):
            with patch.object(terminal, "utf8", return_value=utf8):
                for proposed, said in (
                        (builds + reviews, f"+ 4 Neon high + xhigh  {minus} Opus 5.5 high"),
                        ([SessionChanges(marks={"orchestrator": swap})],
                         f"Opus 5.5 high {arrow} 4 Neon high + xhigh"),
                        (builds + [SessionChanges(marks={"executor": swap[::-1]})], ""),
                        ([SessionChanges(marks={"orchestrator": swap, "executor": swap})], ""),
                        ([SessionChanges(continues={"workers": ["opus"]})], ""),
                        ([*builds, SessionChanges(continues={"workers": ["opus"]})], "")):
                    self.assertEqual(apply_panel.change(proposed, labels), said)
        # a model gone from the config and an effort, their accents spelled another way
        with patch.object(terminal, "utf8", return_value=True):
            self.assertEqual(apply_panel.change([SessionChanges(marks={"orchestrator": (
                {"Cafe\u0301": ["e\u0301leve\u0301"]}, {"cafe": ["élevé"]})})], labels), "")


if __name__ == "__main__":
    unittest.main()
