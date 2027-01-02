"""Each test's last measured seconds, per repository on this host: a file's, or a part's
(`<file>::<part>`).

A suite's box throws its HOME writes away, so the times live in ak's state instead: every check,
the lander's among them, keeps those its pieces printed (`passed`, wherever each piece ran), but a
round's of the tests it chose from this record (`gate.run_done_when`'s `chosen`), and
every piece of a suite gets one copy, taken as the suite starts, in the file AK_TIMES names, so
all of them cut the same shares (tests/every_file.py).  That copy prices only the versions of the
test files its checkout holds (`timed_versions`): what picks or deals tests asks for the latest
time of each instead, as a version nobody timed is still a test."""

from bisect import bisect_left
from functools import partial
import io
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile

from . import config, gitcall, history, host, timed_versions

TIMED = re.compile(r"PASS  (\S+) \(")
PASSED = re.compile(TIMED.pattern + r"(\d+(?:\.\d+)?)s\)$")
_DAMAGED = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff\ufffd]")
LINE = 4096     # bytes read at a time: a check can print one line longer than memory holds
# What a suite's runner does for ak to know its tests, told of every project `unreported` names
RUNNER = ("its runner must print `PASS  <file> (<seconds>s)` for each file that passes and take "
          "ak's files AK_ONLY, AK_RAN, AK_FAILED and AK_NOT_THERE")


def passed(name, took):
    """The line a piece prints for a file that passed in `took` seconds, as `keep` reads it."""
    return f"PASS  {name} ({took:.1f}s)"


def _path(project):
    return config.STATE / f"test-times-{project}.json"


def snapshot(cwd, *, limit=None, env=None, ref="HEAD"):
    """The repository ID and its test times, shared by every piece of a split: those of the test
    files as the commit `ref` holds them, or with None each test's latest."""
    _, project = gitcall.repository_ids(cwd, env=env)
    return project, timed_versions.priced(
        _kept(project, limit), ref and partial(timed_versions.blobs, cwd, ref=ref, env=env))


def estimates(timing):
    """{each recorded test: its seconds in the snapshot `timing`, else its latest}: for dealing
    and listing tests, where a version not timed yet must not read as free or as no test."""
    project, text = timing
    return read(_kept(project)) | read(text)


def _kept(project, limit=None):
    try:
        path = _path(project)
        if limit is None:
            return path.read_text()
        raw = config.read_regular(path, limit + 1)
        return raw.decode() if len(raw) <= limit else ""
    except (OSError, UnicodeError):
        return ""


def handed(cwd, *, limit=None, ref="HEAD"):
    """The record of the repository `cwd` checks out, as the file AK_TIMES names holds it for
    `ref` (`snapshot`): "" before any or beyond `limit` bytes."""
    return snapshot(cwd, limit=limit, ref=ref)[1]


# The owner, 25 Dec 2026: "I hypothetically run the AK system for one year and do 10,000 tasks for
# Atlas, I don't want to be in the worst place than where we started, and this is your task to make
# sure that it doesn't happen for any repo and any user".
def at_ceiling(cwd, base):
    """Do the test files on `base` take ten minutes of all this machine's processors?"""
    times = recorded(cwd, base)
    # rounded, as floats added up in two steps can come out just below
    return bool(times) and round(math.fsum(times.values()), 6) >= 600 * host.cpu_count()


def recorded(cwd, base):
    """{each test file on `base` whose version there has a recorded time: its seconds}."""
    from . import prompts
    text = _kept(gitcall.repository_ids(cwd)[1])
    if not read(text):
        return {}
    held = timed_versions.listed(gitcall.git_bytes(cwd, "ls-tree", "-r", "-z", base))
    times = by_file(read(timed_versions.priced(text, lambda _labels: held)))
    return {path: took for path, took in times.items()
            if path in held and prompts.test_named(path)}


def by_file(times):
    """{file: seconds} of `times`, by test ID.  A file timed whole needs no estimate from its
    parts, as in roundloop._deal_chosen."""
    found = {}
    for name, took in times.items():
        if took < math.inf:
            path, _, part = name.removeprefix("./").partition("::")
            found.setdefault(path, {})[part] = took
    return {path: each.get("", math.fsum(each.values())) for path, each in found.items()}


def _untimed(project):
    """Whether the record holds no time: one never written does, one that cannot be read may not."""
    try:
        text = _path(project).read_text()
        json.loads(text)
    except FileNotFoundError:
        return True
    except (OSError, ValueError, RecursionError):
        return False
    return not read(text)


def unreported(repo):
    """Whether a landing check of the suite the checkout `repo` declares ran whole to its end --
    the command, or each of its pieces (`AK_SHARD=<share> <suite>`) under one run on one tree --
    and the record holds no time of any test: its runner prints no `passed` line, so ak knows
    none of its tests.  A plain row of a suite that can run in pieces may be one piece or some
    tests, so it counts only where its landing proved it whole (`verification_result.suite_passed`).
    The suite is its default branch's as last fetched, which landings ran: a checkout left behind
    it, or on another branch, may declare an older one or none (17 Nov 2026: two projects whose
    suites landed whole and reported nothing read as declaring no suite).  Landings, suite and
    times are this checkout's alone, whatever others share its name or git's environment names;
    one whose repository, suite or times cannot be read here, without a fetch, is not named."""
    from . import gate
    # At every done seat's Stop, skip Git until a landing and the full history once a test
    # has a time. Check again below in case a landing just wrote its times.
    name = Path(repo).name
    project = history.suite_repository(repo) if history.has_landing_check(name) else None
    if project is None or not _untimed(project):
        return False
    checks = history.landing_checks(name, project)
    try:
        env = checks and {**gitcall.base_env(repo), "GIT_NO_LAZY_FETCH": "1",
                          "GIT_ALLOW_PROTOCOL": ""}
        suite = checks and gitcall.declared_suite(repo, ref=config.RULES_REF, env=env)
    except (config.Error, OSError):
        return False
    if not suite:
        return False
    shares, whole = {}, False
    for run, tree, command, code in checks:
        if not isinstance(command, str) or not gate.ran_to_end(code):
            continue
        share, _, rest = command.partition(" ")
        if command == suite and not gate.names_shard(suite):
            whole = True
            break
        piece = rest == suite and re.fullmatch(r"AK_SHARD=([1-9][0-9]*)/([1-9][0-9]*)", share)
        if piece:
            index, count = piece.groups()
            # Compare canonical decimals without parsing unbounded integers from history.
            if (len(index), index) <= (len(count), count):
                shares.setdefault((run, tree, count), set()).add(index)
    whole = whole or any(str(len(found)) == count for (_, _, count), found in shares.items())
    if not whole and any(command == suite for _, _, command, _ in checks):
        from . import landing_report, verification_result

        def declared():
            return (landing_report.local_line(repo, env=env),
                    gitcall.declared_at(repo, config.RULES_REF, "tests", env=env))

        try:
            # `suite` may be the checkout's: the default branch itself must declare it, and still
            # be that line once the proof is read, as a fetch may move either meanwhile.
            found = line, command = declared()
            whole = (line is not None and command == suite
                     and verification_result.suite_passed(line[1], project, suite, landed=True)
                     and declared() == found)
        except (config.Error, OSError):
            return False
    return whole and _untimed(project)


def read(text):
    """{test ID: seconds} from a record's `text`; {} from anything else."""
    try:
        return timed_versions.seconds(json.loads(text))
    except (ValueError, RecursionError):
        return {}


def _lines(log, offset=0):
    """Yield each raw line of a log's path or bytes. One too long to read whole is None where it
    can hide a report, as it begins like one or never ends, and b"" where it is only noise."""
    with io.BytesIO(log) if isinstance(log, bytes) else open(log, "rb") as lines:
        lines.seek(offset)
        while part := lines.readline(LINE):
            if not part.endswith(b"\n") and len(part) == LINE:
                noise = not part.startswith(b"PASS  ")
                while part and not part.endswith(b"\n"):
                    part = lines.readline(LINE)
                part = b"" if part and noise else None
            yield part


def reported(log, offset=0):
    """Passing labels as written, so only a test's own report can rule out a hang."""
    found = {}
    try:
        for part in _lines(log, offset):
            if part and (match := PASSED.match(part.decode(errors="surrogateescape"))):
                found[match[1]] = float(match[2])
    except OSError:
        pass
    return found


def measured(log, offset=0):
    """The file times in this command's whole output, before the gate caps it."""
    return resolve_labels(reported(log, offset))


def add(times, later):
    """Add the `later` times to `times`. One its own go contradicts is None and replaces none:
    the label alone still tells `resolve_labels` what was reported."""
    times.update((name, seconds) for name, seconds in later.items()
                 if seconds is not None or name not in times)


def resolve_labels(found):
    """The times in `found`, with a replacement spelling in place only when it names a single
    reported label."""
    fallback = {}
    for name in found:
        if not runner_path(name):
            label = name.encode(errors="surrogateescape").decode(errors="replace")
            fallback.setdefault(label, []).append(name)
    for label, names in fallback.items():
        if label not in found and len(names) == 1:
            name, = names
            found[label] = found.pop(name)
    return {name: seconds for name, seconds in found.items() if seconds is not None}


def _reports(path, offset=0, noise=False):
    """One time per label in a complete log. A piece may report nothing. With `noise`, a long
    line that is no report is passed over."""
    times = {}
    for raw in _lines(path, offset):
        if not raw and (raw is None or not noise):
            raise ValueError
        line = raw.decode()
        if not TIMED.match(line):
            continue
        if not line.endswith("\n"):
            raise ValueError
        match = PASSED.fullmatch(line[:-1].removesuffix("\r"))
        if not match:
            raise ValueError
        name = match[1]
        if name in times or "\0" in name or "\ufffd" in name:
            raise ValueError
        times[name] = float(match[2])
    return times


def _positive_total(seconds):
    total = math.fsum(seconds)
    if not 0 < total < math.inf:
        raise ValueError
    return total


def _clean_label(name):
    return isinstance(name, str) and bool(name) and name == name.strip() and not _DAMAGED.search(name)


def selected_ran(names, ran):
    """Whether `ran` names every requested label directly with no duplicates, allowing only
    well-formed `<file>::<case>` lines inside requested file labels."""
    if ran is None:
        return False
    requested = list(names)
    if not requested or not all(_clean_label(name) for name in requested):
        return False
    asked = set(requested)
    if len(asked) != len(requested):
        return False
    # Only whole-file requests may carry `<file>::<case>` extras; explicit case requests cannot.
    files = {name for name in asked
             if "::" not in name and "#" not in name and not name.endswith(":")}
    seen, direct = set(), 0
    for name in ran:
        if not isinstance(name, str) or name in seen:
            return False
        seen.add(name)
        if name in asked:
            direct += 1
            continue
        if not _clean_label(name):
            return False
        file, sep, rest = name.partition("::")
        if not sep or file not in files:
            return False
        if any(not part or part != part.strip() or part.startswith(":") or part.endswith(":")
               for part in rest.split("::")):
            return False
    return direct == len(asked)


def selected(path, names, offset=0):
    """Seconds from one raw command log, read from byte `offset`, or None where it reports a name
    twice or one not requested.

    Ask only where the runner named each as run (`selected_ran`): one without a report is None, as
    it passed no test: it holds none, or all were skipped. One such file sent every change whose
    review ran it into the line once its target had moved (2 Jan 2027)."""
    try:
        times = _reports(path, offset, noise=True)
        requested = list(names)
        if len(set(requested)) != len(requested) or not times.keys() <= set(requested):
            return None
        _positive_total(times.values())
        return dict.fromkeys(requested) | times
    except (OSError, ValueError, OverflowError):
        return None


def timings_complete(log, ran, offset=0):
    """Whether the times a whole command printed are one for each test it named in AK_RAN (`ran`,
    with repeats), None where it printed none. Each line TIMED matches must end and be a time
    `reported` keeps: a test timed twice, or in a line too long to keep, is in doubt."""
    kept, timed, line = reported(log, offset), 0, ""
    try:
        with open(log, "rb") as lines:
            lines.seek(offset)
            while part := lines.readline(LINE):
                line = (line + part.decode(errors="surrogateescape"))[:2 * LINE]
                if part.endswith(b"\n"):
                    timed += bool(TIMED.match(line))
                    line = ""
                elif re.fullmatch(r"PASS  \S+", line):
                    line = "PASS  x"    # its name goes on, longer than memory holds
    except OSError:
        return False
    cut = TIMED.match(line)
    if not (timed or cut):
        return None
    return (not cut and timed == len(kept) and max(kept.values()) < math.inf
            and selected_ran(kept, ran))


def inventory(paths):
    """Single measurements, shared labels' counts and costs, total seconds and piece count
    from a clean split's separate logs, or None if the evidence is incomplete."""
    times, pieces = {}, 0
    try:
        for pieces, path in enumerate(paths, 1):
            for name, seconds in _reports(path).items():
                times.setdefault(name, []).append(seconds)
        if pieces < 2:
            return None
        total = _positive_total(t for costs in times.values() for t in costs)
        unique = {name: costs[0] for name, costs in times.items() if len(costs) == 1}
        repeated = {name: (len(costs), math.fsum(costs))
                    for name, costs in times.items() if len(costs) > 1}
        return unique, repeated, total, pieces
    except (OSError, ValueError, OverflowError):
        return None


def shown(name):
    """Keep literal backslashes distinct from the bytes displayed as escapes."""
    return gitcall.shown(name.replace("\\", "\\\\"))


def _comparison_times(times):
    """Count each file once without letting a faster spelling hide an overrun."""
    found = {}
    for name, seconds in times.items():
        # Path drops dot segments without following links or collapsing '..'.
        path = str(Path(name))
        found[path] = max(found.get(path, 0), seconds)
    return found


def refusal(cwd, base, command, timings):
    """A test file the change adds owes each declared suite's own passing piece target, never
    earlier times, where that pass took it over the target.  So does one it edits -- a move or a
    new file type is an edit -- where the change put it there: timed again at once by the same
    suite (`timed`), over the target at HEAD and at most it on `base`.  Both versions on one
    machine at one moment leave host load and other changes' checks out; only both timings
    decide, so a version that could not be timed refuses nothing."""
    changed, failures = None, []
    # A rewritten declaration runs beside the target's; neither pass answers for the other.
    for command in dict.fromkeys((command, gitcall.declared(cwd, "tests"))):
        times, pieces = timings.get(command, ({}, 1))
        if not times:
            continue
        if changed is None:
            if callable(base):
                base = base()
            changed = origins(cwd, base)
        times = _comparison_times(times)
        # Many pieces must not turn an ordinary file of less than a minute into a refusal.
        target = max(60, sum(times.values()) / pieces)
        over = {name: seconds for name, seconds in sorted(times.items())
                if name in changed and seconds > target}
        edited = {name: changed[name] for name in over if changed[name]}
        versions = (base, edited.values()), ("HEAD", edited)
        then, now = map(_comparison_times, timed(cwd, versions, command)) if edited else ({}, {})
        slow = []
        for name, seconds in over.items():
            old = changed[name]
            if old and not (old in then and name in now and then[old] <= target < now[name]):
                continue
            said = f"{now[name]:g}s, up from {then[old]:g}s on {base}," if old else f"{seconds:g}s"
            slow.append(f"FAIL  {shown(name)}: {said} exceeds the piece target {target:g}s; "
                        "split the test file or make it faster.")
        if slow:
            failures.append(f"$ {command}\n[test file over piece target]\n" + "\n".join(slow))
    return "\n\n".join(failures)


def _parse_origins(diff):
    fields, found = iter(diff.split("\0")), {}
    for status in fields:
        if not status:
            break       # the NUL ending the last record
        old = new = next(fields)
        if status.startswith("R"):
            new = next(fields)
        if status != "D":
            found[new] = None if status == "A" else old
    return found


def origins(cwd, base):
    """{each file the change adds or edits: its path on `base`, None for one it adds}."""
    return _parse_origins(gitcall.git_bytes(cwd, "diff", "--find-renames", "--name-status", "-z",
                                            f"{base}...HEAD", "--", env=gitcall.base_env(cwd)))


def runner_path(name):
    """AK_ONLY takes one UTF-8 path per line."""
    return not re.search(r"[\n\ud800-\udfff]", name)


def _unchanged(checkout, sha, env):
    try:
        return (gitcall.git(checkout, "rev-parse", "--verify", "HEAD", env=env) == sha
                and not gitcall._listing(checkout, "status", "--porcelain", "-z", "--untracked-files=normal",
                                         "--ignore-submodules=none", check=True, env=env)
                and not gitcall.hidden_edits(checkout, env, lambda path: True))
    except gitcall.Stopped:
        raise
    except config.Error:
        return False


def timed(cwd, versions, command):
    """For each (ref, files) of `versions`, {file: seconds} the suite `command` printed running
    just those files (`AK_ONLY`) at that commit on this machine, in a fresh clone of `cwd`: each
    file's own, whatever became of the others.  A run that moved or edited its checkout timed
    something else, and times none.  None is kept (`keep`): an older commit lacks the files the
    change adds, and would drop their times from the record."""
    from . import gate, record, worker
    found = []
    cwd = Path(cwd).absolute()
    source_env = gitcall.base_env(cwd)
    config.ensure_dirs()
    for ref, files in versions:
        only = [name for name in files if runner_path(name)]
        if not only:
            found.append({})
            continue
        sha = gitcall.git(cwd, "rev-parse", "--verify", f"{ref}^{{commit}}", env=source_env)
        _, times = snapshot(cwd, env=source_env, ref=sha)
        with tempfile.TemporaryDirectory(prefix="timing-", dir=config.TMP) as tmp:
            checkout, log = Path(tmp) / "checkout", Path(tmp) / "timed.log"
            gitcall.clone_borrowing(cwd, checkout, "--no-checkout", env=source_env)
            env = gitcall.base_env(checkout)
            gitcall.git(checkout, "checkout", "--quiet", "--detach", sha, env=env)
            if not _unchanged(checkout, sha, env):
                found.append({})
                continue
            suite_env = {**gate.suite_env(env), "AK_SHARD": "1/1"}
            with log.open("wb") as output:
                # `ran`: a runner given AK_ONLY may name what it ran in AK_RAN, as every other
                # run of named tests lets it.
                worker.boxed(["bash", "-c", command], 3600 * record.CEILING_HOURS,
                             cwd=str(checkout), env=suite_env, times=times, only=only, ran=[],
                             activity=log, output=output,
                             silence=60 * record.SILENCE_MINUTES, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL)
            found.append(measured(log) if _unchanged(checkout, sha, env) else {})
    return found


def keep(cwd, log, requested=(), *, env=None, reports=None):
    """Keep the latest times in `log` or the raw `reports` across attempts as those of the
    versions at `cwd`'s HEAD, dropping tests whose files the checkout no longer has."""
    # A replacement spelling unique in one command may collide with another command's label.
    found = measured(log) if reports is None else resolve_labels(reports.copy())
    if requested:
        # A runner can time a requested case under any enclosing label. The combined times
        # cannot tell which go timed it whole. No label read by reported can fill LINE.
        names = sorted(test[:LINE] for test in requested)
        for label in list(found):
            for prefix in (label + "::", label + "#"):
                index = bisect_left(names, prefix)
                if index < len(names) and names[index].startswith(prefix):
                    del found[label]
                    break
    if not found:
        return
    from . import watch
    try:
        # Every session's state waits on that lock: Git answers before it is taken.
        _, project = gitcall.repository_ids(cwd, env=env)
        held = timed_versions.blobs(cwd, found, env=env)
        with watch.state_lock():
            path = _path(project)
            times = timed_versions.added(_kept(project), found, held, lambda name: (
                Path(cwd) / name.partition("::")[0]).is_file())
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as saved:
                saved.write(times)
            Path(saved.name).replace(path)
    except OSError:
        pass    # the pieces cut by size until a later suite keeps its times
