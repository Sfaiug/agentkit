"""The owner's move of a seat takes off the main a tick's move left it (`back_to`).

The owner, 1 Dec 2026, of the model marks of every role: "I want the following main models, but
if out of usage, then continue with the following model/s".  A seat a tick moved off acme-one
onto acme-three keeps acme-one as its main; the owner moving it on its `c` makes their pick its
main from then on.  To acme-two, of its harness, in place: its pane takes the move's lines, its
record runs acme-two and holds no `back_to`.  To Grok, of another harness, by a restart: its
record holds no `back_to`; a restart that fails leaves it on acme-three, its main acme-one.

Black-box: `AK_BIN` as the popup over the seat (tests/fixtures/akterm.py), the seat as
tests/fixtures/akseat.py stages it, its harnesses the fakes of tests/fixtures/fakeadapter.py.
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal

SEAT = "acme-fix"
KEYS = "  ↑↓←→ move   ␣ mark   r your runs   esc back"
OFFLINE = {name: "http://127.0.0.1:9"
           for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")}


def rows(screen):
    return [line.rstrip() for line in screen.split("\n")]


def key_line(screen):
    return next((line for line in reversed(rows(screen)) if line), "")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheOwnersMoveTakesASeatsMainOff(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        self.fakes = fakeadapter.install(home, claude="pass", grokbuild="pass")
        akconfig.write(home, {"acme-three": "claude", "acme-two": "claude",
                              "acme-one": "claude", "grok": {}}, workers=["acme-one"])
        self.seat = Seat(home, SEAT, model="acme-three", record={"back_to": "acme-one"})
        self.path = home.path / ".agentkit" / "state" / f"session-{SEAT}.json"
        self.term = Terminal(home, "attach", "--overlay", size=(100, 30),
                             env={"NO_COLOR": "1", "AGENTKIT_SESSION": SEAT, **OFFLINE})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", self.term.pane, "sleep 86400",
                        server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait(lambda screen: key_line(screen) == KEYS and "› Acme Three" in screen)

    def state(self):
        """(the model its record runs, the main it keeps to go back to)"""
        record = json.loads(self.path.read_text())
        return record["orchestrator"], record.get("back_to")

    def restart(self):
        """Grok's orchestrator mark, and yes to the restart it asks for."""
        self.term.keys("Down", "Down", "Down", "Space")
        self.term.wait(lambda screen: "  × Restart" in rows(screen) and any(
            row.startswith(f"  Restart {SEAT} on ") for row in rows(screen)))
        self.term.keys("Down", "Enter")

    def test_a_move_in_place_takes_its_pick_as_its_main(self):
        self.term.keys("Down", "Space")     # Acme Two's orchestrator mark
        self.assertEqual(self.seat.wait_lines(2), ["/model acme-two", "/effort high"])
        self.assertEqual(self.state(), ("acme-two", None))

    def test_a_restart_takes_its_pick_as_its_main(self):
        self.restart()
        self.term.wait(lambda _: self.state()[0] == "grok")
        self.assertEqual(self.state(), ("grok", None))

    def test_a_restart_that_fails_keeps_its_main(self):
        grok = self.fakes["grokbuild"]
        grok.answer("interactive", "", 1)
        self.restart()
        self.term.wait(lambda screen: grok.calls("interactive") and key_line(screen) == KEYS)
        self.assertEqual(self.state(), ("acme-three", "acme-one"))


if __name__ == "__main__":
    unittest.main()
