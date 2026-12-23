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
from test_key_apply_to_all_lists_its_sessions import Sessions
from test_key_defaults_apply_to_all import CALM, key_line, lines


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplyStaysOpen(Sessions):
    def test_builds_to_two_of_four_stays_open_then_reviews_to_the_same_two(self):
        seats = {name: {"model": "fable", "record": CALM}
                 for name in ("acme-a", "acme-b", "acme-c", "acme-d")}
        self.up(seats)
        self.term.keys("Right", "Right")
        before_c = self.term.wait(lambda s: "[■]" in s)
        self.asked()
        self.click("■ acme-c", "acme-c")
        self.term.wait("□ acme-c")
        self.click("■ acme-d", "acme-d")
        self.term.wait(lambda s: "2 of 4 selected" in s and "⏎ apply to 2" in key_line(s))

        self.term.keys("Enter")
        shown = lines(self.term.wait("✓ 2 sessions updated"))
        self.assertEqual(key_line("\n".join(shown)), "  ↑↓←→ move   ␣ mark   esc back")
        self.assertEqual(shown[shown.index(key_line("\n".join(shown))) - 2],
                         "  ✓ 2 sessions updated")
        updated_at = shown.index("    builds: Opus 5.5 xhigh, Fable 5.1 xhigh · reviews: Opus 5.5 xhigh")
        kept_at = shown.index("    builds: Opus 5.5 xhigh · reviews: Opus 5.5 xhigh")
        self.assertIn("■ acme-a", shown[updated_at + 1])
        self.assertIn("■ acme-b", shown[updated_at + 1])
        self.assertIn("□ acme-c", shown[kept_at + 1])
        self.assertIn("□ acme-d", shown[kept_at + 1])
        mid = self.records()
        for name in ("acme-a", "acme-b"):
            self.assertEqual(mid[name]["workers"], ["opus", "fable"])
        for name in ("acme-c", "acme-d"):
            self.assertEqual(mid[name], self.before[name])

        self.term.keys("Left")
        after_key = self.term.wait("Already up to date")
        self.assertNotIn("✓ 2 sessions updated", after_key)

        self.click("□ reviews", "reviews")
        self.term.wait(lambda s: "■ reviews" in s and "2 of 2 sessions will change" in s
                       and "⏎ apply to 2" in key_line(s))
        self.term.keys("Enter")
        again = lines(self.term.wait("✓ 2 sessions updated"))
        self.assertIn("    builds: Opus 5.5 xhigh, Fable 5.1 xhigh · reviews: Opus 5.5 xhigh, 6 Astra medium",
                      again)
        end = self.records()
        for name in ("acme-a", "acme-b"):
            self.assertEqual((end[name]["workers"], end[name]["reviewers"]),
                             (["opus", "fable"], ["opus", "astra"]))
        for name in ("acme-c", "acme-d"):
            self.assertEqual(end[name], self.before[name])

        self.term.keys("Escape", "Escape")
        back = self.term.wait(lambda s: key_line(s) == key_line(before_c))
        self.assertNotIn("updated", back)
        self.assertEqual(lines(back)[4:], lines(before_c)[4:])
        self.assertEqual(self.config.read_text(), self.given)

    def test_refused_move_with_double_enter_shows_both_and_tries_once(self):
        self.fakes["claude"].answer("auth", NO_LOGIN, 1)
        self.up({"acme-ok": {"model": "fable", "record": {**CALM, "efforts": {"fable": {"effort": "max"}}}},
                 "acme-bad": {"model": "astra", "alive": False,
                              "record": {"workers": ["astra"], "reviewers": ["astra"]}}})
        self.asked()
        self.term.wait("⏎ apply to 2")
        before_auth = len(self.fakes["claude"].calls("auth"))

        self.term.type("\r\r")
        shown = lines(self.term.wait(lambda s: "✓ 1 session updated" in s and "signed out" in s))
        self.assertEqual(key_line("\n".join(shown)), "  ↑↓←→ move   ␣ mark   ⏎ apply to 1   esc back")
        self.assertIn("  ✓ 1 session updated", shown)
        self.assertIn("  acme-bad: Fable 5.1: Claude is signed out", shown)
        self.assertEqual(self.seats["acme-ok"].wait_lines(1), ["/effort xhigh"])
        self.assertEqual(len(self.fakes["claude"].calls("auth")) - before_auth, 1)
        self.assertEqual(self.records()["acme-bad"], self.before["acme-bad"])

        self.term.keys("Down")
        next_screen = self.term.wait("1 of 2 sessions will change")
        self.assertNotIn("✓ 1 session updated", next_screen)
        self.assertNotIn("signed out", next_screen)
        self.assertIn("⏎ apply to 1", key_line(next_screen))

        self.term.keys("Enter")
        retried = self.term.wait("signed out")
        self.assertNotIn("updated", retried)
        self.assertEqual(len(self.fakes["claude"].calls("auth")) - before_auth, 2)


if __name__ == "__main__":
    unittest.main()
