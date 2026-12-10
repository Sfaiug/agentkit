"""Picking `Restart` on the card that asks before a seat's orchestrator moves waits on the
switch off the drawing thread: the header names `restarting`, the screen names the seat and
the model it moves to, the rule's rainbow glides past `motion.WAIT` with its characters
unchanged, Esc and Enter typed during the wait are let go, and once the switch finishes the
page is back with the seat on the other model and nothing acted on by those keys; `Keep` never
shows `restarting`.

The owner (24, 28 Nov 2026): every wait shows the header rule's light.  Black-box: the program
`AK_BIN` names, as the popup over a seat on Opus 5.5 (tests/fixtures/akseat.py), in a person's
true-colour terminal (tests/fixtures/akterm.py) with its motion clock held (`AK_MOTION_CLOCK`),
its harnesses the fakes of tests/fixtures/fakeadapter.py.  The switch is held on the seat's
record's lock, taken and let go once ak waits on it.  Judges the screen only at held moments
of the clock, never a frame between.  Fails against `/bin/false`.
"""

import fcntl
import json
from pathlib import Path
import shlex
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_key_a_job_keeps_a_run_changed_while_it_adopts_it import waited_on
from test_key_restart_says_restarting import OFFLINE, SEAT, lines


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RestartingMovesTheRule(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        fakes = fakeadapter.install(home, claude="pass", codex="pass")
        # as Codex's adapter does: its TUI takes no conversation id of ak's making
        fakes["codex"].answer("interactive", "", 3, given=["new"])
        akconfig.write(home, ["opus", "astra"], workers=["opus"])
        Seat(home, SEAT, model="opus", record={"reviewers": ["astra"]})
        self.state = home.path / ".agentkit/state"
        self.record = self.state / f"session-{SEAT}.json"
        self.clock = home.root / "clock"
        self.at(1000.0)
        self.term = Terminal(home, "attach", "--overlay", size=(100, 30),
                             env={"COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.clock),
                                  "AGENTKIT_SESSION": SEAT, **OFFLINE})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", self.term.pane, "sleep 86400",
                        server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait(lambda screen: "› Opus 5.5" in screen and "esc back" in screen)

    def at(self, seconds):
        """Hold ak's motion clock at `seconds` via an atomic swap."""
        new = self.clock.with_name("clock.new")
        new.write_text(repr(seconds))
        new.replace(self.clock)

    def asked(self):
        """Space on 6 Astra's orchestrator mark: the card up with Keep highlighted."""
        self.term.keys("Down")
        self.term.wait(lambda screen: any(line.startswith("› 6 Astra") for line in lines(screen)))
        self.term.keys("Space")
        self.term.wait(lambda screen: f"  Restart {SEAT} on 6 Astra?" in lines(screen)
                       and "› ✓ Keep" in lines(screen) and "  × Restart" in lines(screen))

    def wait_rule(self, different_from, why, bound=30):
        """Wait for row 2's coloured cells to differ from `different_from`, and return it."""
        deadline = time.monotonic() + bound
        while True:
            rule = self.term.screen(colours=True).rstrip("\n").split("\n")[1]
            if rule != different_from:
                return rule
            self.assertLess(time.monotonic(), deadline,
                            f"{why}; screen:\n{self.term.screen(colours=True)!r}")
            time.sleep(0.05)

    def test_restart_waits_with_gliding_rule_and_drops_keys(self):
        self.asked()
        self.term.keys("Down")
        self.term.wait(lambda screen: "› × Restart" in lines(screen)
                       and "⏎ restart" in lines(screen)[-1])
        self.at(1001.0)
        lock = self.state / f".session-{SEAT}.lock"
        with lock.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.term.keys("Enter")
            deadline = time.monotonic() + 30
            while not waited_on(lock):
                self.assertLess(time.monotonic(), deadline,
                                f"ak never started the switch; it shows:\n{self.term.screen()}")
                time.sleep(0.05)
            shown = self.term.wait(
                lambda screen: lines(screen)[0].startswith("agentkit · config · restarting "))
            self.assertRegex(lines(shown)[0], r"^agentkit · config · restarting +\d\d:\d\d$")
            self.assertIn(f"restarting {SEAT} on 6 Astra", shown)
            self.assertNotIn("esc back", shown)
            still_rule = self.term.screen(colours=True).rstrip("\n").split("\n")[1]
            chars = lines(shown)[1]
            self.assertEqual(chars, "─" * len(chars))

            # past motion.WAIT (0.15 s): two held moments show the rule's colours move, same chars
            self.at(1001.5)
            first_rule = self.wait_rule(still_rule, "rule did not light past motion.WAIT")
            self.assertEqual(lines(self.term.screen())[1], chars)

            self.at(1002.0)
            second_rule = self.wait_rule(first_rule, "rule colours did not move at next moment")
            self.assertNotEqual(second_rule, first_rule)
            self.assertEqual(lines(self.term.screen())[1], chars)

            # Esc and Enter typed during the wait are let go; the screen is still the wait
            self.term.keys("Escape")
            self.at(1002.4)
            third_rule = self.wait_rule(second_rule, "wait did not keep moving after Esc")
            self.term.keys("Enter")
            self.at(1002.8)
            self.wait_rule(third_rule, "wait did not keep moving after Enter")
            still_waiting = self.term.screen()
            self.assertRegex(lines(still_waiting)[0],
                             r"^agentkit · config · restarting +\d\d:\d\d$")
            self.assertIn(f"restarting {SEAT} on 6 Astra", still_waiting)
            self.assertNotIn("esc back", still_waiting)

        after = self.term.wait(lambda screen: "esc back" in lines(screen)[-1]
                               and not lines(screen)[0].startswith("agentkit · config · restarting"))
        self.assertRegex(lines(after)[0], r"^agentkit · config +\d\d:\d\d$")
        self.assertTrue(any(line.startswith("› 6 Astra") for line in lines(after)), after)
        self.assertNotIn("✓ Keep", after)
        self.assertEqual(json.loads(self.record.read_text())["orchestrator"], "astra")

    def test_keep_never_shows_restarting(self):
        self.asked()
        stream = self.home.root / "keep-stream"
        self.term._ask("pipe-pane", "-O", "-t", self.term.pane,
                       f"cat > {shlex.quote(str(stream))}")
        deadline = time.monotonic() + 10
        while not stream.exists():
            self.assertLess(time.monotonic(), deadline, "tmux did not open pipe-pane")
            time.sleep(0.05)
        self.term.keys("Enter")
        after = self.term.wait(lambda screen: "␣ main" in lines(screen)[-1]
                               and "✓ Keep" not in screen)
        self.assertRegex(lines(after)[0], r"^agentkit · config +\d\d:\d\d$")
        self.term._ask("pipe-pane", "-t", self.term.pane)
        self.assertNotIn(b"restarting", stream.read_bytes())
        self.assertEqual(json.loads(self.record.read_text())["orchestrator"], "opus")


if __name__ == "__main__":
    unittest.main()
