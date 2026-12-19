"""One synchronous shadow-service batch inspection over a bounded Git window.

Reads the first-parent window once, runs the caller's probe on the newest commit only, and
records unpaid revisions through `verification_coverage.outstanding`. A pass observes only
that bounded window: it never authorizes release or certifies history before `checkpoint`.
"""

import hashlib
import json
import math
import re

from . import verification, verification_coverage, verification_history

_SHA256 = re.compile(r"[0-9a-f]{64}")
_SUITE = "whole"


def _usable(reply, pin):
    if type(reply) is not dict:
        return None
    outcome, digest, seconds = reply.get("outcome"), reply.get("command_sha256"), reply.get("seconds")
    # `pin` is (key, value) pairs, so a key pinned to two values admits no reply.
    if (all(type(reply.get(key)) is str and reply.get(key) == value for key, value in pin)
            and type(outcome) is str and outcome in ("pass", "fail")
            and type(digest) is str and _SHA256.fullmatch(digest) is not None
            and type(seconds) in (int, float) and 0 <= seconds < math.inf):
        return outcome, digest, seconds
    return None


def inspect(repo, checkpoint, tip, limit, probe):
    """Inspect the newest commit in `window(repo, checkpoint, tip, limit)` via `probe(repo, commit)`.

    Returns None without calling `probe` when the window is incomplete, unusable or empty.
    Otherwise calls `probe` once on the newest commit, binds the result to that original
    window, and returns `{commit, tree, outcome, command_sha256, seconds, unanswered}`.
    """
    revisions = verification_history.window(repo, checkpoint, tip, limit)
    return _account(repo, revisions, probe) if revisions else None


def observe(repo, checkpoint, tip, previous, probe):
    """(observation, coverage) of tip's whole check over the revisions after checkpoint, carried
    from `previous` as `verification_coverage.carry` keeps it, or None.

    None before `probe` runs on invalid `previous`, an unchanged window or an unreadable tip.
    `probe(repo, tip)` runs only once `verification_history.subject` reads tip, and pays only
    as a whole run of that rule blob, command and tree; otherwise tip stays unknown and unanswered.
    Without checkpoint's whole first-parent line to tip (checkpoint None at a cold start), tip
    is observed alone and coverage turns incomplete, keeping earlier debt and failure.
    """
    limit = verification.MAX_PENDING
    gap = verification_coverage.carry(previous, None, limit)
    if gap is None:
        return None
    revisions = verification_history.window(repo, checkpoint, tip, limit)
    if revisions == []:
        return None
    pinned = verification_history.subject(repo, tip)
    if revisions is None:
        if pinned is None:
            return None
        revisions, previous = [(tip, pinned[0])], gap
    # Carried as if nothing were paid, a `previous` at odds with Git (another ID width, another
    # tree for one commit) refuses before the worker runs; a reply only pays part of that.
    unknown = _account(repo, revisions, None)
    if not (unknown and verification_coverage.carry(previous, unknown, limit)):
        return None
    observation = unknown
    if pinned:
        tree, rules, command = pinned
        digest = hashlib.sha256(json.dumps([command], separators=(",", ":")).encode()).hexdigest()
        observation = _account(repo, revisions, probe, (("tree", tree), ("kind", _SUITE),
                                                        ("rules", rules), ("command_sha256", digest)))
    return observation, verification_coverage.carry(previous, observation, limit)


def _account(repo, revisions, probe, pin=()):
    """inspect's observation of `revisions`, spending `probe` (if any) once on the newest."""
    # Validate the window with the coverage ledger before spending the caller's probe; opaque
    # per-commit obligations keep earlier revisions unpaid even when trees match.
    obligations = [(commit, {_SUITE: None}) for commit, _ in revisions]
    all_owed = verification_coverage.outstanding(obligations, {})
    if all_owed is None:
        return None
    newest, tree = revisions[-1]
    reply = probe(repo, newest) if probe else None
    accepted = _usable(reply, (("commit", newest), ("tree", tree), *pin))
    outcome, digest, seconds = accepted if accepted is not None else ("unknown", None, None)
    owed = (verification_coverage.outstanding(obligations, {newest: (_SUITE,)})
            if outcome == "pass" else all_owed)
    if owed is None:
        return None
    trees = dict(revisions)
    return {"commit": newest, "tree": tree, "outcome": outcome, "command_sha256": digest,
            "seconds": seconds, "unanswered": [[commit, trees[commit]] for commit, _ in owed]}
