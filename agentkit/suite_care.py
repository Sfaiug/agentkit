"""Whether one run's record can seed test maintenance: a change that passed its review and
merged on a suite that ran on the very tree delivered."""

from contextlib import closing
import json
from pathlib import Path
import re

from . import (batch_replay, care_claim, care_release, deliver, delivery_latency, history,
               landing_history, record, suite_maintenance, transitions)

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


def candidate(state, cfg, now):
    """Choose from this delivery's landing line. A caller must still check the remote, current
    tip, permissions and prior requests before launching maintenance."""
    return nominate(state, cfg, now, line=None, repository=None)


def _landing(db, state, line):
    lines = (line,)
    if line is None:
        origin, target = record.text(state, "delivery_origin"), record.text(state, "target")
        if not origin or not target:
            return None
        # Deliver joins origin/<branch>. Try the recorded spelling only if that line has no decision.
        upstream = "origin/" + target.removeprefix("origin/")
        lines = (deliver.merge_lock_path(origin, name).name for name in dict.fromkeys((upstream, target)))
    for name in lines:
        if row := care_claim.ticket(db, name):
            return row, dict(zip(care_claim._TICKET, row, strict=True))


def _checked(db, state, now, line=None, repository=None):
    if not (found := _landing(db, state, line)):
        return None
    row, ticket = found
    if (ticket["decision"] != "check" or ticket["outcome"] != "pass"
            or ticket["run_id"] != state["run_id"] or not _live(db, state, now, ticket)):
        return None
    if repository is None:
        raw = ticket["maintenance"]
        repository = (type(raw) is str
                      and json.loads(raw, object_pairs_hook=landing_history._unique)["repository_id"])
        if not landing_history._suite(ticket["line"], repository, state["final_check"]["suite"], 0, now):
            return None
    return row, ticket, repository


def nominate(state, cfg, now, line, repository, asked=()):
    """The measured choice at the latest clean close for its last member, verified live.
    With neither line nor repository supplied, read both in the same snapshot as the proof."""
    try:
        if (line is None) != (repository is None) or not reviewed(state, cfg):
            return None
        with closing(history._connect(readonly=True)) as db:
            db.executescript("PRAGMA busy_timeout=0; BEGIN")
            if found := _checked(db, state, now, line, repository):
                _, ticket, repository = found
                final = state["final_check"]
                return suite_maintenance.offer(db, ticket["line"], repository, final["suite"],
                                               final["tree_sha"], now, state["run_id"], asked)
    except record.StopRequested:
        raise
    except Exception:   # An uncertain observation cannot justify maintenance.
        return None


def proposal(state, cfg, now):
    """(row, repository, choice, prior) fit for `care_claim.reserve`, or None.
    For a caller holding `watch.state_lock`; classifies any holder outside a transaction."""
    try:
        if not reviewed(state, cfg):
            return None
        with closing(history._connect(readonly=True)) as db:
            db.executescript("PRAGMA busy_timeout=0; BEGIN")
            if not (found := _checked(db, state, now)):
                return None
            row, ticket, repository = found
            prior = None
            if holder := care_claim.holder(db, repository):
                _, key, child = holder
                if (type(key) is not str or type(child) is not str
                        or care_claim.availability(db, row[0], repository, True) is None):
                    return None
                db.rollback()
                decision = care_release.classify(db, key, child, now)
                if type(decision) is not str or decision not in ("unused", "complete"):
                    return None
                prior = key, child, decision
                db.execute("BEGIN")
                if (not (rechecked := _checked(db, state, now)) or rechecked[0] != row
                        or care_claim.holder(db, repository) != holder):
                    return None
            taken = care_claim.availability(db, row[0], repository, bool(prior and prior[2] == "unused"))
            final = state["final_check"]
            if taken is not None and (choice := suite_maintenance.offer(
                    db, ticket["line"], repository, final["suite"], final["tree_sha"],
                    now, state["run_id"], taken=taken)):
                return row, repository, choice, prior
    except record.StopRequested:
        raise
    except Exception:   # An uncertain observation cannot justify maintenance.
        return None


def _live(db, state, now, ticket):
    start, finish, live = state["started_at"], state["finished_at"], state["live_at"]
    health, failures = state.get("health"), state.get("health_failures", 0)
    repo = Path(state["repo"])
    if not (batch_replay._in_order(start, ticket["started_at"], ticket["finished_at"], finish, live, now)
            and (health is None or isinstance(health, dict) and list(health) == ["command"]
                 and record.text(health, "command"))
            and type(failures) is int and not failures
            and (record.text(state, "deployed") and state.get("deployed_passed") is True
                 if state.get("deployed") is not None else "deployed_passed" not in state)
            and repo.is_absolute() and repo.name and "\0" not in state["repo"]):
        return False
    receipt = dict(start=start, finish=finish, live=live, now=now, run=record.text(state, "run_id"),
                   repo=repo.name, kind=transitions.run_kind(state), merge=record.merge_sha(state),
                   deployed=state.get("deployed"))
    # A misbuilt index reads and filters other runs (a Column step).
    for table, index in (("runs", "sqlite_autoindex_runs_1"), ("checks", "checks_run_id")):
        if any(step[1] == "Column" for step in db.execute(
                f"EXPLAIN SELECT rowid FROM {table} INDEXED BY {index} WHERE run_id = :run", receipt)):
            return False
    proven = delivery_latency.proven(db)
    if not proven or not db.execute(
            "SELECT 1 FROM runs AS attempts INDEXED BY sqlite_autoindex_runs_1 "
            "WHERE run_id = :run AND repo = :repo AND kind = :kind AND verdict = 'PASS' "
            "AND no_review IS 0 AND broke_after_merge IS '' AND finished_at = :finish "
            # a queued run's history starts before its record does, never after
            "AND started_at > 0 AND started_at <= :start "
            f"AND live_at = :live AND merge_sha = :merge AND ({proven}) NOTNULL", receipt).fetchone():
        return False
    # Row order records starts, and kinds may start together. A slow pass can outlast a failure started
    # inside it, but a start before the previous one, or no later than its kind's last on the same clock,
    # shows the clock moved back: no pass before it outlasts a failure after.
    previous, last, probes = 0, {}, {}
    for kind, at, end, timed, passed in db.execute(
            "SELECT kind, started_at, finished_at, 0 < started_at AND started_at <= finished_at "
            "AND finished_at <= :now AND (requested_at IS NULL OR 0 < requested_at "
            "AND requested_at <= started_at) AS timed, :finish <= started_at AND exit IS 0 "
            "AND coalesce(narrow, 0) IS 0 AND (kind = 'health' OR command = :deployed) AS passed "
            "FROM checks INDEXED BY checks_run_id WHERE run_id = :run AND kind IN ('health', 'deployed') "
            "AND tree = :merge COLLATE NOCASE ORDER BY rowid", receipt):
        if not timed:
            return False
        if at < previous or at <= last.get(kind, 0):
            last = {}
            probes = {name: (max(held, green), 0, red) for name, (held, green, red) in probes.items()}
        previous = last[kind] = at
        held, green, red = probes.get(kind, (0, 0, 0))
        probes[kind] = (held, max(green, end), red) if passed else (0, green, max(red, end))
    return ((receipt["deployed"] is None or "deployed" in probes)
            and all(max(held, green) > red for held, green, red in probes.values()))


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
