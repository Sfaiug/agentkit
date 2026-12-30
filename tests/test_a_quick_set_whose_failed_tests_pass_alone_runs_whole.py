"""A quick set whose failed tests pass alone runs whole once more, and that go decides.

Offline: Sandbox HOME, a stand-in shell command driven through real `gate.run_done_when` with
`chosen=True`, and an injected clock for ceiling exhaustion.
"""

import contextlib
import json
import os
from pathlib import Path
import shlex
import sqlite3
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from fixtures.sandbox import Sandbox
from agentkit import config, gate, gitcall, history, prompts
from agentkit import record as run_record

SHA = "a" * 40


class QuickSetRunsWholeOnceMore(Sandbox):
    def setUp(self):
        super().setUp()
        # a worker running this file carries its run's marker, which the gate's end sweeps;
        # AK_MAX_RUNS=0 takes no gate turn
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        self.stack.enter_context(patch.object(gitcall, "dirty_paths", return_value=[]))
        config.RUNS.mkdir(parents=True, exist_ok=True)
        self.run_id = "20260101-0900-quick-whole"
        self.run_dir = config.RUNS / self.run_id
        self.run_dir.mkdir()
        self.state = {"run_id": self.run_id, "title": "quick-whole", "state": "running",
                      "verdict": None, "repo": "/home/fixture/code/acme",
                      **run_record.process_owner(), "started_at": 10000.0, "round_summaries": []}
        run_record.save_state(self.run_dir, self.state)
        history.start_run(self.run_id, repo="acme")
        self.goes = self.root / "goes.txt"

    def run_quick(self, body, *, only=("a", "b"), tree=SHA, limit=30):
        q = shlex.quote
        self.goes.write_text("")
        (self.root / "suite.sh").write_text(
            f'tr "\\n" " " <"$AK_ONLY" >>{q(str(self.goes))}; echo >>{q(str(self.goes))}\n{body}\n')
        flaky = []
        ok, text = gate.run_done_when(
            ["exec bash suite.sh"], self.root, self.run_dir / "donewhen.log", set(),
            limit=limit, run_dir=self.run_dir, shard="1/1", only=list(only),
            flaky=flaky, checked=(self.run_dir, 1, "chosen", tree), chosen=True)
        handed = [line.split() for line in self.goes.read_text().splitlines()]
        return ok, text, flaky, handed

    def check_rows(self, tree=SHA):
        with contextlib.closing(sqlite3.connect(history.path())) as db:
            return db.execute(
                "SELECT exit, narrow FROM checks WHERE run_id=? AND kind='chosen' AND tree=? "
                "ORDER BY rowid", (self.run_id, tree)).fetchall()

    def red_rows(self, tree=SHA):
        with contextlib.closing(sqlite3.connect(history.path())) as db:
            return db.execute(
                "SELECT test, flaky FROM test_reds WHERE run_id=? AND kind='chosen' AND tree=? "
                "ORDER BY rowid", (self.run_id, tree)).fetchall()

    def test_red_last_go_ends_red_with_reason_and_flaky_record(self):
        # Fails whenever both `a` and `b` are handed, naming `b` failed and both run; passes alone.
        body = (
            'cp "$AK_ONLY" "$AK_RAN"\n'
            'if grep -qx a "$AK_ONLY" && grep -qx b "$AK_ONLY"; then\n'
            '  echo b >"$AK_FAILED"; echo "FAIL: b needs a"; exit 1\n'
            'fi\necho "PASS: alone"\n')
        ok, text, flaky, handed = self.run_quick(body)
        self.assertFalse(ok, text)
        self.assertEqual(handed, [["a", "b"], ["b"], ["a", "b"]])
        self.assertEqual(flaky, ["b"])
        self.assertIn(f"$ exec bash suite.sh\n[exit 1]\n{gate.NEEDS_BEFORE}\n", text)
        self.assertEqual(text.count("\nflaky: "), 1, text)
        self.assertEqual(self.check_rows(), [(1, 0), (0, 1), (1, 0)])
        self.assertFalse(history.check_passed(self.run_id, "chosen", SHA))
        self.assertEqual(self.red_rows(), [("b", 1), ("b", 0)])
        state = {}
        prompts.record_flakes(state, text)
        self.assertEqual(len(state.get("followups", [])), 1, text)

    def test_green_last_go_ends_green_with_flaky_record_and_no_reason(self):
        # Fails on go 1 with both, passes on go 2 with `b` alone, passes on go 3 with both.
        q = shlex.quote
        seen = self.root / "seen"
        body = (
            'cp "$AK_ONLY" "$AK_RAN"\n'
            f'if test ! -f {q(str(seen))} && grep -qx a "$AK_ONLY" && grep -qx b "$AK_ONLY"; then\n'
            f'  touch {q(str(seen))}; echo b >"$AK_FAILED"; echo "FAIL: flake"; exit 1\n'
            'fi\necho "PASS"\n')
        ok, text, flaky, handed = self.run_quick(body)
        self.assertTrue(ok, text)
        self.assertEqual(handed, [["a", "b"], ["b"], ["a", "b"]])
        self.assertEqual(flaky, ["b"])
        self.assertNotIn(gate.NEEDS_BEFORE, text)
        self.assertEqual(text.count("\nflaky: "), 1, text)
        self.assertEqual(self.check_rows(), [(1, 0), (0, 1), (0, 0)])
        self.assertTrue(history.check_passed(self.run_id, "chosen", SHA))
        self.assertEqual(self.red_rows(), [("b", 1)])

    def test_lacked_test_stays_out_of_the_last_go(self):
        # `gone` is named not there on go 1; go 2 gets `b` and passes; go 3 gets `a` and `b` only.
        body = (
            'if grep -qx gone "$AK_ONLY"; then\n'
            '  echo gone >"$AK_NOT_THERE"; echo gone >>"$AK_FAILED"\n'
            'fi\n'
            'grep -vx gone "$AK_ONLY" >"$AK_RAN"\n'
            'if grep -qx a "$AK_ONLY" && grep -qx b "$AK_ONLY"; then\n'
            '  echo b >>"$AK_FAILED"; echo "FAIL: b after a"; exit 1\n'
            'fi\n')
        ok, text, flaky, handed = self.run_quick(body, only=("gone", "a", "b"))
        self.assertFalse(ok, text)
        self.assertEqual(handed, [["gone", "a", "b"], ["b"], ["a", "b"]])
        self.assertEqual(flaky, ["b"])
        self.assertIn(f"[exit 1]\n{gate.NEEDS_BEFORE}\n", text)
        self.assertEqual(self.check_rows(), [(1, 0), (0, 1), (1, 0)])
        self.assertFalse(history.check_passed(self.run_id, "chosen", SHA))

    def test_unnarrowed_rerun_stays_the_last_go(self):
        # Naming no failed test hands the re-run everything again, so it stays the last go.
        q = shlex.quote
        seen = self.root / "seen"
        body = (
            'cp "$AK_ONLY" "$AK_RAN"\n'
            f'if test ! -f {q(str(seen))}; then touch {q(str(seen))}; echo "FAIL"; exit 1; fi\n')
        ok, text, flaky, handed = self.run_quick(body)
        self.assertTrue(ok, text)
        self.assertEqual(handed, [["a", "b"], ["a", "b"]])
        self.assertEqual(flaky, [])
        self.assertNotIn(gate.NEEDS_BEFORE, text)
        self.assertEqual(self.check_rows(), [(1, 0), (0, 0)])
        self.assertTrue(history.check_passed(self.run_id, "chosen", SHA))

    def test_ceiling_spent_before_last_go_ends_red_and_not_passed(self):
        # Ceiling runs out once go 2 ends: go 3 never starts, check ends red, `b` stays flaky,
        # and history.check_passed does not mistake the passing narrowed go for a green check.
        body = (
            'cp "$AK_ONLY" "$AK_RAN"\n'
            'if grep -qx a "$AK_ONLY" && grep -qx b "$AK_ONLY"; then\n'
            '  echo b >"$AK_FAILED"; echo "FAIL: b"; exit 1\n'
            'fi\n')
        now, real_time = [0.0], gate.time

        class Clock:
            def monotonic(self):
                return now[0]

            def __getattr__(self, name):
                return getattr(real_time, name)

        real_run_suite = gate.run_suite

        def advancing(*args, **kwargs):
            result = real_run_suite(*args, **kwargs)
            now[0] += 20.0  # limit=30: go 1 leaves 10s, go 2 leaves -10s before go 3
            return result

        with patch.object(gate, "time", Clock()), \
                patch.object(gate, "run_suite", side_effect=advancing):
            ok, text, flaky, handed = self.run_quick(body, limit=30)
        self.assertFalse(ok, text)
        self.assertEqual(handed, [["a", "b"], ["b"]])
        self.assertEqual(flaky, ["b"])
        self.assertIn("[not run: the done-when limit was already spent]", text)
        self.assertIn("before it could start", text)
        self.assertNotIn("[killed at the limit]", text)
        self.assertNotIn(gate.NEEDS_BEFORE, text)
        self.assertIn("\nflaky: ", text)
        self.assertEqual(self.check_rows(), [(1, 0), (0, 1)])
        self.assertFalse(history.check_passed(self.run_id, "chosen", SHA))
        self.assertEqual(self.red_rows(), [("b", 1)])

    def test_stop_before_last_go_does_not_mark_check_passed(self):
        # A stop landing during go 2 prevents go 3; check_passed stays False on resume and `b`
        # still keeps its flaky history row.
        q = shlex.quote
        stopped = self.root / "stopped.json"
        stopped.write_text(json.dumps({**self.state, "state": "stopped"}))
        record = self.run_dir / "run.json"
        body = (
            'cp "$AK_ONLY" "$AK_RAN"\n'
            'if grep -qx a "$AK_ONLY" && grep -qx b "$AK_ONLY"; then\n'
            '  echo b >"$AK_FAILED"; echo "FAIL: b"; exit 1\n'
            'fi\n'
            f'cp {q(str(stopped))} {q(str(record))}\n')
        with self.assertRaises(run_record.StopRequested):
            self.run_quick(body)
        self.assertEqual([line.split() for line in self.goes.read_text().splitlines()],
                         [["a", "b"], ["b"]])
        self.assertEqual(self.check_rows(), [(1, 0), (0, 1)])
        self.assertFalse(history.check_passed(self.run_id, "chosen", SHA))
        self.assertEqual(self.red_rows(), [("b", 1)])

    def test_flaky_test_reported_again_on_whole_go_is_counted_once(self):
        # Go 1 fails naming `b`, go 2 passes `b` alone, go 3 passes whole and also names `b` in
        # AK_FLAKY: `b` is recorded flaky once in both `flaky` and history.
        q = shlex.quote
        seen = self.root / "seen"
        body = (
            'cp "$AK_ONLY" "$AK_RAN"\n'
            f'if test ! -f {q(str(seen))}; then\n'
            f'  touch {q(str(seen))}; echo b >"$AK_FAILED"; echo "FAIL: b"; exit 1\n'
            'fi\n'
            'if grep -qx a "$AK_ONLY" && grep -qx b "$AK_ONLY"; then\n'
            '  echo b >"$AK_FLAKY"\n'
            'fi\n')
        ok, text, flaky, handed = self.run_quick(body)
        self.assertTrue(ok, text)
        self.assertEqual(handed, [["a", "b"], ["b"], ["a", "b"]])
        self.assertEqual(flaky, ["b"])
        self.assertEqual(self.red_rows(), [("b", 1)])
        audit, _, _ = history.test_audit("acme")
        self.assertEqual(audit["b"]["flakes"], 1)

    def test_flaky_row_is_committed_before_whole_go_starts(self):
        # Even if the process is killed (SIGKILL) mid-go-3, go 2's flaky row is already on disk.
        body = (
            'cp "$AK_ONLY" "$AK_RAN"\n'
            'if grep -qx a "$AK_ONLY" && grep -qx b "$AK_ONLY"; then\n'
            '  echo b >"$AK_FAILED"; echo "FAIL: b"; exit 1\n'
            'fi\n')
        seen_on_go3, calls, real_run_suite = [], [0], gate.run_suite

        def spy(*args, **kwargs):
            calls[0] += 1
            if calls[0] == 3:
                seen_on_go3.extend(self.red_rows())
            return real_run_suite(*args, **kwargs)

        with patch.object(gate, "run_suite", side_effect=spy):
            ok, text, flaky, handed = self.run_quick(body)
        self.assertFalse(ok, text)
        self.assertEqual(handed, [["a", "b"], ["b"], ["a", "b"]])
        self.assertEqual(seen_on_go3, [("b", 1)])

    def test_red_last_go_after_unrun_retry_does_not_claim_failed_tests_passed_alone(self):
        # Go 1 stops at `b`, never running `c`; go 2 passes handed `b` and `c`; go 3 fails whole.
        body = (
            'if grep -qx c "$AK_ONLY" && ! grep -qx a "$AK_ONLY"; then\n'
            '  cp "$AK_ONLY" "$AK_RAN"; echo "PASS: b and c"; exit 0\n'
            'fi\n'
            'grep -vx c "$AK_ONLY" >"$AK_RAN"; echo b >"$AK_FAILED"; echo "FAIL: b"; exit 1\n')
        ok, text, flaky, handed = self.run_quick(body, only=("a", "b", "c"))
        self.assertFalse(ok, text)
        self.assertEqual(handed, [["a", "b", "c"], ["b", "c"], ["a", "b", "c"]])
        self.assertEqual(flaky, ["b"])
        self.assertIn(f"$ exec bash suite.sh\n[exit 1]\n{gate.PASSED_WITH_UNRUN}\n", text)
        self.assertNotIn("its failed tests passed run alone", text)
        self.assertEqual(self.check_rows(), [(1, 0), (0, 1), (1, 0)])
        self.assertFalse(history.check_passed(self.run_id, "chosen", SHA))
        self.assertEqual(self.red_rows(), [("b", 1), ("b", 0)])

    def test_green_last_go_after_unrun_retry_prints_neither_reason(self):
        q = shlex.quote
        seen = self.root / "seen"
        body = (
            f'if test ! -f {q(str(seen))} && grep -qx a "$AK_ONLY"; then\n'
            f'  touch {q(str(seen))}; grep -vx c "$AK_ONLY" >"$AK_RAN"\n'
            '  echo b >"$AK_FAILED"; echo "FAIL: b"; exit 1\n'
            'fi\ncp "$AK_ONLY" "$AK_RAN"; echo "PASS"\n')
        ok, text, flaky, handed = self.run_quick(body, only=("a", "b", "c"))
        self.assertTrue(ok, text)
        self.assertEqual(handed, [["a", "b", "c"], ["b", "c"], ["a", "b", "c"]])
        self.assertEqual(flaky, ["b"])
        self.assertNotIn(gate.NEEDS_BEFORE, text)
        self.assertNotIn(gate.PASSED_WITH_UNRUN, text)

    def test_ceiling_spent_after_unrun_retry_ends_red_and_not_passed(self):
        body = (
            'if grep -qx c "$AK_ONLY" && ! grep -qx a "$AK_ONLY"; then\n'
            '  cp "$AK_ONLY" "$AK_RAN"; exit 0\n'
            'fi\n'
            'grep -vx c "$AK_ONLY" >"$AK_RAN"; echo b >"$AK_FAILED"; exit 1\n')
        now, real_time, real_run_suite = [0.0], gate.time, gate.run_suite

        class Clock:
            def monotonic(self):
                return now[0]

            def __getattr__(self, name):
                return getattr(real_time, name)

        def advancing(*args, **kwargs):
            result = real_run_suite(*args, **kwargs)
            now[0] += 20.0
            return result

        with patch.object(gate, "time", Clock()), \
                patch.object(gate, "run_suite", side_effect=advancing):
            ok, text, flaky, handed = self.run_quick(body, only=("a", "b", "c"), limit=30)
        self.assertFalse(ok, text)
        self.assertEqual(handed, [["a", "b", "c"], ["b", "c"]])
        self.assertEqual(flaky, ["b"])
        self.assertIn("[not run: the done-when limit was already spent]", text)
        self.assertNotIn(gate.NEEDS_BEFORE, text)
        self.assertNotIn(gate.PASSED_WITH_UNRUN, text)
        self.assertFalse(history.check_passed(self.run_id, "chosen", SHA))

    def test_red_last_go_only_claims_needs_before_when_a_passed_alone_test_fails_again(self):
        # Go 1 fails naming `b`; go 2 passes `b` alone; go 3 fails naming `last_failed`.
        q = shlex.quote
        for last_failed, note in (
            (["a"], gate.PASSED_ALONE),
            ([], gate.PASSED_ALONE),
            (["a", "b"], gate.NEEDS_BEFORE),
            (["b::part"], gate.NEEDS_BEFORE),
        ):
            with self.subTest(last_failed=last_failed):
                seen = self.root / f"seen-{len(last_failed)}-{''.join(last_failed).replace(':', '_')}"
                write_last = "".join(f'echo {q(test)} >>"$AK_FAILED"\n' for test in last_failed)
                body = (
                    'cp "$AK_ONLY" "$AK_RAN"\n'
                    'if grep -qx a "$AK_ONLY" && grep -qx b "$AK_ONLY"; then\n'
                    f'  if test ! -f {q(str(seen))}; then\n'
                    f'    touch {q(str(seen))}; echo b >"$AK_FAILED"; echo "FAIL: first"; exit 1\n'
                    '  fi\n'
                    f'  {write_last}echo "FAIL: last"; exit 1\n'
                    'fi\necho "PASS: alone"\n')
                ok, text, flaky, handed = self.run_quick(body)
                self.assertFalse(ok, text)
                self.assertEqual(handed, [["a", "b"], ["b"], ["a", "b"]])
                self.assertEqual(flaky, ["b"])
                self.assertIn(f"$ exec bash suite.sh\n[exit 1]\n{note}\n", text)
                self.assertEqual(gate.NEEDS_BEFORE in text, note == gate.NEEDS_BEFORE)
                self.assertEqual(gate.PASSED_ALONE in text, note == gate.PASSED_ALONE)

    def test_malformed_sibling_case_still_retries_valid_utf8_case_by_name(self):
        body = (
            'echo file.py >"$AK_RAN"\n'
            'if [ ! -f seen ]; then\n'
            '  touch seen\n'
            '  printf "file.py::case_\\357\\277\\275\\nfile.py::case_\\377\\n" >"$AK_FAILED"\n'
            '  cat "$AK_FAILED" >>"$AK_RAN"\n'
            '  exit 1\n'
            'fi\n'
            'echo file.py::other >>"$AK_RAN"\n'
            'exit 0\n')
        ok, text, flaky, handed = self.run_quick(body, only=("file.py",))
        self.assertFalse(ok, text)
        self.assertEqual(handed, [["file.py"], ["file.py::case_\ufffd", "file.py"]])
        self.assertEqual(flaky, [])
        # When that retry passes, only the real failed case (never the fallback file) is flaky.
        pass_body = body.replace('echo file.py::other >>"$AK_RAN"',
                                 'printf "file.py::case_\\357\\277\\275\\n" >>"$AK_RAN"')
        (self.root / "seen").unlink()
        ok, text, flaky, handed = self.run_quick(pass_body, only=("file.py",))
        self.assertTrue(ok, text)
        self.assertEqual(handed, [["file.py"], ["file.py::case_\ufffd", "file.py"]])
        self.assertEqual(flaky, ["file.py::case_\ufffd"])
        self.assertEqual(self.red_rows(), [("file.py::case_\ufffd", 1)])
        # Valid file + case failure does not schedule a third whole retry when nothing was left out.
        warm_body = (
            'printf "file.py\\nfile.py::test_order\\n" >"$AK_RAN"\n'
            'if [ -f warm ]; then unlink warm; exit 0; fi\n'
            'touch warm\ncp "$AK_RAN" "$AK_FAILED"\nexit 1\n')
        ok, text, flaky, handed = self.run_quick(warm_body, only=("file.py",))
        self.assertTrue(ok, text)
        self.assertEqual(handed, [["file.py"], ["file.py"]])


if __name__ == "__main__":
    unittest.main()
