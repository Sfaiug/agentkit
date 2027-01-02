"""A task's rounds.

The loop over them and each round's steps: the loop's own state, the
executor's turn and the result its worker hands in, the verification of the
work (its checks, the rules, the base proof and the replay of a regression),
the reviewer's turn and the checkout it keeps, the same failure seen twice,
the target's own failure, the integration (its base, its patch id, its
conflicts, its parks and its aborts, the fix after a failed review) and the
final check.
"""

import copy
import errno
import hashlib
import json
import math
import os
import re
import secrets
import shlex
import subprocess
import tempfile
import threading
import time
from bisect import insort
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, Future, InvalidStateError, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from fractions import Fraction
from pathlib import Path

from . import (beside_review, change_rules, check_activity, config, delivery_latency, gitcall, hand_in,
               handback, harness, history, notify, piece_activity, prompts, record as run_record,
               replay_python, round_tests, staffing, suite_times, task as taskfile, transitions, turns,
               worker)


BLOCKED_SAME = ("the same checks fail the same way after a fix round: "
                "the task or its checks are wrong")


class Loop:
    """One run's moving parts, shared by the round loop and the merge pipeline.

    The merge pipeline runs rounds of its own -- a conflicted rebase is fixed, re-tested and
    re-reviewed like any other finding -- so everything a round needs lives here instead of in
    `loop()`'s locals.  `rnd` is the number of rounds already spent, which is where a resumed
    run picks up.
    """

    def __init__(self, cfg, run_dir, state, opts, log, wt, body, cmds, context, *, handed=None):
        self.cfg = config.at_efforts(cfg, state)    # each turn at the efforts it launched with
        self.run_dir, self.state, self.opts, self.log = run_dir, state, opts, log
        path = run_dir / "task.md"
        self.files = taskfile.task_files(path) if path.is_file() else []
        self.wt, self.body, self.context = wt, body, context
        self.set_commands(cmds)
        self.base, self.rounds = state["base"], state["rounds"]
        # where the PR goes, which is not always where the branch came from
        self.target = state.get("target") or state["base"]
        self.executor, self.reviewer = state["executor"], state["reviewer"]
        self.exec_sid, self.review_sid = state.get("exec_session"), state.get("review_session")
        self.findings = prompts.saved_findings(run_dir, state)
        self.artifacts = set(state.get("artifacts", ()))
        self.rnd = len(state["round_summaries"])
        self.scratch = bool(state.get("scratch"))
        # The builder this resume took the work from, if any; not saved, read by `execute`.
        self.handed = handed
        # Keep the launch limits on resume; older receipts and review-only runs get defaults.
        self.done_when_limit = 3600 * state.get("ceiling_hours", run_record.CEILING_HOURS)
        self.turn_limit = 60 * state.get("silence_minutes", run_record.SILENCE_MINUTES)
        # the record as this loop was handed it -- every caller saves it first -- or last wrote
        # it: what `save` measures its own changes by.  Never read back off the disk, where a
        # key another writer set since would read as one this loop removed.
        self.written = copy.deepcopy(state)
        if state.get("probe_checkout"):
            log("--- resuming: restoring the interrupted probe's checkout")
            gitcall.restore_probe_checkout(self)

    def set_commands(self, cmds):
        self.cmds = cmds
        self.every, self.once = taskfile.group_commands(cmds)
        # Replay the reviewer's proof as proof_on ran it, even if its fixture names AK_SHARD.
        followup = self.state.get("followup")
        check = followup.get("check") if isinstance(followup, dict) else None
        if (isinstance(check, str) and self.every == [check.strip()]
                and not any(map(self.state.get, ("repair", "night", "split_suite", "tidy_suite")))):
            from . import gate  # here, not at the top: it reaches run
            self.every[0] = gate.Unsharded(self.every[0])

    # The task's `files:` scope closes what every worker is first told, however late the body or
    # the context is set: a fresh run writes its context only once the loop exists.
    @property
    def scope(self):
        return "\n\nfiles: " + ", ".join(self.files) if self.files else ""

    @property
    def fix_run(self):
        return bool(self.state.get("followup") or any(words in self.body for words in (
            taskfile.FIX_THE_COMMAND, taskfile.OLD_FIX_THE_COMMAND)))

    def where(self, checkout):
        """The checkout a turn runs in and the commit its branch starts from, which every prompt
        opens with as it is written (`worker.call`).  Every run's checkout shares one clone's
        `origin/<target>`, which any run's fetch moves: a worker squashing onto that name would
        undo what landed meanwhile.  So would one squashing onto a recorded base its branch does
        not hold (`--no-worktree` on a branch behind it, a `from:` branch whose merge of the
        target was aborted), so the line names the commit the branch shares with it, or the
        recorded base where git names none.  A pull request's line names the base recorded for
        the head under review, wherever its checkout stands.  A scratch run has no branch, so
        none."""
        if self.scratch:
            return ""
        pr = self.state.get("review_pr")
        head = f"PR #{transitions.PR_PARTS.match(pr).group(3)} head, " if pr else ""
        base = self.base_sha
        if not pr:
            try:
                code, fork, _ = gitcall.tool_run(
                    ["git", "-C", str(checkout), "merge-base", "HEAD", base],
                    env=gitcall._worktree_env(checkout))
                base = code == 0 and fork.strip() or base
            except OSError:     # a git that cannot start names no fork either
                pass
        return (f"Repo checkout: {checkout}\nBranch: {self.state['branch']} ({head}based on "
                f"{base}, to be merged into {self.upstream}, which may have moved on since)")

    body = property(lambda self: self._body + self.scope,
                    lambda self, text: setattr(self, "_body", text))
    context = property(lambda self: self._context + self.scope,
                       lambda self, text: setattr(self, "_context", text))

    def role(self, name):
        """The preamble this run's workers get: a scratch run has no commits to talk about.

        A seat's own PR is reviewed as a task is: its writer is named in the task, and its
        suite runs after a passing review, which only the task reviewer's preamble says.
        """
        if self.scratch:
            return f"{name}-scratch"
        if name == "reviewer" and self.state.get("review_pr") and not self.state.get("own_pr"):
            return "reviewer-pr"
        return name

    @property
    def base_sha(self):
        return self.state["base_sha"]

    @property
    def upstream(self):
        """`origin/<target>`, the branch the work lands on, or None for a scratch run.

        A short name: where a repository holds a tag named `origin/<target>`, made there or
        fetched, git reads the tag first.  Some readers name the branch in full instead,
        `refs/remotes/origin/<target>`.  The owner, 7 Dec 2026, asked whether the rest should
        too: "Leave it" -- only someone who can push to origin can put such a tag there, and
        none of the owner's repositories held one."""
        if self.target:
            return self.target if self.target.startswith("origin/") else f"origin/{self.target}"
        return None

    @property
    def round_dir(self):
        return self.run_dir / f"round-{self.rnd}"

    def dir(self, name):
        return self.round_dir / name

    def save(self):
        """`write`, with this loop's seats and sessions on the record and in the history."""
        # A handover moving a role before its turn begins updates its model and effort alongside it.
        config.sync_role(self.cfg, self.state, "executor", self.executor)
        if self.reviewer != self.state.get("reviewer"):
            config.record_role(self.cfg, self.state, "reviewer", self.reviewer)
        self.state.update(executor=self.executor, reviewer=self.reviewer,
                          exec_session=self.exec_sid, review_session=self.review_sid)
        self.write()
        history.update_run(self.state.get("run_id"), repo=history.run_repo(self.state),
                           executor=self.executor, reviewer=self.reviewer,
                           executor_effort=self.state.get("executor_effort"),
                           executor_harness=self.state.get("executor_harness"),
                           executor_model=self.state.get("executor_model"),
                           reviewer_effort=self.state.get("reviewer_effort"),
                           reviewer_harness=self.state.get("reviewer_harness"),
                           reviewer_model=self.state.get("reviewer_model"),
                           no_review=int(run_record.no_review(self.state)),
                           rounds_used=len(self.state.get("round_summaries") or []),
                           session=transitions.run_session(self.state), log=self.log)

    def write(self, *, validate=None):
        """Write what this loop changed since it was handed the record or last wrote it, no more.

        The watcher and a rename write a live run's record too -- a freeze, a stall entry, a
        seat's new name -- and a whole save from this loop's memory would put the old record
        back over them.  `state` is written every time, so a stop that landed in between is
        refused by `record`'s guard as a whole save refused it.  Every save a live loop makes
        ends here; the merge pipeline's and a PR review's change neither seats nor history.
        """
        # Keep generated paths on the record so later commits leave them out too.
        self.state["artifacts"] = sorted(self.artifacts)
        if not (self.run_dir / "run.json").exists():
            if validate:
                validate()
            run_record.save_state(self.run_dir, self.state)
        else:
            with run_record.record(self.run_dir) as current:
                if validate:
                    validate()
                for key in {"state", *self.state, *self.written}:
                    if key not in self.state:
                        current.pop(key, None)
                    elif (key == "state" or key not in self.written
                          or self.written[key] != self.state[key]):
                        current[key] = self.state[key]
        self.written = copy.deepcopy(self.state)

    def step(self, name):
        """Record which step this run is in, since when and in which round, for `ak run status`
        and the bar: a round's first step is announced before its directory is made."""
        now = time.time()
        history.open_step(self.state.get("run_id"), name, now, log=self.log)
        self.state.update(step=name, step_at=now, step_round=self.rnd)
        self.save()
        handback.redress_seat(transitions.run_session(self.state))


def settled_gate(lp):
    """`(ok, log)` when done-when already finished, else None so the gate runs again.

    A gate cut off mid-command has no settled record: `step` is still `done-when`,
    or the log stops before every command. A later step means the gate completed.

    The commit the gate was pinned to is the first thing it wrote in its own log, and
    the review that follows is judged against it: without reading it back, a resumed
    round would take its own untouched checkout for one that changed under the gate.
    A repo run whose log never recorded one has no settled gate to adopt.
    """
    if (lp.state.get("step") == "done-when"
            or lp.state.get("regression_checked") != regression_reads(lp)):
        return None
    path = lp.round_dir / "donewhen.log"
    if not path.is_file():
        return None
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    if re.search(r"^\[(killed at the limit\]|not run:)", text, re.M):    # the gate's own start a line
        return None
    cmds = lp.every
    passed, total = prompts.done_when_counts(text, cmds)
    if cmds and total != len(cmds):
        return None
    pinned = re.match(r"Commit: (\S+)\nTree: (\S+)\n", text)
    if pinned:
        lp.validation = {"head_sha": pinned.group(1), "tree_sha": pinned.group(2)}
    elif not lp.scratch:
        return None
    ok = (passed == len(cmds)) if cmds else passed == total
    refused = "\n\n".join(filter(None, (files_scope(lp), rules_check(lp))))
    noted = filter(prompts.LOOP_NOTE.match, text.splitlines())
    if refused not in text or any(note not in refused for note in noted):
        return None     # the answer moved since (`at_ceiling`): the review reads only what holds now
    return ok and not refused, text


def round_continuation(state, round_dir):
    """Where a round was cut off, or None when the round has not started.

    `reviewer` and `done-when` already have the worker's answer. `worker` is an
    executor or fixer turn still open. A round directory that does not exist yet
    is None, which is every ordinary entry into the loop.
    """
    rd = Path(round_dir)
    if not rd.is_dir():
        return None
    if (state.get("step") == "reviewer" or turns.open_review(rd)[1]
            or prompts.review_files(rd)):
        return "reviewer"
    if turns.open_worker(rd)[0]:
        return "worker"
    if state.get("step") == "done-when" or turns.saved_worker_answer(rd) is not None:
        return "done-when"
    return None


def continuation(lp):
    """Where this round was cut off, or None when the round has not started."""
    return round_continuation(lp.state, lp.round_dir)


def record_disputes(lp, out):
    """A provider handover must not lose disputes already accepted during the turn."""
    for directory in turns.call_dirs(out):
        submitted = hand_in.read(directory / hand_in.FILE)
        if submitted is not None and submitted.disputes:
            path = str(directory / hand_in.FILE)
            files = lp.state.setdefault("dispute_files", [])
            if path not in files:
                files.append(path)
                lp.save()


def worker_result(lp, summary, out):
    """Read the same closing after a call or a host interruption."""
    record_disputes(lp, out)
    answer = prompts.written_answer(out, summary).parent
    submitted = hand_in.read(answer / hand_in.FILE)
    closing = submitted.closing if submitted is not None else None
    if closing:
        if closing["kind"] == "blocked":
            raise turns.Blocked(closing["why"], f"## Blocked\n\n{closing['why']}")
        # a fix run's: a seat's says so on its record, a failed night's in its task's own words
        if (closing["kind"] == "not-needed" and not lp.state.get("round_summaries")
                and lp.fix_run):
            raise turns.NotNeeded(closing["why"])
    return summary


def _check_checkout(source, checkout, head):
    # Keep fetched target refs without copying local object replacements.
    gitcall.clone_borrowing(source, checkout, "--no-checkout", "--origin", "origin")
    gitcall.git(checkout, "remote", "remove", "origin")
    if url := gitcall.git(source, "remote", "get-url", "origin", check=False):
        gitcall.git(checkout, "remote", "add", "origin", url)
    gitcall.git(checkout, "fetch", "--quiet", "--no-tags", str(source),
                "+refs/remotes/*:refs/remotes/*")
    # Fetch copies the commit, losing the branch name the helper needs for its parcel.
    ref = "refs/remotes/origin/HEAD"
    if target := gitcall.git(source, "symbolic-ref", "-q", ref, check=False):
        gitcall.git(checkout, "symbolic-ref", ref, target)
    gitcall.git(checkout, "checkout", "--quiet", "--detach", head)


def check_fix_on_tip(lp):
    """A given command passing on the target needs no model turn to fix it.  A failed night's
    sharded suite goes as one piece handed its tests, and passes only by naming each as run and
    nothing against it: every share would run the whole list again, and none says whether it ran."""
    from . import gate, nightly  # here, not at the top: they reach run
    if (lp.scratch or not lp.fix_run or not lp.every or lp.state.get("split_suite")
            or lp.state.get("tidy_suite")
            or (lp.state.get("repair") or {}).get("flaky")):
        return
    try:
        tip = gitcall.git(lp.wt, "rev-parse", "--verify", "--quiet",
                          f"refs/remotes/{lp.upstream}^{{commit}}", check=False)
        if not tip:
            return
        lp.log(f"--- fix check on {lp.upstream} ({tip}) before the first turn")
        lp.step("done-when")
        # A continued branch or --no-worktree may hold other work; the target alone decides.
        with run_record.scratch(lp.run_dir) as tmp:
            checkout = Path(tmp) / "checkout"
            _check_checkout(lp.wt, checkout, tip)
            check, cmds, how = gate.run_round, lp.every, {}
            if night := nightly.target_check(lp.state, lp.run_dir / "task.md", lp.every):
                check, cmds = gate.run_done_when, [night[0]]
                how = {"only": night[1], "shard": "1/1", "heavy": True, "night": True}
            ok, _ = check(cmds, checkout, lp.run_dir / "tip.log", set(), lp.done_when_limit,
                          lp.log, silence=lp.turn_limit, run_dir=lp.run_dir,
                          checked=(lp.run_dir, 0, "done-when", tip), **how)
    except (config.Error, OSError) as exc:
        lp.log(f"fix check unavailable: {exc}; continuing to the first executor turn")
        return
    if ok:
        commands = "; ".join(f"`{cmd}`" for cmd in lp.every)
        raise turns.NotNeeded(f"{commands} passed on {lp.upstream} at {tip}")


def review_matches_head(lp):
    review = lp.state.get("review") or {}
    return all(review.get(k) == v for k, v in gitcall.commit_identity(lp.wt).items())


def current_review(lp):
    """A successful review belongs to exactly the commit that was tested and reviewed."""
    return transitions.review_pass(lp.state, lp.cfg) and (lp.scratch or review_matches_head(lp))


def files_scope(lp):
    if lp.scratch or lp.state.get("review_pr"):
        return ""
    return change_rules.files_scope(lp.wt, lp.base_sha, getattr(lp, "files", ()))


def at_ceiling(lp):
    """Whether this change may add no test file, asked anew for each turn and check.  One a review
    passed, on any run of it, is asked nothing more, whatever its landing still changes; with
    review off its passed checks stand for the review."""
    state = lp.state
    return (not (lp.scratch or passed_review_head(state) or state.get("landing_fix")
                 or (state.get("review_pr") and not state.get("own_pr")))
            and suite_times.at_ceiling(lp.wt, lp.base_sha)
            and not transitions.change_reviewed(pr=state.get("pr") or state.get("review_pr"),
                                                change=transitions.change_of(state), passed=True))


def reverts(lp):
    """The release this run was started to revert, else None."""
    return (lp.state.get("repair") or {}).get("revert")


def rules_check(lp):
    return change_rules.rules_check(lp.wt, None if lp.scratch else lp.base_sha, lp.scratch,
                                    at_ceiling=at_ceiling(lp), reverts=reverts(lp))


def needs_base_proof(lp):
    """A run launched under the rule owes one until a check fails on base, as its record
    says; one launched before it owes none -- a process change applies to the next launch.
    A fix run with no check of the reviewer's says it proves its regression.sh instead
    (`regression_fails_before`), a repair's that it is proven at landing, and a scratch run's
    record that it has no base."""
    return lp.state.get("base_proof") == "owed"


def record_base_proof(lp, why, *, base=None, head=None):
    lp.state["base_proof_note"] = why or None
    if not why:
        lp.state["base_proof"] = "proven"
        if pair := prompts.commit_pair(base, head):
            lp.state["base_proof_commits"] = {"base_sha": pair[0], "head_sha": pair[1]}
        else:
            lp.state.pop("base_proof_commits", None)
    lp.save()


def own_checks(lp):
    """What judges this change each round: the task's per-round checks as the gate runs them
    -- `with_suite` has already moved any line that is the declared suite to landing -- less
    a suite split into shards (`AK_SHARD`), which is the repository's, not the change's."""
    from . import gate  # here, not at the top: it reaches run
    return [cmd for cmd in lp.every if not gate.names_shard(cmd)]


_PROJECT_PYTHON = re.compile(
    r'(?P<cd>\(cd \w[\w.-]*(?:/\w[\w.-]*)* && )?'
    r'(?:PYTHONPATH=\.{1,2} )?'
    r'"\$\(git rev-parse --path-format=absolute --git-common-dir\)/\.\./\.venv/bin/python"'
    r'(?: [\w./:@%+=,-]+)*(?(cd)\))')


def _replay_venv(wt, cmds, base, head):
    """Only direct calls by every own check may use the main tree's untracked Python."""
    if not all(map(_PROJECT_PYTHON.fullmatch, cmds)):
        return None
    common = gitcall.common_dir(wt)
    if (common.name != ".git" or gitcall.git_dir(wt).parent != common / "worktrees"
            or not gitcall.registered_checkout(common.parent)):
        return None
    if any(gitcall.git(wt, "ls-tree", "--full-tree", rev, "--", ".venv", env=gitcall.EXACT_PATHS)
           for rev in (base, head)):
        return None
    return common.parent / ".venv"


def fails_on_base(lp, head=None):
    """Why no check of the task's own was shown to fail on the old code, or "" once one was:
    a check that finishes failing on base with the branch's tests laid over, and passes on base
    with every file the branch changed laid over, proves it (the caller records `proven`).

    It never fails a round, by the owner's rule (7 Oct): ak proves the failing test wherever
    it can and records why when it cannot, as no path tells every project's tests from its
    code -- Go's testdata, Django's tests.py, Rust's tests inside a code file.  Each replay
    runs alike -- one runner, the gate's environment, one order, the suite left out -- in a
    checkout of its own (`replay_checkout`), so only the branch's files
    between them can turn a check: whatever else sets a replay apart, from the round's own
    gate or from a real commit, sets both apart, and what one replay's checks write reaches
    neither the other nor the run's checkout.  What goes over base is the branch's
    test-shaped paths, never a file a check merely names, or a check reading the changed file
    would pass on base too.  The replay with every change runs only once a check did not pass
    on base.  If every base check ran to its end (`gate.ran_to_end`), the replay stops at
    the first proof or base's last failing check, whichever comes first.  A check finishes
    failing as a reviewer's proof does.  A proof is kept across
    rounds and resumes.  Scratch runs have no base, and a PR review owes none: its own checks
    are its plan's lines, which fail on the default branch when written.
    """
    from . import gate  # here, not at the top: it reaches run
    cmds = own_checks(lp)
    if not cmds:
        return "the task has no check of its own that runs each round"
    head = head or gitcall.git(lp.wt, "rev-parse", "HEAD")
    base = lp.base_sha
    changed = prompts.changed_paths(lp, head)
    tests = prompts.changed_test_paths(lp, head, named=False)
    if len(tests) == len(changed):
        return "the branch changes nothing but tests"
    venv = _replay_venv(lp.wt, cmds, base, head)
    stamp = venv and replay_python.stamp(venv)
    moved = "the project's Python environment changed or could no longer be verified during the base proof"

    def replay(paths, log_name, selected=cmds, stop_after=None):
        """Each check's exit as the gate's runner saw it, in order."""
        log_path = lp.run_dir / log_name
        with replay_checkout(lp, head, paths, venv if stamp else None) as checkout:
            marks = []
            _, text = gate.run_done_when(selected, checkout, log_path, set(), lp.done_when_limit,
                                         lp.log, silence=lp.turn_limit, run_dir=lp.run_dir,
                                         marks=marks, stop_after=stop_after,
                                         checked=(lp.run_dir, lp.rnd, "base-proof", base))
        laid = f", with {len(paths)} files of {head} laid over" if paths else ""
        log_path.write_text(f"Commit: {base}{laid}\n\n{text}")
        return marks + [None] * (len(selected) - len(marks))

    lp.log(f"--- base proof: the task's own checks on {base[:12]}")
    on_base = replay(tests, "base.log")
    if stamp and replay_python.stamp(venv) != stamp:
        return moved
    if all(code == 0 for code in on_base):
        return (f"every check passes on base {base[:12]} with the branch's tests laid over: none "
                "shows the change, or its test lives where ak does not look for one")

    def proves(before, after):
        return after == 0 and before is not None and hand_in.proof_failed({"returncode": before})

    control = cmds
    normal = len(on_base) == len(cmds) and all(type(code) is int and gate.ran_to_end(code)
                                              for code in on_base)
    if normal:
        last_failure = max(i for i, code in enumerate(on_base) if code != 0)
        control = cmds[:last_failure + 1]
    which = ("the same checks" if len(control) == len(cmds) else
             f"the first check of {len(cmds)}" if len(control) == 1 else
             f"the first {len(control)} of {len(cmds)} checks")
    until = ", stopping when a check that failed on base passes" if normal else ""
    lp.log(f"--- base proof: {which} with {head[:12]}'s changes{until}")
    on_head = replay(changed, "head.log", control,
                     stop_after=(lambda i, code: proves(on_base[i], code)) if normal else None)
    if stamp and replay_python.stamp(venv) != stamp:
        return moved
    if any(map(proves, on_base, on_head)):
        return ""
    if any(after != 0 for after in on_head):
        if stamp:
            return "a check fails even with the branch's changes and the project's Python environment"
        return ("a check fails in a checkout made from git alone even with the branch's changes: "
                "it needs what git does not hold, such as an installed dependency")
    unfinished = [command for command, code in zip(cmds, on_base) if code != 0]
    return f"`{unfinished[0]}` did not finish on base {base[:12]}"


@contextmanager
def replay_checkout(lp, head=None, paths=(), venv=None, *, base=None):
    """A checkout of its own for one replay of the base proof, made from git and removed
    after with whatever its checks started: a clone sharing the run's objects, at base with
    `paths` of `head` laid over, committed the same way for every replay (one author, base's
    date, one message, no hooks or signature, no git author of the host's needed).  It has
    its own config and refs, only an explicitly requested Python beside it, and
    nothing its checks write there reaches another replay or the run's checkout.
    With `head=None`, yields `base` (default `lp.base_sha`) detached with no overlay."""
    with run_record.scratch(lp.run_dir) as tmp:
        checkout = Path(tmp) / "checkout"
        how = ["--no-checkout"]
        if venv:
            # The check finds .venv beside the Git directory without adding it to the
            # checkout's files or giving the box write access to the installation.
            (Path(tmp) / ".venv").symlink_to(venv)
            how.append(f"--separate-git-dir={tmp}/.git")
        gitcall.clone_borrowing(lp.wt, checkout, *how)
        try:
            gitcall.git(checkout, "checkout", "--quiet", "--detach", lp.base_sha if base is None else base)
            if head is None:
                yield checkout
                return
            # what the branch deleted goes first, so a file or submodule it put where a
            # folder was takes that place; the paths come from a file, as a branch can change
            # more of them than one command line holds
            deleted = set(prompts.changed_paths(lp, head, "--diff-filter=D"))
            for part, command in (([p for p in paths if p in deleted],
                                   ("rm", "--quiet", "-r", "--ignore-unmatch")),
                                  ([p for p in paths if p not in deleted],
                                   ("restore", f"--source={head}", "--staged", "--worktree"))):
                if part:
                    listed = Path(tmp) / "paths"
                    listed.write_bytes(b"\0".join(os.fsencode(p) for p in part))
                    gitcall.git(checkout, *command, f"--pathspec-from-file={listed}",
                        "--pathspec-file-nul", env={"GIT_LITERAL_PATHSPECS": "1"})
            when = gitcall.git(checkout, "show", "-s", "--format=%cI", "HEAD")
            gitcall.git(checkout, "-c", f"core.hooksPath={os.devnull}", "commit", "--quiet",
                "--no-gpg-sign", "--allow-empty", "-m", f"files of {head} over {lp.base_sha}",
                env={f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER")
                     for what, value in (("NAME", "agentkit"), ("EMAIL", "agentkit@localhost"),
                                         ("DATE", when))})
            yield checkout
        finally:
            worker.kill_marked(gitcall.run_child_env().get(worker.RUN_MARKER), log=lp.log)


def regression_reads(lp):
    """What the run's regression.sh reads on base: base, the script with the files beside it, and
    the changed checks overlaid; None without a script. Kept as `regression_checked` once it failed
    there, it stands for no other base, script or checks. How it `ended` there is saved with it, so
    no later probe's output stands for it, and is repeated here from the record: a run resumed from
    an ak that kept none has a record without one, and is probed again.

    A branch that changes only checks fixes a defect in a check itself; overlaying them
    would make base the branch, so its regression runs on base as it is.
    """
    script = turns.regression_script(lp.run_dir)
    if lp.scratch or not script.is_file():
        return None
    raw = gitcall.git_bytes(lp.wt, "diff", "--raw", "-z", "--no-abbrev", "--no-renames",
                            f"{lp.base_sha}...HEAD").split("\0")
    changed = dict(zip(raw[1::2], raw[::2]))        # each path's modes and blobs, listed before it
    tests = prompts.changed_test_paths(lp, changed=changed)
    overlaid = [(path, changed[path]) for path in tests] if len(tests) < len(changed) else []
    beside = sorted((lp.run_dir / turns.REGRESSION.parent).rglob("*"))
    files = [(str(path), path.stat().st_mode & 0o111, hashlib.sha256(path.read_bytes()).hexdigest())
             for path in (script, *beside)
             if path.is_file() and "__pycache__" not in path.parts]
    saved = lp.state.get("regression_checked")      # True from the oldest ak
    return {"base_sha": lp.base_sha, "ended": saved.get("ended") if isinstance(saved, dict) else None,
            "script_sha256": hashlib.sha256(repr(files).encode()).hexdigest(),
            "tests_sha256": hashlib.sha256(repr(overlaid).encode()).hexdigest() if overlaid else None}


def regression_fails_before(lp):
    """Require the run's regression to fail on base with only its changed checks overlaid.

    Only exit 1 there earns the record: a runner that finds no test on base ends otherwise
    (`python3` on a missing file with 2, pytest with 4 or 5). The probe's edits belong to neither
    commit.
    """
    from . import gate  # here, not at the top: it reaches run
    script, base = turns.regression_script(lp.run_dir), lp.base_sha
    if lp.scratch and script.is_file():
        return "regression.sh cannot be checked without a base commit"
    reads = regression_reads(lp)
    if lp.state.get("regression_checked") == reads:
        return ""
    head = gitcall.git(lp.wt, "rev-parse", "HEAD") if reads and reads["tests_sha256"] else None
    log = lp.run_dir / "regression-base.log"
    proof = prompts.proof_on(lp, f"bash {shlex.quote(str(script))}", log, base, tests_from=head)
    code = None if proof["killed"] else proof["returncode"]
    if not gate.ran_to_end(code):
        return (f"regression.sh did not finish on base {base} "
                f"({'killed' if code is None else f'exit {code}'}): it does not show the defect")
    if code == 0:
        return f"regression.sh passes on base {base}: it does not show the defect"
    if code != 1:
        return f"regression.sh ends with exit {code} on base {base}: only exit 1 there shows the defect"
    lp.state["regression_checked"] = {**reads, "ended": turns.tail(log, 4000).strip()}
    lp.save()
    return ""


def verify_work(lp, cmds=None):
    """Pin done-when to a commit before running commands, including leftover executor edits.

    Runs `cmds`, or the run's per-round commands when none are given. Checks deferred to landing
    run through `final_check`, the tests `round_tests` chooses during review through
    (`chosen_tests`).
    """
    from . import gate  # here, not at the top: it reaches run
    if cmds is None:
        cmds = lp.every
    lp.step("done-when")
    check = gate.run_done_when
    if not lp.scratch and not lp.state.get("review_pr"):
        gitcall.commit_leftovers(lp.wt, lp.log, lp.artifacts, lp.state)
        # Landing rechecks a completed round; its own integration stays in charge there.
        if lp.rnd > len(lp.state.get("round_summaries", [])):
            rebase_for_review(lp)
        check = gate.run_round      # the tree at HEAD is the checkout's: the helper may run it
    follow_target(lp)
    lp.validation = {} if lp.scratch else gitcall.commit_identity(lp.wt)
    head = lp.validation.get("head_sha")
    with history.check((lp.run_dir, lp.rnd, "rules", head), "files_scope, rules_check",
                       time.time()) as ended:
        checks = (files_scope(lp), rules_check(lp))
        ended["exit"] = int(any(checks))
    clean = lp.scratch or lp.state.get("review_pr") or gitcall.git_out(lp.wt, "diff", "--quiet", "HEAD")[0] == 0
    beside = getattr(lp, "beside", None)
    if beside and cmds is lp.every and beside[0] == lp.validation.get("tree_sha"):
        check = lambda *_args, **_kw: (True, beside[1])    # noqa: E731
    ok, text = check(cmds, lp.wt, lp.round_dir / "donewhen.log", lp.artifacts,
                     lp.done_when_limit, lp.log, silence=lp.turn_limit, run_dir=lp.run_dir,
                     checked=(lp.run_dir, lp.rnd, "done-when", head))
    if not lp.scratch and not lp.state.get("review_pr") and (
            not clean or gitcall.commit_identity(lp.wt) != lp.validation or
            gitcall.git_out(lp.wt, "diff", "--quiet", "HEAD")[0] != 0):
        ok = False
        text += "\n\nCheckout changed during done-when; these commands do not verify the pinned commit."
    for failure in checks:
        if failure:
            ok = False
            text += "\n\n" + failure
    if ok:
        failure = regression_fails_before(lp)
        if failure:
            ok = False
            text += f"\n\n$ {turns.FAILS_BEFORE}\n[exit 1]\n{failure}"
        elif lp.state.get("regression_checked"):
            # a test base lacks can end with 1 too: its reviewer reads there whether it ran, each
            # line indented, as no record of this gate
            ended = lp.state["regression_checked"]["ended"].splitlines()
            text += "\n  ".join(["\n\nregression.sh on base, where its test has to run and fail, ended so:", *ended])
    if lp.validation:
        text = (f"Commit: {lp.validation['head_sha']}\nTree: {lp.validation['tree_sha']}\n\n"
                + text)
        (lp.round_dir / "donewhen.log").write_text(text)
    return ok, text


CHOSEN_STOP_POLL = 0.5   # seconds between stop checks while chosen groups run


def _deal_chosen(tests, times, room, setup=None):
    """Deal `tests` longest recorded time first to the least-loaded group, up to
    `room` places, starting with `ceil(total / longest)`, at least one.

    The longest may take far less this time, leaving the others crowded for nothing: they get one
    more group where they overfill theirs at the second longest time each, or at the median
    change's target if that is more. With measured setup, price up to twice that many groups."""
    tests = list(tests)
    if len(tests) <= 1:
        return [tests]
    durations = [(t, Fraction(str(times[t])) if t in times and math.isfinite(times[t]) else
                  sum((Fraction(str(s)) for k, s in times.items()
                       if k.startswith(f"{t}::") and math.isfinite(s)), Fraction(0)))
                 for t in tests]
    durations.sort(key=lambda item: -item[1])
    total, longest, second = sum(s for _, s in durations), durations[0][1], durations[1][1]
    most = min(len(tests), math.ceil(total / longest)) if longest > 0 else 1
    count = max(1, min(most, room)) if most > 1 else 1
    if count == 1:
        return [tests]
    others, median = total - longest, min(delivery_latency.TARGETS)
    if count < room and others > (count - 1) * max(median, second):
        count += 1
    if setup is not None:
        # Leave half the median target for landing and health.
        floor = max(second, Fraction(median, 2))
        startup = Fraction(str(setup))
        def price(groups):
            return max(floor, others / (groups - 1)) + (groups - count) * startup
        count = min(range(count, min(2 * count, len(tests), room) + 1), key=price)
    # suite_times.passed rounds to tenths. A shorter estimate from another runner
    # could leave every zero in a group just a tenth lighter.
    zero_cost = max(Fraction(1, 10), min(s for _, s in durations if s > 0))
    loads, groups = [Fraction(0)] * count, [[] for _ in range(count)]
    zeros = [0] * count
    for test, seconds in durations:
        slot = min(range(count), key=lambda i: (loads[i], zeros[i], len(groups[i]), i))
        groups[slot].append(test)
        loads[slot] += seconds or zero_cost
        zeros[slot] += seconds == 0
    return groups


class _QuickTests:
    """One review's disposable checkout and the groups that finished red before cancellation."""

    def __init__(self, lp, named, head):
        self.lp, self.named, self.head = copy.copy(lp), named, head
        self.lp.quick, self.lp.artifacts = self, None
        self.snapshot = check_activity.worker_state(lp.run_dir) if head else None
        self.cancelled, self.reds = False, {}
        self.target_red = None
        self.group, self.ready = None, threading.Event()
        self.promoted = Future()
        self.kills, self.lock = 0, threading.Lock()

    def monotonic(self):
        # Neither the silence nor the whole check budget runs while CPU can be withheld.
        return time.monotonic() - self.promoted.result() if self.promoted.done() else 0.0

    def oom_kills(self):
        from . import host
        with self.lock:
            if group := self.group:
                kills = host.memory_events(group).get("oom_kill", 0)
                if kills > self.kills:
                    if cap := self.lp.state.get("memory_cap_mb"):
                        turns.log_memory_kills(cap, kills - self.kills, self.lp.log)
                    self.kills = kills
            return self.kills

    def run(self):
        self.ready.wait()
        if self.cancelled:    # cancellation wakes checks waiting on approval too
            raise run_record.StopRequested("review ended")
        lp = self.lp
        with run_record.scratch(lp.run_dir) as tmp:
            checkout = Path(tmp) / "checkout"
            _check_checkout(lp.wt, checkout, self.head)
            lp.wt = checkout
            result = chosen_tests(lp, self.named, self.head)
            if lp.state.get("review_pr"):
                restore_review_checkout(lp, "tests")
            return result

    def cancel(self):
        self.cancelled = True
        self.ready.set()

    def yield_cpu(self):
        # Runs themselves are idle against landing. Yield to their entire slice, otherwise
        # a speculative test would compete equally with every other run.
        from . import host, orch
        self.home = host.cgroup_path(host.process_cgroup() or "")
        if self.home.parent != orch.run_slice_cgroup():
            self.ready.set()
            return
        slices = self.home.parent.parent
        for left in slices.glob("chosen-*-*"):    # a run stopped in its review leaves its own
            if not Path("/proc", left.name.split("-")[1]).exists():
                with suppress(OSError):
                    left.rmdir()
        group = slices / f"chosen-{os.getpid()}-{secrets.token_hex(12)}"
        try:
            group.mkdir()
            self.group = group
            (group / "cpu.idle").write_text("1")
            for name, cap in host.memory_caps(self.home).items():
                (group / name).write_text(cap)
        except OSError:
            self.close()
            if self.lp.state.get("scope"):
                return    # cannot yield on this run's host: wait for approval
        self.ready.set()

    def launch(self, argv):
        if self.cancelled:
            raise run_record.StopRequested("review ended")
        if group := self.group:
            # Join before bwrap forks.
            return ["/bin/sh", "-c", 'echo 0 >"$0/cgroup.procs" && exec "$@"', str(group), *argv]
        return argv

    def promote(self):
        # An approved change waits for these tests alone, and they take minutes of CPU where a
        # suite takes hours: from here on they go ahead of all else in the slice. On 18 busy
        # cores each of 18 threads got 0.27 of one in the run's own scope beside two suites, 0.44
        # out here at a live check's 100, 0.76 at 1000, which left all else 4 (28 Dec 2026).
        if self.promoted.done():
            return
        if group := self.group:
            (group / "cpu.idle").write_text("0")    # an idle group takes no weight
            (group / "cpu.weight").write_text("1000")
        self.promoted.set_result(time.monotonic())
        self.ready.set()

    def close(self):
        history.log_disk_writes(self.group, getattr(self.lp, "log", None))
        # What a test left running goes back to its run. A fork racing the move keeps rmdir
        # busy until it too has moved.
        while group := self.group:
            for pid in (group / "cgroup.procs").read_text().split():
                try:
                    (self.home / "cgroup.procs").write_text(pid)
                except ProcessLookupError:
                    pass
            self.oom_kills()    # a box can outlive the group that counted its kill
            try:
                group.rmdir()
                self.group = None
            except OSError as exc:
                if exc.errno != errno.EBUSY:
                    raise


@contextmanager
def _ahead(lp):
    """The checks an approved change still runs itself go ahead as its chosen tests do."""
    checks = _QuickTests(lp, None, None)
    checks.yield_cpu()
    checks.promote()
    gitcall._RUN_CONTEXT.check = checks
    try:
        yield
    finally:
        del gitcall._RUN_CONTEXT.check
        checks.close()


def _checks_on_target(lp, quick):
    """An approved change's own checks on the newest target, in a checkout of their own beside its
    chosen tests: (tree, log) where they pass, for `verify_work` once the change stands there. After
    those tests they took 112 s more in the median on one project (28 Dec 2026)."""
    from . import gate
    if not lp.every or not lp.upstream or any(map(gate.names_shard, lp.every)):
        return None    # a whole suite: its target moves on meanwhile
    gitcall.fetch(lp.wt, "origin", lp.upstream.removeprefix("origin/"))
    tip = gitcall.git(lp.wt, "rev-parse", f"{lp.upstream}^{{commit}}")
    code, tree = gitcall.git_out(lp.wt, "merge-tree", "--write-tree", tip, quick.head)
    if code or tree == gitcall.git(lp.wt, "rev-parse", f"{quick.head}^{{tree}}"):
        return None    # a conflict, or the tree the round checked
    merged = gitcall.git(lp.wt, "commit-tree", tree, "-p", tip, "-m", "merged", env=gitcall.STAMP)
    gitcall._RUN_CONTEXT.check = quick
    with run_record.scratch(lp.run_dir) as tmp:
        _check_checkout(lp.wt, Path(tmp, "checkout"), merged)
        ok, text = gate.run_round(lp.every, Path(tmp, "checkout"), Path(tmp, "own.log"), None,
                                  lp.done_when_limit, lp.log, silence=lp.turn_limit, run_dir=lp.run_dir,
                                  checked=(lp.run_dir, lp.rnd, "done-when", merged))
        ok = ok and not gitcall.git_out(Path(tmp, "checkout"), "diff", "--quiet", merged)[0]
    lp.log(f"done-when on {lp.upstream} beside the chosen tests: {'all passed' if ok else 'FAILED'}")
    return (tree, text) if ok else None


def _target_reds(lp, command, tests, base, deadline, log_fn):
    """Of `tests`, those red once more on `base` alone inside `deadline`: named both as run and
    as failed by a run that ended by itself."""
    from . import gate  # here, not at the top: it reaches run
    quick = getattr(lp, "quick", None)
    clock = quick.monotonic if quick else time.monotonic
    run_record.stop_check(lp.run_dir)
    if quick and quick.cancelled:
        raise run_record.StopRequested("review ended")
    if deadline - clock() <= 0:
        return []
    ctx = gitcall._RUN_CONTEXT
    saved = {a: getattr(ctx, a) for a in ("state", "process_suffix", "check") if hasattr(ctx, a)}
    state = getattr(lp, "state", None)
    run_id = ((saved.get("state") or {}).get("run_id") or (isinstance(state, dict) and state.get("run_id"))
              or (lp.run_dir and Path(lp.run_dir).name))
    def aborted():
        if quick and quick.cancelled:
            return True
        try:
            return bool(run_record.stop_check(lp.run_dir))
        except run_record.StopRequested:
            return True
    try:
        ctx.state = {**(saved.get("state") or {}), **({"run_id": run_id} if run_id else {})}
        ctx.process_suffix = f"{saved.get('process_suffix') or ''}/chosen-base-{secrets.token_hex(8)}"
        if quick:
            ctx.check = quick
        with replay_checkout(lp, base=base) as checkout:
            run_record.stop_check(lp.run_dir)
            if quick and quick.cancelled:
                raise run_record.StopRequested("review ended")
            if (left := deadline - clock()) <= 0:
                return []
            if log_fn is not None:
                log_fn(f"chosen tests: checking {', '.join(tests)} on base {base}")
            log_path, seen, failures, raw = checkout.parent / "chosen-base.log", [], [], {}
            with log_path.open("wb") as out, history.check((lp.run_dir, lp.rnd, "chosen-base", base),
                                                           command, time.time()) as ended:
                code, _, killed = gate.run_suite(
                    command, left, cwd=checkout, activity=log_path, output=out, run_dir=lp.run_dir,
                    log=log_fn, shard="1/1", only=list(tests), chosen=(), seen=seen,
                    snapshot=quick.snapshot if quick else state, concurrent=True,
                    failures=failures, raw=raw, silence=lp.turn_limit, abort=aborted, used=ended,
                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
                ended["exit"] = None if killed else code
            if log_fn is not None and lp.run_dir is not None:
                turns.memory_cap_note(lp.run_dir, log_fn)
            run_record.stop_check(lp.run_dir)
            if quick and quick.cancelled:
                raise run_record.StopRequested("review ended")
            rc = raw.get("1/1", [None])[-1]
            return ([t for t in tests if t in seen and t in failures]
                    if not killed and isinstance(rc, int) and gate.ran_to_end(rc) else [])
    finally:
        for a in ("state", "process_suffix", "check"):
            setattr(ctx, a, saved[a]) if a in saved else (delattr(ctx, a) if hasattr(ctx, a) else None)


def _run_chosen_groups(lp, command, tests, checked, log_path, deadline, *, fill, primary=True,
                       moved=None):
    """Run `tests` dealt into groups on `moved` (or `lp.wt`) inside `deadline`, returning
    `(ok, text, red_decidings, confirmed_tests, deadline)`."""
    from . import gate, helper, host, machines
    quick = getattr(lp, "quick", None)
    check = quick or getattr(gitcall._RUN_CONTEXT, "check", None)
    clock = quick.monotonic if quick else time.monotonic
    def stop_check():
        run_record.stop_check(lp.run_dir)
        if quick and quick.cancelled:
            raise run_record.StopRequested("review ended")

    stop_check()
    budget = max(0.0, deadline - clock())
    if moved and (not tests or len(set(tests)) != len(tests)):
        return False, "", [], [], clock() + budget
    snapshot = quick.snapshot if quick else check_activity.worker_state(lp.run_dir)
    timing = suite_times.snapshot(lp.wt)
    times = timing[1]
    cost_path, cpus, mem = gate.suite_cost(command, lp.wt, lp.run_dir)
    mem, setup = gate.chosen_cost(cost_path, mem)
    cost = cpus, mem
    initial = 0 if moved else helper.places(*cost, lp.wt)
    deadline = clock() + budget
    groups = _deal_chosen(tests, suite_times.estimates(timing), host.cpu_count(), setup)
    deadlines = [deadline] * len(groups)

    def run_moved(index, path, group_checked, log_target):
        seen, missing, flaky = [], [], []
        # `night` also turns a green exit red where the runner named any test as failed.
        with gate._record(snapshot=timing):
            ok, text = gate.run_done_when(
                [command], moved, path, None, max(0.0, deadlines[index] - clock()), log_target,
                silence=lp.turn_limit, run_dir=lp.run_dir, checked=group_checked, shard="1/1",
                only=groups[index], seen=seen, missing=missing, flaky=flaky, night=True,
                retry_commands=False, snapshot=snapshot)
        return (ok is True and not missing and not flaky
                and suite_times.selected_ran(groups[index], seen)), text

    if moved and len(groups) == 1:
        ok, text = run_moved(0, log_path, checked, lp.log)
        return ok, text, [], [], deadline

    common = dict(silence=lp.turn_limit, run_dir=lp.run_dir, shard="1/1", chosen=True, fill=fill,
                  blamed=True, snapshot=snapshot)
    confirmed_dicts, decidings = [{} for _ in groups], [{} for _ in groups]

    # Read artifacts only around the whole set: siblings can have temporary files in flight.
    with nullcontext() if moved else gate.checkout_artifacts(lp.wt, lp.artifacts):
        checkout = gitcall.integration.get()
        token = secrets.token_hex(12)
        parent = getattr(gitcall._RUN_CONTEXT, "state", {})
        run_id = parent.get("run_id") or lp.state.get("run_id") or (lp.run_dir and Path(lp.run_dir).name)
        state = {**parent, **({"run_id": run_id} if run_id else {})}
        root_suffix = f"{getattr(gitcall._RUN_CONTEXT, 'process_suffix', '')}/chosen-{token}"
        group_root = worker.run_marker(run_id) + root_suffix if run_id else None
        log_lock = threading.Lock()
        def safe_log(message):
            with log_lock:
                lp.log(message)
        log_fn = safe_log if lp.log is not None else None
        logs = [log_path.parent / f"chosen-{token[:8]}-{i + 1}.log" for i in range(len(groups))]
        # why each group is not there, and those that ran there once: here decides them
        reasons = ["moved check runs locally" if moved else "no place on a suite helper"] * len(groups)
        ran_there = set()
        measure = [not moved and primary and checked is not None and checked[2] == "chosen"] * len(groups)
        # since when each group is not waiting here, and what broke on a helper (`helper.start`)
        gone, prepared = {}, {}
        def try_away(index, ask, group_checked, say, spare=None):
            asked, group, path = time.time(), groups[index], logs[index]
            with gate.selected_piece(lp.wt, command, group, times, cost, prepared=prepared,
                                     useful=lambda _: not ask.cancelled()) as (alias, why, piece):
                if not alias:
                    reasons[index] = why
                    return
                if not ask.set_running_or_notify_cancel():
                    return    # it started here meanwhile
                gone.setdefault(index, clock())
                who = machines.label(alias)
                say(f"on {who}")
                ran_there.add(index)
                stop_check()
                # A later ask that found spare places lets the scheduler recheck at its stop cadence.
                if spare is not None and (getattr(piece, "places", None) or 0) > 1:
                    spare.set()
                with ExitStack() as report:
                    on_child, on_wait = report.enter_context(
                        check_activity.worker_command(lp.run_dir, snapshot, alias))
                    stop_check()
                    with history.check(group_checked, command, asked, alias) as ended:
                        try:
                            path.unlink(missing_ok=True)
                            with path.open("ab", buffering=0) as out:
                                code, killed, named = piece(
                                    budget, ended, flaky=True, cwd=str(lp.wt),
                                    activity=path, output=piece_activity.chosen_output(out),
                                    silence=lp.turn_limit, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, on_child=on_child, on_wait=on_wait)
                        except OSError as exc:
                            reasons[index] = f"{who} could not start it ({exc})"
                            return
                        finally:
                            report.close()
                        stop_check()
                        if code == helper.FULL:    # its room went before anything of it ran
                            ran_there.discard(index)
                            measure[index] = False
                        if not killed:
                            ran, failed, absent, flaky = named.values()
                            if not code and set(group) <= set(ran or ()) and failed == absent == flaky == []:
                                if measure[index] and suite_times.selected_ran(group, ran):
                                    costs = suite_times.selected(path, group)
                                    stop_check()
                                    if costs is not None:
                                        ended["selected"] = costs
                                ended["exit"] = 0
                                return True, f"$ {command}\n[exit 0]\nOn {who}"
                            ended["exit"] = code or 1
                        why = ("stopped at its limit" if killed else helper.failure(code) if code else
                               "did not report every test cleanly")
                        reasons[index] = f"{who} {why}"

        def run_group(index, ask=None, spare=None):
            gitcall.integration.set(checkout)
            gitcall._RUN_CONTEXT.state = state
            gitcall._RUN_CONTEXT.process_suffix = f"{root_suffix}/{index}"
            stop_check()
            group_checked = checked
            if ask or len(groups) > 1:
                group_checked += (f"{token}:{index + 1}/{len(groups)}",)
            def say(message):
                if log_fn:
                    log_fn(f"chosen tests {index + 1}/{len(groups)} {message}")
            if ask:
                return try_away(index, ask, group_checked, say, spare)
            say(f"runs here: {reasons[index]}")
            # Only local boxes yield their CPU and pause their clocks during review (or run ahead on delivery).
            if check:
                gitcall._RUN_CONTEXT.check = check
            if moved:
                return run_moved(index, logs[index], group_checked, log_fn)
            with gate._record(snapshot=timing):
                result = gate.run_done_when(
                    [command], lp.wt, logs[index], None, max(0.0, deadlines[index] - clock()), log_fn,
                    only=groups[index], confirmed=confirmed_dicts[index], deciding=decidings[index],
                    checked=group_checked, **common)
            decision = decidings[index]
            first = measure[index] and index not in ran_there and result[0]
            gate.keep_chosen_cost(cost_path, decision.get("peak_mb"), decision.get("setup") if first else None)
            if quick and result[0] is False and not quick.cancelled:
                quick.reds[index] = result[1]
            return result

        def ask_again(index, ask, spare):
            """`run_group` there for a group that waits here: it can start here, which cancels
            `ask`, until a machine has taken it. An answer after that is dropped."""
            try:
                result = run_group(index, ask, spare)
            except BaseException as exc:
                with suppress(InvalidStateError):
                    ask.set_exception(exc)
            else:
                with suppress(InvalidStateError):
                    ask.set_result(result)
        indices = range(len(groups))
        pending = deque(indices[initial:])
        here, results, next_fit = {}, [None] * len(groups), 0.0
        promotion = quick.promoted if quick else None
        with ThreadPoolExecutor(max_workers=len(groups)) as pool:
            running, asks, spares, refused = {}, {}, {}, set()
            try:
                for i in indices[:initial]:
                    gone[i] = clock()
                    running[pool.submit(run_group, i, Future())] = i
                while pending or running:
                    stop_check()
                    spare_wake = False
                    while pending:
                        if promotion and promotion.done():
                            promotion, next_fit = None, 0.0
                        now = time.monotonic()
                        due = now >= next_fit
                        if due:
                            refused.clear()
                        elif not spare_wake:
                            ready = next((f for f, event in spares.items() if event.is_set()), None)
                            if ready is None:
                                break
                            spares.pop(ready)
                            if not any(i != running[ready] for i in pending):
                                continue
                            spare_wake = True
                        if not promotion and not here:
                            # A past peak can exceed today's cap. Let one group make progress.
                            fits = True
                        elif check:
                            # As for held pieces, a poll can pass before a start shows in live use.
                            starting = sum(at > now - gate.GATE_POLL for at in here.values())
                            placed = not promotion or gate.places(*cost) > starting
                            fits = (placed or gate.idle_piece_fits(*cost, starting, check.group)) and gate._piece_fits(
                                cpus, mem * (1 + starting), None, waited=not promotion, group=check.group,
                                strict=not placed)
                        else:
                            fits = gate._piece_fits(*cost, None)
                        if not fits:
                            if due:
                                next_fit = time.monotonic() + gate.GATE_POLL
                            spare_wake = False
                            if initial or moved:
                                break    # already asked for every place offered on this pass, or kept local
                            # A helper full as the review began has room minutes later: asked only
                            # once, 16 of 23 reviews passed before these had ended (29 Dec 2026).
                            index = next((i for i in pending
                                          if i not in ran_there and i not in asks and i not in refused), None)
                            if index is not None:
                                ask = asks[index] = Future()
                                running[ask] = index
                                spare = spares[ask] = threading.Event()
                                # Not the pool's, whose end would wait for a machine asleep.
                                threading.Thread(target=ask_again, args=(index, ask, spare),
                                                 daemon=True).start()
                            break
                        index = pending.popleft()
                        if ask := asks.pop(index, None):
                            if not ask.cancel():
                                continue    # a machine took it, or its answer is read below
                            del running[ask]
                            spares.pop(ask, None)
                        future = pool.submit(run_group, index)
                        running[future] = index
                        here[future] = time.monotonic()
                    initial = 0
                    watching = [*running, promotion] if promotion and pending else running
                    done, _ = wait(watching, timeout=CHOSEN_STOP_POLL, return_when=FIRST_COMPLETED)
                    done.discard(promotion)
                    for future in done:
                        index = running.pop(future)
                        asks.pop(index, None)
                        here.pop(future, None)
                        spares.pop(future, None)
                        results[index] = future.result()
                        # A lost piece can spend its whole limit. Only the local run and
                        # its wait for room count against the budget for checking it here.
                        if index in gone:
                            deadlines[index] += clock() - gone.pop(index)
                        if index in pending:
                            pending.remove(index)
                        if results[index] is None:
                            insort(pending, index)
                            refused.add(index)
                        else:
                            # A finished local or clean helper group freed a place; recheck now.
                            next_fit = 0.0
                stop_check()
            except BaseException:
                for future in running:
                    future.cancel()
                while any(not future.done() for future in running):
                    if group_root:
                        worker.kill_marked(group_root, log=log_fn)
                    wait(running, timeout=0.1)
                raise
            finally:
                for path in logs:
                    path.unlink(missing_ok=True)
            text = "\n\n".join(part for _, part in results if part)
            if primary and not quick:
                log_path.write_text(text)
    if moved:
        ok = bool(results) and all(g is True for g, _ in results)
    else:
        ok = False if any(g is False for g, _ in results) else None if all(g is None for g, _ in results) else True
    reds = [dec for (g, _), dec in zip(results, decidings) if g is False]
    seen = [t for (g, _), item in zip(results, confirmed_dicts) if g is False
            for names in item.get(command, {}).values() for t in names]
    return ok, text, reds, seen, max(deadlines)


def chosen_tests(lp, named, head):
    """`(ok, log)` of the target's `tests:` line on the tests `round_tests` chose (`named`), run on
    `head` beside its review (`_review`). The owner, 25 Dec 2026, asked about running them
    "using only processors nothing else needs": "During the review (Recommended)",
    replacing "Once, after review passes" (20 Nov 2026).

    Dealt by recorded time (`_deal_chosen`) into at most one group per processor for a review.
    Only a clear pass on a suite helper saves a local `gate.run_done_when` (`shard="1/1"`,
    keeping no times). Red lets siblings end; `None` only when every group answers `None`; logs
    follow dealt order; a stop reaches every group.
    After a red of a round's `chosen` set, tests its deciding go named failed run once on
    `lp.base_sha` inside the same limit; any named run and failed by a run that ended by itself
    there are the target's, and any unreached tests behind them run on `head` without them before
    keeping PASS.
    """
    command, tests = named
    limit = 3600 * run_record.CEILING_HOURS if lp.done_when_limit is None else lp.done_when_limit
    quick = getattr(lp, "quick", None)
    clock = quick.monotonic if quick else time.monotonic
    deadline = clock() + limit
    log_path = lp.round_dir / "donewhen.log"
    checked = lp.run_dir, lp.rnd, "chosen", head
    all_target, chunks, confirmed_all, base, log_fn = [], [], [], None, lp.log
    remaining, prev, run_checked, primary = tests, None, checked, True
    while True:
        ok, part, reds, seen, deadline = _run_chosen_groups(
            lp, command, remaining, run_checked, log_path, deadline,
            fill=getattr(tests, "fill", ()), primary=primary)
        if part:
            chunks.append(part)
        confirmed_all.extend(seen)
        if ok is not False:
            break
        failed = list(dict.fromkeys(t for dec in reds for t in dec.get("failed", ())))
        checkable = [t for t in failed if suite_times.runner_path(t)]
        if not checkable:
            break
        if base is None:
            state = getattr(lp, "state", None)
            cand = None if getattr(lp, "scratch", False) else (
                getattr(lp, "base_sha", None) if hasattr(lp, "base_sha")
                else state.get("base_sha") if isinstance(state, dict) else None)
            base = cand if prompts.commit_sha(cand) and gitcall.git(
                lp.wt, "cat-file", "-t", cand, check=False) == "commit" else ""
        if not base:
            break
        target = _target_reds(lp, command, checkable, base, deadline, log_fn)
        all_target.extend(t for t in target if t not in all_target)
        if quick and target:
            # A failed review discards the return value and can cancel the remaining groups.
            quick.target_red = {"commit": base, "tests": all_target}
        if not (target and all(dec.get("explained") for dec in reds) and set(failed) <= set(target)):
            break
        if quick:
            quick.reds.clear()
        unrun = list(dict.fromkeys(
            t for dec in reds for t in dec.get("unrun", ()) if t not in all_target))
        if not unrun:
            ok = True
            break
        run_record.stop_check(lp.run_dir)
        if quick and quick.cancelled:
            raise run_record.StopRequested("review ended")
        if unrun == prev or deadline - clock() <= 0:
            break
        prev, remaining, primary = unrun, unrun, False
        run_checked = (checked[0], checked[1], "chosen-rest", *checked[3:])
    if ok is None and all_target:
        ok = True
    if quick and ok is not False:
        quick.reds.clear()
    text = "\n\n".join(chunks)
    if all_target:
        excused_all = ok is not False
        if log_fn is not None:
            log_fn(f"chosen tests: {', '.join(all_target)} also failed on base {base}; "
                   + ("keeping PASS" if excused_all else "failing for the rest"))
        note = prompts.target_red_record(base, all_target, excused_all=excused_all)
        text = f"{text}\n\n{note}" if text else note
    if not quick and (all_target or len(chunks) > 1):
        log_path.write_text(text)
    kept = [t for t in dict.fromkeys(confirmed_all) if t not in all_target]
    history.test_reds(checked, {"1/1": kept}, [], known=all_target)
    return ok, text


def passed_review_head(state):
    """The last reviewed head whose task checks passed, before landing fixes."""
    reviewed = state.get("review") or {}
    passed_head = ((state.get("review_pending") or {}).get("passed_head_sha")
                   or reviewed.get("passed_head_sha"))
    if not passed_head and reviewed.get("verdict") == "PASS" and reviewed.get("done_when"):
        passed_head = reviewed.get("rebased_from") or reviewed.get("head_sha")
    return passed_head or next((entry.get("passed_head_sha") or entry.get("head_sha")
        for entry in reversed(state.get("round_summaries") or [])
        if entry.get("verdict") == "PASS" and entry.get("done_when") and entry.get("head_sha")), None)


def pending_review(lp, reason):
    """Invalidate before delivery; landing review spends no round, only fixing findings does."""
    entries = lp.state["round_summaries"]
    passed_head = passed_review_head(lp.state)
    lp.state.update(verdict=None, review=None,
                    review_pending={"round": lp.rnd, "record": False,
                                    "summary": entries[-1]["summary"] if entries else "",
                                    "reason": reason,
                                    **({"passed_head_sha": passed_head} if passed_head else {})})
    lp.save()


def restore_review_checkout(lp, stage):
    """Tests can regenerate tracked files; preserve their diff, then review the pinned commit.

    A run killed after its own rebase resumes on the commit it made (`pinned_head`)."""
    head = pinned_head(lp.state)
    env = gitcall.reset_env(lp.wt)
    if gitcall.git(lp.wt, "rev-parse", "HEAD", env=env) != head:
        raise config.Error(f"review checkout HEAD changed during {stage}; cannot review the pinned PR head")
    rc, why = gitcall.git_out(lp.wt, "diff", "--quiet", head, env=env)
    if rc == 1:
        path = lp.run_dir / f"{stage}-changes.patch"
        path.write_text(gitcall.git(lp.wt, "diff", "--binary", head, env=env))
        gitcall.git(lp.wt, "restore", f"--source={head}", "--staged", "--worktree", "--", ".", env=env)
        lp.log(f"WARN {stage} changed tracked files; saved {path} and restored the PR head")
    elif rc != 0:
        raise config.Error(f"cannot inspect the review checkout after {stage}: {gitcall.diagnostic(why, env)}")


def same_failure(lp, ok, dw_log, gate="every", compare=True):
    """Record what this gate left failing, and end the run when a fix round changed nothing.

    Called at the end of every round, after its fixer turn.  A round that changes neither which
    commands fail nor what they say about it has established something about the task rather
    than about the code: the check tests the wrong thing, or the task asks for something it
    also forbids.  A third attempt would buy the same answer for another model turn, so the run
    stops there and the orchestrator is told which commands stood still.

    `gate` keeps each set of commands to its own history: the per-round commands and
    the `# once` ones are different gates, so one passing must not wipe what the other
    keeps saying, and the two can never be compared with each other anyway.
    `compare=False` records without judging, for a round resumed from another process,
    where nothing here knows whether a fixer preceded it.

    The first sight of a gate is only recorded, never compared: one failure is not the same
    failure twice.  A gate that passed records no failure, so a later one is new again.
    """
    failure = [] if ok else prompts.failing_checks(dw_log)
    history = lp.state.get("done_when_failure")
    if not isinstance(history, dict):
        history = {}            # a record written before each gate kept its own history
    before, seen = history.get(gate), gate in history
    lp.state["done_when_failure"] = {**history, gate: failure}
    lp.save()
    if not compare or not seen or not failure or before != failure:
        return
    listed = "\n".join(f"- `{cmd}` \u2014 {line}" if line else f"- `{cmd}`"
                       for cmd, line in failure)
    raise turns.Blocked(BLOCKED_SAME, f"## Blocked\n\n{BLOCKED_SAME}\n\n"
                                f"The checks that failed identically twice:\n\n{listed}")


def note(lp, reason, failed=False):
    """Why the branch is not merged.  `failed` means the run itself did not do its job."""
    reason = " ".join(reason.split())   # result.md gives it one line, however git wrapped it
    lp.state["merge_note"] = reason
    lp.state["merge_failed"] = failed
    lp.log(("ERROR " if failed else "WARN ") + f"not merged: {reason}")
    lp.write()
    return False


def park_waiting(lp, reason, ref, sha=None):
    """Park the run `waiting` on the next merge to `ref`, with the reason.

    Not an ending and never a FAIL: the work passed review and only the world stands in
    its way, and the world keeps moving.  The record carries the whole of the wait -- the
    reason on `merge_note` and on `error`, the ref to watch and the sha a fetch reads now
    -- so the tick picks the run up after the next merge to `ref` and retries it there
    rather than anybody losing the passed work behind a note.  A run parked on a red target
    also names the run repairing it, and retries when that one lets go of the tip
    (`repair_open`).
    """
    note(lp, reason, failed=False)
    waiting_on = dict(lp.state.get("waiting_on") or {})
    if waiting_on.get("line"):
        lp.state.update(state="waiting", error=reason)
        lp.write()
        return False
    waiting_on = {"ref": ref}
    if sha:
        waiting_on["sha"] = sha
    repair = getattr(lp, "repair", None)
    if repair:
        waiting_on["repair"] = repair
    lp.state.update(state="waiting", error=reason, waiting_on=waiting_on)
    lp.state.pop("recovery_pending", None)  # the wait is the tick's now
    lp.write()
    lp.log(f"--- merge: parked waiting; retried after the next merge to {ref}"
           + (f" or when {repair} ends" if repair else ""))
    return False


def integrated(wt, rev):
    """Does the branch really carry `rev` now, whether by rebase or by merge?

    `rev` is the pinned commit the integration started from, never the moving branch name:
    the worktree shares its `.git` with checkouts other runs pull in, so `origin/main`
    can move under the run at any moment.  `git rebase --abort` also makes the rebase
    state directory disappear, so its absence alone says nothing: what makes either
    finished is the pinned commit being an ancestor of HEAD.
    """
    rc, _ = gitcall.git_out(wt, "merge-base", "--is-ancestor", rev, "HEAD")
    return rc == 0


def patch_id(wt, base_sha, head="HEAD"):
    """The stable id of `base...head`, or None for an empty diff or any git failure."""
    try:
        rc, diff = gitcall.git_out(wt, "diff", f"{base_sha}...{head}")
    except gitcall.Stopped:
        raise
    except Exception:
        return None
    try:
        if rc != 0 or not diff.strip():
            return None
        proc = subprocess.run(["git", "-C", str(wt), "patch-id", "--stable"],
                              input=diff, capture_output=True, encoding="utf-8",
                              errors="replace", timeout=gitcall.local_cap(), env=gitcall.call_env())
        if proc.returncode != 0:
            return None
        out = (proc.stdout or "").strip()
        return out.split()[0] if out else None
    except Exception:
        return None


def how_to_integrate(lp):
    """`merge` when the task asks for a merge commit or the branch already carries one.

    Rebasing such a branch replays each side of its merges as a flat run of commits: the
    history the run built is gone, and every commit it holds is rewritten.  A `git merge`
    brings origin in without touching what is already there.  Everything else rebases, so the
    common case still arrives at the PR as a straight line on top of the target.
    """
    if lp.state.get("merge_method") == "merge":
        return "merge"
    merges = gitcall.git(lp.wt, "rev-list", "--merges", f"{lp.base_sha}..HEAD", check=False)
    return "merge" if merges else "rebase"


def _integrating():
    # integrate already selected the tip. Even a fixer's new round must leave tracking refs alone.
    checkout = gitcall.integration.get()
    return checkout is not None and checkout.writing


def follow_target(lp):
    """Move the run's base to the newest target commit its branch took in, before any check reads
    the work: a worker that rebased onto a newer tip, or merged it in, would otherwise hand
    in the target's moves since the launch as its own lines, to the file and prose checks, the
    first review's size and the reviewer's diff (a 73-line change counted 655).  A target git cannot
    read, or a fork point not past the base, keeps it."""
    if lp.scratch or not lp.upstream or _integrating():
        return
    fork = gitcall.integrated_base(lp.wt, lp.base_sha, lp.upstream)
    if fork != lp.base_sha:
        lp.log(f"base: the branch took in {lp.upstream} up to {fork[:12]}")
        set_base(lp, fork)


def rebase_for_review(lp):
    """Meet target changes to this branch's files before the round checks and reviews it, but not
    again once its review parked (`review`): a conflict would run the round's builder again."""
    if _integrating() or not lp.upstream or (lp.state.get("review_pending") or {}).get("parked"):
        return
    if gitcall.fetch(lp.wt, "origin", lp.upstream.removeprefix("origin/"))[0]:
        lp.log(f"WARN cannot fetch {lp.upstream}: the review meets it as last fetched")
        return
    follow_target(lp)
    tip = gitcall.git(lp.wt, "rev-parse", f"{lp.upstream}^{{commit}}")
    head = gitcall.git(lp.wt, "rev-parse", "HEAD")
    if integrated(lp.wt, tip) or target_disjoint_from_branch(lp.wt, lp.base_sha, head, tip):
        return
    # Integration changes the review's base. Review the whole change; never map the old head.
    lp.state.pop("delta_from", None)
    lp.save()
    how = how_to_integrate(lp)
    verb = "merging" if how == "merge" else "rebasing"
    lp.log(f"--- round {lp.rnd}: {verb} onto {lp.upstream} ({tip[:12]})")
    lp.integration_tip = tip    # a conflict's turn is held to the base set below, or a newer one it takes in
    try:
        code, out = (gitcall.merge if how == "merge" else gitcall.rebase)(lp.wt, tip)
        if code:
            with released_gate_turn():
                if not resolve_conflicts(lp, lp.upstream, out, how, tip, recheck=False):
                    raise turns.Exhausted(lp.state["merge_note"])
            lp.step("done-when")
    except gitcall.Stopped:
        abort_stopped_integration(lp, how)
        raise
    finally:
        lp.integration_tip = None
    lp.state.setdefault("rebases", []).append({"round": lp.rnd, "onto": tip, "method": how})
    set_base(lp, tip)


def set_base(lp, tip):
    """Keep the integrated tip for the diff and suite, even if another fetch moves the ref."""
    tip = gitcall.git(lp.wt, "rev-parse", f"{tip}^{{commit}}")
    # The task's explicit # once lines were written against its first base.
    lp.state.setdefault("task_base_sha", lp.state.get("base_sha"))
    lp.state.update(base_sha=tip, target_sha=tip)
    lp.write()
    pin_checkout(lp)


def pin_checkout(lp):
    """A review run reviews the commit its own rebase, merge or landing fixer left, until the
    PR head moves (`pinned_head`); a rebase or merge still stopped has made nothing yet.  What a
    fixer left uncommitted is committed first: the review's `restore_review_checkout` would
    otherwise put it away as the tests' and judge the commit it fixed again."""
    if lp.state.get("review_pr") and not gitcall.in_progress(lp.wt, "rebase", "merge"):
        gitcall.commit_leftovers(lp.wt, lp.log, lp.artifacts, lp.state)
        lp.state["integrated"] = {"from": lp.state["head_sha"],
                                  "to": gitcall.git(lp.wt, "rev-parse", "HEAD")}
        lp.write()


def pinned_head(state):
    """The commit a review run judges: the PR head, or what its own landing made of it."""
    review = state.get("review") or {}
    integrated = state.get("integrated") or (
        # a receipt from before `integrated` kept its rebase in the review that passed
        {"from": review.get("passed_head_sha"), "to": review.get("head_sha")}
        if review.get("verdict") == "PASS" else {})
    return integrated["to"] if integrated.get("from") == state["head_sha"] else state["head_sha"]


def abort_integration(lp, how):
    """Put the branch back, keeping any earlier landing review.

    A task review describes the abandoned integration and goes with it. A non-task
    review can predate it: the restored HEAD still holds unreviewed landing fixes,
    so recovery must keep that pending review at the current round. The invalidated
    verdict stays invalidated.
    """
    gitcall.abort_in_progress(lp.wt, how)
    if (lp.state.get("review_pending") or {}).get("record") is not False:
        lp.state.pop("review_pending", None)
    lp.write()


CONFLICT_ROUNDS = 3      # the merge pipeline's own fixer rounds per conflict or failing re-run


def abort_stopped_integration(lp, how):
    """Put the branch back after a merge or rebase that was killed, before the run stops.

    A killed `git merge`/`git rebase` can leave MERGE_HEAD or a rebase state directory behind;
    the retry starts from a clean tree, so the abort runs under the cap like every other call.
    An abort that itself stops -- or that leaves the merge/rebase state behind, as one blocked
    by a leftover `.git/index.lock` does -- is logged and left, never claimed clean: the run
    still stops with the original remedy, and the resume reaps a worktree it can inspect.
    A no-op abort (nothing in progress is already the clean tree) still reports back on head.
    """
    try:
        rc, out = gitcall.abort_in_progress(lp.wt, how)
    except config.Error as exc:
        lp.log(f"WARN could not abort the stopped {how} of {lp.state['branch']}: {exc}")
        return
    try:
        dirty = rc != 0 and gitcall.in_progress(lp.wt, how)
    except config.Error as exc:
        # the abort failed and the state cannot even be read: never claim the branch is back
        lp.log(f"WARN could not abort the stopped {how} of {lp.state['branch']}: {exc}; "
               f"the retry starts from whatever the {how} left behind")
        return
    if dirty:
        lp.log(f"WARN could not abort the stopped {how} of {lp.state['branch']}: {out[-200:]}; "
               f"the retry starts from whatever the {how} left behind")
        return
    lp.log(f"--- merge: aborted the stopped {how}; {lp.state['branch']} back on its head")


def target_disjoint_from_branch(wt, base, head_before, tip):
    """Whether the target's moves since `base` touch none of the branch's files.

    Both sides are read off `base`: the branch's files from `base..head_before`,
    the target's from `base..tip`.  Disjoint means a clean rebase changed only the
    parent, so the round's checks still verify the rebased commit.  Anything git
    cannot compare is overlapping: the checks run again.
    """
    sides = []
    for end in (head_before, tip):
        # `gitcall.git()` strips whitespace, and with it the space a first name can start with
        code, out, _ = gitcall.tool_run(["git", "-C", str(wt), "diff", "--no-renames",
                                 "--name-only", "-z", base, end])
        if code != 0:
            return False
        sides.append(set(out.split("\0")) - {""})
    return not (sides[0] & sides[1])


def _branch_only_path(wt, cmd, head, tip):
    """The first path `cmd` names that the branch head has and the target tip lacks, else None.

    A landing check naming a file the branch adds can never survive its probe: the file is
    not on the target, so the probe fails there for want of the file rather than for anything
    the branch broke, and the run parks waiting for a target fix that will never come.
    File-test operands keep their probe: absence is what those commands test, not a
    missing prerequisite.  Paths are checked against the commits without changing the tree.
    """
    import glob

    # Keep quoting until comments and operators have been recognised: bash allows a
    # literal # inside a word, and quoted glob characters do not expand.
    tokens = re.findall(r'''(?:[^\s;&|()<>\\'"]+|\\.|'[^']*'|"(?:\\.|[^"\\])*")+'''
                        r'''|&&|\|\||[;&|()<>]|\S''', cmd)
    cwd, command, previous = "", "", ""
    directories = []
    for raw in tokens:
        if raw.startswith("#"):
            break
        if raw in (";", "&&", "||", "|", "&", "(", ")"):
            if raw == "(":
                directories.append(cwd)
            elif raw == ")" and directories:
                cwd = directories.pop()
            command = previous = ""
            continue
        try:
            token = shlex.split(raw)[0]
        except (ValueError, IndexError):
            return None
        if not command:
            command = token
            previous = token
            if "/" not in token:
                continue
        file_test = (command in ("test", "[", "[[") and previous in (
            "-a", "-b", "-c", "-d", "-e", "-f", "-g", "-h", "-k", "-L", "-N",
            "-O", "-G", "-p", "-r", "-s", "-S", "-t", "-u", "-w", "-x"))
        previous = token
        if file_test:
            continue
        word = token.split("::", 1)[0]      # a pytest node id names the file before the ::
        word = os.path.normpath(os.path.join(cwd, word))
        if word.startswith("/") or word == ".." or word.startswith("../"):
            continue
        paths = [word]
        unquoted = re.sub(r'''\\.|'[^']*'|"(?:\\.|[^"\\])*"''', "", raw)
        if any(ch in unquoted for ch in "*?["):
            paths = sorted(glob.glob(word, root_dir=wt))
        for path in paths:
            if gitcall.git_out(wt, "cat-file", "-e", f"{head}:{path}")[0] != 0:
                continue
            if gitcall.git_out(wt, "cat-file", "-e", f"{tip}:{path}")[0] != 0:
                return path
        if command == "cd" and token not in ("cd", "--", "-L", "-P"):
            cwd = word
    return None


def target_fails(lp, upstream, dw_log):
    """What the first failing landing command says on a red target tip with a green old
    base; "" when it needs the branch.  An unchanged base needs only the tip probe.

    Runs land in parallel, and one whose target moved only under other files lands on its
    earlier checks without running them on the combined commit -- so the target can be red
    while every run in flight passed alone.  A landing check failing on that red tip is not
    the branch's to fix only if it passes on the target commit the branch last passed on:
    the merge-base of its last reviewed head and the tip.  After a failed tip probe, that
    old base is probed too unless it is the tip.  Failure on both means the command needs
    the branch, so the fixer runs.  The failure is the tip probe's own, in `first_failure`'s
    words: a suite can fail on the target at another check than it did on the branch.

    Nobody else repairs a red target: the first run to find it starts one repair run on it,
    ahead of the queue, and every run parked on the same red waits for that run to let go of
    it (`repair_open`) as well as for the next merge (`lp.repair`, which `park_waiting`
    records).  The repair run itself is never probed on the command it repairs: its fixer
    rounds are the repair.

    A command naming a path the branch head has and the tip lacks is never probed: on the
    target the missing file alone would fail it, so the fixer rounds run as today and the
    log names the file the target lacks.

    "" when the check names no failing command or only `turns.FAILS_BEFORE`, and when the tip or
    old base cannot be resolved or checked out: those run the fixer rounds as today.  A probe runs
    in a throwaway copy of the run's checkout.  One of a `# once` command takes a heavy-suite turn;
    any other runs light, as the check it repeats did.
    """
    from . import gate  # here, not at the top: it reaches run
    if (lp.state.get("waiting_on") or {}).get("line"):
        return ""     # a line member fixes its own red, without assigning it to another run
    failed = prompts.failing_checks(dw_log)
    if not failed:
        return ""
    cmd = failed[0][0]
    if cmd in (turns.FAILS_BEFORE, (lp.state.get("repair") or {}).get("command")):
        return ""
    run_record.stop_check(lp.run_dir)
    try:
        tip = lp.state.get("target_sha") or (
            gitcall.upstream_tip(lp.wt, upstream) if upstream.startswith("origin/")
            else gitcall.git(lp.wt, "rev-parse", f"{upstream}^{{commit}}"))
        head = gitcall.git(lp.wt, "rev-parse", "--verify", "HEAD^{commit}")
    except gitcall.Stopped:
        raise
    except config.Error:
        return ""
    missing = _branch_only_path(lp.wt, cmd, head, tip)
    if missing is not None:
        lp.log(f"--- merge: `{cmd}` names {missing}, which {upstream} lacks; "
               "no probe, the fixer runs")
        return ""
    probe_log = lp.run_dir / "target-probe.log"
    heavy_probe = cmd in (getattr(lp, "once", None) or [])

    def probe(sha, where):
        lp.log(f"--- merge: `{cmd}` failed; probing it once on {where} ({sha[:12]})")
        with gate.gate_turn(lp.run_dir, probe_log, lp.log, cmd, lp.wt, commit=sha) if heavy_probe else nullcontext():
            began = time.monotonic()    # from the turn, not the wait
            while True:
                with probe_log.open("ab") as progress:
                    progress.write(f"$ {cmd} (on {where} {sha})\n".encode())
                    progress.flush()
                    start = progress.tell()
                    try:
                        code, _, killed = gate.run_suite(
                            cmd, lp.done_when_limit, silence=lp.turn_limit,
                            activity=probe_log, output=progress, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, cwd=str(lp.wt), run_dir=lp.run_dir,
                            log=lp.log, commit=sha)
                    except gitcall.Stopped:
                        raise
                    except config.Error as exc:
                        lp.log(f"--- merge: no probe, the fixer runs: {exc}")
                        return None
                # busy is no answer: the turn goes back until the suite runs
                if (not heavy_probe or code != gate.SUITE_BUSY or killed
                        or time.monotonic() - began > lp.done_when_limit):
                    break
                began += gate.busy_turn(lp.run_dir, probe_log, lp.log)
        turns.memory_cap_note(lp.run_dir, lp.log)
        # as after a gate: a command that exited may still have left processes behind
        worker.kill_marked(gitcall.run_child_env().get(worker.RUN_MARKER), log=lp.log)
        with probe_log.open("rb") as said:
            said.seek(start)
            output = said.read().decode(errors="replace")
        return code, output, killed

    result = probe(tip, upstream)
    if result is None:
        return ""
    code, output, killed = result
    if not (killed or code != 0):
        return ""
    passed_head = passed_review_head(lp.state)
    if not passed_head:
        return ""
    try:
        old_base = gitcall.git(lp.wt, "merge-base", passed_head, tip)
    except gitcall.Stopped:
        raise
    except config.Error:
        return ""
    if old_base != tip:
        previous = probe(old_base, "old base")
        if previous is None:
            return ""
        if previous[2] or previous[0] != 0:
            lp.log(f"--- merge: `{cmd}` fails on {old_base[:12]} too: needs this branch")
            return ""
    try:
        lp.repair = handback.start_followups(lp.state, lp.run_dir, lp.log, lp.cfg, repair={
            "command": cmd, "check": f"{cmd}  # once" if heavy_probe else cmd, "sha": tip,
            "text": prompts.red_target_text(cmd, upstream, tip, output, lp.run_dir)})
    except run_record.StopRequested:
        raise
    except Exception as exc:  # noqa: BLE001 - the park matters, not its repair
        lp.log(f"WARN no repair of {upstream} could start: {exc}")
    return prompts.first_failure(f"$ {cmd}\n[exit {code}]\n{output}")


def page_cannot_run(lp, model, detail):
    with suppress(Exception):     # A failed page must never cost the run its handover.
        if (not lp.state.get("notify_sink") and not history.sandbox(lp.state.get("repo"))
                and model in config.marked_models(lp.cfg)):
            name = config.model_name(lp.cfg, model)
            _, cause = harness.load(config.model(lp.cfg, model)["harness"]).failure(detail, ran=False)
            line = (f"{name} {detail}\nak goes on with your other models when available. "
                    "Press c to switch.")
            notify.page(f"cannot-run:{model}:{cause or detail}", name, line, line=line, happened=True)


def execute(lp, role, text, name):
    """One executor/fixer turn of the current round.  Returns its summary.

    A provider that runs dry mid-round does not end the round: the turn goes to a model
    on a provider that refused nothing yet, in a fresh out dir on a fresh session. Only
    when no provider is left does the round stop -- `exhausted` and resumable, never an
    error for a window that refills.  A turn that fails on the provider twice in a row
    hands over the same way, told another model started it; with nobody else to take it
    the same session is resumed, indefinitely, inside `call_retrying`.

    A harness that cannot authenticate is neither: no other provider is asked, because the
    work is fine and only the login is not, and the run parks `waiting_login` on the session
    this turn left behind.  A turn killed by signal twice within a minute is neither either:
    the run parks as an interruption, reading `needs you` with the signal for a reason.

    A turn that hands in blocked says the task cannot
    be done as written: that ends the run here, with no done-when gate, no reviewer and no
    further round, because there is nothing to judge and nothing another round would change.
    """
    lp.state.update(verdict=None, review=None)
    if hasattr(lp, "step"):
        lp.step("executor")
    else:
        lp.state.update(step="executor", step_at=time.time())
        lp.save()
    workers = lp.state.get("workers")
    if (isinstance(workers, list) and workers and lp.executor not in workers
            and not (lp.state.get("own_pr") and lp.executor == lp.state.get("own_orchestrator"))):
        # A review-path rebind took this run's builders off `lp.executor` while it waited for
        # review: pick from the run's builders now that another build turn is actually needed.
        before = lp.executor
        chosen, reviewer = staffing.resume_models(
            lp.cfg, staffing.collect_usage(lp.cfg), lp.state, lp.log,
            repo=lp.state.get("repo"))
        staffing.note_handover(lp.state, before, "rebound",
                               staffing.started_round(lp.run_dir, lp.state),
                               to=chosen, reason="dry", unwritten=True)
        lp.executor, lp.exec_sid = chosen, None
        if reviewer and reviewer != lp.reviewer:
            lp.reviewer, lp.review_sid = reviewer, None
        lp.log(f"handing executor to {chosen}: {before} is no longer among this run's builders")
        lp.save()
    if not getattr(lp, "scratch", False) and not lp.state.get("review_pr"):
        gitcall.sweep_sandboxes(lp.wt, lp.log)
    # Read the open attempt before free_dir creates the next one, or the empty new
    # directory would look like a turn that recorded no session.  Off `dir`, which is
    # what free_dir writes through, so the round is read exactly where it is written.
    rd = lp.dir(name).parent
    kind, sid = turns.open_turn(rd, name) if rd.is_dir() else (None, None)
    previous = turns.latest_turn(rd, name) if kind else None
    if previous is not None and previous != turns.latest_worker_turn(rd):
        # A newer worker attempt already superseded this one, so it is not open to resume.
        kind, sid, previous = None, None, None
    handed = getattr(lp, "handed", None)
    if kind == "resume" and (handed
                             or (previous is not None
                                 and not turns.attempt_matches(previous, lp.cfg, lp.executor))):
        # This resume took the round from another builder, so the open turn's
        # session belongs to that builder, not the one running now.
        kind = "fresh"
    if previous is not None:
        record_disputes(lp, previous)
    out, dry = turns.free_dir(lp, name), set()
    # Every other model taking this round over is told the model that began it, and a later
    # round is its own: a model whose turn never ran began nothing.
    began = handed

    def told():
        return (f"{prompts.HANDOVER.format(before=began)}\n\n{text}"
                if began and not staffing.same_model(lp.cfg, began, lp.executor) else text)
    body = told()

    def handover(detail):
        return staffing.hand_executor(lp, "transient", detail, dry)
    # Only a turn whose body was replaced by the handover has a conversation that can be
    # refused, and only that turn hands the original prompt and the notice down.
    resume = {}
    note = None
    if kind == "resume":
        body = turns.host_ended_prompt(lp.state)
        lp.exec_sid = sid
        note = {"at": time.time(), "role": role, "restarted": False}
        lp.state["resume_notice"] = note
        resume = {"fresh_body": text, "resume_note": note, "previous": previous}
    elif kind == "fresh":
        # The host cut the turn off before a session id was recorded, or this
        # resume handed the round to another builder. A fresh conversation gets
        # the original prompt; an older id must not be resumed.
        lp.exec_sid = None
        note = {"at": time.time(), "role": role, "restarted": True}
        lp.state["resume_notice"] = note
    if role == "fixer" and "## Reviewer findings to fix\n" in text and lp.state.get("findings_file"):
        findings = Path(lp.state["findings_file"]).with_name(hand_in.FINDINGS_FILE)
        if findings.is_file():
            resume["findings"] = findings
    elif role == "executor" and lp.state.get("inherited"):
        resume["findings"] = lp.run_dir / "inherited.json"
        resume["findings"].write_text(json.dumps(lp.state["inherited"]))
    while True:
        # read once the attempt ends, however it ends -- a refused, parked or killed turn spent
        # tokens too -- off its own model and directory, which a handover below moves on from
        model, attempt = lp.executor, out
        # the effort, harness and model this turn and its picked reviewer run at (worker.py reads
        # the same), on the record before the worker runs: a later save -- a review's, a landing's,
        # or a resume's after the host cut the loop off once the turn had closed (`continuation`) --
        # records what the executor ran at, not the config since, and a task ended before any
        # review keeps its reviewer's too
        config.record_role(lp.cfg, lp.state, "executor", model)
        config.record_role(lp.cfg, lp.state, "reviewer", getattr(lp, "reviewer", None))
        # Clear a resume handover's mark before the harness runs, so a replacement that may have
        # written is always a writer (`staffing.head_writers`), even if this turn is cut short.
        history = lp.state.get("executor_history")
        if history and isinstance(history[-1], dict):
            history[-1].pop("unwritten", None)
        lp.save()
        integrating = _integrating()
        # Hold an integration's hand-ins to the integrated commit; a landing's empty upstream stops
        # `gitcall.integrated_base` from reading a moved tracking ref or guessing one.
        tip = getattr(lp, "integration_tip", None)
        base = None if lp.scratch else tip or lp.base_sha
        upstream = "" if integrating and not lp.scratch else getattr(lp, "upstream", None)
        landing = integrating or (lp.state.get("review_pending") or {}).get("record") is False
        # until the first review every turn is told the ceiling and what the branch already adds
        lines, adds = (run_record.policy_of(lp.state)["executor_lines"]
                       if first_review_due(lp) and not landing else "no limit"), None
        if lines != "no limit" and base and (branch := lp.state.get("branch")):
            with suppress(config.Error, OSError):    # by name, as HEAD is on no branch amid a rebase
                adds, _ = transitions.seat_lines(lp.wt, gitcall.integrated_base(lp.wt, base, upstream),
                                                 f"refs/heads/{branch}", lines)
        try:
            code, summary, lp.exec_sid, dead = turns.call_retrying(lp.cfg, lp.executor, body, lp.wt,
                                                             out, lp.role(role), lp.exec_sid,
                                                             lp.log, lp.turn_limit,
                                                             # as its review reads it once `tip` is the target
                                                             base=tip or lp.state.get("target_sha")
                                                             or getattr(lp, "upstream", None),
                                                             checks={"commands": own_checks(lp),
                                                                     "base": base,
                                                                     "at_ceiling": at_ceiling(lp),
                                                                     "reverts": reverts(lp),
                                                                     "turned_down": lp.state.get("turned_down", ()),
                                                                     "upstream": upstream,
                                                                     "files": getattr(lp, "files", ()),
                                                                     "scratch": lp.scratch,
                                                                     "artifacts": sorted(getattr(lp, "artifacts", ())),
                                                                     "lines": lines, "adds": adds,
                                                                     "limit": lp.done_when_limit,
                                                                     "silence": lp.turn_limit},
                                                             handover=handover,
                                                             where=getattr(lp, "where", lambda _checkout: ""), **resume)
        except worker.LoginExpired as expired:
            lp.exec_sid = expired.session or lp.exec_sid
            lp.save()           # the parked conversation is in run.json before the run parks
            raise
        except turns.Killed as killed:
            lp.exec_sid = killed.session or lp.exec_sid
            lp.save()           # the killed conversation is in run.json before the run parks
            raise
        except turns.CannotRun as broken:
            page_cannot_run(lp, model, broken.detail)
            # Another provider, the way a spent window goes; with nobody left, the run is
            # blocked on the harness's own line.
            if staffing.hand_executor(lp, "cannot run", broken.detail, dry) is None:
                raise
            body = told()
            out = turns.free_dir(lp, f"{name}-{lp.executor}")
            continue
        except turns.RanDry as refused:
            lp.exec_sid = refused.session
            refused.remember(lp.state)
            lp.save()           # the refused session is named in run.json before it is dropped
            before = lp.executor
            new = staffing.hand_executor(lp, refused.why, refused.detail, dry)
            if new is None:
                raise turns.QuotaDry(f"{role} {before} ran dry on {refused.mark!r}: {refused.detail}; "
                               f"no other provider can execute; "
                               + ("retrying in ten minutes. " if lp.state.get("refusal_retry")
                                  else "resume when a meter refills. ") +
                               f"See {out}*/stderr.log")
            began = began or before
            body = told()
            out = turns.free_dir(lp, f"{name}-{lp.executor}")
            continue
        except turns.TransientHandover as moved:
            # hand_executor already moved the role inside the callback; the new model
            # joins a round another started, in a fresh out dir on a fresh session.
            began = began or moved.before
            body = told()
            out = turns.free_dir(lp, f"{name}-{lp.executor}")
            continue
        finally:
            transitions.history_role_tokens(lp.state.get("run_id"), "executor", attempt, lp.log,
                                lp.cfg, model)
            record_disputes(lp, attempt)
        if code != 0:
            lp.log(f"WARN {role} {turns.killed_word(code) or f'exited {code}'}; "
                   f"see {out / 'stderr.log'}")
        transitions.drop_error_retry(lp.state, episode=True)
        lp.handed = None
        lp.state.pop("exec_handed", None)
        lp.save()
        return worker_result(lp, summary, out)


def _reviewed_head(lp, head):
    """Keep the line's approval when a restart reviews its cleanly rebased head again."""
    if lp.scratch:
        return {}
    reviewed = {"reviewed_head_sha": head}
    if head and head == lp.state.get("line_head"):
        reviewed["clean_from"] = lp.state["line_pass"]
    return reviewed


def review(lp, summary, ok, dw_log, preface="", record=True, park=False):
    """`park`: no reviewer began this review, so it may wait for its reviewers' marks."""
    from . import deliver
    deliver.restore_weight(lp)
    validation = getattr(lp, "validation", None) or {}
    head = None if lp.scratch else validation.get("head_sha")
    base = None if lp.scratch else lp.state.get("base_sha")
    action = (lambda: fails_on_base(lp, head=head)) if ok and needs_base_proof(lp) else None
    # settled each time a round would go to review, from every file the change touches then: a
    # task's change touching only paths its target marks checks-only lands once its checks pass
    if ok and not (lp.scratch or lp.state.get("review_pr")) and transitions.checks_only(
            lp.wt, lp.state.get("target_sha") or lp.upstream):
        lp.state["checks_only"] = True
    elif lp.state.pop("checks_only", None) is not None:
        lp.save()
    if run_record.no_review(lp.state):
        if lp.state.get("review_pr"):
            restore_review_checkout(lp, "tests")
        def verified():
            return lp.scratch or (
                validation == gitcall.commit_identity(lp.wt)
                and gitcall.git_out(lp.wt, "diff", "--quiet", "HEAD")[0] == 0)
        ok = ok and verified()
        if ok and action:
            why = action()
            ok = verified()
            if ok:
                record_base_proof(lp, why, base=base, head=head)
        verdict = "PASS" if ok else "FAIL"
        lp.state.update(verdict=verdict, findings="" if ok else dw_log,
                        review={"no_review": True, "executor": lp.executor, "reviewer": None,
                                "verdict": verdict, "returncode": 0, "done_when": ok,
                                **validation, **_reviewed_head(lp, head if ok else None)})
        lp.state.pop("review_pending", None)
        if ok:
            lp.state.pop("findings_by", None)
        transitions.drop_error_retry(lp.state, episode=True)
        lp.log(f"no review: checks {'passed' if ok else 'FAILED'}")
        lp.save()
        return verdict
    back = (lp.state.get("continued") or {}).get("reviewers")
    if park and record and back and lp.state.get("back_round") != lp.rnd:
        # The owner, 3 Dec 2026: "when the main model comes back, then the system should switch
        # automatically back from the fallback model".  Parked as a run whose reviewer ran dry,
        # for the tick's pass over parked runs to pick its reviewers, once a round (`back_round`,
        # in the park's own write), its review pending (`rebase_for_review` reads `parked`).
        lp.state.setdefault("review_pending", {"round": lp.rnd, "summary": summary,
                                               "reason": preface})["parked"] = True
        lp.save()
        raise turns.QuotaDry(f"reviewers wait to go back to {', '.join(back)}", back_round=lp.rnd)
    verdict = None
    try:
        with ExitStack() as checks:
            start = checks.enter_context(beside_review.check("base-proof", action))
            verdict = _review(lp, summary, ok, dw_log, preface, record, checks, start, (base, head))
        return verdict
    finally:
        if verdict != "PASS" or lp.state.get("no_merge"):
            deliver.restore_weight(lp)


def _review(lp, summary, ok, dw_log, preface, record, checks_stack, start_check, proof_commits):
    """Commit what the executor left, hand the work to the reviewer, record the round's verdict.

    A repo run is judged on its diff.  A scratch run has no commits at all -- what it produced
    is the files it left in the workspace, so that listing is what the reviewer is given.

    The reviewer judges that work against the done-when output the loop already ran on the
    commit under review; it is told so, with the commit and the exit counts, and not to run
    the commands again.  A run that lands defers its suite and `# once` commands to landing,
    and the reviewer is told their absence from the input is by design.

    `record` is off for landing re-review and the merge pipeline's fixer rounds: they are not task rounds
    and must not spend one, so no summary of them enters the rounds' own history.
    `summary` is the author's own account of its work: it is recorded, never handed to the
    reviewer, whom it would prime.  The verdict is recorded either way, because delivery is decided
    on it.
    """
    passed_head = passed_review_head(lp.state)
    rd = lp.dir("reviewer").parent
    # where this review began on its reviewer's session, kept from its first entry across
    # parks; a pending record that holds none was written before any turn of it ran
    pending = lp.state.get("review_pending") or {}
    this_round = pending.get("round") == lp.rnd
    continuing_pending = this_round and "since" in pending
    # A new landing re-review (or a new review after a saved verdict in this round) must never
    # host-resume or inherit records from reviewer turns created by an earlier review here.
    fresh_review = not continuing_pending and (
        not record or pending.get("record") is False
        or lp.state.get("verdict") is not None or lp.state.get("review") is not None)
    since = pending["since"] if continuing_pending else str(
        turns.review_turn(rd, lp.review_sid) or "")
    prior = (sorted(p.name for p in turns._prefixed_dirs(rd, "reviewer")) if fresh_review
             else list(pending.get("prior") or ()) if continuing_pending else [])
    # the reviewer turns this review took from `free_dir`, kept as `since` is: each turn of it
    # starts from the newest hand-in file among them, whatever its session
    review_turns = pending.get("turns") if continuing_pending else []
    if review_turns is None:
        # A record holding `since` without them was begun before they were kept.  It is given
        # the one turn a resume read for it then: the latest of the round's newest reviewer
        # attempt, read before any pick names another directory, unless that is the turn
        # `since` names, an earlier review's.  Where an earlier review of this round ran on
        # another session, `since` cannot tell its turns from this one's: the newest reads as
        # this one's.  The owner left it so on 6 Dec 2026 ("Leave it"): handing the findings on
        # lets `prompts.weigh_review` run their proofs again and keep one still failing in
        # view; handing on nothing there would drop it.
        newest = turns.open_review(rd, skip=prior)[0]
        last = newest and turns.latest_turn(rd, newest)
        review_turns = [last.name] if last and str(last) != since else []
    saved_commit = pending.get("reviewed_commit") if continuing_pending else None
    # the commit the last review judged (`delta_from`, written by every review) and its findings,
    # what a later round replays, kept on the pending record so no dying attempt overwrites them
    delta_from = lp.state.get("delta_from")
    earlier = prompts.earlier_findings(lp.state)
    # who could not finish this round's review, and whether another reviewer took it over
    # (`staffing.replace_reviewer`), kept across parks as `since` is: none is asked again in
    # this round, and a new round starts with nobody failed or handed
    failed = pending.get("failed", []) if this_round else []
    handed = this_round and pending.get("handed", False)
    parked = this_round and pending.get("parked", False)    # its park before it began (`review`)
    lp.state.update(verdict=None, review=None,
                    review_pending={"round": lp.rnd, "summary": summary, "since": since,
                                    "earlier": earlier, "failed": failed, "turns": review_turns,
                                    **({"prior": prior} if prior else {}),
                                    **({"reviewed_commit": saved_commit} if saved_commit else {}),
                                    **({"handed": True} if handed else {}),
                                    **({"parked": True} if parked else {}),
                                    **({"passed_head_sha": passed_head} if passed_head else {})})
    if not record:
        lp.state["review_pending"]["record"] = False
    if hasattr(lp, "step"):
        lp.step("reviewer")
    else:
        lp.state.update(step="reviewer", step_at=time.time())
        lp.save()
    # `at`: the commit whose change the reviewer is given, none in a scratch run
    checks, delta, replayed, listed, at = "", None, [], None, None
    listed_rows = []
    if lp.scratch:
        work = whole = f"## Workspace ({lp.wt})\n```\n{gitcall.listing(lp.wt)}\n```"
    else:
        head = "HEAD"
        if lp.state.get("review_pr"):
            head = pinned_head(lp.state)
            restore_review_checkout(lp, "tests")
        else:
            gitcall.commit_leftovers(lp.wt, lp.log, lp.artifacts, lp.state)
        # read once, so the change the reviewer is given and the commit recorded are one
        head = at = gitcall.git(lp.wt, "rev-parse", head)

        def review_diff(*revisions):
            # A failed converter can leave a partial diff that looks complete.
            return prompts.capped(lp, gitcall.git(
                lp.wt, "diff", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none",
                *revisions, "--"))

        diff = review_diff(f"{lp.base_sha}...{head}")
        work = whole = f"## Diff ({lp.base_sha}...HEAD in {lp.wt})\n```diff\n{diff}\n```"
        # a later round judges what changed since the last review, nothing where its fixer
        # disputed every finding, where that review handed in findings for a fix to answer: after
        # a FAIL on the checks alone, and in a landing re-review (`record` off: the repair that
        # brought it here is nobody's fix round), the whole change is judged again
        delta = delta_from if record and earlier else None
        if delta:
            changed = review_diff(delta, head) or "(nothing changed)"
            work = (f"## Fix delta ({delta[:12]}...HEAD in {lp.wt}; what changed since the "
                    f"last review)\n```diff\n{changed}\n```")
        paths = prompts.changed_test_paths(lp, head)
        if paths:
            # Leave room for full names, including git's quoted non-ASCII paths.
            width = max(len(os.fsencode(p)) * 4 + 2 for p in paths)
            stat = gitcall.git(lp.wt, "diff", f"--stat={width + 80},{width}", "--no-renames",
                       f"{lp.base_sha}...{head}", "--", *(f":(literal){p}" for p in paths))
            checks = ("## Checks the executor changed\n```\n"
                      + "\n".join(stat.splitlines()[:-1]) + "\n```\n\n")
    identity = {} if lp.scratch else gitcall.commit_identity(lp.wt)
    if not lp.scratch:
        current_commit = {"base_sha": lp.base_sha, "head_sha": identity.get("head_sha"),
                          "tree_sha": identity.get("tree_sha")}
        if saved_commit and saved_commit != current_commit:
            # The diff changed under an unfinished review (e.g. a rebase or conflict fix):
            # no pre-change attempt may be host-resumed without sending the new diff, while
            # `review_turns` keeps already-handed-in findings for `weigh_review` to re-prove.
            prior = sorted(p.name for p in turns._prefixed_dirs(rd, "reviewer"))
            if prior:
                lp.state["review_pending"]["prior"] = prior
            else:
                lp.state["review_pending"].pop("prior", None)
        lp.state["review_pending"]["reviewed_commit"] = current_commit
        lp.save()
    prior_set = set(prior)
    disputes = prompts.review_disputes(lp, at)
    inherited, tried = [], []
    if record and not lp.state.get("reviewed_sha"):
        # this run's first review: ak tries what earlier attempts at the change were sent back for, and
        # the reviewer says of each that still fails whether it holds or the task dropped it
        inherited = prompts.inherited_findings(lp)
        tried = prompts.replay_findings(lp, inherited, at)
    questions = disputes.disputes
    for row, now, failing in tried:
        # An answer belongs to the reviewed commit, even when the builder disputed the finding.
        asked = {**row, "evidence": now}
        if now["returncode"] != row["evidence"]["returncode"]:
            asked["proven_exit"] = row["evidence"]["returncode"]
        contesting = [each for each in disputes.disputes if each["finding"] == row]
        for dispute in contesting:
            dispute["finding"] = asked
        if failing and not contesting:
            questions.append(asked)
    disputed, handed_disputes = [], []
    for row in questions:
        finding = row.get("finding", row)
        if finding not in disputed:
            disputed.append(finding)
            handed_disputes.append({"kind": "dispute", "path": finding["path"], "what": finding["what"],
                                    "line": prompts.placed(lp, finding, delta, at)[0], "finding": finding})
    work += prompts.inherited_section(inherited, tried, handed_disputes)
    if record and earlier and not lp.scratch:
        proven = [row for row in earlier if row not in disputed and "run" in (row.get("evidence") or {})]
        replayed = prompts.replay_findings(lp, proven, at)
        standing = {id(row): {**row, "line": prompts.placed(lp, row, delta, at)[0]} for row in earlier}
        listed_rows = list(standing.values())
        shown = [(standing[id(row)], now, failing) for row, now, failing in replayed]
        work += "\n\n" + prompts.replay_section(shown, delta)
    if handed_disputes:
        work += ("\n\n" + prompts.dispute_section(disputes, handed_disputes, "builder" if inherited else "fixer")
                 + prompts.earlier_proofs(lp, disputes))
    if listed_rows or handed_disputes or inherited:     # none left is said too: a resumed call keeps its own
        listed = lp.round_dir / "earlier.json"
        listed.parent.mkdir(parents=True, exist_ok=True)
        listed.write_text(json.dumps((listed_rows or earlier) + handed_disputes))
    validation = getattr(lp, "validation", identity if lp.state.get("review_pr") else {})
    # A hand-built stand-in for the loop (as in test_v4c) carries no commands; the real
    # Loop always does, and only then are markers attributed to their commands.
    cmds = getattr(lp, "cmds", None)
    passed, total = prompts.done_when_counts(dw_log, cmds)
    if lp.scratch:
        heading = f"## Done-when output (run by the loop; {passed} of {total} commands exited 0)"
    else:
        heading = (f"## Done-when output (run by the loop on commit "
                   f"{identity.get('head_sha', '')[:12]}; {passed} of {total} commands exited 0)")
    # before the merge or behind it, as `deliver._merges_ahead` decides on the change that passed
    later = getattr(lp, "once", ()) or (getattr(lp, "every", ()) if lp.state.get("review_pr")
                                        and not lp.state.get("own_pr") else ())
    deferred = ""
    if later:
        deferred = ("\n".join(f"runs after a passing review: {cmd}" for cmd in later)
                    + "\nThese run after a passing review; their absence here is by design "
                      "and is never a finding.")
    if deferred and gitcall.declared(lp.wt, "tests") in (*getattr(lp, "once", ()),
                                                         *getattr(lp, "every", ())):
        # On 24 and 25 Dec 2026 half the time reviewers' own test runs took went to tests the
        # project already had: 8 of 180 such goes were red, against 85 of 215 of their probes.
        deferred += ("\nak runs the project's own tests itself once you pass the change: run one "
                     "of them only where you expect it to fail.")
    flaky = ""
    if re.search(r"^flaky: ", dw_log or "", re.M):
        flaky = ("A `flaky:` record is ak's own rule, not a weakened check: a done-when command "
                 "that fails runs once more at once, and it passes if that re-run does.")
    lp.log(f"--- round {lp.rnd}: reviewer {lp.reviewer}")
    decided = prompts.decided_section(lp.run_dir / "task.md")

    def body_with(section):
        text = (f"{lp.body}\n\n{decided}{section}\n\n"
                + f"{heading}\n"
                + (f"{deferred}\n" if deferred else "")
                + (f"{flaky}\n" if flaky else "")
                + f"```\n{dw_log}\n```")
        if preface:
            text = f"{preface}\n\n{text}"
        return checks + text
    rbody = body_with(work)
    # a conversation that resumes holds the whole change already; one that cannot gets it too
    rbody_whole = body_with(f"{whole}\n\n{work}") if delta else rbody
    # A review cut off mid-turn is continued where it was, fallback model and all: the
    # attempt after a fallback wrote under `reviewer-<model>`, and asking `reviewer` for
    # it would start the review over in a directory beside the one holding its session.
    # A reviewer that took the review over writes in its own, so the attempt it continues
    # is only ever one it ran itself, never its predecessor's conversation.
    # The round is read off `dir`, which is what free_dir writes through.
    attempt = f"reviewer-{lp.reviewer}" if handed else turns.open_review(rd, skip=prior_set)[0]
    name = attempt or "reviewer"

    def meters():
        try:
            return staffing.collect_usage(lp.cfg)
        except config.Error as exc:
            lp.log(f"WARN could not read the meters: {exc}")
            return {}       # meters nobody could read withhold no reviewer from a dead review

    def ready_reviewers(writers=None, marks=None, log=lp.log):
        """The run's marked reviewers with room now, in pick order beside everyone who
        wrote part of the head (`reviewer_order`). Those that already failed this round
        are skipped before any rule reads the list.
        `writers` narrow the pick as `ready_order`'s do; `log`, None for a check that gives
        nobody the role, hears why each is left out."""
        failed = lp.state["review_pending"].get("failed", [])
        if marks is None:
            marks = staffing.run_reviewers(lp.cfg, lp.state)
        ready = staffing.ready_order(lp.cfg, meters(), marks, log,
                                     role="reviewer", repo=lp.state.get("repo"), writers=writers,
                                     skip=failed, quiet=log is None)
        return staffing.reviewer_order(lp.cfg, staffing.head_writers(lp.state), ready)

    def independent(names):
        """Of `names`, those that wrote no part of the head under review (`head_writers`)."""
        writers = staffing.head_writers(lp.state)
        return [n for n in names if not any(staffing.same_model(lp.cfg, wrote, n) for wrote in writers)]

    replaced = False

    def replace_reviewer(reviewer):
        """Put `reviewer` in place of the current one, saved with the handover marked."""
        nonlocal replaced
        replaced = True
        staffing.replace_reviewer(lp.state, reviewer, cfg=lp.cfg)
        lp.reviewer, lp.review_sid = lp.state["reviewer"], lp.state["review_session"]
        lp.save()
        return f"reviewer-{lp.reviewer}"

    # read as the review is entered, before the writer gives way below: a round begun on the
    # reviewer the launch named begins as on main, and one a handover picked in its place not
    pinned = (lp.state.get("launch_opts") or {}).get("--review")
    named = lp.reviewer == pinned
    if not independent([lp.reviewer]):
        # The pick can rank a writer ahead of a reviewer running low.
        ready = ready_reviewers()
        if lp.reviewer in ready:
            ready = ready[:ready.index(lp.reviewer)]
        if offered := independent(ready):
            lp.log(f"reviewer {offered[0]} has room: {lp.reviewer} does not review its own work")
            name = replace_reviewer(offered[0])

    writers = staffing.review_writers(lp.state)
    offered = None
    if not named and any(staffing.pair_tier(lp.cfg, wrote, lp.reviewer) for wrote in writers):
        # A review begins, and is entered again, as a fallback picks: one of a writer's lab
        # gives way while a marked reviewer of another can run here with usage left.  One
        # entered again loses nothing it handed in: its `turns` hand their records to whichever
        # reviewer takes its next turn, and one put in place starts a conversation of its own.
        # So a reviewer of another lab that got usage back during the checks its resume ran
        # after its pick (`resume_models`) takes it, as the owner chose on 4 Dec 2026 ("Close
        # it (Recommended)"), and one whose record was begun before `turns` were kept, given
        # them as it is entered, does too, as the owner chose on 6 Dec 2026 ("Close them too").
        # Only a reviewer of a writer's lab is left out beside them, so only then are the
        # meters read.  The pick beside them names one of another lab first wherever one has
        # room (`ready_order`), and that one takes the review whether its reviewer has room or
        # not: one spent meanwhile, or left out as pay-as-you-go, would only run a turn before
        # the fallback picks the same.  A top-up of another lab's reviewer ahead of its reset
        # goes unseen until its harness's next usage probe (`usage`'s `probe_every`), as the
        # owner chose on 1 Dec 2026 ("Leave it").
        offered = ready_reviewers(writers, log=None)
        if offered and not any(staffing.pair_tier(lp.cfg, wrote, offered[0]) for wrote in writers):
            lp.log(f"reviewer {offered[0]} reviews this round: the pick left out {lp.reviewer}")
            name = replace_reviewer(offered[0])

    # Only a new decision on a dispute gets this preference. Keep the ordinary pick's
    # lab and usage exclusions, even when they leave only the previous reviewer.
    # A harness default leaves the model that issued the verdict unknown.
    # Kept until the next verdict replaces or drops it, so a retry of a run stopped mid-review still knows who raised them.
    findings_by = lp.state.get("findings_by")     # an earlier attempt's too (`prompts.inherited_findings`)
    if (record and not pending and not attempt and not pinned and disputes.disputes
            and config.model_id(findings_by)
            and findings_by == staffing.model_identity(config.model(lp.cfg, lp.reviewer))):
        # Don't probe every harness if no other marked model could take the work.
        marks = offered if offered is not None else staffing.run_reviewers(lp.cfg, lp.state)
        if marks is None:
            marks = config.reviewers(lp.cfg)
        others = [n for n in independent(marks) if not staffing.same_model(lp.cfg, lp.reviewer, n)]
        if others and offered is None:
            offered = ready_reviewers(writers, marks, log=None)
        if reviewer := next((n for n in offered or () if n in others), None):
            lp.log(f"reviewer {reviewer} takes the dispute over {lp.reviewer}'s findings")
            name = replace_reviewer(reviewer)

    def fall_back(reason, out, allow_self=True, ending=turns.Exhausted):
        """The path a dry, twice-silent or twice-transient reviewer takes: next one, else Exhausted.

        The next one is read afresh from the run's marked reviewers and the meters as they
        read now, so a reviewer passed over while its meter was spent is picked once it has
        refilled; those that already failed this round are skipped before any rule reads the
        list (`ready_order`).  It is picked beside the run's writers (`review_writers`): while
        another marked reviewer of another lab than theirs that has not failed this round can
        run here with usage left, none of a writer's lab is."""
        failed = lp.state["review_pending"].setdefault("failed", [])
        if lp.reviewer not in failed:
            failed.append(lp.reviewer)
        offered = ready_reviewers(staffing.review_writers(lp.state))
        if not allow_self:
            # A flake waits unless another model can review: only a reviewer that cannot
            # come back settles for the executor's own model.
            offered = independent(offered)
        own = lp.state.get("own_orchestrator") if lp.state.get("own_pr") else None
        exec_for_rule = own or lp.executor
        if not offered:
            raise ending(f"reviewer {lp.reviewer} {reason} and no eligible reviewer is left "
                            f"to review; waiting for review. See {out}*/stderr.log")
        out_name = replace_reviewer(offered[0])
        transitions.review_providers(lp.cfg, exec_for_rule, lp.reviewer)
        lp.log(f"WARN reviewer fell back to {lp.reviewer}")
        return out_name
    quick = None
    if ok is not False and at and identity == validation and (named := round_tests.chosen(lp)):
        if history.check_passed(Path(lp.run_dir).name, "chosen", at, command=named[0]):
            lp.log(f"chosen tests: already passed on {at[:12]}; not running again")
        else:
            # A resumed review can see newer prices even when it reuses this check.
            lp.state["chosen_times"] = {at: getattr(named[1], "timed", None)}
            lp.save()
            quick = _QuickTests(lp, named, at)
            quick.yield_cpu()
            checks_stack.callback(quick.close)
            join = checks_stack.enter_context(beside_review.check(
                "chosen", quick.run, run_id=Path(lp.run_dir).name, cancel=quick.cancel))()

    proof = start_check() if start_check and (lp.scratch or identity == validation) else None
    ask = False     # whether the answer just read gave no verdict: the next call asks once more
    # The open attempt is read once, before free_dir creates the next directory: a reviewer
    # just put in place, a fallback in this loop, or any turn predating this review (`prior`
    # or `since`) is never a host-ended turn of this review.
    latest = None if replaced else turns.latest_turn(rd, name)
    if latest is None or latest.name in prior_set or str(latest) == since:
        turn_kind, turn_sid = None, None
    else:
        turn_kind, turn_sid = turns.open_turn(rd, name)
    while True:
        if not lp.executor and not lp.state.get("review_pr"):
            raise config.Error("task review requires a recorded executor")
        exec_provider, review_provider = transitions.review_providers(lp.cfg, lp.executor, lp.reviewer)
        out = turns.free_dir(lp, name)
        body = rbody if lp.review_sid else rbody_whole
        asked_body, note = body, None
        # a conversation that cannot resume after all starts fresh on the whole change
        resume = {"fresh_body": rbody_whole, "carry_records": True,
                  "previous": turns.latest_hand_in(rd, review_turns)}
        if ask:
            asked_body, ask = turns.NO_VERDICT_ASK, False
        elif turn_kind == "resume":
            asked_body = turns.host_ended_prompt(lp.state)
            lp.review_sid = turn_sid
            note = {"at": time.time(), "role": "reviewer", "restarted": False}
            lp.state["resume_notice"] = note
            resume["resume_note"] = note
        elif turn_kind == "fresh":
            asked_body = rbody_whole
            lp.review_sid = None
            note = {"at": time.time(), "role": "reviewer", "restarted": True}
            lp.state["resume_notice"] = note
        review_turns.append(str(out.relative_to(rd)))
        config.record_role(lp.cfg, lp.state, "reviewer", lp.reviewer)
        lp.save()
        turn_kind, turn_sid = None, None
        why, ending = "died on API/transport errors", turns.Exhausted
        model = lp.reviewer     # a fallback below moves on from it before its tokens are read
        reviewed = config.model(lp.cfg, model)
        review_harness, review_model = reviewed["harness"], reviewed["model"]

        def handover(detail, out=out):
            try:
                return fall_back(detail, out, allow_self=False)
            except turns.Exhausted:
                return None
        try:
            code, text, lp.review_sid, dead = turns.call_retrying(lp.cfg, lp.reviewer, asked_body,
                                                            lp.wt, out, lp.role("reviewer"),
                                                            lp.review_sid, lp.log,
                                                            lp.turn_limit,
                                                            handover=handover, findings=listed,
                                                            base=lp.state.get("target_sha") or lp.upstream,
                                                            rules_at=None if lp.scratch else lp.base_sha,
                                                            where=getattr(lp, "where", lambda _checkout: ""), **resume)
        except worker.LoginExpired as expired:
            lp.review_sid = expired.session or lp.review_sid
            lp.save()           # the parked conversation is in run.json before the run parks
            raise
        except turns.Killed as killed:
            lp.review_sid = killed.session or lp.review_sid
            lp.save()           # the killed conversation is in run.json before the run parks
            raise
        except turns.CannotRun as broken:
            page_cannot_run(lp, model, broken.detail)
            # The fallback road, as for a spent window; with no reviewer left, the run is blocked
            # on the harness's own line rather than waiting for a meter it is not short of.
            try:
                name = fall_back(broken.detail, out)
            except turns.Exhausted:
                raise broken from None
            continue
        except turns.TransientHandover as handed:
            # fall_back already moved the role inside the callback; the next one reviews
            # in a fresh out dir on a fresh session.
            name = handed.new
            continue
        except turns.RanDry as dry:
            # A spent window is the other way a reviewer stops without judging the diff, so it
            # takes the same road out: the next marked reviewer, read as the meters stand now.
            dry.remember(lp.state)
            code, text, lp.review_sid, dead, why = dry.code, dry.text, dry.session, True, dry.detail
            ending = dry.ending
        finally:
            transitions.history_role_tokens(lp.state.get("run_id"), "reviewer", out, lp.log, lp.cfg, model)
        if code != 0:
            lp.log(f"WARN reviewer {turns.killed_word(code) or f'exited {code}'}; "
                   f"see {out / 'stderr.log'}")
        review_dir = prompts.written_answer(out, text).parent
        submitted = hand_in.read(review_dir / hand_in.FILE) or hand_in.Review([])
        if dead:
            prompts.record_findings(lp, review_dir, submitted)
            lp.save()
            name = fall_back(why, out, ending=ending)
            continue
        if submitted.done and all(hand_in.answer(row, submitted.records) for row in disputed):
            break
        # A missing verdict is a reviewer that has not answered, never an answer: ask the
        # same session once more, same round, no backoff, through the same call as the
        # review itself, so a window spent on the ask is a spent window and waits for its
        # refill. A second silence means the reviewer is gone: no round is recorded,
        # same as a dead reviewer.
        if asked_body == turns.NO_VERDICT_ASK:
            prompts.record_findings(lp, review_dir, submitted)
            lp.save()
            name = fall_back("gave no verdict twice", out)
            continue
        lp.log(f"reviewer {lp.reviewer} gave no verdict; asking once more")
        ask = True

    def moved():
        """Whether the checkout no longer holds the commit verified and reviewed, clean."""
        return not lp.scratch and (
            identity != validation or gitcall.commit_identity(lp.wt) != identity
            or (not lp.state.get("review_pr") and gitcall.git_out(lp.wt, "diff", "--quiet", "HEAD")[0] != 0))
    checkout_changed = moved()
    if proof is not None:
        # Join before saving any verdict: a death while waiting must resume the proof too.
        with check_activity.joining(lp.run_dir):
            why = proof()
        checkout_changed = checkout_changed or moved()
        if not checkout_changed:
            record_base_proof(lp, why, base=proof_commits[0], head=proof_commits[1])
    upheld = []
    for row in disputed:
        if hand_in.answer(row, submitted.records)["kind"] == "uphold":
            # A different failure on this commit cannot establish a new blocking proof.
            if "proven_exit" in row:
                row = dict(row)
                row["evidence"] = {"run": row["evidence"]["run"], "returncode": row.pop("proven_exit")}
            upheld.append(row)
    replayed += prompts.replay_findings(lp, upheld, at, start=len(replayed) + len(tried) + 1)
    submitted = prompts.weigh_review(lp, submitted, identity.get("head_sha"), since=delta, replayed=replayed)
    verdict = submitted.verdict
    overridden = None       # why the loop failed what the reviewer passed, for the hand-back
    overridden_log = None
    if code != 0 and verdict == "PASS":
        verdict = "FAIL"
        overridden = f"the reviewer said PASS but {turns.killed_word(code) or f'exited {code}'}"
        lp.log(f"WARN {overridden}; overriding to FAIL")
    if ok is False and verdict == "PASS":
        verdict = "FAIL"
        # the check that failed, by name: the reviewer's text says PASS, and it is what is read
        checks = [line for line in (dw_log or "").splitlines() if prompts.LOOP_NOTE.match(line)]
        overridden = "; ".join(["the reviewer said PASS while done-when is failing", *checks])
        lp.log(f"WARN {overridden}; overriding to FAIL")
    checkout_changed = checkout_changed or moved()
    # ak stands behind the PASS here, before joining tests that may still turn it: the
    # moment kept with the review, of a reviewer that exited 0 on checks that did not fail, on
    # the commit it was given, verified and still in the checkout, clean even where a PR's
    # verdict lets tracked edits by (`restore_review_checkout` puts them back).  The files and
    # the index are read against that commit before HEAD is, so a HEAD moved meanwhile is seen.
    approved_at = None
    if verdict == "PASS" and not checkout_changed and at and at == identity.get("head_sha"):
        try:
            if (gitcall.git_out(lp.wt, "diff", "--quiet", at)[0] == 0
                    and gitcall.git_out(lp.wt, "diff", "--cached", "--quiet", at)[0] == 0
                    and gitcall.git(lp.wt, "rev-parse", "HEAD") == at):
                approved_at = time.time()
        except config.Error:
            pass    # a git that cannot answer leaves the approval unknown, the verdict as it was
    # and with the run at once: those tests may run long, and a run stopped meanwhile writes no review
    if approved_at is not None:
        from . import deliver
        deliver.prioritize(lp)
        history.approved(lp.state.get("run_id"), approved_at, at, log=lp.log)
    if verdict == "PASS" and not checkout_changed:
        failed_log = None
        if lp.state.get("review_pr") and not lp.state.get("own_pr") and getattr(lp, "cmds", None):
            # Another author's PR has no landing line; its whole suite runs only behind a PASS.
            # The owner kept it so, 26 Nov 2026, asked whether it should be the chosen tests and
            # a landing line instead, as approved on 22 Nov: "Keep as built" (about 10 such pull
            # requests in two weeks, and the owner's yes merges at once).
            ok, dw_log = verify_work(lp)
            lp.log(f"tests ({', '.join(lp.cmds)}): {'passed' if ok else 'FAILED'}")
            restore_review_checkout(lp, "tests")
            if not ok:
                failed_log = dw_log
        elif quick:
            quick.promote()
            own = None
            if not _integrating():
                own = checks_stack.enter_context(beside_review.check(
                    "own", lambda: _checks_on_target(lp, quick), run_id=Path(lp.run_dir).name,
                    cancel=quick.cancel))()
            with check_activity.joining(lp.run_dir):
                passed, more = join()
                with suppress(config.Error, OSError):    # they run once it is rebased, as they did
                    lp.beside = own(discard=passed is False) if own else None
            dw_log = f"{dw_log}\n\n{more}"
            (lp.round_dir / "donewhen.log").write_text(dw_log)
            if lp.state.get("review_pr"):
                restore_review_checkout(lp, "tests")
            if passed is False:
                failed_log = more
        if failed_log is not None:
            verdict = "FAIL"
            overridden = ("the reviewer said PASS but the project's tests failed: "
                          + prompts.first_failure(failed_log))
            overridden_log = str(lp.round_dir / "donewhen.log")
            lp.log(f"WARN {overridden}; overriding to FAIL")
        checkout_changed = moved()      # weighed again once they are chosen, and once they end
    elif quick:
        join(discard=True)
        if quick.reds and not checkout_changed:
            path = lp.round_dir / "chosen.log"
            path.write_text("\n\n".join(quick.reds[i] for i in sorted(quick.reds)))
            overridden_log = str(path)
    target_red = quick.target_red if quick and not checkout_changed else None
    if checkout_changed:
        verdict = "FAIL"
        overridden = "the checkout changed after verification"
        overridden_log = None
        lp.log(f"WARN {overridden}; overriding to FAIL")
    prompts.record_findings(lp, review_dir, submitted, verdict)
    unproven = {**(lp.state.get("unproven") or {}), **submitted.unproven}       # of every round
    lp.state["unproven"] = unproven = {defect: items for defect, items in unproven.items() if items}
    lp.state["notes"] = list(dict.fromkeys([*sum(unproven.values(), []), *submitted.notes]))
    # kept whatever the verdict, every round's; each defect once, as the last review to hand it
    # in put it: its text and command take the earlier one's place, proven on the head nearest
    # to what merges
    known = lp.state.get("followup_defects") or {}
    kept = {known.get(item, item): item for item in lp.state.get("followups") or []}
    kept.update({defect: item for item, defect in submitted.followup_defects.items()})
    lp.state["followups"] = list(kept.values())
    for key, found in (("followup_checks", submitted.followup_checks),
                       ("followup_defects", submitted.followup_defects)):
        held = {**(lp.state.get(key) or {}), **found}
        lp.state[key] = {item: held[item] for item in lp.state["followups"] if item in held}
    if verdict == "PASS":
        prompts.record_flakes(lp.state, dw_log)
        # A landing re-review with a pending suite keeps the task's probe base.
        if not getattr(lp, "once", ()) or (record and not lp.state.get("landing")):
            passed_head = validation.get("head_sha")
    passed = {"passed_head_sha": passed_head} if passed_head else {}
    if record:
        transitions.record_round(lp, {
            "round": lp.rnd, "verdict": verdict, "done_when": ok,
            "finding_count": len(submitted.faults),
            "files": dict(Counter(path for path, *_ in submitted.faults)),
            "summary": summary.strip(), **validation, **passed,
            **({"target_red": target_red} if target_red else {})})
    else:
        # no round of its own, but the last review after round `rnd`: `extra_round` counts it
        lp.state["landing_review"] = {"round": lp.rnd, "finding_count": len(submitted.faults)}
    lp.log(f"round {lp.rnd} verdict: {verdict}")
    lp.state["verdict"] = verdict
    if verdict == "FAIL":
        # A fixer clears the review and a handover can change who holds the role.
        lp.state["findings_by"] = staffing.model_identity(reviewed)
    else:
        lp.state.pop("findings_by", None)
    reviewed_head = _reviewed_head(lp, None if checkout_changed else validation.get("head_sha"))
    lp.state["review"] = {"executor": lp.executor, "executor_provider": exec_provider,
                          "reviewer": lp.reviewer, "reviewer_provider": review_provider,
                          "returncode": code, "verdict": verdict, "done_when": ok,
                          **validation, **passed, **reviewed_head,
                          **({"risk": submitted.risk} if submitted.risk else {}),
                          **({"overridden": overridden} if overridden else {}),
                          **({"overridden_log": overridden_log} if overridden_log else {}),
                          **({"target_red": target_red} if target_red else {})}
    # Until the verdict is saved, a resumed reviewer still needs the disputes.
    for row in questions:
        answer = hand_in.answer(row.get("finding", row), submitted.records)
        row["outcome"] = "conceded" if answer["kind"] == "concede" else "upheld"
        if row["outcome"] == "conceded":
            row["conceded"] = answer["why"]
            conceded = lp.state.setdefault("disputes", [])
            text_dispute = "Conceded: " + hand_in.item_text(row)
            if text_dispute not in conceded:
                conceded.append(text_dispute)
        elif row["kind"] == "dispute":      # for good: no later fixer disputes by it again (`hand_in.checked`)
            lp.state.setdefault("turned_down", []).append(hand_in.objection(row["finding"], row["evidence"]))
    lp.state.pop("dispute_files", None)
    lp.state.pop("review_pending", None)
    transitions.drop_error_retry(lp.state, episode=True)
    fixed_from = lp.state.get("reviewed_sha") if lp.rnd > 1 else None     # round 1 judges a build, not a fix
    if validation.get("head_sha"):
        lp.state["delta_from"] = at     # every review, recorded or not
        # the same commit, kept through an integration that takes `delta_from`: the fix the
        # next review's findings are placed against (`prompts.inside_fix`)
        lp.state["reviewed_sha"] = at
    lp.save()
    own = hand_in.Review([row for row in submitted.records if not row.get("replayed")])   # ak's replays are no reviewer's catch
    history.record_review(lp.state.get("run_id"), str(review_dir.resolve()),
                          harness=review_harness, model=review_model,
                          blocking=len(own.faults), followup=len(own.preexisting),
                          note=len(own.notes), round=lp.rnd, verdict=verdict,
                          effort=config.role_effort(reviewed, "reviewer"),
                          approved_at=approved_at, reviewed_head_sha=at,
                          records=[{**row, "inside_fix": prompts.inside_fix(
                              lp, row, fixed_from, identity.get("head_sha"))}
                              for row in submitted.records + disputes.disputes], log=lp.log)
    return verdict


def hand_to_writer(lp):
    """A seat's PR that passed its first review had no fixer yet: what landing finds is its
    writer's to fix, as a finding is, and the re-review is picked against them."""
    if lp.state.get("own_pr"):
        lp.executor = lp.executor or lp.state["own_orchestrator"]


def landing_fixer(lp, text, name):
    """Give any landing fixer the line's red output and remember its completed turn."""
    wait = lp.state.get("waiting_on") or {}
    failure = wait.get("fix")
    if failure and name != "final-fixer":
        # An unrelated conflict or light check must not hide the lander's failure.
        output = Path(failure["log"]).read_text(errors="replace")
        text += (f"\n\n## The final check failed. Fix the root cause as well.\n```\n"
                 f"{prompts.failing_blocks(output, lp.run_dir)}\n```")
    text += prompts.excused(failure or {}) + round_tests.repair_observations(lp)
    with gitcall.moving_head():
        summary = execute(lp, "fixer", text, name)
    pin_checkout(lp)
    if failure:
        # Save the actual fixer with its summary before a check or review can stop.
        lp.state["waiting_on"]["fixed"] = True
        if pending := lp.state.get("review_pending"):   # none in a round after the review it was for
            pending["summary"] = summary
        lp.save()
    return summary


@contextmanager
def released_gate_turn():
    """Let this thread's held gate turn go while slow work runs.

    A rebase conflict, a failing check and a re-review all end in a fixer or a reviewer,
    and a model turn held through them lands nothing for the runs queued behind.  The
    check takes a fresh turn after the fix.
    """
    from . import gate  # here, not at the top: it reaches run
    gate.release_turn()
    yield


def resume_review(lp, verified=None):
    pending = lp.state["review_pending"]
    identity = {} if lp.scratch else gitcall.commit_identity(lp.wt)
    pending.update(identity)
    lp.save()
    allowed = transitions.allowed_rounds(lp)
    if (pending["round"] > allowed and not run_record.review_off(lp.state)
            and not transitions.extra_round(lp.state, pending["round"])):
        work = f"for commit {identity['head_sha']} (tree {identity['tree_sha']}) " if identity else ""
        # a larger budget is only for asking up to what the change has left: past it the next
        # step is the orchestrator's, and naming a `--rounds` that is refused would send it nowhere
        onward = (f"resume with ak run resume {lp.run_dir.name} --rounds {pending['round']}"
                  if pending["round"] <= transitions.lineage_cap(lp.state, lp.run_dir)
                  else "split or redesign the task")
        reason = (f"{pending.get('reason', 'unfinished review')}; done-when and review are pending "
                  f"{work}at round {pending['round']}, but the round budget ({allowed}) is spent; "
                  f"{onward}")
        note(lp, reason, failed=True)
        raise turns.Exhausted(reason)
    lp.rnd = pending["round"]
    lp.round_dir.mkdir(parents=True, exist_ok=True)
    if verified is None:
        ok, dw_log = verify_work(lp)
    else:
        ok, dw_log = verified
        if lp.scratch:
            lp.validation = {}
        (lp.round_dir / "donewhen.log").write_text(dw_log)
    # recorded, never judged: what preceded this round ran in another process, so whether a
    # fixer turn came before it is not known here -- but the next round has to be able to
    # compare against it
    same_failure(lp, ok, dw_log, compare=False)
    first_review_ceiling(lp)
    return review(lp, pending["summary"], ok, dw_log,
                  pending.get("reason", "Resume the unfinished review."),
                  park="since" not in pending,
                  **({"record": False} if pending.get("record") is False else {}))


def rounds(lp):
    """Executor -> done-when -> reviewer, until PASS or the round budget is spent.

    A recorded PASS on the verified commit can skip straight to delivery.
    An unfinished review resumes on the saved work without spending another executor turn.
    """
    transitions.leaves_line(lp.state, lp.cfg)
    transitions.invalidate_saved_pass(lp.state, lp.cfg, lp.log)
    lp.rounds = lp.state["rounds"]
    lp.save()
    pending = lp.state.get("review_pending")
    if ((lp.state.get("waiting_on") or {}).get("line")
            and (lp.state.get("verdict") == "PASS" or (pending or {}).get("record") is False)):
        return     # the lander's verdict resumes delivery; a round begun on its re-review goes on
    if (pending and "record" not in pending and pending.get("round") == lp.rnd + 1
            and pending.get("reason", "").startswith("Re-review after the ")):
        # Older landing receipts reserved the next round before record=False existed.
        pending.update(round=lp.rnd, record=False)
        lp.save()
    if pending and pending.get("record") is False:
        # A landing gate may be waiting on a changed target, not another task
        # round. Bring that target in before verifying or reviewing the fixes.
        if not integrate(lp, lp.upstream) and lp.state.get("merge_failed"):
            # An unreachable target needs the tick's error retry, not a task verdict.
            raise config.Error(lp.state["merge_note"])
        return
    if transitions.review_pass(lp.state, lp.cfg) and not current_review(lp):
        # A changed checkout needs a task review, not landing's target integration on resume.
        entries = lp.state["round_summaries"]
        lp.state.update(verdict=None, review=None,
                        review_pending={"round": lp.rnd + 1,
                                        "summary": entries[-1]["summary"] if entries else "",
                                        "reason": "The saved reviewed commit changed; "
                                                  "verify the current checkout.",
                                        "passed_head_sha": passed_review_head(lp.state)})
        lp.save()
    if current_review(lp):
        lp.log(f"already passed at round {lp.rnd}/{lp.rounds}; going straight to the merge")
        return
    pending = lp.state.get("review_pending")
    if pending:
        # a review finished on a resume is the round's verdict
        if resume_review(lp) == "PASS":
            return
    while transitions.round_allowed(lp):
        lp.rnd += 1
        cut = continuation(lp)
        continued = lp.state.get("continued")
        if cut is None and lp.rnd > 1 and continued and lp.state.get("back_round") != lp.rnd:
            # The owner, 1 Dec 2026: "I want the following main models, but if out of usage, then
            # continue with the following model/s"; 3 Dec 2026: "when the main model comes back,
            # then the system should switch automatically back from the fallback model";
            # 7 Dec 2026, asked whether to drop this after four designs failed review:
            # "Retry all three".  A fix round about to begin parks as a run out of usage parks, so
            # nobody is told, and the tick's pass over parked runs (`watch.resume_exhausted`), the
            # one pick of a parked run's marks, resumes it on those its roles left where one can
            # run, else as it ran; the park's write takes the round, so whichever it is builds it.
            raise turns.QuotaDry("; ".join(f"{role} wait to go back to {', '.join(marks)}"
                                           for role, marks in continued.items()),
                                 back_round=lp.rnd)
        if cut in ("reviewer", "done-when"):
            # The worker already answered. A done-when that was cut off runs again;
            # a review that was the open step is continued, not preceded by another
            # executor turn.
            source = turns.saved_worker_answer(lp.round_dir)
            summary = worker_result(lp, turns.read_answer(source) or "", source.parent) if source else ""
            settled = settled_gate(lp) if cut == "reviewer" else None
            if settled is None:
                if cut == "done-when":
                    lp.log(f"--- round {lp.rnd}/{lp.rounds}: continuing done-when")
                ok, dw_log = verify_work(lp)
                lp.log(f"done-when: {'all passed' if ok else 'FAILED'}")
            else:
                ok, dw_log = settled
                lp.log(f"--- round {lp.rnd}/{lp.rounds}: continuing the review")
            if cut != "reviewer" and not ok:
                lp.log(f"--- round {lp.rnd}: fixer {lp.executor} (done-when failed)")
                fix = (f"{lp.context}\n\n## The done-when commands failed. "
                       f"Fix the root cause.\n```\n{dw_log}\n```")
                summary = (f"{summary}\n\n### After done-when fix\n"
                           f"{execute(lp, 'fixer', fix, 'fixer')}")
                ok, dw_log = verify_work(lp)
                lp.log(f"done-when after fix: {'all passed' if ok else 'still FAILING'}")
        else:
            worker_name = turns.open_worker(lp.round_dir)[0] if cut == "worker" else None
            # The round's own turn is `executor`, or `executor-<model>` once handed over
            # (`staffing.hand_executor`); any other open worker answers a failed done-when.
            if worker_name and not worker_name.startswith("executor"):
                lp.log(f"--- round {lp.rnd}/{lp.rounds}: continuing {worker_name}")
                log_path = lp.round_dir / "donewhen.log"
                dw = log_path.read_text(errors="replace") if log_path.is_file() else ""
                summary = execute(
                    lp, "fixer",
                    f"{lp.context}\n\n## The done-when commands failed. Fix the root cause.\n```\n{dw}\n```",
                    worker_name)
            else:
                name = worker_name or "executor"
                lp.log(f"--- round {lp.rnd}/{lp.rounds}: executor {lp.executor}")
                if lp.rnd == 1:
                    inherited = prompts.inherited_section(prompts.inherited_findings(lp))
                    summary = execute(lp, "executor", lp.context + inherited, name)
                    # A change past the ceiling is refused now, before its checks and their fixer.
                    first_review_ceiling(lp, record=False)
                else:
                    fixer_body = (f"{lp.context}\n\n{prompts.overridden_section(lp.state, with_log=True)}"
                                  f"## Reviewer findings to fix\n"
                                  f"{prompts.without_followups(lp.findings)}")
                    summary = execute(lp, "fixer", fixer_body, name)
            ok, dw_log = verify_work(lp)
            lp.log(f"done-when: {'all passed' if ok else 'FAILED'}")
            if not ok:
                lp.log(f"--- round {lp.rnd}: fixer {lp.executor} (done-when failed)")
                fix = (f"{lp.context}\n\n## The done-when commands failed. "
                       f"Fix the root cause.\n```\n{dw_log}\n```")
                summary = f"{summary}\n\n### After done-when fix\n{execute(lp, 'fixer', fix, 'fixer')}"
                ok, dw_log = verify_work(lp)
                lp.log(f"done-when after fix: {'all passed' if ok else 'still FAILING'}")
        same_failure(lp, ok, dw_log)
        first_review_ceiling(lp)
        if review(lp, summary, ok, dw_log, "Re-review after fixes." if lp.rnd > 1 else "",
                  park=cut != "reviewer") == "PASS":
            return


def first_review_due(lp):
    """Whether the change still waits for the first review, the one review its size is counted
    for (`first_review_ceiling`)."""
    return not (lp.scratch or lp.state.get("review_pr")
                or transitions.change_reviewed(change=transitions.change_of(lp.state)))


def first_review_ceiling(lp, record=True):
    """A task's change gets its first review only up to `executor_lines` added lines
    (`transitions.first_review_refusal`): past it the run ends blocked with `split it`
    before the reviewer reads a line, and the branch it keeps holds the work for the pieces.
    Only the change's first review, a resumed one too: once a review of it, in this run or in
    one launched `from:` its branch, handed in a verdict, a later one reviews whatever the fix
    left.  A scratch run has no diff to count.  A first review that goes ahead records the lines
    it reads in the run's history row, whatever the run's ending, so the ceiling can be weighed
    against how often changes of each size end merged."""
    if not first_review_due(lp):
        return
    gitcall.commit_leftovers(lp.wt, lp.log, lp.artifacts, lp.state)
    follow_target(lp)
    lines = transitions.diff_lines(lp.wt, lp.base_sha, "HEAD", added_only=True)
    carried = transitions.carried_lines(lp.wt, lp.base_sha, "HEAD")
    why = transitions.first_review_refusal(f"The change on {lp.state.get('branch') or 'its branch'}",
                                           lines, run_record.policy_of(lp.state)["executor_lines"], carried)
    if why:
        raise turns.Blocked(why, f"## Blocked\n\n{why}")
    if record and not run_record.review_off(lp.state):
        history.first_review(lp.state.get("run_id"), lines - carried, log=lp.log)


def fix_after_failed_review(lp, upstream, how):
    """A review failed after the merge-time rebase or a final-check fix, with rounds to spend.

    One fixer round carries its findings like any failed review -- all of them, exactly
    as the round loop hands them over -- then done-when runs and the reviewer judges
    again, until a review passes or the round budget is spent.  True when the merge may
    go on; False at the budget, and only then does the caller record why nothing merged:
    the loop never ends a run FAIL with rounds unspent.

    The whole review is carried even when its findings are prose rather than a list, or
    none at all; a done-when that failed it comes with its output, so a PASS the gate
    overrode is fixed on what the gate said.
    """
    if run_record.review_off(lp.state):
        return False
    what = f"the {how} of {upstream}"
    while transitions.round_allowed(lp):
        fix = (f"{lp.context}\n\n{prompts.overridden_section(lp.state, with_log=True)}"
               f"## Reviewer findings to fix\n{prompts.without_followups(lp.findings)}")
        if (lp.state.get("review") or {}).get("done_when") is False:
            # the output the review was given, still in the round directory it ran in
            log_path = lp.round_dir / "donewhen.log"
            dw_log = log_path.read_text(errors="replace") if log_path.is_file() else ""
            fix += (f"\n\n## The done-when commands failed. Fix the root cause.\n```\n"
                    f"{dw_log}\n```")
        lp.rnd += 1
        lp.state["error"] = None
        hand_to_writer(lp)
        lp.log(f"--- round {lp.rnd}/{lp.rounds}: fixer {lp.executor} (findings after {what})")
        with gitcall.moving_head():
            summary = execute(lp, "fixer", fix, "executor")
        pin_checkout(lp)
        ok, dw_log = verify_work(lp)
        lp.log(f"done-when after the fix: {'all passed' if ok else 'FAILED'}")
        same_failure(lp, ok, dw_log)
        if review(lp, summary, ok, dw_log, f"Re-review after fixes for {what}.") == "PASS":
            return True
    return False


def conflict_added_only(wt, path):
    """Every diff3 conflict must have an empty base; never read or rewrite the worktree."""
    try:
        with tempfile.TemporaryDirectory(prefix="ak-conflict-") as work:
            stages = [Path(work) / str(n) for n in (1, 2, 3)]
            call = dict(cwd=wt, timeout=gitcall.local_cap(), stderr=subprocess.DEVNULL)
            for n, stage in enumerate(stages, 1):
                with stage.open("wb") as output:
                    if subprocess.run(["git", "show", f":{n}:{path}"], stdout=output, env=gitcall.call_env(),
                                      **call).returncode:
                        return 0
            # A source line resembling a marker must never stand in for git's separator.
            source = b"".join(stage.read_bytes() for stage in stages)
            size = 7
            while any(char * size in source for char in (b"<", b"|", b"=", b">")):
                size += 1
            merged = Path(work) / "merged"
            with merged.open("wb") as output:
                code = subprocess.run(["git", "merge-file", "-p", "--diff3",
                                       f"--marker-size={size}", "-L", "ours", "-L", "base",
                                       "-L", "theirs", str(stages[1]), str(stages[0]),
                                       str(stages[2])], stdout=output, env=gitcall.call_env(), **call).returncode
            bases = re.findall(re.escape(b"|" * size + b" base") + rb"\r?\n(.*?)"
                               + re.escape(b"=" * size) + rb"\r?\n", merged.read_bytes(), re.S)
            return int(0 < code < 128 and bool(bases) and not any(bases))
    except (OSError, subprocess.TimeoutExpired):
        return 0


def resolve_conflicts(lp, upstream, out, how, tip=None, *, recheck=True):
    """Hand a conflicted rebase or merge back to the executor, then re-test and re-review it.

    True once the branch carries the pinned `tip` and still passes.  False parks the run
    `waiting` with the reason: a conflict is the world moving, never a verdict on work
    that passed review, so a conflict fixer round spends no task round and never ends the
    run FAIL however the round budget stands.  Up to `CONFLICT_ROUNDS` of them work one
    conflicted rebase or merge, the unfinished ones on the same stopped `git`, and the
    re-review that fails is a failed review like any other -- a fixer round on its
    findings, within the round budget it may spend, and once that is spent a review FAIL
    handed back with them, never a wait that could only end in the same one.

    `upstream` names the branch for messages; every check uses `tip`, never the moving name
    again.  A re-test that fails on the target's tip but passes on the last reviewed
    head's target base parks `waiting`, spending no round.  An unchanged base needs
    only the tip probe. With `recheck` off, the current task round checks and reviews next.
    """
    tip = tip or upstream
    conflicts = [p for p in gitcall.git(lp.wt, "diff", "--name-only", "--diff-filter=U",
                                check=False).splitlines() if p]
    what = f"the {how} of {upstream}"
    lp.log(f"WARN {what} conflicted in {len(conflicts)} file(s)")
    finish_it = ("`git commit` to finish the merge" if how == "merge"
                 else "`git rebase --continue` until the rebase is finished")
    text = (f"{lp.context}\n\n## Resolve the {how} conflict\n"
            f"`git {how} {upstream}` is in progress in {lp.wt} and has stopped on conflicts. "
            f"Resolve every one keeping both sides' intent -- never drop the other side's work -- "
            f"then `git add` the files and {finish_it}. "
            f"Re-run the done-when commands afterwards.\n\n### Conflicted files\n"
            + "\n".join(f"- {p}" for p in conflicts)
            + f"\n\n```\n{turns.cut(out, lp.run_dir, f'{how}-conflict')}\n```")
    summary, landed = "", False
    seen = set()
    with history.conflicts(lp.state["run_id"], how, upstream, tip, log=lp.log) as (record, ended):
        hand_to_writer(lp)
        for attempt in range(1, CONFLICT_ROUNDS + 1):
            # A later rebase commit can stop on new conflicts, including the same path again.
            stop = (gitcall.git(lp.wt, "rev-parse", "--verify", "--quiet", "REBASE_HEAD",
                                check=False) if how == "rebase" else None)
            files = []
            for entry in gitcall.git(lp.wt, "ls-files", "--unmerged", "-z", check=False).split("\0"):
                if entry:
                    path = entry.partition("\t")[2]
                    key = (stop, path)
                    if key not in seen:
                        files.append((path, conflict_added_only(lp.wt, path)))
                        seen.add(key)
            record(files)
            lp.log(f"--- merge: conflict round {attempt}/{CONFLICT_ROUNDS}: "
                   f"fixer {lp.executor} ({how} conflict)")
            if not gitcall.in_progress(lp.wt, how):
                raise config.Error(f"no {how} in progress at {lp.wt}")
            try:
                summary = landing_fixer(lp, text, f"{how}-fixer")
            except (turns.Dead, turns.Blocked, turns.Exhausted, turns.Killed, worker.LoginExpired) as exc:
                pending = lp.state.get("review_pending")
                if (recheck and pending
                        and isinstance(exc, (turns.Exhausted, turns.Killed, worker.LoginExpired))):
                    # A stopped conflict fixer retries landing even at the task round budget.
                    pending.update(round=lp.rnd, record=False)
                # whatever stops here, the retry starts from a clean tree: a rebase or merge
                # left in progress behind it would be a conflict round nobody asked for
                abort_integration(lp, how)
                raise
            if not gitcall.in_progress(lp.wt, how):
                landed = integrated(lp.wt, tip)
                break
            if attempt < CONFLICT_ROUNDS:
                lp.log(f"WARN the fixer did not finish {what}; another conflict round works it")
        ended.append(landed)
    if not landed:
        # only an unfinished rebase or merge is aborted, and only then is it said to be:
        # a fixer that finished the `git` but left the tip out is reported the same way
        abort_integration(lp, how)
        lp.save()
        return park_waiting(lp, f"the fixer did not finish {what}; it was aborted",
                            upstream, tip)
    set_base(lp, tip)
    if not recheck:
        return True
    # Keep the passed head for target probes; a provider wait also resumes as a
    # conflict round, outside the task budget.
    lp.state["review_pending"] = {**(lp.state.get("review_pending") or {}),
                                  "round": lp.rnd, "summary": summary,
                                  "reason": f"Re-review after {what}.", "record": False}
    lp.save()
    ok, dw_log = verify_work(lp)
    lp.log(f"done-when after the {how}: {'all passed' if ok else 'FAILED'}")
    said = "" if ok else target_fails(lp, upstream, dw_log)
    if said:
        return park_waiting(lp, f"{upstream} itself fails: {said}", upstream, tip)
    # as after the final check: the rounds' history is the rounds' to write, and a gate that
    # passed before the merge began leaves this one nothing to be the same as -- and a
    # conflict round is no task round, so nothing of it enters that history either
    if review(lp, summary, ok, dw_log, f"Re-review after the {how} of {upstream}.",
              record=False) != "PASS":
        if not fix_after_failed_review(lp, upstream, how):
            return note(lp, f"done-when or review after {what} did not pass")
    return True


def fetch_origin(lp):
    rc, out = gitcall.fetch(lp.wt, "origin")
    if rc != 0:
        return note(lp, f"git fetch origin failed: {gitcall.fetch_diagnostic(out)[-400:]}", failed=True)
    return True


def integrate(lp, upstream, *, tip=None):
    """Integrate one pinned target tip, resolving conflicts and rechecking changed work.

    A rebase, unless `how_to_integrate` says this branch's history has to survive.
    Checks use the pinned commit; delivery detects later target changes. A re-check
    red on the target and green on the old base parks without a fixer round.
    A branch with no diff ends PASS as already on the target.

    A stopped fetch, merge or rebase propagates after aborting integration, so the
    run stays retryable rather than spending a conflict round on a tool failure.
    """
    ok = False
    with gitcall.integration_checkout(lp.wt, writing=True, failed=lambda: not ok and lp.state.get("merge_failed")):
        previous = getattr(lp, "integration_tip", None)
        try:
            ok = _integrate(lp, upstream, tip)
            return ok
        finally:
            lp.integration_tip = previous


def _integrate(lp, upstream, tip):
    from . import deliver
    # Delivery may already have fetched the exact commit that conflicted. A narrow
    # clone's ordinary fetch need never update the tracking branch to that commit.
    if tip is None:
        try:
            tip = transitions.origin_branch_sha(lp.wt, upstream, fetch=True)
            gitcall.check_target_objects(lp.wt, tip)
        except gitcall.Stopped:
            raise
        except config.Error as exc:
            return note(lp, str(exc), failed=True)
    else:
        tip = gitcall.git(lp.wt, "rev-parse", f"{tip}^{{commit}}")
    lp.integration_tip = tip
    how = lp.integration_how = how_to_integrate(lp)
    try:
        pre_identity = gitcall.commit_identity(lp.wt)
    except gitcall.Stopped:
        raise
    except config.Error:
        pre_identity = None
    saved = dict(lp.state["review"]) if isinstance(lp.state.get("review"), dict) else None
    saved_verdict = lp.state.get("verdict")
    try:
        was_pass = transitions.review_pass(lp.state, lp.cfg)
    except gitcall.Stopped:
        raise
    except Exception:
        was_pass = False
    old_head = pre_identity["head_sha"] if pre_identity else None
    landing_review = (lp.state.get("review_pending") or {}).get("record") is False

    def keep_review(identity):
        patch = patch_id(lp.wt, tip)
        before = lp.state.copy()
        lp.state["review"] = {**saved, **identity, "passed_head_sha": passed_review_head(lp.state),
                              "rebased_from": old_head, "patch_id": patch}
        lp.state["verdict"] = saved_verdict
        lp.state.pop("review_pending", None)
        try:
            lp.write(validate=gitcall.check_integration)
        except BaseException:
            lp.state.clear()
            lp.state.update(before)
            raise
        lp.checked_every_sha = identity["head_sha"]

    # Persist invalidation before git rewrites HEAD: interruption must not leave a saved PASS.
    if not integrated(lp.wt, tip):
        if landing_review:
            lp.state.update(verdict=None, review=None)
            lp.save()
        else:
            pending_review(lp, f"Re-review after the {how} of {upstream}.")
    try:
        if how == "merge":
            lp.log(f"--- merge: merging {upstream} ({tip[:12]}) into {lp.state['branch']}")
            # check 19 in tests/smoke.sh pins the bare line below; the SHA line above
            # records the pinned tip being integrated.
            lp.log(f"--- merge: merging {upstream} into {lp.state['branch']}")
            rc, out = gitcall.merge(lp.wt, tip)
        else:
            lp.log(f"--- merge: rebasing {lp.state['branch']} onto {upstream} ({tip[:12]})")
            rc, out = gitcall.rebase(lp.wt, tip)
    except gitcall.Stopped:
        abort_stopped_integration(lp, how)
        raise
    if rc != 0:
        if not gitcall.in_progress(lp.wt, how):
            raise config.Error(f"git {how} failed in {lp.wt}: {gitcall.diagnostic(out)[-400:]}")
        deliver.restore_weight(lp)
        with released_gate_turn():
            resolved = resolve_conflicts(lp, upstream, out, how, tip)
        if not resolved:
            return False
        # the conflict round re-tested this commit and the review passed on it
        lp.checked_every_sha = gitcall.git(lp.wt, "rev-parse", "HEAD")
    else:
        old_base = lp.state.get("base_sha")
        # A re-review after a red target keeps the line's approval only across clean rebases.
        landed = gitcall.git(lp.wt, "rev-parse", "HEAD")
        if old_head and old_head == lp.state.get("line_head"):
            lp.state["line_head"] = landed
        set_base(lp, tip)
        if lp.state.get("review_pr") and pinned_head(lp.state) != landed:
            landing_review = True
        if current_review(lp) and not landing_review:
            lp.log("--- merge: unchanged commit; reusing done-when and review evidence")
        else:
            # a passed review survives a clean integration whatever it leaves, an empty
            # diff included: the done-when runs again on the new commit, and only its
            # failure or a commit it changed sends the work back to the reviewer --
            # unless the target moved only outside the branch's files, which lands on
            # the round's checks without re-running them
            carried = lp.state.get("final_check")
            carried_here = (isinstance(carried, dict)
                            and carried.get("outcome") == "passed"
                            and carried.get("sha") == old_head)
            if (not landing_review and was_pass and saved is not None and pre_identity is not None
                    and saved.get("head_sha") == pre_identity.get("head_sha")
                    and saved.get("tree_sha") == pre_identity.get("tree_sha")
                    and old_base and old_head and carried_here
                    and target_disjoint_from_branch(lp.wt, old_base, old_head, tip)):
                new_identity = gitcall.commit_identity(lp.wt)
                lp.log(f"--- merge: clean {how} of {upstream}; target moved outside "
                       "this branch's files, reusing done-when and review evidence")
                keep_review(new_identity)
            elif (landing_review or (was_pass and saved is not None and pre_identity is not None
                    and saved.get("head_sha") == pre_identity.get("head_sha")
                    and saved.get("tree_sha") == pre_identity.get("tree_sha"))):
                try:
                    post_identity = gitcall.commit_identity(lp.wt)
                except gitcall.Stopped:
                    raise
                except config.Error:
                    post_identity = None
                if post_identity is None:
                    if not lp.state.get("review_pending"):
                        pending_review(lp, f"Re-review after the {how} of {upstream}.")
                    with released_gate_turn():
                        passed = (resume_review(lp) == "PASS"
                                  or fix_after_failed_review(lp, upstream, how))
                    if not passed:
                        return note(lp, f"done-when or review after the {how} of {upstream} "
                                        "did not pass")
                    lp.checked_every_sha = gitcall.git(lp.wt, "rev-parse", "HEAD")
                else:
                    pending = lp.state.get("review_pending")
                    pending_round = pending["round"] if pending else lp.rnd
                    old_rnd = lp.rnd
                    lp.rnd = pending_round
                    lp.round_dir.mkdir(parents=True, exist_ok=True)
                    # A landing's fix waits for its review: nothing has approved it yet.
                    with nullcontext() if landing_review else _ahead(lp):
                        ok, dw_log = verify_work(lp)
                    lp.log(f"done-when after the {how}: {'all passed' if ok else 'FAILED'}")
                    if ok:
                        new_identity = gitcall.commit_identity(lp.wt)
                        if new_identity != post_identity or landing_review:
                            if not lp.state.get("review_pending"):
                                pending_review(lp, f"Re-review after the {how} of {upstream}.")
                            with released_gate_turn():
                                passed = (resume_review(lp, verified=(ok, dw_log)) == "PASS"
                                          or fix_after_failed_review(lp, upstream, how))
                            if not passed:
                                return note(lp, f"done-when or review after the {how} of {upstream} "
                                                "did not pass")
                            lp.checked_every_sha = gitcall.git(lp.wt, "rev-parse", "HEAD")
                        else:
                            lp.log(f"--- merge: clean {how} of {upstream}; "
                                   "done-when passed again, review kept")
                            prompts.record_flakes(lp.state, dw_log)
                            keep_review(new_identity)
                            lp.rnd = old_rnd
                    else:
                        # The target moved under work that already passed: fix the
                        # gate before reviewing it, without spending task rounds.
                        deliver.restore_weight(lp)
                        lp.rnd = old_rnd
                        reason = f"Re-review after the {how} of {upstream}."
                        lp.state["review_pending"] = {"round": lp.rnd, "summary": "",
                                                      "reason": reason, "record": False,
                                                      "passed_head_sha": passed_review_head(lp.state)}
                        lp.save()
                        for attempt in range(CONFLICT_ROUNDS + 1):
                            said = target_fails(lp, upstream, dw_log)
                            if said:
                                return park_waiting(
                                    lp, f"{upstream} itself fails: {said}", upstream, tip)
                            if attempt == CONFLICT_ROUNDS:
                                return park_waiting(
                                    lp, f"done-when after the {how} still fails after "
                                        f"{CONFLICT_ROUNDS} fixer rounds: {prompts.first_failure(dw_log)}",
                                    upstream, tip)
                            hand_to_writer(lp)
                            lp.log(f"--- merge: re-run round {attempt + 1}/{CONFLICT_ROUNDS}: "
                                   f"fixer {lp.executor} (done-when after the {how})")
                            fix = (f"{lp.context}\n\n## The done-when commands failed. "
                                   f"Fix the root cause.\n```\n{prompts.failing_blocks(dw_log, lp.run_dir)}\n```")
                            with released_gate_turn():
                                summary = landing_fixer(lp, fix, "rerun-fixer")
                                lp.state["review_pending"]["summary"] = summary
                                lp.save()
                                lp.round_dir.mkdir(parents=True, exist_ok=True)
                                ok, dw_log = verify_work(lp)
                                lp.log(f"done-when after the fix: {'all passed' if ok else 'FAILED'}")
                                if ok:
                                    passed = (review(lp, summary, ok, dw_log, reason,
                                                     record=False) == "PASS"
                                              or fix_after_failed_review(lp, upstream, how))
                                    if not passed:
                                        return note(lp, f"done-when or review after the {how} "
                                                        f"of {upstream} did not pass")
                                    break
                        lp.checked_every_sha = gitcall.git(lp.wt, "rev-parse", "HEAD")
            else:
                if not lp.state.get("review_pending"):
                    pending_review(lp, f"Re-review after the {how} of {upstream}.")
                with released_gate_turn():
                    passed = (resume_review(lp) == "PASS"
                              or fix_after_failed_review(lp, upstream, how))
                if not passed:
                    return note(lp, f"done-when or review after the {how} of {upstream} "
                                    "did not pass")
                lp.checked_every_sha = gitcall.git(lp.wt, "rev-parse", "HEAD")
    if not integrated(lp.wt, tip):
        return note(lp, f"cannot confirm HEAD contains the integrated target {upstream} ({tip[:12]})",
                    failed=True)
    if (not (lp.state.get("waiting_on") or {}).get("line")
            and gitcall.git_out(lp.wt, "diff", "--quiet", tip, "HEAD")[0] == 0):
        lp.state["on_target"] = True
        return note(lp, f"its work is already on {upstream.removeprefix('origin/')}")
    return True


def fix_final_check(lp, upstream, text):
    """Repair failing landing output and re-review, without recording a task round."""
    from . import deliver
    deliver.restore_weight(lp)
    fix = (f"{lp.context}\n\n## The final check failed. Fix the root cause.\n```\n"
           f"{prompts.failing_blocks(text, lp.run_dir)}\n```")
    lp.state["review_pending"] = {"round": lp.rnd, "summary": "",
                                  "reason": "Re-review after the final check.",
                                  "passed_head_sha": passed_review_head(lp.state),
                                  "record": False}
    lp.save()
    with released_gate_turn():
        summary = landing_fixer(lp, fix, "final-fixer")
        lp.state["review_pending"]["summary"] = summary
        lp.save()
        ok, dw_log = verify_work(lp)
        lp.log(f"done-when after the final check: {'all passed' if ok else 'FAILED'}")
        if (review(lp, summary, ok, dw_log, "Re-review after the final check.", record=False)
                != "PASS" and not fix_after_failed_review(lp, upstream, "final check")):
            return note(lp, "done-when or review after the final check did not pass")
    return True


def final_check(lp, upstream):
    """Run every-commands plus once-commands on the commit about to be pushed.

    True when the commit may be pushed.  The declared suite runs only here, at
    landing, and a passed landing check on this same commit is reused on resume.
    Without a `# once` line there is nothing to do.  When integration
    already ran the every-commands on this commit and they passed, only the
    once-commands run here: each command runs once on that commit.  The
    every-commands run light, without a turn; only the once-commands take a
    heavy-suite turn.  The run is pinned the way `verify_work` pins one: the
    commit and tree are recorded, and a checkout that changes during the check
    fails it.  The output goes to `<run dir>/final-check.log`.

    A failed check is handled like a rebase conflict.  The work already passed review,
    and what fails this late is as often the world -- a login, a scope, a service -- as
    the work, so a final-check fixer round spends no task round and the check never ends
    the run FAIL.  Up to `CONFLICT_ROUNDS` of them work from the failing output; each is
    verified and re-reviewed, then integration and this check run again.  A re-review
    that does not pass is a failed review like any other -- a fixer round on its
    findings, within the round budget it may spend, and once that is spent a review FAIL
    handed back with them.  Still failing after the last one, the run parks `waiting`
    with the check's first failing line, retried after the next merge to `upstream`.
    A command red on the target's tip and green on the old base parks without a
    fixer round.  When those commits are the same, only the tip is probed.
    """
    with gitcall.integration_checkout(lp.wt):
        return _final_check(lp, upstream)


def _final_check(lp, upstream):
    from . import gate, land  # here, not at the top: they reach run
    if not lp.state.get("target_sha"):
        lp.state["target_sha"] = gitcall.upstream_tip(lp.wt, upstream, check=False) or None
    try:
        now = gitcall.git(lp.wt, "rev-parse", "HEAD")
    except gitcall.Stopped:
        raise
    except config.Error:
        now = None
    record = lp.state.get("final_check") or {}
    dirty_reuse = False
    if (now and record.get("outcome") == "passed" and record.get("where") == "landing"
            and record.get("sha") == now
            and record.get("suite") == gitcall.declared_suite(lp.wt, lp.target,
                                                       ref=lp.state.get("target_sha"))):
        try:
            reviewed = current_review(lp)
        except gitcall.Stopped:
            raise
        except config.Error:
            reviewed = False
        if reviewed:
            env = land._scratch_env(lp.wt)
            excused = land._absent_sparse(lp.wt, env)
            identity = gitcall.commit_identity(lp.wt, env=env)
            dirty_reuse = identity["head_sha"] != now or not land._clean_checkout(lp.wt, env, excused)
            if not dirty_reuse and record.get("tree_sha", identity["tree_sha"]) == identity["tree_sha"]:
                lp.log(f"final check: already passed at landing on {now[:12]}; landing on it")
                return True
    fixed = 0       # the fixer rounds this run has spent on these commands here
    while True:
        sha = gitcall.git(lp.wt, "rev-parse", "HEAD")
        suite = gitcall.declared_suite(lp.wt, lp.target, ref=lp.state.get("target_sha"))
        # A rebase or fixer can change the declaration loaded into lp.once. Rebuild
        # it from the task so only the inherited suite is replaced, including for probes.
        task = lp.run_dir / "task.md"
        if task.is_file():
            _, body, _ = taskfile.parse_task(task)
            _, lp.once = taskfile.done_when_groups(body, task)
        if suite and suite not in lp.once:
            lp.once.append(suite)
        if not lp.once and not dirty_reuse:
            return True
        if not lp.once:
            cmds_every, cmds_once = [], []
        elif getattr(lp, "checked_every_sha", None) == sha:
            # integration already ran the task checks on this commit and they passed;
            # running them again would check nothing new
            cmds_every, cmds_once = [], list(lp.once)
        else:
            cmds_every, cmds_once = list(lp.every), list(lp.once)
        lp.log(f"--- merge: final check: {len(cmds_every) + len(cmds_once)} commands "
               f"({len(lp.once)} once) on {sha[:12]}")
        env = land._scratch_env(lp.wt)
        identity = gitcall.commit_identity(lp.wt, env=env)
        # Snapshot sparse exclusions once so neither group can hide newly dropped paths.
        excused = None if dirty_reuse else land._absent_sparse(lp.wt, env)

        def pinned_clean():
            return (gitcall.commit_identity(lp.wt, env=env) == identity
                    and land._clean_checkout(lp.wt, env, excused))

        clean = (not dirty_reuse and identity["head_sha"] == sha
                 and land._clean_checkout(lp.wt, env, excused))
        dirty_reuse = False
        log_path = lp.run_dir / "final-check.log"
        began = time.monotonic()
        if clean and cmds_every:
            ok_every, text_every = gate.run_done_when(
                cmds_every, lp.wt, log_path, lp.artifacts, lp.done_when_limit, lp.log,
                silence=lp.turn_limit, run_dir=lp.run_dir, heavy=False)
            clean = pinned_clean()
        else:
            ok_every, text_every = True, ""
        left = lp.done_when_limit - (time.monotonic() - began)
        timings = {}
        if clean and cmds_once:
            ok_once, text_once = gate.run_done_when(
                cmds_once, lp.wt, log_path, lp.artifacts, max(0, left), lp.log,
                silence=lp.turn_limit, run_dir=lp.run_dir, heavy=True,
                timings=timings)
        else:
            ok_once, text_once = True, ""
        ok = ok_every and ok_once
        text = "\n\n".join(part.strip() for part in (text_every, text_once) if part.strip())
        if ok and clean and (failure := suite_times.refusal(
                lp.wt,
                lp.state.get("target_sha") or (lambda: gitcall.upstream_tip(lp.wt, upstream)),
                suite, timings)):
            ok = False
            text += "\n\n" + failure
        if not clean or not pinned_clean():
            ok = False
            changed = ("Checkout changed during the final check; "
                       "these commands do not verify the pinned commit.")
            text = "\n\n".join(part for part in (text, changed) if part)
        text = (f"Commit: {identity['head_sha']}\nTree: {identity['tree_sha']}\n\n" + text)
        (lp.run_dir / "final-check.log").write_text(text)
        # the once-commands keep a history of their own across the rounds and this
        # re-run: a fixer round that leaves them failing exactly as they were is the
        # same task defect any other gate's would be.  Judged only once a fixer has
        # actually had a turn at them here: a resume walks back in on the signature
        # its last attempt left, and nothing has been asked to fix anything since.
        try:
            same_failure(lp, ok, text, gate="once", compare=fixed > 0)
        except turns.Blocked as exc:
            # the hand-back names what kept failing, not only that something did
            raise turns.Blocked(f"{exc}; the final check still fails on {prompts.first_failure(text)}",
                          exc.section) from None
        if ok:
            def confirm_pass():
                if not pinned_clean():
                    raise config.Error(f"Checkout changed during the final check at {lp.wt}")
                gitcall.check_integration()

            reviewed = current_review(lp)
            lp.log("final check: all passed")
            prompts.record_flakes(lp.state, text)
            before = lp.state.copy()
            passed = {"outcome": "passed", "sha": sha, "where": "landing"}
            if suite:
                passed.update(suite=suite, tree_sha=identity["tree_sha"])
            lp.state["final_check"] = passed
            if reviewed:
                lp.state["review"] = dict(lp.state["review"], passed_head_sha=sha)
            try:
                lp.write(validate=confirm_pass)
            except BaseException:
                lp.state.clear()
                lp.state.update(before)
                raise
            return True
        from . import deliver
        deliver.restore_weight(lp)
        failing = prompts.first_failure(text)
        lp.log(f"final check: FAILED on {failing}")
        lp.state["final_check"] = {"outcome": "failed", "sha": sha, "where": "landing",
                                   "line": failing}
        lp.write()
        said = target_fails(lp, upstream, text)
        if said:
            return park_waiting(
                lp, f"{upstream} itself fails: {said}", upstream,
                lp.state.get("target_sha"))
        if fixed >= CONFLICT_ROUNDS:
            return park_waiting(
                lp, f"the final check still fails after {CONFLICT_ROUNDS} fixer rounds: "
                    f"{failing}", upstream,
                lp.state.get("target_sha"))
        fixed += 1
        hand_to_writer(lp)
        lp.log(f"--- merge: final check round {fixed}/{CONFLICT_ROUNDS}: "
               f"fixer {lp.executor} (final check)")
        gitcall.check_integration(hold_head=False)
        if not fix_final_check(lp, upstream, text) or not integrate(lp, upstream):
            return False
        gitcall.check_integration(hold_head=True)
