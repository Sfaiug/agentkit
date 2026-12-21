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
    # A reply naming its kind pays only as a whole run; one naming none predates kinds.
    pin = (*pin, ("kind", _SUITE)) if "kind" in reply else pin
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


def observe(repo, checkpoint, tip, previous, probe, owed=(), paid=(), *, targets=(), report=None, interrupted=None):
    """(observation, coverage) of tip's whole check over the revisions after checkpoint, carried
    from `previous` as `verification_coverage.carry` keeps it, or None.

    None before `probe` runs on invalid input, an unchanged window owing nothing new or a tip
    whose `verification_history.root` does not read. Back at report's commit, `probe` never
    runs: report's observation stands and coverage turns incomplete, owing the pairs in `owed`
    it neither owes nor credits. `probe(repo, tip)` runs only once
    `verification_history.subject` reads tip, and pays only as a whole run of that rule blob,
    command and tree. Unknown leaves any earlier pass intact. Without checkpoint's whole
    first-parent line to tip (checkpoint None at a cold start), tip is observed alone and
    coverage turns incomplete, keeping earlier debt and failure. Published pairs in `owed`
    precede the walk. All claims must agree, including retired and still credited pairs.
    """
    limit = verification.MAX_PENDING
    gap = verification_coverage.carry(previous, None, limit)
    if not (gap and isinstance(repo, (str, os.PathLike)) and callable(probe) and local_objects._oid(tip)
            and (checkpoint is None or local_objects._oid(checkpoint, len(tip)))):
        return None
    # Git can tell nothing new about the reported tip, so neither can a failing read send it to the worker.
    revisions = [] if checkpoint == tip else verification_history.window(repo, checkpoint, tip, limit)
    claims = [(report["commit"], report["tree"]), *report["passed"]] if report else []
    trees = {}
    for pairs in (claims, owed, paid, revisions or [], gap["unanswered"], [gap["failed"]] if gap["failed"] else []):
        if not _pairs(pairs, len(tip)) or any(trees.setdefault(c, t) != t for c, t in pairs):
            return None
    if revisions == []:
        # Back at the reported tip its answer stands, so only what was published meanwhile is owed, once.
        observation = report and report["commit"] == tip and dict({key: report[key] for key in _OBSERVED}, unanswered=[])
        pairs = [list(pair) for pair in _unpaid(observation, owed, paid).items()] if observation else []
        later = [pair for pair in pairs if pair not in gap["unanswered"]]
        if not later:
            return None
    tree, rules, digest = _binding(repo, tip)
    if tree is None or trees.setdefault(tip, tree) != tree:
        return None
    walked = {tip} if revisions is None else {checkpoint, *(c for c, _ in revisions)}
    if revisions is None:
        revisions, previous = [(tip, tree)], gap
    # A checkpoint alone names no tree. Every tree claimed on the walk must be readable.
    commits = list(trees) + ([interrupted] if interrupted else [])
    known = verification_history.recorded(repo, len(tip), list(targets), commits)
    if known is None or not walked.intersection(trees).issubset(known) or any(trees.get(c, t) != t for c, t in known.items()):
        return None
    if report:
        # A previous commit may have returned since recorded().
        root, _, past_digest = _binding(repo, report["commit"])
        if root not in (None, report["tree"]) or past_digest and report["command_sha256"] not in (None, past_digest):
            return None
    if not revisions:
        return dict(observation, unanswered=pairs), _owe(gap, later, limit)
    observation = _account(repo, revisions, probe if digest else lambda *_: None,
                           (("tree", tree), ("kind", _SUITE), ("rules", rules), ("command_sha256", digest)))
    if observation is None:
        return None
    unpaid = _unpaid(observation, owed, paid, [(interrupted, known[interrupted])] if interrupted in known else [])
    # carry ends a batch at the observed tip, which may have been published before a sibling.
    pairs = [list(pair) for pair in unpaid.items()]
    cut = list(unpaid).index(tip) + 1 if tip in unpaid else len(pairs)
    outcome = observation["outcome"] if tip in unpaid else "pass"
    batch = dict(observation, outcome=outcome, unanswered=pairs[:cut])
    coverage = verification_coverage.carry(gap if interrupted else previous, batch, limit)
    return dict(observation, unanswered=pairs), _owe(coverage, pairs[cut:], limit)


def _unpaid(observation, owed, paid, also=()):
    """{commit: tree} of owed, also and observation's unanswered, less its paid commit and exact
    passes. Only published owed decides the passes storage keeps, so only it may settle the tip."""
    tip = observation["commit"]
    settled = {c for c, _ in paid if c != tip}
    if observation["outcome"] == "pass" or tip in dict(_passes(paid, observation, owed)):
        settled.add(tip)
    return {c: t for c, t in [*owed, *also, *observation["unanswered"]] if c not in settled}


def _owe(coverage, pairs, limit):
    """coverage also owing pairs, in order, as one unknown observation of the last."""
    if not pairs:
        return coverage
    last, root = pairs[-1]
    return verification_coverage.carry(coverage, dict(commit=last, tree=root, outcome="unknown", unanswered=pairs), limit)


def _binding(repo, commit):
    pinned = verification_history.subject(repo, commit)
    if pinned is None:
        return verification_history.root(repo, commit), None, None
    tree, rules, command = pinned
    return tree, rules, hashlib.sha256(json.dumps([command], separators=(",", ":")).encode()).hexdigest()


def visit(path, row, prior, slot, *, check):
    """Observe a published default with at most one check(path, commit, target, slot)."""
    if type(row) is not dict or not callable(check):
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
    checkpoint = report["commit"] if report and report["target"] == target else None
    passed = _passes(report["passed"], report) if checkpoint and prior["target"] == target else []
    targets = [target, *(part["target"] for part in (prior, report) if part)]
    interrupted = prior["tip"] if prior and not prior["completed"] else None
    if interrupted and checkpoint == tip:
        checkpoint = None
    replies = []
    def probe(repo, commit):
        replies.append(check(repo, commit, target, slot))
        return replies[0]

    observed = observe(path, checkpoint, tip, report and report["coverage"], probe, pending, passed,
                       targets=targets, report=report, interrupted=interrupted)
    if observed is None:
        return None
    if checkpoint == tip and report["invoked"]:  # No new check: the reported one and its costs stand.
        replies.append(report)
    result = _report(target, *observed, replies, passed, pending)
    # Over the byte bound older passes go first, as forgetting one costs at most a check, then the
    # newest debt, leaving history incomplete. Tip's own entry stays, as its replay must agree.
    coverage = result["coverage"]
    spare = [pair for pair in [*result["passed"], *reversed(coverage["unanswered"])] if pair[0] != tip]
    while not verification._report(result) and spare:
        pair = spare.pop(0)
        if pair in result["passed"]:
            result["passed"].remove(pair)
        else:
            coverage["unanswered"].remove(pair)
            coverage["incomplete"] = True
    # Count bounds may already have cut tip's own entry, and a report its next visit refuses would
    # block every later one: such a result is not kept.
    return result if _reported(result, len(tip)) else None


def _passes(paid, observation, pending=None):
    """Only a whole answer can replace an earlier pass. Retire unlisted passes first on storage."""
    pair = [observation["commit"], observation["tree"]]
    passed = [p for p in paid if p[0] != pair[0] or observation["outcome"] == "unknown"]
    if observation["outcome"] == "pass":
        passed.append(pair)
    if pending is not None:
        published = set(map(tuple, pending))
        while len(passed) > verification.MAX_PENDING:
            passed.remove(next((p for p in passed if tuple(p) not in published), passed[0]))
    return passed


def _report(target, observation, coverage, replies, passed, pending):
    passed = _passes(passed, observation, pending)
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
    credit = outcome == "unknown" and type(passed) is list and [commit, tree] in passed
    again, limit = {"commit": commit, "tree": tree, "outcome": "pass" if credit else outcome,
                    "unanswered": [] if credit or outcome == "pass" else [[commit, tree]]}, verification.MAX_PENDING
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
