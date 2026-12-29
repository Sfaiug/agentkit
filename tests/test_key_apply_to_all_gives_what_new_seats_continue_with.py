"""Enter on `a apply to current sessions` gives each ticked seat what new seats continue with.

The owner, 1 Dec 2026, of the model selectors "in every role": "be an option to say, hey I want
the following main models, but if out of usage, then continue with the following model/s".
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
        extra = "".join(f"{role} = {json.dumps(names)}\n" for role, names in later.items())
        akconfig.write(self.home, MODELS, workers=["fable"], reviewers=["astra"],
                       extra=extra and f"[defaults.continue_with]\n{extra}")
        self.up(SEATS)
        self.before = self.records()
        self.term.keys("a", *(("Right", "Space", "Down", "Space", "Down") if later else ()))
        self.term.wait("⏎ apply to " if later else "Up to date except builds and reviews")

    def held(self):
        """What each seat continues with as its record holds it, None for nothing."""
        return {name: json.loads((self.home.path / f".agentkit/state/session-{name}.json")
                                 .read_text()).get("continue_with") for name in SEATS}

    def applied(self, held):
        self.term.keys("Enter")
        deadline = time.monotonic() + 30
        while self.held() != held:
            self.assertLess(time.monotonic(), deadline, f"the seats hold {self.held()}")
            time.sleep(0.2)
        self.term.wait("updated")
        self.term.keys("Escape", "Escape")
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        self.assertEqual(self.held(), held)

    def test_apply_gives_every_ticked_seat_the_table_in_place_of_its_own(self):
        self.opened(LATER)
        self.applied({"acme-api": LATER, "acme-web": {**OWN, **LATER}})

    def test_a_seat_unticked_keeps_its_own(self):
        self.opened(LATER)
        self.term.keys("Down", "Down", "Right", "Space")        # acme-web, beside acme-api
        self.term.wait(lambda screen: "■ acme-api› □ acme-web" in screen
                       and "⏎ apply to 1" in key_line(screen))
        self.applied({"acme-api": LATER, "acme-web": OWN})
        self.assertEqual(self.records()["acme-web"], self.before["acme-web"])

    def test_none_in_defaults_leaves_none_in_any_seat(self):
        self.opened({})
        self.term.keys("Enter", "Escape")
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        self.assertEqual(self.held(), {"acme-api": None, "acme-web": OWN})

    def test_esc_on_the_page_leaves_each_seat_its_own(self):
        self.opened(LATER)
        self.term.keys("Escape", "Escape")
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        self.assertEqual(self.held(), {"acme-api": None, "acme-web": OWN})
        self.assertEqual(self.records(), self.before)


if __name__ == "__main__":
    unittest.main()
