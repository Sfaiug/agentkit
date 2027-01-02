"""What the Machines key cannot reach of `readings.hours`: `home` lines apart from a listed
machine's of the same name, memory means, unusable lines and non-regular/unreadable files, exact
hour edges, finite running means and calendar-free placement with no clock read."""

import calendar, json, math, os, socket, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, machines, machines_page, readings, terminal  # noqa: E402

H, M, Y9999 = 3600, calendar.timegm((2026, 11, 26, 0, 0, 0, 0, 0, 0)), 253402300799


def raw(at, who, load=1.0, cores=2, memory_mb=100, free_mb=50):
    tag = {"machine": who} if isinstance(who, str) else who
    row = {"at": at, **tag, "load": load, "cores": cores, "memory_mb": memory_mb, "free_mb": free_mb}
    return (json.dumps(row) + "\n").encode()


def _no_clock(*_a, **_kw):
    raise AssertionError("readings.hours must not read the clock")


class ReadingsByTheHour(unittest.TestCase):
    def check(self, query, expected, **length):
        with (patch.object(readings.time, "time", _no_clock), patch.object(readings.time, "monotonic", _no_clock),
              patch.object(readings.time, "gmtime", _no_clock)):
            got = readings.hours(*query[:-1], home=query[-1], **length)
        self.assertEqual([h.start for h in got], [e[0] for e in expected])
        for h, (_, ep, em) in zip(got, expected):
            for val, exp in ((h.processors, ep), (h.memory, em)):
                self.assertIsNone(val) if exp is None else self.assertAlmostEqual(val, exp)

    def test_home_unusable_and_bounds(self):
        base = {"at": M + 10, "machine": "acme-bad", "load": 1, "cores": 2, "memory_mb": 100, "free_mb": 50}
        head = f'{{"at": {M + 10}, "machine": "acme-bad", "cores": 2, "memory_mb": 100, "free_mb": 50, "load": '
        bad = ({"at": True}, {"load": False}, {"cores": True}, {"memory_mb": True}, {"free_mb": False},
               {"at": -1}, {"load": -0.1}, {"cores": 0.5}, {"memory_mb": 0.5}, {"free_mb": -1}, {"free_mb": 101}, {"load": "1"})
        unusable = b"".join((b'\xff\xfe{"at": 1, "machine": "acme-bad"}\n', b"not json\n", b"[1, 2, 3]\n",
                             (json.dumps({k: v for k, v in base.items() if k != "free_mb"}) + "\n").encode(),
                             *(f"{head}{v}}}\n".encode() for v in ("NaN", "Infinity", "9" * 400)),
                             *((json.dumps({**base, **o}) + "\n").encode() for o in bad)))
        with (tempfile.TemporaryDirectory(prefix="ak-readings-hours-") as tmp,
              patch.object(config, "HOME", Path(tmp)), patch.object(socket, "gethostname", return_value="acme-home")):
            folder, locked = Path(tmp) / "state/readings", Path(tmp) / "state/readings/2026-11-24.jsonl"
            folder.parent.mkdir()
            self.check(("acme-none", M + H, 1, False), [(M, None, None)])
            self.check(("acme-none", M, 0, True), [])
            said = {"system": "Linux", "processor": "x86_64", "cores": 4, "memory_mb": 1000, "disk_free_mb": 50000, "battery": 0, "power": 1}
            for at, group in ((M - 3000, {machines.HERE: {**said, "load": 2.0, "free_mb": 500}}),
                              (M - 600, {machines.HERE: {**said, "load": 6.0, "free_mb": 300}}),
                              (M + 10, {machines.HERE: {**said, "load": 4.0, "free_mb": 200}, "acme-home": {**said, "load": 1.0, "free_mb": 800}})):
                readings.keep(at, group)
            try:
                with (folder / "2026-11-26.jsonl").open("ab") as file:
                    file.write(b"".join((
                        raw(M + 20, {"home": "acme-home", "machine": "acme-home"}, 99.0, 1, 1000, 0),
                        unusable, raw(M + 10, "acme-bad", 2.0, 4),
                        *(raw(at, "acme-edge", load, 1, 1000, 250) for at, load in (
                            (math.nextafter(float(M), -math.inf), 99.0), (float(M), 1.0), (math.nextafter(float(M + H), -math.inf), 3.0),
                            (float(M + H), 5.0), (math.nextafter(float(M + 2 * H), -math.inf), 7.0), (float(M + 2 * H), 99.0))),
                        *(raw(M + dt, "acme-big", load, 1, mem, free) for dt, load, mem, free in (
                            (10, 1e308, 1e308, 0), (20, 1e308, 1e308, 0), (H + 10, 1e308, 1000, 1000), (H + 20, 0.0, 1000, 1000))),
                        raw(0, "acme-time", 2.0, 2, 100, 25), raw(Y9999, "acme-time", 4.0, 2))))
                (folder / "acme.jsonl").write_bytes(raw(M + 20, "acme-bad", 99.0, 1))
                (folder / "2026-11-22.jsonl").mkdir()
                os.mkfifo(folder / "2026-11-23.jsonl")
                if os.geteuid() != 0:
                    locked.write_bytes(raw(M + 20, "acme-bad", 99.0, 1))
                    locked.chmod(0)
                descriptors = len(os.listdir("/dev/fd"))
                for q, exp in (
                    (("acme-home", M + H, 2, True), [(M - H, 1.0, 0.6), (M, 1.0, 0.8)]), (("acme-home", M + H, 1, False), [(M, 0.25, 0.2)]),
                    (("acme-bad", M + H, 1, False), [(M, 0.5, 0.5)]), (("acme-edge", M + 2 * H, 2, False), [(M, 2.0, 0.75), (M + H, 6.0, 0.75)]),
                    (("acme-edge", M + 2 * H - 0.5, 1, False), [(M + H - 0.5, 4.0, 0.75)]),
                    (("acme-big", M + 2 * H, 2, False), [(M, 1e308, 1.0), (M + H, 5e307, 0.0)]),
                    (("acme-time", -62135596800, 1, False), [(-62135596800 - H, None, None)]),
                    (("acme-time", H, 2, False), [(-H, None, None), (0, 1.0, 0.75)]), (("acme-time", Y9999 + 1, 1, False), [(Y9999 + 1 - H, 2.0, 0.5)]),
                ):
                    self.check(q, exp)
                self.assertEqual(len(os.listdir("/dev/fd")), descriptors)     # the directory's closed too
            finally:
                if locked.exists():
                    locked.chmod(0o600)

    def test_the_charts_stand_until_the_next_reading_as_wide_as_a_volume_leaves(self):
        here, disk = machines.HERE, 120000 * 1024
        said = dict(load=200, cores=2, memory_mb=100, free_mb=50, disk_mb=disk, disk_free_mb=disk)
        with (tempfile.TemporaryDirectory(prefix="ak-readings-charts-") as tmp,
              patch.object(config, "HOME", Path(tmp)), patch.object(terminal, "layout_width", return_value=120)):
            config.STATE.mkdir()
            for at in (M, M + 200):     # exactly on a clock tick, then across one
                readings.keep(at, {here: said})
                machine = machines.Machine(here, [[at, True]], {**said, "at": at})
                made = [(("machine", here), ("acme", *machines_page.cells(machine, None, [])))]
                drawn = []
                for now in (at + 1, at + 185, at + 285):     # the next check can run late
                    with patch.object(machines_page.time, "time", return_value=now):
                        drawn.append([terminal.plain(line, spaced=True) for line, *_ in machines_page.charts(
                            made, [], [machine], here, 0, False, 0)])
                self.assertEqual(drawn, drawn[:1] * 3)
                self.assertTrue(drawn[0][5].endswith(" 10000%"))
                mark = "▁" if terminal.utf8() else "_"
                self.assertEqual(drawn[0][-2], "  storage".ljust(109) + f"{mark} 120000 GB")
            # A larger historical disk or an outlier load fits within layout_width without crashing.
            small = dict(load=2, cores=4, memory_mb=8192, free_mb=2048, disk_mb=102400, disk_free_mb=81920)
            readings.keep(M + 20000, {here: small})
            readings.keep(M + 10000, {here: {**small, "load": 1e308, "cores": 1}})
            machine = machines.Machine(here, [[M + 20000, True]], {**small, "at": M + 20000})
            made = [(("machine", here), ("acme", *machines_page.cells(machine, None, [])))]
            with patch.object(machines_page.time, "time", return_value=M + 20001):
                plain_lines = [[terminal.plain(line, spaced=True) for line, *_ in machines_page.charts(
                    made, [], [machine], here, 1, machines_page.MOMENTS, col)] for col in range(100)]
            self.assertTrue(any(lines[-2].endswith(" 120000 GB") for lines in plain_lines))
            self.assertTrue(all(len(line) <= 120 for lines in plain_lines for line in lines))

    def test_float_edges_and_slots_of_another_length(self):
        huge_at = 10 ** 303
        with (tempfile.TemporaryDirectory(prefix="ak-readings-wait-") as tmp,
              patch.object(config, "HOME", Path(tmp)), patch.object(socket, "gethostname", return_value="acme-home")):
            folder = Path(tmp) / "state/readings"
            folder.mkdir(parents=True)
            lines = [
                # Float timestamps round-trip as float on hour edges; huge integer `at` stays finite.
                raw(M + 0.2, "acme-float-edge", 1.0, 1),
                raw(M + H + 0.2, "acme-float-edge", 2.0, 1),
                raw(M + 2 * H + 0.2, "acme-float-edge", 3.0, 1),
                raw(0, "acme-huge-at", 1.0, 4),
                raw(huge_at, "acme-huge-at", 1.0, 4),
                raw(M + 100, "acme-slot", 1.0, 4),
                raw(M + H + 1900, "acme-slot", 3.0, 4),
            ]
            (folder / "2026-11-26.jsonl").write_bytes(b"".join(lines))
            for q, exp in (
                (("acme-float-edge", M + 2 * H + 0.2, 2, False), [(M + 0.2, 1.0, 0.5), (M + H + 0.2, 2.0, 0.5)]),
                (("acme-slot", M + 2 * H, 2, False), [(M, 0.25, 0.5), (M + H, 0.75, 0.5)]),
                (("acme-huge-at", huge_at + 1, 1, False), [(huge_at + 1 - H, 0.25, 0.5)]),
            ):
                self.check(q, exp)
            self.check(("acme-slot", M + 2 * H, 1, False), [(M, 0.5, 0.5)], length=2 * H)

    def test_pointer_moving_within_a_machine_row_does_not_switch_history(self):
        from agentkit import menu
        here, other = machines.HERE, "acme-linux"
        made = [(("machine", here), (here, *[""] * 7)), (("machine", other), (other, *[""] * 7))]
        clock, moved_at, shown_seen, waits = [10.0], [10.0], [], []
        steps = iter([
            (10.0, 10.0, (None, ("machine", other), None, 0)),
            (10.25, 10.20, ("tick", ("machine", other), None, 0)),      # moved in-spot at 10.20
            (10.45, 10.20, ("tick", ("machine", other), None, 0)),      # still for 0.25s since 10.20
            (10.45, 10.20, ("back", ("machine", other), None, 0)),
        ])

        def fake_matrix_key(*_a, timeout=None, **_kw):
            waits.append(timeout)
            clock[0], moved_at[0], result = next(steps)
            return result

        def fake_charts(_made, _found, _known, shown, *_rest):
            shown_seen.append(shown)
            return [("head", machines_page.RANGE, [(1, 2, 0), (3, 4, 1), (5, 6, 2)]),
                    ("chart", machines_page.MOMENTS, [(15, 15, 0)])]

        with (patch.object(machines_page, "rows", return_value=(made, [], "", [])),
              patch.object(machines_page, "charts", side_effect=fake_charts),
              patch.object(menu, "matrix_key", side_effect=fake_matrix_key),
              patch.object(menu, "came_in_view"),
              patch.object(terminal, "pointer", return_value=terminal.Key("point", "", 5, 5)),
              patch.object(terminal, "pointer_moved", side_effect=lambda: moved_at[0]),
              patch.object(terminal, "away", return_value=False),
              patch.object(machines_page.time, "monotonic", side_effect=lambda: clock[0])):
            machines_page.show(lambda: {}, lambda _draw: "")
        self.assertEqual(shown_seen, [here, here, here, other])
        self.assertAlmostEqual(waits[1], machines_page.STAYS)
        self.assertAlmostEqual(waits[2], 0.20)


if __name__ == "__main__":
    unittest.main()
