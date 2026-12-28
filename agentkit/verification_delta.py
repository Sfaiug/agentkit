"""Which priced files a change adds, edits or deletes, read from Git's raw report on two trees.

`parse` reads the whole output of `git diff-tree -r --raw -z --no-renames base tree`, which a
collector bounds at LIMIT and whose two trees its caller authenticates; `direct` is that collector
for two stored trees. Records are read as Git writes them, proving neither Git's objects nor what
a check covers or may skip.
"""

import math
import os
from pathlib import PurePosixPath
import re
import select
import subprocess
import time

from . import gitcall, local_objects

LIMIT = 1 << 20  # bytes: a report cut to fit would hide changes, so a longer one is refused


def direct(checkout, base_tree, integrated_tree, prices):
    """`parse`'s report on two nonempty trees in checkout's objects, or None, with `paths` every
    changed path and `unpriced` each added file prices lacks in the exact parent and with the final
    suffix of a priced path: evidence of a check nobody has timed, never its cost.

    Only Git's objects are read, never the checkout's files, index, refs or configuration. An empty
    tree is always declined: Git supplies one whether or not it is stored.
    """
    if not (local_objects._oid(base_tree) and local_objects._oid(integrated_tree, len(base_tree))):
        return None
    try:
        with local_objects.reader(checkout, "sha1" if len(base_tree) == 40 else "sha256") as (git, _):
            # Listed by ID, Git peels neither a commit nor a tag, and gives the empty tree size 0.
            kinds = _git(*git._context, "cat-file", "--batch-check=%(objecttype) %(objectsize)",
                         input=f"{base_tree}\n{integrated_tree}\n".encode())
            if not (kinds and re.fullmatch(rb"(tree [1-9][0-9]*\n){2}", kinds)):
                return None
            raw = _git(*git._context, "diff-tree", "-r", "--raw", "-z", "--no-renames", "--no-ext-diff",
                       "--no-textconv", "--no-abbrev", base_tree, integrated_tree, "--")
    except (OSError, TypeError, ValueError, subprocess.SubprocessError):
        return None
    if not (found := _parse(raw, base_tree, integrated_tree, prices)):
        return None
    report, changes = found
    priced = {_kind(path) for path in prices}
    return {**report, "paths": sorted(changes),
            "unpriced": sorted(path for path, added in changes.items()
                               if added and path not in prices and _kind(path) in priced)}


def _kind(path):
    path = PurePosixPath(path)
    return path.parent, path.suffix


def _git(repo, env, *args, input=b"", cap=None):
    # Git's whole output, or None past LIMIT bytes or `cap` seconds (else local_cap), at its first
    # byte of diagnostics or on a failing exit. Read as it arrives, no amount of either is ever held.
    deadline = time.monotonic() + (gitcall.local_cap() if cap is None else cap)
    with subprocess.Popen(["git", *args], cwd=repo, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            # An empty pipe takes these few bytes at once; unbuffered, no flush can replace a stop.
            os.write(proc.stdin.fileno(), input)
            proc.stdin.close()
            out, ready, errors = b"", select.poll(), proc.stderr.fileno()
            streams = {proc.stdout.fileno(), errors}
            for fd in streams:
                ready.register(fd, select.POLLIN)
            while streams:
                if (wait := deadline - time.monotonic()) <= 0 or not (events := ready.poll(wait * 1000)):
                    return None
                for fd, event in events:
                    if fd == errors and event & select.POLLIN:
                        return None
                    if fd == errors or not (chunk := os.read(fd, LIMIT + 1 - len(out))):
                        ready.unregister(fd)
                        streams.discard(fd)
                    elif len(out := out + chunk) > LIMIT:
                        return None
            proc.wait(max(0, deadline - time.monotonic()))
            return None if proc.returncode or time.monotonic() > deadline else out
        finally:
            # Before its pipes close, and twice, as a stop can cut the first short. Popen signals
            # no child it reaped, so this reaches only this Git.
            try:
                proc.kill()
            finally:
                proc.kill()
                proc.wait()


def parse(raw, base, tree, prices):
    """{base, tree, changed, removed, names, seconds} from the report `raw`, or None.

    `changed` counts every path (a rename is a deletion and an addition), `removed` the deleted
    paths `prices` ({path: seconds}) names, and `names` the added or edited ones it names, with
    `seconds` their sum. A link, a submodule, another status, an edit changing nothing, a repeated
    or malformed path, a cut record or input of another form gives None.
    """
    return (found := _parse(raw, base, tree, prices)) and found[0]


def _parse(raw, base, tree, prices):
    # (parse's report, {each changed path: whether it is added}), or None
    if not (isinstance(raw, bytes) and len(raw) <= LIMIT and local_objects._oid(base)
            and local_objects._oid(tree, len(base)) and type(prices) is dict
            and all(type(path) is str and _path(path) and type(seconds) in (int, float)
                    and 0 <= seconds < math.inf for path, seconds in prices.items())):
        return None
    # With -r Git writes a regular file's mode as 100644 or 100755 and an absent side as zeros,
    # and an edit only where the mode or ID changes. Any other mode is a link or a submodule; a
    # zero ID beside a mode, a file only in a checkout.
    mode, none = rb"100(?:644|755)", rb"0{%d}" % len(base)
    oid = rb"(?!%b)[0-9a-f]{%d}" % (none, len(base))
    record = re.compile(rb":(?:000000 %b %b %b (A)|%b 000000 %b %b (D)|(?!(\S+) \3 (\S+) \4 )%b %b %b %b M)"
                        rb"\0([^\0]+)\0" % (mode, none, oid, mode, oid, none, mode, mode, oid, oid))
    at, changes, removed, names = 0, {}, 0, []
    while at < len(raw):
        if not (match := record.match(raw, at)):
            return None
        at = match.end()
        path = match[5].decode("utf-8", "surrogateescape")
        if path in changes or not _path(path):
            return None
        changes[path] = bool(match[1])
        if path in prices:
            if match[2]:
                removed += 1
            else:
                names.append(path)
    names.sort()
    try:
        seconds = math.fsum(prices[path] for path in names)
    except OverflowError:  # finite prices can still sum past a float
        return None
    return {"base": base, "tree": tree, "changed": len(changes), "removed": removed, "names": names,
            "seconds": seconds}, changes


def _path(name):
    # Git refuses a path with NUL, or an empty, dot or `.git` part in any case, whatever its config.
    return "\0" not in name and all(part.lower() not in ("", ".", "..", ".git") for part in name.split("/"))
