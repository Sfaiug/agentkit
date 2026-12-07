"""On `c`'s pages and Features the pointer lights nothing a click ignores.

The owner, 10 Nov 2026: "when hoverign here, it looks and feels like you can press it, but you
cant."  docs/cli-design.md, Keys: "The pointer lights what a click acts on, never a second
highlight."

On `config · money` (`plan not read yet` and `In all`), on a machine's page (`short of first`,
`sessions at once`, `last 24 hours` and `last 7 days`), and on Features (a switch drawn `—`,
`you_switchable` false), the pointer lights nothing and moves no highlight -- the screen is the
one with the pointer on a line of the page that holds nothing, colours and all -- and a click
changes nothing on the screen or in config.toml.  With the keys on a switch that cannot be
switched, the key line names no `␣`.  Black-box on `AK_BIN` over the homes of
tests/test_key_config_money.py, tests/test_key_a_machine_s_page_shows_its_last_24_hours.py and
tests/test_key_features_screen.py, the pointer typed as the SGR reports a terminal sends
(tests/test_key_one_highlight.py's).  This test fails against `/bin/false`.
"""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
from fixtures.akterm import SERVER, Terminal
import test_key_a_machine_s_page_shows_its_last_24_hours as machine_key
import test_key_config_money as money_key
import test_key_features_screen as features_key
import test_key_one_highlight as one_highlight
from test_key_one_highlight import click, lit_rows, point, starts

COLOUR = {"COLORTERM": "truecolor"}
CLOCK = re.compile(r"\d\d:\d\d")        # the header's clock, telling the minute


def unclocked(lines):
    """`lines` with the digits of the header's clock blanked, every look kept."""
    told = {at for found in CLOCK.finditer(plain(lines[0])) for at in range(*found.span())}
    return [[(" " if at in told else char, look) for at, (char, look) in enumerate(lines[0])],
            *lines[1:]]


class _PointerChecks:
    rest = one_highlight.OneHighlight.rest
    calm = one_highlight.OneHighlight.calm
    row = one_highlight.OneHighlight.row

    def check_ignored(self, active, targets, check_unchanged):
        """Assert each `(name, col, row)` in `targets` behaves as a blank line of the page:
        moving from `active` `(col, row)` (which lights) onto it yields the exact same screen,
        colours and all, as the pointer on the blank line above the key line; clicking it
        changes nothing on the screen or in `check_unchanged`."""
        first = self.calm(lambda shown: any("esc back" in plain(line) for line in shown))
        back = self.row(first, "esc back")
        keys_row = back[1]
        blank_row = keys_row - 1
        self.assertEqual(plain(first[blank_row - 1]).strip(), "")
        self.term.type(point(*active))
        self.calm(lambda shown: active[1] in lit_rows(shown))
        self.term.type(point(1, blank_row))
        blank = self.calm(lambda shown: not starts(shown, "›") and not lit_rows(shown))
        for name, col, row in targets:
            with self.subTest(name):
                self.term.type(point(*active))
                self.calm(lambda shown, r=active[1]: r in lit_rows(shown))
                self.term.type(point(col, row))
                hovered = self.calm(lambda shown: not starts(shown, "›") and not lit_rows(shown))
                self.assertEqual(unclocked(hovered), unclocked(blank))
                # click alone first, so any change to the screen is caught before moving away
                self.term.type(click(col, row))
                clicked = self.calm(lambda shown: not starts(shown, "›") and not lit_rows(shown))
                self.assertEqual(unclocked(clicked), unclocked(blank))
                check_unchanged()
                # move to `esc back` so we know the click was read, then re-verify state
                self.term.type(point(*back))
                self.calm(lambda shown: list(lit_rows(shown)) == [keys_row])
                check_unchanged()


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MoneyPointer(_PointerChecks, unittest.TestCase):
    setUp = money_key.ConfigMoney.setUp
    plans = money_key.ConfigMoney.plans

    def money(self, value, env=COLOUR, lit="›"):
        return money_key.ConfigMoney.money(self, value, env=env, lit=lit)

    def test_money_non_acting_rows_ignore_pointer_and_click(self):
        self.plans({"anthropic": {"default": "pro"}, "openai": {"default": None}})
        shown = self.calm(lambda s: starts(s, "› Currency")
                          and any("In all" in plain(line) for line in s)
                          and any("plan not read yet" in plain(line) for line in s))
        saved = (self.home.path / ".agentkit" / "config.toml").read_bytes()
        active = self.row(shown, "VAT")
        unread_label = self.row(shown, "OpenAI")
        unread_value = self.row(shown, "plan not read yet")
        in_all = self.row(shown, "In all")
        self.check_ignored(
            active,
            [("plan not read yet (label)", unread_label[0] + 2, unread_label[1]),
             ("plan not read yet (value)", unread_value[0] + 2, unread_value[1]),
             ("In all", in_all[0] + 2, in_all[1])],
            lambda: self.assertEqual((self.home.path / ".agentkit" / "config.toml").read_bytes(),
                                     saved),
        )


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MachinePointer(_PointerChecks, unittest.TestCase):
    setUp = machine_key.AMachinesPageShowsItsLast24Hours.setUp

    def test_machine_non_acting_rows_ignore_pointer_and_click(self):
        self.term = Terminal(self.home, size=(120, 40), env=COLOUR)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        for wait, keys in (("esc leave", ("c",)),
                           (lambda s: "agentkit · config " in s and "Machines" in s, ("Down",) * 5),
                           ("› Machines", ("Enter",)),
                           ("config · machines", ("Enter",))):
            self.term.wait(wait)
            self.term.keys(*keys)
        shown = self.calm(lambda s: any("config · machines · this one" in plain(line) for line in s)
                          and starts(s, "› builds and reviews")
                          and any("last 7 days" in plain(line) for line in s))
        saved = self.config.read_bytes()
        active = self.row(shown, "builds and reviews")
        targets = []
        for label in ("short of first", "sessions at once", "last 24 hours", "last 7 days"):
            col, row = self.row(shown, label)
            targets.append((label, col + 2, row))
        self.check_ignored(
            active,
            targets,
            lambda: self.assertEqual(self.config.read_bytes(), saved),
        )


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class FeaturesPointer(_PointerChecks, unittest.TestCase):
    setUpClass = classmethod(features_key.FeaturesScreen.setUpClass.__func__)
    setUp = features_key.FeaturesScreen.setUp
    calls = features_key.FeaturesScreen.calls
    menu = features_key.FeaturesScreen.menu
    switches = features_key.FeaturesScreen.switches
    leave = features_key.FeaturesScreen.leave

    def test_locked_switch_ignores_pointer_click_and_names_no_space_key(self):
        self.term, _ = self.switches(**COLOUR)
        shown = self.calm(lambda s: starts(s, "› Dark mode")
                          and any("Locked" in plain(line) for line in s))
        dark_col, dark_row = self.row(shown, "Dark mode")
        dark_you = plain(shown[dark_row - 1]).index("○", dark_col) + 1
        locked_col, locked_row = self.row(shown, "Locked")
        locked_line = plain(shown[locked_row - 1])
        dash_col = locked_line.index("—", locked_col) + 1
        everyone_col = locked_line.index("○", dash_col) + 1
        saved = (self.home.path / "acme-features" / "features.json").read_bytes()
        config_toml = self.home.path / ".agentkit" / "config.toml"
        saved_config = config_toml.read_bytes() if config_toml.exists() else None

        def unchanged():
            self.assertEqual([call for call in self.calls() if call != ["list"]], [])
            self.assertEqual((self.home.path / "acme-features" / "features.json").read_bytes(),
                             saved)
            self.assertEqual(config_toml.read_bytes() if config_toml.exists() else None,
                             saved_config)

        self.check_ignored(
            (dark_you, dark_row),
            [("Locked —", dash_col, locked_row)],
            unchanged,
        )
        # the switchable `everyone` cell on the same row still lights under the pointer
        self.term.type(point(everyone_col, locked_row))
        lit = self.calm(lambda s: starts(s, "› Locked")
                        and everyone_col in lit_rows(s).get(locked_row, []))
        keys_row = self.row(lit, "esc back")[1]
        self.assertIn("␣ mark", plain(lit[keys_row - 1]))
        # with the keys on `—`, the key line names no `␣`, and Space does nothing
        self.term.keys("Left")
        on_dash = self.calm(lambda s: starts(s, "› Locked")
                            and dash_col in lit_rows(s).get(locked_row, []))
        self.assertNotIn("␣", plain(on_dash[keys_row - 1]))
        self.term.keys("Space", "Right")
        back_on = self.calm(lambda s: starts(s, "› Locked")
                            and everyone_col in lit_rows(s).get(locked_row, []))
        self.assertIn("␣ mark", plain(back_on[keys_row - 1]))
        unchanged()
        self.leave(self.term, "3 hidden features")


if __name__ == "__main__":
    unittest.main()
