"""Old slice and unit readings bound checks beside real held turns in two cgroup trees."""

from contextlib import contextmanager
from io import BytesIO
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_capacity_sibling_claims as claims
from test_capacity_shared_reserve import age_turns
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

    def test_admission_and_checks_skip_unusable_readings(self):
        host_room = {"mem_total_mb": 10000, "free_mb": 7500}
        with self.holding("outside", 2):
            for bad in (-1, float("nan"), float("inf"), float("-inf"), 10**309):
                scalar_high = dict(unit_memory_current_mb=1900, unit_memory_high_mb=bad,
                                   memory_high_mb=2000, unit_memory_name="own")
                scalar_used = dict(unit_memory_current_mb=bad, memory_current_mb=1900,
                                   unit_memory_high_mb=2000, unit_memory_name="own")
                for case in ({"unit_limits": [[0, bad], [1900, 2000]]},
                             {"unit_limits": [[bad, 2000], [1900, 2000]]},
                             {"slice_memory_used_mb": 0, "slice_memory_high_mb": bad,
                              "unit_limits": [[1900, 2000]]},
                             {"slice_memory_used_mb": bad, "slice_memory_high_mb": 2000,
                              "unit_limits": [[1900, 2000]]},
                             scalar_high, scalar_used):
                    with self.subTest(bad=bad, case=case):
                        self.assertEqual(gate._wait_reason({**case, **host_room}, 2000, 0,
                                                           peak=500)[1], "unit memory")
                        self.assertEqual(gate._wait_reason({**case, **host_room}, 2000, 0)[1],
                                         "unit memory")
                self.assertEqual(gate._wait_reason({"unit_limits": [[0, bad]], **host_room},
                                                   2000, 0, peak=500), (None, None))
                self.room(0, False, **scalar_high)
                self.room(0, False, **scalar_used)

    def test_a_measured_slice_does_not_identify_the_unit(self):
        self.main = self.cg / "parent/own"
        with self.holding("parent/other", caller="parent/own/check"):
            limits = dict(slice_memory_high_mb=2000, slice_memory_used_mb=0, check_cpu_limit=3)
            self.room(0, False, **limits, unit_limits=[[500, 2000]])
            self.room(0, False, **limits, unit_memory_current_mb=500, unit_memory_high_mb=2000)
            self.room(3, True, **limits, unit_limits=[[500, 2000, 500, "own"]])

    def test_measured_hard_cap_includes_the_callers_subtree(self):
        for tree, path, caller, inside in (
                (self.cg, "own/check", "own/check", True), (self.cg, "own/check/worker", "own/check", True),
                (self.cg, "own/check-extra", "own/check", False), (self.cg, "outside", "own/check", False),
                (self.other, "own/check", "own/check", False), (self.cg, None, None, True),
                (self.cg, "outside", None, False), (self.other, "outside", None, False)):
            with self.subTest(tree=tree, path=path, caller=caller), self.holding(path, tree=tree, caller=caller):
                self.room(0 if inside else 3, not inside, check_cpu_limit=3,
                          unit_memory_max_mb=2000, unit_memory_max_headroom_mb=1500)
                for free, places in ((2000, 4), (1000, 2), (0, 0)):
                    self.room(0 if inside else places, not inside and places == 4,
                              cpus=16, mem_total_mb=10000, free_mb=7500,
                              unit_memory_max_mb=2000, unit_memory_max_headroom_mb=free)
                self.room(0, False, unit_memory_max_mb=2000)

    def test_busy_home_can_rejoin_a_helper_at_its_known_ceiling(self):
        log = self.root / "live.log"
        with self.holding("own/other", 12), patch.object(gate, "_home_tests", return_value=True), \
                patch.object(gate, "pinned", return_value=(SUITE, [])), \
                patch.object(gate.helper, "start", return_value=(SimpleNamespace(most=1), None)), \
                patch.object(gate.helper, "finish"), patch.object(gate, "_Pieces", side_effect=StopIteration) as deal:
            for places, limit in (
                    (12, {"slice_memory_high_mb": 6000, "slice_memory_used_mb": 6000}),
                    (12, {"unit_limits": [[6000, 6000, 6000, "own"]]}),
                    (2, {"memory_groups": [[str(self.main), 0, 6000]]}),
                    (2, {"unit_memory_max_mb": 6000, "unit_memory_max_headroom_mb": 0})):
                os.environ["AK_HOST_READINGS"] = json.dumps({"cpus": 16, "free_mb": 1000, **limit})
                with self.subTest(limit=limit), gate.gate_turn(
                        None, log, None, SUITE, self.root, context={"repo": str(self.root)}):
                    with self.assertRaises(StopIteration):
                        gate._run_suite(SUITE, 5, cwd=self.root, activity=log, output=BytesIO(),
                                        project=None, times=None, confirmed={})
                    self.assertEqual(len(deal.call_args.args[0]), 2 * (places + 1))

    def test_unresolved_groups_and_legacy_prices(self):
        with self.holding("outside", 2) as held:
            for name in (None, "missing", "../own", "ow"):
                self.room(2, False, unit_limits=[[0, 2000, None, name]])
            for holder in ("no cost", "no group"):
                claims.SiblingClaims.say(self, held, holder, self.cg / "outside")
                self.room(2, False, slice_memory_high_mb=2000)
                self.room(2, False, unit_limits=[[None, 2000, None, "own"]])
                self.room(2, False, slice_memory_high_mb=4500, slice_memory_used_mb=500,
                          unit_limits=[[500, 2000]], check_cpu_limit=3)
                self.room(2, False, unit_memory_max_mb=2000, unit_memory_max_headroom_mb=1500,
                          check_cpu_limit=3)
        for limits in ({"slice_memory_high_mb": 2000}, {"unit_limits": [[0, 2000, 0, "own"]]},
                       {"unit_memory_max_mb": 2000, "unit_memory_max_headroom_mb": 1500},
                       {"memory_groups": [[str(self.main), None, 2000]]}):
            self.assertEqual(gate.derived_heavy_limit(limits, 2, *COST, unit=True,
                                                      others=[(1, 750)] * 2), 3)

    def test_root_scope_and_global_constraints(self):
        with self.holding("outside", tree=self.other, caller=None):
            self.room(4, True, unit_limits=[[0, 2000, 0, "/"]])
        with self.holding("outside") as held:
            self.room(0, False, unit_limits=[[0, 2000, 0, "/"]])
            age_turns(held)
            for total, free, pressure, places in ((4000, 3800, 0, 2), (10000, 3100, 0, 2),
                                                   (10000, 9500, 11, 0)):
                self.room(places, False, mem_total_mb=total, free_mb=free,
                          slice_memory_pressure=pressure, slice_memory_high_mb=2000)


if __name__ == "__main__":
    unittest.main()
