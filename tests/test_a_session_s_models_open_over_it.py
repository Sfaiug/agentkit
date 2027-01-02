"""`models` on a session's bar opens that session's table of models over it, in a box right above
the bar, and on the main screen a seat's row opens that table and nothing else.

The owner, 25 Dec 2026: "I like the pop-up for the models".  The box is the page the menu opens
(`show_config` of the session) with no header, rule or key line: its name and `esc close` on its
first line.  What its page holds till it closes is kept however it closes.  Black-box: `AK_BIN`
from outside through tests/fixtures/akbin.py, on a tmux server of its own; it fails against
`/bin/false`.
"""

import errno
import json
import re
import sys
import time
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_a_session_is_stopped_from_its_own_bar as bar
import test_menu_keys as pty
from agentkit import menu, seat_options, terminal
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, SOCKET, Home, boxable
from fixtures.aklooks import look, looks
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_menu_lit_row_options import LitRow
from test_pages_turn import RIGHT

MODELS = pty.DOWN + RIGHT * seat_options.ALONG.index("models") + pty.ENTER
LONG = "acme-monthly-billing-report"
ROWS = ["┌" + "─" * 110 + "┐",
        "│night-charts             orchestrates                 builds                       "
        "reviews         esc close  │", "│Claude Code" + " " * 99 + "│", "└" + "─" * 110 + "┘"]
# Opus builds only once Astra cannot: one effort, held like its orchestrator's till the box closes
BUILDERS = {"workers": ["astra"], "continue_with": {"workers": ["opus"]}}
HELD = {"opus": {"effort": "max", "exec_effort": "max", "review_effort": "xhigh"},
        "astra": {"effort": "xhigh"}}
BUILDS = {**HELD, "opus": {"effort": "xhigh", "exec_effort": "max"}}    # what needs no restart


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ModelsOpenOverIt(unittest.TestCase):
    click = bar.ASessionIsStoppedFromItsOwnBar.click

    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, ["opus", "fable", "astra"])
        home.metered("anthropic")       # the box draws none
        Seat(home, "night-charts", screen="claude-working-pane.txt", record=BUILDERS)
        for told in ("LINES 24", "COLUMNS 80", "NO_COLOR 1", "LC_ALL C"):   # none its client's
            home.tmux("set-environment", "-g", *told.split())
        self.assertEqual(home.tick().code, 0)

    def boxed(self, columns=120, rows=24, name="night-charts", **record):
        """The terminal of a client of `name`, its box open."""
        if name != "night-charts":      # one the tick has not dressed
            Seat(self.home, name, screen="claude-working-pane.txt", record={**BUILDERS, **record})
            self.assertEqual(self.home.ak("orch", "why", name).code, 0)
        term = Terminal(self.home, "-T", "RGB", "-L", SOCKET, "attach-session", "-t", f"={name}:",
                        size=(columns, rows), program=REAL_TMUX)
        term.wait(lambda screen: screen.rstrip().endswith("menu"), bound=60)
        self.click(term, "models", rows)
        term.wait("esc close" if rows > 3 else "› Opus", bound=60)
        return term

    def step(self, term, name="night-charts"):
        """Opus's efforts to orchestrate and to build picked in their lists, which its page holds
        till it closes: both on its row, no list open."""
        term.keys("Right", "Space", "Down")
        term.wait("○ max")
        term.keys("Space", "Enter", "Right", "Right", "Enter", "Down", "Space", "Escape")
        term.wait(lambda screen: re.search("› Opus 5.5 .*● max .*▒ max", screen)
                  and screen.count("┌") < 2)
        self.assertEqual(self.efforts(name, 0), {})

    def efforts(self, name="night-charts", bound=600):
        """`name`'s efforts, once no box of it is left running."""
        for _ in range(bound):
            if self.home.run("pgrep", "-f", f"box {name} .*{self.home.path}").code:
                break
            time.sleep(0.1)
        return self.record(name).get("efforts", {})

    def record(self, name="night-charts"):
        return json.loads((self.home.path / f".agentkit/state/session-{name}.json").read_text())

    def test_it_stands_over_the_session_above_the_bar_and_esc_keeps_what_it_held(self):
        term = self.boxed()
        lines = term.wait("6 Astra").splitlines()
        self.assertEqual([lines[at][3:115] for at in (8, 9, 10, 21)], ROWS)
        ink = look(looks(term.screen(colours=True)), "esc", on="esc close")
        self.assertTrue([part for part in ink if part.startswith("38;2;")], ink)
        self.click(term, "stop", 24)        # the bar rests while it is open
        time.sleep(0.5)
        self.assertEqual(term.screen().splitlines()[-1].rstrip()[-len(bar.BUTTONS):], bar.BUTTONS)
        self.step(term)
        term.keys("Escape")
        term.wait(lambda screen: "esc close" not in screen)
        self.assertEqual(self.efforts(), HELD)

    def test_esc_close_is_a_click_away_on_a_page_that_scrolls_says_why_or_has_a_list_open(self):
        term = self.boxed(rows=7)
        failing = self.home.path / ".agentkit/state/session-night-charts.tmp"
        failing.mkdir()
        term.keys("Right", "Right", "Space")
        self.assertIn("esc close", term.wait("Is a directory").splitlines()[0])
        failing.rmdir()
        term.keys("Right", "Enter", "Down", "Space")
        term.wait("│ ● max")
        self.click(term, "esc close", 1)
        self.assertEqual(self.efforts(), BUILDS)

    def test_it_counts_the_models_it_has_no_room_for(self):
        """The owner, 23 Dec 2026: "what if the model selection is too large and does not fit on
        the screen.  How is that handeled"."""
        self.boxed(rows=7).wait("  ↓ 1 more")

    def test_on_six_rows_it_has_its_new_name_the_model_and_the_question_a_click_answers(self):
        term = self.boxed(40, 6, "seat-01", unnamed=True)
        self.assertEqual(self.home.ak("orch", "rename", "--auto", "seat-01", LONG).code, 0)
        term.keys("Down", "Down", "Down")
        lines = term.wait(lambda screen: LONG + "  esc close" in screen and "› Fable" in screen)
        self.assertEqual(lines.splitlines()[1:4],
                         ["› Fable 5.1", "    orchestrates   ○", "  ↑ 1 more  ↓ 2 more"])
        term.keys("Space")
        lines = term.wait("× Switch").splitlines()
        self.assertEqual(lines[:4], [f"  Move {LONG} to", "  Fable 5.1?", "› ✓ Keep", "  × Switch"])
        self.click(term, "× Switch", 4)
        term.wait(lambda screen: "› Fable 5.1" in screen and "    orchestrates   ●" in screen, bound=90)

    def test_its_terminal_resized_or_closed_or_its_session_ended_keeps_what_it_held(self):
        for name, close in {
                LONG: lambda term: term.resize(120, 30),
                "south-maps": lambda _: self.home.tmux("kill-session", "-t", "=south-maps:"),
                "night-charts": lambda _: self.home.tmux("kill-server", server=SERVER)}.items():
            term = self.boxed(name=name)
            if name == LONG:    # wider than the models' names: whole, over the headings
                self.assertRegex(term.screen(), f"│{name} +esc close  │.*\n.*│ +orchestrates ")
            self.step(term, name)
            close(term)
            # one whose session ended has no orchestrator left to run at it
            self.assertEqual(self.efforts(name), BUILDS if name == "south-maps" else HELD)

    def test_it_takes_no_line_for_a_border_that_leaves_under_twelve_and_shows_what_a_key_acts_on(self):
        self.assertIn("esc close", self.boxed(rows=14).screen().splitlines()[0])
        term = self.boxed(80, 3)
        self.assertRegex(term.screen().splitlines()[0], "^› Opus 5.5 .* ▒ xhigh")
        self.step(term)     # its new value on that row

    def test_it_opens_over_no_other_session_and_closes_no_other_box(self):
        Seat(self.home, "south-maps", screen="claude-working-pane.txt")
        self.assertEqual(self.home.tick().code, 0)
        term = Terminal(self.home, "-L", SOCKET, "attach-session", "-t", "=night-charts:",
                        size=(120, 24), program=REAL_TMUX)
        at = term.wait("models").splitlines()[-1].index("models") + 1
        term.type(f"\033[<0;{at};24M\033[<0;{at};24m\x02\033[B")      # left before the box is up
        term.wait("working         south-maps")
        time.sleep(3)
        self.assertNotIn("esc close", term.screen())
        tty = self.home.tmux("list-clients", "-F", "#{client_tty}").out.strip()
        self.home.ak("orch", "box", "south-maps", tty, "1", "200", "8", "1", "1")    # too wide: refused
        self.home.tmux("bind-key", "v", "display-popup", "echo a draft; cat")
        term.keys("C-b", "v")
        term.wait("a draft")
        term.resize(120, 30)
        time.sleep(1)
        self.assertIn("a draft", term.screen())

    def test_the_end_of_its_keys_asks_nothing_and_keeps_what_needs_no_restart(self):
        manifest = fakeadapter.install(self.home, claude="pass", codex="pass")["claude"].manifest
        manifest.write_text(manifest.read_text().replace("[switch]", "[no_switch]"))
        self.home.tmux("set-environment", "-g", "AGENTKIT_ADAPTER_DIR", self.home.env["AGENTKIT_ADAPTER_DIR"])
        term = self.boxed()
        self.step(term)
        term.keys("Down", "Down", "Down", "Enter", "Down", "Space")
        term.wait(lambda screen: "│ ■ xhigh" in screen and "│ ■ max" in screen)
        term.keys("Escape")
        term.wait("■ xhigh, max")       # Astra builds at each effort ticked
        term.keys("C-d")
        term.wait(lambda screen: "esc close" not in screen and "┌" not in screen)
        self.assertEqual(self.efforts(), BUILDS)
        self.assertEqual(self.record()["role_choices"], {"executor": {"astra": ["xhigh", "max"]}})


class TerminalGone(unittest.TestCase):
    def test_it_is_the_end_of_its_keys_and_takes_no_frame(self):
        gone = Mock(side_effect=OSError(errno.EIO, "gone"))
        with patch.object(terminal.os, "read", gone), patch.object(
                terminal.sys, "stdout", Mock(flush=gone)):
            terminal.over("\033[1;1H·")
            self.assertEqual((terminal._key(0).name, gone.call_count), ("eof", 2))


class TableAlone(LitRow):
    def test_its_last_model_is_its_last_row(self):
        self.open()
        self.menu.send(MODELS)
        lines = [line.rstrip() for line in self.menu.frame(
            lambda lines: "agentkit · seat-02 · models " in lines[0], tip="esc back")]
        self.assertRegex(lines[-3], "^  .* ○ .* □ .* [□—]$")
        self.assertEqual((lines[-2], lines[-1][-8:]), ("", "esc back"))
        for row in (*menu.CONFIG_ROWS, "Version", "For"):
            self.assertFalse([line for line in lines if line.startswith(f"  {row}  ")], row)

    def test_a_name_too_long_for_40_columns_is_cut_and_never_dropped(self):
        self.open(("seat-01", "acme-billing-api"), cols=40)
        self.menu.send(MODELS)
        self.menu.frame(lambda lines: lines[0].startswith("agentkit · acme-billing-… · models "),
                        tip="esc back")


if __name__ == "__main__":
    unittest.main()
