"""A Codex seat moved on `c` to another Codex model of its login asks on the card (`Switch`) and is
typed `/model <id> --reasoning=<level>` in its harness's process, and runs on.  Where its pane shows a
side chat, which would take the keys, the seat stays on its model and the menu says what to close.

The owner (30 Oct 2026), of a move within one harness: in place, with no restart, "for every
harness".  Black-box: `AK_BIN`, as the menu over a seat on 6 Astra whose pane keeps each
line typed into it, its harness a fake; fails against `/bin/false`."""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import models_page

SEAT = "acme-fix"
KEYS = "  ↑↓←→ move   esc back"
OFFLINE = {name: "http://127.0.0.1:9"
           for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")}


def rows(screen):
    return [line.rstrip() for line in screen.split("\n")]


def key_line(screen):
    return next((line for line in reversed(rows(screen)) if line), "")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class CodexSwitchesInPlace(unittest.TestCase):
    def picked(self, screen):
        """The other Codex model picked and confirmed for a seat whose pane shows that screen."""
        home = Home()
        self.addCleanup(home.close)
        fakes = fakeadapter.install(home, codex="pass")
        akconfig.write(home, {"astra": {}, "luna": {"harness": "codex", "model": "gpt-5.6-luna"}})
        seat = Seat(home, SEAT, model="astra", screen=screen, composer="›")
        term = models_page(self, home, SEAT, env={"NO_COLOR": "1", **OFFLINE})
        term.wait(lambda screen: key_line(screen) == KEYS and "› 6 Astra" in screen)
        pid = home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_pid}").out
        path = home.path / ".agentkit" / "state" / f"session-{SEAT}.json"
        term.keys("Down", "Space")     # the other Codex model's orchestrator mark
        term.wait("  × Switch")
        term.keys("Down", "Enter")
        return home, fakes, seat, term, pid, path

    def test_a_side_chat_in_its_pane_keeps_it_on_its_model_and_the_menu_says_so(self):
        *_, seat, term, _, path = self.picked("codex-covered-pane.txt")
        term.wait(f"{SEAT} stays on astra: close its side chat first")
        self.assertEqual((json.loads(path.read_text())["orchestrator"], seat.lines()), ("astra", []))

    def test_another_codex_model_of_its_login_asks_switch_and_is_typed_into_it(self):
        home, fakes, seat, term, pid, path = self.picked("codex-prompt-pane.txt")
        self.assertEqual(seat.wait_lines(1), ["/model gpt-5.6-luna --reasoning=high"])
        screen = term.wait(lambda screen: key_line(screen) == KEYS
                           and json.loads(path.read_text())["orchestrator"] == "luna")
        self.assertNotIn(f"  Restart {SEAT} on", screen)
        self.assertEqual(home.tmux("display-message", "-p", "-t", seat.pane,
                                   "#{pane_pid}").out, pid)
        self.assertEqual(fakes["codex"].calls("interactive"), [])


if __name__ == "__main__":
    unittest.main()
