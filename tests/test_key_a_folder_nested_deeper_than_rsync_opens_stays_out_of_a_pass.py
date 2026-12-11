"""`ak standby ALIAS` leaves out of its copy each folder more than 512 folders below ak's wt on the
home, with all in it, as rsync's sender opens none 1024 or more below a transfer's root, and the
pass ends well: a checkout's ordinary file crosses, and what lies 512 below crosses too.
Black-box, through tests/fixtures/twohomes.py.
"""

import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import boxable
from fixtures.twohomes import Machines

WT = ".agentkit/wt/20261116-0900-fix-api/"      # 1 below wt, so its nth folder down lies n+1
CEILING = 512
CHAIN = 1100        # as deep as a test stopped before it cleaned up left one, past rsync's 1024


@unittest.skipUnless(boxable(), "no bwrap able to build a machine here")
class AFolderNestedDeeperThanRsyncOpensStaysOut(unittest.TestCase):
    def setUp(self):
        machines = Machines("acme-mini", "acme-vm")
        self.addCleanup(machines.close)
        self.home, self.here = machines
        self.here.client_of(self.home)

    def test_the_pass_ends_well_and_copies_the_chain_down_to_the_ceiling(self):
        home, here = self.home, self.here
        home.write(f"{WT}main.py", "print('fix')\n")
        folder = home.path / WT
        for _ in range(CHAIN):      # os.makedirs and shutil.rmtree recurse past Python's limit
            folder /= "d"
            os.mkdir(folder)
            self.addCleanup(os.rmdir, folder)     # the deepest first
        done = here.ak("standby", home.name)
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual((here.path / WT / "main.py").read_bytes(), b"print('fix')\n")
        at_ceiling = here.path / WT / Path(*["d"] * (CEILING - 1))
        self.assertTrue(at_ceiling.is_dir())
        self.assertFalse(os.path.lexists(at_ceiling / "d"))


if __name__ == "__main__":
    unittest.main()
