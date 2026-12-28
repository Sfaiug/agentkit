"""The first piece red on another machine has its named tests run alone here on the next free turn,
before any waiting piece: failing there, and again once the pieces started have ended, they end a
landing check's allocation, passing either time they do not.
Offline, on test_suite_helper's sandbox: a suite in four pieces starts on a machine's VMs, the
first piece run there is red, and the others there hold their VM until its repeat here passed or
holds back the piece waiting.
"""

from contextlib import ExitStack
import io
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_suite_helper as fixture
from agentkit import gate, helper, host, worker

SHARDS = [f"{k}/4" for k in range(1, 5)]


class AMachinesRedIsConfirmedHereAtOnce(unittest.TestCase):
    turn = None    # the fixture's gate is never asked: `check` hands the suite its turn

    def setUp(self):
        fixture.SuiteHelper.setUp(self)
        self.stack.enter_context(patch.object(gate, "GATE_POLL", 0.01))

    def check(self, repeat=1, *, red=1, names=("a",), held=False, turn=True, home=True, waits=True,
              blamed=True, known=(), then=0, reds=1, runs=("a",), later=None):
        """The suite's exit and text, `red` the exit of the first `reds` pieces there, the last of
        them ending first and naming `names`, `then` the later ones', and `repeat` the named
        tests' here, where the runner runs `runs`.  It has a turn here from the start (`held`),
        beside one VM, or gets one while a piece waits (`turn`), beside two; `home`, whether this
        host's work marks hold `tests`; `waits`, whether the other pieces there wait for the
        repeat; `later`, where given, the exit of the named tests' second go here."""
        self.calls, self.confirmed, self.flaky = [], {}, []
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
                self.assertTrue(begun[2].wait(10) and (nth == reds or ended.wait(10)), self.calls)
                return red, "", False
            self.assertTrue(decided.wait(10), self.calls)
            return then, "", False

        def here(*_args, env, only, ran, failed, **_kw):
            start("here", "alone" if only else env["AK_SHARD"])
            if not only:
                self.assertTrue(begun[3].wait(10), self.calls)
                return 0, "", False
            self.assertEqual(only, ["a"])
            code = repeat if self.calls.count(("here", "alone")) == 1 or later is None else later
            ran.extend(runs)
            failed.extend(runs if code else ())
            if not (code and blamed):
                decided.set()
            return code, "", False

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
                patch.object(helper, "failed", side_effect=lambda _there, shard, named="failed": (
                    [] if named != "failed" else list(names) if shard == self.first else ["b"])), \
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
        for options in ({}, {"held": True}, {"home": False}):
            with self.subTest(**options):
                code, text = self.check(0, **options)
                self.assertEqual(code, 0, text)
                self.assertEqual((self.calls[3], self.calls[-1]),
                                 (("here", "alone"), ("here", self.first)))
                self.assertEqual(sorted(self.whole[:-1]), SHARDS)
                self.assertEqual((self.confirmed, self.flaky), ({}, ["a"]))
                if options == {"home": False}:    # only the repeat, not the waiting piece
                    self.assertEqual(self.calls[4][0], "there")

    def test_passing_the_second_time_the_piece_held_back_starts_on_the_machine_too(self):
        code, text = self.check(later=0, home=False)
        self.assertEqual(code, 0, text)
        self.assertEqual(self.calls[3:5], [("here", "alone")] * 2)
        self.assertEqual((self.calls[5][0], self.calls[6:]), ("there", [("here", self.first)]))
        self.assertEqual((self.confirmed, self.flaky), ({}, ["a"]))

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


if __name__ == "__main__":
    unittest.main()
