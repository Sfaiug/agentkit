"""Bounded, nonblocking terminal transport, independent of the program in the PTY."""
import errno
import os
import select
import termios
import time

# A ceiling on queued bytes per direction, not a throughput limit. A slow reader
# backs up its writer; readiness lets a faster one use the next chunk immediately.
BUFFER_LIMIT = 64 * 1024
ESC_WAIT = 0.05

_CANCEL_SEQS = (b'\x1b\x1b', b'\x1b[27u', b'\x1b[27;1u', b'\x1b[27;1;27~')
_PASTE_START, _PASTE_END = b'\x1b[200~', b'\x1b[201~'
_WATCHED = _CANCEL_SEQS + (_PASTE_START,)


class EscDetector:
    """Byte-stream Esc detector that tolerates split reads and bracketed paste."""

    def __init__(self, esc_wait=ESC_WAIT):
        self.esc_wait = esc_wait
        self.cancelled = self._paste = False
        self.deadline = None
        self._buf = self._tail = b''

    def tick(self, now):
        if self.cancelled or self.deadline is None or now < self.deadline:
            return b''
        buf, self._buf, self.deadline = self._buf, b'', None
        if buf == b'\x1b':
            self.cancelled = True
            return b''
        return buf

    def feed(self, data, now):
        out = bytearray(self.tick(now))
        if self.cancelled:
            return bytes(out)
        if not self._paste and not self._buf and 0x1b not in data:
            return bytes(out) + data
        for byte in data:
            ch = bytes((byte,))
            if self._paste:
                out.append(byte)
                self._tail = (self._tail + ch)[-len(_PASTE_END):]
                if self._tail == _PASTE_END:
                    self._paste, self._tail = False, b''
                continue
            seq = self._buf + ch
            if seq in _CANCEL_SEQS:
                self._buf, self.deadline, self.cancelled = b'', None, True
                return bytes(out)
            if seq == _PASTE_START:
                out.extend(seq)
                self._buf, self.deadline, self._paste, self._tail = b'', None, True, b''
                continue
            if any(target.startswith(seq) for target in _WATCHED):
                self._buf, self.deadline = seq, now + self.esc_wait
                continue
            if byte == 0x1b:
                out.extend(self._buf)
                self._buf, self.deadline = ch, now + self.esc_wait
            else:
                out.extend(seq)
                self._buf, self.deadline = b'', None
        return bytes(out)


class Relay:
    """`drop_overflow=False` stops reading stdin at a full queue rather than drop what Esc
    detection reads past it. `keep_input=True` keeps queued input and its EOF while the slave
    is closed, until the caller reopens it and sets `master_open`. `wake_fd` ends a wait."""

    def __init__(self, master, stdin, stdout, output, *, esc_wait=None, drop_overflow=True,
                 keep_input=False, wake_fd=None):
        self.master, self.stdin, self.stdout = master, stdin, stdout
        self.output = output
        self.esc = None if esc_wait is None else EscDetector(esc_wait)
        self.drop_overflow, self.keep_input, self.wake_fd = drop_overflow, keep_input, wake_fd
        self.input_open = self.master_open = self.writable = True
        self.to_child, self.to_owner = bytearray(), bytearray()
        self._eof_tail = bytearray()
        self._eof_due = False
        self._last_child_byte = None
        # stdin and stdout may share an open file description. Save all of them
        # before changing any, and restore them before the caller closes them.
        self.blocking = {fd: os.get_blocking(fd) for fd in (master, stdin, stdout, wake_fd) if fd is not None}
        try:
            for fd in self.blocking:
                os.set_blocking(fd, False)
        except BaseException:
            self.close()
            raise

    def close(self):
        for fd, blocking in self.blocking.items():
            try:
                os.set_blocking(fd, blocking)
            except OSError:
                pass    # the caller closed this one already; restore the rest

    @property
    def active(self):
        return self.master_open or bool(self.to_owner)

    @property
    def cancelled(self):
        return bool(self.esc and self.esc.cancelled)

    def _cancel(self):
        self.writable = False
        self.to_child.clear()
        self._eof_tail.clear()
        self._eof_due = False

    def _queue_child(self, data):
        space = BUFFER_LIMIT - len(self.to_child) if self.drop_overflow else len(data)
        if data and self.writable and space > 0:
            self.to_child.extend(data[:space])
            return True
        return False

    def _flush_eof(self):
        space = BUFFER_LIMIT - len(self.to_child)
        if self._eof_tail and self.writable and space > 0:
            self.to_child.extend(self._eof_tail[:space])
            del self._eof_tail[:space]

    def _eof_bytes(self, before):
        """What ends input after `before` and the bytes written so far: canonical VEOF is EOF
        only at a line start, and after a partial line only hands that line over, so a second
        follows."""
        if self.esc is None and not self.keep_input:
            return b'\x04'
        try:
            iflag, _, _, lflag, _, _, cc = termios.tcgetattr(self.master)
        except (OSError, termios.error):
            return b'\x04'
        veof, veol = cc[termios.VEOF], cc[termios.VEOL]
        if not lflag & termios.ICANON or veof == b'\0':
            return b'\x04'
        ends = {None, 0x0a, veof[0], 0x0d if iflag & termios.ICRNL else None, veol[0] or None}
        return veof if (before[-1] if before else self._last_child_byte) in ends else veof * 2

    def _tick(self):
        if self.esc is None:
            return False
        was_cancelled = self.esc.cancelled
        flushed = self.esc.tick(time.monotonic())
        if self.esc.cancelled:
            self._cancel()
            return not was_cancelled
        return self._queue_child(flushed)

    def poll(self, timeout, *, input=True, master=True):
        """Move ready bytes in both directions; return whether anything moved.

        No write, including one following writable readiness, may block: a PTY
        can accept only part of it. Full queues stop reads in that direction,
        except stdin stays readable with `esc_wait` so Esc still cancels (and
        `timeout` clamps to the Esc deadline, or 0 once cancelled).
        `master=False` leaves the PTY alone, as if its slave were closed.
        """
        moved = self._tick()
        self._flush_eof()
        reads, writes = [], []
        if master and self.master_open and len(self.to_owner) < BUFFER_LIMIT:
            reads.append(self.master)
        if input and self.input_open and self.writable and (
                self.esc and self.drop_overflow or len(self.to_child) < BUFFER_LIMIT):
            reads.append(self.stdin)
        if self.wake_fd is not None:
            reads.append(self.wake_fd)
        if self.to_owner:
            writes.append(self.stdout)
        if (self.to_child or self._eof_due) and self.writable and master and self.master_open:
            writes.append(self.master)
        wait = 0 if self.cancelled else max(0, timeout)
        if self.esc and self.esc.deadline is not None:
            wait = min(wait, max(0.0, self.esc.deadline - time.monotonic()))
        try:
            ready, _, _ = select.select(reads, writes, [], wait)
        except InterruptedError:
            return self._tick() or moved
        if self.wake_fd in ready:
            try:
                if not os.read(self.wake_fd, 64):
                    self.wake_fd = None    # its writer closed: waiting on it would spin
            except OSError:
                pass
        for fd, pending in ((self.master, self.to_owner), (self.stdin, self.to_child)):
            if fd == self.stdin:
                moved |= self._tick()
                if self.esc and not self.writable:
                    continue
            if fd not in ready:
                continue
            size = BUFFER_LIMIT if fd == self.stdin and self.esc and self.drop_overflow else BUFFER_LIMIT - len(pending)
            if size <= 0:
                continue    # an Esc prefix the tick above let go filled the queue
            try:
                data = os.read(fd, size)
            except (BlockingIOError, InterruptedError):
                continue
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b''
            if fd == self.master:
                if data:
                    pending.extend(data)
                    self.output(data)
                else:
                    self.master_open = False
                    if not self.keep_input:
                        self._cancel()
            elif data:
                if self.esc:
                    data = self.esc.feed(data, time.monotonic())
                self._cancel() if self.cancelled else self._queue_child(data)
            else:
                self.input_open = False
                flushed = self.esc.tick(self.esc.deadline) if self.esc and self.esc.deadline is not None else b''
                if self.cancelled:
                    self._cancel()
                else:
                    self._eof_tail.extend(flushed)
                    self._eof_due = True
                    self._flush_eof()
            moved = True
        # Write new reads in this poll too: leaving a draft only in our queue
        # hides it from terminal unread-input checks until the next poll.
        for fd, pending in ((self.stdout, self.to_owner), (self.master, self.to_child)):
            if fd == self.master and not (self.writable and master and self.master_open):
                continue
            while True:
                # EOF is encoded at each try, in its reader's mode then: a slave reopened
                # since stdin ended, or since the PTY refused it, may read in another. It
                # goes in one write with the input before it, so a reader sees both at once.
                eof = fd == self.master and self._eof_due and not self._eof_tail
                data = pending + self._eof_bytes(pending) if eof else pending
                if not data:
                    break
                try:
                    count = os.write(fd, data)
                except BlockingIOError:
                    break
                except InterruptedError:
                    continue
                except OSError as exc:
                    if fd == self.master and exc.errno == errno.EIO:
                        if self.keep_input:
                            self.master_open = False
                        else:
                            self._cancel()
                        break
                    raise
                if not count:
                    raise OSError(errno.EIO, 'zero-byte terminal write')
                # Any VEOF taken ended a partial line, whatever VEOF the reader has next.
                last = None if eof and count > len(pending) else data[count - 1]
                del pending[:count]
                if eof and count == len(data):
                    self._eof_due = False    # after part of it, the rest is encoded anew
                if fd == self.master:
                    self._last_child_byte = last
                    self._flush_eof()
                moved = True
        return moved

    def finish(self):
        """Drain the exited child's available output, including queued bytes.

        A descendant may still hold the slave, so its EOF is not required after
        our own child exits. Only data already available belongs to this drain.
        """
        self._cancel()
        while self.to_owner or self.poll(0, input=False):
            if self.to_owner:
                if self.cancelled:
                    reads = [self.master] if self.master_open and len(self.to_owner) < BUFFER_LIMIT else []
                    try:
                        select.select(reads, [self.stdout], [], 0.1)
                    except InterruptedError:
                        pass
                self.poll(0.1, input=False)
