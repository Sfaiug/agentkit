"""Each tick sets the runs slice's MemoryHigh to ak's slice's ceiling less what the seats hold
and a margin, never under one run's cap, and sets nothing where no ceiling is set.

At the slice's MemoryMax every allocation in it reclaims first, so a seat waited 29 s to draw a
scroll behind the runs' memory (27 Oct 2026).  The seats are what the slice holds outside the
runs; the margin covers what they grew by since the last tick.

A tick can wait on a run that mark throttles, and then never sets it anew.  So a firing that finds
the tick's lock held raises a mark the runs hold more than and stall at, within what the seats'
margin and the host's reserve leave, waits for nothing, and is else the skipped tick of
tests/test_key_tick_lock_held.py.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py.  The tick
reads a fake cgroup tree (AK_CGROUP_ROOT, AK_CGROUP_FILE), the ceiling from a drop-in in the Home
and, where a test gives one, its own /proc/meminfo; its systemctl records each argv and whether
the lock both decisions take was held, and succeeds.  The busy tick is the test, holding its lock.
"""

from contextlib import ExitStack
import fcntl
import os
from pathlib import Path
import shlex
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import LOG, SOCKET, boxable, Home
from test_key_home_creates_a_lease import RECORDS

GB = 1024
STATE = ".agentkit/state"
TICK, TURN = f"{STATE}/watch.tick.lock", f"{STATE}/runs-memory.lock"
SERVICE = f"user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service"


class Slice:
    """ak's slice in a fake cgroup tree, its runs holding 3 G."""

    def __init__(self, home, ceiling):
        root = home.root / "cgroup"
        self.dir = root / SERVICE / "agentkit.slice" / f"{SOCKET}.slice"
        self.runs = self.dir / f"{SOCKET}-runs.slice"
        self.runs.mkdir(parents=True)
        (self.runs / "memory.current").write_text(str(3 * GB * 1024 ** 2))
        membership = home.root / "membership"
        membership.write_text(f"0::/{SERVICE}/app.slice/acme.service\n")
        home.env.update(AK_CGROUP_ROOT=str(root), AK_CGROUP_FILE=str(membership))
        if ceiling:
            home.write(f".config/systemd/user/{SOCKET}.slice.d/50-memory.conf",
                       f"[Slice]\nMemoryMax={ceiling}\n")
        config = home.path / ".agentkit" / "config.toml"     # no audit seat to open
        config.write_text(config.read_text() + "\n[audit]\non = false\n")
        home.fake("systemctl", LOG.format(python=shlex.quote(sys.executable),
                                          log=shlex.quote(str(home.log("systemctl"))))
                  + f'case $* in *MemoryHigh*) flock -n "$HOME/{TURN}" true && '
                    f'echo >>{shlex.quote(str(home.log("unlocked")))};; esac\nexit 0\n')

    def seats(self, mb):
        """The seats hold `mb`: the slice holds that beside its runs."""
        (self.dir / "memory.current").write_text(str((mb + 3 * GB) * 1024 ** 2))


class Busy(Slice):
    """A home whose tick another holds, as is history's lock, its runs stalled at a stale mark:
    20,000 MiB for the slice, 8,000 of it outside the runs, 7,000 when a tick last saved."""

    def __init__(self, home, ceiling="20000M"):
        super().__init__(home, ceiling)
        self.home, self.meminfo = home, home.root / "meminfo"
        home.write(TICK, "4242\n")
        self.reads()

    def reads(self, *, charged=8100, cache=0, high=8000, stalls=40, free=5200, total=16000,
              outside=8000, last=7000):
        """What the next firing reads, in MiB; None leaves that reading out."""
        for path, text in {
                self.dir / "memory.current": (outside + (charged or 0)) * 1024 ** 2,
                self.runs / "memory.current": charged and charged * 1024 ** 2,
                self.runs / "memory.stat": cache is not None and
                    f"anon 1\nactive_file {cache * 1024 ** 2}\ninactive_file 0\n",
                self.runs / "memory.high": high * 1024 ** 2 if isinstance(high, int) else high,
                self.runs / "memory.pressure": stalls is not None and
                    f"some avg10={stalls} avg60=0.00 avg300=0.00 total=1\n",
                self.meminfo: "".join(f"{name}: {mb * 1024} kB\n" for name, mb in
                                      (("MemTotal", total), ("MemAvailable", free)) if mb)}.items():
            path.write_text(str(text)) if text else path.unlink(missing_ok=True)
        self.saved = self.home.write(f"{STATE}/watch.json",
                                     {} if last is None else {"seats_mb": last}).read_text()

    def fire(self, *held, dry=False, **env):
        """One firing while the tick's, history's and the `held` locks are held: its result and
        each MemoryHigh it set.  It leaves the saved state as it was."""
        before, bind = len(highs(self.home)), ("--ro-bind", str(self.meminfo), "/proc/meminfo")
        with ExitStack() as locks:
            for name in (TICK, ".agentkit/history.lock", *held):
                fcntl.flock(locks.enter_context((self.home.path / name).open("a")), fcntl.LOCK_EX)
            done = (self.home.run(*self.home.box()[:-1], *bind, "--", self.home.program, "watch",
                                  "--dry-run", env=env) if dry else
                    self.home.tick(box=bind, env=env))
        assert (self.home.path / STATE / "watch.json").read_text() == self.saved
        return done, highs(self.home)[before:]


def highs(home):
    """Each MemoryHigh the ticks set on the runs slice, in MiB, oldest first."""
    return [int(argv[-1].removeprefix("MemoryHigh=").removesuffix("M"))
            for argv in home.calls("systemctl")
            if argv[:4] == ["--user", "set-property", "--runtime", f"{SOCKET}-runs.slice"]]


def ticked(home):
    done = home.tick()
    assert done.code == 0, done.out + done.err
    return highs(home)[-1]


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class RunsGiveWayToSeats(unittest.TestCase):
    def test_runs_get_the_ceiling_less_the_seats_and_a_margin_that_covers_their_growth(self):
        with Home() as home:
            slice_ = Slice(home, "10G")
            slice_.seats(4 * GB)
            first = ticked(home)
            self.assertLess(first, 6 * GB)
            self.assertGreater(first, 5 * GB)
            slice_.seats(5 * GB)
            self.assertLessEqual(ticked(home), first - GB)

    def test_runs_keep_one_runs_cap_however_much_the_seats_hold(self):
        with Home() as home:
            config = home.path / ".agentkit" / "config.toml"
            config.write_text("run_memory_max_mb = 3072\n" + config.read_text())
            Slice(home, "10G").seats(9 * GB)
            self.assertEqual(ticked(home), 3072)

    def test_no_ceiling_sets_no_memory_high(self):
        with Home() as home:
            Slice(home, None).seats(4 * GB)
            done = home.tick()
            self.assertEqual(done.code, 0, done.out + done.err)
            self.assertEqual(highs(home), [])

    def skipped(self, fired, *, warned=""):
        """What `fired` set, once it is seen to have ended as a skipped tick does."""
        done, raised = fired
        self.assertEqual((done.code, done.err), (0, ""))
        self.assertRegex(done.out, rf"\A{warned}tick already running \(pid 4242, for \d+ min\)\n\Z")
        return raised

    def test_a_busy_tick_can_leave_memory_relief_to_the_next_firing(self):
        with Home() as home:
            busy = Busy(home)
            self.assertEqual(self.skipped(busy.fire()), [10000])    # what the host's reserve leaves
            busy.reads(free=7000)
            self.assertEqual(self.skipped(busy.fire()), [11000])    # what the seats' margin leaves
            self.assertEqual(self.skipped(busy.fire(TURN)), [])     # another decision is at work
            busy.reads(free=7000, last=5000)
            self.assertEqual(self.skipped(busy.fire()), [9000])     # the seats' growth, in full
            # the next free tick decides as ever, under the same lock
            self.assertEqual((ticked(home), ticked(home)), (9000, 11000))
            self.assertFalse(home.log("unlocked").exists())

    def test_a_busy_tick_s_mark_is_left_without_cause_room_or_a_reading(self):
        with Home() as home:
            config = home.path / ".agentkit" / "config.toml"
            config.write_text("run_memory_max_mb = 12000\n" + config.read_text())
            busy = Busy(home)
            for reads in ({"free": 3200}, {"free": 3300}, {"stalls": 10},
                          {"cache": 300}, {"charged": 8000}, {"outside": 11000},
                          {"high": "max"}, {"high": "inf"}, {"high": "0"},
                          {"last": None}, {"last": float("inf")},
                          {"charged": None}, {"cache": None}, {"stalls": None},
                          {"stalls": "inf"}, {"free": None}, {"total": None}, {"outside": -100}):
                with self.subTest(**reads):
                    busy.reads(**{"free": 7000, **reads})
                    # one run's cap, 12,000 here, is no floor: it would take the seats' margin
                    self.assertEqual(self.skipped(busy.fire()), [])
        with Home() as home:
            self.assertEqual(self.skipped(Busy(home, None).fire()), [])

    def test_relief_that_fails_still_leaves_a_skipped_tick(self):
        with Home() as home:
            busy = Busy(home)
            self.assertEqual(self.skipped(busy.fire(AK_MIN_FREE_MB="acme"), warned="WARN .*\n"), [])
            home.refuse("systemctl")
            self.assertEqual(self.skipped(busy.fire(), warned="WARN .*\n"), [10000])

    def test_a_dry_run_a_paused_home_and_a_client_leave_a_busy_tick_s_mark(self):
        with Home() as home:
            busy = Busy(home)
            done, raised = busy.fire(dry=True)
            self.assertEqual((done.code, raised), (0, []), done.err)
            # a machine takes over from this home, which has no proof it is still the home
            record = home.write(RECORDS / "acme-vm", f"{time.time()} 1.0 acme-boot-1\nyes\n")
            done, raised = busy.fire()
            self.assertEqual((done.code, raised), (0, []), done.err)
            self.assertNotIn("tick already running", done.out)
            record.unlink()
            home.write(f"{STATE}/server", "acme-box\n")
            done, raised = busy.fire()
            self.assertEqual((done.code, raised), (0, []), done.err)
            self.assertIn("runs no tick", done.out)


if __name__ == "__main__":
    unittest.main()
