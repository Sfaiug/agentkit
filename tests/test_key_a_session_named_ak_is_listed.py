"""A tmux session named `_ak` on ak's own server is a session like any other: running a harness
it is a seat with no models, and a new seat may take the name.  Nothing reserves it since the Go
port, which kept a hidden control session of that name there, ended.  Black-box, as
tests/test_key_orch_list_skips.py is.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from test_key_orch_list_skips import by_hand, harness, rows


class ASessionNamedAk(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)

    @unittest.skipUnless(REAL_TMUX, "no tmux installed")
    def test_running_a_harness_it_is_listed_as_a_seat_with_no_models(self):
        by_hand(self.home, "_ak", *harness(self.home))
        done = self.home.ak("orch", "list")
        self.assertEqual(done.code, 0, done.err)
        [row] = rows(done.out, "_ak")
        self.assertRegex(row, r"\s\?\s+\?\s")

    def test_a_new_seat_may_take_the_name(self):
        fakeadapter.install(self.home, claude="pass", codex="pass")
        akconfig.write(self.home, ["opus", "astra"])
        done = self.home.ak("orch", "_ak", "--model", "astra", "--dry-run")
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertRegex(done.out, r"(?m)^session _ak in .* \(new\)$")


if __name__ == "__main__":
    unittest.main()
