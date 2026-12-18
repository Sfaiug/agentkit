"""Coverage of verification obligations across a coalesced window of commits.

When a scheduler coalesces arrivals and checks only a later revision, a repair can mask a
regression on an earlier revision.  `outstanding` tracks which required actions in an ordered
window still lack interchangeable passing evidence, without launching work or authorizing a
merge.
"""

from collections.abc import Mapping
import re

_HEX = re.compile(r"[0-9a-f]+")


def _hex_id(value, widths):
    return (isinstance(value, str) and len(value) in widths
            and _HEX.fullmatch(value) is not None and bool(value.strip("0")))


def _identity(commit, name, token):
    # Opaque obligations (None) stay private to one commit; tokenized ones share only when
    # both action name and SHA-256 token match inside this window.
    return (name, None, commit) if token is None else (name, token)


def outstanding(window, passes):
    """Unpaid obligations in `window` given `passes`, or None if either input is invalid.

    `window` is a nonempty list of `(commit, required)` pairs in branch order, where every
    `commit` is a unique nonzero lowercase 40- or 64-character Git ID of consistent width and
    `required` is a nonempty dict mapping non-blank action names to either None (opaque,
    private to that commit) or a nonzero lowercase 64-character SHA-256 token.  `passes` maps
    a subset of those commits to tuples of distinct required names passed independently on
    that exact commit.

    Returns a list of `(commit, sorted_names)` covering each unpaid identity once at its
    earliest occurrence in `window`, or `[]` when every obligation in `window` is paid.
    """
    if not isinstance(window, list) or not window or not isinstance(passes, Mapping):
        return None
    width = None
    required_by_commit = {}
    for entry in window:
        if not isinstance(entry, tuple) or len(entry) != 2:
            return None
        commit, required = entry
        if not _hex_id(commit, (40, 64) if width is None else (width,)) or commit in required_by_commit:
            return None
        width = len(commit)
        if not isinstance(required, dict) or not required:
            return None
        for name, token in required.items():
            if not (isinstance(name, str) and name.strip()):
                return None
            if token is not None and not _hex_id(token, (64,)):
                return None
        required_by_commit[commit] = required

    covered = set()
    for commit, names in passes.items():
        if not isinstance(commit, str) or commit not in required_by_commit or not isinstance(names, tuple):
            return None
        required = required_by_commit[commit]
        seen = set()
        for name in names:
            if not isinstance(name, str) or name not in required or name in seen:
                return None
            seen.add(name)
            covered.add(_identity(commit, name, required[name]))

    result = []
    for commit, required in window:
        owed = []
        for name, token in required.items():
            identity = _identity(commit, name, token)
            if identity not in covered:
                covered.add(identity)
                owed.append(name)
        if owed:
            result.append((commit, tuple(sorted(owed))))
    return result
