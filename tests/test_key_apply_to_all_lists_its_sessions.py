"""`a apply to current sessions` on new seats' `c` lists the sessions it changes under the models,
grouped by the model each runs now.
Two entries reading alike are two models, and a damaged record has its own group.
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
QUESTION = ["  Apply these models and efforts to 3 sessions?",
            "  acme-docs restarts on Fable 5.1 at xhigh."]
PAGE = ["› ■ All (3)",
        "  ■ Fable 5.1 (2)  Only Fable 5.1",
        "    effort: xhigh · builds: Opus 5.5 xhigh · reviews: Opus 5.5 xhigh",
        "    ■ acme-api",
        "    effort: max · builds: Opus 5.5 low · reviews: Fable 5.1 max",
        "    ■ acme-web",
        "  ■ 6 Astra low (1)  Only 6 Astra",
        "    builds: 6 Astra low · reviews: 6 Astra low",
        "    ■ acme-docs"]
PAGE_KEYS = "  ↑↓←→ move   ␣ mark   ⏎ apply to 3   esc back"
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
        self.term.wait("a apply to current sessions")

    def asked(self):
        self.term.keys("a")
        return lines(self.term.wait("⏎ apply to "))

    def page(self, *keys):
        self.up()
        self.before = self.records()
        shown = self.asked()
        self.assertRegex(shown[0], r"^agentkit · config +\d\d:\d\d$")
        at = shown.index("  ↓ Choose sessions  All 3 selected")
        self.assertRegex(shown[at - 2], r"^  6 Astra ")
        self.assertEqual("\n".join(shown[at + 1:]).rstrip(),
                         "\n".join([*PAGE, "", *QUESTION, "", PAGE_KEYS]))
        self.term.keys(*keys)

    def applied(self, *ticked, effort="xhigh"):
        self.term.keys("Enter")
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        for name, record in self.records().items():
            with self.subTest(seat=name):
                if name in ticked:
                    self.assertEqual((record["orchestrator"], record["efforts"]["fable"]["effort"]),
                                     ("fable", effort))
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
    def test_enter_gives_each_models_sessions_the_defaults(self):
        self.page()
        self.applied(*SEATS)
        self.assertEqual(self.seats["acme-web"].wait_lines(1), ["/effort xhigh"])
        self.assertEqual(self.seats["acme-api"].lines(), [])
        deadline = time.monotonic() + 30
        while not self.fakes["claude"].calls("interactive"):
            self.assertLess(time.monotonic(), deadline, "acme-docs never launched again")
            time.sleep(0.1)
        [launched] = self.fakes["claude"].calls("interactive")
        self.assertEqual((launched["env"]["AGENTKIT_SESSION"], *launched["argv"][:2]),
                         ("acme-docs", "claude-fable-5-1", "xhigh"))

    def test_a_seat_named_wider_than_its_line_keeps_to_its_own_row(self):
        self.up({WIDE: {"model": "fable", "record": CALM}}, size=(40, 30))
        shown = self.asked()
        self.assertIn("  ■ Fable 5.1 xhigh (1)  Only Fable 5.1", shown)
        at = shown.index("    reviews: Opus 5.5 xhigh")
        self.assertEqual(shown[at + 1:at + 4], [f"    ■ {WIDE[:34]}", f"      {WIDE[34:]}", ""])

    def test_of_two_sessions_tmux_loses_only_the_resumable_one_stays(self):
        self.up({"acme-api": SEATS["acme-api"], "acme-web": {"model": "fable", "record": {
            **CALM, "conversation": None, "id_source": None, "resumable": False}}})
        self.assertIn("  ■ Fable 5.1 xhigh (2)  Only Fable 5.1", self.asked())
        for name in self.seats:
            self.assertEqual(self.home.tmux("kill-session", "-t", f"={name}").code, 0)
        self.term.keys("Down", "Down", "Down")
        self.assertEqual(key_line(self.term.wait("  › ■ acme-api")), PAGE_KEYS.replace("3", "1"))
        self.assertNotIn("acme-web", self.term.screen())

    def test_enter_waits_for_the_whole_question_to_fit(self):
        self.up({f"acme-component-{n}-deployment-tools": SEATS["acme-docs"] for n in range(7)},
                size=(40, 12))
        before = self.records()
        self.term.keys("a")
        self.term.wait("Enlarge the terminal")
        self.term.keys("Enter", "Down", "Down", "Down", "Down")
        self.term.wait("› ■ acme-component-0")
        self.assertEqual(self.records(), before)
        self.term.resize(100, 30)
        self.term.wait("⏎ apply to 7")
        self.applied(*self.seats)

    def test_entries_reading_alike_and_a_damaged_record_have_distinct_controls(self):
        akconfig.write(self.home, {**MODELS, **{
            name: {"harness": "claude", "model": model} for name, model in (
                ("early", "claude-nova-7-1-20251101"), ("late", "claude-nova-7-1-20251201"),
                ("-", "claude-nova-8-0"), ("", "claude-nova-9-0"))}},
            workers=["fable"], reviewers=["astra"])
        self.up({name: {"model": model, "record": {**CALM, "created": 123}} for name, model in (
            ("acme-a", "early"), ("acme-b", "-"), ("acme-c", "late"), ("acme-d", ""),
            ("acme-e", ["unreadable"]))})
        shown = self.asked()
        self.assertEqual([line.split("Only ")[1] if "Only " in line else line.strip()
                          for line in shown if "Only " in line or "■ acme-" in line],
                         ["Nova 7.1 [early]", "■ acme-a", "Nova 8.0", "■ acme-b",
                          "Nova 7.1 [late]", "■ acme-c", "Nova 9.0", "■ acme-d",
                          "Unreadable record", "■ acme-e"])

    def test_removed_workers_fall_back_and_a_damaged_record_stays_out_of_the_model(self):
        model = {**MODELS["fable"], "model": "unreadable", "label": "Unreadable"}
        akconfig.write(self.home, {**MODELS, "unreadable": model})
        self.up({"acme-api": {"model": "unreadable", "record": {
                     "workers": ["retired"], "reviewers": ["retired"]}},
                 "acme-web": {"model": "unreadable", "record": {"workers": "fable"}}})
        shown = self.asked()
        self.assertIn("  ■ Unreadable xhigh (1)  Only Unreadable", shown)
        self.assertIn("    builds: Fable 5.1 xhigh · reviews: Fable 5.1 xhigh", shown)
        self.assertIn("  ■ Unreadable record (1)  Only Unreadable record", shown)
        self.term.keys("Down", "Down", "Left", "Space")
        self.assertIn("    ■ acme-web", lines(self.term.wait("□ acme-api")))
        self.term.keys("Right", "Space")
        self.assertIn("    ■ acme-api", lines(self.term.wait("□ acme-web")))


if __name__ == "__main__":
    unittest.main()
