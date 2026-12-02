"""On `a apply to all sessions`' page the owner unticks the sessions to keep, and `× Apply` gives
new seats' models and efforts to the ticked alone.

The owner, 1 Dec 2026: "I want to have the option in the settings to update all sessions except
certain ones", for when "I have no usage remaining for one provider, but other providers are
still running with usage in sessions, I want to keep them the same, but change the others."
Every line and row on the page opens ticked; `✓ Keep` or Esc on its card leaves the page, where
Space on a seat's row ticks or unticks it, and on a model's line unticks its every seat where
all are ticked, else ticks them all, the line `■` only while every seat under it is.  Enter asks
the card again for the ticked, `⏎ apply to N` on the key line, nothing with none ticked; Esc
goes back to `c`.
Black-box: the program `AK_BIN` names, in a person's terminal over seats as ak leaves them, as
tests/test_key_apply_to_all_lists_its_sessions.py drives the page; this test fails against
`/bin/false`.
"""

import json
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_apply_to_all_lists_its_sessions import PAGE, PAGE_KEYS, Sessions
from test_key_defaults_apply_to_all import KEYS, key_line, lines

TICKED = PAGE[-5:]      # Fable 5.1 over acme-api and acme-web, then 6 Astra over acme-docs


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplyToAllKeepsTheUntickedSessions(Sessions):
    def page(self, *keys):
        """`a`, Esc on its card, then `keys` on the page: its rows, every one ticked first."""
        self.up()
        self.before = self.records()
        self.asked()
        self.term.keys("Escape")
        self.assertEqual(lines(self.term.wait(lambda screen: key_line(screen) == PAGE_KEYS))[2:7],
                         ["› " + TICKED[0][2:], *TICKED[1:]])
        self.term.keys(*keys)

    def moved(self, name, effort):
        """`name`'s record moved to `effort`, as its own `c` moves it."""
        path = self.home.path / f".agentkit/state/session-{name}.json"
        record = json.loads(path.read_text())
        record["efforts"]["fable"]["effort"] = effort
        path.write_text(json.dumps(record))

    def applied(self, ticked, question, means, keys=("Enter",)):
        """`keys` (Enter on the page) up, the card asks `question` and says `means`; `× Apply`,
        once `c` is back, gave the `ticked` seats new seats' models and efforts, the others as
        they were."""
        self.term.keys(*keys)
        card = lines(self.term.wait("› ✓ Keep"))
        self.assertEqual(card[3:5], [f"  {question}", f"  {means}"])
        self.term.keys("Down", "Enter")
        deadline = time.monotonic() + 30
        while any((self.records()[name]["orchestrator"],
                   self.records()[name]["efforts"].get("fable", {}).get("effort"))
                  != ("fable", "xhigh") for name in ticked):
            self.assertLess(time.monotonic(), deadline, "a ticked seat never moved to fable")
            time.sleep(0.2)
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        for name, record in self.records().items():
            with self.subTest(seat=name):
                if name in ticked:
                    self.assertEqual((record["workers"], record["reviewers"],
                                      record["efforts"]["astra"]["review_effort"]),
                                     (["fable"], ["astra"], "medium"))
                else:
                    self.assertEqual(record, self.before[name])
        self.assertEqual(self.config.read_text(), self.given)

    def test_a_model_unticked_keeps_its_sessions(self):
        self.page("Down", "Down", "Down", "Space")
        self.term.wait(lambda screen: key_line(screen) == PAGE_KEYS.replace("3", "2")
                       and "› 6 Astra    □ 1 session" in lines(screen)
                       and "    □ acme-docs" in lines(screen))
        self.applied(("acme-api", "acme-web"),
                     "Give new seats' models and efforts to 2 sessions?", "No session restarts.")

    def test_a_seat_unticked_keeps_it_and_its_models_line_reads_so(self):
        self.page("Down", "Space")
        self.term.wait(lambda screen: lines(screen)[2:5] == [
            "  Fable 5.1  □ 2 sessions", "›   □ acme-api", "    ■ acme-web"])
        self.applied(("acme-web", "acme-docs"),
                     "Give new seats' models and efforts to 2 sessions?",
                     "acme-docs restarts on Fable 5.1 at xhigh.")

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
