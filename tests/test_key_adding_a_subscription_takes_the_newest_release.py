"""`+ add a subscription` offers and takes only the newest release of each line a harness lists:
adding a provider takes the newest release of its first line (not an older release listed before
it), and the list opened for a harness that runs any provider shows only each line's newest
release.

Black-box: `AK_BIN`'s menu in a terminal (tests/fixtures/akterm.py), its harnesses faked
(tests/fixtures/fakeadapter.py), judged by what the terminal shows and config.toml; this test
fails against `/bin/false`.  The terminal has no colour (NO_COLOR).
"""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal
from test_key_subscriptions_page import ADD, MAIN_KEYS, PAGE, lines, title

ADD_KEYS = "  ↑↓←→ move   ⏎ add   esc back"
THROUGH_KEYS = "  ↑↓←→ move   ⏎ open   esc back"


def add_rows(screen):
    """The selectable rows of `+ add a subscription`, between its rule and the blank line."""
    shown = lines(screen)
    return [line[2:] for line in shown[2:shown.index("", 2)] if line[:2] in ("  ", "› ")]


def through_rows(screen):
    """The choices a provider-host harness's list draws, each one's columns."""
    return [re.split(r"\s{2,}", line[4:]) for line in lines(screen)[2:]
            if re.match(r"[ ›]   \S", line)]


def open_add(case, home):
    """Open `c` -> `Subscriptions` -> `+ add a subscription` in `home`: `(term, screen)`."""
    term = Terminal(home, size=(100, 40), env={"NO_COLOR": "1"})
    case.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane,
                    "sleep 86400", server=SERVER)
    term.wait(lambda screen: MAIN_KEYS in lines(screen))
    term.keys("c")
    term.wait("› Fable 5.1")
    term.keys("Down", "Down")                         # past `Models` onto `Subscriptions`
    term.wait("› Subscriptions")
    term.keys("Enter")
    term.wait(lambda screen: title(screen) == PAGE and "› Claude" in screen
              and "+ add a subscription" in screen)
    term.keys("Down")                                 # past `Claude` onto `+ add a subscription`
    term.wait("› + add a subscription")
    term.keys("Enter")
    screen = term.wait(lambda screen: title(screen) == ADD and ADD_KEYS in lines(screen)
                       and "another provider" in screen)
    return term, screen


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AddingASubscriptionTakesTheNewestRelease(unittest.TestCase):
    def test_adding_a_subscription_writes_the_newest_release_id_into_config(self):
        home = Home()
        self.addCleanup(home.close)
        fakes = fakeadapter.install(home, claude="pass", codex="pass")
        fakes["codex"].answer(
            "models",
            "codex-nova-2\tNova 2\thigh\n"
            "codex-nova-3\tNova 3\thigh\n",
        )
        akconfig.write(home, {"fable": "claude"})
        term, screen = open_add(self, home)
        rows = add_rows(screen)
        term.keys(*["Down"] * rows.index("ChatGPT"))
        term.wait("› ChatGPT")
        term.keys("Enter")
        term.wait(lambda screen: title(screen) == PAGE and "ChatGPT" in screen)
        models = akconfig.read(home)["models"]
        self.assertEqual(models["astra"]["model"], "codex-nova-3")

    def test_a_provider_host_s_add_list_shows_only_the_newest_release(self):
        home = Home()
        self.addCleanup(home.close)
        fakes = fakeadapter.install(home, claude="pass", opencode="pass")
        fakes["opencode"].answer("providers", "acme\tAcme\tpayg\nzeta\tZeta Cloud\t\n")
        fakes["opencode"].answer(
            "models",
            "acme/nova-2\tNova 2\thigh\n"
            "acme/nova-3\tNova 3\thigh\n",
        )
        akconfig.write(home, {"fable": "claude"})
        term, screen = open_add(self, home)
        rows = add_rows(screen)
        term.keys(*["Down"] * rows.index("another provider"))
        term.wait("› another provider")
        term.keys("Enter")
        screen = term.wait(lambda screen: title(screen) == f"{ADD} · OpenCode"
                           and THROUGH_KEYS in lines(screen)
                           and "Zeta Cloud" in screen and "Nova 3" in screen)
        self.assertEqual(through_rows(screen), [["Nova 3", "Acme"],
                                                ["Zeta Cloud", "zeta", "log in"]])


if __name__ == "__main__":
    unittest.main()
