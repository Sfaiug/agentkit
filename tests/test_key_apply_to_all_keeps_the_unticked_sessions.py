"""In `a apply to current sessions`' list the owner unticks the sessions to keep, and Enter gives
new seats' models and efforts to the ticked alone.

The owner, 1 Dec 2026: "I want to have the option in the settings to update all sessions except
certain ones", for when "I have no usage remaining for one provider, but other providers are
still running with usage in sessions, I want to keep them the same, but change the others."
Black-box: the program `AK_BIN` names, in a person's terminal over seats as ak leaves them, as
tests/test_key_apply_to_all_lists_its_sessions.py drives the page; this test fails against
`/bin/false`.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from test_key_apply_to_all_lists_its_sessions import PAGE_KEYS, QUESTION, SEATS, Sessions
from test_key_defaults_apply_to_all import MODELS, key_line, lines


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplyToAllKeepsTheUntickedSessions(Sessions):
    def moved(self, name, effort):
        """`name`'s record moved to `effort`, as its own `c` moves it."""
        path = self.home.path / f".agentkit/state/session-{name}.json"
        record = json.loads(path.read_text())
        record["efforts"]["fable"]["effort"] = effort
        path.write_text(json.dumps(record))

    def test_a_model_unticked_keeps_its_sessions(self):
        self.page("Down", "Down", "Down", "Down", "Space")
        self.term.wait(lambda screen: key_line(screen) == PAGE_KEYS.replace("2", "1")
                       and "› □ 6 Astra low (1)  Only 6 Astra" in lines(screen)
                       and "  1 of 2 sessions  Fable 5.1 max → Fable 5.1 xhigh" in lines(screen) and "restart" not in screen
                       and "    □ acme-docs" in lines(screen))
        self.applied("acme-api", "acme-web")

    def test_only_selects_every_roster_of_one_model(self):
        self.page("Down", "Right", "Space")
        self.term.wait(lambda screen: key_line(screen) == PAGE_KEYS.replace("2", "1")
                       and "› Only Fable 5.1" in screen)
        self.applied("acme-api", "acme-web")

    def test_the_question_follows_new_seats_effort_before_enter_restarts(self):
        self.page()
        akconfig.write(self.home, {**MODELS, "fable": {**MODELS["fable"], "effort": "high"}},
                       workers=["fable"], reviewers=["astra"])
        self.given = self.config.read_text()
        self.term.wait("acme-docs restarts on Fable 5.1 at high.")
        self.assertEqual(self.records(), self.before)
        self.applied(*SEATS, effort="high")

    def test_enter_moves_a_seat_as_it_stands_when_the_restart_sentence_still_holds(self):
        self.page()
        self.moved("acme-api", "max")
        self.term.keys("Enter")
        self.term.wait("⏎ apply to 3")
        self.applied(*SEATS)
        self.assertEqual(self.seats["acme-api"].wait_lines(1), ["/effort xhigh"])

    def test_only_enter_checks_the_panes_again_for_an_unchanged_selection(self):
        self.page()
        self.assertEqual(self.home.tmux("kill-pane", "-t", self.seats["acme-web"].pane).code, 0)
        self.term.keys("Down", "Down")
        self.assertEqual(lines(self.term.wait("  › ■ acme-api").rstrip())[-4:-2], QUESTION)
        self.term.keys("Enter")
        self.term.wait("acme-docs, acme-web restart on Fable 5.1 at xhigh.")
        self.assertEqual(self.records(), self.before)
        self.assertEqual(self.fakes["claude"].calls("interactive"), [])
        self.applied(*SEATS)
        self.assertEqual({call["env"]["AGENTKIT_SESSION"]
                          for call in self.fakes["claude"].calls("interactive")},
                         {"acme-docs", "acme-web"})


if __name__ == "__main__":
    unittest.main()
