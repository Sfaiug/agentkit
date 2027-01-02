"""`a apply to current sessions` on new seats' `c` lists the sessions it changes under the models,
grouped by the model each runs now.
Two entries reading alike are two models, and a damaged record has its own group.
Black-box: the program `AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py) over
seats as ak leaves them (tests/fixtures/akseat.py), their harnesses the fakes of
tests/fixtures/fakeadapter.py; this test fails against `/bin/false`.
"""

import json
import re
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
QUESTION = ["  2 of 3 sessions  → Fable 5.1 xhigh",
            "  acme-docs restarts on Fable 5.1 at xhigh."]
PAGE = ["› ■ All (3)  Current orchestrator",
        "  ■ Fable 5.1 (2)  Only Fable 5.1",
        "    effort: xhigh · builds: Opus 5.5 xhigh · reviews: Opus 5.5 xhigh",
        "    ■ acme-api",
        "    effort: max · builds: Opus 5.5 low · reviews: Fable 5.1 max",
        "    ■ acme-web",
        "  ■ 6 Astra low (1)  Only 6 Astra",
        "    builds: 6 Astra low · reviews: 6 Astra low",
        "    ■ acme-docs"]
BUILDS = "Right", "Right", "Enter", "Escape"      # opens the efforts there: the role `a` starts on
PAGE_KEYS = "  ↑↓←→ move   ␣ mark   ⏎ apply to 2   esc back"
WIDE = "acme-checkout-flow-for-the-mobile-app-v2"     # 40 characters


class Sessions(unittest.TestCase):
    """`c` over seats in a person's terminal, and `a`'s page over them."""
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        self.config = akconfig.write(self.home, MODELS, workers=["fable"], reviewers=["astra"])
        self.given = self.config.read_text()

    def up(self, seats=SEATS, size=(100, 30), own=True):
        """`c` over `seats`, from the ak screen in a terminal of `size`; all they hold was marked on
        their own pages, or, if not `own`, given by new seats' settings."""
        given = {"given": []} if own else {}
        self.seats = {name: Seat(self.home, name, **{**seat, "record": {**seat["record"], **given}})
                      for name, seat in seats.items()}
        self.before = self.records()
        self.to_choose = ("Down", "Down") if size[0] == 40 else ("Down",)
        self.term = Terminal(self.home, size=size, env={"NO_COLOR": "1"})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("c config")
        self.term.keys("c")
        self.term.wait("a apply to current sessions")

    def asked(self, *before):
        """`a`'s page with its list, which starts folded, opened and the highlight on All."""
        self.term.keys(*before, "a", *self.to_choose, "Space", "Down")
        return lines(self.term.wait("› ■ All"))

    def leave(self, shown):     # Esc out of Apply as `shown` stands: a list left open folds first
        self.term.keys(*["Escape"] * (1 + ("↓ Choose sessions" in shown)))

    def page(self, *keys):
        self.up()
        shown = self.asked()
        self.assertRegex(shown[0], r"^agentkit · config +\d\d:\d\d$")
        at = shown.index("  ↓ Choose sessions  All 3 selected")
        self.assertRegex(shown[at - 3], r"^  6 Astra ")
        self.assertEqual("\n".join(shown[at - 1:]).rstrip(), "\n".join([
            "  Apply to current sessions    ■ orchestrates   □ builds   □ reviews",
            "  ↓ Choose sessions  All 3 selected", *PAGE, *QUESTION, "", PAGE_KEYS]))
        self.term.keys(*keys)

    def applied(self, *ticked, effort="xhigh"):
        self.term.keys("Enter")
        self.leave(self.term.wait("updated"))
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        for name, record in self.records().items():
            with self.subTest(seat=name):
                if name in ticked:
                    self.assertEqual((record["orchestrator"], record["efforts"]["fable"]["effort"],
                                      record["workers"], record["reviewers"]),
                                     ("fable", effort, self.before[name]["workers"],
                                      self.before[name]["reviewers"]))
                else:
                    self.assertEqual(record, self.before[name])
        self.assertEqual(self.config.read_text(), self.given)

    def click(self, label, text, nth=0):
        """Click the `nth` `text` on the line holding `label`."""
        shown = lines(self.term.screen())
        at = next(n for n, line in enumerate(shown) if label in line)
        rows = (at,) if text in shown[at] else range(at, min(at + 4, len(shown)))
        row, col = [(r, m.start()) for r in rows for m in re.finditer(re.escape(text), shown[r])][nth]
        self.term.type("".join(f"\x1b[<0;{col + 1};{row + 1}{end}" for end in "Mm"))

    def records(self):
        return {name: {key: record.get(key) for key in ROLES} for name, record in (
            (name, json.loads((self.home.path / f".agentkit/state/session-{name}.json")
                              .read_text())) for name in self.seats)}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplyToAllListsItsSessions(Sessions):
    def test_it_starts_folded_and_opens_with_every_model_in_view(self):
        self.up(size=(100, 26))         # too short for the models and the whole list
        models = [line.replace("›", " ").replace("[■]", " ■ ")
                  for line in lines(self.term.screen())[4:10]]
        self.term.keys(*BUILDS, "a")
        self.assertEqual(lines(self.term.wait("⏎ apply to 3").replace("−", "□"))[4:14], [
            *models, "", "  Apply to current sessions    □ orchestrates › ■ builds   □ reviews",
            "  ▸ Choose sessions  All 3 selected", "  3 sessions  + Fable 5.1 xhigh"])
        self.click("Choose sessions", "Choose")
        self.assertEqual(lines(self.term.wait("› ↓ Choose sessions").replace("−", "□"))[4:10], models)

    def test_many_sessions_restarting_leave_every_model_in_view(self):
        self.up({f"acme-component-{n}-tools": SEATS["acme-docs"] for n in range(12)}, size=(80, 18))
        models = [re.sub("[›[\\]]", " ", line) for line in lines(self.term.screen())[2:8]]
        self.term.keys("a")
        self.assertEqual(lines(self.term.wait("⏎ apply to 12").replace("−", "□"))[2:16], [
            *models, "", "  Apply to current sessions  › ■ orchestrates   □ builds   □ reviews",
            "  ▸ Choose sessions  All 12 selected", "  12 sessions  6 Astra low → Fable 5.1 xhigh",
            "  acme-component-0-tools, acme-component-1-tools and 10 more restart on Fable",
            "  5.1 at xhigh.", "", "  ↑↓←→ move   ␣ mark   ⏎ apply to 12   esc back"])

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
        shown = self.asked("Down", *BUILDS[2:])
        self.assertIn("  ■ Fable 5.1 xhigh (1)  Only Fable 5.1", shown)
        at = shown.index("    reviews: Opus 5.5 xhigh")
        self.assertEqual(shown[at + 1:at + 4], [f"    ■ {WIDE[:34]}", f"      {WIDE[34:]}", "  1 session  + Fable 5.1 xhigh"])

    def test_of_two_sessions_tmux_loses_only_the_resumable_one_stays(self):
        self.up({"acme-api": SEATS["acme-api"], "acme-web": {"model": "fable", "record": {
            **CALM, "conversation": None, "id_source": None, "resumable": False}}})
        self.assertIn("  ■ Fable 5.1 xhigh (2)  Only Fable 5.1", self.asked(*BUILDS))
        for name in self.seats:
            self.assertEqual(self.home.tmux("kill-session", "-t", f"={name}").code, 0)
        self.term.keys("Down", "Down")
        self.assertEqual(key_line(self.term.wait("  › ■ acme-api")), PAGE_KEYS.replace("2", "1"))
        self.assertNotIn("acme-web", self.term.screen())

    def test_enter_waits_for_the_whole_question_to_fit(self):
        self.up({f"acme-component-{n}-deployment-tools": SEATS["acme-docs"] for n in range(7)},
                size=(40, 9))
        before = self.records()
        self.term.keys("a")
        self.term.wait("Enlarge the terminal")
        self.term.keys("Enter", *self.to_choose, "Space", *["Down"] * 3)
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
        self.term.keys("Down", "Space")
        self.assertIn("    ■ acme-web", lines(self.term.wait("□ acme-api")))
        self.term.keys("Right", "Space")
        self.assertIn("    ■ acme-api", lines(self.term.wait("□ acme-web")))


if __name__ == "__main__":
    unittest.main()
