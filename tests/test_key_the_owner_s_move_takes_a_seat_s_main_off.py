"""The owner's move of a seat takes off the main a tick's move left it (`back_to`).

The owner, 1 Dec 2026, of the model marks of every role: "I want the following main models, but
if out of usage, then continue with the following model/s".  A seat a tick moved off acme-one
onto acme-three keeps acme-one as its main; the owner moving it on its `c` makes their pick its
main from then on.  To acme-two, of its harness, in place: its pane takes the move's lines, its
record runs acme-two and holds no `back_to`.  To Grok, of another harness, by a restart: its
record holds no `back_to`; a restart whose respawn fails, tmux having lost the seat's pane while
the move waited on its record, leaves it on acme-three, its main acme-one.  A step of effort on
acme-three, in place, picks no main: it keeps acme-one.  `a apply to current sessions` makes
acme-three, [defaults]'s orchestrator, its main, moving it in place to that entry's effort.

Black-box: `AK_BIN` as the popup over the seat (tests/fixtures/akterm.py), the seat as
tests/fixtures/akseat.py stages it, its harnesses the fakes of tests/fixtures/fakeadapter.py.  A
restart is held on the seat's record's lock, as tests/test_key_restart_says_restarting.py holds it.
"""

import fcntl
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_key_a_job_keeps_a_run_changed_while_it_adopts_it import waited_on

SEAT = "acme-fix"
KEYS = "  ↑↓←→ move   ␣ main   w ▒ continue with   esc back"
ORCH_KEYS = "  ↑↓←→ move   esc back"
OFFLINE = {name: "http://127.0.0.1:9"
           for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")}


def rows(screen):
    return [line.rstrip() for line in screen.split("\n")]


def key_line(screen):
    return next((line for line in reversed(rows(screen)) if line), "")


def restarting(screen):
    return rows(screen)[0].startswith("agentkit · config · restarting")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheOwnersMoveTakesASeatsMainOff(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        self.fakes = fakeadapter.install(home, claude="pass", grokbuild="pass")
        akconfig.write(home, {"acme-three": "claude", "acme-two": "claude",
                              "acme-one": "claude", "grok": {}}, workers=["acme-one"])
        self.seat = Seat(home, SEAT, model="acme-three", record={
            "back_to": "acme-one", "efforts": {"acme-three": {"effort": "xhigh"}}})
        self.path = home.path / ".agentkit" / "state" / f"session-{SEAT}.json"
        self.term = Terminal(home, "attach", "--overlay", size=(100, 30),
                             env={"NO_COLOR": "1", "AGENTKIT_SESSION": SEAT, **OFFLINE})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", self.term.pane, "sleep 86400",
                        server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait(lambda screen: key_line(screen) == ORCH_KEYS and "› Acme Three" in screen)

    def state(self):
        """(the model its record runs, the main it keeps to go back to)"""
        record = json.loads(self.path.read_text())
        return record["orchestrator"], record.get("back_to")

    def restart(self, meanwhile=lambda: None):
        """Grok's orchestrator mark and yes to the restart it asks for, `meanwhile` done as the
        move waits on the seat's record."""
        self.term.keys("Down", "Down", "Down", "Space")
        self.term.wait(lambda screen: "  × Restart" in rows(screen) and any(
            row.startswith(f"  Restart {SEAT} on ") for row in rows(screen)))
        self.term.keys("Down")
        self.term.wait(lambda screen: "› × Restart" in rows(screen))
        lock = self.path.with_name(f".{self.path.stem}.lock")
        with lock.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.term.keys("Enter")
            self.term.wait(lambda screen: waited_on(lock) and restarting(screen))
            meanwhile()

    def test_a_move_in_place_takes_its_pick_as_its_main(self):
        self.term.keys("Down", "Space")     # Acme Two's orchestrator mark
        self.term.wait("  × Switch")
        self.term.keys("Down", "Enter")
        self.assertEqual(self.seat.wait_lines(2), ["/model acme-two", "/effort high"])
        self.assertEqual(self.state(), ("acme-two", None))

    def test_a_step_of_effort_keeps_its_main(self):
        self.term.keys("Right", "Space")    # Acme Three's next effort, taken as the page closes
        self.term.wait(lambda screen: "max" in next(
            row for row in rows(screen) if row.startswith("› Acme Three")).split())
        self.term.keys("Escape")
        self.assertEqual(self.seat.wait_lines(1), ["/effort max"])
        self.assertEqual(self.state(), ("acme-three", "acme-one"))

    def test_apply_to_all_takes_new_seats_orchestrator_as_its_main(self):
        term = Terminal(self.home, size=(100, 30), env={"NO_COLOR": "1", **OFFLINE})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("c config")
        term.keys("c")
        term.wait("a apply to current sessions")
        term.keys("a", "Enter")
        self.assertEqual(self.seat.wait_lines(1), ["/effort high"])
        self.assertEqual(self.state(), ("acme-three", None))

    def test_a_restart_takes_its_pick_as_its_main(self):
        self.restart()
        self.term.wait(lambda screen: key_line(screen) == ORCH_KEYS and not restarting(screen))
        self.assertEqual(self.state(), ("grok", None))

    def test_a_restart_that_fails_keeps_its_main(self):
        def lost():     # the seat kept by a pane of its own, its harness's gone
            for done in (self.home.tmux("split-window", "-d", "-t", self.seat.pane, "sleep 600"),
                         self.home.tmux("kill-pane", "-t", self.seat.pane)):
                self.assertEqual(done.code, 0, done.err)
        self.restart(lost)
        self.term.wait(lambda screen: key_line(screen) == KEYS and not restarting(screen))
        self.assertEqual(self.state(), ("acme-three", "acme-one"))


if __name__ == "__main__":
    unittest.main()
