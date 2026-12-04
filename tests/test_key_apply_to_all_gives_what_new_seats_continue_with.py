"""`a apply to all sessions`' `× Apply` gives each ticked seat what new seats continue with.

The owner, 1 Dec 2026, of the model selectors "in every role": "be an option to say, hey I want
the following main models, but if out of usage, then continue with the following model/s".
`× Apply` writes [defaults.continue_with] into each ticked seat's record with its executors and
reviewers, the table as [defaults] holds it, none where it holds none, the seat's own going; a
seat unticked on the page, and every seat where Esc leaves the card, keeps its own.
Black-box, as tests/test_key_apply_to_all_keeps_the_unticked_sessions.py drives the page; this
test fails against `/bin/false`.
"""

import json
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from test_key_apply_to_all_lists_its_sessions import Sessions
from test_key_defaults_apply_to_all import CALM, KEYS, MODELS, key_line, lines

LATER = {"orchestrator": ["opus"], "workers": ["opus"]}     # what new seats continue with
OWN = {"reviewers": ["fable"]}                              # acme-web's own
# both on [defaults]'s orchestrator at its effort, so neither restarts
SEATS = {"acme-api": {"model": "fable", "record": CALM},
         "acme-web": {"model": "fable", "record": {**CALM, "continue_with": OWN}}}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplyToAllGivesWhatNewSeatsContinueWith(Sessions):
    def opened(self, later):
        """`a`'s card over SEATS, new seats continuing with `later`."""
        extra = "".join(f"{role} = {json.dumps(names)}\n" for role, names in later.items())
        akconfig.write(self.home, MODELS, workers=["fable"], reviewers=["astra"],
                       extra=extra and f"[defaults.continue_with]\n{extra}")
        self.up(SEATS)
        self.before = self.records()
        self.asked()

    def held(self):
        """What each seat continues with as its record holds it, None for nothing."""
        return {name: json.loads((self.home.path / f".agentkit/state/session-{name}.json")
                                 .read_text()).get("continue_with") for name in SEATS}

    def applied(self, held):
        """`× Apply` picked on the card, once the seats hold `held` and `c` is back."""
        self.term.keys("Down", "Enter")
        deadline = time.monotonic() + 30
        while self.held() != held:
            self.assertLess(time.monotonic(), deadline, f"the seats hold {self.held()}")
            time.sleep(0.2)
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        self.assertEqual(self.held(), held)

    def test_apply_gives_every_ticked_seat_the_table_in_place_of_its_own(self):
        self.opened(LATER)
        self.applied({"acme-api": LATER, "acme-web": LATER})

    def test_a_seat_unticked_keeps_its_own(self):
        self.opened(LATER)
        self.term.keys("Escape")
        self.term.wait(lambda screen: "⏎ apply to 2" in key_line(screen))
        self.term.keys("Down", "Down", "Space")         # acme-web's row
        self.term.wait(lambda screen: "›   □ acme-web" in lines(screen)
                       and "⏎ apply to 1" in key_line(screen))
        self.term.keys("Enter")
        self.term.wait("› ✓ Keep")
        self.applied({"acme-api": LATER, "acme-web": OWN})
        self.assertEqual(self.records()["acme-web"], self.before["acme-web"])

    def test_none_in_defaults_leaves_none_in_any_seat(self):
        self.opened({})
        self.applied({"acme-api": None, "acme-web": None})

    def test_esc_on_the_card_leaves_each_seat_its_own(self):
        self.opened(LATER)
        self.term.keys("Escape")
        self.term.wait(lambda screen: "⏎ apply to 2" in key_line(screen))     # its page's Esc
        self.term.keys("Escape")
        self.term.wait(lambda screen: key_line(screen) == KEYS
                       and "  × Apply" not in lines(screen))
        self.assertEqual(self.held(), {"acme-api": None, "acme-web": OWN})
        self.assertEqual(self.records(), self.before)


if __name__ == "__main__":
    unittest.main()
