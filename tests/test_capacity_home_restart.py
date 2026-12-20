"""A firing of the tick, `ak watch`, on a home back from a restart, whose lease it reads as its own
under a stamp of the boot before already 10 minutes old, reads its swap back at once: where the
origin then holds the value it made, that stamp goes and the firing goes on as any.  A swap the
origin refused, one whose answer was lost, and one the origin took and undid leave that stamp, so
the firing pauses, and the next, the origin mended, goes on.  On the boot that made the stamp, a
swap taken still pauses at 10 minutes; a restarted firing that reads nothing pauses, and the first
that reads goes on.

Black-box, as tests/test_key_home_freezes_without_its_lease.py: each case's home made its values
at minutes 0 and 3 of `acme-boot-1` (`Firings.home`) and fires from minute 15, of `acme-boot-2`
unless a case says otherwise.  What came back is a firing's exit, the freezer's file, whether the
tick's lock file is there after, the lease on the origin and the values the home keeps.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import boxable
from test_key_ak_lease_creates_a_lease import REF, made
from test_key_client_answers_steady import at
from test_key_home_freezes_without_its_lease import Firings, named, now


def back(minute):
    """AK_NOW `minute` into the case on the boot after the restart."""
    return at(minute, boot="acme-boot-2")


def kept(line):
    """The ref under refs/made/ named for the stamp `line`."""
    return "refs/made/" + line.replace(" ", "_")


@unittest.skipUnless(boxable(), "no bwrap able to build a machine here")
class AHomeBackFromARestart(Firings, unittest.TestCase):
    def restarted(self):
        """A home's machines, the home, and the values its firings at minutes 0 and 3 made, the
        second the lease on the origin."""
        machines = self.machines()
        return machines, machines[0], *self.home(machines[0])

    def goes_on(self, home, line):
        """A firing of `home` at `line` that goes on as any, the origin's lease the value it made,
        returned."""
        self.runs(home, line)
        swapped = made(home).get(kept(line))
        self.assertEqual(home.install.refs(), {REF: swapped})
        return swapped

    def test_the_first_firing_after_a_restart_reads_its_swap_back_and_goes_on(self):
        _, home, _, _ = self.restarted()
        swapped = self.goes_on(home, back(15))
        self.assertEqual(made(home), {kept(back(15)): swapped})

    def test_a_swap_refused_lost_or_undone_keeps_the_old_stamp_and_pauses(self):
        for how in ("refused", "lost", "undone"):
            with self.subTest(how=how):
                machines, home, _, anew = self.restarted()
                hook = home.install.bare / "hooks" / ("pre-receive" if how == "refused" else
                                                      "post-receive")
                if how == "lost":
                    machines.break_remote("lost")
                else:   # undone: taken, its exit 0, and the value before put back after
                    hook.write_text("#!/bin/sh\n" + ("exit 1\n" if how == "refused" else
                                                     f"git update-ref {REF} {anew}\n"))
                    hook.chmod(0o755)
                self.paused(home, back(15))
                swapped = made(home).get(kept(back(15)))
                self.assertNotIn(swapped, (None, anew))
                self.assertEqual(made(home), {named(3): anew, kept(back(15)): swapped})
                self.assertEqual(home.install.refs(), {REF: swapped if how == "lost" else anew})
                machines.mend_remote()
                hook.unlink(missing_ok=True)
                self.goes_on(home, back(18))

    def test_on_the_boot_that_made_it_a_swap_taken_still_pauses_at_10_minutes(self):
        _, home, _, anew = self.restarted()
        self.paused(home, now(15))
        swapped = made(home).get(named(15))
        self.assertEqual(home.install.refs(), {REF: swapped})
        self.assertEqual(made(home), {named(3): anew, named(15): swapped})
        self.goes_on(home, now(18))

    def test_a_restarted_firing_that_reads_nothing_pauses_and_the_first_that_reads_goes_on(self):
        machines, home, created, anew = self.restarted()
        machines.break_remote("unreachable")
        self.paused(home, back(15))
        self.assertEqual(made(home), {named(0): created, named(3): anew})
        machines.mend_remote()
        swapped = self.goes_on(home, back(18))
        self.assertEqual(made(home), {kept(back(18)): swapped})


if __name__ == "__main__":
    unittest.main()
