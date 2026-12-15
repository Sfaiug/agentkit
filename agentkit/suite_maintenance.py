"""Which test files cost a piece of a clean split, and which versions the suite measured."""

import re

from . import config, gitcall


def _file(name):
    return (not re.search(r"::|[#\x00-\x1f\x7f-\x9f\ud800-\udfff\ufffd]", name)
            and all(part not in ("", ".", "..") for part in name.split("/")))


def expensive(cwd, tree, report):
    """(File, blob, seconds) in descending cost, or None if the evidence is unavailable."""
    if report is None or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tree or ""):
        return None
    unique, _, total, pieces = report
    candidates = (name for name, seconds in unique.items() if seconds > 0 and _file(name))
    # Fix the budget before looking in Git. A missing file buys no cheaper substitute.
    names = []
    cost, target = 0, total / pieces
    for name in sorted(candidates, key=lambda name: (-unique[name], name)):
        names.append(name)
        cost += unique[name]
        if cost >= target:
            break
    if not names:
        return []

    env = dict.fromkeys(("GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS",
                         "GIT_ICASE_PATHSPECS"))
    env.update(GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1")
    try:
        listing = gitcall.git_bytes(cwd, "--literal-pathspecs", "ls-tree", "-z", "--full-tree",
                                    tree, "--", *names, env=env)
    except (config.Error, OSError):
        return None
    blobs = {}
    for entry in listing.split("\0"):
        if not entry:
            continue
        meta, _, path = entry.partition("\t")
        mode, kind, oid = meta.split()
        if len(oid) != len(tree):  # Git also accepts 40 digits as an abbreviated SHA-256.
            return None
        if kind == "blob" and mode in ("100644", "100755"):
            blobs[path] = oid
    return [(name, blobs[name], unique[name]) for name in names if name in blobs]
