"""`models` on a seat's row opens that seat's table of models and nothing else."""

import unittest

import test_menu_keys as pty
from agentkit import menu, seat_options
from test_menu_lit_row_options import LitRow
from test_pages_turn import RIGHT

MODELS = pty.DOWN + RIGHT * seat_options.ALONG.index("models") + pty.ENTER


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
