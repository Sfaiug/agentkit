"""A replay abandoned during admission returns every surplus turn immediately.

Offline: real flock locks on temporary turn files, probed from separately opened handles while
the running original still holds its turn, covering stop-before-claim, refused claim, a real
`_Pieces.next` queued repeat stopped during `more`, the accepted control, the one-turn rule,
and error cleanup of `taking`.
"""

from contextlib import ExitStack, contextmanager
import fcntl
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import gate, host


def is_locked(turn):
    """Probe `turn` from a separate open file description, as another suite would."""
    with Path(turn.name).open("a") as other:
        try:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(other, fcntl.LOCK_UN)
        return False


class CancelledTurn(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-cancelled-turn-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def make_turns(self, count, prefix="turn"):
        """`count` open lock files, each exclusively locked until shed or test cleanup."""
        turns = []
        for index in range(count):
            fh = (self.root / f"{prefix}-{index}.lock").open("a")
            self.addCleanup(fh.close)
            fcntl.flock(fh, fcntl.LOCK_EX)
            turns.append(fh)
        return turns

    def test_stop_before_claim_releases_every_surplus_turn_while_original_runs(self):
        turns = self.make_turns(3)
        stop = threading.Event()
        claimed, queued_events = [], []

        @contextmanager
        def queued():
            queued_events.append("enter")
            try:
                yield
            finally:
                queued_events.append("exit")

        def more(*_args):
            stop.set()
            return turns[1:], 3

        hold = gate._GateHold(ExitStack(), turns[:1], more=more, queued=queued, cost=(0.8, 410))
        original = hold.take(lambda: False)
        self.assertIs(original, turns[0])

        with patch.object(host, "cpu_room", return_value=None):
            taken = hold.take(stop.is_set, wanted=lambda: 2,
                              claim=lambda: claimed.append(True) or True)

        self.assertIsNone(taken)
        self.assertEqual(claimed, [])
        # Before the original ends, every surplus turn is unlocked and the original stays locked.
        self.assertEqual([is_locked(turn) for turn in turns], [True, False, False])
        self.assertEqual((hold.slots, hold.idle), ([original], []))
        self.assertFalse(hold.taking.locked())
        self.assertEqual(queued_events, ["enter", "exit"])
        self.assertFalse(hold.shown)
        hold.give(original)
        self.assertTrue(is_locked(original))

    def test_stop_set_while_waiting_for_condition_lock_releases_surplus_turn(self):
        turns = self.make_turns(2)
        hold = gate._GateHold(ExitStack(), turns[:1], more=lambda *_: (turns[1:], 2),
                              cost=(0.8, 410))
        original = hold.take(lambda: False)
        start, locked, sampled, over = (threading.Event() for _ in range(4))
        claimed = []

        def keep_condition_until_cancel():
            if start.wait(3):
                with hold.lock:
                    locked.set()
                    if sampled.wait(3):
                        over.set()

        def look():
            start.set()
            if not locked.wait(3):
                raise RuntimeError("condition holder did not start")
            return None

        def stopped():
            result = over.is_set()
            if locked.is_set():
                sampled.set()
            return result

        sibling = threading.Thread(target=keep_condition_until_cancel)
        sibling.start()
        try:
            with patch.object(host, "cpu_room", look):
                taken = hold.take(stopped, claim=lambda: claimed.append(True) or True)
        finally:
            sibling.join()

        self.assertTrue(over.is_set())
        self.assertIsNone(taken)
        self.assertEqual(claimed, [])
        hold.give(taken)
        self.assertEqual([is_locked(turn) for turn in turns], [True, False])
        self.assertEqual((hold.slots, hold.idle), ([original], []))
        self.assertFalse(hold.taking.locked())

    def test_stop_during_empty_more_does_not_wait_a_poll(self):
        turns = self.make_turns(1)
        stop = threading.Event()
        waits = []

        def more(*_args):
            stop.set()
            return [], 1

        hold = gate._GateHold(ExitStack(), turns, more=more, cost=(0.8, 410))
        original = hold.take(lambda: False)
        with patch.object(hold.lock, "wait", waits.append):
            taken = hold.take(stop.is_set)

        self.assertIsNone(taken)
        self.assertEqual(waits, [])
        self.assertEqual((hold.slots, hold.idle), ([original], []))
        self.assertFalse(hold.taking.locked())

    def test_refused_claim_releases_surplus_turn_while_original_runs(self):
        turns = self.make_turns(2)
        claims = []
        hold = gate._GateHold(ExitStack(), turns[:1], more=lambda *_: (turns[1:], 2),
                              cost=(0.8, 410))
        original = hold.take(lambda: False)
        self.assertIs(original, turns[0])

        with patch.object(host, "cpu_room", return_value=None):
            taken = hold.take(lambda: False, wanted=lambda: 1,
                              claim=lambda: claims.append(True) and False)

        self.assertIsNone(taken)
        self.assertEqual(claims, [True])
        self.assertEqual([is_locked(turn) for turn in turns], [True, False])
        self.assertEqual((hold.slots, hold.idle), ([original], []))
        self.assertFalse(hold.taking.locked())

    def test_pieces_next_with_queued_repeat_stopped_during_more_releases_surplus_turn(self):
        turns = self.make_turns(3)
        stop = threading.Event()

        def more(*_args):
            stop.set()
            return turns[2:], 2

        hold = gate._GateHold(ExitStack(), turns[:2], more=more, cost=(0.8, 410))
        pieces = gate._Pieces([0, 1, 2])
        pieces.hold = hold

        with patch.object(host, "cpu_room", return_value=None):
            self.assertEqual(pieces.next(lambda: False, None), (0, turns[1], False))
            self.assertEqual(pieces.next(lambda: False, None), (1, turns[0], False))
            # Piece 0 fails and queues a real repeat while original piece 1 still runs on turns[0].
            pieces.done(0, False, turns[1], None, repeat=True)
            hold.shed()
            self.assertEqual((pieces.early, pieces.waiting, sorted(pieces.out)), (0, [0, 2], [1]))
            self.assertEqual([is_locked(turn) for turn in turns], [True, False, True])
            cancelled = pieces.next(stop.is_set, None)

        self.assertIsNone(cancelled)
        # Repeat 0 is still queued (so `spare()` cannot shed it), yet its surplus turn is free.
        self.assertEqual((pieces.early, pieces.waiting, sorted(pieces.out)), (0, [0, 2], [1]))
        self.assertEqual([is_locked(turn) for turn in turns], [True, False, False])
        self.assertEqual((hold.slots, hold.idle), ([turns[0]], []))
        self.assertFalse(hold.taking.locked())

    def test_accepted_claim_keeps_original_and_claimed_turns_locked(self):
        turns = self.make_turns(3)
        hold = gate._GateHold(ExitStack(), turns[:1], more=lambda *_: (turns[1:], 3),
                              cost=(0.8, 410))
        original = hold.take(lambda: False)
        self.assertIs(original, turns[0])

        with patch.object(host, "cpu_room", return_value=None):
            claimed = hold.take(lambda: False, wanted=lambda: 1, claim=lambda: True)

        self.assertIs(claimed, turns[1])
        # Accepted control: original and claimed turns stay locked; extra unwanted turn is shed.
        self.assertEqual([is_locked(turn) for turn in turns], [True, True, False])
        self.assertEqual((hold.slots, hold.idle), ([original, claimed], []))
        self.assertFalse(hold.taking.locked())

    def test_one_turn_rule_retains_one_turn_for_the_suite(self):
        single = self.make_turns(1, "single")
        hold_one = gate._GateHold(ExitStack(), list(single), cost=(0.8, 410))
        self.assertIsNone(hold_one.take(lambda: True))
        self.assertIsNone(hold_one.take(lambda: False, claim=lambda: False))
        self.assertTrue(is_locked(single[0]))
        self.assertEqual((hold_one.slots, hold_one.idle), (single, single))

        pair = self.make_turns(2, "pair")
        hold_two = gate._GateHold(ExitStack(), list(pair), cost=(0.8, 410))
        self.assertIsNone(hold_two.take(lambda: False, claim=lambda: False))
        self.assertEqual([is_locked(turn) for turn in pair], [True, False])
        self.assertEqual((hold_two.slots, hold_two.idle), (pair[:1], pair[:1]))

    def test_errors_release_surplus_turns_and_taking_lock(self):
        turns = self.make_turns(2)
        hold = gate._GateHold(ExitStack(), turns[:1], more=lambda *_: (turns[1:], 2),
                              cost=(0.8, 410))
        original = hold.take(lambda: False)

        def broken_claim():
            raise RuntimeError("claim failed")

        with patch.object(host, "cpu_room", return_value=None), \
                self.assertRaisesRegex(RuntimeError, "claim failed"):
            hold.take(lambda: False, wanted=lambda: 1, claim=broken_claim)

        self.assertEqual([is_locked(turn) for turn in turns], [True, False])
        self.assertFalse(hold.taking.locked())

        # Even if shed itself fails during abandonment, `taking` is not retained.
        with patch.object(host, "cpu_room", return_value=None), \
                patch.object(hold, "shed", side_effect=OSError("flock failed")), \
                self.assertRaisesRegex(OSError, "flock failed"):
            hold.take(lambda: True)
        self.assertFalse(hold.taking.locked())

        # Subsequent takers can still acquire `taking` normally.
        hold.give(original)
        self.assertIs(hold.take(lambda: False), original)


if __name__ == "__main__":
    unittest.main()
