"""Local clone and origin identities shared across a checkout's worktrees."""

from contextlib import suppress
import errno
import hashlib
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


def _origin_git(repo, env, *args, absent):
    code, out, err = gitcall.tool_run(["git", "-C", str(repo), *args], env=env, decode=bytes)
    if gitcall.stopped(code, err):
        raise gitcall.Stopped(f"Cannot read origin settings at {repo}")
    if code == 0:
        return out
    if code == absent:
        return None
    raise config.Error(f"Cannot read origin settings at {repo}")


def _legacy_absent(parent, path):
    try:
        os.lstat(path)
        return False
    except OSError as exc:
        if exc.errno not in (errno.ENOENT, errno.ENOTDIR):
            return False
    try:
        mode = os.lstat(parent).st_mode
    except OSError as exc:
        return exc.errno in (errno.ENOENT, errno.ENOTDIR)
    if not stat.S_ISLNK(mode):
        return True
    try:
        os.stat(parent)
        return True
    except OSError:
        return False


def _check_legacy_origin(repo, env):
    # Without a non-empty remote.origin.url, Git tries remotes/origin and branches/origin,
    # warning and continuing when either cannot be read.
    try:
        common = gitcall.common_dir(repo, env=env)
    except gitcall.Stopped:
        raise gitcall.Stopped(f"Cannot read origin settings at {repo}") from None
    except (config.Error, OSError):
        raise config.Error(f"Cannot read origin settings at {repo}") from None
    for folder in ("remotes", "branches"):
        parent = common / folder
        path = parent / "origin"
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ENOTDIR) and _legacy_absent(parent, path):
                continue
            raise config.Error(f"Cannot read origin settings at {repo}") from None
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise config.Error(f"Cannot read origin settings at {repo}")
            os.read(fd, 1)
        except OSError:
            raise config.Error(f"Cannot read origin settings at {repo}") from None
        finally:
            os.close(fd)


def _matching_rewrites(repo, env, raw_urls):
    if not raw_urls:
        return b""
    rules = _origin_git(repo, env, "config", "--null", "--get-regexp",
                        r"^url\..*\.(push)?insteadof$", absent=1)
    if not rules:
        return b""
    matched = []
    for entry in rules.split(b"\0")[:-1]:
        _, sep, prefix = entry.partition(b"\n")
        if not sep:
            raise config.Error(f"Cannot read origin settings at {repo}")
        if any(url.startswith(prefix) for url in raw_urls):
            matched.append(entry + b"\0")
    return b"".join(matched)


def origin_digest(repo):
    """Digest effective fetch/push listings and raw origin URL keys without storing URLs."""
    env = gitcall.base_env(repo)
    fetch_urls = _origin_git(repo, env, "remote", "get-url", "--all", "origin", absent=2)
    push_urls = _origin_git(repo, env, "remote", "get-url", "--push", "--all", "origin", absent=2)
    if (fetch_urls is None) != (push_urls is None):
        raise config.Error(f"Cannot read origin settings at {repo}")
    config_urls = _origin_git(repo, env, "config", "--null", "--get-all", "remote.origin.url",
                              absent=1)
    config_pushurls = _origin_git(repo, env, "config", "--null", "--get-all",
                                  "remote.origin.pushurl", absent=1)
    raw_fetch = config_urls.split(b"\0")[:-1] if config_urls else []
    raw_push = config_pushurls.split(b"\0")[:-1] if config_pushurls else []
    if fetch_urls is None or not any(raw_fetch):
        _check_legacy_origin(repo, env)
    rewrites = _matching_rewrites(repo, env, raw_fetch + raw_push)
    digest = hashlib.sha256()
    for tag, value in (("fetch", fetch_urls), ("push", push_urls), ("url", config_urls),
                       ("pushurl", config_pushurls), ("rewrites", rewrites)):
        if value is None:
            digest.update(f"{tag}:none\n".encode())
        else:
            digest.update(f"{tag}:{len(value)}\n".encode())
            digest.update(value)
            digest.update(b"\n")
    return digest.hexdigest()
