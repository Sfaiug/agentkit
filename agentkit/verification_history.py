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

from . import config, gitcall, local_objects, retention

CEILING = 10_000    # revisions one window reads at most, whatever limit its caller asks for
RULE_BYTES = 1 << 20    # AGENTS.md read at most: far past any real one, never a whole store in memory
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
    """(root tree, AGENTS.md blob, `tests:` command) as commit itself stores them: what a
    verifier is about to check, never whether that rule is acceptable or enough.

    None unless commit is a full commit ID (a tag or tree is never peeled) whose root holds one
    regular AGENTS.md of at most RULE_BYTES, valid UTF-8 without NUL, declaring `tests:` once
    and not as none; on another object format or Git trouble.  Only commit's own objects are read,
    never the checkout's files, and nothing runs.  A git out of time raises gitcall.Stopped.
    """
    read = _stored(checkout, commit, _rule)
    if read is None:
        return None
    tree, blob, text = read
    suites = gitcall.front_values(text, "tests")
    return (tree, blob, suites[0]) if len(suites) == 1 and suites[0] else None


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


def _rule(git, tree, listed):
    meta, _, name = listed.decode("ascii", "replace").partition("\t")
    fields = meta.split()
    # A name listed twice leaves more after the first.
    if (name != "AGENTS.md\0" or len(fields) != 3 or fields[:2] not in (["100644", "blob"], ["100755", "blob"])
            or not local_objects._oid(fields[2], len(tree))):
        return None
    blob = fields[2]
    # cat-file blob would peel a tag stored where the blob belongs.
    stored = git("cat-file", "--batch-check=%(objecttype) %(objectsize)", input=f"{blob}\n".encode())
    size = re.fullmatch(rb"blob ([0-9]+)\n", stored.stdout)
    if stored.returncode or stored.stderr or not size or int(size[1]) > RULE_BYTES:
        return None
    read = git("cat-file", "blob", blob)
    if read.returncode or read.stderr or len(read.stdout) != int(size[1]) or b"\0" in read.stdout:
        return None
    return tree, blob, read.stdout.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
