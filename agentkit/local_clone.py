"""A local identity shared by a clone's worktrees and left behind by git clone."""

from contextlib import suppress
import os
import re
import secrets
import stat
import tempfile

from . import config, gitcall


MARK = "ak-clone-id"


def identity(repo, *, create=False):
    """Only a new job may give a clone its first identity."""
    try:
        common = gitcall.common_dir(repo, env=gitcall.project_env(repo))
        mark = common / MARK
        if create and not mark.exists():
            # Publish a complete mark without replacing a simultaneous launch's winner.
            with tempfile.NamedTemporaryFile(dir=common) as fresh:
                fresh.write(secrets.token_hex(16).encode())
                fresh.flush()
                with suppress(FileExistsError):
                    os.link(fresh.name, mark)
        with open(mark, "rb", opener=lambda path, flags: os.open(
                path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as file:
            if stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                value = file.read(33)
                if re.fullmatch(rb"[0-9a-f]{32}", value):
                    return value.decode()
        raise config.Error(f"Invalid clone identity at {mark}")
    except OSError as exc:
        raise config.Error(f"Cannot identify the local clone at {repo}: {exc}") from exc
