"""`a apply to all sessions` on new seats' `c` opens on a page of the sessions it changes, under
the model each runs now, where Enter asks its card over them.

The owner, 1 Dec 2026: "I want to have the option in the settings to update all sessions except
certain ones"; of two designs they picked every session listed, grouped by the model it runs now,
each ticked (tests/test_key_apply_to_all_keeps_the_unticked_sessions.py unticks them).  `a`
opens `config · apply to all sessions` on a line per model with its count of sessions and a row
per seat under it (tests/test_key_apply_to_all_opens_on_its_sessions.py); Enter there asks the
card's question, its restart sentence, `✓ Keep` lit and `× Apply`, over them.
`× Apply` gives every seat new seats' models and efforts and `c` is back; Esc and `✓ Keep` leave
the card for the page, whose Esc goes back to `c`, every seat as it was.  A seat's name too wide
for its line wraps within it beside its mark, and a screen too short shows the rows that fit
whole.
Two entries reading alike are two models, and `-` stands only for a record naming none.
Black-box: the program `AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py) over
seats as ak leaves them (tests/fixtures/akseat.py), their harnesses the fakes of
tests/fixtures/fakeadapter.py; this test fails against `/bin/false`.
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
from test_key_defaults_apply_to_all import CALM, KEYS, MODELS, ROLES, key_line, lines

# listed by name, so acme-docs, on Astra, comes between the two on Fable
SEATS = {"acme-api": {"model": "fable", "record": CALM},
         "acme-docs": {"model": "astra", "screen": "codex-prompt-pane.txt",
                       "record": {"workers": ["astra"], "reviewers": ["astra"],
                                  "efforts": {"astra": {"effort": "low"}}}},
         "acme-web": {"model": "fable", "record": {
             "workers": ["opus"], "reviewers": ["fable"],
             "efforts": {"fable": {"effort": "max"}, "opus": {"effort": "low"}}}}}
PAGE = ["",
        "  Give new seats' models and efforts to 3 sessions?",
        "  acme-docs restarts on Fable 5.1 at xhigh.",
        "› ✓ Keep",
        "  × Apply",
        "",
        "  Fable 5.1  ■ 2 sessions",
        "    ■ acme-api",
        "    ■ acme-web",
        "  6 Astra    ■ 1 session",
        "    ■ acme-docs"]
PAGE_KEYS = "  ↑↓←→ move   ␣ mark   ⏎ apply to 3   esc back"
TICKED = PAGE[-5:]      # Fable 5.1 over acme-api and acme-web, then 6 Astra over acme-docs
WIDE = "acme-checkout-flow-for-the-mobile-app-v2"     # 40 characters


class Sessions(unittest.TestCase):
    """`c` over seats in a person's terminal, and `a`'s page over them."""
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        self.config = akconfig.write(self.home, MODELS, workers=["fable"], reviewers=["astra"])
        self.given = self.config.read_text()

    def up(self, seats=SEATS, size=(100, 30)):
        """`c` over `seats`, from the ak screen in a terminal of `size`."""
        self.seats = {name: Seat(self.home, name, **seat) for name, seat in seats.items()}
        self.term = Terminal(self.home, size=size, env={"NO_COLOR": "1"})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("c config")
        self.term.keys("c")
        self.term.wait("a apply to all sessions")

    def asked(self):
        """`a`, then Enter on its page: the page as its card asks."""
        self.term.keys("a", "Enter")
        return lines(self.term.wait("› ✓ Keep"))

    def page(self, *keys):
        """`a` over SEATS, then `keys` on the page: its rows as it opens, every one ticked, the
        first lit, no card over them."""
        self.up()
        self.before = self.records()
        self.term.keys("a")
        shown = lines(self.term.wait(lambda screen: key_line(screen) == PAGE_KEYS))
        self.assertEqual(shown[2:7], ["› " + TICKED[0][2:], *TICKED[1:]])
        self.assertNotIn("› ✓ Keep", shown)
        self.term.keys(*keys)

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

    def records(self):
        return {name: {key: record.get(key) for key in ROLES} for name, record in (
            (name, json.loads((self.home.path / f".agentkit/state/session-{name}.json")
                              .read_text())) for name in self.seats)}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplyToAllListsItsSessions(Sessions):
    def test_the_card_asks_over_each_models_sessions_and_apply_gives_them_the_defaults(self):
        self.up()
        shown = self.asked()
        self.assertRegex(shown[0], r"^agentkit · config · apply to all sessions +\d\d:\d\d$")
        self.assertEqual(shown[2:2 + len(PAGE)], PAGE)
        self.term.keys("Down", "Enter")
        deadline = time.monotonic() + 30
        while any((record["orchestrator"], record["efforts"].get("fable", {}).get("effort"))
                  != ("fable", "xhigh") for record in self.records().values()):
            self.assertLess(time.monotonic(), deadline, "a seat never moved to fable at xhigh")
            time.sleep(0.2)
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        for name, record in self.records().items():
            with self.subTest(seat=name):
                self.assertEqual((record["workers"], record["reviewers"],
                                  record["efforts"]["astra"]["review_effort"]),
                                 (["fable"], ["astra"], "medium"))
        self.assertEqual(self.seats["acme-web"].wait_lines(1), ["/effort xhigh"])
        self.assertEqual(self.seats["acme-api"].lines(), [])
        while not self.fakes["claude"].calls("interactive"):
            self.assertLess(time.monotonic(), deadline, "acme-docs never launched again")
            time.sleep(0.1)
        [launched] = self.fakes["claude"].calls("interactive")
        self.assertEqual((launched["env"]["AGENTKIT_SESSION"], *launched["argv"][:2]),
                         ("acme-docs", "claude-fable-5-1", "xhigh"))
        self.assertEqual(self.config.read_text(), self.given)

    def test_esc_and_keep_go_back_to_c_with_every_seat_as_it_was(self):
        self.up()
        before = self.records()
        for key in ("Escape", "Enter"):
            with self.subTest(key=key):
                self.asked()
                self.term.keys(key)
                self.term.wait(lambda screen: key_line(screen) == PAGE_KEYS)
                self.term.keys("Escape")
                self.term.wait(lambda screen: key_line(screen) == KEYS
                               and "  × Apply" not in lines(screen))
                self.assertEqual(self.records(), before)
                self.assertEqual([seat.lines() for seat in self.seats.values()], [[]] * 3)
                self.assertEqual(self.config.read_text(), self.given)

    def test_a_seat_named_wider_than_its_line_keeps_to_its_own_row(self):
        self.up({WIDE: {"model": "fable", "record": CALM}}, size=(40, 30))
        shown = self.asked()
        at = shown.index("  Fable 5.1  ■ 1 session")
        self.assertEqual(shown[at + 1:at + 4], [f"    ■ {WIDE[:34]}", f"      {WIDE[34:]}", ""])
        # the card from the screen's first row on, over the rows that fit whole, or none
        for height, under in ((15, ["", "  Fable 5.1  ■ 1 session", ""]), (12, ["", ""])):
            self.term.resize(40, height)
            shown = lines(self.term.wait(
                lambda screen: lines(screen)[7:8 + len(under)] == ["  × Apply", *under]))
            self.assertTrue(shown[0].startswith("agentkit · "), shown)

    def test_entries_reading_alike_are_two_models_and_a_dash_no_entry(self):
        akconfig.write(self.home, {**MODELS, **{
            name: {"harness": "claude", "model": model} for name, model in (
                ("early", "claude-nova-7-1-20251101"), ("late", "claude-nova-7-1-20251201"),
                ("-", "claude-nova-8-0"), ("", "claude-nova-9-0"))}},
            workers=["fable"], reviewers=["astra"])
        self.up({name: {"model": model, "record": {**CALM, "created": 123}} for name, model in (
            ("acme-a", "early"), ("acme-b", "-"), ("acme-c", "late"), ("acme-d", ""),
            ("acme-e", ["unreadable"]))})
        shown = self.asked()
        self.assertEqual([line.split() for line in shown[shown.index("  × Apply") + 2:][:10]],
                         [line.split() for line in (
                             "Nova 7.1 ■ 1 session", "■ acme-a", "Nova 8.0 ■ 1 session",
                             "■ acme-b", "Nova 7.1 ■ 1 session", "■ acme-c",
                             "Nova 9.0 ■ 1 session", "■ acme-d", "- ■ 1 session", "■ acme-e")])


if __name__ == "__main__":
    unittest.main()
