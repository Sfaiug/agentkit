"""One local named repeat can take the next waiting piece's turn."""

from contextlib import ExitStack
import errno
from io import BytesIO
import threading
import unittest
from unittest.mock import patch

import test_suite_pieces as fixture
from agentkit import gate, host, worker


class EarlyLocalConfirmation(unittest.TestCase):
    setUp = fixture.SuitePieces.setUp

    def split(self, repeat=1, *, first=1, known=(), names=True, last=False, asks=None):
        # Two turns, no more available. The second stays occupied until we see what
        # took the first one's place, even on a gate that just starts piece three.
        sibling, release = threading.Event(), threading.Event()
        slots = [self.stack.enter_context((self.root / str(i)).open("a")) for i in range(2)]
        hold = gate._GateHold(ExitStack(), slots)
        self.calls, self.raw, self.pieces, self.confirmed, self.flaky = [], {}, {}, {}, []
        red = "4/4" if last else "1/4"

        def boxed(*_args, env, only, ran, failed, flaky, output, on_timeout, **_kw):
            shard = env["AK_SHARD"]
            if only is not None:
                self.assertEqual((shard, only), ("1/1", ["a"]))
                self.calls.append("alone")
                release.set()
                if self.calls.count("alone") == 1:
                    if isinstance(repeat, Exception):
                        raise repeat
                    if repeat == "silence":
                        on_timeout("silence", 101)
                        return worker.TIMEOUT, "", True
                    if repeat == "wrong":
                        ran.append("b")
                        return 0, "", False
                    if not gate.ran_to_end(repeat):
                        flaky.append("interrupted")
                    ran.extend(only)
                    if repeat:
                        failed.extend(only)
                        output.write(b"isolated failure\n")
                    return repeat, "", False
                ran.extend(only)
                return 0, "", False
            self.calls.append(shard)
            if shard == "2/4":
                sibling.set()
                self.assertTrue(release.wait(10))
                self.calls.append("released")
            if shard == "3/4":
                release.set()
            if shard == "1/4":
                self.assertTrue(sibling.wait(10))
            if shard == red and self.calls.count(red) == 1:
                if names:
                    ran.append("a")
                    failed.append("a")
                output.write(b"original failure\n")
                return first, "", False
            return 0, "", False

        with patch.object(gate._GATE_HELD, "hold", hold, create=True), \
                patch.object(gate._GATE_HELD, "here", asks, create=True), \
                patch.object(host, "cpu_room", return_value=0), \
                patch.object(hold, "give", wraps=hold.give) as give, \
                patch.object(worker, "boxed", boxed):
            code, text, killed = gate.run_suite(
                fixture.SUITE, 60, cwd=self.root, activity=self.run_dir / "gate.log",
                output=BytesIO(), raw=self.raw, pieces=self.pieces, confirmed=self.confirmed,
                flaky=self.flaky, known=known,
                on_timeout=lambda why, pid: self.fail(f"discarded stop reported: {why} {pid}"))
        self.assertFalse(killed, text)
        # Whole pieces and the early repeat each return a turn. Ordinary named goes
        # run without one.
        whole = sum("/4" in call for call in self.calls)
        self.assertEqual(sum(call.args[0] is not None for call in give.call_args_list),
                         whole + (self.calls[2] == "alone"))
        self.assertEqual(hold.idle, hold.slots)
        self.assertEqual(self.pieces, {f"{i}/4": code if i == 1 else 0 for i in range(1, 5)})
        self.assertCountEqual(self.calls[:2], ["1/4", "2/4"])
        self.assertEqual(self.calls.count("3/4"), 1)
        self.assertEqual(self.calls.count("4/4"), 1 + last)
        self.assertFalse(list(self.run_dir.glob("*-piece-*.log")))
        return code, text

    def test_repeat_failure_takes_the_next_turn_and_decides_the_piece(self):
        code, text = self.split()
        self.assertEqual(self.calls[2], "alone")
        self.assertEqual(self.raw["1/4"], [1, 1])
        self.assertEqual(code, 1)
        self.assertEqual(self.confirmed, {"1/4": ["a"]})
        self.assertEqual(self.flaky, [])
        self.assertIn("its failed tests failed again, run alone\nisolated failure", text)

    def test_passing_alone_still_owes_the_whole_piece_after_its_siblings(self):
        code, text = self.split(0)
        self.assertEqual(self.calls[2], "alone")
        self.assertEqual(self.calls[-1], "1/4")
        self.assertEqual(self.raw["1/4"], [1, 0, 0])
        self.assertEqual(code, 0, text)
        self.assertEqual(self.flaky, ["a"])
        self.assertIn("original failure", text)

    def test_interruption_or_missing_coverage_leaves_the_ordinary_repeat_due(self):
        launch = BlockingIOError(errno.EAGAIN, "temporary sandbox launch failure")
        for repeat, exit_code in ((-15, -15), (143, 143), (126, 126), ("wrong", 0),
                                  (launch, None), ("silence", None)):
            with self.subTest(repeat=repeat):
                code, text = self.split(repeat)
                self.assertEqual(self.calls[2], "alone")
                self.assertEqual(self.calls[-2:], ["alone", "1/4"])
                self.assertEqual(self.raw["1/4"], [1, exit_code, 0, 0])
                self.assertEqual(code, 0, text)
                self.assertEqual(self.confirmed, {})
                self.assertEqual(self.flaky, ["a"])
                self.assertIn("original failure", text)

    def test_busy_gives_back_the_turn_before_the_ordinary_repeat(self):
        with patch.object(gate, "busy_turn", return_value=0) as busy:
            code, text = self.split(gate.SUITE_BUSY)
        busy.assert_called_once()
        self.assertEqual(self.calls[2], "alone")
        self.assertEqual(self.calls[-2:], ["alone", "1/4"])
        self.assertEqual(self.raw["1/4"], [1, 0, 0])
        self.assertEqual(self.flaky, ["a"])
        self.assertEqual(code, 0, text)

    def test_only_one_repeat_gets_a_turn_ahead_of_waiting_pieces(self):
        # Another suite holds the second turn for the entire split.
        hold = gate._GateHold(ExitStack(), [object()], pieces=2)
        calls, confirmed = [], {}

        def boxed(*_args, env, only, ran, failed, **_kw):
            name = only[0] if only else env["AK_SHARD"][0]
            calls.append(f"alone {name}" if only else name)
            ran.append(name)
            if name in ("1", "2"):
                failed.append(name)
                return 1, "", False
            return 0, "", False

        with patch.object(gate._GATE_HELD, "hold", hold, create=True), \
                patch.object(worker, "boxed", boxed):
            gate.run_suite(fixture.SUITE, 60, cwd=self.root, activity=self.run_dir / "gate.log",
                           output=BytesIO(), confirmed=confirmed)
        self.assertEqual(calls, ["1", "alone 1", "2", "3", "4", "alone 2"])
        self.assertEqual(confirmed, {"1/4": ["1"], "2/4": ["2"]})

    def test_only_a_local_named_exit_one_with_work_waiting_and_no_known_red(self):
        for options in (dict(known=["other"]), dict(asks="helper busy"), dict(last=True),
                        dict(first=2), dict(names=False), dict(first=-15)):
            with self.subTest(options=options):
                code, text = self.split(0, **options)
                self.assertEqual(code, 0, text)
                self.assertEqual(self.calls[2], "3/4")
                self.assertEqual(self.calls.count("alone"), int(
                    options.get("names", True) and options.get("first", 1) > 0))

    def test_an_exception_releases_waiters_and_cleans_up(self):
        with self.assertRaisesRegex(RuntimeError, "fixture"):
            self.split(RuntimeError("fixture"))
        self.assertEqual(self.calls[2], "alone")
        self.assertFalse(list(self.run_dir.glob("*-piece-*.log")))


if __name__ == "__main__":
    unittest.main()
