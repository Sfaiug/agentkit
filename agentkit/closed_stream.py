"""Streaming text reader for a logical log path or its archived `.gz` sibling."""

from contextlib import ExitStack, contextmanager
import errno
import gzip
import io
import os
import stat
import zlib

STREAM_ERRORS = (OSError, EOFError, zlib.error)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NOCTTY = getattr(os, "O_NOCTTY", 0)
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NONBLOCK | _NOCTTY | _CLOEXEC
_PLAIN_FLAGS = os.O_RDONLY | os.O_NONBLOCK | _NOCTTY | _CLOEXEC
_ARCHIVE_FLAGS = _PLAIN_FLAGS | os.O_NOFOLLOW


def _open_fd(path, archived):
    raw = os.fspath(path)
    if not isinstance(raw, str):
        raise TypeError("stream path must be str or str PathLike")
    parent, name = os.path.split(raw)
    if not name or name in (".", ".."):
        raise OSError(errno.EINVAL, "not a stream file", raw)
    dir_fd = os.open(parent or ".", _DIR_FLAGS)
    try:
        try:
            fd = os.open(name, _PLAIN_FLAGS, dir_fd=dir_fd)
        except FileNotFoundError as exc:
            if not archived or name.endswith((".gz", ".part")):
                raise
            try:
                os.lstat(name, dir_fd=dir_fd)
            except FileNotFoundError:
                pass
            else:
                # A broken symlink or other entry at the logical name is not a missing file.
                raise exc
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
            return fd, True
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError(errno.EINVAL, "not a regular file", raw)
        except BaseException:
            os.close(fd)
            raise
        return fd, False
    finally:
        os.close(dir_fd)


@contextmanager
def open_text(path, *, archived=True, encoding="utf-8", errors="replace"):
    """Open `path` as a streaming text handle, reading `<path>.gz` in place when absent."""
    fd, compressed = _open_fd(path, archived)
    with ExitStack() as stack:
        try:
            if compressed:
                raw = stack.enter_context(os.fdopen(fd, "rb"))
                fd = -1
                gz = stack.enter_context(gzip.GzipFile(fileobj=raw, mode="rb"))
                text = stack.enter_context(io.TextIOWrapper(gz, encoding=encoding, errors=errors))
            else:
                text = stack.enter_context(os.fdopen(fd, "r", encoding=encoding, errors=errors))
                fd = -1
        except BaseException:
            if fd >= 0:
                os.close(fd)
            raise
        yield text
