"""Apply (`a` on new seats' `c`) says what Enter will change and to whom, and starts on the role
last worked in.  Black-box: `AK_BIN` in a person's terminal over `Sessions`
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

    def opus(self, mark, nth, ticked):
        """Click the `nth` `mark` of Opus, until its row, whole again, has `ticked` marks on."""
        self.click("Opus 5.5 ", mark, nth)
        self.term.wait(lambda screen: [
            line.count("■") for line in lines(screen) if line[2:].startswith("Opus 5.5 ")] == [ticked])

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

    def test_a_starts_on_every_role_changed_on_c_since_it_was_last_applied(self):
        """The owner, 26 Dec 2026: "I updated the builder and review model to these. I applied to all, it
        even says when I want to apply again 'Already up to date'", and the sessions had the old ones."""
        self.up({name: {"model": "fable", "record": CALM} for name in NAMES[:2]})
        self.opus("□", 1, 1)
        self.opus("□", 1, 2)
        self.term.keys("a")
        self.term.wait("□ orchestrates   ■ builds › ■ reviews")
        self.term.keys("Enter")
        self.term.wait("2 sessions updated")
        self.assertEqual({(*record["workers"], "|", *record["reviewers"]) for record in self.records().values()},
                         {("opus", "fable", "|", "opus", "astra")})
        self.term.keys("Escape")
        self.term.wait("a apply to current sessions")
        self.opus("■", 1, 1)
        self.term.keys("a")
        self.term.wait("□ orchestrates   □ builds › ■ reviews")
        self.opus("■", 0, 0)                # a role changed here joins it
        self.term.wait("□ orchestrates   ■ builds   ■ reviews")

    def test_a_forgets_no_role_changed_on_c_before_every_session_has_them_all(self):
        self.up({name: {"model": "fable", "record": CALM} for name in NAMES[:2]})
        self.opus("□", 1, 1)
        self.opus("□", 1, 2)
        both = "□ orchestrates   ■ builds › ■ reviews"

        def again(*escapes):
            self.term.keys(*escapes)
            self.term.wait("a apply to current sessions")
            self.term.keys("a")
            self.term.wait(both)

        self.term.keys("a")
        self.term.wait(both)
        self.click("Apply to current", "■ reviews")         # a role left out
        self.term.wait("□ reviews")
        self.term.keys("Enter")
        self.term.wait("2 sessions updated")
        again("Escape")
        self.click("Choose sessions", "Choose")             # a session left out
        self.term.wait("■ acme-b")
        self.click("■ acme-b", "acme-b")
        self.term.wait("□ acme-b")
        self.term.keys("Enter")
        self.term.wait("1 session updated")
        again("Escape", "Escape")
        self.term.keys("Enter")
        self.term.wait("1 session updated")
        self.assertEqual({tuple(record["reviewers"]) for record in self.records().values()}, {("opus", "astra")})

    def test_a_role_put_back_is_changed_only_where_an_enter_gave_it(self):
        own = {"model": "fable", "record": {**CALM, "workers": ["fable"]}}
        self.up({"acme-a": own, "acme-b": own})
        self.opus("□", 2, 1)
        self.opus("□", 1, 2)
        self.term.keys("a")
        self.term.wait("› ■ builds   ■ reviews")
        self.click("Apply to current", "■ reviews")
        self.term.wait("□ reviews")
        self.term.keys("Enter")
        self.term.wait("2 sessions updated")
        self.term.keys("Escape")
        self.term.wait("a apply to current sessions")
        self.opus("■", 1, 1)                # reviews, which that Enter gave to none
        self.opus("■", 0, 0)                # builds, which it gave to both
        self.term.keys("a")
        self.term.wait("□ orchestrates › ■ builds   □ reviews")
        self.term.keys("Enter")
        self.term.wait("2 sessions updated")
        self.assertEqual([record["workers"] for record in self.records().values()], [["fable"]] * 2)

    def test_a_mark_taken_off_and_put_back_is_no_change(self):
        akconfig.write(self.home, MODELS, workers=["opus", "fable"], reviewers=["astra"])
        self.up({"acme-a": {"model": "fable", "record": CALM}})
        self.opus("■", 0, 0)
        self.opus("□", 1, 1)
        self.opus("□", 1, 2)
        self.term.keys("a")
        self.term.wait("□ orchestrates   □ builds › ■ reviews")

    def test_what_builds_continue_with_taken_off_and_put_back_is_no_change(self):
        akconfig.write(self.home, MODELS, workers=["fable"], reviewers=["astra"],
                       extra='[defaults.continue_with]\nworkers = ["opus", "astra"]\n')
        self.up({"acme-a": {"model": "fable", "record": CALM}})
        self.term.keys("Down", "Right")
        for left in (0, 1):
            self.term.keys("w")
            self.term.wait(lambda screen: [
                line.count("▒") for line in lines(screen) if line[2:].startswith("Opus 5.5 ")] == [left])
        self.opus("□", 1, 1)
        self.term.keys("a")
        self.term.wait("□ orchestrates   □ builds › ■ reviews")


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
