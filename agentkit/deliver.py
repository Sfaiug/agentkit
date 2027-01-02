"""A run's delivery.

The push of its branch and the pull request that opens on it (its body, its
checks and their wait, the rights a fork needs), the gh calls that read GitHub's
answers, the merge and what it may merge, the landing line a run joins, releases
and rejoins, the landing itself under the repository's lock, and the endings a
delivery can have: blocked, on a dependency, or a landing that failed and goes
back to the writer.
"""

import fcntl
import hashlib
import json
import os
import re
import shutil
import threading
import time
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import (behind, change_rules, config, gitcall, hand_in, handback, history, land as landing,
               local_clone, prompts, record as run_record, roundloop, task as taskfile, transitions,
               turns, worker)


GITHUB_BODY_CAP = 60_000         # below GitHub's 65,536-character body limit, including UTF-8


CHECKS_CAP = 60 * 60            # a check suite still running after an hour is not going to finish
CHECKS_POLL = 10
PR_URL = re.compile(r"https://\S+?/pull/\d+")


PUSH_RIGHTS = ("ADMIN", "MAINTAIN", "WRITE")
FORK_REMOTE = "fork"            # the remote a run adds for its fork; `origin` stays the upstream
CLASSIC_CHECKS_QUERY = (
    "query($owner:String!,$name:String!,$branch:String!){repository(owner:$owner,name:$name){"
    "ref(qualifiedName:$branch){branchProtectionRule{requiresStatusChecks "
    "requiredStatusChecks{context app{databaseId}}}}}}")
DELETE_HEAD_MUTATION = (
    "mutation($repositoryId:ID!,$name:GitRefname!,$beforeOid:GitObjectID!,$afterOid:GitObjectID!){"
    "updateRefs(input:{repositoryId:$repositoryId,"
    "refUpdates:[{name:$name,beforeOid:$beforeOid,afterOid:$afterOid}]}){clientMutationId}}")


class _OriginChanged(config.Error):
    """The worktree's origin settings no longer match the digest recorded at line join."""


def _read_delivery_origin(lp, *, fetch_only=False):
    try:
        if not lp.wt:
            raise config.Error("missing worktree")
        return local_clone.origin_digests(lp.wt)[1 if fetch_only else 0]
    except (config.Error, OSError):
        raise _OriginChanged(f"cannot read origin settings at {lp.wt}") from None


def _check_delivery_origin(lp, *, fetch_only=False):
    """Refuse if the join-time origin digest cannot be read or differs."""
    if "delivery_origin_digest" not in lp.state:
        return
    current = _read_delivery_origin(lp, fetch_only=fetch_only)
    key = "delivery_fetch_digest" if fetch_only else "delivery_origin_digest"
    if key not in lp.state:
        return
    expected = lp.state[key]
    if not isinstance(expected, str) or current != expected:
        raise _OriginChanged(f"origin settings at {lp.wt} changed since joining the line")


def _origin_ready(lp, *, fetch_only=False):
    try:
        _check_delivery_origin(lp, fetch_only=fetch_only)
    except _OriginChanged as exc:
        return roundloop.note(lp, str(exc), failed=True)
    return True


def _pushing_to_origin(args):
    return len(args) >= 2 and args[-2] == "origin" and "--" not in args[:-2]


def push(lp):
    require_review_pass(lp)
    if not _origin_ready(lp):
        return False
    branch = lp.state["branch"]
    # The checkout can move between review and any push attempt.
    head = lp.state["review"]["head_sha"]
    if lp.state.get("merge_method") == "rebase":
        # Rebase merges preserve the branch's messages, ignoring a merge commit body.
        # Change only the message: staged or untracked files cannot become checked code.
        old = gitcall.git(lp.wt, "show", "-s", "--format=%B", head)
        body = merge_body(lp, head)
        message = add_suite_trailer(lp, old, body[-1] if body else None)
        if message != old.rstrip():
            with _rewrite(lp, "amend") as tracked:
                gitcall.git(lp.wt, "-c", f"core.hooksPath={os.devnull}", "commit", "--amend", "--only",
                            "-m", message)
            if tracked:
                head = _finish_rewrite(lp)["head_sha"]
            else:
                head = lp.state["review"]["head_sha"] = gitcall.git(lp.wt, "rev-parse", "HEAD")
            if body:
                lp.state["final_check"]["sha"] = head
            lp.write()
    # A narrow fetch can leave a deleted branch cached or miss a push origin took before
    # we lost the reply. A first push without a tracking ref can lease absence directly.
    ours = lp.state.setdefault("pushed", [])
    seen = ""
    if ours or gitcall.git(lp.wt, "rev-parse", "--verify", "--quiet",
                           f"refs/remotes/origin/{branch}", check=False):
        try:
            seen = transitions.origin_branch_sha(lp.wt, f"origin/{branch}", for_push=True)
        except gitcall.Stopped:
            raise
        except (config.Error, OSError) as exc:
            return roundloop.note(lp, str(exc), failed=True)
    if seen and seen not in (lp.state.get("delivery_sha"), *ours):
        return roundloop.note(lp, f"origin already has {branch} at {seen[:12]} and this run did not push "
                        "it; the branch was taken by another run", failed=True)
    if "delivery_origin" not in lp.state:
        lp.state["delivery_origin"] = _origin(lp)
    ours.append(head)
    lp.write()
    # Pin the lease so a sibling fetch cannot move it.
    try:
        rc, out = git_push(lp, f"--force-with-lease={branch}:{seen}", "origin",
                           _refspec(head, branch))
    except _OriginChanged as exc:
        return roundloop.note(lp, str(exc), failed=True)
    if rc != 0:
        # a name this run never pushed, already on origin: another run took it while this one
        # worked, and the lease git refuses to break is the only thing that says so
        if re.search(r"stale info", out, re.I):
            return roundloop.note(lp, f"origin already has {branch} and this run did not push it; the "
                            f"branch was taken by another run: {out[-400:]}", failed=True)
        return roundloop.note(lp, f"pushing {branch} to origin failed: {out[-400:]}", failed=True)
    lp.log(f"--- merge: pushed {branch} to origin")
    lp.state["delivery_sha"] = head
    lp.write()
    _track(lp, "origin")
    return True


def _refspec(head, branch):
    """Push exactly `head`: the checkout can move meanwhile, and a tag can share the branch's
    name or a bare ID."""
    return f"{head}^{{commit}}:refs/heads/{branch}"


def _track(lp, remote):
    """Push -u sets the upstream only for a named branch. A narrow clone can lack the
    tracking ref that git branch --set-upstream-to would need."""
    branch = lp.state["branch"]
    upstream = {"remote": remote, "merge": f"refs/heads/{branch}"}
    if gitcall.git(lp.wt, "config", "branch.autoSetupRebase", check=False).lower() in ("remote", "always"):
        upstream["rebase"] = "true"
    for key, value in upstream.items():
        gitcall.git(lp.wt, "config", "--replace-all", f"branch.{branch}.{key}", value, check=False)


def _wait_out(lp, delay):
    """Sleep `delay` seconds before a retry, counted as no step's work."""
    step = history.close_step(lp.state.get("run_id"), log=lp.log)
    with turns.waiting(lp.run_dir, "GitHub retry") as mark:
        mark(delay)
        time.sleep(delay)
    history.open_step(lp.state.get("run_id"), step, log=lp.log)


def git_push(lp, *args):
    """`git push` with `args`, as `gitcall.git_out` answers it, GitHub refusing it for a reason
    of its own waited out and tried again up to GITHUB_RETRIES times: the same push over the
    same lease, so a retry can never replace what anyone pushed meanwhile."""
    check = (lambda: _check_delivery_origin(lp)) if (
        _pushing_to_origin(args) and "delivery_origin_digest" in lp.state) else None
    extra = {"before_retry": check} if check else {}
    for tried in range(1, GITHUB_RETRIES + 1):
        if check:
            check()
        rc, out = gitcall.git_out(lp.wt, "push", *args, **extra)
        refused = REMOTE_REJECTED.search(out) if rc else None
        if not refused:
            return rc, out
        delay = turns.transient_delay(tried)
        lp.log(f"WARN GitHub refused the push: {refused[0].strip()}; pushing again over the same "
               f"lease in {delay}s ({tried}/{GITHUB_RETRIES})")
        _wait_out(lp, delay)
    if check:
        check()
    return gitcall.git_out(lp.wt, "push", *args, **extra)


def github_body(text, run_id, tail=""):
    """`text`, then `tail`, within GitHub's limit: `text` is what is cut, as the run retains the
    complete records."""
    room = GITHUB_BODY_CAP - len(tail.encode("utf-8"))
    data = text.encode("utf-8")
    if len(data) <= room:
        return text + tail
    note = f"\n\n[body truncated; complete findings and summaries are in agentkit run {run_id}]\n"
    return data[:room - len(note.encode("utf-8"))].decode("utf-8", "ignore") + note + tail


def pr_body(state):
    latest = state["round_summaries"][-1] if state["round_summaries"] else {}
    last = latest.get("summary", "").strip()
    goal, cmds, accepted = "No task goal recorded.", [], []
    path = Path(state["task"]) if state.get("task") else None
    if path and path.is_file():
        _, body, title = taskfile.parse_task(path)
        accepted = [line for line in taskfile.decided(body) if line.startswith("Accepted:")]
        text = taskfile.goal_text(body)
        goal = title + "\n\n" + (text if text.strip() else "No Goal section recorded.")
        try:
            cmds = taskfile.done_when(body, path)
        except config.Error:
            pass
    lines = ["## Goal", "", goal, "", "## Testing", ""]
    if cmds:
        lines += ["```bash", *cmds, "```", ""]
        if latest.get("done_when") is True and latest.get("head_sha") and latest.get("round"):
            lines += [f"Passed together in round {latest['round']} on reviewed commit "
                      f"`{latest['head_sha']}`."]
        else:
            lines += ["No passing done-when result on a reviewed commit recorded."]
    else:
        lines += ["No done-when commands recorded."]
    if accepted:
        lines += ["", "## Risk", "", *("- " + line for line in accepted)]
    unreviewed = run_record.no_review(state)
    lines += ["", "---", "",
             f"- verdict: {state['verdict']}",
             "- no review" if unreviewed else
             f"- rounds: {run_record.round_shown(state)} of {state['rounds']}",
             f"- executor: {state['executor']}, reviewer: {'no review' if unreviewed else state['reviewer']}",
             f"- run: {state['run_id']}",
             # every merge call follows the final check and a body written after it, so the
             # merged PR says how it went without a call after the merge
             f"- {handback.final_check_line(state, cmds)}"]
    if prompts.base_proof_line(state):
        lines.append(f"- {prompts.base_proof_line(state)}")
    # each row as it ended: a dispute by its `outcome`, ak's replay of a finding by its word
    found = [f"- round {row['round']} `{row['path']}:{row['line']}` {row['handed']}"
             + (f", weighed as {row['kind']}" if row["kind"] != row["handed"] else "")
             + (f": {row['outcome'] or row['replayed']}" if row["outcome"] or row["replayed"] else "")
             for row in history.run_findings(state["run_id"])]
    if found:
        lines += ["", "## Findings", "", *found]
    if state.get("followups"):
        lines += ["", "## Follow-ups", "",
                  *("- " + item.replace("\n", "\n  ") for item in state["followups"])]
    if state.get("notes"):
        lines += ["", "## Notes", "",
                  *("- " + item.replace("\n", "\n  ") for item in state["notes"])]
    lines += ["", "## Executor's summary", "", last or "No executor summary recorded."]
    return github_body("\n".join(lines + [""]), state["run_id"])


def refresh_pr_body(lp):
    """A later passing review replaces the list on the already-open PR too."""
    path = lp.run_dir / "pr-body.md"
    body = pr_body(lp.state)
    if path.is_file() and path.read_text() == body:
        return True
    pending = lp.run_dir / "pr-body-update.md"
    pending.write_text(body)
    # through the REST API: `gh pr edit` asks GraphQL for Projects (classic) too, and since
    # GitHub retired them some gh releases (2.46) fail that ask and change nothing
    parts = pr_parts(lp.state["pr"])
    if parts is None:
        return roundloop.note(lp, f"cannot update the description of {lp.state['pr']}: not a PR URL",
                    failed=True)
    api, owner, repo, number = parts
    rc, out = gitcall.gh(lp.wt, *api, "-X", "PATCH", f"repos/{owner}/{repo}/pulls/{number}",
                 "-F", f"body=@{pending}")
    if rc != 0:
        if gitcall.stopped(rc, out):
            raise gitcall.Stopped(out)
        return roundloop.note(lp, f"updating the PR description failed: {out[-400:]}", failed=True)
    pending.replace(path)      # only a confirmed update may be skipped on a delivery retry
    return True


def open_pr(lp, target_branch):
    """The PR's URL, opening it first unless this branch already has one."""
    if lp.state.get("pr"):
        return lp.state["pr"] if refresh_pr_body(lp) else None
    path = lp.run_dir / "pr-body.md"
    path.write_text(pr_body(lp.state))
    rc, out = gitcall.gh(lp.wt, "pr", "create", "--base", target_branch, "--head", lp.state["branch"],
                 "--title", lp.state["title"], "--body-file", str(path))
    # gh names the existing PR in the error it refuses a duplicate with, so one regex covers both
    found = PR_URL.search(out)
    view = None
    if not found:
        # the create may still have happened server-side: the view says so, or stops too
        vrc, view = gitcall.gh(lp.wt, "pr", "view", lp.state["branch"], "--json", "url", "-q", ".url")
        found = None if gitcall.stopped(vrc, view) else PR_URL.search(view)
    if not found:
        if gitcall.stopped(rc, out) or (view is not None and gitcall.stopped(vrc, view)):
            raise gitcall.Stopped(out if gitcall.stopped(rc, out) else view)
        roundloop.note(lp, f"gh pr create failed: {out[-400:]}", failed=True)
        return None
    lp.state["pr"] = found.group(0)
    lp.write()
    lp.log(f"--- merge: PR {lp.state['pr']}" + (" (already open)" if rc != 0 else ""))
    return lp.state["pr"]


def poll_cap(deadline):
    """One poll of the checks wait: capped like any other call, never shrunk to fit the hour.

    Shrinking the last poll below a real round trip manufactures a stop out of a healthy gh:
    the loop sleeps to exactly the deadline before re-polling, so a clamped budget always
    expires on a `gh` that was still answering, and the deadline branch below -- which names
    the checks that never finished -- never runs.  The hour cap is enforced by that post-poll
    deadline test instead.
    """
    return gitcall.TOOL_CAP


def _pr_slug(url):
    """(parsed url, owner, repository, number) for an https PR URL, or None."""
    if not sendable(url) or not PR_URL.fullmatch(url.removesuffix("/")):
        return None
    try:
        pr = urlsplit(url)
        port = pr.port
    except ValueError:
        return None
    match = re.fullmatch(r"/([^/\s]+)/([^/\s]+)/pull/([0-9]+)/?", pr.path)
    if (not match or pr.scheme != "https" or not pr.hostname
            or pr.username is not None or pr.password is not None
            or pr.netloc.endswith(":") or pr.query or pr.fragment or port == 0):
        return None
    return (pr, *match.groups())


def pr_parts(url):
    """(`gh api` pinned to the PR's host, owner, repository, number) of the PR at `url`, or None
    for a URL that is not one PR on a default-port https host `gh api --hostname` accepts."""
    parsed = _pr_slug(url)
    if parsed is None:
        return None
    pr, owner, repo, number = parsed
    host = pr.hostname
    if (pr.port not in (None, 443)
            or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label)
                       for label in host.removesuffix(".").split("."))):
        return None
    # Pin --hostname even for github.com so GH_HOST cannot redirect the call; normalize a
    # trailing root dot on github.com so gh hits api.github.com instead of /api/v3.
    return (("api", "--hostname", "github.com" if host == "github.com." else host),
            owner, repo, number)


def checks(lp, url):
    """Wait for the target's required names, including checks that have not registered yet."""
    parts = pr_parts(url)
    if parts is None:
        return False, f"cannot read required checks for {url}"
    api, owner, repo, _ = parts
    target = lp.target.removeprefix("origin/")
    endpoint = f"repos/{owner}/{repo}/rules/branches/{quote(target, safe='')}"
    rules, why = gh_json(lp.run_dir, *api, "--paginate", endpoint + "?per_page=100")
    required = {}
    try:
        if not isinstance(rules, list) or any(not isinstance(page, list) for page in rules):
            raise ValueError(why or "invalid branch rules response")
        for page in rules:
            for rule in page:
                if rule["type"] == "required_status_checks":
                    for check in rule["parameters"]["required_status_checks"]:
                        name = check["context"]
                        if not isinstance(name, str) or not name:
                            raise ValueError("required check has no name")
                        required.setdefault(name, set()).add(check.get("integration_id") or None)
    except (KeyError, TypeError, ValueError) as exc:
        return False, f"cannot read required checks for {target}: {exc}"
    # Branch rules cover rulesets only. Read the matching classic protection rule through
    # GraphQL, which does not require the REST protection endpoint's administration access.
    classic, why = gh_json(lp.run_dir, *api, "graphql", "-f", f"query={CLASSIC_CHECKS_QUERY}",
                           "-f", f"owner={owner}", "-f", f"name={repo}",
                           "-f", f"branch=refs/heads/{target}")
    try:
        if not isinstance(classic, dict) or classic.get("errors"):
            raise ValueError(why or "invalid classic protection response")
        protection = classic["data"]["repository"]["ref"]["branchProtectionRule"]
        if protection is not None and protection["requiresStatusChecks"]:
            for check in protection["requiredStatusChecks"]:
                name = check["context"]
                if not isinstance(name, str) or not name:
                    raise ValueError("required check has no name")
                app = check["app"]
                required.setdefault(name, set()).add(app["databaseId"] if app else None)
    except (KeyError, TypeError, ValueError) as exc:
        return False, f"cannot read classic required checks for {target}: {exc}"
    if not required:
        lp.log(f"checks: {target} requires no status checks")
        return True, ""
    lp.log(f"--- checks: {target} requires {', '.join(sorted(required))}")
    head = lp.state.get("delivery_sha") or lp.state.get("head_sha")
    if not head:
        return False, "cannot verify required checks without the PR head SHA"
    with turns.waiting(lp.run_dir, "required checks") as mark:
        return _poll_checks(lp, api, owner, repo, head, required, mark)


def _poll_checks(lp, api, owner, repo, head, required, mark):
    deadline = time.monotonic() + CHECKS_CAP
    rerun = {}      # a check GitHub cancelled ran nothing: asked again until GitHub takes it
    while True:
        # The server's gh supports REST pagination but not `pr checks --json`. Read the
        # recorded commit directly, including all check-run and legacy status pages.
        data, why = gh_json(lp.run_dir, *api, "--paginate",
                            f"repos/{owner}/{repo}/commits/{head}/check-runs?filter=latest&per_page=100",
                            timeout=poll_cap(deadline))
        try:
            if not isinstance(data, list):
                raise ValueError(why or "invalid check-runs response")
            runs = [check for page in data for check in page["check_runs"]]
            latest = {}
            for check in runs:
                key = (check["name"], check["app"]["id"])
                if key not in latest or check["id"] > latest[key]["id"]:
                    latest[key] = check
            states, missing_apps, running = {}, set(), False
            for name, apps in required.items():
                matches = [check for (context, app), check in latest.items()
                           if context == name and (None in apps or app in apps)]
                states[name] = ["pending" if check["status"] != "completed" else
                                "pass" if check["conclusion"] in ("success", "neutral", "skipped")
                                else "pending" if check["conclusion"] == "cancelled"
                                else "fail" for check in matches]
                for check in matches:
                    running |= check["status"] == "in_progress"
                    if (check["conclusion"] == "cancelled" and rerun.get(check["id"]) != 0
                            and check["app"].get("slug") == "github-actions"):
                        # GitHub refuses a job's rerun while its workflow still runs: next poll
                        rc, out = gitcall.gh(lp.run_dir, *api, "-X", "POST",
                                     f"repos/{owner}/{repo}/actions/jobs/{check['id']}/rerun")
                        if gitcall.stopped(rc, out):
                            raise gitcall.Stopped(out)
                        if rc == 0 or check["id"] not in rerun:
                            lp.log(f"checks: GitHub cancelled {name}; asked it to run again"
                                   + ("" if rc == 0 else f", refused for now: {out.strip()[-200:]}"))
                        rerun[check["id"]] = rc
                if not (apps - {None}).issubset({check["app"]["id"] for check in matches}):
                    missing_apps.add(name)
                    states[name] = []  # a same-named check from another app cannot satisfy it
        except (KeyError, TypeError, ValueError) as exc:
            return False, f"cannot read required check runs: {exc}"
        latest_status = {}
        if any(None in apps for apps in required.values()):
            data, why = gh_json(lp.run_dir, *api, "--paginate",
                                f"repos/{owner}/{repo}/commits/{head}/statuses?per_page=100",
                                timeout=poll_cap(deadline))
            try:
                if not isinstance(data, list) or any(not isinstance(page, list) for page in data):
                    raise ValueError(why or "invalid statuses response")
                latest_status = {}
                for page in data:
                    for status in page:
                        name = status["context"]
                        if name not in latest_status or status["id"] > latest_status[name]["id"]:
                            latest_status[name] = status
                for name, status in latest_status.items():
                    if name in required and None in required[name] and name not in missing_apps:
                        states[name].append("pass" if status["state"] == "success" else
                                            "fail" if status["state"] in ("failure", "error") else "pending")
            except (KeyError, TypeError, ValueError) as exc:
                return False, f"cannot read required commit statuses: {exc}"
        failed = sorted(name for name, buckets in states.items()
                        if "fail" in buckets)
        if failed:
            why = f"required checks failed: {', '.join(failed)}"
            if (lp.state.get("waiting_on") or {}).get("line"):
                # Keep the check's output and details URL for the landing fixer.
                why += "\n\n" + json.dumps({
                    "check_runs": [check for check in latest.values() if check["name"] in failed],
                    "statuses": [status for name, status in latest_status.items() if name in failed]},
                    indent=2)
            return False, why
        missing = sorted(name for name, buckets in states.items() if not buckets)
        pending = sorted(name for name, buckets in states.items()
                         if any(bucket not in ("pass", "skipping") for bucket in buckets))
        if not missing and not pending:
            lp.log("checks: required checks green")
            return True, ""
        if time.monotonic() >= deadline:
            reasons = []
            if missing:
                reasons.append(f"required checks never registered: {', '.join(missing)}")
            if pending:
                reasons.append(f"required checks did not finish: {', '.join(pending)}")
            return False, "; ".join(reasons)
        delay = min(CHECKS_POLL, max(0, deadline - time.monotonic()))
        mark(delay, active=running)
        time.sleep(delay)


def wait_checks(lp, url):
    """Sit on the PR's checks until they are green.  False leaves the PR open, and says why."""
    green, why = checks(lp, url)
    if green:
        return True
    wait = lp.state.get("waiting_on") or {}
    if wait.get("line") and why.startswith("required checks failed:"):
        path = lp.run_dir / "pr-checks.log"
        path.write_text(f"{why}\nPR: {url}\n")
        lp.state["waiting_on"] = {**wait, "fix": {"line": why.splitlines()[0], "log": str(path)}}
        lp.write()
        return False
    return roundloop.note(lp, f"{why}; the PR is open at {url}", failed=True)


def rights(lp):
    """(upstream repo, this account's permission on it), or (None, None) when gh cannot say.

    A gh that ran out of time, or that was refused the login prompt it wanted, said nothing at
    all -- which is not the same as saying it does not know.  Pushing on the strength of it
    would deliver on an assumption, so that ends the delivery with its remedy instead.
    """
    rc, out = gitcall.gh(lp.wt, "repo", "view", "--json", "nameWithOwner,viewerPermission")
    if gitcall.stopped(rc, out):
        raise gitcall.Stopped(out)
    try:
        data = json.loads(out) if rc == 0 else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict) or not data.get("nameWithOwner"):
        lp.log(f"WARN gh repo view could not say whether this account may push: {out[-200:]}")
        return None, None
    return data["nameWithOwner"], data.get("viewerPermission")


def fork_and_pr(lp, target_branch, upstream_repo, permission):
    """No push rights on origin: push the branch to a fork and open the PR upstream from there.

    The run ends `waiting for the maintainer` -- a PASS, not merged, and not a failure: merging
    is somebody else's decision now, and `ak watch` follows what they decide.
    """
    require_review_pass(lp)
    branch = lp.state["branch"]
    lp.log(f"--- merge: {permission or 'no'} permission on {upstream_repo}; pushing to a fork")
    if FORK_REMOTE not in gitcall.git(lp.wt, "remote", check=False).split():
        # --remote-name keeps `origin` pointing upstream, which is what the diff and the PR are
        # against; an existing fork is reused, gh only adds the remote for it
        rc, out = gitcall.gh(lp.wt, "repo", "fork", "--remote", "--remote-name", FORK_REMOTE)
        if rc != 0:
            if gitcall.stopped(rc, out):
                raise gitcall.Stopped(out)
            return roundloop.note(lp, f"gh repo fork failed: {out[-400:]}", failed=True)
    rc, out = gitcall.git_out(lp.wt, "push", "--force-with-lease", FORK_REMOTE,
                              _refspec(lp.state["review"]["head_sha"], branch))
    if rc != 0:
        return roundloop.note(lp, f"pushing {branch} to the fork failed: {out[-400:]}", failed=True)
    lp.log(f"--- merge: pushed {branch} to {FORK_REMOTE}")
    _track(lp, FORK_REMOTE)
    if not lp.state.get("pr"):
        rc, me = gitcall.gh(lp.run_dir, "api", "user", "-q", ".login")
        # classify before reducing to the last line: the remedy tool_run appends is the last
        # line, and it matches none of PROMPTED's patterns, so a refused prompt checked after
        # the reduction would never read as the stop it is
        if gitcall.stopped(rc, me):
            raise gitcall.Stopped(me)
        me = me.strip().splitlines()[-1] if me.strip() else ""
        if rc != 0 or not me:
            return roundloop.note(lp, f"gh api user could not say whose fork this is: {me[-200:]}",
                        failed=True)
        path = lp.run_dir / "pr-body.md"
        path.write_text(pr_body(lp.state))
        rc, out = gitcall.gh(lp.wt, "pr", "create", "--repo", upstream_repo, "--base", target_branch,
                     "--head", f"{me}:{branch}", "--title", lp.state["title"],
                     "--body-file", str(path))
        found = PR_URL.search(out)
        if not found:
            if gitcall.stopped(rc, out):
                raise gitcall.Stopped(out)
            return roundloop.note(lp, f"gh pr create on {upstream_repo} failed: {out[-400:]}", failed=True)
        lp.state["pr"] = found.group(0)
        lp.log(f"--- merge: PR {lp.state['pr']}" + (" (already open)" if rc != 0 else ""))
    elif not refresh_pr_body(lp):
        return False
    lp.state["foreign"] = True
    return roundloop.note(lp, "waiting for the maintainer")


def add_suite_trailer(lp, message, trailer):
    # Older merges can also carry a stamp from the retired lane of looks alone.
    message = re.sub(r"(?im)^(Suite-(Passed|Follows)-Tree|Looks-Alone-Tree)[ \t]*:.*\n?", "",
                     message).rstrip()
    if not trailer:
        return message
    # Keep existing attribution in the trailer block Git and GitHub recognize.
    path = lp.run_dir / "merge-body.txt"
    path.write_text(message)
    return gitcall.git(lp.wt, "interpret-trailers", "--no-divider", "--where", "end",
               "--if-exists", "replace", "--trailer", trailer, str(path))


def _suite_trailer(lp, head):
    if (lp.state.get("waiting_on") or {}).get("behind"):
        tree = gitcall.git(lp.wt, "rev-parse", f"{head}^{{tree}}")
        return f"Suite-Follows-Tree: {tree}"
    checked = lp.state.get("final_check") or {}
    tree = checked.get("tree_sha")
    suite = gitcall.declared_suite(lp.wt, lp.target, ref=lp.state.get("target_sha"))
    # A tree landed over the target's own red tests (`land.red_part`) passed no whole suite.
    if (suite and checked.get("suite") == suite and not checked.get("over")
            and checked.get("tested", tree) == tree and checked.get("outcome") == "passed"
            and checked.get("sha") == head and tree
            and tree == gitcall.git(lp.wt, "rev-parse", f"{head}^{{tree}}")):
        return f"Suite-Passed-Tree: {tree}"


def merge_body(lp, head, url=None):
    """GitHub's body with the suite's stamp for `head`, or [] to leave it to GitHub."""
    if body := _suite_trailer(lp, head):
        if url:
            # An explicit body replaces GitHub's defaults, including co-author credit.
            parts = pr_parts(url)
            if parts is None:
                lp.log(f"WARN cannot read the merge commit body for {url}; merging without suite trailer")
                return []
            api, owner, name, number = parts
            try:
                default, why = gh_json(
                    lp.run_dir, *api, "graphql", "-f",
                    "query=query($owner:String!,$name:String!,$number:Int!,$method:PullRequestMergeMethod!){"
                    "repository(owner:$owner,name:$name){pullRequest(number:$number){"
                    "viewerMergeBodyText(mergeType:$method)}}}",
                    "-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={number}",
                    "-f", f"method={(lp.state.get('merge_method') or 'squash').upper()}",
                    "-q", ".data.repository.pullRequest.viewerMergeBodyText | tojson")
            except gitcall.Stopped as exc:
                # A failed body query loses only the stamp. The reviewed head stays pinned.
                default, why = None, str(exc)
            if not isinstance(default, str):
                lp.log(f"WARN could not read the merge commit body for {url}: "
                       f"{why or 'GitHub returned no body text'}; merging without suite trailer")
                return []
            body = add_suite_trailer(lp, default, body)
        return ["--body", body]
    return []


def require_review_pass(lp):
    if not transitions.review_pass(lp.state, lp.cfg):
        raise turns.Exhausted("delivery requires a successful reviewer allowed by the model policy; "
                        "resume the run to obtain review")
    if not roundloop.current_review(lp):
        raise turns.Exhausted("delivery requires done-when and review of the current commit; "
                        "resume the run to obtain review")


def _missing_health(lp, tip):
    """A task needs the project's contract even when it targets another branch.
    A PR review can itself repair that contract."""
    if lp.state.get("review_pr"):
        return None
    env = {**gitcall.project_env(lp.wt), **gitcall.LOCAL_OBJECTS, "GIT_NO_REPLACE_OBJECTS": "1"}
    rules = gitcall.ref_tip(lp.wt, config.RULES_REF, check=False, env=env)

    def declared(sha):
        return (_COMMIT_OID.fullmatch(sha or "")
                and gitcall.front_value(gitcall.agents_text(lp.wt, sha, env), "health") is not None)

    if not declared(rules):
        return config.RULES_REF
    if tip != rules:
        # A stale tracking ref cannot vouch for the default's pinned tip. Other
        # branches inherit the project's health contract, even if they predate it.
        default = gitcall.git(lp.wt, "symbolic-ref", "-q", config.RULES_REF, check=False, env=env)
        target = f"refs/remotes/origin/{lp.target.removeprefix('origin/')}"
        if default.startswith("refs/remotes/origin/") and default != target:
            return None
        if not declared(tip):
            return lp.target or "the target"


def require_health(lp, tip=None):
    if ref := _missing_health(lp, tip or lp.state.get("target_sha")):
        why = (f"AGENTS.md on {ref} needs a health: line before delivery. "
               "Set the command that checks the live product, or health: none where nothing is live.")
        raise turns.Blocked(why, f"## Blocked\n\n{why}")


def gh_json(cwd, *args, timeout=None, once=False):
    """The parsed JSON a gh command prints, or None with the reason why not.

    A stop is never an empty answer: a timeout, or a prompt it was refused, raises Stopped,
    so no caller can deliver on the strength of a gh that said nothing at all.
    """
    rc, out = gitcall.gh(cwd, *args, timeout=timeout, once=once)
    if gitcall.stopped(rc, out):
        raise gitcall.Stopped(out)
    if rc != 0:
        return None, out[:400] or "gh timed out"
    try:
        return (config.json_pages(out) if "--paginate" in args else json.loads(out)), ""
    except ValueError as exc:
        return None, f"gh printed no JSON ({exc}): {out[-200:]}"


MERGE_METHODS = {"squash": "--squash", "merge": "--merge", "rebase": "--rebase"}
# the race a merge can lose to a merge to the target between the push and this call; the
# answer is a retry, never an ending -- see `do_merge`
BASE_BRANCH_MODIFIED = re.compile(r"Base branch was modified", re.I)
# the same answer about the head right after delivery pushed it: GitHub has not yet taken the
# push in, and the re-check ends the run if the head really moved
HEAD_BRANCH_MODIFIED = re.compile(r"Head branch was modified", re.I)
# GitHub's own server failing the call, which its answer says to resubmit: the merge may or
# may not have gone through, so it is re-checked and retried like the race above
GITHUB_5XX = re.compile(r"status code: 5\d\d|HTTP 5\d\d|Bad Gateway|Gateway Timeout|"
                        r"Service Unavailable|couldn't respond to your request in time", re.I)
# GitHub answering that it is still making a merge of the PR, as one a 5xx answered may be:
# re-checked and retried like the 5xx, so the merge it finishes counts and one it drops is
# asked for again
MERGE_IN_PROGRESS = re.compile(r"Merge already in progress", re.I)
# GitHub refusing a push for a reason of its own (`! [remote rejected] HEAD -> b (failed)`),
# which the same push went through a minute later: tried again -- see `git_push`.  The lease's
# refusal is git's own `! [rejected] ... (stale info)` and ends the run at once
REMOTE_REJECTED = re.compile(r"^.*\[remote rejected\].*$", re.M)
GITHUB_RETRIES = 3     # how often any of them is waited out and tried again
# GitHub refusing a head pushed seconds before, while it has not yet worked out whether it
# merges: its state is asked again while UNKNOWN, and a PR it then calls CLEAN is tried once
# more -- see `do_merge`
NOT_MERGEABLE = re.compile(r"Pull Request is not mergeable", re.I)


# --- the merge pipeline: PASS -> origin -> a PR -> its checks -> merged -----


_COMMIT_OID = re.compile(r"(?!0+$)(?:[0-9a-f]{40}|[0-9a-f]{64})")
# `git revert` writes "This reverts commit <full id>." (or ", reversing ..." on a merge commit).
REVERT_COMMIT = re.compile(r"\bThis reverts commit ((?:[0-9a-f]{40}|[0-9a-f]{64}))(?![0-9a-fA-F])")


def landed(url, origin, sha, target, source, current, *, revert):
    """Does this REST reply confirm the delivery for adding revert instructions or deleting
    the branch? A reviewed source pins both the branch and its repository before the merge."""
    def commit(value):
        return isinstance(value, str) and _COMMIT_OID.fullmatch(value)

    try:
        merge = current["merge_commit_sha"]
        return (type(revert) is bool and _matches_source(url, origin, target, source, current, revert=revert)
                and type(current["number"]) is int and current["number"] > 0
                and str(current["number"]) == _pr_slug(url)[-1] and current["state"] == "closed"
                and current["merged"] is True and bool(commit(merge) and commit(sha)) and len(merge) == len(sha)
                and current["head"]["sha"] == sha
                and (not revert or current["body"] is None or sendable(current["body"])))
    except (KeyError, TypeError, ValueError):
        return False


def sendable(value):
    return isinstance(value, str) and not re.search(r"[\0\ud800-\udfff]", value)


def _head_ref(ref):
    # Git excludes ASCII controls and spaces, but takes Unicode, including joiners.
    return (sendable(ref) and not ref.endswith(".") and ".." not in ref and "@{" not in ref
            and not re.search(r"[\x00-\x20\x7f~^:?*\\[]", ref)
            and all(part and not part.startswith(".") and not part.endswith(".lock")
                    for part in ref.split("/")))


def _matches_source(url, origin, target, source, current, *, revert):
    def branch(ref):
        return _head_ref(ref) and ref.strip() and ref != "HEAD" and not ref.startswith("-")

    def endpoint(web, *, checkout=False):
        # remote_key ignores ports across Git transports. Two HTTPS ports can serve different repos.
        host = web.netloc.rsplit("@", 1)[-1] if checkout else web.netloc
        if not re.fullmatch(r"[\w.-]+(?::[0-9]+)?", host, re.ASCII) or web.port == 0:
            raise ValueError
        return web.hostname, web.port or 443

    def pull(address):
        parsed = _pr_slug(address)
        if parsed is None:
            raise ValueError
        pr, owner, name, number = parsed
        return endpoint(pr), f"{owner}/{name}".lower(), number

    def identity(repo):
        name, clone = repo["full_name"], repo["clone_url"]
        if (not isinstance(name, str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", name, re.ASCII)
                or any(part in (".", "..") for part in name.split("/"))
                or not sendable(clone)):
            raise ValueError
        # GitHub ignores case. Two bare origins on disk can share the entire owner/name.
        if clone.startswith("/"):
            if not clone.rstrip("/").removesuffix(".git").lower().endswith(f"/{name.lower()}"):
                raise ValueError
            return name.lower(), clone
        web = urlsplit(clone)
        if endpoint(web) != server or clone.lower() != f"https://{web.netloc}/{name}.git".lower():
            raise ValueError
        return name.lower(), remote_key(clone)

    try:
        server, slug, number = pull(url)
        if "html_url" in current and pull(current["html_url"]) != (server, slug, number):
            return False
        if not sendable(origin):
            return False
        # A relative path can itself spell the normalized host/owner/name.
        if not origin.startswith("/"):
            if not re.fullmatch(r"(?:https://|ssh://|[^/:\s]+:(?!//))[^\s?#]+", origin):
                return False
            remote = urlsplit(origin)
            if remote.port == 0 or (remote.scheme == "https" and endpoint(remote, checkout=True) != server):
                return False
        ours = gitcall.owner_name(origin), origin if origin.startswith("/") else remote_key(origin)
        base, head = current["base"], current["head"]
        if ours[0] != slug or identity(base["repo"]) != ours:
            return False
        if not branch(target) or base["ref"] != target:
            return False
        if isinstance(source, str):
            ref, expected = source, ours
        else:
            ref, expected = source["ref"], identity(source["repo"])
        if not branch(ref) or head["ref"] != ref:
            return False
        fork = expected[0] != ours[0]
        if fork:
            # A fork can share the target's branch name, and may since have been deleted.
            return revert and (current["state"] == "closed" if head["repo"] is None
                               else identity(head["repo"]) == expected)
        return ref != target and expected == ours and identity(head["repo"]) == ours
    except (KeyError, TypeError, ValueError):    # missing fields, wrong JSON shapes, bad URLs or UTF-8
        return False


def delivery_source(state):
    """The original source for landed. A retry cannot supply a missing reviewed pin."""
    if state.get("delivery_conflict") or not state.get("delivery_origin", True):
        return None
    if state.get("review_pr"):
        source = state.get("delivery_source")
        return source if isinstance(source, dict) and _head_ref(source.get("ref")) else None
    return state.get("branch") if _head_ref(state.get("branch")) else None


def _origin(lp, *, strict=False):
    if not getattr(lp, "wt", None):
        return None
    args = (lp.wt, "remote", "get-url", "origin")
    try:
        if lp.state.get("review_pr"):
            # A rewrite can expose a private URL. Substituting the checkout's URL could
            # authorize deleting the same branch in a different repository.
            env = dict(GIT_CONFIG_COUNT=None, GIT_CONFIG_PARAMETERS=None,
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
            origin = gitcall.git(*args, decode=os.fsdecode)
            if not sendable(origin) or origin != gitcall.git(*args, env=env, decode=os.fsdecode):
                return None
            origin = origin.removesuffix("\n")
        else:
            origin = gitcall.git(*args)
        # A PR URL can corroborate an unpinned network origin, never a local path.
        if origin.startswith("/"):
            return None if lp.state.get("delivery_sha") or lp.state.get("pushed") else origin
        return None if not origin or re.search(r"[?#]", origin) else re.sub(r"^([^:/]+://)?[^/]*@", r"\1", origin)
    except (config.Error, OSError):
        if strict:
            raise
        return None


def source_conflict(state, current):
    target = (state.get("target") or state.get("base") or "").removeprefix("origin/")
    return (state.get("delivery_sha") and not state.get("delivery_conflict")
            and not _matches_source(state.get("pr") or state.get("review_pr"),
                                    state.get("delivery_origin"), target,
                                    delivery_source(state), current, revert=True))


def observe_delivery(lp):
    if "delivery_origin" not in lp.state and not lp.state.get("review_pr"):
        lp.state["delivery_origin"] = _origin(lp)

    def observe(current):
        if source_conflict(lp.state, current):
            lp.state["delivery_conflict"] = True
            lp.write()
    return observe


def owe_suite(state, repo):
    """Where `state`'s run lands ahead of the whole suite (`behind` beside its `land`), its line
    owes the target's tip, as `repo`'s origin has it, that suite."""
    wait = state.get("waiting_on") or {}
    if wait.get("behind") and (turn := saved_turn_path(wait.get("line"))):
        target = (state.get("target") or state["base"]).removeprefix("origin/")
        try:
            tip = remote_tip(repo, "origin", f"refs/heads/{target}")[1]
        except (OSError, config.Error):
            tip = None      # the merge stands and is owed whatever origin answers
        behind.owe(turn, tip, state["run_id"])


def _reverted_commits(git_dir, bases, out):
    """Target commits named by reverts in `git log -z --topo-order --format=%H%n%B` that stay undone.

    A rebase rewrites branch commit IDs without rewriting `This reverts commit <old id>` in a
    later reapply commit, so a target outside `bases` is followed through its own commit message
    (or matched by `Reapply "..."` subject if the old object is gone) to cancel its revert.
    """
    commits = [(oid.strip(), msg) for entry in out.split("\0")
               if "\n" in entry for oid, _, msg in (entry.partition("\n"),)
               if _COMMIT_OID.fullmatch(oid.strip())]
    messages = dict(commits)
    positions = {oid: i for i, (oid, _) in enumerate(commits)}
    ancestor_cache, body_cache = {}, {}

    def on_target(oid):
        if oid not in ancestor_cache:
            ancestor_cache[oid] = any(
                gitcall.git_out(git_dir, "merge-base", "--is-ancestor", oid, base,
                                timeout=10, env=gitcall.LOCAL_OBJECTS)[0] == 0
                for base in bases)
        return ancestor_cache[oid]

    def commit_msg(oid):
        if oid in messages:
            return messages[oid]
        if oid not in body_cache:
            rc, text = gitcall.git_out(git_dir, "show", "-s", "--format=%B", f"{oid}^{{commit}}",
                                       timeout=10, env=gitcall.LOCAL_OBJECTS)
            body_cache[oid] = text if rc == 0 else None
        return body_cache[oid]

    def reapply_match(msg, after_index):
        first = msg.splitlines()[0].strip() if msg else ""
        if first.startswith('Reapply "') and first.endswith('"'):
            wanted = f'Revert "{first[9:-1]}"'
        elif first.startswith('Revert "') and first.endswith('"'):
            wanted = first[8:-1].replace('\\"', '"')
        else:
            return None
        return next(((i, oid) for i, (oid, earlier) in enumerate(commits[after_index + 1:], after_index + 1)
                     if earlier and earlier.splitlines()[0].strip() == wanted), None)

    net = {}

    def apply(target, sign, seen, src_msg=None, index=-1):
        if not target.strip("0") or target in seen:
            return
        if target not in messages and on_target(target):
            net[target] = net.get(target, 0) + sign
            return
        body = commit_msg(target)
        if body is None and index >= 0 and (matched := reapply_match(src_msg, index)):
            apply(matched[1], sign, seen | {target}, messages[matched[1]], matched[0])
            return
        nested = REVERT_COMMIT.findall(body) if body else []
        if nested:
            for inner in nested:
                apply(inner, -sign, seen | {target}, body, positions.get(target, -1))
        elif target not in messages:
            net[target] = net.get(target, 0) + sign

    for idx, (oid, msg) in enumerate(commits):
        for target in REVERT_COMMIT.findall(msg):
            apply(target, -1, {oid}, msg, idx)
    return [commit for commit, count in net.items() if count < 0]


def _mark_reverted(state, repo, sha, target, log=None):
    """Record who took out any earlier run whose merge commit `sha` reverts; never fails a merge."""
    if not isinstance(sha, str) or not sha or sha.startswith("-"):
        return
    run_id = state.get("run_id")
    emit = (log if log is not None else
            gitcall.logger(config.RUNS / run_id) if isinstance(run_id, str) and run_id
            and (config.RUNS / run_id).is_dir() else gitcall.say)
    label = run_id or sha[:12]

    def warn(text):
        try:
            emit(f"WARN revert notice: {text}")
        except OSError:
            pass

    git_dir = repo if repo and Path(repo).is_dir() else state.get("repo")
    bases = [ref for ref in dict.fromkeys((state.get("base_sha"), state.get("target_sha")))
             if isinstance(ref, str) and ref and not ref.startswith("-")]
    if not bases and isinstance(ref := state.get("target") or state.get("base"), str) and ref and not ref.startswith("-"):
        bases = [ref]
    if not git_dir or not Path(git_dir).is_dir() or not bases:
        why = "checkout is unavailable" if not git_dir or not Path(git_dir).is_dir() else "no base commit recorded"
        return warn(f"cannot read commits for {label}: {why}")
    try:
        rc, out = gitcall.git_out(git_dir, "log", "-z", "--topo-order", "--format=%H%n%B",
                                  sha, "--not", *bases, "--", timeout=10, env=gitcall.LOCAL_OBJECTS)
        if rc != 0:
            return warn(f"cannot read commits for {label}: {out[-200:]}")
        reverted = _reverted_commits(git_dir, bases, out)
    except (config.Error, OSError) as exc:
        return warn(f"cannot read commits for {label}: {exc}")
    if not reverted or not isinstance(run_id, str) or not run_id:
        return
    by_title = " ".join((state.get("title") or "").split())
    for commit, undone_id in history.merged_runs(reverted, log=emit):
        undone_dir = config.RUNS / undone_id
        if (undone_id == run_id or Path(undone_id).name != undone_id or undone_id in (".", "..")
                or not (undone_dir / "run.json").is_file()):
            continue
        try:
            with handback.delivery_lock(undone_dir):
                undone = run_record.read_state(undone_dir)
                if undone and not undone.get("undone"):
                    handback.mark_delivery(undone_dir, undone, undone={
                        "by": run_id, "title": by_title, "commit": commit, "target": target,
                        "typed": None, "notified": None})
        except (config.Error, OSError, TypeError, ValueError) as exc:
            warn(f"cannot mark reverted run {undone_id}: {exc}")


def mark_merged(state, repo, sha, log=None):
    """Put on `state`, for the caller to save, that its delivery of `sha` merged, with what proving
    it live stands on; what the merge owes is kept before that, so a crash loses nothing."""
    from . import watch  # here, not at the top: it reaches run
    owe_suite(state, repo)
    state.update(merged=True, **watch.merge_record(repo, sha))
    _mark_reverted(state, repo, sha, watch.after_merge_target(state), log=log)


def merged(lp, url, method, upstream, current=None):
    """Record the PR as merged, with what proving it live stands on, then delete its head
    branch; True, for the merge step to return.

    `current` is the merged PR as GitHub described it to the check that found the merge done.
    Without it, this run's own merge call made the merge: GitHub is asked for the PR, and the
    PR told how to revert it.  Every call after the merge is tried `once`: a failure is
    logged, never waited out or retried, as the merge stands whatever they answer."""
    mark_merged(lp.state, lp.wt, lp.state.get("delivery_sha"), log=lp.log)
    lp.write()
    lp.log(f"--- merge: merged {url} with --{method}")
    own, origin, why = current is None, None, ""
    try:
        if own:
            api, owner, repo, number = pr_parts(url) or ("", "", "", "")
            if not api:
                raise config.Error(f"not a PR URL: {url}")
            current, why = gh_json(lp.run_dir, *api, f"repos/{owner}/{repo}/pulls/{number}", once=True)
        if isinstance(current, dict):
            origin = lp.state["delivery_origin"] if "delivery_origin" in lp.state else _origin(lp, strict=True)
    except (OSError, config.Error) as exc:     # a stopped gh or git too
        why = why or str(exc)
    revert = own and method != "rebase"     # a rebase lands a commit per commit
    sha, target = lp.state.get("delivery_sha"), upstream.removeprefix("origin/")
    source = delivery_source(lp.state)
    can_revert = revert and landed(url, origin, sha, target, source, current, revert=True)
    can_delete = landed(url, origin, sha, target, source, current, revert=False)
    if can_revert:
        say_how_to_revert(lp, url, method, current)
    elif revert and can_delete:
        lp.log(f"WARN could not add how to revert it to {url}: "
               f"{why or 'GitHub returned no usable PR description'}")
    if can_delete:
        delete_head(lp, url, current)
    elif not can_revert and not (
            not revert and isinstance(current, dict)
            and landed(url, origin, sha, target, source, {**current, "body": ""}, revert=True)):
        lp.log(f"WARN left the description and head branch of {url} as they are: "
               f"{why or f'could not confirm GitHub merged this delivery into {upstream}'}")
    return True


def _delete_target(url, current):
    try:
        parts = pr_parts(url)
        if parts is None:
            return None
        api, owner, repo, _ = parts
        head, base = current["head"], current["base"]
        head_repo, base_repo = head["repo"], base["repo"]
        if not all(isinstance(x, dict) for x in (head, base, head_repo, base_repo)):
            return None
        repo_id, ref, sha, slug = head_repo["node_id"], head["ref"], head["sha"], f"{owner}/{repo}".lower()
    except (KeyError, TypeError, ValueError):
        return None
    if (not isinstance(repo_id, str) or repo_id != base_repo.get("node_id")
            or not re.fullmatch(r"[A-Za-z0-9_][\w+/=-]*", repo_id, re.ASCII)
            or any("full_name" in r and (not isinstance(r["full_name"], str) or r["full_name"].lower() != slug)
                   for r in (head_repo, base_repo))
            or not _head_ref(ref) or ref == "HEAD" or ref.startswith("-") or ref == base.get("ref")
            or not isinstance(sha, str) or not re.fullmatch(r"(?!0{40})[0-9a-f]{40}", sha)):
        return None
    return api, repo_id, ref, sha, head_repo.get("clone_url")


def _deleted_ref(rc, out):
    try:
        body = json.loads(out) if rc == 0 and isinstance(out, str) else None
    except ValueError:
        return False
    updated = (body["data"].get("updateRefs") if isinstance(body, dict) and "errors" not in body
               and isinstance(body.get("data"), dict) else None)
    return (isinstance(updated, dict) and "clientMutationId" in updated
            and (updated["clientMutationId"] is None or isinstance(updated["clientMutationId"], str)))


def delete_head(lp, url, current):
    """Delete the head branch of the merged PR `current` atomically at its confirmed SHA,
    in the PR's own repository only, never a fork's and never a branch advanced since merge.
    ak's own call, not `gh pr merge --delete-branch`: gh exits 1 on a merge that went through
    whenever its delete fails, and then nothing says the merge call made the merge.  A branch
    already gone, as GitHub's own delete on merge leaves it, is no failure; a failed or
    refused delete leaves the branch.

    The warning names at most the HTTP status of gh's refusal, never its words, which can
    carry anything a provider says."""
    status = None
    target = _delete_target(url, current)
    if target is not None:
        api, repo_id, ref, sha, clone_url = target
        try:
            rc, out = gitcall.gh(
                lp.run_dir, *api, "graphql",
                "-f", f"query={DELETE_HEAD_MUTATION}",
                "-f", f"repositoryId={repo_id}",
                "-f", f"name=refs/heads/{ref}",
                "-f", f"beforeOid={sha}",
                "-f", f"afterOid={'0' * 40}",
                once=True)
            if _deleted_ref(rc, out):
                return
            # whether it is gone is git's answer, never the words of GitHub's refusal
            if sendable(clone_url) and clone_url:
                read, tip, _ = remote_tip(lp.run_dir, clone_url, f"refs/heads/{ref}")
                if read == 0 and not tip:
                    return
            # gh's terminal `(HTTP 500)`, else a leading `HTTP 500:`; a timeout or exit 0 has neither
            status = bool(rc) and isinstance(out, str) and (
                re.search(r"\(HTTP ([45][0-9][0-9])\)\Z", out)
                or re.match(r"HTTP ([45][0-9][0-9])(?::|\Z)", out))
        except (OSError, config.Error):     # a stopped gh or git too
            status = None
    lp.log(f"WARN could not delete the head branch of {url}: "
           f"{'HTTP ' + status[1] if status else 'no HTTP status to report'}")


def say_how_to_revert(lp, url, method, current):
    """Append `## How to revert` to the description of the PR this run's own merge call just
    merged, `current` as GitHub describes it now: the command undoing the one
    commit that merge made on the target.  Only that call knows how the PR landed, so a merge
    found done any other way gets none, nor does a rebase, which lands a commit per commit.  A
    reviewed PR keeps its author's description, never the one `pr_body` writes, so `## Final
    check` goes ahead of it there."""
    try:
        parts = pr_parts(url)
        if parts is None:
            raise config.Error(f"not a PR URL: {url}")
        api, owner, repo, number = parts
        revert = f"git revert {'-m 1 ' if method == 'merge' else ''}{current['merge_commit_sha']}"
        checked = (f"\n\n## Final check\n\n{handback.final_check_line(lp.state, lp.cmds)}"
                   if lp.state.get("review_pr") else "")
        body = github_body((current["body"] or "").rstrip(), lp.run_dir.name,
                           f"{checked}\n\n## How to revert\n\n```bash\n{revert}\n```\n")
        rc, out = gitcall.gh(lp.run_dir, *api, "-X", "PATCH", f"repos/{owner}/{repo}/pulls/{number}",
                             "-f", f"body={body}", once=True)
        if rc != 0:
            raise config.Error(out[-400:] or "gh timed out")
    except (OSError, config.Error) as exc:     # a stopped gh too: the merge is done whatever it answers
        lp.log(f"WARN could not add how to revert it to {url}: {exc}")


def is_delivery(lp, current, upstream):
    """Is this PR (`pr_head`) still this run's delivery: the reviewed head, aimed at `upstream`?"""
    head, base = (current.get("head"), current.get("base")) if isinstance(current, dict) else (None, None)
    sha = lp.state.get("delivery_sha")
    return (isinstance(head, dict) and isinstance(base, dict) and isinstance(sha, str) and bool(sha)
            and head.get("sha") == sha and base.get("ref") == upstream.removeprefix("origin/"))


def merged_anyway(lp, url, upstream, rc, out, current=None):
    """Did GitHub merge this delivery whatever `gh pr merge` answered (`rc`, `out`)?  Records it
    when it did, logging that answer, so whether GitHub, gh or ak failed the call shows.

    A 5xx or a stopped call may have merged it.  Only `merged` says so -- mergeability is
    never the outcome -- and only a merge of the delivery into its target is this run's work:
    a head another writer replaced, or a PR retargeted and merged elsewhere, is not.
    """
    if current is None:
        try:
            current = pr_head(lp.run_dir, url, observe=observe_delivery(lp))
        except gitcall.Stopped:
            raise
        except config.Error:
            return False
    if not (isinstance(current, dict) and current.get("merged") is True
            and is_delivery(lp, current, upstream)):
        return False
    answered = "stopped" if rc is None else f"exited {rc}"     # a stop's words are its output
    lp.log(f"WARN gh pr merge {answered}, yet GitHub merged the PR: {out[-400:]}")
    return merged(lp, url, lp.state["merge_method"], upstream, current)


def do_merge(lp, url, upstream):
    """Merge the PR, integrating once more if origin moved under it while the checks ran.

    Task runs and a seat's own PR (`merge_own_pr`) both end here: a rule on what may merge
    holds on both paths, and a guard on one alone is a bypass.

    `gh pr merge` answering `Base branch was modified` is a race with a merge to the
    target between the push and this call, not an ending: the answer is re-fetched, the
    PR is re-checked to still be mergeable, and the merge is tried again -- three times,
    with a growing wait -- and only then does the run park `waiting` with the reason,
    retried after the next merge to the target.  GitHub answering with a 5xx of its own
    takes the same road, and a merge it went through with anyway counts as merged; so do
    `Merge already in progress`, a merge GitHub is still making, and
    `Head branch was modified` straight after the delivery's own push, which the re-check
    ends only when git shows the PR head is another commit (`pr_head`).  After `Pull Request
    is not mergeable`, GitHub is asked again while it reports the PR's state UNKNOWN, up to
    GITHUB_RETRIES times, and a PR it then calls CLEAN is tried once more.  Work
    that passed review is never thrown away over one lost race or one bad answer.
    """
    method = lp.state["merge_method"]
    observe = observe_delivery(lp)

    def reintegrate():
        if not roundloop.integrate(lp, upstream):
            return False
        require_health(lp)
        return True

    raced = 0
    retried_clean = reintegrated = False
    while True:
        ready, lost = True, False
        while True:
            require_review_pass(lp)
            if lp.state["review"].get("head_sha") != lp.state["delivery_sha"]:
                return roundloop.note(lp, "the delivery SHA is not the tested and reviewed commit", failed=True)
            if ready:
                if (lp.state.get("waiting_on") or {}).get("line"):
                    if not _line_target_ready(lp, upstream, fetch=True):
                        return False
                body = [] if method == "rebase" else merge_body(lp, lp.state["delivery_sha"], url)
                rc, out = gitcall.gh(lp.run_dir, "pr", "merge", url, MERGE_METHODS[method],
                             "--match-head-commit", lp.state["delivery_sha"], *body)
            if rc == 0 or gitcall.stopped(rc, out):
                break
            if BASE_BRANCH_MODIFIED.search(out or ""):
                cause = "the base branch was modified under the merge"
            elif HEAD_BRANCH_MODIFIED.search(out or ""):
                cause = "GitHub had not yet taken the pushed head"
            elif GITHUB_5XX.search(out or ""):
                cause = "GitHub failed the merge call"
            elif MERGE_IN_PROGRESS.search(out or ""):
                cause = "GitHub was still making a merge of the PR"
            else:
                break
            if raced >= GITHUB_RETRIES:
                lost = True
                break
            raced += 1
            delay = turns.transient_delay(raced)
            lp.log(f"WARN {cause}; re-fetching, re-checking and retrying in {delay}s "
                   f"({raced}/{GITHUB_RETRIES})")
            _wait_out(lp, delay)
            if not roundloop.fetch_origin(lp):
                return False
            try:
                current = pr_head(lp.run_dir, url, observe=observe)
            except gitcall.Stopped:
                raise
            except config.Error as exc:
                return roundloop.note(lp, f"could not re-check the PR: {exc}", failed=True)
            if not is_delivery(lp, current, upstream):
                return roundloop.note(lp, "PR head or target changed since PASS; a new run is required",
                            failed=True)
            if merged_anyway(lp, url, upstream, rc, out, current):
                return True
            if current.get("state") != "open":
                return roundloop.note(lp, "PR is closed without a merge", failed=True)
            # A moving target can change both the patch and its checks. Reuse the same
            # integration path as a BEHIND retry before authorizing the new head.
            head = lp.state["delivery_sha"]
            if (lp.state.get("waiting_on") or {}).get("line"):
                if not _line_target_ready(lp, upstream, fetch=False):
                    return False
            elif not reintegrate():
                return False
            if gitcall.git(lp.wt, "rev-parse", "HEAD") != head:
                if not roundloop.final_check(lp, upstream) or not push(lp) or not wait_checks(lp, url):
                    return False
                if not refresh_pr_body(lp):
                    return False
                ready = True
            else:
                # GitHub may still be computing mergeability. An unconfirmed answer
                # uses the remaining retries to re-check before authorizing a merge.
                ready = current.get("mergeable") is True
        if rc == 0:
            return merged(lp, url, method, upstream)
        if lost:
            # the last attempt's 5xx may have merged too, and no re-check followed it
            if merged_anyway(lp, url, upstream, rc, out):
                return True
            return roundloop.park_waiting(
                lp, f"gh pr merge --{method} failed after {GITHUB_RETRIES} retries: {cause}; "
                    f"the PR is open at {url}", upstream,
                gitcall.upstream_tip(lp.wt, upstream, check=False) or None)
        refused = bool(NOT_MERGEABLE.search(out or ""))
        with turns.waiting(lp.run_dir, "GitHub mergeability") as mark:
            for polled in range(GITHUB_RETRIES + 1):
                if polled:
                    mark(CHECKS_POLL)
                    time.sleep(CHECKS_POLL)     # GitHub still working out a head pushed just now
                vrc, why = gitcall.gh(lp.run_dir, "pr", "view", url, "--json", "mergeStateStatus",
                                      "-q", ".mergeStateStatus")
                if not refused or vrc != 0 or why != "UNKNOWN":
                    break
        if gitcall.stopped(rc, out) or gitcall.stopped(vrc, why):
            # a merge that stopped may still have gone through server-side
            if merged_anyway(lp, url, upstream, rc, out):
                return True
            raise gitcall.Stopped(out if gitcall.stopped(rc, out) else why)
        if why == "CLEAN" and refused and not retried_clean:
            retried_clean = True
            lp.log("WARN GitHub called the PR not mergeable, then CLEAN: it had not yet worked "
                   "out the head just pushed; retrying the merge")
            continue
        if why not in ("BEHIND", "DIRTY") or reintegrated:
            break
        lp.log(f"WARN the PR is {why}; taking {upstream} in once more and retrying the merge")
        if (lp.state.get("waiting_on") or {}).get("line"):
            return rejoin_line(lp, upstream, f"the PR is {why}")
        reintegrated = True
        # the retry pushes a new head, so its checks are a new run: wait them out again rather
        # than merging on the strength of the ones that passed for the commit just replaced --
        # and its `# once` commands too, which have only ever run on that commit
        if not (reintegrate() and roundloop.final_check(lp, upstream) and push(lp) and wait_checks(lp, url)):
            return False
        if not refresh_pr_body(lp):
            return False
    if merged_anyway(lp, url, upstream, rc, out):
        return True
    return roundloop.note(lp, f"gh pr merge --{method} failed"
                    f"{f' with the PR {why}' if why else ''}; the PR is open at {url}: {out[-400:]}",
                failed=True)


# a landing's failures, each counted apart and each bounded by CONFLICT_ROUNDS: a conflict with
# the target is the world moving, so it never spends the budget of the work's own red checks
LANDING_COUNTS = ("landing_reds", "landing_conflicts")


def landing_count(failure):
    """The count a landing failure spends: `landing_conflicts` for the lander's conflict with
    the target's tip, `landing_reds` for a red check or anything else."""
    return "landing_conflicts" if failure.get("conflict") else "landing_reds"


def count_landing(lp, failure):
    """Count a landing failure, and say in the run's log what failed: the repair is for that."""
    count = landing_count(failure)
    lp.state[count] = lp.state.get(count, 0) + 1
    if suite_red(lp.state, failure):
        lp.state.setdefault("landing_red_patches", []).append(roundloop.patch_id(lp.wt, lp.base_sha))
    lp.log(f"--- landing failed: {failure['line']}; see {failure['log']}")


def forget_landing_counts(state):
    for key in (*LANDING_COUNTS, "recheck_chosen"):     # nor does its own tests' burden outlive a landing
        state.pop(key, None)


# Broad on purpose, and it holds whatever the reviewer said: a label or a comment with these words
# waits too, and a statement without them is the reviewer's to name.  Two tries at telling them
# apart each let SQL through that had been caught before (2 Jan 2027).
SCHEMA_SQL = re.compile(
    r"(?:create|alter|drop|truncate)\s+(?:\w+\s+){0,3}?(?:table|column|index|view|type|schema|sequence|"
    r"trigger|function|constraint|policy|database)\b|(?:add|rename|modify|change)\s+column\b|(?-i:TRUNCATE)\b",
    re.I)


def _landing_rules(wt, ref):
    front = gitcall.FRONT.match(gitcall.agents_text(wt, ref))
    return [line for line in (front[1].splitlines() if front else ())
            if re.match(r"\s*(tests|users)\s*:", line)]


def _risk(lp):
    paths = prompts.changed_paths(lp, "HEAD")
    if "AGENTS.md" in paths:
        before = _landing_rules(lp.wt, lp.base_sha)
        if not before or before != _landing_rules(lp.wt, "HEAD"):
            return "tests or users (AGENTS.md)"
    tests = set(prompts.changed_test_paths(lp, named=False, changed=paths))
    for path in paths:
        if path in tests or path.lower().endswith(change_rules.PROSE):
            continue
        if change_rules.schema(path):
            return f"a database change ({path})"
        # Mark both sides alike so neither file headers nor hunk context count as edits.
        diff = gitcall.git_bytes(lp.wt, "diff", "--no-ext-diff", "--no-textconv", "--no-color",
                                 "--no-renames", "--text", "-U0", "--output-indicator-new=!",
                                 "--output-indicator-old=!", lp.base_sha, "HEAD", "--", f":(literal){path}")
        if any(SCHEMA_SQL.search(line) for line in diff.split("\n") if line.startswith("!")):
            return f"a database change ({path})"
    risk = (lp.state.get("review") or {}).get("risk")
    if (not isinstance(risk, dict) or risk.get("kind") not in hand_in.RISK_KINDS
            or not isinstance(risk.get("why"), str) or not (why := " ".join(risk["why"].split()))):
        return "no reviewer answer"
    return "" if risk["kind"] == "none" else f"{risk['kind']} ({why})"


def _approval(state):
    # A landing fix can keep an earlier passed head for target probes.
    review = state["review"]
    return review.get("clean_from") or review.get("reviewed_head_sha") or roundloop.passed_review_head(state)


def _line_checks(lp, turn, verdict, tip):
    """What a run keeps of the pass recorded for `verdict`'s tree, its checks and the tree they
    ran on, if they cover `tip`'s suite, else None."""
    try:
        suite = gitcall.declared_suite(lp.wt, ref=tip)
    except (config.Error, OSError, ValueError):
        return None
    entry = None if verdict.get("over") else landing.passed(turn, verdict["land"])
    checks = entry.get("checks") if isinstance(entry, dict) else None
    if isinstance(checks, list) and (not suite or suite in checks):
        return {"line_checks": list(checks), "line_tree": entry.get("tested")}
    return {"line_checks": []} if not suite else None


def _pass_covers(lp, turn, verdict, tip):
    """Whether the lander's pass of `verdict`'s tree, the one on `tip` now, covers `tip`.

    A target rolled back or rewritten can leave that tree as it was, yet ask for another suite
    or no longer fail what the tree passed over."""
    if verdict.get("over"):
        target = gitcall.git(lp.wt, "rev-parse", f"{tip}^{{tree}}")
        return landing._red(turn, verdict["land"])[0] == landing._red(turn, target)[0]
    # The tree's own suite ran on it whatever the target asked (`land._landing_checks`): that holds
    # once the receipt naming the checks has expired.
    return (gitcall.declared_at(lp.wt, verdict["land"], "tests") == gitcall.declared_suite(lp.wt, ref=tip)
            or _line_checks(lp, turn, verdict, tip) is not None)


def _saved_line_pass(lp, tip, suite, own):
    """The chosen tests the target changed since the whole suite passed this approval on its line, None
    without a pass that stands. They run once more first (`_moved_tests_pass`): a busy target changes one
    within the hour, and while that ended the pass, three green checks landed 1 of 19 (2 Jan 2027).
    A failed selection left no clean go to compare the target's changes with: all it chose and that is
    still there runs again.  That holds for a risky change too, as it has passed the whole suite: one waited
    a day and a half, its target never still for as long as a whole check takes (2 Jan 2027)."""
    from . import verification_selection
    passed, checks = lp.state.get("line_pass"), lp.state.get("line_checks")
    if not passed or passed != _approval(lp.state):
        return None
    tested = lp.state.get("line_tree")
    if own != suite:
        # A rebase can change what the replacement runs without changing its command.
        return [] if (tested == lp.state["review"]["tree_sha"] and isinstance(checks, list)
                      and all(cmd in checks for cmd in (suite, own) if cmd)) else None
    reviewed = lp.state["review"].get("reviewed_head_sha")
    if not suite:
        return []
    if not (isinstance(checks, list) and suite in checks and prompts.commit_sha(reviewed)
            and _added_tests(lp, tip, tested) is not None
            and prompts.commit_sha(tested) and _same_script(lp, suite, tested)):
        return None
    # Any attempt since time 0 counts: one that failed and left no receipt is unknown, not absent.
    if not ("chosen_times" in lp.state or verification_selection.before_choice(lp.run_dir, reviewed, 0)
            or any(lp.run_dir.glob(f"round-*/selection-{reviewed}.json"))):
        return []
    moved = _moved_tests(lp, tip, reviewed, None, tested)
    return _moved_tests(lp, tip, reviewed, suite, tested, retry=True) if moved is None else moved


def _prior_times(lp, reviewed, env):
    """For older reviews, only a record predating the check can excuse an unproven peer."""
    from . import round_tests, suite_times, verification_patterns, verification_selection

    project, raw = suite_times.snapshot(lp.wt, limit=verification_patterns.MAX_CHANGE_BYTES, env=env,
                                        ref=None)
    try:
        written = suite_times._path(project).lstat().st_ctime
    except FileNotFoundError:
        return None if raw else {}
    changed = not verification_selection.before_choice(lp.run_dir, reviewed, written)
    return round_tests._short_suite(raw, suite_times.read(raw), changed=changed)


def _tree_entries(lp, tree, env, paths):
    """{path: mode and type} of `paths` in `tree`, a directory named with its slash listed."""
    from . import verification_delta, verification_history
    listed = verification_delta._git(lp.wt, gitcall.call_env(env), "--literal-pathspecs", "ls-tree",
                                     "-z", "--full-tree", tree, "--", *paths)
    if listed is None:
        raise ValueError("unreadable test files")
    return {path: entry for path, (entry, _) in verification_history._entries(listed, tree).items()}


def _untimed_peers(lp, reviewed, tree, env):
    """Conventional siblings a short timing record cannot account for on the integrated tree."""
    from . import round_tests, verification_history

    if "chosen_times" in lp.state:
        saved = lp.state["chosen_times"]
        timed = saved.get(reviewed) if isinstance(saved, dict) else None
    else:
        timed = _prior_times(lp, reviewed, env)
    if not isinstance(timed, dict) or not all(type(whole) is bool and round_tests._whole_file(path)
                                              and prompts.test_named(path) for path, whole in timed.items()):
        raise ValueError("invalid test times")
    if not timed:
        return set()

    group = round_tests._test_group
    entries = _tree_entries(lp, tree, env, {(group(path)[0] or ".") + "/" for path in timed})
    regular = {path for path, entry in entries.items() if entry in verification_history._REGULAR}
    # A case can identify a group, but only a file timing accounts for a whole sibling.
    groups = {}
    for path in timed.keys() & regular:
        groups.setdefault(group(path), set()).add(path)
    return {path for path in regular if not timed.get(path) and (peers := groups.get(group(path)))
            and peers != {path} and prompts.test_named(path)}


def _exact_tree(lp):
    """HEAD's tree and the environment that reads it as Git stored it, without replacements."""
    env = {**gitcall.base_env(lp.wt), **gitcall.EXACT_PATHS, **gitcall.LOCAL_OBJECTS,
           "GIT_NO_REPLACE_OBJECTS": "1"}
    return gitcall.commit_identity(lp.wt, env=env)["tree_sha"], env


def _changes(lp, since, tree, env, *how):
    """{path: its mode in `tree`} of what differs there from `since`."""
    fields = gitcall.git_bytes(lp.wt, "diff-tree", "-r", "-z", "--raw", "--no-renames", *how, since,
                               tree, "--", env=env).split("\0")[:-1]
    return {path: entry.split()[1] for entry, path in zip(fields[::2], fields[1::2], strict=True)}


def _names_any(command, paths):
    """Whether one of `paths` stands in `command` as a path of its own, quoting and `./` aside.

    Nothing here reads the shell: a file the command only mentions counts too, for one whole check."""
    bare = str.maketrans("", "", "'\"\\")
    command = re.sub(r"(?<![\w.])\./+|(?<=/)/+", "", command.translate(bare))
    # `kit` counts in `kit/run.sh`, as a link or submodule holds what runs; run.sh does in `${X:-run.sh}`.
    return any(re.search(rf"(?<![\w./])(?<!\w-){re.escape(path)}(?![\w.-])", command)
               for path in (path.translate(bare) for path in paths) if path in command)


def _same_script(lp, suite, *since):
    """Whether the files `suite` names are as they were at each of `since`.

    A script can pass the tests it is handed yet fail as a whole. So a whole pass holds for the script it
    ran, and chosen tests only where neither the change nor its target edited that script."""
    tree, env = _exact_tree(lp)
    return not any(_names_any(suite, _changes(lp, old, tree, env)) for old in since)


def _added_tests(lp, tip, tested, *, chosen=False):
    """The added tests (and for a selection, untimed peers), None unless unchanged since `tested`.

    A rebase can bring the target's edits into a moved test after its checks passed, and a link
    says nothing of the file behind it."""
    tree, env = _exact_tree(lp)
    # A move can break a test or make it discoverable, as can replacing a link with a file.
    added = {path: mode for path, mode in _changes(lp, tip, tree, env, "--diff-filter=AT").items()
             if prompts.test_named(path)}
    if not all(mode in ("100644", "100755") for mode in added.values()):
        return None
    required = set(added)
    if chosen:
        required.update(_untimed_peers(lp, tested, tree, env))
    # Any name but a full object ID, such as HEAD, can mean another tree now than it did then.
    if required and not (prompts.commit_sha(tested)
                         and required.isdisjoint(_changes(lp, tested, tree, env))):
        return None
    return required


def _moved_tests(lp, tip, reviewed, suite, since=..., *, retry=False, every=False):
    """Runner names of chosen test files changed since `since` (default `reviewed`), or None if unproven.
    With `every`, all still there once anything changed, as a test can read a changed file through a
    helper, and unproven without the selection's whole record even where nothing did; with `retry`,
    those of a selection that failed on `reviewed`."""
    from . import verification_history, verification_selection
    required = _added_tests(lp, tip, reviewed, chosen=True) if retry or since is ... else set()
    if required is None or not prompts.commit_sha(since := reviewed if since is ... else since):
        return None
    tree, env = _exact_tree(lp)
    changed = _changes(lp, since, tree, env)
    if required or changed or every:
        chosen = (verification_selection.retry_files if retry else verification_selection.whole_files)(
            lp.run_dir, reviewed, suite)
        if not chosen or not required <= set(chosen.values()):
            return None
    if not changed:
        return []
    # Behind a case, a link or an old path, any change could be the test's: no reading of its name tells.
    # That holds on either side: a file in a link's place is not the test the review ran. One the whole check
    # at `since` no longer had is not asked for: it had passed 37, and one such held back 36 (2 Jan 2027).
    paths = set(chosen.values())
    if None in paths:
        return None
    before, now = (_tree_entries(lp, side, env, paths) for side in (since, tree))
    gone = paths - (before.keys() & now.keys())
    known = paths if retry else gone
    was = _tree_entries(lp, reviewed, env, known) if known else {}
    above = {str(up) for path in gone for up in Path(path).parents}     # a link in a folder's place leads on to it
    if ({*was.values(), *before.values(), *now.values()} - {*verification_history._REGULAR} or known - was.keys()
            or gone & before.keys() or above and above & _changes(lp, reviewed, tree, env).keys()):
        return None
    return sorted(name for name, path in chosen.items() if path in now and (retry or every or path in changed))


def _moved_tests_pass(lp, tip, suite, tests, *, run):
    """Whether `tests` passed on `tip`, in its one pre-lock go (`run`). Recorded before starting so a
    failure or cut-off leaves the candidate to the whole suite; keyed by `tip` and `tree` (amended delivery
    changes HEAD, while a new tip changes history even with identical files)."""
    head, tree = (lp.state["review"][key] for key in ("head_sha", "tree_sha"))
    goes, here, wait = lp.state.get("moved_tests", {}), f"{tip} {tree}", lp.state.get("waiting_on") or {}
    # A change let in by a go stays bound to it, even where a newer tip took the test's edit back.
    if not tests and goes.keys().isdisjoint((here, f"{wait.get('tip')} {wait.get('land')}")):
        return True
    # The target moved on from the go that let it in. The next one runs outside the lock too, if it asks
    # all that one did: a test whose edit was taken back can still fail on the newer tip.
    before = goes.get(f"{wait.get('tip')} {wait.get('land')}", ())[1:]
    if tests and not run and wait.get("behind") and here not in goes and {*before} <= {*tests}:
        raise _Reintegrate(f"the chosen tests to run again have not run on {tip[:12]}", tip)
    if run and tests and here not in goes:
        goes = lp.state["moved_tests"] = {**goes, here: []}
        lp.write()
        limit = 3600 * run_record.CEILING_HOURS if lp.done_when_limit is None else lp.done_when_limit
        with roundloop._ahead(lp), roundloop.replay_checkout(lp, base=head) as checkout:
            scratch = landing._scratch_env(checkout)
            refs = gitcall.git_bytes(checkout, "show-ref", "--head", env=scratch)
            if refs.partition("\n")[0] == f"{head} HEAD":
                ok, *_ = roundloop._run_chosen_groups(
                    lp, suite, tests, (lp.run_dir, lp.rnd, "chosen-moved", head),
                    lp.run_dir / f"moved-tests-{head[:12]}.log", time.monotonic() + limit,
                    fill=(), moved=checkout)
                # A test can read files, the index or HEAD. The go could write the checkout's `.git`, so
                # the run's own compares the first two, and HEAD and refs stand only where none changed.
                exact, env = _exact_tree(lp)
                env.update(GIT_WORK_TREE=str(checkout), GIT_INDEX_FILE=str(checkout / ".git/index"))
                if (ok is True and exact == tree and landing._clean_checkout(checkout, env)
                        and gitcall.git_bytes(checkout, "show-ref", "--head", env=scratch) == refs):
                    goes[here] = [head, *tests]
                    lp.write()
    tested, *ran = goes.get(here) or [None]
    passed = ran == tests and history.check_passed(lp.run_dir, "chosen-moved", tested, command=suite)
    if run:
        lp.log(f"--- merge: chosen tests run again ({' '.join(tests)}) on "
               f"{head[:12]}: {'passed' if passed else 'unproven; the whole suite decides'}")
    return passed


def ahead_users(lp, tip):
    """The target's users where its health contract and release kit allow merging ahead."""
    def grep(stamp):
        code, error = gitcall.git_out(lp.wt, "grep", "-qFi", stamp, tip, "--")
        if error or code not in (0, 1):
            raise config.Error("cannot read the target's release stamps")
        return code == 0

    try:
        users = worker.users_declared(lp.wt, tip)
        if users not in ("real", "none") or _missing_health(lp, tip):
            return None
        # A host running the old release kit would never take these merges.
        if not grep("Suite-Follows-Tree") and grep("Suite-Passed-Tree"):
            return None
        return users
    except gitcall.Stopped:
        raise
    except (config.Error, OSError, ValueError):
        return None


def _merges_ahead(lp, tip, line, *, checked=False, run=False, alone=False):
    """Whether the review's checks let it merge ahead of the suite on `tip`. With `run`, the chosen
    tests it asks for again run first (`_moved_tests_pass`). With `alone`, whether they could once it is
    integrated (`_stands_alone`).

    The owner: every new project gets the fastest deployment automatically (25 Dec 2026); where
    real people use one, "Yes, except risky ones" (25 Dec, again 28 Dec)."""
    from . import verification_result

    def tests(ref):
        # declared_suite can borrow the checkout's tests line for a target without
        # one, making a first suite look unchanged.
        return gitcall.declared_at(lp.wt, ref, "tests") or None

    try:
        if not (users := ahead_users(lp, tip)):
            return False, ""
        suite = tests(tip)
        own = tests(lp.state["review"]["tree_sha"])
        moved = None
        if checked:
            # Before integration the tip alone may have changed its suite. If the
            # branch changed it, rejoin_line keeps its place for the new tree.
            if own != suite and own != tests(lp.base_sha):
                return False, ""
        elif (moved := _saved_line_pass(lp, tip, suite, own)) is None:
            if users == "real" and (reason := _risk(lp)):
                return False, "waiting for the whole suite: " + gitcall.shown(reason)
            if own != suite:
                return False, ""
            # The probe head can predate a conflict fix, and HEAD can be a later rebase.
            reviewed = lp.state["review"].get("reviewed_head_sha")
            if suite and not (history.check_passed(lp.run_dir, "chosen", reviewed, command=suite)
                              and verification_result.suite_passed(
                                  line, history.suite_repository(lp.state.get("repo")), suite)
                              and (moved := _moved_tests(lp, lp.base_sha if alone else tip, reviewed, suite,
                                                     every=alone or lp.state.get("recheck_chosen"))) is not None
                              and _same_script(lp, suite, tip, reviewed)):
                return False, ""
        # Only the line runs task # once checks.
        return (all(cmd == suite for cmd in landing.once_commands(lp.run_dir, lp.state, lp.wt, tip))
                and (checked or alone or _moved_tests_pass(lp, tip, suite, moved or [], run=run))), ""
    except (config.Error, OSError, ValueError):
        return False, ""


def _stands_alone(lp, turn, wait, tip):
    """Whether a batch's ordinary green member, whose predecessor did not land, may try on its own checks
    instead of waiting for another whole one: three such waits took 59 to 79 minutes (2 Jan 2027). That
    batch proves nothing of this tree without the predecessor, so it earns a try and no credit."""
    state = lp.state
    if wait.get("behind") or state.get("landing_reds") or _predecessors_landed(wait):
        return False
    code, tree = gitcall.git_out(lp.wt, "merge-tree", "--write-tree", tip, "HEAD")
    if code not in (0, 1) or tree.strip() == wait["land"] or not roundloop.current_review(lp):
        return False
    # A pass of the line that still speaks for this approval keeps its own path, as does half a record.
    saved = [state[key] for key in ("line_pass", "line_head") if key in state]
    if saved and not (len(saved) == 2 and all(map(prompts.commit_sha, saved))
                      and saved[0] != _approval(state) and saved[1] != state["review"]["head_sha"]):
        return False
    kept = _line_checks(lp, turn, wait, tip)
    return bool(kept and prompts.commit_sha(kept.get("line_tree"))
                and gitcall.declared_suite(lp.wt, ref=tip) in kept["line_checks"]
                and _merges_ahead(lp, tip, turn.name, alone=True)[0])


class _Reintegrate(Exception):
    """Leave the merge lock before running any conflict rounds."""

    def __init__(self, reason, tip=None):
        super().__init__(reason)
        self.tip = tip


def _merge_step(lp):
    """Enter the merge step so the bar, status and history count landing, not review."""
    if hasattr(lp, "step"):
        lp.step("merge")
    else:
        lp.state.update(step="merge", step_at=time.time())
        lp.write()


def join_line(lp, upstream, deliver):
    """Integrate, then deliver in this process or park for the lander."""
    with landing_weight(lp):
        return _join_line(lp, upstream, deliver)


def _join_line(lp, upstream, deliver):
    tip, target, again = None, None, 0
    while True:
        resuming = bool((lp.state.get("waiting_on") or {}).get("line"))
        if not resuming and not _join(lp, upstream, tip):
            return False
        try:
            return land_from_line(lp, upstream, deliver, resuming=resuming)
        except _Reintegrate as why:
            lp.log(f"integrating again: {why}")
            tip = why.tip
            # Our own merge may have moved the target. Retry the green delivery with
            # its behind mark intact so land_from_line records the suite it owes.
            if tip is None and landing.green_delivery(lp.state["waiting_on"]):
                # GitHub can go on calling a head BEHIND that holds the target's tip. It is asked
                # ever later, then left to the line, as all projects share the calls it grants.
                # A target that moved since, perhaps by our own merge, is tried at once.
                held = lp.state["target_sha"]
                turn = saved_turn_path(lp.state["waiting_on"]["line"])
                now = _fetch_target_tip(lp, upstream, turn, fetch=False)
                if now is None:
                    return False
                again = again + 1 if target == held == now else 0
                target = held
                if again > GITHUB_RETRIES:
                    return roundloop.park_waiting(lp, str(why), upstream)
                if again:
                    _wait_out(lp, turns.transient_delay(again))
                continue
            # Its place is kept as in `rejoin_line`, on the record as the checks ahead can be cut
            # off; without the verdict, which a resume would act on again.
            wait = lp.state.pop("waiting_on")
            lp.state["line_joined"] = {key: wait.get(key) for key in ("line", "joined")}
            lp.state.update(merge_note=None, error=None)     # of the attempt that ends here
            lp.write()


def _join(lp, upstream, tip):
    require_review_pass(lp)
    if not _origin_ready(lp, fetch_only=True):
        return False
    with landing_mark(lp):
        if not roundloop.integrate(lp, upstream, tip=tip):
            return False
    require_review_pass(lp)
    if lp.state.get("step") != "merge":
        _merge_step(lp)
    digest = fetch_digest = None
    if not lp.state.get("review_pr") and "delivery_origin_digest" not in lp.state:
        try:
            digest, fetch_digest = local_clone.origin_digests(lp.wt)
        except (config.Error, OSError):
            return roundloop.note(lp, f"cannot read origin settings at {lp.wt}", failed=True)
    line = turn_path(lp, upstream).name
    if digest is not None:
        lp.state["delivery_origin_digest"] = digest
        lp.state["delivery_fetch_digest"] = fetch_digest
    tip = lp.state.get("target_sha") or upstream
    kept = lp.state.get("line_joined")
    kept = kept.get("joined") if isinstance(kept, dict) and kept.get("line") == line else None
    wait = {"line": line, "joined": kept if run_record.finite_number(kept) and kept > 0 else time.time()}
    ahead, reason = _merges_ahead(lp, tip, line, run=True)
    if ahead:
        wait.update(land=lp.state["review"]["tree_sha"], behind=True, tip=tip)
    else:
        lp.state.pop("recheck_chosen", None)     # the whole check decides
        lp.state.update(state="waiting", error=reason or "waiting for the lander", finished_at=None)
    lp.state["waiting_on"] = wait
    lp.state.pop("line_joined", None)
    lp.state.pop("recovery_pending", None)
    lp.write()
    return landing.green_delivery(wait)


@contextmanager
def landing_mark(lp):
    """Mark the run `landing` until this ends, however it ends: its checks wait as a lander's
    (`gate`)."""
    from . import gate  # here, not at the top: it reaches run
    gate.clear_landing_wait(lp.run_dir)
    lp.state["landing"] = True
    lp.write()
    try:
        yield
    finally:
        lp.state.pop("landing", None)
        gate.clear_landing_wait(lp.run_dir)
        try:
            lp.write()
        except (OSError, run_record.StopRequested):
            pass            # the landing is over however the record ends


def release_line(run_dir, log):
    """Finish this attempt's cleanup before the lander can wake a new record owner."""
    with run_record.recovery_lock(run_dir):
        state = run_record.read_state(run_dir) or {}
        if (state.get("state") != "waiting" or state.get("pid") != os.getpid()
                or not (state.get("waiting_on") or {}).get("line")):
            return
        turns.stop_run_tree(state, log)
        state.update(pid=None, process_identity=None)
        run_record.save_state(run_dir, state)
    landing.start_line(config.RUNS / state["waiting_on"]["line"], log)


def on_checked_line(lp, upstream, turn):
    if not _origin_ready(lp, fetch_only=True):
        return False
    try:
        current = turn_path(lp, upstream).name
    except ValueError as exc:
        return roundloop.note(lp, f"current landing line for {upstream} could not be resolved "
                              f"against checked line {turn.name}: {exc}", failed=True)
    if current != turn.name:
        return roundloop.note(lp, f"current landing line {current} for {upstream} does not match "
                              f"checked line {turn.name}", failed=True)
    return True


def rejoin_line(lp, upstream, reason, *, checked_turn=None):
    """A rejoining run keeps its place, a first repair of a red check included: checked again
    soon, it meets the target it was fixed against, not one moved by every landing a lap at the
    back takes.  A moved target, a conflict and a wait for the lander say nothing against the
    work, so they keep it too.  Only the repair of a second red or later in this landing
    (`landing_reds`) joins anew, behind every member waiting then: the work has shown the line
    it is not sound, and there its next red costs a whole check to nobody but itself.  A held
    install's fix stays first whatever its `joined` (`land.line`)."""
    if checked_turn is not None and not on_checked_line(lp, upstream, checked_turn):
        return False
    turn = checked_turn or turn_path(lp, upstream)
    wait = lp.state["waiting_on"]
    # A red required check ended the early delivery: its repair waits for the whole check.
    if wait.get("behind") and "fix" not in wait:
        raise _Reintegrate(reason)
    back = ("fix" in wait and landing_count(wait["fix"]) == "landing_reds"
            and lp.state.get("landing_reds", 0) > 1)
    lp.log(f"rejoins the line{' at the back' if back else ''}: {reason}")
    lp.state.update(state="waiting", error=reason, merge_failed=False, merge_note=reason,
                    waiting_on={"line": turn.name,
                                "joined": time.time() if back else wait["joined"]})
    lp.state.pop("recheck_chosen", None)
    lp.state.pop("recovery_pending", None)
    lp.write()
    return False


def _target_tip(lp, upstream, turn):
    """Exact commit `origin` advertises for the PR destination `refs/heads/<target>`.

    A sibling worktree's fetch or custom refspec can move `refs/remotes/origin/<target>` away
    from the branch `merge()` opens the PR against, so read the advertised OID directly and
    verify that exact commit is locally available without falling back to cached refs.
    """
    target = upstream.removeprefix("origin/")
    if not _head_ref(target):
        roundloop.note(lp, f"cannot resolve PR target branch from {upstream!r}", failed=True)
        return None
    ref = f"refs/heads/{target}"
    try:
        rc, tip, out = remote_tip(lp.wt, "origin", ref)
    except config.Error:
        if not on_checked_line(lp, upstream, turn):
            return None
        raise
    if not on_checked_line(lp, upstream, turn):
        return None
    if rc != 0:
        why = gitcall.diagnostic(out)[-400:] if out else f"git ls-remote exited {rc}"
        roundloop.note(lp, f"cannot read {ref} from origin: {why}", failed=True)
        return None
    if not tip:
        roundloop.note(lp, f"origin does not advertise {ref}", failed=True)
        return None
    if not _COMMIT_OID.fullmatch(tip):
        roundloop.note(lp, f"origin advertised an invalid object ID for {ref}", failed=True)
        return None

    def available():
        return gitcall.git(lp.wt, "rev-parse", "--verify", "--quiet",
                           f"{tip}^{{commit}}", check=False, env=gitcall.LOCAL_OBJECTS) == tip

    if available():
        return tip
    # A narrow clone may skip this branch. Leave the ordinary fetch's merge sources intact.
    rc, _ = gitcall.fetch(lp.wt, "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                          "--refmap=", "origin", ref)
    if not on_checked_line(lp, upstream, turn):
        return None
    if rc or not available():
        roundloop.note(lp, f"origin {ref} commit {tip[:12]} is not locally available", failed=True)
        return None
    return tip


def _fetch_target_tip(lp, upstream, turn, *, fetch=True):
    """Check `turn`, optionally fetch `origin --prune`, and return `origin`'s local target commit."""
    if not on_checked_line(lp, upstream, turn):
        return None
    if fetch:
        try:
            gitcall.fetch(lp.wt, "origin", "--prune", check=True)
        except config.Error:
            if not _origin_ready(lp, fetch_only=True):
                return None
            raise
        if not on_checked_line(lp, upstream, turn):
            return None
    return _target_tip(lp, upstream, turn)


def _line_target_ready(lp, upstream, *, fetch):
    """Verify `origin` still advertises the target a queued PR was verified on; False stops or rejoins."""
    saved = (lp.state.get("waiting_on") or {}).get("line")
    turn = saved_turn_path(saved)
    if turn is None:
        return roundloop.note(lp, f"saved landing line {saved!r} is not a genuine lock name",
                              failed=True)
    tip = _fetch_target_tip(lp, upstream, turn, fetch=fetch)
    if tip is None:
        return False
    # HEAD still holds a target rolled back to an ancestor, which can ask for other checks.
    if tip != lp.state.get("target_sha"):
        return rejoin_line(lp, upstream, "the PR's target moved", checked_turn=turn)
    require_health(lp, tip)
    return True


def _predecessors_landed(wait):
    for name in wait.get("after", ()):
        state = run_record.read_state(config.RUNS / name) or {}
        if not (state.get("merged") or state.get("on_target")):
            return False
    return True


@contextmanager
def _rewrite(lp, how, tip=None):
    """Git records this attempt's mark with the branch update, even if ak dies before lp.write()."""
    wait = lp.state.get("waiting_on")
    if not wait or not wait.get("line"):
        yield False
        return
    action = "ak-" + os.urandom(16).hex()
    wait["rewrite"] = {"how": how, "tip": tip, "action": action}
    lp.write()
    token = gitcall.reflog_action.set(action)
    try:
        yield True
    finally:
        gitcall.reflog_action.reset(token)


def _finish_rewrite(lp, *, interrupted=False):
    """Use the same proof after a restart as just after Git returned."""
    wait = lp.state["waiting_on"]
    rewrite = wait["rewrite"]
    review = lp.state["review"]
    head = review["head_sha"]
    amend = rewrite["how"] == "amend"
    if interrupted and not amend:
        gitcall.abort_interrupted(lp.wt, rewrite["how"], rewrite["tip"], "refs/heads/" + lp.state["branch"],
                                  head, rewrite["action"])
    identity = gitcall.commit_identity(lp.wt)
    if identity["head_sha"] != head:
        # A later local commit, even one with the same tree, has no such transition.
        branch = "refs/heads/" + lp.state["branch"]
        if (gitcall.head_branch(lp.wt) != branch
                or not gitcall.recorded_update(lp.wt, branch, head, identity["head_sha"], rewrite["action"])
                or (amend and identity["tree_sha"] != review["tree_sha"])):
            raise _Reintegrate("the reviewed commit changed", rewrite["tip"] or lp.state["target_sha"])
    if not interrupted or identity["head_sha"] != head:
        if amend:
            review["head_sha"] = identity["head_sha"]
        else:
            lp.state["review"] = {**review, **identity, "passed_head_sha": roundloop.passed_review_head(lp.state),
                                  "rebased_from": head}
    del wait["rewrite"]
    return identity


def land_from_line(lp, upstream, deliver, *, resuming=False):
    """Consume the lander's verdict in this run; only delivery holds the plain merge flock."""
    wait = lp.state["waiting_on"]
    if wait.get("looks"):
        # saved by an older lander, whose lane of looks alone landed a change on its own tests
        return rejoin_line(lp, upstream, "it lands through the whole suite, not as looks alone")
    if landing.green_delivery(wait):
        saved = wait.get("line")
        turn = saved_turn_path(saved)
        if turn is None:
            return roundloop.note(lp, f"saved landing line {saved!r} is not a genuine lock name",
                                  failed=True)
        if lp.state.get("step") != "merge":
            _merge_step(lp)
        try:
            weight = nullcontext() if lp.state.get("priority_pid") == os.getpid() else landing_weight(lp)
            with weight, merge_lock(lp, upstream):
                tip = _fetch_target_tip(lp, upstream, turn)
                if tip is None:
                    return False
                if "rewrite" in wait:
                    _finish_rewrite(lp, interrupted=True)
                    lp.write()
                if wait.get("behind") and wait.get("tested"):
                    # The whole suite ran before a culprit left. Even on the same tip this
                    # delivery owes the suite and must qualify on the saved check's tree.
                    kept = _line_checks(lp, turn, wait, tip)
                    if (not kept or kept.get("line_tree") != wait["tested"]
                            or not roundloop.current_review(lp) or not _predecessors_landed(wait)):
                        wait.pop("behind")
                        return rejoin_line(lp, upstream, "the stack's check no longer covers this change",
                                           checked_turn=turn)
                    lp.state.update(kept, line_pass=_approval(lp.state), line_head=lp.state["review"]["head_sha"])
                elif (not wait.get("behind")
                        and _merges_ahead(lp, tip, turn.name,
                                          checked=(kept := _line_checks(lp, turn, wait, tip)) is not None)[0]
                        and roundloop.current_review(lp) and _predecessors_landed(wait)):
                    # A moving target could cost the same approval a whole suite forever.
                    # Rejoin outside the lock on a new tree or a conflict, never on a failed read.
                    code, tree = gitcall.git_out(lp.wt, "merge-tree", "--write-tree", tip, "HEAD")
                    if code in (0, 1) and tree.strip() != wait["land"]:
                        approval = _approval(lp.state)
                        if kept is not None:
                            lp.state.update(kept)
                        elif lp.state.get("line_pass") != approval:
                            lp.state.pop("line_checks", None)
                        lp.state.update(line_pass=approval, line_head=lp.state["review"]["head_sha"])
                        lp.write()     # step is already "merge": those checked on top wait (`land.landing_anew`)
                        raise _Reintegrate(f"{upstream} moved to {tip[:12]} since the lander checked it", tip)
                elif _stands_alone(lp, turn, wait, tip):
                    for key in ("line_pass", "line_head", "line_checks", "line_tree"):
                        lp.state.pop(key, None)
                    lp.state["recheck_chosen"] = True     # until it lands or waits for a whole check
                    raise _Reintegrate("a change stacked ahead of it did not land; its own checks decide", tip)
                how = roundloop.how_to_integrate(lp)
                # Only integration may carry the review forward. HEAD could have moved while we waited.
                if not roundloop.review_matches_head(lp):
                    raise _Reintegrate("the reviewed commit changed", tip)
                try:
                    with _rewrite(lp, how, tip):
                        code, _ = (gitcall.merge if how == "merge" else gitcall.rebase)(lp.wt, tip)
                except gitcall.Stopped:
                    roundloop.abort_stopped_integration(lp, how)
                    raise
                if code:
                    del wait["rewrite"]
                    roundloop.abort_integration(lp, how)
                    reason = f"its {how} onto {upstream} at {tip[:12]} stopped on a conflict"
                    if wait.get("behind"):
                        if not on_checked_line(lp, upstream, turn):
                            return False
                        raise _Reintegrate(reason, tip)
                    return rejoin_line(lp, upstream, reason + "; the lander checks it again",
                                       checked_turn=turn)
                identity = _finish_rewrite(lp)
                roundloop.set_base(lp, tip)
                if identity["tree_sha"] != wait["land"] and not wait.get("behind"):
                    # Its tree alone on the tip is not the stack the lander passed: a change
                    # stacked ahead of it has not landed yet, or the target moved.
                    reason = (f"on {upstream} at {tip[:12]} its tree is {identity['tree_sha'][:12]}, "
                              f"not the {wait['land'][:12]} the lander checked: a change stacked "
                              f"ahead of it has not landed yet, or {upstream} moved")
                    return rejoin_line(lp, upstream, reason, checked_turn=turn)
                if not wait.get("behind") and not _pass_covers(lp, turn, wait, tip):
                    return rejoin_line(lp, upstream, f"the lander's pass does not cover {upstream} at "
                                       f"{tip[:12]}", checked_turn=turn)
                if gitcall.git_out(lp.wt, "diff", "--quiet", tip, "HEAD")[0] == 0:
                    if not on_checked_line(lp, upstream, turn):
                        return False
                    owe_suite(lp.state, lp.wt)      # perhaps by its own merge, cut off unrecorded
                    lp.state.update(on_target=True)
                    lp.state.pop("waiting_on", None)
                    forget_landing_counts(lp.state)
                    return roundloop.note(lp, f"its work is already on {upstream.removeprefix('origin/')}")
                # set_base has already saved the new target, even on a retry after a crash.
                if wait.get("behind") and (resuming or wait.get("tip", tip) != tip
                                           or lp.state.get("line_pass") or lp.state.get("moved_tests")):
                    ahead, reason = _merges_ahead(lp, tip, turn.name)
                    if not ahead:
                        wait.pop("behind")
                        reason = reason or "the target now requires the suite before merging"
                        return rejoin_line(lp, upstream, reason, checked_turn=turn)
                final_check = {"where": "behind"} if wait.get("behind") else {
                    "outcome": "passed", "where": "landing",
                    "sha": identity["head_sha"], "tree_sha": identity["tree_sha"],
                    "tested": wait.get("tested") or (landing.passed(turn, wait["land"]) or {}).get(
                        "tested", identity["tree_sha"]),
                    "suite": gitcall.declared_suite(lp.wt, lp.target, ref=tip),
                    **({"over": wait["over"]} if "over" in wait else {}),
                }
                if not on_checked_line(lp, upstream, turn):
                    return False
                lp.state["final_check"] = final_check
                lp.write()
                result = deliver()
                if "fix" in lp.state.get("waiting_on", {}):
                    # Red required checks need a fixer, which this attempt was admitted without
                    # weighing (`gate.claim_slot`): it parks on that verdict for the lander's wake.
                    lp.state["state"] = "waiting"
                    lp.write()
                    return False
                if result:
                    lp.state.pop("waiting_on", None)
                    forget_landing_counts(lp.state)
                    lp.write()
                return result
        finally:
            # Merged, rejoined or failed, this delivery's turn is over: the next is woken.  One
            # that failed or raised still reads as delivering till its run writes how it ended.
            landing.deliver_next(turn, lp.log, members=[
                member for member in landing.line(turn) if member[0] != lp.run_dir])
            # Departures and changed-target rejoins were written under this flock.
            landing.start_line(turn, lp.log)
    if "fix" not in wait:
        return rejoin_line(lp, upstream, "waiting for the lander")
    failure = wait["fix"]
    if lp.state.get("review_pr"):
        # a head the seat pushed past its review is new work, reviewed as a round: no landing red
        return fail_pr_landing(lp, failure, landing=not failure.get("moved"))
    if lp.state.get("verdict") == "FAIL":       # its resume had no round left to spend (`rounds`)
        lp.state.pop("waiting_on", None)
        return roundloop.note(lp, "done-when or review after landing fixes did not pass")
    if not _origin_ready(lp, fetch_only=True):
        return False
    count = landing_count(failure)
    if not wait.get("fixing"):
        count_landing(lp, failure)
        lp.state["waiting_on"] = {**wait, "fixing": True}
        lp.write()
    if lp.state[count] > roundloop.CONFLICT_ROUNDS:
        lp.state.pop("waiting_on", None)
        # The counts bound one landing; a person who resumes the ended run starts a new one.
        forget_landing_counts(lp.state)
        how = "conflicted with the target" if count == "landing_conflicts" else "failed"
        return roundloop.note(lp, f"landing {how} four times: {failure['line']}; see {failure['log']}",
                    failed=True)
    base = lp.state.get("base_sha")
    settled = roundloop.integrate(lp, upstream)
    if not settled:
        if lp.state.get("merge_failed"):
            raise config.Error(lp.state["merge_note"])
        lp.state["state"] = "running"
        if not lp.state.get("review_pending"):
            lp.state.pop("waiting_on", None)
            lp.write()
            return False
        how = getattr(lp, "integration_how", None) or roundloop.how_to_integrate(lp)
        if (roundloop.resume_review(lp) != "PASS"
                and not roundloop.fix_after_failed_review(lp, upstream, how)):
            lp.state.pop("waiting_on", None)
            return roundloop.note(lp, f"done-when or review after the {how} of {upstream} did not pass")
        # A review can pass the work as it was before a conflict its fixers gave up on: then the
        # base stands still. It moves where the branch took the target in, be it in a later round.
        settled = lp.state.get("base_sha") != base
    if not lp.state["waiting_on"].get("fixed"):
        text = Path(failure["log"]).read_text(errors="replace")
        if not roundloop.fix_final_check(lp, upstream, text):
            lp.state.pop("waiting_on", None)
            lp.write()
            return False
    if settled and not lp.state.get("landing_reds"):
        # Only conflicts, settled and reviewed: an approval like any other, which no check found red.
        # Sent back to the line, 45 such changes waited 249 hours (27 Dec 2026 to 2 Jan 2027).
        raise _Reintegrate("its conflict is settled and passed review")
    return rejoin_line(lp, upstream, "landing fixes passed review")


_HELD_LOCK = ContextVar("_HELD_LOCK", default=None)
_ENV_LOCK, _ENV_DEPTH, _ENV_SAVED = threading.Lock(), 0, {}


@contextmanager
def _delivery_env():
    """Keep caller Git checkout pins out of raw subprocesses; only the last exit restores them."""
    global _ENV_DEPTH, _ENV_SAVED
    with _ENV_LOCK:
        if _ENV_DEPTH == 0:
            _ENV_SAVED = {key: os.environ[key] for key in gitcall.REDIRECTS if key in os.environ}
        os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"
        for key in gitcall.REDIRECTS - {"GIT_NO_REPLACE_OBJECTS"}:
            os.environ.pop(key, None)
        _ENV_DEPTH += 1
    try:
        yield
    finally:
        with _ENV_LOCK:
            _ENV_DEPTH -= 1
            if _ENV_DEPTH == 0:
                os.environ.update(_ENV_SAVED)
                for key in gitcall.REDIRECTS - _ENV_SAVED.keys():
                    os.environ.pop(key, None)
                _ENV_SAVED = {}


def _same_lock_file(lock, path):
    try:
        return os.path.samestat(os.fstat(lock.fileno()), os.stat(path))
    except FileNotFoundError:
        return False


def land(lp, upstream, verify, deliver):
    """Consume a line verdict, or verify once before taking the delivery lock.

    Only delivery holds the repository lock; checks and fixers run outside it.
    """
    if (lp.state.get("waiting_on") or {}).get("line"):
        return join_line(lp, upstream, deliver)
    wt = Path(lp.wt).absolute()

    def check_checkout():
        if not lp.wt or Path(lp.wt).absolute() != wt:
            raise config.Error(f"Git checkout changed during verification at {wt}")

    failed = False
    with _delivery_env(), gitcall.integration_checkout(wt, failed=lambda: failed), landing_weight(lp), landing_mark(lp):
        destination = turn_path(lp, upstream)
        gitcall.check_integration(hold_head=False)
        if not verify():
            failed = bool(lp.state.get("merge_failed"))
            return False
        check_checkout()
        gitcall.check_integration(hold_head=True)
        if turn_path(lp, upstream) != destination:
            raise config.Error("delivery destination changed during verification")
        if lp.state.get("step") != "merge":
            _merge_step(lp)
        with merge_lock(lp, upstream) as locked:
            def check_destination():
                check_checkout()
                gitcall.check_integration()
                held = _HELD_LOCK.get()
                if (locked != destination or turn_path(lp, upstream) != locked
                        or (held and (held[0] != locked or not _same_lock_file(held[1], locked)))):
                    raise config.Error("delivery destination changed during verification")

            check_destination()
            tip = transitions.origin_branch_sha(wt, upstream)
            check_destination()
            if tip != lp.base_sha:
                return roundloop.park_waiting(lp, f"{upstream} changed since verification",
                                    upstream, lp.base_sha)
            # Delivery itself may reintegrate (e.g. a BEHIND retry) while keeping the checkout root.
            gitcall.check_integration(hold_head=False)
            return deliver()


# A green delivery further back in its line looks again after this many seconds for each member
# ahead, the slot poll at most: no delivery ahead is done sooner (each took 15 to 25 in a line of
# 53 on 11 Nov 2026), so it is waiting on the lock before its turn comes.
PLACE_WAIT = 5


# The lock spans the whole delivery, not only `gh pr merge`: the owner dropped narrowing it on
# 9 Nov 2026 (write-up row 26), as it was busy under a tenth of the time over that week's 1,143 merges.
@contextmanager
def merge_lock(lp, upstream):
    """Serialize deliveries to one repository and target; the kernel releases a dead holder."""
    from . import gate  # here, not at the top: it reaches run
    config.RUNS.mkdir(parents=True, exist_ok=True)
    wait = lp.state.get("waiting_on")
    if isinstance(wait, dict) and landing.green_delivery(wait):
        saved = wait.get("line")
        turn = saved_turn_path(saved)
        if turn is None:
            raise config.Error(f"saved landing line {saved!r} is not a genuine lock name")
    else:
        turn = turn_path(lp, upstream)
    with ExitStack() as held:
        lock = held.enter_context(turn.open("a"))
        try:
            while True:
                # Only the first and the next behind it ask for the lock: the next wakes the
                # moment the first lets go, and nobody further back hands it on in between.
                ahead = members_ahead(lp, turn)
                if ahead < 2:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        # Another delivery can spend an hour on PR checks; its waiter is not stalled.
                        lp.state["delivery_wait"] = os.getpid()
                        lp.write()
                        fcntl.flock(lock, fcntl.LOCK_EX)
                    if not _same_lock_file(lock, turn):
                        # Stale-lock cleanup replaced the path while waiting; lock the current inode.
                        held.close()
                        lock = held.enter_context(turn.open("a"))
                        run_record.stop_check(lp.run_dir)
                        continue
                    ahead = members_ahead(lp, turn)
                    if not ahead:
                        break
                    # Flock does not order contenders; a checked suffix needs its prefix delivered.
                    fcntl.flock(lock, fcntl.LOCK_UN)
                lp.state["delivery_wait"] = os.getpid()
                lp.write()
                run_record.stop_check(lp.run_dir)
                time.sleep(1 if ahead == 1 else min(PLACE_WAIT * ahead, gate.SLOT_POLL))
        finally:
            if lp.state.pop("delivery_wait", None) is not None:
                lp.write()
        held.callback(_HELD_LOCK.reset, _HELD_LOCK.set((turn, lock)))
        yield turn


def prioritize(lp):
    """Keep the check's CPU weight from approval through integration and delivery."""
    from . import host, run  # here, not at the top: run imports this module
    if lp.state.get("priority_pid") != os.getpid() and (unit := run.own_unit(lp.state)):
        # Publish before raising the weight: front.once also weighs running units.
        lp.state["priority_pid"] = os.getpid()
        lp.write()
        run.set_property(unit, "CPUWeight", host.CPU_WEIGHT_MAX, lp.log)


def restore_weight(lp):
    from . import run
    if lp.state.pop("priority_pid", None) == os.getpid():
        lp.write()
        if (not lp.state.get("merged") and not transitions.launched_first(lp.state)
                and (unit := run.own_unit(lp.state))):
            run.yield_cpu(unit, lp.log)


@contextmanager
def landing_weight(lp):
    """A resume or manual merge may start here. A red line member has a repair ahead."""
    wait = lp.state.get("waiting_on") or {}
    if not wait.get("line") or landing.green_delivery(wait):
        prioritize(lp)
    try:
        yield
    finally:
        restore_weight(lp)


def members_ahead(lp, turn):
    """How many members of its line green delivery `lp` waits behind: none outside a line or
    behind a first that is no green delivery, the whole line where it holds no place."""
    if not landing.green_delivery(lp.state.get("waiting_on") or {}):
        return 0
    members = landing.line(turn)
    if not members or not landing.green_delivery(members[0][1]["waiting_on"]):
        return 0
    anew = landing.landing_anew()
    places = [directory for directory, state in members
              if anew.isdisjoint(state["waiting_on"].get("after", ()))]
    return places.index(lp.run_dir) if lp.run_dir in places else len(places) or 1   # 1: on one landing anew


def turn_path(lp, upstream):
    """The delivery lock for `lp`'s repository and target."""
    url = gitcall.git(lp.wt, "remote", "get-url", "origin", check=False) or str(lp.state.get("repo"))
    return merge_lock_path(url, upstream)


def remote_key(url):
    """`host/owner/repo` for a clone URL, however it spells the repository.

    `git@github.com:acme/widget.git`, `ssh://git@github.com:22/acme/widget` and
    `https://github.com/Acme/widget` are one repository: the host and the path are what is
    kept, without a user, a port, a trailing `.git`, or the case GitHub ignores.  A local
    path is itself.
    """
    scp = re.fullmatch(r"(?:[^@/]+@)?([^:/]+):(?!//)(.+)", url)
    parts = urlsplit(url)
    host, path = (scp[1], scp[2]) if scp else (parts.hostname, parts.path)
    return f"{host}/{path.strip('/').removesuffix('.git')}".lower() if host else url


_LOCK_NAME = re.compile(r"\.merge-[0-9a-f]{64}\.lock")


def saved_turn_path(name):
    """The saved line lock under `config.RUNS`, or None if `name` is not a genuine lock basename."""
    if not isinstance(name, str) or not _LOCK_NAME.fullmatch(name):
        return None
    return config.RUNS / name


def merge_lock_path(url, upstream):
    """The delivery lock for one repository and target, however a clone spells it."""
    # A local checkout fallback may carry surrogate-escaped path bytes under the C locale;
    # hashing its raw bytes shares one lock with its UTF-8 spelling.
    raw = f"{remote_key(url)}\n{upstream}".encode("utf-8", "surrogateescape")
    digest = hashlib.sha256(raw).hexdigest()
    return config.RUNS / f".merge-{digest}.lock"


def merge(lp):
    """A passed writable run joins the line; a wake delivers its checked tree, a fork its PR.

    Never a model's call.

    Everything here is about `target` -- the branch the PR merges into -- and not about `base`,
    which is only where the run's branch was cut from.  They are the same branch unless the
    task said otherwise.
    """
    if not (lp.state.get("waiting_on") or {}).get("line"):
        require_review_pass(lp)
    lp.state.update(merged=False, merge_failed=False, merge_note=None, on_target=False)
    lp.step("merge")
    branch = lp.state["branch"]
    # merging is the job, so nothing here is a shrug: a run that cannot merge failed to deliver
    # and says so with exit 1.  `--no-merge` is how a run opts out of the job in the first place.
    if shutil.which("gh") is None:
        return roundloop.note(lp, "no `gh` on PATH; push and open the PR yourself", failed=True)
    if not (lp.state.get("waiting_on") or {}).get("line"):
        if not _origin_ready(lp, fetch_only=True):
            return False
        if "origin" not in gitcall.git(lp.wt, "remote", check=False).split():
            return roundloop.note(lp, f"{lp.state['repo']} has no `origin` remote to merge into", failed=True)
    upstream = lp.target if lp.target.startswith("origin/") else f"origin/{lp.target}"
    target_branch = upstream.split("/", 1)[1]
    if branch == target_branch:
        return roundloop.note(lp, f"this run works directly on {branch}, which is the branch it would merge "
                        "into, so there is no PR to open", failed=True)

    upstream_repo, permission = rights(lp)
    fork = upstream_repo and permission not in PUSH_RIGHTS

    def deliver():
        require_health(lp)
        if fork:
            return fork_and_pr(lp, target_branch, upstream_repo, permission)
        if not push(lp):
            return False
        url = open_pr(lp, target_branch)
        if not url or not wait_checks(lp, url):
            return False
        return do_merge(lp, url, upstream)

    if fork:
        return land(lp, upstream, lambda: roundloop.integrate(lp, upstream) and roundloop.final_check(lp, upstream),
                    deliver)
    return join_line(lp, upstream, deliver)


def own_pr_heads(state):
    """The PR heads that are this run's own: the head it reviewed and the one it pushed."""
    return state.get("head_sha"), state.get("delivery_sha")


def merge_own_pr(lp, url):
    """Deliver a reviewed PR through the same checks as a task run."""
    if lp.state.get("own_pr") and not lp.state.get("own_orchestrator"):
        return roundloop.note(lp, "no recorded writer for this PR; refusing the automatic merge",
                              failed=True)
    _merge_step(lp)
    upstream = lp.target if lp.target.startswith("origin/") else f"origin/{lp.target}"

    def deliver():
        current = pr_head(lp.run_dir, url, observe=observe_delivery(lp))
        remote = current["head"]
        expected = own_pr_heads(lp.state)
        ours = (remote["sha"] in expected
                and (current.get("base") or {}).get("ref") == upstream.removeprefix("origin/"))
        if current.get("merged") and ours:
            mark_merged(lp.state, lp.wt, remote["sha"], log=lp.log)
            lp.write()
            return True
        if current.get("state") != "open" or not ours:
            path = lp.run_dir / "pr-changed.log"
            path.write_text("The PR head or target changed, or the PR closed, since review.\n")
            lp.state["review_stale"] = True
            return fail_pr_landing(lp, {"line": path.read_text().strip(), "log": str(path)},
                                   landing=False)
        pinned = lp.state["review"]["head_sha"]
        # Keep the intended push before calling Git: a killed push may have gone through.
        if not lp.state.get("delivery_sha"):
            origin = lp.state["delivery_origin"] = _origin(lp)
            if _matches_source(url, origin, upstream.removeprefix("origin/"), remote, current, revert=True):
                lp.state["delivery_source"] = {"ref": remote["ref"], "repo": {
                    key: remote["repo"][key] for key in ("full_name", "clone_url")}}
        lp.state["delivery_sha"] = pinned
        lp.write()
        if remote["sha"] != pinned:
            push_pr_branch(lp, remote, pinned, remote["sha"])
        lp.state["head_sha"] = pinned
        lp.write()
        return wait_checks(lp, url) and do_merge(lp, url, upstream)

    return join_line(lp, upstream, deliver)


def pr_head(cwd, url, *, observe=None):
    """The pull request as GitHub describes it now, its head named, or an error: what a push
    to its branch and a merge of it stand on.

    An open PR's head commit is git's: its head repository's branch, which moves the moment a
    push succeeds, where GitHub's own read of it can show the head from before a push for
    seconds.  A merged or closed PR keeps the head GitHub closed it on, what merged: its branch
    may have moved or gone since."""
    api, owner, repo, number = pr_parts(url) or ("", "", "", "")
    if not api:
        raise config.Error(f"cannot read the PR: not a PR URL: {url}")
    current, why = gh_json(cwd, *api, f"repos/{owner}/{repo}/pulls/{number}")
    if observe and isinstance(current, dict) and current.get("state") == "open":
        # Even a failed ls-remote can follow a contradictory GitHub answer.
        observe(current)
    head = current.get("head") if isinstance(current, dict) else None
    if not (isinstance(head, dict) and isinstance(head.get("sha"), str) and head["sha"]
            and isinstance(current.get("base"), (dict, type(None)))):
        raise config.Error(f"cannot read the PR: {why or 'GitHub described it in another shape'}")
    if current.get("state") == "open":
        branch, source = _pr_branch(head)
        ref = f"refs/heads/{branch}"
        if not source:
            raise config.Error("cannot read the PR head from git: GitHub names no head repository")
        _, head["sha"], out = remote_tip(cwd, source, ref)
        if not head["sha"]:
            why = gitcall.diagnostic(out)[-400:] if out else f"no {ref}"
            raise config.Error(f"cannot read the PR head from git: {why}")
    return current


def remote_tip(cwd, source, ref, *, env=None, before_retry=None):
    """(git's exit code, the commit `ref` names in the repository at `source` or None, git's
    output).  Only `ref` itself counts: ls-remote also lists every ref whose name ends in it."""
    rc, out, err = gitcall.tool_run(["git", "-C", str(cwd), "ls-remote", "--", source, ref],
                                    env=env, before_retry=before_retry)
    if gitcall.stopped(rc, err):
        detail = gitcall.diagnostic((out + err).strip(), env)
        raise gitcall.Stopped(f"git ls-remote -- {source} {ref} stopped in {cwd}: {detail}")
    # git ends ls-remote lines at LF; git_out's strip() or splitlines() loses Unicode whitespace in refs.
    tip = next((oid for line in out.split("\n") if rc == 0
                for oid, sep, name in (line.rstrip("\r").partition("\t"),)
                if oid and sep and name == ref), None)
    return rc, tip, (out + err).strip()


def _pr_branch(remote):
    branch, repo = remote.get("ref"), remote.get("repo")
    source = repo.get("clone_url") if isinstance(repo, dict) else None
    if not _head_ref(branch):
        raise config.Error("invalid PR head ref")
    return branch, source if sendable(source) else None


def push_pr_branch(lp, remote, head, lease):
    """The commit `head` onto the PR branch GitHub describes (`remote`, the PR's head), over
    `lease` and nothing else: a push made by hand meanwhile is never overwritten."""
    branch, source = _pr_branch(remote)
    if not source:
        raise config.Error("cannot locate the PR branch to push to")
    rc, out = git_push(lp, f"--force-with-lease=refs/heads/{branch}:{lease}",
                       "--", source, _refspec(head, branch))
    if rc:
        raise config.Error(f"pushing to the PR branch failed: {gitcall.diagnostic(out)[-400:]}")


def finish_blocked(run_dir, state, exc, log, cfg):
    """The task cannot be done as written: a final state of its own, because there is no
    verdict on work here and nothing a resume could spend.  The orchestrator that wrote
    the task hears why and writes a new one."""
    from . import worktrees  # here, not at the top: it reaches run
    log(f"BLOCKED {exc}")
    state.update({"state": "blocked", "verdict": "BLOCKED", "error": str(exc),
                  "blocked": exc.section, "finished_at": time.time()})
    state.pop("quota_dry", None)
    transitions.drop_error_retry(state, episode=True)
    run_record.save_state(run_dir, state)
    handback.record_result(run_dir, state, log, cfg)
    worktrees.settle_run(state, run_dir, log)
    return state


def end_on_dependency(cfg, run_dir, state, log, why):
    """End a run cut from a dependency's passed tip, blocked, with the branch to relaunch from."""
    return finish_blocked(run_dir, state, turns.Blocked(why, f"## Blocked\n\n{why}"), log, cfg)


def suite_red(state, failure):
    """Whether a landing failure is the change's own tests going red: a suite piece red on its
    tree after the target alone passed, or a required check failed.  A conflict with the
    target, a head moved past its review, a red target or the rules' size is no such failure:
    nothing there says the review let a defect through.  Nor is a piece a target's repair
    fails: it lands on the red target, which the lander never probes for it."""
    return (("piece" in failure and not state.get("repair"))
            or failure.get("line", "").startswith("required checks failed:"))


def fail_pr_landing(lp, failure, landing=True):
    """The PR's writer fixes a red landing tree, just as it fixes review findings.

    A `landing` red -- the line's check, a required check, a rebase the tip conflicts with --
    gets the run's fixer turn on the PR branch and a re-review that spends no round, however
    the round budget stands (`landing_fix`, read by `review_pr_round`), up to CONFLICT_ROUNDS
    times for one landing, as a task run's landing fixer gets.  A PR whose head moved past its
    review, in the line or under its delivery, or that closed (`landing` off) is reviewed as a
    round, as any new head is, while rounds are left.
    """
    text = (prompts.saved_findings(lp.run_dir, lp.state) + "\n\n## Landing failed\n"
            + Path(failure["log"]).read_text() + prompts.excused(failure))
    path = lp.run_dir / "landing-findings.md"
    path.write_text(text)
    lp.findings = text
    lp.state.update(verdict="FAIL", findings=text[-8000:], findings_file=str(path),
                    final_check={"outcome": "failed", "where": "landing", "line": failure["line"],
                                 "log": str(failure["log"])})
    lp.state["review"] = {**lp.state["review"], "verdict": "FAIL", "overridden": failure["line"]}
    # the round's delivery is settled in this same write: a resume after it reviews the next head
    lp.state.pop("waiting_on", None)
    lp.state.pop("line_joined", None)
    lp.state.pop("own_pr_round_pending", None)
    lp.state.pop("landing_fix", None)
    if landing:
        count_landing(lp, failure)
    count = landing_count(failure)
    reds = lp.state.get(count, 0)
    if lp.state.get("own_pr") and (reds <= roundloop.CONFLICT_ROUNDS if landing else lp.rnd < lp.rounds):
        lp.state.update(state="running", finished_at=None, own_pr_wait=lp.state["head_sha"])
        if landing:
            lp.state["landing_fix"] = True
    else:
        if landing:
            how = "conflicted with the target" if count == "landing_conflicts" else "failed"
            lp.state["merge_note"] = f"landing {how} {reds} times: {failure['line']}"
        # the counts bound one landing; a person who resumes the ended run starts a new one
        forget_landing_counts(lp.state)
        lp.state.update(state="fail", finished_at=time.time())
    lp.write()
    return False
