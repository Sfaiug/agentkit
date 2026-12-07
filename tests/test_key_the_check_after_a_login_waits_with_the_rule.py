"""A login that exits 0 is checked under ak's own frame, as every wait is (menu.waited): from the
moment it exits until its harness answers whether it has that login now, the header names
`signing in`, `checking the Claude Code login` stands beside the spinner, no `esc back` is
offered, and the rule's light moves past `motion.WAIT` with its characters unchanged.  Answered
with the login there, the subscription is added; with none, the login's own lines are back to be
read and nothing is added.

The owner (24 Nov 2026): every wait shows the header rule's light.  Black-box: `+ add a
subscription`'s `Claude II` on the page, home and fakes of
tests/test_key_a_login_just_added_comes_up.py, whose `login` exits 0 at once, its `auth seat` held
on a lock this test takes and lets go once ak waits on it, the rule judged as
tests/test_key_a_seats_model_change_waits_with_the_rule.py judges it.  Fails against `/bin/false`.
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
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from test_key_a_job_keeps_a_run_changed_while_it_adopts_it import waited_on
from test_key_a_login_just_added_comes_up import OPENED, Page
from test_key_a_seats_model_change_waits_with_the_rule import HOLD
from test_key_new_subscription_signs_in_afresh import PAGE, lines, row_at, title
import test_key_restarting_moves_the_rule as restarting

ADDED = "Claude II"
SPUN = re.compile(r"^  \S checking the Claude Code login$")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheCheckAfterALoginWaitsWithTheRule(Page, unittest.TestCase):
    wait_rule = restarting.RestartingMovesTheRule.wait_rule

    @contextmanager
    def checked(self):
        """`Claude II` picked, its login checked under a moving rule until the block ends."""
        self.open_page()
        hold = self.home.root / "auth-hold"
        script = self.fakes["claude"].script
        held_auth = (f'[ "$1 $2" != "auth seat" ] || '
                     f'{shlex.join([sys.executable, "-c", HOLD, str(hold)])}\n')
        script.write_text(script.read_text().replace("exec ", held_auth + "exec ", 1))
        rows = self.add_list(ADDED)
        self.term.keys(*["Down"] * rows.index(ADDED))
        self.term.wait(f"› {ADDED}")
        self.at(OPENED + 1)
        with hold.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.term.keys("Enter")
            deadline = time.monotonic() + 30
            while not waited_on(hold):
                self.assertLess(time.monotonic(), deadline,
                                f"ak never checked the login; it shows:\n{self.term.screen()}")
                time.sleep(0.05)
            shown = self.term.wait(lambda screen: any(map(SPUN.match, lines(screen))))
            self.assertEqual(title(shown), "agentkit · config · add a subscription · signing in")
            self.assertNotIn("esc back", shown)
            still_rule = self.term.screen(colours=True).rstrip("\n").split("\n")[1]
            chars = lines(shown)[1]
            self.assertEqual(chars, "─" * len(chars))

            # past motion.WAIT (0.15 s): two held moments show the rule's colours move, same chars
            self.at(OPENED + 1.5)
            first_rule = self.wait_rule(still_rule, "rule did not light past motion.WAIT")
            self.assertEqual(lines(self.term.screen())[1], chars)
            self.at(OPENED + 2)
            second_rule = self.wait_rule(first_rule, "rule colours did not move at next moment")
            self.assertNotEqual(second_rule, first_rule)
            self.assertEqual(lines(self.term.screen())[1], chars)
            self.assertTrue(any(map(SPUN.match, lines(self.term.screen()))))
            yield

    def accounts(self):
        return akconfig.read(self.home)["providers"]["anthropic"].get("accounts")

    def test_answered_with_the_login_there_it_is_added(self):
        with self.checked():
            pass
        self.term.wait(lambda screen: title(screen) == PAGE
                       and row_at(screen, ADDED, "›") is not None)
        [login] = self.fakes["claude"].calls("login")
        self.assertEqual(self.accounts(), ["default", login["env"]["AGENTKIT_ACCOUNT"]])

    def test_answered_with_none_it_is_not_added(self):
        with self.checked():
            self.fakes["claude"].answer("auth", "<no login>", 1)
        # the login's own lines back, read before the page says why nothing was added
        self.term.wait(lambda screen: "fake claude: login" in screen and "esc back" in screen)
        self.term.keys("Enter")
        self.term.wait(lambda screen: title(screen) == PAGE
                       and "Claude Code login did not finish; Claude II is not added" in screen)
        self.assertIsNone(self.accounts())


if __name__ == "__main__":
    unittest.main()
