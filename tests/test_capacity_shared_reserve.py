"""Checks spend only the physical memory above the run admission reserve."""

from contextlib import ExitStack, contextmanager
import errno
import fcntl
from itertools import product
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, host, orch

SUITE, COST, SUITE_COST = "echo $AK_SHARD", (1, 500), gate.suite_cost
GROUP = {"slice_memory_used_mb": 1000, "slice_memory_high_mb": 4500}
SLICE = {"slice_memory_used_mb": 700, "slice_memory_high_mb": 2000}    # two more at 500 MiB


def age_turns(hold, ago=gate.GATE_POLL):
    """`hold`'s turns as if taken `ago`, by default a poll: a sample shows what their pieces use."""
    for slot in hold.slots:
        os.utime(slot.name, (gate.time.time() - ago,) * 2)


class SharedReserve(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix=".ak-test-shared-reserve-", dir=REPO)))
        for obj, name, val in ((config, "HOME", self.root), (config, "RUNS", self.root / "runs"),
                               (gate, "suite_cost", lambda *_: (None, *COST))):
            self.enterContext(patch.object(obj, name, val))
        self.enterContext(patch.object(host, "memory_mb", side_effect=AssertionError("second sample")))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.root),
                                                 "AK_CGROUP_FILE": str(self.root / "none")}))
        for key in ("AK_MAX_RUNS", "AK_MIN_FREE_MB", "AK_HOST_READINGS"):
            os.environ.pop(key, None)
        self.settings = self.root / config.CONFIG_NAME

    def sample(self, total=5000, free=2130, **extra):
        os.environ["AK_HOST_READINGS"] = json.dumps(
            {"cpus": 128, "mem_total_mb": total, "free_mb": free, **extra})

    @contextmanager
    def request(self, command=SUITE, wait=False, **extra):
        hold = gate._acquire_gate_turn(None, self.root / "gate.log", None, command, self.root,
                                       context={"repo": str(self.root)}, wait=wait, **extra)
        try:
            yield hold
        finally:
            if hold:
                hold.release()

    def granted(self):
        with self.request() as rival:
            return len(rival.slots) if rival else 0

    def looks(self, hold):
        """The turns that fit beside `hold`'s: as places, as granted and as the host estimates."""
        return (gate.places(*COST), self.granted(),
                gate.derived_heavy_limit(job_mem_mb=500) - len(hold.slots))

    def join(self, group):
        """This process in `group`'s child `check`."""
        (member := self.root / "member").write_text(f"0::/{group}/check\n")
        os.environ.update(AK_CGROUP_FILE=str(member), AK_CGROUP_ROOT=str(self.root))

    def test_new_turns_keep_their_room_until_released_or_a_poll_on(self):
        for total, free, limits, turns in (
                (5000, 2050, {}, 2), (40000, 16400, {}, 16), (5000, 5000, SLICE, 2)):
            self.sample(total, free, **limits)
            with self.subTest(total=total, limits=limits):
                with self.request() as hold:
                    self.assertEqual((len(hold.slots), self.looks(hold)), (turns, (0,) * 3))
                    self.assertEqual(hold.more(hold.slots, 0, COST)[0], [])
                    age_turns(hold)
                    self.assertEqual(self.looks(hold), (turns,) * 3)
                    hold.slots += hold.more(hold.slots, 0, COST)[0]    # no piece has claimed one
                    self.assertEqual((len(hold.slots), self.looks(hold)), (2 * turns, (0,) * 3))
                self.assertEqual(self.granted(), turns)

    def test_the_caller_s_idle_turns_take_their_room_once(self):
        self.sample(free=2050)
        with self.request() as hold:
            self.sample(free=2550)    # its two idle turns are of the three that fit
            self.assertEqual(len(hold.more(hold.slots, 2, COST)[0]), 1)
            hold.idle.pop()    # one runs a piece: 1,000 left for the idle one and one more
            age_turns(hold)
            self.assertEqual(len(hold.more(hold.slots, 1, COST)[0]), 2)
            age_turns(hold, 0)
            self.assertEqual(len(hold.more(hold.slots, 1, COST)[0]), 1)

    def test_a_look_dates_turns_by_its_start_and_counts_those_held_at_its_end(self):
        clock, sampled = [100_000.0], gate._run_readings
        self.enterContext(patch.object(gate.time, "time", lambda: clock[0]))

        def during(look, meanwhile=lambda: None):    # `meanwhile` in its sample, a poll long
            def sampling(**modes):
                readings, clock[0] = sampled(**modes), clock[0] + gate.GATE_POLL
                with patch.object(gate, "_run_readings", sampled):
                    meanwhile()
                return readings
            with patch.object(gate, "_run_readings", sampling):
                return look()

        self.sample(free=2050)
        status = lambda: int(gate.host_status_line().split("heavy suites: ")[1].split()[0])
        for look, starting, settled, alone in (
                (lambda: gate.places(*COST), 0, 2, 2), (self.granted, 0, 2, 2),
                (lambda: gate.fits_whole("true", self.root), False, True, True),
                (gate.whole_checks_that_fit, 2, 4, 2), (status, 2, 4, 2)):
            with self.subTest(starting=starting, settled=settled), self.request() as hold:
                for ago, want in ((gate.GATE_POLL - 1, starting), (gate.GATE_POLL, settled),
                                  (-2 * gate.GATE_POLL - 1, settled)):    # the clock was set back
                    age_turns(hold, ago)
                    self.assertEqual(during(look), want)
                self.assertEqual(during(look, hold.release), alone)
                with ExitStack() as rivals:
                    self.assertEqual(during(look, lambda: age_turns(
                        rivals.enter_context(self.request()), 0)), starting)

    def test_the_estimate_counts_turns_once_its_last_sample_ends(self):
        self.sample(free=1500)
        with self.request(), ExitStack() as rivals:
            self.sample(free=2500)
            read, meanwhile = host.host_readings, []

            def reading(**modes):
                if modes.get("memory_only"):
                    meanwhile.pop()()
                return read(**modes)

            def acquire():
                with patch.object(gate, "suite_cost", return_value=(None, 1, 1000)):
                    self.assertEqual(len(rivals.enter_context(self.request()).slots), 1)

            with patch.object(host, "host_readings", reading):
                for change, want in ((acquire, 2), (rivals.close, 3)):
                    meanwhile.append(change)
                    self.assertEqual((gate.derived_heavy_limit(), meanwhile), (want, []))

    def test_a_start_takes_room_of_each_group_it_runs_in(self):
        groups = lambda *names: {"memory_groups": [
            [str(self.root / name), 1300, 2000] for name in names]}
        for at, limits, more, estimate in (
                ("all/acme", groups("all/acme"), 0, 0), ("all/widget", groups("all/widget"), 2, 2),
                ("all/widget", groups("all/widget", "all"), 0, 0),
                ("all/acme", {"unit_memory_max_headroom_mb": 1300}, 0, 0),    # no cap named
                ("all/widget", {"unit_memory_max_headroom_mb": 1300}, 2, 6),
                ("all/widget", {"unit_limits": [[700, 2000, 700, "widget"]]}, 2, 2),
                ("all/widget", SLICE, 2, 2), ("all", SLICE, 0, 0), ("login", SLICE, 6, 0)):
            self.join("all/acme")
            self.sample(free=2050)
            with self.subTest(at=at, limits=limits), self.request() as hold, patch.object(
                    orch, "slice_cgroup", return_value=self.root / ("all" if at == "login" else at)):
                self.join(at)
                self.sample(free=5000, **limits)
                self.assertEqual(self.looks(hold), (more, more, estimate))
                self.assertEqual(gate.fits_whole("true", self.root), more > 0)

    def test_an_unread_mtime_keeps_the_price_and_the_grant(self):
        first, fstat = gate.gate_lock(None, 0), os.fstat

        def failing(fd):
            if os.readlink(f"/proc/self/fd/{fd}") == str(first):
                raise OSError(errno.EIO, "metadata")
            return fstat(fd)

        self.sample(free=5000)
        with ExitStack() as holder:
            with patch.object(gate, "suite_cost", return_value=(None, 1, 3500)):
                age_turns(holder.enter_context(self.request()))
            with patch.object(os, "fstat", failing):
                self.assertEqual((gate.places(*COST), self.granted()), (1, 1))
        self.sample(free=1500)
        with patch.object(os, "fstat", failing), self.request() as hold:
            self.assertEqual([slot.name for slot in hold.slots], [str(first)])
            self.assertEqual(gate._heavy_held()[0][:2], COST)

    def test_only_a_measured_start_holds_room_back(self):
        for change in ((config, "STATE", self.root), (gate, "suite_cost", SUITE_COST),
                       (host, "cpu_room", lambda: 8)):
            self.enterContext(patch.object(*change))
        path, *estimate = gate.suite_cost(SUITE, self.root, None)
        self.sample(free=2230)    # three at the estimate, two at 500 MiB
        with self.request() as hold:
            pieces = [hold.take(lambda: False) for _ in range(3)]
            self.assertEqual((hold.idle, gate.places(*COST)), ([], 2))
            age_turns(hold)
            [hold.give(slot) for slot in pieces]
            gate.write_suite_cost(path, {"mem_mb": 400})
            hold.suite(measured := gate.suite_cost(SUITE, self.root, None)[1:])
            self.assertEqual(measured, tuple(estimate))    # it costs as much
            for places in (2, 1, 0):    # a price alone starts nothing, then each piece does
                self.assertEqual(gate.places(*COST), places)
                hold.take(lambda: False)

    def test_turns_follow_available_memory_and_pressure(self):
        hosts = ((5000, 1000), (50000, 10000), (5000, 0))
        for (total, reserve), group in product(hosts, (GROUP, {})):
            self.settings.write_text("min_free_mb = 0\n" if reserve == 0 else "")
            self.sample(total, reserve + 1130, slice_memory_pressure=0, **group)
            with self.subTest(total=total, reserve=reserve, group=group), self.request() as hold:
                self.assertEqual([cost[:2] for cost in gate._heavy_held()], [COST] * 2)
                self.assertFalse(gate.fits_whole(SUITE, self.root))
                self.sample(total, reserve + 130, **group)
                with self.request() as second:
                    self.assertIsNone(second)
                age_turns(hold)
                for pressure, more in ((11, 0), (10, 3)):
                    self.sample(total, reserve + 1500, slice_memory_pressure=pressure, **group)
                    self.assertEqual(gate.places(*COST), more)
                    added, _ = hold.more(hold.slots, 0, COST)
                    hold.slots += added
                    self.assertEqual(len(gate._heavy_held()), 2 + more)

    def test_a_full_table_charges_the_grant_to_its_group(self):
        from test_capacity_reserve_before_slots import descriptors

        os.environ["AK_CGROUP_ROOT"] = str(self.root)
        membership = Path(os.environ["AK_CGROUP_FILE"])
        flock = fcntl.flock

        def move_on_lock(slot, flags):
            flock(slot, flags)
            if owner == "widget" and Path(slot.name).name == ".heavy-costs":
                membership.write_text("0::/widget/check\n")

        for owner, sibling in (("acme", "widget"), ("widget", "acme")):
            with self.subTest(owner=owner), ExitStack() as stack:
                membership.write_text("0::/acme/check\n")
                self.sample(free=1500)
                # The sibling leaves a second turn file for the next admission to open.
                free = 2 + gate.gate_lock(None, 1).exists()
                with descriptors(free), patch.object(fcntl, "flock", move_on_lock):
                    held = stack.enter_context(self.request())
                self.assertEqual(len(held.slots), 1)
                for group, want in ((owner, 0), (sibling, 1)):
                    membership.write_text(f"0::/{group}/check\n")
                    self.sample(free=5000, memory_groups=[[str(self.root / group), 500, 500]])
                    self.assertEqual(gate.places(*COST), want)
                    with self.request() as grant:
                        self.assertEqual(len(grant.slots) if grant else 0, want)
                        if grant:
                            self.assertCountEqual(gate._heavy_held(), [
                                (*COST, self.root / name / "check", 0) for name in (owner, sibling)])

    def test_growth_counts_the_new_holder_of_a_shed_turn(self):
        self.settings.write_text("min_free_mb = 1930\n")
        self.sample(8000, 2930)
        with self.request() as hold:
            hold.take(lambda: False)
            spare, = hold.idle
            age_turns(hold)
            self.sample(8000, 7500)
            flock = fcntl.flock
            polls = []

            def after_unlock(slot, flags):
                flock(slot, flags)
                if slot is spare and flags == fcntl.LOCK_UN:
                    with patch.object(gate, "suite_cost", return_value=(None, 1, 5200)), \
                            self.request() as rival:
                        self.assertEqual([fh.name for fh in rival.slots], [spare.name])
                        age_turns(rival)
                        added, limit = hold.more(hold.slots, 0, COST)
                        polls.append((len(added), limit))

            with patch.object(fcntl, "flock", after_unlock):
                hold.shed()
            self.assertEqual(polls, [(0, 2)])

    def test_at_rest_whole_fits_once_even_when_holders_have_yet_to_use_memory(self):
        for total, pieces in ((5000, 8), (50000, 80)):
            for group in ({}, {"slice_memory_used_mb": 0, "slice_memory_high_mb": total}):
                with self.subTest(total=total, group=group):
                    self.sample(total, total - 1, **group)
                    self.assertFalse(gate.fits_whole(SUITE, self.root))
                    self.sample(total, total, **group)
                    self.assertTrue(gate.fits_whole(SUITE, self.root))
                    with self.request() as hold, self.request() as second:
                        self.assertEqual((len(hold.slots), second, gate.places(1, 250)), (pieces, None, 0))

    def test_reserve_once_on_host_and_independent_group_limits(self):
        self.sample(free=5000, **GROUP)
        self.assertEqual(gate.places(*COST), 7)
        for limits, places in (({"unit_limits": [[500, 3000]]}, 5),
                               ({"unit_memory_max_headroom_mb": 2000}, 4),
                               ({"check_cpu_limit": 3}, 3)):
            self.sample(free=5000, **GROUP, **limits)
            self.assertEqual(gate.places(*COST), places)
        self.sample(free=None, **GROUP)
        self.assertEqual(gate.places(*COST), 7)
        self.sample(free=None, slice_memory_used_mb=0, slice_memory_high_mb=6000)
        self.assertEqual(gate.places(*COST), 8)

    def test_real_cgroup_reserve_and_single_window_sampling(self):
        membership, mb = self.root / "cgroup", 1024**2
        main, runs = self.root / "live.slice", self.root / "live.slice/runs.slice"
        own, peer = runs / "acme.scope", runs / "widget.scope"
        for scope in (own, peer):
            scope.mkdir(parents=True)
            (scope / "cpu.weight").write_text(f"{host.CPU_WEIGHT_MAX}\n")
        for path, text in ((membership, "0::/live.slice/runs.slice/acme.scope\n"),
                           (main / "memory.max", str(4500 * mb)),
                           (main / "memory.stat", "inactive_file 0\n"),
                           (runs / "cpu.max", "400000 100000\n")):
            path.write_text(text)
        os.environ.update(AK_CGROUP_FILE=str(membership), AK_CGROUP_ROOT=str(self.root))
        counters = [group / "cpu.stat" for group in (self.root, main, runs, peer)]
        def set_mem(free, pressure=0, *, used=0):
            (self.root / "meminfo").write_text(f"MemTotal: 5120000 kB\nMemAvailable: {free * 1024} kB\n")
            (main / "memory.pressure").write_text(f"some avg10={pressure}.00 avg60={pressure}.00 avg300=0.00 total=0\n")
            (main / "memory.current").write_text(str(used * mb))
        for obj, name, val in ((host, "PROC", self.root), (host, "cpu_count", lambda: 4),
                               (host, "_check_cpu_limit", lambda *_: None),
                               (orch, "slice_cgroup", lambda: main), (orch, "run_slice_cgroup", lambda: runs)):
            self.enterContext(patch.object(obj, name, val))
        for free, pressure, rate, want in ((2130, 0, 0, 2), (5000, 11, 0, 1), (5000, 0, 3, 1)):
            set_mem(5000)
            [c.write_text("usage_usec 0\n") for c in counters]
            clock, sleeps = [0], []
            def sleep(sec, f=free, p=pressure, r=rate):
                sleeps.append(sec)
                clock[0] += round(sec * 1_000_000_000)
                set_mem(f, p)
                [c.write_text(f"usage_usec {round(r * clock[0] / 1_000)}\n") for c in counters]
            with self.subTest(free=free, pressure=pressure, rate=rate), \
                    patch.object(host.time, "sleep", sleep), patch.object(host.time, "monotonic_ns", lambda: clock[0]):
                with self.request() as hold:
                    self.assertEqual((len(hold.slots), len(sleeps)), (want, 1))
                set_mem(5000)
                self.assertFalse(gate.fits_whole(SUITE, self.root))
        (main / "memory.high").write_text(str(2000 * mb))
        set_mem(300, used=200)
        with patch.object(host.time, "sleep", lambda _: set_mem(2500, used=1900)):
            snap = host.host_readings(slice_dir=main, cpu_dir=runs, all_limits=True)
        self.assertEqual((snap["free_mb"], snap["unit_limits"][0][0]), (2500, 1900))
        set_mem(2220)    # a start counts under a cap it shares with a sibling, above both
        (runs / "memory.max").write_text(str(2000 * mb))
        (runs / "memory.current").write_text(str(1150 * mb))
        with patch.object(host, "_cpu_rates", return_value={}), self.request() as hold:
            membership.write_text("0::/live.slice/runs.slice/widget.scope\n")
            self.assertEqual((len(hold.slots), gate.whole_checks_that_fit()), (1, 1))
            age_turns(hold)
            self.assertEqual(gate.whole_checks_that_fit(), 3)
        set_mem(5000)
        for file, shared in product(("memory.high", "memory.max"), (True, False)):
            sub = self.root / f"{file}-{shared}"
            sub_runs = sub / "runs.slice"
            first, second = sub_runs / "acme.scope", sub_runs / "widget.scope"
            for group, cap in ((sub, 4500), (first, 2000), (second, 2000), *((sub_runs, 2000),) * shared):
                group.mkdir(parents=True, exist_ok=True)
                (group / ("memory.max" if group == sub else file)).write_text(str(cap * mb))
                (group / "memory.current").write_text("0")
                (group / "memory.stat").write_text("inactive_file 0\n")
            membership.write_text(f"0::/{first.relative_to(self.root)}\n")
            with self.subTest(file=file, shared=shared), patch.object(host, "_cpu_rates", lambda *_: {}), \
                    patch.object(host, "cpu_count", lambda: 16), \
                    patch.object(orch, "slice_cgroup", return_value=sub), \
                    patch.object(orch, "run_slice_cgroup", return_value=sub_runs), self.request() as hold:
                self.assertEqual((len(hold.slots), hold.more(hold.slots, 0, COST)[0], gate.places(*COST)), (4, [], 0))
                membership.write_text(f"0::/{second.relative_to(self.root)}\n")
                self.assertEqual(gate.fits_whole(SUITE, self.root), not shared)
                with self.request() as sibling:
                    self.assertEqual(len(sibling.slots) if sibling else 0, 0 if shared else 4)
                    self.assertEqual(gate.places(*COST), 0)

    def test_explicit_reserve_even_without_total_and_config_mid_edit(self):
        self.assertEqual(config.min_free_mb(0), 3072)
        self.assertEqual(gate.resource_limits({"free_mb": 2130})[0], 3072)
        for total in (None, 0):
            self.sample(total)
            self.assertEqual(gate.places(*COST), 4)
        self.settings.write_text("min_free_mb = 600\n")
        for total in (None, 5000):
            self.sample(total, **GROUP)
            self.assertEqual(gate.places(*COST), 3)
            with patch.dict(os.environ, {"AK_MIN_FREE_MB": "0"}):
                self.assertEqual(gate.places(*COST), 4)
            with patch.dict(os.environ, {"AK_MIN_FREE_MB": "1500"}):
                self.assertEqual(gate.places(*COST), 1)
        self.settings.write_text("min_free_mb = ")
        self.sample(free=5000, **GROUP, unit_memory_max_headroom_mb=1000)
        self.assertEqual(gate.places(*COST), 2)

    def test_first_turn_progress_and_pinned_ordinary_suites(self):
        self.sample(**GROUP)
        self.assertEqual(gate.whole_checks_that_fit(), 2)
        self.sample(slice_memory_pressure=11)
        self.assertEqual(gate.places(*COST), 0)
        self.assertFalse(gate.fits_whole(SUITE, self.root))
        with self.request() as hold:
            self.assertEqual(len(hold.slots), 1)
            with self.request("true") as second:
                self.assertIsNone(second)
            self.settings.write_text("max_gates = 2\n")
            with self.request("true") as second, self.request("true") as third:
                self.assertIsNotNone(second)
                self.assertIsNone(third)
            self.settings.write_text("max_gates = 0\n")
            with self.request("true", wait=True, until=lambda _: self.fail("waited")) as uncapped:
                self.assertIsNone(uncapped)


if __name__ == "__main__":
    unittest.main()
