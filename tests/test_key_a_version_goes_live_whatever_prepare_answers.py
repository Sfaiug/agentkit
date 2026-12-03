"""A version of ak goes live whatever its `install.sh --prepare` answers.

The tick ran each version's `install.sh --prepare` where it was checked out, and put it live only
once that passed: a step that built Go's ak, which Python's needs no build for, and the Go port
ended.  Black-box: tests/fixtures/akinstall.py's Home, as tests/test_key_update_ff.py builds it,
one new commit on origin holding an install.sh that exits 2 on --prepare and otherwise notes in
HOME/ran the commit HOME/agentkit holds as it runs.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import BOXED, Home, rerun_boxed
from fixtures.akinstall import Install

INSTALL = """#!/bin/sh
[ "$1" != --prepare ] || exit 2
echo "install $(git -C "$HOME/agentkit" rev-parse HEAD)" >>"$HOME/ran"
"""


@unittest.skipUnless(BOXED, "no bwrap able to box the test here")
class AVersionGoesLiveWhateverPrepareAnswers(unittest.TestCase):
    def test_a_version_whose_prepare_exits_2_goes_live_and_its_install_runs_once(self):
        with Home() as home:
            akconfig.write(home, ["opus"])
            install = Install(home)
            (install.seed / "install.sh").write_text(INSTALL)
            tip = install._push("a prepare that exits 2")
            done = home.run(install.ak, "watch")
            self.assertEqual(done.code, 0, done.err)
            self.assertEqual(install.head(), tip)
            self.assertEqual((home.path / "ran").read_text().splitlines(), [f"install {tip}"])


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()
