"""Stream Esc detection and Relay esc_wait cancellation."""
import os, pty, select, sys, tty, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit.pty_relay import BUFFER_LIMIT, ESC_WAIT, EscDetector, Relay


def read_nb(fd):
    try:
        return os.read(fd, 65536)
    except BlockingIOError:
        return b''


class EscDetectorTests(unittest.TestCase):
    def test_cancel_sequences_coalesced_and_split(self):
        for seq in (b'\x1b\x1b', b'\x1b[27u', b'\x1b[27;1u', b'\x1b[27;1;27~'):
            det = EscDetector(0.05)
            self.assertEqual((det.feed(b'hi' + seq + b'q', 1.0), det.cancelled, det.deadline), (b'hi', True, None))
            self.assertEqual((det.feed(b'z', 2.0), det.tick(3.0)), (b'', b''))
            det = EscDetector(0.05)
            for i, byte in enumerate(seq):
                chunk = bytes((byte,)) + (b'q' if i == len(seq) - 1 else b'')
                self.assertEqual(det.feed(chunk, 1.0 + i * 0.01), b'')
            self.assertTrue(det.cancelled)

    def test_bare_esc_and_prefix_timeouts(self):
        det = EscDetector(ESC_WAIT)
        self.assertEqual((det.feed(b'\x1b', 1.0), det.deadline), (b'', 1.0 + ESC_WAIT))
        self.assertEqual((det.tick(1.0 + ESC_WAIT - 0.01), det.cancelled), (b'', False))
        self.assertEqual((det.tick(1.0 + ESC_WAIT), det.cancelled), (b'', True))
        late = EscDetector(0.05)
        self.assertEqual((late.feed(b'\x1b', 1.0), late.feed(b'[A', 1.05), late.cancelled), (b'', b'', True))
        for prefix in (b'\x1b[', b'\x1b[27', b'\x1b[200'):
            det = EscDetector(0.05)
            self.assertEqual((det.feed(prefix, 1.0), det.tick(1.05), det.cancelled), (b'', prefix, False))
        det = EscDetector(0.05)
        self.assertEqual((det.feed(b'\x1b[27', 1.0), det.feed(b'u', 1.05), det.cancelled), (b'', b'\x1b[27u', False))

    def test_non_matching_esc_restart_and_paste(self):
        det = EscDetector(0.05)
        for seq in (b'\x1b[A', b'\x1b[27;2u', b'\x1b[201~', b'\x1b[27\x1b[A'):
            self.assertEqual((det.feed(seq, 1.0), det.cancelled, det.deadline), (seq, False, None))
        self.assertEqual((det.feed(b'\x1b[27\x1b\x1btail', 1.0), det.cancelled), (b'\x1b[27', True))
        det = EscDetector(0.05)
        self.assertEqual((det.feed(b'\x1b[27\x1b', 1.0), det.deadline), (b'\x1b[27', 1.05))
        self.assertEqual((det.tick(1.05), det.cancelled), (b'', True))
        # Split paste start, embedded cancels/Esc, split false-prefix end, resume cancel.
        det = EscDetector(0.05)
        self.assertEqual(det.feed(b'\x1b[20', 1.0), b'')
        self.assertEqual(det.feed(b'0~\x1b\x1b\x1b[27u\x1b', 1.01), b'\x1b[200~\x1b\x1b\x1b[27u\x1b')
        self.assertEqual((det.deadline, det.tick(9.0)), (None, b''))
        self.assertEqual((det.feed(b'\x1b[201', 9.0), det.feed(b'~\x1b[27uq', 9.0), det.cancelled),
                         (b'\x1b[201', b'~', True))


class RelayEscTests(unittest.TestCase):
    def make_relay(self, *, esc_wait=0.05, output=None):
        master, slave = pty.openpty()
        source, owner = os.pipe()
        screen, sink = os.pipe()
        fds = [master, slave, source, owner, screen, sink]
        tty.setraw(slave); os.set_blocking(slave, False); os.set_blocking(screen, False)
        relay = Relay(master, source, sink, output or (lambda _b: None), esc_wait=esc_wait)
        self.addCleanup(lambda: (relay.close(), [os.close(fd) for fd in fds]))
        return relay, fds, slave, source, owner

    def test_full_queue_esc_clamp_and_interrupt_tick(self):
        now, waits, real_select = [1.0], [], select.select
        relay, _, _, _, owner = self.make_relay(esc_wait=0.05)
        relay.to_child[:] = b'x' * BUFFER_LIMIT
        os.write(owner, b'\x1b')
        def spy(r, w, x, timeout):
            waits.append(timeout)
            if len(waits) == 2:
                now[0] = 1.06
                raise InterruptedError
            return real_select(r, w, x, 0)
        with patch('agentkit.pty_relay.time.monotonic', side_effect=lambda: now[0]), \
             patch('agentkit.pty_relay.os.write', side_effect=BlockingIOError), \
             patch('agentkit.pty_relay.select.select', side_effect=spy):
            relay.poll(1.0); now[0] = 1.02
            self.assertTrue(relay.poll(1.0))
        self.assertAlmostEqual(waits[-1], 0.03)
        self.assertEqual((relay.cancelled, relay.writable, bytes(relay.to_child)), (True, False, b''))

    def test_one_byte_space_arrow_not_split(self):
        now = [1.0]
        relay, _, _, _, owner = self.make_relay(esc_wait=0.05)
        relay.to_child[:] = b'x' * (BUFFER_LIMIT - 1)
        os.write(owner, b'\x1b[A')
        with patch('agentkit.pty_relay.time.monotonic', side_effect=lambda: now[0]), \
             patch('agentkit.pty_relay.os.write', side_effect=BlockingIOError):
            relay.poll(0)
            self.assertEqual((len(relay.to_child), relay.esc.deadline), (BUFFER_LIMIT, None))
            now[0] = 2.0; relay.poll(0)
        self.assertFalse(relay.cancelled)

    def test_callback_crossing_deadline_and_master_eof_order(self):
        now = [1.0]
        relay, _, slave, source, owner = self.make_relay(
            esc_wait=0.05, output=lambda _b: now.__setitem__(0, 1.06))
        with patch('agentkit.pty_relay.time.monotonic', side_effect=lambda: now[0]):
            os.write(owner, b'\x1b'); relay.poll(0)
            os.write(slave, b'hi'); os.write(owner, b'keep'); relay.poll(0)
        self.assertEqual((relay.cancelled, read_nb(source)), (True, b'keep'))
        for esc_wait, expect in ((0.05, b'stay'), (None, b'')):
            r, fds, sl, src, own = self.make_relay(esc_wait=esc_wait)
            os.close(sl); fds.remove(sl); os.write(own, b'stay'); r.poll(0)
            self.assertEqual(read_nb(src), expect)

    def test_eof_bare_esc_prefix_full_queue_eot_and_cancelled_poll(self):
        now = [1.0]
        with patch('agentkit.pty_relay.time.monotonic', side_effect=lambda: now[0]):
            r1, fds1, _, _, own1 = self.make_relay(esc_wait=0.05)
            os.write(own1, b'\x1b'); r1.poll(0); os.close(own1); fds1.remove(own1); r1.poll(0)
            self.assertEqual((r1.cancelled, bytes(r1.to_child)), (True, b''))
            r2, fds2, sl2, _, own2 = self.make_relay(esc_wait=0.05)
            os.write(own2, b'\x1b['); r2.poll(0); os.close(own2); fds2.remove(own2); r2.poll(0)
            self.assertEqual((r2.cancelled, read_nb(sl2)), (False, b'\x1b[\x04'))
            r3, fds3, sl3, _, own3 = self.make_relay(esc_wait=0.05)
            r3.to_child[:] = b'x' * BUFFER_LIMIT
            os.close(own3); fds3.remove(own3)
            with patch('agentkit.pty_relay.os.write', side_effect=BlockingIOError):
                r3.poll(0)
            self.assertEqual((r3.input_open, len(r3.to_child)), (False, BUFFER_LIMIT))
            got = bytearray()
            for _ in range(100):
                r3.poll(0); got.extend(read_nb(sl3))
                if len(got) >= BUFFER_LIMIT + 1:
                    break
            self.assertEqual(got, b'x' * BUFFER_LIMIT + b'\x04')
        r4, _, _, _, own4 = self.make_relay(esc_wait=0.05)
        os.write(own4, b'\x1b[27u'); r4.poll(0)
        seen, real_select = [], select.select
        with patch('agentkit.pty_relay.select.select',
                   side_effect=lambda r, w, x, t: (seen.append(t), real_select(r, w, x, t))[1]):
            r4.poll(5.0, input=False)
        self.assertEqual((r4.cancelled, seen), (True, [0]))


if __name__ == '__main__':
    unittest.main(verbosity=2)
