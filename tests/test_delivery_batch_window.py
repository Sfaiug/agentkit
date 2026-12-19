"""A line's frozen holds and checks replay what waiting at one ready count saved, from completed
waits alone."""

import inspect
import json
from pathlib import Path
import random
import statistics
import subprocess
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import batch_replay

M = 60
NOW = 2_000_000_000
T = NOW - 86400


def hold(at, *names, until=None, landed=()):
    finished = at if until is None else until
    return "hold", json.dumps([*landed, *names]), len(names), at, finished, None


def check(at, *names, took=20 * M, outcome="pass", landed=()):
    return "check", json.dumps([*landed, *names]), len(names), at, at + took, outcome


OPEN = check(T, "earlier")
ALONE = [OPEN, hold(T + 30 * M, "a"), check(T + 32 * M, "a")]


def estimate(rows, ready=1, now=NOW):
    return batch_replay.estimate(rows, ready, now)


class BatchWindow(unittest.TestCase):
    def test_the_replay_loads_nothing_else_of_agentkit(self):
        # The rest of agentkit reads the checkout and the home as it loads.
        self.assertEqual({name for name in sys.modules if name.startswith("agentkit")},
                         {"agentkit", "agentkit.batch_replay"})

    def test_one_arrival_two_minutes_into_a_twenty_minute_suite_saves_sixteen_minutes(self):
        joined = [OPEN, hold(T + 30 * M, "a"), hold(T + 32 * M, "a", "b"),
                  check(T + 32 * M, "a", "b")]
        self.assertEqual(estimate(joined), {
            "sample_size": 1, "typical_check_seconds": 20 * M, "gross_saved_seconds": 16 * M,
            "spread_seconds": None, "median_wait_seconds": 2 * M, "joined": 1,
            "failed_batches": 0})
        self.assertEqual(estimate(ALONE)["gross_saved_seconds"], -2 * M)
        both = estimate([*joined, hold(T + 60 * M, "c"), check(T + 62 * M, "c")])
        self.assertEqual((both["sample_size"], both["gross_saved_seconds"], both["joined"]),
                         (2, 7 * M, 1))
        self.assertAlmostEqual(both["spread_seconds"], statistics.stdev([16 * M, -2 * M]))

    def test_each_ready_count_waits_from_its_own_earliest_hold(self):
        # A landed run ahead of the batch is no member of it; the one-change wait before the
        # second change arrived is no part of the two-change wait.
        rows = [OPEN, hold(T + 30 * M, "a", landed=["x"]), hold(T + 35 * M, "a", "b", landed=["x"]),
                check(T + 40 * M, "a", "b", "c", landed=["x"])]
        self.assertEqual([(result["median_wait_seconds"], result["gross_saved_seconds"])
                          for result in (estimate(rows, 1), estimate(rows, 2))],
                         [(10 * M, 2 * 10 * M - 10 * M), (5 * M, 15 * M - 2 * 5 * M)])
        self.assertIsNone(estimate(rows, 3))

    def test_repeated_polls_of_a_batch_wait_from_the_first(self):
        rows = [OPEN, hold(T + 30 * M, "a", until=T + 31 * M),
                hold(T + 32 * M, "a", until=T + 33 * M), check(T + 34 * M, "a")]
        self.assertEqual(estimate(rows)["median_wait_seconds"], 4 * M)

    def test_holds_before_the_first_check_have_no_known_start(self):
        self.assertIsNone(estimate(ALONE[1:]))
        self.assertEqual(estimate(ALONE)["sample_size"], 1)

    def test_times_out_of_order_drop_their_interval_alone(self):
        after = [hold(T + 90 * M, "z"), check(T + 93 * M, "z")]
        for interval in (
                [hold(T + 18 * M, "a"), check(T + 32 * M, "a")],    # before the opening check ended
                [hold(T + 30 * M, "a", until=T + 33 * M), check(T + 32 * M, "a")],
                [hold(T + 30 * M, "a"), check(T + 25 * M, "a")]):
            with self.subTest(interval=interval):
                result = estimate([OPEN, *interval, *after])
                self.assertEqual((result["sample_size"], result["median_wait_seconds"]), (1, 3 * M))
        # A check that ended before it began bounds neither the wait before it nor the one after.
        self.assertIsNone(estimate([OPEN, hold(T + 30 * M, "a"), check(T + 32 * M, "a", took=-M),
                                    *after]))

    def test_a_batch_that_is_no_growing_prefix_drops_its_interval(self):
        for interval in (
                [hold(T + 30 * M, "a", "b"), hold(T + 31 * M, "a"), check(T + 32 * M, "a", "b")],
                [hold(T + 30 * M, "a"), hold(T + 31 * M, "b", "a"), check(T + 32 * M, "b", "a")],
                [hold(T + 30 * M, "a"), check(T + 32 * M, "b")]):
            with self.subTest(interval=interval):
                self.assertIsNone(estimate([OPEN, *interval]))

    def test_members_other_than_distinct_run_directory_names_count_for_nothing(self):
        measured = [check(T, "earlier", took=10 * M), hold(T + 30 * M, "a", "b"),
                    check(T + 32 * M, "a", "b", took=30 * M)]
        self.assertEqual(estimate(measured, 2)["typical_check_seconds"], 20 * M)
        for members, size in (
                ('["a", "b"', 2), ('"ab"', 2), ('{"a": 1, "b": 2}', 2), (None, 2),
                ("[" * 10**5, 2), ('["a", "a"]', 2), ('["a", ""]', 2), ('["a", 3]', 2),
                ('["a", ".."]', 2), ('["a", "x/b"]', 2), ('["a", "b\\u0000"]', 2),
                ('["a", "b"]', 3), ('["a", "b"]', 0), ('["a", "b"]', "2")):
            for at in (1, 2):   # the hold, then the closing check
                rows = list(measured)
                rows[at] = rows[at][0], members, size, *rows[at][3:]
                with self.subTest(members=members and members[:20], size=size, at=at):
                    self.assertIsNone(estimate(rows, 2))
            # Nor does it time the suite.
            later = "check", members, size, T + 70 * M, T + 130 * M, "pass"
            self.assertEqual(estimate([*measured, later], 2)["typical_check_seconds"], 20 * M)

    def test_only_the_last_two_weeks_count(self):
        finished = T + 52 * M
        self.assertEqual(estimate(ALONE, now=finished)["sample_size"], 1)
        self.assertIsNone(estimate(ALONE, now=finished - 1))
        self.assertEqual(estimate(ALONE, now=T + batch_replay.WINDOW)["sample_size"], 1)
        self.assertIsNone(estimate(ALONE, now=T + batch_replay.WINDOW + 1))

    def test_only_the_last_rows_count_unreadable_ones_too(self):
        unreadable = "check", None, None, None, None, None
        rows = ALONE + [unreadable] * (batch_replay.LIMIT - len(ALONE))
        self.assertEqual(estimate(rows)["sample_size"], 1)
        self.assertIsNone(estimate([*rows, unreadable]))

    def test_a_failed_batch_counts_and_an_interrupted_one_does_not(self):
        failed = [OPEN, hold(T + 30 * M, "a"), check(T + 32 * M, "a", took=5 * M, outcome="fail")]
        result = estimate(failed)
        self.assertEqual((result["failed_batches"], result["typical_check_seconds"]), (1, 20 * M))
        # Without a passing check to measure the suite by, the saving is unknown.
        self.assertIsNone(estimate([check(T, "earlier", outcome="fail"), *failed[1:]]))
        for outcome in (None, "short", "over"):
            with self.subTest(outcome=outcome):
                ended = [OPEN, hold(T + 30 * M, "a"), check(T + 32 * M, "a", outcome=outcome)]
                self.assertIsNone(estimate(ended))
                # It still closes its interval and opens the next.
                result = estimate([*ended, hold(T + 60 * M, "b"), check(T + 61 * M, "b")])
                self.assertEqual((result["sample_size"], result["median_wait_seconds"]), (1, M))


def _sha(n, width=40):
    return f"{n:0{width}x}"


def _ref_next_check(events, now, max_lag):
    """Simple independent reference for valid event sequences."""
    backlog, seen, active, held = [], set(), None, False
    for kind, commit, ts in events:
        if kind == "arrive":
            assert commit not in seen
            seen.add(commit)
            backlog.append((commit, ts))
        elif kind == "start":
            assert active is None and backlog and backlog[-1][0] == commit
            active = commit
        elif kind == "pass":
            assert active == commit
            backlog = backlog[next(i for i, (c, _) in enumerate(backlog) if c == commit) + 1:]
            active = None
        elif kind == "fail":
            assert active == commit
            active, held = None, True
        elif kind == "miss":
            assert commit in seen
            held = True
    if not backlog:
        return (None, None, held)
    oldest = min(ts for _, ts in backlog)
    return (backlog[-1][0] if active is None else None, oldest, held or (now - oldest >= max_lag))


class VerificationQueue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agentkit import verification_queue
        cls.nc = staticmethod(verification_queue.next_check)

    def test_snapshot_types_rejected_without_inspection_or_invocation(self):
        loaded = subprocess.check_output(
            [sys.executable, "-c",
             "import sys; import agentkit.verification_queue; "
             "print(','.join(sorted(m for m in sys.modules if m.startswith('agentkit'))))"],
            cwd=REPO, text=True).strip()
        self.assertEqual(loaded, "agentkit,agentkit.verification_queue")
        a, touched = _sha(1), []
        sig = inspect.signature(self.nc)
        self.assertEqual([(p.name, p.default) for p in sig.parameters.values()],
                         [(n, inspect.Parameter.empty) for n in ("events", "now", "max_lag")])

        def mark(name):
            touched.append(name)
            raise AssertionError(f"touched {name}")

        BadList = type("BadList", (list,), {m: lambda s, *a, m=m: mark(f"list.{m}")
                                            for m in ("__iter__", "__len__", "__bool__")})
        BadTuple = type("BadTuple", (tuple,), {m: lambda s, *a, m=m: mark(f"tuple.{m}")
                                               for m in ("__iter__", "__len__", "__getitem__")})
        BadStr = type("BadStr", (str,), {m: lambda s, *a, m=m: mark(f"str.{m}")
                                         for m in ("__eq__", "__hash__", "__len__")})
        BadInt = type("BadInt", (int,), {m: lambda s, *a, m=m: mark(f"int.{m}")
                                         for m in ("__gt__", "__lt__", "__float__")})
        BadFloat = type("BadFloat", (float,), {m: lambda s, *a, m=m: mark(f"float.{m}")
                                               for m in ("__gt__", "__lt__")})
        gen = (touched.append("gen") or ("arrive", a, 1) for _ in range(1))
        cases = [
            (gen, 2, 5), (BadList([("arrive", a, 1)]), 2, 5), ((("arrive", a, 1),), 2, 5),
            (None, 2, 5), ([BadTuple(("arrive", a, 1))], 2, 5), ([["arrive", a, 1]], 2, 5),
            ([(touched.append("item") or x for x in range(1))], 2, 5),
            ([("arrive", a)], 2, 5), ([("arrive", a, 1, 2)], 2, 5),
            ([(BadStr("arrive"), a, 1)], 2, 5), ([("arrive", BadStr(a), 1)], 2, 5),
            ([("arrive", a, BadInt(1))], 2, 5), ([("arrive", a, BadFloat(1.0))], 2, 5),
            ([("arrive", a, True)], 2, 5), ([], BadInt(2), 5), ([], BadFloat(2.0), 5),
            ([], True, 5), ([], 2, BadInt(5)), ([], 2, BadFloat(5.0)), ([], 2, True),
        ]
        for events, now, lag in cases:
            self.assertEqual(self.nc(events, now, lag), (None, None, True))
        self.assertEqual(touched, [])

    def test_rules_edge_cases_widths_precision_and_no_truncation(self):
        nc = self.nc
        a, b, c, a64, b64 = _sha(1), _sha(2), _sha(3), _sha(1, 64), _sha(2, 64)
        self.assertEqual(nc([], 10, 5), (None, None, False))
        self.assertEqual(nc([], 0.5, 0.25), (None, None, False))
        sha256_run = [("arrive", a64, 1.5), ("start", a64, 1.5), ("arrive", b64, 2.0),
                      ("pass", a64, 2.5)]
        self.assertEqual(nc(sha256_run, 3.0, 1.0), (b64, 2.0, True))
        self.assertEqual(nc(sha256_run, 2.9, 1.0), (b64, 2.0, False))
        # Exact age arithmetic without float cancellation or int-to-float overflow.
        self.assertEqual(nc([("arrive", a, 1.0)], 10**20, 10**20), (a, 1.0, False))
        self.assertEqual(nc([("arrive", a, 1.0)], 10**400, 10), (a, 1.0, True))
        # Pass never certifies earlier commits; a later miss on one holds through later passes.
        self.assertEqual(nc([("arrive", a, 1), ("arrive", b, 2), ("start", b, 3), ("pass", b, 4),
                             ("miss", a, 5), ("arrive", c, 6), ("start", c, 7), ("pass", c, 8)],
                            9, 10), (None, None, True))
        # Fail keeps all debt and allows retrying the tip; pass clears debt while hold stays.
        failed = [("arrive", a, 5), ("start", a, 6), ("fail", a, 7)]
        self.assertEqual(nc(failed, 8, 10), (a, 5, True))
        self.assertEqual(nc(failed + [("start", a, 8), ("pass", a, 9)], 10, 10), (None, None, True))
        # Long snapshots are never silently truncated.
        long_events = [("arrive", _sha(1), 1), ("start", _sha(1), 2), ("fail", _sha(1), 3)] + [
            ("arrive", _sha(i), i + 2) for i in range(2, 600)]
        self.assertEqual(nc(long_events, 700, 1000), (_sha(599), 1, True))

    def test_malformed_out_of_order_and_invalid_transitions_fail_closed(self):
        nc = self.nc
        a, b = _sha(1), _sha(2)
        bad = [
            ([], 0, 5), ([], -0.0, 5), ([], -1, 5), ([], float("nan"), 5), ([], float("inf"), 5),
            ([], 5, 0), ([], 5, -1), ([], 5, float("nan")), ([], 5, float("inf")),
            ([("arrive", a, 0)], 5, 5), ([("arrive", a, -1)], 5, 5),
            ([("arrive", a, float("nan"))], 5, 5), ([("arrive", a, float("inf"))], 5, 5),
            ([("arrive", a, 6)], 5, 5), ([("arrive", a, 3), ("arrive", b, 2)], 5, 5),
            ([("arrive", "0" * 40, 1)], 5, 5), ([("arrive", "0" * 64, 1)], 5, 5),
            ([("arrive", "A" * 40, 1)], 5, 5), ([("arrive", "g" * 40, 1)], 5, 5),
            ([("arrive", "a" * 39, 1)], 5, 5), ([("arrive", "a" * 41, 1)], 5, 5),
            ([("arrive", "a" * 40 + "\n", 1)], 5, 5),
            ([("arrive", a, 1), ("arrive", _sha(2, 64), 2)], 5, 5),
            ([("unknown", a, 1)], 5, 5), ([("ARRIVE", a, 1)], 5, 5),
            ([("arrive", a, 1), ("arrive", a, 2)], 5, 5),
            ([("arrive", a, 1), ("start", a, 2), ("pass", a, 3), ("arrive", a, 4)], 5, 5),
            ([("start", a, 1)], 5, 5),
            ([("arrive", a, 1), ("arrive", b, 2), ("start", a, 3)], 5, 5),
            ([("arrive", a, 1), ("start", a, 2), ("arrive", b, 3), ("start", b, 4)], 5, 5),
            ([("arrive", a, 1), ("start", a, 2), ("arrive", b, 3), ("fail", a, 4),
              ("start", a, 5)], 5, 5),
            ([("pass", a, 1)], 5, 5), ([("fail", a, 1)], 5, 5),
            ([("arrive", a, 1), ("pass", a, 2)], 5, 5), ([("arrive", a, 1), ("fail", a, 2)], 5, 5),
            ([("arrive", a, 1), ("start", a, 2), ("pass", a, 3), ("pass", a, 4)], 5, 5),
            ([("arrive", a, 1), ("start", a, 2), ("arrive", b, 3), ("fail", b, 4)], 5, 5),
            ([("miss", a, 1)], 5, 5), ([("miss", a, 1), ("arrive", a, 2)], 5, 5),
        ]
        for events, now, lag in bad:
            with self.subTest(events=events, now=now, lag=lag):
                self.assertEqual(nc(events, now, lag), (None, None, True))

    def test_interleavings_match_independent_reference(self):
        nc = self.nc
        commits, checked = [_sha(i) for i in range(1, 4)], 0

        def walk(trace, next_idx, backlog, seen, active, ts):
            nonlocal checked
            for lag in (1, 3):
                for now in (ts, ts + 2):
                    self.assertEqual(nc(trace, now, lag), _ref_next_check(trace, now, lag))
                    checked += 1
            if len(trace) == 5:
                return
            if next_idx < len(commits):
                c = commits[next_idx]
                for step in (0, 1):
                    walk(trace + [("arrive", c, ts + step)], next_idx + 1,
                         backlog + [(c, ts + step)], seen | {c}, active, ts + step)
            if active is None and backlog:
                tip = backlog[-1][0]
                walk(trace + [("start", tip, ts + 1)], next_idx, backlog, seen, tip, ts + 1)
            if active is not None:
                idx = next(i for i, (c, _) in enumerate(backlog) if c == active)
                walk(trace + [("pass", active, ts + 1)], next_idx, backlog[idx + 1:], seen, None, ts + 1)
                walk(trace + [("fail", active, ts + 1)], next_idx, backlog, seen, None, ts + 1)
            if seen:
                target = commits[0] if commits[0] in seen else next(iter(seen))
                walk(trace + [("miss", target, ts)], next_idx, backlog, seen, active, ts)

        walk([], 0, [], set(), None, 1)
        self.assertGreater(checked, 1000)

        rng = random.Random(0)
        for trial in range(40):
            trace, backlog, seen, active, ts, seq = [], [], set(), None, 1, 1
            for _ in range(20):
                choices = ["arrive"] + (["start", "delay"] if active is None and backlog else [])
                choices += (["pass", "fail"] if active is not None else []) + (["miss"] if seen else [])
                action = rng.choice(choices)
                ts += rng.choice((0, 1, 2))
                if action == "delay":
                    continue
                if action == "arrive":
                    c, seq = _sha(trial * 100 + seq), seq + 1
                    trace.append(("arrive", c, ts))
                    seen.add(c)
                    backlog.append((c, ts))
                elif action == "start":
                    active = backlog[-1][0]
                    trace.append(("start", active, ts))
                elif action == "pass":
                    trace.append(("pass", active, ts))
                    backlog = backlog[next(i for i, (c, _) in enumerate(backlog) if c == active) + 1:]
                    active = None
                elif action == "fail":
                    trace.append(("fail", active, ts))
                    active = None
                elif action == "miss":
                    trace.append(("miss", rng.choice(sorted(seen)), ts))
                now = ts + rng.choice((0, 3, 10))
                self.assertEqual(nc(trace, now, 5), _ref_next_check(trace, now, 5))
            self.assertEqual(nc(trace + [("miss", _sha(999999), ts + 1)], ts + 2, 5),
                             (None, None, True))
            if active is None and len(backlog) >= 2:
                self.assertEqual(nc(trace + [("start", backlog[0][0], ts + 1)], ts + 2, 5),
                                 (None, None, True))


def _row(tip, noticed, target="origin/main"):
    return {"target": target, "tip": tip, "noticed": noticed}


class Offer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agentkit import verification_queue
        cls.offer = staticmethod(verification_queue.offer)

    def poll(self, requests, previous, taken=None):
        before = json.dumps([requests, previous, taken])
        state, ticket = self.offer(requests, previous, taken)
        self.assertEqual(json.dumps([requests, previous, taken]), before)
        self.assertEqual(json.loads(json.dumps(state, allow_nan=False)), state)
        return state, ticket

    def test_the_earliest_wait_gets_its_newest_request_and_admission_ends_only_that(self):
        a, b, c, d = _sha(1), _sha(2), _sha(3, 64), _sha(4)
        live = {"/beta": _row(c, 2), "/acme": _row(a, 2), "/fix-api": _row(d, 3)}
        state, ticket = self.poll(live, {})
        self.assertEqual(ticket, ["/acme", "origin/main", a, 2])
        live["/acme"] = _row(b, 6)
        # A ticket the last poll never observed admits nothing, and an update keeps the wait.
        state, ticket = self.poll(live, state, ["/acme", "origin/main", b, 6])
        self.assertEqual(ticket, ["/acme", "origin/main", b, 6])
        live["/acme"] = _row(a, 9)
        state, ticket = self.poll(live, state, ticket)
        self.assertEqual(ticket, ["/beta", "origin/main", c, 2])
        state, ticket = self.poll(live, state, ticket)
        self.assertEqual(ticket, ["/fix-api", "origin/main", d, 3])
        state, ticket = self.poll(live, state, ticket)
        self.assertEqual(ticket, ["/acme", "origin/main", a, 9])
        state, ticket = self.poll(live, state, ticket)
        self.assertIsNone(ticket)
        self.assertIsNone(self.poll(live, state)[1])

    def test_a_missing_or_retargeted_request_waits_anew(self):
        a, b = _sha(1), _sha(2)
        live = {"/acme": _row(a, 1), "/beta": _row(b, 5)}
        state, ticket = self.poll(live, {})
        self.assertEqual(ticket[0], "/acme")
        moved = dict(live, **{"/acme": _row(a, 8, "origin/trunk")})
        self.assertEqual(self.poll(moved, state)[1][0], "/beta")
        state, ticket = self.poll(live, state, ticket)
        self.assertEqual(ticket[0], "/beta")
        gone = self.poll({"/beta": live["/beta"]}, state)[0]
        self.assertEqual(self.poll(live, gone)[1][0], "/acme")

    def test_malformed_rows_state_and_tickets_count_for_nothing(self):
        a, b = _sha(1), _sha(2)
        good = {"/acme": dict(_row(a, 5), shown=[1]), "/beta": _row(b, 3)}
        valid = {"/acme": ["origin/main", a, 5, 1], "/beta": ["origin/main", b, 3, 3]}
        acme = ["/acme", "origin/main", a, 5]
        self.assertEqual(self.offer(good, valid), (valid, acme))
        for row in (None, [], {"tip": a, "noticed": 5}, _row(a, 5, ""), _row(a, 5, 3),
                    _row(None, 5), _row("A" * 40, 5), _row("0" * 64, 5), _row("a" * 41, 5),
                    _row(a + "\n", 5), _row(a, 0), _row(a, -1), _row(a, True), _row(a, "5"),
                    _row(a, float("inf")), _row(a, float("nan"))):
            with self.subTest(row=row):
                self.assertEqual(self.offer(dict(good, **{"/acme": row}), valid),
                                 ({"/beta": valid["/beta"]}, ["/beta", "origin/main", b, 3]))
        for requests in (None, [("/beta", good["/beta"])], {"": good["/beta"]}, {7: good["/beta"]}):
            self.assertEqual(self.offer(requests, valid), ({}, None))
        # Without a usable record /acme waits from its own notice, behind /beta.
        for previous in (None, [], *({**valid, "/acme": record} for record in (
                None, valid["/acme"][:3], ["origin/main", a, 5, 0], ["origin/main", a, 5, "1"],
                ["origin/main", "A" * 40, 5, 1], ["origin/main", a, "5", 1]))):
            with self.subTest(previous=previous):
                self.assertEqual(self.offer(good, previous)[1][0], "/beta")
        self.assertEqual(self.offer(good, valid, acme)[1][0], "/beta")
        for taken in (acme[:3], [*acme[:3], 6], ["/beta", *acme[1:]], acme[:1] * 4):
            with self.subTest(taken=taken):
                self.assertEqual(self.offer(good, valid, taken)[1], acme)
        # Python's True equals 1, yet is no notice time.
        lone = {"/acme": _row(a, 1)}
        state, ticket = self.offer(lone, {})
        self.assertEqual(self.offer(lone, state, [*ticket[:3], True])[1], ticket)


if __name__ == "__main__":
    unittest.main()
