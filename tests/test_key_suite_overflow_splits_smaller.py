"""A suite whose unit ran out of memory is cut into fewer pieces next time.

A split suite's cost per piece is the most memory its run's cgroup held while it ran, swap
included, over the pieces that ran on this host; one whose cgroup ran out of memory meanwhile
(`oom` in its memory.events) costs at least twice what it was planned at.  The next pass is
cut by that cost.

Black-box through tests/fixtures/akline.py: two reviewed branches, one after the other,
each run the repository's suite once in the same landing line. The kernel is the test's. ak
reads its cgroups under AK_CGROUP_ROOT, its own named by AK_CGROUP_FILE and holding only the
line's checker, which starts as ~/.local/bin/ak in a scope of its own, and the host has 4100
MiB above reserve (AK_HOST_READINGS), so a suite not yet measured, planned at ak's first 410
MiB a piece, runs in 10.  Each piece connects to the test for its lifetime, and the test moves
that cgroup's memory as a kernel does: a piece needs 600 MiB, RAM stops at the cap, what is over
it goes to swap up to the swap cap, and past both the cgroup runs out.
"""

import ctypes
import json
import os
import select
import socket
import struct
import sys
import threading
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import AK, Home
from fixtures.akline import Line, rules

MB = 1024 ** 2
BASE, NEED, UNCAPPED = 100, 600, 1 << 20    # MiB
READINGS = {"cpus": 64, "free_mb": 5125, "mem_total_mb": 5125, "slice_cpu_pressure": 0}
IN_OPEN, IN_CLOSE_NOWRITE, IN_Q_OVERFLOW = 0x20, 0x10, 0x4000    # inotify(7)
LIBC = ctypes.CDLL(None, use_errno=True)
SUITE = """import os, socket
with socket.socket(socket.AF_UNIX) as kernel:
    kernel.connect({address!r})
    kernel.sendall(f"start {{os.environ['AK_SHARD']}}".encode())
    assert kernel.recv(1) == b"."
"""
# The Mac: on battery until a piece runs here, then room for two pieces, which it takes and
# passes without running them here, telling the kernel of each.
SSH = """import os, shlex, socket, sys
words = shlex.split(" ".join(sys.argv[1:]))
at = words.index("mac.sh")
verb = words[at + 1]
if verb == "probe" and os.path.exists({battery!r}):
    sys.exit(251)
elif verb == "probe":
    print("cpus 4\\nload 0\\nroom_mb 65536")
elif verb == "prepare":
    sys.stdin.buffer.read()
elif verb == "run":
    with socket.socket(socket.AF_UNIX) as kernel:
        kernel.connect({address!r})
        kernel.sendall(f"took {{words[at + 8]}}".encode())
        kernel.recv(1)
"""
# The line's checker, started in a scope of its own: the cgroup holds it alone.
LANDER = """#!{python}
import os, sys
with open({procs!r}, "w") as procs:
    procs.write(f"{{os.getpid()}}\\n")
os.execv({ak!r}, [{ak!r}, *sys.argv[1:]])
"""


class Kernel:
    """One cgroup's memory as its pieces start and end; `passes` holds the pieces of each
    pass that ran on this host. A piece ends only once each piece of its pass started here or
    went to the helper (`took`) and ak then read the memory they hold: however late a box
    starts or ak's sampler runs on a busy host, ak sees the pass's pieces at once, and none
    waits for a place here. Beside a helper, on `battery` until a piece runs here."""

    def __init__(self, unit, cap, swap_cap, battery=None):
        self.unit, self.cap, self.swap_cap = unit, cap, swap_cap
        self.oom, self.passes, self.remote = 0, [], 0
        self.battery = battery
        self.listener = socket.socket(socket.AF_UNIX)
        self.address = f"\0ak-kernel-{os.getpid()}-{id(self)}"
        self.listener.bind(self.address)
        self.listener.listen(64)
        self.held(0)
        # A sample of ak's reads memory.current, then memory.swap.current: how many were done
        self.reads = LIBC.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        assert LIBC.inotify_add_watch(self.reads, bytes(unit / "memory.swap.current"),
                                      IN_OPEN | IN_CLOSE_NOWRITE) >= 0, os.strerror(ctypes.get_errno())
        self.thread = threading.Thread(target=self.serve)
        self.thread.start()

    def close(self):
        self.listener.shutdown(socket.SHUT_RDWR)    # wakes its accept, as a close does not
        self.thread.join()
        self.listener.close()
        os.close(self.reads)

    def serve(self):
        placed, here = set(), []
        while True:
            try:
                piece, _ = self.listener.accept()
            except OSError:
                return
            word, shard = piece.recv(64).decode().split()
            if word == "start":
                here.append(piece)
                self.held(len(here))
                if self.battery:
                    self.battery.unlink(missing_ok=True)
            else:
                self.remote += 1
                piece.close()     # free the helper to take another piece
            placed.add(shard)
            pieces = int(shard.split("/")[1])
            if len(placed) < pieces:
                continue
            self.samples()     # discard samples before the peak
            # At most one sample per piece could have begun before the peak.
            owed = pieces + 1
            while owed > 0:
                if self.listener in select.select([self.reads, self.listener], [], [])[0]:
                    return     # shutdown
                owed -= self.samples()
            self.passes.append(len(here))
            for piece in here:
                with piece:
                    piece.sendall(b".")
            self.held(0)
            placed.clear()
            here.clear()

    def samples(self):
        # Opens between closes keep inotify from merging consecutive samples.
        closed = 0
        while True:
            try:
                events = os.read(self.reads, 4096)
            except BlockingIOError:
                return closed
            for _, mask, _, _ in struct.iter_unpack("iIII", events):
                assert not mask & IN_Q_OVERFLOW
                closed += bool(mask & IN_CLOSE_NOWRITE)

    def held(self, running):
        need = BASE + running * NEED
        ram = min(need, self.cap)
        swapped = min(need - ram, self.swap_cap)
        self.oom += need > ram + swapped
        for name, value in (("memory.current", ram * MB), ("memory.swap.current", swapped * MB),
                            ("memory.events", f"max 0\noom {self.oom}\noom_kill {self.oom}"),
                            ("memory.stat", "active_file 0\ninactive_file 0")):
            (self.unit / name).write_text(f"{value}\n")


def passes(case, cap=UNCAPPED, swap_cap=0, helper=False):
    """The pieces each of a task's suite passes ran on this host."""
    home = Home()
    case.addCleanup(home.close)
    unit = home.root / "cgroups" / "acme.slice" / "run.scope"
    unit.mkdir(parents=True)
    battery = home.root / "battery"
    kernel = Kernel(unit, cap, swap_cap, battery if helper else None)
    case.addCleanup(kernel.close)
    (home.root / "cgroup").write_text("0::/acme.slice/run.scope\n")
    home.env.update(AK_CGROUP_ROOT=str(home.root / "cgroups"),
                    AK_CGROUP_FILE=str(home.root / "cgroup"), AK_HOST_READINGS=json.dumps(READINGS))
    line = Line({
        "AGENTS.md": rules("python3 suite.py # AK_SHARD"),
        "suite.py": SUITE.format(address=kernel.address),
        "tools/helper/Containerfile": "FROM docker.io/library/alpine:3.20\n"}, home)
    lander = home.write(".local/bin/ak", LANDER.format(
        python=sys.executable, procs=str(unit / "cgroup.procs"), ak=AK))
    lander.chmod(0o755)

    def check(made, assisted=False):
        # A home whose work lacks tests asks the Mac first, then takes heavy turns here.
        if assisted:
            home.fake("ssh", f"#!{sys.executable}\n"
                             f"{SSH.format(battery=str(battery), address=kernel.address)}")
            battery.touch()
        settings = {"suite_helper": "acme-mac", "work": ["turns"]} if assisted else None
        akconfig.write(home, ["opus", "astra"], settings=settings)
        line.member({made: "hello\n"})
        done = home.run(lander, "run", "--lander", line.line, timeout=600,
                        env={"AK_MAX_RUNS": None} if assisted else None)
        case.assertEqual(done.code, 0, done.out + done.err)
        case.assertIn("land", line.verdict(len(line.members)))

    check("retry.txt", helper)
    case.assertEqual(kernel.remote, 10 if helper else 0)
    # Read the cost back the same way in every case: how many pieces fit here alone.
    check("notes.txt")
    return kernel.passes


class SuiteOverflowSplitsSmaller(unittest.TestCase):
    def test_a_suite_that_ran_out_of_memory_runs_in_at_most_half_the_pieces_next(self):
        # 10 pieces need 6100 MiB of 2100 RAM and 2000 swap; held, 400 a piece
        first, second = passes(self, cap=2100, swap_cap=2000)
        self.assertEqual(first, 10)
        self.assertLessEqual(second, first // 2)

    def test_swap_counts_in_the_peak(self):
        # 3100 RAM and 3000 swap held: 600 a piece, where RAM alone says 300
        self.assertEqual(passes(self, cap=3100, swap_cap=4000), [10, 6])

    def test_pieces_on_the_helper_do_not_lower_the_cost_measured_here(self):
        # Half of the first suite's pieces on the Mac: 600 a piece here, 300 over all of them.
        self.assertEqual(passes(self, helper=True), [10, 6])

    def test_a_suite_that_fit_costs_what_it_held(self):
        self.assertEqual(passes(self), [10, 6])


if __name__ == "__main__":
    unittest.main()
