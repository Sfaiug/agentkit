"""`− remove` on a subscription signs its login out on this machine, and no other login.

On 26 Oct the owner's word: a login that is removed should not stay saved.  So once the config
is saved without it, the removed subscription's harness runs its adapter's `logout` for that
account alone, and a `logout` that fails leaves the subscription removed and says, under the
page, which login stayed.  What a removal keeps is
tests/test_key_removing_one_subscription_keeps_the_rest.py's.

Black-box: the program `AK_BIN` names, its menu in a person's terminal (tests/fixtures/akterm.py),
its harnesses the fakes of tests/fixtures/fakeadapter.py, but for Claude's `logout`, which is
the real adapters/claude.sh over a stub `claude` that signs out the login of the config
directory it is run in.  Judged by what the terminal shows, config.toml and the login files
under a temporary HOME; this test fails against `/bin/false`.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, REPO, Home
from fixtures.akterm import SERVER, Terminal
from test_key_claude_reset_in_the_menu import answer
from test_key_new_subscription_signs_in_afresh import MAIN_KEYS, PAGE, lines, row_at, title
import test_key_unfinished_sign_in_leaves_nothing as unfinished

# Claude Code's own sign-out, as `claude auth logout` does it: its config directory's login gone
CLAUDE = """#!/bin/sh
[ "$*" = "auth logout" ] || exit 2
[ ! -e "$HOME/logout-refused" ] || exit 1
rm -f "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/.credentials.json"
"""
ACCOUNTS = {"anthropic": {"mode": "subscription", "accounts": ["default", "a1", "b2"]}}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class Subscriptions(unittest.TestCase):
    """`c`'s Subscriptions page open on Claude's three subscriptions and ChatGPT's one."""
    usage = fakeadapter.ANSWERS["usage"]        # what Claude says of each


    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        script = self.fakes["claude"].script
        shebang, rest = script.read_text().split("\n", 1)
        script.write_text(f'{shebang}\n[ "$1" != logout ] || exec bash '
                          f'{REPO / "adapters/claude.sh"} "$@"\n{rest}')
        self.fakes["claude"].answer("usage", self.usage)
        self.home.fake("claude", CLAUDE)
        self.home.fake("security", "#!/bin/sh\nexit 1\n")      # no Keychain: the login is the file
        self.logins = {account: (
            self.home.write(f".claude{account and '-' + account}/.credentials.json",
                            {"claudeAiOauth": {"accessToken": f"seat-{account}"}}),
            self.home.write(f".agentkit/secrets/claude_oauth_token{account and '.' + account}",
                            "worker\n")) for account in ("", "a1", "b2")}
        self.codex = self.home.write(".codex/auth.json", {"tokens": {"access_token": "chatgpt"}})
        akconfig.write(self.home, {"fable": "claude", "astra": "codex"}, providers=ACCOUNTS)
        self.term = Terminal(self.home, size=(100, 40), env={"NO_COLOR": "1"})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait(lambda screen: MAIN_KEYS in lines(screen))
        self.term.keys("c")
        self.term.wait("› Fable 5.1")
        self.to("Subscriptions")
        self.term.keys("Enter")
        self.term.wait(unfinished.on_page)

    to = unfinished.UnfinishedSignInLeavesNothing.to

    def remove(self, row, goes, gone=None):
        """`remove` on `row`, what goes with it checked, and `yes` picked: the page after, once
        the row `gone`, `row` itself unless the rows after it move up, has left it."""
        self.to(row)
        self.term.keys("Right", "Right", "Enter")          # `remove`, last on its line
        self.assertIn(goes, lines(self.term.wait("⏎ no")))
        self.term.keys("Left", "Enter")
        return self.term.wait(lambda screen: unfinished.on_page(screen)
                              and row_at(screen, gone or row) is None)

    def signed_in(self):
        """Which Claude logins are still on disk, seat and worker token alike."""
        return {account: [path.exists() for path in paths]
                for account, paths in self.logins.items()}


class RemovedSubscriptionSignsOut(Subscriptions):
    def test_a_named_subscription_signs_out_its_login_alone(self):
        self.remove("Claude III", "  signs it out on this machine")
        self.assertEqual(akconfig.read(self.home)["providers"]["anthropic"]["accounts"],
                         ["default", "a1"])
        self.assertEqual(self.signed_in(),
                         {"": [True, True], "a1": [True, True], "b2": [False, False]})
        self.assertTrue(self.codex.exists())

    def test_a_failed_sign_out_still_removes_and_says_which_login_stayed(self):
        self.home.write("logout-refused", "")
        screen = self.remove("Claude III", "  signs it out on this machine")
        self.assertIn("Claude III's login is still on this machine; sign it out with "
                      "AGENTKIT_ACCOUNT=b2", " ".join(lines(screen)))
        self.assertEqual(akconfig.read(self.home)["providers"]["anthropic"]["accounts"],
                         ["default", "a1"])
        self.assertEqual(self.signed_in()["b2"][0], True)


class AsksInItsRow(Subscriptions):
    """`remove` asks on the lit row, `no` lit, and only `yes` takes the login."""

    def lit(self, *keys, then, said=""):
        """The page once `keys` pressed its lit row ends in `then`, its words one space apart,
        and the line `said` stands on it, drawn to its key line."""
        self.term.keys(*keys)
        return lines(self.term.wait(
            lambda s: " ".join(s.partition("\n›")[2].partition("\n")[0].split()).endswith(then)
            and said in lines(s) and "esc back" in s.rstrip().rsplit("\n", 1)[-1]))

    def asks(self, *yes):
        """`remove` on the lit row, its first word past the price, pressed, and `yes` lit too."""
        return self.lit("Right", "Right", then="[remove]"), self.lit(
            "Enter", *yes, then=f"remove it? {'[yes] no' if yes else 'yes [no]'}")

    def click(self, text):
        """A click on the first `text` the page shows."""
        row, line = next(at for at in enumerate(lines(self.term.screen()), 1) if text in at[1])
        at = f"{line.index(text) + 1};{row}"
        self.term.type(f"\x1b[<0;{at}M\x1b[<0;{at}m")

    def saved(self, *accounts, **models):
        akconfig.write(self.home, {"astra": "codex", "fable": "claude", **models},
                       providers={"anthropic": {"mode": "subscription", "accounts": [*accounts]}})

    def test_remove_asks_there_and_only_yes_takes_the_login(self):
        self.to("Claude II")
        rest, asked = self.asks()
        self.assertIn("  signs it out on this machine", asked)
        row = next(at for at, line in enumerate(rest) if line.startswith("›"))
        # nothing moved: the row, the line under the table and the key line say something else
        self.assertEqual([at for at in range(1, 40) if rest[at] != asked[at]],
                         [row, row + 4, row + 8])
        self.lit("Escape", then="[remove]")
        self.lit("Enter", "Enter", then="[remove]")
        self.lit("Enter", "Up", "Down", then=" remove")         # another row lit leaves it too
        self.asks()
        self.term.type("\x1b[<35;9;30M")           # the pointer off every row leaves it asked
        self.lit("Left", "Left", then="remove it? [yes] no")
        self.assertEqual(self.signed_in()["a1"], [True, True])
        self.term.keys("Enter")
        self.term.wait(lambda s: unfinished.on_page(s) and row_at(s, "Claude III") is None)
        self.assertEqual(self.signed_in()["a1"], [False, False])

    def test_the_question_goes_with_its_light_and_its_room(self):
        # written till it is read, as the refreshes the page started save over it
        self.term.wait(lambda s: "60% left" in s or self.home.metered("anthropic", accounts=["a1"]))
        self.term.keys("Down")
        self.asks("Left")
        self.click("Claude II")                             # its own meter: the login, as at first
        self.lit(then=" remove")
        self.asks()
        self.click("+ add a subscription")                  # opens it, and answers nothing
        self.term.wait("› Add  [Claude]")
        self.term.keys("Escape", "Up", "Up", "Up")
        self.term.resize(40, 10)
        rest, asked = self.asks()                           # whole, over the row's other cells
        self.assertEqual([next(i for i, line in enumerate(page) if "↑↓←→" in line)
                          for page in (rest, asked)], [7, 7])     # only `remove` wraps
        self.term.resize(40, 5)
        self.term.wait("⏎ remove")                          # too short for a question
        self.term.keys("Enter", "Left")
        self.term.wait(lambda s: "⏎" not in s and "esc back" in s)      # past the word, not to `yes`
        self.term.resize(100, 40)
        self.term.wait("+ add a subscription")
        self.asks()
        self.term.keys(*["Up"] * 4, "Escape")               # nothing asks by a tab: Esc leaves
        self.term.wait(lambda s: title(s) == "agentkit · config")

    def test_the_question_goes_where_yes_would_take_something_else(self):
        self.to("Claude II")
        self.asks("Left")
        self.saved("default", "a1")                         # another window took one: it stands
        self.term.wait(lambda s: row_at(s, "Claude III") is None)
        self.lit(then="remove it? [yes] no", said="  signs it out on this machine")
        self.saved("a1")
        self.lit(then="[remove]")                           # now its models would go along
        self.lit("Enter", then="remove it? yes [no]", said="  signs it out and takes its models too")
        self.saved("a1", acme="claude")                     # one more model, same words
        self.lit(then="[remove]")
        self.lit("Enter", then="remove it? yes [no]")
        self.saved("default")                               # gone itself
        self.lit(then=" remove")
        self.assertEqual(self.signed_in()["a1"], [True, True])


class ASavedResetAsksInItsRow(Subscriptions):
    """A reset asks there as `remove` does, and only `yes` spends it."""
    usage = json.dumps(answer(True, left=2))        # one weekly reset and two of Fable's saved
    lit = AsksInItsRow.lit

    def test_each_kind_says_what_it_spends_and_no_spends_none(self):
        spent = lambda: [(call["env"].get("AGENTKIT_ACCOUNT"), call["argv"])
                         for call in self.fakes["claude"].calls("reset")]
        self.fakes["claude"].answer("reset", json.dumps({"code": "cooldown"}))
        self.to("Claude II")
        self.lit(then=" reset weekly reset Fable remove")           # once its usage is read
        self.lit("Right", "Right", "Enter", then="spend it? yes [no]",
                 said="  spends 1 of its 2 Fable resets")
        self.lit("Enter", then="reset weekly [reset Fable] remove")
        self.lit("Left", "Enter", then="spend it? yes [no]", said="  spends its last weekly reset")
        self.lit("Escape", then="[reset weekly] reset Fable remove")
        self.assertEqual(spent(), [])
        self.lit("Right", "Enter", "Left", "Enter", then="reset weekly [reset Fable] remove",
                 said="  Claude II: no reset was spent")
        self.assertEqual(spent(), [("a1", ["Fable"])])


if __name__ == "__main__":
    unittest.main()
