"""Signing a login out on `Subscriptions`, or asking a login just added when it ends, waits as
every wait does: the header names the login, its doing words stand beside the spinner under it,
no `esc back`, and the header rule's light glides past `motion.WAIT` with its characters
unchanged; keys sent meanwhile are let go, Esc among them, so once it ends the page is the one
it would have been with no key sent.

`Remove` picked on `Claude II`'s card (tests/test_key_a_removed_login_fades_out.py's home) waits
on its adapter's `logout`, `signing out Claude II`; released, the page is up without `Claude
II` and config.toml lists `default` alone.  `Claude II` added on `+ add a subscription`
(tests/test_key_a_login_just_added_comes_up.py's home) waits on its `login-end`, `asking Claude
II's login`; released, the page is up on the new login.

The owner (24 Nov 2026): every wait shows the header rule's light.  Black-box: `AK_BIN` in a
true-colour terminal (tests/fixtures/akterm.py) with `AK_MOTION_CLOCK` held, Claude's fake
adapter's verb held on a FIFO until released, the wait judged as
tests/test_key_reading_run_history_moves_the_rule.py judges one.  Fails against `/bin/false`.
"""

import os
from pathlib import Path
import shlex
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
import test_key_a_login_just_added_comes_up as added
import test_key_a_removed_login_fades_out as removed
import test_key_reading_run_history_moves_the_rule as history
from test_key_removed_subscription_signs_out import PAGE, lines, row_at, title

HEAD = "agentkit · config · Claude II"
DROPPED = ("Escape", "Up")      # had they been kept: the page left, or its highlight moved


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class SigningALoginInOrOutMovesTheRule(unittest.TestCase):
    wait_rule, let_go, assert_waiting = (history.ReadingRunHistoryMovesTheRule.wait_rule,
                                         history.ReadingRunHistoryMovesTheRule.let_go,
                                         history.ReadingRunHistoryMovesTheRule.assert_waiting)
    to, removing, gone, at, updates = (
        removed.ARemovedLoginFadesOut.to, removed.ARemovedLoginFadesOut.removing,
        removed.ARemovedLoginFadesOut.gone, removed.ARemovedLoginFadesOut.at,
        removed.ARemovedLoginFadesOut.updates)

    def on_card(self, env):
        """`Claude II`'s remove card open (`removing`), its sign-out held."""
        removed.ARemovedLoginFadesOut.on_card(self, env)
        self.held = self.hold("logout")

    def hold(self, verb):
        """Claude's fake adapter's `verb` held from now on until `let_go` answers the FIFO."""
        held = self.home.root / f"held-{verb}"
        os.mkfifo(held)
        script = self.home.root / "adapters/claude.sh"
        shebang, rest = script.read_text().split("\n", 1)
        new = script.with_suffix(".new")      # swapped whole: a verb run meanwhile reads all of it
        new.write_text(f'{shebang}\n[ "$1" != {verb} ] || [ -z "$AGENTKIT_ACCOUNT" ] || '
                       f'cat {shlex.quote(str(held))} '
                       f'>/dev/null\n{rest}')
        new.chmod(0o755)
        new.replace(script)
        return held

    def waits(self, began, doing):
        """The wait up from `began` on the held clock, saying `doing`: its rule lit past
        motion.WAIT and moving, its characters as still, through each of DROPPED sent."""
        shown = self.term.wait(lambda screen: doing in screen)
        self.assert_waiting(shown, HEAD, doing)
        still, chars = self.term.screen(colours=True).split("\n")[1], lines(shown)[1]
        self.assertEqual(chars, "─" * len(chars))
        rule = still
        for moment in (0.5, 1.0):     # past motion.WAIT (0.15 s), then a later moment
            self.at(began + moment)
            rule = self.wait_rule(self.term, rule, f"the rule did not move at {moment}")
            self.assertNotEqual(rule, still)
            self.assertEqual(lines(self.term.screen())[1], chars)
        for moment, key in zip((1.4, 1.8), DROPPED):
            self.term.keys(key)
            self.at(began + moment)
            rule = self.wait_rule(self.term, rule, f"the wait did not keep moving after {key}")
            self.assert_waiting(self.term.screen(), HEAD, doing)

    def test_signing_a_login_out_moves_the_rule(self):
        self.removing({"COLORTERM": "truecolor"})
        # the card's fade begun on the held clock, then past it
        self.term.wait(lambda _: any(removed.ASKED in update for update in self.updates()))
        began = removed.PICKED + removed.LEAVES + 0.05
        self.at(began)
        self.waits(began, removed.SIGNING_OUT)
        self.let_go(self.held)
        self.term.wait("+ add a subscription")
        self.at(began + 5)            # past the page's rise back up
        self.term.wait(lambda screen: self.gone(screen)
                       and row_at(screen, "+ add a subscription", "›") is not None)
        self.assertEqual(akconfig.read(self.home)["providers"]["anthropic"]["accounts"],
                         ["default"])
        self.term.keys("Up")          # read after DROPPED's Esc, had it been kept
        self.assertEqual(title(self.term.wait(
            lambda screen: row_at(screen, "Claude", "›") is not None)), PAGE)

    def test_asking_a_login_just_added_moves_the_rule(self):
        page = added.ALoginJustAddedComesUp
        page.setUp(self)
        page.open_page(self)
        rows = page.add_list(self, "Claude II")
        self.term.keys(*["Down"] * rows.index("Claude II"))
        self.term.wait("› Claude II")
        held = self.hold("login-end")
        self.at(added.BACK)
        self.term.keys("Enter")
        self.waits(added.BACK, "asking Claude II's login")
        self.let_go(held)
        self.term.wait("+ add a subscription")
        self.at(added.BACK + 5)       # past the new login's rise
        self.term.wait(lambda screen: title(screen) == PAGE and "− remove" in screen
                       and row_at(screen, "Claude II", "›") is not None)
        [login] = self.fakes["claude"].calls("login")
        self.assertEqual(akconfig.read(self.home)["providers"]["anthropic"]["accounts"],
                         ["default", login["env"]["AGENTKIT_ACCOUNT"]])
        self.term.keys("Down")        # read after DROPPED, had they been kept: onto Claude II
        self.assertEqual(title(self.term.wait(
            lambda screen: row_at(screen, "ChatGPT", "›") is not None)), PAGE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
