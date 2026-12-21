"""Coverage of verification obligations across commits and split observations.

When a scheduler coalesces arrivals and checks only a later revision, a repair can mask a
regression on an earlier revision.  `outstanding` tracks which required actions in an ordered
window still lack interchangeable passing evidence, without launching work or authorizing a
merge.  `carry` keeps unpaid revisions and the first failure across inspections.
`partition` compares a shadow split with an independent inventory.
"""

from collections.abc import Mapping
from itertools import islice, pairwise
import math
import re

_HEX = re.compile(r"[0-9a-f]+")
# Importing verification_result or verification_patterns here would pull in the worker.
_PIECES, _MAX_TESTS = 1024, 20_000


def _hex_id(value, widths):
    return (isinstance(value, str) and len(value) in widths
            and _HEX.fullmatch(value) is not None and bool(value.strip("0")))


def _digests(values):
    return (all(_hex_id(value, (64,)) for value in values)
            and all(a < b for a, b in pairwise(values)))


def _sum_seconds(values):
    if not all(type(v) in (int, float) and 0 <= v < math.inf for v in values):
        return None
    try:
        return math.fsum(values)
    except OverflowError:
        return None


def partition(reference, pieces):
    """Summarize one complete shadow split as work, never as a whole check or elapsed time."""
    if not isinstance(reference, dict) or not isinstance(pieces, list):
        return None
    total, expected = reference.get("total"), reference.get("ran")
    if (type(total) is not int or not 2 <= total <= _PIECES or len(pieces) != total
            or not isinstance(expected, list) or not 1 <= len(expected) <= _MAX_TESTS):
        return None
    # Bound the combined inventory before inspecting any digest.
    if not all(isinstance(p, dict) and isinstance(p.get("ran"), list) and p["ran"] for p in pieces):
        return None
    if sum(len(p["ran"]) for p in pieces) != len(expected):
        return None

    commit = reference.get("commit")
    git = ("commit", "tree", "rules")
    hashes = ("command_sha256", "times_sha256", "environment_sha256")
    if (not _hex_id(commit, (40, 64))
            or not all(_hex_id(reference.get(k), (len(commit),)) for k in git[1:])
            or not all(_hex_id(reference.get(k), (64,)) for k in hashes)
            or not _digests(expected)):
        return None

    shares = {f"{i}/{total}" for i in range(1, total + 1)}
    reported, failed = [], []
    for piece in pieces:
        share, ran, labels = piece.get("share"), piece["ran"], piece.get("labels")
        if (piece.get("kind") != "piece" or not isinstance(share, str) or share not in shares
                or any(piece.get(k) != reference[k] for k in git + hashes)
                or piece.get("absent") != [] or piece.get("flaky") != []
                or not isinstance(labels, list) or len(labels) > 256
                or piece.get("outcome") != ("fail" if labels else "pass")
                or not _digests(ran) or not _digests(labels) or not set(ran).issuperset(labels)):
            return None
        shares.remove(share)
        reported.extend(ran)
        failed.extend(labels)

    # gate.unlike requires each label exactly once on both sides. expected is strictly sorted.
    if sorted(reported) != expected:
        return None
    seconds = _sum_seconds([p.get("seconds") for p in pieces])
    known = [p["box_cpu_seconds"] for p in pieces if p.get("box_cpu_seconds") is not None]
    cpu = _sum_seconds(known)
    if seconds is None or cpu is None:
        return None
    return dict(kind="split", reported=len(reported), labels=sorted(failed),
                outcome="fail" if failed else "pass", summed_seconds=seconds,
                box_cpu_seconds=cpu if len(known) == total else None)


def _identity(commit, name, token):
    # Opaque obligations (None) stay private to one commit; tokenized ones share only when
    # both action name and SHA-256 token match inside this window.
    return (name, None, commit) if token is None else (name, token)


def outstanding(window, passes):
    """Unpaid obligations in `window` given `passes`, or None if either input is invalid.

    `window` is a nonempty list of `(commit, required)` pairs in branch order, where every
    `commit` is a unique nonzero lowercase 40- or 64-character Git ID of consistent width and
    `required` is a nonempty dict mapping nonempty action names to either None (opaque,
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
            if not (isinstance(name, str) and name):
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


def carry(previous, observation, limit):
    """Keep the oldest unpaid revisions for one checkout, or return None on invalid input.

    A missing inspection or discarded revision makes the history permanently incomplete.
    A later pass settles a revision but cannot erase evidence that it once failed.
    """
    if type(limit) is not int or limit < 1:
        return None
    if previous is None:
        previous = {"unanswered": [], "failed": None, "incomplete": False}
    if not isinstance(previous, dict) or previous.keys() != {"unanswered", "failed", "incomplete"}:
        return None

    # Even paid failures and entries beyond the limit must agree on format and tree.
    widths = (40, 64)
    trees = {}

    def valid(pair):
        nonlocal widths
        if not isinstance(pair, list) or len(pair) != 2:
            return False
        commit, tree = pair
        if not _hex_id(commit, widths) or not _hex_id(tree, (len(commit),)):
            return False
        widths = (len(commit),)
        return trees.setdefault(commit, tree) == tree

    def unpaid(pairs):
        if not isinstance(pairs, list):
            return None
        result = {}
        for pair in pairs:
            if not valid(pair) or pair[0] in result:
                return None
            result[pair[0]] = pair
        return result

    owed = unpaid(previous["unanswered"])
    failed = previous["failed"]
    incomplete = previous["incomplete"]
    if owed is None or len(owed) > limit or not isinstance(incomplete, bool):
        return None
    if failed is not None and not valid(failed):
        return None

    if observation is None:
        incomplete = True
    else:
        if not isinstance(observation, dict):
            return None
        commit = observation.get("commit")
        inspected = [commit, observation.get("tree")]
        outcome = observation.get("outcome")
        batch = unpaid(observation.get("unanswered"))
        if batch is None or not valid(inspected) or outcome not in ("pass", "fail", "unknown"):
            return None
        if outcome == "pass":
            if commit in batch:
                return None
            owed.pop(commit, None)
        else:
            if not batch or next(reversed(batch)) != commit:
                return None
            if outcome == "fail" and failed is None:
                failed = inspected
        owed.update(batch)

    retained = islice(owed.values(), min(len(owed), limit))
    return {"unanswered": [pair.copy() for pair in retained],
            "failed": failed.copy() if failed is not None else None,
            "incomplete": incomplete or len(owed) > limit}
