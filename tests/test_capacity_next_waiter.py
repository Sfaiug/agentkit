"""Lightweight waiters near the front look after their place's steps and then each
step before their ordinary poll, bounding extra reads across static lines while keeping normal
polls and accounting unchanged.  Offline: injected clocks, temporary queue and history files, no
real-time assertions."""

import fcntl
import itertools
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, history, waiter

BASE = 990.0    # divisible by both 6 and 30, so BASE + offset starts a full poll sleep
LAUNCH = (sys.executable, str(REPO / "bin" / "ak"), "run", "task.md")


class Replaced(Exception):
    """The pid-preserving exec back into the regular launch."""


class FakeClock:
    def __init__(self, start, on_sleep):
        self.wall, self.mono, self.sleeps, self._on_sleep = start, start, [], on_sleep

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self._on_sleep(self, seconds)

    def advance(self, seconds):
        self.wall, self.mono = self.wall + seconds, self.mono + seconds


class NextLightweightWaiter(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-next-waiter-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.addCleanup(lambda: [waiter._KEPT.popitem()[1].close() for _ in range(len(waiter._KEPT))])
        self.root = Path(tmp.name)
        self.queue, self.db = self.root / ".slots.queue", self.root / "history.db"
        self.enterContext(patch.object(config, "HOME", self.root))
        self.enterContext(patch.dict(os.environ, {}))

    def write_queue(self, at, line, **timing):
        self.queue.write_text(json.dumps({"at": at, "queue": line, **timing}), encoding="utf-8")

    def pair(self, tag, start):
        run_id = f"20990101-0001-acme-{tag}"
        history.start_run(run_id, repo="acme", started_at=start)
        return run_id, ["20990101-0000-acme-a", run_id]

    def run_waiter(self, run_id, poll, clock, *, began=BASE, since=BASE, version="",
                   launch=LAUNCH, head_fn=None):
        os.environ[waiter.SLOT_WAIT_ENV] = f"{began} {since}"
        execs = []
        def fake_execv(path, argv):
            execs.append((path, list(argv), os.environ[waiter.SLOT_WAIT_ENV]))
            raise Replaced
        with patch.multiple(waiter.time, sleep=clock.sleep, time=lambda: clock.wall, monotonic=lambda: clock.mono), \
                patch.object(waiter.os, "execv", side_effect=fake_execv), \
                patch.object(waiter, "head", side_effect=head_fn or (lambda _: "")), \
                self.assertRaises(Replaced):
            waiter.main([str(self.queue), str(self.db), run_id, str(poll), str(self.root), version, *launch])
        return execs

    def test_second_waiter_notices_promotion_faster_than_full_poll(self):
        line = [f"20990101-00{n:02d}-acme-fix" for n in range(11)]
        for interval, promote_after, probes, stamp_type in ((6.0, 0.72, 1, float), (30.0, 14.0, 3, int)):
            with self.subTest(poll=interval):
                sub_line = [f"{r}-{int(interval)}" for r in line]
                run_id, start = sub_line[1], BASE + interval / len(sub_line)
                history.start_run(run_id, repo="acme", started_at=BASE)
                self.write_queue(start, sub_line)
                promoted_at = start + promote_after
                clock, heads = FakeClock(start, lambda c, s: (
                    c.advance(s),
                    c.mono >= promoted_at and self.write_queue(stamp_type(promoted_at), sub_line[1:]))), []
                execs = self.run_waiter(run_id, interval, clock, began=BASE, since=start, version="oldrev",
                                        head_fn=lambda _: heads.append(clock.mono) or "oldrev")
                waited = probes * (interval / 5)
                self.assertAlmostEqual(clock.mono, start + waited, places=6)
                self.assertEqual((clock.sleeps, heads), ([interval / 5] * probes, []))
                self.assertAlmostEqual(history.get(run_id)["slot_wait_seconds"], waited, places=6)
                self.assertEqual(execs, [(LAUNCH[0], list(LAUNCH), f"{BASE} {clock.mono}")])

    def test_moving_burst_notice(self):
        line = [f"20990101-00{n:02d}-acme-burst" for n in range(100)]
        for place in (1, 2, 4, 6):
            run_id, start = line[place], BASE + 30.0 * place / len(line)
            history.start_run(run_id, repo="acme", started_at=start)
            self.write_queue(start, line, last_in=int(start), took=[35, 0])
            clock = FakeClock(start, lambda c, s: (c.advance(s), self.write_queue(c.wall, line[place:])))
            execs = self.run_waiter(run_id, 30, clock, since=start)
            waited = place * (30.0 / 14)
            self.assertEqual(clock.sleeps, [waited])
            self.assertAlmostEqual(history.get(run_id)["slot_wait_seconds"], waited)
            self.assertEqual(execs[0][2], f"{BASE} {start + waited}")

        # All start at their offsets within one poll of the same admission. Each has one
        # position read and one ordinary poll, plus 13 + 12 + ... + 1 probes across the line.
        self.write_queue(BASE, line, last_in=BASE, took=[0.7])
        extra = 0
        for place, run_id in enumerate(line[1:], 1):
            start = BASE + 30.0 * place / len(line)
            clock = FakeClock(start, FakeClock.advance)
            with patch("builtins.open", wraps=open) as opened, patch.object(waiter, "count", return_value=start):
                self.run_waiter(run_id, 30, clock, since=start, version="old", head_fn=lambda _: "new")
            self.assertAlmostEqual(clock.mono, start + 30)
            self.assertEqual(opened.call_count - 2, max(0, 14 - place))
            extra += opened.call_count - 2
        self.assertEqual(extra, 91)

        start = BASE + 30.0 / len(line)

        def ordinary(at=start, **timing):
            with self.subTest(at=at, timing=timing):
                self.write_queue(at, line, **timing)
                clock = FakeClock(start, lambda c, s: (c.advance(s), self.write_queue(c.wall, line[1:])))
                self.run_waiter(line[1], 30, clock, since=start)
                self.assertEqual(clock.sleeps, [6.0])

        ordinary()
        ordinary(last_in=start)
        ordinary(took=[0])
        for stamp in (start - 30, start + 1, str(start)):
            ordinary(at=stamp, last_in=start, took=[1])
            ordinary(last_in=stamp, took=[1])
        for took in ([], [1, 30], [-1], [True], ["1"], "1", [float("nan")]):
            ordinary(last_in=start, took=took)

    def test_moving_line_checks_before_a_shortened_poll(self):
        # 72 waiting gives 12 steps. They fit the remaining time down to half a poll.
        for place, left, promote, sleeps in ((6, 18, True, [9]), (3, 4, True, [3.75]),
                                             (3, 4, False, [3.75, .25]), (3, 1, False, [1])):
            with self.subTest(place=place, left=left, promote=promote):
                line = [f"20990101-{i:04d}-acme-{left}-{promote}" for i in range(72)]
                run_id, start = line[place], BASE + 30 * place / len(line) + 30 - left
                history.start_run(run_id, repo="acme", started_at=start)
                self.write_queue(start, line, last_in=start, took=[.7])
                heads = []
                clock = FakeClock(start, lambda c, s: (
                    c.advance(s), self.write_queue(c.wall, line[place:] if promote else line)))
                calls = self.run_waiter(run_id, 30, clock, began=start, since=start, version="old",
                                        head_fn=lambda _: heads.append(clock.mono) or "new")
                self.assertEqual(clock.sleeps, sleeps)
                self.assertEqual(heads, [] if promote else [start + left])
                self.assertEqual(history.get(run_id)["slot_wait_seconds"], sum(sleeps))
                self.assertEqual(calls, [(LAUNCH[0], list(LAUNCH), f"{start} {start + sum(sleeps)}")])

    def test_earlier_promotion_in_a_short_moving_line(self):
        # The second run's first ordinary look would be six seconds away.
        for left, last, promote, sleeps in (
                (5, 1, True, [3]), (5, 1, False, [3, 2]), (20, 1, True, [4]),
                (5, 30, True, [5]), (5, None, True, [5]), (5, "1", True, [5])):
            with self.subTest(left=left, last=repr(last), promote=promote):
                start = BASE + 45 - left
                run_id, line = self.pair(f"{left}-{type(last).__name__}-{last}-{promote}", start)
                self.write_queue(start, line, last_in=start, took=[last])
                heads = []
                clock = FakeClock(start, lambda c, s: (
                    c.advance(s), self.write_queue(c.wall, line[1:] if promote else line)))
                execs = self.run_waiter(run_id, 30, clock, began=start, since=start, version="old",
                                        head_fn=lambda _: heads.append(clock.mono) or "new")
                self.assertEqual(clock.sleeps, sleeps)
                self.assertEqual(heads, [] if promote else [start + left])
                self.assertEqual(history.get(run_id)["slot_wait_seconds"], sum(sleeps))
                self.assertEqual(execs[0][2], f"{start} {start + sum(sleeps)}")

    def test_several_promotions_in_one_poll(self):
        line = [f"20990101-000{n}-acme-fast" for n in range(6)]
        run_id, offset = line[2], 30.0 * 2 / len(line)  # third in line: 2 runs ahead

        # First leaves before step 2 (must not overtake second); second leaves before step 3.
        start = BASE + offset
        history.start_run(run_id, repo="acme", started_at=BASE)
        self.write_queue(start, line)
        clock, heads = FakeClock(start, lambda c, s: (
            c.advance(s),
            self.write_queue(c.wall, line[2:] if c.mono >= start + 14.0 else line[1:]))), []
        execs = self.run_waiter(run_id, 30.0, clock, began=BASE, since=start, version="oldrev",
                                head_fn=lambda _: heads.append(clock.mono) or "oldrev")
        self.assertEqual((clock.mono, clock.sleeps, heads), (start + 18.0, [12.0, 6.0], []))
        self.assertEqual(history.get(run_id)["slot_wait_seconds"], 18.0)
        self.assertEqual(execs, [(LAUNCH[0], list(LAUNCH), f"{BASE} {start + 18.0}")])

        # An invalid promotion snapshot never wakes the third waiter before its ordinary deadline.
        bad_id = "20990101-0002-acme-invalid"
        bad_line = [*line[:2], bad_id, *line[3:]]
        history.start_run(bad_id, repo="acme", started_at=start)
        self.write_queue(start, bad_line)
        counts, heads, real_count = [], [], waiter.count
        clock = FakeClock(start, lambda c, s: (c.advance(s), self.write_queue(c.wall, [bad_id, bad_id])))
        with patch.object(waiter, "count", side_effect=lambda *a: (counts.append(clock.mono), real_count(*a))[1]):
            execs = self.run_waiter(bad_id, 30.0, clock, began=start, since=start, version="oldrev",
                                    head_fn=lambda _: (heads.append(clock.mono), "newrev")[1])
        self.assertEqual((counts, heads, clock.mono, clock.sleeps, execs[0][2],
                          history.get(bad_id)["slot_wait_seconds"]),
                         ([start + 30.0], [start + 30.0], start + 30.0, [12.0, 6.0, 6.0, 6.0],
                          f"{start} {start + 30.0}", 30.0))

        # Short remaining delays: <= 2 steps takes no quick look; 15s takes one look before deadline.
        for tag, delay, promote, sleeps, opens, waited in (
                ("under", 10.0, True, [10.0], 2, 10.0),
                ("boundary", 12.0, True, [12.0], 2, 12.0),
                ("one-miss", 15.0, False, [12.0, 3.0], 3, 15.0),
                ("one-hit", 15.0, True, [12.0], 2, 12.0)):
            with self.subTest(short=tag):
                short_id = f"20990101-0002-acme-{tag}"
                short_line = [*line[:2], short_id, *line[3:]]
                short_start = BASE + offset + (30.0 - delay)
                history.start_run(short_id, repo="acme", started_at=short_start)
                self.write_queue(short_start, short_line)
                heads = []
                clock = FakeClock(short_start, lambda c, s, p=promote, r=short_id, l=short_line: (
                    c.advance(s), self.write_queue(c.wall, [r] if p else l)))
                with patch("builtins.open", wraps=open) as opened:
                    self.run_waiter(short_id, 30.0, clock, began=short_start, since=short_start,
                                    version="" if promote else "oldrev",
                                    head_fn=lambda _: (heads.append(clock.mono), "newrev")[1])
                self.assertEqual((clock.mono, clock.sleeps, heads,
                                  history.get(short_id)["slot_wait_seconds"],
                                  [os.fspath(c.args[0]) for c in opened.call_args_list]),
                                 (short_start + waited, sleeps, [] if promote else [short_start + delay],
                                  waited, [str(self.queue)] * opens))

    def test_bounded_cheap_probes_for_short_and_long_lines(self):
        timings = ({}, {"last_in": BASE, "took": [0.7]})
        for (size, expected_extra), timing in itertools.product(((2, 4), (5, 10), (12, 10)), timings):
            line = [f"20990101-00{n:02d}-acme-line{size}" for n in range(size)]
            extra = 0
            for idx in range(1, size):
                with self.subTest(size=size, place=idx, timing=timing):
                    run_id, start = line[idx], BASE + 30.0 * idx / size
                    self.write_queue(start, line, **timing)
                    counts, heads, connects = [], [], []
                    clock = FakeClock(start, lambda clk, s: (clk.advance(s), self.write_queue(clk.wall, line)))
                    with patch("builtins.open", wraps=open) as opened, \
                            patch.object(waiter, "count", side_effect=lambda *a: counts.append(clock.mono) or clock.mono), \
                            patch.object(waiter, "connect", side_effect=lambda *a: connects.append(a)):
                        self.run_waiter(run_id, 30.0, clock, began=start, since=start, version="oldrev",
                                        head_fn=lambda _: (heads.append(clock.mono), "newrev")[1])
                    probes = max(0, waiter.PROBE_PARTS - idx)
                    sleeps = [idx * 6.0] + [6.0] * probes if probes else [30.0]
                    self.assertAlmostEqual(clock.mono, start + 30.0, places=6)
                    self.assertEqual((counts, heads, connects, clock.sleeps),
                                     ([start + 30.0], [start + 30.0], [], sleeps))
                    self.assertEqual([os.fspath(c.args[0]) for c in opened.call_args_list],
                                     [str(self.queue)] * (2 + probes))
                    extra += len(opened.call_args_list) - 2
            self.assertEqual(extra, expected_extra)

        for label, line, waited, sleeps in (
                ("first", ["20990101-0000-acme-outside"], 0.0, []),
                ("absent", ["20990101-0000-acme-other"], 30.0, [30.0])):
            with self.subTest(place=label):
                run_id, start = "20990101-0000-acme-outside", BASE
                self.write_queue(start, line)
                counts, heads, connects = [], [], []
                clock = FakeClock(start, lambda clk, s, l=line: (clk.advance(s), self.write_queue(clk.wall, l)))
                with patch("builtins.open", wraps=open) as opened, \
                        patch.object(waiter, "count", side_effect=lambda *a: counts.append(clock.mono) or clock.mono), \
                        patch.object(waiter, "connect", side_effect=lambda *a: connects.append(a)):
                    self.run_waiter(run_id, 30.0, clock, began=start, since=start, version="oldrev",
                                    head_fn=lambda _: (heads.append(clock.mono), "newrev")[1])
                self.assertEqual((clock.mono, counts, heads, connects, clock.sleeps,
                                  [os.fspath(c.args[0]) for c in opened.call_args_list]),
                                 (start + waited, [start + waited], [], [], sleeps, [str(self.queue)] * 2))

    def test_no_early_return_for_invalid_stale_missing_or_reordered_queue(self):
        start, put = BASE + 5.0, lambda text: self.queue.write_text(text, encoding="utf-8")
        cases = (
            ("missing", lambda c, r, l: self.queue.unlink(missing_ok=True), True),
            ("unreadable", lambda c, r, l: self.queue.is_dir() or (self.queue.unlink(missing_ok=True), self.queue.mkdir()), True),
            ("malformed-json", lambda c, r, l: put("{bad"), True),
            ("non-dict", lambda c, r, l: put("[]"), True),
            ("non-list-queue", lambda c, r, l: put(json.dumps({"at": c.wall, "queue": r})), True),
            ("non-str-item", lambda c, r, l: put(json.dumps({"at": c.wall, "queue": [123]})), True),
            ("malformed-stamp", lambda c, r, l: put(json.dumps({"at": "soon", "queue": [r]})), True),
            ("string-num-stamp", lambda c, r, l: put(json.dumps({"at": str(c.wall), "queue": [r]})), True),
            ("null-stamp", lambda c, r, l: put(json.dumps({"at": None, "queue": [r]})), True),
            ("bool-stamp", lambda c, r, l: put(json.dumps({"at": True, "queue": [r]})), True),
            ("nan-stamp", lambda c, r, l: put(f'{{"at": NaN, "queue": ["{r}"]}}'), True),
            ("huge-int-stamp", lambda c, r, l: put(f'{{"at": {10**340}, "queue": ["{r}"]}}'), True),
            ("digit-limit-stamp", lambda c, r, l: put(f'{{"at": {"9" * 4301}, "queue": ["{r}"]}}'), True),
            ("too-deep", lambda c, r, l: put('{"at": 1, "queue": ' + "[" * 2000 + "]" * 2000 + "}"), True),
            ("duplicate-ids", lambda c, r, l: self.write_queue(c.wall, [r, r]), False),
            ("empty-id", lambda c, r, l: self.write_queue(c.wall, [r, ""]), True),
            ("repeated-at", lambda c, r, l: put(f'{{"at": {c.wall + 100}, "queue": ["{r}"], "at": {c.wall}}}'), True),
            ("repeated-queue", lambda c, r, l: put(f'{{"at": {c.wall}, "queue": {json.dumps(l)}, "queue": ["{r}"]}}'), True),
            ("repeated-nested", lambda c, r, l: put(f'{{"at": {c.wall}, "queue": ["{r}"], "x": {{"a": 1, "a": 2}}}}'), True),
            ("nan-elsewhere", lambda c, r, l: put(f'{{"at": {c.wall}, "queue": ["{r}"], "took": [NaN, -Infinity]}}'), True),
            ("missing-membership", lambda c, r, l: self.write_queue(c.wall, [l[0], l[2]]), True),
            ("stale-boundary", lambda c, r, l: self.write_queue(c.wall - 30.0, [r]), True),
            ("future-stamp", lambda c, r, l: self.write_queue(c.wall + 0.5, [r]), True),
            ("moved-back", lambda c, r, l: self.write_queue(c.wall, [l[0], l[2], r]), False),
        )
        for name, mutate, wakes_at_poll in cases:
            with self.subTest(case=name):
                self.queue.rmdir() if self.queue.is_dir() else self.queue.unlink(missing_ok=True)
                run_id, base = self.pair(name, start)
                line = [*base, "20990101-0002-acme-c"]
                self.write_queue(10**340, line + ["", 12, line[0]])  # damage elsewhere: still second
                counts, real_count = [], waiter.count
                clock = FakeClock(start, lambda clk, s, fn=mutate, r=run_id, l=line: (clk.advance(s), fn(clk, r, l)))
                with patch.object(waiter, "count", side_effect=lambda *a: (counts.append(clock.mono), real_count(*a))[1]):
                    execs = self.run_waiter(run_id, 30.0, clock, began=start, since=start,
                                            version="" if wakes_at_poll else "old",
                                            head_fn=lambda _: "new" if clock.mono >= start + 30.0 else "old")
                self.assertEqual((counts, clock.mono, clock.sleeps, execs[0][2], history.get(run_id)["slot_wait_seconds"]),
                                 ([start + 30.0], start + 30.0, [6.0] * 5, f"{start} {start + 30.0}", 30.0))

    def test_late_wake_and_clock_shifts_keep_ordinary_deadline(self):
        start = BASE + 15.0  # full 30s delay -> deadline BASE + 45.0

        run_id, line = self.pair("late", start)
        self.write_queue(start, line)
        clock = FakeClock(start, lambda c, s: (c.advance(19.0 if len(c.sleeps) == 1 else s), self.write_queue(c.wall, line)))
        execs = self.run_waiter(run_id, 30.0, clock, began=start, since=start, version="old", head_fn=lambda _: "new")
        self.assertEqual((clock.mono, clock.sleeps, execs[0][2], history.get(run_id)["slot_wait_seconds"]),
                         (start + 30.0, [6.0, 6.0, 5.0], f"{start} {start + 30.0}", 30.0))

        # Oversleep while still second: no extra queue read, wakes on first normal Git check, counts 35s.
        run_id, line = self.pair("oversleep", start)
        self.write_queue(start, line)
        clock, heads = FakeClock(start, lambda c, s: (c.advance(35.0 if len(c.sleeps) == 1 else s), self.write_queue(c.wall, line))), []
        with patch("builtins.open", wraps=open) as opened:
            execs = self.run_waiter(run_id, 30.0, clock, began=start, since=start, version="old",
                                    head_fn=lambda _: heads.append(clock.mono) or "new")
        self.assertEqual((clock.mono, clock.sleeps, heads, execs[0][2], history.get(run_id)["slot_wait_seconds"],
                          [os.fspath(c.args[0]) for c in opened.call_args_list]),
                         (start + 35.0, [6.0], [start + 35.0], f"{start} {start + 35.0}", 35.0, [str(self.queue)] * 2))

        # Waking right at the ordinary deadline takes no quick look either.
        run_id, line = self.pair("at-deadline", start)
        self.write_queue(start, line)
        clock = FakeClock(start, lambda c, s: (c.advance(30.0 if len(c.sleeps) == 1 else s), self.write_queue(c.wall, [run_id])))
        with patch("builtins.open", wraps=open) as opened:
            self.run_waiter(run_id, 30.0, clock, began=start, since=start)
        self.assertEqual((clock.mono, clock.sleeps, [os.fspath(c.args[0]) for c in opened.call_args_list]),
                         (start + 30.0, [6.0], [str(self.queue)] * 2))

        # A quick read outlasting the scheduled poll, the line moving back meanwhile: that poll decides.
        run_id, line = self.pair("overrun", start)
        self.write_queue(start, line)
        clock, heads = FakeClock(start, lambda c, s: (c.advance(s), self.write_queue(c.wall, [run_id]))), []
        def overrun(path, *a, real_open=open, **kw):
            file = real_open(path, *a, **kw)
            if os.fspath(path) == str(self.queue) and clock.sleeps and clock.mono < start + 30.0:
                clock.advance(25.0)
                (moved := self.root / "moved").write_text(json.dumps({"at": clock.wall, "queue": line}))
                moved.replace(self.queue)
            return file
        with patch("builtins.open", side_effect=overrun):
            self.run_waiter(run_id, 30.0, clock, began=start, since=start, version="old",
                            head_fn=lambda _: heads.append(clock.mono) or "new")
        self.assertEqual((heads, history.get(run_id)["slot_wait_seconds"]), ([start + 31.0], 31.0))

        for shift in (-60.0, 60.0):
            with self.subTest(wall_shift=shift):
                run_id, line = self.pair(f"shift{int(shift)}", start)
                self.write_queue(start, line)
                clock, real_open = FakeClock(start, lambda c, s: (c.advance(s), self.write_queue(c.wall, [run_id]))), open
                with patch("builtins.open", side_effect=lambda p, *a, d=shift, **kw: (
                        os.fspath(p) == str(self.queue) and setattr(clock, "wall", clock.wall + d),
                        real_open(p, *a, **kw))[1]):
                    self.run_waiter(run_id, 30.0, clock, began=start, since=start)
                self.assertEqual((clock.mono, clock.sleeps), (start + 30.0, [6.0] * 5))

    def test_busy_history_on_early_promotion_preserves_uncounted_since(self):
        start, (run_id, line) = BASE + 15.0, self.pair("busy", BASE + 15.0)
        self.write_queue(start, line)
        clock = FakeClock(start, lambda c, s: (c.advance(s), self.write_queue(c.wall, [run_id])))
        with waiter.writing(self.db):   # another writer: flock refuses this process's other opens too
            execs = self.run_waiter(run_id, 30.0, clock, began=start, since=start)
        self.assertEqual((clock.mono, execs[0][2], history.get(run_id)["slot_wait_seconds"]),
                         (start + 6.0, f"{start} {start}", 0.0))

    def test_promotion_during_handoff(self):
        start, delay = BASE + 5.0, 25.0  # place 0 polls at BASE + 30.0
        queue_reads = lambda opened: [os.fspath(c.args[0]) for c in opened.call_args_list
                                      if os.fspath(c.args[0]) == str(self.queue)]

        # Confirmed promotion on entry returns without sleeping, billing handoff wait.
        run_id, _ = self.pair("handoff-ok", BASE)
        self.write_queue(start, [run_id, "20990101-0002-acme-b"])
        clock, heads = FakeClock(start, FakeClock.advance), []
        with patch("builtins.open", wraps=open) as opened, \
                patch.object(waiter, "_promoted", wraps=waiter._promoted) as promoted:
            execs = self.run_waiter(run_id, 30.0, clock, began=BASE, since=start - 1.5, version="oldrev",
                                    head_fn=lambda _: heads.append(clock.mono) or "newrev")
        self.assertEqual((clock.mono, clock.sleeps, heads, promoted.call_count, len(queue_reads(opened))),
                         (start, [], [], 1, 2))
        self.assertAlmostEqual(history.get(run_id)["slot_wait_seconds"], 1.5, places=6)
        self.assertEqual(execs, [(LAUNCH[0], list(LAUNCH), f"{BASE} {start}")])

        # Busy history on immediate return still preserves the uncounted cursor.
        run_id, _ = self.pair("handoff-busy-db", BASE)
        self.write_queue(start, [run_id])
        clock = FakeClock(start, FakeClock.advance)
        with waiter.writing(self.db):
            execs = self.run_waiter(run_id, 30.0, clock, began=BASE, since=start - 1.5)
        self.assertEqual((clock.sleeps, execs[0][2], history.get(run_id)["slot_wait_seconds"]),
                         ([], f"{BASE} {start - 1.5}", 0.0))

        # Behind on entry makes no extra confirmation read.
        run_id, line = self.pair("handoff-behind", BASE)
        behind_start = BASE + 12.0  # offset 15.0 -> 3.0s left, under one probe step
        self.write_queue(behind_start, line)
        clock, heads = FakeClock(behind_start, lambda c, s: (c.advance(s), self.write_queue(c.wall, line))), []
        with patch("builtins.open", wraps=open) as opened, \
                patch.object(waiter, "_promoted", wraps=waiter._promoted) as promoted:
            self.run_waiter(run_id, 30.0, clock, began=BASE, since=behind_start, version="oldrev",
                            head_fn=lambda _: heads.append(clock.mono) or "newrev")
        self.assertEqual((clock.sleeps, heads, promoted.call_count, len(queue_reads(opened))),
                         ([3.0], [behind_start + 3.0], 0, 2))

        # Stale or ambiguous snapshots at place 0 fall back to the ordinary delay and wake path.
        stale_or_ambiguous = (
            ("stale", lambda r: json.dumps({"at": start - 30.0, "queue": [r]}), True),
            ("future", lambda r: json.dumps({"at": start + 0.5, "queue": [r]}), True),
            ("repeated-queue", lambda r: f'{{"at": {start}, "queue": ["ahead", "{r}"], "queue": ["{r}"]}}', True),
            ("duplicate-ids", lambda r: json.dumps({"at": start, "queue": [r, r]}), False),
            ("nan-hint", lambda r: f'{{"at": {start}, "queue": ["{r}"], "took": [NaN]}}', True),
            ("empty-id", lambda r: json.dumps({"at": start, "queue": [r, ""]}), True),
        )
        for name, raw, wakes_at_poll in stale_or_ambiguous:
            with self.subTest(entry=name):
                run_id, _ = self.pair(f"handoff-{name}", start)
                self.queue.write_text(raw(run_id), encoding="utf-8")
                heads = []
                clock = FakeClock(start, FakeClock.advance)
                with patch("builtins.open", wraps=open) as opened:
                    execs = self.run_waiter(run_id, 30.0, clock, began=start, since=start,
                                            version="" if wakes_at_poll else "oldrev",
                                            head_fn=lambda _: heads.append(clock.mono) or "newrev")
                self.assertEqual((clock.mono, clock.sleeps, heads, len(queue_reads(opened)),
                                  history.get(run_id)["slot_wait_seconds"], execs[0][2]),
                                 (start + delay, [delay], [] if wakes_at_poll else [start + delay],
                                  3, delay, f"{start} {start + delay}"))

        # Line changed between _schedule and _promoted keeps the ordinary delay and wake path.
        def replace_queue(at, line):
            tmp = self.root / ".slots.queue.next"
            tmp.write_text(json.dumps({"at": at, "queue": line}), encoding="utf-8")
            tmp.replace(self.queue)

        for name, change, wakes_at_poll in (
                ("moved-behind", lambda r: replace_queue(start, ["20990101-0000-acme-a", r]), False),
                ("absent", lambda r: replace_queue(start, ["20990101-0000-acme-a"]), True),
                ("missing", lambda r: self.queue.unlink(), True)):
            with self.subTest(changed=name):
                run_id, _ = self.pair(f"handoff-{name}", start)
                self.write_queue(start, [run_id])
                heads, seen, real_open = [], [0], open

                def shift_after_schedule(path, *a, fn=change, r=run_id, **kw):
                    is_queue = os.fspath(path) == str(self.queue)
                    if is_queue:
                        seen[0] += 1
                    file = real_open(path, *a, **kw)
                    if is_queue and seen[0] == 1:
                        fn(r)
                    return file

                clock = FakeClock(start, FakeClock.advance)
                with patch("builtins.open", side_effect=shift_after_schedule):
                    execs = self.run_waiter(run_id, 30.0, clock, began=start, since=start,
                                            version="" if wakes_at_poll else "oldrev",
                                            head_fn=lambda _: heads.append(clock.mono) or "newrev")
                self.assertEqual((clock.mono, clock.sleeps, heads, seen[0],
                                  history.get(run_id)["slot_wait_seconds"], execs[0][2]),
                                 (start + delay, [delay], [] if wakes_at_poll else [start + delay],
                                  3, delay, f"{start} {start + delay}"))

        # Busy recovery lock defers without spinning, then keeps the ordinary staggered deadline.
        run_id, _ = self.pair("handoff-busy-lock", BASE)
        receipt = {"run_id": run_id, "state": "queued", "slot_waiting": True, "pid": os.getpid(),
                   "process_identity": {"boot": "b1", "ticks": 42}}
        (self.root / "run.json").write_text(json.dumps(receipt), encoding="utf-8")
        lock_path = self.root / ".recovery.lock"
        os.environ[waiter.SLOT_LAUNCH_ENV] = json.dumps([str(lock_path), waiter.launch_identity(receipt, run_id)])
        self.write_queue(start, [run_id])
        counts, real_count = [], waiter.count
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)

            def release_on_sleep(c, s):
                self.assertEqual((counts, history.get(run_id)["slot_wait_seconds"]), ([], 0.0))
                fcntl.flock(lock, fcntl.LOCK_UN)
                c.advance(s)
                self.write_queue(c.wall, [run_id])

            clock = FakeClock(start, release_on_sleep)
            with patch("builtins.open", wraps=open) as opened, \
                    patch.object(waiter, "_promoted", wraps=waiter._promoted) as promoted, \
                    patch.object(waiter, "count", side_effect=lambda *a: (counts.append(clock.mono), real_count(*a))[1]):
                execs = self.run_waiter(run_id, 30.0, clock, began=BASE, since=start - 1.5)
        self.assertEqual((clock.mono, clock.sleeps, counts, promoted.call_count, len(queue_reads(opened))),
                         (start + delay, [delay], [start + delay], 1, 4))
        self.assertAlmostEqual(history.get(run_id)["slot_wait_seconds"], delay + 1.5, places=6)
        self.assertEqual(execs, [(LAUNCH[0], list(LAUNCH), f"{BASE} {start + delay}")])
        self.assertNotIn(waiter.SLOT_LAUNCH_ENV, os.environ)

    def test_standalone_isolated_waiter_wakes_in_same_process(self):
        (run_id, _), report = self.pair("proc", BASE), self.root / "exec.json"
        self.write_queue(0.0, [run_id])
        probe = (f"import json, os, sys; open({str(report)!r}, 'w').write(json.dumps("
                 "{'pid': os.getpid(), 'argv': sys.argv[1:], 'wait': os.environ.get('AK_SLOT_WAIT')}))")
        proc = subprocess.Popen([sys.executable, "-I", "-S", waiter.__file__, str(self.queue), str(self.db), run_id,
                                 "0.02", str(self.root), "", sys.executable, "-I", "-S", "-c", probe, "flag", "val"],
                                env={**os.environ, waiter.SLOT_WAIT_ENV: f"{BASE} 0.0"})
        self.assertEqual(proc.wait(30), 0)
        seen = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual((seen["pid"], seen["argv"], len(seen["wait"].split())), (proc.pid, ["flag", "val"], 2))


if __name__ == "__main__":
    unittest.main()
