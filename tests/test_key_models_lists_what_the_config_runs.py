"""`Models` lists under a harness every model the config runs there, its catalog listing it or not.

A model the config runs that its harness's catalog does not list had no row, so nothing on the
screen took it out though the page promises `■` for each model the config runs.  It is a `■` row
after the listed ones, named as every screen names it, and Space takes it out of config.toml and
back in as it was; so is one taken in on the page, or in and out again, that a login then
leaves out of the listing, and one on a harness whose providers cannot be read, the reason
on a line after it.
Black-box: the program `AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py), its
harnesses the fakes of tests/fixtures/fakeadapter.py, the fake OpenCode listing `acme/nova-7-1`
only until its `login` runs, or its `providers` failing, judged by what the terminal shows and
config.toml; this test fails against `/bin/false`.  The terminal has no colour (NO_COLOR).
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal
from test_key_models_from_own_login import ticks

MAIN_KEYS = "  ↑↓←→ move   ⏎ open   n new   c config   esc leave"
MARK_KEYS = ("  ↑↓←→ move   ␣ main   w ▒ continue with   r your runs   a apply to all sessions"
             "   esc back")
# the claude adapter's `models` lists Fable and not Nova, which the config runs too
FABLE_LISTED = "claude-fable-5-1\tFable 5.1\tlow medium high xhigh max"
# before the fake OpenCode itself: `login` marks bolt logged in, after which `models` no longer
# lists Nova
LOGINS = """d=%s
case "$1" in
  login) : > "$d/in-bolt" ;;
  providers)
    printf 'acme\\tAcme\\tpayg\\n'
    if [ -e "$d/in-bolt" ]; then printf 'bolt\\tBolt\\tpayg\\n'
    else printf 'bolt\\tBolt\\t\\n'; fi; exit 0 ;;
  models)
    printf 'acme/one-1\\tOne 1\\thigh\\n'
    [ -e "$d/in-bolt" ] || printf 'acme/nova-7-1\\tNova 7.1\\thigh\\n'; exit 0 ;;
esac
"""


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def key_line(screen):
    return next((line for line in reversed(lines(screen)) if line), "")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ModelsListsWhatTheConfigRuns(unittest.TestCase):
    def test_a_model_its_catalog_does_not_list_has_a_row_space_takes_out_and_back(self):
        home = Home()
        self.addCleanup(home.close)
        fakes = fakeadapter.install(home, claude="pass")
        fakes["claude"].answer("models", FABLE_LISTED)
        akconfig.write(home, {"fable": "claude",
                              "nova": {"harness": "claude", "model": "claude-nova-7-1"}})
        given = akconfig.read(home)
        term = Terminal(home, size=(100, 30), env={"NO_COLOR": "1"})
        term.wait(lambda screen: key_line(screen) == MAIN_KEYS)
        term.keys("c")
        term.wait(lambda screen: key_line(screen) == MARK_KEYS and "› Fable 5.1" in screen)
        term.keys("j", "j")
        term.wait(lambda screen: "› Models" in lines(screen))
        term.keys("Enter")
        term.wait(lambda screen: "› Claude Code  Fable 5.1, Nova 7.1" in lines(screen))
        term.keys("Enter")
        term.wait(lambda screen: "›   ■ Fable 5.1" in lines(screen)
                  and "    ■ Nova 7.1" in lines(screen))
        term.keys("j", "Space")
        term.wait(lambda screen: "›   □ Nova 7.1" in lines(screen))
        self.assertNotIn("nova", akconfig.read(home)["models"])
        term.keys("Space")
        term.wait(lambda screen: "›   ■ Nova 7.1" in lines(screen))
        self.assertEqual(akconfig.read(home)["models"], given["models"])

    def opencode(self):
        """`Models` on `c`, OpenCode's list open: its home, fake and terminal."""
        home = Home()
        self.addCleanup(home.close)
        fake = fakeadapter.install(home, opencode="pass")["opencode"]
        fake.script.write_text(fake.script.read_text().replace(
            "#!/bin/sh\n", "#!/bin/sh\n" + LOGINS % fake.dir, 1))
        akconfig.write(home, {"one": {"harness": "opencode", "model": "acme/one-1",
                                      "provider": "acme"}},
                       providers={"acme": {"mode": "payg"}, "bolt": {"mode": "payg"}})
        term = Terminal(home, size=(100, 30), env={"NO_COLOR": "1"})
        term.wait(lambda screen: key_line(screen) == MAIN_KEYS)
        term.keys("c")
        term.wait(lambda screen: key_line(screen) == MARK_KEYS and "› One 1" in screen)
        term.keys("j")
        term.wait(lambda screen: "› Models" in lines(screen))
        term.keys("Enter")
        term.wait(lambda screen: "› OpenCode  One 1" in lines(screen))
        term.keys("Enter")
        term.wait(lambda screen: ticks(screen) == ["■ One 1", "□ Nova 7.1"]
                  and "›   ■ One 1" in lines(screen))
        return home, fake, term

    def test_a_model_taken_in_keeps_its_row_once_a_login_leaves_it_unlisted(self):
        home, fake, term = self.opencode()
        term.keys("j", "Space")
        term.wait(lambda screen: "›   ■ Nova 7.1" in lines(screen))
        term.keys("j")
        term.wait(lambda screen: any(line.startswith("›   Bolt") for line in lines(screen)))
        term.keys("Enter")
        term.wait(lambda screen: ticks(screen) == ["■ One 1", "■ Nova 7.1"]
                  and "log in" not in screen)
        self.assertTrue(fake.calls("login"))
        term.keys("Down")
        term.wait(lambda screen: "›   ■ Nova 7.1" in lines(screen))
        term.keys("Space")
        term.wait(lambda screen: "›   □ Nova 7.1" in lines(screen))
        self.assertEqual([entry["model"] for entry in akconfig.read(home)["models"].values()],
                         ["acme/one-1"])

    def test_a_model_keeps_its_row_when_its_harness_lists_no_provider(self):
        home = Home()
        self.addCleanup(home.close)
        fakes = fakeadapter.install(home, claude="pass", opencode="pass")
        fakes["opencode"].answer("providers", "", 1)
        akconfig.write(home, {"fable": "claude",
                              "nova": {"harness": "opencode", "model": "acme/nova-7-1",
                                       "provider": "acme"}},
                       providers={"acme": {"mode": "payg"}})
        given = akconfig.read(home)
        term = Terminal(home, size=(100, 30), env={"NO_COLOR": "1"})
        term.wait(lambda screen: key_line(screen) == MAIN_KEYS)
        term.keys("c")
        term.wait(lambda screen: key_line(screen) == MARK_KEYS and "› Fable 5.1" in screen)
        term.keys("j", "j")
        term.wait(lambda screen: "› Models" in lines(screen))
        term.keys("Enter")
        term.wait(lambda screen: "› Claude Code  Fable 5.1" in lines(screen))
        term.keys("j", "Enter")
        term.wait(lambda screen: "›   ■ Nova 7.1" in lines(screen)
                  and "    config: opencode lists no provider" in lines(screen))
        term.keys("Space")
        term.wait(lambda screen: "›   □ Nova 7.1" in lines(screen))
        self.assertNotIn("nova", akconfig.read(home)["models"])
        term.keys("Space")
        term.wait(lambda screen: "›   ■ Nova 7.1" in lines(screen))
        saved = akconfig.read(home)
        self.assertEqual((saved["models"], saved["providers"]),
                         (given["models"], given["providers"]))

    def test_a_model_taken_in_and_out_keeps_its_row_once_a_login_leaves_it_unlisted(self):
        home, fake, term = self.opencode()
        term.keys("j", "Space")
        term.wait(lambda screen: "›   ■ Nova 7.1" in lines(screen))
        given = akconfig.read(home)["models"]["nova"]
        term.keys("Space")
        term.wait(lambda screen: "›   □ Nova 7.1" in lines(screen))
        self.assertNotIn("nova", akconfig.read(home)["models"])
        term.keys("j")
        term.wait(lambda screen: any(line.startswith("›   Bolt") for line in lines(screen)))
        term.keys("Enter")
        term.wait(lambda screen: ticks(screen) == ["■ One 1", "□ Nova 7.1"]
                  and "log in" not in screen)
        self.assertTrue(fake.calls("login"))
        term.keys("Down")
        term.wait(lambda screen: "›   □ Nova 7.1" in lines(screen))
        term.keys("Space")
        term.wait(lambda screen: "›   ■ Nova 7.1" in lines(screen))
        self.assertEqual(akconfig.read(home)["models"]["nova"], given)


if __name__ == "__main__":
    unittest.main()
