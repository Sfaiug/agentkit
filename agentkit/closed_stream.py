"""Streaming text reader for a logical log path or its archived `.gz` sibling."""

from contextlib import ExitStack, contextmanager
import errno
import io
import os
from pathlib import Path
import stat
import zlib

STREAM_ERRORS = (OSError, EOFError, zlib.error)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NOCTTY = getattr(os, "O_NOCTTY", 0)
_PLAIN_FLAGS = os.O_RDONLY | os.O_NONBLOCK | _NOCTTY | _CLOEXEC
_ARCHIVE_FLAGS = _PLAIN_FLAGS | os.O_NOFOLLOW
# O_PATH traverses searchable-only directories without listing permission while O_NOFOLLOW
# rejects symlinked ancestors at every step.
_DIR_NOFOLLOW = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | _CLOEXEC


class _GzipStream(io.RawIOBase):
    """Streaming RFC 1952 gzip reader using zlib so every member header and footer is validated."""

    def __init__(self, raw, chunk_size=8192):
        self._raw = raw
        self._chunk = chunk_size
        self._decomp = None
        self._pending = b""

    def readable(self):
        return True

    def readinto(self, buf):
        limit = len(buf)
        if not limit:
            return 0
        while True:
            if self._decomp is None or self._decomp.eof:
                if not self._pending:
                    self._pending = self._raw.read(self._chunk)
                if not self._pending:
                    if self._decomp is None:
                        raise EOFError("empty gzip stream")
                    return 0
                self._decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
            data = self._decomp.unconsumed_tail
            if not data:
                if self._pending:
                    data, self._pending = self._pending, b""
                else:
                    data = self._raw.read(self._chunk)
                    if not data:
                        raise EOFError("truncated gzip stream")
            out = self._decomp.decompress(data, limit)
            if self._decomp.eof:
                self._pending = self._decomp.unused_data + self._pending
            if out:
                n = len(out)
                buf[:n] = out
                return n


def _open_dir_nofollow(directory):
    dir_fd = os.open("/", _DIR_NOFOLLOW)
    try:
        for part in directory.parts[1:]:
            next_fd = os.open(part, _DIR_NOFOLLOW, dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = next_fd
        return dir_fd
    except BaseException:
        os.close(dir_fd)
        raise


def _open_archive_fd(raw, name):
    target = Path(raw)
    if ".." in target.parts:
        raise OSError(errno.EINVAL, "unsafe archive path", raw)
    full = target if target.is_absolute() else Path(os.getcwd()) / target
    dir_fd = _open_dir_nofollow(full.parent)
    try:
        try:
            os.lstat(name, dir_fd=dir_fd)
        except FileNotFoundError:
            pass
        else:
            raise FileNotFoundError(errno.ENOENT, "original entry exists", raw)
        fd = os.open(f"{name}.gz", _ARCHIVE_FLAGS, dir_fd=dir_fd)
        try:
            info = os.fstat(fd)
            if not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                    and info.st_uid == os.geteuid()):
                raise OSError(errno.EINVAL, "unsafe archive file", f"{raw}.gz")
            if info.st_size == 0:
                raise EOFError("empty gzip archive")
        except BaseException:
            os.close(fd)
            raise
        return fd
    finally:
        os.close(dir_fd)


def _open_fd(path, archived):
    raw = os.fspath(path)
    if not isinstance(raw, str):
        raise TypeError("stream path must be str or str PathLike")
    _, name = os.path.split(raw)
    if not name or name in (".", ".."):
        raise OSError(errno.EINVAL, "not a stream file", raw)
    try:
        fd = os.open(raw, _PLAIN_FLAGS)
    except FileNotFoundError:
        if not archived or name.endswith((".gz", ".part")):
            raise
        return _open_archive_fd(raw, name), True
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", raw)
    except BaseException:
        os.close(fd)
        raise
    return fd, False


@contextmanager
def open_text(path, *, archived=True, encoding="utf-8", errors="replace"):
    """Open `path` as a streaming text handle, reading `<path>.gz` in place when absent."""
    fd, compressed = _open_fd(path, archived)
    with ExitStack() as stack:
        try:
            if compressed:
                raw = stack.enter_context(os.fdopen(fd, "rb"))
                fd = -1
                stream = stack.enter_context(_GzipStream(raw))
                buffered = stack.enter_context(io.BufferedReader(stream))
                text = stack.enter_context(
                    io.TextIOWrapper(buffered, encoding=encoding, errors=errors))
            else:
                text = stack.enter_context(os.fdopen(fd, "r", encoding=encoding, errors=errors))
                fd = -1
        except BaseException:
            if fd >= 0:
                os.close(fd)
            raise
        yield text
