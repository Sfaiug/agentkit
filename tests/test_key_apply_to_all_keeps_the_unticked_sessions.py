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
from fixtures.akseat import Seat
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
        self.page("Down", "Down", "Down", "Down", "Down", "Space")
        self.term.wait(lambda screen: key_line(screen) == PAGE_KEYS.replace("3", "2")
                       and "› □ 6 Astra low (1)  Only 6 Astra" in lines(screen)
                       and "  No session restarts." in lines(screen)
                       and "    □ acme-docs" in lines(screen))
        self.applied("acme-api", "acme-web")

    def test_only_selects_every_roster_of_one_model(self):
        self.page("Down", "Right", "Space")
        self.term.wait(lambda screen: key_line(screen) == PAGE_KEYS.replace("3", "2")
                       and "› Only Fable 5.1" in screen)
        self.applied("acme-api", "acme-web")

    def test_enter_follows_a_rename_and_leaves_a_seat_added_since_the_draw_alone(self):
        self.page()
        renamed = self.home.ak("orch", "rename", "acme-api", "acme-auth")
        self.assertEqual(renamed.code, 0, renamed.err)
        self.seats["acme-auth"] = self.seats.pop("acme-api")
        self.seats["acme-data"] = Seat(self.home, "acme-data", **SEATS["acme-api"])
        self.before = self.records()
        self.applied("acme-auth", "acme-docs", "acme-web")

    def test_enter_does_not_give_a_replacement_its_predecessors_tick(self):
        self.page()
        self.home.write(".agentkit/state/session-acme-web.json",
                        {**self.seats["acme-web"].record, "created": 123})
        self.term.keys("Enter")
        self.term.wait(lambda s: 0 < s.find("    ■ acme-web") < s.find("    ■ acme-api"))
        self.assertEqual(self.records(), self.before)

    def test_enter_checks_new_seats_effort_again_before_restarting(self):
        self.page()
        akconfig.write(self.home, {**MODELS, "fable": {**MODELS["fable"], "effort": "high"}},
                       workers=["fable"], reviewers=["astra"])
        self.given = self.config.read_text()
        self.term.keys("Enter")
        self.term.wait("acme-docs restarts on Fable 5.1 at high.")
        self.assertEqual(self.records(), self.before)
        self.applied(*SEATS, effort="high")

    def test_enter_moves_a_seat_as_it_stands_when_the_restart_sentence_still_holds(self):
        self.page()
        self.moved("acme-api", "max")
        self.applied(*SEATS)
        self.assertEqual(self.seats["acme-api"].wait_lines(1), ["/effort xhigh"])

    def test_only_enter_checks_the_panes_again_for_an_unchanged_selection(self):
        self.page()
        self.assertEqual(self.home.tmux("kill-pane", "-t", self.seats["acme-web"].pane).code, 0)
        self.term.keys("Down", "Down", "Down")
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
