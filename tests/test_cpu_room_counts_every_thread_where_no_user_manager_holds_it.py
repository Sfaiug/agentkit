"""Where no systemd user manager holds this process, or its own cgroup shows no CPU weight, and no
weight lets a scope yield to it, `host.cpu_room` is the cores less `/proc/stat`'s `procs_running`,
the mean of five looks: no thread is left out.  Injected readings stand in for that count with
their `procs_running` only where they hold no `cpu_wanted`.  A line's check goes by the cores
the checks use and its own wait.

Offline: a stand-in /proc (`host.PROC`) whose count each look's sleep moves on, an injected
membership (AK_CGROUP_FILE) and a cgroup tree (AK_CGROUP_ROOT) showing no weight but `weight`.
"""

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentkit import host

MANAGER = f"user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service"


class CpuRoomCountsEveryThreadWhereNoUserManagerHoldsIt(unittest.TestCase):
    def room(self, membership, *counts, weight=None, waits=None, later=None,
             used=0, lent=0, moved=None):
        """`cpu_room` on 8 cores for a process in `membership`, its cgroup showing `weight`, from
        its first look on `later`, and a thread that waits `waits` of the time, its parent using
        `used` cores, `lent` of them in a sibling that yields; `moved` is the weight of the sibling
        the process moves to during its closing weight read.  Each look reads the next of `counts`,
        None for a /proc/stat without the line."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        (root / "cgroup").write_text(f"0::/{membership}\n")
        if weight is not None:
            (root / membership).mkdir(parents=True, exist_ok=True)
            (root / membership / "cpu.weight").write_text(f"{weight}\n")
        other = (root / membership).with_name("other.scope")
        if lent or moved:
            other.mkdir()
            (other / "cpu.weight").write_text(f"{moved or 100}\n")
        counts, clock, read = iter(counts), [0], host._cpu_weight

        def weigh(group, *args, **kwargs):
            weighed = read(group, *args, **kwargs)
            if moved and clock[0] and group.name == "acme.scope":
                (root / "cgroup").write_text(f"0::/{other.relative_to(root)}\n")
            return weighed

        def look(seconds=0):
            clock[0] += int(seconds * 1e9)
            if waits is not None:
                for group, cores in ((other.parent, used), (other, lent)):
                    if group.is_dir():
                        (group / "cpu.stat").write_text(f"usage_usec {clock[0] * cores // 1000}\n")
                (root / membership / "cpu.pressure").write_text(
                    f"some total={clock[0] * waits / 1000:.0f}\n")
            if later and seconds:
                (root / membership / "cpu.weight").write_text(f"{later}\n")
            count = next(counts)
            (root / "stat").write_text("" if count is None else f"procs_running {count}\n")

        look()
        with patch.dict(os.environ, {"AK_CGROUP_FILE": str(root / "cgroup"),
                                     "AK_CGROUP_ROOT": str(root)}), \
                patch.object(host, "PROC", root), patch.object(host, "cpu_count", return_value=8), \
                patch.object(host, "_cpu_weight", weigh), \
                patch.object(host.time, "monotonic_ns", lambda: clock[0]), \
                patch.object(host.time, "sleep", side_effect=look):
            os.environ.pop("AK_HOST_READINGS", None)
            return host.cpu_room()

    def test_the_cores_less_every_thread_that_wants_one(self):
        self.assertEqual(self.room("acme.slice/acme.scope", 2, 4, 4, 6, 4), 4)

    def test_none_where_the_host_shows_no_count(self):
        self.assertIsNone(self.room("acme.slice/acme.scope", None))

    def test_the_cores_less_every_thread_under_a_user_manager_showing_no_weight(self):
        self.assertEqual(self.room(f"{MANAGER}/acme.slice/acme.scope", 2, 4, 4, 6, 4), 4)

    def test_none_under_a_user_manager_whose_own_weight_yields(self):
        self.assertIsNone(self.room(f"{MANAGER}/acme.slice/acme.scope", 2, 4, 4, 6, 4, weight=100))

    def test_a_line_s_check_has_the_cores_no_check_uses_until_its_own_threads_wait_half_of_the_time(self):
        top, scope = host.CPU_WEIGHT_MAX, f"{MANAGER}/acme.slice/acme.scope"
        # The kernel averages the wait over the processors: with three threads bound to one of
        # eight busy ones it says an eighth, and the use alone shows that no core is left.
        for waits, used, lent, room in ((0.49, 2, 0, 6), (0.49, 8, 6, 6), (0.125, 8, 0, 0), (0.5, 2, 0, 0)):
            with self.subTest(waits=waits, used=used, lent=lent):
                self.assertEqual(self.room(scope, *[60] * 6, waits=waits, weight=top, used=used,
                                           lent=lent), room)
        # moved away as it looks, it goes by the count of threads for the scope that holds it now
        for moved, room in ((100, None), (top, -4)):
            self.assertEqual(self.room(scope, *[12] * 6, waits=0, weight=top, moved=moved), room)
        # demoted as it looks, or weighed below the top all along, it is no line's check
        for weight, later in ((top, 100), (100, None)):
            self.assertIsNone(self.room(scope, *[4] * 7, waits=0, weight=weight, later=later))
        self.assertEqual(self.room("", *[6] * 6, waits=0, weight=top), 2)    # the root: all threads

    def test_injected_readings_give_procs_running_only_where_they_hold_no_cpu_wanted(self):
        for given, room in (({}, 1), ({"cpu_wanted": None}, None), ({"cpu_wanted": 1}, 2)):
            readings = json.dumps({"cpus": 3, "procs_running": 2, **given})
            with self.subTest(given=given), patch.dict(os.environ, {
                    "AK_HOST_READINGS": readings, "AK_CGROUP_FILE": os.devnull}):
                self.assertEqual(host.cpu_room(), room)


if __name__ == "__main__":
    unittest.main()
