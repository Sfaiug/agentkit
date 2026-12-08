"""`a` on a fresh window's `c` gives new seats' models and efforts to every open seat, once asked.

The owner (24 Oct 2026) wants the defaults `c` sets for new seats applied to every live session
on request, and (20 Oct 2026) "when the user updates the effort or the model in an active
session, the session should update with that from now on".  Enter on `a`'s page asks on a card
how many open seats it changes and which restart, each one not running [defaults]'s
orchestrator at its entry's effort that its running harness cannot move to in place: Esc, and
its page's, leaves every record as it was; `Apply` gives each seat [defaults]'s executors and
reviewers and the entries' efforts for those models in its record, restarts each one the card
named on [defaults]'s orchestrator at that effort and types that move into each other one it
moves, config.toml as it was.
A seat gone from tmux takes them too, and each seat's bar names them at once (the owner, 29 Oct 2026:
"it should reflect what runs from now on, and not what is still running").
Black-box: the program `AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py) over
four seats as ak leaves them (tests/fixtures/akseat.py), its harnesses the fakes of
tests/fixtures/fakeadapter.py, judged by what the terminal shows, the seats' records, the launches
their harnesses are asked for and config.toml; this test fails against `/bin/false`.
"""

import json
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_key_orch_list_rows import bar

KEYS = ("  ↑↓←→ move   ␣ main   w ▒ continue with   r your runs   a apply to all sessions"
        "   esc back")
MODELS = {"fable": {"harness": "claude", "effort": "xhigh"}, "opus": "claude",
          "astra": {"harness": "codex", "effort": "high", "review_effort": "medium"}}
# on [defaults]'s orchestrator at its effort, so it restarts nowhere, gone from tmux or not
CALM = {"workers": ["opus"], "reviewers": ["opus"], "efforts": {"fable": {"effort": "xhigh"}}}
# made in the order the card names them, the main screen's, a tie going by name
SEATS = {"acme-other": {"model": "astra", "screen": "codex-prompt-pane.txt",
                        "record": {"workers": ["astra"], "reviewers": ["astra"],
                                   "efforts": {"astra": {"effort": "low"}}}},
         "acme-same": {"model": "fable", "screen": "claude-prompt-pane.txt",
                       "record": {"workers": ["opus"], "reviewers": ["fable"],
                                  "efforts": {"fable": {"effort": "max"},
                                              "opus": {"effort": "low"}}}},
         "acme-calm": {"model": "fable", "record": CALM},
         "acme-gone": {"model": "fable", "alive": False, "record": CALM}}
MOVING = ("acme-other", "acme-same")
RESTARTING = ("acme-other",)     # acme-same's Claude Code takes Fable at xhigh in place
ROLES = ("orchestrator", "workers", "reviewers", "efforts")


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def key_line(screen):
    return next((line for line in reversed(lines(screen)) if line), "")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class DefaultsApplyToAll(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        self.config = akconfig.write(self.home, MODELS, workers=["fable"], reviewers=["astra"])
        self.given = self.config.read_text()
        self.seats = {name: Seat(self.home, name, **seat) for name, seat in SEATS.items()}
        self.term = Terminal(self.home, size=(100, 30), env={"NO_COLOR": "1"})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("c config")
        self.term.keys("c")
        self.term.wait(lambda screen: key_line(screen) == KEYS)

    def records(self):
        """Each seat's models and efforts as its record holds them; the menu stamps the rest."""
        return {name: {key: record.get(key) for key in ROLES} for name, record in (
            (name, json.loads((self.home.path / f".agentkit/state/session-{name}.json")
                              .read_text())) for name in SEATS)}

    def asked(self):
        self.term.keys("a", "Enter")
        return self.term.wait(lambda screen: {
            "  Give new seats' models and efforts to 4 sessions?",
            "  acme-other restarts on Fable 5.1 at xhigh.", "› ✓ Keep", "  × Apply"}
            <= set(lines(screen)))

    def test_esc_on_the_card_leaves_every_seat_as_it_was(self):
        before = self.records()
        self.asked()
        self.assertEqual(self.records(), before)
        self.term.keys("Escape")
        self.term.wait(lambda screen: "⏎ apply to 4" in key_line(screen))     # its page's Esc
        self.term.keys("Escape")
        self.term.wait(lambda screen: key_line(screen) == KEYS
                       and "  × Apply" not in lines(screen))
        self.assertEqual(self.records(), before)
        self.assertEqual(self.config.read_text(), self.given)

    def applied(self):
        """`Apply` picked, once every seat runs Fable at xhigh and the screen is back."""
        self.asked()
        self.term.keys("Down", "Enter")
        deadline = time.monotonic() + 30
        while any((record["orchestrator"], record["efforts"].get("fable", {}).get("effort"))
                  != ("fable", "xhigh") for record in self.records().values()):
            self.assertLess(time.monotonic(), deadline, "a seat never restarted on fable")
            time.sleep(0.2)
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        return self.records()

    def test_apply_gives_every_seat_gone_too_the_defaults_on_its_bar_at_once(self):
        self.assertIn("build and review: Opus 5.5 xhigh",            # drawn before `a`
                      bar(self.home, self.seats["acme-calm"]))
        for name, record in self.applied().items():
            with self.subTest(seat=name):
                self.assertEqual((record["orchestrator"], record["workers"], record["reviewers"]),
                                 ("fable", ["fable"], ["astra"]))
                self.assertEqual(record["efforts"]["astra"]["review_effort"], "medium")
        self.assertEqual(self.config.read_text(), self.given)
        deadline = time.monotonic() + 30    # no look runs on `c`: only `a` redraws the bar
        while "review: 6 Astra medium" not in bar(self.home, self.seats["acme-calm"]):
            self.assertLess(time.monotonic(), deadline, "the bar kept the models it had")
        for name in MOVING:     # its move dresses its bar anew, which names them too
            with self.subTest(seat=name):
                while "review: 6 Astra medium" not in self.home.tmux(
                        "show-options", "-qv", "-t", f"={name}:", "@ak_why").out:
                    self.assertLess(time.monotonic(), deadline, "the restart left a bare bar")
                    time.sleep(0.2)

    def test_apply_restarts_a_seat_at_new_seats_effort(self):
        launched = self.fakes["claude"].calls("interactive")
        for name, record in self.applied().items():
            with self.subTest(seat=name):
                self.assertEqual((record["efforts"]["fable"]["effort"],
                                  record["efforts"]["astra"]["review_effort"]), ("xhigh", "medium"))
        deadline = time.monotonic() + 30
        while len(self.fakes["claude"].calls("interactive")) < len(launched) + len(RESTARTING):
            self.assertLess(time.monotonic(), deadline, "a seat's harness never launched again")
            time.sleep(0.1)
        self.assertEqual(self.seats["acme-same"].wait_lines(1), ["/effort xhigh"])
        again = self.fakes["claude"].calls("interactive")[len(launched):]
        self.assertEqual({(call["env"]["AGENTKIT_SESSION"], *call["argv"][:2]) for call in again},
                         {(name, "claude-fable-5-1", "xhigh") for name in RESTARTING})

    def test_a_seat_s_own_c_has_no_a_though_its_record_is_gone(self):
        Seat(self.home, "acme-bare", model="fable")
        (self.home.path / ".agentkit/state/session-acme-bare.json").unlink()
        term = Terminal(self.home, "attach", "--overlay", size=(100, 30),
                        env={"NO_COLOR": "1", "AGENTKIT_SESSION": "acme-bare"})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("c config")
        term.keys("c")
        term.wait(lambda screen: "  For  new seats" in lines(screen) and key_line(screen)
                  == "  ↑↓←→ move   ␣ main   w ▒ continue with   r your runs   esc back")

if __name__ == "__main__":
    unittest.main()
