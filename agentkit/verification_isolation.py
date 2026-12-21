"""Narrow one independently observed failure of selected tests, one probe at a time, to a pass
and that same failure on adjacent revisions of a first-parent interval.

Each step rebuilds the search from Git and the answers its caller kept, so the search can stop
after any answer and resume later. It runs, writes and dispatches nothing. A failure can recover
and come back between probes, so the pair it ends on is never the first regression, its cause,
a safe revision or leave to release.
"""

import hashlib
import json

from . import (gate, verification, verification_history, verification_result, verification_service,
               verification_trial)


def step(repo, before, tip, files, labels, replies):
    """{"check": commit} to run `files` on next, {"passed": commit, "failed": commit} once
    adjacent revisions answered a pass and the failure, or None.

    Probes go to before, then tip, then to the floor midpoint between the last pass and the last
    failure, over before and `verification_history.window(repo, before, tip,
    verification.MAX_PENDING)`. `replies` are the `verification_worker.selected` answers in that
    order. Each counts as `verification_trial._measurement` admits it, pinned to its commit, that
    commit's tree and the split-capable rule blob and command before and tip both store, as every
    probed commit must.
    Only before passing and tip failing with exactly `labels`, the nonempty sorted unique failed
    label digests, make the bracket. After that a pass moves the lower end and the same failure
    the upper. None for an invalid or empty window, invalid files or labels, a rule unreadable,
    unsplittable or other than before's, an answer that is unknown, fails other labels or is not
    admitted, or a reply too many. A git out of time raises gitcall.Stopped.
    """
    revisions = verification_history.window(repo, before, tip, verification.MAX_PENDING)
    request = verification_result.selected(files, [], [], [], [], None, False)
    if not (revisions and request and type(replies) is list and type(labels) is list and labels
            and all(type(h) is str and verification_service._SHA256.fullmatch(h) for h in labels)
            and labels == sorted(set(labels))):
        return None
    # The bracket needs both ends, so no probe is asked unless each stores the same split rule.
    rule, tip_rule = ((verification_history.subject(repo, commit) or ())[1:] for commit in (before, tip))
    if not (rule and rule == tip_rule and gate.names_shard(rule[1])):
        return None
    line = [before, *(commit for commit, _ in revisions)]
    low, high = 0, len(line) - 1
    for count in range(len(replies) + 1):
        if count > 1 and high - low == 1:
            return dict(passed=line[low], failed=line[high]) if count == len(replies) else None
        index = (low, high)[count] if count < 2 else (low + high) // 2
        subject = verification_history.subject(repo, line[index])
        if not subject or subject[1:] != rule:
            return None
        tree, rules, command = subject
        if count == len(replies):
            return dict(check=line[index])
        digest = hashlib.sha256(json.dumps([command], separators=(",", ":")).encode()).hexdigest()
        pinned = dict(kind="selected", asked=request["asked"], rules=rules, commit=line[index],
                      tree=tree, command_sha256=digest)
        answer = verification_trial._measurement(replies[count], pinned)
        if not answer or answer["outcome"] == "unknown" or answer["labels"] not in ([], labels):
            return None
        if answer["outcome"] == "pass":
            low = index
        else:
            high = index
        # Before failing or tip passing closes the bracket before it opens.
        if low == high:
            return None
