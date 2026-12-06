"""Another model's orchestrator mark on a seat's `c` page waits, from the press until its card is
asked, as every wait does (menu.waited): while ak checks the move -- here the seat's login on the
model it moves to -- the rule's rainbow glides past `motion.WAIT` with its characters unchanged,
`switching <seat> to <model>` stands beside the spinner and no `esc back` is offered; once the
check answers, the card asks as it always has.  A step of the seat's own effort that restarts it
names the effort it moves to, as the seat's row would, a blank one none.

The owner (24 Nov 2026): every wait shows the header rule's light.  Black-box: the screen of
tests/test_key_restarting_moves_the_rule.py, judged as it judges it, a fake's `auth seat` held
on a lock this test takes and lets go once ak waits on it.  Fails against `/bin/false`.
"""

from contextlib import contextmanager
import fcntl
from pathlib import Path
import re
import shlex
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_a_job_keeps_a_run_changed_while_it_adopts_it import waited_on
import test_key_restarting_moves_the_rule as restarting
from test_key_restart_says_restarting import SEAT, lines

HOLD = "import fcntl, sys; fcntl.flock(open(sys.argv[1], 'a'), fcntl.LOCK_EX)"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ASeatsModelChangeWaitsWithTheRule(unittest.TestCase):
    setUp, at, wait_rule = (restarting.RestartingMovesTheRule.setUp,
                            restarting.RestartingMovesTheRule.at,
                            restarting.RestartingMovesTheRule.wait_rule)

    @contextmanager
    def login_held(self, harness, *keys):
        """`keys` typed with `harness`'s `auth seat` held, from once ak waits on it until the
        block ends."""
        hold = self.home.root / "auth-hold"
        script = self.home.root / "adapters" / f"{harness}.sh"
        held_auth = (f'[ "$1 $2" != "auth seat" ] || '
                     f'{shlex.join([sys.executable, "-c", HOLD, str(hold)])}\n')
        script.write_text(script.read_text().replace("exec ", held_auth + "exec ", 1))
        with hold.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.term.keys(*keys)
            deadline = time.monotonic() + 30
            while not waited_on(hold):
                self.assertLess(time.monotonic(), deadline,
                                f"ak never checked the login; it shows:\n{self.term.screen()}")
                time.sleep(0.05)
            yield

    def test_the_login_check_waits_with_the_rule_then_the_card_asks(self):
        self.term.keys("Down")
        self.term.wait(lambda screen: any(line.startswith("› 6 Astra") for line in lines(screen)))
        self.at(1001.0)
        with self.login_held("codex", "Space"):
            spun = re.compile(rf"^  \S switching {SEAT} to 6 Astra\b")
            shown = self.term.wait(lambda screen: any(map(spun.match, lines(screen))))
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
            self.assertTrue(any(map(spun.match, lines(self.term.screen()))))

        self.term.wait(lambda screen: f"  Restart {SEAT} on 6 Astra?" in lines(screen)
                       and "› ✓ Keep" in lines(screen) and "  × Restart" in lines(screen))

    def test_a_blank_effort_is_named_as_none(self):
        # Opus offers a blank effort beside xhigh, its own: one step on it lands on the blank
        manifest = self.home.root / "adapters" / "claude.toml"
        catalog = 'claude-opus-5-5 = { efforts = ["low", "medium", "high", "xhigh", "max"] }'
        self.assertIn(catalog, manifest.read_text())
        manifest.write_text(manifest.read_text().replace(
            catalog, 'claude-opus-5-5 = { efforts = ["", "xhigh"] }'))
        self.term.keys("Right", "Space", "z")   # z, which the page ignores, ends the step's blink
        self.term.wait(lambda screen: any(line.startswith("› Opus 5.5")    # orch's, not builds'
                                          and "xhigh" not in line.split("■")[0]
                                          for line in lines(screen)))
        # its harness ended, the step restarts it: its login is asked first
        self.home.tmux("respawn-pane", "-k", "-t", f"={SEAT}:", "true")
        self.term.wait(lambda _: self.home.tmux("display-message", "-p", "-t", f"={SEAT}:",
                                                "#{pane_dead}").out.strip() == "1")
        with self.login_held("claude", "Escape"):     # the page applies its step as it closes
            self.term.wait(lambda screen: any(re.fullmatch(rf"  \S switching {SEAT} to Opus 5\.5",
                                                           line) for line in lines(screen)))
        self.term.wait(lambda screen: f"  Restart {SEAT} on Opus 5.5?" in lines(screen))


if __name__ == "__main__":
    unittest.main()
