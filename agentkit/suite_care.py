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
    seat = transitions.run_kind(state) == "seat PR"
    pr = transitions.pr_key(state.get("review_pr"))
    return (state.get("state") == "pass" and state.get("merged") is True
            and state.get("own_pr", False) is seat
            and (pr is not None and all(transitions.pr_key(url) == pr for url in _kept(state, "pr"))
                 if seat else state.get("review_pr") is None)
            and all(state.get(flag, False) is False for flag in (
                "scratch", "no_merge", "merge_failed", "on_target", "delivery_conflict",
                "checks_only", "review_stale"))
            # ak's or a suite's own launch, or a run that still owes a review
            and not _kept(state, *transitions.OWN_LAUNCHES, "notify_sink", "review_pending")
            and bool(record.text(state, "repo")) and not history.sandbox(state["repo"]))


def _judged(state, review):
    """A named reviewer's own verdict.  `review_pass` compares these fields with the run's, but
    takes False for an exit of 0 and a list for a name, lets a model the config no longer holds
    be of two providers, and passes a run that had no review."""
    reviewer, lab = review.get("reviewer"), review.get("reviewer_provider")
    reviewers = state.get("reviewers")
    if reviewers is None:
        reviewers = [reviewer]
    if not isinstance(reviewers, list) or reviewer not in reviewers:
        return False
    # no executor on a seat's PR that no fixer touched, which `review_pass` holds to that
    names = [*reviewers, lab, *_kept(review, "executor", "executor_provider")]
    if state.get("own_pr"):
        # the older name speaks only for a record without today's: None there is a launch from none
        names += [state.get("own_orchestrator"),
                  state.get("launched_session", state.get("session"))]
    return (all(isinstance(name, str) and name.strip() for name in names)
            and (review.get("executor") != reviewer or review.get("executor_provider") == lab)
            and type(review.get("returncode")) is int
            and review.get("no_review", False) is False and review.get("overridden") is None
            and not record.no_review(state)
            # unreadable, it would pass for a run that had a review
            and (state.get("policy") is None or "review_rounds" in record.kept_policy(state)))


def _one_change(state, review, final):
    """The commit delivered is the one reviewed and checked last, its tree the one the suite ran
    on.  The commit the reviewer read may be another, from before a rebase, but only one: a fix
    made at landing is reviewed again, which leaves two.  `rebased_from` may be any step between."""
    pins = [_shared(state.get("delivery_sha"), review.get("head_sha"), final.get("sha")),
            _shared(review.get("tree_sha"), final.get("tree_sha"), final.get("tested")),
            _shared(state.get("reviewed_sha"), review.get("passed_head_sha"),
                    *_kept(state, "delta_from")),
            _shared(*_kept(state, *record.MERGE_SHA)),
            *map(_shared, _kept(review, "rebased_from"))]
    return (final.get("outcome") == "passed" and final.get("where") == "landing"
            and bool(record.text(final, "suite"))
            # what failed; or landed over the target's own red tests, or by an older ak on its
            # quick checks alone
            and not _kept(final, "line", "log", "over", "looks")
            and all(pins) and len({len(pin) for pin in pins}) == 1)


def _kept(fields, *names):
    """What `fields` holds under `names`, whatever it is."""
    return [fields[name] for name in names if fields.get(name) is not None]


def _shared(first=None, *others):
    """The one full Git id all of these are, or None."""
    return first if (isinstance(first, str) and _ID.fullmatch(first)
                     and all(other == first for other in others)) else None
