"""Probable cross-file test rules from simple filename patterns in the protected target tree.

Heuristic counterfactual hints only, never a dependency claim, approval or reason to skip checks.
"""

from collections.abc import Iterable, Mapping
import fnmatch, hashlib, posixpath, re, subprocess
from itertools import islice
from pathlib import PurePosixPath

from . import config, gitcall, local_objects, record, suite_maintenance

MAX_CHANGED = 4_096
MAX_TESTS = 20_000
MAX_BYTES = 64 * 1024 * 1024
MAX_PATTERNS_PER_BLOB = 64
MAX_COMBINATIONS = 200_000
MAX_OUTPUT = 64
_LOOKUP_BATCH, _LOOKUP_BYTES, _SIZE_BATCH = 500, 64 * 1024, 1_000
_READ_BATCH_OIDS, _READ_BATCH_BYTES = 512, 4 * 1024 * 1024
_QUOTED = re.compile(
    rb"""(['"`])(?=[A-Za-z0-9._/*-]{0,255}\.)(?=[A-Za-z0-9._/*-]{0,255}\*)([A-Za-z0-9._/*-]{3,256})\1"""
)


def _relative(path):
    return (isinstance(path, str) and "\0" not in path
            and all(part not in ("", ".", "..") for part in path.split("/")))


def _chunks(items, weight, max_count, max_weight):
    batch, total = [], 0
    for item in items:
        size = weight(item)
        if batch and (len(batch) >= max_count or total + size > max_weight):
            yield batch
            batch, total = [], 0
        batch.append(item)
        total += size
    if batch:
        yield batch


def _lookup_batches(names):
    selected, groups = set(names), {}
    for name in names:
        depth = sum(str(parent) in selected for parent in PurePosixPath(name).parents)
        groups.setdefault(depth, []).append(name)
    for group in groups.values():
        yield from _chunks(group, lambda name: len(name.encode()), _LOOKUP_BATCH, _LOOKUP_BYTES)


def _blob_sizes(git, oids):
    sizes, total = {}, 0
    for batch in _chunks(oids, lambda _: 1, _SIZE_BATCH, _SIZE_BATCH):
        res = git("cat-file", "--batch-check",
                  input="".join(f"{o}\n" for o in batch).encode("ascii"))
        if res.returncode or res.stderr or not res.stdout.endswith(b"\n"):
            return None
        lines = res.stdout[:-1].split(b"\n")
        if len(lines) != len(batch):
            return None
        for oid, raw in zip(batch, lines):
            parts = raw.decode("ascii").split(" ")
            if len(parts) != 3 or parts[0] != oid or parts[1] != "blob" or not parts[2].isdecimal():
                return None
            if (total := total + (size := int(parts[2]))) > MAX_BYTES:
                return None
            sizes[oid] = size
    return sizes


def _read_blobs(git, batch, sizes):
    res = git("cat-file", "--batch",
              input="".join(f"{o}\n" for o in batch).encode("ascii"))
    if res.returncode or res.stderr:
        return None
    data, pos, found = res.stdout, 0, []
    for oid in batch:
        size = sizes[oid]
        head = f"{oid} blob {size}\n".encode("ascii")
        if not data.startswith(head, pos):
            return None
        pos, end = pos + len(head), pos + len(head) + size
        if data[end:end + 1] != b"\n":
            return None
        found.append((oid, data[pos:end]))
        pos = end + 1
    return found if pos == len(data) else None


def _patterns(blob):
    found = []
    for match in _QUOTED.finditer(blob):
        pat = match[2].decode("ascii")
        if pat not in found and _relative(pat):
            found.append(pat)
            if len(found) >= MAX_PATTERNS_PER_BLOB:
                break
    return found


def _matches_any(pats, changed, local, remaining):
    for pat in pats:
        for target in (changed if "/" in pat else local):
            if remaining <= 0:
                return None, 0
            remaining -= 1
            if fnmatch.fnmatchcase(target, pat):
                return True, remaining
    return False, remaining


def matches(checkout, tree, times, changed_paths, excluded=()):
    """Timed existing regular test files in `tree` whose quoted filename patterns match
    `changed_paths`, in (measured seconds, name) order once each; None if unavailable or over
    bounds."""
    if (not isinstance(tree, str) or not local_objects._oid(tree := tree.lower())
            or not isinstance(times, Mapping)
            or isinstance(changed_paths, (str, bytes, bytearray))
            or not isinstance(changed_paths, Iterable)):
        return None
    raw_changed = list(islice(changed_paths, MAX_CHANGED + 1))
    if len(raw_changed) > MAX_CHANGED:
        return None
    changed = list(dict.fromkeys(p for p in raw_changed if _relative(p)))
    if not changed:
        return []
    skip = set(excluded or ()) | set(changed)
    candidates = {name: float(raw) for name, raw in times.items()
                  if isinstance(name, str) and name not in skip and suite_maintenance._file(name)
                  and len(name.encode()) <= 4096 and record.finite_number(raw) and raw >= 0}
    if len(candidates) > MAX_TESTS:
        return None
    if not candidates:
        return []
    by_dir = {}
    for path in changed:
        by_dir.setdefault(posixpath.dirname(path), []).append(posixpath.basename(path))
    digest = (hashlib.sha1 if len(tree) == 40 else hashlib.sha256)(b"tree 0\0")
    empty = digest.hexdigest()
    try:
        with local_objects.reader(checkout, digest.name) as (git, matches_format):
            if not matches_format():
                return None
            if tree == empty:
                return []
            by_blob = {}
            for batch in _lookup_batches(list(candidates)):
                if (found := suite_maintenance._blobs(git, empty, tree, batch)) is None:
                    return None
                for name, oid in found.items():
                    if name not in candidates or not local_objects._oid(oid, len(tree)):
                        return None
                    by_blob.setdefault(oid, []).append(name)
            if not by_blob or (sizes := _blob_sizes(git, oids := list(by_blob))) is None:
                return [] if not by_blob else None
            remaining, matched = MAX_COMBINATIONS, []
            for batch in _chunks(oids, sizes.__getitem__, _READ_BATCH_OIDS, _READ_BATCH_BYTES):
                if (blobs_read := _read_blobs(git, batch, sizes)) is None:
                    return None
                for oid, blob in blobs_read:
                    if not (pats := _patterns(blob)):
                        continue
                    for name in by_blob[oid]:
                        hit, remaining = _matches_any(
                            pats, changed, by_dir.get(posixpath.dirname(name), ()), remaining)
                        if hit is None:
                            return None
                        if hit:
                            matched.append((candidates[name], name))
    except (gitcall.Stopped, record.StopRequested):
        raise
    except (config.Error, OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return None
    matched.sort()
    return [name for _, name in matched[:MAX_OUTPUT]]
