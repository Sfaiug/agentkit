"""Claude Code 2.1.341's question, plan approval and permission prompt read `asking`.

2.1.341 (10 Dec 2026) rewords each dialog's hint, lower case, indents it one to three columns
and closes it with a rule carrying the session's name.  Read with that rule as its newest line,
and its hint matching no rule, each dialog read as the composer and its PermissionRequest as a
question answered: on 11 Dec 2026 a seat sat at a question for 18 hours reading `working`.  Each
fixture ends on a 237x54 pane's last rows as captured, its transcript and names invented.
"""
import unittest

from fixtures.sandbox import REPO
from agentkit import watch


def pane(what):
    return (REPO / f"tests/fixtures/claude-2.1.341-{what}-pane.txt").read_text(encoding="utf-8")


QUESTION = pane("question")
# its `Type something else` under the pointer, typed into or not
SUBMIT = (QUESTION.replace("  ❯ 1. Red", "    1. Red")
          .replace("    3. Type something else", "  ❯ 3. Type something else")
          .replace("enter to select", "enter to submit · ctrl+g to edit in Vim"))
SCREENS = {"question": (QUESTION, "AskUserQuestion", "asking.question"),
           "submit": (SUBMIT, "AskUserQuestion", "asking.question"),
           "two questions": (pane("two-questions"), "AskUserQuestion", "asking.question"),
           "plan": (pane("plan"), "ExitPlanMode", "asking.plan"),
           "permission": (pane("permission"), "Bash", "asking.permission")}


class Dialogs(unittest.TestCase):
    def test_each_reads_asking_by_its_hook_else_by_its_own_rule(self):
        for name, (screen, tool, rule) in SCREENS.items():
            tail = watch.pane_tail(screen)
            asked = {"event": "PermissionRequest", "kind": tool, "text": "", "at": 100.0}
            with self.subTest(name):
                self.assertEqual((watch.screen_rule("claude", tail)[0] or {}).get("id"), rule)
                for fact, authority in ((asked, "hook"), ({}, "screen")):
                    found = watch.classify("claude", tail, fact, None, {}, 101.0)
                    self.assertEqual((found["state"], found["authority"]), ("asking", authority))


if __name__ == "__main__":
    unittest.main(verbosity=2)
