"""Which test files cost a piece of a clean split, and which versions the suite measured."""

from fractions import Fraction
import hashlib
import json
import math
from pathlib import PurePosixPath
import re
import subprocess

from . import config, delivery_latency, gitcall, local_objects, record

_REGULAR = ("100644", "100755")
# What no log the inventory reads can name: a NUL, U+FFFD, or a surrogate UTF-8 cannot hold.
_UNREAD = re.compile(r"[\x00\ud800-\udfff\ufffd]")
# Each code point past 7, 11 and 16 bits takes one more UTF-8 byte.
_WIDER = tuple(map(re.compile, (r"[^\x00-\x7f]", r"[^\x00-\u07ff]", r"[^\x00-\uffff]")))


def observation(cwd, tree, clean_timings):
    """Only the checked tree's own suite counts, even when the target's also ran."""
    try:
        command = gitcall.declared_at(cwd, tree, "tests")
        if not command or (report := clean_timings.get(command)) is None:
            return None
        files = expensive(cwd, tree, report)
        if files is None:
            return None
        repository = gitcall.repository_ids(cwd, strict=True)[1]
        if not repository:
            return None
        _, _, total, pieces = report
        suite = hashlib.sha256(command.encode()).hexdigest()
        _keep(repository, tree, suite, report)
        return {"repository_id": repository, "suite": suite,
                "total": total, "pieces": pieces, "files": files}
    except record.StopRequested:
        raise
    except Exception:
        return None


def _keep(repository, tree, suite, report):
    """Replace the repository's one split cost snapshot, or leave the last one whole.

    The per-file record keeps one piece's time of a label several pieces report, and can
    mix trees. This keeps the split's own measured spend: a cost hint, not a complete list.
    """
    try:
        from . import orch, verification_delta

        single, shared, _, pieces = report
        if not _usable(single, shared, pieces):
            return
        body = {"v": 1, "repository_id": repository, "tree": tree, "suite": suite,
                "pieces": pieces, "single": single, "shared": shared}
        # Sized first, so nothing is encoded but a snapshot that fits: a cut one would
        # understate the spend.
        _size(body, verification_delta.LIMIT)
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        orch.replace_file(_snapshot(repository), data)
    except record.StopRequested:
        raise
    except Exception:
        pass    # an optional hint: the maintenance record stands without it


def shared_costs(cwd, tree, commands):
    """(SHA-256 of its exact bytes, {label: seconds all its pieces spent}) of the snapshot `_keep`
    saved, if it is this checkout's repository's split of `tree` by the one planned command and
    has shared labels; None for any other, or any doubt about it."""
    from . import landing_history, verification_delta
    if len(commands) != 1:
        return None
    try:
        repository = gitcall.repository_ids(cwd, strict=True)[1]
        raw = config.read_regular(_snapshot(repository), verification_delta.LIMIT + 1)
        if len(raw) > verification_delta.LIMIT:
            return None
        data = json.loads(raw.decode(), object_pairs_hook=landing_history._unique)
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        return None
    want = {"v": 1, "repository_id": repository, "tree": tree,
            "suite": hashlib.sha256(commands[0].encode()).hexdigest()}
    # true and 1.0 equal 1, yet no writer of version 1 says either.
    if not (type(data) is dict and data.keys() == {*want, "pieces", "single", "shared"}
            and all(type(data[key]) is type(value) and data[key] == value for key, value in want.items())
            and type(single := data["single"]) is dict and type(shared := data["shared"]) is dict
            and shared and all(type(pair) is list and len(pair) == 2 for pair in shared.values())
            and _usable(single, shared, data["pieces"]) and all(map(_file, (*single, *shared)))):
        return None
    return hashlib.sha256(raw).hexdigest(), {label: cost for label, (_, cost) in shared.items()}


def _snapshot(repository):
    return config.STATE / f"verification-times-{repository}.json"


def _usable(single, shared, pieces):
    """A piece reports a label once at most, and a cost spent is never negative."""
    from . import verification_patterns
    return (len(single) + len(shared) <= verification_patterns.MAX_TESTS
            and type(pieces) is int and pieces > 1 and single.keys().isdisjoint(shared)
            and all(type(count) is int and 1 < count <= pieces for count, _ in shared.values())
            and all(type(cost) in (int, float) and 0 <= cost < math.inf
                    for cost in [*single.values(), *(cost for _, cost in shared.values())]))


def _size(value, room):
    """The UTF-8 bytes of `json.dumps(value, ensure_ascii=False, separators=(",", ":"))`,
    counted without encoding anything; ValueError as soon as they pass `room`, or for text
    no log the inventory reads holds."""
    if type(value) is str:
        # A character takes a byte at least, so a string already too long is never read.
        if len(value) + 2 > room:
            raise ValueError("over")
        if _UNREAD.search(value):
            raise ValueError("unread")
        escapes = json.encoder.ESCAPE.findall(value)
        size = (len(value) + 2 + sum(len(wider.findall(value)) for wider in _WIDER)
                + sum(len(json.encoder.ESCAPE_DCT[c]) - 1 for c in escapes))
    elif type(value) in (int, float):
        size = len(repr(value))
    elif type(value) in (dict, list, tuple):
        if type(value) is dict and not all(type(key) is str for key in value):
            raise TypeError("JSON quotes every key")
        # A colon follows each key, and a comma each value, the last the closing bracket instead.
        size = 1
        for item in (x for pair in value.items() for x in pair) if type(value) is dict else value:
            size += _size(item, room - size) + 1
        size = max(size, 2)
    else:
        raise TypeError(type(value))
    if size > room:
        raise ValueError("over")
    return size


def _file(name):
    return (not re.search(r"::|[#\x00-\x1f\x7f-\x9f\ud800-\udfff\ufffd]", name)
            and all(part not in ("", ".", "..") for part in name.split("/")))


def earned(db, line, repository, command, tree, until, asked=()):
    """Return (path, blob, count, score, key) for the next review, or None.
    The score counts measured budgets after dropping the worst run, not potential savings.
    """
    from . import landing_history

    files = landing_history.spend(db, line, repository, command, 0, until)
    return _price(files, line, repository, command, tree, asked)


def offer(db, line, repository, command, tree, until, member, asked=()):
    """The review earned at this line's latest clean close, for its last member only."""
    from . import landing_history

    files = landing_history.closed_spend(db, line, repository, command, until, member)
    return _price(files, line, repository, command, tree, asked)


def _price(files, line, repository, command, tree, asked):
    deadline = Fraction(max(delivery_latency.TARGETS))
    asked = set(asked)
    best = None
    for path, (blob, seen) in sorted(files.items()):
        if seen[0][1] != tree:
            continue
        key = hashlib.sha256(json.dumps([line, repository, command, path, blob]).encode()).hexdigest()
        if key in asked:
            continue
        shares, excesses = [], []
        for _, _, seconds, total, _ in seen:
            seconds = Fraction(seconds)
            shares.append(seconds / Fraction(total))
            excesses.append(seconds - deadline)
        score = sum(shares) - max(shares)
        if min(excesses) > 0:
            score = max(score, (sum(excesses) - max(excesses)) / deadline)
        if score >= 1 and (best is None or score > best[3]):
            best = path, blob, len(seen), score, key
    return best


def expensive(cwd, tree, report):
    """(File, blob, seconds) in descending cost, or None if the evidence is unavailable."""
    if report is None or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tree or "", re.I):
        return None
    unique, _, total, pieces = report
    candidates = (name for name, seconds in unique.items() if seconds > 0 and _file(name))
    # Fix the budget before looking in Git. A missing file buys no cheaper substitute.
    names = []
    cost, target = 0, Fraction(str(total)) / pieces
    for name in sorted(candidates, key=lambda name: (-unique[name], name)):
        names.append(name)
        cost += Fraction(str(unique[name]))
        if cost >= target:
            break
    # Excluding a directory's contents would also exclude any selected child. Only
    # overlapping names need separate lookups. Even an empty sample needs its tree.
    batches = {0: []}
    selected = set(names)
    for name in names:
        depth = sum(str(parent) in selected for parent in PurePosixPath(name).parents)
        batches.setdefault(depth, []).append(name)
    tree = tree.lower()
    digest = (hashlib.sha1 if len(tree) == 40 else hashlib.sha256)(b"tree 0\0")
    empty = digest.hexdigest()
    blobs = {}
    try:
        with local_objects.reader(cwd, digest.name) as (git, matches_format):
            # Git supplies the empty tree even without an object on disk. Only the
            # checkout's hash format can tell us whether this ID belongs here.
            if tree == empty:
                return [] if matches_format() else None
            for batch in batches.values():
                found = _blobs(git, empty, tree, batch)
                if found is None:
                    return None
                blobs.update(found)
    except (config.Error, OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        return None
    return [(name, blobs[name], unique[name]) for name in names if name in blobs]


def _blobs(git, empty, tree, names):
    """{Name: blob} of the regular files among names in tree, or None if unknown.

    A list of distinct trees gets {tree: {name: blob}} from one call, or None: a
    fallback could mix contradictory observations. It takes no overlapping names,
    since a path and its descendant cannot both be regular files in one tree.
    """
    many = not isinstance(tree, str)
    trees = tree if many else [tree]
    if many and not (len(set(trees)) == len(trees) and all(local_objects._oid(t, len(empty)) for t in trees)
                     and len(selected := set(names)) == len(names) and all(map(_file, names))
                     and not any(str(parent) in selected
                                 for name in names for parent in PurePosixPath(name).parents)):
        raise ValueError("malformed batch lookup")
    # Unlike ls-tree, diff-tree --stdin takes two actual trees and identifies both even
    # when no paths match. Comparing with the empty tree gives each file's mode and oid.
    pairs = [f"{empty} {tree}\n".encode() for tree in trees]
    args = ["diff-tree", "--stdin", "-z", "--no-renames", "--no-relative"]
    if names:
        args.extend(["-r", "--"])
        args.extend(b":(top,literal)" + name.encode() for name in names)
        args.extend(b":(top,exclude,literal)" + name.encode() + b"/" for name in names)
    else:
        args.append("-s")
    # Git echoes unrecognized input (e.g. short IDs) unchanged. Only resolved
    # trees come back in canonical lowercase.
    request = b"".join(pairs).upper()
    if many:
        try:
            result = git(*args, input=request)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return None if result.returncode else _answers(result.stdout, trees, pairs, names, len(empty))
    result = git(*args, input=request)
    pair, = pairs
    if not result.stdout.startswith(pair):
        return None
    if result.returncode:
        # A partial clone may lack a selected directory. diff-tree opens it even
        # with its children excluded. With the tree ID confirmed, list only the entries.
        if not names:
            return None
        result = git("--literal-pathspecs", "ls-tree", "-z", "--full-tree", tree, "--",
                     *(name.encode() for name in names))
        if result.returncode:
            return None
        listing = result.stdout.decode("utf-8", "surrogateescape")
        entries = (entry.partition("\t") for entry in listing.split("\0"))
        return {path: meta.split()[2] for meta, _, path in entries if meta.startswith(_REGULAR)}
    fields = iter(result.stdout[len(pair):].decode("utf-8", "surrogateescape").split("\0"))
    blobs = {}
    for meta, path in zip(fields, fields):
        _, mode, _, oid, _ = meta.split()
        if mode in _REGULAR:
            blobs[path] = oid
    return blobs


def _answers(out, trees, pairs, names, width):
    # Git skips a tree it cannot read, still exiting 0, so each must be answered in order.
    wanted = {name.encode(): name for name in names}
    # With -r, Git canonicalizes every entry it adds to one of these modes.
    record = re.compile(rb":000000 (100644|100755|120000|160000) 0{%d} ([0-9a-f]{%d}) A\0([^\0]*)\0"
                        % (width, width))
    answers, at = {}, 0
    for tree, pair in zip(trees, pairs):
        if not out.startswith(pair, at):
            return None
        at += len(pair)
        entries = {}
        # Records start with ':' and headers with hex, so the next header ends this tree.
        while match := record.match(out, at):
            mode, oid, path = match[1].decode(), match[2].decode(), match[3]
            if path not in wanted or path in entries or not local_objects._oid(oid):
                return None
            entries[path] = mode, oid
            at = match.end()
        answers[tree] = {wanted[path]: oid for path, (mode, oid) in entries.items() if mode in _REGULAR}
    return answers if at == len(out) else None
