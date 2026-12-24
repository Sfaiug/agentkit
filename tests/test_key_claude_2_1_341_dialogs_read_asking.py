"""Claude Code 2.1.341's question, plan approval and permission prompt need you.

2.1.341 (10 Dec 2026) rewords each dialog's hint, lower case, indents it one to three columns
and closes it with a rule carrying the session's name.  Read with that rule as its newest line,
and its hint matching no rule, each dialog read as the composer and its PermissionRequest as a
question answered: on 11 Dec 2026 a seat sat at a question for 18 hours reading `working`.  Each
fixture ends on a 237x54 pane's last rows as captured, its transcript and names invented.
2.1.358's question taking several answers has a hint of its own, which read answered from its
first draw, or from the answer before it on a card of several (24 Dec 2026): a hint no rule
names leaves what the hook said standing.
Black-box: the seat's screen and its hook fact, read by `ak orch why`.
"""

import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home
from fixtures.akseat import FIXTURES, Seat

QUESTION = (FIXTURES / "claude-2.1.341-question-pane.txt").read_text(encoding="utf-8")
# 2.1.291's card: its options start at the left edge over a rule, as a typed draft does
RULED = (FIXTURES / "claude-question-ruled-footer-pane.txt").read_text(encoding="utf-8")
# its `Type something else` under the pointer, typed into or not
SUBMIT = (QUESTION.replace("  ❯ 1. Red", "    1. Red")
          .replace("    3. Type something else", "  ❯ 3. Type something else")
          .replace("enter to select", "enter to submit · ctrl+g to edit in Vim"))
SCREENS = {"question": (QUESTION, "AskUserQuestion", "asking.question"),
           "submit": (SUBMIT, "AskUserQuestion", "asking.question"),
           "two questions": ("claude-2.1.341-two-questions-pane.txt", "AskUserQuestion",
                             "asking.question"),
           "several answers": ("claude-2.1.358-several-answers-pane.txt", "AskUserQuestion",
                               "asking.question"),
           "a hint no rule names": (QUESTION.replace("enter to select", "return to pick"),
                                    "AskUserQuestion", None),
           "such a hint under options at the left edge": (
               RULED.replace("Enter to select", "Return to pick"), "AskUserQuestion", None),
           "plan": ("claude-2.1.341-plan-pane.txt", "ExitPlanMode", "asking.plan"),
           "permission": ("claude-2.1.341-permission-pane.txt", "Bash", "asking.permission")}


class Dialogs(unittest.TestCase):
    def test_each_needs_you_by_its_hook_else_by_its_own_rule(self):
        for name, (screen, tool, rule) in SCREENS.items():
            for heard in (True, False) if rule else (True,):
                with self.subTest(name, heard=heard), Home() as home:
                    Seat(home, "acme", model="opus", screen=screen)
                    if heard:
                        home.write(".agentkit/state/hook-acme.json", {
                            "session": "acme", "event": "PermissionRequest", "kind": tool,
                            "text": "", "at": time.time() - 1})
                    done = home.ak("orch", "why", "acme")
                    self.assertEqual(done.code, 0, done.err)
                    self.assertEqual(done.out.splitlines()[0].split(), ["acme", "needs", "you"])
                    self.assertIn(f"  authority: hook  rule: PermissionRequest/{tool}" if heard
                                  else f"  authority: screen  rule: {rule}", done.out.splitlines())


if __name__ == "__main__":
    unittest.main(verbosity=2)
