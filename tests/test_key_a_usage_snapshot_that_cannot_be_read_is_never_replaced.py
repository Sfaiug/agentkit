"""A usage snapshot that cannot be read is never replaced (`usage._write`), in a child python3."""

import json, stat, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import Home, REPO

NOW, WEEK, EMPTY = 1_800_000_000.0, 604800, {"fetched_at": 0.0, "providers": {}}
ANSWER = ("import sys; sys.path.insert(0, sys.argv[1]); from agentkit import config, usage; "
          "usage.answered(config.load(), 'beta', None, 'two', float(sys.argv[2]))")
SNAPSHOT = json.dumps({"fetched_at": NOW, "providers": {"acme": {
    "provider": "acme", "exhausted_until": NOW + 3600, "exhausted_at": NOW - 60,
    "exhausted_meters": [["weekly_all", None]],
    "meters": [{"name": "weekly_all", "used": 40, "resets_at": NOW + WEEK / 2,
                "window_secs": WEEK}],
}}}).encode()


class AUsageSnapshotThatCannotBeReadIsNeverReplaced(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        akconfig.write(self.home, {"one": {"harness": "fake", "provider": "acme"},
                                   "two": {"harness": "fake", "provider": "beta"}})
        self.cache = self.home.path / ".agentkit/state/usage.json"

    def answer(self):
        return self.home.run(sys.executable, "-c", ANSWER, str(REPO), repr(NOW + 10))

    def test_a_mode_0200_snapshot_keeps_its_meters_and_parking_mark(self):
        self.cache.write_bytes(SNAPSHOT)
        self.cache.chmod(0o200)
        self.addCleanup(lambda: self.cache.exists() and self.cache.chmod(0o600))
        try:
            self.cache.read_bytes()
        except PermissionError:
            pass
        else:
            self.skipTest("process can read a file of mode 0200")
        done = self.answer()
        self.assertTrue(done.code and "PermissionError" in done.err, done.out + done.err)
        self.assertEqual(stat.S_IMODE(self.cache.stat().st_mode), 0o200)
        self.cache.chmod(0o600)
        self.assertEqual(self.cache.read_bytes(), SNAPSHOT)

    def test_missing_or_non_snapshot_is_replaced_as_today(self):
        for raw in (None, b"not json", b"\xff\xfe", b'{"fetched_at": 1.0}'):
            self.cache.unlink(missing_ok=True) if raw is None else self.cache.write_bytes(raw)
            done = self.answer()
            self.assertEqual((done.code, json.loads(self.cache.read_text())),
                             (0, EMPTY), done.out + done.err)


if __name__ == "__main__":
    unittest.main()
