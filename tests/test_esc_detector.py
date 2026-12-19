"""Stream Esc detection and Relay esc_wait cancellation."""
import os, pty, select, sys, tty, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit.pty_relay import BUFFER_LIMIT, ESC_WAIT, EscDetector, Relay


def read_nb(fd):
    try: return os.read(fd, 65536)
    except BlockingIOError: return b''


class EscDetectorTests(unittest.TestCase):
    def test_ctrl_c_cancels_only_when_requested_and_outside_a_paste(self):
        det = EscDetector()
        self.assertEqual(det.feed(b'\x03', 1), b'\x03')
        det.cancel_on_ctrl_c = True
        paste = b'\x1b[200~\x03\x1b[201~'
        self.assertEqual(det.feed(paste, 2), paste)
        self.assertEqual(det.feed(b'a\x03b', 3), b'a')
        self.assertEqual((det.cancelled, det.after), (True, b'b'))

    def test_cancel_sequences_coalesced_and_split(self):
        for seq in (b'\x1b\x1b', b'\x1b[27u', b'\x1b[27;1u', b'\x1b[27;1;27~'):
            det = EscDetector(0.05)
            self.assertEqual((det.feed(b'hi' + seq + b'q', 1.0), det.cancelled, det.deadline), (b'hi', True, None))
            self.assertEqual((det.feed(b'z', 2.0), det.tick(3.0)), (b'', b''))
            det = EscDetector(0.05)
            for i, byte in enumerate(seq):
                self.assertEqual(det.feed(bytes((byte,)) + (b'q' if i == len(seq) - 1 else b''), 1.0 + i * 0.01), b'')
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
        self.assertEqual((det.feed(b'\x1b[27\x1b', 1.0), det.deadline, det.tick(1.05), det.cancelled),
                         (b'\x1b[27', 1.05, b'', True))
        det = EscDetector(0.05)
        self.assertEqual((det.feed(b'\x1b[20', 1.0), det.feed(b'0~\x1b\x1b\x1b[27u\x1b', 1.01)),
                         (b'', b'\x1b[200~\x1b\x1b\x1b[27u\x1b'))
        self.assertEqual((det.deadline, det.tick(9.0)), (None, b''))
        self.assertEqual((det.feed(b'\x1b[201', 9.0), det.feed(b'~\x1b[27uq', 9.0), det.cancelled), (b'\x1b[201', b'~', True))


class RelayEscTests(unittest.TestCase):
    def make_relay(self, *, esc_wait=0.05, output=None):
        master, slave = pty.openpty(); source, owner = os.pipe(); screen, sink = os.pipe()
        fds = [master, slave, source, owner, screen, sink]
        tty.setraw(slave); os.set_blocking(slave, False); os.set_blocking(screen, False)
        relay = Relay(master, source, sink, output or (lambda _b: None), esc_wait=esc_wait)
        self.addCleanup(lambda: (relay.close(), [os.close(fd) for fd in fds]))
        return relay, fds, slave, source, owner, screen, sink

    def test_full_queue_esc_clamp_interrupt_and_arrow(self):
        now, waits, real_select = [1.0], [], select.select
        relay, _, _, _, owner, _, _ = self.make_relay(esc_wait=0.05)
        relay.to_child[:] = b'x' * BUFFER_LIMIT; os.write(owner, b'\x1b')
        def spy(r, w, x, timeout):
            waits.append(timeout)
            if len(waits) == 2:
                now[0] = 1.06; raise InterruptedError
            return real_select(r, w, x, 0)
        with patch('agentkit.pty_relay.time.monotonic', side_effect=lambda: now[0]), \
             patch('agentkit.pty_relay.os.write', side_effect=BlockingIOError), \
             patch('agentkit.pty_relay.select.select', side_effect=spy):
            relay.poll(1.0); now[0] = 1.02; self.assertTrue(relay.poll(1.0))
        self.assertAlmostEqual(waits[-1], 0.03)
        self.assertEqual((relay.cancelled, relay.writable, bytes(relay.to_child)), (True, False, b''))
        now[0] = 1.0
        r2, _, _, _, own2, _, _ = self.make_relay(esc_wait=0.05)
        r2.to_child[:] = b'x' * (BUFFER_LIMIT - 1); os.write(own2, b'\x1b[A')
        with patch('agentkit.pty_relay.time.monotonic', side_effect=lambda: now[0]), \
             patch('agentkit.pty_relay.os.write', side_effect=BlockingIOError):
            r2.poll(0); self.assertEqual((len(r2.to_child), r2.esc.deadline), (BUFFER_LIMIT, None))
            now[0] = 2.0; r2.poll(0)
        self.assertFalse(r2.cancelled)

    def test_callback_crossing_deadline_and_master_eof_order(self):
        now = [1.0]
        relay, _, slave, source, owner, _, _ = self.make_relay(
            esc_wait=0.05, output=lambda _b: now.__setitem__(0, 1.06))
        with patch('agentkit.pty_relay.time.monotonic', side_effect=lambda: now[0]):
            os.write(owner, b'\x1b'); relay.poll(0)
            os.write(slave, b'hi'); os.write(owner, b'keep'); relay.poll(0)
        self.assertEqual((relay.cancelled, read_nb(source)), (True, b'keep'))
        for esc_wait, expect in ((0.05, b'stay'), (None, b'')):
            r, fds, sl, src, own, _, _ = self.make_relay(esc_wait=esc_wait)
            os.close(sl); fds.remove(sl); os.write(own, b'stay'); r.poll(0)
            self.assertEqual(read_nb(src), expect)

    def test_eof_bare_esc_prefix_full_queue_eot_and_cancelled_finish(self):
        with patch('agentkit.pty_relay.time.monotonic', return_value=1.0):
            r1, fds1, _, _, own1, _, _ = self.make_relay(esc_wait=0.05)
            os.write(own1, b'\x1b'); r1.poll(0); os.close(own1); fds1.remove(own1); r1.poll(0)
            self.assertEqual((r1.cancelled, bytes(r1.to_child)), (True, b''))
            r2, fds2, sl2, _, own2, _, _ = self.make_relay(esc_wait=0.05)
            os.write(own2, b'\x1b['); r2.poll(0); os.close(own2); fds2.remove(own2); r2.poll(0)
            self.assertEqual((r2.cancelled, read_nb(sl2)), (False, b'\x1b[\x04'))
            for spare, pre in ((0, b''), (0, b'\x1b['), (1, b'\x1b[')):
                r, fds, sl, _, own, _, _ = self.make_relay(esc_wait=0.05)
                filler = b'x' * (BUFFER_LIMIT - spare); r.to_child[:] = filler
                if pre: os.write(own, pre)
                os.close(own); fds.remove(own)
                with patch('agentkit.pty_relay.os.write', side_effect=BlockingIOError): r.poll(0); r.poll(0)
                self.assertEqual((r.cancelled, r.input_open, bytes(r.to_child)), (False, False, filler))
                got, want = bytearray(), filler + pre + b'\x04'
                for _ in range(100):
                    r.poll(0); got.extend(read_nb(sl))
                    if len(got) >= len(want): break
                self.assertEqual(got, want)
        seen, waits, in_cb, real_select = [], [], [False], select.select
        def on_out(_b):
            in_cb[0] = True
            try: r4.poll(5.0, input=False)
            finally: in_cb[0] = False
        r4, _, sl4, _, own4, screen, sink = self.make_relay(esc_wait=0.05, output=on_out)
        os.write(own4, b'\x1b[27u'); r4.poll(0)
        for chunk in (b'x' * 4096, b'x'):
            while True:
                try: os.write(sink, chunk)
                except BlockingIOError: break
        os.write(sl4, b'final')
        def obs(r, w, x, t):
            if in_cb[0]: seen.append(t)
            elif sink in w:
                waits.append(t)
                if t > 0 or len(waits) == 4: os.read(screen, 4096)
            return real_select(r, w, x, t)
        with patch('agentkit.pty_relay.select.select', side_effect=obs): r4.finish()
        self.assertEqual((r4.cancelled, bytes(r4.to_owner), seen, any(w > 0 for w in waits)), (True, b'', [0], True))


if __name__ == '__main__':
    unittest.main(verbosity=2)
