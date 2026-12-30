"""Runner-reported flakes in chosen checks of a reviewed head that reached merge."""

from collections.abc import Iterable
from itertools import groupby
import math
from pathlib import Path
import re
import sqlite3
import subprocess

from . import config, history, land, local_objects, look, record, suite_maintenance, transitions

_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_MODES = {b"40000", b"100644", b"100755", b"120000", b"160000"}

# Keep even unusable checks in the join. Dropping one could hide a second attempt.
_CANDIDATES = """
SELECT CAST(t.test AS BLOB), CAST(t.run_id AS BLOB), CAST(r.change AS BLOB),
       CAST(t.tree AS BLOB), CAST(r.merge_sha AS BLOB), t.at, t.rowid,
       CAST(c.split_id AS BLOB),
       CASE WHEN c.command=?4 AND c.exit=0 AND c.narrow=0 AND c.rerun IN (0,1)
                 AND typeof(c.split_id) IN ('null','text') THEN c.rerun END,
       CASE WHEN c.started_at BETWEEN r.started_at AND r.finished_at THEN c.started_at END,
       CASE WHEN c.finished_at BETWEEN c.started_at AND r.finished_at THEN c.finished_at END
FROM test_reds t
JOIN checks c USING (run_id, tree, round, kind)
JOIN runs r USING (run_id)
LEFT JOIN test_reds red ON red.run_id=t.run_id AND red.tree=t.tree AND red.round=t.round
    AND red.kind=t.kind AND red.test=t.test AND red.flaky=0
WHERE r.repo=?1 AND r.final_state='pass'
    AND t.kind='chosen' AND t.flaky=1 AND t.at BETWEEN ?2 AND ?3
    AND typeof(t.round)='integer' AND t.round>0 AND red.run_id IS NULL
    AND r.started_at > -9e999 AND r.finished_at BETWEEN t.at AND ?3
    AND typeof(t.test)='text' AND typeof(t.run_id)='text' AND typeof(r.change)='text'
    AND typeof(t.tree)='text' AND typeof(r.merge_sha)='text'
ORDER BY t.rowid, c.rowid
"""


def _name(value):
    return (isinstance(value, str) and bool(value.strip())
            and "\0" not in value and value.splitlines() == [value])


def _interval(start, end):
    return (type(start) in (float, int) and type(end) in (float, int)
            and -math.inf < start <= end < math.inf)


def _receipt(run_id, checkout, target, change):
    """The approved head, merge and dates of this checkout's run, if still recorded."""
    if (not _name(run_id) or run_id in (".", "..") or run_id != run_id.strip()
            or re.search(r"[/\\\x00-\x1f\x7f]", run_id)):
        return
    try:
        with look.aside():   # A different process may have replaced the receipt during this pass.
            state = record.saved(config.RUNS / run_id)
        if not state or record.no_review(state):
            return
    except (AttributeError, TypeError, ValueError, OverflowError):
        return   # malformed saved policy
    branch = state.get("target", state.get("base"))
    if (state.get("run_id") != run_id or state.get("repo") != str(checkout)
            or not isinstance(branch, str) or branch.removeprefix("origin/") != target):
        return
    if (state.get("state") != "pass" or state.get("merged") is not True or state.get("verdict") != "PASS"
            or state.get("on_target") or state.get("unattended")
            or transitions.run_kind(state) not in ("task", "seat PR")):
        return
    pr = state.get("review_pr")
    if pr is not None and (state.get("own_pr") is not True or not transitions.pr_key(pr)
                           or transitions.change_name(state) != change):
        return
    notes = state.get("followups", [])
    if not isinstance(notes, list) or any(not isinstance(n, str) or n.startswith("flaky:") for n in notes):
        return
    review = state.get("review")
    if not isinstance(review, dict) or review.get("no_review") or review.get("verdict") != "PASS":
        return
    code = review.get("returncode")
    if (pr or "returncode" in review) and (type(code) is not int or code != 0):
        return
    start, end = state.get("started_at"), state.get("finished_at")
    if _interval(start, end) and (review.get("done_when") is True
                                  or pr and review.get("done_when", False) is None):
        return review.get("passed_head_sha"), record.merge_sha(state), start, end


def _attempt(rows, encoding, at):
    """Bounds covering the report and its complete green attempt."""
    splits = []
    first, last = at, at
    finished_by_report = False
    for *_, split, rerun, started, finished in rows:
        # history._started sees the same command again after the first insert, in any group order.
        if rerun != bool(splits) or started is None or finished is None:
            return
        splits.append(split.decode(encoding) if split is not None else None)
        first, last = min(first, started), max(last, finished)
        finished_by_report |= finished <= at
    if finished_by_report and history.complete_chosen_groups(splits):
        return first, last


def sightings(db, checkout, target, command, since, until):
    """Distinct (test, run_id, change, reviewed_head, merge_sha, at) observations in [since, until]."""
    if (not isinstance(checkout, Path) or not checkout.is_absolute() or not checkout.name
            or not _name(target) or not _interval(since, until)
            or not isinstance(command, str) or not command.strip() or "\0" in command):
        return []
    found, receipts = {}, {}
    try:
        # Decode per row so one damaged TEXT value cannot hide the rest.
        encoding = db.execute("PRAGMA encoding").fetchone()[0]
        if isinstance(encoding, bytes):
            encoding = encoding.decode("ascii")
        rows = db.execute(_CANDIDATES, (checkout.name, since, until, command))
        for (*raw, at, _), checks in groupby(rows, lambda row: row[:7]):
            try:
                attempt = _attempt(checks, encoding, at)
                if not attempt:
                    continue
                test, run_id, change, head, merge = (v.decode(encoding) for v in raw)
            except UnicodeDecodeError:
                continue
            if (not _name(test) or not _name(change)
                    or not all(_SHA.fullmatch(sha) and sha.strip("0") for sha in (head, merge))):
                continue
            if run_id not in receipts:
                receipts[run_id] = _receipt(run_id, checkout, target, change)
            if not receipts[run_id]:
                continue
            approved, merged, start, end = receipts[run_id]
            first, last = attempt
            if (approved, merged) == (head, merge) and start <= first and last <= end <= until:
                found[test, run_id, change, head, merge, at] = None
    except (sqlite3.Error, UnicodeError, OverflowError):
        return []
    return list(found)


def _qualifies(items):
    return len({r[2] for r, _ in items}) > 1 and len({t for _, t in items}) > 1 and len({r[4] for r, _ in items}) > 1


def _batch_check(git, queries, width):
    if not queries:
        return {}
    out = git("-c", "core.packedGitWindowSize=4m", "-c", "core.packedGitLimit=16m",
              "-c", "core.deltaBaseCacheLimit=16m", "cat-file", "--batch-check=%(objectname) %(objecttype)",
              input="".join(f"{query}\n" for query in queries).encode())
    if not out.returncode and not out.stderr and out.stdout.endswith(b"\n"):
        lines = out.stdout[:-1].split(b"\n")
        if len(lines) == len(queries):
            return {q: (oid, kind) for q, raw in zip(queries, lines)
                    for oid, sep, kind in [raw.decode("utf-8", "replace").partition(" ")]
                    if sep and local_objects._oid(oid, width) and kind in ("commit", "tree", "blob")}
    if len(queries) == 1:
        return {}
    mid = len(queries) // 2
    return _batch_check(git, queries[:mid], width) | _batch_check(git, queries[mid:], width)


def _resolve(git, tip, items, width):
    steps = lambda c, p: [f"{c}:{'/'.join(parts[:i])}" for parts in [p.split("/")] for i in range(1, len(parts))]
    queries = dict.fromkeys(q for path, row in items for c in (tip, row[3], row[4])
                            for q in (c, f"{c}^{{tree}}", *steps(c, path), f"{c}:{path}"))
    resolved = _batch_check(git, list(queries), width)

    def chain(commit, path):
        root = resolved.get(f"{commit}^{{tree}}")
        if resolved.get(commit) != (commit, "commit") or not root or root[1] != "tree":
            return None
        subs = [resolved.get(q) for q in steps(commit, path)]
        leaf = resolved.get(f"{commit}:{path}")
        if not all(s and s[1] == "tree" for s in subs) or not leaf or leaf[1] != "blob":
            return None
        trees = (root[0], *(s[0] for s in subs))
        return root[0], leaf[0], trees, {commit, *trees, leaf[0]}

    matched = [(path, row, found[1][0], found[0][1], tuple(x[0] for x in found),
                tuple(t for x in found for t in x[2]), set().union(*(x[3] for x in found)))
               for path, row in items if all(found := [chain(c, path) for c in (tip, row[3], row[4])])
               and found[0][1] == found[1][1] == found[2][1]]
    root = resolved.get(f"{tip}^{{tree}}")
    return matched, (root[0] if resolved.get(tip) == (tip, "commit") and root and root[1] == "tree" else None)


def _read_trees(pack_git, oids, width):
    # Parse raw tree bytes so high-bit modes Git normalizes (e.g. 300644, 240000) cannot pass.
    out = pack_git("-c", "core.packedGitWindowSize=4m", "-c", "core.packedGitLimit=16m",
                   "-c", "core.deltaBaseCacheLimit=16m", "cat-file", "--batch",
                   input="".join(f"{oid}\n" for oid in oids).encode("ascii"))
    if out.returncode or out.stderr:
        return None
    trees, buf, at, raw_len = {}, out.stdout, 0, width // 2
    for oid in oids:
        if (nl := buf.find(b"\n", at)) < 0:
            return None
        header = buf[at:nl].decode("ascii", "replace").split(" ")
        if len(header) != 3 or header[0] != oid or header[1] != "tree" or not header[2].isdigit():
            return None
        end = nl + 1 + int(header[2])
        if end >= len(buf) or buf[end:end + 1] != b"\n":
            return None
        body, at, entries, pos = buf[nl + 1:end], end + 1, {}, 0
        while pos < len(body):
            sp = body.find(b" ", pos)
            nul = body.find(b"\0", sp + 1)
            if sp <= pos or nul <= sp + 1 or nul + 1 + raw_len > len(body):
                entries = None; break
            mode, name, target = body[pos:sp], body[sp + 1:nul], body[nul + 1:nul + 1 + raw_len].hex()
            if mode not in _MODES or b"/" in name or name in entries or not local_objects._oid(target, width):
                entries = None; break
            entries[name] = (mode, target)
            pos = nul + 1 + raw_len
        if entries is not None:
            trees[oid] = entries
    return trees if at == len(buf) else None


def _prove_subset(git, tip, tip_root, subset, width, safe_walk=False, tip_checked=False):
    if not subset:
        return []
    claims = {}
    for _, row, deps in subset:
        claims.setdefault(row[4], set()).update(deps)

    def inspect(pack_git, found):
        checked, _ = _resolve(pack_git, tip, [(p, r) for p, r, _ in subset if r[4] in found], width)
        if not checked:
            return []
        tree_oids = list(dict.fromkeys(oid for *_, oids, _ in checked for oid in oids))
        if (trees := _read_trees(pack_git, tree_oids, width)) is None:
            return None

        def link_ok(root, parts, blob):
            cur = root
            for part in parts[:-1]:
                if not (entry := trees.get(cur, {}).get(part.encode())) or entry[0] != b"40000":
                    return False
                cur = entry[1]
            leaf = trees.get(cur, {}).get(parts[-1].encode())
            return bool(leaf and leaf[0] in (b"100644", b"100755") and leaf[1] == blob)

        return [(path, blob, row, head_tree) for path, row, head_tree, blob, roots, _, _ in checked
                if all(link_ok(root, path.split("/"), blob) for root in roots)]

    if (proved := local_objects._prove(git, tip, claims, inspect, safe_walk=safe_walk)) is not None:
        return proved[1] or []
    if not safe_walk:
        return _prove_subset(git, tip, tip_root, subset, width, True, False)
    if len(subset) == 1 or (not tip_checked and local_objects._prove(git, tip, {tip: {tip_root}}, safe_walk=True) is None):
        return []
    mid = len(subset) // 2
    return (_prove_subset(git, tip, tip_root, subset[:mid], width, True, True)
            + _prove_subset(git, tip, tip_root, subset[mid:], width, True, True))


def repeated(cwd, tip, rows):
    """Test paths still at the same local regular-file blob at tip across two changes, trees and merges."""
    if not local_objects._oid(tip) or isinstance(rows, (str, bytes, bytearray)) or not isinstance(rows, Iterable):
        return {}
    width, groups, seen = len(tip), {}, set()
    for row in rows:
        if (isinstance(row, tuple) and len(row) == 6 and _name(row[0]) and _name(row[1]) and _name(row[2])
                and local_objects._oid(row[3], width) and local_objects._oid(row[4], width)
                and type(row[5]) in (int, float) and math.isfinite(row[5])
                and suite_maintenance._file(path := land._file(row[0])) and row not in seen):
            seen.add(row); groups.setdefault(path, []).append(row)
    items = [(p, r) for p, g in groups.items() if _qualifies([(r, r[3]) for r in g]) for r in g]
    if not items:
        return {}
    try:
        with local_objects.reader(cwd, "sha1" if width == 40 else "sha256") as (git, matches_format):
            if not matches_format():
                return {}
            matched, tip_root = _resolve(git, tip, items, width)
            if not tip_root:
                return {}
            by_path = {}
            for path, row, head_tree, _, _, _, deps in matched:
                by_path.setdefault(path, []).append((row, head_tree, deps))
            subset = [(p, r, d) for p, es in by_path.items() if _qualifies([(r, t) for r, t, _ in es]) for r, _, d in es]
            verified = _prove_subset(git, tip, tip_root, subset, width)
    except (config.Error, OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError):
        return {}
    confirmed = {}
    for path, blob, row, head_tree in verified:
        confirmed.setdefault(path, []).append((blob, row, head_tree))
    return {p: (next(iter(blobs)), sorted(obs, key=lambda item: item[0][5], reverse=True))
            for p, es in confirmed.items()
            if len(blobs := {b for b, _, _ in es}) == 1 and _qualifies(obs := [(r, t) for _, r, t in es])}
