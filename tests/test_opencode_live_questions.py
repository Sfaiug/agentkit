"""OpenCode 2.4.6 keeps its working hook while the question dialog replaces the composer."""

import unittest

from fixtures.sandbox import Sandbox
from agentkit import watch


class OpenCodeQuestions(Sandbox):
    def test_only_the_open_dialog_needs_you_even_with_a_run_going(self):
        seat = {"name": "fix-api", "attached": False}
        runs = [(self.root / "run", {"state": "running", "launched_session": seat["name"],
                                    "started_at": 9000})]

        def word(pane):
            fact = {"event": "UserPromptSubmit", "at": 9990}
            live = watch.classify("opencode", pane, fact, None, {}, 10000)
            return watch.session_state(seat["name"], 10000, session=seat, cfg=self.cfg,
                                       records=runs, live=live, harness="opencode", auth_out={},
                                       gh_out={}, token_out={}, previous={})["word"]

        question = "  ┃\n  ┃  Questions\n  ┃\n  ┃  Which color?"
        wrapped = question + "\n  ┃  More detail about the choice" * watch.PANE_LINES
        box = question + "\n  ┃\n"
        composer = '  ┃\n  ┃  Ask anything… "Explain this"\n  ┃\n  ┃  Build auto\n  ╹▀▀▀'
        clipped = box + ("  ┃  1. Red\n  ┃     A warm color\n  ┃  2. Blue\n  ┃     A cool color\n"
                         "  ┃  3. Type your own answer")
        controls = ("↑↓ select  enter        esc dismiss\n  ┃             submit",
                    "↑↓ select  enter submit  esc dismiss", "enter submit  esc close",
                    "⇆ tab  ↑↓ select  enter confirm  esc dismiss",
                    "⇆ tab  ↑↓        enter        esc\n  ┃         select    toggle       dismiss",
                    "⇆ tab  enter submit  esc dismiss")
        dialogs = [box + "  ┃  " + keys + "\n  ┃" for keys in controls]
        for dialog in (wrapped, clipped, *dialogs):
            with self.subTest(dialog=dialog):
                self.assertEqual(word(dialog), "needs you")
                self.assertEqual(word(dialog + "\n" + composer), "working")
                self.assertEqual(word(dialog.replace("Questions", "Commands")), "working")


if __name__ == "__main__":
    unittest.main()
