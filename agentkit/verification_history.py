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
RULE_BYTES = 1 << 20    # per rule or candidate blob, and for all test modules together
# One tree read at most when scanning rules and candidates (ls-tree output stays ~2x), and all paths
# in a Python project's folders beside tests/ together.
TREE_BYTES = 1 << 20
_BATCH_SIZE = 32    # Resolving ^{tree} can keep commit messages until Git exits.
_REGULAR = ("100644 blob", "100755 blob")


class _Unsupported(ValueError):
    """A readable tree whose layout or size names no flat suite, unlike Git trouble."""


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
    """(root tree, rule source, suite command) from commit's own objects. The source is
    the AGENTS.md blob ID or, only when that entry is absent, tree:<root tree ID>.

    A present AGENTS.md must be regular, at most RULE_BYTES, valid UTF-8 without NUL.
    Only its omission of `tests:` or its absence allows suite_entry.discover to supply
    the command. None on ambiguity, another object format or Git trouble. A git out
    of time raises gitcall.Stopped.
    """
    return _stored(checkout, commit, rules=True)


def tree_suite(git, tree):
    """The suite command `subject` finds in this root tree, read through the caller's `git`."""
    try:
        found = _subject(git, tree)
    except ValueError:
        return None
    return found[2] if found else None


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
    if not size:
        raise ValueError("unreadable Git tree")
    if int(size[1]) > TREE_BYTES:
        raise _Unsupported("Git tree too large")
    entries = _entries(_checked(git, "ls-tree", "-z", "--full-tree", tree), tree)
    if any("/" in name for name in entries):
        raise ValueError("invalid single-level tree entry")
    return entries


def _entries(listed, tree):
    if listed and not listed.endswith(b"\0"):
        raise ValueError("malformed tree listing")
    entries = {}
    for raw in listed.split(b"\0")[:-1]:
        meta, sep, name = raw.decode("utf-8", "surrogateescape").partition("\t")
        if not sep or any(part in ("", ".", "..") for part in name.split("/")):
            raise ValueError("invalid tree entry")
        entry, _, oid = meta.rpartition(" ")
        if name in entries or not local_objects._oid(oid, len(tree)):
            raise ValueError("invalid tree entry")
        if entry not in (*_REGULAR, "120000 blob", "040000 tree", "160000 commit"):
            raise _Unsupported("unsupported tree entry")
        entries[name] = entry, oid
    return entries


def _tree_entry(listing, tree, path):
    name, sep, tail = path.partition("/")
    entry, oid = listing(tree).get(name, ("", None))
    if sep:
        return _tree_entry(listing, oid, tail) if entry == "040000 tree" else ("", None)
    return entry, oid


def _candidates(git, listing, tree, paths):
    entries = {path: _tree_entry(listing, tree, path) for path in paths}
    blobs = {path: oid for path, (entry, oid) in entries.items() if entry in _REGULAR}
    data = {oid: _blob(git, oid) for oid in dict.fromkeys(blobs.values())}
    return {path: data[oid] for path, oid in blobs.items()}


def _flat_blobs(listing, tree, native):
    """Each file's blob by path, without those a native Node script accounts for.
    A Go module has one level of folders, as its suite allows."""
    if native:
        # Most Node projects hold no plain Python suite: learn that without walking all their folders.
        root = listing(tree)
        entry, oid = root.get("tests", ("", None))
        tests = listing(oid) if entry == "040000 tree" else {}
        near = {**root, **{f"tests/{name}": found for name, found in tests.items()}}
        if "go.mod" in root or not any(entry in _REGULAR and suite_entry.is_python_test(path)
                                       for path, (entry, _) in near.items()):
            return {}
    go = "go.mod" in listing(tree)
    # Each folder gets the same layout check, even before we visit tests/.
    driver_entry = "" if native or go else _tree_entry(listing, tree, suite_entry.DRIVER)[0]
    driver = driver_entry in _REGULAR
    conftest = not (native or go or driver_entry) and _tree_entry(listing, tree, suite_entry.CONFTEST)[0] in _REGULAR
    blobs, folders, room = {}, [("", tree)], TREE_BYTES
    while folders:
        prefix, folder = folders.pop()
        files = {}
        for name, (entry, oid) in listing(folder).items():
            path = prefix + name
            # One small tree can stand at any number of paths, so all folders beside tests/ share
            # one tree's room, each path taking its own length and its object ID's.
            if not go and prefix not in ("", "tests/"):
                room -= len(path) + len(oid)
            if entry in _REGULAR:
                if not (native and suite_entry.is_native_node(path)):
                    files[path] = oid
            elif entry == "040000 tree" and not (go and prefix):
                folders.append((path + "/", oid))
            else:
                raise _Unsupported("unsupported project layout")
            if room < 0:
                raise _Unsupported("too many paths")
        # Each folder costs two Git processes: a large project with a competing file stops here.
        if not go and suite_entry.unittest_paths(files, driver=driver, conftest=conftest) is None:
            raise _Unsupported("competing suite")
        blobs.update(files)
    return blobs


def _flat_suite(git, listing, tree, native=False):
    try:
        blobs = _flat_blobs(listing, tree, native)
    except _Unsupported:
        return None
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
            raise ValueError("unreadable Git blob")
        sizes[oid] = int(header[2])
    if sum(sizes[blobs[path]] for path in paths) > RULE_BYTES:
        return None

    request = "".join(f"{blobs[path]}\n" for path in paths).encode()
    stream = io.BytesIO(_checked(git, "cat-file", "--batch", input=request))
    sources = {}
    for path in paths:
        oid = blobs[path]
        if stream.readline() != f"{oid} blob {sizes[oid]}\n".encode():
            raise ValueError("unreadable Git blob")
        sources[path] = stream.read(sizes[oid])
        if stream.read(1) != b"\n":
            raise ValueError("truncated Git blob")
    if stream.read(1):
        raise ValueError("unexpected Git output")
    # Beside a working Node suite, a module Python cannot load is no evidence of a second one.
    if native and not suite_entry.compiles(sources):
        return None
    return suite_entry.flat_suite(sources)


def _omits_tests(text):
    """Whether AGENTS.md has one closed front-matter block with known keys and no `tests:`,
    or is nonblank notes without `---` or the word test or tests anywhere."""
    front = gitcall.FRONT.match(text)
    if not front:
        # Any mention counts: "- tests sh check.sh" could be prose or a misplaced declaration.
        return bool(text.strip()) and not re.search(r"---|(?<![^\W_])tests?(?![^\W_])", text, re.I)
    if text[front.end():front.end() + 1] not in ("", "\n") or change_rules.unknown_front_lines(text):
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

    root = listing(tree)
    rules = f"tree:{tree}"
    if "AGENTS.md" in root:
        entry, rules = root["AGENTS.md"]
        if entry not in _REGULAR:
            return None
        try:
            raw = _blob(git, rules)
            if b"\0" in raw:
                return None
            text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        except ValueError:
            return None
        suites = gitcall.front_values(text, "tests")
        if suites:
            return (tree, rules, suites[0]) if len(suites) == 1 and suites[0] else None
        if not _omits_tests(text):
            return None
    try:
        command = suite_entry.discover(lambda *paths: _candidates(git, listing, tree, paths),
                                       lambda native=False: _flat_suite(git, listing, tree, native),
                                       mode=lambda path: _tree_entry(listing, tree, path)[0].partition(" ")[0])
    except ValueError:
        return None
    return (tree, rules, command) if command else None
