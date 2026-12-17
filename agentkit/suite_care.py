"""Whether one run's record can seed test maintenance: a change that passed its review and
merged on a suite that ran on the very tree delivered."""

import re

from . import history, record, transitions

_ID = re.compile(r"(?!0+$)(?:[0-9a-f]{40}|[0-9a-f]{64})")


def reviewed(state, cfg):
    """Whether `state`, one run's record, proves an ordinary merge of a task or of a seat's own
    PR.  Read from the record alone: whose project it is, whether the merge is still on the
    target and live, and what a maintenance run may cost are the caller's to ask."""
    if not isinstance(state, dict):
        return False
    review, final = state.get("review"), state.get("final_check")
    return (isinstance(review, dict) and isinstance(final, dict)
            and _ordinary(state) and _judged(state, review)
            and transitions.review_pass(state, cfg, ended=True)
            and _one_change(state, review, final))


def _ordinary(state):
    """A merge made for its own sake, by the road every change takes."""
    seat = state.get("review_pr") is not None
    return (state.get("state") == "pass" and state.get("merged") is True
            and transitions.run_kind(state) == ("seat PR" if seat else "task")
            and state.get("own_pr", False) is seat
            and all(state.get(flag, False) is False for flag in (
                "scratch", "no_merge", "merge_failed", "on_target", "delivery_conflict"))
            and state.get("notify_sink") is None
            and bool(record.text(state, "repo")) and not history.sandbox(state["repo"]))


def _judged(state, review):
    """A named reviewer's own verdict.  `review_pass` compares these fields with the run's, but
    takes False for an exit of 0 and a list for a name, and a run without review passes it."""
    names = [review.get("reviewer"), review.get("reviewer_provider")]
    names += [review[key] for key in ("executor", "executor_provider")
              if review.get(key) is not None]       # None on a seat's PR that no fixer touched
    if state.get("own_pr"):
        names.append(state.get("own_orchestrator"))
    reviewers = state.get("reviewers")
    return (all(isinstance(name, str) and name.strip() for name in names)
            and type(review.get("returncode")) is int
            and review.get("no_review", False) is False and review.get("overridden") is None
            and not record.no_review(state) and state.get("checks_only", False) is False
            # unreadable, either would pass for a run that had a review
            and (state.get("policy") is None or "review_rounds" in record.kept_policy(state))
            and (reviewers is None
                 or isinstance(reviewers, list) and review["reviewer"] in reviewers))


def _one_change(state, review, final):
    """The commit delivered is the one reviewed and checked last, its tree the one the suite ran
    on.  The commit the reviewer read may be another, from before a rebase, but only one: a fix
    made at landing is reviewed again, which leaves two."""
    pins = [_shared(state.get("delivery_sha"), review.get("head_sha"), final.get("sha")),
            _shared(review.get("tree_sha"), final.get("tree_sha"), final.get("tested")),
            _shared(state.get("reviewed_sha"), review.get("passed_head_sha")),
            _shared(state.get("merge_sha"))]
    return (final.get("outcome") == "passed" and final.get("where") == "landing"
            and bool(record.text(final, "suite"))
            # landed over the target's own red tests, or by an older ak on its quick checks alone
            and final.get("over") is None and final.get("looks") is None
            and all(pins) and len({len(pin) for pin in pins}) == 1)


def _shared(*ids):
    """The one full Git id all of `ids` are, or None."""
    first = ids[0]
    return first if (isinstance(first, str) and _ID.fullmatch(first)
                     and all(other == first for other in ids)) else None
