"""Retry a denied child removal once with owner write on its verified parent.

Feed observe the session's entries during revalidation. Only remove after it passes.
"""

from contextlib import ExitStack
import errno
import os
from pathlib import Path
import shutil
import stat

from . import retention


class Removal:
    def __init__(self, base, session):
        self.base = base
        self.session = session
        self.parents = {}
        self.children = {}

    def observe(self, path, info):
        # rmtree reports a name, not the descriptor that got EACCES. Keep the identities
        # from the collector's own recheck so a replacement cannot inherit permission.
        if self.parents and path.parent in self.parents:
            self.children[path] = info
        if stat.S_ISDIR(info.st_mode) and not info.st_mode & stat.S_IWUSR:
            self.parents[path] = info

    def remove(self):
        if not self.children or not hasattr(os, "O_PATH") or not shutil.rmtree.avoids_symlink_attacks:
            retention.remove(self.session, directory=True)
            return
        shutil.rmtree(self.session, onerror=self._denied)

    def _denied(self, operation, name, exc_info):
        error = exc_info[1]
        child = Path(name)
        if (error.errno != errno.EACCES or operation not in (os.unlink, os.rmdir)
                or child not in self.children or self.session not in child.parents):
            raise error

        with ExitStack() as stack:
            def opened(parent, part, flags):
                fd = os.open(part, flags | os.O_NOFOLLOW, dir_fd=parent)
                stack.callback(os.close, fd)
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
            for held, expected in ((parent, self.parents[child.parent]), (entry, self.children[child])):
                info = os.fstat(held)
                if (info.st_uid != os.getuid() or not os.path.samestat(info, expected)
                        or info.st_mode != expected.st_mode or retention.mount_id(held) != mount):
                    raise error

            original = self.parents[child.parent]
            mode = stat.S_IMODE(original.st_mode)
            # chmod silently drops setgid outside our groups, even on restore.
            if mode & stat.S_ISGID and original.st_gid not in (os.getegid(), *os.getgroups()):
                raise error
            os.fchmod(parent, mode | stat.S_IWUSR)
            try:
                if not os.path.samestat(os.lstat(child.name, dir_fd=parent), os.fstat(entry)):
                    raise error
                operation(child.name, dir_fd=parent)
            finally:
                os.fchmod(parent, mode)
