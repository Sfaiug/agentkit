"""A suite's pieces are cut and ordered by the times the lander kept from earlier pieces.

Offline: a temporary checkout and HOME, stand-in test runs with injected times and host readings.
"""

from contextlib import nullcontext, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
import every_file
import suite_shares
from agentkit import (config, gate, helper, history, land, nightly, suite_times, task as taskfile,
                      turns, worker)

# name: (bytes, seconds it takes); by size test_big.py would fill a piece alone
FILES = {"test_slow.py": (300, 60), "test_mid_a.py": (300, 30), "test_mid_b.py": (300, 30),
         "test_big.py": (5000, 1), "test_new.py": (1000, 0.5)}


class SuitePiecesByMeasuredTime(unittest.TestCase):
    def setUp(self):
        self.sandbox = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix=".ak-test-measured-time-", dir=REPO)))
        self.root = self.sandbox / "acme"
        (self.root / "tests").mkdir(parents=True)
        (self.root / "tests/smoke.sh").write_text("#!/bin/bash\n")
        for name in suite_shares.STATIC_CHECKS:
            (self.root / "tests" / f"{name}.py").write_text("")
        for name, (size, _) in FILES.items():
            path = self.root / "tests" / name
            path.write_text('print("TESTS_RUN=1")\n#')
            path.write_text(path.read_text().ljust(size - 1, "x") + "\n")
        self.git = ["git", "-C", str(self.root)]
        subprocess.run([*self.git, "init", "-q"], check=True)
        subprocess.run([*self.git, "add", "."], check=True)
        subprocess.run([*self.git, "-c", "user.name=acme", "-c", "user.email=acme@example.com",
                        "commit", "-qm", "acme"], check=True)
        self.enterContext(patch.object(config, "HOME", self.sandbox / "home/.agentkit"))
        self.enterContext(patch.dict(os.environ, {
            "PATH": os.environ.get("PATH", os.defpath), "PYTHONDONTWRITEBYTECODE": "1"},
            clear=True))

    def piece(self, shard, times="", failing=()):
        """The files the piece starts, in order, and what it printed; those `failing` fail
        their first run."""
        starts, out = [], io.StringIO()

        def measured(_root, path, _env, **_kw):
            starts.append(path.name)
            return path.name in failing and starts.count(path.name) == 1, "TESTS_RUN=1\n", \
                FILES[path.name][1]

        record = self.sandbox / "times"
        record.write_text(times)
        # A serial pool shows start order without depending on thread scheduling.
        with patch.dict(os.environ, {"AK_SHARD": shard, "AK_TIMES": str(record)}), \
                patch.object(every_file.host, "host_readings", return_value={
                    "cpu_pressure": 0, "free_mb": 230}), \
                patch.object(every_file, "run_file", side_effect=measured), redirect_stdout(out):
            self.assertEqual(every_file.main(self.root), 0)
        return starts, out.getvalue()

    def land_check(self, scratch, ok, whole):
        """A line's check of a member whose pieces print `whole`, and hand back only its end."""
        def piece(_cmd, _limit, *, output, **_kw):
            output.write(whole.encode())
            return (0 if ok else 1), "", False

        member = {"repo": str(self.root), "waiting_on": {"line": ".merge-acme.lock", "joined": 1}}
        config.RUNS.mkdir(parents=True, exist_ok=True)
        with patch.object(gate, "gate_turn", return_value=nullcontext()), \
                patch.object(worker, "boxed", side_effect=piece), \
                patch.object(worker, "kill_marked"):
            self.assertEqual(land._check(self.sandbox, member, scratch, ["python3 tests/landing.py"],
                                         self.sandbox / "lander-acme.log",
                                         lambda _line: None)[0], ok)

    def keep_a_suite(self):
        """A suite cut by size, its two pieces' logs kept by a red and a passing landing check."""
        logs = [self.piece(f"{k}/2")[1] for k in (1, 2)]
        self.land_check(self.root, False, f"--- AK_SHARD=1/2 ---\n{logs[0]}FAIL  acme\n")
        # One piece on the suite helper: its log reaches the lander as the other's does.
        self.land_check(self.root, True, f"--- AK_SHARD=2/2 ---\n{logs[1]}"
                        "PASS  tests/test_gone.py (9.0s)\n" + "acme output\n" * turns.OUT_CAP
                        + "x" * 3 * suite_times.LINE + "PASS  tests/test_big.py (99.0s)\n")

    def test_measured_keeps_the_last_match_from_the_offset_even_in_a_partial_log(self):
        log = self.sandbox / "piece.log"
        self.assertEqual(suite_times.measured(log), {})
        before = b"PASS  earlier (1s)\n"
        log.write_bytes(before + b"PASS  file::part (2.1s)\nPASS  file::part (0s)\n"
                        b"PASS  bad (oops)\nPASS  crlf (3s)\r\nPASS  \xff (4s)\n"
                        + b"x" * suite_times.LINE + b"PASS  continuation (5s)\n"
                        b"PASS  final (6.125s)")
        self.assertEqual(suite_times.measured(log, len(before)),
                         {"file::part": 0, "\ufffd": 4, "final": 6.125})

    def test_a_pinned_case_cannot_reprice_its_file_or_parts(self):
        file, other = "tests/test_slow.py", "tests/test_big.py"
        group = file + "::group"
        part = group + "::part"
        case = part + "#case"
        log = self.sandbox / "gate.log"

        def check(only, reports):
            def piece(_cmd, _limit, *, output, only, ran, **_kw):
                if only:
                    ran.extend(only)
                for name, seconds in reports.items():
                    output.write((suite_times.passed(name, seconds) + "\n").encode())
                return 0, "", False

            timings = {}
            with patch.object(worker, "boxed", side_effect=piece), \
                    patch.object(worker, "kill_marked"):
                ok, text = gate.run_done_when(["check"], self.root, log, None, 60, shard="1/1",
                                              only=only, timings=timings)
            self.assertTrue(ok, text)
            self.assertEqual(timings["check"], (reports, 1))
            return suite_times.read(suite_times.handed(self.root))

        original = {file: 18.2, group: 10, part: 8.7}
        self.assertEqual(check(None, original), original)
        exact = {case: 0.7, part + "2": 3, other: 11}
        kept = check([case, other], {file: 0.7, group: 0.7, part: 0.7, **exact})
        self.assertEqual(kept, original | exact)
        self.assertEqual(check([part], {file: 2, part: 2}), kept | {part: 2})
        self.assertEqual(check(None, {file: 20}), kept | {part: 2, file: 20})

    def test_a_named_retry_keeps_the_other_pieces_file_time(self):
        case = "tests/test_slow.py#case"
        retried = []

        def piece(_cmd, _limit, *, env, output, only, ran, failed, **_kw):
            if env["AK_SHARD"] == "2/2":
                output.write(b"PASS  tests/test_big.py (11.4s)\n")
            elif only:
                retried.extend(only)
                ran.extend(only)
                output.write(b"PASS  tests/test_slow.py (0.7s)\n")
            elif not retried:
                failed.append(case)
                return 1, "", False
            else:
                # Even a later whole go shares this log with the restricted one.
                output.write(b"PASS  tests/test_slow.py (18.2s)\n")
            return 0, "", False

        with patch.object(gate, "derived_heavy_limit", return_value=2), \
                patch.object(worker, "boxed", side_effect=piece), \
                patch.object(worker, "kill_marked"):
            ok, text = gate.run_done_when(['check "$AK_SHARD"'], self.root,
                                          self.sandbox / "gate.log", None, 60)
        self.assertTrue(ok, text)
        self.assertEqual(retried, [case])
        self.assertEqual(suite_times.read(suite_times.handed(self.root)),
                         {"tests/test_big.py": 11.4})

    def test_a_night_fix_cannot_reprice_the_file_of_a_case_it_names(self):
        slow, big = "tests/test_slow.py", "tests/test_big.py"
        log = self.sandbox / "gate.log"
        task = nightly._write_task(self.sandbox / "acme's; app", "night-1",
                                   [f"{slow}::case", big], "check")
        night = taskfile.done_when(taskfile.parse_task(task)[1], task)

        def go(route, seconds, cmds):
            def piece(_cmd, _limit, *, output, **_kw):
                for name in (slow, big):
                    output.write((suite_times.passed(name, seconds) + "\n").encode())
                return 0, "", False

            with patch.object(worker, "boxed", side_effect=piece), \
                    patch.object(worker, "limited", side_effect=piece), \
                    patch.object(worker, "kill_marked"), \
                    patch.object(helper, "start", return_value=(Mock(alias="acme-mac"), "")), \
                    patch.object(helper, "piece"), patch.object(helper, "finish"):
                ok, text = route(cmds, self.root, log, None, 60, None, 60, None)
            self.assertTrue(ok, text)
            return suite_times.read(suite_times.handed(self.root))

        for route in (gate.run_done_when, gate.run_round):
            with self.subTest(route=route.__name__):
                self.assertEqual(go(route, 18.2, ["check"]), {slow: 18.2, big: 18.2})
                self.assertEqual(go(route, 0.7, night), {slow: 18.2, big: 0.7})
        self.assertEqual(gate.exported(["export AK_ONLY='open", "export AK_ONLY=", "check"]), set())

    def test_reported_times_need_no_landing_history(self):
        log = self.sandbox / "piece.log"
        log.write_text("PASS  tests/test_big.py (0.0s)\n")
        suite_times.keep(self.root, log)
        history.start_run("fix-api", repo=self.root.name)
        with history.check(("fix-api", None, "landing", "cedar"), "suite", 1) as outcome:
            outcome["exit"] = 0
        with patch.object(suite_times, "handed") as handed:
            self.assertFalse(suite_times.unreported(self.root))
            handed.assert_not_called()
        history.finish_run("fix-api", final_state="pass")
        with patch.object(history, "landing_checks", return_value=[]) as checks:
            self.assertFalse(suite_times.unreported(self.root))
            checks.assert_not_called()
            with patch.object(suite_times, "handed", return_value='{"broken": false}'):
                self.assertFalse(suite_times.unreported(self.root))
                checks.assert_called_once()

    def test_times_from_a_finished_pieces_log_survive_a_new_box(self):
        self.keep_a_suite()
        box = self.sandbox / "box"
        subprocess.run([*self.git, "worktree", "add", "-q", "--detach", str(box)], check=True)
        times = suite_times.handed(box)
        self.assertEqual(suite_times.read(times),
                         {f"tests/{name}": seconds for name, (_, seconds) in FILES.items()},
                         "a file the checkout lacks leaves the record")
        # A piece here reads it from the file AK_TIMES names in its box; the helper hands its
        # pieces no environment, and its parcel holds the same record.
        with (self.sandbox / "live.log").open("wb") as output:
            self.assertEqual(worker.boxed(
                ["bash", "-c", 'cat "$AK_TIMES" >seen'], 30, env=gate.suite_env(), cwd=box,
                activity=self.sandbox / "live.log", output=output, times=times)[0], 0)
        self.assertEqual((box / "seen").read_text(), times)
        self.assertEqual(gate.pinned("true", times)[1]["AK_TIMES"], times)

    def test_a_newer_time_replaces_the_older_and_no_record_stops_no_check(self):
        self.keep_a_suite()
        # test_slow.py fails once and passes on its re-run, its time the re-run's.
        self.land_check(self.root, True, self.piece("1/1", failing={"test_slow.py"})[1]
                        .replace("(60.0s)", "(75.0s)"))
        self.assertEqual(suite_times.read(suite_times.handed(self.root))["tests/test_slow.py"],
                         75)
        shutil.rmtree(config.STATE)
        config.STATE.write_text("a file cannot hold the record")
        self.land_check(self.root, True, self.piece("1/1")[1])
        self.assertEqual(suite_times.handed(self.root), "")

    def test_shares_balance_measured_time_and_place_the_unmeasured_by_size(self):
        by_size = [set(self.piece(f"{k}/2")[0]) for k in (1, 2)]
        self.assertEqual(by_size[0], {"test_big.py"})
        self.keep_a_suite()
        record = suite_times.read(suite_times.handed(self.root))
        del record["tests/test_new.py"]
        pieces = [set(self.piece(f"{k}/2", json.dumps(record))[0]) for k in (1, 2)]
        # test_new.py, never measured, costs its 1000 bytes at 121 s per 5900 bytes: 20.5 s.
        self.assertEqual(pieces, [{"test_slow.py", "test_new.py"},
                                  {"test_mid_a.py", "test_mid_b.py", "test_big.py"}])

    def test_a_piece_starts_its_files_longest_first(self):
        self.keep_a_suite()
        times = suite_times.handed(self.root)
        # By size test_big.py would start first.
        self.assertEqual(self.piece("1/2", times)[0], ["test_slow.py", "test_big.py"])
        self.assertEqual(self.piece("2/2", times)[0],
                         ["test_mid_a.py", "test_mid_b.py", "test_new.py"])
        self.assertEqual(self.piece("1/1", times)[0], sorted(
            FILES, key=lambda name: -FILES[name][1]))


if __name__ == "__main__":
    unittest.main()
