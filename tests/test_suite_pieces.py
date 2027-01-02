"""Opted-in suites share a checkout, host capacity and ceiling; retries run alone.

Offline: temporary HOME, injected host/cgroup readings and short fixture commands.
"""

from collections import Counter
from contextlib import closing, ExitStack
import errno
import fcntl
from io import BytesIO
import itertools
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.clock import Clock
from fixtures.sandbox import account_home
from agentkit import (config, gate, gitcall, helper, history, host, land, landing_history,
                      orch, prompts, roundloop, suite_times, verification_result, worker)
from agentkit import record
from agentkit.run import RUN_CPU_WEIGHT
from test_red_target import make_loop, make_repos

ROOM = {"cpus": 4, "load": 0, "free_mb": 8192, "mem_total_mb": 16384,
        "slice_cpu_quota": 4, "slice_cpu_used": 0,
        "slice_memory_high_mb": 820, "slice_memory_used_mb": 0}
SUITE = 'printf "piece %s\\n" "${AK_SHARD:-all}"'
# Full checks that may retry early: a configured helper alone holds back only a landing.
EARLY = ({"kind": "landing"}, {"kind": "tip"}, {"kind": "tip", "takers": ("vm",)})


class SuitePieces(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-suite-pieces-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(account_home(self.root))
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AK_HOST_READINGS": json.dumps(ROOM),
            # the line's checker runs this at the top CPU weight, where a turn samples the real
            # slice beside the injected readings: in no cgroup it samples none
            "AK_CGROUP_FILE": str(self.root / "no-cgroup"),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        os.environ.pop("AK_MIN_FREE_MB", None)
        config.ensure_dirs()
        self.stack.enter_context(patch.object(gitcall, "dirty_paths", return_value=[]))
        self.stack.enter_context(patch.object(worker, "kill_marked"))
        self.stack.enter_context(patch.object(gate, "_running_commands", return_value=["fixture"]))
        self.stack.enter_context(patch.object(worker, "ACTIVITY_POLL", 0.01))
        self.run_dir = config.RUNS / "fixture"
        self.run_dir.mkdir()
        record.save_state(self.run_dir, {"run_id": "fixture", "state": "running",
                                        "repo": str(self.root), "round_summaries": []})
        self.logs = []

    def check(self, commands=None, **kwargs):
        # the run's own ceiling: real boxed pieces on a loaded landing host outlast a short one
        return gate.run_done_when(commands or [SUITE], self.root,
                                  self.run_dir / "gate.log", set(),
                                  log=self.logs.append, run_dir=self.run_dir, **kwargs)

    def test_pieces_get_separate_headers_and_one_command_outcome(self):
        with patch.dict(os.environ, {"AK_SHARD": "99/99"}):
            ok, text = self.check()
        self.assertTrue(ok, text)
        for shard in ("1/2", "2/2"):
            self.assertIn(f"--- AK_SHARD={shard} ---\n[exit 0]\npiece {shard}", text)
        self.assertEqual(prompts.done_when_counts(text, [SUITE]), (1, 1))
        self.assertEqual((self.run_dir / "gate.log").read_text(), text)
        self.assertEqual(list(self.run_dir.glob("*-piece-*.log")), [])

    def test_live_output_keeps_whole_lines_under_their_piece(self):
        live, calls = BytesIO(), Counter()
        barrier = threading.Barrier(2, timeout=3)
        raw = {shard: ("." * (3 * int(shard[0])) +
                      f"\nFAIL: broken {shard}\ndetail {shard}\ntail {shard}").encode()
               for shard in ("1/2", "2/2")}

        def limited(cmd, limit, env, output, activity, **_kw):
            shard = env["AK_SHARD"]
            calls[shard] += 1
            for _ in range(3 * int(shard[0])):
                output.write(b".")
                output.flush()
            self.assertEqual(Path(activity).read_bytes(), raw[shard].split(b"\n")[0])
            if calls[shard] == 1:
                barrier.wait()
                self.assertEqual(live.getvalue(), b"")
                barrier.wait()
            output.write(f"\nFAIL: broken {shard}\n".encode())
            output.write(f"detail {shard}\n".encode())
            output.write(f"tail {shard}".encode())
            output.flush()
            self.assertEqual(Path(activity).read_bytes(), raw[shard])
            return 1, "", False

        with patch.object(worker, "boxed", side_effect=limited):
            code, text, killed = gate.run_suite(
                SUITE, 10, cwd=self.root, activity=self.run_dir / "live.log",
                output=live, run_dir=self.run_dir)
        self.assertEqual((code, killed), (1, False))
        self.assertEqual(calls, {"1/2": 2, "2/2": 2})
        self.assertEqual(text, "\n\n".join(
            f"--- AK_SHARD={shard} ---\n[exit 1]\n{data.decode()}"
            for shard, data in raw.items()))
        closing = ("\n" + text + "\n").encode()
        self.assertTrue(live.getvalue().endswith(closing))
        progress = live.getvalue()[:-len(closing)]
        self.assertTrue(progress.endswith(b"\n"))
        headers = {f"--- AK_SHARD={shard} ---": shard for shard in raw}
        current, seen = None, Counter()
        for line in progress.decode().splitlines():
            if line in headers:
                self.assertNotEqual(current, headers[line])
                current = headers[line]
            else:
                self.assertNotIn("--- AK_SHARD=", line)
                seen[current, line] += 1
        self.assertEqual(seen, Counter({(shard, line): 2 for shard, data in raw.items()
                                        for line in data.decode().splitlines()}))

    def test_a_line_without_the_name_runs_once_without_an_inherited_shard(self):
        calls = []
        def limited(cmd, limit, env, **_kw):
            calls.append(env.get("AK_SHARD"))
            return 0, "", False
        with patch.object(worker, "boxed", side_effect=limited), \
                patch.dict(os.environ, {"AK_SHARD": "2/8"}):
            self.assertTrue(self.check(["true"])[0])
        self.assertEqual(calls, [None])

    def test_count_follows_memory_and_cpu_contention_and_never_drops_below_one(self):
        for readings, count in ((ROOM, 2), ({**ROOM, "slice_memory_high_mb": 1640}, 4),
                                ({**ROOM, "slice_cpu_used": 3}, 1),
                                ({**ROOM, "unit_limits": [[100, 500]]}, 1),
                                ({**ROOM, "slice_memory_used_mb": 820}, 1), ({}, 1)):
            with self.subTest(readings=readings), patch.dict(os.environ, {
                    "AK_HOST_READINGS": json.dumps(readings)}):
                ok, text = self.check()
                self.assertTrue(ok, text)
                self.assertEqual(text.count("--- AK_SHARD="), count)
                self.assertIn(f"--- AK_SHARD={count}/{count} ---", text)

    def test_a_check_at_the_top_cpu_weight_counts_lower_weighted_use_as_its_own(self):
        # The line's checker outweighs every run: the CPU builds use now is its for the taking.
        for quota in (4, None):
            busy = {**ROOM, "slice_cpu_quota": quota, "slice_cpu_used": 3.5,
                    "load": 3.5, "outside_cpu_used": 0, "slice_memory_high_mb": 4100}
            for kept, count in ((None, 2), (0.7, 8)):    # twice the places
                with self.subTest(quota=quota, kept=kept), patch.dict(os.environ, {
                        "AK_MAX_RUNS": "", "AK_HOST_READINGS": json.dumps(busy)}), \
                        patch.object(host, "kept_cpu", return_value=kept):
                    ok, text = self.check()
                    self.assertTrue(ok, text)
                    self.assertEqual(text.count("--- AK_SHARD="), count)

    def cgroups(self, busy, outside=0.0):
        """ak's slice, its runs slice and the run groups `busy` maps to (weight, cores used),
        plus `outside` cores used beside the runs slice.  Every counter, the slices' their
        sums, advances by those cores over each fake sleep, on a fake clock."""
        root = self.root / "cgroup"
        whole = root / "agentkit.slice"
        parent = whole / "agentkit-runs.slice"
        clock, used = [100_000_000_000], {}
        for name, (weight, cores) in busy.items():
            (parent / name).mkdir(parents=True)
            (parent / name / "cpu.weight").write_text(f"{weight}\n")
            used[parent / name] = cores
        totals = dict.fromkeys([*used, parent, whole], 0.0)
        def write():
            for path, total in totals.items():
                (path / "cpu.stat").write_text(f"usage_usec {total:.0f}\n")
        def sleep(delay):
            clock[0] += round(delay * 1_000_000_000)
            for path, cores in used.items():
                totals[path] += cores * delay * 1e6
            totals[parent] += sum(used.values()) * delay * 1e6
            totals[whole] += (sum(used.values()) + outside) * delay * 1e6
            write()
        write()
        membership = self.root / "membership"
        membership.write_text(f"0::/{(parent / 'lander-widget.scope').relative_to(root)}\n")
        self.stack.enter_context(patch.dict(os.environ, {
            "AK_CGROUP_ROOT": str(root), "AK_CGROUP_FILE": str(membership)}))
        self.stack.enter_context(patch.object(orch, "slice_cgroup", return_value=whole))
        self.stack.enter_context(patch.object(orch, "run_slice_cgroup", return_value=parent))
        self.stack.enter_context(patch.object(host.time, "sleep", side_effect=sleep))
        self.stack.enter_context(patch.object(host.time, "monotonic_ns", side_effect=lambda: clock[0]))
        return whole, parent

    def test_only_lower_weighted_siblings_use_is_free_to_the_top_weight(self):
        # A lander at the same weight shares alike, its own use is its own, and nothing
        # beside the runs slice yields: of 4.3 cores in use only the build's 0.8 is taken.
        top = host.CPU_WEIGHT_MAX
        whole, parent = self.cgroups({"lander-widget.scope": (top, 0.5),
                                      "lander-acme.scope": (top, 2.0),
                                      "agentkit-run-build.scope": (RUN_CPU_WEIGHT, 0.8)}, outside=1.0)
        self.assertAlmostEqual(host.kept_cpu(whole), 3.5)
        (parent / "lander-widget.scope" / "cpu.weight").write_text(f"{RUN_CPU_WEIGHT}\n")
        self.assertIsNone(host.kept_cpu(whole))
        (parent / "lander-widget.scope" / "cpu.weight").unlink()
        self.assertIsNone(host.kept_cpu(whole))

    def test_injected_readings_never_read_the_real_cgroups(self):
        # A suite's own check may run at the top weight: the injected readings stay the truth.
        whole, _ = self.cgroups({"lander-widget.scope": (host.CPU_WEIGHT_MAX, 0.5),
                                 "agentkit-run-build.scope": (RUN_CPU_WEIGHT, 0.8)})
        root = os.environ.pop("AK_CGROUP_ROOT")     # the same tree, as the machine's own
        with patch.object(host, "CGROUP_ROOT", root):
            self.assertIsNone(host.kept_cpu(whole))

    def landing_pieces(self, used):
        """Pieces a landing check adds beside two running pieces, the slice read as `used`."""
        busy = {**ROOM, "slice_cpu_used": used, "slice_memory_high_mb": 41000}
        self.stack.enter_context(patch.dict(os.environ, {
            "AK_MAX_RUNS": "", "AK_HOST_READINGS": json.dumps(busy)}))
        for index in range(2):
            holder = self.stack.enter_context(gate.gate_lock(None, index).open("a"))
            fcntl.flock(holder, fcntl.LOCK_EX)
        context = {"repo": str(self.root), "run_id": "widget", "landing": True, "since": 1}
        with gate.gate_turn(None, self.root / "gate.log", None, SUITE, self.root, context=context):
            return len(gate._GATE_HELD.hold.slots)

    def test_running_landing_pieces_are_not_counted_free_again(self):
        # Another lander's two pieces keep their 2 cores; only the build's 0.8 of the 3.3
        # in use can be taken: 4 - 2.5 cores fit two more pieces, not three.
        top = host.CPU_WEIGHT_MAX
        self.cgroups({"lander-widget.scope": (top, 0.5), "lander-acme.scope": (top, 2.0),
                      "agentkit-run-build.scope": (RUN_CPU_WEIGHT, 0.8)})
        self.assertEqual(self.landing_pieces(3.3), 2)

    def test_a_build_burst_after_another_reading_takes_nothing_held(self):
        # The slice read 2.8 while the build idled; it uses 1.2 now. The other lander's 2.8
        # stays its own: 4 - 2.8 cores fit one more piece, not three.
        top = host.CPU_WEIGHT_MAX
        self.cgroups({"lander-widget.scope": (top, 0.0), "lander-acme.scope": (top, 2.8),
                      "agentkit-run-build.scope": (RUN_CPU_WEIGHT, 1.2)})
        self.assertEqual(self.landing_pieces(2.8), 1)

    def test_hard_memory_caps_bound_pieces_at_admission_and_without_a_turn(self):
        root = self.root / "cgroups"
        part = root / "agentkit.slice"
        scope = part / "agentkit-run-acme.scope"
        scope.mkdir(parents=True)
        proc = self.root / "proc"
        proc.mkdir()
        (proc / "meminfo").write_text("MemAvailable: 33554432 kB\nMemTotal: 33554432 kB\n")
        (proc / "loadavg").write_text("0 0 0\n")
        membership = proc / "cgroup"
        membership.write_text("0::/agentkit.slice/agentkit-run-acme.scope\n")
        for high, cap, used, parent_high, parent_cap, parent_used, count in (
                ("max", 1024, 0, 16384, "max", 0, 2),
                ("max", 1024, 250, 16384, "max", 250, 1),
                (4096, 1024, 0, 16384, "max", 0, 2),
                ("max", 4096, 0, 16384, 1024, 0, 2),
                ("max", 4096, 0, 16384, 2048, 1248, 1),
                ("max", 4096, 0, 512, "max", 0, 1)):
            with self.subTest(cap=cap, used=used, parent_cap=parent_cap):
                for directory, values in ((scope, (high, cap, used)),
                                          (part, (parent_high, parent_cap, parent_used))):
                    for name, value in zip(("memory.high", "memory.max", "memory.current"), values):
                        (directory / name).write_text("max" if value == "max" else str(value * 1024**2))
                    (directory / "memory.stat").write_text("inactive_file 0\n")
                with patch.dict(os.environ, {"AK_HOST_READINGS": ""}), \
                        patch.object(host, "PROC", proc), patch.object(host, "cpu_count", return_value=64):
                    readings = host.host_readings(cgroup_file=membership, cgroup_root=root,
                                                  slice_dir=part)
                self.assertEqual(gate.derived_heavy_limit(readings, running=0, unit=True), count)
                # A count for no check still reads the slice; a run cap bounds a check's turns.
                self.assertEqual(gate.derived_heavy_limit(readings, running=0),
                                 int((parent_high - parent_used) / gate.HEAVY_MEM_MB))
                without_slice = {key: value for key, value in readings.items()
                                 if not key.startswith("slice_")}
                self.assertEqual(gate.derived_heavy_limit(without_slice, running=0, unit=True), count)
                soft_room = parent_high - parent_used if high == "max" else high - used
                self.assertEqual(gate.derived_heavy_limit(without_slice, running=0),
                                 int(soft_room / gate.HEAVY_MEM_MB))
                for turn in ("", "0"):
                    with patch.dict(os.environ, {"AK_MAX_RUNS": turn,
                                                 "AK_HOST_READINGS": json.dumps(readings)}):
                        ok, text = self.check()
                    self.assertTrue(ok, text)
                    self.assertEqual(text.count("--- AK_SHARD="), count * (2 - bool(turn)))

    def local_split(self, repeat=1, *, first=1, known=(), names=True, last=False, asks=None,
                    blamed=False, split_attempts=None):
        # Two turns, no more available. The second stays occupied until we see what
        # took the first one's place, even on a gate that just starts piece three.
        sibling, release = threading.Event(), threading.Event()
        slots = [self.stack.enter_context((self.root / str(i)).open("a")) for i in range(2)]
        hold = gate._GateHold(ExitStack(), slots)
        self.calls, self.raw, self.pieces, self.confirmed, self.flaky = [], {}, {}, {}, []
        red = "4/4" if last else "1/4"

        def boxed(*_args, env, only, ran, failed, flaky, output, on_timeout, **_kw):
            shard = env["AK_SHARD"]
            if only is not None:
                self.assertEqual((shard, only), ("1/1", ["a"]))
                self.calls.append("alone")
                release.set()
                answer = repeat if repeat == 1 or self.calls.count("alone") == 1 else 0
                if isinstance(answer, Exception):
                    raise answer
                if answer == "silence":
                    on_timeout("silence", 101)
                    return worker.TIMEOUT, "", True
                if answer == "wrong":
                    ran.append("b")
                    return 0, "", False
                ran.extend(only)
                if not gate.ran_to_end(answer):
                    flaky.append("interrupted")
                if answer:
                    failed.extend(only)
                    output.write(b"isolated failure\n")
                return answer, "", False
            self.calls.append(shard)
            if shard == "2/4":
                sibling.set()
                self.assertTrue(release.wait(10))
                self.calls.append("released")
            if shard == "3/4":
                release.set()
            if shard == "1/4":
                self.assertTrue(sibling.wait(10))
            if shard == red and self.calls.count(red) == 1:
                if names:
                    ran.append("a")
                    failed.append("a")
                output.write(b"original failure\n")
                return first, "", False
            return 0, "", False

        with patch.object(gate._GATE_HELD, "hold", hold, create=True), \
                patch.object(gate._GATE_HELD, "here", asks, create=True), \
                patch.object(host, "cpu_room", return_value=0), \
                patch.object(hold, "give", wraps=hold.give) as give, \
                patch.object(worker, "boxed", boxed):
            code, text, killed = gate.run_suite(
                SUITE, 60, cwd=self.root, activity=self.run_dir / "gate.log",
                output=BytesIO(), raw=self.raw, pieces=self.pieces, confirmed=self.confirmed,
                flaky=self.flaky, known=known, blamed=blamed, split_attempts=split_attempts,
                on_timeout=lambda why, pid: self.fail(f"discarded stop reported: {why} {pid}"))
        self.assertFalse(killed, text)
        # Only the early repeat takes a turn among the named retries.
        whole = sum("/4" in call for call in self.calls)
        self.assertEqual(sum(call.args[0] is not None for call in give.call_args_list),
                         whole + (self.calls[2] == "alone"))
        self.assertEqual(hold.idle, hold.slots)
        self.assertEqual(self.pieces, {f"{i}/4": code if i == 1 else 0 for i in range(1, 5)})
        self.assertCountEqual(self.calls[:2], ["1/4", "2/4"])
        self.assertEqual(self.calls.count("3/4"), 1)
        self.assertEqual(self.calls.count("4/4"), 1 + last)
        self.assertFalse(list(self.run_dir.glob("*-piece-*.log")))
        return code, text

    def test_repeat_failure_takes_the_next_turn_and_decides_the_piece(self):
        for asks, first, known in ((None, 1, ()), ("helper busy", 2, ["other"])):
            with self.subTest(asks=asks, first=first, known=known):
                code, text = self.local_split(asks=asks, first=first, known=known)
                self.assertEqual(self.calls[2], "alone")
                self.assertEqual(self.raw["1/4"], [first, 1, 1])
                self.assertEqual(code, 1)
                self.assertEqual(self.confirmed, {"1/4": ["a"]})
                self.assertEqual(self.flaky, [])
                self.assertIn("its failed tests failed again, run alone\nisolated failure", text)

    def late_red(self, answer, during=None, *, kind="landing", takers=()):
        # A competitor can lock the failed piece's turn for the entire poll. The last
        # sibling stays out until the newly admitted turn is returned, even on a red.
        excluded = during in ("known", "blamed", "chosen", "short", "away", "lost") or (
            kind == "landing" and takers)
        last, release, finished, lost = (threading.Event() for _ in range(4))
        # "away" came with the suite and starts nothing; "lost" joins it and loses its one piece.
        vm = helper.Away("vm", "k", "acme", "img", int(during == "lost"), 1, 256, 0, "", "", "")
        offers = iter([vm] if during == "lost" else [])
        files = ExitStack()
        turns = [files.enter_context((self.root / str(i)).open("a")) for i in range(2)]
        for turn in turns:
            fcntl.flock(turn, fcntl.LOCK_EX | fcntl.LOCK_NB)
        calls, returned, polls = [], [], []
        raw, pieces, confirmed, flaky = {}, {}, {}, []
        third = None

        class Pool(gate.ThreadPoolExecutor):
            def submit(pool, fn, *args, **kw):
                def run(*a, **k):
                    try:
                        return fn(*a, **k)
                    finally:
                        if excluded and threading.current_thread() is third:
                            release.set()
                return super().submit(run, *args, **kw)

        def give_back(slots):
            slot, = slots
            gate._unlock(slot)
            returned.append(slot)
            if len(returned) == 2:
                release.set()

        def poll(closed, seconds):
            self.assertFalse(closed())
            self.assertEqual((len(returned), len(hold.slots), hold.idle), (1, 1, []))
            rival = files.enter_context(Path(returned[0].name).open("a"))
            fcntl.flock(rival, fcntl.LOCK_EX | fcntl.LOCK_NB)
            polls.append(seconds)
            if during != "competing":
                rival.close()
            return False

        def more(mine, idle, cost):
            if not polls or idle:    # the original queue, or the whole replay
                return [], 2
            self.assertEqual(polls, [gate.GATE_POLL])
            self.assertEqual(len(mine), 1)
            if during == "finished":
                release.set()
                self.assertTrue(finished.wait(10))
            fresh = files.enter_context(Path(returned[0].name).open("a"))
            try:
                fcntl.flock(fresh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.assertEqual(during, "competing")
                release.set()
                return [], 2
            return [fresh], 2

        class Queue(gate._Pieces):
            def retry(queue, *args):
                if args[0] is None:    # the last sibling ends during the replay's poll
                    return super().retry(*args)
                if during == "claim":
                    # A waiting place woken by done() still owns the queue at the first try.
                    acquire = queue.cond.acquire

                    def contend(blocking=True):
                        if not blocking:
                            return False
                        self.assertFalse(hold.lock._is_owned())
                        queue.cond.acquire = acquire
                        return acquire()

                    queue.cond.acquire = contend
                with patch.object(queue.cond, "wait_for", poll):
                    return super().retry(*args)

            def done(queue, index, back, *args):
                super().done(index, back, *args)
                if back:
                    lost.set()
                if index == 3:
                    finished.set()

        def boxed(*_args, env, only, ran, failed, output, **_kw):
            nonlocal third
            shard = env["AK_SHARD"]
            if only:
                self.assertEqual((shard, only), ("1/1", ["a"]))
                calls.append("alone")
                early = not release.is_set()
                self.assertEqual(len(hold.slots), 2 if early else 1)
                self.assertEqual(hold.idle, [] if early else hold.slots)
                ran.extend(only)
                if early and answer:
                    failed.extend(only)
                    return answer, "", False
                if answer != 1:
                    return 0, "", False
                output.write(b"quiet failure\n")
            else:
                calls.append(shard)
                if during == "lost" and shard in ("1/4", "2/4"):
                    self.assertTrue(lost.wait(10))
                if shard == "4/4":
                    last.set()
                    self.assertTrue(release.wait(10))
                    calls.append("end")
                if shard != "3/4" or calls.count(shard) > 1:
                    return 0, "", False
                third = threading.current_thread()
                self.assertTrue(last.wait(10))
                output.write(b"original failure\n")
                ran.append("a")
            failed.append("a")
            return 1, "", False

        hold = gate._GateHold(ExitStack(), turns.copy(), more=more, give_back=give_back,
                              cost=gate.suite_cost(SUITE, self.root, None)[1:])
        with files, patch.object(gate._GATE_HELD, "hold", hold, create=True), \
                patch.object(gate._GATE_HELD, "away", vm if during == "away" else None, create=True), \
                patch.object(gate, "GATE_POLL", 0.02 if during == "lost" else gate.GATE_POLL), \
                patch.object(gate, "_Pieces", Queue), patch.object(gate, "ThreadPoolExecutor", Pool), \
                patch.object(worker, "boxed", boxed), \
                patch.object(gate, "_piece_fits", lambda *a, **kw: not (polls and during == "pressure")), \
                patch.object(gate._SuiteMeasure, "short", lambda *a: during == "short"), \
                patch.object(helper, "_takers", return_value=takers), \
                patch.object(helper, "start", lambda *a, **kw: (next(offers, None), "no recipe")), \
                patch.object(helper, "piece", return_value=[]), patch.object(helper, "finish"), \
                patch.object(worker, "limited", return_value=(helper.LOST, "", False)), \
                patch.object(gate, "busy_turn", return_value=0) as busy:
            code, text, killed = gate.run_suite(
                SUITE, 60, cwd=self.root, activity=self.run_dir / "gate.log", output=BytesIO(),
                raw=raw, confirmed=confirmed, pieces=pieces, flaky=flaky,
                blamed=(kind == "landing") ^ (during == "blamed"),
                known=["other"] if during == "known" else (),
                chosen=["a"] if during == "chosen" else None,
                checked=(self.run_dir, None, kind, "tree"))
        self.assertEqual(lost.is_set(), during == "lost")
        self.assertEqual(polls, [] if excluded else [gate.GATE_POLL])
        self.assertEqual(len(returned), 1 if excluded or during == "competing" else 2)
        if during != "away":    # that suite gives back its last turn too
            self.assertEqual((len(hold.slots), hold.idle), (1, hold.slots))
        self.assertEqual(busy.call_count, int(answer == gate.SUITE_BUSY))
        self.assertCountEqual(calls[:4], [f"{i}/4" for i in range(1, 5)])
        self.assertEqual((code, killed), (int(answer == 1), False))
        self.assertEqual(pieces, {"1/4": 0, "2/4": 0, "3/4": code, "4/4": 0})
        if code:
            self.assertEqual((confirmed, flaky), ({"3/4": ["a"]}, []))
            self.assertIn("quiet failure", text)
        else:
            self.assertEqual((confirmed, flaky), ({}, ["a"]))
            self.assertIn("original failure", text)
        return calls[4:], raw["3/4"]

    def test_a_late_red_can_take_a_fresh_turn_but_still_owes_confirmation_or_replay(self):
        for case in EARLY:
            with self.subTest(**case):
                self.assertEqual(self.late_red(1, **case), (["alone", "end", "alone"], [1, 1, 1]))
                for during in (None, "claim"):
                    self.assertEqual(self.late_red(0, during, **case),
                                     (["alone", "end", "3/4"], [1, 0, 0]))
                for answer, exits in ((2, [2]), (-15, [-15]), (gate.SUITE_BUSY, [])):
                    self.assertEqual(self.late_red(answer, **case),
                                     (["alone", "end", "alone", "3/4"], [1, *exits, 0, 0]))

    def test_lost_room_or_the_last_sibling_ending_during_admission_leaves_the_repeat_due(self):
        for case in EARLY:
            for during in ("competing", "pressure", "finished"):
                with self.subTest(**case, during=during):
                    self.assertEqual(self.late_red(0, during, **case),
                                     (["end", "alone", "3/4"], [1, 0, 0]))

    def test_a_tip_fresh_turn_keeps_exclusions_and_observations(self):
        for during in ("known", "blamed", "chosen", "short", "away", "lost"):
            with self.subTest(during=during):
                self.assertEqual(self.late_red(0, during, kind="tip"),
                                 (["end", "alone", "3/4"], [1, 0, 0]))
        self.assertEqual(self.late_red(0, kind="landing", takers=("vm",)),
                         (["end", "alone", "3/4"], [1, 0, 0]))
        history.start_run("fixture", repo=self.root)
        self.assertEqual(self.late_red(1, kind="tip"), (["alone", "end", "alone"], [1, 1, 1]))
        with closing(history._connect(readonly=True)) as db:
            rows = db.execute(
                "SELECT exit, narrow, early_failures FROM checks WHERE run_id='fixture' "
                "ORDER BY rowid").fetchall()
            reds = db.execute(
                "SELECT test, flaky FROM test_reds WHERE run_id='fixture'").fetchall()
        want = json.dumps(landing_history._digests(["a"]), separators=(",", ":"))
        self.assertEqual(reds, [("a", 0)])
        self.assertEqual([(r[0], r[2]) for r in rows if r[1]], [(1, want), (1, None)])
        self.assertTrue(all(r[2] is None for r in rows if not r[1]))
        for mode in ("silence", "oom", -15):
            with self.subTest(replay=mode):
                self.replay(mode, kind="tip")
        with closing(history._connect(readonly=True)) as db:
            flaked = set(db.execute(
                "SELECT test, flaky FROM test_reds WHERE run_id='fixture'").fetchall())
        self.assertLessEqual({(f"flake-{mode}", 1) for mode in ("silence", "oom", -15)}, flaked)

    def replay(self, mode, *, kind="landing", takers=(), split_attempts=None):
        # 2/4 stays out. The named pass frees a turn for 3/4 then 4/4, but its Future
        # cannot finish until the whole replay starts or loses that turn.
        started, release, beside, together, oom = (threading.Event() for _ in range(5))
        turns = [self.stack.enter_context((self.root / str(i)).open("a")) for i in range(2)]
        raw, pieces, confirmed, flakes, calls = {}, {}, {}, [], Counter()
        free, guards = [], []
        named = None

        class Queue(gate._Pieces):
            def give(queue, turn):
                super().give(turn)
                if threading.current_thread() is named:
                    self.assertTrue(release.wait(5))

        def more(mine, idle, cost):
            if mode == "parallel" and beside.is_set():
                return [], 2    # a rival takes any turn shed while 3/4 waits
            if free and mode == "competing" and not release.is_set():
                release.set()
                return [], 2
            return [free.pop()] if free else [], 2

        def guard(*_):
            guards.append(release.is_set())
            if mode == "stop":
                release.set()
                raise record.StopRequested("obsolete")
            if mode == "pressure":
                release.set()

        def boxed(*_args, env, only, ran, failed, flaky, output, on_timeout, **_kw):
            nonlocal named
            key = only[0] if only else env["AK_SHARD"]
            calls[key] += 1
            if only:
                ran.extend(only)
                if key == "a":
                    named = threading.current_thread()
                if key == "b" and mode == "parallel":
                    self.assertGreaterEqual(room.call_count, 2)
                if key == "c" or key == "b" and mode in ("confirmed", "lost"):
                    failed.extend(only)
                    output.write(b"confirmed alone\n")
                    return 1, "", False
            elif key == "3/4" and mode == "parallel":
                if calls[key] == 1:
                    failed.append("d")
                    return 1, "", False
                together.set()
            elif key == "2/4":
                started.set()
                if calls[key] == 2:
                    beside.set()
                    if mode == "parallel":
                        self.assertTrue(together.wait(5))
                else:
                    self.assertTrue(release.wait(5))
                    if mode in ("parallel", "confirmed", "lost"):
                        failed.append("b")
                        return 1, "", False
                    if mode == "sibling busy":
                        return gate.SUITE_BUSY, "", False
                    if mode in ("limit", "aborted", "cancelled busy", "cancelled launch"):
                        on_timeout("limit", 0)
                        beside.set()
                        return worker.TIMEOUT, "", True
            elif key == "1/4":
                if calls[key] == 1:
                    self.assertTrue(started.wait(5))
                    output.write(b"original failure\n")
                    failed.append("a")
                    return 1, "", False
                if calls[key] == 2:
                    self.assertEqual(calls["4/4"], 1)
                    release.set()
                    output.write(b"whole replay\n")
                    if mode in ("silence", "oom", -15):
                        flaky.append(f"flake-{mode}")
                    if mode == "exception":
                        raise RuntimeError("replay broke")
                    if mode == "launch":
                        raise BlockingIOError(errno.EAGAIN, "temporary sandbox launch failure")
                    if isinstance(mode, int):
                        return mode, "", False
                    if mode == "parallel":
                        self.assertTrue(beside.wait(5))
                    if mode in ("red", "confirmed", "limit", "sibling busy"):
                        failed.append("c")
                        return 1, "", False
                    if mode == "busy":
                        return gate.SUITE_BUSY, "", False
                    if mode in ("aborted", "cancelled busy", "cancelled launch"):
                        self.assertTrue(beside.wait(5))
                        if mode == "cancelled busy":
                            return gate.SUITE_BUSY, "", False
                        if mode == "cancelled launch":
                            raise BlockingIOError(errno.EAGAIN, "temporary sandbox launch failure")
                        on_timeout("abort", 0)
                        return worker.TIMEOUT, "", True
                    if mode == "oom":
                        oom.set()
                        return 137, "", False
                    if mode in ("silence", "lost"):
                        on_timeout("silence", 0)
                        return worker.TIMEOUT, "", True
            return 0, "", False

        hold = gate._GateHold(ExitStack(), turns, more=more, give_back=free.extend,
                              cost=gate.suite_cost(SUITE, self.root, None)[1:])

        def fits(*_args, **_kw):
            return not (mode == "pressure" and guards == [False])

        with patch.object(gate._GATE_HELD, "hold", hold, create=True), \
                patch.object(gate, "_Pieces", Queue), patch.object(worker, "boxed", boxed), \
                patch.object(gate, "_piece_fits", fits), patch.object(gate, "GATE_POLL", 0.02), \
                patch.object(host, "cpu_room", side_effect=itertools.count()) as room, \
                patch.object(gate._SuiteMeasure, "oom", lambda *args: int(oom.is_set())), \
                patch.object(helper, "_takers", return_value=takers), \
                patch.object(helper, "start", return_value=(None, "no recipe")), \
                patch.object(gate, "busy_turn", return_value=0) as busy:
            try:
                code, text, killed = gate.run_suite(
                    SUITE, 60, cwd=self.root, activity=self.run_dir / "gate.log", output=BytesIO(),
                    raw=raw, confirmed=confirmed, pieces=pieces, flaky=flakes,
                    blamed=kind == "landing", before_replay=guard,
                    spare_replay=lambda tests: lambda: None, split_attempts=split_attempts,
                    checked=(self.run_dir, None, kind, "tree"))
            finally:
                self.assertEqual((len(hold.slots), hold.idle), (1, hold.slots))
        self.assertIn("original failure", text)
        if mode in ("silence", "oom", -15):
            self.assertIn(f"flake-{mode}", flakes)
        if mode in ("red", "sibling busy"):
            self.assertIn("confirmed alone", text)
        elif mode in ("aborted", "cancelled busy", "cancelled launch"):
            self.assertNotIn(gate.NEEDS_BEFORE, text)
        elif mode in ("parallel", "confirmed", "limit"):
            self.assertIn("whole replay", text)
        retry = mode in ("busy", "silence", "oom", "launch") or isinstance(mode, int)
        expected = [] if mode == "competing" else [False]
        if retry or mode in ("parallel", "pressure", "competing", "sibling busy", "lost"):
            expected.append(True)
        self.assertEqual(guards, expected)
        self.assertEqual(busy.call_count, int(mode in ("busy", "sibling busy")))
        self.assertEqual(calls["1/4"], 2 + retry)
        self.assertEqual(calls["a"], 1)
        self.assertEqual(killed, mode in ("limit", "aborted", "cancelled busy", "cancelled launch"))
        return code, raw["1/4"], pieces["1/4"], confirmed

    def test_a_named_pass_can_use_a_later_return_without_blocking_its_siblings(self):
        for case in EARLY:
            for mode in ("parallel", "competing", "pressure", "busy", "silence", "oom"):
                with self.subTest(**case, mode=mode):
                    self.assertEqual(self.replay(mode, **case), (0, [1, 0, 0], 0, {}))
            for mode in ("red", "sibling busy"):
                with self.subTest(**case, mode=mode):
                    self.assertEqual(self.replay(mode, **case),
                                     (1, [1, 0, 1, 1, 1], 1, {"1/4": ["c"]}))
            with self.subTest(**case, mode="confirmed"):
                self.assertEqual(self.replay("confirmed", **case),
                                 (1, [1, 0, 1], 1, {"2/4": ["b"]}))

    def test_an_interrupted_replay_keeps_each_attempt_and_its_own_exit(self):
        for case in EARLY:
            with self.subTest(**case):
                self.assertEqual(self.replay("limit", **case), (1, [1, 0, 1], 1, {}))
                self.assertEqual(self.replay("aborted", **case), (1, [1, 0, None], 1, {}))
                self.assertEqual(self.replay("cancelled busy", **case), (1, [1, 0], 1, {}))
                self.assertEqual(self.replay("cancelled launch", **case), (1, [1, 0, None], 1, {}))
                self.assertEqual(self.replay("lost", **case),
                                 (1, [1, 0], 1, {"2/4": ["b"]}))
                for mode, exit_ in ((-15, -15), (143, 143), (124, 124), (126, 126),
                                    ("launch", None)):
                    attempts = []
                    self.assertEqual(self.replay(mode, **case, split_attempts=attempts),
                                     (0, [1, 0, exit_, 0], 0, {}))
                    self.assertEqual(attempts.count(None), 1, attempts)
                with self.assertRaises(record.StopRequested):
                    self.replay("stop", **case)
                with self.assertRaisesRegex(RuntimeError, "replay broke"):
                    self.replay("exception", **case)

    def test_two_returned_turns_compete_only_once_for_the_whole_replay(self):
        left = gate._Pieces([])
        left.red = left.early = 0
        left.green, left.out = True, {1: None}
        left.hold = gate._GateHold(ExitStack(), [])
        start = threading.Barrier(2, timeout=5)

        def compete():
            start.wait()
            return left.retry(None, lambda: False)

        with patch.object(left.hold, "take", return_value=None) as take, \
                patch.object(gate, "GATE_POLL", 0.02), gate.ThreadPoolExecutor(2) as pool:
            first, second = pool.submit(compete), pool.submit(compete)
            self.assertEqual((first.result(), second.result()), (None, None))
        take.assert_called_once()
        self.assertTrue(take.call_args.kwargs["fresh"])

    def test_a_piece_reserved_for_its_early_repeat_is_never_a_machine_s(self):
        left, there = gate._Pieces(range(3)), object()
        self.assertEqual(left.next(lambda: False, None)[0], 0)
        left.done(0, False, True, None, repeat=True)
        self.assertEqual((left.mine(None), left.mine(there)), ([0, 1, 2], [1, 2]))
        # nor, waiting alone, a reason to ask one
        self.assertEqual([left.next(lambda: False, there)[0] for _ in range(2)], [1, 2])
        self.assertEqual((left.waiting, left.sendable(), left.useful("m", {}, {})), ([0], [], False))

    def test_the_first_red_s_repeat_goes_before_a_piece_a_machine_gives_back(self):
        for count in (4, 3):    # one piece waits as it ends red, or none until one is given back
            with self.subTest(count=count):
                left, there = gate._Pieces(range(count)), object()
                left.there = 3
                for index in range(3):
                    self.assertEqual(left.next(lambda: False, there)[0], index)
                left.done(1, False, True, there, repeat=True)
                left.done(0, False, True, there, repeat=True)
                left.done(2, helper.FULL, True, there)
                self.assertEqual(left.mine(None), [1, 2, 3][:count - 1])

    def test_a_piece_a_machine_gives_back_after_the_red_is_confirmed_starts_no_more(self):
        for back in (helper.LOST, helper.FULL):
            with self.subTest(back=back):
                left, there = gate._Pieces(range(2)), object()
                left.there = 1
                self.assertEqual(left.next(lambda: False, there)[0], 0)
                left.stop()
                left.done(0, back, True, there)
                self.assertEqual((left.waiting, left.out, left.there), ([], {}, 0))

    def test_passing_alone_still_owes_the_whole_piece_after_its_siblings(self):
        code, text = self.local_split(2, blamed=True)    # early failure, then a pass
        self.assertEqual(self.raw["1/4"], [1, 2, 0, 0])
        self.assertEqual(code, 0, text)
        code, text = self.local_split(0)
        self.assertEqual(self.calls[2], "alone")
        self.assertEqual(self.calls[-1], "1/4")
        self.assertEqual(self.raw["1/4"], [1, 0, 0])
        self.assertEqual(code, 0, text)
        self.assertEqual(self.flaky, ["a"])
        self.assertIn("original failure", text)

    def test_an_inconclusive_early_attempt_leaves_the_ordinary_repeat_due(self):
        launch = BlockingIOError(errno.EAGAIN, "temporary sandbox launch failure")
        for repeat, exits in ((-15, [-15]), (143, [143]), (126, [126]), ("wrong", [0]),
                              (launch, [None]), ("silence", [None]), (gate.SUITE_BUSY, [])):
            with self.subTest(repeat=repeat), patch.object(gate, "busy_turn", return_value=0) as busy:
                attempts = []
                code, text = self.local_split(repeat, split_attempts=attempts)
                self.assertEqual(attempts.count(None), 1, attempts)
                self.assertEqual(busy.call_count, int(repeat == gate.SUITE_BUSY))
                self.assertEqual(self.calls[2], "alone")
                self.assertEqual(self.calls[-2:], ["alone", "1/4"])
                self.assertEqual(self.raw["1/4"], [1, *exits, 0, 0])
                self.assertEqual(code, 0, text)
                self.assertEqual(self.confirmed, {})
                self.assertEqual(self.flaky, ["a"])
                self.assertIn("original failure", text)

    def test_a_pass_in_a_discarded_early_repeat_still_rules_out_confirmation(self):
        cases = [
            # First failures, early run, early failures, explicit flake, later failure.
            (["a", "b"], ["a"], [], [], "a"),
            (["a", "b"], ["a", "b"], ["b::part"], [], "a"),
            (["file"], ["file", "file::a", "file::b"], ["file::b"], [], "file::a"),
            (["file"], ["file#a"], [], [], "file#a"),
            (["a", "b"], ["a"], [], ["a"], "a"),
            (["file"], ["file"], ["file::b"], ["file::a"], "file::a"),
            (["file"], ["file"], [], ["file#a"], "file#a"),
            (["file"], ["file", "file::a", "file::b"], ["file", "file::b"], ["file::a"], "file::a"),
            (["file"], ["file", "file#a", "file#b"], ["file", "file#b"], ["file#a"], "file#a"),
        ]
        for first, early_ran, early_failed, reported, later in cases:
            with self.subTest(ran=early_ran, reported=reported):
                hold = gate._GateHold(ExitStack(), [object()])
                calls, confirmed, flaky = [], {}, []

                def boxed(*_args, env, only, ran, failed, flaky, output, **_kw):
                    calls.append(only or env["AK_SHARD"])
                    if len(calls) == 1:
                        failed.extend(first)
                    elif only and calls.count(only) == 1:
                        ran.extend(early_ran)
                        failed.extend(early_failed)
                        flaky.extend(reported)
                        if reported and not failed:
                            return 2, "setup failed", False
                    elif only:
                        ran.append(later)
                        failed.append(later)
                    for test in failed:
                        output.write(f"FAIL {test}\n".encode())
                    return int(bool(failed)), "", False

                with patch.object(gate._GATE_HELD, "hold", hold, create=True), \
                        patch.object(worker, "boxed", boxed):
                    code, text, _ = gate.run_suite(
                        SUITE, 60, cwd=self.root, activity=self.run_dir / "gate.log",
                        output=BytesIO(), confirmed=confirmed, flaky=flaky, blamed=True)
                self.assertEqual((code, confirmed, flaky), (0, {}, [later]), text)
                self.assertEqual(calls, ["1/2", first, "2/2", first, "1/2"])
                self.assertIn(f"FAIL {first[0]}", text.splitlines())

    def test_a_landing_check_starts_every_piece_unless_its_early_go_confirms_a_red(self):
        launch = BlockingIOError(errno.EAGAIN, "temporary sandbox launch failure")
        # passing alone, or confirming nothing, as `test_an_inconclusive_early_attempt_...`
        for repeat in (0, -15, 143, 126, "wrong", launch, "silence", gate.SUITE_BUSY):
            with self.subTest(repeat=repeat), patch.object(gate, "busy_turn", return_value=0):
                self.assertEqual(self.local_split(repeat, blamed=True)[0], 0)
                self.assertEqual(self.calls[2], "alone")
        # beside the target's own known red, failing again here, no early go runs
        code, text = self.local_split(known=["a"], blamed=True)
        self.assertEqual((code, self.confirmed, self.calls[2]), (1, {"1/4": ["a"]}, "3/4"), text)
        # nor stops its siblings once the suite's cgroup ran out of memory or killed for it
        for event in ("oom", "oom_kill"):
            reads = []

            def oom(_measure, kind="oom", event=event, reads=reads):
                reads.append(kind)
                return int(kind == event and len(reads) > 2)     # 0 as the suite starts
            with self.subTest(event=event), patch.object(gate._SuiteMeasure, "oom", oom):
                code, text = self.local_split(blamed=True)
                self.assertEqual((code, self.confirmed, self.calls[2]),
                                 (1, {"1/4": ["a"]}, "alone"), text)

    def test_a_landing_check_keeps_the_red_that_started_no_more_pieces_past_a_later_stop(self):
        # 2/4's retry hits the ceiling after 1/4's tests have stopped further starts.
        slots = [self.stack.enter_context((self.root / str(i)).open("a")) for i in range(2)]
        hold, hold_back = gate._GateHold(ExitStack(), slots), gate._Pieces.hold_back
        sibling, closed = threading.Event(), threading.Event()
        started, pieces, confirmed = [], {}, {}

        def held_back(queue, on):
            hold_back(queue, on)
            closed.set()

        def boxed(*_args, env, only, ran, failed, on_timeout, **_kw):
            shard = "alone" if only else env["AK_SHARD"]
            started.append(shard)
            if shard == "2/4":
                sibling.set()
                self.assertTrue(closed.wait(10))
                on_timeout("silence" if started.count("2/4") == 1 else "ceiling", 101)
                return worker.TIMEOUT, "", True
            if shard == "1/4":
                self.assertTrue(sibling.wait(10))
            if shard not in ("1/4", "alone"):
                return 0, "", False
            ran.append("a")
            failed.append("a")
            return 1, "", False

        with patch.object(gate._GATE_HELD, "hold", hold, create=True), \
                patch.object(gate._Pieces, "hold_back", held_back), \
                patch.object(host, "cpu_room", return_value=0), \
                patch.object(worker, "boxed", boxed):
            code, text, killed = gate.run_suite(
                SUITE, 60, cwd=self.root, activity=self.run_dir / "gate.log", output=BytesIO(),
                pieces=pieces, confirmed=confirmed, blamed=True, silence=60)
        self.assertEqual((code, killed, sorted(started)),
                         (1, True, ["1/4", "2/4", "2/4", "alone", "alone"]))
        self.assertEqual((pieces, confirmed), ({"1/4": 1, "2/4": None}, {"1/4": ["a"]}))
        # cut off beside it, that red still hands the target's tip its test
        self.assertEqual(land.red_part([SUITE], [code], {SUITE: pieces}, {SUITE: confirmed}, SUITE,
                                       False), {"command": SUITE, "piece": "1/4", "tests": ["a"],
                                                "interrupted": True})
        self.assertIn("not finished, AK_SHARD=1/4's failed tests having failed again alone: "
                      "AK_SHARD=3/4 AK_SHARD=4/4", text)

    def test_two_confirmed_pieces_spare_a_replay_but_leave_the_landing_unfinished(self):
        slots = [self.stack.enter_context((self.root / str(i)).open("a")) for i in range(3)]
        hold = gate._GateHold(ExitStack(), slots)
        ready, held = threading.Barrier(3, timeout=10), threading.Event()
        raw, pieces, confirmed, flaky, spared = {}, {}, {}, [], []
        names = {"1/6": "price.py", "2/6": "changed.py", "3/6": "tax.py"}

        class Queue(gate._Pieces):
            def hold_back(self, on):
                super().hold_back(on)
                if on:
                    held.set()

        def boxed(*_args, env, only, ran, failed, output, **_kw):
            if only:
                ran.extend(only)
                if only == ["changed.py"]:
                    return 0, "", False
                failed.extend(only)
            else:
                shard = env["AK_SHARD"]
                if shard in raw:
                    return 0, "", False
                ready.wait()
                if shard != "1/6":
                    self.assertTrue(held.wait(10))
                ran.append(names[shard])
                failed.append(names[shard])
            output.write(f"FAIL {failed[0]}\n".encode())
            return 1, "", False

        with patch.object(gate._GATE_HELD, "hold", hold, create=True), \
                patch.object(gate, "_Pieces", Queue), patch.object(host, "cpu_room", return_value=0), \
                patch.object(worker, "boxed", boxed):
            code, text, killed = gate.run_suite(
                SUITE, 60, cwd=self.root, activity=self.run_dir / "gate.log", output=BytesIO(),
                checked=(self.run_dir, None, "landing", "a" * 40), blamed=True,
                raw=raw, pieces=pieces, confirmed=confirmed, flaky=flaky,
                spare_replay=lambda tests: lambda: spared.extend(tests))
        self.assertEqual((code, killed), (1, False), text)
        self.assertCountEqual(spared, ["price.py", "tax.py"])
        self.assertEqual(confirmed, {"1/6": ["price.py"], "3/6": ["tax.py"]})
        self.assertEqual(raw, {"1/6": [1, 1, 1], "2/6": [1, 0], "3/6": [1, 1, 1]})
        self.assertEqual(pieces, dict.fromkeys(names, 1))
        self.assertEqual(flaky, ["changed.py"])
        self.assertIn("whole replay was omitted", text)
        self.assertIn("FAIL changed.py", text)
        self.assertIn("not finished, AK_SHARD=1/6's failed tests having failed again alone: "
                      "AK_SHARD=4/6 AK_SHARD=5/6 AK_SHARD=6/6", text)

    def test_only_one_repeat_gets_a_turn_ahead_of_waiting_pieces(self):
        # Another suite holds the second turn for the entire split.
        hold = gate._GateHold(ExitStack(), [object()], pieces=2)
        calls, confirmed = [], {}

        def boxed(*_args, env, only, ran, failed, **_kw):
            name = only[0] if only else env["AK_SHARD"][0]
            calls.append(f"alone {name}" if only else name)
            ran.append(name)
            if name in ("1", "2"):
                failed.append(name)
                return 1, "", False
            return 0, "", False

        with patch.object(gate._GATE_HELD, "hold", hold, create=True), \
                patch.object(worker, "boxed", boxed):
            gate.run_suite(SUITE, 60, cwd=self.root, activity=self.run_dir / "gate.log",
                           output=BytesIO(), confirmed=confirmed)
        self.assertEqual(calls, ["1", "alone 1", "2", "3", "4",
                                 "alone 1", "alone 2", "alone 2"])
        self.assertEqual(confirmed, {"1/4": ["1"], "2/4": ["2"]})

    def test_only_a_new_named_red_its_runner_ended_with_work_waiting(self):
        for options in (dict(known=["a"]), dict(last=True), dict(names=False),
                        dict(first=-15)):
            with self.subTest(options=options):
                code, text = self.local_split(0, **options)
                self.assertEqual(code, 0, text)
                self.assertEqual(self.calls[2], "3/4")
                self.assertEqual(self.calls.count("alone"), int(
                    options.get("names", True) and options.get("first", 1) > 0))

    def test_an_exception_releases_waiters_and_cleans_up(self):
        with self.assertRaisesRegex(RuntimeError, "fixture"):
            self.local_split(RuntimeError("fixture"))
        self.assertEqual(self.calls[2], "alone")
        self.assertFalse(list(self.run_dir.glob("*-piece-*.log")))

    def test_all_pieces_start_together_and_all_red_pieces_go_again_together(self):
        # every go waits for its sibling's: one alone breaks the barrier and the check
        barrier, calls = threading.Barrier(2, timeout=3), Counter()
        def limited(cmd, limit, env, output, **_kw):
            shard = env["AK_SHARD"]
            calls[shard] += 1
            attempt = calls[shard]
            barrier.wait()
            output.write(f"{'FAIL: under load' if attempt == 1 else 'passed'} {shard}\n".encode())
            return (1 if attempt == 1 else 0), "", False
        with patch.object(worker, "boxed", side_effect=limited):
            ok, text = self.check()
        self.assertTrue(ok, text)
        self.assertEqual(calls, {"1/2": 2, "2/2": 2})
        state = {}
        prompts.record_flakes(state, text)
        self.assertEqual(len(state["followups"]), 2)
        for shard in calls:
            self.assertIn(f"(AK_SHARD={shard}) failed, then passed on its re-run", text)
        self.assertEqual(len(list(self.run_dir.glob("gate-failed-*.log"))), 2)

    def test_local_cpu_counts_each_attempt_with_its_own_direct_floor(self):
        attempts = {
            "1/4": [dict(cpu_seconds=1, box_cpu_seconds=4),
                    dict(cpu_seconds=3, box_cpu_seconds=2)],
            "2/4": [dict(cpu_seconds=5)],
            "3/4": [dict(helper_cpu_seconds=317)],
            "4/4": [dict(box_cpu_seconds=6)],
        }

        def boxed(cmd, limit, env, used, cpu, **_kw):
            goes = attempts[env["AK_SHARD"]]
            used.update(goes.pop(0))
            cpu.append((97, 0.5))
            return (1 if goes else 0), "", False

        took = {}
        with patch.object(gate, "derived_heavy_limit", return_value=4), \
                patch.object(worker, "boxed", side_effect=boxed):
            ok, text = self.check(took=took)
        self.assertTrue(ok, text)
        self.assertEqual(took[SUITE][1], 4 + 3 + 5 + 6)

    def test_a_second_failure_decides_only_that_piece_and_does_not_repeat_green_pieces(self):
        calls = Counter()
        def limited(cmd, limit, env, output, **_kw):
            shard = env["AK_SHARD"]
            calls[shard] += 1
            output.write(f"{'FAIL: broken' if shard == '2/2' else 'passed'}\n".encode())
            return int(shard == "2/2"), "", False
        with patch.object(worker, "boxed", side_effect=limited):
            ok, text = self.check()
        self.assertFalse(ok)
        self.assertEqual(calls, {"1/2": 1, "2/2": 2})
        self.assertEqual(prompts.done_when_counts(text, [SUITE]), (0, 1))
        self.assertEqual(prompts.failing_checks(text), [[SUITE, "FAIL: broken"]])
        self.assertNotIn("flaky:", text)

    def test_a_red_first_piece_is_named_even_when_the_other_piece_passes_on_retry(self):
        calls = Counter()
        def limited(cmd, limit, env, output, **_kw):
            shard = env["AK_SHARD"]
            calls[shard] += 1
            code = int(shard == "1/2" or calls[shard] == 1)
            output.write(("FAIL: broken\n" if shard == "1/2" else
                          "FAIL: timing\n" if code else "passed\n").encode())
            return code, "", False
        with patch.object(worker, "boxed", side_effect=limited):
            ok, text = self.check()
        self.assertFalse(ok)
        self.assertEqual(calls, {"1/2": 2, "2/2": 2})
        self.assertEqual(prompts.failing_checks(text), [[SUITE, "FAIL: broken"]])
        self.assertIn("FAIL: broken", prompts.first_failure(text))
        self.assertNotIn("FAIL: timing", prompts.first_failure(text))
        self.assertIn("flaky:", text)

    def test_a_failed_retry_can_stop_at_its_first_failure_but_must_have_run_it(self):
        for ran in ("first", "second"):
            command = (
                'if [ -n "$AK_ONLY" ]; then '
                '  if [ ! -f waited ]; then touch waited; exit 75; fi; '
                f'  echo {ran} > "$AK_RAN"; echo first > "$AK_FAILED"; exit 1; '
                'elif [ "$AK_SHARD" = 2/2 ]; then '
                '  printf "first\\nsecond\\n" > "$AK_RAN"; cp "$AK_RAN" "$AK_FAILED"; exit 1; fi')
            attempts = []
            (self.root / "waited").unlink(missing_ok=True)
            with self.subTest(ran=ran), patch.object(gate, "busy_turn", return_value=0) as busy:
                ok, text = self.check([command], split_attempts=attempts)
                self.assertFalse(ok, text)
                busy.assert_called_once()
                retry = ("2/2", True, {"first"}) if ran == "first" else None
                self.assertCountEqual(attempts, [("1/2", False, set()),
                                                 ("2/2", False, {"first", "second"}), retry, retry])

    def test_the_ceiling_between_narrow_retries_leaves_the_piece_unresolved(self):
        command = ('[ "$AK_SHARD" = 2/2 ] && exit 0; '
                   'echo a > "$AK_RAN"; echo a > "$AK_FAILED"; '
                   '[ -n "$AK_ONLY" ] && touch retried; exit 1')
        clock = Clock(time.sleep)
        clock.monotonic = lambda: 61 if (self.root / "retried").exists() else 0
        attempts, pieces = [], {}
        with patch.object(gate, "time", clock):
            ok, text = self.check([command], limit=60, pieces=pieces, split_attempts=attempts)
        self.assertFalse(ok, text)
        self.assertEqual(pieces[command], {"1/2": None, "2/2": 0})
        self.assertCountEqual(attempts, [("1/2", False, {"a"}), ("2/2", False, set()),
                                         ("1/2", True, {"a"}), None])

    def test_a_busy_retry_repeats_only_its_piece_without_spending_another_retry(self):
        calls = Counter()
        def limited(cmd, limit, env, output, **_kw):
            shard = env["AK_SHARD"]
            calls[shard] += 1
            code = (1, 75, 0)[min(calls[shard] - 1, 2)] if shard == "2/2" else 0
            output.write(f"{'FAIL: timing' if code == 1 else 'busy' if code == 75 else 'passed'}\n".encode())
            return code, "", False
        with patch.object(worker, "boxed", side_effect=limited), \
                patch.object(gate, "busy_turn", return_value=0) as busy:
            ok, text = self.check()
        self.assertTrue(ok, text)
        self.assertEqual(calls, {"1/2": 1, "2/2": 3})
        busy.assert_called_once()
        self.assertIn("flaky:", text)

    def test_a_silent_piece_cannot_borrow_its_siblings_output(self):
        command = ('if test "$AK_SHARD" = 1/2; then sleep 3; '
                   'else for i in $(seq 50); do echo active; sleep 0.02; done; fi')
        attempts = []
        ok, text = self.check([command, "echo after"], silence=0.15, split_attempts=attempts)
        self.assertFalse(ok)
        self.assertIn(None, attempts)
        self.assertIn("stopped after 0.0025 min of silence", text)
        self.assertIn("--- AK_SHARD=1/2 ---\n[killed at the limit]", text)
        self.assertNotIn("$ echo after", text)
        self.assertNotIn("flaky:", text)

    def test_each_piece_reserves_a_heavy_turn_and_retries_return_the_extra_turns(self):
        held, flags, red = {}, set(), {"1/4", "2/4"}
        def limited(cmd, limit, env, **_kw):
            shard = env["AK_SHARD"]
            # the last to start of the first goes, and of the red ones' second, each reading
            # once its sibling has ended
            if shard == "4/4" or shard == "2/4" and shard in held:
                deadline = time.monotonic() + 5
                while len(gate._heavy_held()) > 1 and time.monotonic() < deadline:
                    time.sleep(0.01)
            held.setdefault(shard, []).append(len(gate._heavy_held()))
            flags.add(env.get("AK_HEAVY_TURN"))
            code = int(shard in red)
            red.discard(shard)
            return code, "", False
        with patch.dict(os.environ, {"AK_MAX_RUNS": ""}), \
                patch.object(worker, "boxed", side_effect=limited):
            (config.HOME / config.CONFIG_NAME).write_text("max_gates = 9\n")
            ok, text = self.check()
        self.assertTrue(ok, text)
        # 4 pieces on 2 turns, the red ones again side by side, but the last of each once no
        # piece is left to start
        self.assertEqual(held, {"1/4": [2, 2], "2/4": [2, 1], "3/4": [2], "4/4": [1]})
        self.assertEqual(flags, {"1"})
        self.assertEqual(len(gate._heavy_held()), 0)

    def test_a_piece_beside_a_sibling_takes_its_turn_once_the_cores_have_room_for_it(self):
        turns = [(self.root / f"cpu-{index}").open("a") for index in range(2)]
        for turn in turns:
            self.addCleanup(turn.close)
        waits = []

        def take(wanted):
            hold = gate._GateHold(ExitStack(), list(turns), more=lambda *_: ([], 2),
                                  cost=(0.8, 410))
            first = hold.take(lambda: False)    # beside none of its own: no look
            with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(
                    {"cpus": 4, "cpu_wanted": wanted})}), \
                    patch.object(hold.lock, "wait", waits.append):
                return hold, first, hold.take(lambda: bool(waits))
        self.assertIsNone(take(3.3)[2])
        self.assertEqual(waits, [gate.GATE_POLL])
        waits.clear()
        # 4 cores less 3.2 threads leave 0.8 of one, float dust aside
        hold, first, second = take(3.2)
        hold.give(second)
        self.assertEqual(waits, [])

        def look():    # the sibling ends while this piece looks
            hold.give(first)
            return 0
        with patch.object(host, "cpu_room", look), \
                patch.object(hold.lock, "wait", lambda _: self.fail("waited beside no piece")):
            self.assertIsNotNone(hold.take(lambda: False))

    def test_of_the_turns_freed_a_hold_keeps_one_for_each_piece_waiting_for_one(self):
        turns = [(self.root / f"turn-{index}").open("a") for index in range(4)]
        for turn in turns:
            self.addCleanup(turn.close)
            fcntl.flock(turn, fcntl.LOCK_EX)
        hold = gate._GateHold(ExitStack(), turns[:1], more=lambda *_: (turns[1:], 4),
                              cost=(0.8, 410))
        running = hold.take(lambda: False)
        with patch.object(host, "cpu_room", return_value=None):
            taken = hold.take(lambda: False, wanted=lambda: 1)    # one piece waits: three free

        def held(turn):
            with open(turn.name, "a") as other:
                try:
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
                return False
        self.assertEqual(sorted(hold.slots, key=turns.index), [running, taken])
        self.assertEqual([turn for turn in turns if held(turn)], [running, taken])

    def test_isolated_cgroup_cost_is_saved_and_sizes_later_pieces(self):
        state = record.read_state(self.run_dir)
        record.save_state(self.run_dir, {**state, "scope": "acme"})
        with patch.object(host, "process_cgroup", return_value="/fixture/acme.scope"), \
                patch.object(host, "held_mb", side_effect=[100, 2100]):
            measured = gate._SuiteMeasure(self.run_dir)
            measured.sample()
            measured.cpu.extend([(15, 10), (25, 10)])     # what each piece's box reported
            path, _, _ = gate.suite_cost(SUITE, self.root, self.run_dir)
            measured.save(path, 2, 2, True)
        self.assertEqual(json.loads(path.read_text()), {"cpus": 2, "mem_mb": 1000})
        record.save_state(self.run_dir, state)
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps({
                **ROOM, "slice_memory_high_mb": 4000})}):
            ok, text = self.check()
        self.assertTrue(ok, text)
        self.assertEqual(text.count("--- AK_SHARD="), 2)
        path.write_text('{"cpus": 0, "mem_mb": "broken"}')
        self.assertTrue(self.check()[0])

    def test_target_probe_uses_the_same_pieces_and_retry(self):
        folder = self.root / "probe"
        folder.mkdir()
        _, _, wt = make_repos(folder)
        command = "true # AK_SHARD"
        lp, directory, _ = make_loop(folder, wt, [f"{command}  # once"])
        calls, original = Counter(), worker.boxed
        def limited(cmd, limit, **kw):
            if cmd[0] != "bash":
                return original(cmd, limit, **kw)
            shard = kw["env"]["AK_SHARD"]
            calls[shard] += 1
            kw["output"].write(b"FAIL: on target\n" if shard == "2/2" else b"passed\n")
            return int(shard == "2/2"), "", False
        with patch.object(worker, "boxed", side_effect=limited):
            note = roundloop.target_fails(lp, "origin/main", f"$ {command}\n[exit 1]\nFAIL")
        self.assertIn("FAIL: on target", note)
        self.assertEqual(calls, {"1/2": 1, "2/2": 2})
        self.assertIn("--- AK_SHARD=2/2 ---", (directory / "target-probe.log").read_text())
        away = helper.Away("box1", "k", "r", "img", 1, 1, 256, 1, "", "main", "")
        tip, head = gitcall.git(wt, "rev-parse", "origin/main"), gitcall.git(wt, "rev-parse", "HEAD")
        with patch.object(helper, "start", return_value=(away, None)) as start, \
                patch.object(helper, "finish"), \
                patch.object(helper, "reports", return_value=(b"",) * 4), \
                patch.object(helper, "piece", return_value=["sh", "-c", "exit 0"]) as piece, \
                patch.object(gate, "_home_tests", return_value=False):
            self.assertEqual(roundloop.target_fails(lp, "origin/main", f"$ {command}\n[exit 1]\nFAIL"), "")
        self.assertTrue(piece.called)
        self.assertEqual(start.call_args.kwargs.get("commit"), tip)
        # A helper parcel for a probed commit bundles that commit without moving the checkout.
        with tempfile.TemporaryFile() as parcel:
            helper._parcel(wt, "main", [], {}, parcel, commit=tip)
            parcel.seek(0)
            with tarfile.open(fileobj=parcel) as tar:
                self.assertEqual(tar.extractfile("heads").read().decode().split()[0], tip)
                (bundle := folder / "probe.bundle").write_bytes(tar.extractfile("repo.bundle").read())
        mirror = folder / "mirror"
        gitcall.git(folder, "init", "--bare", "-q", str(mirror))
        gitcall.git(mirror, "bundle", "unbundle", str(bundle))
        self.assertEqual((gitcall.git_out(mirror, "cat-file", "-e", tip)[0],
                          gitcall.git_out(mirror, "cat-file", "-e", head)[0] != 0,
                          gitcall.git(wt, "rev-parse", "HEAD")), (0, True, head))

    def test_real_split_tip_check_records_early_failures_while_sibling_runs(self):
        test_name = "tests/test_calc.py::test_sum"
        started, marker = self.root / "sibling-started", self.root / "early-ran"
        runner = self.root / "suite.py"
        runner.write_text(
            "import os, pathlib, sys, time\n"
            f"test_name = {test_name!r}\n"
            f"started, marker = pathlib.Path({str(started)!r}), pathlib.Path({str(marker)!r})\n"
            "def wait(path):\n"
            "    deadline = time.monotonic() + 10\n"
            "    while not path.exists() and time.monotonic() < deadline:\n"
            "        time.sleep(0.02)\n"
            "    return path.exists()\n"
            "only = os.environ.get('AK_ONLY')\n"
            "if only:\n"
            "    names = pathlib.Path(only).read_text().splitlines()\n"
            "    pathlib.Path(os.environ['AK_RAN']).write_text(''.join(n + '\\n' for n in names))\n"
            "    pathlib.Path(os.environ['AK_FAILED']).write_text(test_name + '\\n')\n"
            "    marker.write_text('early')\n"
            "    sys.exit(1)\n"
            "shard = os.environ['AK_SHARD']\n"
            "if shard == '1/4':\n"
            "    wait(started)\n"
            "    pathlib.Path(os.environ['AK_FAILED']).write_text(test_name + '\\n')\n"
            "    sys.exit(1)\n"
            "if shard == '2/4':\n"
            "    started.write_text('2/4')\n"
            "    sys.exit(0 if wait(marker) else 2)\n"
        )
        history.start_run("fixture", repo=self.root)
        cmd = f"{sys.executable} {runner} # AK_SHARD"
        with patch.dict(os.environ, {"AK_MAX_RUNS": ""}):
            ok, text = self.check([cmd], heavy=True,
                                  checked=(self.run_dir, None, "tip", "1" * 40))
        self.assertFalse(ok, text)
        self.assertTrue(started.exists() and marker.exists())
        with closing(history._connect(readonly=True)) as db:
            rows = db.execute(
                "SELECT command, exit, narrow, cpu_seconds, finished_at, early_failures "
                "FROM checks WHERE run_id='fixture' ORDER BY rowid").fetchall()
            reds = db.execute(
                "SELECT test, flaky FROM test_reds WHERE run_id='fixture'").fetchall()
        self.assertEqual(reds, [(test_name, 0)])
        whole = [r for r in rows if not r[2]]
        narrow = [r for r in rows if r[2]]
        self.assertEqual(sorted(r[0].split()[0] for r in whole),
                         [f"AK_SHARD={k}/4" for k in range(1, 5)])
        self.assertEqual(len(narrow), 2)
        want = json.dumps(landing_history._digests([test_name]), separators=(",", ":"))
        self.assertEqual([(r[1], r[5]) for r in narrow], [(1, want), (1, None)])
        self.assertTrue(all(r[5] is None for r in whole))
        self.assertTrue(all(r[3] is not None and r[4] is not None for r in rows))

    def overlap_split(self, mode, *, blamed=True, chosen=None):
        turns = [self.stack.enter_context((self.root / f"ov-{mode}-{i}").open("a"))
                 for i in range(3)]
        returned, queues, calls, confirmed, flaky, offered, errors = [], [], [], {}, [], [], []
        begun = threading.Barrier(3, timeout=10)
        alone_started, release_alone, release_third = (threading.Event() for _ in range(3))
        shed_one, shed_two, fourth_started, can_readmit = (threading.Event() for _ in range(4))
        offer_helper, helper_took, local_resumed, prior_oom = (threading.Event() for _ in range(4))
        away = helper.Away("vm", "k", "acme", "img", 1, 1, 820, 1, "", "", "")
        no_pause = not blamed or chosen or mode == "prior_oom"

        class Queue(gate._Pieces):
            def __init__(queue, *args, **kwargs):
                super().__init__(*args, **kwargs)
                queues.append(queue)

            def spare(queue):
                before = len(returned)
                super().spare()
                if len(returned) > before:
                    (shed_one if len(returned) == 1 else shed_two).set()

        def boxed(*_args, env, only, ran, failed, on_timeout, abort, **_kw):
            if only:
                calls.append("alone")
                if calls.count("alone") == 1:
                    alone_started.set()
                    self.assertTrue(release_alone.wait(10))
                    if mode in ("silence", "ceiling"):
                        on_timeout("silence" if mode == "silence" else "limit", 101)
                        return worker.TIMEOUT, "", True
                    if mode == "busy":
                        return gate.SUITE_BUSY, "", False
                    if mode == "launch":
                        raise BlockingIOError(errno.EAGAIN, "launch failed")
                    if mode == "exception":
                        raise RuntimeError("retry broke")
                    if mode == "wrong":
                        ran.append("b")
                        return 0, "", False
                    ran.extend(only)
                    if mode in ("signal", "green", "helper"):
                        return (-15 if mode == "signal" else 0), "", False
                    failed.extend(only)
                    return 1, "", False
                ran.extend(only)
                if mode in ("confirm", "last", "oom", "prior_oom", "slow_helper",
                            "control_tip", "control_chosen"):
                    failed.extend(only)
                    return 1, "", False
                return 0, "", False
            shard = env["AK_SHARD"]
            calls.append(shard)
            if shard in ("1/6", "2/6", "3/6") and calls.count(shard) == 1:
                begun.wait()
            if shard == "1/6" and calls.count("1/6") == 1:
                if mode == "prior_oom":
                    prior_oom.set()
                ran.append("a")
                failed.append("a")
                return 1, "", False
            if shard == "2/6":
                self.assertTrue(alone_started.wait(10))
            elif shard == "3/6":
                if mode in ("ceiling", "exception"):
                    deadline = time.monotonic() + 10
                    while not (release_third.is_set() or abort()) and time.monotonic() < deadline:
                        time.sleep(0.01)
                else:
                    self.assertTrue(release_third.wait(10))
            elif shard in ("4/6", "5/6", "6/6"):
                if shard == "4/6":
                    fourth_started.set()
                local_resumed.set()
                if no_pause or mode == "helper":
                    self.assertTrue(release_third.wait(10))
            return 0, "", False

        def limited(*_args, env, **_kw):
            calls.append(f"there:{env['AK_SHARD']}")
            helper_took.set()
            self.assertTrue(release_third.wait(10))
            return 0, "", False

        def ask(*_args, useful, **_kw):
            if not offer_helper.is_set() or offered:
                return None, "no room"
            if mode == "slow_helper":
                offered.append(useful("vm"))
                helper_took.set()
                return (away, None) if offered[0] else (None, "slow")
            if mode == "helper":
                offered.append(True)
                return away, None
            return None, "no room"

        def drive():
            try:
                self.assertTrue(alone_started.wait(10))
                if no_pause:
                    self.assertTrue(fourth_started.wait(10))
                    self.assertEqual((returned, hold.uneven), ([], False))
                    release_alone.set()
                    release_third.set()
                    return
                self.assertTrue(shed_one.wait(10))
                self.assertEqual(sorted(c for c in calls if "/6" in c), ["1/6", "2/6", "3/6"])
                self.assertTrue(hold.uneven)
                self.assertEqual((queues[0].waiting, queues[0].sendable()), ([3, 4, 5], [3, 4, 5]))
                if mode in ("confirm", "flake_alone", "slow_helper"):
                    if mode == "slow_helper":
                        offer_helper.set()
                        self.assertTrue(helper_took.wait(10))
                        self.assertEqual(offered, [False])
                    release_alone.set()
                    self.assertTrue(shed_two.wait(10))
                    self.assertFalse(fourth_started.is_set())
                    can_readmit.set()
                    release_third.set()
                elif mode == "last":
                    release_third.set()
                    self.assertTrue(fourth_started.wait(10))
                    can_readmit.set()
                    release_alone.set()
                elif mode == "helper":
                    can_readmit.set()
                    offer_helper.set()
                    self.assertTrue(helper_took.wait(10) and local_resumed.wait(10))
                    release_alone.set()
                    release_third.set()
                elif mode in ("ceiling", "exception"):
                    release_alone.set()
                else:
                    release_alone.set()
                    self.assertTrue(fourth_started.wait(10))
                    can_readmit.set()
                    release_third.set()
            except BaseException as exc:
                errors.append(exc)
                for ev in (can_readmit, release_alone, release_third):
                    ev.set()

        more = lambda *_: ([returned.pop()] if can_readmit.is_set() and returned else [], 3)
        hold = gate._GateHold(ExitStack(), list(turns), more=more, give_back=returned.extend,
                              cost=(0.8, 410))
        driver = threading.Thread(target=drive, daemon=True)
        driver.start()
        oom = lambda _m, kind="oom": int(kind == "oom" and (
            mode == "oom" and alone_started.is_set() or mode == "prior_oom" and prior_oom.is_set()))
        pace = lambda *_: ({history.machine_name(): 10, "vm": 90}, {"vm": 2})
        try:
            with patch.object(gate._GATE_HELD, "hold", hold, create=True), \
                    patch.object(gate, "_Pieces", Queue), \
                    patch.object(gate, "_piece_fits", return_value=True), \
                    patch.object(gate, "GATE_POLL", 0.01), \
                    patch.object(gate, "busy_turn", return_value=0), \
                    patch.object(gate._SuiteMeasure, "oom", oom), \
                    patch.object(history, "suite_pace", pace), \
                    patch.object(host, "cpu_room", return_value=0), \
                    patch.object(helper, "start", ask), patch.object(helper, "finish"), \
                    patch.object(helper, "piece", return_value=[]), \
                    patch.object(helper, "reports", return_value=(b"",) * 4), \
                    patch.object(worker, "boxed", boxed), patch.object(worker, "limited", limited):
                result = gate.run_suite(
                    SUITE, 60, cwd=self.root, activity=self.run_dir / "gate.log",
                    output=BytesIO(), confirmed=confirmed, flaky=flaky, blamed=blamed,
                    chosen=chosen)
        finally:
            for ev in (can_readmit, release_alone, release_third):
                ev.set()
            driver.join(10)
        if errors:
            raise errors[0]
        self.assertFalse(queues[0].pausing)
        return result, calls, confirmed, flaky

    def test_overlap_pause_handles_confirmation_pass_last_original_interrupted_and_controls(self):
        for mode in ("confirm", "flake_alone", "green", "last", "helper", "slow_helper",
                     "signal", "silence", "busy", "launch", "wrong", "oom", "prior_oom", "ceiling"):
            with self.subTest(mode=mode):
                (code, text, killed), calls, confirmed, flaky = self.overlap_split(mode)
                whole = [c.removeprefix("there:") for c in calls if "/6" in c]
                if mode in ("confirm", "slow_helper"):
                    self.assertEqual((code, killed, confirmed, sorted(whole)),
                                     (1, False, {"1/6": ["a"]}, ["1/6", "2/6", "3/6"]))
                    self.assertIn("not finished, AK_SHARD=1/6's failed tests having failed "
                                  "again alone: AK_SHARD=4/6 AK_SHARD=5/6 AK_SHARD=6/6", text)
                    self.assertFalse(any(c.startswith("there:") for c in calls))
                elif mode == "last":
                    self.assertEqual((code, killed, confirmed), (1, False, {"1/6": ["a"]}))
                    self.assertIn("4/6", whole)
                elif mode in ("oom", "prior_oom"):
                    self.assertEqual((code, killed, confirmed, sorted(whole)),
                                     (1, False, {"1/6": ["a"]}, [f"{k}/6" for k in range(1, 7)]))
                elif mode == "ceiling":
                    self.assertEqual((code, killed), (1, True))
                else:
                    self.assertEqual((code, killed, confirmed, flaky), (0, False, {}, ["a"]))
                    self.assertEqual(set(whole), {f"{k}/6" for k in range(1, 7)})
                    self.assertEqual(whole.count("1/6"), 2)
                    if mode == "helper":
                        self.assertTrue(any(c.startswith("there:") for c in calls), calls)
                        self.assertTrue(any(c in ("4/6", "5/6", "6/6") for c in calls), calls)
        with self.subTest(mode="exception"), self.assertRaisesRegex(RuntimeError, "retry broke"):
            self.overlap_split("exception")
        for mode, kw in (("control_tip", {"blamed": False}),
                         ("control_chosen", {"blamed": True, "chosen": ["a"]})):
            with self.subTest(mode=mode):
                (code, _, killed), calls, confirmed, _ = self.overlap_split(mode, **kw)
                self.assertEqual((code, killed, confirmed), (1, False, {"1/6": ["a"]}))
                self.assertIn("4/6", calls)

    def test_only_a_memory_kill_on_the_last_whole_command_leaves_the_check_short(self):
        history.start_run(self.run_dir.name, repo=self.root)
        for last, kills, short in ((-9, 2, True), (137, 2, True), (137, 1, False),
                                   (1, 2, False), (0, 2, False), (None, 2, False)):
            cmd = gate.Unsharded(SUITE) if last == 137 else "sh suite.sh"
            with self.subTest(last=last, kills=kills):
                exits, marks, pieces, confirmed = [], [], {}, {}
                attempts = []

                def oom(event="oom"):
                    return len(attempts) if event == "oom" else min(kills, len(attempts))

                def boxed(argv, limit, *, env, failed, **_kw):
                    self.assertNotIn("AK_SHARD", env)
                    code = last if attempts else -9
                    attempts.append(code)
                    if code == 137:
                        failed.append("test_price.py")
                    return (-9 if code is None else code), "", code is None

                tree = f"{last}-{kills}"
                with patch.object(gate._SuiteMeasure, "oom", side_effect=oom), \
                        patch.object(worker, "boxed", side_effect=boxed):
                    ok, text = self.check([cmd], heavy=True, exits=exits, marks=marks,
                                          pieces=pieces, confirmed=confirmed, blamed=True,
                                          checked=(self.run_dir, None, "landing", tree))
                self.assertEqual((ok, exits, marks), (last == 0, [[-9, last]], [last]), text)
                self.assertEqual(pieces[cmd], {"1/1": gate.OUT_OF_MEMORY} if short else {})
                red = land.red_part([cmd], marks, pieces, confirmed, cmd, ok, over=["test_price.py"])
                self.assertEqual(bool(red.get("short")), short, red)
                with closing(history._connect(readonly=True)) as db:
                    rows = db.execute("SELECT command, exit, split_id FROM checks WHERE tree=? "
                                      "ORDER BY rowid", (tree,)).fetchall()
                self.assertEqual(rows, [(cmd, -9, None), (cmd, last, None)])

    def test_whole_command_confirms_only_matching_failures_from_completed_attempts(self):
        history.start_run(self.run_dir.name, repo=self.root)
        price, tax = "test_price.py", "test_tax.py"
        cmd = gate.Unsharded(SUITE)
        cases = [
            ([(1, price), (1, tax)], []),
            ([(0, price, tax), (0, tax)], []),
            ([(1,), (1, tax)], []),
            ([(143, tax), (1, tax)], []),
            ([(1, tax), (124, tax)], []),
            ([(143, tax)], []),
            ([(1, tax)], [tax]),
            ([(0, price, tax), (2, tax, price)], [tax, price]),
        ]
        for index, (attempts, expected) in enumerate(cases):
            with self.subTest(attempts=attempts):
                reports = iter(attempts)

                def boxed(*_args, failed, **_kw):
                    code, *names = next(reports)
                    failed.extend(names)
                    return code, "", False

                exits, confirmed, flaky = [], {}, []
                with patch.object(worker, "boxed", side_effect=boxed):
                    ok, text = self.check([cmd], checked=(self.run_dir, None, "tip", str(index)),
                                          retry_commands=len(attempts) > 1, exits=exits,
                                          confirmed=confirmed, flaky=flaky)
                self.assertFalse(ok, text)
                self.assertEqual(exits, [[a[0] for a in attempts]])
                self.assertEqual((confirmed[cmd]["1/1"], flaky), (expected, []))
                with closing(history._connect(readonly=True)) as db:
                    rows = db.execute("SELECT test FROM test_reds WHERE tree=?", (str(index),))
                    self.assertCountEqual([test for test, in rows], expected)

    def test_whole_local_command_naming_failure_fails_even_on_zero_exit(self):
        for name in ("test_price.py", "test_ok.py"):
            (self.root / name).touch()
        history.start_run(self.run_dir.name, repo=self.root)
        cmd = 'printf "PASS  test_ok.py (12.0s)"; echo test_price.py >>"$AK_FAILED"'
        exits, confirmed, saved_green = [], {}, []
        save = gate._SuiteMeasure.save

        def record_save(measure, path, pieces, places, green):
            saved_green.append(green)
            return save(measure, path, pieces, places, green)

        with patch.object(gate._SuiteMeasure, "save", record_save):
            ok, text = self.check([cmd], heavy=True, checked=(self.run_dir, None, "landing", "a" * 40),
                                  blamed=True, exits=exits, confirmed=confirmed)
        self.assertFalse(ok, text)
        self.assertEqual(exits, [[0, 0]])
        self.assertEqual(confirmed, {cmd: {"1/1": ["test_price.py"]}})
        self.assertEqual(saved_green, [False, False])
        self.assertIn("PASS  test_ok.py (12.0s)\n[named as failed (AK_FAILED): test_price.py]", text)
        self.assertEqual(suite_times.read(suite_times.handed(self.root)), {"test_ok.py": 12.0})
        with closing(history._connect(readonly=True)) as db:
            rows = db.execute("select kind, exit from checks where run_id=?",
                              (self.run_dir.name,)).fetchall()
        self.assertEqual(rows, [("landing", 1), ("landing", 1)])

        # Passing on retry preserves flake reporting and learns only the passing attempt's time.
        flaky_cmd = (
            'if [ -e passed ]; then echo "PASS  test_price.py (4.5s)"; '
            'else touch passed; echo "PASS  test_price.py (0.4s)"; echo test_price.py >"$AK_FAILED"; fi')
        exits, confirmed, flaky = [], {}, []
        ok, text = self.check([flaky_cmd], checked=(self.run_dir, None, "landing", "b" * 40),
                              blamed=True, exits=exits, confirmed=confirmed, flaky=flaky)
        self.assertTrue(ok, text)
        self.assertEqual(exits, [[0, 0]])
        self.assertEqual(confirmed, {flaky_cmd: {"1/1": []}})
        self.assertEqual(flaky, ["test_price.py"])
        self.assertEqual(suite_times.read(suite_times.handed(self.root)),
                         {"test_ok.py": 12.0, "test_price.py": 4.5})
        with closing(history._connect(readonly=True)) as db:
            rows = db.execute("select kind, exit from checks where run_id=? and tree=?",
                              (self.run_dir.name, "b" * 40)).fetchall()
        self.assertEqual(rows, [("landing", 1), ("landing", 0)])

    def test_pinned_and_split_pieces_keep_raw_zero_but_retry_named_failures(self):
        history.start_run(self.run_dir.name, repo=self.root)
        cmd = ('[ "$AK_SHARD" != 2/2 ] || exit 0; '
               '[ -z "$AK_ONLY" ] || cp "$AK_ONLY" "$AK_RAN"; '
               'echo test_price.py >"$AK_FAILED"')
        for shard, exits, rows, reds in (
                ("1/2", [[0, 0]], [1, 1], {}),
                (None, [[0], [0, 0, 0]], [0, 1, 1, 1], {"1/2": ["test_price.py"]})):
            with self.subTest(shard=shard):
                raw, pieces, confirmed = [], {}, {}
                ok, text = self.check([cmd], shard=shard, exits=raw, pieces=pieces, confirmed=confirmed,
                                      checked=(self.run_dir, str(shard), "landing", "a" * 40), blamed=True)
                self.assertFalse(ok, text)
                self.assertEqual((sorted(raw), pieces[cmd]["1/2"], confirmed[cmd]), (exits, 1, reds))
                self.assertIn("[named as failed (AK_FAILED): test_price.py]", text)
                with closing(history._connect(readonly=True)) as db:
                    self.assertEqual([code for code, in db.execute(
                        "SELECT exit FROM checks WHERE round=? ORDER BY exit", (str(shard),))], rows)

    def test_only_the_contradicted_attempt_loses_its_pass_times(self):
        (self.root / "test_tax.py").touch()
        fast = 'echo "PASS  test_tax.py (1s)"'
        slow = 'echo "PASS  test_tax.py (15s)"'
        for shard in ("1/2", None):
            with self.subTest(shard=shard):
                cmd = ('[ "$AK_SHARD" != 2/2 ] || exit 0; '
                       'if [ -n "$AK_ONLY" ]; then cp "$AK_ONLY" "$AK_RAN"; '
                       'elif [ ! -e once ]; then touch once; '
                       f'{fast}; echo "PASS  test_tax.py::case (2s)"; '
                       'echo test_tax.py::case >"$AK_FAILED"; fi')
                timings, flaky = {}, []
                ok, text = self.check([fast, slow, cmd], shard=shard, timings=timings, flaky=flaky)
                self.assertTrue(ok, text)
                self.assertEqual(flaky, ["test_tax.py::case"])
                self.assertEqual(timings[cmd][0], {})
                self.assertEqual(timings[slow][0], {"test_tax.py": 15})
                self.assertEqual(suite_times.read(suite_times.handed(self.root)), {"test_tax.py": 15})
                (self.root / "once").unlink()

    def test_a_pinned_go_of_some_tests_keeps_no_time_of_one_it_named_failed(self):
        for name in ("test_tax.py", "test_ok.py"):
            (self.root / name).touch()
        whole = 'echo "PASS  test_tax.py (60s)"'
        narrowed = ('cp "$AK_ONLY" "$AK_RAN"; head -n 1 "$AK_ONLY" >"$AK_FAILED"; '
                    'echo "PASS  test_tax.py (2s)"; echo "PASS  test_ok.py (3s)"')
        for failed in ("test_tax.py", "test_tax.py::case"):
            for end in ("", "; exit 1"):
                with self.subTest(failed=failed, end=end):
                    # The whole file's time, from another command of the same check, stays.
                    ok, text = self.check([whole, narrowed + end], shard="1/2",
                                          only=[failed, "test_ok.py"])
                    self.assertFalse(ok, text)
                    self.assertEqual(suite_times.read(suite_times.handed(self.root)),
                                     {"test_tax.py": 60, "test_ok.py": 3})

    def test_a_split_piece_that_exits_nonzero_keeps_only_its_clean_retry_time(self):
        (self.root / "test_tax.py").touch()
        self.check(['echo "PASS  test_tax.py (60s)"'])
        red = 'echo "PASS  test_tax.py (2s)"; echo test_tax.py >"$AK_FAILED"; exit 1'
        for alone, whole, timed, kept in ((red, red, None, 60), ("exit 0", "exit 0", {}, 60), (
                "exit 0", 'echo "PASS  test_tax.py (150s)"', {"test_tax.py": 150}, 150)):
            with self.subTest(alone=alone, whole=whole):
                cmd = ('[ "$AK_SHARD" != 2/2 ] || exit 0; '
                       f'if [ -n "$AK_ONLY" ]; then cp "$AK_ONLY" "$AK_RAN"; {alone}; fi; '
                       f'if [ ! -e once ]; then touch once; {red}; fi; {whole}')
                timings = {}
                ok, text = self.check([cmd], timings=timings)
                self.assertEqual(ok, timed is not None, text)
                self.assertEqual(timings, {cmd: (timed, 2)} if ok else {})
                self.assertEqual(suite_times.read(suite_times.handed(self.root)),
                                 {"test_tax.py": kept})
                (self.root / "once").unlink()

    def test_a_test_two_pieces_time_keeps_the_last_time_printed_by_a_go_that_passed_it(self):
        (self.root / "test_shared.py").touch()
        for red, kept in ((False, 130), (True, 5)):
            with self.subTest(red=red):
                printed, ended = threading.Event(), threading.Event()

                def piece(*_args, env, only, ran, failed, output, **_kw):
                    if env["AK_SHARD"] == "1/2":
                        output.write(b"PASS  test_shared.py (5s)\n")
                        printed.set()
                        self.assertTrue(ended.wait(10))     # the last to end printed first
                    elif only:
                        ran.extend(only)
                    elif not ended.is_set():
                        self.assertTrue(printed.wait(10))
                        output.write(b"PASS  test_shared.py (130s)\n")
                        failed.extend(["test_shared.py"] * red)
                        finish = output.finish
                        output.finish = lambda: (finish(), ended.set())
                        return int(red), "", False
                    return 0, "", False

                timings = {}
                with patch.object(worker, "boxed", side_effect=piece):
                    ok, text = self.check(timings=timings)
                self.assertTrue(ok, text)
                self.assertEqual(timings, {SUITE: ({"test_shared.py": kept}, 2)})
                self.assertEqual(suite_times.read(suite_times.handed(self.root)),
                                 {"test_shared.py": kept})

    def test_whole_local_command_skips_only_contradicted_pass_timings(self):
        literal = "test_\ufffd.py"
        raw = b"test_\xff.py".decode(errors="surrogateescape")
        (self.root / "tests").mkdir()
        for name in ("test_tax.py", "test_setup.py", "test_ok.py", literal, raw, "tests/test_tax.py"):
            (self.root / name).touch()
        self.assertTrue(self.check([
            f'echo "PASS  ./test_tax.py (60.0s)"; echo "PASS  {literal} (55.0s)"; '
            'echo "PASS  tests/test_tax.py (45.0s)"'])[0])

        # Contradicted PASS timings are skipped on zero, nonzero and signal exits, across ./ paths,
        # surrogateescape vs U+FFFD spellings, and related case labels in both directions.
        cases = [
            (r'''printf 'PASS  ./test_tax.py (1.0s)\nPASS  test_tax.py::sub (0.2s)\n'''
             r'''PASS  test_tax.py#tag (0.3s)\nPASS  test_\xff.py (2.0s)\nPASS  test_ok.py (9.0s)\n'
printf 'test_tax.py\ntest_\xff.py\n' >"$AK_FAILED"
exit 0'''),
            'echo "PASS  test_tax.py (1.0s)"; echo test_tax.py >"$AK_FAILED"; exit 1',
            'echo "PASS  test_tax.py (1.5s)"; echo test_tax.py >"$AK_FAILED"; kill -TERM $$',
            (r'printf "PASS  test_\377.py (2s)\n"; '
             f'echo "PASS  {literal} (3s)"; echo {literal} >"$AK_FAILED"; '
             'echo "PASS  tests/test_tax.py (0.5s)"; '
             'echo "PASS  tests/test_tax.py::good (7.0s)"; '
             'echo tests/./test_tax.py::bad >>"$AK_FAILED"'),
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                self.assertFalse(self.check([cmd])[0])
                saved = suite_times.read(suite_times.handed(self.root))
                by_file = suite_times.by_file(saved)
                self.assertEqual((by_file["test_tax.py"], saved[literal], saved["tests/test_tax.py"]),
                                 (60.0, 55.0, 45.0), saved)
        saved = suite_times.read(suite_times.handed(self.root))
        self.assertEqual(saved["test_ok.py"], 9.0)
        self.assertEqual(saved["tests/test_tax.py::good"], 7.0)
        self.assertNotIn("test_tax.py::sub", saved)
        self.assertNotIn("test_tax.py#tag", saved)

        # Retries and earlier commands in the same check retain their legitimate timings.
        retry = ('echo test_tax.py >"$AK_FAILED"; if [ -e flag ]; then '
                 'echo "PASS  test_tax.py (2s)"; exit 1; else touch flag; '
                 'echo "PASS  test_tax.py (8s)"; exit 0; fi')
        exits = []
        self.assertFalse(self.check([retry], exits=exits)[0])
        self.assertEqual(exits, [[0, 1]])
        self.assertEqual(suite_times.by_file(suite_times.read(suite_times.handed(self.root)))["test_tax.py"], 60.0)

        fast = 'echo "PASS  test_setup.py (0.1s)"'
        slow = 'echo "PASS  test_setup.py (15.0s)"'
        red = fast + '; echo test_setup.py >"$AK_FAILED"'
        self.assertFalse(self.check([fast, slow, red])[0])
        self.assertEqual(suite_times.read(suite_times.handed(self.root))["test_setup.py"], 15.0)

    def test_a_whole_landing_keeps_whether_its_times_answer_for_each_test_it_ran(self):
        history.start_run(self.run_dir.name, repo=self.root)
        (self.root / "ran").write_text("a.py\n")
        a, b = r"PASS  a.py (0.1s)\n", r"PASS  b.py (0.2s)\n"
        ran = "printf '{}' >\"$AK_RAN\"".format
        one, both, long = ran(r"a.py\n"), ran(r"a.py\r\nb.py\n"), "x" * 9000
        cases = [
            (both, a + b, 1), (ran(r"a.py\na.py::case\n"), r"PASS  a.py (0.0s)\n", 1),
            (both, fr"caf\351\n{long}\nPASS  {long}\n" + a + b + long, 1),
            # A test without a time, a time without a test, and a test named or timed twice.
            (both, a, 0), (one, a + b, 0), (ran(r"a.py\na.py\n"), a, 0), (one, a + a, 0),
            (both, a + b + r"PASS  b.py (0.3s)\n", 0), (ran(r"a.py::x\n"), a, 0),
            # Times the record would not keep, or cut short.
            (one, r"PASS  a.py (0.1s)\r\n", 0), (one, "PASS  a.py (0.1s)", 0),
            (one, r"PASS  a.py (fast)\n", 0), (one, a + "PASS  a.py (", 0),
            (ran(long), fr"PASS  {long} (1s)\n", 0), (one, f"PASS  a.py ({'9' * 400}s)\\n", 0),
            # No report to read, none of which holds up or fails the check.
            (":", a, 0), ('ln -s "$PWD/ran" "$AK_RAN"', a, 0), ('mkfifo "$AK_RAN"', a, 0),
            (one + '; chmod 0 "$AK_RAN"', a + b, 0), (ran(r"a\377.py\n"), r"PASS  a\377.py (1s)\n", 0),
            (both, "ok", None), (":", fr"caf\351\nPASS  caf\351.py\nPASS  check ok\n{long}\n", None),
            (":", fr"PASS  {long}\nPASS  {long} ok\n{long}", None)]
        # One log holds them all, so each is read from where its own output starts.
        commands = [gate.Unsharded(f"[ -z \"${{AK_SHARD+x}}\" ] || exit 3; {report}; printf '{said}'")
                    for report, said, _ in cases]
        ok, text = self.check(commands, checked=(self.run_dir, None, "landing", "a" * 40))
        self.assertTrue(ok, text)
        unasked = f"[ -z \"${{AK_RAN+x}}\" ] || exit 3; printf '{a}'"
        for kind, command, code in (
                ("landing", unasked, 0), ("landing", unasked + " # AK_SHARD", 3),
                ("tip", unasked, 0), ("tip", unasked + " # AK_SHARD", 3),
                ("done-when", unasked + " # AK_SHARD", 0), ("chosen", unasked + " # AK_SHARD", 0)):
            self.assertEqual(self.check([gate.Unsharded(command)], retry_commands=False,
                                        checked=(self.run_dir, None, kind, "b" * 40))[0], not code)
        with closing(history._connect(readonly=True)) as db:
            rows = db.execute("SELECT exit, timings_complete FROM checks ORDER BY rowid").fetchall()
        for (report, said, kept), row in zip(cases, rows):
            with self.subTest(report=report[:60], said=said[:60]):
                self.assertEqual(row, (0, kept))
        self.assertEqual(rows[len(cases):], [(0, None), (3, None), (0, None), (3, None), (0, None), (0, None)])

    def test_a_whole_tip_keeps_whether_its_times_answer_for_each_test_it_ran(self):
        history.start_run(self.run_dir.name, repo=self.root)
        (self.root / "checks").mkdir()
        for name in ("test_small.py", "checks/test_price.py"):
            (self.root / name).touch()
        small, price = r"PASS  test_small.py (0.1s)\n", r"PASS  checks/test_price.py (0.2s)\n"
        ran = "printf '{}' >\"$AK_RAN\"".format
        both = ran(r"test_small.py\nchecks/test_price.py\n")
        dup = ran(r"test_small.py\nchecks/test_price.py\ntest_small.py\n")
        wrap = lambda body: gate.Unsharded(f'[ -z "${{AK_SHARD+x}}" ] || exit 3; {body}')
        cases = [
            ("partial", wrap(f"{both}; printf '{small}'"), {"test_small.py": 0.1}, 0),
            ("complete", wrap(f"{both}; printf '{small}{price}'"),
             {"test_small.py": 0.1, "checks/test_price.py": 0.2}, 1),
            ("untimed", wrap(f"{both}; echo test_small.py"), {}, None),
            ("empty", wrap(f":; printf '{small}'"), {"test_small.py": 0.1}, 0),
            ("duplicate", wrap(f"{dup}; printf '{small}{price}'"),
             {"test_small.py": 0.1, "checks/test_price.py": 0.2}, 0),
        ]
        for label, cmd, priced, kept in cases:
            with self.subTest(case=label):
                timings = {}
                ok, text = self.check([cmd], heavy=True, timings=timings,
                                      checked=(self.run_dir, None, "tip", label))
                self.assertTrue(ok, text)
                self.assertEqual(timings[cmd], (priced, 1))
                with closing(history._connect(readonly=True)) as db:
                    rows = db.execute("SELECT exit, timings_complete, split_id FROM checks "
                                      "WHERE kind='tip' AND tree=?", (label,)).fetchall()
                self.assertEqual(rows, [(0, kept, None)])
        self.assertEqual(suite_times.read(suite_times.handed(self.root)),
                         {"test_small.py": 0.1, "checks/test_price.py": 0.2})

        # Contradicted, failed, retried, interrupted and pinned tip goes keep no false evidence.
        contradicted = wrap(f"{both}; printf '{small}{price}'; echo test_small.py >\"$AK_FAILED\"")
        self.assertFalse(self.check([contradicted], heavy=True, retry_commands=False,
                                    checked=(self.run_dir, None, "tip", "contradicted"))[0])
        retried = wrap(f'if [ -e once ]; then {both}; printf "{small}{price}"; '
                       f'else touch once; {both}; printf "{small}"; exit 1; fi')
        self.assertTrue(self.check([retried], heavy=True,
                                   checked=(self.run_dir, None, "tip", "retried"))[0])
        silenced = wrap(f"{both}; printf '{small}{price}'; sleep 30")
        self.assertFalse(self.check([silenced], retry_commands=False, silence=0.15,
                                    checked=(self.run_dir, None, "tip", "silenced"))[0])
        pinned = gate.Unsharded(f'[ -z "${{AK_RAN+x}}" ] || exit 3; printf "{small}" # AK_SHARD')
        self.assertTrue(self.check([pinned], shard="1/1", retry_commands=False,
                                   checked=(self.run_dir, None, "tip", "pinned"))[0])
        with closing(history._connect(readonly=True)) as db:
            for tree, expected in (("contradicted", [(1, None, None)]),
                                   ("retried", [(1, None, None), (0, 1, None)]),
                                   ("silenced", [(None, None, None)]),
                                   ("pinned", [(0, None, None)])):
                rows = db.execute("SELECT exit, timings_complete, split_id FROM checks "
                                  "WHERE kind='tip' AND tree=? ORDER BY rowid", (tree,)).fetchall()
                self.assertEqual(rows, expected, tree)

    def test_the_newest_whole_pass_is_proof_only_if_its_times_answer_for_its_tests(self):
        history.start_run(self.run_dir.name, repo=self.root)
        project, line = "a" * 12, "main"
        with closing(history._connect()) as db, db:
            db.execute("UPDATE runs SET suite_repository_id=?", (project,))
        command = (r""": "$AK_SHARD"; [ -z "$AK_RAN" ] || printf 'a.py\nb.py\n' >"$AK_RAN"; """
                   r"""[ -f untimed ] || echo 'PASS  a.py (1s)'; [ -f partial ] || [ -f untimed ] """
                   r"""|| echo 'PASS  b.py (1s)'""")
        head, tree = "c" * 40, "b" * 40

        def whole(decision, report=None):
            for name in ("partial", "untimed"):
                (self.root / name).unlink(missing_ok=True)
            if report:
                (self.root / report).touch()
            base = tree if decision == "behind" else "d" * 40
            with landing_history.check(self.run_dir, {"waiting_on": {"line": line}},
                                       {"tree_sha": tree, "head_sha": head}, decision, None,
                                       shadow=(base, tree, (command,))) as result:
                ok, text = self.check([gate.Unsharded(command)], heavy=True, checked=(
                    self.run_dir, None, "tip" if decision == "behind" else "landing", head))
                self.assertTrue(ok, text)
                result.outcome, result.marks = "pass", [0]

        def passed(**kw):
            return verification_result.suite_passed(line, project, command, **kw)

        for first, second in (("check", "behind"), ("behind", "check")):
            with self.subTest(first=first, second=second):
                whole(first)
                self.assertTrue(passed())
                whole(second, "partial")
                self.assertFalse(passed())
                self.assertFalse(passed(split_above=-1))
                self.assertFalse(passed(before=("waiting", time.time())))
                whole(first, "untimed")
                self.assertTrue(passed())
                whole(second)
                self.assertTrue(passed())
        whole("behind", "partial")
        history.update_run(self.run_dir.name, final_state="pass", finished_at=time.time())
        self.assertFalse(passed())
        self.assertTrue(passed(landed=True))    # a tip is no landing: the newest of those is complete
        with closing(history._connect(readonly=True)) as db:
            joined, = db.execute("SELECT started_at FROM landing_decisions ORDER BY rowid DESC").fetchone()
            self.assertEqual(db.execute("SELECT outcome, exit FROM landing_decisions, checks "
                                        "WHERE checks.rowid=through_check ORDER BY through_check DESC"
                                        ).fetchone(), ("pass", 0))
        self.assertTrue(passed(before=("waiting", joined)))
        whole("check", "partial")
        self.assertFalse(passed(landed=True))

    def test_reading_a_whole_landing_s_reports_is_no_part_of_its_time(self):
        history.start_run(self.run_dir.name, repo=self.root)
        command = gate.Unsharded('echo a.py >"$AK_RAN"; echo "PASS  a.py (1s)" # AK_SHARD')
        wall, monotonic = time.time, time.monotonic
        names, complete = worker.names, suite_times.timings_complete

        for kind in ("landing", "tip"):
            with self.subTest(kind=kind):
                late, took = [0], {}

                def slow(read, *args):
                    late[0] += 10_000
                    return read(*args)

                # The wall clock is set forward meanwhile too, which moves no duration.
                with patch.object(time, "time", lambda: wall() + 7 * late[0]), \
                        patch.object(time, "monotonic", lambda: monotonic() + late[0]), \
                        patch.object(worker, "names", lambda path, repeated=False: (
                            slow(names, path, True) if repeated else names(path))), \
                        patch.object(suite_times, "timings_complete",
                                     lambda *args: slow(complete, *args)):
                    ok, text = self.check([command], took=took,
                                          checked=(self.run_dir, None, kind, "a" * 40))
                self.assertTrue(ok, text)
                self.assertEqual(late[0], 20_000)
                with closing(history._connect(readonly=True)) as db:
                    (kept, seconds), = db.execute(
                        "SELECT timings_complete, finished_at - started_at FROM checks "
                        "WHERE kind=?", (kind,))
                self.assertEqual(kept, 1)
                for measured in (seconds, took[command][0]):
                    self.assertGreater(measured, 0)
                    self.assertLess(measured, 10_000)


if __name__ == "__main__":
    unittest.main()
