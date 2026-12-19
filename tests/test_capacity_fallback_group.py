"""Old slice and unit readings bound checks beside real held turns in two cgroup trees."""

from contextlib import contextmanager
import json
import os
import unittest
from unittest.mock import patch

import test_capacity_sibling_claims as claims
from test_capacity_sibling_claims import COST, SUITE
from agentkit import gate, host


class FallbackGroup(unittest.TestCase):
    request = claims.SiblingClaims.request

    def setUp(self):
        claims.SiblingClaims.setUp(self)
        self.main = self.cg / "own"
        self.other = self.root / "other"

    def join(self, tree, path):
        os.environ["AK_CGROUP_ROOT"] = str(tree)
        if path is None:
            self.membership.unlink(missing_ok=True)
        else:
            (tree / path).mkdir(parents=True, exist_ok=True)
            self.membership.write_text(f"0::/{path}\n")

    @contextmanager
    def holding(self, path, count=4, *, tree=None, caller="own/check"):
        self.join(tree or self.cg, path)
        os.environ["AK_HOST_READINGS"] = json.dumps({"cpus": count})
        with self.request() as held:
            self.assertEqual(len(held.slots), count)
            self.join(self.cg, caller)
            yield held

    def room(self, places, whole, **limits):
        if limits:
            os.environ["AK_HOST_READINGS"] = json.dumps(limits)
        else:
            del os.environ["AK_HOST_READINGS"]
        with self.subTest(limits=limits), patch.object(host, "host_readings", wraps=host.host_readings) as sample:
            self.assertEqual(gate.places(*COST), places)
            self.assertEqual(gate.fits_whole(SUITE, self.root), whole)
            with self.request() as grant:
                self.assertEqual(len(grant.slots) if grant else 0, places)
            self.assertEqual(sample.call_count, 3)

    def test_unread_membership_and_unread_slice_use(self):
        with self.holding("outside", 2, caller=None):
            self.main.mkdir()
            (self.main / "memory.high").write_text(str(2000 * claims.MB))
            self.room(2, False)

    def test_only_holders_under_the_limit_reserve_it(self):
        for tree, path, inside in ((self.cg, "outside", False), (self.cg, "own-extra/work", False),
                                   (self.other, "own/other", False), (self.cg, "own/other", True)):
            with self.subTest(tree=tree, path=path), self.holding(path, tree=tree):
                for used, places in ((700, 2), (0, 4), (None, 4)):
                    for limits in ({"slice_memory_used_mb": used, "slice_memory_high_mb": 2000},
                                   {"unit_memory_current_mb": used, "unit_memory_high_mb": 2000,
                                    "unit_memory_name": "own"},
                                   *({"unit_limits": [[used, 2000, used, name]]}
                                     for name in ("own", "/own", str(self.main)))):
                        self.room(0 if inside else places, not inside and places == 4,
                                  cpus=16, mem_total_mb=10000, free_mb=9500, **limits)

    def test_the_widest_matching_ancestor_and_each_enclosing_limit(self):
        for path, places in (("own/unit/other", 0), ("own/unit-extra", 2), ("outside", 4)):
            with self.subTest(path=path), self.holding(path, caller="own/unit/mid/unit/check"):
                self.room(places, places == 4, slice_memory_high_mb=3000,
                          unit_limits=[[None, 2000, None, "unit"]])
        with self.holding("own/other", caller="session/check"):
            self.room(4, True, slice_memory_high_mb=1000, slice_memory_used_mb=700,
                      unit_limits=[[0, 2000, 0, "session"]])

    def test_missing_use_does_not_erase_a_ceiling_or_select_a_later_one(self):
        for path, places in (("outside", 4), ("own/other", 2)):
            with self.subTest(path=path), self.holding(path, 2):
                self.room(places, places == 4, slice_memory_high_mb=2000)
                self.room(places, places == 4, unit_memory_name="own", unit_memory_high_mb=2000)
                for bad in (float("inf"), float("nan"), 10**309, -1):
                    self.room(places, places == 4, unit_limits=[
                        [0, bad], [None, 2000, None, "own"], [0, 500]])
                    self.room(places, places == 4, unit_limits=[[0, bad]],
                              unit_memory_high_mb=bad, memory_high_mb=2000, unit_name="own",
                              memory_current_mb=bad)
        with self.holding("outside", 2, caller=None):
            for limits in ({"slice_memory_high_mb": 2000}, {"unit_limits": [[None, 2000]]},
                           {"unit_memory_high_mb": 2000}):
                self.room(2, False, **limits)

    def test_admission_still_needs_measured_use(self):
        readings = {"unit_limits": [[0, float("nan")], [None, 2000], [3000, 3000]]}
        self.assertEqual(gate._wait_reason(readings, 0, 0)[1], "unit memory")
        with self.holding("outside", 2):
            self.room(2, False, **readings)

    def test_unresolved_groups_and_legacy_prices(self):
        with self.holding("outside", 2) as held:
            for name in (None, "missing", "../own", "ow"):
                self.room(2, False, unit_limits=[[0, 2000, None, name]])
            for text in ("", json.dumps({"cpus": 1, "mem_mb": 500})):
                for slot in held.slots:
                    slot.truncate(0)
                    slot.write(text)
                    slot.flush()
                self.room(2, False, slice_memory_high_mb=2000)
                self.room(2, False, unit_limits=[[None, 2000, None, "own"]])
        for limits in ({"slice_memory_high_mb": 2000}, {"unit_limits": [[0, 2000, 0, "own"]]},
                       {"memory_groups": [[str(self.main), None, 2000]]}):
            self.assertEqual(gate.derived_heavy_limit(limits, 2, *COST, unit=True,
                                                      others=[(1, 750)] * 2), 3)

    def test_root_scope_and_global_constraints(self):
        with self.holding("outside", tree=self.other, caller=None):
            self.room(4, True, unit_limits=[[0, 2000, 0, "/"]])
        with self.holding("outside"):
            self.room(0, False, unit_limits=[[0, 2000, 0, "/"]])
            for total, free, pressure, places in ((4000, 3800, 0, 2), (10000, 3100, 0, 2),
                                                   (10000, 9500, 11, 0)):
                self.room(places, False, mem_total_mb=total, free_mb=free,
                          slice_memory_pressure=pressure, slice_memory_high_mb=2000)


if __name__ == "__main__":
    unittest.main()
