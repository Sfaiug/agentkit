"""The default branch revisions an independent verifier has not seen yet, as Git reports them.

Reading Git itself, not ak's run records, also shows direct pushes, history whose record
failed to write and every defect between two observations. The result only says what Git
reports; it never certifies object contents, tests or safety.
"""

import subprocess

from . import gitcall, local_objects

CEILING = 10_000    # revisions one window reads at most, whatever limit its caller asks for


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
