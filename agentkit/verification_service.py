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
_OBSERVED = ("commit", "tree", "command_sha256", "seconds", "outcome")
_COSTS = ("box_cpu_seconds", "peak_mb")


def _amount(value):
    return type(value) in (int, float) and 0 <= value < math.inf


def _pairs(value, width):
    return type(value) in (list, tuple) and all(type(pair) in (list, tuple) and len(pair) == 2 and all(
        local_objects._oid(oid, width) for oid in pair) for pair in value)


def _usable(reply, pin):
    if type(reply) is not dict:
        return None
    outcome, digest, seconds = reply.get("outcome"), reply.get("command_sha256"), reply.get("seconds")
    # `pin` is (key, value) pairs, so a key pinned to two values admits no reply.
    if (all(type(reply.get(key)) is str and reply.get(key) == value for key, value in pin)
            and type(outcome) is str and outcome in ("pass", "fail")
            and type(digest) is str and _SHA256.fullmatch(digest) is not None
            and _amount(seconds)):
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


def observe(repo, checkpoint, tip, previous, probe, owed=(), paid=(), claims=()):
    """(observation, coverage) of tip's whole check over the revisions after checkpoint, carried
    from `previous` as `verification_coverage.carry` keeps it, or None.

    None before `probe` runs on invalid input, an unchanged window or a tip whose
    `verification_history.root` does not read. `probe(repo, tip)` runs only once
    `verification_history.subject` reads tip, and pays only as a whole run of that rule blob,
    command and tree; otherwise tip stays unknown and unanswered. Without checkpoint's whole
    first-parent line to tip (checkpoint None at a cold start), tip is observed alone and
    coverage turns incomplete, keeping earlier debt and failure. Published pairs in `owed`
    precede the walk. All claims must agree, including retired and still credited pairs.
    """
    limit = verification.MAX_PENDING
    gap = verification_coverage.carry(previous, None, limit)
    if not (gap and isinstance(repo, (str, os.PathLike)) and callable(probe) and local_objects._oid(tip)
            and (checkpoint is None or local_objects._oid(checkpoint, len(tip)))):
        return None
    revisions = verification_history.window(repo, checkpoint, tip, limit)
    if revisions == []:
        return None
    bound = _binding(repo, tip)
    if bound is None:
        return None
    tree, rules, digest = bound
    if revisions is None:
        revisions, previous = [(tip, tree)], gap
    # Git may have regained a missing object since recorded(). Compare before spending any credit.
    trees = {tip: tree}
    for pairs in (claims, owed, paid, revisions, gap["unanswered"], [gap["failed"]] if gap["failed"] else []):
        if not _pairs(pairs, len(tip)) or any(trees.setdefault(c, t) != t for c, t in pairs):
            return None
    observation = _account(repo, revisions, probe if digest else lambda *_: None,
                           (("tree", tree), ("kind", _SUITE), ("rules", rules), ("command_sha256", digest)))
    if observation is None:
        return None
    settled = {commit for commit, _ in paid if commit != tip}
    if observation["outcome"] == "pass":
        settled.add(tip)
    unpaid = {c: t for c, t in [*owed, *observation["unanswered"]] if c not in settled}
    # carry ends a batch at the observed tip, which may have been published before a sibling.
    pairs = [list(pair) for pair in unpaid.items()]
    cut = list(unpaid).index(tip) + 1 if tip in unpaid else len(pairs)
    coverage = verification_coverage.carry(previous, dict(observation, unanswered=pairs[:cut]), limit)
    if pairs[cut:]:
        last, root = pairs[-1]
        later = dict(commit=last, tree=root, outcome="unknown", unanswered=pairs[cut:])
        coverage = verification_coverage.carry(coverage, later, limit)
    return dict(observation, unanswered=pairs), coverage


def _binding(repo, commit):
    """(root tree, AGENTS.md blob, command digest) a whole check of commit binds, blob and digest
    None when commit declares none, or None when Git cannot read commit's root."""
    pinned = verification_history.subject(repo, commit)
    if pinned is None:
        tree = verification_history.root(repo, commit)
        return tree and (tree, None, None)
    tree, rules, command = pinned
    digest = hashlib.sha256(json.dumps([command], separators=(",", ":")).encode()).hexdigest()
    return tree, rules, digest


def visit(path, row, prior, slot, *, check):
    """Observe a published default with at most one check(path, commit, target, slot).
    Carry the last report across unfinished attempts. Only a continuous target keeps credit.
    Return None on inconsistent evidence, no observation, or a report the ledger cannot hold.
    """
    if type(row) is not dict or not callable(check) or not isinstance(path, (str, os.PathLike)):
        return None
    target, tip, pending = map(row.get, ("target", "tip", "pending"))
    if not (local_objects._oid(tip) and _pairs(pending, len(tip))
            and verification._positive(row.get("noticed")) and type(row.get("incomplete")) is bool):
        return None
    report = prior.get("report") if type(prior) is dict else None
    if prior is not None and not (
            type(prior) is dict and prior.keys() == {"target", "tip", "completed", "report"}
            and local_objects._oid(prior["tip"], len(tip))
            and (report is None or _reported(report, len(tip)))
            # A finished attempt reported its own tip; an unfinished one kept the report before it.
            and (prior["completed"] is False or prior["completed"] is True and report is not None
                 and [report["target"], report["commit"]] == [prior["target"], prior["tip"]])):
        return None
    previous, checkpoint, claims, passed = None, None, [], []
    if report is not None:
        previous, mine = report["coverage"], [report["commit"], report["tree"]]
        claims = [mine, *report["passed"], *previous["unanswered"], *filter(None, [previous["failed"]])]
        # Today's access to the rule cannot tell us whether the worker ran then.
        bound = _binding(path, mine[0])
        if bound and (bound[0] != mine[1] or bound[2] and report["command_sha256"] not in (None, bound[2])):
            return None
        if report["target"] == target:
            checkpoint = mine[0]
            if prior["target"] == target:
                passed = report["passed"].copy()
                if report["outcome"] == "pass" and mine not in passed:
                    passed.append(mine)
    targets = [target, *(part["target"] for part in (prior, report) if part)]
    commits = [tip, *(commit for commit, _ in [*claims, *pending])]
    if prior:
        commits.append(prior["tip"])
    known = verification_history.recorded(path, len(tip), targets, commits)
    if known is None:
        return None
    owed = list(pending)
    if prior and not prior["completed"]:
        previous = verification_coverage.carry(previous, None, verification.MAX_PENDING)
        if checkpoint == tip:
            checkpoint = None
        if prior["tip"] in known:
            owed.append([prior["tip"], known[prior["tip"]]])
    replies = []
    def probe(repo, commit):
        replies.append(check(repo, commit, target, slot))
        return replies[0]

    observed = observe(path, checkpoint, tip, previous, probe, owed, passed, [*claims, *known.items()])
    if observed is None:
        return None
    result = _report(target, *observed, replies, passed, pending)
    return result if verification._report(result) else None


def _report(target, observation, coverage, replies, passed, pending):
    pair = [observation["commit"], observation["tree"]]
    passed = [other for other in passed if other != pair]
    if observation["outcome"] == "pass":
        passed.append(pair)
    # Retire unlisted passes first. The report itself also proves its own pass.
    published = set(map(tuple, pending))
    while len(passed) > verification.MAX_PENDING:
        passed.remove(next((p for p in passed if tuple(p) not in published), passed[0]))
    report = {"v": 1, "target": target, **{key: observation.get(key) for key in _OBSERVED},
              "coverage": coverage, "invoked": bool(replies), "passed": passed}
    if replies and type(replies[0]) is dict:
        report.update((key, replies[0][key]) for key in _COSTS if _amount(replies[0].get(key)))
    return report


def _reported(report, width):
    """Replaying the observation must leave both coverage and credits unchanged."""
    if not verification._report(report):
        return False
    commit, tree, outcome, coverage, invoked, passed = map(
        report.get, ("commit", "tree", "outcome", "coverage", "invoked", "passed"))
    again, limit = {"commit": commit, "tree": tree, "outcome": outcome,
                    "unanswered": [] if outcome == "pass" else [[commit, tree]]}, verification.MAX_PENDING
    return (type(report.get("v")) is int and local_objects._oid(commit, width)
            and type(coverage) is dict and type(passed) is list and len(passed) <= limit
            and type(invoked) is bool and (invoked or outcome == "unknown")
            and verification_coverage.carry(coverage, again, limit) == coverage
            and verification_coverage.carry(dict(coverage, unanswered=[*passed, *coverage["unanswered"]]),
                                            again, 2 * limit) is not None
            and report == _report(report.get("target"), report, coverage, [report] if invoked else [], passed, passed)
            and ((_usable(report, ()) or ("unknown", None, None))
                 == (outcome, report["command_sha256"], report["seconds"])))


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
