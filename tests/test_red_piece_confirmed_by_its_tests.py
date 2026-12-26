"""A red piece of a sharded suite that names its failed tests retries just those first.

Offline: temporary HOME, injected host readings and short fixture commands; one real check
box shows the two files the contract passes.
"""

from collections import Counter
from contextlib import ExitStack
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier, Event
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import account_home
from agentkit import config, gate, record, suite_times, worker

ROOM = {"cpus": 4, "load": 0, "free_mb": 820,
        "slice_cpu_quota": 4, "slice_cpu_used": 0,
        "slice_memory_high_mb": 820, "slice_memory_used_mb": 0}
SUITE = 'printf "piece %s\\n" "${AK_SHARD:-all}"'
NAMED = ["tests/test_acme.py::test_total", "tests/test_acme.py::test_tax"]


class RedPieceConfirmedByItsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-red-named-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(account_home(self.root))
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            stack.enter_context(patch.object(config, name, self.root / name.lower()))
        stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_HOST_READINGS": json.dumps(ROOM), "AK_CGROUP_FILE": str(self.root / "no-cgroup")}))
        config.ensure_dirs()
        self.run_dir = config.RUNS / "fixture"
        self.run_dir.mkdir()
        record.save_state(self.run_dir, {"run_id": "fixture", "state": "running"})

    def suite(self, piece, *, ran_on_only=None, passed=(), **kw):
        """The suite in two pieces, `piece(shard, only, failed)` giving each attempt's exit;
        an attempt that runs only named tests sees `AK_SHARD=1/1`; all print the files `passed`."""
        calls = []

        def boxed(cmd, limit, env, output, only=None, failed=None, ran=None, **_kw):
            calls.append((env["AK_SHARD"], only))
            output.write(b"named tests\n" if only else f"piece {env['AK_SHARD']}\n".encode())
            output.write("".join(f"{suite_times.passed(name, 2)}\n" for name in passed).encode())
            code = piece(env["AK_SHARD"], only, failed)
            if only is not None and not code and ran is not None:
                ran.extend(only if ran_on_only is None else ran_on_only)
            return code, "", False

        with patch.object(worker, "boxed", side_effect=boxed):
            code, text, killed = gate.run_suite(
                SUITE, 10, cwd=self.root, activity=self.run_dir / "live.log",
                output=BytesIO(), run_dir=self.run_dir, **kw)
        self.assertEqual(sorted(calls[:2]), [("1/2", None), ("2/2", None)])
        return code, text, killed, calls[2:]

    def test_named_tests_failing_alone_make_the_piece_red_without_a_whole_retry(self):
        def piece(shard, only, failed):
            failed.extend(NAMED if shard != "2/2" else [])
            return int(shard != "2/2")

        code, text, killed, retries = self.suite(piece)
        self.assertEqual((code, killed), (1, False))
        self.assertEqual(retries, [("1/1", NAMED)])
        self.assertIn("--- AK_SHARD=1/2 ---\n[exit 1]\n"
                      "its failed tests failed again, run alone\nnamed tests", text)

    def test_named_tests_passing_alone_leave_the_whole_piece_to_decide(self):
        needs_before = ("its failed tests passed run alone: "
                        "the failure needs the tests that ran before them")
        passed_alone = "an earlier go's failed tests passed run alone"
        one, other = NAMED[:1], NAMED[1:]
        # what each whole go names as failed, None for a green one; each named test passes alone
        cases = [
            ([one, None], None),
            ([one, other, one, None], None),            # red by what passes alone: whole again
            ([one, one, one, one], needs_before),       # three times at most
            ([one, other, other, [*one, *other]], needs_before),
            ([one, other, other, one], passed_alone),
            ([one, []], passed_alone),                  # it names none: decided
        ]
        for wholes, note in cases:
            with self.subTest(wholes=wholes):
                left = iter(wholes)

                def piece(shard, only, failed):
                    if only is not None or shard == "2/2":
                        return 0
                    names = next(left)
                    failed.extend(names or [])
                    return int(names is not None)

                flaky = []
                code, text, killed, retries = self.suite(piece, flaky=flaky)
                self.assertEqual((code, killed), (int(wholes[-1] is not None), False))
                self.assertEqual(retries, [go for names in wholes[:-1]
                                           for go in (("1/1", names), ("1/2", None))])
                # failed, then passed alone, whatever after
                self.assertEqual(flaky, list(dict.fromkeys(sum(wholes[:-1], []))))
                if note is not None:
                    self.assertIn(f"--- AK_SHARD=1/2 ---\n[exit 1]\n{note}\npiece 1/2", text)
                self.assertEqual(needs_before in text, note == needs_before)
                self.assertEqual(passed_alone in text, note == passed_alone)
                self.assertIn("flaky: ", text)     # its failing output kept either way

    def test_after_its_named_tests_only_their_files_go_whole_where_every_other_passed(self):
        red, other = "tests/smoke.sh", "tests/landing.py"       # this tree, which the suite runs on, has both
        named = [f"{red}#acme"]
        alone, files, whole = ("1/1", named), ("1/1", [red]), ("1/2", None)
        for times, passed, codes, goes in (
                ([red, other, "tests/test_gone.py"], [other], [1], [alone, files]),    # the last left the tree
                ([red, other], [other], [1] * 4, [alone, files] * gate.WHOLE_AGAIN),   # red after its file's others
                ([red, other], [], [1], [alone, whole]),    # never reached, or red without a name
                ([], [other], [1], [alone, whole])):        # ak has timed none of its files yet
            with self.subTest(times=times, passed=passed, codes=codes), patch.object(
                    suite_times, "snapshot", return_value=("acme", json.dumps(dict.fromkeys(times, 2)))):
                left, flaky = iter(codes), []

                def piece(shard, only, failed):
                    code = 0 if shard == "2/2" or only == named else next(left, 0)
                    failed.extend(named * code)
                    return code

                code, text, killed, retries = self.suite(piece, passed=passed, flaky=flaky)
                self.assertEqual((code, retries, flaky), (len(codes) > 1, goes, named), text)

    def test_narrowed_go_without_the_selected_test_in_ran_does_not_claim_it_passed_alone(self):
        parent = NAMED[0].split("::")[0]
        for reported in ([], [parent]):
            with self.subTest(reported=reported):
                def piece(shard, only, failed):
                    if only is not None or shard == "2/2":
                        return 0
                    failed.append(NAMED[0])
                    return 1

                flaky = []
                code, text, killed, retries = self.suite(piece, ran_on_only=reported, flaky=flaky)
                self.assertEqual((code, killed), (1, False))
                self.assertEqual(retries, [("1/1", NAMED[:1]), ("1/2", None)])
                self.assertEqual(flaky, [])
                self.assertNotIn("failed tests passed run alone", text)
                self.assertNotIn("flaky: ", text)

    def test_a_test_not_reported_run_alone_ends_the_repeats_whatever_passed_before(self):
        for second in (NAMED[1:], NAMED):    # none, or not all, of its named tests ran alone
            with self.subTest(second=second):
                wholes, ran, flaky = iter([NAMED[:1], second, second]), [], []

                def piece(shard, only, failed):
                    if only is not None:
                        ran[:] = [test for test in only if test == NAMED[0]]
                    if only is not None or shard == "2/2":
                        return 0
                    failed.extend(next(wholes))
                    return 1

                code, _, killed, retries = self.suite(piece, ran_on_only=ran, flaky=flaky)
                self.assertEqual((code, killed), (1, False))
                self.assertEqual(retries, [("1/1", NAMED[:1]), ("1/2", None),
                                           ("1/1", second), ("1/2", None)])
                self.assertEqual(flaky, NAMED[:1])

    def test_a_red_confirmed_beside_it_ends_a_pieces_repeats(self):
        total, tax = NAMED
        # a red the target has too (`known`) leaves the check able to pass: the repeats go on
        for known, confirmed, goes in ((), {}, 2), ((), None, 2), ((total,), {}, 4):
            with self.subTest(known=known, confirmed=confirmed):
                calls = Counter()

                def piece(shard, only, failed):
                    test = only[0] if only else total if shard == "1/2" else tax
                    calls[only[0] if only else shard] += 1
                    if only and (test == tax or calls[total] == 1):
                        return 0
                    failed.append(test)
                    return 1

                code, _, killed, _ = self.suite(piece, confirmed=confirmed, known=known)
                self.assertEqual((code, killed), (1, False))
                if confirmed is not None:    # who asks for none gets the same goes
                    self.assertEqual(confirmed, {"1/2": [total]})
                self.assertEqual(calls, {"1/2": 2, total: 2, "2/2": goes, tax: min(goes, 3)})

    def test_interrupted_whole_retry_keeps_passed_alone_note(self):
        needs_before = ("its failed tests passed run alone: "
                        "the failure needs the tests that ran before them")
        passed_alone = "an earlier go's failed tests passed run alone"
        for mode in ("sibling", "oom", "timeout"):
            with self.subTest(mode=mode):
                counts, both, oom = Counter(), Barrier(2), Event()

                def boxed(cmd, limit, *, env, only, ran, failed, output, on_timeout, **_kw):
                    shard = env["AK_SHARD"]
                    counts[shard] += 1
                    if only is not None:
                        ran.extend(only)
                        return 0, "", False
                    if shard == "2/2" and mode != "sibling":
                        return 0, "", False
                    test = NAMED[0] if shard == "1/2" else NAMED[1]
                    if counts[shard] == 1:
                        failed.append(test)
                        output.write(b"first failed\n")
                        return 1, "", False
                    if mode == "sibling":
                        both.wait(10)
                        if shard == "2/2":
                            on_timeout("limit", 0)
                            return worker.TIMEOUT, "", True
                        failed.append(NAMED[0])
                        output.write(b"failed again\n")
                        return 1, "", False
                    if mode == "timeout":
                        failed.append(NAMED[0])
                        output.write(b"timed out\n")
                        return worker.TIMEOUT, "", False
                    oom.set()
                    output.write(b"kernel stopped last go\n")
                    return 137, "", False

                with patch.object(worker, "boxed", side_effect=boxed), \
                        patch.object(gate._SuiteMeasure, "oom",
                                     side_effect=lambda _name="oom": int(oom.is_set())):
                    code, text, killed = gate.run_suite(
                        SUITE, 10, cwd=self.root, activity=self.run_dir / "live.log",
                        output=BytesIO(), run_dir=self.run_dir)
                if mode == "sibling":
                    self.assertEqual((code, killed), (1, True))
                    self.assertIn(f"[exit 1]\n{needs_before}\nfailed again", text)
                elif mode == "timeout":
                    self.assertEqual((code, killed), (worker.TIMEOUT, False))
                    self.assertIn(f"[exit {worker.TIMEOUT}]\n{passed_alone}\ntimed out", text)
                    self.assertNotIn(needs_before, text)
                else:
                    self.assertEqual((code, killed), (137, False))
                    self.assertIn(f"[ran out of memory]\n{passed_alone}\nkernel stopped last go",
                                  text)
                    self.assertNotIn(needs_before, text)

    def test_a_piece_naming_no_tests_retries_whole(self):
        code, text, killed, retries = self.suite(lambda shard, only, failed: int(shard == "1/2"))
        self.assertEqual((code, killed), (1, False))
        self.assertEqual(retries, [("1/2", None)])
        self.assertNotIn("its failed tests", text)

    def test_an_interrupted_piece_or_named_retry_confirms_nothing(self):
        for stop in (143, 124, 125, 126, 127, -15):
            for mode in ("whole", "named"):
                with self.subTest(stop=stop, mode=mode):
                    def piece(shard, only, failed):
                        if shard == "2/2":
                            return 0
                        failed.extend(NAMED[:1])
                        if mode == "whole":
                            return 1 if only is not None else stop
                        return stop if only is not None else 1

                    confirmed = {}
                    code, text, killed, retries = self.suite(piece, confirmed=confirmed)
                    self.assertEqual((code, killed, confirmed), (stop, False, {}))
                    self.assertEqual(retries, [("1/2", None)] if mode == "whole"
                                     else [("1/1", NAMED[:1])])
                    self.assertNotIn("its failed tests failed again, run alone", text)

    def test_a_check_box_hands_over_the_tests_to_run_and_takes_back_those_that_failed(self):
        failed, activity = [], self.root / "check.log"
        with activity.open("w+b") as output:
            code, _, killed = worker.boxed(
                ["bash", "-c", 'sort -r "$AK_ONLY" > "$AK_FAILED"; '
                               'sed "s/.*/ & \\n/" "$AK_ONLY" >> "$AK_FAILED"; exit 3'],
                10, env=dict(os.environ), cwd=self.root, activity=activity, output=output,
                stderr=subprocess.STDOUT, only=NAMED, failed=failed)
        # each as written, as AK_ONLY hands it back, blank lines none
        self.assertEqual((code, killed, failed), (3, False, [
            *sorted(NAMED, reverse=True), *(f" {test} " for test in NAMED)]))

    def test_a_link_named_as_failed_is_not_followed_out_of_the_box(self):
        secret, failed, activity = self.root / "acme-token", [], self.root / "check.log"
        secret.write_text("acme-secret\n")
        with activity.open("w+b") as output:
            code, _, killed = worker.boxed(
                ["bash", "-c", f'ln -s {secret} "$AK_FAILED"; exit 1'], 10,
                env=dict(os.environ), cwd=self.root, activity=activity, output=output,
                stderr=subprocess.STDOUT, failed=failed)
        self.assertEqual((code, killed, failed), (1, False, []))

    def test_an_independent_suite_inherits_no_test_lists(self):
        with patch.dict(os.environ, {"AK_ONLY": "only-tests", "AK_FAILED": "failed-tests",
                                     "AK_RAN": "ran-tests"}):
            env = gate.suite_env()
        self.assertEqual({"AK_ONLY", "AK_FAILED", "AK_RAN"} & set(env), set())


if __name__ == "__main__":
    unittest.main()
