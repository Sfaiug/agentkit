"""Default branches requested for shadow verification, never evidence of coverage or freshness."""

import hashlib
import io
import json
import re
import time

from . import config, gitcall, orch, record

WINDOW = 1 << 16  # enough for a path or ref even with every byte JSON-escaped


def _request(repo, env, previous):
    code, out, _ = gitcall.tool_run(
        ["git", "-C", str(repo), "for-each-ref", "--count=1",
         "--format=%(refname)%09%(symref)%09%(objectname)%09%(objecttype)", config.RULES_REF],
        env=dict(env, GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL=""),
        timeout=1, decode=gitcall.probe_decode)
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


def _previous(path, wanted):
    """Bound a single entry, never the number of checkouts a previous pass could have seen."""
    decoder, digest, kept = json.JSONDecoder(), hashlib.sha256(), {}
    with config.open_regular(path) as raw, io.TextIOWrapper(raw, "utf-8", newline="") as stream:
        text, pos, eof = "", 0, False

        def take(token):
            nonlocal text, pos, eof
            if not eof and len(text) - pos < WINDOW:
                more = stream.read(WINDOW)
                eof = len(more) < WINDOW
                digest.update(more.encode())
                text, pos = text[pos:] + more, 0
            pos = json.decoder.WHITESPACE.match(text, pos).end()
            if text.startswith(token, pos):
                pos = json.decoder.WHITESPACE.match(text, pos + len(token)).end()
                return True
            return False

        if not take("{"):
            raise ValueError
        if not take("}"):
            while True:
                key, pos = decoder.raw_decode(text, pos)
                if not isinstance(key, str) or not take(":"):
                    raise ValueError
                row, pos = decoder.raw_decode(text, pos)
                if key in wanted:
                    kept[key] = row
                if take("}"):
                    break
                if not take(","):
                    raise ValueError
        if pos != len(text) or stream.read(1):
            raise ValueError
    return digest.digest(), kept


def publish(fetched):
    """Replace the last pass as a whole so gaps break continuity, even on a partial fetch."""
    path = config.STATE / "verification.json"
    try:
        digest, previous = _previous(path, set(map(str, fetched)))
    except (OSError, ValueError, RecursionError, MemoryError):
        digest, previous = None, {}

    requests = {}
    for repo, env in fetched.items():
        try:
            if row := _request(repo, env, previous.get(str(repo))):
                requests[str(repo)] = row
        except record.StopRequested:
            raise
        except Exception:
            continue

    try:
        data = json.dumps(requests, sort_keys=True).encode()
        if hashlib.sha256(data).digest() != digest:
            path.parent.mkdir(parents=True, exist_ok=True)
            orch.replace_file(path, data)
    except record.StopRequested:
        raise
    except Exception:
        pass
