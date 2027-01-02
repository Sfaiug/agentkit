"""Which version of its test file each kept time measured.

The record (`suite_times`) is one JSON object, {label: its latest seconds}, whatever version took
them: enough to list the tests and estimate them. This module hides what it holds beside those,
under a name no label can have: for each label the last KEPT versions timed, oldest first, each
the Git blob of the label's file, or "" where Git names none (an untracked file, a link). So a
quicker edit in one change never prices, and so never stops, the file another checkout holds. A
label without versions was timed before they were kept: its time still goes to any version.
"""

import json
import os.path
import re

from . import config, gitcall

KEPT = 3            # the target's version, a pending edit of it and one further edit
_VERSIONS = ""      # a label has at least one character
_BATCH = 200        # folders named to one Git, whose arguments have a size limit
_NOT_IN_GIT = re.compile(r"/|\.\.(/|$)|.*[\0\ud800-\udc7f\udd00-\udfff]", re.DOTALL)


def seconds(times):
    """The entries of `times` that are times; {} of anything else."""
    return {name: took for name, took in times.items()
            if type(took) in (int, float) and took >= 0} if isinstance(times, dict) else {}


def _parsed(text):
    """(`text`'s entries but the versions, {label: {blob: seconds}} or None before any)."""
    try:
        entries = json.loads(text)
    except (ValueError, RecursionError):
        return {}, None
    if not isinstance(entries, dict) or _VERSIONS not in entries:
        return entries, None
    versions = entries.pop(_VERSIONS)
    return entries, ({label: seconds(each) for label, each in versions.items()}
                     if isinstance(versions, dict) else {})


def _path(label):
    """Git's spelling of the file a label names, "" for one Git cannot hold."""
    path = os.path.normpath(label.partition("::")[0])
    return "" if _NOT_IN_GIT.match(path) else path


def listed(listing):
    """{each path of a `git ls-tree -z` listing: its blob, "" for no regular file}."""
    found = {}
    for entry in filter(None, listing.split("\0")):
        meta, _, path = entry.partition("\t")
        mode, _, blob = meta.split()
        found[path] = blob if mode.startswith("100") else ""
    return found


def blobs(cwd, labels, ref="HEAD", env=None):
    """{path: blob} of the folders of `labels`' files as the commit `ref` holds them, read without
    a fetch; {} where Git cannot. Naming folders, not files, lists a whole suite in one read."""
    folders = sorted({f"{os.path.dirname(path) or '.'}/".encode("utf-8", "surrogateescape")
                      for path in map(_path, labels) if path})
    env, found = {**(env or {}), **gitcall.EXACT_PATHS, **gitcall.LOCAL_OBJECTS}, {}
    try:
        for start in range(0, len(folders), _BATCH):
            found |= listed(gitcall.git_bytes(cwd, "--literal-pathspecs", "ls-tree", "-z", "--full-tree",
                                              ref, "--", *folders[start:start + _BATCH], env=env))
    except gitcall.Stopped:
        raise
    except (config.Error, OSError):
        return {}
    return found


def priced(text, read):
    """The record `text` as a runner takes it, plain {label: seconds}, with just the times of the
    versions in the {path: blob} that `read` gives for the labels that have some. With no `read`,
    each label's latest."""
    entries, versions = _parsed(text)
    if versions is None:
        return text
    if read:
        held = read(versions)
        for label, each in versions.items():
            entries.pop(label, None)
            if (took := each.get(held.get(_path(label), ""))) is not None:
                entries[label] = took
    return json.dumps(entries, sort_keys=True)


def added(text, found, held, kept):
    """The record `text` with the times `found`, each its label's latest and that of its version in
    `held` ({path: blob}), and only the labels `kept` passes."""
    entries, versions = _parsed(text)
    versions = versions or {}
    for label, took in found.items():
        each = versions.setdefault(label, {})
        each[held.get(_path(label), "")] = took     # a version timed again keeps its place
        while len(each) > KEPT:
            del each[next(iter(each))]
    times = {label: took for label, took in sorted((seconds(entries) | found).items()) if kept(label)}
    return json.dumps({**times, _VERSIONS: {label: versions[label] for label in times
                                            if label in versions}})
