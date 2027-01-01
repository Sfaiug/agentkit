"""After Enter, Apply stays open, says how many sessions were updated and lists what each now runs.

Black-box: `AK_BIN` in a person's terminal over `Sessions`
(tests/test_key_apply_to_all_lists_its_sessions.py); fails on main, where Enter closes Apply.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_an_apply_says_a_reason_once import NO_LOGIN
from test_key_apply_to_all_lists_its_sessions import BUILDS, Sessions
from test_key_defaults_apply_to_all import CALM, key_line, lines


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplyStaysOpen(Sessions):
    def test_builds_to_two_of_four_stays_open_then_reviews_to_the_same_two(self):
        self.up({n: {"model": "fable", "record": CALM} for n in ("acme-a", "acme-b", "acme-c", "acme-d")})
        self.term.keys(*BUILDS)
        before_c = self.term.wait("xhigh                  [■]")
        self.asked()
        self.click("■ acme-c", "acme-c"); self.term.wait("□ acme-c")
        self.click("■ acme-d", "acme-d")
        self.term.wait(lambda s: "2 of 4 selected" in s and "⏎ apply to 2" in key_line(s))

        self.term.keys("Enter")
        shown = lines(self.term.wait("✓ 2 sessions updated"))
        self.assertEqual(key_line("\n".join(shown)), "  ↑↓←→ move   ␣ mark   esc back")
        self.assertEqual(shown[shown.index(key_line("\n".join(shown))) - 3], "  ✓ 2 sessions updated")
        updated_at = shown.index("    builds: Opus 5.5 xhigh, Fable 5.1 xhigh · reviews: Opus 5.5 xhigh")
        kept_at = shown.index("    builds: Opus 5.5 xhigh · reviews: Opus 5.5 xhigh")
        self.assertEqual((shown[updated_at + 1], shown[kept_at + 1]),
                         ("    ■ acme-a  ■ acme-b", "    □ acme-c› □ acme-d"))
        mid = self.records()
        self.assertEqual(([mid[n]["workers"] for n in ("acme-a", "acme-b")],
                          [mid[n] for n in ("acme-c", "acme-d")]),
                         ([["opus", "fable"]] * 2, [self.before[n] for n in ("acme-c", "acme-d")]))

        self.term.keys("Left")
        self.term.wait(lambda s: "Up to date except reviews" in s and "✓ 2 sessions updated" not in s)

        self.click("□ reviews", "reviews")
        self.term.wait(lambda s: "■ reviews" in s and "\n  2 sessions  + 6 Astra medium" in s
                       and "⏎ apply to 2" in key_line(s))
        self.term.keys("Enter")
        again = lines(self.term.wait("✓ 2 sessions updated"))
        self.assertIn("    builds: Opus 5.5 xhigh, Fable 5.1 xhigh · reviews: Opus 5.5 xhigh, 6 Astra medium", again)
        end = self.records()
        self.assertEqual(([(end[n]["workers"], end[n]["reviewers"]) for n in ("acme-a", "acme-b")],
                          [end[n] for n in ("acme-c", "acme-d")]),
                         ([(["opus", "fable"], ["opus", "astra"])] * 2, [self.before[n] for n in ("acme-c", "acme-d")]))

        self.term.keys("Escape", "Escape")
        back = self.term.wait(lambda s: key_line(s) == key_line(before_c))
        self.assertNotIn("updated", back)
        self.assertEqual((lines(back)[4:], self.config.read_text()), (lines(before_c)[4:], self.given))

    def test_refused_move_with_double_enter_shows_both_and_tries_once(self):
        self.fakes["claude"].answer("auth", NO_LOGIN, 1)
        self.up({"acme-ok": {"model": "fable", "record": {**CALM, "efforts": {"fable": {"effort": "max"}}}},
                 "acme-bad": {"model": "astra", "alive": False,
                              "record": {"workers": ["astra"], "reviewers": ["astra"]}}})
        self.asked(); self.term.wait("⏎ apply to 2")
        # a seat's login alone: the meters ask for theirs whenever they are read
        tried = lambda: [call["argv"] for call in self.fakes["claude"].calls("auth")].count(["seat"])
        before_auth = tried()
        self.term.type("\r\r")
        shown = lines(self.term.wait(lambda s: "✓ 1 session updated" in s and "signed out" in s))
        self.assertEqual(key_line("\n".join(shown)), "  ↑↓←→ move   ␣ mark   ⏎ apply to 1   esc back")
        self.assertLessEqual({"  ✓ 1 session updated", "  acme-bad: Fable 5.1: Claude is signed out"}, set(shown))
        self.assertEqual((self.seats["acme-ok"].wait_lines(1),
                          tried() - before_auth,
                          self.records()["acme-bad"]), (["/effort xhigh"], 1, self.before["acme-bad"]))

        self.term.keys("Down")
        next_screen = self.term.wait("\n  1 of 2 sessions  6 Astra high → Fable 5.1 xhigh")
        self.assertNotIn("✓ 1 session updated", next_screen)
        self.assertNotIn("signed out", next_screen)
        self.assertIn("⏎ apply to 1", key_line(next_screen))

        self.term.keys("Enter")
        self.assertNotIn("updated", self.term.wait("signed out"))
        self.assertEqual(tried() - before_auth, 2)

    def test_mixed_outcome_keeps_count_and_reason_when_list_scrolls(self):
        self.fakes["claude"].answer("auth", NO_LOGIN, 1)
        ok = {**CALM, "efforts": {"fable": {"effort": "max"}}}
        self.up({**{f"acme-ok{i}": {"model": "fable", "record": ok} for i in range(3)},
                 "acme-bad": {"model": "astra", "alive": False,
                              "record": {"workers": ["astra"], "reviewers": ["astra"]}}}, size=(80, 24))
        self.asked()
        self.term.keys("Enter")
        shown = self.term.wait(lambda s: "✓ 3 sessions updated" in s and "signed out" in s)
        self.assertIn("  acme-bad: Fable 5.1: Claude is signed out", lines(shown))
        self.assertIn("⏎ apply to 1", key_line(shown))


if __name__ == "__main__":
    unittest.main()
