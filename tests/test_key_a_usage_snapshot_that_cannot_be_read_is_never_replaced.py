"""A usage snapshot that cannot be read is never replaced by a writer (`usage._write`).

Temporary HOME of tests/fixtures/akbin.py; each call runs `usage.answered` in a child python3.
"""

import json
from pathlib import Path
import stat
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import Home, REPO

NOW, WEEK = 1_800_000_000.0, 604800
EMPTY = {"fetched_at": 0.0, "providers": {}}
ANSWER = ("import sys; sys.path.insert(0, sys.argv[1]); from agentkit import config, usage; "
          "usage.answered(config.load(), 'beta', None, 'two', float(sys.argv[2]))")
SNAPSHOT = {"fetched_at": NOW, "providers": {"acme": {
    "provider": "acme",
    "meters": [{"name": "weekly_all", "used": 40, "resets_at": NOW + WEEK / 2,
                "window_secs": WEEK}],
    "exhausted_until": NOW + 3600, "exhausted_at": NOW - 60,
    "exhausted_meters": [["weekly_all", None]],
}}}


class AUsageSnapshotThatCannotBeReadIsNeverReplaced(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        akconfig.write(self.home, {"one": {"harness": "fake", "provider": "acme"},
                                   "two": {"harness": "fake", "provider": "beta"}})
        self.cache = self.home.path / ".agentkit/state/usage.json"

    def answer(self):
        return self.home.run(sys.executable, "-c", ANSWER, str(REPO), repr(NOW + 10))

    def assert_writes_empty(self):
        done = self.answer()
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual(json.loads(self.cache.read_text()), EMPTY)

    def test_a_mode_0200_snapshot_keeps_its_meters_and_parking_mark(self):
        before = json.dumps(SNAPSHOT).encode()
        self.cache.write_bytes(before)
        self.cache.chmod(0o200)
        self.addCleanup(lambda: self.cache.exists() and self.cache.chmod(0o600))
        try:
            self.cache.read_bytes()
        except PermissionError:
            pass
        else:
            self.skipTest("process can read a file of mode 0200")
        done = self.answer()
        self.assertNotEqual(done.code, 0, done.out + done.err)
        self.assertIn("PermissionError", done.err)
        self.assertEqual(stat.S_IMODE(self.cache.stat().st_mode), 0o200)
        self.cache.chmod(0o600)
        self.assertEqual(self.cache.read_bytes(), before)

    def test_no_snapshot_leaves_one_as_today(self):
        self.assertFalse(self.cache.exists())
        self.assert_writes_empty()

    def test_a_file_that_is_no_snapshot_is_replaced_as_today(self):
        for bad in (b"not json", b"\xff\xfe", b'{"fetched_at": 1.0}'):
            with self.subTest(bad=bad):
                self.cache.write_bytes(bad)
                self.assert_writes_empty()


if __name__ == "__main__":
    unittest.main()
