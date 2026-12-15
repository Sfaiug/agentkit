#!/usr/bin/env python3
"""Publish committed main and live atomically, retaining two previous releases."""
import fcntl, os, re, shutil, signal, stat, subprocess, sys, tempfile, time
from pathlib import Path

# (path in `live`, name served); one `live` lacks is left out of the release.
FILES = (("site/index.html", "index.html"), ("get.sh", "get.sh"), ("install.ps1", "install.ps1"),
         ("tools/join.sh", "join.sh"), ("tools/windows-machine.ps1", "windows-machine.ps1"))
# A caller's GIT_DIR, GIT_INDEX_FILE or the like would aim git at another repository.
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
SIGNALS = {signal.SIGINT, signal.SIGTERM}


def git(*args, check=True):
    # A bare source repository is read even where config says safe.bareRepository=explicit.
    r = subprocess.run(["git", "--no-replace-objects", "-c", "safe.bareRepository=all", *args], env=ENV, capture_output=True)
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


def _matches(web, releases, shas, fmt, served):
    try:
        def _raise(error): raise error
        raw = os.readlink(web)
        cur = releases / (name := os.path.basename(raw))
        if not name.startswith("rel-") or raw != str(cur) or cur.lstat().st_mode != stat.S_IFDIR | 0o755:
            return None
        objects = (mirror := cur / "agentkit.git") / "objects"
        packdir, listing = os.fsencode(objects / "pack"), objects / "info/packs"
        repacked = []
        for d, dirs, files in os.walk(os.fsencode(cur), onerror=_raise, followlinks=False):
            if any(os.lstat(os.path.join(d, f)).st_mode != stat.S_IFDIR | 0o755 for f in dirs):
                return None
            for f in files:
                mode = os.lstat(path := os.path.join(d, f)).st_mode
                # Repack writes read-only packs and regenerates the listing under its own umask.
                if ((mode == stat.S_IFREG | 0o444 and d == packdir and f.startswith(b"pack-"))
                        or (mode == stat.S_IFREG | 0o664 and path == os.fsencode(listing))):
                    repacked.append(path)
                elif mode != stat.S_IFREG | 0o644:
                    return None
        if (os.path.lexists(mirror / "shallow") or os.path.lexists(objects / "info/alternates")
                or set(os.listdir(cur)) != {"agentkit.git", *served}):
            return None
        refs = f"{shas['live']}\trefs/heads/live\n{shas['main']}\trefs/heads/main\n".encode()
        for fname, blob in {**served, "agentkit.git/info/refs": refs, "agentkit.git/HEAD": b"ref: refs/heads/main\n"}.items():
            if (cur / fname).stat().st_size != len(blob) or (cur / fname).read_bytes() != blob:
                return None
        packs = [p for p in os.listdir(packdir) if p.endswith(b".pack")]
        for p in packs:
            if (not re.fullmatch(rb"pack-[0-9a-f]{%d}\.pack" % len(shas["main"]), p)
                    or not all(os.path.isfile(os.path.join(packdir, f)) for f in (p, p[:-5] + b".idx"))):
                return None
        lines = [b"P " + p + b"\n" for p in packs]
        # Git terminates the list with a blank line, even for an unpacked mirror.
        if (listing.stat().st_size > sum(map(len, lines)) + 1
                or sorted(listing.read_bytes().removesuffix(b"\n").splitlines(keepends=True)) != sorted(lines)):
            return None
        def check(expected, *args):
            r = git(f"--git-dir={mirror}", *args, check=False)
            return r.returncode == 0 and (expected is None or r.stdout == expected)
        if (check(f"{fmt}\n".encode(), "rev-parse", "--show-object-format")
                and check(b"refs/heads/main\n", "symbolic-ref", "HEAD")
                and check(b"refs/heads/live\nrefs/heads/main\n", "for-each-ref", "--format=%(refname)")
                and all(check(f"{sha}\n".encode(), "show-ref", "--verify", "--hash", f"refs/heads/{b}") for b, sha in shas.items())
                and check(None, "fsck", "--connectivity-only", "--no-dangling", "--no-progress")):
            for path in repacked:
                if os.lstat(path).st_nlink > 1:  # Never chmod a local clone's copy.
                    mask = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
                    try:
                        with tempfile.TemporaryDirectory(prefix="rel-", dir=releases) as tmp:
                            os.replace(shutil.copyfile(path, Path(tmp) / "copy"), path)
                    finally:
                        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
                os.chmod(path, 0o644)
            return cur
    except OSError:
        return None


def _prune(releases, keep_current, keep_prev=2):
    try:
        with os.scandir(releases) as entries:
            old = [e for e in entries if e.name.startswith("rel-") and e.name != keep_current.name and e.is_dir(follow_symlinks=False)]
        old.sort(key=lambda e: (e.stat(follow_symlinks=False).st_mtime_ns, e.name), reverse=True)
        for e in old[keep_prev:]:
            shutil.rmtree(e.path, ignore_errors=True)
    except OSError:
        return


def main(src, web_root="/var/www/agorsy"):
    os.umask(0o022)
    # fetch would read a relative `-repo`, `host:repo` or `origin` as an option, URL or remote.
    # Joined, not resolved: git still refuses `missing/..`, a path the kernel cannot walk.
    src = os.path.join(os.getcwd(), src)
    given = Path(web_root)
    web = Path(os.path.realpath(given.parent)) / given.name
    releases = Path(f"{web}.releases")
    if os.path.lexists(web) and not web.is_symlink():
        sys.exit(f"sync.sh: {web} must be a symlink or absent")
    if releases.is_symlink():
        sys.exit(f"sync.sh: {releases} must not be a symlink")
    _source(src)  # Refuse bad sources before touching backups. Refresh after waiting for the lock.
    releases.mkdir(exist_ok=True)
    os.chmod(releases, 0o755)
    lock = os.open(releases / ".sync.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o644)
    with os.fdopen(lock, "r+b", buffering=0):
        if not stat.S_ISREG(os.fstat(lock).st_mode):
            sys.exit("sync.sh: .sync.lock must be a regular file")
        fcntl.flock(lock, fcntl.LOCK_EX)
        _publish(src, web, releases, *_source(src))


def _source(src):
    dotgit = os.path.join(src, ".git")
    repo = dotgit if os.path.lexists(dotgit) else src
    if git(f"--git-dir={repo}", "rev-parse", "--is-shallow-repository").stdout.strip() != b"false":
        sys.exit(f"sync.sh: {src} is a shallow clone")
    shas = {b: commit(src, b) for b in ("main", "live")}
    fmt = git("-C", src, "rev-parse", "--show-object-format").stdout.decode().strip()
    served = {}
    for path, name in FILES:
        if entry := git("-C", src, "ls-tree", "-z", shas["live"], "--", path).stdout:
            mode, kind, oid = entry.split(b"\t")[0].split()
            if kind != b"blob" or mode not in (b"100644", b"100755"):
                sys.exit(f"sync.sh: {path} in live is no regular file")
            served[name] = git("-C", src, "cat-file", "blob", oid).stdout
    return shas, fmt, served


def _publish(src, web, releases, shas, fmt, served):
    if cur := _matches(web, releases, shas, fmt, served):
        return _prune(releases, cur)
    rel = Path(tempfile.mkdtemp(prefix=f"rel-{time.time_ns():020d}-", dir=releases))
    mirror, link, published = rel / "agentkit.git", None, False
    at = lambda *args: git(f"--git-dir={mirror}", *args)
    try:
        git("-c", "init.defaultRefFormat=files", "init", "--bare", "--template=", f"--object-format={fmt}", "-q", "--", mirror)
        at("fetch", "-q", "--no-tags", "--", src, *(f"{sha}:refs/heads/{b}" for b, sha in shas.items()))
        at("symbolic-ref", "HEAD", "refs/heads/main")
        at("update-server-info")
        for name, blob in served.items():
            (rel / name).write_bytes(blob)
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
        _prune(releases, rel)
    finally:
        if not published:
            if link:
                link.unlink(missing_ok=True)
            shutil.rmtree(rel, ignore_errors=True)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3) or not all(sys.argv[1:]):
        sys.exit("usage: site/sync.sh <source-repo> [web-root]")
    main(*sys.argv[1:])
