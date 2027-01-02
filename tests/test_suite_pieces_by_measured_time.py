"""A suite's pieces are cut and ordered by the times the lander kept from earlier pieces.

Offline: a temporary checkout and HOME, stand-in test runs with injected times and host readings.
"""

from contextlib import closing, nullcontext, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
import every_file
import suite_shares
from agentkit import (config, gate, gitcall, helper, history, host, land, landing_history,
                      landing_report, nightly, suite_times, task as taskfile, transitions, turns,
                      verification_result, watch, worker)
from fixtures.live_runs import LiveRuns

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

    def test_measured_keeps_distinct_byte_names_beside_a_literal_replacement_character(self):
        log = self.sandbox / "piece.log"
        times = {"test_\ufffd.py": 2, "test_\udcff.py": 90, "test_\udcfe.py": 99}
        for names in (times, reversed(times)):
            reports = "".join(suite_times.passed(name, times[name]) + "\n" for name in names)
            log.write_bytes(reports.encode(errors="surrogateescape"))
            self.assertEqual(suite_times.measured(log), times)

    def test_piece_target_counts_each_file_once_at_its_longest_time(self):
        name = "tests/test_added.py"
        times = {f"./{name}": 130, "tests/./test_added.py": 130, name: 2}
        original = times.copy()
        with patch.object(suite_times, "origins", return_value={name: None}):
            def refusal(reports):
                return suite_times.refusal(self.root, "base", "check", {"check": (reports, 2)})

            reason = refusal(times)
            self.assertEqual(times, original)
            self.assertIn(f"FAIL  {name}: 130s exceeds the piece target 65s", reason)
            self.assertEqual(reason.count("FAIL  "), 1)
            self.assertFalse(refusal({**times, "other/test_added.py": 170}))
            for label in (f"./{name}::case", f"{name}#one", f"link/../{name}", "test_added.py"):
                self.assertFalse(refusal({label: 130}), label)

    def test_case_separators_can_be_part_of_the_file_path(self):
        names = ("tests/c#/test_added.py", "tests/test_a#b.py", "tests/test_a::b.py")
        times = {f"./{name}": 130 for name in names}
        with patch.object(suite_times, "origins", return_value=dict.fromkeys(names)):
            reason = suite_times.refusal(self.root, "base", "check", {"check": (times, 6)})
        for name in names:
            self.assertIn(f"FAIL  {name}: 130s exceeds the piece target 65s", reason)

    def test_piece_target_matches_fresh_relative_paths_on_both_sides_of_a_move(self):
        old, new = "tests/test_a::b.py", "tests/c#/test_new.py"
        before = {f"././{old}": 10}
        after = {"tests/c#/./test_new.py": 130, new: 2}
        with patch.object(suite_times, "origins", return_value={new: old}), \
                patch.object(suite_times, "timed", return_value=(before, after)):
            reason = suite_times.refusal(self.root, "base", "check", {"check": ({new: 130}, 2)})
        self.assertIn(f"FAIL  {new}: 130s, up from 10s on base", reason)

    def check_attempts(self, commands, *attempts):
        reports = iter(attempts)

        def piece(_cmd, _limit, *, output, **_kw):
            code, text = next(reports)
            output.write(text.encode(errors="surrogateescape"))
            return code, "", False

        timings = {}
        with patch.object(worker, "boxed", side_effect=piece), patch.object(worker, "kill_marked"):
            ok, text = gate.run_done_when(commands, self.root, self.sandbox / "gate.log",
                                          None, 60, timings=timings)
        self.assertTrue(ok, text)
        return timings

    def test_replacement_spelling_must_be_unambiguous_across_commands_and_retries(self):
        real = "tests/test_\ufffd.py"
        (self.root / real).touch()
        bad = "PASS  tests/test_\udcff.py (90s)"
        timings = self.check_attempts(["check", "lint"], (0, f"PASS  {real} (2s)"), (0, bad))
        self.assertEqual(timings, {"check": ({real: 2}, 1), "lint": ({real: 90}, 1)})
        self.assertEqual(suite_times.read(suite_times.handed(self.root)), {real: 2})
        timings = self.check_attempts(["check"], (1, bad), (0, "PASS  tests/test_\udcfe.py (99s)"))
        self.assertEqual(timings, {"check": ({real: 99}, 1)})
        self.assertEqual(suite_times.read(suite_times.handed(self.root)), {real: 2})

    def test_a_failed_go_s_spelling_still_tells_another_file_s_from_it(self):
        raw, real = "tests/test_\udcff.py", "tests/test_\ufffd.py"
        for name in (raw, real):
            (self.root / name).touch()

        def piece(cmd, _limit, *, env, output, only=None, ran=None, failed, **_kw):
            if env.get("AK_SHARD") == "2/2" or cmd[-1] == "lint":
                output.write(f"PASS  {raw} (130s)\n".encode(errors="surrogateescape"))
            elif only:
                ran.extend(only)
            elif not reds:
                reds.append(real)
                failed.append(real)
                output.write(f"PASS  {real} (2s)\n".encode())
                return 1, "", False
            return 0, "", False

        # Two pieces of one command, then two commands, each of whose timings stand alone.
        for commands, timed in ((['check "$AK_SHARD"'], raw), (["lint", "check"], real)):
            reds, timings = [], {}
            with self.subTest(commands=commands), \
                    patch.object(gate, "derived_heavy_limit", return_value=2), \
                    patch.object(worker, "boxed", side_effect=piece), \
                    patch.object(worker, "kill_marked"):
                ok, text = gate.run_done_when(commands, self.root, self.sandbox / "gate.log",
                                              None, 60, timings=timings)
                self.assertTrue(ok, text)
                self.assertEqual(timings[commands[0]][0], {timed: 130})
                self.assertEqual(suite_times.read(suite_times.handed(self.root)), {raw: 130})

    def test_each_attempt_keeps_its_last_time_without_a_final_newline(self):
        slow, big = "tests/test_slow.py", "tests/test_big.py"
        timings = self.check_attempts(["check", "lint"],
                                      (1, f"PASS  {slow} (8s)\nPASS  {big} (3s)"),
                                      (0, f"PASS  {slow} (6s)\nPASS  {slow} (5s)"),
                                      (0, f"PASS  {slow} (oops)"))
        self.assertEqual(timings, {"check": ({slow: 5}, 1), "lint": ({}, 1)})
        self.assertEqual(suite_times.read(suite_times.handed(self.root)), {slow: 5, big: 3})

    def test_round_on_helper_keeps_unterminated_pass_lines_before_later_commands(self):
        slow, big = "tests/test_slow.py", "tests/test_big.py"

        def run_there(cmd, _limit, *, output, **_kw):
            ran = subprocess.run(["bash", "-c", cmd], cwd=self.root,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            output.write(ran.stdout)
            return ran.returncode, "", False

        cmds = [f"printf 'PASS  {slow} (5s)'", f"printf 'PASS  {big} (3s)'", "true"]
        with patch.object(helper, "start", return_value=(Mock(alias="acme-mac"), "")), \
                patch.object(helper, "piece", side_effect=lambda _a, _p, s: s), \
                patch.object(helper, "reports", return_value=(b"",) * 4), \
                patch.object(helper, "finish"), \
                patch.object(worker, "limited", side_effect=run_there):
            ok, text = gate.run_round(cmds, self.root, self.sandbox / "gate.log",
                                      None, 60, None, 60, None)
        self.assertTrue(ok, text)
        self.assertEqual(suite_times.read(suite_times.handed(self.root)), {slow: 5.0, big: 3.0})
        self.assertIn(f"PASS  {slow} (5s)\n--- $ {cmds[1]} ---", text)
        self.assertIn(f"PASS  {big} (3s)\n--- $ {cmds[2]} ---", text)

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

    def test_a_named_retry_cannot_time_its_file_but_a_later_whole_go_can(self):
        retried = []

        def piece(_cmd, _limit, *, env, output, only, ran, failed, **_kw):
            if env["AK_SHARD"] == "2/2":
                output.write(b"PASS  tests/test_big.py (11.4s)\n")
            elif only:
                retried.extend(only)
                ran.extend(only)
                output.write(b"PASS  " + spelled + b" (0.7s)\n")
            elif not retried:
                failed.append(case)
                return 1, "", False
            else:
                output.write(whole)
            return 0, "", False

        slow, odd = "tests/test_slow.py", "tests/test_\ufffd.py"
        (self.root / odd).touch()
        for file, spelled, whole, timed in (
                (slow, slow.encode(), b"", {}),
                (odd, b"tests/test_\xff.py", b"", {}),     # a runner can print the name's raw bytes
                (slow, slow.encode(), b"PASS  tests/test_slow.py (18.2s)\n", {slow: 18.2})):
            case = file + "#case"
            with self.subTest(spelled=spelled, whole=whole), \
                    patch.object(gate, "derived_heavy_limit", return_value=2), \
                    patch.object(worker, "boxed", side_effect=piece), \
                    patch.object(worker, "kill_marked"):
                ok, text = gate.run_done_when(['check "$AK_SHARD"'], self.root,
                                              self.sandbox / "gate.log", None, 60)
                self.assertTrue(ok, text)
                self.assertEqual(retried, [case])
                self.assertEqual(suite_times.read(suite_times.handed(self.root)),
                                 {"tests/test_big.py": 11.4} | timed)
                retried.clear()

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
                with patch.object(worker, "names", side_effect=OSError):
                    self.assertEqual(go(route, 0.2, night), {slow: 18.2, big: 0.7})
        self.assertEqual(gate.exported(["export AK_ONLY='open", "export AK_ONLY=", "check"]), set())

    def test_reported_times_need_no_landing_history(self):
        log = self.sandbox / "piece.log"
        log.write_text("PASS  tests/test_big.py (0.0s)\n")
        suite_times.keep(self.root, log)
        history.start_run("fix-api", repo=self.root.name)
        with history.check(("fix-api", None, "landing", "cedar"), "suite", 1) as outcome:
            outcome["exit"] = 0
        with patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected Git call")):
            self.assertFalse(suite_times.unreported(self.root))
        history.finish_run("fix-api", final_state="pass")
        with patch.object(history, "landing_checks", return_value=[]) as checks:
            self.assertFalse(suite_times.unreported(self.root))
            checks.assert_not_called()
            project, _ = suite_times.snapshot(self.root)
            suite_times._path(project).write_text('{"broken": false}')
            self.assertFalse(suite_times.unreported(self.root))
            checks.assert_called_once_with("acme", project)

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


class SilentLandings(LiveRuns):
    """`suite_times.unreported` of a checkout, an unrelated clone sharing its name, and the
    checkout's linked worktree."""

    def setUp(self):
        super().setUp()
        self.other, self.linked = (self.root / name / "acme" for name in ("other", "linked"))
        self.declare("check")
        self.git(self.root, "clone", "-q", self.repo, self.other)
        self.git(self.repo, "worktree", "add", "--detach", "-q", self.linked, "HEAD")
        self.log = self.root / "times"
        self.log.write_text("PASS  api.py (1.0s)\n")

    def declare(self, suite):
        (self.repo / "AGENTS.md").write_text(f"---\ntests: {suite}\n---\n")
        self.git(self.repo, "add", "AGENTS.md")
        self.git(self.repo, "commit", "-qm", suite)
        self.git(self.repo, "update-ref", config.RULES_REF, "HEAD")

    def landed(self, run, repo, *commands):
        transitions.history_start({"run_id": run, "repo": str(repo)})
        for command in commands or ("check",):
            with history.check((run, None, "landing", self.base), command, 1) as ended:
                ended["exit"] = 0
        history.finish_run(run, final_state="pass")

    def silent(self):
        return tuple(map(suite_times.unreported, (self.repo, self.other, self.linked)))

    def sql(self, statement):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(statement)

    def test_only_its_own_landings_suite_and_times_answer_for_a_checkout(self):
        self.landed("first", self.repo)
        self.assertEqual(self.silent(), (True, False, True))
        self.landed("second", self.other)
        self.assertEqual(self.silent(), (True, True, True))
        suite_times.keep(self.repo, self.log)
        self.assertEqual(self.silent(), (False, True, False))
        self.declare("new check")
        rules = gitcall.git(self.other, "rev-parse", f"{config.RULES_REF}:AGENTS.md")
        spawn, prompts, shown = subprocess.Popen, set(), []

        def observe(cmd, *args, **kw):
            prompts.add((kw["env"].get("GIT_TERMINAL_PROMPT"), kw["env"].get("GH_PROMPT_DISABLED")))
            if list(cmd[-3:]) == ["cat-file", "blob", rules]:
                shown.append((kw["env"].get("GIT_ASKPASS"), kw["env"].get("GIT_CONFIG_COUNT")))
            return spawn(cmd, *args, **kw)

        store = str(self.repo / ".git")
        with patch.dict(os.environ, GIT_DIR=store, GIT_COMMON_DIR=store,
                        GIT_WORK_TREE=str(self.repo), GIT_ASKPASS="/acme/askpass",
                        GIT_CONFIG_COUNT="0", GIT_TERMINAL_PROMPT="1"), \
                patch.object(subprocess, "Popen", observe):
            self.assertEqual(self.silent(), (False, True, False))
        self.assertEqual(prompts, {("0", "1")})
        self.assertEqual(shown, [("/acme/askpass", "0")])

    def test_a_run_keeping_no_key_counts_until_another_checkout_of_the_name_is_known(self):
        self.landed("old", self.repo)
        self.sql("UPDATE runs SET suite_repository_id=NULL")
        self.assertEqual(self.silent(), (True, True, True))
        # a history no run was written to since runs keep the key
        self.sql("DROP INDEX suite_keys_by_repo")
        self.sql("ALTER TABLE runs DROP COLUMN suite_repository_id")
        self.assertEqual(self.silent(), (True, True, True))
        # known from its start, before it lands; a run of another name says nothing
        transitions.history_start({"run_id": "elsewhere", "repo": str(self.root / "web")})
        self.sql("UPDATE runs SET suite_repository_id='bbbbbbbbbbbb' WHERE run_id='elsewhere'")
        self.assertEqual(self.silent(), (True, True, True))
        transitions.history_start({"run_id": "going", "repo": str(self.other)})
        self.assertEqual(self.silent(), (False, True, False))
        self.landed("new", self.repo)
        self.assertEqual(self.silent(), (True, False, True))
        self.assertEqual({row[0] for row in history.landing_checks("acme")}, {"old", "new"})

    def test_a_checkout_git_cannot_identify_is_not_named(self):
        self.landed("old", self.repo)
        self.sql("UPDATE runs SET suite_repository_id=NULL")
        for stop in (gitcall.Stopped("timeout"), OSError("cannot fork")):
            with patch.object(gitcall, "repository_ids", side_effect=stop) as read:
                self.assertFalse(suite_times.unreported(self.repo))
                read.assert_called_once_with(str(self.repo), strict=True)

    def test_an_unreadable_rules_ref_is_not_named(self):
        src, partial = self.root / "promisor", self.root / "partial" / "acme"
        src.mkdir()
        self.git(src, "init", "-qb", "main")
        self.git(src, "config", "user.name", "acme")
        self.git(src, "config", "user.email", "acme@example.invalid")
        self.git(src, "config", "uploadpack.allowFilter", "true")
        (src / "AGENTS.md").write_text("---\ntests: check\n---\n")
        self.git(src, "add", "AGENTS.md")
        self.git(src, "commit", "-qm", "init")
        self.git(self.root, "clone", "-q", "--no-checkout", "--filter=blob:none",
                 f"file://{src}", partial)
        shutil.rmtree(src)
        self.landed("promisor", partial)
        self.assertFalse(suite_times.unreported(partial))

        self.landed("checked", self.repo)
        for failure in (config.Error("missing object"), gitcall.Stopped("timeout"),
                        OSError("cannot fork")):
            with self.subTest(failure=type(failure).__name__), \
                    patch.object(gitcall, "declared_suite", side_effect=failure):
                self.assertFalse(suite_times.unreported(self.repo))

    def test_pieces_of_two_checkouts_never_make_one_whole_suite(self):
        one, two = "AK_SHARD=1/2 check", "AK_SHARD=2/2 check"
        self.landed("first", self.repo, one)
        self.landed("second", self.other, two)
        self.assertEqual(self.silent(), (False, False, False))
        self.landed("third", self.other, one, two)
        self.assertEqual(self.silent(), (False, True, False))

    def test_damaged_commands_neither_complete_nor_hide_a_split(self):
        self.landed("first", self.repo, None, b"check", "AK_SHARD=1/² check",
                    "AK_SHARD=1/01 check", "AK_SHARD=3/2 check", "AK_SHARD=1/2 check")
        self.assertFalse(suite_times.unreported(self.repo))
        self.sql("UPDATE checks SET command='AK_SHARD=2/2 check' WHERE command IS NULL")
        self.assertTrue(suite_times.unreported(self.repo))

    def splittable(self):
        """The checkout on a line whose branch declares a suite that can run in pieces."""
        suite = ': "$AK_SHARD"; check'
        self.git(self.repo, "remote", "add", "origin", "https://example.invalid/acme.git")
        self.git(self.repo, "symbolic-ref", config.RULES_REF, "refs/remotes/origin/main")
        self.declare(suite)     # moves the branch origin/HEAD names
        return suite

    def prove(self, run, suite, repo=None, kind="landing", decision="check", narrow=False,
              finish=True):
        repo = repo or self.repo
        transitions.history_start({"run_id": run, "repo": str(repo)})
        line, tree = landing_report.local_line(repo)[1], "b" * 40
        with landing_history.check(
                config.RUNS / run, {"waiting_on": {"line": line}},
                {"tree_sha": tree, "head_sha": self.base}, decision, None,
                shadow=(tree, tree, (suite,))) as result:
            with history.check((run, None, kind, self.base), suite, time.time(),
                               narrow=narrow) as ended:
                ended["exit"] = 0
            result.outcome, result.marks = "pass", [0]
        if finish:
            history.finish_run(run, final_state="pass")

    def during_proof(self, act):
        passed = verification_result.suite_passed

        def proof(*args, **kw):
            found = passed(*args, **kw)
            self.assertTrue(found)
            act()
            return found

        return patch.object(verification_result, "suite_passed", proof)

    def test_a_plain_landing_of_a_splittable_suite_counts_only_proven_whole_on_its_line(self):
        suite = self.splittable()
        self.landed("bare", self.repo, suite)
        self.assertEqual(self.silent(), (False, False, False))      # no decision kept at all
        self.prove("narrow", suite, narrow=True)
        self.prove("chosen", suite, kind="chosen")
        self.prove("tip", suite, kind="tip", decision="behind")
        self.assertTrue(verification_result.suite_passed(
            landing_report.local_line(self.repo)[1], history.suite_repository(self.repo), suite))
        self.prove("whole", suite, finish=False)    # its times may still come
        self.assertEqual(self.silent(), (False, False, False))
        history.finish_run("whole", final_state="pass")
        # Git's environment names the other clone, whose origin is another line
        store = str(self.other / ".git")
        with patch.dict(os.environ, GIT_DIR=store, GIT_COMMON_DIR=store,
                        GIT_WORK_TREE=str(self.other)):
            self.assertEqual(self.silent(), (True, False, True))
        with patch.object(landing_report, "local_line", side_effect=OSError("cannot fork")):
            self.assertFalse(suite_times.unreported(self.repo))
        with self.during_proof(lambda: suite_times.keep(self.repo, self.log)):
            self.assertFalse(suite_times.unreported(self.repo))
        suite_times._path(history.suite_repository(self.repo)).unlink()
        self.assertTrue(suite_times.unreported(self.repo))
        self.git(self.repo, "remote", "set-url", "origin", "https://example.invalid/web.git")
        self.assertFalse(suite_times.unreported(self.repo))

    def test_only_the_lines_own_branch_declares_the_suite_a_plain_landing_proves(self):
        suite = self.splittable()
        self.prove("whole", suite)
        old = self.git(self.repo, "rev-parse", "HEAD")
        self.declare(suite + " --all")
        self.git(self.repo, "checkout", "-q", "--detach", old)
        self.assertFalse(suite_times.unreported(self.repo))
        with patch.object(gitcall, "_suite_oid", side_effect=gitcall.Stopped("timeout")):
            self.assertFalse(suite_times.unreported(self.repo))
        # origin/HEAD moves from a branch declaring the old suite once that is read
        self.git(self.repo, "update-ref", "refs/remotes/origin/old", old)
        self.git(self.repo, "symbolic-ref", config.RULES_REF, "refs/remotes/origin/old")
        declared = gitcall.declared_suite

        def switch(*args, **kw):
            found = declared(*args, **kw)
            self.git(self.repo, "symbolic-ref", config.RULES_REF, "refs/remotes/origin/main")
            return found

        with patch.object(gitcall, "declared_suite", switch):
            self.assertFalse(suite_times.unreported(self.repo))
        self.git(self.repo, "update-ref", "-d", "refs/remotes/origin/main")
        self.assertFalse(suite_times.unreported(self.repo))

    def test_a_default_branch_that_moves_while_its_proof_is_read_is_not_named(self):
        suite = self.splittable()
        self.prove("whole", suite)
        old = self.git(self.repo, "rev-parse", "HEAD")
        self.git(self.repo, "update-ref", "refs/remotes/origin/stable", old)
        for name, act in (
                ("another line", lambda: self.git(self.repo, "symbolic-ref", config.RULES_REF,
                                                  "refs/remotes/origin/stable")),
                ("another suite", lambda: self.declare(suite + " --all"))):
            with self.subTest(name), self.during_proof(act):
                self.assertFalse(suite_times.unreported(self.repo))
            self.git(self.repo, "symbolic-ref", config.RULES_REF, "refs/remotes/origin/main")
            self.git(self.repo, "update-ref", config.RULES_REF, old)
            self.assertTrue(suite_times.unreported(self.repo))

    def test_a_default_branch_whose_name_is_not_utf8_is_read(self):
        suite = self.splittable()
        ref = os.fsdecode(b"refs/remotes/origin/d\xe9faut")
        self.git(self.repo, "update-ref", ref, "HEAD")
        self.git(self.repo, "symbolic-ref", config.RULES_REF, ref)
        self.prove("whole", suite)
        self.assertTrue(suite_times.unreported(self.repo))

    def test_a_run_resumed_while_its_landings_are_read_is_not_proven(self):
        suite = self.splittable()
        self.landed("first", self.repo, suite)
        read = history.landing_checks

        def resume(*args):
            found = read(*args)
            self.prove("first", suite, finish=False)
            return found

        with patch.object(history, "landing_checks", resume):
            self.assertFalse(suite_times.unreported(self.repo))
        history.finish_run("first", final_state="pass")
        self.assertTrue(suite_times.unreported(self.repo))

    def test_a_suite_not_held_locally_is_not_fetched(self):
        suite = self.splittable()
        self.git(self.repo, "config", "uploadpack.allowFilter", "true")
        partial = self.root / "partial" / "acme"
        self.git(self.root, "clone", "-q", "--no-checkout", "--filter=blob:none",
                 self.repo.as_uri(), partial)
        self.prove("whole", suite, partial)
        blob = self.git(self.repo, "rev-parse", "HEAD:AGENTS.md")
        self.assertFalse(suite_times.unreported(partial))
        self.assertEqual(self.git(partial, "rev-parse", f"--disambiguate={blob}"), "")
        self.git(partial, "cat-file", "blob", blob)     # fetches it
        self.assertTrue(suite_times.unreported(partial))

    def test_a_record_that_cannot_be_read_may_hold_times(self):
        self.landed("first", self.repo)
        record = suite_times._path(history.suite_repository(self.repo))
        self.assertTrue(suite_times.unreported(self.repo))
        record.write_text('{"api.py": 1')
        self.assertFalse(suite_times.unreported(self.repo))
        record.unlink()
        record.mkdir()      # unreadable, even to root
        self.assertFalse(suite_times.unreported(self.repo))

    def test_times_kept_while_the_landings_are_read_count(self):
        self.landed("first", self.repo)
        declared = gitcall.declared_suite

        def publish(*args, **kw):
            suite_times.keep(self.repo, self.log)
            return declared(*args, **kw)

        with patch.object(gitcall, "declared_suite", publish):
            self.assertFalse(suite_times.unreported(self.repo))


class TimedVersions(LiveRuns):
    """A time prices the version of the test file it measured, and lists the test for every one."""
    NAME = "tests/test_api.py"

    def setUp(self):
        super().setUp()
        (self.repo / "tests/deep").mkdir(parents=True)
        self.main, self.log = self.version("main"), self.root / "suite.log"

    def version(self, text, name=NAME):
        (self.repo / name).write_text(text)
        self.git(self.repo, "add", name)
        self.git(self.repo, "commit", "-qm", text)
        return self.git(self.repo, "rev-parse", "HEAD")

    def keep(self, took, *names, at="HEAD", cwd=None):
        self.git(self.repo, "checkout", "-q", "--detach", at)
        suite_times.keep(cwd or self.repo, "".join(
            f"PASS  {name} ({took}s)\n" for name in names or [self.NAME]).encode())

    def handed(self, ref="HEAD", cwd=None):
        times = json.loads(suite_times.handed(cwd or self.repo, ref=ref) or "{}")
        self.assertEqual(suite_times.read(json.dumps(times)), times)    # names and seconds alone
        return times

    def prices(self, *refs):
        return [self.handed(ref).get(self.NAME) for ref in refs]

    def test_a_time_prices_its_own_version_until_three_others_were_timed(self):
        record = suite_times._path(suite_times.snapshot(self.repo)[0])
        record.write_text(json.dumps({self.NAME: 162}))
        edit = self.version("pending edit")
        self.assertEqual(self.prices(self.main, edit), [162, 162])      # from before versions
        self.keep(160, at=self.main)
        self.assertEqual(self.prices(self.main, edit), [160, None])
        self.keep(14.5, at=edit)
        further = self.version("further edit")
        timing = suite_times.snapshot(self.repo)
        self.assertEqual((timing[1], suite_times.estimates(timing)), ("{}", {self.NAME: 14.5}))
        self.keep(9)
        self.keep(150, at=self.main)        # in its own place: the pending edit keeps its price
        self.assertEqual(self.prices(self.main, edit, further, None), [150, 14.5, 9, 150])
        last = self.version("one more edit")
        self.keep(3)
        self.assertEqual(self.prices(self.main, edit, further, last, None), [None, 14.5, 9, 3, 3])
        with patch.object(host, "cpu_count", return_value=0.01):       # a ceiling of 6 seconds
            self.assertEqual([suite_times.at_ceiling(self.repo, ref) for ref in (self.main, edit, last)],
                             [False, True, False])
        self.assertRaises(config.Error, suite_times.recorded, self.repo, "missing")
        # a suite run at another commit than HEAD, in a turn or out of one
        with patch.object(gate, "_acquire_gate_turn"), patch.object(helper, "start", return_value=(None, "")), \
                patch.object(worker, "boxed", return_value=(0, "", False)) as boxed:
            for turn in (nullcontext(), gate.gate_turn(None, self.log, None, "$AK_SHARD", self.repo, commit=edit)):
                with turn, self.log.open("wb") as out:
                    gate.run_suite("true", 60, cwd=self.repo, activity=self.log, output=out, commit=edit)
                self.assertEqual(json.loads(boxed.call_args.kwargs["times"]), {self.NAME: 14.5})
        # each version timed for a file's target is handed its own price
        command = """sed 's/ //g; s/.*/PASS  & (1s)/' "$AK_TIMES" """
        self.assertEqual(suite_times.timed(self.repo, [(self.main, [self.NAME]), (edit, [self.NAME])], command),
                         [{"{}": 1}, {'{"%s":14.5}' % self.NAME: 1}])

    def test_every_spelling_keeps_its_own_label_and_files_git_names_no_blob_for_their_times(self):
        tracked = [self.NAME, f"./{self.NAME}", "tests//test_api.py", "tests/./deep/../test_api.py",
                   f"{self.NAME}::case"]
        (self.repo / "tests/new.py").touch()
        (self.repo / "link").symlink_to("tests")
        (self.repo / "tests/link.py").symlink_to("test_api.py")
        self.git(self.repo, "add", "link", "tests/link.py")
        self.version("links and a literal name", "tests/[ab]*.py")
        loose = ["tests/new.py", "tests/link.py", "link/test_api.py", str(self.repo / self.NAME)]
        self.keep(5, "other.py")
        self.git(self.repo, "rm", "-q", "other.py")     # the next times kept drop it
        self.keep(5, *tracked, *loose, "tests/[ab]*.py")
        unedited = dict.fromkeys([*loose, "tests/[ab]*.py"], 5)
        every = unedited | dict.fromkeys(tracked, 5)
        self.assertEqual(self.handed(), every)
        (self.repo / "tests/link.py").unlink()
        (self.repo / "tests/link.py").symlink_to("new.py")
        self.git(self.repo, "add", "tests/link.py")
        self.version("edited")
        self.assertEqual((self.handed(), self.handed(None)), (unedited, every))

    def test_a_partial_replay_without_a_default_branch_times_its_head_without_a_fetch(self):
        self.git(self.repo, "config", "uploadpack.allowFilter", "true")
        (self.repo / "tests/new.py").touch()
        self.keep(2, "tests/new.py")
        self.version("tracked since it was timed", "tests/new.py")
        key, replay = suite_times.snapshot(self.repo)[0], self.root / "replay"
        self.git(self.root, "clone", "-q", "--no-checkout", "--filter=tree:0", self.repo.as_uri(), replay)
        self.git(replay, "checkout", "-q", "--detach")
        self.git(replay, "config", "ak.repository", key)
        self.assertRaises(subprocess.CalledProcessError, self.git, replay, "rev-parse", "--verify", config.RULES_REF)
        objects = self.git(replay, "count-objects", "-v")
        self.keep(150, cwd=replay)
        self.assertEqual(self.handed("HEAD^", replay), {})      # a tree only origin holds
        self.assertEqual(self.git(replay, "count-objects", "-v"), objects)
        edit = self.version("edit")
        self.keep(2)
        self.assertEqual((self.handed(cwd=replay), self.prices(self.main, edit)), ({self.NAME: 150}, [150, 2]))

    def test_git_answers_before_the_shared_lock_and_only_where_versions_are_kept(self):
        no_git = patch.object(subprocess, "Popen", side_effect=AssertionError("Git under the lock"))
        with patch.object(watch, "state_lock", return_value=no_git) as lock:
            self.keep(5)
            lock.assert_called_once()
        self.assertEqual(self.prices("HEAD"), [5])
        with patch.object(gitcall, "git_bytes", side_effect=AssertionError("unneeded read")) as read:
            self.assertEqual(self.prices(None), [5])
            record = suite_times._path(suite_times.snapshot(self.repo, ref=None)[0])
            versions = record.read_text()
            for held in ({}, {"": 7}, {"": {"\ud800": {}, "a\0/b": 7}}):      # none, or damaged
                record.write_text(json.dumps({self.NAME: 5, **held}))
                self.assertEqual(self.prices("HEAD", None), [5, 5], held)
            record.write_text(versions)
            read.side_effect = config.Error("no such commit")
            self.assertEqual(self.prices("HEAD"), [None])
            read.side_effect = gitcall.Stopped("timeout")
            self.assertRaises(gitcall.Stopped, self.handed)


if __name__ == "__main__":
    unittest.main()
