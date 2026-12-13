#!/usr/bin/env python3
"""Publish agorsy.com: `site/sync.sh <source-repo> [web-root]` builds a release of the source's
committed `main` and `live` in a fresh `<web-root>.releases/<id>`, then points symlink <web-root>
at it in one rename, so a reader sees the previous release or this one, never a mix."""
import os, shutil, signal, subprocess, sys, tempfile
from pathlib import Path

# (path in `live`, name served); one `live` lacks is left out of the release.
FILES = (("site/index.html", "index.html"), ("get.sh", "get.sh"), ("install.ps1", "install.ps1"),
         ("tools/join.sh", "join.sh"), ("tools/windows-machine.ps1", "windows-machine.ps1"))
# A caller's GIT_DIR, GIT_INDEX_FILE or the like would aim git at another repository.
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
SIGNALS = {signal.SIGINT, signal.SIGTERM}


def git(*args, check=True):
    # A bare source repository is read even where config says safe.bareRepository=explicit.
    r = subprocess.run(["git", "-c", "safe.bareRepository=all", *args], env=ENV, capture_output=True)
    if check and r.returncode:
        sys.exit(f"sync.sh: git {' '.join(map(str, args))}: {r.stderr.decode(errors='replace').strip()}")
    return r


def commit(src, branch):
    """`branch`'s commit: origin's whenever `src` has a ref origin/<branch> at all, a dangling or
    broken one too, so a stale local branch never stands in for it."""
    ref = f"refs/remotes/origin/{branch}"
    # Both exit 1 only for no such ref: show-ref also for a symref to none, symbolic-ref also for
    # a plain ref. Any other status is a broken ref (a missing object, a cycle, garbage).
    if all(git("-C", src, *probe, ref, check=False).returncode == 1
           for probe in (("show-ref", "--verify", "--quiet"), ("symbolic-ref", "--quiet"))):
        ref = f"refs/heads/{branch}"
    # Exactly `ref`'s object: rev-parse of `ref` would take a tag named like it instead.
    oid = git("-C", src, "show-ref", "--verify", "--hash", ref).stdout.decode().strip()
    return git("-C", src, "rev-parse", "--verify", f"{oid}^{{commit}}").stdout.decode().strip()


def main(src, web_root="/var/www/agorsy"):
    os.umask(0o022)
    # fetch would read a relative `-repo`, `host:repo` or `origin` as an option, URL or remote.
    # Joined, not resolved: git still refuses `missing/..`, a path the kernel cannot walk.
    src = os.path.join(os.getcwd(), src)
    given = Path(web_root)
    web = Path(os.path.realpath(given.parent)) / given.name
    releases = Path(f"{web}.releases")
    if web.exists() and not web.is_symlink():
        sys.exit(f"sync.sh: {web} must be a symlink or absent")
    if releases.is_symlink():
        sys.exit(f"sync.sh: {releases} must not be a symlink")
    if git("-C", src, "rev-parse", "--is-shallow-repository").stdout.strip() != b"false":
        sys.exit(f"sync.sh: {src} is a shallow clone")
    shas = {b: commit(src, b) for b in ("main", "live")}
    fmt = git("-C", src, "rev-parse", "--show-object-format").stdout.decode().strip()
    releases.mkdir(exist_ok=True)
    os.chmod(releases, 0o755)
    rel = Path(tempfile.mkdtemp(prefix="rel-", dir=releases))
    mirror, link, published = rel / "agentkit.git", None, False
    at = lambda *args: git(f"--git-dir={mirror}", *args)
    try:
        git("-c", "init.defaultRefFormat=files", "init", "--bare", "--template=", f"--object-format={fmt}", "-q", "--", mirror)
        at("fetch", "-q", "--no-tags", "--", src, *(f"{sha}:refs/heads/{b}" for b, sha in shas.items()))
        at("symbolic-ref", "HEAD", "refs/heads/main")
        at("update-server-info")
        for path, name in FILES:
            entry = at("ls-tree", "-z", "refs/heads/live", "--", path).stdout
            if not entry:
                continue
            mode, kind, _ = entry.split(b"\t")[0].split()
            if kind != b"blob" or mode not in (b"100644", b"100755"):
                sys.exit(f"sync.sh: {path} in live is no regular file")
            (rel / name).write_bytes(at("show", f"refs/heads/live:{path}").stdout)
        # A directory the walk cannot read stops the release instead of publishing it unreadable.
        for d, _, files in os.walk(rel, onerror=sys.exit):
            os.chmod(d, 0o755)
            for f in files:
                os.chmod(os.path.join(d, f), 0o644)
        # Held until `published` is set: a signal can neither strand the link nor delete what the
        # swap serves.
        signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
        os.symlink(rel, candidate := web.parent / f".{web.name}.{rel.name}")
        link = candidate  # only now ours to remove: the name may have been taken
        os.replace(link, web)
        published = True
        signal.pthread_sigmask(signal.SIG_UNBLOCK, SIGNALS)
    finally:
        if not published:
            if link:
                link.unlink(missing_ok=True)
            shutil.rmtree(rel, ignore_errors=True)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3) or not all(sys.argv[1:]):
        sys.exit("usage: site/sync.sh <source-repo> [web-root]")
    main(*sys.argv[1:])
