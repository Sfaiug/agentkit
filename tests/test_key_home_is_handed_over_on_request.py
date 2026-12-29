"""A home whose config.toml names its stand-in's host at its top, `home = "HOST"`, hands home over
to it while both are up: the stand-in's pass copies that line and tells the home `back`, so the
home's firings take no turn at ak's lease while the stand-in is steady, the stand-in takes the
lease and becomes home, and the old home, stepping down, becomes its client and is told `yes`.  A
line naming a third host, or a value that is no host, leaves the stand-in telling `yes`, as does
a config.toml it cannot read, such as a link to a named pipe there, which no pass waits on.
The stand-in takes no lease from a copy the home worked on after, whatever the config.toml its
failing passes copied says since: the home takes its lease again and carries on.  A home that stops
while it hands over loses its lease once it has asked the stand-in nothing for 10 minutes.

Black-box: the program `AK_BIN` names runs on the machines of tests/fixtures/twohomes.py, acme-mini
and acme-vm, walked as tests/test_key_home_goes_there_and_back.py walks them, acme-vm the home
first, acme-mini its client on one boot throughout.  What came back is exits, read undecoded, the
origin's refs, and files as bytes: records and the record of a server.
"""

import math
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import boxable
from test_key_home_freezes_without_its_lease import now
from test_key_home_goes_there_and_back import Walk
from test_key_standby_becomes_home import own_install
from test_key_still_home_becomes_client import KILL, SERVER

CONFIG = Path(".agentkit/config.toml")


@unittest.skipUnless(boxable(), "no bwrap able to build a machine here")
class AHomeIsHandedOverOnRequest(Walk, unittest.TestCase):
    boot = math.inf     # acme-mini boots no second time

    def pair(self, named):
        """acme-vm the home, its config.toml's top line `home = NAMED`, its firings at 0 and 3
        holding the lease, and acme-mini its client, whose first pass, started by hand at 4,
        keeps its row: acme-vm's records then."""
        machines = self.machines("acme-mini", "acme-vm",
                                 now={"acme-mini": now(0), "acme-vm": now(0)})
        self.mini, self.vm = mini, vm = machines
        for machine in machines:     # each installs itself as either, and steps down once
            own_install(machine)
            (machine.root / "cgroups" / KILL).write_bytes(b"")
        mini.client_of(vm)
        vm.write(CONFIG, f"home = {named}\n{(vm.path / CONFIG).read_text()}")
        self.held = []
        self.record(vm, "yes", "acme-mini")
        for minute in (0, 3):
            self.runs(vm, self.clock(vm, minute))
            self.swapped()
        self.clock(mini, 4)
        self.assertEqual(mini.ak("standby", "acme-vm", raw=True).code, 0)
        return self.records(vm)

    def test_the_stand_in_the_home_names_becomes_home_and_the_old_home_its_client(self):
        self.assertEqual(self.pair('"acme-mini"'), {"acme-mini": f"{now(4)}\nback\n".encode()})
        mini, vm = self.mini, self.vm

        # acme-mini's passes end well and it is steady: acme-vm's firings leave the lease as it
        # is, and stand still once their proof, the oldest value kept, of minute 0, is 10 minutes
        # old
        for minute in range(7, 25, 3):
            self.passes(mini, minute)
            self.assertEqual(self.says(mini, "--steady", minute), 0)
            self.stays()
            (self.runs if minute + 1 < 10 else self.paused)(vm, self.clock(vm, minute + 1))
            self.stays()

        # acme-mini's pass that has read the lease unchanged for 20 minutes, since its pass at 4,
        # sends its swap, and the pass after it makes it the home
        self.passes(mini, 25)
        self.swapped()
        self.assertEqual(self.says(mini, "--home", 25), 1)
        self.passes(mini, 28)
        self.assertEqual(self.says(mini, "--home", 28), 0)

        # acme-vm's next firing leaves it acme-mini's client, told `yes`, as its passes tell it
        self.paused(vm, self.clock(vm, 29))
        self.assertEqual((vm.path / SERVER).read_bytes(), b"acme-mini\n")
        self.assertEqual(self.records(mini), {"acme-vm": f"{now(29)}\nyes\n".encode()})
        self.copies(vm, mini, 31)
        self.assertEqual(self.records(mini), {"acme-vm": f"{now(31)}\nyes\n".encode()})

    def test_a_stand_in_whose_copy_the_home_worked_on_after_takes_no_lease(self):
        self.pair('"acme-mini"')
        mini, vm = self.mini, self.vm
        # unreadable there, so every pass after acme-mini's of minute 4 copies the rest and fails
        vm.write(".agentkit/acme", "x")
        (vm.path / ".agentkit/acme").chmod(0)
        for minute in range(7, 26, 3):
            if minute == 10:    # the pick is taken back, acme-vm's record saying `back` still
                (vm.path / CONFIG).write_text(
                    (vm.path / CONFIG).read_text().replace('home = "acme-mini"\n', ""))
            self.passes(mini, minute, code=1)
            self.stays()
            if minute < 25:
                (self.runs if minute + 1 < 10 else self.paused)(vm, self.clock(vm, minute + 1))
                self.stays()

        # its copy 20 minutes old, it is not steady: acme-vm takes its lease again and carries on
        self.assertEqual(self.says(mini, "--steady", 25), 1)
        self.paused(vm, self.clock(vm, 26))
        self.swapped()
        self.runs(vm, self.clock(vm, 29))
        self.swapped()

    def test_a_home_that_stops_while_it_hands_over_loses_its_lease(self):
        self.pair('"acme-mini"')
        mini, vm = self.mini, self.vm
        for minute in (8, 11, 14, 17):
            self.fire(vm, self.clock(vm, minute))
        self.stays()
        vm.silence()
        self.passes(mini, 26, code=1)
        self.stays()
        self.passes(mini, 27, code=1)
        self.swapped()

    def test_a_line_naming_a_third_host_or_no_host_leaves_the_stand_in_telling_yes(self):
        for named in ('"acme-pi"', '"acme mini"', "7"):
            with self.subTest(named=named):
                self.assertEqual(self.pair(named), {"acme-mini": f"{now(4)}\nyes\n".encode()})
        # acme-vm's config.toml a link to its own in /tmp, which on acme-mini is a named pipe:
        # acme-mini's pass reads no line there, without waiting for a writer
        mini, vm = self.mini, self.vm
        (vm.path / CONFIG).rename(vm.root / "tmp" / "config.toml")
        (vm.path / CONFIG).symlink_to("/tmp/config.toml")
        os.mkfifo(mini.root / "tmp" / "config.toml")
        self.passes(mini, 7)
        self.assertEqual(self.records(vm), {"acme-mini": f"{now(7)}\nyes\n".encode()})


if __name__ == "__main__":
    unittest.main()
