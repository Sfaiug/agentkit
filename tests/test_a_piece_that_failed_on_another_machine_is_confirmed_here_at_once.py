"""The first piece red on another machine has its named tests run alone here on the next free turn,
before any waiting piece. Two failures end allocation, the last after all started pieces end.
Offline, on test_suite_helper's sandbox: a suite in four pieces starts on a machine's VMs, the
first piece run there is red, and the others there hold their VM until its repeat here has decided.
"""

from contextlib import closing, ExitStack
import functools
import io
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_suite_helper as fixture
from agentkit import config, gate, helper, history, host, landing_history, worker

SHARDS = [f"{k}/4" for k in range(1, 5)]


class AMachinesRedIsConfirmedHereAtOnce(unittest.TestCase):
    turn = None    # the fixture's gate is never asked: `check` hands the suite its turn

    def setUp(self):
        fixture.SuiteHelper.setUp(self)
        self.stack.enter_context(patch.object(gate, "GATE_POLL", 0.01))

    def check(self, repeat=1, *, red=1, names=("a",), held=False, turn=True, home=True, waits=True,
              blamed=True, known=(), then=0, reds=1, runs=("a",), failed_runs=None, flaky_runs=(),
              kill_repeat=False):
        """The suite's exit and text, `red` the exit of the first `reds` pieces there, the last of
        them ending first and naming `names`, `then` the later ones', and `repeat` the named
        tests' here, where the runner runs `runs`.  It has a turn here from the start (`held`),
        beside one VM, or gets one while a piece waits (`turn`), beside two; `home`, whether this
        host's work marks hold `tests`; `waits`, whether the other pieces there wait for the
        repeat."""
        self.calls, self.confirmed, self.flaky = [], {}, []
        reports = {}
        lock, decided, ended = threading.Lock(), threading.Event(), threading.Event()
        # The red waits for a second piece to have started, a turn here to come free for a third.
        begun = {2: threading.Event(), 3: threading.Event()}
        hold = gate._GateHold(ExitStack(), [
            self.stack.enter_context((self.root / "turn").open("a"))])
        away = helper.Away("vm", "key", "acme", "img", 2 - held, 2, 820, 2 - held, "", "", "")
        hold_back, done = gate._Pieces.hold_back, gate._Pieces.done
        if not waits:
            decided.set()

        def held_back(pieces, *args):
            hold_back(pieces, *args)
            decided.set()

        def over(pieces, *args):
            done(pieces, *args)
            ended.set()

        def start(place, shard):
            with lock:
                self.calls.append((place, shard))
                if len(self.calls) in begun:
                    begun[len(self.calls)].set()
                return sum(call[0] == place for call in self.calls)

        def there(*_args, env, **_kw):
            nth = start("there", env["AK_SHARD"])
            if nth <= reds:
                if nth == reds:
                    self.first = env["AK_SHARD"]
                if gate.ran_to_end(red):
                    failed = "\n".join(names).encode() if nth == reds else b"b"
                    reports[env["AK_SHARD"]] = (b"", failed, b"", b"")
                self.assertTrue(begun[2].wait(10) and (nth == reds or ended.wait(10)), self.calls)
                return red, "", False
            self.assertTrue(decided.wait(10), self.calls)
            return then, "", False

        def here(*_args, env, only, ran, failed, flaky=None, **_kw):
            start("here", "alone" if only else env["AK_SHARD"])
            if not only:
                self.assertTrue(begun[3].wait(10), self.calls)
                return 0, "", False
            self.assertEqual(only, list(names))
            code = repeat if isinstance(repeat, int) else next(repeat)
            ran.extend(runs)
            failed.extend((runs if failed_runs is None else failed_runs) if code else ())
            if flaky is not None:
                flaky.extend(flaky_runs)
            killed = kill_repeat and sum(shard == "alone" for _, shard in self.calls) == 1
            return code, "", killed

        def take(_command, until=None, **_kw):
            while until and not turn:
                if until(0.01):
                    return None
            self.assertTrue(begun[3].wait(10), self.calls)
            return hold

        with patch.multiple(gate._GATE_HELD, create=True, hold=hold if held else None, away=away,
                            home=take, here=None, prepared={}, seen=[]), \
                patch.object(gate, "_home_tests", return_value=home), \
                patch.object(gate._Pieces, "hold_back", held_back), \
                patch.object(gate._Pieces, "done", over), \
                patch.object(host, "cpu_room", return_value=0), \
                patch.object(helper, "start", return_value=(None, "no room")), \
                patch.object(helper, "short", return_value=None), \
                patch.object(helper, "piece", return_value=[]), \
                patch.object(helper, "reports", side_effect=lambda _, shard: reports.get(shard, (b"",) * 4)), \
                patch.object(worker, "limited", there), patch.object(worker, "boxed", here):
            code, text, killed = gate.run_suite(
                fixture.SUITE, 60, cwd=self.repo, activity=self.root / "live.log",
                output=io.BytesIO(), confirmed=self.confirmed, flaky=self.flaky, known=known,
                blamed=blamed)
        self.assertFalse(killed, text)
        self.whole = [shard for _, shard in self.calls if shard != "alone"]
        return code, text

    def test_failing_again_here_starts_no_waiting_piece(self):
        for options in ({}, {"held": True}, {"home": False}, {"red": 2},
                        {"known": ["other"]}):
            with self.subTest(**options):
                code, text = self.check(**options)
                self.assertEqual((code, self.calls[3:]), (1, [("here", "alone")] * 2), text)
                self.assertEqual(self.confirmed, {self.first: ["a"]})
                unrun, = set(SHARDS) - set(self.whole)
                self.assertIn(f"not finished, AK_SHARD={self.first}'s failed tests having failed "
                              f"again alone: AK_SHARD={unrun}", text)

    def test_passing_here_every_piece_runs_and_the_red_one_whole_here_last(self):
        for replies, options in (([0], {}), ([0], {"held": True}), ([0], {"home": False}),
                                 ([1, 0], {"home": False})):
            with self.subTest(**options):
                code, text = self.check(iter(replies), **options)
                self.assertEqual(code, 0, text)
                self.assertEqual((self.calls[3], self.calls[-1]),
                                 (("here", "alone"), ("here", self.first)))
                self.assertEqual(sorted(self.whole[:-1]), SHARDS)
                self.assertEqual((self.confirmed, self.flaky), ({}, ["a"]))
                if options == {"home": False}:    # only the repeat, not the waiting piece
                    self.assertEqual(self.calls[3:-2], [("here", "alone")] * len(replies))
                    self.assertEqual(self.calls[-2][0], "there")

    def test_a_rounds_own_check_runs_every_piece(self):
        code, text = self.check(blamed=False)
        self.assertEqual((code, self.calls[3]), (1, ("here", "alone")), text)
        self.assertEqual((sorted(self.whole), len(self.calls)), (SHARDS, 6))
        self.assertNotIn("not finished", text)

    def test_with_no_turn_free_the_repeat_runs_once_the_others_ended(self):
        code, text = self.check(turn=False, waits=False)
        self.assertEqual((code, self.calls[4:]), (1, [("here", "alone")] * 2), text)
        self.assertEqual((sorted(self.whole), self.confirmed), (SHARDS, {self.first: ["a"]}))

    def test_with_no_place_left_there_either_its_repeat_still_starts_no_waiting_piece(self):
        for reds in (1, 2):    # the second to start is the first to end red
            with self.subTest(reds=reds):
                code, text = self.check(turn=False, waits=False, then=helper.FULL, reds=reds)
                self.assertEqual((code, self.calls[-1], self.calls.count(("here", "alone"))),
                                 (1, ("here", "alone"), 2), text)
                self.assertEqual(self.confirmed, {self.first: ["a"]})
                unrun = [f"AK_SHARD={shard}" for shard in SHARDS if shard not in self.whole[:reds]]
                self.assertIn(f"not finished, AK_SHARD={self.first}'s failed tests having failed "
                              "again alone: " + " ".join(unrun), text)

    def test_an_inconclusive_repeat_is_due_again_only_once_no_piece_waits(self):
        # another test ran, or it was stopped
        for exit_, options in ((1, {"runs": ("b",)}), (143, {"repeat": 143})):
            with self.subTest(**options):
                code, text = self.check(turn=False, waits=False, then=helper.FULL, **options)
                self.assertEqual(code, exit_, text)
                here = [shard for place, shard in self.calls if place == "here"]
                self.assertEqual((here[0], here[4]), ("alone", "alone"))
                self.assertEqual(sorted(here[1:4]),
                                 [shard for shard in SHARDS if shard != self.first])

    def test_a_machine_that_lost_it_or_had_no_room_or_memory_gave_no_red(self):
        for red in (*helper.GONE, helper.FULL):
            with self.subTest(red=red):
                code, text = self.check(red=red, waits=False)
                self.assertEqual(code, 0, text)
                self.assertNotIn(("here", "alone"), self.calls)

    def test_no_early_repeat_without_names_or_an_end_of_its_own_or_of_a_known_red(self):
        for options in ({"names": ()}, {"red": 143}, {"known": ["a"]}):
            with self.subTest(**options):
                code, text = self.check(0, waits=False, **options)
                self.assertEqual(code, 0, text)
                self.assertEqual(sorted(self.whole[:4]), SHARDS)
                self.assertNotIn(("here", "alone"), self.calls[:4])

    def test_tip_early_repeat_records_only_conclusive_requested_failures(self):
        def run(run_id, kind="tip", replies=(1, 1), *, start=True, **options):
            if start:
                history.start_run(run_id, repo=self.repo)
            ctx = (config.RUNS / run_id, None, kind, "1" * 40)
            options.setdefault("blamed", kind == "landing")
            with patch.object(gate, "run_suite", functools.partial(gate.run_suite, checked=ctx)):
                code, text = self.check(iter(replies), **options)
            if not history.path().exists():
                return code, text, [], []
            with closing(history._connect(readonly=True)) as db:
                rows = db.execute(
                    "SELECT exit, narrow, early_failures FROM checks WHERE run_id=? ORDER BY rowid",
                    (run_id,)).fetchall()
                reds = db.execute(
                    "SELECT test, flaky FROM test_reds WHERE run_id=? ORDER BY test",
                    (run_id,)).fetchall()
            return code, text, rows, reds

        # Conclusive early failure, multi-name unique sorted digests, and preserved after later pass.
        for run_id, replies, names, expected_rc, expected_reds in (
                ("tip-red", (1, 1), ("b", "a"), 1, [("a", 0), ("b", 0)]),
                ("tip-flake", (1, 0), ("a",), 0, [("a", 1)])):
            with self.subTest(run_id=run_id):
                code, text, rows, reds = run(run_id, replies=replies, names=names, runs=names)
                self.assertEqual((code, reds), (expected_rc, expected_reds), text)
                self.assertEqual(sorted(set(self.whole)), SHARDS)
                self.assertEqual(self.calls[3], ("here", "alone"))
                want = json.dumps(landing_history._digests(names), separators=(",", ":"))
                narrow = [(i, row) for i, row in enumerate(rows) if row[1]]
                self.assertEqual(len(narrow), 2)
                self.assertEqual([(i, row) for i, row in enumerate(rows) if row[2] is not None],
                                 [(narrow[0][0], (1, 1, want))])

        # Controls that must leave early_failures NULL on every check row.
        controls = (
            ("landing", "landing", (1, 1), {}),
            ("chosen", "chosen", (1, 1), {}),
            ("tip-blamed", "tip", (1, 1), {"blamed": True}),
            ("tip-pass", "tip", (0,), {}),
            ("tip-signal", "tip", (143, 143), {}),
            ("tip-flaky", "tip", (1, 1), {"flaky_runs": ("a",)}),
            ("tip-foreign-only", "tip", (1, 1, 1, 1), {"runs": ("b",)}),
            ("tip-foreign-extra-ran", "tip", (1, 1, 1, 1),
             {"runs": ("a", "foreign"), "failed_runs": ("a",)}),
            ("tip-foreign-failed", "tip", (1, 1, 1, 1),
             {"runs": ("a",), "failed_runs": ("a", "foreign")}),
            ("tip-unrun-failed", "tip", (1, 1, 1, 1), {"runs": (), "failed_runs": ("a",)}),
            ("tip-known", "tip", (1, 1), {"known": ("other",)}),
            ("tip-regular-only", "tip", (1, 1), {"turn": False, "waits": False}),
            ("tip-killed", "tip", (worker.TIMEOUT, 1, 1), {"kill_repeat": True}),
        )
        for run_id, kind, replies, options in controls:
            with self.subTest(control=run_id):
                _, _, rows, _ = run(run_id, kind=kind, replies=replies, **options)
                self.assertTrue(rows)
                self.assertFalse(any(row[2] is not None for row in rows), rows)

        # Missing history leaves the suite's own outcome intact.
        code, _, rows, reds = run("no-history", start=False)
        self.assertEqual((code, self.confirmed, rows, reds), (1, {self.first: ["a"]}, [], []))


if __name__ == "__main__":
    unittest.main()
