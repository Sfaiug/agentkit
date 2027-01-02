"""The review loop: executor -> done-when -> review, until PASS, then deliver.py's delivery.

The reviewer draw prefers another lab. The executor's own model draws on equal terms
with the rest of its lab (`staffing.pair_tier`).

The loop derives a review's verdict from its checked hand-in records.

`ak run --review-pr <url>` is the same reviewer with no executor: a PR checked out at
its head, judged against the repo and posted back as a GitHub review. The seat's own
PR merges on PASS with green checks; anyone else's asks the inbox. With review off,
both enter the landing line on their checks.
"""

import codecs
import errno
import functools
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from datetime import datetime
from pathlib import Path

from . import (box, command_help, config, gate, gc, gitcall, history, host, job as jobs,
               land as landing, memory_forecast, orch, plan, record as run_record, status, stop,
               task as taskfile, transitions, turns, usage, verification_history, versions, waiter, watch, worker,
               worktrees)
from .deliver import (GITHUB_RETRIES, MERGE_METHODS, do_merge, end_on_dependency,
    finish_blocked, join_line, land, merge, merge_own_pr, observe_delivery, own_pr_heads, pr_head,
    mark_merged, push_pr_branch, release_line, restore_weight)
from .deliver import (LANDING_COUNTS, PUSH_RIGHTS, checks, gh_json, github_body,
    push, require_health, require_review_pass, rights, wait_checks)
from .roundloop import execute, final_check, integrate, review, rounds
from .roundloop import (Loop, check_fix_on_tip, note, pin_checkout, pinned_head,
    restore_review_checkout, round_continuation, rules_check, verify_work)
from .handback import (adopt_launch, announce, announce_safely, clear_delivery, clear_launch,
    join_session_project, launch_line, pending_handoff, printed_at_launch, reap, record_result,
    redress_seat, same_attempt, settle_delivered_line, stamp_origin, start_followups, task_project,
    write_result)
from .staffing import (best_pair, better_reviewer, collect_usage, handed_from,
    head_writers, note_handover, pick_models, ready_order, refuse_outside_group,
    refuse_unready, replace_reviewer, resume_models, reviewer_order, run_refusal, run_workers,
    refusal_backoff, same_model, started_round)
from .transitions import (change_budget, change_on, replacement_refusal,
    change_reviewed, delivery, drop_error_retry, extra_round, failed_at_budget, failed_in_integration,
    history_finish, history_start, integration_note, interrupt,
    invalidate_saved_pass, judged_in_integration, landing_line, launched_session, leaves_line, needs_recovery, over_lineage, park_error, park_exhausted, PR_PARTS,
    queued, report_config, rescope, rescoped, review_pass, review_providers, round_budget, run_kind, run_session, seat_lines, settled,
    stands_on_dependency)
from .prompts import (commit_pair, done_when_block, fix_body, fixer_words, linked_outcome,
    overridden_section, placed, plan_context, saved_findings, without_followups)
from .turns import (Blocked, Dead, Exhausted, Killed, NotNeeded, QuotaDry, _scope_units,
    answered, scope_is_real,
    shell_foreground_note, stop_run_tree)
from .gitcall import (Stopped, TOOL_CAP, _RUN_CONTEXT, commit_identity,
    default_base, exclude_junk, fetch, git, git_out, log_is_stdout, logger, make_worktree, origin_default, repo_line, repo_rules, round_commands, run_depth, say,
    shown, slugify, stopped, tool_env, tool_run, with_suite)

_PICKUP_START = None    # the version this queued launch was judged on
_CHECKOUT_CHECKED_ENV = "AK_CHECKOUT_CHECKED"   # run_dir whose pre-slot checkout check already ran
_RESUME_CHECKED_ENV = "AK_RESUME_CHECKED"   # run_dir whose launcher made `resume_run`'s check of its task


def _run_repo_env(repo, *, exclude=gitcall.CHECKOUT_ENV):
    return {key: value for key, value in config.repo_env(repo).items()
            if key not in exclude}


def _pr_git(repo=None):
    _apply_pr_env(gitcall.git_controls(_run_repo_env(repo)) if repo else {})


def _apply_pr_env(project):
    gitcall.apply_pr_env(os.environ, _RUN_CONTEXT.pr_git, project)


def _pr_repo(state):
    if run_record.text(state, "worktree") and (repo := run_record.text(state, "repo")):
        return Path(repo)


def _pr_env(fn):
    @functools.wraps(fn)
    def wrapped(cfg, run_dir, url, opts, log):
        if hasattr(_RUN_CONTEXT, "pr_git"):
            return fn(cfg, run_dir, url, opts, log)
        with gitcall.run_env(), gitcall.preserve_caller_controls() as caller:
            _RUN_CONTEXT.pr_git = caller
            try:
                _pr_git(_pr_repo(run_record.read_state(run_dir) or {}))
                return fn(cfg, run_dir, url, opts, log)
            finally:
                del _RUN_CONTEXT.pr_git
                gitcall.set_git_controls(os.environ, caller)
    return wrapped


def load_repo_env(repo, log=None, *, exclude=gitcall.CHECKOUT_ENV):
    # Workers and done-when commands inherit the project's test secrets via config.seatless_env().
    env = _run_repo_env(repo, exclude=exclude) if repo else {}
    env.pop(gitcall.PROJECT_ADDOPTS, None)
    gitcall.set_addopts(os.environ, env)
    if env:
        if hasattr(_RUN_CONTEXT, "pr_git"):
            _apply_pr_env(env)
        else:
            os.environ.update(env)
        if log:
            log(f"env: {config.ENV / f'{repo.name}.env'} -> {', '.join(sorted(env))}")


def _run_env_if_pr(fn):
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        opts = kwargs["opts"] if "opts" in kwargs else (args[1] if len(args) > 1 else None)
        with gitcall.run_env() if isinstance(opts, dict) and opts.get("--review-pr") else nullcontext():
            return fn(*args, **kwargs)
    return wrapped


def ignore_time_keys(run_dir, meta, log):
    """Warn once per retired key, including across preflight, launch and resume."""
    path = Path(run_dir) / "log.txt"
    logged = path.read_text(errors="replace") if path.is_file() else ""
    for key in ("done_when_minutes", "turn_hours", "stall_minutes"):
        line = f"ignoring {key}: the loop watches for silence"
        if key in meta and line not in logged:
            log(line)


class _CheckoutLookupFailed(config.Error):
    """Git failed to identify a possible checkout. A later lookup cannot clear that failure."""


def task_repo(meta, task_path, task_file=None, *, inherit_cwd=True):
    """`repo:` if the task names one, else the checkout its task folder is named for,
    else the git repository the `ak run` was invoked from.

    `task_file` is the file the run was launched from, where `task_path` is the run's own
    copy of it: only the original stands in a task folder.

    A task file that names no repo is the common case: the orchestrator writes it under
    ~/.agentkit/tasks/<project>/, and launches it from that checkout or from a folder of
    checkouts such as ~/code.  None means there is no repository in this job at all -- `repo:
    none`, or a launch outside any checkout of a task filed under none -- and the run works in
    a scratch workspace instead.

    With `inherit_cwd=False`, recovery refuses rather than inferring a relative `repo:` or
    an inherited checkout from the resumer's working directory.
    """
    if meta.get("repo"):
        if meta["repo"].lower() == "none":
            return None
        try:
            named = repo_line(meta, task_path)
            if not inherit_cwd and not named.is_absolute():
                raise Refused(
                    f"{task_path}: repo {meta['repo']} is relative and this launch did not "
                    "record its checkout; start a new run")
            repo = named.resolve()
        except Refused:
            raise
        except (RuntimeError, ValueError) as exc:  # symlink loop on Python 3.11 or an invalid path
            raise config.Error(f"{task_path}: cannot resolve repo {meta['repo']}: {exc}") from exc
        if not (repo / ".git").exists():
            raise config.Error(f"{task_path}: repo {repo} is not a git repository")
        return repo
    checkout = task_project(None, str(task_file or task_path))
    if checkout:
        return checkout.resolve()
    if not inherit_cwd:
        raise Refused(
            f"{task_path}: launch checkout was not recorded before recovery; "
            "cannot infer a repository from the current directory")
    code, out, err = tool_run(["git", "rev-parse", "--show-toplevel"], decode=os.fsdecode)
    if stopped(code, err):
        raise Stopped(f"git rev-parse --show-toplevel failed: {err.strip()}")
    if code != 0:
        if gate._has_git_checkout("."):
            raise _CheckoutLookupFailed(
                f"{task_path}: Git could not identify the checkout. "
                "Fix the checkout or set repo: none in the task to use a scratch workspace.")
        return None
    repo = Path(out.removesuffix("\n")).resolve()
    raw = os.fsencode(repo)
    try:
        raw.decode("utf-8")  # even valid UTF-8 reaches Python as surrogates in the C locale
    except UnicodeDecodeError:
        raise config.Error(f"Git checkout path is not valid UTF-8: {raw!r}") from None
    return repo


def receipt_repo(receipt, task_path=None):
    if not receipt["repo"]:
        return None
    repo = Path(receipt["repo"])
    if task_path is not None:
        try:
            gitcall.common_dir(repo, env=gitcall.project_env(repo))
        except Stopped:
            raise
        except (config.Error, OSError):
            raise config.Error(f"{task_path}: repo {repo} is not a git repository") from None
    return repo


def from_refusal(task_path, from_branch, repo, no_worktree):
    """Why no run can start `from:` that branch, or None: a scratch run has no branch, a run
    with no worktree no checkout of its own, and the branch must be a local one."""
    if not from_branch:
        return None
    if repo is None:
        return f"{task_path}: from: needs a repository; a scratch run has no branch to start from"
    if no_worktree:
        return (f"{task_path}: from: needs a worktree; "
                "drop --no-worktree so the run gets its own checkout")
    if not gitcall.base_tip(repo, f"refs/heads/{from_branch}", check=False, env=gitcall.base_env(repo)):
        return f"{task_path}: from: {from_branch!r} is not a local branch"
    return None


def rules_tip(repo):
    """The commit `config.RULES_REF` names in `repo` itself (`project_env`), asking origin once in
    a clone that has not cached its default branch yet (`default_base`); "" where none does."""
    env = gitcall.project_env(repo)
    tip = git(repo, "rev-parse", "--verify", "--quiet", config.RULES_REF, check=False, env=env)
    if not tip:
        default_base(repo, lambda _: None)
        tip = git(repo, "rev-parse", "--verify", "--quiet", config.RULES_REF, check=False, env=env)
    return tip


def require_project_contract(repo):
    """A task cannot supply its own contract: it is read on the rules tip, and refuses a launch
    (`Refused`) whether its run exists yet or waits for its slot.  A read that failed refuses
    nothing: it raises as git failed, unless git lists that same tip without AGENTS.md."""
    if repo is None:
        return
    tip, env = rules_tip(repo), gitcall.project_env(repo)
    env.update(gitcall.LOCAL_OBJECTS, GIT_NO_REPLACE_OBJECTS="1")
    try:
        text = git(repo, "show", f"{tip or config.RULES_REF}:AGENTS.md", env=env)
    except config.Error:
        try:
            names = git(repo, "ls-tree", "--full-tree", "--name-only", "-z", tip, env=env) if tip else None
        except (config.Error, OSError):
            names = None    # a listing that did not answer confirms nothing either
        if names is None or "AGENTS.md" in names.split("\0"):
            raise
        text = ""
    health = gitcall.front_value(text, "health")
    # Only a discovered suite can defer health. The verifier distinguishes omitted
    # tests from an empty or malformed declaration and reads only committed objects.
    if health is None and gitcall.front_value(text, "tests") is None and verification_history.subject(repo, tip):
        return
    missing = []
    if gitcall.suite_at_tip(repo, tip, env, text) is None:
        missing.append("tests: the command that runs the whole suite, or none where the project has no suite")
    if health is None:
        missing.append("health: the command that checks the live product works, or none where nothing is live; "
                       f"to go live on a Linux host, copy {config.REPO}/tools/release.py: it releases "
                       "only commits ak merged under a tests: suite, so none under tests: none, "
                       "and puts a broken release back")
    if missing:
        raise Refused(f"{repo}/AGENTS.md on {config.RULES_REF} is missing "
                      + "; ".join(missing) + ".")


def run_repo(receipt, task_path, meta, task_file=None, *, inherit_cwd=True):
    """The checkout a run works in: the one a launch settled on its receipt, else the one its
    task names, held to the project contract first -- a copy edited after `main` read the file,
    or a launch resumed after its preflight failed or was never judged, has it unread."""
    if "scratch" in receipt:
        return receipt_repo(receipt, task_path)
    repo = task_repo(meta, task_path, task_file or receipt.get("task_file"),
                     inherit_cwd=inherit_cwd)
    require_project_contract(repo)
    return repo


# Ignore the checkout's own remote.origin.fetch rules so an explicit refresh updates only
# origin's tracking refs and never writes to or fails on local branches.
FETCH_ORIGIN_BRANCHES = ("--prune", "--refmap=", "origin", "+refs/heads/*:refs/remotes/origin/*")


def fetch_branches(repo):
    """Fetch every branch origin has, returning a diagnostic safe to report on failure."""
    env = gitcall.base_env(repo)
    code, out = fetch(repo, *FETCH_ORIGIN_BRANCHES, env=env)
    return code, gitcall.fetch_diagnostic(out, env) if code else out


def require_checkout(state):
    """Ensure git knows a resumed run's checkout before waiting or working in it.

    A checkout git does not know (such as a worktree left behind without its clone) refuses
    every retry the same way: end exhausted as a stop does, so the tick stops retrying it and
    hands the ending to its seat.  A fork failure (`BlockingIOError`) from starting git is
    never caught here.
    """
    if not state.get("repo"):
        return
    wt = Path(state["worktree"])
    try:
        gitcall.common_dir(wt, gitcall.project_env(wt))
    except Stopped:
        raise
    except config.Error as exc:
        msg = str(exc)
        raise Exhausted(msg if str(wt) in msg else f"{wt}: {msg}") from None


@gitcall.run_env()
@gitcall.preserve_caller_controls()
def loop(cfg, run_dir, task_path, opts, log, prior=None):
    receipt = run_record.read_state(run_dir) or {}
    fetched = False
    # a --bg parent's pick, consumed here: one launch, one pick, whichever process prints it
    preset_exec = receipt.pop("launch_executor", None)
    preset_rev = receipt.pop("launch_reviewer", None)
    session_at_launch = launch_session(run_dir)
    meta, body, title = taskfile.parse_task(task_path)
    ignore_time_keys(run_dir, meta, log)
    cmds = taskfile.done_when(body, task_path)
    sized_words, sized_points, sized_checks = taskfile.task_size(body, cmds)
    on_dependency = stands_on_dependency(prior or receipt)
    if on_dependency:
        # before any checkout, pick or round: nothing here can stand on what it was cut from
        return end_on_dependency(cfg, run_dir, stamp_origin(
            {**(prior or receipt), "run_id": run_dir.name, "title": title,
             "task": str(task_path)}), log, on_dependency)
    if not prior and (why := reserved_check_refusal(receipt, cmds, task_path)):
        raise Refused(why)
    jobs.forget_owner_words(log)
    if prior:
        state = stamp_origin(prior)
        state.update(state="running", **run_record.process_owner(), finished_at=None, error=None,
                     reported=False, task_words=sized_words, task_points=sized_points,
                     task_checks=sized_checks)
        clear_delivery(state)
        state.setdefault("stalls", [])
        repo = Path(state["repo"]) if state.get("repo") else None
        wt = Path(state["worktree"])
        if repo:
            require_checkout(state)
            gitcall.no_auto_gc(wt)
        log(f"resuming at round {len(state['round_summaries']) + 1}/{state['rounds']}: {wt}"
            + (f" on {state['branch']}" if state.get("branch") else ""))
        history_start(state, log)
    else:
        # who launched this run goes on disk first of all: a base that does not resolve or a
        # worktree that cannot be made ends the run before the full state below is written, and
        # mark_state can only keep what run.json already says -- without this, an early error
        # would be a run with no owner, and the dead-seat fallback would have nobody to tell
        run_record.save_state(run_dir, stamp_origin({**receipt, "run_id": run_dir.name, "title": title, "task": str(task_path),
                             "launched_session": session_at_launch, "state": "running",
                             "verdict": None, **run_record.process_owner(), "started_at": time.time(),
                             "reported": False, "task_words": sized_words,
                             "task_points": sized_points, "task_checks": sized_checks}))
        history_start(run_record.read_state(run_dir) or receipt, log)
        # Detached starts and unstarted resumes may no longer stand in the launch checkout.
        if "repo" in receipt:
            repo = receipt_repo(receipt)
            jobs.check_job_clone(receipt, repo)
            if receipt.get("contract") != "checked":  # preflight never confirmed it, or legacy receipt
                require_project_contract(repo)
        else:
            repo = run_repo(receipt, task_path, meta, inherit_cwd=False)  # no preflight settled it: skipped, or its read failed
        bind_policy(run_dir, receipt, repo)
        scratch = repo is None
        raw_rounds = opts["--rounds"] or meta.get("rounds") or run_record.policy_of(receipt)["review_rounds"]
        try:
            n_rounds = int(raw_rounds)
        except (TypeError, ValueError):
            n_rounds = -1
        if n_rounds < 0 or (n_rounds == 0 and not run_record.review_off(receipt)):
            raise Refused(f"{task_path}: rounds must be a positive integer (got {raw_rounds!r})")
        method = (meta.get("merge") or "squash").lower()
        if method not in MERGE_METHODS:
            raise Refused(f"{task_path}: merge must be one of "
                          f"{', '.join(MERGE_METHODS)} (got {meta.get('merge')!r})")
        from_branch = (meta.get("from") or "").strip()
        # refused at launch too (`preflight`); here again, as the branch can go while the run waits
        why = from_refusal(task_path, from_branch, repo, opts["--no-worktree"])
        if why:
            raise Refused(why)
        change = None
        if scratch:
            # nothing to branch from: the run gets a workspace of its own, and whatever it
            # leaves there is the deliverable
            base = target = base_sha = branch = None
            wt = config.WORK / run_dir.name
            wt.mkdir(parents=True, exist_ok=True)
        else:
            gitcall.no_auto_gc(repo)
            # cut from the base as origin has it now: a local branch, or a tracking ref nothing
            # has fetched lately, can stand merges behind, and a round spent there is spent on
            # code that no longer exists.  Offline, or for a base origin has no branch of, the
            # local ref is the best there is.  Every branch, not only those the clone's own
            # refspec follows (--single-branch follows one): the base, the target whose suite
            # the run reads and origin's default can each be any of them.
            try:
                code, out = fetch_branches(repo)
            except Stopped as stop:
                code, out = None, str(stop)
            # Only task fields need shortening. The default name can itself start with refs/heads/.
            base, target = (re.sub(r"^refs/(heads|remotes/origin)/", "origin/", meta.get(key) or "")
                            for key in ("base", "target"))
            ref = meta.get("base")
            if not ref:
                base, ref = gitcall.default_branch(repo, log)
            target = target or base
            name = gitcall.branch_name(ref)
            env = gitcall.base_env(repo)
            if code == 0:
                base_sha = gitcall.upstream_tip(repo, f"origin/{name}", check=False, env=env)
                if not base_sha:
                    code, out = 1, f"origin has no branch {name}"
            fetched = code == 0
            if code != 0:
                # git's reason is its first line; the rest is advice
                why = out.partition(chr(10))[0]
                if receipt.get("followup"):
                    # a fix run may end not needed on what its checkout shows, and is told that
                    # checkout is origin's tip: a local ref could predate the defect.  Stopped
                    # leaves it for a resume, which starts it afresh with this fetch
                    raise Stopped(f"could not fetch {name} from origin, and a fix run starts "
                                  f"only on origin's tip: {why}")
                log(f"WARN could not fetch {name} from origin; basing this run on the local "
                    f"{meta.get('base') or base}: {why}")
                base_sha = gitcall.base_tip(repo, ref, local_fallback=True, env=env)
            if from_branch:
                # the change continues on that branch: the run the branch belongs to names it,
                # and the rounds earlier runs spent on it are spent
                change = change_on(from_branch, repo, exclude=run_dir)
                if not run_record.review_off(receipt):
                    n_rounds, why = round_budget(n_rounds, run_record.policy_of(receipt)["review_rounds"],
                                                 change=change, exclude=run_dir,
                                                 what=f"branch {from_branch}")
                    if why:
                        raise Refused(f"{task_path}: {why}")
            if opts["--no-worktree"]:
                wt, branch = repo, gitcall.current_branch(repo, env)
                log(f"no worktree: working directly in {wt} on {branch}")
            else:
                # A relaunch from a stopped or blocked run's committed work: the new
                # checkout starts where that branch left off before taking in `target`.
                start = (gitcall.base_tip(repo, f"refs/heads/{from_branch}", env=env)
                         if from_branch else base_sha)
                wt, branch = make_worktree(repo, run_dir.name, slugify(title), start)
        # run.json names the worktree before anything else can fail: a step that ends the run here
        # -- exclude_junk does -- would otherwise leave a worktree `ak run clean` cannot find
        state = stamp_origin({**receipt, "run_id": run_dir.name, "title": title, "task": str(task_path),
                 "launched_session": session_at_launch,
                 "repo": str(repo) if repo else None, "scratch": scratch,
                 "base": base, "target": target, "base_sha": base_sha, "branch": branch,
                 "worktree": str(wt), "stalls": [],
                 "executor": None, "reviewer": None, "rounds": n_rounds, "state": "running",
                 "verdict": None, **run_record.process_owner(), "started_at": time.time(),
                 "finished_at": None, "round_summaries": [], "findings": "",
                 "merge_method": method, "no_merge": bool(opts["--no-merge"]) or scratch,
                 "pr": None, "merged": False, "merge_note": None, "reported": False,
                 # a scratch run has no base to prove anything on
                 **({"base_proof": None} if scratch else {}),
                 "task_words": sized_words, "task_points": sized_points,
                 "task_checks": sized_checks})
        if from_branch:
            state["from"] = from_branch
        if change:
            state["change"] = change
        if scratch:
            log(f"scratch workspace {wt}: no repository, so no branch, no PR and no merge")
        elif not opts["--no-worktree"]:
            if from_branch:
                log(f"worktree {wt} on {branch} from {from_branch}, "
                    f"base {base} ({base_sha[:12]})"
                    + (f", merging into {target}" if target != base else ""))
            else:
                log(f"worktree {wt} on {branch} from {base} ({base_sha[:12]})"
                    + (f", merging into {target}" if target != base else ""))
        history_start(state, log)
    invalidate_saved_pass(state, cfg, log)
    try:
        run_record.save_state(run_dir, state)
    except run_record.StopRequested:
        # A stop landed after a fresh checkout was cut but before its paths reached
        # the record: the stop removed nothing for lack of paths, so the checkout
        # goes here instead of orphaning a worktree and branch nobody names.  A
        # resumed run's paths were recorded long ago -- the stop removes those itself.
        if prior is None and not state.get("scratch") and not opts["--no-worktree"]:
            worktrees.drop_unrecorded_checkout(repo, wt, branch, log)
        raise
    if prior is None and state.get("from"):
        name = gitcall.branch_name(meta.get("target") or ref)
        upstream = f"origin/{name}"
        source = upstream
        # Pin the commit so another worktree's fetch cannot move what this run takes in.
        env = gitcall.base_env(wt)
        tip = gitcall.base_tip(wt, f"refs/remotes/{upstream}", check=False, env=env)
        if not tip:
            source = f"local {name}"
            tip = gitcall.base_tip(wt, f"refs/heads/{name}", check=False, env=env)
        if not tip:
            log(f"from: {upstream} unavailable; branch unchanged; "
                f"{upstream} will be taken in at landing")
        else:
            log(f"from: merging {source} ({tip[:12]}) into {state['branch']} before round 1")
            try:
                rc, out = git_out(wt, "merge", "--no-edit", tip, env=env)
            except Stopped:
                git(wt, "merge", "--abort", check=False, env=env)
                raise
            if rc != 0:
                if not git(wt, "diff", "--name-only", "--diff-filter=U", env=env):
                    raise config.Error(f"could not merge {source} before round 1: {out}")
                git(wt, "merge", "--abort", env=env)
                log(f"from: {source} conflicts; merge aborted, branch unchanged; "
                    f"{upstream} will be taken in at landing")
            else:
                state["base_sha"] = tip
                run_record.save_state(run_dir, state)
                log(f"from: merged {source} into {state['branch']} before round 1")
    join_session_project(session_at_launch)     # this run on disk, so it votes too
    if not state.get("scratch"):
        exclude_junk(wt, log)

    load_repo_env(repo, log)

    # Reject an explicit pair before even probing usage (some adapters make paid probes).
    workers, reviewers = config.role_groups(cfg, run_workers(cfg, state), state.get("reviewers"))
    if reviewers is not None:
        refuse_outside_group(cfg, opts["--exec"], workers, "worker")
        if not run_record.review_off(state):
            refuse_outside_group(cfg, opts["--review"], reviewers, "reviewer")
    if opts["--exec"] and opts["--review"] and not run_record.review_off(state):
        review_providers(cfg, opts["--exec"], opts["--review"])
    # A green delivery whose saved pair stands runs no model: it reads no usage and asks no
    # harness, as `usage.readiness` alone took 20 s beside a line's check (14 Nov 2026).
    delivering = (prior and state["executor"] and review_pass(state, cfg)
                  and landing.green_delivery(state.get("waiting_on") or {}))
    providers = None if delivering else collect_usage(cfg)
    order = ([] if delivering or run_record.review_off(state) else
             ready_order(cfg, providers, reviewers if reviewers is not None else workers,
                         role="reviewer", repo=repo))
    want_review = False if run_record.review_off(state) else opts["--review"]
    handed = None               # the model this resume took the work away from, if any
    if prior and state["executor"]:
        executor, reviewer = state["executor"], state.get("reviewer")
        backoff = refusal_backoff(state, time.time())
        if not review_pass(state, cfg):
            saved = executor
            executor, reviewer = resume_models(cfg, providers, state, log, repo=repo, skip=backoff)
            if executor != saved:
                if saved in backoff:
                    # its refusal is why, read off no meter: the config may have dropped it since
                    spent, why, gone = False, None, "refused"
                else:
                    spent, why = usage.model_exhausted(cfg, saved, providers)
                    gone = usage.unready(cfg, saved, providers) or "is no longer eligible"
                log(f"saved executor {saved} cannot run: {why or gone}")
                handed = saved
                note_handover(state, handed, "ran dry" if spent else gone,
                              started_round(run_dir, state), to=executor, reason="dry",
                              unwritten=True)
                log(f"handing executor to {executor}: {handed} "
                    + ("ran dry" if spent else gone))
            elif reviewer is not None:
                answered = bool(state.get("review_pending"))
                if not answered:
                    try:
                        nxt = len(state.get("round_summaries") or []) + 1
                        rd = Path(run_dir) / f"round-{nxt}"
                        answered = round_continuation(state, rd) in ("reviewer", "done-when")
                    except (OSError, ValueError, TypeError, AttributeError):
                        answered = False
                writers = head_writers(state)
                try:
                    as_launched = config.as_launched(cfg, state)
                except (config.Error, OSError, ValueError, KeyError, TypeError, AttributeError):
                    as_launched = cfg
                is_self = (any(same_model(as_launched, wrote, reviewer) for wrote in writers)
                           if answered else same_model(cfg, executor, reviewer))
                reason = "self-review" if is_self else "own-lab"
                if reason == "self-review" or not state.get("executor_history"):
                    # A saved self-review, or the launch's pair, steps aside when the drawn
                    # builder has a better reviewer (the owner, 18 and 22 Nov 2026).
                    # A pair a handover left stays:
                    # that handover kept out the builder it took the work from, and weighing
                    # the pair anew would hand the work straight back.  The owner, 1 Dec 2026,
                    # asked whether to leave that pair of one lab where a pair of two could run
                    # again, after three builds that stepped it aside failed review: "Leave it".
                    # Once the round has no builder turn left to run (`reviewer`, `done-when`,
                    # or a saved `review_pending`), only the reviewer moves, weighed against
                    # `head_writers` alone so an unwritten replacement executor neither looks
                    # like a self-review nor demotes a reviewer of its lab.
                    try:
                        review_list = reviewers if reviewers is not None else workers
                        failed = ((state.get("review_pending") or {}).get("failed") or ()
                                  if answered else ())
                        review_order = (
                            (ready_order(as_launched, providers, review_list, role="reviewer",
                                         repo=repo, writers=writers, skip=failed,
                                         quiet=True) if failed else [])
                            or ready_order(as_launched, providers, review_list, role="reviewer",
                                           repo=repo, writers=writers, quiet=True))
                        if answered:
                            picked = better_reviewer(as_launched, review_order, writers, reviewer)
                            better = (executor, picked) if picked is not None else None
                        else:
                            exec_order = ready_order(as_launched, providers, workers, None,
                                                     repo=repo, reviewers=reviewers,
                                                     quiet=True, skip=backoff)
                            better = best_pair(as_launched, exec_order, review_order,
                                               writers=writers, than=(executor, reviewer))
                    except (config.Error, OSError, ValueError, KeyError, TypeError,
                            AttributeError):
                        better = None
                    if better is not None:
                        if better[0] != executor:
                            handed = executor
                            executor, reviewer = better
                            note_handover(state, handed, reason,
                                          started_round(run_dir, state), to=executor,
                                          reason=reason, unwritten=True)
                            log(f"handing executor to {executor}: {handed} was to "
                                + ("review its own work" if reason == "self-review"
                                   else "be reviewed by its own lab"))
                        else:
                            executor, reviewer = better
            handed = handed_from(run_dir, state, handed)
        replace_reviewer(state, reviewer, cfg=cfg)
    elif (preset_exec and not opts["--exec"] and not opts["--review"]
          and not usage.unready(cfg, preset_exec, providers)):
        # The --bg parent already printed the pair. Keep its executor and use launch
        # order if the reviewer needs to be picked again.
        if preset_rev not in order or same_model(cfg, preset_exec, preset_rev):
            # a saved reviewer keeps its identity; a stale one does not, nor a self-review
            # picked in a shortage the slot wait may have outlasted: the pick decides again
            preset_rev = None
        executor, reviewer = pick_models(cfg, providers, preset_exec,
                                         False if run_record.review_off(state) else preset_rev, log,
                                         preset=True, repo=repo, workers=workers,
                                         reviewers=reviewers)
    else:
        try:
            executor, reviewer = pick_models(cfg, providers, opts["--exec"], want_review,
                                             log, repo=repo, workers=workers, reviewers=reviewers)
        except QuotaDry:
            refusal = run_refusal(cfg, providers, workers, opts["--exec"], want_review,
                                  reviewers)
            if refusal:
                raise config.Error(refusal) from None
            raise
    log(f"executor={executor} no review" if run_record.review_off(state) else
        f"executor={executor} reviewer={reviewer} rounds={state['rounds']}")
    config.sync_role(cfg, state, "executor", executor)
    if reviewer != state.get("reviewer"):
        config.record_role(cfg, state, "reviewer", reviewer)
    state["executor"], state["reviewer"] = executor, reviewer
    run_record.save_state(run_dir, state)
    if prior is None and session_at_launch and not preset_exec:
        # A launch from a seat says where to look: this run counts on the seat's own
        # bar and in the menu from here, and the seat is told when it ends.  A plain
        # print, not the timestamped log: this one line is the launch announcement.
        # A --bg child stays silent -- its stdout is the log, and the parent, which
        # picked first, already printed it on the terminal.
        print(launch_line(run_dir.name, title, executor, reviewer,
                          self_review=same_model(cfg, executor, reviewer)))

    # Recover an interrupted probe before reading the checkout's suite and worker rules.
    lp = Loop(cfg, run_dir, state, opts, log, wt, body, cmds, "", handed=handed)
    target = state.get("target") or state.get("base")
    cmds = round_commands(cmds, wt, target, scratch=state.get("scratch"), landing=not state.get("no_merge"))
    lp.set_commands(cmds)
    body += linked_outcome(state, body) + repo_rules(wt, state.get("base_sha"))
    run_record.save_state(run_dir, state)
    # a scratch workspace never moves, so the task says it; a branch's base is each turn's to say
    where = (f"Workspace: {wt}\nThere is no git repository here: nothing to commit, no branch "
             "and no PR. What you leave in the workspace is the deliverable.\n\n"
             if state.get("scratch") else "")
    context = (f"{where}{body}\n\n"
               f"{shell_foreground_note()}\n\n"
               f"Done-when commands, all must exit 0 (run them in {wt}):\n"
               + "\n".join(f"  $ {c}" for c in lp.every))
    if lp.once:
        context += ("\nThe loop runs these once your work is done; do not run them yourself:\n"
                    + "\n".join(f"  $ {c}" for c in lp.once))
    lp.body, lp.context = body, context
    try:
        if prior is None and fetched:
            check_fix_on_tip(lp)
        rounds(lp)
        if (not state.get("no_merge")
                and (review_pass(state, cfg) or (state.get("waiting_on") or {}).get("line"))):
            try:
                merge(lp)
            except config.Error as exc:
                # The work is reviewed and the rounds are spent, so a git or gh that stopped
                # here leaves a PASS needing one command -- `merge_failed` is what lets
                # `ak run merge` pick it up -- rather than a run nothing can finish.
                note(lp, str(exc), failed=True)
                if state.get("review_pending"):
                    # unless integration had already invalidated the review: there is review
                    # work outstanding, which only a resume can finish, so say so
                    raise Exhausted(str(exc)) from None
    except NotNeeded as exc:
        state.update(state="not_needed", verdict=None, not_needed=str(exc),
                     finished_at=time.time())
        drop_error_retry(state, episode=True)
        run_record.save_state(run_dir, state)
        write_result(run_dir, state, cmds, log, cfg)
        worktrees.settle_run(state, run_dir, log)
        return state
    except Dead as exc:
        log(f"ERROR {exc}")
        state.update({"state": "error", "verdict": "ERROR", "error": str(exc),
                      "finished_at": time.time()})
        park_error(run_dir, state)
        run_record.save_state(run_dir, state)
        write_result(run_dir, state, cmds, log, cfg)
        worktrees.settle_run(state, run_dir, log)
        return state
    except Blocked as exc:
        return finish_blocked(run_dir, state, exc, log, cfg)

    # a parked run is no ending at all: `waiting` is the tick's, and its reason stands
    if state.get("state") != "waiting":
        state["state"] = "pass" if review_pass(state, cfg) else "fail"
    # a finished run waits on nothing: a quota mark, a refusal's retry, an error's
    # retry, or the harness a login parked it on, all die here, so a later delivery
    # retry inherits none of them.
    state.pop("quota_dry", None)
    state.pop("refusal_retry", None)
    drop_error_retry(state, episode=True)
    for key in ("waiting_for", "login_resume_at", "login_back_at"):
        state.pop(key, None)
    state["finished_at"] = ended_at(state)
    run_record.save_state(run_dir, state)
    write_result(run_dir, state, cmds, log, cfg)
    worktrees.settle_run(state, run_dir, log)
    return state


def mark_state(run_dir, name, error=None, log=None, *, narrow_scope=False, redress=True):
    """Record how a run died, so `ak run status` never shows a dead run as running.

    A concurrent stop wins over the mark: the record already says `stopped`, the
    history and the tally already heard it from the stop, and there is nothing left
    to record, so the disk as it stands is returned instead of raising.
    """
    state = run_record.read_state(run_dir)
    if state is None:
        state = {"run_id": run_dir.name, "verdict": None}
    if not state.get("title"):
        # nothing had written the title yet, and the message the user gets has to carry it
        try:
            state["title"] = taskfile.parse_task(run_dir / "task.md")[2]
        except (OSError, config.Error):
            pass
    state["state"], state["finished_at"] = name, time.time()
    state.pop("resume_from", None)
    if state.get("slot_waiting"):
        state["slot_waiting"] = False
    clear_launch(state)
    if narrow_scope and name == "error" and scope_is_real(state.get("scope")):
        state["scope"] = own_unit(state)
    if name != "waiting_login":
        # the harness a login parked it on, and the stamps that paced and released the
        # retry: none means anything to a run that is no longer parked on one
        for key in ("waiting_for", "login_resume_at", "login_back_at"):
            state.pop(key, None)
    if name == "error":
        # an error is born with the tick's retry scheduled, or parked for a person
        park_error(run_dir, state)
    else:
        # an error's retry belongs to the error: any other mark ends that episode
        drop_error_retry(state, episode=True)
    if name == "exhausted":
        park_exhausted(state, error)
    elif error:
        state["error"] = error
    try:
        run_record.save_state(run_dir, state)
    except run_record.StopRequested:
        return run_record.read_state(run_dir) or state
    history_finish(state, log)
    if redress:
        redress_launcher(state)
    return state


def redress_launcher(state):
    """Every state change lands on the bar.  It can wait for tmux, so a caller holding the run's lock
    may leave it for after (`mark_state`'s `redress`)."""
    with suppress(config.Error):
        redress_seat(launched_session(state))


# --- status, clean, resume --------------------------------------------------


def installed_head():
    """This process's checkout at `bin/ak`, as a short commit (`waiter.head`)."""
    return waiter.head(str(config.REPO), env=tool_env())


def started_on():
    """The installed agentkit this process started on, read once: what its launch is judged on
    (`judge_queued`) and what it moves from (`pickup_while_queued`).  Read apart, an install moving
    between the two left a launch judged on neither, and first in line nothing moved it again."""
    global _PICKUP_START
    if _PICKUP_START is None:
        _PICKUP_START = installed_head() or None
    return _PICKUP_START


_RESUME_PICKUP = "pickup"      # single-token AK_SLOT_WAIT marker for a head resume picking up new code


def pickup_while_queued(run_dir, behind=None, execv=None, current=None, *, validate=None):
    """A launch waiting for its slot holds nothing: where the installed agentkit moved since it
    started, an unpinned launch replaces itself with the same launch on the new code, which takes
    up the same receipt -- the pid and `queued_at`, so its place in line, stay -- and a change to
    admission reaches the runs already waiting.  Waiting behind the first, with its wait counted
    up to `behind`, an unpinned launch or an owned detached resume pinned to a checkout replaces
    itself with a waiter holding next to no memory, which execs the same launch back (`waiter`),
    without polling git for a pinned version.
    Only a detached launch's own process moves; a job's threads share one.
    It moves only while the launch is still its own, judged under the run's lock as the admission
    read judges it (`validate`, `gate.own_launch`) and held to the exec: a launch a stop or a
    successor took while the install was read stops this process, which says nothing in it.
    `execv` and `current` are the injected exec and installed version the tests use."""
    if (os.environ.get(config.RUN_DIR_ENV) != str(run_dir)
            or threading.current_thread() is not threading.main_thread()
            or getattr(jobs._JOB_MUTE, "depth", 0)):
        return False
    # ak's own entry, not `sys.argv[0]`: a link that started the launch may since point elsewhere
    launch = [sys.executable, str(config.REPO / "bin" / "ak"), *sys.argv[1:]]
    resume = sys.argv[1:3] == ["run", "resume"]
    pinned = bool(versions.pinned(run_record.read_state(run_dir)))
    if pinned and (not behind or not resume):
        return False
    if behind:
        marker = " ".join(map(str, behind))
    else:
        now = installed_head() if current is None else current
        if not now or not _PICKUP_START or now == _PICKUP_START:
            return False
        marker = _RESUME_PICKUP if resume else None
    with run_record.recovery_lock(run_dir):
        state = run_record.read_state(run_dir) or {}
        if validate is not None:
            validate(state)
        gate.own_launch(run_dir, state)
        pinned = bool(versions.pinned(state))
        if pinned and (not behind or not resume):
            return False
        if behind:
            if state.get("process_identity") is None:
                # A missed birth at launch leaves this process polling until admission can read it again.
                return False
            identity = waiter.launch_identity(state, run_dir.name)
            if not identity or resume and state.get("resume_from") not in _RESUME_ORIGINS:
                raise run_record.StopRequested
            if pinned:
                birth = _own_birth({})
                if not (isinstance(birth, dict) and isinstance(birth.get("boot"), str)
                        and birth["boot"] and type(birth.get("ticks")) is int):
                    return False    # An unavailable birth reading keeps polling; only a mismatch stops.
                if not _born_as(run_dir, state, {"birth": birth}):
                    raise run_record.StopRequested
                if _resume_child_dir(sys.argv[3:]) != run_dir:
                    return False
            os.environ[waiter.SLOT_LAUNCH_ENV] = json.dumps([str(run_dir / run_record.RECOVERY_LOCK), identity])
            launch = [sys.executable, "-I", "-S", waiter.__file__, str(config.RUNS / ".slots.queue"),
                      str(history.path()), run_dir.name, str(gate.SLOT_POLL), str(config.REPO),
                      "" if pinned else (_PICKUP_START or ""), *launch]
        else:
            logger(run_dir)(f"picked up agentkit {_PICKUP_START}..{now} while waiting for a slot")
        sys.stdout.flush()
        if marker is not None:
            os.environ[waiter.SLOT_WAIT_ENV] = marker
        try:
            (execv or os.execv)(sys.executable, launch)
        except OSError:
            if behind:
                os.environ.pop(waiter.SLOT_LAUNCH_ENV, None)
            if marker is not None:
                os.environ.pop(waiter.SLOT_WAIT_ENV, None)
            return False
    return True


def seat_refusal(opts, flags):
    """Why a seat's launch is refused: a seat names no model, no place in the queue and no
    second run of a change under way, since ak picks the models, decides what goes first and
    refuses the rival itself; and it launches only while its plan has an open line, since the
    plan is what its bar counts and what a review of its pull request checks against
    (`prompts.plan_context`).  A seat is a recorded session (`config.session_records`);
    a shell naming none is no seat, and outside a seat neither holds.  Nor in a queued child,
    which `spawn_bg` starts under the seat's name: it is ak's own pick (a job's rerun on the
    next executor) or the seat's launch, judged at its parsing."""
    if not from_seat():
        return None
    given = ([flag for flag in ("--exec", "--review") if opts.get(flag)]
             + [flag for flag in ("--anyway", "--first") if flags.get(flag)])
    if given:
        return (f"{', '.join(given)}: not a seat's; ak picks the models, decides what "
                "goes first and refuses a second run of a change under way, so launch without")
    if not plan.open_lines(config.current_session()):
        return ("your plan has no open line, and the plan is what your bar counts: first run "
                "ak plan add \"<outcome>\" --check '<command>'")
    return None


def claimed_plan_lines(seat):
    if not seat:
        return {}
    seat = config.resolve_session(seat)
    taken = {state["plan_line"]: directory.name for directory, state in run_record.unended()
             if state.get("plan_line") and state.get("state") != "exhausted"
             and run_session(state) == seat and transitions.going(state)}
    for directory in jobs.job_dirs():
        job = jobs.read_job(directory) or {}
        if job.get("finished_at") or run_session({"session": job.get("seat")}) != seat:
            continue
        for task in job.get("tasks") or ():
            if isinstance(task, dict) and task.get("plan_line") and task.get("state") not in jobs.JOB_TERMINAL:
                taken[task["plan_line"]] = task.get("name") or directory.name
    return taken


def claim_plan_line(seat, path, cmds, taken, repo=None):
    return claim_plan_match(seat, path, cmds, taken, repo)[0]


def claim_plan_match(seat, path, cmds, taken, repo=None):
    line, check = plan.served_match(seat, cmds, exclude=taken, repo=repo)
    if line in taken:
        raise config.Error(f"{path.name}: {taken[line]} already serves {line}; add a separate open "
                           'plan line with ak plan add "<outcome>" --check \'<focused-check>\' '
                           "and put that same check in ## Done when")
    if line:
        taken[line] = path.name
    return line, check


def served_line_refusal(task_path, cmds, repo=None):
    if plan.served_line(config.current_session(), cmds, repo=repo):
        return None
    return missing_plan_line(task_path)


def missing_plan_line(task_path):
    return (f"{Path(task_path).name}: none of its ## Done when checks match an open plan line "
            "(your plan is what your bar counts): first run ak plan add \"<outcome>\" "
            "--check '<focused-check>' and put that same check in ## Done when")


def reserved_check_refusal(state, cmds, task_path):
    """Why `cmds` cannot begin fresh work under `state`'s captured plan reservation, or None."""
    if "plan_check" not in state:
        return None
    check = state["plan_check"]
    if not check:
        return missing_plan_line(state.get("task_file") or task_path)
    if check not in taskfile.bare_commands(cmds):
        return f"Restore `{check}` in ## Done when for this run."
    return None


def users_refusal(checkout, ref, then):
    """Why a launch into `checkout` waits for its owner, or None: its AGENTS.md at `ref` has no
    `users:` answer, which decides whether a reviewer holds a new feature to the project's
    switch (`worker.REAL_USERS`), and only the owner can give it.  `then` says where the
    answer goes."""
    if checkout is None or worker.users_declared(checkout, ref):
        return None
    return (f"{checkout}/AGENTS.md has no users: line. Ask the owner \"Does "
            f"{orch.project_name(checkout)} have real users?\": \"No, straight to live\" is "
            "users: none; \"Yes, new features stay hidden until I switch them on\" is users: "
            f"real. {then}")


def from_seat():
    """Whether this launch is a seat's own: a recorded session's (`config.session_records`),
    outside any run (`RUN_DIR_ENV`)."""
    if os.environ.get(config.RUN_DIR_ENV):
        return False
    seat = config.current_session()
    return bool(seat and seat in config.session_records())


def rival_advice():
    """What a launch refused for a run already under way may do: wait for it, or, outside a
    seat, start a second run regardless with `--anyway`, which a seat may not give
    (`seat_refusal`)."""
    return "wait for it" + ("" if from_seat() else ", or add --anyway to start a second run")


def check_seat_queue(tasks):
    """Refuse a seat's fresh launch of that many tasks beyond what its seat may queue
    (`gate.seat_full`), asked last before it creates anything, so a launch refused for good hears
    that first.  Only a fresh launch asks: a new job, or a run `main` resumes nothing for, whatever
    run directory it carries; a run that exists is never asked again, nor a PR review.  A seat is
    a recorded session (`config.resolved_record`); nothing below a run is told one
    (`config.seatless_env`)."""
    seat = config.current_session()
    if not seat or config.resolved_record(seat) is None:
        return
    if refusal := gate.seat_full(seat, tasks):
        raise config.Error(refusal)


@contextmanager
def launch_admission(tasks):
    """Keep the queue check and publication together. Wait for a rename outside the
    host lock, then count again in case another launch took the waiting place."""
    while True:
        with gate.admission():
            try:
                if tasks:
                    check_seat_queue(tasks)
            except config.RecordBusy as busy:
                wait = busy.wait
            except OSError as exc:
                raise config.Error(f"cannot check the seat queue: {exc}") from exc
            else:
                yield
                return
        wait()


def depth_refused():
    depth = run_depth()
    if depth < 2:
        return False
    print(f"a worker's worker may not start runs (depth {depth}); "
          "only the orchestrator, and a worker for its tests, may", file=sys.stderr)
    return True


# A replacement, relaunch or different checkout changes the grant. Notes, freezes and thaws can land beside it.
GRANTED = ("run_id", "state", "pid", "process_identity", "started_at", "slot_started_at", "slot_waiting", "launch_pending",
           "ak_checkout", "worktree", "scratch", "repo", "review_pr", "branch", "base", "base_sha", "target")


# Old and unstarted runs can lack fields read by the loop or its error report. Keep each one the grant had.
HELD = ("rounds", "round_summaries", "executor", "reviewer", "verdict", "findings")


def grant(state):
    """What `_granted` reads of `state`, small enough for an exec: `GRANTED` as it is, and which of `HELD` it has."""
    return {**{key: state[key] for key in GRANTED if key in state}, **{key: True for key in HELD if key in state}}


def _granted(run_dir, state, current):
    """Whether `current` is still the grant `state`, as the launch won it or as `grant` took it into the
    version it entered: a broken, linked or displaced one gives it no receipt to pin or finish."""
    # Compare as saved so 0 differs from False and a float from an integer, even inside process_identity.
    granted = lambda s: json.dumps({key: s[key] for key in GRANTED if key in s}, sort_keys=True)
    return (granted(current) == granted(state) and _valid_resume_receipt(current, reporting=False)
            and all(key in current for key in HELD if key in state) and not (run_dir / "run.json").is_symlink())


@contextmanager
def run_slot(run_dir, prior=None, validate=None, ending=None):
    between = functools.partial(pickup_while_queued, run_dir, validate=validate)
    accepted = [None]   # the receipt the gate last accepted: the very copy it saves next, claimed or waiting
    def check(state):
        validate(state)
        accepted[0] = state
    try:
        state = gate.wait_for_slot(run_dir, between=between, validate=validate and check)
    except Exception:
        if validate is not None:
            # It may have lost the receipt: under the lock until drive writes the ending, it ends only its own.
            ending.enter_context(run_record.recovery_lock(run_dir))
            current = run_record.read_state(run_dir) or {}
            if not (accepted[0] and _granted(run_dir, accepted[0], current)):
                validate(current)
        raise
    if lone_run() and sys.orig_argv[-len(sys.argv):] == sys.argv:
        # Take the receipt lock before the versions lock. On failure drive keeps it through
        # reporting and cleanup, so neither can land on a successor.
        with ExitStack() as held:
            try:
                if ending is not None:
                    ending.enter_context(run_record.recovery_lock(run_dir))
                current = held.enter_context(run_record.record(run_dir))
            except (FileNotFoundError, run_record.Unreadable):
                current = {}
            if not _granted(run_dir, state, current):
                raise run_record.StopRequested(f"{run_dir.name}: another process owns this launch")
            path = held.enter_context(versions.checkout(versions.pinned(state)))
            current["ak_checkout"] = state["ak_checkout"] = str(path)
            current.flush()
            os.environ[config.RUN_DIR_ENV] = str(run_dir)
            # a resume entering another version confirms there that this slot is still its own
            versions.enter(path, granted=grant(state) if sys.argv[1:3] == ["run", "resume"] else None)
    if prior is not None:
        prior.update({key: state[key] for key in (
            "ak_checkout", "state", "run_depth", "parent_run", "queued_at", "slot_waiting", "slot_waited", "slot_started_at")
                      if key in state})
        for key in ("resume_from", "slot_wait_reason", "slot_wait_kind", *gate.SLOT_WAIT_CLOCK):
            prior.pop(key, None)
        clear_launch(prior)
    previous = getattr(_RUN_CONTEXT, "state", {})
    _RUN_CONTEXT.state = state
    try:
        yield
    finally:
        _RUN_CONTEXT.state = previous


# One run's memory, below the slice ceiling.  40% of that ceiling: a leak has to die
# inside its own scope, while the seat slice -- accounted apart, and with the higher
# weight -- is never the thing the kernel throttles.  Swap is capped at the same size
# so the excess cannot hide there.  4 GB is only the fallback where there is no
# ceiling to read.
RUN_MEMORY_DEFAULT_MB = 4096
RUN_MEMORY_SHARE = 40


def memory_cap_mb(ceiling_mb=None):
    """The cap for one run, in mebibytes.

    `run_memory_max_mb` in the config, when it is set.  Otherwise 40% of the
    slice's MemoryMax, with no top: a larger machine grows the slice, and the
    run's share grows with it.  No ceiling at all -- a host with no drop-in, a
    Mac -- falls back to 4 GB, which is still below an uncapped user unit.  The
    share is integer arithmetic so 40% of an odd ceiling does not drift.
    """
    configured = config.run_memory_max_mb()
    if configured is not None:
        return configured
    if ceiling_mb is None:
        ceiling_mb = orch.slice_memory_max_mb()
    if (isinstance(ceiling_mb, (int, float)) and not isinstance(ceiling_mb, bool)
            and ceiling_mb > 0):
        return max(1, (int(ceiling_mb) * RUN_MEMORY_SHARE) // 100)
    return RUN_MEMORY_DEFAULT_MB


def give_way(state, log):
    """Hold the runs under what ak's slice's ceilings leave the seats: its memory, and its tasks."""
    _give_way_memory(state, log)
    _give_way_tasks(log)


def _memory_turn(wait=True):
    """One decision on the runs' MemoryHigh at a time, the tick's or `ease_memory`'s, from its
    measuring to its setting.  Held for nothing else, so the tick waits seconds here at most."""
    return config.seat_file_lock(config.STATE / "runs-memory.lock", wait)


def _memory_room(state):
    """(ak's slice's ceiling, what the seats hold, what they and their margin leave the runs) in MB,
    or None where no ceiling is set or its use is unread.  `state` holds the last tick's measure."""
    ceiling = orch.slice_memory_max_mb()
    held = host.charged_mb(orch.slice_cgroup())
    if ceiling is None or held is None:
        return None
    seats = int(held - (host.charged_mb(orch.run_slice_cgroup()) or 0))
    grown = seats - state.get("seats_mb", seats)
    return ceiling, seats, ceiling - seats - max(ceiling // 20, grown)


def _give_way_memory(state, log):
    """Hold the runs under what ak's slice's ceiling leaves once the seats have theirs.

    At the slice's MemoryMax every allocation in it reclaims first, so a seat drawing a scroll
    waited behind the runs' memory: 29 s for a wheel notch (27 Oct 2026).  MemoryHigh on the
    runs slice makes the runs reclaim and throttle themselves instead, and keeps the slice under
    its max.  The seats are whatever the slice holds outside the runs.  The margin is what the
    seats grew by since the last tick, a twentieth of the ceiling at least: MemoryHigh is a
    throttle, not a wall, and runs overshoot it by what they allocate before reclaim catches up.
    Never under one run's cap, so an admitted run can always finish; past that, seats can wait
    again.  Set for this boot only, since the value is only true now; no ceiling sets nothing.
    """
    with _memory_turn():
        measured = _memory_room(state)
        if measured is None:
            return
        ceiling, state["seats_mb"], room = measured
        high = max(memory_cap_mb(ceiling), room)
        set_property(orch.run_slice_name(), "MemoryHigh", f"{high}M", log)


def ease_memory(load_state, log):
    """Raise a MemoryHigh the runs stand still at, from a firing that finds another tick at work.

    That tick may itself be waiting on a run the mark throttles, and then never reaches
    `_give_way_memory`: a run entirely in swap held history.lock, the tick and thirty more
    processes behind it, until the mark was set anew (Dec 2026).  So this waits for nothing, and
    leaves the runs to that tick unless every reading is there and says they hold more than the
    mark with no cache left to give, and stall past admission's limit.  It only raises, and never
    into the seats' margin or the host's reserve: no floor of one run's cap here, as the next tick
    sets that.  A mark still under what the runs hold would free nothing, so none is set.
    """
    with _memory_turn(wait=False) as ours:
        if not ours:
            return
        state = load_state()    # once the turn is ours: a tick may just have saved its measure
        held, high, stalled = host.memory_throttle(orch.run_slice_cgroup())
        free, total = host.memory_mb("MemAvailable"), host.memory_mb("MemTotal")
        if not (all(map(host._usable_mb, (state.get("seats_mb"), held, high, stalled, free, total)))
                and held > high > 0 and total > 0 and stalled > gate.MEMORY_PRESSURE_LIMIT):
            return
        measured = _memory_room(state)
        if measured is None or measured[1] < 0:     # a slice holding less than its runs: misread
            return
        raised = int(min(measured[2], high + free - config.min_free_mb(total)))
        if raised > held:
            set_property(orch.run_slice_name(), "MemoryHigh", f"{raised}M", log)


def _give_way_tasks(log):
    """Hold the runs' task cap so the seats keep half again what they hold now.

    cgroups have ceilings and no reservations, so all seats ever keep is what the runs' cap
    leaves: with runs at 70% of the slice and seats near their peak, a seat was refused a fork
    and four harnesses died mid-turn (30 Oct 2026).

    What they hold now, not the kernel's peak: a peak only rises until the slice is made anew,
    so one burst held the runs at a third of the ceiling while seats held under 2,000 tasks, and
    the runs were refused a fork 118 times (10 Nov 2026).  The drop-in's number is the room for a
    burst between two ticks; the tick only widens it while seats hold more, and puts it back the
    tick after they let go.  Half again: the seats' margin past what they hold.  Past it, a seat
    can be refused only while runs are at their cap, and the next tick lowers the cap.  A third:
    admitted runs can still finish.  Past that, seats can be refused again.  A tick rather than
    install.sh: install runs only on an update, and the seats' count moves at any time.
    Comparing with the cap the kernel holds each tick: a daemon-reload puts `weights.conf` back
    over the runtime value (`50-TasksMax.conf` sorts first), and the next tick restores it.  An
    owner's lower number in the drop-in stands.
    """
    ceiling = orch.slice_tasks()[1]
    if ceiling is None:
        return
    runs = orch.run_slice_cgroup()
    seats = host.children_tasks(orch.slice_cgroup(), leaving_out=runs)
    cap = min(orch.slice_ceiling(orch.run_slice_name()) or ceiling,
              max(ceiling // 3, ceiling - seats * 3 // 2))
    if cap != host.cgroup_tasks(runs)[1]:
        set_property(orch.run_slice_name(), "TasksMax", cap, log)


def set_property(unit, name, value, log):
    """Set one property of `unit` for this boot only; whether it was.  A failure is one WARN
    line."""
    try:
        done = gc.systemctl("set-property", "--runtime", unit, f"{name}={value}")
    except subprocess.TimeoutExpired:
        log(f"WARN {name} on {unit} was not set: systemctl did not answer")
        return False
    if done.returncode:
        log(f"WARN {name} on {unit} was not set: systemctl exited {done.returncode}")
    return not done.returncode


RUN_CPU_WEIGHT = 1    # the kernel's least


def own_unit(state):
    """The unit this process runs in where the record `state` names it the run's own, else None.
    The record names the unit bare, scope or service alike; the cgroup says which it is."""
    unit = Path(host.process_cgroup() or "").name
    return unit if unit in _scope_units(state.get("scope")) else None


def yield_cpu(unit, log):
    """Put a run's own `unit` in the kernel's idle class: it runs on what a line's check and a
    delivery leave, and a thread of theirs that wakes takes its core at once.

    A weight shares CPU over time; it does not decide who runs next.  A check's tests wake
    thousands of times a second, and beside runs at weight 40 each wake stood behind a run
    thread until its time slice ended: a check took 84 minutes beside busy runs, 43 beside none
    (13 Nov 2026).  Idle is read against the unit's siblings: runs share alike, and the runs'
    slice keeps its weight beside the seats'.  A slice has that weight on each core by what its
    units there weigh, and an idle one weighs 3 where 100 weighs 1024: beside a check at 10000
    the runs got 0.4 of 8 cores and seats' own tests 3.8; at `host.CPU_WEIGHT_MAX` 2.5 and 2.1,
    the check as fast as before (26 Dec 2026).  Asked of a running unit, not among its start's
    properties: a manager that does not know the word (systemd before 252) refuses a whole
    start, and here only the word, at no WARN line, as the unit then has a run's weight.
    """
    if not set_property(unit, "CPUWeight", "idle", lambda _: None):
        set_property(unit, "CPUWeight", RUN_CPU_WEIGHT, log)


def weighs_first(state):
    """A seat marked first, an approved change in this process, or a green delivery."""
    return (state.get("priority_pid") == (state.get("pid") or 0)
            or landing.green_delivery(state.get("waiting_on") or {}) or transitions.launched_first(state))


def weigh(unit, state, log):
    if weighs_first(state):
        set_property(unit, "CPUWeight", host.CPU_WEIGHT_MAX, log)
    else:
        yield_cpu(unit, log)


def run_scope_limits(ceiling_mb=None, *, cap_mb=None, cpu_weight=RUN_CPU_WEIGHT):
    """(cap in MiB, systemd properties) for one run scope.

    I/O weight stays above the seats', and swap is capped at a quarter of the memory
    cap (`host.swap_allowance_mb`), as a seat's is and as admission allows a slice: room for
    the cold pages an idle process parks there, never for a runaway.  With swap as large as
    the cap, a lander and several runs sat at both caps for hours, paging their test pieces in
    and out, until the host's load reached 290 (24 Oct 2026); a piece that overruns its
    memory should end quickly and be rerun.  OOMPolicy=continue, where the manager takes
    it, has the kernel end only the process that grew, not the whole scope: the
    loop, its harness session and its worktree go on, and `memory_cap_note` says
    so.  The properties are what `systemd-run -p` takes; the cap is what the
    receipt records, so the reason can still name the number after the process
    that knew it is gone. A lander supplies its recorded suite need as `cap_mb`,
    and its own CPU weight, above every run's.
    """
    cap = memory_cap_mb(ceiling_mb) if cap_mb is None else cap_mb
    return cap, ("-p", f"CPUWeight={cpu_weight}", "-p", "IOWeight=40",
                 "-p", f"MemoryMax={cap}M", "-p", f"MemorySwapMax={host.swap_allowance_mb(cap)}M",
                 *(("-p", "OOMPolicy=continue") if orch.scope_oom_policy() else ()))


def run_placement(run_dir, previous):
    """(unit, cap in MiB, properties): where a run goes, in `--bg` and in the foreground alike.

    Its own `agentkit-run-<id>` in the runs slice, under `run_scope_limits`.  A name an earlier
    attempt's scope may still hold is not reused, unless that attempt left its claim: then
    `start_in_slice` reads the claim and asks the manager about it before anything starts.
    """
    unit = f"agentkit-run-{run_dir.name}"
    if scope_is_real(previous.get("scope")) and not (config.TMP / f"{unit}.placed").exists():
        unit = orch.next_scope_unit(unit)
    cap, properties = run_scope_limits()
    return unit, cap, properties


def place_here(run_dir, log):
    """Put a foreground run's own process where `--bg` puts its child; the record, or None.

    Nothing new is started: the user manager moves this very process into the run's scope,
    so the terminal keeps its output and its Ctrl-C, and the pid on the receipt stays the
    run's.  Where no scope can be made the run goes on here as it always did, and the log
    says why.  Only a process that is this one run is moved: `ak` itself, never a caller
    that imported this module (a test), and from its main thread, never a job's, whose
    process all its tasks share.  One already in the scope its receipt names -- a recovery
    the tick placed -- is where it belongs.
    """
    if (Path(sys.argv[0]).resolve() != (config.REPO / "bin" / "ak").resolve()
            or threading.current_thread() is not threading.main_thread()):
        return None
    with run_record.record(run_dir) as state:
        if state.stopped or any(host.cgroup_contains(f"/{unit}")
                                for unit in _scope_units(state.get("scope"))):
            return None
        placement, cap, placed = {}, None, False
        try:
            unit, cap, properties = run_placement(run_dir, state)
            placed = orch.scope_self(unit, orch.run_slice_name(), properties, placement)
        except OSError as exc:
            placement = {"scope": "none", "scope_reason": str(exc)}
        state.update(scope=placement["scope"], scope_reason=placement.get("scope_reason"))
        remember_memory_cap(state, placement, cap)
    if placed:
        try:
            os.nice(10)   # the work `--bg` puts in a scope runs under `nice -n 10`
        except OSError:
            pass          # a priority it may not lower is no reason to leave the scope unsaid
    log(f"scope: {scope_line(state)}")
    return dict(state)


def remember_memory_cap(state, placement, cap):
    """Record the cap only on a scope that was actually given one."""
    scope = placement.get("scope") if isinstance(placement, dict) else None
    if scope_is_real(scope):
        state["memory_cap_mb"] = cap
    else:
        state.pop("memory_cap_mb", None)
    return state


def seat_launch(state):
    """Whether the tick launched that run for a seat (`launch_for_seat`): a fix run
    (`followup`), whose receipt names the seat and its
    lists, and which descends from nothing that launched it; or a failed night's fix (`night`),
    the same with its lists from the defaults and no seat."""
    return bool(state.get("followup") or state.get("night"))


def _bound_lists(source):
    """Role lists kept on a seat launch's receipt: non-empty builders, and any reviewer list
    including `[]` so review stays off."""
    return {role: list(source[role]) for role in ("workers", "reviewers")
            if isinstance(source.get(role), list) and (source[role] or role == "reviewers")}


def launch_for_seat(directory, state, origin, cfg=None, opts=None, task_file=None,
                    pick_first=False):
    """Launch the task.md in that new run directory, or the pull request's review `opts` name,
    as the tick does for a seat, the one `state` was launched from: `origin` on its receipt
    says why (`seat_launch`), with the seat's lists now, the given run's only for a seat with
    no record of its own -- checked against the config now, as that run's may predate a model
    it names -- and `opts` over the defaults.  `pick_first` is for a launch nothing takes up
    once its child is refused: a pick no launch can make raises here, for the caller to try again
    (`preset_models`)."""
    session = launched_session(state)
    try:
        now = config.load()
        lists = (config.load_session(now, session, required=False) if session
                 else None) or state
    except config.Error:
        now, lists = None, state
    receipt = {**origin, "launched_session": session,
               **_bound_lists(lists),
               **(config.run_marks(now, lists) if now else {}),
               **({"notify_sink": state["notify_sink"]} if state.get("notify_sink") else {})}
    opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
            "--no-worktree": False, "--no-merge": False, **(opts or {}), "--bg": True}
    prepare(directory, opts, logger(directory), report_config(cfg), task_file=task_file,
            receipt=receipt)
    if pick_first:
        preset_models(report_config(cfg), opts, logger(directory), directory)
    spawn_bg(directory, ["--review-pr", opts["--review-pr"]] if opts["--review-pr"]
             else [str(directory / "task.md")])


def inherited_place(previous, transfer):
    """The place of a continuing wait or transferred launch, zero for a fresh start."""
    return transitions.first_queued(previous) if transfer or previous.get("state") == "queued" else 0


def spawn_bg(run_dir, argv, expected=None, park_as=False, checked=False):
    """Start `ak run <argv>` detached, from the record it reads under the recovery lock.

    `checked` tells an unstarted run's child that its launcher made `resume_run`'s task check.

    `park_as` is for a pass that parked the run itself and stamped its own retry: a launch
    that never starts puts that record back as read, inside the same hold that wrote the
    launch, so a write landing after the hold is never taken for this failure and undone.
    """
    log_path = run_dir / "log.txt"
    # on the install, whoever starts it: a run's own process runs the version it was admitted
    # on, and a launch from there would wait, pick up and be admitted by that version's rules;
    # `resume` and `merge` go back to the run's own version where `versions.pinned` keeps it
    # (`versions.dispatch`)
    env = dict(versions.unpinned(os.environ), **{
        config.RUN_DIR_ENV: str(run_dir), _RESUME_CHECKED_ENV: str(run_dir) if checked else ""})
    child = ([sys.executable, str(versions.live() / "bin" / "ak"), "run"]
             + [a for a in argv if a != "--bg"])
    with gate.slot_lock(run_dir):
        previous = run_record.read_state(run_dir) or {}
        if seat_launch(previous):
            # These are siblings owned by the seat, not descendants for the ending's
            # process sweep to kill or tests sharing its admission slot.
            for key in (worker.RUN_MARKER, "AK_PARENT_RUN", "AK_RUN_LOG", "AK_RUN_SCOPE",
                        config.UNATTENDED_ENV, config.JOB_DIR_ENV, "AK_RUN_ROLE"):
                env.pop(key, None)
            seat = launched_session(previous)
            if seat:
                env[config.SESSION_ENV] = seat
            else:
                env.pop(config.SESSION_ENV, None)
        if expected is not None and previous != expected:
            raise config.Error("the run changed while choosing recovery; select it again")
        if previous.get("state") == "stopped":
            # A stop won the race to this launch: report the deliberate end the way
            # every caller already reports a refused launch, instead of saving over
            # it and dying on the guard with a traceback no terminal could read.
            raise config.Error(f"{run_dir.name} was stopped before it could start; "
                               "nothing was launched")
        # A fresh launch already claimed any free slot. Transfer it to the child without
        # releasing it or moving behind later waiters while preflight was running.
        claimed = (argv[:1] != ["resume"] and previous.get("state") == "running"
                   and previous.get("pid") == os.getpid()
                   and previous.get("slot_waiting") is False)
        # Stamp this handoff's own grace clock and launcher evidence without altering queue place.
        now, owner = time.time(), run_record.process_owner()
        handoff = pending_handoff(previous)
        state = {**previous, "run_id": run_dir.name, "state": "running" if claimed else "queued",
                 "queued_at": inherited_place(previous, claimed or handoff) or now,
                 "slot_waiting": not claimed, "launch_pending": True, "launch_started_at": now,
                 "launch_owner": owner, **owner}
        # a new loop, held by no backoff of the last one's: a child that dies before adopting
        # this record dies a death of its own (`watch.dead_loop`)
        state.pop("resume_after", None)
        state.setdefault("scope", None)
        state.setdefault("run_depth", run_depth())
        if previous.get("state") != "queued":
            state.pop("slot_waited", None)
        if claimed or previous.get("state") != "queued" or not previous.get("slot_waiting"):
            for key in gate.SLOT_WAIT_CLOCK:
                state.pop(key, None)
        env["AK_RUN_DEPTH"] = str(state["run_depth"])
        if argv[:1] == ["resume"]:
            state["resume_from"] = ((previous.get("resume_from") or "interrupted")
                                    if previous.get("state") == "queued"
                                    else previous["state"])
            if not versions.pinned(state):
                state.pop("ak_checkout", None)
        run_record.save_state(run_dir, state)
        try:
            unit, cap, properties = run_placement(run_dir, previous)
            # Into agentkit's slice, like every other agent process: a run started from a seat
            # is already inside it, and one started from the owner's own shell -- or by a tick
            # from cron -- would otherwise be the one heavy thing on the machine with no
            # ceiling over it.  The pid that comes back is the one really doing the work.
            placement = {}
            # kept past a death: the reaper reads there whether the memory cap ended it, then stops it
            pid = orch.start_in_slice(
                child, unit, env, log_path,
                log=note_in(log_path), target_slice=orch.run_slice_name(),
                properties=properties,
                nice=True, placement=placement, ends=False)
            # The child waits on this lock before adopting the receipt. The parent can never
            # overwrite a running child's state, and reaping sees the child, not its launcher.
            state.update(run_record.process_owner(pid), scope=placement.get("scope"),
                         scope_reason=placement.get("scope_reason"))
            remember_memory_cap(state, placement, cap)
            state["launch_pending"] = False
            state.pop("reservation_pending", None)
            adopt_launch(state, drop_owner=False)
            run_record.save_state(run_dir, state)
            update_scope_line(run_dir, state)
        except (OSError, config.Error) as exc:
            reason = f"Could not launch the run: {exc}"
            if park_as or (handoff and previous.get("slot_waiting")):
                state = previous
            elif previous.get("slot_waiting"):
                state = {**previous, "pid": None, "process_identity": None,
                         "launch_pending": False, "launch_error": reason}
                clear_launch(state, keep_pending=True)
            else:
                # interrupted, an errored run would pin again the version that erred
                if not versions.pinned(previous):
                    previous.pop("ak_checkout", None)
                if not handoff:
                    clear_launch(previous)
                state = interrupt(previous, reason)
            run_record.save_state(run_dir, state)
            update_scope_line(run_dir, state)
            raise config.Error(reason) from exc
    print(run_dir.name)
    print(run_dir / "result.md")
    return 0


def note_in(path):
    """A logger for a launch that has nobody to print to: one line in the work's own log.

    A detached start has no terminal and no tick behind it, and a placement that had to fall
    back is exactly the kind of thing to find later in the log of the run it was for.
    """
    def note(message):
        try:
            with Path(path).open("a") as fh:
                fh.write(shown(f"[{datetime.now():%H:%M:%S}] {message}\n"))
        except OSError:
            pass
    return note


def lone_run():
    """Whether this process is one run's `ak`: not a job, whose tasks share one process, nor a
    caller that imported this module (a test)."""
    return (not getattr(jobs._JOB_MUTE, "depth", 0)
            and threading.current_thread() is threading.main_thread()
            and Path(sys.argv[0]).resolve() == (config.REPO / "bin" / "ak").resolve())


def foreground_cli(run_dir):
    return lone_run() and not log_is_stdout(run_dir)


def starved(exc):
    """Whether `exc` is a host with no room left to start a thread or a process: the host's for
    a moment, not the run's.  The thread's is told by its message alone, as Python raises no
    type of its own for it."""
    return ((isinstance(exc, BlockingIOError) and exc.errno == errno.EAGAIN)
            or (type(exc) is RuntimeError and str(exc) == "can't start new thread"))


def end_starved(exc, log, run_dir=None):
    """End this process at once, its record reading as a loop that died, which the tick carries
    on (`watch.resume_dead_loops`): on 30 Oct 2026 a full task table ended 44 runs in `error`
    that a resume by hand carried on.  With `run_dir`, an ending the record had saved, a PASS
    not yet delivered say, reads `running`, as the `error` this replaces would have replaced
    it, and a run with no worktree yet reads as the slot wait it was, the one that pass takes
    up with nothing to continue into; a stop stays.  `os._exit` runs no `finally`, as one may
    want a task itself.  Returns where this process is not one run's `ak` (`lone_run`):
    exiting would end the others too."""
    if not lone_run():
        return
    if run_dir is not None:
        with run_record.record(run_dir) as state:
            if state.stopped:
                pass
            elif not state.get("worktree"):
                state.update(state="queued", slot_waiting=True)
            elif state.get("state") not in run_record.ACTIVE:
                state["state"] = "running"
    log(f"{exc!r}: no room to start a thread or process; the tick carries the run on")
    os._exit(os.EX_TEMPFAIL)


def launch_session(run_dir):
    """The owner captured by the parent before preflight, including an explicit no-seat."""
    state = run_record.read_state(run_dir) or {}
    return (state["launched_session"] if "launched_session" in state else
            config.current_session())


def launch_lists(cfg):
    """The lists a launch binds (`capture_launch`), but for one the tick makes for a seat
    (`seat_launch`): the seat's this runs in, a `reviewers` of `[]` too, which turns review off
    (`run_record.review_off`), else [defaults] as a run binds them (`config.run_defaults`), with
    what each model is and runs at.  A job's loop asks its pair of them before its task's run
    exists, so the two read the same lists alike.  None without a config."""
    if cfg is None:
        return {}
    active = config.active_session(cfg)
    selection = active or config.run_defaults(cfg)
    workers = config.workers(cfg) if config.current_session() else None
    groups = {"workers": workers} if workers else {}
    if "reviewers" in selection:
        groups = {role: list(selection[role]) for role in ("workers", "reviewers")}
    if active and active.get("orchestrator"):
        # Captured at launch so an incomplete preflight never reads a later seat edit.
        groups["launched_orchestrator"] = active["orchestrator"]
    # what each of them is and runs at, as bound as whom (Loop)
    return {**groups, **config.run_marks(cfg, selection)}


def _capture_matches_plan(receipt, opts, task_file):
    return bool(task_file and "plan_line" not in receipt and from_seat()
                and not seat_launch(receipt) and not (opts or {}).get("--review-pr")
                and run_kind(receipt) == "task")


def capture_launch(run_dir, opts=None, job_id=None, cfg=None, task_file=None, receipt=None):
    """The owner, and whether anybody owns this launch at all.

    `unattended` is the run nobody started: no seat, and no terminal either, because a worker
    or a done-when command below another run started it.  Nothing is told about it and the
    menu does not offer it -- `ak run status` has it, though never the smoke suite's own runs.

    The session's role lists and efforts go on the receipt here too: later edits cannot widen
    a run's choices or move its efforts. Defaults with separate reviewers bind both lists
    outside a session as well; old selections keep their original receipt shape.

    A job names itself here, in the same write as the scheduler pid the receipt
    records: a stop must recognise one of its tasks and spare the scheduler.

    The task file it was launched from goes on too, because the run keeps only a copy:
    where the file lives is what files a scratch run's seat under a project (`run_project`).

    Returns its directory and any refusal for another run on its pull request.
    """
    if receipt is None:
        receipt = (run_record.read_state(run_dir) or {}) if run_dir else {}
    # launched by the tick for a seat: the receipt says whose, and which lists, and no slot
    # is reserved before the launch
    bound = seat_launch(receipt)
    session_at_launch = receipt["launched_session"] if bound else config.current_session()
    if bound:
        # It keeps the lists launch_for_seat bound when it wrote the receipt.
        groups = _bound_lists(receipt)
        receipt = {key: value for key, value in receipt.items()
                   if key not in ("workers", "reviewers")}
    else:
        groups = launch_lists(cfg)
    url = (opts or {}).get("--review-pr")
    plan_line = receipt.get("plan_line")
    path = run_dir / "task.md" if run_dir else (Path(task_file) if task_file else None)
    match = _capture_matches_plan(receipt, opts, task_file)
    if match or not run_dir:
        text = path.read_text()
        meta, body, title = taskfile.parse_task(path, text)
    pinned = False
    if match:
        cmds = taskfile.done_when(body, path)
        repo, pinned = run_repo(receipt, path, meta, task_file), True
    elif not url and "scratch" not in receipt and path and path.is_file():
        # Pin the launch checkout on the first receipt so an exit before preflight cannot
        # lose an inherited checkout or relative `repo:` to a resumer's working directory.
        if "repo" in receipt:
            repo, pinned = receipt_repo(receipt), True
        else:
            try:
                task_meta = meta if not run_dir else taskfile.parse_task(path)[0]
                repo, pinned = task_repo(task_meta, path, task_file or receipt.get("task_file")), True
            except (config.Error, Stopped, OSError):
                pass
    fresh = run_dir is None and not job_id and not url
    with launch_admission(1 if fresh else 0):
        if match:
            plan_line, plan_check = claim_plan_match(
                session_at_launch, Path(task_file), cmds,
                claimed_plan_lines(session_at_launch), repo=repo)
            if run_dir is None and not plan_line and len(taskfile.group_commands(cmds)[0]) <= taskfile.MAX_CHECKS:
                raise config.Error(missing_plan_line(task_file))
        if run_dir is None:
            run_dir = jobs.job_allocate_run_dir(title)
            (run_dir / "task.md").write_text(text)
        # two runs on one PR both land it, and the second fails on a head the first moved: read
        # under the lock its receipt is written in, so of two launches at once the second sees
        # the first
        wanted = transitions.pr_key(url)
        going = wanted and next((other["run_id"] for directory, other in run_record.unended()
                                 if directory.name != run_dir.name
                                 and wanted in transitions.pr_keys(other)), None)
        state = stamp_origin({**receipt, "run_id": run_dir.name, "state": "queued", "verdict": None,
                         "launched_session": session_at_launch, "plan_line": plan_line,
                         "started_at": time.time(),
                         "queued_at": time.time(), "slot_waiting": True,
                         "run_depth": 0 if bound else run_depth(),
                         "parent_run": None if bound else os.environ.get("AK_PARENT_RUN"),
                         "reservation_pending": True,
                         "unattended": not session_at_launch and config.unattended(),
                         **run_record.process_owner(), "launch_opts": opts or {},
                         **groups,
                         "review_pr": (opts or {}).get("--review-pr"), "reported": False,
                         # launched under the rule: one of its checks must fail on base
                         # (`fails_on_base`), unless its receipt holds the proof -- a repair's,
                         # from the lander; a PR review's proof is its plan's lines
                         "base_proof": None if (opts or {}).get("--review-pr")
                                       else receipt.get("base_proof") or "owed"})
        if pinned:
            state["repo"] = str(repo) if repo else None
            state["scratch"] = repo is None
        if match:
            # Keep an explicit miss on single launches so a later plan edit cannot rescue it,
            # while leaving unmatched legacy job steps unrestricted.
            if plan_check is not None or job_id is None:
                state["plan_check"] = plan_check
        if job_id is not None:
            state["job_id"] = job_id
        if task_file is not None:
            state["task_file"] = str(task_file)
        if (opts or {}).get("--first"):
            state["first"] = True
        if not bound:
            # A fix run waits for its slot from its first record on: whatever cuts its handoff
            # off before the launch, it is a slot wait, which the tick resumes.
            gate.claim_slot(state, launch=True)
        run_record.save_state(run_dir, state)
    history_start(state)
    redress_seat(session_at_launch)   # the seat's bar says it from the start
    return run_dir, (f"run {going} on {url} has not ended; "
            f"`ak wait {going}`, then launch again if it is still needed") if going else None


def preset_models(cfg, opts, log, run_dir):
    """Pick executor/reviewer in the parent, saving them for the --bg child to adopt.

    The seat's terminal can only name the models if they are picked where the
    terminal is. The child validates the saved executor as on resume and uses the
    launch order if it needs to pick a reviewer again.
    (None, None) when nothing can be picked yet -- spent providers, a stopped probe
    -- and the child then picks exactly as it always did, so a launch that cannot
    be named yet still starts unnamed.  A pick no launch can make is refused here, and
    no child starts.
    """
    try:
        providers = collect_usage(cfg)
        state = run_record.read_state(run_dir) or {}
        workers, reviewers = run_workers(cfg, state), state.get("reviewers")
        want_review = False if run_record.review_off(state) else opts["--review"]
        try:
            executor, reviewer = pick_models(cfg, providers, opts["--exec"], want_review,
                                             log, quiet=True, workers=workers, reviewers=reviewers,
                                             draw=run_dir.name)
        except QuotaDry:
            refusal = run_refusal(cfg, providers, workers, opts["--exec"], want_review,
                                  reviewers)
            if not refusal:
                raise
            raise config.Error(refusal) from None
    except config.Error as exc:
        refused(run_dir, exc, log, cfg, printed=True)    # only the seat's own `ak run` asks
        raise
    except Exception:  # noqa: BLE001 - the child reproduces any real failure itself
        return None, None
    run_record.save_state(run_dir, {**(run_record.read_state(run_dir) or {}),
                         "launch_executor": executor, "launch_reviewer": reviewer})
    return executor, reviewer


def preset_review_model(cfg, opts, workers=None, *, reviewers=None, writer=None, draw=None):
    """The reviewer for a --review-pr launch, picked in the parent, or None.

    Same shape as the pick inside review_pr, minus the checkout the parent has not
    done: an explicit --review, else the first reviewer in the order.  A bare None
    means the child picks exactly as it always did; an explicit one that cannot run is
    refused here.  `writer`, the seat's own PR's orchestrator as preflight recorded it,
    is picked beside as the child picks beside it, so the launch line names the
    reviewer the child will keep, and `draw`, the run's id, draws as the child does.
    """
    workers, reviewers = config.role_groups(cfg, workers, reviewers)
    if reviewers is not None:
        refuse_outside_group(cfg, opts["--review"], reviewers, "reviewer")
    try:
        providers = collect_usage(cfg)
        order = reviewer_order(cfg, writer, ready_order(
            cfg, providers, reviewers if reviewers is not None else workers,
            role="reviewer", quiet=True, writers=writer, draw=draw))
        if not opts["--review"]:
            return order[0] if order else None
        config.model(cfg, opts["--review"])
    except Exception:  # noqa: BLE001 - the child reproduces any real failure itself
        return None
    refuse_unready(cfg, providers, opts["--review"], "reviewer")
    if writer:
        review_providers(cfg, writer, opts["--review"])
    return opts["--review"]


def refused(run_dir, exc, log, cfg, printed=False):
    """A launch refused before it ran ends as any run does: recorded, its result written, and
    its seat told -- by the `ak run` the seat typed itself when `printed`, which prints the
    refusal where it was asked (`printed_at_launch`), else by a hand-back."""
    state = mark_state(run_dir, "error", str(exc), log)
    record_result(run_dir, state, log, cfg, again=not isinstance(exc, Refused))
    if printed:
        printed_at_launch(run_dir, state, log)
    else:
        announce_safely(state, run_dir, log, cfg)


def refused_in_line(run_dir, exc, cfg, validate):
    """`refused` for a launch another may take while it is judged: its ending and result go only on
    the receipt `validate` accepts.  What they and the hand-back say waits until their locks are
    released, then reaches the log only while that ending stands."""
    lines, handed = [], []
    with _own_receipt(run_dir, validate):
        state = mark_state(run_dir, "error", str(exc), lines.append, redress=False)
        record_result(run_dir, state, lines.append, cfg, again=False)

    def ended(current):
        if not current or current.get("state") != "error" or not same_attempt(state, current):
            raise run_record.StopRequested

    log = _guarded_logger(run_dir, ended, ending=True)
    redress_launcher(state)
    with suppress(run_record.StopRequested):
        for line in lines:
            log(line)
        announce_safely(state, run_dir, handed.append, cfg)
        for line in handed:
            log(line)


def launch_checkout(task_path=None, task_file=None, pr=None):
    """Refuse ambiguous discovery immediately. Preflight records other repository errors."""
    try:
        if pr:
            owner, name, _ = PR_PARTS.match(pr).groups()
            checkout = local_checkout(f"{owner}/{name}")
        else:
            path = Path(task_path).expanduser().resolve()
            checkout = task_repo(taskfile.parse_task(path)[0], path, task_file)
    except _CheckoutLookupFailed:
        raise
    except Exception:
        checkout = None
    return checkout


def launch_policy(checkout, pr=None):
    if checkout:
        rules_tip(checkout)
    numbers = config.policy(checkout)
    if not pr and numbers["executor_lines"] == 0:
        raise Refused(f"executor_lines = 0: {config.EXECUTORS_OFF}")
    return numbers


def bind_policy(run_dir, receipt, checkout, pr=None, *, validate=None):
    """A launch can stop after pinning its checkout but before saving its limits."""
    if not receipt.get("policy"):
        numbers = launch_policy(checkout, pr)
        with _own_receipt(run_dir, validate), run_record.record(run_dir) as state:
            state["policy"] = numbers
        receipt["policy"] = numbers


def launch_refusal(meta, cmds, task_path, cfg, checkout):
    """Why a fresh task cannot start as written, or None, asked before anything is allocated
    for it: the file's own rules under the review budget in force (`taskfile.launch_refusal`),
    and a `from:` branch whose change spent that budget, for a run that reviews (`review_off` of
    the lists it binds, `launch_lists`).  Only recorded verdicts count there (`reserved=False`),
    as a round under way comes back should its run end without one; the run reads the budget
    again as it starts.  A branch that is not there is preflight's to refuse (`from_refusal`)."""
    numbers = launch_policy(checkout)
    budget = numbers["review_rounds"]
    refusal = taskfile.launch_refusal(meta, cmds, budget)
    branch = (meta.get("from") or "").strip()
    if (refusal or not branch or not checkout
            or run_record.review_off({**launch_lists(cfg), "policy": numbers})
            or from_refusal(task_path, branch, checkout, False)):
        return refusal
    change = change_on(branch, checkout)
    return change and round_budget(budget, budget, change=change, what=f"branch {branch}",
                                   reserved=False)[1]


def settle_checkout(run_dir, opts, state=None, meta=None, *, inherit_cwd=True, validate=None):
    """Pin where a task run works on its receipt before policy, contract or check rules can fail:
    only the launching process stands in an inherited checkout or resolves a relative `repo:`."""
    state = run_record.read_state(run_dir) or {} if state is None else state
    task_path = run_dir / "task.md"
    settled = "scratch" in state
    if settled and "project" in state and "no_merge" in state:
        return receipt_repo(state, task_path), state
    if meta is None:
        meta = taskfile.parse_task(task_path)[0]
    repo = (receipt_repo(state, task_path) if settled
            else task_repo(meta, task_path, state.get("task_file"), inherit_cwd=inherit_cwd))
    checkout = task_project(repo if meta.get("repo") else None, state.get("task_file"))
    with _own_receipt(run_dir, validate) as receipt:
        receipt.update(repo=str(repo) if repo else None, scratch=repo is None,
                       no_merge=bool(opts.get("--no-merge")) or repo is None,
                       project=str(checkout) if checkout else None)
        run_record.save_state(run_dir, receipt)
    return repo, receipt


@_run_env_if_pr
def prepare(run_dir, opts, log, cfg=None, job_id=None, task_file=None, receipt=None,
            printed=False, *, contract_checked=False):
    fresh = run_dir is None
    initial = (receipt if receipt is not None
               else (run_record.read_state(run_dir) or {}) if run_dir else {})
    run_dir, taken = capture_launch(run_dir, opts, job_id, cfg, task_file, receipt)
    log = log or logger(run_dir)
    try:
        if taken:
            raise config.Error(taken)
        pr = opts.get("--review-pr")
        saved = {**(receipt or {}), **(run_record.read_state(run_dir) or {})}
        checkout = (launch_checkout(pr=pr) if pr
                    else settle_checkout(run_dir, opts, saved)[0] if (run_dir / "task.md").is_file()
                    else None)
        bind_policy(run_dir, saved, checkout, pr)
        checked = contract_checked or (
            "scratch" not in initial and "scratch" in saved
            and _capture_matches_plan(initial, opts, task_file))
        preflight(run_dir, opts, log, contract_checked=checked,
                  trial_checkout=checkout if pr else None)
    except run_record.StopRequested:
        if not fresh:
            raise
        print(stop.stop_line(run_dir.name, {}))
        return None
    except (Stopped, config.Error, OSError) as exc:
        # The launch receipt is already visible to `r`; a launch refused at its receipt (another
        # run on its PR) or in preflight must not leave it queued forever, or lose the seat it
        # belonged to before the check began.  It is an ending like any other, so a result is
        # written and the seat that launched it hears why -- a hand-back naming a result.md
        # nothing wrote is no hand-back.  Repository discovery that never answered (`Stopped`)
        # did nothing, so relaunch is its recovery.
        refused(run_dir, exc, log, cfg, printed)
        raise
    return run_dir


class Refused(config.Error):
    """A rule refusing the launch (`preflight`, and the run again as it starts), where any other
    error is a read that failed: only a rule refuses a launch already waiting for its slot
    (`judge_queued`), and its result names no relaunch (`record_result`)."""


@_run_env_if_pr
def judge_queued(run_dir, opts, log, cfg, validate=None):
    """The exit code of a launch waiting for its slot that ended here, else 0: refused by a rule of
    the agentkit installed now, or no longer the one `validate` accepts, which is left as found.
    A waiting launch moves to new code (`pickup_while_queued`), and the launch's
    refusals (`preflight`) are judged again once for each version it waits on, so a rule
    landing while it waits refuses it then, not when a slot comes.  A read that failed, of
    GitHub or of git, refuses nothing; the next version, or the run itself, asks again."""
    state = run_record.read_state(run_dir) or {}
    now = started_on()
    if state.get("state") != "queued" or not now or state.get("judged_on") == now:
        return 0
    try:
        try:
            preflight(run_dir, opts, log, inherit_cwd=False, validate=validate)
        except Refused as exc:
            if validate:
                refused_in_line(run_dir, exc, cfg, validate)
            else:
                refused(run_dir, exc, log, cfg)
            return 2
        except (config.Error, OSError):
            with _own_receipt(run_dir, validate):   # nor does it launch a run lost as it read
                pass
    except run_record.StopRequested:
        return 1 if validate else 2
    return 0


@_run_env_if_pr
def preflight(run_dir, opts, log, *, contract_checked=False, inherit_cwd=True, validate=None,
              trial_checkout=None):
    """A compact launch receipt, also printed by the foreground parent of a background run.
    What it settles is saved only on a receipt `validate`, where given, accepts (`_own_receipt`)."""
    # the agentkit whose refusals these are, read before they are: a version installed while
    # they run judges the launch again
    version = installed_head()
    url = opts.get("--review-pr")
    alongside, checked = None, False
    if url:
        info = pr_view(url)
        owner, name, number = PR_PARTS.match(url).groups()
        state = run_record.read_state(run_dir) or {}
        # a config that cannot be read refuses the launch rather than judge the PR external,
        # and a writer already on the record stays there
        # whatever the config says of its model now: only a probed writer is written down
        is_own, orch, effort = pr_writer(config.as_launched(config.load(), state), state,
                                         state.get("launched_session"), info["author"])
        # `own_pr` puts a seat's own PR ahead of whatever is new (`gate.slot_order`), so a new launch
        # is saved without it and takes its seat's turn; the review writes it as it starts.  53 such
        # PRs got a first slot in six hours of 26 Dec 2026, and three tasks did.  A mark already on
        # the record stays, so what an older ak launched keeps its place.  The record says it, not
        # the order: of two versions' waiters that sort differently, each would wait for the other.
        # A record naming no writer says whose the PR is by the mark alone.
        with _own_receipt(run_dir, validate) as current:
            state = current if validate else state      # a stop since that read still ends a direct launch
            state["title"] = f"Review PR #{number}: {info['title']}"
            state.setdefault("own_orchestrator", orch if is_own else None)
            state.setdefault("own_orchestrator_effort", effort if is_own else None)
            saved, state = state, {"own_pr": is_own, **state}
            run_record.save_state(run_dir, saved if state["own_orchestrator"] else state)
        written = False
        while written is False:
            # The receipt's lock comes before history's, so once it is the writer it may only stat the
            # receipt: one written since is judged again out here, where a lost launch ends.
            with _own_receipt(run_dir, validate):
                stamp = _receipt_stamp(run_dir)
            written = history.update_run(
                state.get("run_id"), kind=run_kind(state), no_review=int(run_record.no_review(state)),
                log=log, check=validate and (lambda: _receipt_stamp(run_dir) == stamp))
        if is_own and not orch:
            raise Refused(f"no session record names the writer of this PR; "
                          f"review of the seat's own PR needs its orchestrator")
        if is_own:
            # the budget is the pull request's: earlier runs' rounds on it are spent
            why = own_pr_budget(url, run_dir)[1]
            if why:
                raise Refused(why)
            # ... and a PR off the default branch or too large for the seat is refused before it waits for a slot
            checkout, same_checkouts = _preflight_checkout(f"{owner}/{name}", log)
            why = own_pr_base_refusal(checkout, number, info["baseRefName"])
            if why:
                raise Refused(why)
            head = info["headRefOid"]
            fetch_pr(checkout, number, info["baseRefName"], log)
            target_sha = git(checkout, "rev-parse", f"origin/{info['baseRefName']}^{{commit}}")
            base_sha = git(checkout, "merge-base", target_sha, head)
            why = (unanswered_head(checkout, head) or (own_pr_first_review(
                checkout, url, number, base_sha, target_sha, head, run_dir) or (0, None))[1])
            if why:
                raise Refused(why)
        repo, base, target = f"{owner}/{name}", info["baseRefName"], info["baseRefName"]
        if run_record.review_off(state):
            method, action = "squash", f"{url} at {info['headRefOid']}; no review; land on its checks"
        elif is_own:
            method, action = ("squash",
                              f"review {url} at {info['headRefOid']}; merge on PASS with green checks")
        else:
            method, action = ("none (review only)",
                              f"review {url} at {info['headRefOid']}; publish findings")
        commands = "AGENTS.md tests: command from the target, else the PR checkout"
    else:
        meta, body, title = taskfile.parse_task(run_dir / "task.md")
        with _own_receipt(run_dir, validate) as state:
            state["title"] = title
            run_record.save_state(run_dir, state)
        repo, receipt = settle_checkout(run_dir, opts, state, meta, inherit_cwd=inherit_cwd, validate=validate)
        bind_policy(run_dir, receipt, repo, validate=validate)
        # The contract first, so that refusal comes before any other.  A read that fails refuses
        # nothing (`judge_queued`), and one that passes is recorded as checked only once every
        # check after it passes too: until then it is read again each time the run is judged in
        # line and as it starts (`loop`).
        checked = contract_checked or receipt.get("contract") == "checked"
        if not checked:
            try:
                require_project_contract(repo)
            except Refused:
                raise
            except (config.Error, OSError) as exc:
                log(f"project contract owed: {exc}")
            else:
                checked = True
        cmds = taskfile.done_when(body, run_dir / "task.md")
        base = (meta.get("base") or default_base(repo, log)) if repo else "none"
        target, method = meta.get("target") or base, meta.get("merge") or "squash"
        # the checks a round runs, settled as the loop settles them, against the same target
        every, once = taskfile.group_commands(round_commands(
            cmds, repo, target, scratch=repo is None, landing=not opts["--no-merge"]))
        refusal = (taskfile.checks_refusal(every)
                   or from_refusal(run_dir / "task.md", (meta.get("from") or "").strip(), repo,
                                   opts["--no-worktree"]))
        if not refusal:
            if "plan_check" in state:
                refusal = reserved_check_refusal(state, cmds, run_dir / "task.md")
            elif not state.get("job_id") and from_seat() and run_kind(state) == "task":
                refusal = served_line_refusal(state.get("task_file") or run_dir / "task.md", cmds, repo=repo)
        if refusal:
            raise Refused(refusal)
        commands = " ; ".join(every)
        if once:
            commands += f"{' ; ' if commands else ''}once: {' ; '.join(once)}"
        join_session_project(state.get("launched_session"))
        branch = (gitcall.current_branch(repo, gitcall.base_env(repo))
                  if repo and opts["--no-worktree"]
                  else f"new ak/{slugify(title)} branch (unique suffix if needed)")
        action = (f"push {branch} to origin (fork if needed); PR into {target}; merge after PASS"
                  if repo and not opts["--no-merge"] else
                  "no push or merge; local commits" if repo else "deliver scratch workspace files")
        ignore_time_keys(run_dir, meta, log)
        if opts.get("--anyway"):
            # the run starts regardless; name the run it starts next to, read-only
            rivals = already_under_way(state.get("task_file") or run_dir / "task.md", repo, title,
                                       cmds, exclude=run_dir)
            alongside = rivals[0]["id"] if rivals else None
    log("--- preflight")
    if alongside:
        log(f"--- preflight: started alongside {alongside} (--anyway)")
    log(f"repo: {repo or 'none (scratch)'} | base: {base} | target: {target} | merge: {method}")
    log(f"delivery: {action}")
    log(f"done-when: {commands}")
    for role in ("workers", "reviewers"):
        if state.get(role) is not None:
            log(f"{role}: {', '.join(state[role])}")
    log(f"limits: silence {state['silence_minutes']:g}m | "
        f"done-when ceiling {state['ceiling_hours']:g}h | git/gh {TOOL_CAP}s")
    # a job's task runs where its job puts it; every other launch is placed after this line
    log(f"scope: {scope_line(state) or ('none (foreground launch)' if state.get('job_id') else 'pending')}")
    log(f"result: {run_dir / 'result.md'} | log: {run_dir / 'log.txt'}")
    with _own_receipt(run_dir, validate) as done:
        done["judged_on"] = version
        if url and is_own:
            saved_repo = done.setdefault("repo", str(checkout))
            if (isinstance(saved_repo, str) and saved_repo in same_checkouts
                    and (pair := commit_pair(base_sha, head))):
                done[run_record.PREFLIGHT_PR_COMMITS] = {"base_sha": pair[0], "head_sha": pair[1]}
            else:
                done.pop(run_record.PREFLIGHT_PR_COMMITS, None)
        elif url and done.get("repo") is None and (
                hint := history._checkout_path(
                    os.fspath(trial_checkout) if isinstance(trial_checkout, os.PathLike)
                    else trial_checkout)):
            # Trial-only hint: ride preflight's final save while keeping `repo` absent.
            done.setdefault(memory_forecast.TRIAL_REPO, hint)
        if not url and checked:
            done["contract"] = "checked"
        run_record.save_state(run_dir, done)
    session = launch_session(run_dir)
    if url and not run_record.review_off(state):
        if state.get("own_pr"):
            log("notification: verdict on GitHub; PASS with green checks merges, FAIL hands back "
                "to the seat (stderr if unconfigured)")
        else:
            log(f"notification: verdict on GitHub; PASS with green checks offered to {config.inbox()} "
                "and needs to Discord (stderr if unconfigured)")
    else:
        log(f"notification: {session}; if that seat is gone at the end, it is reopened or hears "
            "it when it is back" if session else
            "notification: none: no orchestrator session launched this run, so nothing is sent; "
            "the result is here and in `ak run status`")


def scope_line(state):
    """Where the receipt says the run is: its unit, or `none (why)`; None before it is placed."""
    scope = state.get("scope")
    if scope == "none":
        scope = f"none ({state.get('scope_reason') or 'plain process session'})"
    return scope


def update_scope_line(run_dir, state):
    """Append the detached placement after it starts, without racing its live log writer."""
    scope = scope_line(state)
    if not scope:
        return
    path = Path(run_dir) / "log.txt"
    try:
        with path.open("a") as fh:
            fh.write(f"[{datetime.now():%H:%M:%S}] scope: {scope}\n")
    except OSError:
        pass


def ended_at(state):
    """When a run that stops here ended: never while a landing line holds it, which is the
    lander's until it ends; now for any other, one parked off the line included, which the tick
    retries from then (`transitions.tick_admission`)."""
    return (None if state.get("state") == "waiting"
            and (state.get("waiting_on") or {}).get("line") else time.time())


@worktrees.removal_pass()
def finish(state, run_dir, log, cfg=None):
    settle_delivered_line(state, log)
    try:
        start_followups(state, run_dir, log, cfg)
    except run_record.StopRequested as exc:
        # A stop on a fix run being launched is that fix's failure, not this
        # run's: only this run's own `stopped` receipt aborts its ending.
        if (run_record.read_state(run_dir) or {}).get("state") == "stopped":
            raise
        log(f"WARN could not start follow-ups: {exc}")
    except Exception as exc:  # noqa: BLE001 - the ending matters, not the follow-ups
        log(f"WARN could not start follow-ups: {exc}")
    try:
        redress_seat(run_session(state))        # the ending lands on the bar too
    except run_record.StopRequested:
        raise
    except Exception as exc:  # noqa: BLE001 - the ending matters, not the bar
        log(f"WARN could not redraw the seat's bar: {exc}")
    try:
        announce(state, run_dir, log, cfg)
    except config.Error as exc:
        log(f"WARN the ending was not handed back: {exc}")
    history_finish(state, log, cfg=cfg)
    worktrees.settle_run(run_record.read_state(run_dir) or state, run_dir, log)
    if state["state"] == "error":
        log(f"FAIL -> {run_dir / 'result.md'} (error)")
        return 2
    cfg = report_config(cfg)
    log(f"{delivery(state, cfg)} -> {run_dir / 'result.md'}")
    if state.get("state") == "not_needed":
        return 0
    if state.get("state") == "waiting" or not review_pass(state, cfg):
        return 1
    return 1 if state.get("merge_failed") else 0


@gitcall.run_env(checkout=())
@gitcall.preserve_caller_controls()
def cmd_merge(argv):
    """Finish a saved PASS: retry its delivery PR, or the delivery that never reached one.

    A PASS whose push was rejected has no PR to verify and nothing to resume -- the work is
    reviewed and the rounds are spent -- so it is delivered again from the top instead of
    being a dead end.
    """
    if len(argv) != 1 or Path(argv[0]).name != argv[0] or argv[0] in (".", ".."):
        raise config.Error("usage: ak run merge <runid>")
    run_dir = config.RUNS / argv[0]
    # under the handoff lock: `watch.launch_resume` saves a detached retry's new scope
    # under it after the start, and a copy read before that would save the old one back
    with run_record.recovery_lock(run_dir) if run_dir.is_dir() else nullcontext():
        state = run_record.read_state(run_dir)
    if state is not None:
        # a finished PASS waits on no window: a quota mark left over from an earlier
        # stop is stale by definition, so a delivery retry that exhausts cannot
        # inherit it.
        state.pop("quota_dry", None)
    if not state or state.get("verdict") != "PASS" or state.get("state") != "pass":
        raise config.Error(f"{argv[0]}: merge requires a finished PASS")
    if stands_on_dependency(state):
        raise config.Error(f"{argv[0]}: {stands_on_dependency(state)}")
    if (state.get("review_pr") or state.get("scratch")
            or not (state.get("pr") or state.get("merge_failed"))):
        raise config.Error(f"{argv[0]}: no delivery PR to merge")
    box.check()
    cfg = config.as_launched(config.load(), state)
    if not review_pass(state, cfg):
        raise config.Error(f"{argv[0]}: merge requires a successful reviewer allowed by the model policy; "
                           f"run ak run resume {argv[0]} to obtain review")
    log = logger(run_dir)
    if state.get("merged"):
        log(delivery(state, cfg))
        return 0
    head = state.get("delivery_sha")
    if state.get("pr") and not head:
        raise config.Error(f"{argv[0]}: no recorded delivery SHA; cannot safely retry the merge")
    _, body, _ = taskfile.parse_task(run_dir / "task.md")
    cmds = with_suite(taskfile.done_when(body, run_dir / "task.md"), state["worktree"],
                      state.get("target") or state.get("base"))
    body += linked_outcome(state, body) + repo_rules(state["worktree"], state.get("base_sha"))
    run_record.save_state(run_dir, state)  # the Loop measures its saves against the record it is handed
    lp = Loop(cfg, run_dir, state, {}, log, Path(state["worktree"]),
              body, cmds, body)
    stopped_on = state.get("merge_note") or "delivery did not finish"
    # This process owns the run while it delivers: a retry that is killed here must leave a
    # `running` receipt with this pid on it, so the reaper -- `ak run status` or the watch
    # tick -- marks it interrupted, rather than a finished PASS with its failure cleared
    # off and nobody to pick it up.  The step is what `ak run status` shows while it works.
    state.update(state="running", merge_failed=False, merge_note=None, on_target=False,
                 reported=False, finished_at=None, **run_record.process_owner())
    # The delivery below runs fixer turns and gates outside run_slot: they still need
    # the run's marker, so this merge lends them its run context until it is done.
    previous = getattr(_RUN_CONTEXT, "state", {})
    _RUN_CONTEXT.state = state
    clear_delivery(state)
    jobs.answer_job_line(state)
    # the merge step's time is checkpointed as a loop's is, so a retry killed here keeps it
    sampler = history.Sampler(run_dir.name, log=log)
    sampler.start()
    lp.step("merge")
    try:
        if not state.get("notify_sink"):
            history.reopen_delivery(run_dir.name, log=log)
        # A run whose push was rejected has no PR to check; there is a whole delivery to retry.
        info = pr_view(state["pr"], observe=observe_delivery(lp)) if state.get("pr") else None
        if info is not None:
            if info.get("headRefOid") != head or info.get("baseRefName") != lp.target.removeprefix("origin/"):
                note(lp, "PR head or target changed since PASS; a new run is required", failed=True)
            elif info.get("state") == "MERGED":
                # a delivery whose merge went through before its record did: what proving
                # it live stands on is recorded here as on every merge path
                mark_merged(state, lp.wt, head, log=log)
            elif info.get("state") != "OPEN":
                note(lp, "PR is closed without a merge", failed=True)
        if not state.get("merged") and not state.get("merge_failed"):
            require_review_pass(lp)
            if info and state["review"].get("head_sha") != head:
                raise Exhausted("saved delivery SHA has no matching done-when and review; "
                                "resume the run to obtain review")
            if state.get("repo"):
                load_repo_env(Path(state["repo"]), exclude=gitcall.REDIRECTS)
            if info is None:
                log(f"no delivery PR: {stopped_on}; delivering again from integration")
                merge(lp)
            else:
                upstream = lp.target if lp.target.startswith("origin/") else f"origin/{lp.target}"
                upstream_repo, permission = rights(lp)

                def deliver():
                    require_health(lp)
                    return ((git(lp.wt, "rev-parse", "HEAD") == head or push(lp))
                            and wait_checks(lp, state["pr"])
                            and do_merge(lp, state["pr"], upstream))

                if upstream_repo and permission not in PUSH_RIGHTS:
                    verify = lambda: (integrate(lp, upstream)
                                      and (git(lp.wt, "rev-parse", "HEAD") == head
                                           or final_check(lp, upstream)))
                    land(lp, upstream, verify, deliver)
                else:
                    join_line(lp, upstream, deliver)
    except worker.LoginExpired as expired:
        # a conflict fixer's turn during delivery can hit an expired login like any other:
        # a retry would park it anyway, and letting it escape here would leave the receipt
        # saying `running` with this pid on it for the reaper to call an interruption
        state.update(state="waiting_login", waiting_for=expired.harness, error=str(expired))
        note(lp, str(expired), failed=True)
    except Killed as exc:
        # ... and a conflict fixer killed twice is parked the same way, as the
        # interruption it is, rather than escaping into a finished PASS with its
        # failure cleared off and nobody to pick it up
        interrupt(state, str(exc))
        note(lp, str(exc), failed=True)
    except Exhausted as exc:
        park_exhausted(state, exc)
        note(lp, str(exc), failed=True)
    except Dead as exc:
        state.update(state="error", verdict="ERROR", error=str(exc), finished_at=time.time())
        park_error(run_dir, state)
        note(lp, str(exc), failed=True)
    except Blocked as exc:
        # a fixer here can say the task is wrong as readily as one in a round: the delivery
        # retry ends `blocked` with the section, and no later command picks it up
        state.update(state="blocked", verdict="BLOCKED", error=str(exc), blocked=exc.section)
        note(lp, str(exc), failed=True)
    except config.Error as exc:
        # a git or gh that stopped -- including the one that reads the PR -- must leave this
        # run retryable by the same command, not raise past the receipt that says so; with the
        # review invalidated by integration it is `ak run resume` that finishes it instead
        if state.get("review_pending"):
            park_exhausted(state, exc)
        else:
            state["state"] = "pass" if review_pass(state, cfg) else "fail"
        note(lp, str(exc), failed=True)
    else:
        if state.get("state") != "waiting":
            state["state"] = "pass" if review_pass(state, cfg) else "fail"
    finally:
        _RUN_CONTEXT.state = previous
        sampler.stop()
        sampler.join(timeout=2)
        history.close_step(run_dir.name, log=log)
    state["finished_at"] = ended_at(state)
    if state.get("state") != "error":
        drop_error_retry(state, episode=True)
    run_record.save_state(run_dir, state)
    write_result(run_dir, state, cmds, log, cfg)
    if state.get("state") == "waiting" and (state.get("waiting_on") or {}).get("line"):
        follow = foreground_cli(run_dir)
        offset = gate.log_end(run_dir) if follow else 0
        release_line(run_dir, note_in(run_dir / "log.txt") if follow else log)
        return follow_run(run_dir, cfg, offset) if follow else 0
    result = finish(state, run_dir, log, cfg)
    stop_run_tree(state, log)
    return result


_RESUME_ORIGINS = frozenset({*run_record.GOING, *run_record.ENDED, "interrupted"} - {"queued", "blocked", "stopped", "not_needed"})


def _resume_child_dir(argv, *, adopting=False):
    """This process's queued run directory when `argv` is its own detached resume, else None."""
    if ("--bg" in argv or threading.current_thread() is not threading.main_thread() or getattr(jobs._JOB_MUTE, "depth", 0)
            or (parsed := resume_args(argv)) is None or jobs.receipt_path(config.JOBS / parsed[0]).exists()):
        return None
    run_dir, receipt = config.RUNS / parsed[0], config.RUNS / parsed[0] / "run.json"
    return run_dir if ((adopting or os.environ.get(config.RUN_DIR_ENV) == str(run_dir))
                       and not run_dir.is_symlink() and run_dir.is_dir()
                       and not receipt.is_symlink() and receipt.is_file()) else None


class _UnreadableResume(config.Error):
    """A gone, damaged or unproven receipt refused before anything acted on it: no error transition or cleanup."""


def _readable_last_round(state, *, allow_bad_row=False):
    """Whether the final saved review row, if any, can be checked by `rescope`."""
    summaries = state.get("round_summaries")
    if summaries is None or summaries == []:
        return True
    if not isinstance(summaries, list) or not isinstance(last := summaries[-1], dict):
        return allow_bad_row
    return "rescope" in last or "finding_count" not in last or run_record.finite_number(last["finding_count"])


def _readable_resume_state(state, *, allow_bad_row=False):
    """Whether the fields read right after `resume_run`'s initial recovery lock are usable."""
    if not isinstance(state, dict) or not run_record.text(state, "state"):
        return False
    if (identity := state.get("process_identity")) is not None and not isinstance(identity, dict):
        return False
    return _readable_last_round(state, allow_bad_row=allow_bad_row)


def _valid_resume_receipt(state, *, reporting=True):
    """Check the fields present at handoff. Only a report requires a full set of reporting fields."""
    ok = lambda ks, t: all((v := state.get(k)) is None or isinstance(v, t) for k in ks)
    if (not _readable_resume_state(state)
            or ((lp := state.get("launch_pending")) is not None and lp is not False)
            or not ok(("policy", "review", "waiting_on", "review_pending", "launch_opts", "final_check"), dict)
            or not ok(("title", "ak_checkout", "worktree", "repo", "review_pr", "branch", "base", "base_sha", "target", "findings", "findings_file",
                       "blocked", "merge_note", "interruption_reason", "error", "executor", "reviewer", "verdict", "launched_session",
                       gitcall.PR_GIT_FIELD), str)
            or any((v := state.get(k)) is not None and not (isinstance(v, list) and all(isinstance(x, str) for x in v)) for k in ("followups", "followup_runs", "notes", "disputes"))
            or ((p := state.get("followup_plan")) is not None and not (isinstance(p, list) and all(isinstance(e, dict) and isinstance(e.get("outcome"), str) for e in p)))
            or ((r := state.get("landing_red_patches")) is not None and not isinstance(r, list))
            or ((fc := state.get("final_check")) and not ((ln := fc.get("line")) is None or isinstance(ln, str)))
            # rows of a command and its last line (`prompts.failing_checks`), each gate's, or one flat list in a record
            # from before each gate kept its own history (`roundloop.same_failure`)
            or ((dw := state.get("done_when_failure")) is not None and not all(
                rows is None or (isinstance(rows, list) and all(isinstance(r, (list, tuple)) and [type(x) for x in r] == [str, str] for r in rows))
                for rows in (dw.values() if isinstance(dw, dict) else [dw])))
            # only ever written as a count
            or any(k in state and (type(state[k]) is not int or state[k] < 0) for k in ("rounds", "step_round", "run_depth"))):
        return False
    if "round_summaries" not in state:
        return True
    return (isinstance(summaries := state["round_summaries"], list)
            and not (reporting and state.get("worktree") and not state.get("review_pr") and (
                not all(k in state for k in ("verdict", "executor", "findings"))
                or (not run_record.no_review(state) and ("reviewer" not in state or type(state.get("rounds")) is not int))
                or (not state.get("scratch") and not (isinstance(state.get("branch"), str) and isinstance(state.get("base_sha"), str)))))
            and all(isinstance(e, dict) and type(e.get("round")) is int and "verdict" in e and (e["verdict"] is None or isinstance(e["verdict"], str))
                    and "done_when" in e and (type(e["done_when"]) is bool or e["done_when"] is None) and isinstance(e.get("summary"), str)
                    and ((f := e.get("files")) is None or (isinstance(f, dict) and all(isinstance(k, str) and type(v) is int for k, v in f.items())))
                    for e in summaries))


def _owns_queued_resume(run_dir, state, seen, *, for_error=True):
    """Whether `state` still names this process's own queued resume (`for_error` checks reporting fields too)."""
    valid = _valid_resume_receipt(state) if for_error else (
        _readable_resume_state(state) and ((lp := state.get("launch_pending")) is None or lp is False))
    if (not isinstance(state, dict) or state.get("run_id") != run_dir.name or state.get("state") != "queued" or state.get("slot_waiting") is not True
            or not isinstance(state.get("resume_from"), str) or state["resume_from"] not in _RESUME_ORIGINS
            or type(state.get("pid")) is not int or state["pid"] != os.getpid() or not valid
            or not ((queued_at := state.get("queued_at")) is None or run_record.finite_number(queued_at)) or not host.alive(os.getpid())):
        return False
    scope = state.get("scope")
    if not (scope is None or (isinstance(scope, str) and (scope in ("", "none") or scope.startswith("none (")))):
        pat, unit = rf"agentkit-run-{re.escape(run_dir.name)}(?:-\d+)?", Path(host.process_cgroup() or "").name
        if not (isinstance(scope, str) and scope_is_real(scope) and re.fullmatch(rf"{pat}(?:\.(?:scope|service))?", scope)
                and (not re.fullmatch(rf"{pat}\.(?:scope|service)", unit) or unit in _scope_units(scope))):
            return False
    return _born_as(run_dir, state, seen)


def _owns_granted(run_dir, state, seen, held):
    """Whether `state` is still the slot this process `held` entering this version, its birth proved again."""
    return _granted(run_dir, held, state or {}) and _born_as(run_dir, state, seen)


def _observed(seen, key, read):
    """What `read` says of this process, kept in `seen` for its resume once said, a miss read again
    once: what proved a launch goes on proving it, and a failed read never falls back to PID liveness."""
    if not seen.get(key):
        seen[key] = read() or read()
    return seen[key]


def _own_birth(seen):
    return _observed(seen, "birth", lambda: host.process_identity(os.getpid()))


def _own_args():
    try:
        return Path(f"/proc/{os.getpid()}/cmdline").read_bytes().decode(errors="replace").rstrip("\0").split("\0")
    except OSError:
        return []


def _born_as(run_dir, state, seen):
    """Whether this process, as `seen` holds it, is the birth `state` saved for its launch."""
    if not isinstance(current := _own_birth(seen), dict):
        return False
    saved, started = state.get("process_identity"), state.get("started_at")
    if saved is not None:
        return ((started is None or run_record.finite_number(started)) and isinstance(saved, dict)
                and isinstance(saved.get("boot"), str) and bool(saved["boot"]) and type(saved.get("ticks")) is int
                and type(current.get("ticks")) is int and saved["boot"] == current.get("boot") and saved["ticks"] == current["ticks"])
    # Legacy launches lack process_identity: require finite birth time and this exact resume cmdline.
    if not (run_record.finite_number(started) and run_record.finite_number(birth := current.get("started_at")) and birth <= started + 1):
        return False
    args = _observed(seen, "args", _own_args)
    return any(Path(arg).name == "ak" and args[i + 1:i + 3] == ["run", "resume"] and "--bg" not in args[i + 3:]
               and (parsed := resume_args(args[i + 3:])) is not None and parsed[0] == run_dir.name for i, arg in enumerate(args))


def _reused(state, birth):
    """Whether `birth`, this process's, proves the receipt naming its pid another process's."""
    if saved := state.get("process_identity"):
        return any(saved.get(key) != birth.get(key) for key in ("boot", "ticks"))
    started = state.get("started_at")
    return run_record.finite_number(started) and run_record.finite_number(born := birth.get("started_at")) and born > started + 1


def cmd_resume(argv):
    """Resume interrupted/exhausted work or obtain the review missing from a legacy PASS."""
    if depth_refused():
        return 2
    seen = {}
    try:
        return resume_run(argv, seen)
    except _UnreadableResume as exc:
        raise config.Error(str(exc)) from None
    except Exception as exc:
        failed_notice = seen.get("failed_notice")
        if not failed_notice:
            if starved(exc):
                end_starved(exc, say)   # what its launch wrote stands, a loop that died
            if not isinstance(exc, (config.Error, OSError)):
                raise
        # A queued child that cannot replay its saved task/workspace must release its
        # place, otherwise every later receipt would wait behind it forever.
        if (directory := _resume_child_dir(argv)) is None:
            if failed_notice:
                return 1
            raise
        with ExitStack() as held:
            try:
                held.enter_context(run_record.recovery_lock(directory))
            except FileNotFoundError:
                pass  # Collection took the run before we could lock it. Keep the resume error.
            else:
                state = _resume_receipt(directory)
                if granted := seen.get("granted"):
                    if not _owns_granted(directory, state, seen, granted):
                        return 1    # its stderr is the log of a slot taken since it entered: it says nothing there
                elif _owns_queued_resume(directory, state, seen):
                    # Narrow any real scope on the single error transition so cleanup and reap never expand it.
                    state = mark_state(directory, "error", str(exc), narrow_scope=True)
                    # A failed notice must not retry a blocked terminal or an unsafe log under the lock.
                    record_result(directory, state, None if failed_notice else logger(directory))
                    stop_run_tree(state)
                    raise
        if failed_notice:
            return 1
        raise


def resume_args(argv):
    """(run id, rounds or None) of `ak run resume`'s arguments, None where they are not its usage."""
    argv = [arg for arg in argv if arg != "--bg"]
    n_rounds = None
    if len(argv) == 3 and argv[1] == "--rounds" and argv[2].isdigit():
        try:
            n_rounds = int(argv[2])
        except ValueError:      # isdigit holds for "²", and int reads only so many digits
            return None
        argv = argv[:1]
    if len(argv) != 1 or n_rounds == 0 or Path(argv[0]).name != argv[0] or argv[0] in (".", ".."):
        return None
    return argv[0], n_rounds


def _resume_receipt(run_dir):
    try:
        with config.open_regular(run_dir / "run.json", nofollow=True) as receipt:
            return run_record._parsed(receipt.read().decode())
    except (OSError, ValueError, RecursionError):
        return None


@contextmanager
def _own_receipt(run_dir, validate):
    """The launch's receipt, to publish beside or onto.  With `validate`, which raises `StopRequested`
    at one no longer this launch's, the lock every handoff takes is held from that look to the
    write: hold it for the write alone, never through a check, a terminal or tmux."""
    if not validate:
        yield run_record.read_state(run_dir) or {}
        return
    with ExitStack() as held:
        try:
            held.enter_context(run_record.recovery_lock(run_dir))
        except FileNotFoundError:
            raise run_record.StopRequested from None    # collected
        validate(state := _resume_receipt(run_dir))
        yield state


def _receipt_stamp(run_dir):
    """Which write of its receipt a run holds, without opening it; None for no regular file."""
    try:
        found = os.lstat(run_dir / "run.json")
    except OSError:
        return None
    return ((found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns)
            if stat.S_ISREG(found.st_mode) else None)


def _guarded_logger(run_dir, validate, *, ending=False):
    """Print without holding up a stop. Only the launch `validate` still accepts after the flush may append.
    An `ending` is logged though its terminal is lost, and a log that cannot take it stops nothing after it."""
    lost = suppress(*((OSError, ValueError) if ending else ()))

    def log(message):
        # Where stdout is the log, never leave bytes in it that a failed flush could retry after handoff.
        line = f"[{datetime.now():%H:%M:%S}] {message}"
        if not log_is_stdout(run_dir):
            validate(_resume_receipt(run_dir))
            with lost:
                line = say(message)
        with lost, _own_receipt(run_dir, validate):
            flags = os.O_NONBLOCK | os.O_NOFOLLOW
            with open(run_dir / "log.txt", "a", encoding="utf-8", errors="backslashreplace",
                      opener=lambda path, mode: os.open(path, mode | flags)) as file:
                if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                    raise OSError(f"{file.name} is no regular file")
                file.write(line + "\n")
    return log


def resume_run(argv, seen=None):
    seen = {} if seen is None else seen     # this process as this resume reads it (`_observed`)
    # back from a lightweight waiter or a head pickup (`pickup_while_queued`), or entering the version its slot
    # was won for (`run_slot`), its word taken before any worker inherits it: it carries on only its own receipt
    holds = seen["granted"] = versions.granted(pop=True)    # the slot it holds, as `grant` keeps it
    returning = bool(holds or os.environ.get(waiter.SLOT_WAIT_ENV, "").strip())
    ids = [arg for arg in argv if not arg.startswith("-") and arg != "--bg"]
    if not returning and ids and jobs.receipt_path(config.JOBS / ids[0]).exists():
        result = jobs.cmd_job_resume(argv)
        if result is not None:
            return result
    background = "--bg" in argv
    requested = [arg for arg in argv if arg != "--bg"]
    parsed = resume_args(argv)
    if parsed is None:
        raise config.Error("usage: ak run resume <runid> [--rounds N] [--bg]")
    run_id, n_rounds = parsed
    config.ensure_dirs()
    run_dir, gone = config.RUNS / run_id, f"no resumable run: {run_id} (looked in {config.RUNS})"
    owns = lambda cur, adopting=False: _resume_child_dir(argv, adopting=adopting) == run_dir and (
        _owns_granted(run_dir, cur, seen, holds) if holds else _owns_queued_resume(run_dir, cur, seen, for_error=False))

    # A continuation must never take up a successor as a direct launch.
    def validate(current):
        if not owns(current):
            raise run_record.StopRequested

    guarded = functools.partial(drive, validate=validate)
    launch = guarded if returning else drive
    if returning and _resume_child_dir(argv) != run_dir:
        return 1
    state = run_record.read_state(run_dir) if (run_dir / "run.json").exists() else None
    if returning and not owns(state):
        return 1
    # whatever its --rounds and before anything the host may lack, its worktree cleaned or not:
    # the task is what changes; asked again below of what a loop ending meanwhile left
    if state and (why := rescoped(state)):
        raise config.Error(why)
    refusal = taskfile.rounds_refusal(n_rounds, "--rounds", run_record.policy_of(state or {})["review_rounds"])
    if refusal:
        raise config.Error(refusal)
    if state is None:
        raise config.Error(gone)
    rounds_ok = _readable_last_round(state)
    try:
        box.check()
    except Exception as exc:
        if returning:
            # Never speak in a run this continuation no longer owns; never hold the lock across the probe.
            try:
                with run_record.recovery_lock(run_dir):
                    if _resume_child_dir(argv) != run_dir or not owns(run_record.read_state(run_dir)):
                        return 1
                    if isinstance(exc, config.Error):
                        end_starved(exc, logger(run_dir))
                    elif starved(exc):
                        end_starved(exc, say)
            except FileNotFoundError:
                return 1
        elif isinstance(exc, config.Error):
            # With a little room left bwrap starts but cannot build its box, and exits 1 as where it
            # never can; this run's box was built at its launch, so here it is taken for no room.
            end_starved(exc, logger(run_dir))
        raise
    # spawn_bg has already handed this queued receipt to this particular child. Ordinary
    # invocations must never adopt another process's launch, even with an inherited variable.
    try:
        with run_record.recovery_lock(run_dir):
            if returning and _resume_child_dir(argv) != run_dir:
                return 1
            state = run_record.read_state(run_dir)
            if returning and not owns(state):
                return 1
    except FileNotFoundError:
        if returning:
            return 1
        state = None    # collected since the first look
    # Collected, gone, or damaged in the fields read next; a non-fail receipt whose round row was
    # already bad before keeps its existing error path.
    if not _readable_resume_state(
            state, allow_bad_row=not rounds_ok and isinstance(state, dict) and state.get("state") != "fail"):
        raise _UnreadableResume(gone)
    # The lander's verdict authorizes the member to take back its own record.
    if landing_line(state) and not any(key in state["waiting_on"] for key in ("land", "fix")):
        raise config.Error(f"{run_id} is in line to land; only the lander moves it")
    # This pid is alive whatever receipt names it, so only its birth, read as soon as one names it, says whether
    # it is this process's: one this run's directory hands it is acted on as proved by that birth, or left as it is.
    own = state.get("state") in run_record.ACTIVE and type(state.get("pid")) is int and state["pid"] == os.getpid()
    mine, handed = own and _born_as(run_dir, state, seen), os.environ.get(config.RUN_DIR_ENV) == str(run_dir)
    if own and handed and not mine:
        raise _UnreadableResume(f"{run_id}: could not verify this process's identity")
    child = mine and handed and state["state"] == "queued" and state.get("resume_from")
    admitted = (mine and handed and not background and state["state"] == "running"
                and not state.get("launch_pending") and state.get("ak_checkout") == str(config.REPO))
    if admitted:
        # Admission execs the launch into its immutable checkout, keeping its pid and slot.
        wt = Path(state["worktree"]) if state.get("worktree") else None
        opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
                "--no-merge": bool(state.get("no_merge")),
                "--no-worktree": bool(state.get("repo")) and wt == Path(state["repo"]),
                "--bg": False}
        if wt is None:
            opts.update(state.get("launch_opts") or {"--no-merge": True})
            if n_rounds is not None:
                opts["--rounds"] = str(n_rounds)
        cfg, log, job = config.as_launched(config.load(), state), logger(run_dir), None
        if state.get("review_pr"):
            job = lambda: review_pr(cfg, run_dir, state["review_pr"], opts, log)
        elif leaves_line(dict(state), cfg):
            # Let in as a delivery, it holds no PASS that stands: it asks again, as work, its slot held through notes (`owns`)
            with gate.slot_lock(run_dir):
                current = run_record.read_state(run_dir)
                if not (owns(current) if holds else current == state) or not leaves_line(current, cfg):
                    raise config.Error("the run changed while choosing recovery; select it again")
                state = current
                state.update(state="queued", slot_waiting=True, process_identity=_own_birth(seen))
                for key in gate.SLOT_WAIT_CLOCK:
                    state.pop(key, None)
                run_record.save_state(run_dir, state)
            holds, launch = grant(state), guarded    # the queued receipt it wrote
        seen["granted"] = None      # its slot taken up, how it ends is drive's to write and say
        with gitcall.run_env() if state.get("review_pr") else nullcontext():
            return launch(cfg, run_dir, opts, log, prior=state if wt and not job else None, job=job)
    active = not child and state.get("state") in run_record.ACTIVE
    # A receipt naming this pid is judged by this birth, read again where the first reading missed: unread, it is
    # left alone; another, it is dead whatever /proc says later; this very one, ordinary liveness judges.
    birth = own and _own_birth(seen)
    dead = active and birth and _reused(state, birth)
    if active and not dead and (own and not birth or run_record.process_active(state)):
        raise config.Error(f"{run_id} is still running as pid {state['pid']}")
    # this run's child, or this pid, reaps and takes a dead launcher's pending launch only with its birth read
    if state.get("launch_pending") and (own or handed) and not _own_birth(seen):
        raise _UnreadableResume(f"{run_id}: could not verify this process's identity")
    if active:
        with run_record.recovery_lock(run_dir):
            # neither gone nor moved since it was judged, and a dead one only as judged: `mark_delivery` skips this lock
            if (current := run_record.read_state(run_dir)) is None or any(current.get(key) != state.get(key) for key in (
                    "pid", "process_identity")) or (state := reap(run_dir, state, dead=state if dead else None)) is None:
                raise config.Error("the run changed while choosing recovery; select it again")
    # what a loop that ended since the first look left, read again by `reap` once it is gone
    if why := rescoped(state):
        raise config.Error(why)
    if state.get("state") == "blocked":
        # The task itself is what failed, so there is nothing here to carry on: another
        # round would spend a model turn to be told the same thing again.
        raise config.Error("blocked runs are not resumed; the orchestrator writes a new task")
    if state.get("state") == "not_needed":
        raise config.Error(f"not needed: {state['not_needed']}")
    if state.get("state") == "stopped":
        # A deliberate end, not an accident: there is nothing to carry on.  Whether its branch can
        # start a relaunch is the stop's to say (`stop.stop_line`), since its reviews may be spent.
        raise config.Error("stopped runs are not resumed; start a new task")
    # The tick stopped a silent loop and ordered this resume, or is holding a dead one
    # through its backoff: the record still says `running`, which is the order itself,
    # not a live run to refuse.
    tick_resume = (not child and state.get("state") == "running"
                   and any(isinstance(state.get(key), (int, float))
                           and not isinstance(state.get(key), bool)
                           for key in ("stall_resume_at", "resume_after")))
    expected = dict(state)
    queued_resume = state.get("state") == "queued" and state.get("slot_waiting")
    if child:
        state["state"] = state.pop("resume_from")
        state.pop("stall_resume_at", None)
    elif state.get("state") == "queued" and state.get("slot_waiting"):
        state["state"] = state.pop("resume_from", "interrupted")
    cfg = config.as_launched(config.load(), state)
    legacy_pass = (state.get("state") == "pass" and not state.get("merged")
                   and not state.get("review_pr") and
                   (not review_pass(state, cfg) or (state.get("repo") and
                    state["review"].get("head_sha") != git(state["worktree"], "rev-parse", "HEAD"))))
    # A FAIL that only ran out of rounds continues on its saved work, but the rounds are what
    # it ran out of: without more of them the resume has nothing to spend. Checked before
    # `needs_recovery`, because a resume of its own records `recovery_pending`, and a second
    # FAIL at the same cap must be refused exactly like the first rather than repeat itself.
    at_budget = failed_at_budget(state)
    if at_budget:
        # the change's budget with the rounds this run recorded counted, the extra ones too:
        # spent, no --rounds carries it on and the task is what changes; else the way on names
        # the bound `over_lineage` holds a --rounds to
        spent = len(state["round_summaries"])
        left, why = change_budget(state, run_dir, run_record.policy_of(state)["review_rounds"], own=spent)
        if why:
            raise config.Error(f"{run_id} FAILed at its round budget ({state['rounds']}); {why}")
        if n_rounds is None or n_rounds <= state["rounds"]:
            raise config.Error(f"{run_id} FAILed at its round budget ({state['rounds']}); "
                               f"give --rounds N above it, at most {spent + left}, to continue")
    # A FAIL recorded by integration below its budget carries its branch and its rounds
    # with it: the work is reviewed and only the merge is left to try again.
    integration_fail = failed_in_integration(state, run_dir)
    # A judged FAIL after the rebase with rounds left carries its branch, its rounds and
    # the reviewer's findings with it: a fixer round works through them, then review,
    # then the merge -- the way a FAIL at budget continues after `--rounds`, but with
    # the rounds it still has.  No `recovery_pending` is required for either path.
    judged_fail = judged_in_integration(state, run_dir)
    # Classified here, before the stale delivery note below is cleared: the resume
    # recovery that follows needs to know the FAIL came from integration.
    integration_record = integration_note(state, run_dir)
    # Exhaustion leaves work waiting for a provider. An unverified legacy PASS also needs
    # review; a completed, verified run must not push a branch its merge already deleted.
    # An error is unfinished work too: whatever stopped it -- a dead provider, a killed
    # tool -- the tick retries it on its ladder, and a hand on the command may hurry it.
    # A merge wait also resumes with its saved budget: conflict rounds spend no task round.
    parked = state.get("state") in ("error", "waiting")
    if (not needs_recovery(state) and not legacy_pass and not at_budget and not tick_resume
            and not integration_fail and not judged_fail and not queued_resume
            and not parked):
        raise config.Error(f"{run_id} is {state.get('state')!r}, not interrupted or exhausted; "
                           "only unfinished work or an unverified PASS can be resumed")
    # An abandoned queued launcher has not allocated its workspace yet. Replay only the
    # saved task/launch options, on an explicit resume. Old receipts have no option record;
    # the conservative fallback keeps all work local instead of guessing permission to push.
    unstarted = not state.get("worktree")
    needed = () if unstarted else (("worktree", "rounds") if state.get("scratch") else (
        "repo", "worktree", "branch", "base", "base_sha", "rounds"))
    for key in needed:
        if not state.get(key) and not (key == "rounds" and state.get(key) == 0 and run_record.review_off(state)):
            raise config.Error(f"{run_id}: run.json records no {key}; there is nothing to resume")
    wt = Path(state["worktree"]) if not unstarted else None
    if wt is not None and not wt.is_dir():
        raise config.Error(f"{run_id}: its worktree {wt} is gone; there is nothing to resume")
    # An unstarted run's child whose launcher made this check leaves the task to its work
    # (`loop`), so one away only while it waits ends nothing. Every other child makes it here, as
    # one the tick starts for a dead waiter: a task gone for good must not hold up its followers.
    checked = child and os.environ.get(_RESUME_CHECKED_ENV) == str(run_dir)
    if not state.get("review_pr") and not checked:
        _, body, _ = taskfile.parse_task(run_dir / "task.md")
        taskfile.done_when(body, run_dir / "task.md")
    def lock_unchanged(held):
        try:
            held.enter_context(gate.slot_lock(run_dir))
        except FileNotFoundError:
            if returning:
                return False
            raise
        if returning and _resume_child_dir(argv) != run_dir:
            return False
        if (current := run_record.read_state(run_dir)) != expected:
            if returning and not owns(current):
                return False
            raise config.Error("the run changed while choosing recovery; select it again")
        return True
    if state.get("state") == "exhausted" and state.get("quota_dry"):
        try:
            resume_models(cfg, collect_usage(cfg), state)
        except QuotaDry as exc:
            log = logger(run_dir)
            with ExitStack() as held:
                if not lock_unchanged(held):
                    return 1
                park_exhausted(state, exc)
                state["slot_waiting"] = False
                clear_launch(state)
                run_record.save_state(run_dir, state)
            log(f"exhausted: {exc}")
            return 1
    if n_rounds is not None:
        if n_rounds < (state.get("rounds") or 0):
            raise config.Error("--rounds cannot reduce the saved round budget")
        over_lineage(state, run_dir, n_rounds)
        if not rescope(state):
            state["rounds"] = n_rounds
    # A failed review or aborted integration carries a stale pending review. A
    # landing gate wait keeps its non-task review so recovery first updates the
    # target, then fixes and reviews without spending another task round.  A line member keeps
    # the review an older ak erased its PASS for: its saved work needs that, not a fixer
    # (`leaves_line`).
    # Its delivery note is stale in the same way -- what it says did not deliver is exactly
    # what this resume is about to do again -- so it goes too, the way `ak run merge` drops it
    # before its own retry; `note` writes a fresh one the moment anything fails again.
    if state.get("state") in ("fail", "waiting"):
        if (state.get("state") == "fail"
                or not ((state.get("review_pending") or {}).get("record") is False
                        or (state.get("waiting_on") or {}).get("line"))):
            state.pop("review_pending", None)
        state.update(merge_failed=False, merge_note=None)
    if integration_record and (state.get("review_pending") or {}).get("record") is not False:
        # Resume at the integration step, not with another executor round: the branch is
        # saved and only the merge is left to try again.  Integration invalidated the saved
        # PASS verdict when it started, so without this `drive` enters ordinary rounds and
        # spends a fixer turn on work nobody faulted.  Classified without regard to budget,
        # so an integration FAIL at its budget resumes the same way once `--rounds` grows.
        try:
            identity = commit_identity(wt) if wt is not None and wt.is_dir() else {}
        except config.Error:
            identity = {}
        if not identity.get("head_sha") or not identity.get("tree_sha"):
            identity = {}
        review = state.get("review")
        if (identity and isinstance(review, dict) and review.get("verdict") == "PASS"
                and review.get("done_when") is True
                and review.get("head_sha") == identity["head_sha"]
                and review.get("tree_sha") == identity["tree_sha"]):
            state["verdict"] = "PASS"
        elif identity:
            summaries = state.get("round_summaries") or []
            match = next((e for e in reversed(summaries)
                          if e.get("verdict") == "PASS" and e.get("done_when") is True
                          and e.get("head_sha") == identity["head_sha"]
                          and e.get("tree_sha") == identity["tree_sha"]), None)
            if match is not None:
                try:
                    exec_provider, review_provider = review_providers(
                        cfg, state["executor"], state["reviewer"])
                except config.Error:
                    exec_provider = review_provider = None
                if exec_provider and review_provider:
                    state["review"] = {
                        "executor": state["executor"], "executor_provider": exec_provider,
                        "reviewer": state["reviewer"], "reviewer_provider": review_provider,
                        "returncode": 0, "verdict": "PASS", "done_when": True,
                        "head_sha": identity["head_sha"], "tree_sha": identity["tree_sha"]}
                    state["verdict"] = "PASS"
            if state.get("verdict") != "PASS":
                # a finished-but-unverified tree, as the reported race left behind: no
                # recorded review covers this HEAD, so re-verify it in place.  A pending
                # review spends the round number below, never an executor turn.
                last = summaries[-1] if summaries else {}
                state["review_pending"] = {
                    "round": len(summaries) + 1,
                    "summary": last.get("summary") or "",
                    "reason": "Resume the unfinished integration review."}
    state.setdefault("merge_method", "squash")
    # a run.json written before `target:` existed merged into its base, and still should
    state.setdefault("target", state.get("base"))
    # --no-merge was a choice about this run, not about this invocation: run.json keeps it
    opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
            "--no-merge": bool(state.get("no_merge")),
            "--no-worktree": bool(state.get("repo")) and wt == Path(state["repo"]),
            "--bg": False}
    if unstarted:
        opts.update(state.get("launch_opts") or {"--no-merge": True})
        if n_rounds is not None:
            opts["--rounds"] = str(n_rounds)
    if background:
        with gitcall.run_env() if state.get("review_pr") else nullcontext():
            return spawn_bg(run_dir, ["resume", *requested], expected=expected, checked=unstarted)
    if (not child and not state.get("no_merge") and not state.get("scratch")
            and foreground_cli(run_dir)):
        offset = gate.log_end(run_dir)
        with gitcall.run_env() if state.get("review_pr") else nullcontext():
            spawn_bg(run_dir, ["resume", *requested], expected=expected)
        return follow_run(run_dir, cfg, offset)
    with ExitStack() as held:
        if not lock_unchanged(held):
            return 1
        # the birth this resume read of itself, which its error path proves the receipt by again
        owner = ({"pid": os.getpid(), "process_identity": _own_birth(seen)} if own or handed
                 else run_record.process_owner())
        now, handoff = time.time(), pending_handoff(expected)
        place = inherited_place(expected, handoff)
        state.update(resume_from=state["state"], state="queued", slot_waiting=True,
                     queued_at=place or now, **owner, recovery_pending=not legacy_pass,
                     recovery_acknowledged_at=None, error=None, finished_at=None)
        # A legacy start restores order without dating this launch. A recorded zero
        # deliberately leaves grace to the restored queue time.
        queued_at, clock = expected.get("queued_at"), expected.get("launch_started_at")
        if handoff or (place and not (run_record.finite_number(queued_at) and queued_at > 0)
                       and not (run_record.finite_number(clock) and clock >= 0)):
            state["launch_started_at"] = now
        adopt_launch(state, keep_clock=handoff or expected.get("state") == "queued")
        if not versions.pinned(state):
            state.pop("ak_checkout", None)
        clear_delivery(state)
        # the harness a login parked it on, and the stamps that paced and released the
        # retry: this resume is the answer to all of them, and a later stop for another
        # reason must not inherit any
        for key in ("waiting_for", "login_resume_at", "login_back_at"):
            state.pop(key, None)
        if not state.get("review_pr"):      # a PR's review reads its own verdict (`review_pr`)
            # Before it asks for a slot: a green delivery is let in past the host's gates as
            # one that only merges (`gate.claim_slot`), which a run reviewing again is not.
            leaves_line(state, cfg)
        # the wait this resume answers is over too: main moved, or a hand hurried it
        if not (state.get("waiting_on") or {}).get("line"):
            state.pop("waiting_on", None)
        state.pop("waiting_resume_at", None)
        state.setdefault("run_depth", run_depth())
        if not queued_resume:
            # A new queue episode starts with no memory of the last one's wait.
            for key in ("slot_waited", "slot_wait_reason", "slot_wait_kind", *gate.SLOT_WAIT_CLOCK):
                state.pop(key, None)
        # the ordered resume has adopted the record, and no backoff outlives it
        state.pop("stall_resume_at", None)
        state.pop("resume_after", None)
        run_record.save_state(run_dir, state)
    # past the slot lock: a tick typing the job's line holds the job's lock until it is said
    jobs.answer_job_line(state)
    log = logger(run_dir)
    notice = _guarded_logger(run_dir, validate) if (unstarted or returning) and child else log
    try:
        notice(f"resume {run_dir.name}: {run_dir / 'task.md'}")
        if not child:
            # the loop goes on from this copy and saves it: it carries the new scope, not the last
            state = place_here(run_dir, log) or state
            # The tick starts without spawn_bg's marker. Take it only for a launch we can reenter.
            if (unstarted and state.get("resume_from") == "interrupted" and not versions.pinned(state)
                    and config.RUN_DIR_ENV not in os.environ and not state.get("job_id")
                    and not os.environ.get(config.JOB_DIR_ENV) and not os.environ.get(worker.RUN_MARKER)
                    and lone_run() and sys.argv[1:] == ["run", "resume", *argv]
                    and log_is_stdout(run_dir) and host.detached() and state.get("process_identity")
                    and owns(state, adopting=True)):
                os.environ[config.RUN_DIR_ENV] = str(run_dir)
                os.environ[_RESUME_CHECKED_ENV] = str(run_dir)
                child = True
                notice = _guarded_logger(run_dir, validate)
                launch = guarded
        if unstarted and not state.get("launch_opts"):
            notice("old launch receipt has no saved options; recovery keeps work local (--no-merge)")
        if unstarted and (code := judge_queued(run_dir, opts, notice, cfg, validate if child else None)):
            return code
    except run_record.StopRequested:
        return 1
    except (OSError, ValueError):
        if notice is not log:
            seen["failed_notice"] = True
        raise

    if state.get("review_pr"):
        with gitcall.run_env():
            return launch(cfg, run_dir, opts, log,
                          job=lambda: review_pr(cfg, run_dir, state["review_pr"], opts, log))
    return launch(cfg, run_dir, opts, log, prior=None if unstarted else state)


@worktrees.removal_pass()
@gitcall.preserve_caller_controls()
def drive(cfg, run_dir, opts, log, prior=None, job=None, *, validate=None):
    """The loop plus every way it can end: one place decides the exit code and who is told."""
    try:
        started_on()
    except Exception:
        pass
    with run_record.recovery_lock(run_dir) if validate else nullcontext():    # its unit weighed on the receipt it proved
        existing = run_record.read_state(run_dir)
        if existing is not None and existing.get("state") == "stopped":
            return 1  # a stop landed before this attempt started; the record stands as left
        try:
            validate and validate(existing or {})
        except run_record.StopRequested:
            return 1  # so did a successor, before this attempt touched its unit
        if unit := own_unit(existing or {}):
            # a delivery from its first step (`deliver.landing_weight`): idle, one took 128 s
            # from its wake to its merge beside a line's check, 38 s beside none (14 Nov 2026)
            weigh(unit, existing, log)
    already_checked = (
        bool(existing and existing.get("state") == "running"
             and existing.get("pid") == os.getpid())
        or os.environ.get(_CHECKOUT_CHECKED_ENV) == str(run_dir)
    )
    sampler = history.Sampler(run_dir.name, log=log)
    state, stop_after_finally, held = None, False, ExitStack()
    sampler.start()
    try:
        if prior and not job and not already_checked:
            try:
                require_checkout(prior)
            except Exception:
                # Before admission the receipt may be a successor's, its checkout another: held
                # until the ending is written, the lock lets this one end only its own launch.
                held.enter_context(run_record.recovery_lock(run_dir))
                current = run_record.read_state(run_dir) or {}
                if validate is not None:
                    validate(current)
                gate.own_launch(run_dir, current)
                raise
            os.environ[_CHECKOUT_CHECKED_ENV] = str(run_dir)
        with run_slot(run_dir, prior, validate, held):
            held.close()  # never hold the receipt lock across worker calls
            os.environ.pop(_CHECKOUT_CHECKED_ENV, None)
            state = job() if job else loop(cfg, run_dir, run_dir / "task.md", opts, log, prior)
    except run_record.StopRequested:
        # This attempt no longer owns the receipt, even for its final memory sample.
        return 1
    except worker.LoginExpired as expired:
        # Nothing was executed and nothing was judged: the harness could not authenticate.
        # So the run waits for that login instead of dying on it -- `error` at one in the
        # morning is a remedy nobody can act on until somebody wakes up -- and the tick
        # resumes it the moment that harness's `auth` verb passes, on the same worktree,
        # the same round and the same conversation.
        log(f"waiting for login: {expired}")
        # the harness goes down before the state word does, so there is never a
        # `waiting_login` receipt on disk without the login it names: a tick that read one
        # between the two writes would have a parked run and nothing to watch for it
        parked = run_record.read_state(run_dir) or {}
        parked["waiting_for"] = expired.harness
        run_record.save_state(run_dir, parked)
        state = mark_state(run_dir, "waiting_login", str(expired))
        record_result(run_dir, state, log, cfg)
        announce(state, run_dir, log, cfg)
        stop_run_tree(run_record.read_state(run_dir) or state, log)
        return 1
    except Killed as exc:
        # A worker turn killed by signal twice within a minute: nothing was executed and
        # nothing was judged, and retrying into it is how a run burns a night being
        # killed.  The run parks as an interruption -- resumable, reading `needs you`
        # with the signal for a reason -- on the worktree, the round and the session.
        log(f"killed: {exc}")
        parked = run_record.read_state(run_dir) or {}
        clear_launch(parked)
        interrupt(parked, str(exc))
        run_record.save_state(run_dir, parked)
        state = parked
        record_result(run_dir, state, log, cfg)
        announce(state, run_dir, log, cfg)
        stop_run_tree(run_record.read_state(run_dir) or state, log)
        return 1
    except (Exhausted, Stopped) as exc:
        # Both leave work a later run can pick up -- a provider that is spent, or a git or gh
        # that stopped -- and `exhausted` is the state the menu and `ak run resume` offer
        # recovery for.  An `error` here would be a remedy nothing can act on.  Which of them
        # the tick resumes by itself is `transitions.park_exhausted`'s to say.  One may be its
        # at once (`roundloop.rounds`), so the run's lock, which every launch and resume takes,
        # is held from the park to the ending's last step: nothing of it lands on the next.
        held.enter_context(run_record.recovery_lock(run_dir))
        log(f"exhausted: {exc}")
        state = mark_state(run_dir, "exhausted", exc, log)
        record_result(run_dir, state, log, cfg)
        announce(state, run_dir, log, cfg)
        stop_after_finally = True
        return 1
    except Exception as exc:  # noqa: BLE001 - a crashed run must still leave its state on disk
        if starved(exc):
            end_starved(exc, log, run_dir)
        # Marking an error opens the run to resume. Keep the receipt until even the
        # last memory sample and scope cleanup are through with this attempt.
        held.enter_context(run_record.recovery_lock(run_dir))
        if isinstance(exc, config.Error):
            reason = str(exc)
        else:
            reason = repr(exc)
            log(f"error: {reason}")
        state = mark_state(run_dir, "error", reason, log)
        # the hand-back names it; it has to exist
        record_result(run_dir, state, log, cfg, again=not isinstance(exc, Refused))
        announce(state, run_dir, log, cfg)
        stop_after_finally = True
        if isinstance(exc, config.Error):
            raise
        return 2
    finally:
        with held:
            os.environ.pop(_CHECKOUT_CHECKED_ENV, None)
            sampler.stop()
            sampler.join(timeout=2)
            # the loop's work ends here however it ended, parked or killed with no receipt of it
            history.close_step(run_dir.name, log=log)
            try:
                if state is not None and (latest := history.sample_rss(run_dir.name, log=log)) is not None:
                    state = run_record.read_state(run_dir) or state
                    state["peak_rss_mb"] = max(float(state.get("peak_rss_mb") or 0), latest)
                    run_record.save_state(run_dir, state)
            finally:
                # Endings that raise never reach finish(); the checkout and the tabs still go.
                if state is not None:
                    worktrees.settle_run(run_record.read_state(run_dir) or state, run_dir, log)
                if stop_after_finally:
                    # Run a deferred drop before stopping its scope. An exhausted run
                    # keeps its tree, and its lock to the last.
                    if state.get("state") != "exhausted":
                        held.close()
                    with run_record.recovery_lock(run_dir) if run_dir.is_dir() else nullcontext():
                        current = run_record.read_state(run_dir) or state
                        if same_attempt(state, current):   # never one resumed during that drop
                            stop_run_tree(current, log)
    if state.get("state") == "waiting" and (state.get("waiting_on") or {}).get("line"):
        release_line(run_dir, log)
        return 0
    result = finish(state, run_dir, log, cfg)
    stop_run_tree(run_record.read_state(run_dir) or state, log)
    return result


def follow_run(run_dir, cfg, offset=0):
    """A foreground terminal follows the record and log, outside the worker's scope."""
    decoder = codecs.getincrementaldecoder("utf-8")()

    def show(final=False):
        nonlocal offset
        data = gate.log_since(run_dir, offset)
        offset += len(data)
        print(decoder.decode(data, final), end="", flush=True)

    state = jobs.job_await(run_dir, poll=show)
    show(final=True)
    if state.get("state") == "error":
        return 2
    if state.get("state") == "not_needed":
        return 0
    # `cfg` was loaded before the wait, and a resume may review again under a mark it names
    # otherwise or not at all: a merge passed review under the config it ran with, which no
    # earlier config takes back, and a PASS left unmerged reads as it ended.
    return 0 if (state.get("state") == "pass" and not state.get("merge_failed")
                 and (state.get("merged") or review_pass(state, cfg, ended=True))) else 1


# --- a PR reviewed alone: the reviewer only ------------------------------------


def pr_view(url, *, observe=None):
    """The PR as GitHub describes it, its state, base and head as one `pr_head` read gives them:
    a state from another read beside that head could name a merge of a commit that never merged."""
    current = pr_head(config.RUNS, url, observe=observe)
    author = current.get("user")
    # The head read already describes a user's PR. Other actors can have a different
    # login in pr view, which decides whether this is a seat's own review.
    if (isinstance(author, dict) and author.get("type") == "User"
            and isinstance(author.get("login"), str) and author["login"]
            and current.get("html_url") == url and type(current.get("number")) is int
            and isinstance(current.get("title"), str) and "body" in current
            and isinstance(current["body"], (str, type(None))) and type(current.get("draft")) is bool):
        data = dict(number=current["number"], url=url, title=current["title"],
                    body=current["body"] or "", isDraft=current["draft"])
    else:
        data, why = gh_json(config.RUNS, "pr", "view", url, "--json", "number,title,body,author,url,isDraft")
        if not isinstance(data, dict):
            raise config.Error(f"gh pr view {url} failed: {why}")
        author = data.get("author") or {}
    data.update(author=author.get("login") or "?", headRefOid=current["head"]["sha"],
                baseRefName=(current.get("base") or {}).get("ref"),
                state="MERGED" if current.get("merged") else (current.get("state") or "?").upper())
    return data


def fetch_pr(repo, number, base, log):
    """GitHub can publish a PR before its pull ref: wait for that ref alone."""
    ref = f"pull/{number}/head"
    for tried in range(GITHUB_RETRIES + 1):
        code, out = fetch(repo, "origin", ref, base)
        if code == 0:
            return
        if out != f"fatal: couldn't find remote ref {ref}" or tried == GITHUB_RETRIES:
            raise config.Error(f"git fetch origin {ref} {base} failed in {repo}: "
                               f"{gitcall.fetch_diagnostic(out)}")
        delay = turns.transient_delay(tried + 1)
        log(f"WARN GitHub has not published {ref}; fetching again in {delay}s "
            f"({tried + 1}/{GITHUB_RETRIES})")
        time.sleep(delay)


def viewer_login():
    """This host's GitHub login, or None when gh cannot say.

    Unknown means not the seat's own PR: a review that cannot tell whose PR it
    is asks the inbox, never merges.
    """
    try:
        data, _ = gh_json(config.RUNS, "api", "user")
    except (Stopped, config.Error, OSError, ValueError):
        return None
    if isinstance(data, dict) and isinstance(data.get("login"), str) and data["login"]:
        return data["login"]
    return None


def by_viewer(author):
    """Whether `author` is this host's GitHub login, the account ak posts with; unknown is not."""
    if not author or author == "?":
        return False
    try:
        viewer = viewer_login()
    except Exception:  # noqa: BLE001 - an unknown login is nobody's
        return False
    return bool(viewer) and author.lower() == viewer.lower()


def own_pr_orchestrator(cfg, session_name, author):
    """(is_own, orchestrator) for a --review-pr of `author` launched from `session_name`.

    The seat's own PR is a review launched from a seat on a PR by this host's
    GitHub login: the orchestrator did the work itself and opened the PR, so its
    reviewer is picked against that model as if it had executed, through the
    same `reviewer_order` preference. Ownership is the launch plus the author; the
    orchestrator is the writer whose identity the independence check needs. An
    own PR with no session record or an unknown orchestrator model keeps its
    classification but cannot be reviewed or merged until the writer is known.
    """
    if not session_name or not by_viewer(author):
        return False, None
    try:
        selection = config.load_session(cfg, session_name, required=False)
        orchestrator = (selection or {}).get("orchestrator")
        if not orchestrator:
            return True, None
        config.model(cfg, orchestrator)
    except (config.Error, OSError, ValueError, KeyError, TypeError):
        return True, None
    return True, orchestrator


def pr_writer(cfg, state, session_name, author):
    """(is_own, orchestrator, effort) for the review `state` records: the writer it captured at
    launch, in preflight or the first attempt,
    stands -- a session record rewritten since must not replace it, or the reviewer's
    independence check would judge another model than the one that wrote this -- and a record
    with none asks the seat (`own_pr_orchestrator`).  A captured model the config no longer
    names is unknown, as the seat's would be.  The effort is the writer's as it was captured
    (the seat's for its orchestrator role at launch, on the receipt; a record from before it
    was kept has none),
    never the config's since: `ak models` counts the pull request under it.
    A record that names its writer is the seat's own, marked `own_pr` or not: each ak that may take a
    launch over has to read it so before a launch leaves the mark out, which puts it ahead in the
    queue (`gate.slot_order`)."""
    if "own_pr" not in state and not state.get("own_orchestrator"):
        if "launched_orchestrator" in state:
            is_own = bool(session_name and by_viewer(author))
            orchestrator = state.get("launched_orchestrator") if is_own else None
            if orchestrator:
                try:
                    config.model(cfg, orchestrator)
                except (config.Error, OSError, ValueError, KeyError, TypeError):
                    orchestrator = None
        else:
            is_own, orchestrator = own_pr_orchestrator(cfg, session_name, author)
        return is_own, orchestrator, config.worker_effort(config.at_efforts(cfg, state),
                                                          orchestrator, "orchestrator")
    is_own = bool(state.get("own_pr", True))
    orchestrator = state.get("own_orchestrator") if is_own else None
    if orchestrator:
        try:
            config.model(cfg, orchestrator)
        except (config.Error, OSError, ValueError, KeyError, TypeError):
            orchestrator = None
    effort = state.get("own_orchestrator_effort") if orchestrator else None
    return is_own, orchestrator, effort


def _matches_checkout(path, name_with_owner):
    origin = git(path, "remote", "get-url", "origin", check=False)
    return gitcall.owner_name(origin) == name_with_owner.lower()


def local_checkout(name_with_owner):
    """The checkout of that GitHub repo here (`orch.checkouts`), or None."""
    for path in orch.checkouts():
        if _matches_checkout(path, name_with_owner):
            return path
    return None


def _preflight_checkout(name_with_owner, log):
    """Locate the PR checkout and discovered aliases sharing its Git directory."""
    discovered = {}
    token = orch._LISTED_DIRS.set(discovered)
    try:
        checkout = checkout_for(name_with_owner, log)
    finally:
        orch._LISTED_DIRS.reset(token)
    same = {str(checkout)}
    if known := discovered.get(checkout):
        common = known[0]
        same.update(str(p) for p, info in discovered.items() if info and info[0] == common)
        if common.name == ".git":
            same.add(str(common.parent))
    return checkout, same


def checkout_for(name_with_owner, log):
    """`local_checkout` (so agentkit's own is ~/agentkit), cloned under ~/code with gh if there
    is none yet."""
    if found := local_checkout(name_with_owner):
        return found
    target = config.CODE / name_with_owner.split("/")[1]
    if target.exists():
        raise config.Error(f"{target} exists and is not a clone of {name_with_owner}")
    config.CODE.mkdir(mode=0o700, parents=True, exist_ok=True)
    log(f"cloning {name_with_owner} into {target}")
    rc, out = gitcall.gh(config.CODE, "repo", "clone", name_with_owner, str(target), "--", "-q")
    if rc != 0:
        if stopped(rc, out):
            raise Stopped(gitcall.diagnostic(out))
        raise config.Error(f"gh repo clone {name_with_owner} failed: {gitcall.diagnostic(out)[-400:]}")
    return target


def post_review(lp, url, verdict):
    """The findings, as a GitHub review: a comment on PASS, changes requested on FAIL.

    A PR the account ak posts with opened always comments, the seat's own or not: GitHub
    rejects a changes-requested review from the PR's author, which would turn a FAIL into
    an error.
    """
    head = lp.state["head_sha"]
    lp.state["review_posted"] = False
    lp.state.pop("review_stale", None)
    lp.state.pop("review_error", None)
    try:
        current = pr_view(url)
    except Stopped:
        raise
    except config.Error as exc:
        lp.state["review_error"] = f"cannot verify the PR head: {exc}"
        lp.write()
        return False
    if current["headRefOid"] != head or current.get("state") != "OPEN":
        lp.state["review_stale"] = True
        lp.state["review_error"] = "PR head changed or closed; discarded review"
        if not lp.state.get("own_pr"):
            lp.state["review_error"] += "; watcher will re-queue"
        lp.log(f"WARN {lp.state['review_error']}")
        lp.write()
        return False
    path = lp.run_dir / "review.md"
    path.write_text(github_body(
        f"agentkit review of {head[:12]} by {lp.reviewer} (run {lp.run_dir.name})\n\n"
        + overridden_section(lp.state) + lp.findings.strip() + "\n", lp.run_dir.name))
    how = ("COMMENT" if verdict == "PASS" or lp.state.get("own_pr") or by_viewer(lp.state.get("author"))
           else "REQUEST_CHANGES")
    owner, repo, number = PR_PARTS.match(url).groups()
    rc, out = gitcall.gh(lp.run_dir, "api", f"repos/{owner}/{repo}/pulls/{number}/reviews",
                 "--method", "POST", "-f", f"commit_id={head}", "-f", f"event={how}",
                 "-F", f"body=@{path}")
    lp.state["review_posted"] = rc == 0
    if rc == 0:
        lp.log(f"--- review posted to {url} ({how})")
    else:
        lp.state["review_error"] = f"gh api review {how} exited {rc}: {out[-300:]}"
        lp.log(f"WARN could not post the review to {url}: {out[-300:]}")
    lp.write()
    return rc == 0


def own_pr_fix(state):
    """(round, turn name) of the fix a seat's own PR's next head comes from, which its review
    shares: the next round's `executor`, or a landing red's (`landing_fix`) in the round whose
    PASS it repairs, under a name for each red, so neither that round's fixer nor an earlier
    red's stands for it, and the next round still starts in a directory of its own."""
    done = len(state.get("round_summaries") or [])
    if state.get("landing_fix"):
        return done, f"landing-{sum(state.get(key, 0) for key in LANDING_COUNTS)}-fixer"
    return done + 1, "executor"


def own_pr_first_review(repo, url, number, base_sha, target_sha, head, run_dir):
    """(the lines a seat's own PR's first review reads, the sentence refusing that review or
    None), or None where no first review is ahead: a PR a review already judged in this run
    or any, whose later rounds review whatever the fix left.  The
    seat builds at most `config.policy`'s `orchestrator_lines` added lines, as `seat_lines`
    counts them against the target's tip the change will land on, and a PR
    that re-adds most of a budget-failed one's lines, no real split of it, inherits that one's
    rounds (`replacement_refusal`).  The numbers are the run's, as the seat that launched it
    holds them (`config.seat_numbers`)."""
    if change_reviewed(pr=url):
        return None
    state = run_record.read_state(run_dir) or {}
    workers = state.get("workers") if isinstance(state.get("workers"), list) else None
    policy = run_record.policy_of(state)
    numbers = config.seat_numbers(None if workers is not None else run_session(state), policy,
                                  record=None if workers is None else {"workers": workers})
    limit = numbers["orchestrator_lines"]
    read, over = seat_lines(repo, target_sha, head, limit)
    if over:
        action = ("Split it into smaller PRs." if numbers["executor_lines"] == 0 else
                  "Write it as a task and launch it; a worker builds it")
        return read, (f"PR #{number} adds {read} lines (generated files and unchanged moves aside): "
                      f"too big for the seat, which builds at most {limit} added "
                      f"lines. {action}")
    # the rounds are the run's own: a seat's saved reviewers say what its rulebook words, not
    # what a run it launched does (`run_record.review_off`)
    return read, (None if run_record.review_off(state)
                  else replacement_refusal(repo, target_sha, head, number, read,
                                           policy["review_rounds"], exclude=run_dir))


def own_pr_base_refusal(repo, number, base):
    """Why a seat's own PR cannot land on `base`, or None: it would land on its base, so one
    stacked on an unmerged change would land into that branch under that branch's own review,
    never on the repository's default branch."""
    default = origin_default(repo)
    if base == default:
        return None
    return (f"PR #{number} is based on {base}, not {default}: "
            f"ak lands a seat's own PR on {default} only. If it builds on "
            f"an unmerged change, wait for that to land, then rebase this "
            f"branch onto origin/{default} and point the PR at {default}")


def unanswered_head(repo, head):
    """Why no round of a seat's own PR's review starts on `head`, or None: its AGENTS.md has no
    `users:` answer (`users_refusal`).  Asked of every round's head, review off too, not only a
    first review's: a head moves while a launch waits, and with a push, a fix or a resume, and
    the seat hears the question before any turn is spent on one."""
    return users_refusal(repo, head, "Add the chosen line to AGENTS.md's front matter on the "
                                     "PR's branch.")


def pr_review_blocked(lp, exc):
    """A PR review's blocked ending, from a round, its fixer turn or a gate on its head before
    any reviewer is picked: no reviewer's harness can run, the task cannot be done as written,
    the PR is more than a first review takes, or its head has no `users:` answer
    (`unanswered_head`).  Recorded as a task run's is, its result
    written, its wait for a push and its pending round over; never an `error` the tick would
    retry into the same harness."""
    lp.log(f"BLOCKED {exc}")
    lp.state.update({"state": "blocked", "verdict": "BLOCKED", "error": str(exc),
                     "blocked": exc.section, "finished_at": time.time()})
    for key in ("own_pr_wait", "own_pr_round_pending"):
        lp.state.pop(key, None)
    lp.write()
    write_result(lp.run_dir, lp.state, lp.cmds or ["(none declared)"], lp.log, lp.cfg)
    return lp.state


def pr_review_failed(lp, why):
    """A seat's own PR review's `fail` ending on a changed fact -- the PR closed, its head
    moved under a fix, a head that needs a round the change no longer has -- for its seat to
    decide.  Its result written, and nothing left to act on: no wait for a push, no pending
    round, no landing fix, no place in the line."""
    lp.state.update(state="fail", error=why, finished_at=time.time())
    for key in ("own_pr_wait", "own_pr_round_pending", "landing_fix", "waiting_on"):
        lp.state.pop(key, None)
    lp.write()
    write_result(lp.run_dir, lp.state, lp.cmds or ["(none declared)"], lp.log, lp.cfg)
    lp.log(f"FAIL {why}")
    return lp.state


def fix_own_pr(cfg, run_dir, url, state, opts, log):
    """The fixer turn a FAIL on a seat's own PR gets while rounds are left.

    The findings go to a model on the run's own checkout of the reviewed head, as a task
    run's fixer gets them, and what it commits is pushed to the PR branch over that head
    (`--force-with-lease`) for the next round to review.  Nothing is typed into the seat and
    no process waits for it: the seat hears the ending, as of any run.  A fixer that commits
    nothing -- a dispute, `not-needed` -- leaves the head where it is, reviewed again with
    what it handed in.  The push is written down (`delivery_sha`) before it is tried, so a
    resume after a crash pushes again instead of fixing twice.  A head pushed by
    hand before the fix starts is what the next round reviews; one pushed while the fix was
    made, or a PR closed, ends the run `fail`: a changed fact means a new review, never a fix
    pushed over somebody's commit.  Returns whether the next round may run.
    """
    reviewed = state["head_sha"]
    number = PR_PARTS.match(url).group(3)
    lp = pr_loop(cfg, run_dir, state, opts, log)
    lp.rnd, turn = own_pr_fix(state)
    state.update(state="running", **run_record.process_owner(), finished_at=None)
    run_record.save_state(run_dir, state)

    current = pr_head(lp.run_dir, url)
    if current.get("state") != "open":
        pr_review_failed(lp, f"{url} is {current.get('state', '?')}, not open")
        return False
    remote, pushed = current["head"], state.get("delivery_sha")
    if pushed == reviewed:
        # the landing's own delivery of the reviewed head, recorded before a required check
        # went red: no fix of this round was pushed
        pushed = None
    head = git(lp.wt, "rev-parse", "HEAD")
    if remote["sha"] != reviewed and remote["sha"] != pushed:
        if turns.latest_worker_turn(lp.round_dir, turn) is not None and not pushed:
            # the seat pushed while the fix was made (the turn cut off before its push):
            # never pushed over its commit, never reviewed as if it were the seat's
            pr_review_failed(lp, "the PR head moved while the fix was made; review it with a new run")
            return False
        # pushed by hand before the fix started, or after the fix was pushed: that head is
        # what the next round judges, from a checkout the round accepts, the reviewed head
        # or the fix it pushed (`own_pr_heads`)
        if not pushed and head != reviewed:
            git(lp.wt, "reset", "--hard", reviewed)
        # the seat's own head is reviewed as a round, as any new head is (`review_pr_round`
        # holds a landing fix to the heads the run wrote), and a head that needs a round the
        # change no longer has goes back to its seat
        why = own_pr_budget(url, run_dir, len(state.get("round_summaries") or []))[1]
        if why:
            pr_review_failed(lp, why)
            return False
        lp.write()
        log(f"the PR head moved to {remote['sha'][:12]} since the review; reviewing it")
        return True
    if not (pushed and pushed != reviewed and head == pushed):
        # the round's fixer turn, as its directory records it (`latest_worker_turn`, which
        # sees a turn handed to another model too): one that closed did its work and HEAD is
        # what it left; one the host cut off is resumed by execute on the checkout as it
        # left it, under its own name; none yet starts from the reviewed head
        turned = turns.latest_worker_turn(lp.round_dir, turn) is not None
        name = turns.open_worker(lp.round_dir, turn)[0]
        if not (turned and name is None):
            if not turned and head != reviewed:
                git(lp.wt, "reset", "--hard", reviewed)     # the line left the checkout elsewhere
            if name is None:
                # a fresh turn is the seat's own model, headless: a fix to the orchestrator's
                # PR is its work; one cut off is resumed by the model it was handed to, which
                # execute recorded, and the next round's reviewer is picked against whoever
                # wrote the fix
                lp.executor = state["executor"] = state["own_orchestrator"]
            log(f"--- {'landing fixer' if state.get('landing_fix') else f'round {lp.rnd}/{lp.rounds}: fixer'} "
                f"{lp.executor} (findings on PR #{number})")
            planned = plan_context(run_session(state))      # a fix may bear on more than its finding
            lp.context = (fix_body(state, current.get("body"), lp.cmds, number)
                          + (planned and f"\n\n{planned}The review judges this PR against them.")
                          + repo_rules(lp.wt, state["base_sha"]))
            fix = (f"{lp.context}\n\n{overridden_section(lp.state, with_log=True)}"
                   f"## Reviewer findings to fix\n{without_followups(lp.findings)}")
            try:
                # what the fixer says stays in its turn's directory, where the next round's
                # record reads it (`fixer_words`), resumed after a cut or not
                execute(lp, "fixer", fix, name or turn)
            except Blocked as exc:
                pr_review_blocked(lp, exc)
                return False
        pin_checkout(lp)        # the next round judges what the fix left, its landing's rebase gone
        head = git(lp.wt, "rev-parse", "HEAD")
        # the PR as it stands after the fix, whatever the fix left: a closed PR or a head
        # pushed meanwhile ends the run, never a review of what the fixer did not see
        current = pr_head(lp.run_dir, url)
        remote = current["head"]
        if current.get("state") != "open":
            pr_review_failed(lp, f"{url} is {current.get('state', '?')}, not open")
            return False
        if remote["sha"] != reviewed:
            pr_review_failed(lp, "the PR head moved while the fix was made; review it with a new run")
            return False
        if head == reviewed:
            log("the fixer committed nothing; the next round reviews this head with what it handed in")
            lp.write()
            return True
        state["delivery_sha"] = head
        lp.write()
    if remote["sha"] != head:
        push_pr_branch(lp, remote, head, reviewed)
        log(f"--- pushed the fix {head[:12]} to {remote['ref']}")
    return True


def pr_loop(cfg, run_dir, state, opts, log):
    """A PR review's record as a loop, for the steps between its rounds: a merge, a settled
    round.  Like every loop it writes back only what it changed."""
    _, body, _ = taskfile.parse_task(run_dir / "task.md")
    cmds = taskfile.done_when(body, run_dir / "task.md")
    return Loop(cfg, run_dir, state, opts, log, Path(state["worktree"]), body, cmds, body)


@_pr_env
def review_pr(cfg, run_dir, url, opts, log):
    """Own PRs get a fixer turn between reviews; other authors get a single review."""
    while True:
        state = run_record.read_state(run_dir) or {}
        if state.get("own_pr_wait") and state.get("own_pr"):
            if not fix_own_pr(cfg, run_dir, url, state, opts, log):
                return state
        if (state.get("waiting_on") or {}).get("line") and not state.get("merged"):
            # a merge already recorded is settled below, never sent back to a line that skips it
            state.update(state="running", **run_record.process_owner(), error=None, finished_at=None)
            run_record.save_state(run_dir, state)
            lp = pr_loop(cfg, run_dir, state, opts, log)
            merge_own_pr(lp, url)
            if state.get("state") != "waiting":
                state.pop("own_pr_round_pending", None)
            if state.get("state") == "waiting":
                state["finished_at"] = ended_at(state)
            elif not state.get("own_pr_wait"):
                state.pop("waiting_on", None)
                state.update(state="pass" if state["verdict"] == "PASS" else "fail",
                             finished_at=time.time())
            lp.write()
            write_result(run_dir, state, lp.cmds or ["(none declared)"], log, cfg)
        elif (state.get("merged") or (state.get("own_pr") and state.get("own_pr_round_pending")
                                      and state.get("verdict"))):
            # A durable verdict still owes its post and delivery, even in round three or of
            # a landing fix's re-review, which records no round.
            state.update(state="running", **run_record.process_owner(), error=None, finished_at=None)
            run_record.save_state(run_dir, state)
            lp = pr_loop(cfg, run_dir, state, opts, log)
            state = settle_pr_round(lp, url, pr_view(url, observe=observe_delivery(lp)))
        else:
            state = review_pr_round(cfg, run_dir, url, opts, log)
        if not state.get("own_pr_wait"):
            return state


def _pr_checkout(prior, name, log):
    if not (saved := _pr_repo(prior)):
        return checkout_for(name, log)
    # Only the saved project can use its rewrites to identify itself.
    listed = saved in orch.checkouts()
    if listed and _matches_checkout(saved, name):
        return saved
    _pr_git()
    repo = saved if listed and _matches_checkout(saved, name) else checkout_for(name, log)
    _pr_git(repo)
    return repo


@_pr_env
def review_pr_round(cfg, run_dir, url, opts, log):
    """Check out the PR head, have the reviewer judge it, post the verdict, land or offer."""
    receipt = run_record.read_state(run_dir) or {}
    workers, reviewers = config.role_groups(cfg, run_workers(cfg, receipt),
                                            receipt.get("reviewers"))
    if reviewers is not None:
        refuse_outside_group(cfg, opts.get("--review"), reviewers, "reviewer")
    reviewers = reviewers if reviewers is not None else workers
    session_at_launch = launch_session(run_dir)
    info = pr_view(url)
    prior = run_record.read_state(run_dir) or {}
    if info.get("state") != "OPEN":
        raise Refused(f"{url} is {info.get('state', '?')}, not open")
    is_own, orchestrator, writer_effort = pr_writer(cfg, prior, session_at_launch, info["author"])
    if is_own and not orchestrator:
        raise Refused("no session record names the writer of this PR; "
                      "review of the seat's own PR needs its orchestrator")
    summaries = prior.get("round_summaries", []) if is_own else []
    # a landing fix (`fail_pr_landing`) is re-reviewed in the round whose PASS it repairs, which
    # enters no round history and spends no round, however the budget stands -- on a head the
    # run wrote (`own_pr_heads`): one the seat pushed meanwhile is the seat's own, a round
    landing_fix = bool(is_own and prior.get("landing_fix")
                       and info["headRefOid"] in own_pr_heads(prior))
    if is_own and prior.get("landing_fix") and not landing_fix:
        # off the record as it stands now, under its lock: a whole save of `prior` would put
        # the record as it was read over a watcher's write since
        prior.pop("landing_fix")
        with run_record.record(run_dir) as current:
            current.pop("landing_fix", None)
    rnd, turn = own_pr_fix(prior if is_own else {})
    off = run_record.review_off({**receipt, "own_pr": is_own})
    n_rounds = 0 if off else 1
    if is_own and not off:
        # the pull request's budget, less what earlier runs spent on it: this run's rounds
        # are what is left, and a fourth round is refused whichever run would spend it
        n_rounds, why = own_pr_budget(url, run_dir)
        if not landing_fix and (spent := len(summaries)):
            why = own_pr_budget(url, run_dir, spent)[1]
        if why and summaries and prior.get("head_sha") != info["headRefOid"]:
            # a head the seat pushed needs a round the change no longer has: the run ends
            # with the budget's own sentence, for its seat to decide
            lp = pr_loop(cfg, run_dir, prior, opts, log)
            lp.state["head_sha"] = info["headRefOid"]
            return pr_review_failed(lp, why)
        if why:
            raise Refused(why)
    advancing = bool((prior.get("own_pr_wait") or (summaries and (
                         summaries[-1]["verdict"] == "FAIL" or prior.get("review_stale"))))
                     and prior.get("head_sha") != info["headRefOid"])
    if prior.get("worktree"):
        at = git(prior["worktree"], "rev-parse", "HEAD")
        # what the run judges (`pin_checkout`): its landing's rebase, or the head a landing
        # fixer left, never the rebase that fixer started over
        recorded = pinned_head(prior) if prior.get("head_sha") else (prior.get("review") or {}).get("head_sha")
        # a reset to the head this round moves to may have finished just before a crash;
        # the checkout stands on the fix the run pushed when the seat pushed over it
        moved = advancing and at in (info["headRefOid"], *own_pr_heads(prior))
        if ((at != recorded and not moved)
                or (prior.get("head_sha") != info["headRefOid"] and not advancing)):
            raise config.Error("the PR head or review checkout changed; existing work is kept "
                               "for inspection")
    previous = saved_findings(run_dir, prior) if is_own else ""
    # Persist before fetch/checkout/provider work: the PR can move at any of those steps.
    receipt = stamp_origin({**(run_record.read_state(run_dir) or {}), "run_id": run_dir.name,
                         "state": "running", **run_record.process_owner(),
                         "launched_session": session_at_launch,
                         "review_pr": url, "head_sha": prior["head_sha"] if advancing else info["headRefOid"],
                         "own_pr": is_own, "own_orchestrator": orchestrator if is_own else None,
                         "own_orchestrator_effort": writer_effort if is_own else None,
                         "started_at": prior.get("started_at") or time.time(), "review_posted": False})
    # `own_pr_wait` stays until the new head's checkout is written down below: a fetch that
    # fails or a process that dies before then still lets the next attempt move to that head
    if advancing:
        receipt["review_session"] = None
    run_record.save_state(run_dir, receipt)
    owner, name, number = PR_PARTS.match(url).groups()
    repo = _pr_checkout(prior, f"{owner}/{name}", log)
    base, head = info["baseRefName"], info["headRefOid"]
    if is_own:
        # preflight checks this at launch; re-checked here because the PR target can move
        # while queued or between rounds
        why = own_pr_base_refusal(repo, number, base)
        if why:
            raise Refused(why)
    jobs.forget_owner_words(log)
    fetch_pr(repo, number, base, log)
    git(repo, "rev-parse", "--verify", "--quiet", f"{head}^{{commit}}")
    target_sha = git(repo, "rev-parse", f"origin/{base}^{{commit}}")
    base_sha = git(repo, "merge-base", target_sha, head)
    # read before any checkout is made: a plan that refuses the review leaves nothing behind
    planned = plan_context(session_at_launch) if is_own else ""
    if prior.get("worktree"):
        wt, branch = Path(prior["worktree"]), prior["branch"]
        if advancing:
            git(wt, "reset", "--hard", head)
    else:
        wt, branch = make_worktree(repo, run_dir.name, f"pr-{number}", head)
    tests = gitcall.declared_suite(wt, base, ref=target_sha)
    # With review off the suite runs at landing, unless this PR stays local. Reviewed own
    # PRs defer their suite; other reviews have no landing line.
    defer = not opts.get("--no-merge") if off else is_own
    cmds = [f"{tests}  # once" if defer else tests] if tests else []
    title = f"Review PR #{number}: {info['title']}"
    if is_own:
        # what the seat wrote of its own PR stays on GitHub: its reviewer judges the diff
        # against the plan ak holds, never the author's account of its work
        wrote = (f"The {session_at_launch} seat's orchestrator {orchestrator} wrote this diff; "
                 "review it as that model's work.\n\n")
    else:
        wrote = ("Nobody from agentkit executed anything here; the diff is the author's, and the "
                 f"PR states its intent.\n\n## The PR says\n"
                 f"{(info.get('body') or '(no description)').strip()}\n\n")
    body = (f"# {title}\n\n## Goal\nJudge {url} by {info['author']} against this repository: "
            f"its AGENTS.md, README, tests and conventions. {wrote}"
            + (planned and f"{planned}An outcome on this repository that this PR claims to deliver "
               "but misses is a finding whose proof is that line's check, run with `--run`.\n\n")
            + done_when_block(cmds))
    (run_dir / "task.md").write_text(f"---\nrepo: {repo}\nrounds: {n_rounds}\n---\n{body}")
    state = stamp_origin({**(run_record.read_state(run_dir) or {}), "run_id": run_dir.name,
             "title": title, "task": str(run_dir / "task.md"),
             "launched_session": session_at_launch, "repo": str(repo), "scratch": False,
             "review_pr": url, "pr": url, "head_sha": head, "author": info["author"],
             "own_pr": is_own, "own_orchestrator": orchestrator if is_own else None,
             "own_orchestrator_effort": writer_effort if is_own else None,
             "base": f"origin/{base}", "target": base, "base_sha": base_sha,
             "target_sha": target_sha, "branch": branch,
             "worktree": str(wt), "executor": prior.get("executor"),
             # the saved one until the pick below: a resume parked before it still names whose
             # conversation `review_session` is
             "reviewer": prior.get("reviewer"), "rounds": n_rounds,
             "state": "running", "verdict": None, **run_record.process_owner(), "started_at": receipt["started_at"],
             "finished_at": None, "round_summaries": summaries, "findings": previous, "merge_method": "squash",
             "no_merge": (not is_own and not off) or bool(opts.get("--no-merge")), "merged": False,
             "merge_note": None, "reported": False})
    # a review is a run like any other: its history row carries its task's size, measured
    # off the same body the task file on disk holds
    sized_words, sized_points, sized_checks = taskfile.task_size(
        body, taskfile.done_when(body, run_dir / "task.md"))
    state.update(task_words=sized_words, task_points=sized_points,
                 task_checks=sized_checks)
    if not prior.get("worktree"):
        # Capture the checkout's caller Git controls once, before project overrides, without storing values.
        state[gitcall.PR_GIT_FIELD] = gitcall.controls_fingerprint(_RUN_CONTEXT.pr_git)
    if is_own:
        # Kept through post failures and cleared only when this verdict is settled.
        state["own_pr_round_pending"] = rnd
    state.pop("own_pr_wait", None)       # this head is checked out and recorded
    # A previous round's intended push and review prove nothing about this head.
    for key in ("delivery_sha", "delivery_origin", "delivery_source", "delivery_conflict", "review"):
        state.pop(key, None)
    run_record.save_state(run_dir, state)
    join_session_project(session_at_launch)     # a review is a launch too, and votes
    history_start(state, log)
    log(f"worktree {wt} on {branch}: PR #{number} by {info['author']} at {head[:12]}, "
        f"base origin/{base} ({base_sha[:12]})")
    exclude_junk(wt, log)
    load_repo_env(repo, log)

    # preflight refuses these before the run waits for a slot; here again on the head checked
    # out, which may have moved since, as on a resume or a restart — checks-only runs too,
    # where `own_pr_first_review` still enforces the seat's size cap, except on ak's own
    # landing repair (`landing_fix`), which has no prior review summary to exempt it
    first = is_own and not landing_fix and own_pr_first_review(
        repo, url, number, base_sha, target_sha, head, run_dir)
    why = is_own and (unanswered_head(repo, head) or (first or (0, None))[1])
    if why:
        lp = Loop(cfg, run_dir, state, opts, log, wt, body, cmds, body)
        return pr_review_blocked(lp, Blocked(why, f"## Blocked\n\n{why}"))
    if first and not off:
        # what the first review reads, whatever the run's ending (`roundloop.first_review_ceiling`)
        history.first_review(state.get("run_id"), first[0], log=log)

    if off:
        lp = Loop(cfg, run_dir, state, opts, log, wt, body, cmds, body)
        lp.rnd = 1
        lp.round_dir.mkdir(parents=True, exist_ok=True)
        ok, dw_log = verify_work(lp)
        review(lp, "", ok, dw_log)
        return settle_pr_round(lp, url, info)

    providers = collect_usage(cfg)
    # the reviewer is picked against everyone who wrote part of the head under review: the
    # orchestrator, and every model a fixer turn ran on or was handed to; none comes first,
    # and none of their lab while one of another is marked (`ready_order`)
    writers = head_writers({**prior, "own_orchestrator": orchestrator, "own_pr": True}) if is_own else []
    order = reviewer_order(cfg, writers, ready_order(cfg, providers, reviewers, log,
                                                     role="reviewer", writers=writers))
    # a --bg parent's reviewer, adopted when it is still in the live order
    preset_rev = (run_record.read_state(run_dir) or {}).get("launch_reviewer")
    try:
        if preset_rev:
            config.model(cfg, preset_rev)
    except config.Error:
        preset_rev = None
    if preset_rev and preset_rev not in order:
        preset_rev = None   # a saved reviewer keeps its identity; a stale one does not
    if opts["--review"]:
        config.model(cfg, opts["--review"])
        refuse_unready(cfg, providers, opts["--review"], "reviewer")
        if is_own:
            review_providers(cfg, orchestrator, opts["--review"])
        reviewer = opts["--review"]
    elif preset_rev or order:
        reviewer = preset_rev or order[0]
    elif refusal := run_refusal(cfg, providers, None, False, None, reviewers):
        raise config.Error(refusal)     # barred, gone or unready: no refill staffs it
    else:
        # only the review is left, whatever step a fixer turn wrote down before it: the run
        # waits for a reviewer, not for its fixer's window (`staffing.resume_needs_executor`)
        with run_record.record(run_dir) as current:
            if current.stopped:     # a stop during the pick is the run's end, as it left it
                raise run_record.StopRequested(f"{run_dir.name} was stopped")
            current.update(step="reviewer", step_at=time.time(), step_round=rnd)
        raise QuotaDry("no marked reviewer has room to review")
    # a pick other than the saved reviewer takes the review over, as a task's is: the saved
    # one's conversation is not its own; the saved one picked again goes on in it
    replace_reviewer(state, reviewer, cfg=cfg)
    state.pop("launch_reviewer", None)   # consumed: a resume re-picks, as before
    run_record.save_state(run_dir, state)
    if is_own:
        log(f"reviewer={reviewer} (own PR of the {session_at_launch} seat; "
            f"picked against orchestrator {orchestrator})")
    else:
        log(f"reviewer={reviewer} (no executor: this is a review of somebody else's PR)")
    if session_at_launch and not prior.get("reviewer"):
        # the first reviewer pick starts the review: the launch line (on the terminal
        # for a foreground launch, in the log for a --bg child whose parent printed it)
        print(launch_line(run_dir.name, title, None, reviewer,
                          self_review=bool(is_own and same_model(cfg, orchestrator,
                                                                 reviewer))))
    body += repo_rules(wt, base_sha)
    run_record.save_state(run_dir, state)
    lp = Loop(cfg, run_dir, state, opts, log, wt, body, cmds, body)
    lp.rnd = rnd
    lp.round_dir.mkdir(parents=True, exist_ok=True)
    state.pop("final_check", None)
    if not is_own:
        # A retried review starts without a stale log from an attempt interrupted before its verdict.
        (lp.round_dir / "donewhen.log").unlink(missing_ok=True)
    ok = None
    if not tests:
        dw_log = "(AGENTS.md declares no `tests:` command; nothing was run)"
    else:
        dw_log = "(the repository suite runs after a passing review; nothing was run before this review)"
    log(dw_log)
    # no suite stands in for it before the review, and a PASS on this head is what merges or runs tests
    failure = rules_check(lp)
    if failure:
        ok, dw_log = False, f"{dw_log}\n\n{failure}"
        log(failure)
    if is_own:
        summary = (f"PR #{number} by {info['author']}: {info['title']}. "
                   f"{orchestrator} wrote this; review its diff.")
        said = fixer_words(lp.round_dir, turn)      # the fixer's own words, for the record alone
        if said:
            summary += f"\n\n## What the fixer said\n{said}"
    else:
        summary = (f"PR #{number} by {info['author']}: {info['title']}. agentkit executed nothing; "
                   "review the author's diff.")
    try:
        if landing_fix:
            verdict = review(lp, summary, ok, dw_log, record=False,
                             preface=f"Re-review after the landing fix.\n\n## The last round\n{previous}")
        elif summaries:
            verdict = review(lp, summary, ok, dw_log,
                             preface=f"Re-review after a push.\n\n## The last round\n{previous}")
        else:
            verdict = review(lp, summary, ok, dw_log)
    except Blocked as exc:
        return pr_review_blocked(lp, exc)
    return settle_pr_round(lp, url, info)


def settle_pr_round(lp, url, info):
    """Finish a recorded round without spending another review on the same head."""
    cfg, run_dir, state, log, cmds = lp.cfg, lp.run_dir, lp.state, lp.log, lp.cmds
    verdict, head, is_own = state["verdict"], state["head_sha"], state.get("own_pr")
    number = PR_PARTS.match(url).groups()[-1]
    if not state.get("merged"):
        restore_review_checkout(lp, "reviewer")
    off = run_record.review_off(state)
    posted = off or state.get("review_posted") or post_review(lp, url, verdict)
    if not posted:
        restore_weight(lp)
    if not posted and not (is_own and state.get("review_stale")):
        # the job was a review on GitHub; a verdict nobody can read there is not one, so the
        # run is an error -- no merge offer -- and `ak watch` launches it again next tick
        state["error"] = f"the review was not posted to {url}: {state.get('review_error')}"
        state["state"], state["finished_at"] = "error", time.time()
        run_record.save_state(run_dir, state)
        write_result(run_dir, state, cmds or ["(none declared)"], log, cfg)
        log(f"ERROR {state['error']}")
        return state
    if (is_own or off) and state.get("no_merge") and verdict == "PASS" and posted:
        # launched with --no-merge: the verdict is the whole delivery
        state["merge_note"] = "not merged: the review was launched with --no-merge"
    elif verdict == "PASS" and posted and not state.get("merged"):
        if is_own or off:
            # the verdict owes its delivery until it lands, fails or goes back to its writer:
            # a delivery that errors keeps the mark, and with it the checkout a retry needs
            merge_own_pr(lp, url)
            if state.get("state") != "waiting":
                state.pop("own_pr_round_pending", None)
            if state.get("state") == "waiting":
                state["finished_at"] = ended_at(state)
            elif not state.get("own_pr_wait"):
                state.pop("waiting_on", None)
                state.update(state="pass" if state["verdict"] == "PASS" else "fail",
                             finished_at=time.time())
            if not state.get("own_pr_wait"):
                state.pop("landing_fix", None)  # a new landing red still owes its fixer
            lp.write()
            write_result(run_dir, state, cmds or ["(none declared)"], log, cfg)
            return state
        green, why = checks(lp, url)
        try:
            current = pr_view(url)
        except Stopped:
            raise
        except config.Error:
            current = {}
        if green and current.get("headRefOid") == head and current.get("state") == "OPEN":
            question = f"PR #{number} by {info['author']}: {info['title']}. Merge? yes/no"
            pending = {"question": question, "url": url, "sha": head, "asked": False}
            if watch.ask_inbox(cfg, question, url, head, log,
                               typed=lambda: pending.update(asked=True)) == 0:
                state["merge_note"] = f"offered to the {config.inbox()} session at {head[:12]}"
            else:
                state["merge_note"] = "merge question requires retry"
                state["pending_inbox"] = pending
        else:
            if green:
                why = "the PR head changed, closed, or could not be verified after the checks"
            state["merge_note"] = f"not offered for merge: {why}"
            log(f"WARN {state['merge_note']}")
    # An obsolete verdict still supplies the next round's findings. The push wait
    # observes the moved head or closure immediately, including after a post retry.
    for key in ("waiting_on", "line_joined"):     # whatever this round settled to, it is out of the line
        state.pop(key, None)
    why = rescope(state)
    if why:
        # a post-retry resume carrying `--rounds` never reopens a budget this round already cut
        lp.rounds = state["rounds"] = len(state["round_summaries"])
    if is_own and not off and (verdict == "FAIL" or not posted) and not why and (
            lp.rnd < lp.rounds or extra_round(state, lp.rnd + 1)):
        state.update(state="running", finished_at=None, own_pr_wait=head)
        state.pop("recovery_pending", None)
    else:
        state["state"] = "pass" if verdict == "PASS" and posted else "fail"
        state["finished_at"] = time.time()
        if why:
            state["error"] = why
            log(why)
        elif not posted:
            state["error"] = state["review_error"]
    state.pop("own_pr_round_pending", None)
    state.pop("landing_fix", None)
    run_record.save_state(run_dir, state)
    write_result(run_dir, state, cmds or ["(none declared)"], log, cfg)
    return state


def own_pr_budget(url, run_dir, own=0):
    """`round_budget` for a seat's own pull request, `own` the rounds this run spent on it:
    the one place its arguments are read.  A round past them that its record opens
    (`extra_round`) is left while the run goes on from the FAIL before it, waiting for its
    push (`own_pr_wait`) or reviewing it (`own_pr_round_pending`): a review that ended has none."""
    state = run_record.read_state(run_dir) or {}
    if run_record.review_off(state):
        return 0, None
    if (state.get("own_pr_wait") or state.get("own_pr_round_pending")) and extra_round(state, own + 1):
        return 1, None
    budget = run_record.policy_of(state)["review_rounds"]
    return round_budget(budget, budget, pr=url, exclude=run_dir,
                        what=f"PR #{PR_PARTS.match(url).group(3)}", own=own)


def already_under_way(task_path, repo, title, cmds, exclude=None):
    """Runs still going in the same repository that look like the same job, newest first.

    A match is a run whose state is `running` or `queued` with a live process
    (`process_active`), in the task's repository, launched by anybody, where either a
    done-when of the new task and of the running run name the same test file absent
    from the local origin default tip -- not a general check, which three other jobs
    there whose titles do not name it ran too,
    unless both titles name it -- or the new task's resolved path is the `task_file`
    recorded at launch.  Each match is a dict with the run's
    id, seat (None for nobody's), started_at, title, shared test files and shared
    task file.  Read-only: run state comes only from matching(), run_dirs(),
    read_state() and process_active(), and a run's done-when from its own task.md.  A
    scratch task, or one whose repository cannot be resolved, is never checked.
    """
    def test_files(commands):
        """Done-when tokens naming a test file, quotes stripped for the comparison.

        The basename itself has to look like a test: a shared runner such as
        `bash tests/smoke.sh` names no test file, however many jobs run it.
        A glob pattern names no single test file.
        """
        found = set()
        for command in commands:
            for token in command.split():
                name = token.strip("\"'")
                if not name or any(char in name for char in "*?["):
                    continue
                stem = name.rsplit("/", 1)[-1]
                base = stem.rsplit(".", 1)[0] if "." in stem else stem
                if stem.startswith("test_") or base.endswith("_test"):
                    found.add(name)
        return found

    if repo is None:
        return []
    def ours(directory, state, run_meta):
        """Whether a run works in the task's repository.

        Old receipts have no `repo` until the run builds its worktree, so those
        are matched through the repo their own task names; without one there is
        nothing to compare.
        """
        try:
            if state.get("repo"):
                return Path(state["repo"]).expanduser().resolve() == repo
            return bool(run_meta.get("repo")) and \
                task_repo(run_meta, directory / "task.md") == repo
        except (config.Error, OSError):
            return False

    def names(text, name):
        """Whether a title names what the test file `name` checks.

        A title word is a word of the file's own name, or one of three or more letters
        with a plain ending added (invoice and invoices, round and rounding); any longer
        prefix would read `allow` as naming test_all.py.
        """
        subject = set(re.findall(r"[a-z0-9]+",
                                 name.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower())) - {"test"}
        for word in re.findall(r"[a-z0-9]+", (text or "").lower()):
            for part in subject:
                short, long = sorted((word, part), key=len)
                if long == short or (len(short) >= 3 and long.startswith(short)
                                     and long[len(short):] in ("s", "es", "d", "ed", "ing")):
                    return True
        return False

    named = None

    def specific(files, other_title):
        """The files among `files` both titles name, or fewer than three unrelated jobs ran.

        A check such as a docs test sits in the done-when of job after job whatever they
        change, so sharing it says nothing about the work; a test only the jobs changing
        its behaviour name still does, and so does any test both titles name, whoever
        else ran it.  A job whose title names the file changes what it checks, so it
        never makes the file general; a job is a title, so relaunches of one count once.
        """
        nonlocal named
        if named is None and files:
            named = {}
            for directory in run_record.run_dirs():
                state = run_record.read_state(directory)
                if not state:
                    continue
                try:
                    run_meta, body, parsed_title = taskfile.parse_task(directory / "task.md")
                    found = test_files(taskfile.done_when(body, directory / "task.md"))
                except (OSError, config.Error):
                    continue
                if not ours(directory, state, run_meta):
                    continue
                job = state.get("title") or parsed_title
                for name in found:
                    if not names(job, name):
                        named.setdefault(name, set()).add(job)
        return {name for name in files
                if names(title, name) and names(other_title, name)
                or len(named.get(name, set()) - {title, other_title}) < 3}

    mine_files = test_files(cmds)
    if mine_files:
        # Existing guards say nothing about which change a run builds. A partial clone
        # may hold their paths but not their blobs, and neither lookup may fetch.
        env = {"GIT_NO_LAZY_FETCH": "1"}
        try:
            tip = git(repo, "rev-parse", "--verify", "--quiet",
                      f"{config.RULES_REF}^{{commit}}", check=False, env=env)
            if tip:
                mine_files = {name for name in mine_files
                              if not git(repo, "--literal-pathspecs", "ls-tree", "-z",
                                         "--full-tree", tip, "--", name, check=False, env=env)}
        except (config.Error, OSError):
            pass  # an unreadable tip keeps every candidate, as before
    task_path = Path(task_path).expanduser().resolve()
    excluded = Path(exclude) if exclude is not None else None
    runs = Path(config.RUNS)
    # `matching` compares by basename, so only pass an exclusion that is a member of `config.RUNS`.
    skip = (excluded if excluded is not None and excluded.parent == runs
            and excluded.name not in ("", ".", "..") else None)
    matches = []
    for directory, state in run_record.matching(
            lambda state: state.get("state") in run_record.ACTIVE, exclude=skip):
        if excluded is not None and Path(directory) == excluded:
            continue
        if not run_record.process_active(state):
            continue
        try:
            rival_meta, body, parsed_title = taskfile.parse_task(directory / "task.md")
            other_cmds = taskfile.done_when(body, directory / "task.md")
        except (OSError, config.Error):
            rival_meta, other_cmds, parsed_title = {}, [], None
        if not ours(directory, state, rival_meta):
            continue
        other_title = state.get("title") or parsed_title or directory.name
        shared = sorted(specific(mine_files & test_files(other_cmds), other_title))
        same_task = bool(state.get("task_file")) and \
            Path(state["task_file"]).expanduser().resolve() == task_path
        if not shared and not same_task:
            continue
        seat = run_session(state)
        started = state.get("started_at")
        matches.append({"id": directory.name, "seat": seat,
                        "started": started if isinstance(started, (int, float)) else None,
                        "title": other_title, "files": shared,
                        "task_file": str(task_path) if same_task else None})
    matches.sort(key=lambda match: (match["started"] if match["started"] is not None
                                    else float("-inf"), match["id"]), reverse=True)
    return matches


@gitcall.run_env()
def review_pr_main(cfg, opts, flags, argv, resumed):
    url = opts["--review-pr"]
    _, name, number = PR_PARTS.match(url).groups()
    if resumed:
        run_dir = Path(resumed)
    else:
        launch_policy(launch_checkout(pr=url), url)
        run_id = f"{datetime.now():%Y%m%d-%H%M}-review-pr-{slugify(name)}-{number}"
        run_dir = config.RUNS / run_id
        n = 1
        while run_dir.exists():
            n += 1
            run_dir = config.RUNS / f"{run_id}-{n}"
        run_dir.mkdir(parents=True)
        (run_dir / "log.txt").touch()
        try:
            prepare(run_dir, opts, logger(run_dir), cfg, printed=True)
        except run_record.StopRequested:
            # A stop landed during preflight: the receipt already says so, and the
            # stopper printed the line -- this end names it and stands down alike.
            print(stop.stop_line(run_dir.name, {}))
            return 1
        if flags["--bg"]:
            try:
                receipt = run_record.read_state(run_dir) or {}
                reviewer = (None if run_record.review_off(receipt) else
                            preset_review_model(cfg, opts, run_workers(cfg, receipt),
                                                reviewers=receipt.get("reviewers"),
                                                writer=receipt.get("own_orchestrator"),
                                                draw=run_dir.name))
            except config.Error as exc:
                refused(run_dir, exc, logger(run_dir), cfg, printed=True)
                raise
            title = (run_record.read_state(run_dir) or {}).get("title")
            if reviewer:
                try:
                    run_record.save_state(run_dir, {**(run_record.read_state(run_dir) or {}),
                                         "launch_reviewer": reviewer})
                except run_record.StopRequested:
                    print(stop.stop_line(run_dir.name, {}))
                    return 1
            rc = spawn_bg(run_dir, argv)
            if (reviewer or run_record.review_off(receipt)) and title and launch_session(run_dir):
                # the seat's terminal sees the launch line; the child's stdout is the log
                saved = run_record.read_state(run_dir) or {}
                print(launch_line(run_dir.name, title, None, reviewer,
                                  self_review=same_model(cfg, saved.get("own_orchestrator"), reviewer)))
            return rc
    if not resumed and foreground_cli(run_dir):
        # as a task run: a worker reviews the PR and parks it in its line, processless, and
        # this terminal follows the record to its real ending
        offset = gate.log_end(run_dir)
        spawn_bg(run_dir, argv)
        return follow_run(run_dir, cfg, offset)
    opts = dict(opts, **flags)
    log = logger(run_dir)
    log(f"run {run_dir.name}: review of {url}")
    if not resumed:
        place_here(run_dir, log)
    rc = drive(cfg, run_dir, opts, log, job=lambda: review_pr(cfg, run_dir, url, opts, log))
    if (rc == 0 and not log_is_stdout(run_dir)
            and (run_record.read_state(run_dir) or {}).get("state") == "waiting"):
        return 1        # a caller that does not follow it hears the truth: reviewed, not landed
    return rc


def main(argv):
    if command_help.show("run", argv):
        return 0
    if argv[:1] == ["--lander"]:
        if len(argv) != 2 or Path(argv[1]).name != argv[1] or not argv[1].startswith(".merge-"):
            raise config.Error("usage: ak run --lander LINE")
        landing.check_line(config.RUNS / argv[1], say)
        return 0
    if argv[:1] == ["status"]:
        return status.cmd_status(argv[1:])
    if argv[:1] == ["show"]:
        # The same screen as naming a run in status: deaths are listed there.
        return status.cmd_status(argv[1:])
    if argv[:1] == ["clean"]:
        return stop.cmd_clean(argv[1:])
    if argv[:1] == ["gc"]:
        return gc.cmd_gc(argv[1:])
    if argv[:1] == ["resume"]:
        return cmd_resume(argv[1:])
    if argv[:1] == ["merge"]:
        return cmd_merge(argv[1:])
    if argv[:1] == ["stop"]:
        return stop.cmd_stop(argv[1:])
    if depth_refused():
        return 2
    opts = {"--rounds": None, "--exec": None, "--review": None, "--review-pr": None,
            "--parallel": None}
    flags = {"--no-worktree": False, "--no-merge": False, "--bg": False, "--anyway": False,
             "--first": False, "--in-order": False}
    positional, i = [], 0
    while i < len(argv):
        arg = argv[i]
        if arg in opts:
            if i + 1 >= len(argv):
                raise config.Error(f"{arg} needs a value")
            opts[arg], i = argv[i + 1], i + 2
        elif arg in flags:
            flags[arg], i = True, i + 1
        elif arg.startswith("-"):
            raise config.Error(f"unknown flag {arg!r}; ak run <task.md> [--rounds N] [--exec MODEL] "
                               "[--review MODEL] [--anyway] [--first] [--no-worktree] [--no-merge] "
                               "[--bg] [--parallel N] [--in-order] | ak run --review-pr <url> "
                               "[--review MODEL] [--first] [--bg]")
        else:
            positional.append(arg)
            i += 1
    refused = seat_refusal(opts, flags)
    if refused:
        raise config.Error(refused)
    if opts["--review-pr"]:
        if positional or opts["--rounds"] or opts["--exec"] or flags["--no-worktree"] \
                or opts["--parallel"] is not None or flags["--in-order"]:
            raise config.Error("usage: ak run --review-pr <url> [--review MODEL] [--first] [--bg]: "
                               "no task file, no executor, no rounds")
        if not PR_PARTS.match(opts["--review-pr"]):
            raise config.Error(f"--review-pr needs a GitHub PR URL (got {opts['--review-pr']!r})")
    elif len(positional) < 1:
        raise config.Error("usage: ak run <task.md> [--rounds N] [--exec MODEL] [--review MODEL] "
                           "[--anyway] [--first] [--no-worktree] [--no-merge] [--bg] "
                           "[--parallel N] [--in-order] | ak run --review-pr <url> | "
                           "ak run status [<runid>] | ak run resume <runid> | "
                           f"ak run stop <runid> [--keep] | ak run clean <runid> | {command_help.RUN_GC}")
    if opts["--rounds"] is not None and not (opts["--rounds"].isdigit() and int(opts["--rounds"]) > 0):
        raise config.Error(f"--rounds must be a positive integer (got {opts['--rounds']!r})")
    queued_child = os.environ.get(config.RUN_DIR_ENV)
    queued_child = queued_child if queued_child and queued(Path(queued_child)) else None
    seat = config.current_session() if positional and not queued_child and from_seat() else None
    taken = claimed_plan_lines(seat)
    # a launch's own child holds what its launch read: nothing refuses it for a line landed since
    for task in positional if not queued_child else ():
        path = Path(task).expanduser()
        checkout = launch_checkout(task)
        numbers = launch_policy(checkout)
        refusal = (taskfile.rounds_refusal(opts["--rounds"], "--rounds", numbers["review_rounds"])
                   if opts["--rounds"] else None)
        # a seat's task carries the owner's answer into AGENTS.md, read once launch_policy has
        # resolved the clone's default branch; no checkout, no file to read
        if not refusal and seat and checkout and not re.search(r"\busers: (none|real)\b", path.read_text()):
            refusal = users_refusal(checkout, config.RULES_REF,
                                    "Put the chosen line in the task, which adds it to AGENTS.md.")
        if not refusal and seat and path.is_file():
            meta, body, _ = taskfile.parse_task(path)
            cmds = taskfile.done_when(body, path)
            repo = task_repo(meta, path)
            if claim_plan_line(seat, path, cmds, taken, repo=repo):
                continue
            if len(taskfile.group_commands(cmds)[0]) <= taskfile.MAX_CHECKS:
                refusal = missing_plan_line(path)
            elif len(positional) > 1:
                # A job must settle even a fourth check that turns out to be its landing suite
                # here: its earlier tasks can finish this plan line before its later ones start.
                target = meta.get("target") or meta.get("base") or (
                    default_base(repo, lambda _: None) if repo else None)
                every, _ = taskfile.group_commands(round_commands(
                    cmds, repo, target, scratch=repo is None, landing=not flags["--no-merge"]))
                refusal = taskfile.checks_refusal(every) or missing_plan_line(path)
        if refusal:
            raise config.Error(refusal)
    parallel = None
    if opts["--parallel"] is not None:
        if not (str(opts["--parallel"]).isdigit() and int(opts["--parallel"]) > 0):
            raise config.Error(f"--parallel must be a positive integer (got {opts['--parallel']!r})")
        parallel = int(opts["--parallel"])
    opts.update(flags)
    box.check()
    cfg = config.load()
    # read here, not first where the run is placed: by then its record exists, and a refusal
    # would leave a run that status lists and watch resumes
    config.run_memory_max_mb()
    # a --bg child carries on the receipt its launch prepared, with the executors it saved
    if not opts["--review-pr"] and not queued_child:
        selection = config.active_session(cfg)
        if selection and selection.get("workers") == []:
            raise config.Error(f"{selection['name']} has no executor: build it in the session, "
                               "or add an executor on its models screen.")
        if not selection and config.run_defaults(cfg).get("workers") == []:
            raise config.Error("defaults have no executor: start a session with an executor.")
    config.ensure_dirs()
    alone = "--parallel" if parallel is not None else "--in-order" if flags["--in-order"] else None
    if not opts["--review-pr"] and len(positional) == 1 and alone:
        raise config.Error("usage: ak run <task.md> [--rounds N] [--exec MODEL] [--review MODEL] "
                           f"[--anyway] [--first] [--no-worktree] [--no-merge] [--bg]: {alone} "
                           "needs more than one task file")
    if not opts["--review-pr"] and len(positional) > 1:
        job_dir, job = jobs.job_create(cfg, positional, opts, parallel, plan_lines=bool(seat))
        if opts["--bg"]:
            return jobs.spawn_job_bg(job_dir)
        log = jobs.job_logger(job_dir)
        log(f"job {job_dir.name}: {len(positional)} tasks")
        return jobs.run_job_loop(cfg, job_dir, job)

    resumed = os.environ.get(config.RUN_DIR_ENV)
    if resumed and not queued(Path(resumed)):
        receipt = run_record.read_state(Path(resumed)) or {}
        name = receipt.get("run_id") or Path(resumed).name
        if needs_recovery(receipt):
            raise config.Error(f"this launch was interrupted; ak run resume {name} to recover it")
        if (receipt.get("state") == "stopped" and receipt.get("pid") == os.getpid()
                and run_record.process_active(receipt)):
            # this very process's launch, stopped as it waited: a pickup's exec keeps the pid
            raise config.Error(f"{name} was stopped before it could start; nothing was launched")
        # a stale variable inherited from some other run: start our own instead of stealing it
        print(f"ak run: ignoring {config.RUN_DIR_ENV}={resumed}: not a queued run",
              file=sys.stderr)
        resumed = None
    if resumed:
        # a queued child runs with the options its receipt recorded, as a resume of a run that
        # never started does (`cmd_resume`): a --bg launch's own argv repeats them, and the
        # tick's launch for a seat (`launch_for_seat`) sends none
        receipt = run_record.read_state(Path(resumed)) or {}
        cfg, recorded = config.as_launched(cfg, receipt), receipt.get("launch_opts") or {}
        flags.update({flag: recorded[flag] for flag in flags if flag in recorded})
        opts.update(recorded)
        # a receipt that records no process at all is the launch this one was handed
        own = lambda state: gate.own_launch(Path(resumed), {"pid": os.getpid(), **(state or {})})
        if code := judge_queued(Path(resumed), opts, _guarded_logger(Path(resumed), own), cfg, own):
            return code
    if opts["--review-pr"]:
        return review_pr_main(cfg, opts, flags, argv, resumed)
    if resumed:
        # the child runs the copy in the run dir; the source may have moved since --bg forked
        run_dir = Path(resumed)
        task_path = run_dir / "task.md"
    else:
        task_path = Path(positional[0]).expanduser().resolve()
        if not task_path.is_file():
            raise config.Error(f"no such task file: {task_path}")
        meta, body, title = taskfile.parse_task(task_path)
        # reject malformed commands before allocating a run directory, as well as a task
        # over the round budget or whose `repo:` names no home here, which nothing waives,
        # and a job that looks already under way in the same repository -- unless --anyway
        # says to start regardless.  A run's own child launch never runs the
        # already-under-way check.
        cmds = taskfile.done_when(body, task_path)
        checkout = launch_checkout(task_path)
        refusal = launch_refusal(meta, cmds, task_path, cfg, checkout)
        if refusal:
            print(f"ak run: {refusal}", file=sys.stderr)
            return 2
        repo_line(meta, task_path)
        if not os.environ.get(config.RUN_DIR_ENV):
            rivals = already_under_way(task_path, checkout, title, cmds)
            if rivals and not opts["--anyway"]:
                first = rivals[0]
                if first["files"]:
                    detail = ", ".join(first["files"])
                else:
                    detail = f"task file {first['task_file']}"
                if len(rivals) > 1:
                    detail += f" and {len(rivals) - 1} more"
                try:
                    started = datetime.fromtimestamp(first["started"]).strftime("%H:%M")
                except (OSError, OverflowError, ValueError, TypeError):
                    started = "??:??"
                seat = first["seat"] or "nobody's"
                print(f"ak run: this looks already under way: {first['id']} ({seat}, "
                      f"started {started}, \"{first['title']}\") shares {detail}; "
                      f"{rival_advice()}", file=sys.stderr)
                return 2
        require_project_contract(checkout)
        run_dir = prepare(None, opts, None, cfg, task_file=task_path, printed=True)
        if run_dir is None:
            return 1
        if opts["--bg"]:
            try:
                executor, reviewer = preset_models(cfg, opts, logger(run_dir), run_dir)
            except run_record.StopRequested:
                print(stop.stop_line(run_dir.name, {}))
                return 1
            rc = spawn_bg(run_dir, argv)
            if executor and launch_session(run_dir):
                # the seat's terminal sees the launch line; the child's stdout is the log
                print(launch_line(run_dir.name, title, executor, reviewer,
                                  self_review=same_model(cfg, executor, reviewer)))
            return rc

    if not resumed and not opts["--no-merge"] and foreground_cli(run_dir):
        offset = gate.log_end(run_dir)
        spawn_bg(run_dir, argv)
        return follow_run(run_dir, cfg, offset)
    log = logger(run_dir)
    log(f"run {run_dir.name}: {task_path}")
    if not resumed:
        place_here(run_dir, log)
    return drive(cfg, run_dir, opts, log)
