"""How much a test resembles the change or a new test file.

Compare the change's added and removed lines outside timed tests (`scores`), or each new
test file's text (`nearest`), with tests as the base commit holds them, keeping no index.
Words (`[A-Za-z_][A-Za-z0-9_]{2,}`) count once per file. Rare words weigh more, longer files less.
"""

from collections import Counter
from contextlib import ExitStack
from functools import partial
from io import BytesIO
import math
import os
import re
import resource
import subprocess

from . import gitcall

WORD = re.compile(rb"[A-Za-z_][A-Za-z0-9_]{2,}")
_BATCH = 500


def _git_path(name):
    if not isinstance(name, str):
        return None
    file = name.partition("::")[0]
    while file.startswith("./"):
        file = file[2:]
    bad = not file or file.startswith("/") or any(c in file for c in "\0\n\r")
    return None if bad or any(p in ("", ".", "..") for p in file.split("/")) else file


def _run(wt, *args, data=None, env=None, stdout=None):
    cmd = ["git", "-C", str(wt), *args]
    try:
        if stdout is not None:
            proc = gitcall.run_capped(cmd, gitcall.local_cap(), data=data, stdin=subprocess.PIPE,
                                      stdout=stdout, env=gitcall.call_env(env))
            return stdout if proc.returncode == 0 else None
        code, out, _ = gitcall.tool_run(cmd, decode=bytes, data=data, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out if code == 0 else None


def changed_files(wt, base, *, env=None):
    """Both sides of a rename and deletions too, as in runs.task_files."""
    names = _run(wt, "diff", "--name-only", "--no-renames", "-z", f"{base}...HEAD", "--", env=env)
    if names is not None:
        return {raw.decode("utf-8", "surrogateescape") for raw in names.split(b"\0") if raw}


def _changed_words(wt, base, keep, env):
    changed = set()
    for i in range(0, len(keep), _BATCH):
        diff = _run(wt, "diff", "-U0", "--no-renames", "--no-color", "--no-ext-diff",
                    "--no-textconv", f"{base}...HEAD", "--",
                    *(f":(top,literal){p}".encode("utf-8", "surrogateescape")
                      for p in keep[i:i + _BATCH]), env=env)
        if diff is None:
            return None
        in_hunk = False
        for line in diff.split(b"\n"):
            if line.startswith(b"diff --git "):
                in_hunk = False
            elif line.startswith(b"@@ "):
                in_hunk = True
            elif in_hunk and line[:1] in (b"+", b"-") and b"\0" not in line:
                changed.update(WORD.findall(line[1:]))
    return changed


def _batch_blobs(wt, base, files, env):
    if not isinstance(base, str) or len(base) not in (40, 64):
        return {}
    if not re.fullmatch(r"[0-9a-f]+", base):
        return {}
    out = _run(wt, "--literal-pathspecs", "ls-tree", "--full-tree", "-z", base, "--",
               *(p.encode("utf-8", "surrogateescape") for p in files), env=env)
    blobs = {}
    for entry in (out or b"").split(b"\0")[:-1]:
        meta, tab, name = entry.partition(b"\t")
        fields = meta.split()
        if (tab and len(fields) == 3 and fields[1] == b"blob"
                and len(fields[2]) == len(base) and re.fullmatch(rb"[0-9a-f]+", fields[2])):
            blobs[name.decode("utf-8", "surrogateescape")] = fields[2] + b"\0"
    return blobs


def _batch_output(stack):
    # A file size limit can cut off Git's output even on a memory file.
    create = getattr(os, "memfd_create", None)
    try:
        if create and resource.getrlimit(resource.RLIMIT_FSIZE)[0] == resource.RLIM_INFINITY:
            return stack.enter_context(open("test-bodies", "rb", opener=lambda name, flags: create(name)))
    except (OSError, ValueError):
        pass


def _file_words(wt, base, files, *, changed=None, subsequent=False, env=None, observe=None):
    """Reduce each file to a length and its matches unless `nearest` needs the full sets."""
    # Even the last batch can walk the same large tree hundreds of times. A single
    # remaining path or a small suite needn't start another Git process.
    listed = len(files) == _BATCH or (subsequent and len(files) > 1)
    blobs = _batch_blobs(wt, base, files, env) if listed else {}
    req = b"".join(blobs.get(p) or f"{base}:{p}\0".encode("utf-8", "surrogateescape") for p in files)
    with ExitStack() as stack:
        out = _run(wt, "cat-file", "--batch", "-z", data=req, env=env, stdout=_batch_output(stack))
        if out is None:
            return None
        if isinstance(out, bytes):
            out = stack.enter_context(BytesIO(out))
        return _batch_words(out, files, changed, observe)


def _batch_words(out, files, changed, observe):
    try:
        end = out.seek(0, os.SEEK_END)
        out.seek(0)
    except OSError:
        return None
    found = {}
    for path in files:
        try:
            line = out.readline()
            if not line.endswith(b"\n"):
                return None
            head = line.split()
            if (len(head) != 3 or head[1] not in (b"blob", b"tree", b"commit", b"tag")
                    or not head[2].isdigit()):
                continue
            size = int(head[2])
            if size >= end - out.tell():
                return None
            body = out.read(size)
            if len(body) != size or out.read(1) != b"\n":
                return None
        except (OSError, ValueError):
            return None
        if head[1] == b"blob":
            words = None
            try:
                if b"\0" not in body:
                    body.decode("utf-8")
                    words = set(WORD.findall(body))
                    found[path] = words if changed is None else (len(words), tuple(words & changed))
            except UnicodeDecodeError:
                pass
            if observe:
                observe(path, words, body)
            del words
        del body
    return found


def rarity(n, counts):
    return {w: math.log(1 + (n - k + 0.5) / (k + 0.5)) for w, k in counts.items()}


def scores(wt, base, times, files, renamed, *, env=None, scan=None):
    """scan can observe the batched read of base blobs for the compared paths.
    Without changed words there's no ranking, so it can defer the read entirely."""
    entries = {name: p for name in times if (p := _git_path(name))}
    keep = sorted(files - set(entries.values()) - renamed)
    if not entries or (changed := _changed_words(wt, base, keep, env)) is None or not (changed or scan):
        return {}
    read = partial(_read, wt, base, entries.values(), changed, env)
    matches = scan(keep if changed else None, read) if scan else read()
    if not matches:
        return {}
    score = _scores(matches)
    return {name: score[p] for name, p in entries.items() if p in score}


def _read(wt, base, files, changed=None, env=None, observe=None):
    paths = list(dict.fromkeys(files))
    matches = {}
    for i in range(0, len(paths), _BATCH):
        batch = _file_words(wt, base, paths[i:i + _BATCH], changed=changed, subsequent=i > 0,
                            env=env, observe=observe)
        if batch is None:
            return None
        matches.update(batch)
    return matches


def nearest(wt, base, head, existing, added, most=2):
    """The `most` closest files on the base for each new test that share a word with it, breaking
    ties by path."""
    new = _read(wt, head, added) or {}
    possible = set().union(*new.values())
    matches = _read(wt, base, existing, possible) if possible else None
    for path in added:
        score = {}
        if matches and (changed := new.get(path)):
            score = _scores({p: (n, changed.intersection(common)) for p, (n, common) in matches.items()})
        yield path, sorted(score, key=lambda p: (-score[p], p))[:most]


def _scores(matches):
    if not matches or not (held := Counter(w for _, common in matches.values() for w in common)):
        return {}
    mean = sum(n for n, _ in matches.values()) / len(matches) or 1
    rare = rarity(len(matches), held)
    return {p: math.fsum(rare[w] for w in common) / (0.25 + 0.75 * n / mean + 1 / 1.2)
            for p, (n, common) in matches.items() if common}
