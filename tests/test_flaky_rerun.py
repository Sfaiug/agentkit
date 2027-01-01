"""A done-when line that fails once and passes on its re-run is a flake, not a failed round.

Baseline: a temporary HOME, a run record whose repository is only a path, and short shell
commands that count their own runs in a file; nothing touches the real ~/.agentkit.
"""

from contextlib import ExitStack, nullcontext
import json
import os
from pathlib import Path
import shlex
import signal
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from fixtures.clock import Clock
from agentkit import box, config, gate, gitcall, host, prompts, turns, worker
from agentkit import record as run_record

ACME = "/home/fixture/code/acme"        # the main checkout as the record names it; never opened
RUN_ID = "20260101-0900-flaky-fixture"
# What a command prints that quotes a gate's flaky record, its own fixture's say.
ECHOED = ("nested\n\nflaky: nested check failed, then passed on its re-run\n"
          "failed output: /tmp/fixture\n\nmore\n")
ECHO = f"printf {shlex.quote(ECHOED.replace(chr(10), chr(92) + 'n'))}"
HERE = "check runs here: command is not sent to the suite helper (does not name AK_SHARD)"


class FlakyRerun(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-flaky-rerun-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        # Run the fixture shells directly. Starting a box for every go can spend the
        # entire gate limit before bash starts. Keep the supervisor's raw exit report.
        limited = worker.limited

        def local(cmd, env, out_dir, **_kw):
            return nullcontext((cmd, env, {"report": Path(out_dir) / box.PROCESSES}))

        def launch(cmd, limit, *, report, **kw):
            result = limited(cmd, limit, **kw)
            report.write_text(json.dumps({"returncode": result[0]}))
            return result

        self.stack.enter_context(patch.object(box, "command", local))
        self.stack.enter_context(patch.object(worker, "limited", launch))
        self.clock = Clock(time.sleep)
        self.clock.monotonic = lambda: 0.0
        for module in (gate, worker):
            self.stack.enter_context(patch.object(module, "time", self.clock))
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        # a worker running this file carries its run's marker, which the gate's end sweeps;
        # AK_MAX_RUNS=0 takes no gate turn, which test_gate_turns covers
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        self.stack.enter_context(patch.object(gitcall, "dirty_paths", return_value=[]))
        self.stack.enter_context(patch.object(gitcall, "repository_ids", return_value=("acme", "acme")))
        config.RUNS.mkdir(parents=True)
        self.run_dir = config.RUNS / RUN_ID
        self.run_dir.mkdir()
        self.state = {"run_id": RUN_ID, "title": "flaky", "state": "running", "verdict": None,
                      "repo": ACME, **run_record.process_owner(), "started_at": time.time(),
                      "round_summaries": []}
        run_record.save_state(self.run_dir, self.state)
        self.runs = self.root / "runs.txt"      # one line per run of a command
        self.runs.touch()
        self.followups = config.HOME / "followups" / "acme.md"

    def check(self, then):
        """A command that fails its first run with a line of its own, and does `then` after."""
        q = shlex.quote
        return (f"echo ran >> {q(str(self.runs))}; if test -f {q(str(self.root / 'seen'))}; "
                f"then {then}; else touch {q(str(self.root / 'seen'))}; echo starting; "
                f"echo; echo 'FAIL: too slow under load'; exit 1; fi")

    def gate(self, cmds):
        logs = []
        ok, text = gate.run_done_when(cmds, self.root, self.run_dir / "donewhen.log", set(),
                                     limit=60, log=logs.append, run_dir=self.run_dir)
        return ok, text, logs

    def count(self):
        return len(self.runs.read_text().splitlines())

    def evidence(self, text, cmd):
        record = text.split(f"flaky: {cmd} failed, then passed on its re-run\n", 1)[1]
        record = record.split("\n\n")[0]
        reference, _, excerpt = record.partition("\n")
        self.assertTrue(reference.startswith("failed output: "), record)
        saved = Path(reference.removeprefix("failed output: "))
        self.assertEqual(saved.parent, self.run_dir)
        return saved, excerpt

    def test_a_fail_then_a_pass_keeps_flaky_evidence_without_a_followup_file(self):
        cmd = self.check("echo all good")
        ok, text, logs = self.gate([cmd, "true"])
        self.assertTrue(ok, text)
        self.assertEqual(self.count(), 2)
        saved, _ = self.evidence(text, cmd)
        self.assertIn(f"$ {cmd}\n[exit 0]\nall good\n\n"
                      f"flaky: {cmd} failed, then passed on its re-run\n"
                      f"failed output: {saved}\n"
                      "starting\nFAIL: too slow under load\n\n$ true\n[exit 0]", text)
        self.assertEqual(saved.read_text(), "starting\n\nFAIL: too slow under load\n")
        self.assertEqual(prompts.done_when_counts(text, [cmd, "true"]), (2, 2))
        self.assertEqual(prompts.failing_checks(text), [])
        self.assertEqual(logs, [HERE, HERE,
                               f"done-when: flaky: {cmd} failed, then passed on its re-run", HERE])
        self.assertFalse(self.followups.parent.exists())

    def test_an_echoed_flaky_record_is_no_followup_beside_a_real_one(self):
        cmd = f"{ECHO}; {self.check('true')}"
        ok, text, _ = self.gate([ECHO, cmd])
        self.assertTrue(ok)
        self.assertEqual(self.count(), 2)
        self.assertEqual(text.count("\n\n flaky: nested check failed"), 2)
        saved, excerpt = self.evidence(text, cmd)
        self.assertEqual(saved.read_text(), f"{ECHOED}starting\n\nFAIL: too slow under load\n")
        self.assertEqual(excerpt, "starting\nFAIL: too slow under load")
        self.assert_one_followup(text, cmd)

    def assert_one_followup(self, text, cmd):
        state = {}
        prompts.record_flakes(state, text)
        [record] = state["followups"]
        self.assertTrue(record.startswith(f"flaky: {cmd} failed, then passed"))

    def test_a_failure_above_a_long_shared_tail_still_names_it(self):
        q = shlex.quote
        tail = "; ".join(f"echo shared line {i}" for i in range(25))
        cmd = (f"echo ran >> {q(str(self.runs))}; if test -f {q(str(self.root / 'seen'))}; "
               f"then {tail}; else touch {q(str(self.root / 'seen'))}; "
               f"echo 'FAIL: the one that broke'; {tail}; exit 1; fi")
        ok, text, logs = self.gate([cmd])
        self.assertTrue(ok, text)
        self.assertEqual(self.count(), 2)
        _, excerpt = self.evidence(text, cmd)
        self.assertEqual(excerpt, "FAIL: the one that broke")

    def test_varying_timings_ids_and_paths_do_not_hide_the_failure(self):
        def noise(seconds, session, hex_id, path):
            return "\n".join(line for i in range(25) for line in (
                f"Ran {i + 1} tests in {seconds}s",
                f"session {session}",
                f"build {hex_id}",
                f"temporary output {path}/result.txt")) + "\n"

        failed = (noise("3.748", "01a0f904-7abb-4f18-b7aa-12c34d56e789",
                        "deadbeef", "/tmp/acme-failed-xyz") + "\nFAIL  tests/test_x.py\n\n")
        passed = noise("12.5", "abcdefab-ccdf-4b12-abaa-abdefaaabcde",
                       "cafefeed", "/tmp/acme-passed-qrs")
        failed_path, passed_path = self.root / "failed.txt", self.root / "passed.txt"
        failed_path.write_text(failed)
        passed_path.write_text(passed)
        q = shlex.quote
        cmd = (f"echo ran >> {q(str(self.runs))}; if test -f {q(str(self.root / 'seen'))}; "
               f"then cat {q(str(passed_path))}; else touch {q(str(self.root / 'seen'))}; "
               f"cat {q(str(failed_path))}; exit 1; fi")
        ok, text, logs = self.gate([cmd])
        self.assertTrue(ok, text)
        self.assertEqual(self.count(), 2)
        record = text.split(f"flaky: {cmd} failed, then passed on its re-run\n", 1)[1]
        self.assertIn("FAIL  tests/test_x.py", record)
        for label in ("Ran ", "session ", "build ", "temporary output "):
            self.assertNotIn(label, record)
        saved, _ = self.evidence(text, cmd)
        self.assertEqual(saved.read_bytes(), failed.encode())
        (self.root / "seen").unlink()
        failed_path.write_text("a different failure\n")
        ok, text, logs = self.gate([cmd])
        self.assertTrue(ok, text)
        later, _ = self.evidence(text, cmd)
        self.assertNotEqual(later, saved)
        self.assertEqual(later.read_text(), "a different failure\n")
        self.assertEqual(saved.read_bytes(), failed.encode())

    def test_a_failure_above_a_tail_past_the_cap_still_names_it(self):
        q = shlex.quote
        pad = "x" * 72
        tail = f"for i in $(seq 1 300); do echo \"shared line $i {pad}\"; done"
        extra = f"for i in $(seq 1 100); do echo \"extra line $i {pad}\"; done"
        cmd = (f"echo ran >> {q(str(self.runs))}; if test -f {q(str(self.root / 'seen'))}; "
               f"then {tail}; {extra}; else touch {q(str(self.root / 'seen'))}; "
               f"echo 'FAIL: the one that broke'; {tail}; exit 1; fi")
        ok, text, logs = self.gate([cmd])
        self.assertTrue(ok, text)
        self.assertEqual(self.count(), 2)
        saved, excerpt = self.evidence(text, cmd)
        self.assertEqual(excerpt, "FAIL: the one that broke")
        self.assertEqual(saved.read_text(), "FAIL: the one that broke\n" + "".join(
            f"shared line {i} {pad}\n" for i in range(1, 301)))

    def test_a_rerun_that_repeats_everything_keeps_only_the_file_reference(self):
        q = shlex.quote
        tail = "; ".join(f"echo repeat line {i}" for i in range(25))
        cmd = (f"echo ran >> {q(str(self.runs))}; if test -f {q(str(self.root / 'seen'))}; "
               f"then {tail}; else touch {q(str(self.root / 'seen'))}; {tail}; exit 1; fi")
        ok, text, logs = self.gate([cmd])
        self.assertTrue(ok, text)
        self.assertEqual(self.count(), 2)
        saved, excerpt = self.evidence(text, cmd)
        self.assertEqual(excerpt, "")
        self.assertEqual(saved.read_text(), "".join(f"repeat line {i}\n" for i in range(25)))

    def test_a_second_failure_fails_and_runs_exactly_twice(self):
        cmd = self.check("echo 'FAIL: still broken'; exit 1")
        ok, text, logs = self.gate([cmd])
        self.assertFalse(ok)
        self.assertEqual(self.count(), 2)
        self.assertEqual(text, f"$ {cmd}\n[exit 1]\nFAIL: still broken")
        self.assertEqual(prompts.failing_checks(text), [[cmd, "FAIL: still broken"]])
        self.assertEqual(logs, [HERE, HERE])
        self.assertFalse(self.followups.exists())

    def test_a_red_whole_command_that_names_its_failed_tests_runs_again_whole(self):
        # A command run as one piece cannot show it ran to its end (a runner may stop at its
        # first failure), so its second go runs it whole even where it named its failed tests.
        # The owner chose this on 3 Dec 2026 over handing that go just the tests it named.
        q, goes, seen = shlex.quote, self.root / "goes.txt", self.root / "seen"
        (self.root / "suite.sh").write_text(
            f'echo "${{AK_ONLY:+only}}${{AK_ONLY:-whole}} ${{AK_FAILED:+names}}" >>{q(str(goes))}\n'
            f'test -f {q(str(seen))} && exit 0\ntouch {q(str(seen))}\n'
            'printf "a\\nb\\n" >"$AK_RAN"; echo a >"$AK_FAILED"; echo "FAIL: a"; exit 1\n')
        ok, text, _ = self.gate(["exec bash suite.sh"])
        self.assertTrue(ok, text)
        self.assertEqual(goes.read_text().splitlines(), ["whole names", "whole names"])

    def test_a_pass_runs_once(self):
        cmd = f"echo ran >> {shlex.quote(str(self.runs))}; echo fine"
        ok, text, logs = self.gate([cmd])
        self.assertTrue(ok, text)
        self.assertEqual(self.count(), 1)
        self.assertEqual(text, f"$ {cmd}\n[exit 0]\nfine")
        self.assertEqual(logs, [HERE])
        self.assertFalse(self.followups.exists())

    def test_an_interrupted_command_keeps_its_output_without_blaming_the_test(self):
        cmd = ('echo a >"${AK_RAN:-/dev/null}"; test -s runs.txt && exit 0; '
               'echo ran >runs.txt; echo a >"$AK_FAILED"; echo interrupted; exit 143')
        for shard in (None, "2/2"):
            with self.subTest(shard=shard):
                self.runs.write_text("")
                flaky, exits = [], []
                ok, text = gate.run_done_when(
                    [cmd], self.root, self.run_dir / "donewhen.log", set(), limit=30,
                    run_dir=self.run_dir, shard=shard, only=["a"] if shard else None,
                    flaky=flaky, exits=exits)
                self.assertTrue(ok, text)
                self.assertEqual(exits, [[143, 0]])
                self.assertIn("interrupted", self.evidence(text, cmd)[1])
                self.assertEqual(flaky, [])

    def test_only_the_red_piece_runs_again_and_keeps_its_own_evidence(self):
        q = shlex.quote
        cmd = (f'echo "$AK_SHARD" >> {q(str(self.runs))}; {ECHO}; '
               f'if test "$AK_SHARD" = 2/2 && test ! -f {q(str(self.root / "seen"))}; '
               f'then touch {q(str(self.root / "seen"))}; echo "FAIL: under load"; exit 1; '
               'else echo passed; fi')
        with patch.object(host, "host_readings", return_value={
                "cpus": 4, "load": 0, "free_mb": 820}):
            ok, text, logs = self.gate([cmd])
        self.assertTrue(ok)
        self.assertCountEqual(self.runs.read_text().splitlines(), ["1/2", "2/2", "2/2"])
        saved, excerpt = self.evidence(text, f"{cmd} (AK_SHARD=2/2)")
        self.assertEqual(saved.read_text(), f"{ECHOED}FAIL: under load\n")
        self.assertEqual(excerpt, "FAIL: under load")
        self.assertEqual(text.count("\n\n flaky: nested check failed"), 2)
        self.assert_one_followup(text, f"{cmd} (AK_SHARD=2/2)")
        self.assertEqual(prompts.done_when_counts(text, [cmd]), (1, 1))

    def test_a_piece_s_flaky_lines_stay_within_its_share_and_name_the_whole(self):
        # 512 bytes a record, its piece's output the other 512: the first cut falls just after a
        # newline, the second inside a letter
        said = {"1": "F" * 511 + "\nGone\n", "2": "a" + "é" * 600 + "\n"}
        for piece, lines in said.items():
            (self.root / piece).write_text(lines)
        at = f'{shlex.quote(str(self.root))}/"${{AK_SHARD%/*}}"'
        cmd = (f'if test -f {at}.seen; then echo passed; else touch {at}.seen; cat {at}; exit 1; '
               'fi')
        with patch.object(host, "host_readings", return_value={
                "cpus": 4, "load": 0, "free_mb": 820}), patch.object(turns, "PIECES_CAP", 2048):
            ok, text, _ = self.gate([cmd])
        self.assertTrue(ok, text)
        for piece, excerpt in (("1", "F" * 511), ("2", "a" + "é" * 255)):
            saved, kept = self.evidence(text, f"{cmd} (AK_SHARD={piece}/2)")
            self.assertEqual(kept, excerpt)
            self.assertEqual(saved.read_text(), said[piece])
        state = {}
        prompts.record_flakes(state, text)
        self.assertEqual(len(state["followups"]), 2)

    def test_a_stop_during_the_rerun_ends_the_gate_as_a_stop_mid_list_does(self):
        # the re-run marks the record stopped, as `ak run stop` does, and is killed by it
        stopped = self.root / "stopped.json"
        stopped.write_text(json.dumps({**self.state, "state": "stopped"}))
        record = self.run_dir / "run.json"
        cmd = self.check(f"cp {shlex.quote(str(stopped))} {shlex.quote(str(record))}; exit 143")
        after = f"echo after >> {shlex.quote(str(self.runs))}"
        with self.assertRaises(run_record.StopRequested):
            self.gate([cmd, after])
        self.assertEqual(self.runs.read_text(), "ran\nran\n")
        self.assertFalse(self.followups.exists())

    def test_a_stop_during_the_first_run_starts_no_rerun(self):
        stopped = self.root / "stopped.json"
        stopped.write_text(json.dumps({**self.state, "state": "stopped"}))
        cmd = (f"echo ran >> {shlex.quote(str(self.runs))}; "
               f"cp {shlex.quote(str(stopped))} {shlex.quote(str(self.run_dir / 'run.json'))}; "
               "exit 143")
        with self.assertRaises(run_record.StopRequested):
            self.gate([cmd])
        self.assertEqual(self.count(), 1)

    def test_a_round_s_go_red_by_what_its_tree_lacks_alone_is_no_flake(self):
        # A round's check (`chosen`) handed `live` and `gone`, a part its tree lacks: each first
        # go names `gone` as not there and failed, then ends as its case does; the last re-run,
        # handed `live` alone, passes.  Only one naming no other failure and passing all else its
        # tree holds is no flake.
        for end, flakes in (('grep -vx gone "$AK_ONLY" >"$AK_RAN"; exit 1', 0),
                            ('echo live >"$AK_RAN"; test -s runs.txt && exit 1; echo >runs.txt; '
                             'kill -TERM $$', 1),                          # dead by a signal once
                            ("exit 0", 1),                                 # `live` never named run
                            # `live` handed whole and red by a part of it
                            ('grep -vx gone "$AK_ONLY" >"$AK_RAN"; echo live::case >>"$AK_FAILED"; '
                             "exit 1", 1)):
            with self.subTest(end):
                (self.root / "suite.sh").write_text(
                    'if grep -qx gone "$AK_ONLY"; then\n'
                    '  echo gone >"$AK_NOT_THERE"; echo gone >"$AK_FAILED"\n'
                    f'  {end}\nfi\ncp "$AK_ONLY" "$AK_RAN"\n')
                ok, text = gate.run_done_when(["exec bash suite.sh"], self.root,
                                              self.run_dir / "donewhen.log", set(), limit=30,
                                              shard="1/1", only=["gone", "live"], chosen=True)
                self.assertTrue(ok, text)
                state = {}
                prompts.record_flakes(state, text)
                self.assertEqual(len(state.get("followups", [])), flakes, text)

    def test_a_round_s_go_whose_tree_holds_none_of_its_tests_is_neither_pass_nor_fail(self):
        # A round's check (`chosen`) handed only `gone`: a first go naming it as not there and
        # not as run runs no re-run, which would be handed none; one a signal ended named what it
        # reached, so its re-run is handed `gone` again and decides; one naming it as run and
        # failed too is a red, its re-run going as any.
        for end, answer, goes in (("", None, 1), ("kill -TERM $$", False, 2),
                                  ('test "$(wc -l <runs.txt)" = 1 && kill -TERM $$', None, 2),
                                  ('echo gone >"$AK_RAN"; echo gone >"$AK_FAILED"; exit 1', False,
                                   2)):
            with self.subTest(end):
                self.runs.write_text("")
                (self.root / "suite.sh").write_text(
                    f'echo ran >>{shlex.quote(str(self.runs))}; echo gone >"$AK_NOT_THERE"\n{end}\n')
                ok, text = gate.run_done_when(["exec bash suite.sh"], self.root,
                                              self.run_dir / "donewhen.log", set(), limit=30,
                                              shard="1/1", only=["gone"], chosen=True)
                self.assertIs(ok, answer, text)
                self.assertEqual(self.count(), goes, text)
        # a check of no chosen tests is red by its exit, whatever an earlier go left in `absent`
        ok, text = gate.run_done_when(["exit 7"], self.root, self.run_dir / "donewhen.log", set(),
                                      limit=30, absent=["gone"])
        self.assertIs(ok, False, text)

    def test_an_interrupted_chosen_go_hands_its_re_run_all_its_tests_and_failed_parts_it_ran(self):
        # A round's check whose first go a signal, the shell or its suite's pace stopped named
        # what it reached, not what its tree lacks: its re-run is handed `live` and `gone` again,
        # in order, then each part of them it named failed and showed ran (`live::case` inside
        # `live` run, `live::group` around a part run; never by a sibling or a file around it),
        # which that re-run must name as run too, and decides.  Only that re-run, run to its end,
        # passing all else and naming no other failure, tells what the tree lacks; the rest then
        # goes once more and decides, and where none is left the check is neither pass nor fail.
        # A test any of these goes named as run or showed ran failing, or one with a part so
        # named, is never gone; a failure inside a handed test run, named as not there too, could
        # be either, so it is red.  No interruption makes a test flaky.
        q, goes, both = shlex.quote, self.root / "goes.txt", ["live", "gone"]
        first, ran = 'echo live >"$AK_RAN"; echo gone >"$AK_NOT_THERE"', 'cp "$AK_ONLY" "$AK_RAN"'
        failing = f'{ran}; echo gone >"$AK_FAILED"; exit 1'
        named, part = f'{ran}; echo gone >"$AK_FAILED"', 'echo live >"$AK_RAN"; echo live::case'
        needs = f'{ran}; grep -qx live "$AK_ONLY" || exit 0; echo gone >"$AK_FAILED"; exit 1'
        lost = 'cp "$AK_ONLY" "$AK_NOT_THERE"; cp "$AK_ONLY" "$AK_FAILED"'
        vanished = 'printf "live\\ngone\\n" >"$AK_NOT_THERE"; exit 1'
        half_vanished = 'echo gone >>"$AK_RAN"; echo live >"$AK_NOT_THERE"; exit 1'

        def removed(replay="", clean=""):
            # `gone` handed is not there, its go red; `clean` runs on a go not handed it
            return ('grep -vx gone "$AK_ONLY" >"$AK_RAN"\nif grep -qx gone "$AK_ONLY"; then '
                    f'{replay}echo gone >>"$AK_NOT_THERE"; exit 1; fi\n{clean}')

        pace = 2

        def run(early, then, cut, heavy=False, only=both):
            goes.write_text("")
            (self.root / "suite.sh").write_text(
                f'tr "\\n" " " <"$AK_ONLY" >>{q(str(goes))}; echo >>{q(str(goes))}\n'
                f'if test "$(wc -l <{q(str(goes))})" = 1; then {early}\n{cut}\nfi\n{then}\n')
            flaky, exits = [], []
            with patch.object(gate, "quiet_window", return_value=pace):
                ok, text = gate.run_done_when(
                    ["exec bash suite.sh"], self.root, self.run_dir / "donewhen.log", set(),
                    limit=30, heavy=heavy, shard="1/1", only=only, flaky=flaky, exits=exits,
                    chosen=True)
            return ok, exits, [line.split() for line in goes.read_text().splitlines()], flaky

        for cut, code in (("exit 143", 143), ("kill -TERM $$", -signal.SIGTERM)):
            for early, then, answer, later, after, *parts in (
                    (first, ran, True, [0], []),
                    (first, failing, False, [1], []),
                    (first, f'{first}; echo live >"$AK_FAILED"; exit 1', False, [1], []),
                    (first, removed(), True, [1, 0], [["live"]]),
                    (first, removed('echo cleanup | tee -a "$AK_RAN" >"$AK_FAILED"; '), False,
                     [1], []),
                    (first, removed('echo live::case | tee -a "$AK_RAN" >"$AK_FAILED"; '), False,
                     [1], []),
                    (first, removed('echo gone::case | tee "$AK_NOT_THERE" >"$AK_FAILED"; '),
                     True, [1, 0], [["live"]]),
                    ("", 'cp "$AK_ONLY" "$AK_NOT_THERE"; exit 1', None, [1], []),
                    ("", 'cp "$AK_ONLY" "$AK_NOT_THERE"; echo live::case | tee -a "$AK_NOT_THERE" '
                         '>"$AK_FAILED"; exit 1', None, [1], []),
                    ("", 'cp "$AK_ONLY" "$AK_NOT_THERE"; echo cleanup | tee "$AK_RAN" '
                         '>"$AK_FAILED"; exit 1', False, [1], []),
                    # `live` named as not there though it, or a part of it, was named as run on
                    # the first go or this one, beside `gone` not there or run
                    *((early, f"{now}{then}", False, [1], []) for then in (vanished, half_vanished)
                      for early, now in ((first, ""), ('echo live::case >"$AK_RAN"', ""),
                                         ("", 'echo live >"$AK_RAN"; '),
                                         ("", 'echo live::case >"$AK_RAN"; '))),
                    ('echo live::case >"$AK_RAN"',
                     removed(clean='echo live::case >"$AK_NOT_THERE"'), False, [1, 0], [["live"]]),
                    (first, removed('echo live::group::case >>"$AK_RAN"; ',
                                    'echo live::group >"$AK_NOT_THERE"'), False, [1, 0],
                     [["live"]]),
                    (first, f"{ran}; {cut}", False, [code], []),
                    # `gone` failing only after `live`, its setup, is no flake run alone
                    (named, needs, False, [1], []),
                    (named, f"{ran}; {cut}", False, [code], []),
                    ('echo live >"$AK_RAN"; echo gone >"$AK_FAILED"', removed(), True, [1, 0],
                     [["live"]]),
                    (f'{part} >"$AK_FAILED"', ran, True, [0], [], "live::case"),
                    (f'{part} >"$AK_FAILED"', 'grep -vx live::case "$AK_ONLY" >"$AK_RAN"', False,
                     [0], [], "live::case"),
                    (f'{part} >"$AK_FAILED"', removed(), True, [1, 0], [["live", "live::case"]],
                     "live::case"),
                    ('echo live::group::case >"$AK_RAN"; echo live::group >"$AK_FAILED"', ran, True,
                     [0], [], "live::group"),
                    ('echo live::group >"$AK_RAN"; echo live::group#bad >"$AK_FAILED"', ran, True,
                     [0], [], "live::group#bad"),
                    (f'{first}; echo gone::old >"$AK_FAILED"',
                     removed('echo gone#old >"$AK_FAILED"; '), True, [1, 0], [["live"]]),
                    (lost, ran, True, [0], []),
                    (lost, f"{lost}; exit 1", None, [1], []),
                    (f'{part} | tee "$AK_NOT_THERE" >"$AK_FAILED"', 'grep -vx live::case '
                     '"$AK_ONLY" >"$AK_RAN"; echo live::case | tee "$AK_NOT_THERE" >"$AK_FAILED"',
                     False, [0], [], "live::case"),
                    ("", f'{ran}; echo live::case | tee "$AK_NOT_THERE" >"$AK_FAILED"', False, [0],
                     []),
                    (first, f'{ran}; echo live::case >"$AK_FAILED"', False, [0], [])):
                with self.subTest(cut=cut, early=early, then=then):
                    self.assertEqual(run(early, then, cut), (
                        answer, [[code, *later]], [both, both + parts, *after], []))
        # Spend the first go's silence window only after it has written all its reports.
        # The real watchdog stops it and the re-run gets the rest of the silence limit.
        hung = self.root / "hung"
        self.clock.monotonic = lambda: pace if hung.exists() else 0
        with patch.object(worker, "ACTIVITY_POLL", .01):
            for early, then, answer, end in ((first, failing, False, 1), (named, needs, False, 1),
                                             (lost, ran, True, 0)):
                self.assertEqual(run(early, then, ": >hung; exec sleep infinity", heavy=True),
                                 (answer, [[None, end]], [both, both], []))
                hung.unlink()
        # a file named as run around a test it names as not there shows no run of that test
        gone = 'echo file::gone | tee "$AK_NOT_THERE" >"$AK_FAILED"'
        self.assertEqual(run(f'echo file >"$AK_RAN"; {gone}', f'echo live >"$AK_RAN"; grep -qx '
                             f'file::gone "$AK_ONLY" || exit 0; {gone}; exit 1', "exit 143",
                             only=["live", "file::gone"]),
                         (True, [[143, 1, 0]], [["live", "file::gone"]] * 2 + [["live"]], []))

    def test_a_red_chosen_go_runs_again_just_the_tests_it_named_failed(self):
        # A red chosen go hands its second go only the handed tests (or parts of them) it named
        # failed, once every handed test ran; failed parts named in AK_NOT_THERE are left out.
        q, seen, goes = shlex.quote, self.root / "seen", self.root / "goes.txt"

        def run(body, only=("a", "b"), chosen=True):
            seen.unlink(missing_ok=True)
            goes.write_text("")
            (self.root / "suite.sh").write_text(
                f'tr "\\n" " " <"$AK_ONLY" >>{q(str(goes))}; echo >>{q(str(goes))}\n{body}\n')
            flaky = []
            ok, text = gate.run_done_when(["exec bash suite.sh"], self.root,
                                          self.run_dir / "donewhen.log", set(), limit=30,
                                          run_dir=self.run_dir, shard="1/1", only=list(only),
                                          flaky=flaky, chosen=chosen)
            return ok, text, flaky, [line.split() for line in goes.read_text().splitlines()]

        for failed, chosen, second in (("a", True, ["a"]), ("b::case", True, ["b::case"]),
                                       ("b#block", True, ["b#block"]), ("", True, ["a", "b"]),
                                       ("c", True, ["a", "b"]), ("a", False, ["a", "b"])):
            with self.subTest(failed=failed, chosen=chosen):
                label = failed or "unknown"
                ok, text, flaky, handed = run(
                    f'cp "$AK_ONLY" "$AK_RAN"\nif test ! -f {q(str(seen))}; then touch '
                    f'{q(str(seen))}; ' + (f'echo {q(failed)} >"$AK_FAILED"; ' if failed else "")
                    + f'echo "FAIL: {label}"; exit 1; fi', chosen=chosen)
                expected = [["a", "b"], second] + ([["a", "b"]] if second != ["a", "b"] else [])
                self.assertEqual(handed, expected)
                self.assertTrue(ok, text)
                self.assertEqual(flaky, [failed] if failed else [])
                self.assertIn(f"FAIL: {label}", self.evidence(text, "exec bash suite.sh")[1])
        # Failing again on the narrowed second go decides the check red with no flaky record.
        ok, text, flaky, handed = run('cp "$AK_ONLY" "$AK_RAN"; echo a >"$AK_FAILED"; exit 1')
        self.assertEqual((ok, handed, flaky), (False, [["a", "b"], ["a"]], []))
        self.assertNotIn("flaky:", text)
        # Stopping before every handed test ran (fail-fast) hands the whole set again so `b` runs.
        ok, text, _, handed = run(
            f'if test ! -f {q(str(seen))}; then touch {q(str(seen))}; echo a >"$AK_RAN"; '
            'echo a >"$AK_FAILED"; exit 1; fi\ncp "$AK_ONLY" "$AK_RAN"; '
            'grep -qx b "$AK_ONLY" && { echo b >"$AK_FAILED"; exit 1; }')
        self.assertEqual((ok, handed), (False, [["a", "b"], ["a", "b"]]))
        # Failed parts named in AK_NOT_THERE are left out, of the re-run and of the flaky tests,
        # falling back to the whole set if none remain; an interrupted go (128) hands all again
        # and makes no test flaky.
        for names, code, second in ((["a::gone"], 1, ["a", "b", "c"]), (["a::gone", "b"], 1, ["b"]),
                                    (["a::gone", "a::real"], 1, ["a::real"]),
                                    (["a::gone", "a::real", "b"], 1, ["a::real", "b"]),
                                    (["a::gone", "a::gone::sub"], 1, ["a::gone::sub"]),
                                    (["a::gone", "a::gone#sub"], 1, ["a::gone#sub"]),
                                    (["a"], 128, ["a", "b", "c"])):
            with self.subTest(names=names, code=code):
                ok, text, flaky, handed = run(
                    f'cp "$AK_ONLY" "$AK_RAN"\nif test ! -f {q(str(seen))}; then touch '
                    f'{q(str(seen))}; echo a::gone >"$AK_NOT_THERE"; printf "%s\\n" '
                    f'{" ".join(map(q, names))} >"$AK_FAILED"; exit {code}; fi',
                    only=("a", "b", "c"))
                expected = [["a", "b", "c"], second] + ([["a", "b", "c"]]
                                                        if second != ["a", "b", "c"] else [])
                self.assertEqual((ok, handed), (True, expected), text)
                self.assertEqual(flaky, [name for name in names if code == 1 and name != "a::gone"],
                                 text)

    def test_a_red_chosen_go_that_stopped_early_runs_again_its_failed_and_unrun_tests(self):
        # A red chosen go that stopped before `c`, as a runner stopping at its first failure
        # does, hands its second go what it named failed and `c`, which it never ran: `a` passed.
        q, seen, goes = shlex.quote, self.root / "seen", self.root / "goes.txt"

        def run(failed):
            seen.unlink(missing_ok=True)
            goes.write_text("")
            (self.root / "suite.sh").write_text(
                f'tr "\\n" " " <"$AK_ONLY" >>{q(str(goes))}; echo >>{q(str(goes))}\n'
                f'if test ! -f {q(str(seen))}; then touch {q(str(seen))}; printf "a\\nb\\n" '
                f'>"$AK_RAN"; echo {q(failed)} >"$AK_FAILED"; exit 1; fi\n'
                'cp "$AK_ONLY" "$AK_RAN"\n')
            flaky = []
            ok, text = gate.run_done_when(["exec bash suite.sh"], self.root,
                                          self.run_dir / "donewhen.log", set(), limit=30,
                                          run_dir=self.run_dir, shard="1/1", only=["a", "b", "c"],
                                          flaky=flaky, chosen=True)
            return ok, text, flaky, [line.split() for line in goes.read_text().splitlines()]

        ok, text, flaky, handed = run("b")
        self.assertEqual(handed, [["a", "b", "c"], ["b", "c"], ["a", "b", "c"]])
        self.assertTrue(ok, text)
        self.assertEqual(flaky, ["b"])
        self.assertEqual(run("b::case")[3], [["a", "b", "c"], ["b::case", "c"], ["a", "b", "c"]])

    def test_a_selection_naming_a_test_run_and_failed_is_red_whatever_it_exited(self):
        # Exiting 0 naming `a` both as run and as failed, a chosen go is red as a runner's red
        # is, its raw exit kept: on its first go, its narrowed one (handed only what failed), its
        # whole one, and where it names `a`, or `a` handed alone and its part `a[x]` failing, as
        # not there too; one later passing recovers as any red does.
        q, seen, goes = shlex.quote, self.root / "seen", self.root / "goes.txt"

        def run(body, chosen=True, only=("a", "b")):
            seen.unlink(missing_ok=True)
            goes.write_text("")
            (self.root / "suite.sh").write_text(
                f'tr "\\n" " " <"$AK_ONLY" >>{q(str(goes))}; echo >>{q(str(goes))}\n'
                f'cp "$AK_ONLY" "$AK_RAN"\n{body}\nexit 0\n')
            flaky, exits = [], []
            ok, text = gate.run_done_when(["exec bash suite.sh"], self.root,
                                          self.run_dir / "donewhen.log", set(), limit=30,
                                          run_dir=self.run_dir, shard="1/1", only=list(only),
                                          flaky=flaky, exits=exits, chosen=chosen)
            return (ok, exits, [line.split() for line in goes.read_text().splitlines()],
                    flaky), text

        first = f'test -f {q(str(seen))} || {{ touch {q(str(seen))}; echo a >"$AK_FAILED"; }}'
        for body, expected in (
                ('echo a >"$AK_FAILED"', (False, [[0, 0]], [["a", "b"], ["a"]], [])),
                ('echo a >"$AK_FAILED"; echo a >"$AK_NOT_THERE"',
                 (False, [[0, 0]], [["a", "b"], ["a"]], [])),
                (first, (True, [[0, 0, 0]], [["a", "b"], ["a"], ["a", "b"]], ["a"])),
                (f'test -f {q(str(seen))} || {{ touch {q(str(seen))}; echo a >"$AK_FAILED"; '
                 'exit 1; }\ngrep -qx b "$AK_ONLY" && echo a >"$AK_FAILED"',
                 (False, [[1, 0, 0]], [["a", "b"], ["a"], ["a", "b"]], ["a"]))):
            with self.subTest(body):
                answer, text = run(body)
                self.assertEqual(answer, expected, text)
                if not answer[0]:
                    self.assertIn("[shown run (AK_RAN) and named as failed (AK_FAILED): a]", text)
        answer, text = run('echo a >"$AK_NOT_THERE"; echo "a[x]" | tee "$AK_RAN" >"$AK_FAILED"',
                           only=["a"])
        self.assertEqual(answer, (False, [[0]], [["a"]], []), text)
        self.assertIn("[shown run (AK_RAN) and named as failed (AK_FAILED): a[x]]", text)
        for failed in ("a", "a::case", "a#case"):
            with self.subTest(failed=failed):
                body = f'echo {failed} >"$AK_FAILED"'
                self.assertEqual(run(body)[0], (False, [[0, 0]], [["a", "b"], [failed]], []))
                self.assertEqual(run(body, chosen=False)[0],
                                 (False, [[0, 0]], [["a", "b"]] * 2, []))


if __name__ == "__main__":
    unittest.main()
