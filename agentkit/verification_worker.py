"""One admitted whole or selected check of a pinned revision, in a private checkout of it.

A mutable checkout would judge whatever it holds by then, so the command runs once, offline, in
a box over a private checkout of exactly `commit` (`verification_checkout`), as the rule and
command that commit itself stores (`verification_history.subject`) declare it.  Its answer counts
only while the checkout keeps its original entries (`verification_inputs`) and no Git process
reporting to the box's trace records an error; anything else is unknown, never a pass or a fail,
and nothing is retried.
"""

import codecs
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import time

from . import (config, delivery_latency, gate, gitcall, landing_history, record, verification_checkout,
               verification_history, verification_inputs, verification_patterns, verification_result, worker)

# Never inherited, beside Git's own: a shell's start-up files and `cd` search, and the controls
# of whatever suite share the caller runs in (`gate.suite_env`).
DROPPED = ("ENV", "BASH_ENV", "CDPATH", "AK_ONLY", "AK_TIMES", "AK_FAILED", "AK_RAN", "AK_FLAKY",
           "AK_NOT_THERE")
# The whole suite as one share, Git reading no account or host setting, and local file transport
# for a suite whose tests make Git remotes of their own: the box has no network anyway.
OWN = dict(AK_SHARD="1/1", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
           GIT_ATTR_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file", GIT_NO_LAZY_FETCH="1",
           GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0")
# In the suite's own box, Git reports its events to the file named (`GIT_TRACE2_EVENT`), then
# reads the revision's root and rule whole (`cat-file -e` sees only that a loose object is
# there): the box hides a store the checkout borrows from (one under /tmp) and a source can move
# away or break meanwhile, so a suite listing its tests with Git could find none and pass.
# Failing, that exits 127, the shell's own, never a suite's ending (`gate.ran_to_end`); then the
# suite runs as `bash -c suite` does.
SUITE = ('export GIT_TRACE2_EVENT="$2"; git cat-file tree "HEAD^{tree}" >/dev/null'
         ' && git cat-file blob HEAD:AGENTS.md >/dev/null || exit 127; exec bash -c "$1"')
# That file, one the checkout's .git gains and loses with it. Named only in the box, so the Git
# building the box never reports there in the box's place; more than TRACE_BYTES is no answer.
TRACE, TRACE_BYTES = ".git/ak-trace2", 1 << 26
# Selected-run report files under `.git`, read raw so `verification_result.selected` sees every
# reported line unchanged instead of `worker.names`'s `splitlines` splitting CR or U+2028.
RAN = "ak-ran"
REPORTS = (("AK_RAN", RAN), ("AK_FAILED", "ak-failed"),
           ("AK_FLAKY", "ak-flaky"), ("AK_NOT_THERE", "ak-not-there"))
# After a failure naming no test: whether Git in the box reads every object of the revision's
# history. A shallow or partial source lacks some, and a suite reading them fails for the
# checkout's sake, not its own; a test the suite names failed is its own.
HISTORY = ["git", "rev-list", "--objects", "--quiet", "HEAD", "--"]


def check(repo, commit, target, env):
    """{kind, rules, commit, tree, command_sha256, seconds, box_cpu_seconds, peak_mb, outcome} of
    one whole run of the `tests:` command `commit` stores, on that commit as `target`, or None
    where it cannot run there.  `env` is `gate.suite_env()` of a caller holding a heavy turn.

    "pass" is exit 0 naming no failed test, "fail" another exit that is the suite's own ending
    (`gate.ran_to_end`); anything else is "unknown": a kill at the ceiling or for silence, a busy
    suite, a test named flaky or not there, exit 0 naming a failed one, an original entry of the
    checkout changed, Git in the box not reading the revision's root and rule (`SUITE`), a trace
    that is no answer (`_cut`), a pass or a failure naming no test after a reader stopped a Git
    process short, or a failure naming no test after which Git there no longer reads the whole
    history (`HISTORY`).  A background sample, it never runs past the slowest delivery target.
    """
    return _run(repo, commit, target, env)


def selected(repo, commit, target, env, only):
    """`verification_result.selected` with `check`'s revision, command and resource fields for
    one run of `commit`'s split-capable `tests:` command (`gate.names_shard`) over `only`, or
    None where the request, rule or box is declined.  An uncertain run stays "unknown" or None."""
    if verification_result.selected(only, [], [], [], [], 0, True) is None:
        return None
    return _run(repo, commit, target, env, only=list(only))


def _run(repo, commit, target, env, only=None):
    pinned = verification_history.subject(repo, commit)
    if pinned is None or only is not None and not gate.names_shard(pinned[2]):
        return None
    tree, rules, suite = pinned
    env = {key: value for key, value in env.items()
           if not key.startswith("GIT_") and key not in DROPPED} | OWN
    failed, flaky, absent, used = [], [], [], {}
    with verification_checkout.opened(repo, commit, target) as wd:
        guard = wd and verification_inputs.freeze(wd)
        if not guard:
            return None
        if only is not None:
            env = {**env, **{key: str(wd / ".git" / name) for key, name in REPORTS}}
        with record.scratch(config.TMP) as folder, open(log := Path(folder, "log"), "wb") as output:
            boxed = partial(worker.boxed, silence=60 * record.SILENCE_MINUTES, env=env, cwd=str(wd),
                            activity=log, output=output, stdin=subprocess.DEVNULL,
                            stderr=subprocess.STDOUT, offline=True)
            ceiling = min(3600 * record.CEILING_HOURS, max(delivery_latency.TARGETS))
            try:
                began = time.monotonic()
                code, _, killed = boxed(
                    ["bash", "-c", SUITE, "bash", suite, str(wd / TRACE)], ceiling, only=only,
                    used=used, **({} if only is not None
                                  else dict(failed=failed, flaky=flaky, absent=absent)))
                seconds = time.monotonic() - began
                if only is not None:
                    git_fd = os.open(wd / ".git", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    try:
                        loaded = []
                        for _, name in REPORTS:
                            items = _names(git_fd, name)
                            if items is None:
                                return None
                            loaded.append(items)
                    finally:
                        os.close(git_fd)
                    ran, failed, flaky, absent = loaded
                # The trace is read only once the checkout shows its original entries. What a
                # Git process stopped short never delivered could have been tests, so then only a
                # failure the suite names stands.
                ended = (gate.ran_to_end(code) and not killed and not flaky and not absent
                         and guard() and (cut := _cut(wd / TRACE)) is not None
                         and (not cut or code and failed))
                if only is None and ended and code and not failed:
                    left = began + ceiling - time.monotonic()
                    ended = left > 0 and not boxed(HISTORY, left)[0]
            except gitcall.Stopped:
                raise
            # No box: no bwrap, a command past one argument's size, a folder the box cannot see
            # into to hide what it must, the box's own Git failing.
            except (OSError, subprocess.SubprocessError, config.Error):
                return None
    meta = {"rules": rules, "commit": commit, "tree": tree,
            "command_sha256": hashlib.sha256(json.dumps([suite], separators=(",", ":")).encode())
            .hexdigest(), "seconds": seconds, "box_cpu_seconds": used.get("box_cpu_seconds"),
            "peak_mb": used.get("peak_mb")}
    if only is None:
        return {"kind": "whole", **meta,
                "outcome": "fail" if ended and code else "pass" if ended and not failed else "unknown"}
    result = verification_result.selected(only, ran, failed, flaky, absent, code,
                                          bool(killed or not ended))
    return None if result is None else {**meta, **result}


def _names(git_fd, name):
    """Raw LF/CRLF-delimited UTF-8 names from one regular file under `.git`, as often as written.

    Matches `gate.check_suite_pieces`'s line rule (ignoring blank lines, never splitting bare CR
    or Unicode line separators, and keeping duplicates) so `verification_result.selected` stays
    the sole judge of every reported name.  Symlinks, non-regular, bad UTF-8 or huge files: None."""
    def opener(path, flags):
        return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=git_fd)

    try:
        report = open(name, "rb", opener=opener)
    except FileNotFoundError:
        return []
    except OSError:
        return None
    try:
        with report:
            info = os.fstat(report.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > TRACE_BYTES:
                return None
            limit = verification_patterns.MAX_TESTS if name == RAN else 256
            width = landing_history._TEST_BYTES + 2   # room for CRLF
            remaining, names = TRACE_BYTES, []
            # Only blank lines can span reads. Even a whitespace character can straddle two.
            decoder = codecs.getincrementaldecoder("utf-8")()
            continued = False
            while True:
                part = report.readline(min(width, remaining + 1))
                remaining -= len(part)
                if remaining < 0:
                    return None
                newline = part.endswith(b"\n")
                eof = not newline and len(part) < width
                if newline:
                    part = part[:-1].removesuffix(b"\r")
                text = decoder.decode(part, final=newline or eof)
                if text.strip():
                    if continued or len(part) > landing_history._TEST_BYTES or len(names) >= limit:
                        return None
                    names.append(text)
                if eof:
                    return names
                continued = not newline
    except (OSError, UnicodeDecodeError):
        return None


def _cut(trace):
    """Whether a reader stopped a Git process short, as `trace` shows it: its last event the
    SIGPIPE it took (`signal`) instead of its end (`atexit`).  None where the trace is no answer:
    no regular file of at most TRACE_BYTES holding complete events, at least one, none an error,
    each Git process's last one of those two, as one killed or still running reported less.
    Only each event's kind, process and signal are read, never a message."""
    try:
        with open(os.open(trace, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
            data = file.read(TRACE_BYTES + 1) if stat.S_ISREG(os.fstat(file.fileno()).st_mode) else b""
        if not (0 < len(data) <= TRACE_BYTES and data.endswith(b"\n")):
            return None
        last = {}
        for line in data.splitlines():
            event = json.loads(line)
            if type(event) is not dict or event.get("event") in (None, "error"):
                return None
            last[event.get("sid")] = event["event"], event.get("signo")
        ends, ended, cut = set(last.values()), ("atexit", None), ("signal", signal.SIGPIPE)
        return cut in ends if ends <= {ended, cut} else None
    except (OSError, ValueError, TypeError, RecursionError):     # UnicodeDecodeError included
        return None
