"""Default branches requested for shadow verification, never evidence of coverage or freshness."""

import json
import re
import time

from . import config, gitcall, orch, record


def _request(repo, previous):
    code, out, _ = gitcall.tool_run(
        ["git", "-C", str(repo), "for-each-ref", "--count=1",
         "--format=%(refname)%09%(symref)%09%(objectname)%09%(objecttype)", config.RULES_REF],
        env=gitcall.local_checkout_env(repo), timeout=1, decode=gitcall.probe_decode)
    if code != 0 or not out:
        return
    # The ref pattern also matches descendants, and a direct ref has no default branch name.
    ref, branch, tip, kind = out.removesuffix("\n").split("\t")
    if (ref != config.RULES_REF or not branch.startswith("refs/remotes/origin/")
            or kind != "commit" or not re.fullmatch(r"(?!0+$)(?:[0-9a-f]{40}|[0-9a-f]{64})", tip)):
        return
    target = branch.removeprefix("refs/remotes/")
    noticed = previous.get("noticed") if isinstance(previous, dict) else None
    if not (record.finite_number(noticed) and noticed > 0
            and previous.get("target") == target and previous.get("tip") == tip):
        noticed = time.time()
    if record.finite_number(noticed) and noticed > 0:
        return {"target": target, "tip": tip, "noticed": noticed}


def publish(repos):
    """Replace the last pass as a whole so gaps break continuity, even on a partial fetch."""
    path = config.STATE / "verification.json"
    try:
        raw = config.read_regular(path)
        previous = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        raw, previous = b"", {}
    if not isinstance(previous, dict):
        previous = {}

    requests = {}
    for repo in repos:
        try:
            if row := _request(repo, previous.get(str(repo))):
                requests[str(repo)] = row
        except record.StopRequested:
            raise
        except Exception:
            continue

    try:
        data = json.dumps(requests, sort_keys=True).encode()
        if data != raw:
            path.parent.mkdir(parents=True, exist_ok=True)
            orch.replace_file(path, data)
    except record.StopRequested:
        raise
    except Exception:
        pass
