"""Relay options: a lossless pipe, a slave that closes and reopens, canonical EOF, a wake fd.

Real PTYs and pipes; no harness, model or seat.
"""
import errno, os, pty, select, sys, termios, tty, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit.pty_relay import BUFFER_LIMIT, Relay


def take(fd):
    # A PTY hands bytes to its slave on a kernel worker, after the master's write returns.
    try: return os.read(fd, 65536) if select.select([fd], [], [], 0.01)[0] else b''
    except BlockingIOError: return b''


class RelayTransport(unittest.TestCase):
    def make(self, raw=True, **options):
        master, slave = pty.openpty(); source, owner = os.pipe(); screen, sink = os.pipe()
        fds = [master, slave, source, owner, screen, sink]
        if raw: tty.setraw(slave)
        os.set_blocking(slave, False); os.set_blocking(screen, False)
        relay = Relay(master, source, sink, lambda _b: None, **options)
        self.addCleanup(lambda: (relay.close(), [os.close(fd) for fd in fds]))
        return relay, fds

    def deliver(self, relay, slave, size, feed=lambda: None):
        got = bytearray()
        for _ in range(5000):
            feed(); relay.poll(0); got += take(slave)
            if len(got) >= size: return bytes(got)

    def sent(self, relay, master):
        written, real = bytearray(), os.write
        def spy(fd, chunk):
            count = real(fd, chunk)
            if fd == master: written.extend(chunk[:count])
            return count
        with patch('agentkit.pty_relay.os.write', side_effect=spy):
            for _ in range(20): relay.poll(0)
        return bytes(written)

    def lines(self, slave, *expected):
        for line in expected:
            self.assertTrue(select.select([slave], [], [], 5)[0])
            self.assertEqual(os.read(slave, 1024), line)

    def test_skip(self):
        relay, (master, slave, _, owner, screen, _) = self.make()
        self.assertIsNone(relay.skip)
        key, skip, real = b'\x1b[1;2C', b'\x1d', os.write
        captures, actions, sent = [], [], bytearray()
        def capture():
            frame = Relay.read_ready(screen)[0]
            captures.append((bytes(sent), frame))
            return lambda: actions.append((bytes(sent), frame))
        relay.skip = capture
        def write(fd, chunk):
            nonlocal room, interrupt
            if fd != master: return real(fd, chunk)
            if not room: raise BlockingIOError
            if interrupt:
                interrupt = False
                redraw(b'final')
                raise InterruptedError
            count = real(fd, chunk[:room])
            sent.extend(chunk[:count]); room -= count
            if sent == key: redraw(b'first')
            return count
        def redraw(frame):
            real(slave, frame)
            self.assertTrue(select.select([master], [], [], 5)[0])
        room, interrupt = 2, False
        with patch('agentkit.pty_relay.os.write', write):
            real(owner, key); relay.poll(0)
            real(owner, skip); relay.poll(0)
            self.assertEqual((bytes(sent), captures), (key[:2], []))
            room = len(key) - 2; relay.poll(0)
            self.assertEqual((captures, actions), ([(key, b'first')], []))
            redraw(b'next'); room, interrupt = 1, True; relay.poll(0)
            self.assertEqual(captures, [(key, b'first'), (key, b'next'), (key, b'final')])
            self.assertEqual(actions, [(key + skip, b'final')])
            mixed = [skip + b'x', b'y' + skip, b'\x1b[20', b'0~', skip, b'\x1b[2', b'01~']
            for chunk in mixed:
                relay.skip = None if chunk in (b'0~', b'01~') else capture
                real(owner, chunk); relay.poll(0, master=False)
            real(owner, skip); relay.poll(0, master=False)
            relay.skip = capture    # installed after the first skip was queued
            real(owner, skip); relay.poll(0, master=False)
            before = key + skip + b''.join(mixed)
            expected = before + skip * 2
            room = len(expected)
            self.assertEqual(self.deliver(relay, slave, len(expected)), expected)
            self.assertEqual(captures[3:], [(before, b''), (before + skip, b'')])
            self.assertEqual(actions[1:], [(before + skip, b''), (expected, b'')])

    def test_skip_flushes_the_rest_of_a_redraw_when_stdout_recovers(self):
        relay, (master, slave, _, owner, screen, sink) = self.make()
        real, frames, blocked = os.write, [], True
        relay.skip = lambda: frames.append(Relay.read_ready(screen)[0])
        relay.to_owner.extend(b'old')
        os.write(slave, b'next')
        self.assertTrue(select.select([master], [], [], 5)[0])
        os.write(owner, b'\x1d')
        def stall(fd, data):
            nonlocal blocked
            if fd == sink and blocked:
                blocked = False
                raise BlockingIOError
            return real(fd, data)
        with patch('agentkit.pty_relay.BUFFER_LIMIT', 4), patch('agentkit.pty_relay.os.write', stall):
            self.assertEqual(self.deliver(relay, slave, 1), b'\x1d')
        self.assertEqual(frames, [b'oldnext'])

    def test_skip_is_only_for_plain_input(self):
        for options in ({'esc_wait': 0.05}, {'keep_input': True}):
            relay, (_, slave, _, owner, _, _) = self.make(**options)
            relay.skip = self.fail
            os.write(owner, b'\x1d')
            self.assertEqual(self.deliver(relay, slave, 1), b'\x1d')

    def test_lossless_input_waits_for_room_and_keeps_escapes_whole(self):
        relay, (master, slave, _, owner, _, _) = self.make(esc_wait=0.05, drop_overflow=False)
        data, real, calls = os.urandom(512 * 1024).replace(b'\x1b', b'x'), os.write, [0]
        pending = [memoryview(data)]; os.set_blocking(owner, False)
        def slow(fd, chunk):    # the child takes 4 KiB per poll, so the queue backs up
            if fd != master: return real(fd, chunk)
            calls[0] += 1
            if calls[0] % 2: return real(fd, chunk[:4096])
            raise BlockingIOError
        def feed():
            self.assertLessEqual(len(relay.to_child), BUFFER_LIMIT)
            try: pending[0] = pending[0][real(owner, pending[0]):]
            except BlockingIOError: pass
        with patch('agentkit.pty_relay.os.write', side_effect=slow):
            self.assertEqual(self.deliver(relay, slave, len(data), feed), data)
        filler = b'x' * (BUFFER_LIMIT - 1); relay.to_child[:] = filler; real(owner, b'\x1b[A')
        with patch('agentkit.pty_relay.time.monotonic', return_value=1.0), \
             patch('agentkit.pty_relay.os.write', side_effect=BlockingIOError):
            for _ in range(3): relay.poll(0)    # one byte of room: one byte per read
        self.assertEqual(bytes(relay.to_child), filler + b'\x1b[A')
        self.assertEqual(self.deliver(relay, slave, BUFFER_LIMIT + 2), filler + b'\x1b[A')

    def test_a_closed_slave_keeps_input_and_ends_it_in_the_mode_it_reopens_in(self):
        # stdin ends once the slave went, its input queued; or before, the PTY taking the
        # input and one VEOF of two, and the old reader its line.
        for ended, took, queued, eof in ((False, 0, b'device-code', b'\x05\x05'), (True, 12, b'', b'\x05')):
            with self.subTest(ended=ended):
                relay, fds = self.make(raw=False, keep_input=True)
                master, slave, _, owner, _, _ = fds; name = os.ttyname(slave)
                os.write(owner, b'device-code')
                if ended: os.close(owner); fds.remove(owner)
                room, real = [took], os.write
                def full(fd, chunk):
                    if fd != master: return real(fd, chunk)
                    if not room[0]: raise BlockingIOError
                    count = real(fd, chunk[:room[0]]); room[0] -= count
                    return count
                with patch('agentkit.pty_relay.os.write', side_effect=full):
                    for _ in range(3): relay.poll(0)
                    if ended: self.lines(slave, b'device-code')
                    os.close(slave); fds.remove(slave)
                    for _ in range(100):    # the PTY takes nothing more until the relay sees it go
                        if relay.master_open: relay.poll(0.05)
                if not ended: os.close(owner); fds.remove(owner); relay.poll(0)
                self.assertEqual((relay.master_open, relay.writable, relay.input_open), (False, True, False))
                self.assertEqual((bytes(relay.to_child), relay._eof_due), (queued, True))
                slave = os.open(name, os.O_RDWR | os.O_NOCTTY); fds.append(slave)
                attrs = termios.tcgetattr(slave)    # reopened canonical with a VEOF of its own
                attrs[3] |= termios.ICANON; attrs[6][termios.VEOF] = b'\x05'
                termios.tcsetattr(slave, termios.TCSANOW, attrs); relay.master_open = True
                self.assertEqual(self.sent(relay, master), queued + eof)
                self.lines(slave, *([queued] if queued else []), b'')

    def test_an_escape_prefix_at_eof_leaves_only_as_the_pty_takes_it(self):
        # The PTY paused, its slave closed, or its write refused after it took 0, 2 or 5 bytes.
        for case in ('paused', 'closed', 0, 2, 5):
            with self.subTest(case=case):
                relay, fds = self.make(esc_wait=60, keep_input=True)
                master, slave, _, owner, _, _ = fds; name = os.ttyname(slave)
                if case == 'closed':
                    os.close(slave); fds.remove(slave)
                    for _ in range(100):
                        if relay.master_open: relay.poll(0.05)
                os.write(owner, b'data\x1b['); os.close(owner); fds.remove(owner)
                for _ in range(3): relay.poll(0, master=case == 'closed')
                took = case if isinstance(case, int) else 0
                if isinstance(case, int):
                    room, real = [took], os.write
                    def refuse(fd, chunk):
                        if not room[0]: raise OSError(errno.EIO, 'slave closed')
                        count = real(fd, chunk[:room[0]]); room[0] = 0
                        return count
                    with patch('agentkit.pty_relay.os.write', side_effect=refuse): relay.poll(0)
                self.assertEqual((bytes(relay.to_child), relay.input_open, relay.master_open),
                                 (b'data'[took:], False, case == 'paused'))
                if case == 'closed':
                    slave = os.open(name, os.O_RDWR | os.O_NOCTTY); fds.append(slave); tty.setraw(slave)
                relay.master_open = True
                self.assertEqual(self.sent(relay, master), b'data\x1b[\x04'[took:])

    def test_eof_first_ends_a_canonical_readers_partial_line(self):
        cases = ((False, b'device-code', b'\x04\x04', [b'device-code', b'']),
                 (False, b'line\n', b'\x04', [b'line\n', b'']), (True, b'device-code', b'\x04', []))
        for options in ({'esc_wait': 0.05}, {'keep_input': True}):
            for raw, sent, eof, reads in cases:
                with self.subTest(**options, raw=raw, sent=sent):
                    relay, fds = self.make(raw=raw, **options)
                    master, slave, _, owner, _, _ = fds
                    os.write(owner, sent); os.close(owner); fds.remove(owner)
                    self.assertEqual(self.sent(relay, master), sent + eof)
                    self.lines(slave, *reads)

    def test_a_wake_byte_ends_a_wait_and_close_restores_what_it_can(self):
        wake, waker = os.pipe()
        relay, fds = self.make(wake_fd=wake)
        fds += [wake, waker]; master, _, source, _, _, sink = fds[:6]
        calls, real = [], select.select
        def spy(r, w, x, timeout):
            ready = real(r, w, x, timeout)
            calls.append((list(r), timeout, ready[0]))
            return ready
        with patch('agentkit.pty_relay.select.select', side_effect=spy):
            os.write(waker, b'!'); relay.poll(5.0, master=False)
            # One five-second wait, ended by the wake byte, with the PTY left alone.
            self.assertEqual(calls, [([source, wake], 5.0, [wake])])
            self.assertEqual(take(wake), b'')    # drained
            os.close(waker); fds.remove(waker)
            relay.poll(5.0, master=False); relay.poll(0, master=False)
        self.assertEqual((relay.wake_fd, calls[-1][0]), (None, [source]))
        self.assertFalse(any(os.get_blocking(fd) for fd in (master, source, sink, wake)))
        os.close(master); fds.remove(master); relay.close()
        self.assertTrue(all(os.get_blocking(fd) for fd in (source, sink, wake)))


if __name__ == '__main__':
    unittest.main(verbosity=2)
