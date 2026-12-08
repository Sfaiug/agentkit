"""On a tinted terminal the border follows the terminal's colour, as the highlight does.

The owner, 7 Dec 2026, asked whether borders, the header's rule and a meter's empty part keep the
palette's exact grey there or follow the terminal: "do as you recommend", which was to follow.
On a terminal of the theme's own background the border is the palette's exactly; on Nord,
Dracula and Solarized it stands from the terminal's colour at least as the palette's stands
from its own background, where the palette's grey itself would all but vanish.
"""

from contextlib import redirect_stdout
import io
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, orch, reads, terminal, warm
from agentkit.themes import BLACK, KEPT, ROLES, WHITE


class BordersFollowATintedTerminal(unittest.TestCase):
    def test_the_border_is_the_palettes_on_its_own_background_and_follows_a_tinted_one(self):
        for theme in (BLACK, WHITE):
            own, grey = ROLES["background"][theme], ROLES["border"][theme]
            self.assertEqual(reads.look(own, theme)["border"], grey)
        grey = ROLES["border"][BLACK]
        stands = reads.contrast(grey, ROLES["background"][BLACK])
        for tinted in ("2e3440", "282a36", "002b36"):
            with self.subTest(terminal=tinted):
                border = reads.look(tinted, BLACK)["border"]
                self.assertGreaterEqual(reads.contrast(border, tinted), stands)
                self.assertLess(reads.contrast(grey, tinted), stands)

    def test_kept_tinted_background_reaches_seat_bars_listings_and_tmux_options(self):
        for word, shade, tinted in (("dark", BLACK, "2e3440"), ("dark", BLACK, "282a36"),
                                    ("dark", BLACK, "002b36"), ("light", WHITE, "fdf6e3")):
            wanted = reads.look(tinted, shade)
            with self.subTest(terminal=tinted), TemporaryDirectory() as tmp:
                state = Path(tmp)
                (state / KEPT).write_text(f"{word} {tinted}\n")
                with patch.object(config, "STATE", state), \
                        patch.object(terminal, "THEME", None), \
                        patch.object(terminal, "LOOK", None), \
                        patch.object(terminal, "colour_depth", return_value=24):
                    options = orch.look_options()
                    self.assertEqual(options["pane-border-style"], f"fg=#{wanted['border']}")
                    self.assertEqual(options["display-panes-colour"], f"#{wanted['border']}")
                    self.assertEqual(options["mode-style"],
                                     f"fg=#{wanted['text']},bg=#{wanted['selection']}")
                    self.assertEqual(options["copy-mode-match-style"], f"bg=#{wanted['selection']}")
                    self.assertEqual(options["menu-selected-style"], f"bg=#{wanted['selection']}")
                    self.assertIn(f"#[fg=#{wanted['border']}]", terminal.share_line(0, 4, tmux=True))
                    self.assertIn(terminal.ink(wanted["border"]), terminal.share_line(0, 4))
                # pinned screen theme stays on its theme while tmux keeps reading the kept look
                with patch.object(config, "STATE", state), \
                        patch.object(terminal, "THEME", WHITE if shade == BLACK else BLACK), \
                        patch.object(terminal, "LOOK", None):
                    self.assertEqual(terminal.colour("border"),
                                     ROLES["border"][WHITE if shade == BLACK else BLACK])
                    self.assertEqual(terminal.colour("border", tmux=True), wanted["border"])

    def test_unreadable_missing_or_mismatched_kept_answer_falls_back_to_its_theme(self):
        for kept, shade in ((None, BLACK), ("dark\n", BLACK), ("light\n", WHITE),
                            ("light 808080\n", WHITE), ("dark ffffff\n", BLACK)):
            with self.subTest(kept=kept), TemporaryDirectory() as tmp:
                state = Path(tmp)
                if kept is not None:
                    (state / KEPT).write_text(kept)
                with patch.object(config, "STATE", state), \
                        patch.object(terminal, "THEME", None), \
                        patch.object(terminal, "LOOK", None):
                    border, selection = ROLES["border"][shade], ROLES["selection"][shade]
                    options = orch.look_options()
                    self.assertEqual(options["pane-border-style"], f"fg=#{border}")
                    self.assertEqual(options["copy-mode-match-style"], f"bg=#{selection}")
                    self.assertIn(f"#[fg=#{border}]", terminal.share_line(0, 4, tmux=True))

    def test_restart_drops_handed_frame_when_kept_tint_changes_and_keeps_it_when_same(self):
        def restart(first, after, change_before_hand_on=False, reply=b"", popup=False):
            with TemporaryDirectory() as tmp, patch.object(config, "STATE", Path(tmp)), \
                    patch.object(terminal, "_ask", return_value=reply), \
                    patch.object(terminal, "colour_depth", return_value=24), \
                    patch.object(terminal, "_POPUP", popup), \
                    patch.dict(os.environ, {terminal.FEATURES_ENV: "",
                                            terminal.BACKGROUND_ENV: ""}):
                terminal._keep(*first)
                terminal.sense()
                read, write = os.pipe()
                try:
                    with patch.object(terminal, "_TAKEN", SimpleNamespace(again=(read, write))), \
                            patch.object(terminal, "_UP", []), redirect_stdout(io.StringIO()):
                        terminal.show([terminal.rule_line(8)], {})
                        if change_before_hand_on:
                            terminal._keep(*after)
                        handed = terminal.hand_on()
                finally:
                    os.close(read)
                    os.close(write)
                self.assertIn(terminal.FRAME, handed)
                if not change_before_hand_on:
                    terminal._keep(*after)
                captured = io.StringIO()
                with patch.dict(os.environ, handed), \
                        redirect_stdout(terminal._Screen(captured)):
                    terminal.sense()
                return captured.getvalue()

        # changing the kept tint (before or after hand_on, with no reply or an unrecognized one)
        # drops the stale frame
        self.assertEqual(restart((BLACK, "000000"), (BLACK, "2e3440")), "")
        self.assertEqual(restart((BLACK, "000000"), (BLACK, "2e3440"),
                                 change_before_hand_on=True), "")
        self.assertEqual(restart((BLACK, "000000"), (BLACK, "2e3440"), reply=b"#2e3440"), "")
        self.assertEqual(restart((BLACK, "000000"), (WHITE, "ffffff"), reply=b"#2e3440",
                                 popup=True), "")
        # keeping the same tint restores the frame immediately with that tint's border
        nord = reads.look("2e3440", BLACK)["border"]
        self.assertIn(terminal.ink(nord), restart((BLACK, "2e3440"), (BLACK, "2e3440")))

    def test_restart_keeps_a_pre_update_frame_whose_osc11_answer_matches(self):
        answer = b"rgb:2e2e/3434/4040"
        with TemporaryDirectory() as tmp, patch.object(config, "STATE", Path(tmp)), \
                patch.object(terminal, "_ask", return_value=answer), \
                patch.object(terminal, "colour_depth", return_value=24), \
                patch.dict(os.environ, {terminal.FEATURES_ENV: ""}):
            terminal.sense()
            row = terminal.rule_line(8)
            header = f"{terminal.width()} {terminal.height()} {answer.decode()}"
            frame = warm.cross(terminal.FRAME, f"{header}\n{row}".encode())
            captured = io.StringIO()
            with patch.dict(os.environ, frame), redirect_stdout(terminal._Screen(captured)):
                terminal.sense()
            self.assertIn(terminal.ink(terminal.colour("border")), captured.getvalue())


if __name__ == "__main__":
    unittest.main()
