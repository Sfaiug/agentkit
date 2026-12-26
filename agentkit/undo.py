"""Undo the owed merge that broke a landing line's target when a repair cannot mend it."""

import os, tempfile
from pathlib import Path
from . import change_rules, config, gitcall, record as run_record, turns


def pending(state):
    """Whether `state`'s run still has its one chance to undo an owed merge."""
    info = state.get("undo")
    return isinstance(info, dict) and not info.get("tried") and not info.get("reverted")


def is_revert_tree(wt, target, merge, head="HEAD"):
    """Whether `head`'s tree is `target` with `merge` taken out, and nothing else."""
    if not (target and merge):
        return False
    rc, tree = gitcall.git_out(wt, "merge-tree", "--write-tree", f"--merge-base={merge}", target, f"{merge}^")
    return (rc == 0 and bool(expected := tree.splitlines()[0].strip())
            and gitcall.git_out(wt, "rev-parse", f"{head}^{{tree}}") == (0, expected))


def note(state):
    """One line naming the change ak took out and the tests that fail with it, else ''."""
    info = state.get("undo")
    if not (isinstance(info, dict) and info.get("reverted") and run_record.no_review(state)):
        return ""
    what = f"{info['commit'][:12]} (run {info['run']})"
    what = f'"{info["subject"]}" ({what})' if info.get("subject") else what
    return f"ak took out {what}: {', '.join(info.get('tests') or ())} fail with it (no review)"


def undone_line(state, mark):
    """One line for the undone run's seat: which change, which tests, which run undoes it."""
    title = (state.get("title") or "").strip()
    what = f"{title} ({mark['commit'][:12]})" if title else f"Commit {mark['commit'][:12]}"
    return f"{what} fails {', '.join(mark.get('tests') or ())} and is undone by run {mark['by']}."


def mark_undone(state):
    """Leave the undo mark on the undone run's record once its revert merges."""
    if not note(state):
        return
    from . import handback
    info, undone_dir = state["undo"], config.RUNS / state["undo"]["run"]
    if not (undone_dir / "run.json").is_file():
        return
    with handback.delivery_lock(undone_dir):
        if (undone := run_record.read_state(undone_dir)) and not undone.get("undone"):
            handback.mark_delivery(undone_dir, undone, undone={
                "by": state["run_id"], "commit": info["commit"],
                "tests": list(info.get("tests") or ()), "typed": None, "notified": None})


def take_out(lp):
    """Try once to revert the owed merge that broke the target; True when ready to land."""
    from . import gate, roundloop
    if lp.scratch or not pending(lp.state):
        return False
    info = lp.state["undo"]
    info["tried"] = True
    lp.write()
    commit, blamed, tests = info["commit"], info["run"], list(info.get("tests") or ())
    command, piece = info["command"], info.get("piece") or ""
    g = lambda *a, **kw: gitcall.git_out(lp.wt, *a, **kw)
    rc, paths, _ = gitcall.tool_run(
        ["git", "-C", str(lp.wt), "diff", "--name-only", "--no-renames", "-z", f"{commit}^", commit])
    if rc != 0 or any(map(change_rules.schema, filter(None, paths.split("\0")))):
        return False
    before_head, before_base, before_target = (
        gitcall.git(lp.wt, "rev-parse", "HEAD"), lp.state["base_sha"], lp.state.get("target_sha"))
    saved_tree = None
    if g("status", "--porcelain")[1]:
        with tempfile.TemporaryDirectory(prefix="ak-undo-") as tmp:
            idx = {**gitcall.project_env(lp.wt), "GIT_INDEX_FILE": str(Path(tmp) / "index")}
            for args in (("read-tree", "HEAD"), ("add", "-A")):
                gitcall.git(lp.wt, *args, env=idx)
            saved_tree = gitcall.git(lp.wt, "write-tree", env=idx)

    def reset_to(rev):
        g("reset", "--hard", rev)
        g("clean", "-fd")

    def restore():
        if g("rev-parse", "--verify", "-q", "REVERT_HEAD")[0] == 0:
            g("revert", "--abort")
        reset_to(before_head)
        if saved_tree:
            g("checkout", saved_tree, "--", ".")
            g("reset", "--mixed", before_head)
        lp.state["base_sha"] = before_base
        lp.state.pop("target_sha", None) if before_target is None else lp.state.__setitem__("target_sha", before_target)
        lp.write()
        return False

    def run_tests(log_name, head):
        absent = []
        ok, text = gate.run_done_when(
            [command], lp.wt, lp.run_dir / log_name, lp.artifacts, lp.done_when_limit, lp.log,
            silence=lp.turn_limit, run_dir=lp.run_dir, shard=piece or None, only=tests,
            absent=absent, checked=(lp.run_dir, lp.rnd, "undo", head))
        return ok or bool(absent), text

    try:
        target_branch = lp.upstream.removeprefix("origin/")
        if gitcall.fetch(lp.wt, "origin", target_branch)[0] != 0:
            return restore()
        tip = gitcall.git(lp.wt, "rev-parse", f"refs/remotes/{lp.upstream}^{{commit}}")
        reset_to(tip)
        if run_tests("undo-tip.log", tip)[0]:
            raise turns.NotNeeded(f"{', '.join(tests)} passed on {lp.upstream} at {tip}")
        reset_to(tip)
        rc, parents = g("rev-list", "--parents", "-n", "1", commit)
        no_hooks = ("-c", f"core.hooksPath={os.devnull}")
        if rc != 0 or g(*no_hooks, "revert", "--no-commit",
                        *(("-m", "1") if len(parents.split()) > 2 else ()), commit)[0] != 0:
            return restore()
        subject = gitcall.git(lp.wt, "show", "-s", "--format=%s", commit, check=False) or commit[:12]
        msg = (f'Revert "{subject}"\n\nThis reverts commit {commit} (run {blamed}), '
               f"which fails {', '.join(tests)} on {target_branch}.")
        if g(*no_hooks, "-c", "user.name=agentkit", "-c", "user.email=agentkit@localhost",
             "commit", "--quiet", "--no-gpg-sign", "-m", msg)[0] != 0:
            return restore()
        identity = gitcall.commit_identity(lp.wt)
        passed, text = run_tests("undo-revert.log", identity["head_sha"])
        if not (passed and gitcall.commit_identity(lp.wt) == identity and g("diff", "--quiet", "HEAD")[0] == 0):
            return restore()
        roundloop.set_base(lp, tip)
        lp.validation = identity
        if roundloop.review(lp, "", True, text, record=False) != "PASS":
            return restore()
        info.update(reverted=True, subject=subject, **({"mend_sha": before_head} if before_head != before_base else {}))
        lp.state["title"] = f'Revert "{subject}"'[:256]
        for key in ("blocked", "error", "findings_file", "review_records", "done_when_failure",
                    "quota_dry", "refusal_retry", "waiting_for", "login_resume_at", "login_back_at"):
            lp.state.pop(key, None)
        lp.reviewer = None
        lp.save()
        return True
    except (config.Error, OSError):
        return restore()
