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


def _read_legacy_file(parent, path, repo):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR) and _legacy_absent(parent, path):
            return None
        raise config.Error(f"Cannot read origin settings at {repo}") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise config.Error(f"Cannot read origin settings at {repo}")
        chunks = []
        while chunk := os.read(fd, 8192):
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError:
        raise config.Error(f"Cannot read origin settings at {repo}") from None
    finally:
        os.close(fd)


def _has_legacy_url(data):
    for line in data.split(b"\n"):
        before_nul = line.partition(b"\0")[0]
        # Git's sane_ctype treats only space, tab and CR as line whitespace, not VT or FF.
        if before_nul.startswith(b"URL:") and before_nul[4:].strip(b" \t\r"):
            return True
    return False


def _check_legacy_origin(repo, env):
    # Without an active remote.origin.url, Git reads remotes/origin and consults
    # branches/origin only when remotes/origin is absent or provides no URL: line.
    try:
        common = gitcall.common_dir(repo, env=env)
    except gitcall.Stopped:
        raise gitcall.Stopped(f"Cannot read origin settings at {repo}") from None
    except (config.Error, OSError):
        raise config.Error(f"Cannot read origin settings at {repo}") from None
    remotes = _read_legacy_file(common / "remotes", common / "remotes" / "origin", repo)
    if remotes is not None and _has_legacy_url(remotes):
        return
    _read_legacy_file(common / "branches", common / "branches" / "origin", repo)


def _active_values(raw):
    # In Git, an empty remote.origin.{url,pushurl} clears earlier values for that key.
    values = []
    for value in raw.split(b"\0")[:-1] if raw else ():
        if value:
            values.append(value)
        else:
            values.clear()
    return values


def _rewrite_tables(repo, env):
    # Use --list rather than --get-regexp so non-UTF-8 keys are not dropped in UTF-8 locales.
    rules = _origin_git(repo, env, "config", "--null", "--list", absent=1)
    instead_of, push_instead_of = {}, {}
    if not rules:
        return instead_of, push_instead_of
    for entry in rules.split(b"\0")[:-1]:
        key, sep, prefix = entry.partition(b"\n")
        if not key.startswith(b"url."):
            continue
        if key.endswith(b".pushinsteadof") and len(key) >= 18:
            if not sep:
                raise config.Error(f"Cannot read origin settings at {repo}")
            push_instead_of.setdefault(key[4:-14], []).append(prefix)
        elif key.endswith(b".insteadof") and len(key) >= 14:
            if not sep:
                raise config.Error(f"Cannot read origin settings at {repo}")
            instead_of.setdefault(key[4:-10], []).append(prefix)
    return instead_of, push_instead_of


def _rewrite_one(url, table):
    best_len, best_base = -1, None
    for base, prefixes in table.items():
        for prefix in prefixes:
            if url.startswith(prefix) and len(prefix) > best_len:
                best_len, best_base = len(prefix), base
    return None if best_base is None else best_base + url[best_len:]


def _effective_list(repo, raw_list, listed, tables, *, push_instead_of):
    if not raw_list:
        return None
    if listed is not None and (len(raw_list) == 1
                               or (not push_instead_of and listed.count(b"\n") == len(raw_list))):
        body = listed.removesuffix(b"\n")
        return [body] if len(raw_list) == 1 else body.split(b"\n")
    instead_of, push_table = tables()
    # With no explicit pushurl, Git uses only non-empty pushInsteadOf matches when any exist.
    rewritten = ([out for url in raw_list if (out := _rewrite_one(url, push_table))]
                 if push_instead_of else [])
    if not rewritten:
        rewritten = [url if (out := _rewrite_one(url, instead_of)) is None else out
                     for url in raw_list]
    if listed is not None and b"".join(url + b"\n" for url in rewritten) != listed:
        raise config.Error(f"Cannot read origin settings at {repo}")
    return rewritten


def _hash_part(digest, tag, value):
    if value is None:
        digest.update(f"{tag}:none\n".encode())
    else:
        digest.update(f"{tag}:{len(value)}\n".encode())
        digest.update(value)
        digest.update(b"\n")


def _hash_list(digest, tag, items):
    if items is None:
        digest.update(f"{tag}:none\n".encode())
        return
    digest.update(f"{tag}:{len(items)}\n".encode())
    for item in items:
        digest.update(f"{len(item)}\n".encode())
        digest.update(item)
        digest.update(b"\n")


def origin_digests(repo):
    """(full origin digest, fetch-only digest) from one read of origin settings."""
    env = gitcall.base_env(repo)
    fetch_urls = _origin_git(repo, env, "remote", "get-url", "--all", "origin", absent=2)
    push_urls = _origin_git(repo, env, "remote", "get-url", "--push", "--all", "origin", absent=2)
    if (fetch_urls is None) != (push_urls is None):
        raise config.Error(f"Cannot read origin settings at {repo}")
    config_urls = _origin_git(repo, env, "config", "--null", "--get-all", "remote.origin.url",
                              absent=1)
    config_pushurls = _origin_git(repo, env, "config", "--null", "--get-all",
                                  "remote.origin.pushurl", absent=1)
    active_fetch, active_push = _active_values(config_urls), _active_values(config_pushurls)
    if fetch_urls is None or not active_fetch:
        _check_legacy_origin(repo, env)
    cached = None

    def tables():
        nonlocal cached
        if cached is None:
            cached = _rewrite_tables(repo, env)
        return cached

    eff_fetch = _effective_list(repo, active_fetch, fetch_urls, tables, push_instead_of=False)
    eff_push = _effective_list(repo, active_push or active_fetch, push_urls, tables,
                               push_instead_of=not active_push)
    full = hashlib.sha256()
    for tag, value in (("fetch", fetch_urls), ("push", push_urls),
                       ("url", config_urls), ("pushurl", config_pushurls)):
        _hash_part(full, tag, value)
    _hash_list(full, "eff_fetch", eff_fetch)
    _hash_list(full, "eff_push", eff_push)
    fetch = hashlib.sha256()
    for tag, value in (("fetch", fetch_urls), ("url", config_urls)):
        _hash_part(fetch, tag, value)
    _hash_list(fetch, "eff_fetch", eff_fetch)
    return full.hexdigest(), fetch.hexdigest()


def origin_digest(repo):
    """Digest effective fetch/push listings and raw origin URL keys without storing URLs."""
    return origin_digests(repo)[0]
