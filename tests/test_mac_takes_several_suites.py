"""Several suites share the suite helper, each VM placed by the VMs running there: ak's together
get at most half of what would be free without them. Offline: test_suite_helper.py's fake Mac,
8 GiB free and 9 spare CPUs, where each VM holds half the memory it was given.
"""

from concurrent.futures import ThreadPoolExecutor
import fcntl
import os
import subprocess
import time
import unittest

import test_suite_helper as fixture
from agentkit import helper


class SeveralSuites(unittest.TestCase):
    git = fixture.HelperMac.git

    def setUp(self):
        fixture.HelperMac.setUp(self)
        # Each suite as its `prepare` left it, before any of its pieces runs.
        self.git("init", "--bare", str(self.root / "mirrors/acme"))
        for key in ("first", "second"):
            (self.root / key / "image").mkdir(parents=True)
            (self.root / key / "image/name").write_text(f"{fixture.NEW}\n")

    def prepare(self, key, mib):
        return fixture.HelperMac.prepare(self, key, known=[], holds=("", "", mib))[0]

    def room(self):
        probe = helper._remote("acme-mac", "probe", text=True, timeout=30)
        self.assertEqual(probe.returncode, 0, probe.stderr)
        return int(dict(line.split() for line in probe.stdout.splitlines())["room_mb"])

    def test_suites_reserve_only_their_first_vms(self):
        for second, expected, left in ((3072, [0, helper.FULL], 1024), (1024, [0, 0], 0)):
            with self.subTest(second=second), ThreadPoolExecutor() as pool:
                suites = [pool.submit(self.prepare, key, mib)
                          for key, mib in (("a", 3072), ("b", second))]
                codes = [suite.result() for suite in suites]
                self.assertCountEqual(codes, expected)
                self.assertEqual(self.room(), left)
                winner = "a" if codes[0] == 0 else "b"
                self.assertEqual(self.prepare(winner, 3072), 0)
                self.assertEqual(self.room(), left)
                for claim in self.root.glob("*/reserved"):
                    os.utime(claim, (0, 0))
                self.assertEqual(self.room(), 4096)

    def test_only_the_owner_can_spend_its_quote(self):
        self.assertEqual(self.prepare("first", 3072), 0)
        self.assertEqual(self.piece("second", "ak-second-1-1", 3072).wait(30), helper.FULL)
        # The VM is visible but its quote cannot go yet. Count the VM just once.
        with (self.root / "suites.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            owner = self.piece("first", "ak-first-1-1", 3072)
            running = self.up("ak-first-1-1")
            try:
                self.assertEqual(self.room(), 1792)    # half of 8192 + 1536, less 3072
            finally:
                running.unlink()
                fcntl.flock(lock, fcntl.LOCK_UN)
                self.assertEqual(owner.wait(30), 0)
        self.assertEqual(self.room(), 4096)

    def test_an_inaccessible_sibling_does_not_hide_other_reservations(self):
        self.assertEqual(self.prepare("first", 3072), 0)
        sibling = self.root / "second"
        sibling.chmod(0)
        self.addCleanup(sibling.chmod, 0o700)
        self.assertEqual(self.room(), 1024)
        self.assertEqual(self.prepare("third", 3072), helper.FULL)

    def piece(self, key, name, memory):
        """`run` of a piece of suite `key` in a VM `name` of `memory` MiB, started."""
        return subprocess.Popen(helper._remote("acme-mac", "run", key, "ak-helper:new", name, 1,
                                               memory, "acme"), stdout=subprocess.DEVNULL)

    def up(self, name):
        deadline = time.monotonic() + 30
        while not (self.fake / f"vm-{name}").exists():
            self.assertLess(time.monotonic(), deadline, f"{name} never came up")
            time.sleep(0.1)
        return self.fake / f"vm-{name}"

    def test_a_second_suite_is_placed_with_what_the_first_left(self):
        first = self.piece("first", "ak-first-1-1", 2048)
        running = self.up("ak-first-1-1")
        # half of 8 GiB free and the 1 GiB the first's VM holds, less the 2 GiB it was given
        self.assertEqual(helper.room("acme-mac", 1.0, 500), ((2, 4, 1000, 5), ""))
        second = self.piece("second", "ak-second-1-2", 1000)
        self.up("ak-second-1-2").unlink()
        running.unlink()
        self.assertEqual((first.wait(30), second.wait(30)), (0, 0))

    def test_pieces_admitted_at_once_never_get_more_than_the_budget_together(self):
        # 4 GiB is left: each of two 3000 MiB VMs fits alone, both together do not
        pieces = {name: self.piece("first", name, 3000) for name in ("ak-first-1-2",
                                                                     "ak-first-2-2")}
        deadline = time.monotonic() + 30
        while all(piece.poll() is None for piece in pieces.values()):
            self.assertLess(time.monotonic(), deadline, "neither piece was turned away")
            time.sleep(0.1)
        full, = [name for name, piece in pieces.items() if piece.poll() is not None]
        self.assertEqual(pieces.pop(full).returncode, helper.FULL)
        (name, admitted), = pieces.items()
        self.up(name).unlink()
        self.assertEqual(admitted.wait(30), 0)

    def test_a_vm_that_ended_no_longer_counts(self):
        for name in ("ak-first-1-1", "ak-second-1-1"):
            piece = self.piece(name.split("-")[1], name, 3000)
            self.up(name).unlink()
            self.assertEqual(piece.wait(30), 0)
        self.assertEqual(helper.room("acme-mac", 1.0, 1500), ((1, 9, 3000, 5), ""))


if __name__ == "__main__":
    unittest.main()
