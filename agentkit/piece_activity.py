"""Separate a helper piece's admission notice from its test output over ssh.

Hidden here: the opt-in `run` argv that asks tools/helper/mac.sh to write a one-use notice
token once on stdout right before starting the container and merge all test output onto stderr,
the prefix separating that opt-in from an ordinary `run`'s unused image argument, the wire
format of that notice, the opt-in log reader (`Command.log`) and `launch` helper that strips
the frame, and the argument-length budget covering both forms (`arg_bytes`). Both forms
reuse the single remote script snapshot already built for the piece so a later script
update cannot grow an already budgeted command past MAX_ARG_STRLEN.

Wire contract on the dedicated opt-in stdout channel:
- Reserved NUL introduces the per-command lowercase hex token and trailing newline:
  `b"\\0" + hex_token + b"\\n"`. A bare NUL is not a valid notice; keeping the per-command
  token after NUL prevents a failed wrapper printing one byte from falsely admitting a piece.
- Startup banners on this private opt-in stream are NUL-free text, binary diagnostics belong
  on stderr, and all command bytes already go to stderr. Any prefix that can appear in text
  (even STX in a Readline colour reset) can stall waiting to tell a banner from admission,
  whereas NUL stays distinct even through a split ssh write.
- Argv carries only ASCII `admit=<hex>`, never a NUL byte; tools/helper/mac.sh emits the NUL.
"""

from contextlib import contextmanager
from contextvars import ContextVar
import errno
import io
import os
import secrets
import select
import shlex
import subprocess
import sys
import threading

from . import gitcall, record

_PREFIX = "admit="
_NOTICE_PREFIX = b"\0"
_TOKEN_BYTES = 8    # 16 hex chars: 64-bit one-use token, keeping observed argv <= ordinary argv
_BUDGET_SLOT = f"{_PREFIX}{'0' * (2 * _TOKEN_BYTES)}"
_CHUNK = 64 * 1024
_POLL_RETRIES = 4


@contextmanager
def _optional():
    """Display callback errors leave the log alone; stops must still propagate."""
    try:
        yield
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        pass


def _retry(fn, *args):
    """Retry a transient poller failure; interrupted calls always retry, stops never do."""
    left = _POLL_RETRIES
    while True:
        try:
            return fn(*args)
        except InterruptedError:
            continue
        except (gitcall.Stopped, record.StopRequested):
            raise
        except Exception:
            if not left:
                raise
            left -= 1


def _prefix_start(data, notice):
    """Index of the longest suffix of `data` that is a prefix of `notice`, or `len(data)`."""
    for pos in range(max(0, len(data) - len(notice) + 1), len(data)):
        if data[pos] == notice[0] and notice.startswith(data[pos:]):
            return pos
    return len(data)


def _ordinary_slot(image):
    """Ensure an ordinary `run`'s unused image slot can never trigger the opt-in protocol."""
    text = str(image)
    return "_" + text[1:] if text.startswith(_PREFIX) else image


def _split_slot(line, slot, tail):
    """Split a `_line` command around its `$3` slot without rereading helper scripts from disk."""
    suffix = f" {shlex.join(map(str, tail))}" if tail else ""
    needle = f" {shlex.quote(str(slot))}{suffix}"
    if line.endswith(needle):
        return f"{line[:-len(needle)]} ", suffix
    try:
        words = shlex.split(line)
    except ValueError:
        return None, None
    if len(words) < 7 or words[4] != "run":
        return None, None
    return f"{shlex.join(words[:6])} ", (f" {shlex.join(words[7:])}" if words[7:] else "")


class Command(list):
    """A helper piece argv that works as a plain list and offers an opt-in `observed()` form."""

    def __init__(self, argv, head, suffix):
        super().__init__(argv)
        self._prefix = tuple(argv[:-1])
        self._head = head
        self._suffix = suffix

    def _with_slot(self, slot):
        if self._head is None:
            return list(self)
        return [*self._prefix, f"{self._head}{shlex.quote(slot)}{self._suffix}"]

    def observed(self):
        """Return `(argv, signal)` for merged-log callers that watch stdout for admission."""
        if self._head is None:
            return list(self), None
        token = secrets.token_hex(_TOKEN_BYTES)
        return self._with_slot(f"{_PREFIX}{token}"), _NOTICE_PREFIX + f"{token}\n".encode("ascii")

    def log(self, proc, notice, on_child):
        """Yield logged bytes from an observed process's pipes and announce admission once."""
        # Only stdout carries the notice; stderr carries wrapper diagnostics and merged test output.
        notice = notice if isinstance(notice, bytes) and notice else None
        stdout_fd = proc.stdout.fileno()
        live = [stdout_fd]
        if proc.stderr is not None and (fd := proc.stderr.fileno()) != stdout_fd:
            live.append(fd)
        poller = None
        if len(live) > 1:
            poller = _retry(select.poll)
            for fd in live:
                _retry(poller.register, fd, select.POLLIN)
        pending = b""
        while live:
            if len(live) > 1:
                ready = [fd for fd, _ in _retry(poller.poll) if fd in live]
                if not ready:
                    continue
                # Drain queued stdout before stderr so a banner never interleaves with diagnostics.
                fd = stdout_fd if stdout_fd in ready else ready[0]
            else:
                fd = live[0]
            try:
                chunk = os.read(fd, _CHUNK)
            except InterruptedError:
                continue
            if not chunk:
                live.remove(fd)
            if fd == stdout_fd and notice:
                data = pending + chunk
                if notice in data:
                    before, _, after = data.partition(notice)
                    notice, pending = None, b""
                    if before:
                        yield before
                    if on_child is not None:
                        with _optional():
                            token = _admitting.set(proc)
                            try:
                                on_child(proc.pid)
                            finally:
                                _admitting.reset(token)
                    chunk = after
                elif chunk:
                    # Forward banner text immediately; only withhold an outstanding frame.
                    start = _prefix_start(data, notice)
                    chunk, pending = data[:start], data[start:]
                else:
                    chunk, pending = data, b""
            if chunk:
                yield chunk


def piece(remote, image, tail):
    """Wrap `remote(slot)` so the ordinary argv works as before and `.observed()` opts in."""
    slot = _ordinary_slot(image)
    argv = remote(slot)
    head, suffix = (_split_slot(argv[-1], slot, tail)
                    if argv and isinstance(argv[-1], str) else (None, None))
    return Command(argv, head, suffix)


_POPEN = subprocess.Popen
_FORKED = threading.local()
_admitting = ContextVar("piece_activity_admitting", default=None)
_WAIT_CODE = _POPEN._wait.__code__
_WAITPID_CODES = (_POPEN._try_wait.__code__, _POPEN._internal_poll.__code__)
_HANDLE_CODE = _POPEN._handle_exitstatus.__code__


def _pipes_closed(proc):
    """Whether every pipe captured from `proc` already reports hangup."""
    pipes = []
    for stream in (getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
        if stream is not None and not getattr(stream, "closed", False):
            fd = stream.fileno()
            if fd not in pipes:
                pipes.append(fd)
    if not pipes:
        return False
    poller = _retry(select.poll)
    for fd in pipes:
        _retry(poller.register, fd, select.POLLHUP)
    events = dict(_retry(poller.poll, 0))
    return all(events.get(fd, 0) & select.POLLHUP for fd in pipes)


def _finishing(proc):
    """True when another thread already reaped `proc` and has not yet set `returncode`."""
    lock = getattr(proc, "_waitpid_lock", None)
    if lock is None or not lock.locked():
        return False
    try:
        frames = sys._current_frames().values()
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        # Cross-thread frame inspection can be denied by an audit hook; fall back
        # to pipe hangup only when frames are unavailable.
        with _optional():
            return _pipes_closed(proc)
        return False
    for top in frames:
        frame = top
        while frame is not None:
            code = frame.f_code
            if code is _HANDLE_CODE or code is _WAIT_CODE or code in _WAITPID_CODES:
                loc = frame.f_locals
                if loc.get("self") is proc and (
                        code is _HANDLE_CODE or loc.get("pid") == proc.pid
                        or getattr(loc.get("e"), "errno", None) == errno.ECHILD
                        or (code in _WAITPID_CODES and frame is not top)):
                    return True
            frame = frame.f_back
    return False


def client_exited(pid):
    """Whether the client announcing admission for `pid` has already been reaped.

    Returns None outside an admission callback for `pid`, True once `Popen` has reaped
    (or is finishing reaping) that exact client, and False while it still owns `pid`.
    """
    proc = _admitting.get()
    if proc is None or getattr(proc, "pid", None) != pid:
        return None
    # Re-check returncode after inspecting frames so a reap finishing concurrently
    # cannot release _waitpid_lock between the two checks.
    return (getattr(proc, "returncode", None) is not None
            or _finishing(proc)
            or getattr(proc, "returncode", None) is not None)


class _TrackFork:
    def __init__(self, *args, **kwargs):
        try:
            super().__init__(*args, **kwargs)
        except BaseException:
            _FORKED.value = getattr(self, "_child_created", True)
            raise


class _ObservedPopen(_TrackFork, _POPEN):
    pass


def _attempt_class(popen):
    if popen is _POPEN:
        return _ObservedPopen
    if isinstance(popen, type) and issubclass(popen, _POPEN):
        return type("_ObservedPopen", (_TrackFork, popen), {})
    return popen


def _two_pipes(spawn, argv, kwargs):
    attempt = None
    with _optional():
        select.poll()
        attempt = _attempt_class(subprocess.Popen)
    if attempt is None:
        return None
    _FORKED.value = True
    try:
        return spawn(argv, popen=attempt, **{**kwargs, "stderr": subprocess.PIPE})
    except (MemoryError, OSError) as exc:
        # Only fall back when Popen proved no child was forked before failing on the extra pipe.
        if _FORKED.value or (isinstance(exc, OSError)
                             and exc.errno not in (errno.EMFILE, errno.ENFILE, errno.ENOMEM)):
            raise


def _consume(cmd, proc, notice, on_child):
    with proc.stderr:
        yield from cmd.log(proc, notice, on_child)


class chosen_output:
    """Opt in a fresh, dedicated append log kept open by the caller for one chosen ssh."""

    def __new__(cls, out):
        # Bypassing write() would lose the second copy of a tee, even one exposing fileno().
        if type(out) is not io.FileIO or out.mode != "ab":
            return out
        self = super().__new__(cls)
        self.stderr = out
        self.write, self.flush = out.write, out.flush
        return self


def launch(spawn, cmd, on_child, output, *, on_wait=None, **kwargs):
    """Return the launch callbacks and log stream. Only a framed launch waits for admission."""
    if output is not None:
        kwargs["stdout"] = subprocess.PIPE
    if (isinstance(cmd, Command) and on_child is not None and output is not None
            and kwargs.get("stderr") == subprocess.STDOUT):
        framed = False
        with _optional():
            argv, notice = cmd.observed()
            framed = bool(argv and isinstance(notice, bytes) and notice)
        if framed:
            if isinstance(output, chosen_output):
                # ssh holds stdout until the remote command returns. Only that pipe
                # needs draining here; diagnostics and test bytes append directly.
                if on_wait is not None:
                    on_wait = _optional()(on_wait)
                kwargs["stderr"] = output.stderr
                proc = spawn(argv, **kwargs)
                return None, on_wait, cmd.log(proc, notice, on_child)
            proc = _two_pipes(spawn, argv, kwargs)
            if proc is not None:
                return None, on_wait, _consume(cmd, proc, notice, on_child)
        on_child = None    # Without a notice we cannot claim the piece started.
    proc = spawn(cmd, **kwargs)
    return on_child, None, None if output is None else iter(lambda: proc.stdout.read1(_CHUNK), b"")


def arg_bytes(argv):
    """Longest ssh argument byte length for `argv`, including `.observed()` when supported."""
    size = len(os.fsencode(argv[-1]))
    if isinstance(argv, Command):
        size = max(size, len(os.fsencode(argv._with_slot(_BUDGET_SLOT)[-1])))
    return size
