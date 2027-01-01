"""In Apply (`a` on new seats' `c`), the grid is a draft of new seats' settings: edits stay off
config.toml, tick their role, and apply to the ticked sessions.  Over `Sessions`."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig  # noqa: E402
from fixtures.akbin import REAL_TMUX  # noqa: E402
from test_key_apply_to_all_lists_its_sessions import Sessions  # noqa: E402
from test_key_defaults_apply_to_all import MODELS, key_line  # noqa: E402

BACK = lambda s: "a apply to current sessions" in key_line(s)
SEATS = {
    "acme-api": {"model": "fable", "record": {"workers": ["fable", "opus"], "reviewers": ["fable"],
                                              "efforts": {"fable": {"effort": "xhigh", "exec_effort": "max"}}}},
    "acme-docs": {"model": "astra", "screen": "codex-prompt-pane.txt", "record": {
        "workers": ["fable", "astra"], "reviewers": ["astra"], "efforts": {"astra": {"effort": "low"}}}},
    "acme-web": {"model": "fable", "record": {"workers": ["opus"], "reviewers": ["fable"],
                                              "efforts": {"fable": {"effort": "xhigh"}}}},
}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplyDraftGrid(Sessions):
    def roles(self):
        return {n: {k: json.loads((self.home.path / f".agentkit/state/session-{n}.json").read_text()).get(k)
                    for k in ("orchestrator", "workers", "reviewers", "role_choices")}
                for n in self.seats}

    def apply(self, mouse, n):
        if not mouse:
            return self.term.keys("Enter")
        if not any(ch in self.term.screen() for ch in "›["):
            self.click(f"⏎ apply to {n}", "⏎")
            self.term.wait(lambda s: "›" in s or "[" in s)
        self.click(f"⏎ apply to {n}", "⏎")

    def run_flow(self, mouse=False):
        self.up(SEATS, size=(40, 40) if mouse else (100, 30))
        raw, before = self.config.read_bytes(), self.roles()
        # only acme-docs builds with it, shown before `builds` is ticked
        shown = self.asked()
        astra = next(i for i, line in enumerate(shown) if "6 Astra" in line)
        self.assertIn("−", shown[astra + (2 if mouse else 0)])
        if mouse:       # its first model stands above the page
            self.term.type("\x1b[<64;5;5M" * 7)
            self.term.wait("› Fable 5.1")
        self.click("builds ", "■") if mouse else self.term.keys(*["Up"] * 7, "Right", "Right", "Space")
        screen = self.term.wait(lambda s: "□ orchestrates" in s and "■ builds" in s and "□ reviews" in s
                                and "2 of 3 sessions will change" in s)
        self.assertNotIn("restart", screen)
        self.apply(mouse, 2)
        self.term.wait("2 sessions updated")
        after = self.roles()
        self.assertEqual({n: after[n]["workers"] for n in SEATS},
                         {"acme-api": ["opus"], "acme-docs": ["astra"], "acme-web": ["opus"]})
        self.assertEqual({n: (after[n]["orchestrator"], after[n]["reviewers"]) for n in SEATS},
                         {n: (before[n]["orchestrator"], before[n]["reviewers"]) for n in SEATS})
        self.assertEqual((self.config.read_bytes(), self.fakes["claude"].calls("interactive")), (raw, []))

        self.click("Opus", "□", 1) if mouse else self.term.keys("Down", "Right", "Space")
        self.term.wait(lambda s: "■ builds" in s and "■ reviews" in s)
        self.click("Opus", "xhigh") if mouse else self.term.keys("Right", "Enter")
        self.term.wait("□ high")
        self.click("□ high", "□") if mouse else self.term.keys("Up", "Space")
        self.term.wait("high, xhigh")
        self.term.keys("Escape", "Left")       # its list closed, onto its mark, where Enter applies
        self.term.wait("⏎ apply to 3")
        self.apply(mouse, 3)
        self.term.wait("3 sessions updated")
        for n, rec in self.roles().items():
            self.assertIn("opus", rec["reviewers"], n)
            self.assertEqual(rec["role_choices"]["reviewer"]["opus"], ["high", "xhigh"], n)
        self.assertEqual(self.config.read_bytes(), raw)

        self.click("↓ Choose sessions", "Choose") if mouse else self.term.keys("Right")
        self.assertIn("high, xhigh", self.term.wait("Up to date except orchestrates"))
        self.click("high, xhigh", "■") if mouse else self.term.keys("Left", "Space")
        self.term.wait("\n  3 sessions  − Opus 5.5 high + xhigh")
        self.apply(mouse, 3)
        self.term.wait("3 sessions updated")
        for n, rec in self.roles().items():
            self.assertNotIn("opus", rec["reviewers"], n)
        self.click("Astra", "−")            # only acme-docs builds with it: given to all, then to none
        self.term.wait("\n  3 sessions  + 6 Astra high")
        self.click("Astra", "■")
        self.term.wait("\n  1 of 3 sessions  − 6 Astra low")
        self.apply(mouse, 1)
        self.term.wait("1 session updated")
        self.assertEqual(self.roles()["acme-docs"]["workers"], [])

        self.click("esc back", "esc") if mouse else self.term.keys("Escape", "Escape")
        self.term.wait(BACK)
        self.click("a apply", "a") if mouse else self.term.keys("a")
        screen = self.term.wait("⏎ apply to ")
        self.assertTrue("■ orchestrates" in screen and "□ builds" in screen and "high, xhigh" not in screen)
        self.assertEqual(self.config.read_bytes(), raw)

    def test_draft_grid_edits_apply_without_touching_config_or_restarting(self):
        self.run_flow(mouse=False)

    def test_same_by_mouse_at_40_columns(self):
        self.run_flow(mouse=True)

    def test_an_effort_some_sessions_keep_is_partly_on_and_taken_out_of_them_all(self):
        self.up(SEATS)                                  # acme-api builds with fable at max
        self.asked()
        self.click("Fable 5.1 ", "xhigh", 1)
        self.term.wait("− max")
        self.click("− max", "−")
        self.term.wait("[■]max")
        self.term.keys("Space")
        self.term.wait("[□]max")
        self.term.keys("Escape", "Left", "Enter")      # closed, Enter applies on its mark
        self.term.wait("updated")
        self.assertEqual(self.roles()["acme-api"]["role_choices"], {"executor": {"fable": ["xhigh"]}})

    def test_an_effort_some_sessions_keep_is_off_where_the_draft_runs_at_one(self):
        self.up(SEATS)                                  # acme-docs builds with astra at low
        self.asked()
        self.click("6 Astra ", "−")
        self.term.wait("■ builds")
        self.term.keys("w")
        self.term.wait("[▒]high")
        self.click("■ builds", "■")                     # its builds left as they are
        self.term.wait("□ builds")
        self.click("6 Astra ", "high")
        self.assertIn("│ ○ low ", self.term.wait("●]high"))

    def test_hand_ticked_role_keeps_guess_replaceable_and_edited_draft_freezes_efforts(self):
        self.up(SEATS)
        self.asked()
        self.click("Apply to current", "□ builds")
        self.term.wait("■ builds")
        self.click("6 Astra ", "■")                     # first grid edit replaces `orch` guess alone
        screen = self.term.wait(lambda s: "□ orchestrates" in s and "■ builds" in s and "■ reviews" in s)
        self.assertNotIn("restart", screen)

        self.click("Opus 5.5 ", "□", 1)
        self.term.wait("3 of 3 sessions will change")
        self.term.keys("Enter")
        self.term.wait("3 sessions updated")
        akconfig.write(self.home, {**MODELS, "fable": {"harness": "claude", "effort": "low"}},
                       workers=["fable"], reviewers=["astra"])
        self.term.keys("Left")
        screen = self.term.wait("Up to date except orchestrates")
        self.assertIn("Fable 5.1            ■ xhigh", screen)
        self.term.keys("Escape", "Escape")
        self.term.wait(BACK)
        self.term.keys("a")
        self.assertIn("Fable 5.1            ■ low", self.term.wait("⏎ apply to "))


if __name__ == "__main__":
    unittest.main()
