"""`+ add a subscription` turns into what can be added in its own line of `Subscriptions`, nothing
over it moving: Enter or a click on it, or `+` from any row, opens it, an arrow goes to the choice
it points at, Enter or a click adds one, a sign-in that fails comes back to it open on its choice,
Esc or another row closes it.  They are drawn as the words of a lit row are, and Enter says `⏎ add`
on every one.
A click beside them adds nothing, and one on an item of the key line does what its key does.  On a
terminal too short for the page the title and the choice lit stay.  The owner (8 Dec 2026): "I also
dont really like that the page is able to go multiple layers deep".

Black-box: `AK_BIN`'s menu in a terminal (tests/fixtures/akterm.py) over two Claude subscriptions
and a ChatGPT one, its harnesses faked (tests/fixtures/fakeadapter.py), the pointer typed as the
SGR sequence a terminal sends for it.  This test fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import look, settled
from fixtures.akterm import SERVER, Terminal
from test_key_subscriptions_page import PAGE, lines, title

KEYS = "  ↑↓←→ move   ⏎ add   esc back"
SELECTED = "48;2;8;48;93"     # the highlight at rest: on black's selection, #08305d
OFF, CLOSED = "  + add a subscription", "› + add a subscription"
CHOICES = ["Claude", "ChatGPT", "Muse", "Grok", "Gemini", "another provider"]
CLAUDE = "› Add  [Claude]  ChatGPT   Muse   Grok   Gemini   another provider"
CHATGPT = "› Add   Claude  [ChatGPT]  Muse   Grok   Gemini   another provider"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AddedInItsLine(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        akconfig.write(self.home, {"fable": "claude", "astra": "codex"}, providers={
            "anthropic": {"mode": "subscription", "accounts": ["default", "two"]}})
        self.open({"NO_COLOR": "1"})

    def open(self, env):
        self.term = Terminal(self.home, size=(100, 40), env=env)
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

    def test_enter_a_click_or_a_plus_opens_it_and_a_click_adds_one(self):
        above = self.shows(OFF)
        for keys, last in (("+", CLAUDE), ("Escape", CLOSED), ("Enter", CLAUDE),
                           ("Right Right Left", CHATGPT), ("+", CLAUDE), ("Up", OFF)):
            self.term.keys(*keys.split())
            self.assertEqual(self.shows(last), above)
        for text, last in (("+ add   esc back", CLAUDE), ("Claude II", OFF), (OFF[2:], CLAUDE)):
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

    def test_a_name_wider_than_a_line_is_cut_and_a_swipe_goes_line_by_line(self):
        akconfig.write(self.home, {"fable": "claude", "astra": "codex"}, providers={
            "openai": {"mode": "subscription", "name": "Acme Cloud Services International"}})
        self.term.resize(40, 20)
        self.term.wait("Acme Cloud…")
        self.term.keys("+", "Down")
        self.term.wait("[Acme Cloud Services Internatio…]\n        Muse   Grok   Gemini\n")
        self.term.keys("Down", "Down")
        self.term.wait("[another provider]")
        self.term.type("\x1b[<64;10;9M" * 5)      # past the first choice, to the first login
        self.term.wait("› Claude ")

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

    def test_a_choice_is_drawn_as_the_words_of_a_lit_row(self):
        def drawn(row, key, *words):        # at rest, once the key line has that key
            shown = settled(self.term, lambda text: row in text and key in text)
            return [look(shown, word, on=row) for word in words]
        self.open({"COLORTERM": "truecolor"})
        [rest] = drawn("› Claude I ", "+ add", "remove")
        self.term.keys("Right")
        [lit] = drawn("› Claude I ", "⏎ remove", "remove")
        self.assertIn(SELECTED, lit)
        self.term.offers()
        self.assertEqual(drawn("› Add ", "⏎ add", *CHOICES), [lit] + [rest] * 5)

    def test_a_sign_in_that_fails_comes_back_to_it_open_on_its_choice(self):
        self.fakes["codex"].answer("login", "<refused>", 1)
        self.term.add("ChatGPT")
        self.term.wait(lambda screen: "<refused>" in screen and "esc back" in screen)
        self.term.keys("Enter")
        self.term.wait("  Codex login did not finish; ChatGPT II is not added")
        self.shows(CHATGPT)

    def test_narrower_it_wraps_between_two_choices(self):
        self.term.resize(40, 14)     # the second line takes the frame's spare line
        before = lines(self.term.wait(lambda s: OFF in lines(s) and lines(s)[0][-3:-2] == ":"))
        self.term.offers()
        self.assertEqual(lines(self.term.screen()).index(CLAUDE[:-28]), before.index(OFF))
        for width, first, second in ((60, CLAUDE[:-19], "        another provider"),
                                     (40, CLAUDE[:-28], "        Gemini   another provider")):
            self.term.resize(width, 40)
            shown = lines(self.term.wait(lambda screen: second in lines(screen)))
            self.assertEqual(shown[shown.index(second) - 1], first)
        self.term.resize(40, 7)     # a page of two lines: both are on it
        self.term.wait(f"─\n{first}\n{second}\n")


if __name__ == "__main__":
    unittest.main()
