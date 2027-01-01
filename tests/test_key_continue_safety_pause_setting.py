"""Settings' last sentence says what a session does after a safety pause: it waits for the owner
until they choose that it goes on by itself, each choice written at once.

The owner, 21 Dec 2026: "I actually wanted to be off for now".  Black-box: `AK_BIN`'s `c` in a
tmux terminal (tests/fixtures/akterm.py), judged by what it shows and config.toml.
"""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal

SAID = "  After a safety pause a session"
KEY = "continue_safety_pause"


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def shows(*said):
    """A screen with each line of `said`."""
    return lambda screen: set(said) <= set(lines(screen))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ContinueSafetyPauseSetting(unittest.TestCase):
    def settings(self, size, settings=None):
        """`config · settings` in a terminal of `size` over a config.toml of top-level `settings`,
        its last sentence's cell lit and nothing written by opening it."""
        self.home = Home()
        self.addCleanup(self.home.close)
        self.path = akconfig.write(self.home, {"alpha": "claude"}, settings=settings)
        written = self.path.read_bytes()
        fakeadapter.install(self.home, claude="pass")
        term = Terminal(self.home, size=size, env={"NO_COLOR": "1"})
        term.open("Settings")
        screen = term.wait("[300]")
        for _ in range(8):          # a key at a time: a narrow page wraps its sentences
            if re.search(r"\[(waits for me|goes on by itself)\]", screen):
                self.assertEqual(self.path.read_bytes(), written)
                return term
            term.keys("Down")
            screen = term.wait(lambda now, was=lines(screen)[1:]: lines(now)[1:] != was)
        self.fail(f"↓ never reached the last sentence:\n{screen}")

    def test_a_session_waits_until_the_owner_chooses_and_each_choice_is_written_at_once(self):
        term = self.settings((100, 40))
        term.wait(shows(f"{SAID} [waits for me]", "  ○ goes on by itself", "  ● waits for me"))
        term.keys("Space", "Enter")     # the choice in force is written too
        term.wait(lambda _: akconfig.read(self.home).get(KEY) is False)
        term.keys("Up", "Space")
        term.wait(shows(f"{SAID}  goes on by itself", "› ● goes on by itself", "  ○ waits for me"))
        self.assertRegex(self.path.read_text(), rf"(?m)^{KEY} = true$")
        term.keys("Down", "Enter")
        term.wait(shows(f"{SAID}  waits for me", "  ○ goes on by itself", "› ● waits for me"))
        self.assertIs(akconfig.read(self.home)[KEY], False)

    def test_a_screen_too_short_for_the_page_shows_the_choice_the_keys_are_on_and_takes_it(self):
        term = self.settings((40, 11))
        term.keys("Space")
        term.wait(shows("› ● waits for me"))
        term.keys("Up", "Space")
        term.wait(shows("› ● goes on by itself"))
        self.assertIs(akconfig.read(self.home)[KEY], True)

    def test_any_other_value_reads_as_waiting_which_is_what_ak_does_and_opening_writes_nothing(self):
        for value in ("true", "yes", 1, [True]):
            with self.subTest(value=value):
                term = self.settings((100, 40), {KEY: value})
                term.wait(shows(f"{SAID} [waits for me]", "  ○ goes on by itself", "  ● waits for me"))
                term.keys("Space", "Space")
                term.wait(lambda _: akconfig.read(self.home)[KEY] is False)
                term.keys("Up", "Space")
                term.wait(shows("› ● goes on by itself"))
                self.assertIs(akconfig.read(self.home)[KEY], True)


if __name__ == "__main__":
    unittest.main()
