"""A selected list needs at most one complete timing per request, and no other, in the raw log."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import suite_times


class DeliverySelectedInventory(unittest.TestCase):
    def setUp(self):
        self.log = Path(self.enterContext(tempfile.TemporaryDirectory())) / "command.log"

    def selected(self, output, *names):
        self.log.write_bytes(output if isinstance(output, bytes) else output.encode())
        return suite_times.selected(self.log, iter(names))

    def test_exact_ids_in_any_order_with_progress_and_mixed_terminators(self):
        self.assertEqual(self.selected(
            "PASS  12 an ordinary check (offline)\nPASS  two words (9s)\n"
            "PASS  café::α (0s)\r\nPASS  λ#1 (1.234567s)\nPASS  café::β (2s)\r\n"
            "PASS  ordinary output without a newline", "λ#1", "café::β", "café::α"),
            {"café::α": 0, "λ#1": 1.234567, "café::β": 2})

    def test_only_what_follows_the_offset_counts(self):
        before = "PASS  a (9s)\nPASS  other (1s)\nPASS  cut"
        self.log.write_text(before + "PASS  a (2s)\n")
        self.assertEqual(suite_times.selected(self.log, ["a"], len(before)), {"a": 2})
        self.assertIsNone(suite_times.selected(self.log, ["a"]))

    def test_a_long_progress_line_hides_no_report_beside_it(self):
        long = "." * 42000
        self.assertEqual(self.selected(f"{long}\nPASS  a (2s)\n", "a"), {"a": 2})
        for bad in (f"PASS  a (2s)\n{long}", f"PASS  a (2s)\nPASS  {long}\n",
                    f"{long}PASS  a (2s)\n"):
            with self.subTest(bad=bad[:20]):
                self.assertIsNone(self.selected(bad, "a"))

    def test_every_report_must_be_of_its_own_request(self):
        a, b = "PASS  a (1s)\n", "PASS  b (2s)\n"
        self.assertIsNone(self.selected(""))
        self.assertIsNone(self.selected(a))
        self.assertIsNone(self.selected("", "a"))
        self.assertIsNone(self.selected(a, "a", "a"))
        self.assertIsNone(self.selected(a, "A"))
        self.assertIsNone(self.selected(a, "b", "c"))
        self.assertIsNone(self.selected(a + b, "a"))
        self.assertIsNone(self.selected(a + b + a, "a", "b"))

    def test_a_request_without_a_report_has_no_time(self):
        self.assertEqual(self.selected("PASS  a (1s)\n", "b", "a", "c"), {"a": 1, "b": None, "c": None})

    def test_total_must_be_positive_and_finite(self):
        self.assertIsNone(self.selected("PASS  a (0s)\n", "a"))
        self.assertIsNone(self.selected("PASS  a (" + "9" * 400 + "s)\n", "a"))
        huge = "1" + "0" * 308
        self.assertIsNone(self.selected(f"PASS  a ({huge}s)\nPASS  b ({huge}s)\n", "a", "b"))

    def test_line_limit_counts_bytes_including_the_terminator(self):
        name = "α" * ((suite_times.LINE - len("PASS   (1s)\n")) // 2)
        self.assertEqual(self.selected(f"PASS  {name} (1s)\n", name), {name: 1})
        self.assertIsNone(self.selected(f"PASS  {name} (1s)\r\n", name))

    def test_read_error_after_the_last_requested_report(self):
        lines = suite_times._lines

        def interrupted(path, offset=0):
            yield from lines(path, offset)
            raise OSError

        with patch.object(suite_times, "_lines", interrupted):
            self.assertIsNone(self.selected("PASS  a (1s)\n", "a"))

    def test_no_partial_result_on_bad_evidence(self):
        self.assertIsNone(suite_times.selected(self.log, ["a"]))
        for bad in (b"PASS  x (", b"PASS  x (offline)\n", b"PASS  x (1e3s)\n",
                    b"PASS  x (1s) extra\n", b"noise \xff\n", b"x" * suite_times.LINE):
            with self.subTest(bad=bad):
                self.assertIsNone(self.selected(b"PASS  a (1s)\n" + bad, "a"))
        for ending in ("", "\r", " \n", "\r\r\n"):
            with self.subTest(ending=ending):
                self.assertIsNone(self.selected("PASS  a (1s)" + ending, "a"))
        for name in ("a\0b", "a\ufffdb"):
            with self.subTest(name=name):
                self.assertIsNone(self.selected(f"PASS  {name} (1s)\n", name))


if __name__ == "__main__":
    unittest.main()
