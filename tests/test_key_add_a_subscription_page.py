"""`+ add a subscription` reads as `Subscriptions`, the page it opens from: each company's name over
what it adds, drawn as Subscriptions draws one, each row named and drawn as Subscriptions draws a
row -- the config's companies first, then the shipped ones it has not, then OpenCode, which signs
in to any provider.  A heading is no stop for the keys, lights under no pointer and takes no
click, and Enter says `⏎ add` on every row.  On a terminal too short for them all the title stays
and the rows round the highlight are drawn, their headings over them.  A click on an item of the
key line does what its key does.  The owner (10 Nov 2026), of this page: "dependign on
the provider, it either says add or open. Fix this. And this screen does not look astheitcally
pleasing."

`+` on `Subscriptions` turns the line itself into those choices, nothing over it moving: an arrow
goes to the one it points at, Enter or a click adds one, a sign-in that fails comes back to it
open on its choice, Esc or another row closes it.

Black-box: `AK_BIN`'s menu in a terminal of 24-bit colour (tests/fixtures/akterm.py) over two
Claude subscriptions and a ChatGPT one, its harnesses faked (tests/fixtures/fakeadapter.py), the
pointer typed as the SGR sequence a terminal sends for it.  This test fails against `/bin/false`.
"""

import json
import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal
from test_key_subscriptions_page import ADD, PAGE, lines, title

KEYS = "  ↑↓←→ move   ⏎ add   esc back"
SELECTED = "48;2;8;48;93"     # the highlight at rest: on black's selection, #08305d
TEXT = "38;2;226;232;239"     # text at rest: on black's foreground, #e2e8ef

OFF, CLOSED = "  + add a subscription", "› + add a subscription"
CHOICES = ["Claude", "ChatGPT", "Muse", "Grok", "Gemini", "another provider"]
CLAUDE = "› Add  [Claude]  ChatGPT   Muse   Grok   Gemini   another provider"
CHATGPT = "› Add   Claude  [ChatGPT]  Muse   Grok   Gemini   another provider"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AddASubscriptionPage(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        akconfig.write(self.home, {"fable": "claude", "astra": "codex"}, providers={
            "anthropic": {"mode": "subscription", "accounts": ["default", "two"]}})
        self.term = Terminal(self.home, size=(100, 40), env={"COLORTERM": "truecolor"})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("› Fable 5.1")
        self.term.keys("Down", "Down", "Down", "Down")   # past Codex, 6 Astra and `Models`
        self.term.wait("› Subscriptions")
        self.term.keys("Enter")
        self.term.wait(lambda screen: title(screen) == PAGE and "› Claude I " in screen)
        self.term.keys("Down", "Down", "Down")
        self.term.wait("› + add a subscription")
        # let the menu's opening usage probe finish so no background adapter call lands mid-test
        usage = self.home.path / ".agentkit/state/usage.json"
        self.term.wait(lambda _: usage.exists()
                       and bool(json.loads(usage.read_text()).get("fetched_at")))
        # read once its highlight is at rest on the selection: it comes on from toward the accent
        # (tests/test_highlight_glows.py), as the page opened from it draws its own at rest
        self.term.wait(lambda _: SELECTED in self.drawn("+ add a subscription"))
        self.theirs = {text: self.drawn(text)
                       for text in ("Claude II", "+ add a subscription")}
        self.term.keys("Enter")
        shown = lines(self.term.wait(lambda screen: title(screen) == ADD
                                     and "› Claude III" in screen and "another provider" in screen
                                     and KEYS in lines(screen)))
        self.term.wait(lambda _: TEXT in self.drawn(KEYS))      # past the page's opening fade
        self.page = shown[2:shown.index("", 2)]     # between the rule and the key line

    def drawn(self, text):
        """How the line up drawing `text`, flush left or two cells in, is drawn to the layout's
        edge, `text` itself `…` and its blanks one: captured alone, tmux writes it from no
        colour."""
        at = next(number for number, line in enumerate(lines(self.term.screen()))
                  if text in (line, line[2:2 + len(text)]))
        line = self.home.tmux("capture-pane", "-p", "-e", "-N", "-S", str(at), "-E", str(at),
                              "-t", self.term.pane, server=SERVER).out
        return re.sub(" +", " ", line.replace(text, "…"))

    def test_each_company_s_name_is_over_what_it_adds_drawn_as_on_subscriptions(self):
        listed = list(zip(self.page[::2], (row[2:] for row in self.page[1::2])))
        self.assertEqual([pair for pair in listed if pair[0] in ("Anthropic", "OpenAI", "xAI",
                                                                  "OpenCode")],
                         [("Anthropic", "Claude III"), ("OpenAI", "ChatGPT II"), ("xAI", "Grok"),
                          ("OpenCode", "another provider")])
        self.assertNotIn("xAI / Grok Build", self.page)
        for company in ("Anthropic", "OpenAI", "xAI", "OpenCode"):
            self.assertIn("\x1b[1m" + self.theirs["Claude II"].partition(" ")[0],
                          self.drawn(company))        # as a login's name at rest, bold
        # a row at rest as Subscriptions draws a subscription's name, and lit as it lights the row
        # Enter acts on whole
        for row in ("ChatGPT II", "Grok", "another provider"):
            self.assertEqual(self.drawn(row).partition("…")[0],
                             self.theirs["Claude II"].partition("…")[0])
        self.assertEqual(self.drawn("Claude III"), self.theirs["+ add a subscription"])

    def test_the_keys_stop_on_each_row_saying_add_and_enter_logs_in(self):
        rows = [line[2:] for line in self.page if line[:2] in ("  ", "› ")]
        for row in rows:              # a heading the keys stopped on would light no row
            self.term.wait(lambda screen, row=row: f"› {row}" in lines(screen)
                           and KEYS in lines(screen))
            self.term.keys("Down")
        self.term.keys(*["Up"] * len(rows), "Enter")
        self.term.wait(lambda screen: title(screen) == PAGE and self.fakes["claude"].calls("login"))
        [call] = self.fakes["claude"].calls("login")
        self.assertEqual(call["argv"], [])
        self.assertNotIn(call["env"].get("AGENTKIT_ACCOUNT"), (None, "default", "two"))

    def test_a_heading_lights_under_no_pointer_and_takes_no_click(self):
        at = 3 + self.page.index("xAI")              # its screen row
        self.term.type(f"\x1b[<35;8;{at}M\x1b[<0;8;{at}M\x1b[<0;8;{at}m")    # on it, a click
        self.term.wait(lambda screen: not any(line[:1] == "›" for line in lines(screen)))
        self.term.keys("Down")                       # the highlight back, read after the click
        self.term.wait(lambda screen: title(screen) == ADD
                       and any(line[:1] == "›" for line in lines(screen)))
        self.assertEqual(self.fakes["claude"].calls("login"), [])

    def test_a_click_on_a_key_line_item_does_what_its_key_does(self):
        at = lines(self.term.screen()).index(KEYS) + 1          # the key line's screen row

        def pointer(item, reports):
            self.term.type(reports.format(f"{KEYS.index(item) + 1};{at}"))
        pointer("⏎ add", "\x1b[<35;{0}M")                       # off every row: none lit
        self.term.wait(lambda screen: not any(line[:1] == "›" for line in lines(screen)))
        pointer("⏎ add", "\x1b[<0;{0}M\x1b[<0;{0}m")  # as Enter there: the row the keys left lit
        self.term.wait(lambda screen: title(screen) == ADD and "› Claude III" in screen)
        pointer("esc back", "\x1b[<35;{0}M\x1b[<0;{0}M\x1b[<0;{0}m")
        self.term.wait(lambda screen: title(screen) == PAGE)
        self.assertEqual(self.fakes["claude"].calls("login"), [])

    def test_a_click_on_add_with_a_row_lit_adds_it(self):
        at = f"{KEYS.index('⏎ add') + 1};{lines(self.term.screen()).index(KEYS) + 1}"
        self.term.type(f"\x1b[<0;{at}M\x1b[<0;{at}m")     # no move first: the button down lights nothing
        self.term.wait(lambda screen: title(screen) == PAGE and self.fakes["claude"].calls("login"))

    def test_a_click_beside_the_layout_takes_no_row(self):
        asked = {name: fake.calls() for name, fake in self.fakes.items()}
        self.term.resize(160, 40)
        self.term.wait(lambda screen: lines(screen)[1] == "─" * 120)    # the layout's last column
        at = 3 + self.page.index("  ChatGPT II")
        self.term.type(f"\x1b[<35;150;{at}M\x1b[<0;150;{at}M\x1b[<0;150;{at}m")
        self.term.wait(lambda screen: not any(line[:1] == "›" for line in lines(screen)))
        self.term.keys("Down")
        self.term.wait(lambda screen: title(screen) == ADD
                       and any(line[:1] == "›" for line in lines(screen)))
        self.assertEqual({name: fake.calls() for name, fake in self.fakes.items()}, asked)

    def test_a_short_terminal_keeps_the_title_and_the_lit_row_on_it(self):
        rows = [line[2:] for line in self.page if line[:2] in ("  ", "› ")]
        asked = {name: fake.calls() for name, fake in self.fakes.items()}
        self.term.resize(100, 12)
        for row in rows:
            shown = lines(self.term.wait(lambda screen, row=row: title(screen) == ADD
                                         and f"› {row}" in lines(screen)))
            self.term.keys("Down")
        # a company's name on the last page, clicked on its third column, inked on any line
        at = next(number for number, line in enumerate(shown, 1)
                  if line in self.page[::2] and number > 2)
        self.term.type(f"\x1b[<35;3;{at}M\x1b[<0;3;{at}M\x1b[<0;3;{at}m")
        self.term.wait(lambda screen: not any(line[:1] == "›" for line in lines(screen)))
        self.term.keys("Down")
        self.term.wait(lambda screen: title(screen) == ADD
                       and any(line[:1] == "›" for line in lines(screen)))
        self.assertEqual({name: fake.calls() for name, fake in self.fakes.items()}, asked)

    def test_the_keys_page_through_a_row_taller_than_the_page_before_leaving_it(self):
        rows = [line[2:] for line in self.page if line[:2] in ("  ", "› ")]
        self.term.keys(*["Down"] * (len(rows) - 1))
        self.term.wait(f"› {rows[-1]}")
        self.term.resize(16, 7)          # a page one line high, `another provider` on two
        self.term.wait(lambda screen: "› another" in lines(screen))
        self.term.keys("Down")
        self.term.wait(lambda screen: "  provider" in lines(screen))
        self.term.keys("Up")
        self.term.wait(lambda screen: "› another" in lines(screen))
        self.term.keys("Up")
        self.term.wait(lambda screen: f"› {rows[-2]}" in lines(screen))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AddedInItsLine(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        akconfig.write(self.home, {"fable": "claude", "astra": "codex"}, providers={
            "anthropic": {"mode": "subscription", "accounts": ["default", "two"]}})
        self.term = Terminal(self.home, size=(100, 40), env={"NO_COLOR": "1"})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.open("Subscriptions")

    def shows(self, last):
        """How each line over the page's last row begins, once it and Enter's word are `last`'s."""
        word = {OFF: "+ add", CLOSED: "⏎ open"}.get(last, "⏎ add")
        shown = lines(self.term.wait(lambda screen: last in lines(screen)
                                     and f"   {word}   esc back" in screen))
        return [line[1:24] for line in shown[1:shown.index(last)]]

    def pointer(self, text, over=1, click="\x1b[<0;{0}M\x1b[<0;{0}m"):
        """The pointer to column `over` of the last line of `text`, from where it begins, and a
        click there."""
        shown = lines(self.term.screen())
        row = max(number for number, line in enumerate(shown) if text in line)
        at = f"{shown[row].index(text) + over};{row + 1}"
        self.term.type(f"\x1b[<35;{at}M" + click.format(at))

    def logins(self):
        return [fake.calls("login") for fake in self.fakes.values()]

    def test_keys_and_clicks_open_it_close_it_and_add_one(self):
        above = self.shows(OFF)
        for keys, last in (("+", CLAUDE), ("Escape", CLOSED), ("+", CLAUDE),
                           ("Right Right Left", CHATGPT), ("+", CLAUDE), ("Up", OFF)):
            self.term.keys(*keys.split())
            self.assertEqual(self.shows(last), above)
        for text, last in (("+ add   esc back", CLAUDE), ("Claude II", OFF),
                           ("+ add   esc back", CLAUDE)):
            self.pointer(text)
            self.assertEqual(self.shows(last), above)
        self.assertEqual(self.logins(), [[], []])
        self.pointer("ChatGPT   Muse")
        self.term.wait(lambda screen: "› ChatGPT II " in screen and OFF in screen)
        [call] = self.fakes["codex"].calls("login")
        self.assertNotIn(call["env"].get("AGENTKIT_ACCOUNT"), (None, "default"))

    def test_an_arrow_goes_to_the_choice_it_points_at_on_any_terminal_and_enter_logs_in(self):
        self.assertEqual(self.term.offers(), CHOICES)
        claude, chatgpt, muse, grok, gemini, other = CHOICES
        along = (("Right", CHOICES), ("Left", CHOICES[::-1]))
        wrapped = (("Right", CHOICES[:4]), ("Left", CHOICES[3::-1]), ("Down", (claude, gemini)),
                   ("Right", (gemini, other)), ("Up", (other,)), ("Right", (chatgpt, muse)),
                   ("Down", (grok,)), ("Left", (other, gemini)), ("Up", (gemini,)))
        for size, walk in (((100, 12), along), ((40, 7), wrapped), ((40, 6), wrapped)):
            self.term.resize(*size)     # down to their two lines on a page of one
            for way, choices in walk:
                for choice in choices:
                    self.term.wait(lambda screen: title(screen) == PAGE and KEYS in lines(screen)
                                   and f"[{choice}]" in screen)
                    self.term.keys(way)
        self.assertEqual(self.logins(), [[], []])
        self.term.keys("Enter")
        self.term.wait("› Claude III ")
        [call] = self.fakes["claude"].calls("login")
        self.assertEqual(call["argv"], [])
        self.assertNotIn(call["env"].get("AGENTKIT_ACCOUNT"), (None, "default", "two"))

    def test_a_choice_folded_at_its_words_is_one_row_on_each_of_its_lines(self):
        akconfig.write(self.home, {"fable": "claude", "astra": "codex"}, providers={
            "openai": {"mode": "subscription", "name": "Acme Cloud Services International"}})
        self.term.resize(40, 20)
        self.term.wait("Acme Cloud…")
        self.term.keys("+")
        self.term.wait("› Add  [Claude]  Acme Cloud Services\n        International   Muse   Grok\n")
        for way, lit in (("Right", "[International]"), ("Right", "[Muse]"), ("Up", "[International]"),
                         ("Left", "[Claude]"), ("Down", "[International]"), ("Down", "[Gemini]")):
            self.term.keys(way)
            self.term.wait(lit)
        self.term.type("\x1b[<64;10;9M" * 2)      # one swipe, as far as ↑ twice
        self.term.wait("› Acme Cloud… ")
        self.term.resize(40, 6)     # a page of one line: all of its name before the next choice
        self.term.keys("+")
        for way, lit in (("Right", "[Acme Cloud Services]"), ("Right", "[International]"),
                         ("Down", "[Gemini]"), ("Up", "[International]"),
                         ("Up", "[Acme Cloud Services]"), ("Down", "[International]")):
            self.term.keys(way)
            self.term.wait(lit)

    def test_a_click_beside_its_choices_adds_nothing(self):
        self.term.offers()
        self.term.resize(160, 40)
        self.term.wait(lambda screen: lines(screen)[1] == "─" * 120)    # the layout's last column
        for over, choice in ((1, "ChatGPT"), (98, "Muse"), (150, "Grok")):  # `Add`, past the words
            self.pointer("Add  ", over)                                     # and off the layout
            if over > 120:
                self.term.wait(lambda screen: not any(line[:1] == "›" for line in lines(screen)))
            self.term.keys("Right")
            self.term.wait(f"[{choice}]")
        self.assertEqual(self.logins(), [[], []])

    def test_a_click_on_a_key_line_item_does_what_its_key_does(self):
        self.term.offers()
        self.pointer("⏎ add", click="")                         # off the line: no choice lit
        self.term.wait(CLAUDE.replace("› Add  [Claude] ", "  Add   Claude  "))
        self.pointer("⏎ add")                                   # as Enter there: it is lit again
        self.shows(CLAUDE)
        self.pointer("esc back")
        self.shows(CLOSED)
        self.assertEqual(self.logins(), [[], []])
        self.term.offers()
        at = f"{KEYS.index('⏎ add') + 1};{lines(self.term.screen()).index(KEYS) + 1}"
        self.term.type(f"\x1b[<0;{at}M\x1b[<0;{at}m")     # no move first: the choice stays lit
        self.term.wait(lambda screen: "› Claude III " in screen and self.logins()[0])

    def test_a_sign_in_that_fails_comes_back_to_it_open_on_its_choice(self):
        self.fakes["codex"].answer("login", "<refused>", 1)
        self.term.add("ChatGPT")
        self.term.wait(lambda screen: "<refused>" in screen and "esc back" in screen)
        self.term.keys("Enter")
        self.term.wait("  Codex login did not finish; ChatGPT II is not added")
        self.shows(CHATGPT)

    def test_narrower_it_wraps_between_two_choices(self):
        self.term.resize(40, 14)     # the second line takes the frame's spare line
        before = lines(self.term.wait(lambda s: OFF in lines(s) and lines(s)[1] == "─" * 40))
        self.term.offers()
        self.assertEqual(lines(self.term.screen()).index(CLAUDE[:-28]), before.index(OFF))
        for width, first, second in ((60, CLAUDE[:-19], "        another provider"),
                                     (40, CLAUDE[:-28], "        Gemini   another provider")):
            self.term.resize(width, 40)
            shown = lines(self.term.wait(lambda screen: second in lines(screen)))
            self.assertEqual(shown[shown.index(second) - 1], first)


if __name__ == "__main__":
    unittest.main()
