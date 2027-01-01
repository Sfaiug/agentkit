"""An idle new session's model picker draws each weekly reading the usage cache is given.

`n`, a name, `Tab`, and the picks changed: a first weekly reading written to `state/usage.json`
under the picker, then a changed one, each drawn with no key pressed and no usage asked of a
provider, the picker's rows as the picks left them; Esc shows the row with its name and crew, and
Enter starts the seat on those picks.  Nothing here asks how a login with no reading is drawn.

Black-box: the program `AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py), over
fake providers (tests/fixtures/fakeadapter.py).
"""

import fcntl
import json
import os
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akscreen import lines, seat_models, words
from fixtures.akterm import SERVER, Terminal

PICKS = "  ↑↓←→ move   ␣ mark   ⏎ start   esc back"
FABLE = "  Fable 5.1            ● xhigh                   ■ high                    ■ high"
ASTRA = "› 6 Astra              ○                        [□]                        ■ high"


def under(screen, heading):
    """The line under `heading`'s, as shown."""
    shown = [line.rstrip() for line in screen.splitlines()]
    return next((line for above, line in zip(shown, shown[1:]) if above == heading), None)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class NewSessionMeterRefresh(unittest.TestCase):
    def test_an_idle_picker_draws_a_first_and_a_changed_reading_its_picks_kept(self):
        home = Home()
        self.addCleanup(home.close)
        fakes = fakeadapter.install(home, claude="pass", codex="pass")
        akconfig.write(home, {"fable": {"effort": "high"}, "astra": {"effort": "high"}},
                       orchestrator="astra", reviewers=["fable", "astra"])
        term = Terminal(home, env={"NO_COLOR": "1"})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        cache = home.path / ".agentkit/state/usage.json"
        term.wait(lambda _: cache.exists() and all(       # the menu's first probe landed
            "probe_error" in json.loads(cache.read_text())["providers"].get(provider, {})
            for provider in ("anthropic", "openai")))
        term.keys("n")
        term.wait("tab models")
        term.type("fix-api")
        term.wait("fix-api▏")
        term.keys("Tab")
        term.wait(PICKS)
        # Fable orchestrates at xhigh; the highlight left on Astra's build mark, now cleared
        term.keys("Space", "Right")
        term.tick("xhigh")
        term.keys("Down", "Right", "Space")
        term.wait(lambda screen: (under(screen, "Claude Code"), under(screen, "Codex"))
                  == (FABLE, ASTRA))
        asked = {name: len(fake.calls("usage")) for name, fake in fakes.items()}

        for left in (60, 35):
            now = time.time()
            with open(cache.with_suffix(".lock"), "a") as lock:   # as a probe landing writes it
                fcntl.flock(lock, fcntl.LOCK_EX)
                home.write(".agentkit/state/usage.new", {"fetched_at": now, "providers": {
                    "anthropic": {"meters": [{"name": "weekly", "used": 100 - left,
                                              "window_secs": 604800}],
                                  "error": None, "probed_at": now}}})
                os.replace(cache.with_name("usage.new"), cache)
            shown = term.wait(f"{left}% left", bound=10)
            self.assertIn(PICKS, shown)
            self.assertEqual((under(shown, "Claude Code"), under(shown, "Codex")), (FABLE, ASTRA))
        self.assertEqual({name: len(fake.calls("usage")) for name, fake in fakes.items()}, asked)

        term.keys("Escape")
        term.wait(lambda screen: "› 1 fix-api▏ Fable 5.1 xhigh new" in map(words, lines(screen))
                  and seat_models(lines(screen)) == (
                      " " * 24 + "build   Fable 5.1 high",
                      "       Fable 5.1 xhigh  review  Fable 5.1 high, 6 Astra high"))
        term.keys("Enter")
        record = home.path / ".agentkit/state/session-fix-api.json"
        term.wait(lambda _: record.exists())
        seat = json.loads(record.read_text())
        self.assertEqual((seat["orchestrator"], seat["workers"], seat["reviewers"],
                          seat["efforts"]["fable"]["effort"]),
                         ("fable", ["fable"], ["fable", "astra"], "xhigh"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
