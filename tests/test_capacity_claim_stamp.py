"""A returned heavy-suite turn stamps its slot file on re-claim under `.heavy-costs` alone."""

from contextlib import contextmanager, nullcontext, suppress
import errno
import fcntl
from itertools import product
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_capacity_shared_reserve as fixture
from test_capacity_reserve_before_slots import descriptors
from agentkit import config, gate, host, idle_cpu, record


class ClaimStamp(unittest.TestCase):
    sample, request = fixture.SharedReserve.sample, fixture.SharedReserve.request

    def setUp(self):
        fixture.SharedReserve.setUp(self)
        self.enterContext(patch.object(host, "cpu_room", return_value=8))
        self.sample(free=2050)

    def stamp(self, slots):    # an hour old, so no host is too slow to tell a fresh stamp
        for slot in getattr(slots, "slots", slots):
            os.utime(slot.fileno(), (gate.time.time() - 3600,) * 2)

    def starting(self, *slots):    # a shed turn is closed: its file says when it last started
        return [(os.stat(slot.name) if slot.closed else os.fstat(slot.fileno())).st_mtime
                > gate.time.time() - 1800 for slot in slots]

    def free(self):    # the costs lock, asked on a descriptor of its own
        with open(config.RUNS / ".heavy-costs", "a") as fh, suppress(BlockingIOError):
            return fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB) is None
        return False

    @contextmanager
    def stamps(self):    # each slot stamped now, and whether the costs lock was held as it landed
        real, held = os.utime, []
        def utime(fd, *times, **kw):
            if not times and not kw:
                held.append(not self.free())
            return real(fd, *times, **kw)
        with patch.object(os, "utime", utime):
            yield held

    @contextmanager
    def retrying(self, hold, target, *, lock=False, fds=None, wrap=None):
        real, entered, go = gate.time.sleep, threading.Event(), threading.Event()
        def sleep(seconds):
            if threading.current_thread() is not threading.main_thread():
                entered.set()
                go.wait(5)
            return real(seconds)
        with (config.RUNS / ".heavy-costs").open("a") as peer, patch.object(gate.time, "sleep", sleep), \
                (wrap(peer) if wrap else nullcontext()), (descriptors(fds) if fds else nullcontext()):
            if lock:
                fcntl.flock(peer, fcntl.LOCK_EX)
            taker = threading.Thread(target=target)
            taker.start()
            try:
                self.assertTrue(entered.wait(5) and hold.lock.acquire(blocking=False) and not hold.lock.release())
                yield
            finally:
                go.set()
                taker.join(5)

    def test_a_turn_taken_again_starts_under_the_costs_lock_alone(self):
        seen = []
        with self.request() as hold, self.stamps() as stamps, \
                patch.object(host, "cpu_room", side_effect=lambda: seen.append(self.free()) or 8):
            first, second = hold.slots
            self.stamp(hold)
            stop = lambda: seen.append(self.free())
            claim = lambda: seen.append(not self.free()) or self.stamp(hold) or 1
            for slot, want in ((second, [False, True]), (first, [True, False])):    # alone, then beside one
                self.assertIs(hold.take(stop, claim=claim), slot)
                self.assertEqual(self.starting(first, second), want)
            self.assertEqual((stamps, set(seen)), ([True, True], {True}))
            [hold.give(turn) for turn in (first, second)]
            self.stamp(hold)
            self.assertIsNone(hold.take(lambda: False, claim=lambda: False))
            self.assertEqual((hold.slots, self.starting(first, second)), ([first], [False, False]))
            stopping, out, lined, more = threading.Event(), [], [], hold.more
            def ending(busy, *args):    # none frees for the piece in line, then first's ends as costs are held
                lined.append(hold.shown)
                freed = more(*args)
                hold.give(first)
                fcntl.flock(busy, fcntl.LOCK_EX)
                return freed
            self.assertIs(hold.take(lambda: False), first)
            self.stamp([first])
            self.sample(free=1060)
            with self.retrying(hold, lambda: out.append(hold.take(stopping.is_set)),
                               wrap=lambda busy: patch.object(hold, "more", lambda *a: ending(busy, *a))):
                self.assertEqual((lined, hold.shown, hold.idle), ([True], False, [first]))
                stopping.set()
            self.assertEqual((out, self.starting(first)), ([None], [False]))
            for code in (errno.EMFILE, errno.ENFILE):
                self.stamp([first])
                with patch.object(Path, "open", side_effect=OSError(code, "no files")):
                    self.assertIs(hold.take(lambda: False), first)    # granted turn still stamps
                self.assertEqual(self.starting(first), [True])
                hold.give(first)
            self.assertEqual(stamps, [True, True, True, False, False])    # no descriptor: its fd, unlocked

    def test_a_claim_waits_for_no_stop_check_under_the_queue_s_lock(self):
        checking, done, waiting, out = threading.Event(), threading.Event(), threading.Event(), []
        stopping = lambda: checking.set() or not done.wait(5)    # as one behind a stop's lock
        with self.request() as hold:
            self.stamp(hold)
            (pieces := gate._Pieces(range(2))).hold, take, turn = hold, hold.take, hold.idle[-1]
            helper = threading.Thread(target=pieces.next, args=(stopping, "helper"))
            def taking(*args, **kwargs):    # meanwhile another place checks stop under its lock
                helper.start()
                self.assertTrue(checking.wait(5))
                return take(*args, **kwargs)
            pieces.cond.acquire = lambda blocking=True, acquire=pieces.cond.acquire: (
                blocking and waiting.set(), acquire(blocking))[1]
            local = threading.Thread(target=lambda: out.append(pieces.next(done.is_set, None)))
            with patch.object(hold, "take", taking):
                local.start()
                self.assertTrue(waiting.wait(5) and self.free()
                                and hold.lock.acquire(blocking=False) and not hold.lock.release())
                done.set()    # the check ends as this place stops: it claims and starts nothing
                [thread.join(5) for thread in (local, helper)]
            self.assertEqual((out, self.starting(turn)), ([None], [False]))

    def test_growth_beside_a_returned_turn_starts_the_claimed_one_alone(self):
        with self.request() as hold:
            settled, _ = hold.take(lambda: False), hold.take(lambda: False)
            self.stamp([settled])
            sampled = gate._room_readings    # the settled piece ends while the next asks for more
            with patch.object(gate, "_room_readings", lambda owned: hold.give(settled) or sampled(owned)), \
                    self.stamps() as stamps:
                grown = hold.take(lambda: False, wanted=lambda: 2)
            self.assertEqual((hold.idle, self.starting(grown, settled), stamps), ([settled], [True, False], [True]))

    def test_looking_for_more_keeps_each_price_vouched_for(self):
        read = host.host_readings

        def sample(**modes):
            modes["cpu_peers"]()    # a check sharing its caller's CPU limits
            return read(**modes)

        def check(expected):    # closing a probe here would drop our own record lock
            child = os.fork()
            if not child:
                try:
                    with gate._place_costs():
                        prices = gate._held_prices(2, vouched=True)
                    os._exit(int(prices != expected))
                finally:
                    os._exit(1)
            self.assertEqual(os.waitpid(child, 0), (child, 0))

        price = (*fixture.COST, None, 0)
        with self.request() as hold:
            with patch.object(host, "host_readings", sample):
                self.assertEqual(hold.more(hold.slots, len(hold.idle), hold.cost)[0], [])
            check({0: price, 1: price})
            with patch.object(os, "ftruncate", side_effect=OSError(errno.ENOSPC, "full")):
                hold.suite((1, 600))
            check({0: None, 1: None})
            hold.suite(fixture.COST)
            check({0: price, 1: price})
        check({})

    def test_an_idle_group_passes_only_settled_turns_it_can_price(self):
        group = self.root / "chosen"
        group.mkdir()
        plenty = {"cpus": 4, "procs_running": 2, "free": 4000}

        def fits(want, spare=(2, 1), starting=0, cost=fixture.COST, where=group, sampled=True, broken=None, **host_has):
            self.sample(**{**plenty, **host_has})
            child = os.fork()    # closing a probe here would drop our own record lock
            if not child:
                try:
                    with patch.object(idle_cpu, "measure", return_value=spare) as measure, broken or nullcontext():
                        got = gate.idle_piece_fits(*cost, starting, where)
                    os._exit(int((got, measure.called) != (want, sampled)))
                finally:
                    os._exit(2)
            self.assertEqual(os.waitpid(child, 0), (child, 0))

        fits(False)    # no turn is held, so none is what refused
        self.sample(free=2050)    # two turns
        with self.request() as hold:
            first, second = hold.slots
            fits(False)    # just granted
            self.stamp(hold)
            fits(True)
            fits(True, starting=1)
            fits(False, starting=2, sampled=False)
            fits(False, procs_running=4, sampled=False)
            fits(False, procs_running=None, sampled=False)
            fits(False, where=None, sampled=False)
            fits(False, spare=None)
            fits(False, spare=(0.5, 3))
            fits(False, free=400)
            fits(False, free=None)
            fits(False, total=None)
            fits(False, total=1400)    # both turns' memory counts at rest
            fits(False, slice_memory_high_mb=4000)    # its use unread
            fits(False, slice_memory_high_mb=1400, slice_memory_used_mb=0)
            (group / "memory.max").write_text(str(1000 << 20))
            fits(False)
            (group / "memory.max").unlink()
            fits(False, broken=patch.object(gate, "_stamp", return_value=None))
            fits(False, broken=patch.object(gate.json, "load", side_effect=OSError(errno.EIO, "read")))
            opened = Path.open
            def unread(path, *args, **kw):
                if path.name == Path(second.name).name:
                    raise OSError(errno.EIO, "open")
                return opened(path, *args, **kw)
            fits(False, broken=patch.object(Path, "open", unread))
            fits(False, broken=patch.object(gate, "_place_costs", side_effect=OSError(errno.EMFILE, "full")))
            (file := Path(first.name)).rename(aside := self.root / "aside")
            fits(False)    # its holder runs on, its file gone
            aside.rename(file)
            fits(True)
            for ahead in (0, 3600):    # a stamp from a clock since set back says nothing either
                os.utime(second.fileno(), (gate.time.time() + ahead,) * 2)
                fits(False)
            with gate._place_costs():
                gate._say_cost(second, (1, gate._Estimate(500)), start=True)
            fits(False)    # new, though nobody measured its memory
            self.stamp(hold)
            fits(True)
            with patch.object(os, "ftruncate", side_effect=OSError(errno.ENOSPC, "full")):
                hold.suite((1, 600))
            fits(False)    # the older price stands under its old stamp
            hold.suite(fixture.COST)
            self.stamp(hold)
            fits(True)
            with patch.object(os, "utime", side_effect=OSError(errno.EIO, "stamp")):
                self.assertTrue(hold.take(lambda: False))
            fits(False)    # a piece just started, under an old stamp

    def test_a_price_said_starts_no_piece(self):
        self.sample(free=1550)
        with self.request() as hold:
            active = hold.take(lambda: False)
            (grown := gate.gate_lock(None, 1)).touch()
            os.utime(grown, (1, 1))
            self.sample(free=2050)    # a turn joins for a piece that claims none
            self.assertIsNone(hold.take(lambda: False, claim=lambda: False))
            hold.give(active)
            self.stamp([active])
            for cost, effect, calls in (
                    ((1, 600), OSError(errno.EFBIG, "too large"), 1),
                    ((1, 750), lambda fd, said, w=os.write: w(fd, said[:8]), None),
                    ((1, 650), [0], 1),
                    ((1, 700), lambda fd, said, s=iter((8, 0)), w=os.write: (n := next(s)) and w(fd, said[:n]), 2)):
                with self.subTest(cost=cost), patch.object(gate.os, "write", side_effect=effect) as write:
                    hold.suite(cost)    # repriced while idle: errors, short writes and zero writes
                got = gate._heavy_held()[0]
                self.assertEqual((self.free(), got and got[:2], self.starting(active),
                                  write.call_count == calls if calls else write.call_count > 1),
                                 (True, (1, 750) if calls is None else None, [False], True))
            self.assertEqual((grown.stat().st_mtime, bool(grown.read_text())), (1, True))

    def test_a_turn_shed_during_more_counts_at_its_rival_s_cost(self):
        cap = {"slice_memory_used_mb": 0, "slice_memory_high_mb": 2000}
        self.sample(free=2050, **cap)
        with self.request() as hold:
            (pieces := gate._Pieces(range(3))).hold, pieces.there = hold, 1
            first, _ = (pieces.next(lambda: False, None) for _ in range(2))
            read, waits = gate._room_readings, []
            def alongside_sample(owned):
                with patch.object(gate, "_room_readings", read), \
                        patch.object(gate, "suite_cost", return_value=(None, 1, 1500)):
                    remote = pieces.next(lambda: False, "helper")
                    pieces.done(first[0], False, first[1], None)    # sheds first while none waits
                    self.sample(free=5000, **cap)
                    rival = self.enterContext(self.request())
                    self.assertEqual([s.name for s in rival.slots], [first[1].name])
                    pieces.done(remote[0], gate.helper.FULL, remote[1], "helper")
                    return read(owned)
            with patch.object(gate, "_room_readings", alongside_sample), patch.object(hold.lock, "wait", waits.append):
                self.assertIsNone(pieces.next(lambda: bool(waits), None))
            self.assertEqual(sorted(cost[1] for cost in gate._heavy_held()), [500, 1500])

    def test_a_busy_retry_hold_stamps_reclaimed_turns_before_unlock(self):
        (log := self.root / "check.log").touch()
        with patch.object(gate, "_home_tests", return_value=True), patch.object(gate.time, "sleep"), \
                gate.gate_turn(None, log, None, fixture.SUITE, self.root, context={"repo": str(self.root)}):
            for command in (None, "true"):    # back from busy, it queues for one turn as a check run whole
                self.stamp(gate._GATE_HELD.hold)
                gate.busy_turn(None, log, None, command, self.root)
                (pieces := gate._Pieces(range(2))).hold = gate._GATE_HELD.hold
                self.assertEqual(self.starting(*pieces.hold.slots), [True])    # which starts as granted
                pieces.done((first := pieces.next(lambda: False, None))[0], False, slot := first[1], None)
                self.stamp([slot])
                with self.stamps() as stamps:
                    self.assertEqual(pieces.next(lambda: False, None), (1, slot, False))
                self.assertEqual((stamps, self.starting(slot)), ([True], [True]))

    def test_returned_turns_leave_room_for_the_stop_check(self):
        (run := self.root / "acme").mkdir()
        (run / "run.json").write_text('{"state":"stopped"}')
        fds, read = lambda: len(os.listdir("/proc/self/fd")), gate._room_readings
        self.enterContext(patch.object(host, "cpu_room", return_value=32))
        self.enterContext(patch.dict(os.environ, {"AK_MIN_FREE_MB": "1000"}))
        for kept, grown in product((1, 2, 7), (1, 2, 3, 10)):
            self.sample(total=20000, free=1050 + 500 * kept)
            with self.subTest(kept=kept, grown=grown), self.request() as hold:
                active = [hold.take(lambda: False) for _ in range(kept)]
                self.sample(total=20000, free=1050 + 500 * grown)
                opened = fds()
                # one piece ends while the next grows the hold, then takes the turn it gave back
                with patch.object(gate, "_room_readings", lambda owned: hold.give(active[0]) or read(owned)):
                    self.assertIs(hold.take(lambda: False), active[0])
                self.assertEqual((set(hold.slots), hold.idle), (set(active), []))
                with descriptors(opened + 2 - fds()):    # a stop check's two above the turns kept
                    self.assertRaises(record.StopRequested, record.stop_check, run)

    def test_low_descriptors_preserve_stop_check_and_admission(self):
        for name, command, slots, env in (
                ("ordinary", "true", 1, {}), ("sharded", fixture.SUITE, 2, {"AK_MIN_FREE_MB": "1000"})):
            (run := (runs := self.root / f"runs-{name}") / "acme").mkdir(parents=True)
            (run / "run.json").write_text('{"state":"stopped"}')
            reads = []
            def watch_read(path, *a, read_regular=record._read_regular, **kw):
                if Path(path) == run / "run.json":
                    reads.append(str(run) in getattr(record._RECOVERY_HELD, "paths", ()))
                return read_regular(path, *a, **kw)
            with self.subTest(name), patch.object(config, "RUNS", runs), patch.dict(os.environ, env), \
                    patch.object(record, "_read_regular", watch_read), descriptors(slots + 2), self.request(command) as hold:
                self.assertEqual(len(hold.slots), slots)
                (pieces := gate._Pieces(range(2))).hold, calls = hold, iter((False,))
                self.assertRaises(record.StopRequested, pieces.next, lambda: record.stop_check(run), None)
                self.assertRaises(record.StopRequested, hold.take, lambda: next(calls, None) is None and record.stop_check(run))
                self.assertEqual((pieces.waiting, hold.idle, len(hold.slots), reads), ([0, 1], hold.slots, 1, [True, True]))
        # Contended .heavy-costs is waited for on no descriptor: a stop commits and is read.
        (run := (runs := self.root / "runs-contended") / "acme").mkdir(parents=True)
        (run / "run.json").write_text('{"state":"running"}')
        (stopped := run / "stopped").write_text('{"state":"stopped"}')
        with patch.object(config, "RUNS", runs), self.request() as hold:
            (pieces := gate._Pieces(range(4))).hold, pieces.there = hold, 1
            check, out = lambda: record.stop_check(run), []
            self.assertEqual(pieces.next(check, None)[0], 0)
            self.stamp([slot := hold.idle[0]])
            with self.retrying(hold, lambda: out.append(self.assertRaises(record.StopRequested, pieces.next, check, None)),
                               lock=True, fds=2):    # a stop check's two, as the waiter holds none
                self.assertEqual((hold.idle, self.starting(slot)), ([slot], [False]))
                with record.recovery_lock(run):
                    os.replace(stopped, run / "run.json")
                self.assertRaises(record.StopRequested, pieces.next, check, "helper")    # under queue's lock
            self.assertEqual((out, self.starting(slot)), ([None], [False]))    # None: its stop raised
        config.RUNS.mkdir(parents=True, exist_ok=True)
        [(config.RUNS / f".heavy-{i}.lock").touch() for i in range(16)]
        with descriptors(17):
            with patch.object(config, "max_gates", return_value=1), self.request("true") as hold:
                hold.give(slot := hold.take(lambda: False))
                self.assertEqual((len(hold.slots), hold.take(lambda: False)), (1, slot))
            with patch.dict(os.environ, {"AK_MIN_FREE_MB": "1000"}), self.request() as hold:
                (self.root / "check.log").write_text("")    # unchosen probes closed; log opens
                self.assertEqual(len(hold.slots), 2)
                [fcntl.flock(fh, fcntl.LOCK_UN) for fh in hold.more(hold.slots, len(hold.idle), fixture.COST)[0]]


if __name__ == "__main__":
    unittest.main()
