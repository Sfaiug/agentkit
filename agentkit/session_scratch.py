"""Retry a denied child removal once with owner write on its verified parent.

Feed observe the session's entries during revalidation. Only remove after it passes.
"""

from contextlib import ExitStack
import errno
import os
import stat

from . import gc, retention


class Removal:
    def __init__(self, base, session):
        self.base = base
        self.session = session
        self.observed = {}

    def observe(self, path, info):
        if path == self.session and not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(path)
        self.observed[path] = info

    def remove(self):
        return gc._remove_observed(self.session, self.observed, retry=self._retry)

    def _retry(self, operation, child, error):
        original = self.observed.get(child.parent)
        if (error.errno != errno.EACCES or not hasattr(os, "O_PATH")
                or original is None or original.st_mode & stat.S_IWUSR):
            raise error
        expected = self.observed[child]
        with ExitStack() as stack:
            chain = []

            def opened(parent, part, flags):
                fd = os.open(part, flags | os.O_NOFOLLOW, dir_fd=parent)
                stack.callback(os.close, fd)
                if flags & os.O_DIRECTORY:
                    chain.append((parent, part, fd))
                return fd

            # /tmp may itself be a mount. From the trusted base down, even a bind
            # mount of the same inode is a different tree.
            directory = os.O_PATH | os.O_DIRECTORY
            fd = None
            for part in self.base.parts:
                fd = opened(fd, part, directory)
            mount = retention.mount_id(fd)
            if not mount:
                raise error
            for part in child.parent.relative_to(self.base).parts:
                fd = opened(fd, part, directory)
                if retention.mount_id(fd) != mount:
                    raise error
            parent = opened(fd, ".", os.O_RDONLY | os.O_DIRECTORY)
            entry = opened(parent, child.name, os.O_PATH)
            if retention.mount_id(parent) != mount or retention.mount_id(entry) != mount:
                raise error

            def verify(write):
                # An open folder can move into another session while we descend.
                for above, part, held in reversed(chain):
                    if not os.path.samestat(os.lstat(part, dir_fd=above), os.fstat(held)):
                        raise error
                folder = os.fstat(parent)
                if (not os.path.samestat(folder, original) or folder.st_uid != os.getuid()
                        or folder.st_gid != original.st_gid or folder.st_mode != (original.st_mode | write)):
                    raise error
                current = os.lstat(child.name, dir_fd=parent)
                if (not os.path.samestat(current, expected) or not os.path.samestat(current, os.fstat(entry))
                        or current.st_uid != os.getuid() or current.st_mode != expected.st_mode):
                    raise error
                # Emptying directories changes their times. Files may have new work
                # even when the directory containing them is read-only.
                if (not stat.S_ISDIR(expected.st_mode)
                        and retention._stat_fingerprint(current) != retention._stat_fingerprint(expected)):
                    raise error

            mode = stat.S_IMODE(original.st_mode)
            # chmod silently drops setgid outside our groups, even on restore.
            if mode & stat.S_ISGID and original.st_gid not in (os.getegid(), *os.getgroups()):
                raise error
            verify(0)
            try:
                os.fchmod(parent, mode | stat.S_IWUSR)
                verify(stat.S_IWUSR)
                operation(child.name, dir_fd=parent)
            finally:
                os.fchmod(parent, mode)
