"""A clean split accounts for every reported cost, even when pieces share a label."""

import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import (config, gitcall, landing_history, orch, record, suite_maintenance, suite_times,
                      verification_delta, verification_patterns)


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

    def observe(self, tree, report, command="acme suite"):
        """The maintenance answer for `tree`, whose own suite is `acme suite`."""
        with patch.object(config, "STATE", self.root), \
                patch.object(suite_maintenance.gitcall, "declared_at", return_value="acme suite"), \
                patch.object(suite_maintenance.gitcall, "repository_ids",
                             return_value=("123456789abc", "0123456789ab")), \
                patch.object(suite_maintenance, "expensive", return_value=[]):
            return suite_maintenance.observation(self.root, tree, {command: report})

    def snapshot(self):
        return (self.root / "verification-times-0123456789ab.json").read_bytes()

    def test_a_clean_split_replaces_its_repositorys_one_cost_snapshot(self):
        cost = self.inventory("PASS  tests/café.py (5s)\nPASS  shared\x1b[31m (0.1s)\n",
                              "PASS  shared\x1b[31m (3.4s)\nPASS  b (0s)\n")
        self.assertEqual(self.observe("1" * 40, cost)["pieces"], 2)
        raw = self.snapshot()
        self.assertEqual(raw, json.dumps(
            {"v": 1, "repository_id": "0123456789ab", "tree": "1" * 40,
             "suite": hashlib.sha256(b"acme suite").hexdigest(), "pieces": 2,
             "single": {"tests/café.py": 5.0, "b": 0.0}, "shared": {"shared\x1b[31m": [2, 3.5]}},
            ensure_ascii=False, separators=(",", ":")).encode())
        self.assertEqual(stat.S_IMODE((self.root / "verification-times-0123456789ab.json")
                                      .stat().st_mode), 0o600)
        self.assertIsNone(self.observe("2" * 40, cost, command="another suite"))
        self.assertEqual(self.snapshot(), raw)
        self.observe("3" * 40, self.inventory("PASS  c (1s)\n", "PASS  d (2s)\n"))
        self.assertEqual(json.loads(self.snapshot())["tree"], "3" * 40)
        self.assertEqual(json.loads(self.snapshot())["shared"], {})

    def test_an_oversize_or_unusable_split_leaves_the_last_snapshot_whole(self):
        self.observe("1" * 40, ({"x": 1.0}, {}, 1.0, 2))
        # The longest label, escapes and wide characters included, whose snapshot is exactly
        # LIMIT bytes.
        room, unit = 1 + verification_delta.LIMIT - len(self.snapshot()), '"\\é∑😀x\x1b\n'
        fits = unit * (room // 22) + "x" * (room % 22)
        self.observe("2" * 40, ({fits: 1.0}, {}, 1.0, 2))
        self.assertEqual(len(raw := self.snapshot()), verification_delta.LIMIT)
        # With one shared label, as many labels as a pattern may name.
        many = {str(n): 0.0 for n in range(verification_patterns.MAX_TESTS - 1)}
        for label, report in (("bytes", ({fits + "x": 1.0}, {}, 1.0, 2)),
                              ("characters", ({"x" * verification_delta.LIMIT: 1.0}, {}, 1.0, 2)),
                              ("labels", ({"y": 1.0, **many}, {"x": (2, 1.0)}, 2.0, 2)),
                              ("not UTF-8", ({"\ud800": 1.0}, {}, 1.0, 2)),
                              ("NUL", ({}, {"a\x00": (2, 1.0)}, 1.0, 2)),
                              ("U+FFFD", ({"a\ufffd": 1.0}, {}, 1.0, 2)),
                              ("not a number", ({"x": float("nan")}, {}, 1.0, 2)),
                              ("negative", ({}, {"x": (2, -2.0)}, 1.0, 2)),
                              ("more than every piece", ({}, {"x": (3, 2.0)}, 2.0, 2)),
                              ("no seconds", ({}, {"x": [2]}, 1.0, 2)),
                              ("not a pair", ({}, {"x": {2: 1, 1: 2}}, 1.0, 2)),
                              ("not text", ({1: 1.0}, {}, 1.0, 2)),
                              ("single and shared", ({"x": 1.0}, {"x": (2, 1.0)}, 2.0, 2))):
            with self.subTest(label), patch.object(json.JSONEncoder, "iterencode", autospec=True,
                                                   side_effect=json.JSONEncoder.iterencode) as made:
                self.assertEqual(self.observe("3" * 40, report)["pieces"], 2)
                self.assertEqual(self.snapshot(), raw)
                made.assert_not_called()
        self.observe("4" * 40, (many, {"x": (2, 1.0)}, 1.0, 2))
        self.assertEqual(json.loads(self.snapshot())["tree"], "4" * 40)

    def test_a_failed_write_keeps_the_last_snapshot_but_a_stop_still_stops(self):
        self.observe("1" * 40, ({"x": 1.0}, {}, 1.0, 2))
        raw = self.snapshot()
        with patch.object(os, "replace", side_effect=OSError):
            self.assertEqual(self.observe("2" * 40, ({"y": 1.0}, {}, 1.0, 2))["pieces"], 2)
        self.assertEqual(self.snapshot(), raw)
        self.assertEqual([path.name for path in self.root.glob("verification-times-*")],
                         ["verification-times-0123456789ab.json"])
        with patch.object(orch, "replace_file", side_effect=record.StopRequested), \
                self.assertRaises(record.StopRequested):
            self.observe("2" * 40, ({"y": 1.0}, {}, 1.0, 2))

    def costs(self, tree="1" * 40, commands=("acme suite",)):
        """What a forecast of `commands` against `tree` reads of the snapshot."""
        with patch.object(config, "STATE", self.root), \
                patch.object(suite_maintenance.gitcall, "repository_ids",
                             return_value=("123456789abc", "0123456789ab")):
            return landing_history._split(self.root, tree, commands)

    def test_only_the_exact_split_of_the_one_planned_command_tells_its_shared_spend(self):
        self.observe("1" * 40, ({"a": 1.0}, {"b": (2, 3.5)}, 4.5, 2))
        raw, path = self.snapshot(), self.root / "verification-times-0123456789ab.json"
        with patch.object(config, "read_regular", wraps=config.read_regular) as read:
            self.assertEqual(self.costs(), (hashlib.sha256(raw).hexdigest(), {"b": 3.5}))
        read.assert_called_once_with(path, verification_delta.LIMIT + 1)
        for tree, commands in (("2" * 40, ("acme suite",)), ("1" * 40, ("another suite",)),
                               ("1" * 40, ("acme suite",) * 2), ("1" * 40, ())):
            with self.subTest(tree=tree, commands=commands):
                self.assertIsNone(self.costs(tree, commands))
        body = json.loads(raw)
        changes = (("another repository", {"repository_id": "123456789abc"}), ("version", {"v": 2}),
                   ("version as a float", {"v": 1.0}), ("version as true", {"v": True}),
                   ("extra key", {"extra": 1}), ("single and shared", {"single": {"a": 1.0, "b": 1.0}}),
                   ("one piece", {"pieces": 1}), ("count of one", {"shared": {"b": [1, 3.5]}}),
                   ("more than every piece", {"shared": {"b": [3, 3.5]}}),
                   ("count as a float", {"shared": {"b": [2.0, 3.5]}}),
                   ("not a pair", {"shared": {"b": [2, 3.5, 1]}}), ("object", {"shared": {"b": {"2": 3.5}}}),
                   ("negative", {"single": {"a": -1.0}}), ("NaN", {"shared": {"b": [2, float("nan")]}}),
                   ("infinite", {"single": {"a": float("inf")}}), ("ambiguous", {"shared": {"./b": [2, 3.5]}}),
                   ("a case", {"single": {"a::x": 1.0}}), ("Git's own", {"single": {"c/.GiT/x": 1.0}}),
                   ("two lines", {"shared": {"b": [2, 3.5], "c\u2028d": [2, 1]}}), ("blank", {"single": {" ": 1}}),
                   ("too long", {"single": {"é" * (landing_history._TEST_BYTES // 2 + 1): 1}}),
                   ("no shared label", {"shared": {}}))
        texts = [(label, json.dumps({**body, **change}).encode()) for label, change in changes]
        texts += [("duplicate key", raw.replace(b'"v":1,', b'"v":1,"v":1,')),
                  ("missing key", json.dumps({k: v for k, v in body.items() if k != "single"}).encode()),
                  ("not UTF-8", raw.replace(b'"a"', b'"\xff"')),
                  ("negative single", raw.replace(b'"a":1.0', b'"a":-1e-400')),
                  ("negative shared", raw.replace(b'3.5]', b'-1e-400]'))]
        for label, text in texts:
            with self.subTest(label):
                self.assertNotEqual(text, raw)
                path.write_bytes(text)
                self.assertIsNone(self.costs())
        path.write_bytes(raw)
        with patch.object(verification_delta, "LIMIT", len(raw)):
            self.assertIsNotNone(self.costs())
            path.write_bytes(raw + b" ")
            self.assertIsNone(self.costs())
        path.write_bytes(raw)
        with patch.object(verification_patterns, "MAX_TESTS", 1):
            self.assertIsNone(self.costs())
        for stop in (record.StopRequested, gitcall.Stopped):
            with self.subTest(stop=stop), patch.object(config, "read_regular", side_effect=stop), \
                    self.assertRaises(stop):
                self.costs()
        path.unlink()
        self.assertIsNone(self.costs())
        os.mkfifo(path)
        self.assertIsNone(self.costs())

    def test_a_sample_spends_every_share_of_a_label_it_already_prices(self):
        prices = {"direct": 2, "near": 15, "rule": 2, "other": 25}
        impact = {"related": ["near", "rule", "other"], "patterns": ["rule", "other"]}
        delta = {"names": ["direct"], "unpriced": ["new"]}
        # Neither a new file nor a label the forecast has no price for takes one from the split.
        split = "f" * 64, {"rule": 195, "near": 1, "new": 99, "gone": 1}
        names, panel = landing_history._sample(delta, impact, prices, split)
        self.assertEqual(names, ("direct", "new", "near", "other"))
        self.assertEqual(panel, {"files": sorted(hashlib.sha256(name.encode()).hexdigest() for name in names),
                                 "known_seconds": 42, "split_hint": "f" * 64})
        self.assertIsNone(landing_history._sample(delta, impact, prices, ("f" * 64, {"direct": 61})))


if __name__ == "__main__":
    unittest.main()
