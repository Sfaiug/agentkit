"""A check keeps the host's memory reserve when its turn files fill the descriptor table."""

from contextlib import ExitStack, contextmanager, suppress
import errno
import fcntl
from itertools import product
import json
import os
from pathlib import Path
import resource
import sys
import tracemalloc
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_capacity_shared_reserve as shared
from agentkit import behind, config, gate, record, stuck, update, watch

# 1,040 MiB above the default 20% reserve: two 500 MiB pieces; five with no reserve.
HOST = {"total": 8000, "free": 2640}


def nfs_flock(fh, operation, flock=fcntl.flock):
    """flock as NFS emulates it: an exclusive lock needs a handle open for writing."""
    if operation & fcntl.LOCK_EX and fcntl.fcntl(fh, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY:
        raise OSError(errno.EBADF, os.strerror(errno.EBADF))
    return flock(fh, operation)


@contextmanager
def descriptors(free):
    """Exactly `free` more descriptors this process can open."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    highest = max(map(int, os.listdir("/proc/self/fd")))
    resource.setrlimit(resource.RLIMIT_NOFILE, (highest + free + 64, hard))
    filler = []
    try:
        with suppress(OSError):
            while True:
                filler.append(os.open(os.devnull, os.O_RDONLY))
        for _ in range(free):
            os.close(filler.pop())
        yield
    finally:
        for fd in filler:
            os.close(fd)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


class ReserveBeforeSlots(unittest.TestCase):
    setUp, sample, request = (shared.SharedReserve.setUp, shared.SharedReserve.sample,
                              shared.SharedReserve.request)

    def idle_files(self, count):
        gate.config.RUNS.mkdir(exist_ok=True)
        for index in range(count):
            gate.gate_lock(None, index).touch()

    def test_the_reserve_holds_with_every_idle_turn_file_open(self):
        self.sample(**HOST)
        with self.request():    # what admission imports, before the table is full
            pass
        settings = (("", None, 2), ("min_free_mb = 1930\n", None, 1),
                    ("min_free_mb = 0\n", None, 5), ("min_free_mb = 0\n", "1930", 1))
        for files, (setting, minimum, places), spare in product((16, 32, 64, 128), settings, (0, 1)):
            self.idle_files(files)
            self.settings.write_text(setting)
            environ = {} if minimum is None else {"AK_MIN_FREE_MB": minimum}
            # One descriptor for .heavy-costs beside every turn file, and a control with one more.
            with self.subTest(files=files, setting=setting, minimum=minimum, spare=spare), \
                    patch.dict(os.environ, environ), descriptors(files + 1 + spare), \
                    self.request() as hold:
                self.assertEqual(len(hold.slots), places)

    def test_a_held_turn_keeps_its_price_with_every_turn_file_open(self):
        self.idle_files(16)
        self.settings.write_text("min_free_mb = 1600\n")
        self.sample(HOST["total"], 8000)
        with patch.object(fcntl, "flock", nfs_flock), gate.gate_lock(None, 0).open("a") as rival:
            fcntl.flock(rival, fcntl.LOCK_EX)
            gate._say_cost(rival, (1, 4500))
            # 1,900 MiB above the reserve beside it: three 500 MiB pieces, eleven priced at 500.
            with self.request() as hold:    # and what admission imports, before the table is full
                self.assertEqual(len(hold.slots), 3)
            with descriptors(2):    # .heavy-costs and one turn file at a time
                self.assertEqual(gate.places(*shared.COST), 3)
            with descriptors(16 + 1), self.request() as hold:
                self.assertEqual(len(hold.slots), 3)

    def test_repricing_keeps_the_group_with_one_descriptor_free(self):
        os.environ["AK_CGROUP_ROOT"] = str(self.root)
        membership = Path(os.environ["AK_CGROUP_FILE"])
        membership.write_text("0::/acme/check\n")
        self.sample(free=1500)
        with self.request() as hold:
            self.sample(free=300)
            with descriptors(1):
                hold.suite((1, 400))
            self.assertEqual(gate._heavy_held(), [(1, 400, self.root / "acme/check", 0)])
            membership.write_text("0::/widget/check\n")
            self.sample(free=5000, memory_groups=[[str(self.root / "widget"), 500, 500]])
            self.assertEqual(gate.places(*shared.COST), 1)

    def test_growing_to_full_then_shedding_leaves_room_to_read_the_reserve(self):
        # .heavy-costs and the twelve turns 8,000 MiB free fits above its reserve, then one spare;
        # from two turns, or from eleven, which grows by one alone
        for (first, start), spare in product(((HOST["free"], 2), (7100, 11)), (0, 1)):
            self.sample(HOST["total"], first)
            with self.subTest(start=start, spare=spare), descriptors(13 + spare), \
                    self.request() as hold:
                held = [len(hold.slots)]
                for free in (8000, HOST["free"]) * 5:
                    self.sample(HOST["total"], free)
                    freed = hold.more(hold.slots, 0, shared.COST)[0]
                    hold.slots += freed
                    hold.idle += freed
                    held.append(len(hold.slots))
                    if free == 8000:
                        hold.shed()    # to the one turn a suite keeps
                        shared.age_turns(hold)
                self.assertEqual(held, [start] + [11 + spare, 3] * 5)

    def test_denied_growth_leaves_room_to_read_the_reserve_with_worker_output_open(self):
        self.idle_files(12)
        self.settings.write_text("min_free_mb = 1930\n")
        self.sample(**HOST)
        # Twelve turns, the wait marker, .heavy-costs and one spare the worker takes.
        with descriptors(15), self.request() as hold, \
                gate.landing_wait(True, 1, "older-check", True, False):
            self.assertEqual(len(hold.slots), 1)
            self.sample(HOST["total"], 8000)
            self.assertEqual(hold.more(hold.slots, 0, shared.COST), ([], 12))
            next(gate.config.RUNS.glob(".landing-wait-*")).unlink()
            shared.age_turns(hold)
            self.sample(**HOST)
            with (self.root / "worker-output.log").open("a"):
                hold.slots += hold.more(hold.slots, 0, shared.COST)[0]
            self.assertEqual(len(hold.slots), 2)

    def test_only_a_full_table_gives_a_turn_back(self):
        self.sample(**HOST)
        with patch.object(gate.os, "dup", side_effect=PermissionError(errno.EPERM, "denied")), \
                self.request() as hold:
            self.assertEqual(len(hold.slots), 2)

    def test_a_later_poll_reads_the_reserve_changed_meanwhile(self):
        self.idle_files(16)
        self.settings.write_text("min_free_mb = 2640\n")
        self.sample(**HOST)
        polls = []

        def until(seconds):
            polls.append(seconds)
            shared.age_turns(rival)
            self.settings.write_text("min_free_mb = 1930\n")
            return seconds and len(polls) > 1

        with self.request() as rival, descriptors(16 + 1), \
                self.request(wait=True, until=until) as hold:
            self.assertEqual((len(rival.slots), polls), (1, [gate.GATE_POLL, 0]))
            self.assertEqual(len(hold.slots) if hold else 0, 1)

    def test_turns_given_back_to_an_older_check_leave_the_table_as_they_found_it(self):
        self.idle_files(12)
        self.settings.write_text("min_free_mb = 1930\n")
        self.sample(HOST["total"], 8000)
        polls = []

        def until(seconds):
            polls.append(seconds)
            if seconds:    # the rival's turn and the older check go
                fcntl.flock(rival, fcntl.LOCK_UN)
                older.unlink()
            return len(polls) > 2

        with ExitStack() as stack:
            stack.enter_context(gate.landing_wait(True, 1, "older-check", True, False))
            older = next(gate.config.RUNS.glob(".landing-wait-*"))
            rival = stack.enter_context(gate.gate_lock(None, 0).open("a"))
            fcntl.flock(rival, fcntl.LOCK_EX)
            with descriptors(13), self.request(wait=True, until=until) as hold:
                taken = len(hold.slots)
                hold.shed()
                shared.age_turns(hold)
                self.sample(**HOST)
                hold.slots += hold.more(hold.slots, 0, shared.COST)[0]
                # eleven of twelve, a descriptor left for the next look, and one cleanup for all
                self.assertEqual((polls, taken, len(hold.slots), len(hold.files._exit_callbacks)),
                                 ([gate.GATE_POLL, 0], 11, 2, 1))

    def test_turn_scans_keep_only_the_matching_entries(self):
        runs = gate.config.RUNS
        runs.mkdir(parents=True, exist_ok=True)
        unrelated_bytes = 0
        dfd = os.open(runs, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for index in range(2000):
                name = f"20261230-0608-unrelated-run-{index:04d}-{'x' * 80}"
                unrelated_bytes += len(name.encode())
                os.close(os.open(name, os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=dfd))
        finally:
            os.close(dfd)

        for index in (0, 12):
            gate.gate_lock(None, index).touch()
        for name in (".heavy-.lock", ".heavy-[99].lock", ".heavy-99.lock.tmp",
                     ".merge-acme.behind.lock"):
            (runs / name).touch()
        (runs / ".heavy-7.lock").mkdir()
        (runs / ".heavy-8.lock").symlink_to(runs / "missing-target")
        (runs / ".landing-wait-dir").mkdir()
        (runs / ".landing-wait-broken").symlink_to(runs / "missing-target")
        dead = runs / ".landing-wait-dead"
        dead.write_text(json.dumps({"since": 1.0, "run_id": "dead"}))
        behind_files = [runs / name for name in (".merge-acme.behind", ".merge-.behind",
                                                 ".merge-[1].behind")]
        for path in behind_files:
            path.write_text("[]")
        now = 1_700_000_000.0
        passing = json.dumps({"took": [10, 10, 10], "started": now - 60, **record.process_owner()})
        for name in (".merge-b.passes", ".merge-a.passes"):
            (runs / name).write_text(passing)

        # Warm lazy imports before tracing memory so the bound measures only the lookups.
        self.assertIsNone(update.owed_live(now))

        bound = unrelated_bytes / 4
        with gate.landing_wait(True, 100.0, "live-waiter", "acme.lock", False):
            tracemalloc.start()
            try:
                for label, call, check in (
                        ("heavy", gate._heavy_max_existing, lambda got: self.assertEqual(got, 12)),
                        ("waiters", gate._landing_waiters,
                         lambda got: self.assertEqual(
                             got, [("acme.lock", False, 100.0, "live-waiter", True)])),
                        ("health", lambda: watch.gates_health([]),
                         lambda got: self.assertIn("suite turns holding now", got)),
                        ("behind", behind.lines,
                         lambda got: self.assertEqual(
                             got, {".merge-acme.lock", ".merge-.lock", ".merge-[1].lock"})),
                        ("stalls", lambda: list(stuck.stalls(now)),
                         lambda got: self.assertEqual(
                             got, [(".merge-a.lock:" + str(now - 60), None, None),
                                   (".merge-b.lock:" + str(now - 60), None, None)]))):
                    tracemalloc.reset_peak()
                    result = call()
                    _, peak = tracemalloc.get_traced_memory()
                    with self.subTest(lookup=label):
                        check(result)
                        self.assertLess(peak, bound)
            finally:
                tracemalloc.stop()

            self.assertFalse(dead.exists())
            with descriptors(1):
                self.assertEqual(gate._landing_waiters(),
                                 [("acme.lock", False, 100.0, "live-waiter", True)])
                self.assertIn("suite turns holding now", watch.gates_health([]))
                self.assertEqual(gate._heavy_max_existing(), 12)

            higher = gate.gate_lock(None, 27)
            higher.touch()
            self.assertEqual(gate._heavy_max_existing(), 27)
            higher.unlink()
            self.assertEqual(gate._heavy_max_existing(), 12)

            dir_slot = gate.gate_lock(None, 15)
            dir_slot.mkdir()
            self.assertEqual(gate._heavy_max_existing(), 15)
            dir_slot.rmdir()
            link_slot = gate.gate_lock(None, 14)
            link_slot.symlink_to(runs / "missing-target")
            self.assertEqual(gate._heavy_max_existing(), 14)
            link_slot.unlink()

            closed, real_scandir = [], os.scandir

            class FailingScan:
                def __enter__(self):
                    return self

                def __iter__(self):
                    raise OSError(errno.EIO, "scan failed")

                def __exit__(self, *exc):
                    closed.append(True)

            def failing_scandir(path):
                return FailingScan() if os.fspath(path) == str(runs) else real_scandir(path)

            with patch.object(os, "scandir", failing_scandir):
                self.assertEqual(gate._heavy_max_existing(), -1)
                for call, empty in (
                        (gate._landing_waiters, []),
                        (behind.lines, set()),
                        (lambda: watch.gates_health([]),
                         "admission never held · suite turns never held · memory never held"),
                        (lambda: list(stuck.stalls(now)), [])):
                    if sys.version_info < (3, 12):
                        with self.assertRaises(OSError) as raised:
                            call()
                        self.assertEqual(raised.exception.errno, errno.EIO)
                    else:
                        self.assertEqual(call(), empty)
            self.assertEqual(len(closed), 5)

        self.assertEqual(gate._landing_waiters(), [])
        self.assertNotIn("suite turns holding now", watch.gates_health([]))
        for path in behind_files:
            path.unlink()
        self.assertEqual(behind.lines(), set())

        other = self.root / "other-runs"
        with patch.object(config, "RUNS", other):
            self.assertEqual((gate._heavy_max_existing(), gate._landing_waiters(), behind.lines()),
                             (-1, [], set()))
            other.mkdir()
            gate.gate_lock(None, 4).touch()
            self.assertEqual(gate._heavy_max_existing(), 4)

    def test_runs_entries_matches_literal_prefix_and_suffix(self):
        runs = gate.config.RUNS
        runs.mkdir(parents=True, exist_ok=True)
        for name in (".a.b", ".a..b", ".a.x.b", ".a.b.extra"):
            (runs / name).touch()
        self.assertEqual(sorted(record.runs_entries(".a.", ".b")),
                         [runs / ".a..b", runs / ".a.x.b"])
        unreadable = self.root / "unreadable"
        unreadable.mkdir()
        os.chmod(unreadable, 0)
        self.addCleanup(os.chmod, unreadable, 0o700)
        with patch.object(config, "RUNS", unreadable):
            self.assertEqual(record.runs_entries(".a.", ".b"), [])
        plain = self.root / "not-a-dir"
        plain.touch()
        with patch.object(config, "RUNS", plain):
            self.assertEqual(record.runs_entries(".a.", ".b"), [])


if __name__ == "__main__":
    unittest.main()
