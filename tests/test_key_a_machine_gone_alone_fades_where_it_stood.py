"""A machine gone alone from an open `c` → Machines page fades out where it stood in
`motion.LEAVES`, then the page without it is drawn as it is: the header does not write itself out
again, and the rows that stay are written at their resting colours from their first write.  Two
machines taken at once, or one taken while another machine's page is over Machines, as a row
that stays changes, while ak is suspended by ^Z, or while it is stopped and its pane shrinks and
grows back to the size it was drawn at, land at once.  The owner, 24 Nov 2026: "a removed row
fades out and a new one comes up, on every list"; 6 Dec 2026: "A single change animates and a
batch lands at once ... It works the same way on every list."

Black-box: `AK_BIN` in a true-colour terminal on a held `AK_MOTION_CLOCK`, with every write read
from tmux's `pipe-pane`, on the home and machines of
tests/test_key_a_machine_added_comes_up_by_itself.py, judging the fade as
tests/test_key_a_feature_gone_alone_fades_where_it_stood.py does and resting draws with
tests/test_key_several_rows_at_once_land_at_once.py's `LandsAtOnce`.
"""

import os
from pathlib import Path
import signal
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import AK, REAL_TMUX
from fixtures.aklooks import plain, settled
import test_key_a_feature_gone_alone_fades_where_it_stood as feature_gone
import test_key_a_machine_added_comes_up_by_itself as machine_added
import test_key_a_machine_just_added_comes_up as machines
from test_key_c_pages_come_up import HEADER
from test_key_several_rows_at_once_land_at_once import LandsAtOnce

added = machines.added
FIRST = machine_added.FIRST
SECOND, SECOND_LABEL = machine_added.SECOND, machine_added.SECOND_LABEL
LEAVES = feature_gone.LEAVES
CSI, UPDATE = feature_gone.CSI, feature_gone.UPDATE
# ak run as a shell with job control runs it, a process group of its own in the terminal's
# foreground, where ^Z stops it: in the group of the pane's shell, orphaned, the kernel drops it
JOB = """import os, signal, sys
os.setpgid(0, 0)
signal.signal(signal.SIGTTOU, signal.SIG_IGN)   # what a group taking the foreground is sent
os.tcsetpgrp(0, os.getpgrp())
signal.signal(signal.SIGTTOU, signal.SIG_DFL)
os.execv(sys.argv[1], sys.argv[1:])
"""


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMachineGoneAloneFadesWhereItStood(LandsAtOnce, unittest.TestCase):
    add, leave = added.AMachineIsAdded.add, added.AMachineIsAdded.leave
    when = machines.AMachineJustAddedComesUp.when
    _fading = feature_gone.AFeatureGoneAloneFadesWhereItStood._fading
    _assert_faded = feature_gone.AFeatureGoneAloneFadesWhereItStood._assert_faded

    def setUp(self):
        def job(home, *args, **kw):
            return self.piped(home, "-c", JOB, AK, *args, program=sys.executable, **kw)
        with mock.patch.object(added, "Terminal", job):
            added.AMachineIsAdded.setUp(self)
        for address, label in ((FIRST, FIRST), (SECOND, SECOND_LABEL)):
            self.add(address, f"{label} {added.SIZE}")
        self.hold()
        self.when(lambda rows: all(
            ink != back
            for ink, back in map(machines.inked, rows[machines.row_of(rows, SECOND_LABEL)])))
        self.before = settled(self.term, machines.LIT)
        row = self.before[machines.row_of(self.before, SECOND_LABEL)]
        ink = machines.inked(row[plain(row).index(SECOND_LABEL)])[0]
        self.inks(SECOND_LABEL, 0, lambda found: found[-1] == ink)
        self.since = self.raw.stat().st_size

    def test_one_machine_gone_alone_fades_where_it_stood_then_draws_at_rest(self):
        home = machines.row_of(self.before, "this one")
        first = machines.row_of(self.before, FIRST)
        second = machines.row_of(self.before, SECOND_LABEL)
        add_row = machines.row_of(self.before, added.ADD)
        screen_back = machines.inked(self.before[home][0])[1]

        akconfig.write(self.home, ["fable"], extra=f'[machines."{SECOND}"]\n')
        began = self.now
        self.term.keys("z")
        self.term.wait(lambda screen: self._fading(self.raw, FIRST, "this one", self.since)
                       or FIRST not in screen)
        self.assertTrue(self._fading(self.raw, FIRST, "this one", self.since),
                        "removed machine never faded out")

        self.at(began + LEAVES / 2)
        mid = self.when(lambda rows: len(rows) > first and rows[first] != self.before[first])
        self._assert_faded(mid[first], self.before[first], screen_back)
        for row in (home, second, add_row):
            self.assertEqual(mid[row], self.before[row])

        self.at(began + LEAVES + 0.05)
        after = settled(self.term, lambda screen: "this one" in screen
                        and SECOND_LABEL in screen and FIRST not in screen)
        self.assertEqual(machines.row_of(after, SECOND_LABEL), first)
        self.assertEqual(machines.row_of(after, added.ADD), add_row - 1)
        self.assertEqual(after[home], self.before[home])
        self.assertEqual(machine_added.timeless(after)[0], machine_added.timeless(self.before)[0])
        self.landed(self.since, SECOND_LABEL, added.ADD)
        for update in UPDATE.findall(self.raw.read_bytes()[self.since:].decode("utf-8", "replace")):
            for found in HEADER.finditer(CSI.sub("", update)):
                self.assertEqual(found[1], " · config · machines", found[0])
        self.leave()

    def test_two_machines_gone_at_once_land_at_once(self):
        akconfig.write(self.home, ["fable"])
        self.term.keys("z")
        self.term.wait(lambda screen: "this one" in screen and machines.LIT in screen
                       and FIRST not in screen and SECOND_LABEL not in screen)
        self.landed(self.since, added.ADD)
        out = CSI.sub("", self.raw.read_bytes()[self.since:].decode("utf-8", "replace"))
        self.assertNotIn(FIRST, out)
        self.assertNotIn(SECOND_LABEL, out)
        self.leave()

    def test_a_machine_gone_while_another_page_is_over_machines_lands_at_once(self):
        self.term.keys("Up", "Enter")       # open SECOND's page over Machines
        self.term.wait("builds and reviews")
        self.at(self.now + machines.PAST)
        self.term.wait(f"config · machines · {SECOND_LABEL}")
        self.inks(f"config · machines · {SECOND_LABEL}", self.since)
        since = self.raw.stat().st_size

        akconfig.write(self.home, ["fable"], extra=f'[machines."{SECOND}"]\n')
        self.term.keys("Escape")            # back to Machines: FIRST went while its page was away
        self.term.wait(lambda screen: "config · machines" in screen
                       and f"config · machines · {SECOND_LABEL}" not in screen
                       and SECOND_LABEL in screen and FIRST not in screen)
        self.landed(since, "this one", SECOND_LABEL, added.ADD)
        self.assertNotIn(FIRST,
                         CSI.sub("", self.raw.read_bytes()[since:].decode("utf-8", "replace")))
        self.leave()

    def test_a_removal_that_changes_a_surviving_row_lands_at_once(self):
        one, other = "acme@node.example", "acme@node.other"
        akconfig.write(self.home, ["fable"], extra=f'[machines."{one}"]\n[machines."{other}"]\n')
        self.term.keys("z")
        self.term.wait(lambda screen: one in screen and other in screen)
        self.inks(other, self.since)
        since = self.raw.stat().st_size

        akconfig.write(self.home, ["fable"], extra=f'[machines."{other}"]\n')
        self.term.keys("z")
        self.term.wait(lambda screen: one not in screen and other not in screen
                       and "node" in screen)
        self.landed(since, "node")
        self.assertNotIn(one, CSI.sub("", self.raw.read_bytes()[since:].decode("utf-8", "replace")))
        self.leave()

    def test_a_machine_gone_while_suspended_lands_at_once(self):
        self.gone_while_stopped(signal.SIGTSTP)

    def test_a_machine_gone_while_stopped_and_resized_back_lands_at_once(self):
        self.gone_while_stopped(signal.SIGSTOP, (28, 4))

    def gone_while_stopped(self, stop, *sizes):
        """FIRST taken while ak, at rest, is stopped by `stop`, its pane taken through `sizes` and
        back to the size it was drawn at: once continued, Machines lands at once without it."""
        self.at_rest()
        pid = self.term.program()
        os.kill(pid, stop)
        try:
            deadline = time.monotonic() + 30
            while Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "T":
                self.assertLess(time.monotonic(), deadline, "ak never stopped")
                time.sleep(0.05)
            pane = os.open(f"/proc/{pid}/fd/0", os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
            try:
                for size in (*sizes, tuple(os.get_terminal_size(pane))) if sizes else ():
                    self.term.resize(*size)
                    while os.get_terminal_size(pane) != size:
                        self.assertLess(time.monotonic(), deadline, f"never came to {size}")
                        time.sleep(0.05)
            finally:
                os.close(pane)
            akconfig.write(self.home, ["fable"], extra=f'[machines."{SECOND}"]\n')
        finally:
            os.kill(pid, signal.SIGCONT)
        self.term.wait(lambda screen: "config · machines" in screen and machines.LIT in screen
                       and SECOND_LABEL in screen and FIRST not in screen)
        self.landed(self.since, "this one", SECOND_LABEL, added.ADD)
        self.assertNotIn(FIRST,
                         CSI.sub("", self.raw.read_bytes()[self.since:].decode("utf-8", "replace")))
        self.leave()

    def at_rest(self):
        """ak waiting on a key with nothing moving, as a page left alone does: a key past every
        motion, and past when ak writes every row again, draws the page whole.  A wake there
        leaves the page's clock as it was (a wait for a frame forgets it), so only the fade's own
        look at the terminal keeps it from fading a row over a screen no longer up."""
        since = self.raw.stat().st_size
        self.at(self.now + machines.PAST)
        self.term.keys("z")
        self.inks("this one", since)
        self.since = self.raw.stat().st_size


if __name__ == "__main__":
    unittest.main(verbosity=2)
