"""`models` on the lit row opens that seat's own models, and Esc comes back to the row."""

import unittest

import test_menu_keys as pty
from agentkit import seat_options
from test_menu_lit_row_options import LitRow
from test_pages_turn import RIGHT


class ModelsOption(LitRow):
    def test_it_changes_that_seats_models_alone(self):
        self.open()
        self.menu.send(pty.DOWN + RIGHT * seat_options.ALONG.index("models") + pty.ENTER)
        lines = self.menu.frame(lambda lines: "esc back" in lines[-1], tip="esc back")
        self.assertIn("  For  seat-02", [line.rstrip() for line in lines])
        others = self.record("seat-01")["workers"]
        self.assertNotIn("fable", others)
        self.menu.send(RIGHT + b" ")            # its first model builds from here on
        self.menu.until(lambda _: "fable" in self.record("seat-02")["workers"], "the seat's mark")
        self.assertEqual(self.record("seat-01")["workers"], others)
        page = len(self.menu.text())
        self.menu.send(pty.ESC)
        self.lit("seat-02", "models", "⏎ open", after=page)
        self.assertNotIn("<opened", self.menu.text())


if __name__ == "__main__":
    unittest.main()
