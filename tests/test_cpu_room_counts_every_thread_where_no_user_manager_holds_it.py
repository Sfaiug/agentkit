"""Where no systemd user manager holds this process, or its own cgroup shows no CPU weight, and no
weight lets a scope yield to it, `host.cpu_room` is the cores less `/proc/stat`'s `procs_running`,
the mean of five looks: no thread is left out.  Injected readings stand in for that count with
their `procs_running` only where they hold no `cpu_wanted`.
A cgroup at the top weight that says how long its threads wait for a core
(`cpu.pressure`) decides by that alone; one that does not leaves out the threads yielding to it.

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
    def room(self, membership, *counts, weight=None, waits=None, during=None):
        """`cpu_room` on 8 cores for a process in `membership`, its cgroup showing `weight`, each
        look reading the next of `counts`, None for a /proc/stat without the line; it waits for a
        core `waits` of the time, and `during(root)` runs within each look."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        (root / "cgroup").write_text(f"0::/{membership}\n")
        (root / membership).mkdir(parents=True, exist_ok=True)
        if weight is not None:
            (root / membership / "cpu.weight").write_text(f"{weight}\n")
        counts, clock = iter(counts), [0]

        def look(seconds=0):
            clock[0] += round(seconds * 1e9)
            if waits is not None:
                (root / membership / "cpu.pressure").write_text(
                    f"some total={clock[0] * waits / 1000:.0f}\n")
            count = next(counts)
            (root / "stat").write_text("" if count is None else f"procs_running {count}\n")
            if during and seconds:
                during(root)

        look()
        with patch.dict(os.environ, {"AK_CGROUP_FILE": str(root / "cgroup"),
                                     "AK_CGROUP_ROOT": str(root)}), \
                patch.object(host, "PROC", root), patch.object(host, "cpu_count", return_value=8), \
                patch.object(host.time, "sleep", side_effect=look), \
                patch.object(host.time, "monotonic_ns", lambda: clock[0]):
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

    def test_every_core_until_the_check_s_own_threads_wait_half_of_the_time(self):
        for waits, room in ((0.4, 8), (0.6, 0)):
            self.assertEqual(self.room(f"{MANAGER}/acme.slice/acme.scope", *[60] * 5, waits=waits,
                                       weight=host.CPU_WEIGHT_MAX), room, waits)

    def test_the_root_cgroup_s_wait_says_nothing_of_this_process(self):
        self.assertEqual(self.room("", 3, 3, 3, 3, 3, waits=0.75), 5)

    def test_none_once_the_top_weight_or_the_cgroup_is_left_during_the_look(self):
        scope = f"{MANAGER}/acme.slice/acme.scope"

        def demote(root):
            (root / scope / "cpu.weight").write_text("1\n")

        def move(root):
            (root / "cgroup").write_text(f"0::/{MANAGER}/acme.slice/other.scope\n")

        for during in (demote, move):
            for waits in (0.75, None):
                with self.subTest(during=during.__name__, waits=waits):
                    self.assertIsNone(self.room(scope, *[8] * 6, waits=waits, during=during,
                                                weight=host.CPU_WEIGHT_MAX))

    def test_without_a_count_of_its_wait_only_threads_yielding_to_it_are_left_out(self):
        def sibling(weight):
            def add(root):
                worker = root / MANAGER / "acme.slice/build.scope/worker"
                worker.mkdir(parents=True, exist_ok=True)
                (worker.parent / "cpu.weight").write_text(f"{weight}\n")
                (worker / "cgroup.threads").write_text("42\n43\n")
                for thread, state in ((42, "R"), (43, "S")):
                    task = root / f"{thread}/task/{thread}"
                    task.mkdir(parents=True, exist_ok=True)
                    (task / "stat").write_text(f"{thread} (build) {state} 1 " + "0 " * 25)
            return add

        # The sibling comes after the first of the five looks.
        for weight, room in ((1, 0.8), (host.CPU_WEIGHT_MAX, 0)):
            self.assertEqual(self.room(f"{MANAGER}/acme.slice/acme.scope", *[8] * 6,
                                       weight=host.CPU_WEIGHT_MAX, during=sibling(weight)), room)

    def test_injected_readings_give_procs_running_only_where_they_hold_no_cpu_wanted(self):
        for given, room in (({}, 1), ({"cpu_wanted": None}, None), ({"cpu_wanted": 1}, 2)):
            readings = json.dumps({"cpus": 3, "procs_running": 2, **given})
            with self.subTest(given=given), patch.dict(os.environ, {
                    "AK_HOST_READINGS": readings, "AK_CGROUP_FILE": os.devnull}):
                self.assertEqual(host.cpu_room(), room)


if __name__ == "__main__":
    unittest.main()
