"""A clean split accounts for every reported cost, even when pieces share a label."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import suite_times


class DeliveryPieceInventory(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def inventory(self, *pieces):
        paths = []
        for index, piece in enumerate(pieces):
            path = self.root / str(index)
            path.write_bytes(piece if isinstance(piece, bytes) else piece.encode())
            paths.append(path)
        return suite_times.inventory(iter(paths))

    def test_only_a_label_seen_once_has_a_single_measurement(self):
        self.assertEqual(self.inventory(
            suite_times.passed("tests/smoke.sh", 1.5) + "\n"
            "PASS  tests/café.py::α (0s)\nPASS  shared (2s)\n",
            "",
            "PASS  tests/smoke.sh (0.0s)\r\nPASS  tests/café.py::β (0.03125s)\r\n",
            "PASS  shared (2s)\nPASS  tests/smoke.sh (3.25s)\n"),
            ({"tests/café.py::α": 0, "tests/café.py::β": 0.03125},
             {"tests/smoke.sh": (3, 4.75), "shared": (2, 4)}, 8.78125, 4))

    def test_a_split_can_have_only_repeated_labels(self):
        self.assertEqual(self.inventory("PASS  check (0s)\n", "PASS  check (1s)\n"),
                         ({}, {"check": (2, 1)}, 1, 2))

    def test_total_rounds_once_across_pieces(self):
        big = 2 ** 53
        self.assertEqual(self.inventory(f"PASS  a ({big}s)\nPASS  b (1s)\n", "PASS  c (1s)\n"),
                         ({"a": big, "b": 1, "c": 1}, {}, big + 2, 2))

    def test_a_complete_line_can_fill_the_read_buffer(self):
        name = "x" * (suite_times.LINE - len("PASS   (1s)\n"))
        self.assertEqual(self.inventory(f"PASS  {name} (1s)\n", ""), ({name: 1}, {}, 1, 2))

    def test_only_the_exact_timed_prefix_starts_a_report(self):
        self.assertEqual(self.inventory(
            " PASS  a (9s)\nPASS b (9s)\nPASS   c (9s)\nPASS  d\t(9s)\n"
            "PASS  e  (9s)\nPASS  12 an ordinary check (offline)\nPASS  two words (9s)\n"
            "PASS  ordinary output without a newline",
            "PASS  real (1.234567s)\n"), ({"real": 1.234567}, {}, 1.234567, 2))

    def test_a_second_report_in_one_piece_invalidates_the_split(self):
        for first in ("PASS  other (1s)\n", "PASS  check (1s)\n"):
            with self.subTest(first=first):
                self.assertIsNone(self.inventory(first, "PASS  check (0s)\nPASS  check (2s)\n"))

    def test_no_partial_inventory_on_bad_input(self):
        for bad in ("PASS  x (", "PASS  x (1s)", "PASS  x (1s)\r", "PASS  x (1s) \n",
                    "PASS  x (1s) extra\n", "PASS  x (offline)\n", "PASS  x (-1s)\n",
                    "PASS  x (1e3s)\n", "PASS  x (nans)\n", "PASS  x (1.s)\n",
                    "PASS  a\x00b (1s)\n", "PASS  a\ufffdb (1s)\n", b"PASS  \xff (1s)\n",
                    b"noise \xff\n", "x" * suite_times.LINE + "PASS  x (1s)\n",
                    "PASS  x (" + "9" * 400 + "s)\n"):
            with self.subTest(bad=bad):
                self.assertIsNone(self.inventory("PASS  good (1s)\n", bad))

    def test_even_finite_times_can_overflow_together(self):
        huge = "1" + "0" * 308
        for name in ("a", "b"):
            with self.subTest(name=name):
                self.assertIsNone(self.inventory(f"PASS  a ({huge}s)\n",
                                                 f"PASS  {name} ({huge}s)\n"))

    def test_need_two_readable_pieces_and_a_positive_total(self):
        self.assertIsNone(self.inventory())
        good = self.root / "good"
        good.write_text("PASS  x (1s)\n")
        self.assertIsNone(suite_times.inventory([good]))
        self.assertIsNone(suite_times.inventory([good, self.root / "missing"]))
        self.assertIsNone(self.inventory("", "no reports\n"))
        self.assertIsNone(self.inventory("PASS  x (0s)\n", ""))

    def test_error_listing_pieces_after_two_good_logs_invalidates_the_split(self):
        def paths():
            for name in ("a", "b"):
                path = self.root / name
                path.write_text(f"PASS  {name} (1s)\n")
                yield path
            raise OSError

        self.assertIsNone(suite_times.inventory(paths()))


if __name__ == "__main__":
    unittest.main()
