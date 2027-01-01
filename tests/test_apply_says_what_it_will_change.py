"""Apply (`a` on new seats' `c`) says what Enter will change and to whom, and starts on the roles
changed on `c`.  Black-box: `AK_BIN` in a person's terminal over `Sessions`
(tests/test_key_apply_to_all_lists_its_sessions.py); fails on main, which only counts."""

from pathlib import Path
import sys
import time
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
import test_key_removed_subscription_signs_out as signs_out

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
        self.says("Up to date except reviews; builds and reviews marked in acme-a, acme-b, acme-c")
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

    def test_names_without_room_leave_the_controls_in_view(self):
        given = {"workers": ["fable", "opus"], "reviewers": ["astra"]}
        for height, names, last in ((30, NAMES, "acme-a, acme-b, acme-c"),
                                    (10, ["acme-d"], "Up to date except builds marked in…")):
            self.up({name: seat(**given) for name in names}, size=(40, height))
            self.term.keys("a")
            shown = lines(self.says(last))
            self.assertIn("  › ■ orchestrates   □ builds", shown)

    def test_two_releases_with_one_name_are_counted(self):
        akconfig.write(self.home, {**MODELS, "opus": {"harness": "claude", "label": "Fable 5.1"}},
                       workers=["fable"], reviewers=["astra"])
        self.up({name: seat("opus") for name in NAMES[:2]})
        self.asked()
        self.says("2 of 2 sessions will change")

    def test_a_session_s_own_marks_are_said_not_called_up_to_date(self):
        same = {"workers": ["fable"], "reviewers": ["astra"]}       # as the settings have them
        self.up({"acme-a": seat(**same, role_choices={"executor": {"fable": ["high", "xhigh"]}}),
                 "acme-b": seat(workers=["fable"], reviewers=["astra", "opus"]), "acme-c": seat(**same),
                 "acme-d": seat(workers=["fable"], reviewers=[])})
        self.asked()
        self.says("Up to date except reviews; builds marked in acme-a; reviews marked in acme-b")
        self.click("■ acme-d", "acme-d")
        self.says("Up to date except builds marked in acme-a; reviews marked in acme-b")
        self.click("■ acme-a", "acme-a")
        self.says("Up to date except reviews marked in acme-b")
        self.click("■ acme-b", "acme-b")
        self.says("Already up to date")

    def test_a_starts_on_the_role_last_worked_in(self):
        self.up({"acme-a": {"model": "fable", "record": CALM}})
        self.term.keys("Right", "Right", "a")       # only the highlight moved: orchestrators
        self.term.wait("■ orchestrates   □ builds   □ reviews")
        self.says("Up to date except builds and reviews; builds and reviews marked in acme-a")
        self.term.keys("Escape")
        self.term.wait("a apply to current sessions")
        self.opus("□", 2, 1)
        self.term.keys(*["Down"] * 5, "a")
        self.term.wait("□ orchestrates   □ builds › ■ reviews")

    def opus(self, mark, nth, ticked):      # click its `nth` `mark`, until its row has `ticked` marks on
        self.click("Opus 5.5 ", mark, nth)
        self.term.wait(lambda s: [n.count("■") for n in lines(s) if n[2:].startswith("Opus 5.5 ")] == [ticked])

    def test_a_model_taken_out_ticks_the_roles_it_was_in_alone(self):
        spare = {name: {"harness": "claude", "label": label} for name, label in (
            ("neon", "4 Neon"), ("cafe", "3 Cafe"))}
        akconfig.write(self.home, {**MODELS, **spare}, workers=["opus", "fable"], reviewers=["opus", "astra"],
                       extra='[defaults.continue_with]\nworkers = ["cafe"]')
        self.up({"acme-a": {"model": "fable", "record": CALM}})
        self.term.keys("Enter")             # the orchestrator's efforts looked at first: worked in before
        self.term.wait("■ xhigh")
        self.term.keys("Escape")
        self.term.wait("a apply to current sessions")
        for label, ticked in (("4 Neon", "› □ orchestrates   □ builds   □ reviews"),     # in no role
                              ("3 Cafe", "□ orchestrates › ■ builds   □ reviews"),      # continued with
                              ("Opus 5.5", "□ orchestrates › ■ builds   ■ reviews")):
            self.click("Claude Code", "Claude Code")
            self.term.wait(f"■ {label}")
            self.click(f"■ {label}", f"■ {label}")
            self.term.wait(f"[□]{label}")
            self.term.keys("Escape")
            self.term.wait("a apply to current sessions")
            self.term.keys("a")
            self.term.wait(ticked)
            self.term.keys("Escape")
            self.term.wait("a apply to current sessions")

    def test_a_provider_removed_on_subscriptions_ticks_the_roles_it_was_in_alone(self):
        week = {"meters": [{"name": "weekly", "used": 40, "window_secs": 604800}], "error": None}
        for name, opened_on in ("acme-a", "Subscriptions"), ("acme-b", "ChatGPT"):    # its row, then a meter
            with self.subTest(opened_on):
                self.home.write(".agentkit/state/usage.json", {
                    "fetched_at": time.time(), "providers": {"anthropic": week, "openai": week}})
                akconfig.write(self.home, MODELS, workers=["astra", "fable"], reviewers=["opus"])
                self.up({name: {"model": "opus", "record": CALM}})
                self.term.wait(opened_on)
                self.click(opened_on, opened_on)
                self.term.wait("+ add a subscription")
                # another window's save, read on that page, is no press
                akconfig.write(self.home, MODELS, workers=["astra", "fable"], reviewers=["fable"])
                signs_out.Subscriptions.remove(self, "ChatGPT", "  Remove ChatGPT and its models?")
                self.term.keys("Escape")
                self.term.wait("a apply to current sessions")
                self.term.keys("a")
                self.term.wait("□ orchestrates › ■ builds   □ reviews")

    to = signs_out.Subscriptions.to

    def test_a_starts_on_every_role_this_visit_changed(self):
        marks = {"workers": ["opus", "fable"], "reviewers": ["astra"]}
        akconfig.write(self.home, MODELS, **marks)
        self.up({"acme-a": {"model": "fable", "record": {**CALM, **marks}}}, own=False)
        self.opus("■", 0, 0)                # Opus from builds to reviews
        self.opus("□", 2, 1)
        for said in ("1 session updated", "Already up to date"):    # an Enter may leave a session out
            self.term.keys("a")
            self.term.wait("□ orchestrates   ■ builds › ■ reviews")
            self.term.keys("Enter")
            self.term.wait(said)
            self.click("6 Astra ", "□", 0)      # a role changed in Apply joins them
            self.term.wait("■ orchestrates   ■ builds   ■ reviews")
            self.term.keys("Escape")
            self.term.wait("a apply to current sessions")
        self.assertEqual(self.records()["acme-a"]["workers"], ["fable"])
        self.opus("□", 1, 2)                # builds put back; another window changes it and who orchestrates
        akconfig.write(self.home, MODELS, orchestrator="astra", workers=["fable"],
                       reviewers=["astra", "opus"])
        self.term.wait("6 Astra              ■")
        self.opus("■", 0, 0)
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
