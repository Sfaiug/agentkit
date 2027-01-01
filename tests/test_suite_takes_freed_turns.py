"""A sharded suite splits into twice the pieces the host's full derived limit fits, and its
pieces take turns freed after it starts; each suite of one check does, by its own piece's cost.

Offline: temporary HOME, fake turn files under it, injected host readings.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import account_home
from agentkit import activity, box, check_activity, config, gate, gitcall, helper, history, host, menu
from agentkit import piece_activity, record, worker

_REAL_BOXED = worker.boxed

# 4 cores and 1.7 GB: four pieces at 0.7 core and 0.41 GB each.  It reads idle, as the gate counts
# held turns itself: a use read just before a turn frees would split the next suite into fewer.
ROOM = {"cpus": 4, "load": 0, "free_mb": 1700, "slice_cpu_quota": 4, "slice_cpu_used": 0,
        "slice_memory_high_mb": 1700, "slice_memory_used_mb": 0}
SUITE = 'echo "${AK_SHARD}"'
AWAY = helper.Away("acme-mac", "key", "repo", "image", 1, 1, 410, 1, "main", "", "")


def remote(command, before=""):
    tail = f'; {before}[[ $slot = admit=* ]] && printf "\\0%s\\n" "${{slot#admit=}}"; {command}'
    return piece_activity.Command(["bash", "-c", "slot=image" + tail], "slot=", tail)


class SuiteTakesFreedTurns(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-freed-turns-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(account_home(self.root))
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "", "AK_HOST_READINGS": json.dumps(ROOM),
            "AK_CGROUP_FILE": str(self.root / "no-cgroup"),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        config.ensure_dirs()
        self.stack.enter_context(patch.object(gitcall, "dirty_paths", return_value=[]))
        self.stack.enter_context(patch.object(worker, "kill_marked"))
        self.stack.enter_context(patch.object(gate, "_running_commands", return_value=["fixture"]))
        self.stack.enter_context(patch.object(gate, "GATE_POLL", 0.01))
        self.stack.enter_context(patch.object(worker, "boxed", side_effect=self.boxed))
        self.on_start, self.together = {}, 1
        self.lock = threading.Lock()
        self.running, self.peak, self.held, self.shards = 0, 0, [], []
        self.started = threading.Condition(self.lock)
        self.holders = []

    def hold_others(self, count):
        """The fake host's other suites: turns locked on files this test opened itself."""
        for index in range(count):
            holder = gate.gate_lock(None, index).open("a")
            fcntl.flock(holder, fcntl.LOCK_EX)
            self.holders.append(holder)
            self.addCleanup(holder.close)

    def free_others(self):
        for holder in self.holders:
            fcntl.flock(holder, fcntl.LOCK_UN)

    def boxed(self, cmd, limit, env, activity, **_kw):
        """A piece, of the run whose directory holds its log; it waits up to 5 s for
        `together` pieces running."""
        name = Path(activity).parent.name
        with self.started:
            self.running += 1
            self.peak = max(self.peak, self.running)
            self.held.append(len(gate._heavy_held()))
            self.shards.append((name, env["AK_SHARD"]))
            self.started.notify_all()
        self.on_start.pop(name, lambda: None)()
        with self.started:
            self.started.wait_for(lambda: self.running >= self.together, timeout=5)
        time.sleep(0.05)
        with self.started:
            self.running -= 1
        return 0, "", False

    def suite(self, name, cmds=(SUITE,), mem_mb=()):
        """`cmds` as one check of the run `name`; `mem_mb`, by command, what a piece of it was
        measured to hold."""
        run_dir = config.RUNS / name
        run_dir.mkdir()
        record.save_state(run_dir, {
            "run_id": name, "state": "running", "repo": str(self.root), "round_summaries": [],
            "pid": os.getpid(), "process_identity": host.process_identity(os.getpid())})
        for cmd in mem_mb:
            gate.write_suite_cost(gate.suite_cost(cmd, self.root, run_dir)[0],
                                  {"mem_mb": mem_mb[cmd]})
        return gate.run_done_when(list(cmds), self.root, run_dir / "gate.log", set(),
                                  limit=60, log=lambda line: None, run_dir=run_dir)

    def test_a_suite_admitted_on_one_free_turn_runs_pieces_on_turns_freed_after(self):
        self.hold_others(3)
        self.on_start["acme"], self.together = self.free_others, 2
        ok, text = self.suite("acme")
        self.assertTrue(ok, text)
        self.assertEqual(sorted(shard for _, shard in self.shards), [f"{k}/8" for k in range(1, 9)])
        self.assertGreater(self.peak, 1)
        self.assertEqual(self.held[0], 4)
        self.assertEqual(len(gate._heavy_held()), 0)

    def test_a_suite_on_an_idle_host_is_split_and_started_as_today(self):
        self.together = 4
        ok, text = self.suite("acme")
        self.assertTrue(ok, text)
        self.assertEqual(sorted(shard for _, shard in self.shards), [f"{k}/8" for k in range(1, 9)])
        self.assertEqual(self.peak, 4)
        self.assertEqual(self.held[:4], [4] * 4)    # its first four, run together, on four turns

    def test_turns_held_never_exceed_the_limit_while_two_suites_pieces_wait(self):
        self.hold_others(3)
        first, go = threading.Event(), threading.Event()
        results = {}

        def first_holds():    # acme keeps pieces waiting until both waits are read
            first.set()
            go.wait(10)
        self.on_start["acme"] = first_holds
        acme = threading.Thread(target=lambda: results.update(acme=self.suite("acme")))
        acme.start()
        self.assertTrue(first.wait(10))
        widget = threading.Thread(target=lambda: results.update(widget=self.suite("widget")))
        widget.start()
        # widget waits for its first turn, acme's other pieces for theirs at acme's place
        waits = {}
        for _ in range(1000):
            waits = {name: (record.read_state(config.RUNS / name) or {}).get("gate_turn")
                     for name in ("acme", "widget")}
            if all(waits.values()):
                break
            time.sleep(0.01)
        self.assertLess(waits["acme"]["since"], waits["widget"]["since"])
        self.assertTrue(gate._gate_waiter_before(None, "widget", waits["widget"]["since"]))
        self.free_others()
        go.set()
        acme.join(30)
        widget.join(30)
        self.assertEqual({name: ok for name, (ok, _) in results.items()},
                         {"acme": True, "widget": True})
        self.assertLessEqual(max(self.held), 4)
        self.assertEqual(sorted(self.shards), [(name, f"{index}/8") for name in ("acme", "widget")
                                               for index in range(1, 9)])
        # acme waited first: all its pieces start before any of widget's
        self.assertEqual([name for name, _ in self.shards[:8]], ["acme"] * 8)
        self.assertEqual(len(gate._heavy_held()), 0)

    def test_each_suite_of_one_check_takes_the_places_and_turns_its_own_pieces_fit(self):
        # One piece of 1 GB fits where four of the first suite's do. Only running pieces use
        # the slice's free memory, so a piece waiting for a turn finds no room beside them.
        costly = f"{SUITE} costly"
        holds, made = [], gate._GateHold.__init__

        def kept(hold, *args, **kw):
            made(hold, *args, **kw)
            holds.append(hold)

        def readings():
            busy = sum((len(hold.slots) - len(hold.idle)) * hold.cost[1]
                       for hold in list(holds) if hold.cost)
            return {**ROOM, "slice_memory_high_mb": 8000, "slice_memory_used_mb": 6300 + busy}

        with patch.object(gate._GateHold, "__init__", kept), \
                patch.object(host, "_injected", readings):
            ok, text = self.suite("acme", [SUITE, costly, SUITE], {costly: 1000})
        self.assertTrue(ok, text)
        self.assertEqual([shard.partition("/")[2] for _, shard in self.shards],
                         ["8"] * 8 + ["2"] * 2 + ["8"] * 8)
        # each suite's first piece starts before any of its pieces ends and gives a turn back
        self.assertEqual([self.held[0], *self.held[8:11]], [4, 1, 1, 4])
        self.assertEqual(len(gate._heavy_held()), 0)

    def until(self, job, ready):
        deadline = time.monotonic() + 15
        while not ready():
            if job.done():
                self.fail(job.result())
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.02)

    def command(self, start):
        return (f'{start}; for i in {{1..600}}; do test -e {self.root / "go"} && exit 0; '
                'sleep .05; done; exit 1')

    def test_only_an_executing_shard_outranks_its_siblings_gate_wait(self):
        self.hold_others(3)
        run_dir = config.RUNS / "acme"
        setup, admit, started, release = (self.root / name for name in ("setup", "admit", "started", "go"))
        delay = f"""import os, time
open({str(setup)!r}, "w").close()
for _ in range(600):
    if os.path.exists({str(admit)!r}): break
    time.sleep(.05)
"""
        cmd = self.command(f'echo "$AK_SHARD" >> {started}')
        with (patch.object(box, "SUPERVISOR", delay + box.SUPERVISOR),
              patch.object(helper, "start", return_value=(None, "none")),
              patch.object(worker, "boxed", _REAL_BOXED), ThreadPoolExecutor(1) as pool):
            job = pool.submit(self.suite, "acme", [cmd])
            try:
                self.until(job, lambda: setup.exists() and gate.gate_turn_note(record.read_state(run_dir)))
                state = record.read_state(run_dir)
                waiting = menu.task_projection(state, run_dir=run_dir)
                self.assertEqual((waiting, waiting.reason), ((0, "waiting"), gate.GATE_WAIT))
                self.assertFalse(started.exists())
                admit.touch()
                self.until(job, started.exists)
                task, = menu.own_tasks([(run_dir, state)])
                self.assertEqual((task, task.reason),
                                 ((0, "moving"), f"running tests on {history.machine_name()}"))
                self.assertIsNotNone(task.since)
                with patch.object(host, "frozen_cgroup", return_value="/held"):
                    frozen = menu.task_projection(state, run_dir=run_dir)
                    self.assertEqual((frozen, frozen.reason, frozen.since),
                                     (waiting, gate.GATE_WAIT, waiting.since))
                for other in (dict(state, slot_started_at=30), dict(state, run_id="other")):
                    self.assertEqual(menu.task_projection(other, run_dir=run_dir).reason, gate.GATE_WAIT)
                late = activity.current(run_dir)
            finally:
                admit.touch()
                release.touch()
                self.free_others()
            self.assertTrue(job.result()[0])
        self.assertEqual(activity.current(run_dir), [])
        with patch.object(activity, "current", return_value=late):
            self.assertEqual(menu.task_projection(state, run_dir=run_dir).reason, gate.GATE_WAIT)

    def test_a_remote_shard_needs_admission_and_outlasts_a_local_freeze_and_gate_wait(self):
        self.hold_others(4)
        run_dir = config.RUNS / "acme"
        waiting, admit, running, release, next_piece = (
            self.root / name for name in ("waiting", "admit", "running", "release", "next"))

        def piece(_there, shard, _cmd):
            if not shard.startswith("1/"):
                return ["bash", "-c", self.command(f"touch {next_piece}")]
            return remote(f'touch {running}; until test -e {release}; do sleep .02; done',
                          before=f'touch {waiting}; until test -e {admit}; do sleep .02; done; ')

        sent = iter([AWAY])
        with (patch.object(helper, "start", side_effect=lambda *a, **kw: (next(sent, None), "none")),
              patch.object(helper, "piece", side_effect=piece),
              patch.object(helper, "reports", return_value=(b"",) * 4),
              patch.object(helper, "finish"), ThreadPoolExecutor(1) as pool):
            job = pool.submit(self.suite, "acme")
            try:
                self.until(job, lambda: waiting.exists() and gate.gate_turn_note(record.read_state(run_dir)))
                state = record.read_state(run_dir)
                alone = state.copy()
                del alone["gate_turn"]
                frozen = dict(alone, frozen_since=time.time())
                self.assertEqual(menu.task_projection(state, run_dir=run_dir).reason, gate.GATE_WAIT)
                self.assertEqual(menu.task_projection(alone, run_dir=run_dir), (0, "waiting"))
                self.assertEqual(menu.task_projection(frozen, run_dir=run_dir), (0, "waiting"))
                # The pipe reader cannot wait on general report encoding while tests write.
                with (patch.object(activity, "_encode", side_effect=OSError) as encode,
                      patch.object(host, "frozen_cgroup", return_value="/held")):
                    admit.touch()
                    self.until(job, lambda: running.exists() and
                               menu.task_projection(frozen, run_dir=run_dir)[1] == "moving")
                    encode.assert_not_called()
                    task, = menu.own_tasks([(run_dir, state)])
                    self.assertEqual((task, task.reason), ((0, "moving"), "running tests on acme-mac"))
                    self.assertIsNotNone(task.since)
                    for other in (dict(frozen, slot_started_at=30), dict(frozen, launch_pending=True)):
                        self.assertEqual(menu.task_projection(other, run_dir=run_dir), (0, "waiting"))
                    late = activity.current(run_dir)
                release.touch()
                self.until(job, next_piece.exists)
                self.assertEqual(menu.task_projection(state, run_dir=run_dir).reason, gate.GATE_WAIT)
                with patch.object(activity, "current", return_value=late):
                    self.assertEqual(menu.task_projection(state, run_dir=run_dir).reason, gate.GATE_WAIT)
            finally:
                admit.touch()
                release.touch()
                (self.root / "go").touch()
                self.free_others()
            self.assertTrue(job.result()[0])
        self.assertEqual(activity.current(run_dir), [])

    def test_only_a_lost_shard_is_retrying_on_the_next_helper(self):
        self.hold_others(4)
        other = AWAY._replace(alias="acme-linux", key="other")
        go = self.root / "go"

        def start(*_a, **_kw):
            if threading.current_thread().name == gate.ASKING:
                return None, "none"
            return next(offers, None), "none"

        def piece(there, shard, _cmd):
            if there == AWAY:
                return ["bash", "-c", f"exit {code}"]
            if not shard.startswith("1/"):
                return ["true"]
            return remote(self.command("true"))

        with (patch.object(helper, "start", start), patch.object(helper, "piece", piece),
              patch.object(helper, "reports", return_value=(b"",) * 4),
              patch.object(helper, "finish"), ThreadPoolExecutor(1) as pool):
            for code, action in ((helper.FULL, "running"), (helper.LOST, "retrying")):
                name = f"acme-{code}"
                run_dir = config.RUNS / name
                offers = iter([AWAY, other])
                go.unlink(missing_ok=True)
                job = pool.submit(self.suite, name)
                try:
                    self.until(job, lambda: check_activity.running_worker(run_dir, record.read_state(run_dir)))
                    task = menu.task_projection(record.read_state(run_dir), run_dir=run_dir)
                    self.assertEqual(task.reason, f"{action} tests on acme-linux")
                finally:
                    go.touch()
                self.assertTrue(job.result()[0])

    def test_remote_display_errors_leave_the_command_and_stops_alone(self):
        @contextmanager
        def display(*_a, **_kw):
            def show(**fields):
                self.assertIn("waiting", fields)

            def bind(_name, **_kw):
                raise failure("admission")

            show.bind = bind
            yield show
            raise OSError("cleanup")

        with (patch.object(gate, "_home_tests", return_value=False),
              patch.object(helper, "start", return_value=(AWAY, "")), patch.object(helper, "finish"),
              patch.object(helper, "reports", return_value=(b"",) * 4),
              patch.object(helper, "piece", return_value=remote("head -c 262144 /dev/zero >&2")),
              patch.object(activity, "progress", display)):
            failure = OSError
            self.assertTrue(self.suite("acme")[0])
            failure = record.StopRequested
            with self.assertRaisesRegex(record.StopRequested, "admission"):
                self.suite("stopped")

    def test_pinned_and_fallback_boxes_belong_to_the_slot_that_asked(self):
        run_dir = config.RUNS / "acme"
        run_dir.mkdir()
        state = dict(run_id="acme", state="running", step="reviewer", **record.process_owner())
        started, release = self.root / "started", self.root / "go"
        cmd = self.command(f"touch {started}")
        args = self.root, run_dir / "gate.log", None, 60, None, 60, run_dir

        def refuse(*_args, **_kw):
            if changed:
                record.save_state(run_dir, dict(state, slot_started_at=30))
            return None, "none"

        with (patch.object(helper, "start", refuse), patch.object(worker, "boxed", _REAL_BOXED),
              ThreadPoolExecutor(1) as pool):
            for pinned, changed in ((True, False), (False, False), (False, True)):
                record.save_state(run_dir, state)
                started.unlink(missing_ok=True)
                release.unlink(missing_ok=True)
                if pinned:
                    retry = f"mkdir {self.root / 'first'} && exit 1; {cmd}"
                    job = pool.submit(gate.run_done_when, [retry], *args, shard="1/1")
                else:
                    job = pool.submit(gate.run_round, [cmd], *args)
                try:
                    self.until(job, started.exists)
                    task = menu.task_projection(record.read_state(run_dir), run_dir=run_dir)
                    if changed:
                        self.assertEqual(activity.current(run_dir), [])
                    else:
                        action = "retrying" if pinned else "running"
                        self.assertEqual((task, task.reason),
                                         ((1, "moving"), f"{action} tests on {history.machine_name()}"))
                finally:
                    release.touch()
                self.assertTrue(job.result()[0])

    def test_a_display_failure_leaves_the_command_alone_and_a_stop_propagates(self):
        with patch.object(worker, "boxed", _REAL_BOXED):
            with patch.object(activity, "scope", side_effect=OSError):
                self.assertTrue(self.suite("acme", ["true"])[0])
            with (patch.object(activity, "scope", side_effect=record.StopRequested),
                  patch.object(worker, "limited") as launch, self.assertRaises(record.StopRequested)):
                self.suite("other", ["true"])
            launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
