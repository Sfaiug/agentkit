"""A check charges held turns to precisely the memory ceilings it shares with their holders:
under one full group a sibling gets none before usage rises, beside it under its own ceiling it
gets its share, and a holder on older code, naming no group, may share any.  Offline: temporary
HOME/RUNS, AK_CGROUP_ROOT and /proc."""

from contextlib import contextmanager
from itertools import product
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, host, orch  # noqa: E402

SUITE, COST, MB = "echo $AK_SHARD", (1, 500), 1024 ** 2


class SiblingClaims(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix=".ak-test-sibling-claims-", dir=REPO)))
        self.cg, self.membership = self.root / "cg", self.root / "cgroup"
        self.main = self.cg / "main.slice"
        self.runs = self.main / "runs.slice"
        env = {key: value for key, value in os.environ.items()
               if key not in ("AK_HOST_READINGS", "AK_MAX_RUNS", "AK_MIN_FREE_MB")}
        self.enterContext(patch.dict(os.environ, {
            **env, "HOME": str(self.root), "AK_CGROUP_ROOT": str(self.cg),
            "AK_CGROUP_FILE": str(self.membership)}, clear=True))
        (self.root / "meminfo").write_text("MemTotal: 67108864 kB\nMemAvailable: 67108864 kB\n")
        for target, name, value in (
                (config, "HOME", self.root), (config, "RUNS", self.root / "runs"),
                (host, "PROC", self.root), (host, "cpu_count", lambda: 16),
                (host, "_cpu_rates", lambda *_: {}), (host, "kept_cpu", lambda *_: None),
                (host, "_check_cpu_limit", lambda *_: None),
                (orch, "slice_cgroup", lambda: self.main),
                (orch, "run_slice_cgroup", lambda: self.runs),
                (gate, "suite_cost", lambda *_: (self.root / "suite.json", *COST))):
            self.enterContext(patch.object(target, name, value))

    def build(self, file="memory.max", shared=False, nested=False, usage="read"):
        """Sibling scopes of 2000 MiB in the runs slice, itself at 2000 MiB where `shared`, under
        the 4500 MiB cap of ak's slice: each check runs in one, or in a child of it (`nested`)."""
        shutil.rmtree(self.cg, ignore_errors=True)
        scopes = [self.runs / "acme.scope", self.runs / "widget.scope"]
        ceilings = {self.main: ("memory.max", 4500), **{scope: (file, 2000) for scope in scopes}}
        if shared:
            ceilings[self.runs] = (file, 2000)
        for group, (name, mb) in ceilings.items():
            group.mkdir(parents=True, exist_ok=True)
            (group / name).write_text(str(mb * MB))
            if usage != "no current":
                (group / "memory.current").write_text("0")
            if usage == "read":
                (group / "memory.stat").write_text("inactive_file 0\n")
        checks = [scope / "check" if nested else scope for scope in scopes]
        for check in checks:
            check.mkdir(exist_ok=True)
        return checks

    def join(self, group):
        self.membership.write_text(f"0::/{group.relative_to(self.cg)}\n")

    @contextmanager
    def request(self, command=SUITE):
        hold = gate._acquire_gate_turn(None, None, None, command, self.root,
                                       context={"repo": str(self.root)}, wait=False)
        try:
            yield hold
        finally:
            if hold:
                hold.release()

    def say(self, hold, holder, group):
        """What `hold`'s turns say, rewritten as a holder from before groups or before costs
        says it, or as one running in another cgroup root."""
        text = {"no group": json.dumps({"cpus": COST[0], "mem_mb": COST[1]}), "no cost": "",
                "other root": json.dumps({"cpus": COST[0], "mem_mb": COST[1], "cgroup": str(
                    self.root / "other" / group.relative_to(self.cg))})}.get(holder)
        for slot in hold.slots if text is not None else ():
            slot.truncate(0)
            slot.write(text)
            slot.flush()

    def test_held_turns_count_under_each_group_their_holder_runs_in(self):
        for file, shared, nested, usage, holder in product(
                ("memory.high", "memory.max"), (True, False), (False, True),
                ("read", "no stat", "no current"), ("named", "no group", "no cost", "other root")):
            first, second = self.build(file, shared, nested, usage)
            self.join(first)
            with self.subTest(file=file, shared=shared, nested=nested, usage=usage,
                              holder=holder), self.request() as hold:
                self.assertEqual(len(hold.slots), 4)
                self.say(hold, holder, first)
                # Its own turns fill its 2000 MiB though none has used a byte yet.
                self.assertEqual(hold.more(hold.slots, 0, COST)[0], [])
                self.assertEqual(gate.places(*COST), 4 if holder == "other root" else 0)
                self.join(second)
                blocked = holder in ("no group", "no cost") or shared and holder == "named"
                self.assertEqual(gate.fits_whole(SUITE, self.root), not blocked)
                for command, turns in ((SUITE, 4), ("true", 1)):
                    with self.request(command) as sibling:
                        self.assertEqual(len(sibling.slots) if sibling else 0,
                                         0 if blocked else turns)

    def test_a_ceiling_bounds_reservations_whatever_of_its_use_is_read(self):
        scope = self.build()[0]
        self.join(scope)
        for stat, current, free, places in (("inactive_file 1048576000\n", 1500, 1500, 3),
                                            (None, 1500, 500, 1), (None, None, None, 4)):
            (scope / "memory.stat").unlink(missing_ok=True)
            (scope / "memory.current").unlink(missing_ok=True)
            if stat:
                (scope / "memory.stat").write_text(stat)
            if current:
                (scope / "memory.current").write_text(str(current * MB))
            with self.subTest(stat=stat, current=current):
                # Unread use is no room: the ceiling alone bounds what turns reserve.
                self.assertIn((str(scope), free, 2000),
                              host.host_readings(check=True)["memory_groups"])
                with patch.object(host, "_read_number", wraps=host._read_number) as read:
                    self.assertEqual(gate.places(*COST), places)
                # One reading of its use, a second could tell the same decision another, and
                # none of the uncapped runs slice's, which bounds nothing.
                paths = [call.args[0] for call in read.call_args_list]
                self.assertEqual((paths.count(scope / "memory.current"),
                                  paths.count(self.runs / "memory.current")), (1, 0))

        def sampling(*_):
            (scope / "memory.current").write_text(str(2000 * MB))
            return {}
        # Use read after CPU sampling, as it rose while that ran, leaves no room.
        with patch.object(host, "_cpu_rates", sampling):
            self.assertEqual(gate.places(*COST), 0)

    def test_a_slice_bounds_and_charges_only_what_runs_in_it(self):
        inside, outside = self.build()[1], self.cg / "session.slice"
        outside.mkdir()
        for group in (outside, self.main):
            (group / "memory.max").write_text(str(2000 * MB))
        for holder, caller in ((outside, inside), (inside, outside)):
            self.join(holder)
            with self.subTest(caller=caller.name), self.request() as hold:
                self.assertEqual(len(hold.slots), 4)
                self.join(caller)
                self.assertEqual((gate.places(*COST), gate.fits_whole(SUITE, self.root)), (4, True))
                with self.request() as sibling:
                    self.assertEqual(len(sibling.slots), 4)

    def test_a_snapshot_naming_no_group_bounds_the_checks_own_turns(self):
        def sample(**limits):
            os.environ["AK_HOST_READINGS"] = json.dumps({
                "cpus": 16, "free_mb": 65536, "slice_memory_used_mb": 0,
                "slice_memory_high_mb": 4500, **limits})
        for room, full in (({"unit_limits": [[0, 2000]]}, {"unit_limits": [[2000, 2000]]}),
                           ({"unit_memory_max_mb": 2000, "unit_memory_max_headroom_mb": 2000},
                            {"unit_memory_max_mb": 2000, "unit_memory_max_headroom_mb": 0})):
            sample(**room)
            with self.subTest(room=room), self.request() as hold:
                self.assertEqual(len(hold.slots), 4)
                self.assertEqual(hold.more(hold.slots, 0, COST)[0], [])
                sample(**full)
                for command in (SUITE, "true"):
                    with self.request(command) as sibling:
                        self.assertIsNone(sibling)

    def test_a_first_turn_and_an_owner_pin_still_hold(self):
        first, second = self.build(shared=True)
        (first / "memory.current").write_text(str(2000 * MB))
        self.join(first)
        with self.request() as hold:
            self.assertEqual(len(hold.slots), 1)
            with self.request("true") as derived:
                self.assertIsNone(derived)
            (self.root / config.CONFIG_NAME).write_text("max_gates = 2\n")
            with self.request("true") as pinned:
                self.assertIsNotNone(pinned)


if __name__ == "__main__":
    unittest.main()
