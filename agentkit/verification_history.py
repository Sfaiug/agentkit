"""The default branch revisions an independent verifier has not seen yet, and the rule one
declares, as Git reports them.

Reading Git itself, not ak's run records, also shows direct pushes, history whose record
failed to write and every defect between two observations. The result only says what Git
reports; it never certifies object contents, tests or safety.
"""

from contextlib import contextmanager
from functools import cache
import io
from pathlib import Path
import re
import subprocess
import tempfile

from . import change_rules, config, gitcall, local_objects, retention, suite_entry

CEILING = 10_000    # revisions one window reads at most, whatever limit its caller asks for
RULE_BYTES = 1 << 20    # per rule or candidate blob, and for all unittest modules together
TREE_BYTES = 1 << 20    # one tree read at most when scanning rules and candidates (ls-tree output stays ~2x)
_BATCH_SIZE = 32    # Resolving ^{tree} can keep commit messages until Git exits.
_REGULAR = ("100644 blob", "100755 blob")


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
    return _stored(checkout, commit, rules=False)


def subject(checkout, commit):
    """(root tree, AGENTS.md blob, suite command) as commit itself stores them: what a
    verifier is about to check, never whether that rule is acceptable or enough.

    None unless commit is a full commit ID (a tag or tree is never peeled) whose root of at most
    TREE_BYTES holds one regular AGENTS.md of at most RULE_BYTES, valid UTF-8 without NUL, declaring `tests:`
    once and not as none or omitting `tests:` where `suite_entry.discover` finds one suite in
    regular bounded blobs of commit's own tree; on another object format or Git trouble.  Only
    commit's own objects are read, never the checkout's files, and nothing runs.  A git out of
    time raises gitcall.Stopped.
    """
    return _stored(checkout, commit, rules=True)


def _stored(checkout, commit, *, rules):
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
            return _subject(git, tree) if rules else _root(git, commit, tree)
    except subprocess.TimeoutExpired as exc:
        raise gitcall.Stopped(f"reading {commit} stopped in {checkout}") from exc
    except (OSError, ValueError):     # UnicodeDecodeError included
        return None


def _root(git, commit, tree):
    # Even a tree too large to scan for rules stays owed. Listing by commit checks its
    # root is readable as a tree without peeling a different object there.
    listed = git("ls-tree", "-z", commit, stdout=subprocess.DEVNULL)
    return None if listed.returncode or listed.stderr else tree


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


def _listing(git, tree):
    # Verify tree type and bound its size before listing whole: path-filtered ls-tree stops
    # early on out-of-order trees, and ls-tree on an OID peels commits and tags.
    stored = _checked(git, "cat-file", "--batch-check=%(objecttype) %(objectsize)", input=f"{tree}\n".encode())
    size = re.fullmatch(rb"tree ([0-9]+)\n", stored)
    if not size or int(size[1]) > TREE_BYTES:
        raise ValueError("unreadable Git tree")
    listed = _checked(git, "ls-tree", "-z", tree)
    if listed and not listed.endswith(b"\0"):
        raise ValueError("malformed tree listing")
    return listed[:-1].split(b"\0") if listed else []


def _entries(listed, width, names=None):
    seen = set()
    for raw in listed:
        meta, sep, name = raw.decode("utf-8", "surrogateescape").partition("\t")
        # A valid single-level tree entry never holds a path separator or dot segment.
        if not sep or not name or name in (".", "..") or "/" in name:
            raise ValueError("invalid tree entry")
        if names is not None and name not in names:
            continue
        fields = meta.split()
        if name in seen or len(fields) != 3 or not local_objects._oid(fields[2], width):
            raise ValueError("invalid tree entry")
        seen.add(name)
        mode, kind, oid = fields
        entry = f"{mode} {kind}"
        if entry not in (*_REGULAR, "120000 blob", "040000 tree", "160000 commit"):
            raise ValueError("unsupported tree entry")
        yield name, entry, oid


def _tree_blobs(listing, tree, paths):
    """Map regular paths in a tree listing to their blob OIDs."""
    groups = {}
    for path in paths:
        head, sep, tail = path.partition("/")
        if not head or head in (".", "..") or (sep and not tail):
            raise ValueError("invalid candidate path")
        groups.setdefault(head, []).append(tail)
    blobs, subtrees = {}, []
    for name, entry, oid in _entries(listing(tree), len(tree), groups):
        if "" in groups[name] and entry in _REGULAR:
            blobs[name] = oid
        nested = [tail for tail in groups[name] if tail]
        if nested and entry == "040000 tree":
            subtrees.append((name, oid, nested))
    for name, oid, nested in subtrees:
        children = _tree_blobs(listing, oid, nested)
        blobs.update((f"{name}/{path}", blob) for path, blob in children.items())
    return blobs


def _candidates(git, listing, tree, paths):
    blobs = _tree_blobs(listing, tree, paths)
    data = {oid: _blob(git, oid) for oid in dict.fromkeys(blobs.values())}
    return {path: data[oid] for path, oid in blobs.items()}


def _flat_blobs(listing, tree, prefix=""):
    blobs = {}
    for name, entry, oid in _entries(listing(tree), len(tree)):
        if entry in _REGULAR:
            blobs[prefix + name] = oid
        elif not prefix and name == "tests" and entry == "040000 tree":
            blobs.update(_flat_blobs(listing, oid, "tests/"))
        else:
            raise ValueError("unsupported project layout")
    return blobs


def _unittest_suite(git, listing, tree):
    blobs = _flat_blobs(listing, tree)
    paths = suite_entry.unittest_paths(blobs)
    if not paths:
        return None

    # Tree modes alone cannot tell us whether every file is a locally available blob.
    oids = dict.fromkeys(blobs.values())
    request = "".join(f"{oid}\n" for oid in oids).encode()
    headers = _checked(git, "cat-file", "--batch-check", input=request)
    sizes = {}
    for oid, line in zip(oids, headers.splitlines(keepends=True), strict=True):
        header = re.fullmatch(rb"([0-9a-f]+) blob ([0-9]+)\n", line)
        if not header or header[1] != oid.encode():
            return None
        sizes[oid] = int(header[2])
    if sum(sizes[blobs[path]] for path in paths) > RULE_BYTES:
        return None

    request = "".join(f"{blobs[path]}\n" for path in paths).encode()
    stream = io.BytesIO(_checked(git, "cat-file", "--batch", input=request))
    for path in paths:
        oid = blobs[path]
        if stream.readline() != f"{oid} blob {sizes[oid]}\n".encode():
            return None
        source = stream.read(sizes[oid])
        if stream.read(1) != b"\n" or not suite_entry.unittest_module(path, source):
            return None
    return suite_entry.UNITTEST if not stream.read(1) else None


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


def _subject(git, tree):
    @cache
    def listing(oid):
        return _listing(git, oid)

    blob = _tree_blobs(listing, tree, ["AGENTS.md"]).get("AGENTS.md")
    if not blob:
        return None
    try:
        raw = _blob(git, blob)
        if b"\0" in raw:
            return None
        text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except ValueError:
        return None
    suites = gitcall.front_values(text, "tests")
    if suites:
        return (tree, blob, suites[0]) if len(suites) == 1 and suites[0] else None
    if not _omits_tests(text):
        return None
    try:
        command = suite_entry.discover(lambda *paths: _candidates(git, listing, tree, paths),
                                       lambda: _unittest_suite(git, listing, tree),
                                       exists=lambda path: any(_entries(listing(tree), len(tree), {path})))
    except ValueError:
        return None
    return (tree, blob, command) if command else None
