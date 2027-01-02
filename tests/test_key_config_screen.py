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
        "  Your runs",
        "  Subscriptions  2 logins",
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
        shown = block(self.term.wait("tab next tab"))
        self.assertEqual(shown[6:len(ROWS) + 1], ROWS[5:])
        self.assertTrue(shown[len(ROWS) + 1].startswith("  ↑↓←→ move"), shown)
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
        """The page of that name, nothing of the one before it nor a wait on it."""
        self.term.open(name)
        return self.wait(lambda shown: name.lower() in shown[0] and shown[-1].endswith("esc back")
                         and "a apply" not in shown[-1] and " reading " not in shown[-3]
                         and ("tab next" in shown[-1]) == (name in ("Machines", "Settings"))
                         and ("+ add" in shown[-1] or name != "Subscriptions")
                         and "  Version" not in shown)      # git has answered

    def test_every_page_opens_under_them_and_the_light_goes_up_to_one_and_back(self):
        for name in "Settings", "Notifications", "Your runs", "Subscriptions", "Machines":
            with self.subTest(page=name):
                page = self.open(name)
                self.assertRegex(page[2], "^  Claude +━.* left  ChatGPT +━.* left$")
                self.term.keys("Up", "Up")      # past the tabs
                over = self.wait(lambda shown: shown[3] and re.match(
                    "  ↑↓←→ move   (tab next tab   )?⏎ open   ", shown[-1]) and not lit(shown))
                self.assertEqual((over[2], len(over)), (page[2], len(page)))
                self.term.keys("Down", "Down")
                self.wait(lambda shown: shown[1:] == page[1:])
                self.term.keys("Down", *["Enter"] * (name == "Settings"))       # there onto its table
                self.wait(lambda shown: shown[5:] != page[5:])
                self.term.type("\x1b[<35;5;3M")     # a meter under the pointer
                self.wait(lambda shown: shown[3])
                self.term.keys("Down", "Down")      # as any ↓: the page's first row, with what goes with it
                self.wait(lambda shown: shown[1:] == page[1:] or "[○] Phone push" in shown[6]
                          and "ntfy" in "".join(shown))
                self.term.keys("Up", "Up", "Escape")
                if name not in ("Settings", "Machines"):        # a tab leaves `c`
                    self.wait(lambda shown: name.lower() not in shown[0] and lit(shown) == name)
                    self.term.keys("Escape")

    def test_a_press_on_one_over_any_page_opens_its_row_and_esc_goes_back_to_it_on_c(self):
        for name, press, label in (("Machines", "\x1b[A" * 2 + "\x1b[C\r", "ChatGPT"),
                                   ("Your runs", "\x1b[<0;5;3M\x1b[<0;5;3m", "Claude")):
            self.open(name)
            self.term.type(press)
            self.wait(lambda shown: "subscriptions" in shown[0] and lit(shown) == label
                      and shown[4].startswith("  [Models]  "))
            self.term.keys("Escape")
            self.wait(lambda shown: "a apply" in shown[-1] and shown[3].startswith(f"  {label}  "))
            self.term.keys("Escape")

    def test_a_screen_too_short_for_them_gives_the_light_back_to_the_page(self):
        page = self.open("Machines")
        self.term.keys("Up", "Up")
        self.wait(lambda shown: shown[3] and not lit(shown))
        self.term.resize(100, 18)
        self.wait(lambda shown: lit(shown) == lit(page) and "left" not in " ".join(shown))
        self.term.resize(100, 40)
        self.wait(lambda shown: shown[1:] == page[1:])

    def test_a_name_is_typed_under_them(self):
        usage = self.open("Machines")[2]
        self.term.keys("Up", "Up", "+", "Enter", *"acme")
        at = "display-message", "-p", "-t", self.term.pane, "#{cursor_y}"
        typed = lambda shown: [int(self.term._ask(*at))] == [
            n for n, line in enumerate(shown) if line.endswith("   acme")]
        self.wait(lambda shown: shown[2] == usage and typed(shown))
        for size, meters in ((40, 23), True), ((80, 16), False):    # cut through join, or scrolled for it
            self.term.resize(*size)
            self.wait(lambda shown: shown[0].startswith("agentkit") and typed(shown)
                      and (not meters or "Claude" in shown[2] and "ChatGPT" in shown[3]))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class PagesUnderTheirTab(unittest.TestCase):
    """Subscriptions stands under the meters, and the tab it is a row of, as it does on `c`."""
    setUpClass, setUp = classmethod(ConfigScreen.setUpClass.__func__), UsageOverEveryPage.setUp
    wait, open = UsageOverEveryPage.wait, UsageOverEveryPage.open

    def on(self, *own):
        return ThreeTabs.on(self, *own)

    def test_a_press_on_a_meter_lights_its_row_and_esc_goes_back_to_the_page_s_own(self):
        page = self.open("Subscriptions")
        self.assertEqual((page[4], page[6].split()[-2:], lit(page)),
                         ("  [Models]  Machines   Settings", ["new", "week"], "Claude"))
        for press, label in (("\x1b[A" * 2 + "\x1b[C\r", "ChatGPT"),
                             ("\x1b[<0;5;3M\x1b[<0;5;3m", "Claude")):
            self.term.type(press)
            shown = self.wait(lambda shown: lit(shown) == label and not shown[3])
            self.assertEqual(shown[1:7], page[1:7])
        self.term.keys("Escape")
        self.on("Models", "› Subscriptions")

    def test_esc_returns_to_the_meter_over_apply_with_its_roles_still_ticked(self):
        self.term.open("Models")
        self.term.keys("a", "Right", "Space")
        self.term.wait("Apply to current sessions    ■ orchestrates › ■ builds")
        self.term.type("\x1b[<0;5;3M\x1b[<0;5;3m")
        self.wait(lambda shown: "subscriptions" in shown[0] and lit(shown) == "Claude")
        self.term.keys("Escape")
        self.wait(lambda shown: shown[3].startswith("  Claude  ") and any(
            "Apply to current sessions    ■ orchestrates   ■ builds" in line for line in shown))

    def test_tab_or_a_click_on_any_tab_its_own_too_leaves_it(self):
        for press, tab, first in (("\t", "Machines", "› this one"),
                                  ("\x1b[<0;26;5M\x1b[<0;26;5m", "Settings", "  A builder adds"),
                                  ("\x1b[<0;5;5M\x1b[<0;5;5m", "Models", "› Fable")):
            with self.subTest(tab=tab):
                self.open("Subscriptions")
                self.term.type(press)
                self.on(tab, first)
                self.term.keys("Escape")
                # the same where a meter over Apply's panel opened it
                self.term.wait("esc leave")
                self.term.keys("c", "a")
                self.wait(lambda shown: any("Apply to current" in line for line in shown))
                self.term.type("\x1b[<0;5;3M\x1b[<0;5;3m")
                self.wait(lambda shown: "subscriptions" in shown[0] and lit(shown) == "Claude")
                self.term.type(press)
                self.on(tab, first)
                self.term.keys("Escape")

    def test_from_the_ak_screen_and_a_session_s_models_it_has_the_meters_and_no_tab(self):
        def through(page):
            """A press on Claude's meter over `page`, and back."""
            self.term.wait(page)
            self.term.type("\x1b[<0;5;3M\x1b[<0;5;3m")
            shown = self.wait(lambda shown: "subscriptions" in shown[0] and lit(shown) == "Claude")
            self.assertRegex(shown[2], "^  Claude +━.* left  ChatGPT +━.* left$")
            self.assertEqual(shown[4].split()[-2:], ["new", "week"])
            self.term.keys("Tab", "Escape")
            self.assertNotIn("Machines", self.term.wait(page))

        through("esc leave")
        self.term.press("atoll-ask", "models")
        through("atoll-ask · models")
        self.term.keys("Escape")
        self.term.wait("esc leave")
        self.term.keys("n")
        self.term.wait("tab models")
        self.term.keys("Tab")
        through("agentkit · new session")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ThreeTabs(unittest.TestCase):
    """Models, Machines and Settings under the meters, on the fifth line whichever is open."""
    setUpClass, setUp = classmethod(ConfigScreen.setUpClass.__func__), UsageOverEveryPage.setUp
    wait = UsageOverEveryPage.wait

    def on(self, tab, *own):
        """The screen once `tab` is the open one, each of `own` starting a line of its page."""
        return self.wait(lambda shown: f"[{tab}]" in shown[4] and shown[-1].endswith("esc back")
                         and all(any(line.startswith(one) for line in shown[6:]) for one in own))

    def models(self):
        self.term.open("Models")
        return self.on("Models", "› Fable", "  Your runs", "  Subscriptions  ")

    def test_tab_opens_the_next_under_meters_that_stay_and_esc_leaves_config(self):
        models = self.models()
        self.assertEqual(models[4], "  [Models]  Machines   Settings")
        for tab, *own in (("Machines", "› this one", "  + add a machine"), ("Settings", "  A builder"),
                          ("Models", "› Fable"), ("Machines", "› this one")):
            self.term.keys("Tab")
            page = self.on(tab, *own)
            self.assertEqual((page[1:4], page[5], page[6] > ""), (models[1:4], "", True))
            self.assertIn("   tab next tab   ", page[-1])
        self.term.keys("Escape")
        self.term.wait("esc leave")

    def test_the_arrows_reach_them_and_enter_space_or_a_click_opens_one(self):
        self.term.open("Models")
        for keys, tab in (("Up Up Right Enter", "Machines"), ("Up Right Enter", "Settings"),
                          ("Up Left Left Space", "Models")):
            self.term.keys(*keys.split())
            self.on(tab)
        self.term.keys("Right", "Enter")
        self.term.wait("⏎ close the list")
        self.term.type("\x1b[<35;15;5M")         # pointed at: lit alone, and nothing opens
        self.wait(lambda shown: shown[4] == "  [Models]› Machines   Settings" and not lit(shown))
        self.term.type("\x1b[<0;15;5M\x1b[<0;15;5m")
        self.on("Machines", "› this one")

    def test_tab_leaves_a_page_a_list_and_apply_and_a_still_gives_the_role_changed(self):
        def leaves(*keys, over):
            self.term.keys(*keys)
            self.wait(lambda shown: "tab next tab" not in shown[-1] and any(
                over in line for line in shown))
            self.term.keys("Tab")
            self.on("Machines")
            self.term.keys("Tab", "Tab")
            self.on("Models", "› Fable 5.1           [■]")
        self.term.open("Your runs")
        leaves(over="Your team")
        self.term.keys("Right", "Right", "Space")
        self.wait(lambda shown: any("[□]" in line for line in shown))
        leaves("Left", "Enter", over="│[■]xhigh")
        leaves("a", over="■ builds   □ reviews")

    def test_a_screen_too_short_for_them_names_tab_in_its_keys(self):
        self.term.open("Models")
        self.term.keys("Right", "Right")
        for height, drawn in (18, 0), (19, 1), (18, 0):     # on two lines only where they are not
            self.term.resize(100, height)
            self.wait(lambda shown: len(shown) <= height and "■ xhigh                  [■]xhigh" in (
                text := "\n".join(shown)) and ("Machines   Settings" in text) == drawn and (
                "tab next tab" in " ".join(shown[-2:])) != drawn)
        self.term.keys("Tab")
        self.wait(lambda shown: " · machines " in shown[0] and "   tab next tab   " in shown[-1])


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ASmallWindow(unittest.TestCase):
    """Where the key line takes more lines at one place of the light than at another, and the rows
    do not all fit."""
    setUpClass, setUp = classmethod(ConfigScreen.setUpClass.__func__), UsageOverEveryPage.setUp
    wait, on, models = UsageOverEveryPage.wait, ThreeTabs.on, ThreeTabs.models

    def test_no_row_moves_as_the_light_does(self):
        rows = lambda shown: [line.replace("›", " ")[:10].rstrip() for line in shown[
            :next(n for n, line in enumerate(shown) if line.startswith("  ↑↓←→ move"))]]
        self.models()
        for size, hidden, *steps in (
                ((50, 20), "  ↓ 3 more", ("Up", "Claude Code ›"), ("Up", "›[Models]")),
                ((80, 14), "  ↓ 2 more", ("Down", "› Fable 5.1"), ("Down", "Codex ›"),
                 ("Down", "› 6 Astra"))):
            with self.subTest(size=size):
                self.term.resize(*size)
                page = rows(self.wait(lambda shown: len(shown[1]) == size[0] and hidden in shown))
                for key, row in steps:
                    self.term.keys(key)
                    shown = self.wait(lambda shown: any(row in line for line in shown))
                    self.assertEqual(rows(shown), page)

    def test_an_open_list_is_in_view_to_its_last_edge_and_tab_named_where_a_line_has_room(self):
        self.models()
        self.term.resize(80, 21)
        self.term.keys("Down", "Down")
        self.wait(lambda shown: lit(shown) == "6 Astra" and shown[-2:] == [
            "  ↑↓←→ move   tab next tab   ␣ main   w ▒ continue with",
            "  a apply to current sessions   esc back"])
        self.term.keys("Right", "Enter")
        shown = self.wait(lambda shown: any("┌" in line for line in shown))
        self.assertTrue(any("└" in line for line in shown), shown)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class NotificationsUnderSettings(unittest.TestCase):
    """`Notifications` and ak's version stand under whichever setting's table is there."""
    setUpClass, setUp = classmethod(ConfigScreen.setUpClass.__func__), UsageOverEveryPage.setUp
    wait, on, models = UsageOverEveryPage.wait, ThreeTabs.on, ThreeTabs.models

    def test_they_stand_still_and_the_row_opens_its_page_and_has_the_light_back(self):
        last = lambda shown: {n: line for n, line in enumerate(shown)
                              if line[2:].startswith(("Notifications ", "Version "))}
        self.assertEqual(last(self.models()), {})
        self.term.keys("Tab", "Tab")
        stood = last(self.on("Settings", "  ● tasks of 251 to 300 lines", "  Version "))
        self.assertEqual((len(stood), stood[min(stood)]), (2, "  Notifications  not connected"))
        for key, row in (("Right", "41 to 50 lines"), ("Down", "2 more"), ("Left", "3 reviews"),
                         ("Down", "6 findings"), ("Down", "waits for me")):
            self.term.keys(key)
            self.assertEqual(last(self.on("Settings", f"  ● {row}")), stood)
        self.term.resize(100, 30)       # lower than the longest page, the key line stands still
        for key, row in (("Up", "6 findings"), ("Up", "2 more"), ("Down", "6 findings"),
                         ("Down", "waits for me")):
            self.term.keys(key)
            self.assertEqual(len(self.on("Settings", f"  ● {row}")), 28)
        self.term.keys("Down", "Down")      # onto its row in force, the last
        page = self.wait(lambda shown: lit(shown) == "Notifications" and shown[-1] ==
                         "  ↑↓←→ move   tab next tab   ⏎ open   esc back")
        self.term.keys("Space", "Enter")
        self.wait(lambda shown: " · notifications " in shown[0])
        self.term.keys("Escape")
        self.wait(lambda shown: " · settings " in shown[0] and shown[2:] == page[2:])
        self.term.resize(100, 20)       # a page longer than its screen has no lines kept blank
        self.wait(lambda shown: "  ● waits for me\n› Notifications  not connected\n  Version "
                  in "\n".join(filter(None, shown)))
        self.term.resize(100, 12)       # the version is in view with the row
        self.wait(lambda shown: len(shown) < 12 and len(last(shown)) == 2)
        self.term.resize(100, 8)        # and where there is no room for it the row, whatever key
        self.wait(lambda shown: len(shown) < 8 and " · " in shown[0] and "⏎ open" in shown[-1])
        self.term.keys("Down", "Up")
        self.wait(lambda shown: lit(shown) == "● waits for me")
        self.term.keys("Down")
        self.term.keys("Enter", "Tab")      # from that page to the tab after this one
        self.wait(lambda shown: " · " not in shown[0][9:] and lit(shown) == "Fable 5.1")


if __name__ == "__main__":
    unittest.main()
