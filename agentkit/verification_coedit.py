"""Timed files that recent commits changed together with the files a change touches.

An observation to compare with what a round ran, never a reason to run, skip or credit a test.
Each call reads one short window of the base's own history: an index could go stale and would grow.
"""

from collections import Counter
from collections.abc import Iterable, Mapping
import math, os, re, subprocess, time
from typing import NamedTuple

from . import (config, delivery_latency, gitcall, landing_history, local_objects, record,
               verification_delta, verification_patterns)

COMMITS = 384
BROAD = 128     # paths: a commit of more, such as an import, would relate everything
FADE = 64       # commits back at which one counts half
SECONDS = 2     # the window took 0.1 to 0.26 CPU seconds, and no round waits longer for it
_REGULAR = (0o100644, 0o100755)
_MODES = (0, *_REGULAR, 0o120000, 0o160000)
_RAW_FLAGS = ("--raw", "-z", "--no-renames", "--no-abbrev", "--no-ext-diff", "--no-textconv")
_UNSAFE_NAME = re.compile(r"[\s:\\]")
# Ordered adjacent ASCII punctuation marks except underscore; only spaces and tabs may intervene.
_PUNCT_PAIR = re.compile(rb"([!-/:-@\[-^`{-~])[ \t]*+(?=([!-/:-@\[-^`{-~]))")


def matches(checkout, base, times, changed, excluded=()):
    """The labels in `times` of whole files in `checkout` that commits up to `base` changed along
    with `changed` paths, most related for their time first, as many as fit in the shorter delivery
    target together; None where Git does not show that history in time or an input is over bounds.
    Left out are the `changed` files and those `excluded` names reach, however spelled."""
    if (not local_objects._oid(base) or not 0 < len(changed) <= verification_patterns.MAX_CHANGED
            or len(times) > verification_patterns.MAX_TESTS
            or (history := _history(checkout, base)) is None):
        return None
    totals = Counter()
    for age, paths in enumerate(history):
        if len(paths) <= BROAD and (shared := len(changed & paths)):
            for path in paths - changed:
                totals[path] += shared / math.sqrt(len(paths)) / (1 + age / FADE)

    root = os.path.realpath(checkout)

    def real(name):
        return os.path.realpath(os.path.join(root, name))

    skip = set(map(real, excluded))
    labels = {name.removeprefix("./"): name for name in sorted(times) if record.finite_number(times[name])}
    scores = {labels[path]: total / math.sqrt(1 + times[labels[path]])
              for path, total in totals.items() if path in labels and landing_history._label(path)}
    # A path through a link is another file's, which has a label of its own.
    files = (name for name in sorted(scores, key=lambda name: (-scores[name], name))
             if (path := os.path.join(root, name.removeprefix("./"))) == real(name)
             and path not in skip and os.path.isfile(path))
    return landing_history._related(files, times, min(delivery_latency.TARGETS))


def _history(checkout, base):
    """The paths each commit from `base` back changed against its first parent, newest first, or
    None. A root has no parent, so it changed none; a move changed both its paths."""
    # Without -m an older Git shows no paths for a merge.
    with local_objects.reader(checkout, "sha1" if len(base) == 40 else "sha256") as (git, _):
        raw = verification_delta._git(
            *git._context, "-c", "log.showRoot=false", "log", f"--max-count={COMMITS}", "--first-parent",
            "-m", "--name-only", "--no-renames", "-z", "--format=%x00%H", base, "--", cap=SECONDS)
    # Git writes NUL, ID, NUL, then for a commit with paths a newline and each path ended by NUL.
    # No path is empty, so two NULs together only ever start a commit.
    commits = [row.partition("\0\n") for row in os.fsdecode(raw or b"")[1:-1].split("\0\0")]
    # The first is `base` itself, so a tag is never peeled into the commit it names.
    if commits[0][0] != base or not all(local_objects._oid(commit, len(base)) for commit, _, _ in commits):
        return None
    return [set(paths.split("\0")) if paths else set() for _, _, paths in commits]


def _whole_file(name):
    return (isinstance(name, str) and len(name) <= landing_history._TEST_BYTES
            and landing_history._label(name) and not _UNSAFE_NAME.search(name))


def _target(name):
    # Leading `./` stays at the repository root; `::` and `#` name cases or blocks of a file.
    head = name[:landing_history._TEST_BYTES + 2] if len(name) > landing_history._TEST_BYTES * 2 else name
    return verification_patterns._DOT.sub("", head).partition("::")[0].partition("#")[0]


def _raw_entries(raw, width):
    zeros, pos, found = b"0" * width, 0, {}
    entry = re.compile(rb":([0-7]{6}) ([0-7]{6}) ([0-9a-f]{%d}) ([0-9a-f]{%d}) ([ADMT])\0([^\0]+)\0"
                       % (width, width))
    while pos < len(raw):
        if not (match := entry.match(raw, pos)):
            return None
        pos = match.end()
        om, nm, oo, no, st, raw_path = match.groups()
        om, nm = int(om, 8), int(nm, 8)
        if (om not in _MODES or nm not in _MODES or (om == 0) != (oo == zeros)
                or (nm == 0) != (no == zeros) or (st == b"A" and om != 0)
                or (st == b"D" and nm != 0) or (st in (b"M", b"T") and 0 in (om, nm))):
            return None
        path = raw_path.decode("utf-8", "surrogateescape")
        if path in found or not verification_delta._path(path):
            return None
        found[path] = (om, nm, oo.decode("ascii"), no.decode("ascii"), st)
    return found


def _changes(git, base, head, cap):
    raw = verification_delta._git(*git._context, "diff-tree", "-r", *_RAW_FLAGS, base, head, "--", cap=cap)
    if (raw is None or (entries := _raw_entries(raw, len(base))) is None
            or len(entries) > verification_patterns.MAX_CHANGED):
        return None
    return entries


def _edited(entry):
    old, new, left, right, status = entry
    return status == b"M" and old in _REGULAR and new in _REGULAR and left != right


class Edits(NamedTuple):
    in_place: set[str]
    content: list[str]
    unavailable: set[str]
    edited: list[str] = ()
    present: set[str] = frozenset()


def edits(checkout, before, after):
    """A mode-only edit affects selection but leaves a reader's calls intact.
    A reader is unavailable if it lacks a regular file in either tree."""
    if not local_objects._oid(before) or not local_objects._oid(after, len(before)):
        return None
    with local_objects.reader(checkout, verification_patterns._empty_tree(before).name) as (git, _):
        if (changes := _changes(git, before, after, SECONDS)) is not None:
            edited = [p for p, entry in changes.items() if _edited(entry)]
            return Edits(
                in_place={p for p, entry in changes.items() if entry[-1] in (b"M", b"T")},
                content=[p for p in edited if landing_history._label(p)],
                unavailable={p for p, (old, new, *_) in changes.items()
                             if old not in _REGULAR or new not in _REGULAR},
                edited=edited,
                present={p for p, entry in changes.items() if entry[-1] != b"D"})


def _raw_history(raw, base, width):
    if (not isinstance(raw, bytes) or len(raw) < 2 or not (raw.startswith(b"\0") and raw.endswith(b"\0"))
            or len(rows := raw[1:-1].split(b"\0\0")) > COMMITS):
        return None
    commits = []
    for row in rows:
        head, sep, body = row.partition(b"\0\n")
        commit, entries = head.decode("ascii", "replace"), ({} if not sep else _raw_entries(body + b"\0", width))
        if not local_objects._oid(commit, width) or (not commits and commit != base) or entries is None:
            return None
        commits.append(entries)
    return commits


def _pair_counts(blob):
    if b"\0" in blob:
        return None
    counts = Counter()
    for line in re.finditer(rb"[^\r\n]+", blob):
        counts.update({pair.groups() for pair in _PUNCT_PAIR.finditer(blob, *line.span())})
    return counts


def reintroduced(checkout, base, head, times, excluded=()):
    """The sole unchanged timed whole test from a two-file fix in `base`'s first-parent window
    whose source edit dropped at least two adjacent ASCII punctuation pairs (no `_`) by at least
    two lines each that `base` to `head` raises by at least two lines each in that same file;
    `[]` for no matches or ambiguity, `None` for unusable inputs or unavailable evidence."""
    if (not local_objects._oid(base) or not local_objects._oid(head, len(base))
            or not isinstance(times, Mapping) or len(times) > verification_patterns.MAX_TESTS
            or isinstance(excluded, (str, bytes, bytearray)) or not isinstance(excluded, Iterable)):
        return None
    skip, timed, eligible = set(), set(), set()
    for count, item in enumerate(excluded, 1):
        if count > verification_patterns.MAX_TESTS * 5 or not isinstance(item, str):
            return None
        skip.update((item, _target(item)))
    for scanned, (name, raw) in enumerate(times.items(), 1):
        if scanned > verification_patterns.MAX_TESTS:
            return None
        if isinstance(name, str):
            timed.update((name, _target(name)))
            if _whole_file(name) and name not in skip and record.finite_number(raw) and raw > 0:
                eligible.add(name)

    width, digest = len(base), verification_patterns._empty_tree(base)
    empty, deadline = digest.hexdigest(), time.monotonic() + SECONDS
    try:
        with local_objects.reader(checkout, digest.name) as (git, matches_format):
            if not matches_format():
                return None
            run = lambda *a, input=b"": verification_delta._git(
                *git._context, *a, input=input, cap=deadline - time.monotonic())
            raw_ids = run("cat-file", "--batch-check=%(objectname) %(objecttype)",
                          input=f"{base}\n{head}\n{base}^{{tree}}\n{head}^{{tree}}\n".encode("ascii"))
            lines = raw_ids[:-1].decode("ascii", "replace").split("\n") if raw_ids and raw_ids.endswith(b"\n") else ()
            trees = [line.split(" ") for line in lines[2:]]
            if (len(lines) != 4 or lines[:2] != [f"{base} commit", f"{head} commit"]
                    or not all(len(r) == 2 and r[1] == "tree" and local_objects._oid(r[0], width) for r in trees)):
                return None
            if (current := _changes(git, base, head, deadline - time.monotonic())) is None:
                return None
            sources = {p: (e[2], e[3]) for p, e in current.items()
                       if _edited(e) and p not in timed and _whole_file(p)}
            candidate_tests = eligible - current.keys()
            if not sources or not candidate_tests:
                return []
            log_raw = run("-c", "log.showRoot=false", "log", f"--max-count={COMMITS}",
                          "--first-parent", "-m", *_RAW_FLAGS, "--format=%x00%H", base, "--")
            if (history := _raw_history(log_raw, base, width)) is None:
                return None
            candidates = [(src, test, *entries[src][2:4]) for entries in history if len(entries) == 2
                          for src in entries.keys() & sources.keys() if _edited(entries[src])
                          for test, (old, new, _, _, status) in entries.items() if test in candidate_tests
                          if new in _REGULAR and (status == b"A" or (status == b"M" and old in _REGULAR))]
            tests = {test for _, test, _, _ in candidates}
            base_tests, head_tests = (verification_patterns._lookup(git, empty, t[0], tests) for t in trees)
            live = {t for t in tests if t in base_tests and base_tests[t] == head_tests.get(t)}
            if not (candidates := [c for c in candidates if c[1] in live]):
                return []
            matched_sources = {src for src, _, _, _ in candidates}
            oids = ([oid for src in matched_sources for oid in sources[src]]
                    + [oid for _, _, old_oid, new_oid in candidates for oid in (old_oid, new_oid)])
            if (blobs := verification_patterns._change_blobs(git, oids, verification_patterns.MAX_BYTES)) is None:
                return None
    except (gitcall.Stopped, record.StopRequested):
        raise
    except (config.Error, OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError):
        return None

    counts = {oid: _pair_counts(blob) for oid, blob in blobs.items()}

    def gains(old, new):
        before, after = counts[old], counts[new]
        if before is None or after is None:
            return set()
        return {pair for pair, n in after.items() if n - before[pair] >= 2}

    risen = {src: gains(*sources[src]) for src in matched_sources}
    matched = {test for src, test, old, new in candidates if len(risen[src] & gains(new, old)) >= 2}
    return list(matched) if len(matched) == 1 else []
