"""The default branch revisions an independent verifier has not seen yet, and the rule one
declares, as Git reports them.

Reading Git itself, not ak's run records, also shows direct pushes, history whose record
failed to write and every defect between two observations. The result only says what Git
reports; it never certifies object contents, tests or safety.
"""

from contextlib import contextmanager
from pathlib import Path
import re
import subprocess
import tempfile

from . import change_rules, config, gitcall, local_objects, retention, suite_entry

CEILING = 10_000    # revisions one window reads at most, whatever limit its caller asks for
RULE_BYTES = 1 << 20    # AGENTS.md read at most: far past any real one, never a whole store in memory
TREE_BYTES = 1 << 20    # one tree read at most when scanning candidates (ls-tree output stays ~2x)
_BATCH_SIZE = 32    # Resolving ^{tree} can keep commit messages until Git exits.


def window(checkout, checkpoint, tip, limit):
    """[(commit, tree), ...] on tip's first-parent line after checkpoint up to tip, oldest
    first: a merged branch counts once, as its merge.  [] when checkpoint is tip.

    None unless Git shows that whole line within limit revisions: a missing object, more
    revisions, a checkpoint off that line, an ID that is not a full commit ID, another
    object format or Git trouble.  A git out of time raises gitcall.Stopped.
    """
    width = len(tip) if isinstance(tip, str) else 0
    if not (local_objects._oid(tip) and local_objects._oid(checkpoint, width)
            and type(limit) is int and limit > 0):
        return None
    count = min(limit, CEILING) + 1     # one beyond, to tell a longer line from an exact one
    try:
        # Git reads no parent of a shallow checkpoint, so the walk ends there however far history
        # goes. A shallow repository also reads no commit-graph, which could stand in for a
        # commit object that is gone.
        with local_objects.reader(checkout, "sha1" if width == 40 else "sha256",
                                  [checkpoint]) as (git, matches_format):
            # Alternates can lend a checkout another format's objects, so the IDs cannot name it.
            if not matches_format():
                return None
            out = git("log", "--first-parent", f"--max-count={count}", "--format=%H %T", tip, "--")
    except subprocess.TimeoutExpired as exc:
        raise gitcall.Stopped(f"reading the history of {tip} stopped in {checkout}") from exc
    except (OSError, ValueError):
        return None
    rows = [tuple(line.split(" ")) for line in out.stdout.decode("ascii", "replace").splitlines()]
    commits = [row[0] for row in rows]
    # The first row is tip itself, so a tag is never peeled into the commit it names.
    if (out.returncode or out.stderr or not rows or commits[0] != tip or len(rows) > count
            or checkpoint not in commits
            or not all(len(row) == 2 and all(local_objects._oid(oid, width) for oid in row) for row in rows)):
        return None
    return rows[:commits.index(checkpoint)][::-1]


def _checked(git, *args, input=b""):
    out = git(*args, input=input)
    # A corrupt object can look missing on stdout even when Git exits successfully.
    if out.returncode or out.stderr:
        raise ValueError("unreadable Git objects")
    return out.stdout


@contextmanager
def _recorded_reader(checkout, algorithm):
    # matches_format discards stderr. Give the reader and our strict format check the
    # same Git directory even if the checkout's .git link or gitfile changes.
    own = retention.git_directory(retention.resolved_directory(checkout), follow_links=True)
    with tempfile.TemporaryDirectory() as pinned:
        (Path(pinned) / ".git").symlink_to(own, target_is_directory=True)
        with local_objects.reader(pinned, algorithm) as (git, _):
            storage = _checked(git, "--git-dir", str(own), "rev-parse", "--show-object-format")
            if storage != f"{algorithm}\n".encode():
                raise ValueError("unexpected Git object format")
            yield git


def _batch(git, commits, suffix=""):
    for start in range(0, len(commits), _BATCH_SIZE):
        chunk = commits[start:start + _BATCH_SIZE]
        # Even one small commit can otherwise map a whole pack of unrelated objects.
        out = _checked(git, "-c", "core.packedGitWindowSize=4m", "-c", "core.packedGitLimit=16m",
                       "-c", "core.deltaBaseCacheLimit=16m", "cat-file", "--batch-check=%(objectname) %(objecttype)",
                       input="".join(f"{commit}{suffix}\n" for commit in chunk).encode())
        yield from zip(chunk, out.decode("ascii").splitlines(keepends=True), strict=True)


def recorded(checkout, width, targets, commits):
    """Map recorded commits to their local root trees, omitting only cleanly absent commits.
    None on invalid names, a different object format or Git trouble. Timeouts raise Stopped.
    """
    if not (type(width) is int and width in (40, 64) and type(targets) is list and type(commits) is list
            and all(type(name) is str and name.startswith("origin/") for name in targets)
            and all(local_objects._oid(commit, width) for commit in commits)):
        return None
    try:
        with _recorded_reader(checkout, "sha1" if width == 40 else "sha256") as git:
            for name in dict.fromkeys(targets):
                ref = f"refs/remotes/{name}"
                # The default branch ref itself cannot also hold branches beneath it.
                if (ref == config.RULES_REF or ref.startswith(config.RULES_REF + "/")
                        or _checked(git, "check-ref-format", ref)):
                    return None
            # Check the object itself first: ^{tree} also accepts tags and trees.
            present = []
            for commit, line in _batch(git, list(dict.fromkeys(commits))):
                if line == f"{commit} commit\n":
                    present.append(commit)
                elif line != f"{commit} missing\n":
                    return None
            roots = {}
            for commit, line in _batch(git, present, "^{tree}"):
                tree = line[:width]
                if not local_objects._oid(tree, width) or line != f"{tree} tree\n":
                    return None
                roots[commit] = tree
            return roots
    except subprocess.TimeoutExpired as exc:
        raise gitcall.Stopped(f"reading recorded revisions stopped in {checkout}") from exc
    except (OSError, ValueError):
        return None


def root(checkout, commit):
    """commit's root tree ID once Git reads commit and that tree as commit itself stores them,
    whatever rule it holds: what a verifier owes for commit.  None as `subject` refuses an
    unreadable commit or root.  A git out of time raises gitcall.Stopped."""
    return _stored(checkout, commit, lambda _git, tree, _listed: tree)


def subject(checkout, commit):
    """(root tree, AGENTS.md blob, suite command) as commit itself stores them: what a
    verifier is about to check, never whether that rule is acceptable or enough.

    None unless commit is a full commit ID (a tag or tree is never peeled) whose root holds one
    regular AGENTS.md of at most RULE_BYTES, valid UTF-8 without NUL, either declaring `tests:`
    once and not as none or omitting `tests:` where `suite_entry.discover` finds one suite in
    regular bounded blobs of commit's own tree; on another object format or Git trouble.  Only
    commit's own objects are read, never the checkout's files, and nothing runs.  A git out of
    time raises gitcall.Stopped.
    """
    return _stored(checkout, commit, _subject)


def _stored(checkout, commit, step):
    """step(git, root tree, AGENTS.md listing) once Git reads commit and its root, else None."""
    if not local_objects._oid(commit):
        return None
    width = len(commit)
    try:
        # As shallow, commit reads no parent, and no commit-graph stands in for its object.
        with local_objects.reader(checkout, "sha1" if width == 40 else "sha256",
                                  [commit]) as (git, matches_format):
            if not matches_format():
                return None
            # The first ID is commit itself, so a tag is never peeled into the commit it names.
            head = git("log", "--max-count=1", "--format=%H %T", commit, "--")
            line = head.stdout.decode("ascii", "replace")
            tree = line[width + 1:-1]
            if (head.returncode or head.stderr or line != f"{commit} {tree}\n"
                    or not local_objects._oid(tree, width)):
                return None
            # Listed by commit, Git reads its root as a tree and refuses another type there unpeeled.
            listed = git("ls-tree", "-z", commit, "--", "AGENTS.md")
            return None if listed.returncode or listed.stderr else step(git, tree, listed.stdout)
    except subprocess.TimeoutExpired as exc:
        raise gitcall.Stopped(f"reading {commit} stopped in {checkout}") from exc
    except (OSError, ValueError):     # UnicodeDecodeError included
        return None


def _blob(git, oid):
    # cat-file blob would peel a tag stored where the blob belongs.
    stored = _checked(git, "cat-file", "--batch-check=%(objecttype) %(objectsize)", input=f"{oid}\n".encode())
    size = re.fullmatch(rb"blob ([0-9]+)\n", stored)
    if not size or int(size[1]) > RULE_BYTES:
        raise ValueError("unreadable Git blob")
    data = _checked(git, "cat-file", "blob", oid)
    if len(data) != int(size[1]):
        raise ValueError("truncated Git blob")
    return data


def _rule(git, tree, listed):
    meta, _, name = listed.decode("ascii", "replace").partition("\t")
    fields = meta.split()
    # A name listed twice leaves more after the first.
    if (name != "AGENTS.md\0" or len(fields) != 3 or fields[:2] not in (["100644", "blob"], ["100755", "blob"])
            or not local_objects._oid(fields[2], len(tree))):
        return None
    blob = fields[2]
    try:
        raw = _blob(git, blob)
        if b"\0" in raw:
            return None
        return tree, blob, raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except ValueError:
        return None


def _tree_blobs(git, tree, paths, width, *, extra=()):
    """Map regular candidate paths in tree `tree` to their blob OIDs."""
    groups = {}
    for path, rest in paths:
        head, sep, tail = rest.partition("/")
        if not head or head in (".", "..") or (sep and not tail):
            raise ValueError("invalid candidate path")
        groups.setdefault(head, []).append((path, tail))
    if not groups:
        return {}
    # Verify tree type and bound its size before listing whole: path-filtered ls-tree stops
    # early on out-of-order trees, and ls-tree on an OID peels commits and tags.
    stored = _checked(git, "cat-file", "--batch-check=%(objecttype) %(objectsize)", input=f"{tree}\n".encode())
    size = re.fullmatch(rb"tree ([0-9]+)\n", stored)
    if not size or int(size[1]) > TREE_BYTES:
        raise ValueError("unreadable Git tree")
    listed = _checked(git, "ls-tree", "-z", tree)
    if not listed:
        return {}
    if not listed.endswith(b"\0"):
        raise ValueError("malformed tree listing")
    watched = groups.keys() | set(extra)
    blobs, subtrees, seen = {}, [], set()
    for raw in listed[:-1].split(b"\0"):
        meta, sep, name = raw.decode("utf-8", "surrogateescape").partition("\t")
        # A valid single-level tree entry never holds a path separator or dot segment.
        if not sep or not name or name in (".", "..") or "/" in name:
            raise ValueError("invalid tree entry")
        if name not in watched:
            continue
        fields = meta.split()
        if name in seen or len(fields) != 3 or not local_objects._oid(fields[2], width):
            raise ValueError("invalid tree entry")
        seen.add(name)
        if name not in groups:
            continue
        mode, kind, oid = fields
        if (mode, kind) not in (("100644", "blob"), ("100755", "blob"), ("120000", "blob"),
                                ("040000", "tree"), ("160000", "commit")):
            raise ValueError("unsupported tree entry")
        leaves = [path for path, tail in groups[name] if not tail]
        nested = [(path, tail) for path, tail in groups[name] if tail]
        if leaves and mode in ("100644", "100755"):
            for path in leaves:
                blobs[path] = oid
        if nested and mode == "040000":
            subtrees.append((oid, nested))
    for oid, nested in subtrees:
        blobs.update(_tree_blobs(git, oid, nested, width))
    return blobs


def _candidates(git, tree, paths):
    blobs = _tree_blobs(git, tree, [(path, path) for path in dict.fromkeys(paths)], len(tree),
                        extra=("AGENTS.md",))
    data = {oid: _blob(git, oid) for oid in dict.fromkeys(blobs.values())}
    return {path: data[oid] for path, oid in blobs.items()}


def _omits_tests(text):
    """Whether AGENTS.md has one closed front-matter block with known keys and no `tests:`."""
    front = gitcall.FRONT.match(text)
    if not front or text[front.end():front.end() + 1] not in ("", "\n") or change_rules.unknown_front_lines(text):
        return False
    for line in front.group(1).splitlines():
        body = line.strip()
        if not body or body.startswith("#"):
            continue
        name, sep, _ = body.partition(":")
        if not sep or name.strip() == "tests":
            return False
    return True


def _subject(git, tree, listed):
    rule = _rule(git, tree, listed)
    if rule is None:
        return None
    tree, blob, text = rule
    suites = gitcall.front_values(text, "tests")
    if suites:
        return (tree, blob, suites[0]) if len(suites) == 1 and suites[0] else None
    if not _omits_tests(text):
        return None
    try:
        command = suite_entry.discover(lambda *paths: _candidates(git, tree, paths))
    except ValueError:
        return None
    return (tree, blob, command) if command else None
