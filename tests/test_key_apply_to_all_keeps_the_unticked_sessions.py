"""On `a apply to all sessions`' page the owner unticks the sessions to keep, and `× Apply` gives
new seats' models and efforts to the ticked alone.

The owner, 1 Dec 2026: "I want to have the option in the settings to update all sessions except
certain ones", for when "I have no usage remaining for one provider, but other providers are
still running with usage in sessions, I want to keep them the same, but change the others."
Every line and row on the page opens ticked (tests/test_key_apply_to_all_opens_on_its_sessions.py
unticks a seat's row), and Space on a model's line unticks its every seat where all are ticked,
else ticks them all, the line `■` only while every seat under it is.  Enter asks the card for
the ticked, `⏎ apply to N` on the key line, nothing with none ticked; Esc goes back to `c`.
Black-box: the program `AK_BIN` names, in a person's terminal over seats as ak leaves them, as
tests/test_key_apply_to_all_lists_its_sessions.py drives the page; this test fails against
`/bin/false`.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_apply_to_all_lists_its_sessions import PAGE_KEYS, Sessions
from test_key_defaults_apply_to_all import KEYS, key_line, lines


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplyToAllKeepsTheUntickedSessions(Sessions):
    def moved(self, name, effort):
        """`name`'s record moved to `effort`, as its own `c` moves it."""
        path = self.home.path / f".agentkit/state/session-{name}.json"
        record = json.loads(path.read_text())
        record["efforts"]["fable"]["effort"] = effort
        path.write_text(json.dumps(record))

    def test_a_model_unticked_keeps_its_sessions(self):
        self.page("Down", "Down", "Down", "Space")
        self.term.wait(lambda screen: key_line(screen) == PAGE_KEYS.replace("3", "2")
                       and "› 6 Astra    □ 1 session" in lines(screen)
                       and "    □ acme-docs" in lines(screen))
        self.applied(("acme-api", "acme-web"),
                     "Give new seats' models and efforts to 2 sessions?", "No session restarts.")

    def test_the_card_and_apply_read_each_seat_as_it_stands_then(self):
        # while the page is open acme-web's pane ends, and acme-api moves to max on its own `c`
        self.page()
        self.assertEqual(self.home.tmux("kill-pane", "-t", self.seats["acme-web"].pane).code, 0)
        self.moved("acme-api", "max")
        self.applied(("acme-api", "acme-docs", "acme-web"),
                     "Give new seats' models and efforts to 3 sessions?",
                     "acme-docs, acme-web restart on Fable 5.1 at xhigh.")
        self.assertEqual(self.seats["acme-api"].wait_lines(1), ["/effort xhigh"])
        self.assertEqual({call["env"]["AGENTKIT_SESSION"]
                          for call in self.fakes["claude"].calls("interactive")},
                         {"acme-docs", "acme-web"})

    def test_a_card_reading_otherwise_once_answered_is_asked_again(self):
        # acme-api's pane ends and it moves to max while the card is up: `× Apply` asks again
        self.page("Enter")
        self.assertEqual(lines(self.term.wait("› ✓ Keep"))[4],
                         "  acme-docs restarts on Fable 5.1 at xhigh.")
        self.assertEqual(self.home.tmux("kill-pane", "-t", self.seats["acme-api"].pane).code, 0)
        self.moved("acme-api", "max")
        self.term.keys("Down", "Enter")
        self.term.wait("acme-api, acme-docs restart on")
        self.assertEqual(self.fakes["claude"].calls("interactive"), [])
        self.applied(("acme-api", "acme-docs", "acme-web"),
                     "Give new seats' models and efforts to 3 sessions?",
                     "acme-api, acme-docs restart on Fable 5.1 at xhigh.", keys=())
        self.assertEqual({call["env"]["AGENTKIT_SESSION"]
                          for call in self.fakes["claude"].calls("interactive")},
                         {"acme-api", "acme-docs"})

    def test_none_ticked_enter_asks_nothing_and_esc_changes_nothing(self):
        self.page("Space", "Down", "Down", "Down", "Space")
        self.term.wait(lambda screen: key_line(screen) == "  ↑↓←→ move   ␣ mark   esc back")
        self.term.keys("Enter", "Up")       # the highlight moves: Enter opened no card
        self.assertEqual(lines(self.term.wait("›   □ acme-web"))[2:7], [
            "  Fable 5.1  □ 2 sessions", "    □ acme-api", "›   □ acme-web",
            "  6 Astra    □ 1 session", "    □ acme-docs"])
        self.term.keys("Escape")
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        self.assertEqual(self.records(), self.before)
        self.assertEqual([seat.lines() for seat in self.seats.values()], [[]] * 3)
        self.assertEqual(self.config.read_text(), self.given)


if __name__ == "__main__":
    unittest.main()
