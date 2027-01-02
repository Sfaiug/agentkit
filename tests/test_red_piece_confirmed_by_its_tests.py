"""A red piece of a sharded suite that names its failed tests retries just those first.

Offline: temporary HOME, injected host readings and short fixture commands; one real check
box shows the two files the contract passes.
"""

from collections import Counter
from contextlib import ExitStack
from io import BytesIO
from itertools import chain, repeat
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
from agentkit import config, gate, gitcall, helper, record, worker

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
        # The fixture has no checkout of its own. Don't rediscover the enclosing one on every split.
        stack.enter_context(patch.multiple(gitcall, main_checkout=lambda repo: repo,
                                           repository_ids=lambda repo, **_kw: ("acme", "acme")))

    def suite(self, piece, *, ran_on_only=None, count=2, passes={}, wavers=(), **kw):
        """The suite in `count` pieces, `piece(shard, only, failed)` giving each attempt's exit
        and `passes` the files a whole piece reports as passed, `wavers` what a runner saw waver;
        an attempt that runs only named tests sees `AK_SHARD=1/1`."""
        calls = []

        def boxed(cmd, limit, env, output, only=None, failed=None, ran=None, flaky=None, **_kw):
            calls.append((env["AK_SHARD"], only))
            if flaky is not None:
                flaky.extend(test for test in wavers if test in (only or ()))
            output.write(b"named tests\n" if only else f"piece {env['AK_SHARD']}\n".encode())
            output.write("".join(f"PASS  {test} (1.0s)\n" for test in passes.get(env["AK_SHARD"], ())).encode())
            code = piece(env["AK_SHARD"], only, failed)
            if only is not None and ran is not None:
                ran.extend(only if ran_on_only is None else ran_on_only)
            if silent := code == worker.TIMEOUT and "silence" in kw:
                _kw["on_timeout"]("silence", 1)
            return code, "", silent

        with (patch.object(worker, "boxed", side_effect=boxed),
              patch.object(gate, "derived_heavy_limit", return_value=count)):
            code, text, killed = gate.run_suite(
                SUITE, 10, cwd=self.root, activity=self.run_dir / "live.log",
                output=BytesIO(), run_dir=self.run_dir, **kw)
        self.assertCountEqual(calls[:count], [(f"{i + 1}/{count}", None) for i in range(count)])
        return code, text, killed, calls[count:]

    def test_named_tests_failing_alone_make_the_piece_red_without_a_whole_retry(self):
        def piece(shard, only, failed):
            failed.extend(NAMED if shard != "2/2" else [])
            return int(shard != "2/2")

        code, text, killed, retries = self.suite(piece)
        self.assertEqual((code, killed), (1, False))
        self.assertEqual(retries, [("1/1", NAMED)] * 2)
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

    def test_what_no_piece_passed_stands_in_for_the_whole_replay_of_a_flakes_piece(self):
        unseen, culprit, one, two = files = [f"tests/test_{name}.py" for name in ("unseen", "culprit", "one", "two")]
        (self.root / "tests").mkdir()
        for path in ("tests/test_acme.py", *files):
            (self.root / path).touch()
        flake, rest = NAMED[:1], [*NAMED, unseen]       # `NAMED[1]` passed, in the flake's file
        seen, gone = {one: 30, two: 30}, {"tests/test_gone.py": 9}
        owed = {**dict.fromkeys(rest, 3), culprit: 3, **gone, **seen}
        for label, change, stands in (
                ("all of it passes", {}, True),
                ("another piece is red for good", {"culprit": [f"{culprit}::test_x"]}, False),
                ("its runner saw one of it waver", {"wavers": [unseen]}, True),
                ("one of it fails", {"fails": [unseen]}, False),
                ("one of it is not named as run", {"ran_on_only": rest[:-1]}, False),
                ("the failed test did not run alone", {"ran_on_only": []}, False),
                ("the piece names no failed test", {"flake": []}, False),
                ("another piece is ended by a signal", {"ends": 139}, False),
                ("another piece is stopped for silence", {"ends": worker.TIMEOUT}, False),
                ("the flake's file is on no record", {"owed": {"tests/test_acme.py": None, unseen: 3, **seen}}, False),
                ("the flake is new in its file", {
                    "owed": {test: took for test, took in owed.items() if test not in flake},
                    "asks": [NAMED[1], unseen, *flake]}, True),
                ("it costs more than a piece", {"owed": {**owed, unseen: 60}}, False),
                ("nobody says what the tree owes", {"owed": None}, False)):
            with self.subTest(label):
                how = {"culprit": [], "fails": [], "wavers": [], "ends": 0, "asks": rest, "flake": flake, "owed": owed, "ran_on_only": None, **change}
                first, ends, flaky, confirmed, pieces = iter([1]), iter([how["ends"]]), [], {}, {}

                def piece(shard, only, failed):
                    if shard == "2/4" and (ended := next(ends, 0)):
                        failed.extend(how["flake"])
                        return ended
                    wavers = shard == "1/4" and next(first, 0)
                    failed.extend(how["flake"] if wavers else
                                  how["culprit"] if shard == "2/4" or only == how["culprit"] else
                                  how["fails"] if only == how["asks"] else [])
                    return int(bool(wavers or failed))

                code, text, killed, retries = self.suite(
                    piece, count=4, silence=60, timed={}, flaky=flaky, confirmed=confirmed, finish_all=True, pieces=pieces,
                    passes={"1/4": NAMED[1:], "2/4": [] if how["culprit"] else [culprit], "3/4": [one], "4/4": [two]},
                    ran_on_only=how["ran_on_only"], wavers=how["wavers"], owed=how["owed"] and (lambda: how["owed"]))
                # no whole go of the flake's piece passed: what stood in for one leaves it red
                self.assertEqual((code, killed), (int(stands or bool(how["culprit"])), False), text)
                self.assertEqual(pieces["1/4"], gate.SHORTENED if stands else 0)
                self.assertEqual(("1/4", None) in retries, not stands, retries)
                self.assertEqual(("1/1", how["asks"]) in retries,
                                 stands or bool(how["fails"] or how["ran_on_only"]), retries)
                self.assertEqual("its whole replay was omitted" in text, stands)
                # nothing that failed nowhere
                self.assertEqual(flaky, [] if how["ran_on_only"] == [] else how["flake"] + how["wavers"])
                self.assertEqual(confirmed, {"2/4": how["culprit"]} if how["culprit"] else {})

    def test_a_helpers_piece_red_again_here_owes_the_files_of_its_latest_failures(self):
        early, late, beside = tests = [f"tests/test_{name}" for name in ("one.py::a", "two.py::a", "two.py::b")]
        (self.root / "tests").mkdir()
        for test in tests:
            (self.root / test.partition("::")[0]).touch()
        away = helper.Away("vm", "key", "acme", "img", 2, 1, 256, 2, "", "", "")
        goes = []

        def limited(cmd, *_args, output, **_kw):
            output.write(f"PASS  {beside} (1.0s)\n".encode() if cmd[0] == "2/4" else b"")
            return int(cmd[0] == "1/4"), "", False

        def boxed(*_args, only, ran, failed, **_kw):
            goes.append(only)
            ran.extend(only or ())
            red = len(goes) in (2, 3)    # the extra go, then the whole piece
            failed.extend([late] if red else [])
            return int(red), "", False

        with (patch.object(worker, "boxed", boxed), patch.object(worker, "limited", limited),
              patch.object(helper, "start", return_value=(away, "")), patch.object(helper, "finish"),
              patch.object(helper, "piece", lambda _away, shard, _cmd: [shard]),
              patch.object(helper, "report_names", lambda _away, shard, keys: {
                  key: [early] if key == "failed" and shard == "1/4" else [] for key in keys}),
              patch.object(gate, "derived_heavy_limit", return_value=4)):
            code, text, _ = gate.run_suite(
                SUITE, 30, cwd=self.root, activity=self.run_dir / "live.log", output=BytesIO(),
                run_dir=self.run_dir, timed={}, confirmed={}, finish_all=True,
                owed=lambda: {early: 1, late: 1, beside: 1, "tests/test_gone.py": 9})
        self.assertEqual((code, goes), (1, [[early], [early, late], None, [late], tests]), text)

    def test_narrowed_go_without_the_selected_test_in_ran_does_not_claim_it_passed_alone(self):
        parent = NAMED[0].split("::")[0]
        for selected, reported in ((NAMED[0], []), (NAMED[0], [parent]), (parent, NAMED[:1])):
            with self.subTest(selected=selected, reported=reported):
                def piece(shard, only, failed):
                    if only is not None or shard == "2/2":
                        return 0
                    failed.append(selected)
                    return 1

                flaky = []
                code, text, killed, retries = self.suite(piece, ran_on_only=reported, flaky=flaky)
                self.assertEqual((code, killed), (1, False))
                self.assertEqual(retries, [("1/1", [selected]), ("1/2", None)])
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

    def test_a_test_that_passed_alone_once_is_a_flake_whatever_it_does_later(self):
        file, one, other = ["tests/test_acme.py"], NAMED[:1], NAMED[1:]
        # Whole failures per piece, (ran, failed) by go alone, known, confirmed and flaky.
        cases = [
            ([one] * 3, [], [(one, []), (one, one), (one, one)], [], None, one),
            ([NAMED], [], [(NAMED, one), (NAMED, other)], [], None, NAMED),
            ([one], [one], [(one, one), (one, one), (one, [])], [], None, one),
            ([file, one], [], [(file, one), (file, []), (one, one)], [], None, file + one),
            # Changing names leave an unnamed red, even beside a known failure.
            ([file], [], [(file, one), (file, other)], [], [], []),
            ([NAMED], [], [(one, one + [f"tax[{n}]"]) for n in range(3)], one, [], []),
            ([NAMED], [], [(one, one), (NAMED, other), (NAMED, other)], [], other, one),
        ]
        for wholes, sibling, alone, known, red, flakes in cases:
            with self.subTest(wholes=wholes, alone=alone):
                left = {"1/2": iter(wholes), "2/2": iter(sibling)}
                goes, ran, flaky, confirmed = iter(alone), [], [], {}

                def piece(shard, only, failed):
                    if only is None:
                        failed.extend(next(left[shard], []))
                    else:
                        ran[:], failed[:] = next(goes)
                    return int(bool(failed))

                with patch.object(gate.host, "cpu_room", return_value=0):
                    code, _, killed, retries = self.suite(piece, ran_on_only=ran, flaky=flaky,
                                                          confirmed=confirmed, known=known)
                self.assertEqual((code, killed), (int(red is not None), False))
                self.assertEqual(confirmed, {} if red is None else {"1/2": red})
                self.assertCountEqual(flaky, flakes)
                self.assertEqual(sum(bool(only) for _, only in retries), len(alone))

    def test_a_red_confirmed_beside_it_ends_a_pieces_repeats(self):
        (total, tax), other = NAMED, "tests/test_acme.py::test_other"
        # a red the target has too (`known`) leaves the check able to pass: the repeats go on
        for known, confirmed, goes in ((), {}, 2), ((), None, 2), ((total,), {}, 4):
            with self.subTest(known=known, confirmed=confirmed):
                calls = Counter()

                def piece(shard, only, failed):
                    calls[only[0] if only else shard] += 1
                    test = (only[0] if only else tax if shard == "2/2" else
                            other if calls[shard] == 1 else total)
                    if only and test != total:
                        return 0
                    failed.append(test)
                    return 1

                code, _, killed, _ = self.suite(piece, confirmed=confirmed, known=known)
                self.assertEqual((code, killed), (1, False))
                if confirmed is not None:    # who asks for none gets the same goes
                    self.assertEqual(confirmed, {"1/2": [total]})
                self.assertEqual(calls, {"1/2": 2, other: 1, total: 1 if known else 2,
                                         "2/2": goes, tax: min(goes, 3)})

    def test_only_plain_evidence_spares_a_whole_go_beside_a_confirmed_red(self):
        total, tax = NAMED
        plain = {total: [0], tax: [1, 1]}
        cases = [    # each named test's exits alone, what else holds, whether 1/2 stays unrun
            ("plain", plain, {}, True),
            ("no landing", plain, {"blamed": False}, False),
            ("known red", plain, {"known": ["tests/test_old.py"]}, False),
            ("too dear", plain, {"spare_replay": lambda tests: None}, False),
            ("no price asked", plain, {"spare_replay": None}, False),
            ("out of memory", plain, {"short": True}, False),
            ("interrupted", {total: [0], tax: [1, 143]}, {}, False),
            ("failed, then passed", {total: [1, 0], tax: [1, 1]}, {}, False),
            ("both confirmed", {total: [1, 1], tax: [1, 1]}, {}, None),
        ]
        for name, alone, how, spared in cases:
            with self.subTest(name):
                goes = {test: chain(codes, repeat(codes[-1])) for test, codes in alone.items()}
                kept, asked = [], []

                def piece(shard, only, failed):
                    code = next(goes[only[0]]) if only else 1
                    if code:
                        failed.extend(only or [total if shard == "1/2" else tax])
                    return code

                def spare(tests):
                    asked.append(tests)
                    return lambda: kept.append(True)

                how = {"blamed": True, "spare_replay": spare, **how}
                raw, confirmed = {}, {}
                with patch.object(gate._SuiteMeasure, "short", return_value=how.pop("short", False)):
                    code, text, killed, retries = self.suite(piece, raw=raw, confirmed=confirmed, **how)
                self.assertFalse(killed)
                self.assertNotEqual(code, 0)
                self.assertEqual(("1/2", None) in retries, spared is False)
                self.assertEqual("whole replay was omitted" in text, bool(spared))
                self.assertEqual(kept, [True] if spared else [])
                if spared:
                    self.assertEqual((asked, confirmed), ([[tax]], {"2/2": [tax]}))
                    self.assertEqual(raw, {"1/2": [1, 0], "2/2": [1, 1, 1]})
                    self.assertLess(text.index("AK_SHARD=1/2 ---"), text.index("AK_SHARD=2/2 ---"))

    def test_two_confirmed_landing_pieces_spare_the_whole_replay_but_keep_the_failure(self):
        (self.root / "suite.sh").write_text("""
            if [ -f "$AK_ONLY" ]; then
                cat "$AK_ONLY" > "$AK_RAN"
                grep -Fqx changed.py "$AK_ONLY" && exit 0
                cat "$AK_ONLY" > "$AK_FAILED"
                exit 1
            fi
            case "$1" in
                1/3) echo "FAIL changed under load"; name=changed.py ;;
                2/3) name=price.py ;;
                3/3) name=tax.py ;;
            esac
            echo "$name" > "$AK_FAILED"
            exit 1
        """)
        asked, kept = [], []
        raw, pieces, confirmed, flaky = {}, {}, {}, []

        def spare(tests):
            asked.append(tests)
            return lambda: kept.append(True)

        with patch.object(gate, "derived_heavy_limit", return_value=3):
            code, text, killed = gate.run_suite(
                'bash suite.sh "$AK_SHARD"', 30, cwd=self.root, activity=self.run_dir / "live.log",
                output=BytesIO(), run_dir=self.run_dir, blamed=True,
                checked=(self.run_dir, None, "landing", "a" * 40),
                spare_replay=spare, raw=raw, pieces=pieces, confirmed=confirmed, flaky=flaky)
        self.assertEqual((code, killed), (1, False))
        tests, = asked
        self.assertCountEqual(tests, ["price.py", "tax.py"])
        self.assertEqual(kept, [True])
        self.assertEqual(confirmed, {"2/3": ["price.py"], "3/3": ["tax.py"]})
        self.assertEqual(raw, {"1/3": [1, 0], "2/3": [1, 1, 1], "3/3": [1, 1, 1]})
        self.assertEqual(pieces, {"1/3": 1, "2/3": 1, "3/3": 1})
        self.assertEqual(flaky, ["changed.py"])
        self.assertIn("--- AK_SHARD=1/3 ---\n[exit 1]\nits failed tests passed run alone; "
                      "its whole replay was omitted", text)
        self.assertIn("(named tests only)\nfailed output: ", text)
        self.assertIn("\nFAIL changed under load", text)

    def test_only_plainly_confirmed_tip_pieces_can_offer_all_their_tests_for_pricing(self):
        self.check_pricing("tip")

    def test_only_plainly_confirmed_landing_pieces_can_offer_all_their_tests_for_pricing(self):
        self.check_pricing("landing")

    def check_pricing(self, kind):
        checked = self.run_dir, None, kind, "a" * 40
        for label, second, third, how in (
                ("too dear", NAMED, ["other.py"], {}),
                ("one piece", NAMED, [], {}),
                ("one piece a repair may excuse", NAMED, [], {"split_attempts": []}),
                ("shared", NAMED, NAMED[:1], {}),
                ("file and case", NAMED, ["tests/test_acme.py"], {}),
                ("contradictory original", NAMED, ["other.py"], {}),
                ("contradictory exit", NAMED, ["other.py"], {}),
                ("unanswered", NAMED, ["other.py"], {}),
                ("known", NAMED, ["other.py"], {"known": ["old.py"]}),
                ("unchecked", NAMED, ["other.py"], {"blamed": True, "checked": None})):
            with self.subTest(label), patch.object(gate.host, "cpu_room", return_value=0):
                asked, ran = [], []

                def piece(shard, only, failed):
                    if only:
                        ran[:] = only[:1] if label == "unanswered" else only
                        if only != ["flake.py"]:
                            failed.extend(ran)
                    else:
                        failed.extend({"1/3": ["flake.py"], "2/3": second, "3/3": third}[shard])
                    if label == "contradictory original" and shard == "2/3":
                        return 0
                    return int(bool(failed) and not (label == "contradictory exit" and only))

                code, text, killed, retries = self.suite(
                    piece, count=3, ran_on_only=ran, spare_replay=asked.append,
                    **{"checked": checked, "blamed": kind == "landing", **how})
                self.assertEqual((code, killed), (1, False))
                self.assertIn(("1/3", None), retries)
                self.assertNotIn("whole replay was omitted", text)
                if label in ("too dear", "one piece") or (
                        kind == "landing" and label == "one piece a repair may excuse"):
                    tests, = asked
                    self.assertCountEqual(tests, second + third)
                else:
                    self.assertEqual(asked, [])

    def test_only_a_flake_of_a_tips_first_go_apart_from_every_failure_keeps_replays_omitted(self):
        extra, red = ["extra.py"], ["a/tax.py::test_vat"]
        both = {"1/4": ["load.py"], "2/4": ["price.py"]}
        cases = [    # what 4/4 names as flaky and as run, what else holds, whether 1/4 stays unrun
            ("apart", extra, extra, {}, True),
            ("apart, decomposed UTF-8", ["cafe\u0301.py"], ["cafe\u0301.py"], {}, True),
            ("its cases ran too", extra, ["extra.py", "extra.py::test_one"], {}, True),
            ("dotted alike", ["./extra.py"], ["./extra.py"], {}, True),
            ("not run", extra, ["other.py"], {}, False),
            ("only a case ran", extra, ["extra.py::test_one"], {}, False),
            ("run twice", extra, extra * 2, {}, False),
            ("run under two spellings", extra, ["extra.py", "./extra.py"], {}, False),
            ("run under two cases", extra, ["extra.py", "Extra.py"], {}, False),
            ("run under two normalizations", ["caf\xe9.py"], ["caf\xe9.py", "cafe\u0301.py"], {}, False),
            ("witnessed under another case", extra, ["Extra.py"], {}, False),
            ("witnessed under another normalization", ["caf\xe9.py"], ["cafe\u0301.py"], {}, False),
            ("a case ran under another case", extra, ["extra.py", "Extra.py::test_one"], {}, False),
            ("one of two not run", [*extra, "other.py"], extra, {}, False),
            ("a case", ["extra.py::test_one"], ["extra.py::test_one"], {}, False),
            ("malformed", ["extra\udcff.py"], ["extra\udcff.py"], {}, False),
            ("no one path", ["a/../extra.py"], ["a/../extra.py"], {}, False),
            ("a confirmed case's file", ["a/tax.py"], ["a/tax.py"], {}, False),
            ("a confirmed case's file, other case", ["A/Tax.py"], ["A/Tax.py"], {}, False),
            ("the same, spelled apart", ["./a//tax.py"], ["./a//tax.py"], {}, False),
            ("one that passed alone", ["load.py"], ["load.py"], {}, False),
            ("one that passed alone, other case", ["Load.py"], ["Load.py"], {}, False),
            ("a confirmed failure, other normalization", ["cafe\u0301.py"], ["cafe\u0301.py"],
             {"2/4": ["caf\xe9.py"]}, False),
            ("one that passed alone, other normalization", ["cafe\u0301.py"], ["cafe\u0301.py"],
             {"1/4": ["caf\xe9.py"]}, False),
            ("a failure of no one path", extra, extra, {"2/4": ["b/../price.py"]}, False),
            ("one confirmed", extra, extra, {"2/4": []}, False),
            ("named by a repeat", [], extra, {"alone": extra}, False),
            ("landing", extra, extra, {"kind": "landing"}, False),
            ("ran unread", extra, None, {}, False),
            ("flaky unread", None, extra, {}, False),
        ]
        # There every first go is on the helper, and `finish_all` confirms both reds here.
        away = helper.Away("vm", "key", "acme", "img", 2, 1, 256, 2, "", "", "")
        for on_helper in (False, True):
            for label, flakes, witnessed, how, spared in cases:
                if None in (flakes, witnessed) and not on_helper:
                    continue
                how = {**both, "kind": "tip", "alone": [], **how}
                fails = {"1/4": how["1/4"], "2/4": how["2/4"], "3/4": red, "4/4": []}
                flaky, confirmed, goes = [], {}, []

                def first(shard):
                    last = shard == "4/4"
                    return {"ran": witnessed if last else fails[shard], "failed": fails[shard],
                            "flaky": flakes if last else [], "absent": []}

                def boxed(*_args, env, only, **into):
                    shard = env["AK_SHARD"]
                    goes.append(only or shard)
                    names = first(shard) if not only else {
                        "ran": only, "failed": [] if only == fails["1/4"] else only,
                        "flaky": how["alone"] if only == fails["1/4"] else []}
                    for key in ("ran", "failed", "flaky"):
                        into[key].extend(names[key])
                    return int(bool(names["failed"])), "", False

                def limited(cmd, *_args, **_kw):
                    goes.append(cmd[0])
                    return int(bool(fails[cmd[0]])), "", False

                with (self.subTest(label, on_helper=on_helper),
                      patch.object(worker, "boxed", boxed), patch.object(worker, "limited", limited),
                      patch.object(helper, "start", return_value=(away if on_helper else None, "")),
                      patch.object(helper, "finish"),
                      patch.object(helper, "piece", lambda _away, shard, _cmd: [shard]),
                      patch.object(helper, "report_names",
                                   lambda _away, shard, keys: {key: first(shard)[key] for key in keys}),
                      patch.object(gate, "derived_heavy_limit", return_value=4)):
                    code, text, killed = gate.run_suite(
                        SUITE, 30, cwd=self.root, activity=self.run_dir / "live.log",
                        output=BytesIO(), run_dir=self.run_dir, blamed=how["kind"] == "landing",
                        checked=(self.run_dir, None, how["kind"], "a" * 40), flaky=flaky,
                        confirmed=confirmed, finish_all=on_helper,
                        spare_replay=lambda tests: lambda: None)
                    self.assertEqual((code, killed), (1, False), text)
                    self.assertEqual(confirmed, {share: fails[share] for share in ("2/4", "3/4")
                                                 if fails[share]})
                    self.assertEqual("whole replay was omitted" in text, spared)
                    self.assertEqual(goes.count("1/4"), 1 if spared else 2)
                    self.assertLessEqual({*(flakes or []), *how["alone"], *fails["1/4"]}, set(flaky))

    def test_a_limit_or_stop_met_while_the_records_are_read_omits_nothing(self):
        def piece(shard, only, failed):
            if only != NAMED[:1]:
                failed.extend(only or [NAMED[shard == "2/2"]])
            return int(bool(failed))

        for stopped in (False, True):
            with self.subTest(stopped=stopped):
                kept, late = [], [0]
                real = gate.time.monotonic

                def read(*_):
                    late[0] = 100
                    if stopped:
                        raise record.StopRequested("stopped")

                def landed():
                    return self.suite(piece, blamed=True, before_replay=read,
                                      spare_replay=lambda tests: lambda: kept.append(True))

                with patch.object(gate.time, "monotonic", lambda: real() + late[0]):
                    if stopped:
                        self.assertRaises(record.StopRequested, landed)
                    else:
                        self.assertNotIn("whole replay was omitted", landed()[1])
                self.assertEqual(kept, [])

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

    def test_silence_confirms_only_requested_tests_the_runner_started(self):
        def boxed(*_args, env, only, ran, started, failed, on_timeout, **_kw):
            if only is None:
                if env["AK_SHARD"] == "2/2":
                    return 0, "", False
                failed.extend(NAMED)
                return 1, "", False
            ran.extend(reported)
            started.extend(begun)
            on_timeout("silence", 101)
            return worker.TIMEOUT, "", True

        for reported, begun, hung in (([], [], []), (["other.py", NAMED[0]], [], NAMED[:1]),
                                      (NAMED[:1], NAMED, NAMED[1:]), (NAMED, NAMED, [])):
            for pin in ({"shard": "1/2", "only": NAMED}, {}):
                confirmed = {}
                with self.subTest(ran=reported, started=begun, pin=pin), patch.object(worker, "boxed", boxed):
                    code, _, killed = gate.run_suite(
                        SUITE, 10, cwd=self.root, activity=self.run_dir / "live.log",
                        output=BytesIO(), run_dir=self.run_dir, confirmed=confirmed, **pin)
                    self.assertEqual((code, killed), (worker.TIMEOUT, True))
                    self.assertEqual(confirmed.get("1/2", []), hung)

    def test_a_silence_stop_matches_only_the_bytes_of_the_test_that_passed(self):
        activity = self.root / "check.log"
        literal = "test_\ufffd.py"
        raw = b"test_\xff.py\ntest_\xfe.py\n"

        def stopped(_cmd, _limit, *, env, **_kw):
            Path(env["AK_RAN"]).write_bytes(started)
            return worker.TIMEOUT, "", True

        for started, reports, hung in (
                (raw, b"PASS  test_\xff.py (4s)\nPASS  test_\xfe.py (3s)\n", []),
                (raw + literal.encode(), b"PASS  test_\xff.py (4s)\n", [literal])):
            activity.write_bytes(reports)
            ran = []
            with patch.object(worker, "limited", side_effect=stopped):
                worker.boxed(["true"], 10, env=dict(os.environ), cwd=self.root, activity=activity, ran=ran)
            self.assertEqual(gate.unfinished(ran, activity, []), hung)

    def test_selected_reports_require_exact_utf8_and_do_not_retry_bad_bytes(self):
        literal, accent = "test_\ufffd.py", "cas\xe9.py"
        bad = b"test_\xff.py\ntest_\xfe.py\n"
        log = self.run_dir / "utf8.log"
        for present in (False, True):
            seen = []
            def finish(_cmd, _limit, *, env, **_kw):
                Path(env["AK_RAN"]).write_bytes(
                    bad + (literal.encode() + b"\n" if present else b"") + accent.encode() + b"\n")
                return 0, "", False
            with patch.object(worker, "limited", side_effect=finish), log.open("wb") as out:
                code, _, killed = gate.run_suite(
                    "sh suite.sh", 10, cwd=self.root, activity=log, output=out,
                    run_dir=self.run_dir, only=[literal, accent], chosen=[literal, accent],
                    shard="1/1", seen=seen)
            self.assertFalse(killed)
            self.assertEqual((code == 0, literal in seen, accent in seen), (present, present, True))
        # Only LF and CRLF end a name: one holding any other break proves neither test it spells.
        for sep in ("\n", "\r\n", "\r", "\v", "\x85", "\u2028"):
            with self.subTest(sep=sep), log.open("wb") as out:
                raw, ends = f"{literal}{sep}{accent}", sep in ("\n", "\r\n")
                want = [literal, accent] if ends else [raw]
                self.assertEqual(worker.parse_names(raw), want)
                seen = []
                def finish_joined(_cmd, _limit, *, env, **_kw):
                    Path(env["AK_RAN"]).write_bytes(raw.encode())
                    return 0, "", False
                with patch.object(worker, "limited", side_effect=finish_joined):
                    code, _, _ = gate.run_suite(
                        "sh suite.sh", 10, cwd=self.root, activity=log, output=out,
                        run_dir=self.run_dir, only=[literal, accent], chosen=[literal, accent],
                        shard="1/1", seen=seen)
                self.assertEqual((code == 0, seen), (ends, want))
        # Malformed bytes in failed/flaky/absent neither blame literal U+FFFD nor crash UTF-8 logs.
        seen, failures, flaky, absent = [], [], [], []
        def finish_bad(_cmd, _limit, *, env, **_kw):
            Path(env["AK_RAN"]).write_bytes(bad + literal.encode() + b"\n")
            for key in ("AK_FAILED", "AK_FLAKY", "AK_NOT_THERE"):
                Path(env[key]).write_bytes(bad)
            return 0, "", False
        with patch.object(worker, "limited", side_effect=finish_bad), log.open("wb") as out:
            code, _, killed = gate.run_suite(
                "sh suite.sh", 10, cwd=self.root, activity=log, output=out,
                run_dir=self.run_dir, only=[literal], chosen=[literal],
                shard="1/1", seen=seen, failures=failures, flaky=flaky, absent=absent)
        self.assertEqual((code, killed), (1, False))
        for group in (failures, flaky, absent):
            self.assertNotIn(literal, group)
        # Genuine UTF-8 absence still passes what the tree holds; malformed bytes do not.
        for raw_absent, expected in ((bad, []), (literal.encode() + b"\n", [literal])):
            absent = []
            def finish_absent(_cmd, _limit, *, env, **_kw):
                Path(env["AK_NOT_THERE"]).write_bytes(raw_absent)
                return 2, "", False
            with patch.object(worker, "limited", side_effect=finish_absent), log.open("wb") as out:
                gate.run_suite(
                    "sh suite.sh", 10, cwd=self.root, activity=log, output=out,
                    run_dir=self.run_dir, only=[literal], shard="1/1", absent=absent)
            self.assertEqual(absent, expected)
        # A failing sharded piece with only undecodable bytes in AK_FAILED retries whole.
        calls, real = [], worker.boxed
        def spy(cmd, limit, *, env, only=None, **kw):
            calls.append((env["AK_SHARD"], only))
            return real(cmd, limit, env=env, only=only, **kw)
        script = ('if [ "$AK_SHARD" = "1/2" ] && [ ! -e once ]; then '
                  'touch once; printf "test_\\377.py\\n" >"$AK_FAILED"; exit 1; fi')
        with patch.object(worker, "boxed", side_effect=spy):
            code, _, killed = gate.run_suite(
                script, 15, cwd=self.root, activity=log, output=BytesIO(), run_dir=self.run_dir)
        self.assertEqual((code, killed), (0, False))
        self.assertEqual(sorted(calls[:2]), [("1/2", None), ("2/2", None)])
        self.assertEqual(calls[2:], [("1/2", None)])
        # A malformed failing case alongside a known target failure stays unresolved, never flaky.
        from agentkit import land
        mixed = ('[ "$AK_SHARD" != 2/2 ] || exit 0; printf "a.py\\nb.py\\n" >"$AK_RAN"; '
                 'if [ -f "$AK_ONLY" ]; then printf "a.py::case_\\377\\nb.py\\n" >"$AK_FAILED"; '
                 'else printf "a.py\\nb.py\\n" >"$AK_FAILED"; fi; exit 1')
        flakes, confirmed, pieces, known = [], {}, {}, ["b.py"]
        code, _, killed = gate.run_suite(
            mixed, 15, cwd=self.root, activity=log, output=BytesIO(), run_dir=self.run_dir,
            flaky=flakes, confirmed=confirmed, pieces=pieces, known=known, blamed=True)
        red = land.red_part([mixed], [code], {mixed: pieces}, {mixed: confirmed},
                            mixed, False, over=known)
        self.assertEqual((code, killed), (1, False))
        self.assertNotIn("over", red)
        self.assertNotIn("a.py", flakes)
        self.assertNotIn("tests", red)
        # Valid UTF-8 failures beside a malformed case still land in confirmed and test_reds.
        import sqlite3
        from agentkit import history
        history.start_run(self.run_dir.name, repo="acme")
        good = 'printf "cas\\303\\251.py\\ntest_\\357\\277\\275.py\\n" >"$AK_FAILED"'
        extra = 'printf "cas\\303\\251.py::bad_\\377\\n" >>"$AK_FAILED"'
        for rnd, cmd in enumerate((
                f"{good}; {extra}; exit 1",
                f'[ "$AK_SHARD" != 2/2 ] || exit 0; {good}; cp "$AK_FAILED" "$AK_RAN"; '
                f'if [ -f "$AK_ONLY" ]; then {extra}; fi; exit 1'), 1):
            confirmed = {}
            code, _, killed = gate.run_suite(
                cmd, 15, cwd=self.root, activity=log, output=BytesIO(), run_dir=self.run_dir,
                confirmed=confirmed, checked=(self.run_dir, rnd, "tip", "a" * 40))
            self.assertEqual((code, killed), (1, False))
            with sqlite3.connect(history.path()) as db:
                rows = {r[0] for r in db.execute(
                    "SELECT test FROM test_reds WHERE run_id=? AND round=? AND flaky=0",
                    (self.run_dir.name, rnd))}
            self.assertLessEqual({accent, literal}, rows)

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
