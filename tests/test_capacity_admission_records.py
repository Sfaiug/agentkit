"""Admission counts every run not ended as a whole read of every record would, while ended
histories stay compact and, unchanged since the read before the slot lock, unopened under it.

Offline: a temporary HOME (`fixtures.sandbox`), invented seats and repositories, this test's own
process as the live holder and a foreign identity on its pid as a dead one, injected host
readings, caps and peaks.  Reads are the run.json files opened (`parses`), retention what `parsed`
keeps whole; no clock is asserted.
"""

import errno
import json
import os
import shutil
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox, parses
from agentkit import config, gate, handback, history, host, parsed, record, run, transitions

URL, SPELLED = "https://github.com/acme/widget/pull/7", " https://github.com/ACME/Widget/pull/7/"
SEATS = ("acme", "fix-api")
DEAD = {"pid": os.getpid(), "process_identity": {"boot": "gone", "ticks": 0}}
ME = {"run_id": "me", "state": "queued", "slot_waiting": True, "run_depth": 0, "queued_at": 0,
      "launched_session": "acme"}
ROOMY = {"free_mb": 64000, "mem_total_mb": 128000, "cpus": 32, "load": 1}
# roomy; room only while no holder may still grow (`gate._starting`); the CPU starved; a small host
READINGS = (ROOMY, {"free_mb": 5000, "mem_total_mb": 16384, "cpus": 8, "load": 1},
            {**ROOMY, "building_cpu_used": 2, "building_cpu_waited": 9},
            {"free_mb": 2000, "mem_total_mb": 4096, "cpus": 2, "load": 3})
HOLDS, DEAD_HOLDER, DEAD_WAITER, WAITS, EXHAUSTED, NEW = (
    f"20261201-000{n}-{name}" for n, name in enumerate(
        ("holds", "dead-holder", "dead-waiter", "waits", "exhausted", "new"), 1))


def full():
    """What admission read before: every readable record, whole, and kept by nobody."""
    return [(d, s) for d in record.run_dirs() if (s := record.read_state(d)) is not None]


def state(name):
    return json.loads((config.RUNS / name / "run.json").read_text())


class AdmissionRecords(Sandbox):
    def setUp(self):
        super().setUp()
        for ctx in (patch.dict(parsed._KEPT, clear=True), patch.object(parsed, "FRESH", 0),
                    patch.object(history, "recent_peak_rss_mb", return_value=2048),
                    patch.object(history, "peaks_so_far", return_value={}),
                    patch.object(run, "history_start"), patch.object(run, "redress_seat"),
                    patch.object(handback, "redress_seat"),
                    patch.dict(os.environ, {"AGENTKIT_SESSION": "", "AK_RUN_DEPTH": "0"})):
            self.stack.enter_context(ctx)
        for name in ("AK_MAX_RUNS", "AK_MIN_FREE_MB", "AK_MAX_LOAD"):
            os.environ.pop(name, None)
        self.under, self.between, lock = [], None, gate.slot_lock

        @contextmanager
        def watched(*held):
            if self.between:    # a change after the read before the lock
                self.between()
                self.between = None
            with lock(*held), parses() as names:
                yield
            self.under.extend(names)
        self.stack.enter_context(patch.object(gate, "slot_lock", watched))

    def put(self, name, **fields):
        """A whole record written as ak writes one, a replacement keeping the old mtime."""
        path = config.RUNS / name / "run.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        before = path.stat() if path.exists() else None
        temp = path.with_name("next.json")
        temp.write_text(json.dumps({"run_id": name, **fields}))
        temp.replace(path)
        if before:
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

    def archive(self, size, bulk):
        """Ended runs of every ending, seat and repository, each holding all that would count
        it were it going: a live identity, a slot wait, a heavy-suite turn, a plan line, the PR."""
        names = [f"20261101-{n:04}-old" for n in range(size)]
        for n, name in enumerate(names):
            self.put(name, state=record.ENDED[n % len(record.ENDED)],
                     launched_session=(*SEATS, None)[n % 3], repo=str(self.root / ("widget", "dial")[n % 2]),
                     branch=f"ak/{name}", pr=(URL, None)[n % 2], review_pr=(None, SPELLED)[n % 2],
                     round_summaries=[{"round": 1}], plan_line="ship widget",
                     slot_waiting=True, queued_at=1, run_depth=0,
                     gate_turn={"pid": os.getpid(), "since": 0}, notes="x" * bulk,
                     **record.process_owner())
        return names

    def census(self):
        live = record.process_owner()
        self.put(HOLDS, state="running", launched_session="acme", plan_line="ship widget",
                 gate_turn={"pid": os.getpid(), "since": 1}, run_depth=0, **live)
        self.put(DEAD_HOLDER, state="running", launched_session="fix-api", run_depth=0, **DEAD)
        self.put(DEAD_WAITER, state="queued", slot_waiting=True, queued_at=2, run_depth=0,
                 launched_session="fix-api", **DEAD)
        self.put(WAITS, state="queued", slot_waiting=True, queued_at=3, run_depth=0,
                 launched_session="acme", plan_line="fix dial", **live)
        self.put(EXHAUSTED, state="exhausted", launched_session="fix-api", plan_line="fix dial")

    def decide(self):
        with gate.admission():
            return (gate.slot_counts(dict(ME)), [s["run_id"] for s in gate._holders(ME)],
                    [gate.seat_full(seat, n) for seat in SEATS for n in (1, 3)],
                    gate._gate_waiter_before(None, "me", 5), gate.frozen_runs(ME),
                    {seat: run.claimed_plan_lines(seat) for seat in SEATS})

    def admits(self):
        """(admitted, why not) of ME on each reading."""
        found = []
        for readings in READINGS:
            (config.RUNS / ".slots.queue").unlink(missing_ok=True)
            me = dict(ME)
            with patch.object(host, "host_readings", return_value=readings), gate.admission():
                found.append((gate.claim_slot(me), me.get("slot_wait_reason")))
        return found

    def same(self, opened=()):
        """Decisions as a whole read of every record makes them, opening under the lock at most
        `opened`."""
        del self.under[:]
        got = self.decide(), self.admits()
        self.assertLessEqual(set(self.under), set(opened))
        with patch.object(record, "unended", full):
            self.assertEqual(got, (self.decide(), self.admits()))
        return got

    def whole(self):
        return sorted(d.name for d in record.run_dirs()
                      if isinstance((parsed.kept(d / "run.json", record._state) or (0, 0))[1], dict))

    def check(self, size, bulk):
        ended = self.archive(size, bulk)
        self.census()
        (counts, holders, _, before, _, claims), admits = self.same()
        self.assertEqual((counts, holders, before), ((1, 0, [DEAD_WAITER, WAITS]), [HOLDS], True))
        self.assertEqual(claims, {"acme": {"ship widget": HOLDS, "fix dial": WAITS}, "fix-api": {}})
        self.assertEqual([admitted for admitted, _ in admits], [True, False, False, False])
        self.assertEqual(self.whole(), [HOLDS, DEAD_HOLDER, DEAD_WAITER, WAITS, EXHAUSTED])
        for name in ended:
            self.assertNotIn("notes", parsed.kept(config.RUNS / name / "run.json", record._named)[1])
        launch = config.RUNS / "20261218-0001-review"
        launch.mkdir()
        del self.under[:]
        # ended runs on the pull request, however spelled, neither refuse it nor are opened
        self.assertIsNone(run.capture_launch(launch, {"--review-pr": URL})[1])
        self.assertEqual((self.under, state(launch.name)["state"]), ([launch.name], "queued"))
        self.assertEqual(self.whole(), [HOLDS, DEAD_HOLDER, DEAD_WAITER, WAITS, EXHAUSTED])
        # other budget queries still count ended runs on the pull request
        self.assertEqual(transitions.rounds_spent_elsewhere(pr=URL, exclude=launch), (size, size))

    def test_a_small_archive(self):
        self.check(3, 10)

    def test_a_large_archive(self):
        self.check(300, 4000)

    def test_fresh_records_stay_retryable_inside_the_lock(self):
        ended = self.archive(2, 10)
        self.census()
        # Too recent for parsed.FRESH: prewarming does not cache them, so inside the lock they reopen.
        with patch.object(parsed, "FRESH", 10**18):
            del self.under[:]
            self.decide()
            self.assertTrue(set(ended).issubset(self.under))
            for name in ended:
                path = config.RUNS / name / "run.json"
                self.assertIsNone(parsed.kept(path, record._state))
                self.assertIsNone(parsed.kept(path, record._named))

    def test_changes_crossings_and_unreadable_records_count_as_a_whole_read(self):
        ended = self.archive(12, 100)
        self.census()
        results = [self.same()]
        for change in (lambda: self.put(ended[0], **{**state(ended[0]), "state": "queued"}),
                       lambda: self.put(HOLDS, **{**state(HOLDS), "state": "pass"}),
                       lambda: self.put(NEW, state="running", run_depth=0, **record.process_owner()),
                       lambda: shutil.rmtree(config.RUNS / DEAD_WAITER),
                       lambda: (config.RUNS / WAITS / "run.json").write_text('{"state": "queued", ')):
            change()
            results.append(self.same())
        self.between = lambda: self.put(DEAD_HOLDER, **{**state(DEAD_HOLDER), **record.process_owner()})
        results.append(self.same(opened={DEAD_HOLDER}))
        new, real = config.RUNS / NEW / "run.json", Path.open
        failing = lambda path, *a, **k: (
            (_ for _ in ()).throw(OSError(errno.EIO, "eio")) if path == new else real(path, *a, **k))
        with patch.object(Path, "open", failing):
            self.put(NEW, state="running", run_depth=0, title="changed", **record.process_owner())
            results.append(self.same(opened={NEW}))
        results.append(self.same())
        for earlier, later in zip(results, results[1:]):
            self.assertNotEqual(earlier, later)
        self.assertEqual(results[-1][0][0][0], 2)
        self.assertEqual(self.whole(), sorted([ended[0], DEAD_HOLDER, EXHAUSTED, NEW]))
        # the PR's going run, once one is, refuses a second launch on it
        launch = config.RUNS / "20261218-0001-review"
        launch.mkdir()
        refusal = run.capture_launch(launch, {"--review-pr": SPELLED.strip()})[1]
        self.assertTrue(refusal.startswith(f"run {ended[0]} on "), refusal)

    def test_damaged_process_identity_does_not_block_or_crash_admission(self):
        for bad in ("unavailable", 123, True, ["a"]):
            with self.subTest(process_identity=bad):
                self.put(HOLDS, state="running", launched_session="fix-api", run_depth=0,
                         pid=os.getpid(), process_identity=bad,
                         gate_turn={"pid": os.getpid(), "since": 1})
                saved = (config.RUNS / HOLDS / "run.json").read_bytes()
                with self.assertRaises(record.UnreadableIdentity):
                    record.process_active(state(HOLDS))
                self.assertIsNone(gate.slot_place(state(HOLDS)))
                (counts, holders, _, before, frozen, _), admits = self.same()
                self.assertEqual((counts, holders, before, frozen), ((0, 0, []), [], False, 0))
                self.assertEqual([admitted for admitted, _ in admits], [True, True, False, False])
                self.assertTrue(all(admitted or reason for admitted, reason in admits))
                self.assertEqual((config.RUNS / HOLDS / "run.json").read_bytes(), saved)


if __name__ == "__main__":
    unittest.main(verbosity=2)
