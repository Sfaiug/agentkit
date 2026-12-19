"""One synchronous shadow-service batch inspection over a bounded Git window.

Reads the first-parent window once, runs the caller's probe on the newest commit only, and
records unpaid revisions through `verification_coverage.outstanding`. A pass observes only
that bounded window: it never authorizes release or certifies history before `checkpoint`.
"""

import math
import re

from . import verification_coverage, verification_history

_SHA256 = re.compile(r"[0-9a-f]{64}")
_SUITE = "whole"


def _usable(reply, commit, tree):
    if type(reply) is not dict:
        return None
    outcome, digest, seconds = reply.get("outcome"), reply.get("command_sha256"), reply.get("seconds")
    if (type(reply.get("commit")) is str and reply.get("commit") == commit
            and type(reply.get("tree")) is str and reply.get("tree") == tree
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
    if not revisions:
        return None
    # Validate the window with the coverage ledger before spending the caller's probe; opaque
    # per-commit obligations keep earlier revisions unpaid even when trees match.
    obligations = [(commit, {_SUITE: None}) for commit, _ in revisions]
    all_owed = verification_coverage.outstanding(obligations, {})
    if all_owed is None:
        return None
    newest, tree = revisions[-1]
    accepted = _usable(probe(repo, newest), newest, tree)
    outcome, digest, seconds = accepted if accepted is not None else ("unknown", None, None)
    owed = (verification_coverage.outstanding(obligations, {newest: (_SUITE,)})
            if outcome == "pass" else all_owed)
    if owed is None:
        return None
    trees = dict(revisions)
    return {"commit": newest, "tree": tree, "outcome": outcome, "command_sha256": digest,
            "seconds": seconds, "unanswered": [[commit, trees[commit]] for commit, _ in owed]}
