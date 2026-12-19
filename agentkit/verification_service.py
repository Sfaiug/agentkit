"""One synchronous shadow-service batch inspection over a bounded Git window.

Reads the first-parent window once, runs the caller's probe on the newest commit only, and
records unpaid revisions through `verification_coverage.outstanding`. A pass observes only
that bounded window: it never authorizes release or certifies history before `checkpoint`.
"""

import hashlib
import json
import math
import os
import re

from . import (gate, landing_history, local_objects, verification, verification_coverage,
               verification_history)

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

    None before `probe` runs on invalid input, an unchanged window or a tip whose
    `verification_history.root` does not read. `probe(repo, tip)` runs only once
    `verification_history.subject` reads tip, and pays only as a whole run of that rule blob,
    command and tree; otherwise tip stays unknown and unanswered. Without checkpoint's whole
    first-parent line to tip (checkpoint None at a cold start), tip is observed alone and
    coverage turns incomplete, keeping earlier debt and failure.
    """
    limit = verification.MAX_PENDING
    gap = verification_coverage.carry(previous, None, limit)
    if not (gap and isinstance(repo, (str, os.PathLike)) and callable(probe) and local_objects._oid(tip)
            and (checkpoint is None or local_objects._oid(checkpoint, len(tip)))):
        return None
    revisions = verification_history.window(repo, checkpoint, tip, limit)
    if revisions == []:
        return None
    pinned = verification_history.subject(repo, tip)
    tree = pinned[0] if pinned else verification_history.root(repo, tip)
    if tree is None:
        return None
    if revisions is None:
        revisions, previous = [(tip, tree)], gap
    # Carried as if nothing were paid, a `previous` at odds with Git (another ID width, another
    # tree for one commit) refuses before the worker runs; a reply only pays part of that.
    observation = _account(repo, revisions, lambda _repo, _commit: None)
    if not (observation and verification_coverage.carry(previous, observation, limit)):
        return None
    if pinned:
        _, rules, command = pinned
        digest = hashlib.sha256(json.dumps([command], separators=(",", ":")).encode()).hexdigest()
        observation = _account(repo, revisions, probe, (("tree", tree), ("kind", _SUITE),
                                                        ("rules", rules), ("command_sha256", digest)))
    return observation, verification_coverage.carry(previous, observation, limit)


def integrated(repo, base, head, line, tree, seal):
    """`verification_history.subject(repo, head)` of integrated commit head, owning tree, when
    target commit base holds the same AGENTS.md blob and one `tests:` command `gate.names_shard`
    splits, and seal is exactly `landing_history._shadow_payload` of line, tree and head with
    base's root tree and that one command; else None.

    Only commits' own objects are read, never the checkout's files, so an advanced branch is
    never compared. The seal names trees and a command digest, never who sealed it or what a
    runner received. A git out of time raises gitcall.Stopped.
    """
    try:
        # Resolved once, so base and head are read from one repository. A locator that fails
        # here is declined as subject declines a checkout it cannot read.
        repo = os.fspath(repo)
    except (TypeError, OSError, ValueError):
        return None
    pinned = isinstance(repo, str) and verification_history.subject(repo, head)
    origin = pinned and pinned[0] == tree and verification_history.subject(repo, base)
    if not (origin and origin[1:] == pinned[1:] and gate.names_shard(pinned[2])):
        return None
    sealed = landing_history._shadow_payload(line, tree, head, (origin[0], tree, (pinned[2],)))
    return pinned if type(seal) is str and seal == sealed else None


def _account(repo, revisions, probe, pin=()):
    """inspect's observation of `revisions`, spending `probe` once on the newest."""
    # Validate the window with the coverage ledger before spending the caller's probe; opaque
    # per-commit obligations keep earlier revisions unpaid even when trees match.
    obligations = [(commit, {_SUITE: None}) for commit, _ in revisions]
    all_owed = verification_coverage.outstanding(obligations, {})
    if all_owed is None:
        return None
    newest, tree = revisions[-1]
    accepted = _usable(probe(repo, newest), (("commit", newest), ("tree", tree), *pin))
    outcome, digest, seconds = accepted if accepted is not None else ("unknown", None, None)
    owed = (verification_coverage.outstanding(obligations, {newest: (_SUITE,)})
            if outcome == "pass" else all_owed)
    if owed is None:
        return None
    trees = dict(revisions)
    return {"commit": newest, "tree": tree, "outcome": outcome, "command_sha256": digest,
            "seconds": seconds, "unanswered": [[commit, trees[commit]] for commit, _ in owed]}
