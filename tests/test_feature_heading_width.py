"""Feature headings stay on one terminal row, including their highlight."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import menu, terminal


class FeatureHeadingWidth(unittest.TestCase):
    def test_count_gives_way_when_it_cannot_fit_beside_the_name(self):
        project = {"name": "acme", "switches": [{}] * 23}
        for width, expected in ((20, "acme"), (22, "acme"),
                                (23, "… 23 hidden features"),
                                (40, "acme 23 hidden features")):
            with self.subTest(width=width), patch.object(terminal, "utf8", return_value=True):
                self.assertEqual(terminal.plain(menu.v5o_header(project, width)), expected)

    def test_a_lit_heading_moves_nothing_and_its_count_ends_whole_on_the_edge(self):
        for depth in (0, 24):
            with patch.object(terminal, "colour_depth", return_value=depth):
                for name in ("acme", "acme-long-project-name", "界面", "acme\u0301"):
                    for hidden in (0, 1, 23, 1234):
                        project = {"name": name, "switches": [{}] * hidden}
                        count = f"{hidden} hidden feature{'' if hidden == 1 else 's'}"
                        for width in (*range(2, 41), 100, 170):
                            with self.subTest(depth=depth, name=name, hidden=hidden, width=width), \
                                    patch.object(terminal, "width", return_value=width):
                                rest, lit = (menu.v5o_header(project, width, at) for at in (False, True))
                                line = terminal.highlight(lit, mark=False)
                                self.assertLessEqual(terminal.cells(line), terminal.layout_width(width))
                                plain = terminal.plain(rest, spaced=True)
                                # its mark stands after its name, and nothing moves for it
                                self.assertEqual(terminal.plain(lit, spaced=True).replace(
                                    f" {terminal.plain(terminal.here())}", "  ").rstrip(), plain)
                                if "hidden" in plain:
                                    self.assertEqual(terminal.cells(plain), terminal.layout_width(width))
                                    self.assertTrue(plain.endswith("  " + count), plain)
                                    self.assertTrue(plain[:-len(count)].strip(), plain)


if __name__ == "__main__":
    unittest.main()
