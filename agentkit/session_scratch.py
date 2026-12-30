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

    def _retry(self, operation, child, code):
        original = self.observed.get(child.parent)
        if (code != errno.EACCES or not hasattr(os, "O_PATH")
                or original is None or original.st_mode & stat.S_IWUSR):
            return False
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
                return False
            for part in child.parent.relative_to(self.base).parts:
                fd = opened(fd, part, directory)
                if retention.mount_id(fd) != mount:
                    return False
            parent = opened(fd, ".", os.O_RDONLY | os.O_DIRECTORY)
            entry = opened(parent, child.name, os.O_PATH)
            if retention.mount_id(parent) != mount or retention.mount_id(entry) != mount:
                return False

            def verified(write):
                # An open folder can move into another session while we descend.
                for above, part, held in reversed(chain):
                    if not os.path.samestat(os.lstat(part, dir_fd=above), os.fstat(held)):
                        return False
                folder = os.fstat(parent)
                if (not os.path.samestat(folder, original) or folder.st_uid != os.getuid()
                        or folder.st_gid != original.st_gid or folder.st_mode != (original.st_mode | write)):
                    return False
                current = os.lstat(child.name, dir_fd=parent)
                if (not os.path.samestat(current, expected) or not os.path.samestat(current, os.fstat(entry))
                        or current.st_uid != os.getuid() or current.st_mode != expected.st_mode):
                    return False
                # Emptying directories changes their times. Files may have new work
                # even when the directory containing them is read-only.
                return (stat.S_ISDIR(expected.st_mode)
                        or retention._stat_fingerprint(current) == retention._stat_fingerprint(expected))

            mode = stat.S_IMODE(original.st_mode)
            # chmod silently drops setgid outside our groups, even on restore.
            if mode & stat.S_ISGID and original.st_gid not in (os.getegid(), *os.getgroups()):
                return False
            if not verified(0):
                return False
            try:
                os.fchmod(parent, mode | stat.S_IWUSR)
                if not verified(stat.S_IWUSR):
                    return False
                operation(child.name, dir_fd=parent)
                return True
            finally:
                os.fchmod(parent, mode)
