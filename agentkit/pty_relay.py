"""Bounded, nonblocking terminal transport, independent of the program in the PTY."""
import errno
import os
import re
import select
import signal
import subprocess
import sys
import termios
import time
import tty
from collections import deque
from pathlib import Path

# A ceiling on queued bytes per direction, not a throughput limit. A slow reader
# backs up its writer; readiness lets a faster one use the next chunk immediately.
BUFFER_LIMIT = 64 * 1024
ESC_WAIT = 0.05
_LEAD = Path(__file__).resolve().parents[1] / 'tools/pty_lead.py'

_CANCEL_SEQS = (b'\x1b\x1b', b'\x1b[27u', b'\x1b[27;1u', b'\x1b[27;1;27~')
_PASTE_START, _PASTE_END = b'\x1b[200~', b'\x1b[201~'
_WATCHED = _CANCEL_SEQS + (_PASTE_START,)
# What may follow an Esc as one key's sequence: CSI, SS3 (strict, as terminals send it) or OSC.
_ESC_TAIL = re.compile(rb'\[[0-?]*[ -/]*[@-~]|O[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)')


class EscDetector:
    """Byte-stream Esc detector that tolerates split reads and bracketed paste."""

    def __init__(self, esc_wait=ESC_WAIT):
        self.esc_wait = esc_wait
        self.interrupt = None
        self.cancelled = self._paste = False
        self.deadline = None
        self._buf = self._tail = self.after = b''    # `after`: input that followed the cancel
        self._double = False    # a double Esc's second Esc may yet begin a sequence in `after`

    def tick(self, now):
        if self.deadline is None or now < self.deadline:
            return b''
        # After a cancel, the deadline is the one a double Esc's second Esc gave its sequence.
        buf, self._buf, self.deadline, self._double = self._buf, b'', None, False
        if buf == b'\x1b':
            self.cancelled = True
            return b''
        return buf

    def feed(self, data, now):
        out = bytearray(self.tick(now))
        if self.cancelled:
            self.reconstruct_tail(data)
            return b''
        if (not self._paste and not self._buf and 0x1b not in data
                and (self.interrupt is None or self.interrupt not in data)):
            return bytes(out) + data
        for idx, byte in enumerate(data):
            ch = bytes((byte,))
            if self._paste:
                out.append(byte)
                self._tail = (self._tail + ch)[-len(_PASTE_END):]
                if self._tail == _PASTE_END:
                    self._paste, self._tail = False, b''
                continue
            seq = self._buf + ch
            cancel = seq in _CANCEL_SEQS or ch == self.interrupt
            if cancel or self._buf == b'\x1b' and byte in b'\r\n':
                # Esc then Enter cancels too, and the Enter stays the user's.
                self._buf, self.cancelled, self._double = b'', True, seq == b'\x1b\x1b'
                self.deadline = now + self.esc_wait if self._double else None
                self.reconstruct_tail(data[idx + 1:] if cancel else data[idx:])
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

    def reconstruct_tail(self, extra=b'', finalize=False):
        """Add `extra` to `after` and return it. A double Esc's second Esc goes back in front
        once `after` starts with a whole sequence, and is dropped once no more bytes could make
        one, at the deadline or at `finalize`: a lone `[` or `O` stays literal."""
        self.after += extra
        if self._double and _ESC_TAIL.match(self.after):
            self.after, self._double, self.deadline = b'\x1b' + self.after, False, None
        # Every unfinished sequence can end with one of these: a final byte, BEL or ST's `\`.
        elif self._double and (finalize or self.after and not any(
                _ESC_TAIL.match(self.after + end) for end in (b'~', b'\x07', b'\\'))):
            self._double, self.deadline = False, None
        return self.after


class _SkipKeys:
    """Keep only stream positions and the length of a possible paste marker."""

    def __init__(self):
        self.positions = deque()
        self.written = self.matched = 0
        self.paste = False

    def read(self, data, queued):
        if data == b'\x1d' and not self.paste:
            self.positions.append(self.written + queued)
        if not self.matched and 0x1b not in data:
            return
        for byte in data:
            marker = _PASTE_END if self.paste else _PASTE_START
            self.matched = self.matched + 1 if byte == marker[self.matched] else int(byte == 0x1b)
            if self.matched == len(marker):
                self.paste = not self.paste
                self.matched = 0

    @property
    def marked(self):
        return bool(self.positions) and self.positions[0] == self.written

    def write(self, fd, data, skip):
        # Start a new write at each skip so any positive count accepts that key.
        action = None
        if skip is not None:
            following = 1 if self.marked else 0
            if len(self.positions) > following:
                data = data[:self.positions[following] - self.written]
            if self.marked:
                action = skip()
        count = os.write(fd, data)
        self.written += count
        while self.positions and self.positions[0] < self.written:
            self.positions.popleft()
        if count and action is not None:
            action()
        return count


class Relay:
    """`drop_overflow=False` stops reading stdin at a full queue rather than drop what Esc
    detection reads past it. `keep_input=True` keeps queued input and its EOF while the slave
    is closed, until the caller reopens it and sets `master_open`. `wake_fd` ends a wait."""

    def __init__(self, master, stdin, stdout, output, *, esc_wait=None, drop_overflow=True,
                 keep_input=False, wake_fd=None):
        self.master, self.stdin, self.stdout = master, stdin, stdout
        self.output = output
        self.skip = None
        self._skips = _SkipKeys() if esc_wait is None and not keep_input else None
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

    @staticmethod
    def reads(fd, wait=0):
        """Each read of what `fd` has ready, after up to `wait` seconds for the first; an empty
        one ends them when `fd` ended (EOF or EIO)."""
        while _select_rw([fd], [], wait)[0]:
            wait = 0
            try:
                data = os.read(fd, BUFFER_LIMIT)
            except BlockingIOError:
                return
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b''
            yield data
            if not data:
                return

    @classmethod
    def read_ready(cls, fd):
        """Every byte `fd` has ready now, and whether it ended (EOF or EIO)."""
        reads = list(cls.reads(fd))
        return b''.join(reads), b'' in reads

    def cancel_tail(self):
        """After an Esc cancel, the input that followed it. Each read is fed when it was made, so
        only bytes read by the deadline complete a sequence a double Esc's second Esc began.
        Only such a begun sequence waits, and a wait that brings nothing ends it."""
        if not self.cancelled:
            return b''
        wait = 0
        while self.input_open:
            data = b''
            for data in self.reads(self.stdin, wait):
                self.input_open = bool(data)
                self.esc.feed(data, time.monotonic())
            if wait and not data or not (self.esc._double and self.esc.after):
                break
            wait = self.esc.deadline - time.monotonic()
            if wait <= 0:
                break
        return self.esc.reconstruct_tail(finalize=True)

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

    def _eof_bytes(self, before):
        """What ends input after `before`: canonical VEOF is EOF only at a line start, and
        after a partial line only hands that line over, so a second follows."""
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
            ready, _ = _select_rw(reads, writes, wait)
        except InterruptedError:
            return self._tick() or moved
        if self.wake_fd in ready:
            try:
                if not os.read(self.wake_fd, 64):
                    self.wake_fd = None    # its writer closed: waiting on it would spin
            except OSError:
                pass
        if self.master in ready:
            moved |= self._read(self.master, self.to_owner)
        moved |= self._tick()
        if self.stdin in ready and not (self.esc and not self.writable):
            moved |= self._read(self.stdin, self.to_child)
        return self._flush(master) or moved

    def _read(self, fd, pending):
        size = BUFFER_LIMIT if fd == self.stdin and self.esc and self.drop_overflow else BUFFER_LIMIT - len(pending)
        if size > 0:
            try:
                data = os.read(fd, size)
            except (BlockingIOError, InterruptedError):
                return False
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
                elif self._skips:
                    self._skips.read(data, len(pending))
                self._cancel() if self.cancelled else self._queue_child(data)
            else:
                self.input_open = False
                flushed = self.esc.tick(self.esc.deadline) if self.esc and self.esc.deadline is not None else b''
                if self.cancelled:
                    self._cancel()
                else:
                    self._eof_tail.extend(flushed)
                    self._eof_due = True
            return True
        return False

    def _flush_redraw(self):
        # A flush can free room for the rest of a redraw. Count only new output
        # against the limit so a continuously drawing child can't starve input.
        moved, remaining = False, BUFFER_LIMIT
        while self.master_open and remaining > 0:
            queued = len(self.to_owner)
            moved |= self._read(self.master, self.to_owner)
            remaining -= len(self.to_owner) - queued
            if not self.to_owner or not self._flush(master=False):
                break
            moved = True
        return moved

    def _flush(self, master):
        moved = False
        # Write new reads in this poll too: leaving a draft only in our queue
        # hides it from terminal unread-input checks until the next poll.
        for fd, pending in ((self.stdout, self.to_owner), (self.master, self.to_child)):
            if fd == self.master and not (self.writable and master and self.master_open):
                continue
            skips = self._skips if fd == self.master else None
            while True:
                # EOF is encoded at each try, in its reader's mode then: a slave reopened
                # since stdin ended, or since the PTY refused it, may read in another. It
                # goes in one write with the input and Esc prefix before it, so a reader sees
                # all at once, and the prefix stays ours until the PTY takes it.
                eof = fd == self.master and self._eof_due
                before = pending + self._eof_tail if eof else pending
                data = before + self._eof_bytes(before) if eof else before
                if not data:
                    break
                if skips and skips.marked and self.skip is not None:
                    # An earlier key or interrupted write may have triggered a redraw.
                    moved |= self._flush_redraw()
                    if not self.master_open:
                        break
                try:
                    count = skips.write(fd, data, self.skip) if skips else os.write(fd, data)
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
                last = None if eof and count > len(before) else data[count - 1]
                if eof:
                    del self._eof_tail[:max(0, count - len(pending))]
                del pending[:count]
                if eof and count == len(data):
                    self._eof_due = False    # after part of it, the rest is encoded anew
                if fd == self.master:
                    self._last_child_byte = last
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
                        _select_rw(reads, [self.stdout], 0.1)
                    except InterruptedError:
                        pass
                self.poll(0.1, input=False)


def _select_rw(reads, writes, wait):    # select's readable `reads` and writable `writes`, by poll past its 1024-fd ceiling
    if all(fd < 1024 for fd in (*reads, *writes)): return select.select(reads, writes, [], wait)[:2]
    ms = None if wait is None else (0 if wait <= 0 else max(1, int(wait * 1000)))
    ready = _poll({fd: select.POLLIN * (fd in reads) | select.POLLOUT * (fd in writes) for fd in (*reads, *writes)}.items(), ms)
    return [fd for fd in reads if ready.get(fd, 0) & ~select.POLLOUT], [fd for fd in writes if ready.get(fd, 0) & ~select.POLLIN]

def _poll(pairs, ms=None):
    poller = select.poll(); [poller.register(fd, events) for fd, events in pairs]; return dict(poller.poll(ms))
def _safe(call, *args):
    try: return call(*args)
    except (OSError, termios.error): return None

def _encode_env(env):    # tools/pty_lead.py's encode_env, refusing a bad entry before any pipe or terminal is taken
    pairs = [(os.fsencode(key), os.fsencode(value)) for key, value in env.items()]
    if any(b'\0' in key + value or not key or b'=' in key for key, value in pairs): raise ValueError('invalid environment entry')
    return b''.join(key + b'=' + value + b'\0' for key, value in pairs)
def _group_gone(child, pgid, probe=0):    # asked by sending `probe`
    child.poll()    # a zombie answers for its group
    try: os.killpg(pgid, probe)
    except OSError as exc: return isinstance(exc, ProcessLookupError)
    return False

def _stop_pgrp(child, pgid, first, pump=None, interrupt=lambda: 0, extra_pgrps=lambda: (), known=None):
    """Stop group `pgid` and each group `extra_pgrps` names that `known` (the caller's, if given) has not: `first`, SIGTERM,
    SIGKILL, each once to each group with a grace to go, or at once a signal `interrupt` brings; `pump` runs as it waits."""
    known, alive, kill, sent = set() if known is None else known, {pgid}, signal.SIGKILL, set()
    queue = [first] + [sig for sig in (signal.SIGTERM, kill) if first not in (sig, kill)]; known |= alive
    while queue:
        if (sig := queue.pop(0)) in sent: continue
        sent.add(sig); alive |= set(extra_pgrps()) - known; known |= alive; [_safe(os.killpg, group, sig) for group in alive]
        grace = 0.5 if sig == kill else 1.0; deadline, refreshed = time.monotonic() + grace, 0
        while True:    # asked with SIGKILL at SIGKILL, so what joins a group as it dies goes too
            alive = {group for group in alive if not _group_gone(child, group, kill if sig == kill else 0)}
            if extra := set(extra_pgrps()) - known:
                known |= extra; alive |= extra; [_safe(os.killpg, group, sig) for group in extra]
                if refreshed < 3: deadline, refreshed = time.monotonic() + grace, refreshed + 1
            if not alive: return True
            if sig != kill and (incoming := interrupt()) and incoming not in sent: queue.insert(0, incoming); break
            if time.monotonic() >= deadline: break
            pump() if pump is not None else time.sleep(0.01)
    return False

def run_cancellable(argv, env=None, *, esc_wait=ESC_WAIT, cancel_on_interrupt=False):
    """(exit code, cancelled) of `argv` on a terminal led by tools/pty_lead.py. A bare Esc cancels,
    as does the terminal's interrupt key with `cancel_on_interrupt`.
    Normal exit leaves spawned browsers alive; Esc, hangup or a signal stops its foreground groups, the signal re-raised."""
    env_buf = memoryview(_encode_env(os.environb if env is None else env))
    wake_r = wake_w = info_r = info_w = env_r = env_w = master = slave = child = relay = saved_tty = out_blocking = pgid = None
    info_err = relay_err = None; terminated = resized = hung_up = info_eof = False
    old_sigs, seen_fgs, info, stdin_is_tty, IN, OUT = {}, set(), bytearray(), os.isatty(0), select.POLLIN, select.POLLOUT
    hup_mask, tty_in = select.POLLHUP | select.POLLERR | select.POLLNVAL, [(0, 0)] * stdin_is_tty
    def on_sig(signum, _frame):    # SIGINT's does nothing: ^C is the program's, and a handler, unlike SIG_IGN, is not inherited
        nonlocal terminated, resized
        resized, terminated = resized or signum == signal.SIGWINCH, signum if signum in (signal.SIGTERM, signal.SIGHUP) else terminated
        _safe(os.write, wake_w, b'!')
    def read_info():    # (the program's pid, its exit code, the group it left in the foreground) as read so far
        nonlocal info_eof, info_err
        while not info_eof:
            try: chunk = os.read(info_r, 4096)
            except BlockingIOError: break
            except InterruptedError: continue
            except OSError as exc: info_err, chunk = exc, b''
            info_eof = not chunk; info.extend(chunk)
        lines = info.split(b'\n')[:-1]; code, fg = map(int, lines[1].split()) if len(lines) > 1 else (None, 0)
        return int(lines[0]) if lines else None, code, fg
    def extra_pgrps(): return {group for group in (read_info()[0], _safe(os.tcgetpgrp, master), *seen_fgs) if group}
    def stop(first, pump=None):
        nonlocal pgid; target, pgid, seen = pgid, None, set()
        _stop_pgrp(child, target, first, pump, lambda: terminated, extra_pgrps, known=seen)
        if not info_eof: _poll([(info_r, IN)], 200)
        adapter, _, fg = read_info()    # what the helper saw in the foreground as the program ended
        if fg not in (0, child.pid, adapter) and fg not in seen and not _group_gone(child, fg):
            _stop_pgrp(child, fg, terminated or first, None, lambda: terminated, extra_pgrps, known=seen)
    def resize(): next((_safe(termios.tcsetwinsize, master, s) for fd in (0, 1, 2) if os.isatty(fd) and (s := _safe(termios.tcgetwinsize, fd))), None)
    def step(wait, input=True):    # a cancelled or draining relay reads no input: it waits here on all that could end it
        nonlocal hung_up, relay_err
        if relay_err: return time.sleep(wait)
        seen_fgs.add(_safe(os.tcgetpgrp, master))
        if (relay.cancelled or not input) and wait > 0:
            ready = _poll([(wake_r, IN), *[(master, IN)] * (relay.master_open and len(relay.to_owner) < BUFFER_LIMIT),
                           *[(1, OUT)] * bool(relay.to_owner), *tty_in, *[(info_r, IN)] * (not info_eof)], wait * 1000)
            hung_up, wait = hung_up or bool(ready.get(0, 0) & hup_mask), 0
            if ready.get(info_r): read_info()
        try: moved = relay.poll(wait, input=input); hung_up |= input and stdin_is_tty and not relay.input_open; return moved
        except OSError as exc: hung_up, relay_err = (True, None) if exc.errno == errno.EIO else (hung_up, exc)
    try:
        wake_r, wake_w = os.pipe(); info_r, info_w = os.pipe(); env_r, env_w = os.pipe()    # each named once it is open
        for fd in (wake_r, wake_w, info_r, env_w): os.set_blocking(fd, False)
        old_sigs = {sig: signal.signal(sig, on_sig) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGWINCH)}
        out_blocking = os.get_blocking(1); os.set_blocking(1, False)    # a signal ends a flush a stopped terminal holds
        try:
            while not (terminated or hung_up):
                try: sys.stdout.flush(); break
                except BlockingIOError: hung_up = bool(_poll([(wake_r, IN), (1, OUT), *tty_in]).get(0, 0) & hup_mask); _safe(os.read, wake_r, 64)
            if stdin_is_tty and _poll([(0, 0)], 0).get(0, 0) & hup_mask or terminated or hung_up: return 1, False
            master, slave = os.openpty()
            if stdin_is_tty:    # TCSAFLUSH would drop what was typed ahead
                saved_tty = termios.tcgetattr(0); termios.tcsetattr(slave, termios.TCSANOW, saved_tty); tty.setraw(0, termios.TCSANOW)
        except (OSError, termios.error) as exc:
            if getattr(exc, 'errno', exc.args[0] if exc.args else None) == errno.EIO: return 1, False
            raise
        resize()
        if terminated or hung_up: return 1, False
        child = subprocess.Popen([sys.executable, '-I', '-S', str(_LEAD), str(info_w), str(env_r), *argv], stdin=slave,
                                 stdout=slave, stderr=slave, start_new_session=True, pass_fds=(info_w, env_r))
        # each name is cleared before its own close, so an interrupt never leaks a sibling or double-closes a reused fd
        pgid, fd, info_w = child.pid, info_w, None; _safe(os.close, fd)
        fd, env_r = env_r, None; _safe(os.close, fd)
        fd, slave = slave, None; _safe(os.close, fd)
        while env_w is not None:    # the helper starts the program once env_w closes: what stops it comes first
            ready = _poll([(info_r, IN), (wake_r, IN), (env_w, OUT), *tty_in])
            if ready.get(info_r): read_info()
            if info_err or info_eof or terminated or hung_up or ready.get(0, 0) & hup_mask: break
            _safe(os.read, wake_r, 64); env_buf = env_buf[_safe(os.write, env_w, env_buf) or 0:]
            if not env_buf:
                hung_up |= stdin_is_tty and bool(_poll([(0, 0)], 0).get(0, 0) & hup_mask)
                if terminated or hung_up: break
                fd, env_w = env_w, None; _safe(os.close, fd)
        if info_err: raise info_err
        if env_w is not None: return 1, False    # `finally` kills the helper before env_w closes: no program starts
        relay = Relay(master, 0, 1, lambda _data: None, esc_wait=esc_wait, drop_overflow=stdin_is_tty, keep_input=True, wake_fd=wake_r)
        if cancel_on_interrupt and relay.esc and saved_tty and saved_tty[3] & termios.ISIG:
            intr = saved_tty[6][termios.VINTR]
            if intr[0] != os.fpathconf(0, "PC_VDISABLE"):
                relay.esc.interrupt = intr
        while child.poll() is None and not (relay.cancelled or terminated or hung_up or relay_err):
            step(0.1)
            if resized: resized = False; resize()
        if relay.cancelled or terminated or hung_up: stop(terminated or (signal.SIGHUP if hung_up else signal.SIGINT), lambda: step(0.01))
        relay._cancel()    # the program's unread input is not for what outlives it
        while not (info_err or relay_err or terminated or hung_up) and (relay.to_owner or step(0, False)):
            if relay.to_owner: step(0.1, False)
        adapter, code, _ = read_info()    # a helper that told the pid but no status did not see the program end
        if relay_err or info_err: raise relay_err or info_err    # `finally` stops what is left, as after a signal
        if not (terminated or hung_up): pgid = None
        return (code if code is not None else 1 if adapter or child.returncode is None else child.returncode), relay.cancelled
    finally:
        if pgid is not None: stop(signal.SIGKILL if env_w is not None else terminated or (signal.SIGTERM if info_err else signal.SIGHUP))
        if relay is not None: relay.close()
        if out_blocking is not None: _safe(os.set_blocking, 1, out_blocking)
        if saved_tty is not None: _safe(termios.tcsetattr, 0, termios.TCSADRAIN, saved_tty)
        for sig, old in old_sigs.items(): signal.signal(sig, old)
        [_safe(os.close, fd) for fd in (wake_r, wake_w, info_r, info_w, env_r, env_w, master, slave) if fd is not None]
        if terminated: os.kill(os.getpid(), terminated)
