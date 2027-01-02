"""A seat's models page is titled by its seat and holds a matrix of its roles alone, each marked
one's effort beside its mark, and marking a role there rewrites the seat's record at once; `c`
holds new seats' matrix and its own rows under it.

The config screen is where a person changes which models a seat orchestrates, builds and
reviews with, so a person must read the same rows, marks and keys there, and a mark must land
in the seat's record, the one place its runs read their models from, not in the config's
defaults.  The seat's record names `opus`, a model this config no longer has: the screen
passes it over, and so does the record a mark writes.  The terminal has no colour (NO_COLOR),
so the cell the keys act on is drawn bracketed.  Black-box: the program `AK_BIN` names runs in
a tmux terminal through tests/fixtures/akterm.py, its harnesses are fakes logged in with no
meter to read, and this test fails against `/bin/false`.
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
from fixtures.akterm import Terminal, models_page
from test_key_models_own_tables import TEAMS, home_of

HEADS = "                       orchestrates              builds                    reviews"
ROWS = ["Claude Code",
        "› Fable 5.1           [●]xhigh                   □                         □",
        "Codex",
        "  6 Astra              ○                         ■ high                    ■ high",
        "",
        "  Subscriptions  2 logins",
        "  Notifications  not connected",
        "  Machines       1 machine",
        "  Settings       300 lines a task, 3 reviews",
        "  Your runs",
        ""]
KEYS = "  ↑↓←→ move   ␣ main   w ▒ continue with   esc back"   # a seat's, on a mark
ORCH_KEYS = "  ↑↓←→ move   esc back"   # on the orchestrator in use
MAIN_KEYS = "  ↑↓←→ move   ⏎ open   n new   c config   esc leave"
LIT_KEYS = "  ↑↓←→ move  ⏎ models  n new   c config   esc leave"   # back from a seat's, `models` still lit


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def key_line(screen):
    return next((line for line in reversed(lines(screen)) if line), "")


def block(screen):
    """The screen's lines from the column heads on, the usage grid over them left out."""
    shown = lines(screen)
    return shown[shown.index(HEADS):] if HEADS in shown else []


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ConfigScreen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {"fable": "claude", "astra": {"harness": "codex", "effort": "high"}},
                       orchestrator="fable")
        fakeadapter.install(home, claude="pass", codex="pass")
        home.metered("anthropic", "openai")
        cls.seat = Seat(home, "atoll-ask", model="fable", screen="claude-question-pane.txt",
                        record={"workers": ["opus", "astra"]})
        cls.record_path = home.path / ".agentkit/state/session-atoll-ask.json"

    def setUp(self):
        # each case starts from the record as the seat was opened with it
        self.home.write(".agentkit/state/session-atoll-ask.json", self.seat.record)
        self.term = models_page(self, self.home, "atoll-ask", env={"NO_COLOR": "1"},
                                menu=lambda screen: key_line(screen) == MAIN_KEYS)
        # the subscriptions are read before the matrix is drawn
        self.opened = self.term.wait(lambda screen: HEADS in lines(screen)
                                     and key_line(screen) == ORCH_KEYS)

    def leave(self, keys=LIT_KEYS):
        """Esc back to the main screen, its key line `keys`, and Esc again leaves the menu."""
        self.term.keys("Escape")
        main = self.term.wait(lambda screen: key_line(screen) == keys)
        self.assertTrue(main.startswith("agentkit "), main)
        self.assertNotIn("config", lines(main)[0])
        self.term.keys("Escape")
        self.assertEqual(self.term.exit_code(), 0)

    def record(self):
        return json.loads(self.record_path.read_text())

    def test_a_seats_page_holds_its_matrix_alone_and_c_its_rows_under_new_seats(self):
        shown = lines(self.opened)
        self.assertTrue(shown[0].startswith("agentkit · atoll-ask · models "), shown[0])
        self.assertGreater(shown.index(HEADS), 3, "the usage grid comes over the heads")
        self.assertEqual(block(self.opened)[1:7], [*ROWS[:5], ORCH_KEYS])
        self.term.keys("Escape")
        self.term.wait("c config")
        self.term.keys("c")
        shown = block(self.term.wait("  Version "))
        self.assertEqual(shown[6:len(ROWS) + 1], ROWS[5:])
        self.assertTrue(shown[len(ROWS) + 1].startswith("  Version "), shown)
        self.leave(MAIN_KEYS)

    def test_the_key_line_names_what_space_and_enter_do_under_the_highlight(self):
        self.term.keys("Right")
        on_effort = self.term.wait("› Fable 5.1            ● xhigh                   □                         □")
        self.assertEqual(key_line(on_effort),
                         KEYS.replace("␣ main   w ▒ continue with", "⏎ efforts"))
        self.leave()

    def test_marking_a_model_for_builds_rewrites_the_seats_record_and_bar_at_once(self):
        defaults = akconfig.read(self.home)["defaults"]
        self.term.keys("Right", "Right")
        self.term.wait("› Fable 5.1            ● xhigh                  [□]                        □")
        self.term.keys("Space")
        self.term.wait("› Fable 5.1            ● xhigh                  [■]xhigh                   □")
        deadline = time.monotonic() + 30
        while self.record().get("workers") != ["astra", "fable"] and time.monotonic() < deadline:
            time.sleep(0.05)
        saved = self.record()
        self.assertEqual((saved["orchestrator"], saved["workers"], saved["reviewers"]),
                         ("fable", ["astra", "fable"], ["astra"]))
        self.assertEqual(akconfig.read(self.home)["defaults"], defaults)
        self.leave()
        self.assertEqual(self.record()["workers"], ["astra", "fable"])


def lit(shown):
    """What the row lit on the page `shown` is called, or None."""
    return next((line[2:].split("  ")[0] for line in shown if line.startswith("› ")), None)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class UsageOverEveryPage(unittest.TestCase):
    """The meters stand at one place over `c` and each page opened there, both on one line here."""
    @classmethod
    def setUpClass(cls):
        cls.home = home_of(TEAMS)
        cls.addClassCleanup(cls.home.close)
        cls.home.metered("anthropic", "openai")

    def setUp(self):
        self.term = Terminal(self.home, env={"NO_COLOR": "1"})

    def wait(self, shown):
        read = lambda screen: lines(re.sub(r"\d\d:\d\d", "hh:mm", screen.rstrip()))  # minutes pass
        return read(self.term.wait(lambda screen: shown(read(screen))))

    def open(self, name):
        """The page of that name, nothing of `c` nor a wait on it."""
        self.term.open(name)
        return self.wait(lambda shown: name.lower() in shown[0] and shown[-1].endswith("esc back")
                         and "a apply" not in shown[-1] and " reading " not in shown[-3])

    def test_every_page_opens_under_them_and_the_light_goes_up_to_one_and_back(self):
        for name in "Settings", "Notifications", "Your runs", "Machines":
            with self.subTest(page=name):
                page = self.open(name)
                self.assertRegex(page[2], "^  Claude +━.* left  ChatGPT +━.* left$")
                self.term.keys("Up")
                over = self.wait(lambda shown: shown[3] and "  ↑↓←→ move   ⏎ open" in shown[-1]
                                 and not lit(shown))
                self.assertEqual((over[2], len(over)), (page[2], len(page)))
                self.term.keys("Down")
                self.wait(lambda shown: shown[1:] == page[1:])
                self.term.keys("Up", "Escape")
                self.wait(lambda shown: "a apply" in shown[-1] and lit(shown) == name)
                self.term.keys("Escape")

    def test_a_press_on_one_over_any_page_opens_its_row_and_esc_goes_back_to_it_on_c(self):
        for name, press, label in (("Machines", "\x1b[A\x1b[C\r", "ChatGPT"),    # ↑ → and Enter
                                   ("Your runs", "\x1b[<0;5;3M\x1b[<0;5;3m", "Claude")):
            self.open(name)
            self.term.type(press)
            self.wait(lambda shown: "subscriptions" in shown[0] and lit(shown) == label)
            self.term.keys("Escape")
            self.wait(lambda shown: "a apply" in shown[-1] and shown[3].startswith(f"  {label}  "))
            self.term.keys("Escape")

    def test_a_screen_too_short_for_them_gives_the_light_back_to_the_page(self):
        page = self.open("Machines")
        self.term.keys("Up")
        self.wait(lambda shown: shown[3] and not lit(shown))
        self.term.resize(100, 18)
        self.wait(lambda shown: lit(shown) == lit(page) and "left" not in " ".join(shown))
        self.term.resize(100, 40)
        self.wait(lambda shown: shown[1:] == page[1:])

    def test_a_name_is_typed_under_them(self):
        usage = self.open("Machines")[2]
        self.term.keys("Down", "Enter", *"acme")
        at = "display-message", "-p", "-t", self.term.pane, "#{cursor_y}"
        self.wait(lambda shown: shown[2] == usage and "  + add a machine\n    acme" in "\n".join(
            shown) and shown.index("    acme") == int(self.term._ask(*at)))
        for size, meters in ((40, 21), True), ((80, 16), False):    # cut through join, or scrolled for it
            self.term.resize(*size)
            self.wait(lambda shown: shown[0].startswith("agentkit") and "    acme" in shown
                      and shown.index("    acme") == int(self.term._ask(*at))
                      and (not meters or "Claude" in shown[2] and "ChatGPT" in shown[3]))


if __name__ == "__main__":
    unittest.main()
