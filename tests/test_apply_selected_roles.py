"""`a` changes only the ticked roles of the ticked sessions, over `Sessions`."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from test_key_apply_to_all_lists_its_sessions import BUILDS, SEATS, Sessions
from test_key_defaults_apply_to_all import MODELS, key_line

BACK = lambda s: "a apply to current sessions" in key_line(s)
FABLE = {"workers": ["opus"], "reviewers": ["opus"], "efforts": {"fable": {"effort": "xhigh"}}}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplySelectedRoles(Sessions):
    def raw(self):
        return {n: json.dumps({k: v for k, v in json.loads(
            (self.home.path / f".agentkit/state/session-{n}.json").read_text()).items()
            if k != "seen"}, sort_keys=True).encode() for n in self.seats}

    def enter(self):
        self.term.keys("Enter")
        self.leave(self.term.wait("updated"))
        self.term.wait(BACK)
        return {n: json.loads(b) for n, b in self.raw().items()}

    def test_builds_alone_and_orch_alone_over_only_fable(self):
        self.up({n: {**s, "record": {**s["record"], "note": "keep", "continue_with": {"reviewers": ["opus"]}}}
                 for n, s in SEATS.items()})
        before = {n: json.loads(b) for n, b in self.raw().items()}
        shown = self.asked(*BUILDS)
        self.assertLessEqual({"  Apply to current sessions    □ orchestrates   ■ builds   □ reviews",
                              "  3 sessions  + Fable 5.1 xhigh"}, set(shown))
        self.assertNotIn("restart", "\n".join(shown))
        after = self.enter()
        skip = ("workers", "efforts", "role_choices", "given")
        for n in SEATS:
            self.assertEqual((after[n]["workers"], {k: v for k, v in after[n].items() if k not in skip}),
                             ([*before[n]["workers"], "fable"], {k: v for k, v in before[n].items() if k not in skip}))
        aw, ad = after["acme-web"], after["acme-docs"]
        self.assertEqual((aw["efforts"], aw["role_choices"], ad["efforts"], self.config.read_text()),
                         (before["acme-web"]["efforts"], {"executor": {"fable": ["xhigh"]}},
                          {**before["acme-docs"]["efforts"], "fable": {"effort": "xhigh"}}, self.given))
        self.term.keys("a")
        self.assertNotIn("⏎ apply to", key_line(self.term.wait("Up to date except orchestrates and reviews")))
        self.term.keys("Escape")
        self.term.wait(BACK)
        snap, _ = self.raw(), self.asked("Left", "Left", "Enter", "Escape")
        self.term.keys("Down", "Right", "Space")
        self.term.wait(lambda s: "1 of 2 sessions  Fable 5.1 max → Fable 5.1 xhigh" in s and "⏎ apply to 1" in key_line(s))
        mw, now = self.enter()["acme-web"], self.raw()
        ks = ("workers", "reviewers", "continue_with")
        self.assertEqual((self.seats["acme-web"].wait_lines(1), now["acme-api"], now["acme-docs"],
                          self.config.read_text(), mw["efforts"]["fable"]["effort"], *[mw[k] for k in ks]),
                         (["/effort xhigh"], snap["acme-api"], snap["acme-docs"], self.given,
                          "xhigh", *[aw[k] for k in ks]))

    def test_two_orchestrators_pool_and_fallbacks(self):
        akconfig.write(self.home, MODELS, orchestrator="astra", workers=["fable"], reviewers=["astra"],
                       extra='[defaults.role_choices.orchestrator]\nfable = ["xhigh"]\nopus = ["xhigh"]\n')
        self.up({"acme-f": {"model": "fable", "record": FABLE},
                 "acme-o": {"model": "opus", "record": FABLE},
                 "acme-a": {"model": "astra", "screen": "codex-prompt-pane.txt",
                            "record": {**FABLE, "efforts": {"astra": {"effort": "high"}}}},
                 "acme-keep": {"model": "astra", "record": {**FABLE, "back_to": "fable"}},
                 "acme-take": {"model": "fable", "record": {**FABLE, "back_to": "astra"}}})
        snap, shown = self.raw(), self.asked()
        self.assertLessEqual({"  2 of 5 sessions will change",
                              "  acme-a restarts on Fable 5.1 at xhigh or Opus 5.5 at xhigh."}, set(shown))
        after = self.enter()
        m, tk = after["acme-a"], after["acme-take"]
        self.assertEqual(([self.raw()[n] for n in ("acme-f", "acme-o", "acme-keep")],
                          "back_to" in tk, tk["orchestrator"], self.seats["acme-take"].lines()),
                         ([snap[n] for n in ("acme-f", "acme-o", "acme-keep")], False, "fable", []))
        self.assertIn((m["orchestrator"], m["efforts"][m["orchestrator"]]["effort"]),
                      {("fable", "xhigh"), ("opus", "xhigh")})
        self.term.keys("a")
        self.term.wait("Up to date except builds and reviews")

    def test_reviews_implicit_continue_with_empty_and_mouse_at_40_cols(self):
        akconfig.write(self.home, MODELS, workers=["fable"], reviewers=["astra"],
                       extra='[defaults.continue_with]\nworkers = ["opus"]\nreviewers = ["opus"]\n')
        eff = {"fable": {"effort": "xhigh"}, "astra": {"effort": "high", "review_effort": "medium"}}
        self.up({"acme-imp": {"model": "fable", "record": {"workers": ["opus"], "efforts": FABLE["efforts"]}},
                 "acme-cw": {"model": "fable", "record": {"workers": ["fable"], "reviewers": ["astra"],
                                                          "efforts": eff}}}, size=(40, 20))
        self.term.keys(*["Down"] * 9, "a", "Space")
        self.assertNotIn("⏎ apply to", key_line(self.term.wait("Select a role")))
        self.term.keys("Enter")
        self.click("□ reviews", "reviews")
        self.term.wait(lambda s: "■ reviews" in s and "2 of 2 sessions will change" in s)
        self.term.keys("Space")
        self.assertNotIn("⏎ apply to", key_line(self.term.wait("Choose sessions")))
        self.term.keys("Enter", "Space")
        self.term.wait("2 of 2 sessions will change")
        mid = self.enter()
        self.assertEqual((mid["acme-imp"]["workers"], mid["acme-imp"]["reviewers"], mid["acme-cw"]["continue_with"]),
                         (["opus"], ["opus", "astra"], {"reviewers": ["opus"]}))
        self.asked(*["Up"] * 8, "Enter", "Escape")
        self.assertEqual(self.enter()["acme-cw"]["continue_with"], {"reviewers": ["opus"], "workers": ["opus"]})


if __name__ == "__main__":
    unittest.main()
