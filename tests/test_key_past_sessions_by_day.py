"""The past sessions screen, `p`, black-box: `AK_BIN` in a terminal (fixtures/akterm.py), its clock
a time zone where it is past noon, and a fake adapter reopening a seat into a harness saying so."""

import os
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import clock
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal

TZ = f"AKT{time.gmtime().tm_hour - 12:+d}"      # past noon, so today at 10:00 has been
os.environ["TZ"] = TZ
time.tzset()
ADAPTER = "#!/bin/sh\nprintf '%s' \"sh -c 'echo reopened $4; exec sleep 300'\"\n"
KEYS = "  ↑↓←→ move   ⏎ open again   x remove   esc back"


def at(days, hour, minute=0):
    return time.mktime((*time.localtime(time.time() - days * 86400)[:3], hour, minute, 0, 0, 0, -1))


SEATS = {"fix-api": at(0, 10), "fix-web": at(1, 9), "add-docs": at(3, 15, 30),
         # a week ago by the date, under a week by the clock: the tick forgets a seat its owner
         # stopped a week ago (config.SESSION_STALE)
         "old-search": at(7, 23)}


def opened(test, held=None, **env):
    """Two seats of harbor, two of acme closed, fix-api's plan 3 of 4 done, the past screen up, in a
    terminal with `env` added; with `held`, its motion clock (AK_MOTION_CLOCK) stands at 0 until
    the screen is drawn, then at `held`, past its coming up."""
    home = Home()
    test.addClassCleanup(home.close)
    for name, closed in SEATS.items():
        checkout = home.path / "code" / ("harbor" if name in ("fix-api", "add-docs") else "acme")
        assert home.run("git", "init", "-q", str(checkout)).code == 0
        home.write(f".agentkit/state/session-{name}.json", {
            "orchestrator": "fable", "workers": ["fable"], "cwd": str(checkout),
            "repo": str(checkout), "created": int(closed) - 3600, "conversation": f"conv-{name}",
            "id_source": "launcher", "resumable": True, "session_title": name})
        home.write(f".agentkit/state/seat-{name}.json",
                   {"stopped_at": closed, "closed_by_owner": True})
    home.write(".agentkit/state/plan-fix-api.md", '- [x] Ship\t"the docs." Then the search.\n'
               "- [x] Fix a typo\n- [x] Add a test\n- [ ] Search\n")
    home.write("adapters/claude.sh", ADAPTER).chmod(0o755)
    if held is not None:
        clock.standing(home, "AK_MOTION_CLOCK", 0.0)
    menu = Terminal(home, size=(100, 30), env={"AGENTKIT_ADAPTER_DIR": home.path / "adapters",
                                               "TZ": TZ, **env})
    menu.wait(lambda screen: "p past" in screen)
    menu.keys("p")
    if held is not None:
        menu.wait(KEYS)
        clock.standing(home, "AK_MOTION_CLOCK", held)
    return home, menu, menu.wait(lambda screen: KEYS in screen and "3 of 4" in screen
                                 and screen.startswith("agentkit · past sessions"))


def lines(screen):
    return [line.rstrip() for line in screen.rstrip().split("\n")]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class Reopening(unittest.TestCase):
    def test_2_and_enter_on_row_2_each_reopen_its_seat(self):
        for keys in (("2",), ("Down", "Enter")):
            with self.subTest(keys=keys):
                _home, menu, _screen = opened(self)
                menu.keys(*keys)
                menu.wait("reopened conv-add-docs")


if __name__ == "__main__":
    unittest.main()
