"""What follows an Esc cancel stays the user's: `EscDetector.after` and `Relay.cancel_tail`."""
import os, pty, select, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit.pty_relay import EscDetector, Relay


class DetectorTail(unittest.TestCase):
    def test_esc_enter_cancels_and_keeps_the_enter(self):
        for enter in (b'\r', b'\n'):
            det = EscDetector(0.05)
            self.assertEqual((det.feed(b'hi\x1b' + enter + b'x', 1.0), det.cancelled, det.after),
                             (b'hi', True, enter + b'x'))
            det = EscDetector(0.05)
            self.assertEqual((det.feed(b'\x1b', 1.0), det.feed(enter, 1.04), det.cancelled, det.after),
                             (b'', b'', True, enter))

    def test_double_esc_gives_back_only_a_whole_sequence(self):
        for tail, after in ((b'[A', b'\x1b[A'), (b'OBz', b'\x1bOBz'), (b'O?g', b'O?g'),
                            (b']0;t\x07', b'\x1b]0;t\x07'), (b'x[A', b'x[A')):
            det = EscDetector(0.05)
            self.assertEqual((det.feed(b'\x1b\x1b' + tail, 1.0), det.after), (b'', after))
        det = EscDetector(0.05)
        det.feed(b'\x1b\x1b[1;', 1.0)
        self.assertEqual((det.after, det.feed(b'5A', 1.01), det.after), (b'[1;', b'', b'\x1b[1;5A'))
        for lone in (b'[', b'O'):
            det = EscDetector(0.05)
            det.feed(b'\x1b\x1b' + lone, 1.0)    # what comes at esc_wait is the next key
            self.assertEqual((det.after, det.feed(b'B', 1.05), det.after), (lone, b'', lone + b'B'))


class RelayTail(unittest.TestCase):
    def relay(self):
        master, slave = pty.openpty(); source, owner = os.pipe(); screen, sink = os.pipe()
        relay = Relay(master, source, sink, lambda _b: None, esc_wait=0.05)
        self.addCleanup(lambda: (relay.close(), [os.close(fd) for fd in (master, slave, source, owner, screen, sink)]))
        return relay, owner

    def tail(self, first, then=b'', stale=False):
        """`cancel_tail` after a double Esc and `first`, on a frozen clock: each timed wait gets
        `then` written, or readiness that reads nothing. The tail, and how many timed waits."""
        relay, owner = self.relay()
        real, waits = select.select, []
        def spy(r, w, x, timeout):
            if timeout:
                waits.append(timeout)
                if stale:
                    return r, [], []
                os.write(owner, then)
            return real(r, w, x, timeout)
        with patch('agentkit.pty_relay.time.monotonic', return_value=1.0):
            os.write(owner, b'\x1b\x1b'); relay.poll(0); os.write(owner, first)
            with patch('agentkit.pty_relay.select.select', side_effect=spy):
                return relay.cancel_tail(), len(waits)

    def test_split_arrow_after_double_esc_within_esc_wait(self):
        self.assertEqual(self.tail(b'[', b'B'), (b'\x1b[B', 1))

    def test_a_lone_bracket_or_o_stays_literal_and_only_a_begun_sequence_waits(self):
        for lone in (b'[', b'O'):
            self.assertEqual(self.tail(lone), (lone, 1))
        self.assertEqual(self.tail(b'', b'[B'), (b'', 0))
        self.assertEqual(self.tail(b'[', b'B', stale=True), (b'[', 1))

    def test_encoded_esc_then_arrow_and_a_long_queue_across_reads(self):
        relay, owner = self.relay()
        os.write(owner, b'q')
        self.assertEqual(relay.cancel_tail(), b'')    # no cancel: the input stays the child's
        relay.poll(0); os.write(owner, b'\x1b[27u\x1b'); relay.poll(0)
        os.write(owner, b'[B' + b'k' * 7000)
        self.assertEqual((relay.cancelled, relay.cancel_tail()), (True, b'\x1b[B' + b'k' * 7000))

    def test_read_ready_drains_everything_and_tells_end_from_empty(self):
        source, owner = os.pipe(); self.addCleanup(os.close, source)
        os.set_blocking(source, False)
        self.assertEqual(Relay.read_ready(source), (b'', False))
        os.write(owner, b'k' * 7000)
        self.assertEqual(Relay.read_ready(source), (b'k' * 7000, False))
        os.close(owner)
        self.assertEqual(Relay.read_ready(source), (b'', True))
        master, slave = pty.openpty(); self.addCleanup(os.close, master)
        os.close(slave)
        self.assertEqual(Relay.read_ready(master), (b'', True))


if __name__ == '__main__':
    unittest.main(verbosity=2)
