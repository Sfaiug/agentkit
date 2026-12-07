"""`ak standby ALIAS` neither sends nor deletes the menu's census of runs nor its journal, which
the home's menus write while a pass reads them: a stand-in keeps its own, or none, as the rest of
the home's state crosses.  Black-box, through tests/fixtures/twohomes.py."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import boxable
from fixtures.twohomes import Machines

CENSUS = (".agentkit/state/run-records.db", ".agentkit/state/run-records.db-journal")
STATE = ".agentkit/state/watch.json"     # the home's, which a pass copies


@unittest.skipUnless(boxable(), "no bwrap able to build a machine here")
class APassLeavesTheCensusOutOfTheCopy(unittest.TestCase):
    def test_a_stand_in_keeps_its_own_census_or_none(self):
        machines = Machines("acme-mini", "acme-vm")
        self.addCleanup(machines.close)
        home, here = machines
        here.client_of(home)
        # a harness whose conversations start in ak's state folder, which a pass copies with it
        here.write("agentkit/adapters/acme.toml", '[worker]\nsessions = ["~/.agentkit/state/{id}"]')
        for path in (STATE, *CENSUS):
            home.write(path, f"the home's {path}")
        own = {path: here.write(path, f"this machine's {path}").read_bytes() for path in CENSUS}
        for kept in (own, dict.fromkeys(CENSUS)):   # its own, then none once it deleted its own
            done = here.ak("standby", home.name)
            self.assertEqual(done.code, 0, done.out + done.err)
            after = here.tree()
            self.assertEqual({path: after.get(path) for path in CENSUS}, kept)
            self.assertEqual(after.get(STATE), home.tree()[STATE])
            for path in CENSUS:
                (here.path / path).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
