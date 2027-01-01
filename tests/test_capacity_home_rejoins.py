"""A suite started on a helper, or long and started on a busy home, has pieces for the places home
has at rest. Each home piece still needs a turn."""

from contextlib import ExitStack, contextmanager
import fcntl
from functools import cache
import io
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_suite_helper as fixture
from agentkit import config, gate, gitcall, helper, worker

ACQUIRE = gate._acquire_gate_turn    # the gate itself, which the fixture fakes
ROOM = helper.room
VMS, MEM = 2, 500
SUITE, RIVAL, NEXT = (f"{fixture.SUITE} # {name}" for name in ("acme", "rival", "next"))
ROOMY = {"mem_total_mb": 64000, "free_mb": 64000}


class HelperCheckout(unittest.TestCase):
    setUp = fixture.SuiteHelper.setUp
    turn = fixture.SuiteHelper.turn

    def test_each_request_reads_the_checkout_environment_once(self):
        read = gitcall.base_env
        prepared = []

        def remember(repo):
            env = read(repo)
            prepared.append((env, env.copy()))
            return env

        cfg = config.HOME / config.CONFIG_NAME
        cfg.write_text('[machines.acme-turn]\nwork = ["turns"]\n')
        with patch.object(gitcall, "base_env", remember):
            with patch.object(gitcall, "tool_run", wraps=gitcall.tool_run) as git:
                self.assertEqual(helper.places(1, MEM, self.repo), 0)
                git.assert_not_called()
            cfg.write_text('[machines.acme-mac]\n[machines.acme-box]\n')
            self.assertEqual(helper.places(1, MEM, self.repo), 6)
            self.assertEqual(len(prepared), 1)
            # Neither six-CPU helper can take the suite past the probes.
            self.assertIsNone(helper.start(7, MEM, self.repo, self.fail, SUITE)[0])
            self.assertEqual((self.fake / "calls").read_text().split(), ["probe"] * 4)
            self.assertEqual(len(prepared), 2)
            for env, original in prepared:
                self.assertEqual(env, original)

    def test_preparing_or_keeping_a_tree_reads_the_checkout_controls_once(self):
        def start(**options):
            with patch.object(gitcall, "tool_run", wraps=gitcall.tool_run) as git:
                away, why = helper.start(1, MEM, self.repo, lambda _: None, SUITE, **options)
            self.assertIsNotNone(away, why)
            self.assertEqual(sum("--local-env-vars" in call.args[0] for call in git.call_args_list), 1)
            return away

        trees = {}
        first = start(trees=trees)
        self.assertEqual(start(trees=trees).key, first.key)
        start(one=True, warm=True, commit=gitcall.git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual((self.fake / "calls").read_text().split(),
                         ["probe", "known", "prepare", "probe", "keep", "probe", "prepare"])


class HomeRejoins(unittest.TestCase):
    def setUp(self):
        fixture.SuiteHelper.setUp(self)
        # The checkout never changes and the fake workers never unpack its bundle.
        self.stack.enter_context(patch.object(gitcall, "repository_ids",
                                              return_value=gitcall.repository_ids(self.repo)))
        recipe = helper._recipe(self.repo, gitcall.repository_id(self.repo))
        self.stack.enter_context(patch.object(helper, "_recipe", return_value=recipe))
        revision, why = helper._revision(self.repo, None, gitcall.base_env(self.repo))
        self.assertIsNotNone(revision, why)
        head = revision[0]
        self.stack.enter_context(patch.object(helper, "_revision", return_value=(revision, why)))
        self.stack.enter_context(patch.object(gitcall, "main_checkout", cache(gitcall.main_checkout)))
        self.stack.enter_context(patch.object(helper, "_parcel", return_value=[head, head]))
        os.environ["AK_MAX_RUNS"] = ""
        os.environ.pop("AK_MIN_FREE_MB", None)
        self.stack.enter_context(patch.object(gate, "_acquire_gate_turn", ACQUIRE))
        self.stack.enter_context(patch.object(gate, "GATE_POLL", 0.01))
        for method, place in (("limited", "there"), ("boxed", "here")):
            self.stack.enter_context(patch.object(worker, method, lambda *_a, env, place=place, **_kw:
                                                  self.go(place, env)))
        self.room = self.stack.enter_context(patch.object(helper, "room", side_effect=self.fits))
        self.ran, self.lock, self.piece = [], threading.Lock(), lambda place, shard: 0

    def fits(self, *_args, **_kw):
        if threading.current_thread().name == gate.ASKING:
            return None, "has no room"
        return (VMS, 2, 2 * MEM, VMS), ""

    def go(self, place, env):
        with self.lock:
            self.ran.append((place, env["AK_SHARD"], env.get("AK_HEAVY_TURN")))
        return self.piece(place, env["AK_SHARD"]), "", False

    def cost(self, command, cpus, mem=MEM, **green):
        gate.suite_cost(command, self.repo, None)[0].write_text(
            json.dumps({"cpus": cpus, "mem_mb": mem, **green}))

    @contextmanager
    def host(self, readings, rival=None, cpus=1):
        self.cost(SUITE, cpus)
        with patch.dict(os.environ, AK_HOST_READINGS=json.dumps(readings)), ExitStack() as stack:
            held = None
            if rival:
                self.cost(RIVAL, rival)
                held = ACQUIRE(None, None, None, RIVAL, self.repo,
                               context={"repo": str(self.repo)}, wait=False)
                stack.callback(held.release)
            yield held

    def turn(self, command=SUITE, **context):
        for thread in threading.enumerate():    # a question the last suite left unanswered
            if thread.name == gate.ASKING:
                thread.join()
        self.room.reset_mock()
        return gate.gate_turn(None, self.root / "live.log", None, command, self.repo,
                              context={"repo": str(self.repo), **context})

    def split(self, command=SUITE):
        self.ran.clear()
        code, text, killed = gate.run_suite(command, 30, cwd=self.repo, output=io.BytesIO(),
                                            activity=self.root / "live.log")
        self.assertEqual((code, killed), (0, False), text)
        shards = {shard for _, shard, _ in self.ran}
        count = len(shards)
        self.assertEqual(shards, {f"{k}/{count}" for k in range(1, count + 1)})
        return count

    def here(self):
        return [heavy for place, _, heavy in self.ran if place == "here"]

    @patch.dict(os.environ, AK_MIN_FREE_MB="0")
    def test_a_home_whose_rival_ends_keeps_both_busy_each_piece_on_a_turn(self):
        # Each VM holds its piece until home fills. A later command needs larger grants.
        room = {"cpus": 7, "free_mb": 6000, "mem_total_mb": 6000}
        self.cost(NEXT, 1, 3000)
        for command, returned, places in ((SUITE, 0, 7), (SUITE, helper.LOST, 7),
                                          (SUITE, helper.FULL, 7), (SUITE, helper.BROKEN, 7),
                                          (NEXT, 0, 2)):
            joined = threading.Event()
            full = threading.Barrier(places, action=joined.set, timeout=10)
            at_once, most, back = 0, 0, [returned] * bool(returned)
            prices = set()
            with self.subTest(command, returned=returned), self.host(room, rival=1) as rival:
                def piece(place, shard):
                    nonlocal at_once, most
                    self.assertEqual(int(shard.split("/")[1]), 2 * (places + VMS))
                    if place == "there":
                        with self.lock:
                            rival.release()
                            if back:
                                return back.pop()
                        joined.wait(10)
                        return 0
                    with self.lock:
                        at_once += 1
                        most = max(most, at_once)
                        prices.update(cost[1] for cost in gate._heavy_held())
                    if not joined.is_set():
                        full.wait()
                    with self.lock:
                        at_once -= 1
                    return 0

                self.assertEqual(len(rival.slots), 7)
                self.piece = piece
                held = []
                def finish(tree, **_kw):
                    held.append(gate._heavy_held())
                with patch.object(helper, "finish", finish), self.turn(command):
                    self.split(command)
                self.assertEqual(held, [[]])
                self.assertEqual(prices, {3000 if command == NEXT else MEM})
                self.assertEqual((set(self.here()), most), ({"1"}, places))
                self.assertEqual(len(self.ran), 2 * (places + VMS) + bool(returned))
                self.assertEqual(gate._heavy_held(), [])

    def test_places_count_at_this_suite_s_cost_and_only_where_read(self):
        eight = {"cpus": 8, **ROOMY}
        for name, readings, places in (
                ("cheaper rival", eight, 4),
                ("slice quota", {**eight, "slice_cpu_quota": 4}, 2),
                ("check's quota", {**eight, "check_cpu_limit": 4}, 2),
                ("slice memory", {**eight, "slice_memory_used_mb": 0,
                                  "slice_memory_high_mb": 3 * MEM}, 3),
                ("quota below a piece", {**eight, "slice_cpu_quota": 1}, 0),
                ("memory below its reserve", {**eight, "mem_total_mb": 1000, "free_mb": 1000}, 0),
                ("free memory alone", {"cpus": 8, "free_mb": 3 * MEM}, 3),
                ("total memory alone", {"mem_total_mb": 16000}, 0),
                ("nothing read", {}, 0)):
            reserve = {"AK_MIN_FREE_MB": "3000"} if "reserve" in name else {}
            with self.subTest(name), patch.object(gate, "HEAVY_CPUS", 0.5), \
                    self.host(eight, rival=0.5, cpus=2) as rival, \
                    patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(readings), **reserve}):
                self.assertEqual(len(rival.slots), 16)
                with self.turn():
                    self.assertEqual(self.split(), 2 * (places + VMS))
                # The rival ran on: no piece ran here, and nothing beside its turns was held.
                self.assertEqual((self.here(), len(gate._heavy_held())), ([], 16))
        # Two places seen beside a dearer rival, four at rest. Two pairs already count on the helper.
        with self.host(eight, rival=4, cpus=2) as rival:
            self.assertEqual(len(rival.slots), 2)
            for seconds, places in ((None, 2), (60, 2), (5999.9, 2), (6000, 3), (9000, 4)):
                self.cost(SUITE, 2, green_seconds=seconds, green_cpus=1)
                with self.subTest(seconds=seconds), self.turn():
                    self.assertEqual((self.split(), self.here()), (2 * (places + VMS), []))

    def test_a_home_free_at_once_or_taking_no_tests_counts_as_before(self):
        with self.host({"cpus": 7, **ROOMY}), self.turn(), \
                patch.object(gate, "GATE_POLL", 60):    # no piece waits a poll for its turn
            self.assertEqual((self.split(), self.here()), (14, ["1"] * 14))
            self.room.assert_not_called()
        executor = gate.ThreadPoolExecutor

        def role_goes(**kw):    # the last thing set up before the pieces are dealt out
            (config.HOME / config.CONFIG_NAME).write_text('suite_helper = "acme-mac"\n'
                                                          'work = ["turns"]\n')
            return executor(**kw)

        with self.host({"cpus": 7, **ROOMY}, rival=7), \
                patch.object(gate, "ThreadPoolExecutor", side_effect=role_goes), \
                patch.object(gate, "_Pieces", wraps=gate._Pieces) as dealt:
            self.cost(SUITE, 1, green_seconds=7200, green_cpus=1)
            for looked in (True, False):    # the role goes after a first look here, then before it
                with self.subTest(looked=looked), self.turn():
                    self.assertEqual(bool(gate._GATE_HELD.seen), looked)
                    self.assertEqual((self.split(), self.here()), (2 * VMS, []))
                    dealt.assert_called_with(range(2 * VMS), defer=True)

    @patch.object(gate, "GATE_POLL", 60)
    def test_a_later_command_uses_the_home_if_it_fits_now(self):
        def placement(command=SUITE):
            return self.split(command), [place for place, _, _ in self.ran]

        with self.subTest("room freed"), self.host({"cpus": 1, **ROOMY}, rival=1) as rival:
            with self.turn():
                self.assertEqual(placement(), (6, ["there"] * 6))
                rival.release()
                later = placement()
            with self.turn():
                alone = placement()
            self.assertEqual(alone, (2, ["here"] * 2))
            self.assertEqual(later, alone)

        with self.subTest("room taken"), self.host({"cpus": 2, **ROOMY}), ExitStack() as cleanup:
            self.cost(RIVAL, 1)
            self.cost(NEXT, 2)
            with self.turn():
                self.assertEqual(placement(), (4, ["here"] * 4))
                rival = ACQUIRE(None, None, None, RIVAL, self.repo,
                                context={"repo": str(self.repo)}, wait=False)
                cleanup.callback(rival.release)
                later = placement(NEXT)
            with self.turn(NEXT):
                alone = placement(NEXT)
            self.assertEqual(alone, (6, ["there"] * 6))
            self.assertEqual(later, alone)

    def test_each_command_counts_at_its_own_cost_and_only_in_the_turn_that_looked(self):
        with self.host({"cpus": 7, **ROOMY}, rival=1):
            self.cost(NEXT, 2)
            with patch.object(gate, "GATE_POLL", 60), \
                    patch.object(gate, "_run_readings", wraps=gate._run_readings) as readings, \
                    patch.object(config, "min_free_mb", wraps=config.min_free_mb) as reserve, \
                    self.turn():
                for n, (command, places) in enumerate(((SUITE, 7), (NEXT, 3), (SUITE, 7)), 1):
                    self.assertEqual(self.split(command), 2 * (places + VMS))
                    self.assertEqual((readings.call_count, reserve.call_count,
                                      self.room.call_count), (n, n, n))
            self.assertIsNone(gate._GATE_HELD.seen)
            with self.assertRaises(KeyError), self.turn():
                self.assertEqual(self.split(), 2 * (7 + VMS))
                raise KeyError
            self.assertIsNone(gate._GATE_HELD.seen)

    def test_a_command_the_helper_cannot_take_gets_its_own_turn_and_split(self):
        cfg = config.HOME / config.CONFIG_NAME
        cfg.write_text('work = ["turns"]\nsuite_helper = "acme-mac"\n')
        self.room.side_effect = ROOM
        (self.fake / "ssh").write_text(fixture.FAKE_SSH.replace("524288", "3000"))
        self.cost(NEXT, 1, 1600)
        with self.host({"cpus": 1}), patch.object(gate, "GATE_POLL", 60):
            with self.turn(NEXT):
                for _ in range(2):
                    self.assertEqual((self.split(NEXT), self.here()), (2, ["1", "1"]))
                    self.assertEqual(gate._heavy_held(), [])
                    self.assertEqual((self.split(), self.here()), (6, []))
            with self.turn():
                cfg.write_text('work = ["turns"]\n[machines.acme-mac]\nwork = ["turns"]\n')
                self.assertEqual((self.split(), self.here()), (2, ["1", "1"]))
                self.assertEqual(self.room.call_count, 1)
                self.assertEqual((self.fake / "calls").read_text().split().count("finish"), 2)

    def test_a_later_probe_spends_the_remaining_list_limit(self):
        for miss in (0, 1):    # immediate slow probe, then slow poll during fallback wait
            def slow(*_args, **_kw):
                if miss and self.room.call_count == 2:
                    return None, "has no room"
                if self.room.call_count > 1:
                    self.waited += 30
                return self.fits()

            self.ran.clear()
            self.room.side_effect = slow
            with self.host({"cpus": 1}, rival=1), patch.object(gate, "GATE_POLL", 60), \
                    patch.object(gate.time, "sleep", lambda _: None), self.turn():
                ok, text = gate.run_done_when([SUITE, NEXT], self.repo, self.root / "live.log",
                                              set(), limit=20)
            self.assertFalse(ok, text)
            self.assertEqual(len(self.ran), 2 * (1 + VMS))

    def test_waiting_for_a_fallback_turn_keeps_the_log_offsets_for_timings(self):
        def piece(*_args, output, env, **_kw):
            if "AK_SHARD" not in env:
                self.assertEqual((env.get("AK_HEAVY_TURN"), len(gate._heavy_held())), ("1", 1))
            elif not env.get("AK_HEAVY_TURN"):
                output.write(b"output from the first check\n" * 25)
            elif env["AK_SHARD"] == "1/2":
                output.write(b"PASS  test_new.py (120.0s)\n")
            return 0, "", False

        def wait(seconds):
            self.waited += seconds
            rival.release()

        for first in (SUITE, "make whole"):
            timings, excluded = {}, []
            with self.host({"cpus": 1}, rival=1) as rival, patch.object(gate, "GATE_POLL", 60), \
                    patch.object(worker, "limited", piece), patch.object(worker, "boxed", piece), \
                    patch.object(gate.time, "sleep", wait), self.turn():
                self.room.side_effect = lambda *_args, **_kw: (None, "has no room")
                ok, text = gate.run_done_when([first, SUITE, "make whole"], self.repo,
                                              self.root / "live.log", set(), limit=20,
                                              timings=timings, heavy=True, excluded=excluded)
            self.assertTrue(ok, text)
            self.assertGreaterEqual(sum(excluded), 60)
            self.assertEqual(timings[SUITE], ({"test_new.py": 120.0}, 2))
            self.room.side_effect = self.fits

    @patch.dict(os.environ, AK_MIN_FREE_MB="0")
    def test_later_commands_reprice_the_room_beside_one_rival(self):
        for room, rival, first, second, places in (
                ({"cpus": 8, "load": 5}, 5, (6, MEM), (1, MEM), (1, 4)),
                ({"cpus": 16, "free_mb": 3000}, 9, (1, 4000), (1, MEM), (1, 7)),
                ({"cpus": 8, "load": 4}, 4.5, (1, MEM), (2, MEM), (4, 2))):
            with self.subTest(room), self.host({**ROOMY, "cpus": room["cpus"]}, rival), \
                    patch.dict(os.environ, AK_HOST_READINGS=json.dumps({**ROOMY, **room})):
                self.cost(SUITE, *first)
                self.cost(NEXT, *second)
                with gate.landing_wait(True, gate.time.time(), "acme", True, False), self.turn():
                    for command, n in zip((SUITE, NEXT), places):
                        self.assertEqual(self.split(command), 2 * (VMS + n))

    def test_a_long_suite_on_a_busy_home_has_pieces_for_its_places_at_rest(self):
        self.room.side_effect = lambda *_a, **_kw: (None, "has no room")
        long, busy = (7200, 1), {**ROOMY, "cpus": 6, "load": 5}
        for name, readings, cpus, green, pieces in (
                ("places at rest", busy, 1, long, 12),
                ("its own price", {**busy, "load": 4}, 2, long, 6),
                ("a check's quota", {**busy, "check_cpu_limit": 2}, 1, long, 4),
                ("slice memory", {**busy, "slice_memory_used_mb": 0,
                                  "slice_memory_high_mb": 3 * MEM}, 1, long, 6),
                ("five minutes a piece", busy, 1, (900, 2), 6),
                ("a floor met in decimals", busy, 1.05, (2700, 0.7), 6),
                ("just under a second pair", busy, 1, (1199.9999999, 1), 2),
                ("free at once and short", {**busy, "load": 0}, 1, (19, 1), 12),
                ("nothing read", {}, 1, long, 2),
                ("both negative", busy, 1, (-7200, -1), 2),
                ("past a float", busy, 1, (10**400, 1), 2),
                ("past a float together", busy, 1, (1e300, 1e300), 2),
                ("past a float at its price", busy, 0.7, (sys.float_info.max, 1), 2)):
            with self.subTest(name), self.host(readings, cpus=cpus):
                self.cost(SUITE, cpus, green_seconds=green[0], green_cpus=green[1])
                with self.turn():
                    self.assertEqual((self.split(), self.here()), (pieces, ["1"] * pieces))
        with self.host(busy), self.turn():    # each later command by its own work and price
            self.cost(SUITE, 1, green_seconds=7200, green_cpus=1)
            self.cost(NEXT, 1)
            self.cost(RIVAL, 3, green_seconds=7200, green_cpus=1)
            self.assertEqual([self.split(command) for command in (SUITE, NEXT, RIVAL, SUITE)],
                             [12, 2, 4, 12])

    def test_a_long_suite_s_pieces_run_only_on_turns_and_take_those_that_free(self):
        full, running, over = threading.Barrier(6, timeout=10), 0, []

        def piece(_place, _shard):
            nonlocal running
            with self.lock:
                running += 1
                over.append(running > len(gate._heavy_held()))
                first = len(over) == 1
            if first:    # the host frees once the suite is cut
                os.environ["AK_HOST_READINGS"] = json.dumps({**ROOMY, "cpus": 6, "load": 0})
            full.wait()    # passes only with six at once
            with self.lock:
                running -= 1
            return 0

        self.room.side_effect = lambda *_a, **_kw: (None, "has no room")
        self.piece = piece
        with self.host({**ROOMY, "cpus": 6, "load": 5}):
            self.cost(SUITE, 1, green_seconds=7200, green_cpus=1)
            with self.turn():
                self.assertEqual(len(gate._GATE_HELD.hold.slots), 1)
                self.assertEqual(self.split(), 12)
        self.assertEqual(over, [False] * 12)

    def test_a_long_queue_keeps_its_place_in_line_from_piece_to_piece(self):
        # On one turn, each piece but the last runs until the next one is seen waiting for it.
        full, red, taken = json.dumps({**ROOMY, "cpus": 3, "load": 3}), set(), []
        real = gate._GateHold.take

        def take(hold, stopped, wanted, claim, claims):
            # A claim finding its lock busy leaves the line: no other thread takes this one.
            turn = real(hold, stopped, wanted, claim, threading.RLock())
            if turn:
                taken.append((wanted() > 0, len(gate._landing_waiters())))
            return turn

        def piece(_place, shard):    # red on its first go, so the whole queue goes again too
            until = time.monotonic() + 10
            while taken[-1][0] and not gate._landing_waiters() and time.monotonic() < until:
                time.sleep(0.001)
            passes = shard in red
            red.add(shard)
            return int(not passes)

        self.room.side_effect = lambda *_a, **_kw: (None, "has no room")
        self.piece = piece
        with self.host({**ROOMY, "cpus": 3, "load": 2}), patch.object(gate, "GATE_POLL", 60), \
                patch.object(gate._GateHold, "take", take):
            self.cost(SUITE, 1, green_seconds=7200, green_cpus=1)
            with self.turn(landing=True, run_id="acme"), \
                    patch.dict(os.environ, AK_HOST_READINGS=full):
                self.assertEqual(self.split(), 6)
        # The first turn was free at once; the last piece leaves the line as it takes its own.
        self.assertEqual(taken, [(True, 0), *[(True, 1)] * 4, (False, 0)] * 2)

    def test_a_piece_given_back_finds_its_suite_in_line(self):
        full, there = json.dumps({**ROOMY, "cpus": 2, "load": 2}), object()
        for returned in (helper.FULL, helper.LOST):
            with self.subTest(returned), self.host({**ROOMY, "cpus": 2, "load": 1}), \
                    patch.object(gate, "GATE_POLL", 60), gate.ThreadPoolExecutor(1) as pool, \
                    self.turn(landing=True, run_id="acme"):
                (pieces := gate._Pieces(range(3))).hold, pieces.there = gate._GATE_HELD.hold, 2
                asleep, wait = threading.Event(), pieces.hold.lock.wait
                first, turn, _ = pieces.next(lambda: False, None)
                with patch.dict(os.environ, AK_HOST_READINGS=full), patch.object(
                        pieces.hold.lock, "wait", lambda poll: asleep.set() or wait(poll)):
                    here = pool.submit(pieces.next, lambda: False, None)
                    self.assertTrue(asleep.wait(10))
                    taken, lined = [pieces.next(lambda: False, there)[0] for _ in range(2)], []
                    for index in taken:
                        pieces.done(index, returned, True, there)
                        lined.append(len(gate._landing_waiters()))    # the place here still sleeps
                    pieces.done(first, False, turn, None)
                    self.assertEqual(here.result()[0], taken[-1])
                    self.assertEqual([*lined, len(gate._landing_waiters())], [1, 1, 1])

    def test_a_long_queue_holds_threads_and_open_files_by_its_turns(self):
        used, red = [], set()

        def piece(_place, shard):    # red on its first go, so the whole queue goes again too
            os.environ["AK_HOST_READINGS"] = json.dumps({**ROOMY, "cpus": 32, "load": 32})
            used.append((threading.active_count(), len(os.listdir("/dev/fd"))))
            passes = shard in red
            red.add(shard)
            return int(not passes)

        self.room.side_effect = lambda *_a, **_kw: (None, "has no room")
        self.piece = piece
        with self.host({**ROOMY, "cpus": 32, "load": 31}):
            self.cost(SUITE, 1, green_seconds=20000, green_cpus=1)
            with self.turn():
                self.assertEqual((self.split(), len(self.ran)), (64, 128))
        for name, counts in zip(("threads", "open files"), zip(*used)):
            self.assertLess(max(counts) - min(counts), 16, name)

    def test_the_first_look_reads_the_reserve_once_with_the_turns_locked(self):
        # The owner changes the reserve as the lock is taken: the claim and the split follow it.
        place_costs, min_free_mb, reads = gate._place_costs, config.min_free_mb, []
        room = {"cpus": 7, "mem_total_mb": 4000, "free_mb": 4000}
        squeezed = {**room, "slice_memory_pressure": gate.MEMORY_PRESSURE_LIMIT + 1}

        def reserve(*args, **kw):
            with (config.RUNS / ".heavy-costs").open("a") as costs:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(costs, fcntl.LOCK_EX | fcntl.LOCK_NB)
                reads.append("locked")
            return min_free_mb(*args, **kw)

        for name, readings, rival, before, after, claimed, pieces, read in (
                ("free, raised", room, None, 0, 3000, 2, 4, ["locked"]),
                ("free, lowered", room, None, 3000, 0, 7, 14, ["locked"]),
                ("busy, raised", room, 1, 0, 3000, 0, 2 * (2 + VMS), ["locked"]),
                ("busy, lowered", room, 1, 3000, 0, 0, 2 * (7 + VMS), ["locked"]),
                ("free, under pressure", squeezed, None, 0, 0, 1, 2, []),
                ("busy, under pressure", squeezed, 1, 0, 0, 0, 2 * VMS, [])):
            @contextmanager
            def changing(wait=True):
                with place_costs(wait):
                    os.environ["AK_MIN_FREE_MB"] = str(after)
                    yield

            with self.subTest(name), self.host({"cpus": 7, **ROOMY}, rival=rival), \
                    patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(readings),
                                            "AK_MIN_FREE_MB": str(before)}), \
                    patch.object(gate, "_place_costs", changing), ExitStack() as stack:
                reads.clear()
                # Only admission needs the lock. Siblings recheck memory on turns already held.
                with patch.object(config, "min_free_mb", reserve):
                    stack.enter_context(self.turn())
                self.assertEqual(reads, read)
                hold = gate._GATE_HELD.hold
                self.assertEqual(len(hold.slots) if hold else 0, claimed)
                self.assertEqual(self.split(), pieces)


if __name__ == "__main__":
    unittest.main()
