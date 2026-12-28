"""Timed files that recent commits changed together with the files a change touches.

An observation to compare with what a round ran, never a reason to run, skip or credit a test.
Each call reads one short window of the base's own history: an index could go stale and would grow.
"""

from collections import Counter
import math
import os

from . import (delivery_latency, landing_history, local_objects, record, verification_delta,
               verification_patterns)

COMMITS = 384
BROAD = 128     # paths: a commit of more, such as an import, would relate everything
FADE = 64       # commits back at which one counts half
SECONDS = 2     # the window took 0.1 to 0.26 CPU seconds, and no round waits longer for it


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
