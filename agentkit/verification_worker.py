"""One admitted whole, selected or single-share check of a pinned revision, in a private checkout.

A mutable checkout would judge whatever it holds by then, so the command runs once, offline, in
a box showing a private checkout of exactly `commit` (`verification_checkout`) under `config.WT`
without creating a host worktree, as the rule and command that commit itself stores
(`verification_history.subject`) declare it.  Its answer counts
only while the checkout keeps its original entries (`verification_inputs`) and no Git process
reporting to the box's trace records an error; anything else is unknown, never a pass or a fail,
and nothing is retried.  `compare_partition` alone makes several such runs, to judge a split
against the unsplit command.  `selected_away` alone runs on a suite helper, in the box a piece gets there.
"""

import codecs
from functools import partial
import hashlib
import io
import json
import math
import os
from pathlib import Path
import shlex
import signal
import stat
import subprocess
import time

from . import (config, delivery_latency, gate, gitcall, helper, landing_history, record,
               verification_checkout, verification_coverage, verification_delta, verification_history,
               verification_inputs, verification_patterns, verification_result, worker)

# Never inherited, beside Git's own: a shell's start-up files and `cd` search, and the controls
# of whatever suite share the caller runs in (`gate.suite_env`).
DROPPED = ("ENV", "BASH_ENV", "CDPATH", "AK_SHARD", "AK_ONLY", "AK_TIMES", "AK_FAILED", "AK_RAN",
           "AK_FLAKY", "AK_NOT_THERE", "AK_STARTED")
# Git reading no account or host setting, and local file transport for a suite whose tests make
# Git remotes of their own: the box has no network anyway.
OWN = dict(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_ATTR_NOSYSTEM="1",
           GIT_ALLOW_PROTOCOL="file", GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1",
           GIT_OPTIONAL_LOCKS="0")
# In the suite's own box, Git reports its events to the file named (`GIT_TRACE2_EVENT`), then
# reads the revision's root and rule whole (`cat-file -e` sees only that a loose object is
# there): the box hides a store the checkout borrows from (one under /tmp) and a source can move
# away or break meanwhile, so a suite listing its tests with Git could find none and pass.
# Failing, that exits 127, the shell's own, never a suite's ending (`gate.ran_to_end`); then the
# suite runs as `bash -c suite` does.
SUITE = """\
export GIT_TRACE2_EVENT="$2"
git cat-file tree 'HEAD^{tree}' >/dev/null || exit 127
seen=$(git rev-parse --revs-only HEAD 'HEAD^{tree}' --) || exit 127
[ "$seen" = "$3"$'\\n'"$4" ] || exit 127
if [ "$5" = "tree:$4" ]; then
    rule=$(git ls-tree HEAD -- AGENTS.md) && [ -z "$rule" ] || exit 127
else
    git cat-file blob HEAD:AGENTS.md >/dev/null || exit 127
fi
exec bash -c "$1"
"""
# That file, one the checkout's .git gains and loses with it. Named only in the box, so the Git
# building the box never reports there in the box's place; more than TRACE_BYTES is no answer.
TRACE, TRACE_BYTES = ".git/ak-trace2", 1 << 26
# A selected or single-share run's report files under `.git`, read raw so its `judge` sees every
# reported line unchanged instead of `worker.names`'s `splitlines` splitting CR or U+2028.
RAN = "ak-ran"
REPORTS = (("AK_RAN", RAN), ("AK_FAILED", "ak-failed"),
           ("AK_FLAKY", "ak-flaky"), ("AK_NOT_THERE", "ak-not-there"))
# After a failure naming no test: whether Git in the box reads every object of the revision's
# history. A shallow or partial source lacks some, and a suite reading them fails for the
# checkout's sake, not its own; a test the suite names failed is its own.
HISTORY = ["git", "rev-list", "--objects", "--quiet", "HEAD", "--"]


class _Spent(config.Error):
    """The budget is spent or a comparison's environment changed: start nothing more."""


def _remaining(deadline, _inside=None):
    """Seconds left, also asked by `worker.boxed` after setup, just before launch."""
    if (seconds := deadline - time.monotonic()) <= 0:
        raise _Spent("the verification budget is spent")
    return seconds


def check(repo, commit, target, env, *, unsharded=False, limit=None):
    """{kind, rules, commit, tree, command_sha256, seconds, box_cpu_seconds, peak_mb, outcome} of
    one whole run of `commit`'s suite, on that commit as `target`, or None
    where it cannot run there.  `env` is `gate.suite_env()` of a caller holding a heavy turn.
    A split-capable command gets share 1/1 unless `unsharded` leaves AK_SHARD unset.

    "pass" is exit 0 naming no failed test, "fail" another exit that is the suite's own ending
    (`gate.ran_to_end`); anything else is "unknown": a kill at the ceiling or for silence, a busy
    suite, a test named flaky or not there, exit 0 naming a failed one, an original entry of the
    checkout changed, Git in the box not reading the revision's root and rule (`SUITE`), a trace
    that is no answer (`_cut`), a pass or a failure naming no test after a reader stopped a Git
    process short, or a failure naming no test after which Git there no longer reads the whole
    history (`HISTORY`).  An explicit `limit` in seconds, at most the slowest delivery target,
    covers everything from lookup through checkout and both boxes.
    """
    share = None if unsharded else "1/1"
    if limit is None:
        return _run(repo, commit, target, env, share=share)
    started = time.monotonic()
    if not (record.finite_number(limit) and 0 < limit <= max(delivery_latency.TARGETS)):
        return None
    left = partial(_remaining, started + limit)
    try:
        return _run(repo, commit, target, env, share=share, left=left, ready=left)
    except _Spent:
        return None


def selected(repo, commit, target, env, only):
    """`verification_result.selected` with `check`'s revision, command and resource fields for
    one run of `commit`'s split-capable `tests:` command (`gate.names_shard`) over `only`, or
    None where the request, rule or box is declined.  An uncertain run stays "unknown" or None."""
    if verification_result.selected(only, [], [], [], [], 0, True) is None:
        return None
    only = list(only)
    return _run(repo, commit, target, env, partial(verification_result.selected, only), only=only)


def selected_away(repo, base, head, target, only):
    """`selected`'s fields and `place` "helper" for one run of `head`'s command over `only` on a
    suite helper that already holds its image and history (`helper.start`'s `warm`), `target` its
    default branch at `base`, or None where the request, rule or helper is declined.  It takes no
    turn, never runs here and gets the smaller delivery target.  Unless the box shows both pins,
    the rule and no tracked change, executable bits included, nor an index flag that could hide
    one, before and after the command, the outcome is "unknown"."""
    if verification_result.selected(only, [], [], [], [], 0, True) is None:
        return None
    only = list(only)
    pinned = verification_history.subject(repo, head)
    if pinned is None or not gate.names_shard(pinned[2]):
        return None
    _, rules, suite = pinned
    try:
        with verification_checkout.packing(repo, head, target, base) as wd:
            if not wd:
                return None
            ref = f"refs/remotes/{target}"
            # A tracked change or an index flag hiding one (any `ls-files -v` tag but H; the first is
            # enough) adds a line, and a Git that fails, even having answered, fails the whole. 127 is
            # never a suite's ending (`gate.ran_to_end`), so a red run is no failure then either.
            guard = ('seen=$(set -o pipefail;'
                     ' git -c core.fileMode=true status --porcelain --untracked-files=no &&'
                     ' git symbolic-ref refs/remotes/origin/HEAD &&'
                     f' git rev-parse HEAD {shlex.quote(ref)} HEAD:AGENTS.md &&'
                     " git ls-files -v | sed -n '/^H /!{p;q;}') &&"
                     f' [ "$seen" = {shlex.quote(chr(10).join((ref, head, base, rules)))} ] || exit 127\n')
            # `||`: an image may export errexit, which would end a red run before its second look.
            script = f'{guard}code=0\nbash -c {shlex.quote(suite)} || code=$?\n{guard}exit "$code"'
            away, _ = helper.start(*gate.suite_cost(suite, repo, None)[1:], wd, lambda _: None, script,
                                   one=True, files={"AK_ONLY": "".join(f"{test}\n" for test in only)},
                                   commit=head, warm=True)
            if not away:
                return None
            try:
                if away.alias not in helper._takers("tests"):
                    return None
                began = time.monotonic()
                code, _, killed = worker.limited(
                    helper.piece(away, "1/1", script), min(delivery_latency.TARGETS),
                    env=gate.suite_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL)
                seconds = time.monotonic() - began
                result = selected_reports(only, helper.reports(away, "1/1"), code, killed)
            finally:
                costs = helper.finish(away)
    except gitcall.Stopped:
        raise
    except (OSError, subprocess.SubprocessError, config.Error):
        return None
    if result is None or away.alias not in helper._takers("tests"):
        return None
    return {**_measured(head, pinned, seconds, *costs.get("1/1", (None, None))), **result,
            "place": "helper"}


def selected_reports(only, reports, code, killed):
    """`verification_result.selected` over `only` for a run elsewhere, from the four byte strings
    `helper.reports` gives, read as a run here reads its own.  None where they are not four of at
    most `verification_delta.LIMIT` bytes, or where the same reports here would be declined."""
    if not (type(reports) is tuple and len(reports) == len(REPORTS)
            and all(type(raw) is bytes and len(raw) <= verification_delta.LIMIT for raw in reports)):
        return None
    # `selected` declines a report `_parse` does (None) and any name holding a zero byte.
    return verification_result.selected(
        only, *(_parse(io.BytesIO(raw), name) for raw, (_, name) in zip(reports, REPORTS)), code, killed)


def all_reported(repo, commit, target, env, expected):
    """Whole run of `commit`'s split-capable `tests:` command (`gate.names_shard`) with share 1/1
    and no `AK_ONLY` or `AK_TIMES`, judged against `expected` by `verification_result.selected`
    and returned with `kind` "whole", or None where the request, rule, box or reports are declined."""
    if verification_result.selected(expected, [], [], [], [], 0, True) is None:
        return None
    expected = list(expected)

    def judge(ran, failed, flaky, absent, code, killed):
        result = verification_result.selected(expected, ran, failed, flaky, absent, code, killed)
        return None if result is None else {**result, "kind": "whole"}

    return _run(repo, commit, target, env, judge)


def piece(repo, commit, target, env, index, total, times, limit):
    """{kind: "piece", share, times_sha256, outcome, ran, labels, flaky, absent}, the last four
    sorted SHA-256 lists of the names reported, with `check`'s revision, command and resource
    fields, for one run of share `index`/`total` of `commit`'s split-capable `tests:` command
    (`gate.names_shard`), or None where the request, rule, box or reports are declined.

    The suite reads exactly the text `times` at a read-only `AK_TIMES` and gets `limit` seconds.
    "pass" is a clean exit 0 naming tests run and none failed, "fail" a clean other exit naming
    failed tests, each among those run; anything else is "unknown".  It speaks for its share
    alone: only `check` and `all_reported` have kind "whole" and can be credited as the suite."""
    digest = _times_sha256(total, times, limit)
    if digest is None or type(index) is not int or not 1 <= index <= total:
        return None
    share = f"{index}/{total}"
    return _run(repo, commit, target, env, partial(_piece, share, digest), share, limit,
                frozen_times=times)


def compare_partition(repo, commit, target, env, total, times, limit, *, observe=None):
    """`verification_coverage.partition`'s summary, `kind` "split", where shares 1 to `total` of
    `commit`'s split-capable `tests:` command pass and together name each test exactly once that
    the same command, passing with AK_SHARD unset, names; None for anything else.

    The unsplit run goes first, then each share once, all on `times` as `piece` reads it and one
    copy of `env`, which is `check`'s; a box giving its command another environment than the
    first did, `DROPPED` aside, launches nothing.  `limit` seconds, at most the slowest delivery target as for
    any background sample, cover everything, checkouts included, and the first answer no later
    share could mend ends it.  It compares one split on these inputs: never a whole check, nor a
    receipt to deliver on.

    `observe` receives {share, outcome, reported, labels} after each attempt, including the
    reference (share None). A declined run is unknown with no count or labels."""
    started = time.monotonic()
    digest = _times_sha256(total, times, limit)
    if digest is None or limit > max(delivery_latency.TARGETS):
        return None
    env, same = dict(env), {}
    left = partial(_remaining, started + limit)

    def ready(inside):
        # Only the box knows it: it names Go's build cache once the host has one, say.
        held = sorted((key, value) for key, value in inside.items() if key not in DROPPED)
        seen = hashlib.sha256(json.dumps(held).encode()).hexdigest()
        if same.setdefault("environment_sha256", seen) != seen:
            raise _Spent("the comparison's environment changed")
        return left()

    reference, pieces, unnamed = None, [], set()
    try:
        for index in range(total + 1):
            share = f"{index}/{total}" if index else None
            result = _run(repo, commit, target, env, partial(_piece, share, digest), share,
                          left=left, frozen_times=times, ready=ready)
            outcome = result["outcome"] if result is not None else "unknown"
            if observe is not None:
                observe(dict(share=share, outcome=outcome,
                             reported=len(result["ran"]) if result is not None else None,
                             labels=result["labels"].copy() if result is not None else []))
            if outcome != "pass":
                return None
            left()
            if index:
                if not unnamed.issuperset(result["ran"]):
                    return None
                unnamed.difference_update(result["ran"])
                pieces.append({**result, **same})
            else:
                reference, unnamed = {**result, **same, "total": total}, set(result["ran"])
            if len(unnamed) < total - index:    # each share still to run has to name a test
                return None
        summary = verification_coverage.partition(reference, pieces)
        left()
        return summary
    except _Spent:
        return None


def _times_sha256(total, times, limit):
    """The SHA-256 of the text `times` as UTF-8, or None where it, the number of shares `total`
    or the seconds `limit` is out of bounds."""
    if not (type(total) is int and 2 <= total <= verification_result.PIECES and type(times) is str
            and len(times) <= verification_delta.LIMIT    # before a copy: never more than its bytes
            and record.finite_number(limit) and 0 < limit <= 3600 * record.CEILING_HOURS):
        return None
    try:
        raw = times.encode()
    except UnicodeEncodeError:
        return None
    return hashlib.sha256(raw).hexdigest() if len(raw) <= verification_delta.LIMIT else None


def _run(repo, commit, target, env, judge=None, share="1/1", limit=None, left=lambda: math.inf, **given):
    """One run of `share`, for `limit` seconds or a background sample's own ceiling, `given`
    `worker.boxed`'s inputs.  `left`, asked before each step, answers the seconds a caller's own
    budget still has, or raises to start nothing more.
    `judge` turns its raw reports, exit code and whether that is no clean ending into its result,
    or None to decline; without one the run is a whole check."""
    left()
    pinned = verification_history.subject(repo, commit)
    if pinned is None or judge and not gate.names_shard(pinned[2]):
        return None
    left()
    tree, rules, suite = pinned
    env = {key: value for key, value in env.items()
           if not key.startswith("GIT_") and key not in DROPPED} | OWN
    # Match the landing invocation: a plain script may skip tests just because a share is set.
    if share is not None and gate.names_shard(suite):
        env["AK_SHARD"] = share
    failed, flaky, absent, used = [], [], [], {}
    with verification_checkout.opened(repo, commit, target) as wd:
        guard = wd and left() and verification_inputs.freeze(wd)
        if not guard:
            return None
        if judge:
            env = {**env, **{key: str(wd / ".git" / name) for key, name in REPORTS}}
        with record.scratch(config.TMP) as folder, open(log := Path(folder, "log"), "wb") as output:
            boxed = partial(worker.boxed, silence=60 * record.SILENCE_MINUTES, env=env, cwd=str(wd),
                            activity=log, output=output, stdin=subprocess.DEVNULL,
                            stderr=subprocess.STDOUT, offline=True, worktree_view=True, **given)
            ceiling = min(left(), limit or min(3600 * record.CEILING_HOURS, max(delivery_latency.TARGETS)))
            try:
                began = time.monotonic()
                code, _, killed = boxed(
                    ["bash", "-c", SUITE, "bash", suite, str(wd / TRACE), commit, tree, rules], ceiling, used=used,
                    **({} if judge else dict(failed=failed, flaky=flaky, absent=absent)))
                seconds = time.monotonic() - began
                if judge:
                    git_fd = os.open(wd / ".git", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    try:
                        loaded = []
                        for _, name in REPORTS:
                            left()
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
                # A named whole-suite failure needs no more commands, but still needs both guards.
                named = not judge and code and failed
                ended = (gate.ran_to_end(code) and not killed and not flaky and not absent
                         and (named or left()) and guard() and (named or left())
                         and (cut := _cut(wd / TRACE)) is not None and (not cut or code and failed))
                if not judge and ended and code and not failed:
                    rest = min(began + ceiling - time.monotonic(), left())
                    ended = rest > 0 and not boxed(HISTORY, rest)[0]
            except gitcall.Stopped:
                raise
            # No box: no bwrap, a command past one argument's size, a folder the box cannot see
            # into to hide what it must, a worktree root it cannot show, the box's own Git failing.
            except (OSError, subprocess.SubprocessError, config.Error):
                return None
    meta = _measured(commit, pinned, seconds, used.get("box_cpu_seconds"), used.get("peak_mb"))
    if not judge:
        return {"kind": "whole", **meta,
                "outcome": "fail" if ended and code else "pass" if ended and not failed and left() else "unknown"}
    left()
    result = judge(ran, failed, flaky, absent, code, bool(killed or not ended))
    return None if result is None else {**meta, **result}


def _measured(commit, pinned, seconds, box_cpu_seconds, peak_mb):
    """The revision, command and resource fields of one run of `commit`, `pinned` its `subject`."""
    tree, rules, suite = pinned
    return {"rules": rules, "commit": commit, "tree": tree,
            "command_sha256": hashlib.sha256(json.dumps([suite], separators=(",", ":")).encode())
            .hexdigest(), "seconds": seconds, "box_cpu_seconds": box_cpu_seconds, "peak_mb": peak_mb}


def _piece(share, times_sha256, ran, failed, flaky, absent, code, killed):
    """`piece`'s own fields, or None where a report repeats a name or holds one that is not one
    line of text.  `_names` bounds each report."""
    hashes = []
    for names in (ran, failed, flaky, absent):
        try:
            values = landing_history._digests(names)
        except ValueError:
            return None
        if len(values) != len(names) or any(name.splitlines() != [name] for name in names):
            return None
        hashes.append(values)
    outcome = "unknown"
    if not killed and not code and ran and not failed:
        outcome = "pass"
    elif not killed and code and failed and set(failed) <= set(ran):
        outcome = "fail"
    return {"kind": "piece", "share": share, "times_sha256": times_sha256, "outcome": outcome,
            **dict(zip(("ran", "labels", "flaky", "absent"), hashes))}


def _names(git_fd, name):
    """`_parse` of one regular file under `.git`, empty where missing.  Symlinks, non-regular or
    huge files: None."""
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
            return _parse(report, name)
    except OSError:
        return None


def _parse(report, name):
    """Raw LF/CRLF-delimited UTF-8 names from the binary stream of report `name`, as often as written.

    `_names` reads a file here and `selected_reports` a helper's bytes through it, so both mean the
    same.  Matches `gate.check_suite_pieces`'s line rule (ignoring blank lines, never splitting bare
    CR or Unicode line separators, and keeping duplicates) so the judge alone decides on every
    reported name.  Bad UTF-8, or too many bytes or names: None."""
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
        try:
            text = decoder.decode(part, final=newline or eof)
        except UnicodeDecodeError:
            return None
        if text.strip():
            if continued or len(part) > landing_history._TEST_BYTES or len(names) >= limit:
                return None
            names.append(text)
        if eof:
            return names
        continued = not newline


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
