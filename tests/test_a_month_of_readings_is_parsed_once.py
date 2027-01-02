"""A finished day is parsed once, kept beside its `.jsonl`, re-parsed when the day changes or its
sum cannot be read, pruned with its day, and matches direct line parsing across partial hours."""

import builtins, calendar, json, os, socket, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, history, readings  # noqa: E402

H, DAY, TENTH, BASE = 3600, 86400, 360_000_000, calendar.timegm((2026, 11, 1, 0, 0, 0, 0, 0, 0))


def _row(at, who, load, cores=4, free=500, stall=None, disk=1000, dfree=400, host=None):
    return json.dumps({k: v for k, v in {"at": at, **({"home": who[0]} if isinstance(who, tuple) else {"machine": who}),
                                         "load": load, "cores": cores, "memory_mb": 1000, "free_mb": free,
                                         "memory_stall_us": stall, "disk_mb": disk, "disk_free_mb": dfree,
                                         "host_free_mb": host}.items() if v is not None})


class AMonthOfReadingsIsParsedOnce(unittest.TestCase):
    def test_one_burst_straddling_a_day_boundary_counts_once(self):
        until = BASE + 7 * DAY
        rows = [(BASE + DAY - 240, None, 30000, None), (BASE + DAY - 120, None, 20000, None),
                (BASE + DAY, None, 10000, None)]
        with patch.object(readings, "_days", return_value=[(rows, None)]):
            self.assertIsNone(readings.simulated_reserve(until, 0))
            rows.extend([(BASE + 3 * DAY - 120, None, None, 10000), (BASE + 3 * DAY, None, None, 6500)])
            self.assertEqual(readings.simulated_reserve(until, 0), (7000, 3))
            self.assertEqual(readings.simulated_reserve(until + 60, 0), (7000, 2))

    def test_the_two_independent_falls_can_straddle_the_largest_one(self):
        rows = []
        for at, amount in ((BASE + DAY, 50), (BASE + DAY + 18 * H, 110), (BASE + DAY + 36 * H, 70)):
            rows.extend([(at - 120, None, amount, None), (at, None, 0, None)])
        with patch.object(readings, "_days", return_value=[(rows, None)]):
            self.assertEqual(readings.simulated_reserve(BASE + 7 * DAY, 0), (100, 2))

    def test_short_peaks_use_the_later_samples_day_and_at_most_an_hour(self):
        start = BASE + 0.25
        until = start + 7 * DAY
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "STATE", Path(tmp)), \
                patch.object(socket, "gethostname", return_value="acme"):
            folder = Path(tmp) / "readings"
            folder.mkdir()
            # Placement follows the timestamps, even in a file named for an earlier day.
            path = folder / "2026-10-31.jsonl"
            rows = [(0, 0), (-H, 4500.25), (DAY - H, 6000), (DAY, 0),
                    (2 * DAY, 30000), (2 * DAY + H + 0.25, 0),
                    (3 * DAY, 30000), (3 * DAY, 0), (4 * DAY, 0), (4 * DAY + H, 0),
                    (7 * DAY - 1, 30000), (7 * DAY, 0)]
            lines = [_row(start + dt, ("acme",), 1, dfree=free) for dt, free in rows]
            lines.extend([_row(start + 4 * DAY, "acme", 1, dfree=30000),
                          _row(start + 4 * DAY, ("other",), 1, dfree=30000),
                          _row(start + 4 * DAY, ("acme",), -1, dfree=30000)])
            path.write_text("\n".join(lines))
            self.assertEqual(readings.simulated_reserve(until, 0), (9001, 3))
            self.assertEqual(readings.simulated_reserve(until, 10000), (10000, 3))
            self.assertIsNone(readings.simulated_reserve(start + DAY, 0))
            for dt in (-H, DAY - H):
                lines.append(_row(start + dt, ("acme",), 1, dfree=1e308))
            path.write_text("\n".join(lines))
            self.assertEqual(readings.simulated_reserve(until, 0), (2 * int(1e308), 3))

    def test_each_disk_has_its_own_gaps_and_last_valid_value_raw_and_packed(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "STATE", Path(tmp)), \
                patch.object(socket, "gethostname", return_value="acme"):
            folder = Path(tmp) / "readings"
            folder.mkdir()
            # Checks every two minutes, even when neither disk reported. A six-minute
            # gap is still comparable. Guest continuity cannot bridge a longer host gap.
            for d, samples in enumerate((
                    [(0, 5000, 30000), (360, 0, None), (480, 5000, 0)],
                    [(0, None, 7000), (360, None, 0)],
                    [(0, 30000, 30000), (0, 4000, False), (0, -1, 3000),
                     (360, 0, None), (360, None, 0), (360, float("inf"), -1)],
                    [(0, 30000, None), (361, 0, None)])):
                rows = [(i * 120, None, None) for i in range(1, 9)] + samples
                (folder / f"2026-11-{d + 1:02d}.jsonl").write_text("\n".join(
                    _row(BASE + d * DAY + dt, ("acme",), 1, dfree=g, host=h) for dt, g, h in rows))
            until = BASE + 7 * DAY
            self.assertEqual(readings.simulated_reserve(until, 0), (10000, 3))
            self.assertEqual(list(folder.glob("*.sum")), [])
            readings.hours("acme", until, 169, home=True)
            with patch.object(readings, "_usable", side_effect=AssertionError("reparsed packed day")):
                self.assertEqual(readings.simulated_reserve(until, 0), (10000, 3))

    def test_guest_room_tracks_the_host_without_a_false_drop_for_admission(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "STATE", Path(tmp)):
            folder = Path(tmp) / "readings"
            folder.mkdir()
            for d in range(3):
                lines = []
                for i, room in enumerate((None, 90, 0, 900, False, -1, "bad")):
                    row = json.loads(_row(BASE + d * DAY + i * H, ("acme",), 1, dfree=600))
                    if room is not None:
                        row["host_free_mb"] = room
                    lines.append(json.dumps(row))
                (folder / f"2026-11-{d + 1:02d}.jsonl").write_text("\n".join(lines) + "\n")
            # The same lines while the day is open, as it is packed, and from the saved sum.
            with patch.object(socket, "gethostname", return_value="acme"):
                for count in (7, 72, 72):
                    hours = readings.hours("acme", BASE + count * H, count, home=True)
                    self.assertEqual([h.storage_free_mb for h in hours[:7]], [600, 90, 0, 600, 600, 600, 600])
                self.assertEqual(readings.disk_hour(BASE + 3 * DAY), 0)

    def test_disk_capacity_change_is_discounted_raw_and_packed(self):
        self.assertEqual(readings.Hour._fields, ("start", "processors", "memory", "storage", "storage_free_mb"))
        until = BASE + 7 * DAY
        cases = (("changed", 3000, 6), ("same", 30000, 7), ("legacy", 30000, 7),
                 ("legacy_then_known", 30000, 7), ("zero_free", 3000, 6))
        for mode, want, days in cases:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(config, "STATE", Path(tmp)), patch.object(socket, "gethostname", return_value="acme"):
                folder = Path(tmp) / "readings"
                folder.mkdir()
                rows = []
                for day in range(7):
                    for j in (0, 1):
                        before = (day, j) < (5, 1)
                        if mode == "legacy" or (mode == "legacy_then_known" and before):
                            capacity = None
                        elif mode in ("same", "legacy_then_known") or before:
                            capacity = 100000
                        else:
                            capacity = 50000
                        if mode == "zero_free" and not before:
                            free = 0 if j else 3000
                        else:
                            free = (89000 if before else 21000) - j * (30000 if day == 2 else 3000)
                        rows.append(_row(BASE + day * DAY + H + (j * 120 - 60), ("acme",), 1, disk=capacity, dfree=free))
                path = folder / "2026-11-01.jsonl"
                path.write_text("\n".join(rows) + "\n")
                # An old-version sum with a matching stat stamp is invalidated and rebuilt from JSONL.
                old_hdr = json.dumps({"s": readings._STAMP(path.stat()), "n": 0, "m": {}}).encode()
                (sum_path := folder / "2026-11-01.sum").write_bytes(readings._HEAD.pack(b"AKRD0003", len(old_hdr)) + old_hdr)
                self.assertEqual(readings.simulated_reserve(until, 0), (2 * want, days))
                actual = readings.disk_hour(until)
                self.assertEqual((actual, type(actual)), (want, int))
                self.assertEqual(sum_path.read_bytes()[:8], readings._MAGIC)
                with patch.object(readings, "_usable", side_effect=AssertionError("reparsed packed day")):
                    self.assertEqual(readings.simulated_reserve(until, 0), (2 * want, days))
                    packed = readings.disk_hour(until)
                    self.assertEqual((packed, type(packed)), (want, int))

    def test_disk_change_back_never_reconnects_while_backing_still_counts(self):
        until = BASE + 7 * DAY
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "STATE", Path(tmp)), \
                patch.object(socket, "gethostname", return_value="acme"):
            folder = Path(tmp) / "readings"
            folder.mkdir()
            rows = []
            for day in (0, 2, 3, 4):
                fall = 30000 if day == 2 else 3000
                rows.append(_row(BASE + day * DAY + H - 60, ("acme",), 1, disk=100000, dfree=89000))
                rows.append(_row(BASE + day * DAY + H + 60, ("acme",), 1, disk=100000, dfree=89000 - fall))
            # Invalid disk_mb values do not break comparability on an unchanged disk.
            for dt, cap, free in ((-60, 100000, 89000), (60, 0, 88000), (180, "bad", 87000),
                                  (300, False, 86500), (420, 100000, 86000)):
                rows.append(_row(BASE + DAY + H + dt, ("acme",), 1, disk=cap, dfree=free))
            # Change 100000 -> 50000 -> 100000 across adjacent hours and a short window, with a backing fall.
            for dt, cap, free, host in ((-60, 100000, 89000, 30000), (60, 50000, 20000, 18000),
                                        (180, 100000, 10000, 18000)):
                rows.append(_row(BASE + 5 * DAY + H + dt, ("acme",), 1, disk=cap, dfree=free, host=host))
            # Change back through a reading with valid disk_mb but missing disk_free_mb still separates the series.
            for dt, cap, free in ((-60, 100000, 89000), (60, 50000, None), (180, 100000, 10000)):
                rows.append(_row(BASE + 6 * DAY + H + dt, ("acme",), 1, disk=cap, dfree=free))
            (folder / "2026-11-01.jsonl").write_text("\n".join(rows) + "\n")
            self.assertEqual(readings.simulated_reserve(until, 0), (24000, 6))
            self.assertEqual(readings.disk_hour(until), 3000)
            with patch.object(readings, "_usable", side_effect=AssertionError("reparsed packed day")):
                self.assertEqual(readings.simulated_reserve(until, 0), (24000, 6))
                self.assertEqual(readings.disk_hour(until), 3000)
                day5 = readings.hours("acme", until, 169, home=True)[1 + 5 * 24:3 + 5 * 24]
                self.assertEqual([h.storage_free_mb for h in day5], [30000, 10000])

    def test_month_cached_invalidated_recovered_and_pruned(self):
        with tempfile.TemporaryDirectory(prefix="ak-month-") as tmp, patch.object(config, "HOME", Path(tmp)), patch.object(socket, "gethostname", return_value="acme-home"):
            folder = Path(tmp) / "state/readings"
            folder.mkdir(parents=True)
            names = [time.strftime("%Y-%m-%d", time.gmtime(BASE + d * DAY)) for d in range(31)]
            for d, name in enumerate(names):
                ds = BASE + d * DAY
                (folder / f"{name}.jsonl").write_text("\n".join(
                    _row(ds + h * H + 900, who, 1.0 + (h % 5), stall=(d * 24 + h) * 20_000_000, dfree=600 - d * 10 - h)
                    for h in range(12 if d == 30 else 24) for who in (("acme-home",), "acme-a", "acme-b")) + "\n")
            until, today, opened, real_open = BASE + 30 * DAY + 12 * H, f"{names[30]}.jsonl", [], builtins.open
            def spy(path, *a, **kw):
                if str(path).endswith(".jsonl") and (not a or "r" in a[0]):
                    opened.append(Path(path).name)
                return real_open(path, *a, **kw)
            no_clock = AssertionError("readings.hours must not read the clock")
            with (patch.object(builtins, "open", spy), patch.object(readings.time, "time", side_effect=no_clock),
                  patch.object(readings.time, "monotonic", side_effect=no_clock), patch.object(readings.time, "gmtime", side_effect=no_clock)):
                first = readings.hours("acme-a", until, 720, home=False)
                self.assertEqual((len(opened), (folder / f"{names[30]}.sum").exists(), len(list(folder.glob("*.sum")))), (31, False, 30))
                opened.clear()
                self.assertEqual((readings.hours("acme-a", until, 720, home=False), len(readings.hours("acme-home", until, 720, home=True)), opened),
                                 (first, 720, [today, today]))
                changed = folder / f"{names[15]}.jsonl"
                with real_open(changed, "a") as f:
                    f.write(_row(BASE + 15 * DAY + 1800, "acme-a", 16.0, dfree=50) + "\n")
                opened.clear()
                after = readings.hours("acme-a", until, 720, home=False)
                self.assertEqual((opened, after != first), ([changed.name, today], True))
                opened.clear()
                self.assertEqual((readings.hours("acme-a", until, 720, home=False), opened), (after, [today]))
                bad = [folder / f"{names[i]}.sum" for i in range(4)]
                bad[0].write_bytes(b"corrupt")
                bad[1].write_bytes(bad[1].read_bytes()[:-5])
                raw = bad[2].read_bytes()
                bad[2].write_bytes(raw[:len(raw) // 2] + bytes([raw[len(raw) // 2] ^ 0xFF]) + raw[len(raw) // 2 + 1:])
                bad[3].unlink()
                bad[3].mkdir()
                fds, _ = len(os.listdir("/dev/fd")), opened.clear()
                self.assertEqual((readings.hours("acme-a", until, 720, home=False), len(os.listdir("/dev/fd")), sorted(opened)),
                                 (after, fds, sorted([*(p.with_suffix(".jsonl").name for p in bad), today])))
                bad[3].rmdir()
            (keep_other := folder / f"{names[0]}.jsonl.bak").write_text("keep\n")
            readings.keep(BASE + history.READINGS_KEPT_FOR + 2 * DAY, {"acme-a": {"cores": 4, "load": 1.0, "memory_mb": 1000, "free_mb": 500, "disk_free_mb": 500}})
            self.assertEqual(((folder / f"{names[0]}.jsonl").exists(), (folder / f"{names[0]}.sum").exists(),
                              (folder / f"{names[20]}.sum").exists(), keep_other.exists()), (False, False, True, True))

    def test_matches_direct_lines_across_days_and_partial_hour_windows(self):
        with tempfile.TemporaryDirectory(prefix="ak-equiv-") as tmp, patch.object(config, "HOME", Path(tmp)):
            folder = Path(tmp) / "state/readings"
            folder.mkdir(parents=True)
            just_over = ((188, 188.01), (189, 188.94), (190, 190.15), (191, 190.80), (192, 192.15), (193, 192.94), (194, 194.01))
            for d in range(4):
                ds = BASE + d * DAY
                lines = [_row(ds + m * 60 + 17.5, "acme-a", (m % 7) * 0.9, free=100 + (m % 800),
                              stall=None if (d == 1 and m == 120) else (10_000 if d == 2 and m == 60 else (d * 96 + m // 15) * (TENTH // 4)),
                              disk=None if d == 0 else 2000, dfree=1500 - d * 100 - m) for m in range(0, 24 * 60, 15)]
                if d == 1:
                    lines += [_row(ds + 10 * H + 300 * i, "acme-b", ld, cores=c) for i, (c, ld) in enumerate(just_over)] + [
                        _row(ds + 11 * H + 300 * i, "acme-b", ld, cores=4) for i, ld in enumerate((3.6, 4.4))]
                (folder / f"{time.strftime('%Y-%m-%d', time.gmtime(ds))}.jsonl").write_text("\n".join(lines) + "\n")
            queries = (("acme-a", BASE + 3 * DAY + 13 * H + 1050, 72), ("acme-a", BASE + 3 * DAY + 5 * H + 2595, 50), ("acme-b", BASE + 2 * DAY, 24))
            with patch.object(readings, "_write_sum", lambda *_a: None):
                direct = [readings.hours(n, u, c, home=False) for n, u, c in queries]
            self.assertEqual(list(folder.glob("*.sum")), [])
            for (n, u, c), exp in zip(queries, direct):
                readings.hours(n, u, c, home=False)
                for got, want in zip(readings.hours(n, u, c, home=False), exp):
                    self.assertEqual((got.start, got.storage_free_mb), (want.start, want.storage_free_mb))
                    for gv, wv in ((got.processors, want.processors), (got.memory, want.memory), (got.storage, want.storage)):
                        self.assertIsNone(gv) if wv is None else self.assertAlmostEqual(gv, wv, places=12)


if __name__ == "__main__":
    unittest.main()
