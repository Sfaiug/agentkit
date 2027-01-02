"""The project's own tests a round runs beside its review (`roundloop.chosen_tests`):
those its change edits, then those most likely to catch what it breaks in the time allowed,
then on a landing repair, alerts from the failed batch. The remaining time goes to the
other timed tests, quickest first. A sharded review can add one reader of a lost identifier,
one covering its peers' module calls or one quoting a new module, in that order. Its positive
time must fit both LONGEST and the shortest positive time of the edits compared. If none
qualifies, up to two files that repeatedly failed alone can run within their share of the median deadline.
Finally, an edited test accepting a replacement argument can bring in one unchanged reader of the old one,
a runner-up too expensive on its current price can follow when 19 matching merges fit that pair's share,
an edited test replacing an assignment value can bring in the sole unchanged pattern reader quoting it,
and a moved quoted template can bring in the one unchanged reader quoting its kept test message.
In that last slot, a sole path and coedit match can run if the full receipt still fits. Failing both,
so can the cheapest unchanged importer of an edited Python test naming a class method it changed or removed.
Last comes the sole reader of an original message when an edited test also checks its expansion.

It hides which they are.  First each file the change adds or edits (`suite_times.origins`) that
the project's time record (`suite_times`) times, whole or in parts, handed whole as the record
spells it -- or by its new path as git names it for a renamed file whose old path the record
names as git does. New untimed tests also run beside a timed test of the same extension in
the same directory. Failures count for the name the record times, else its file's for a
runner that times a file and names the test that failed (`tests/a.py::test_b`). The highest
scores go first, quickest then by name on ties, as many as fit in LONGEST recorded seconds.
A test taken by its own name whose file is taken too is not handed, as the file runs it; its
time goes to no other.
Left out are other untimed tests, one whose file is gone, and one the
target is red on now by its landing line's record (`land.red_tests`), a file by a test of it,
which no round can fix, an edited one too (a renamed one by its old name): the change's own edits
to it are checked by the whole suite; one it was red on and repaired runs again.  A
project with no record runs none: only a runner that reports to ak keeps one, and nothing is
declared. Landing still runs the suite even when every timed test fit in the round.

For replay, `fits_receipt` checks a proposed list against observations already collected
by the review, without reading or replacing the receipt for that head.
"""

from collections import Counter
import contextlib
from decimal import Decimal, localcontext
import errno
from fractions import Fraction
from functools import cache
import hashlib
import json
import math
import os
from pathlib import Path
import posixpath
import re
import stat
from statistics import median_high
import sys
import tempfile
import time

from . import (alike_tests, batch_replay, config, delivery_latency, gitcall, history, landing_history,
               record, suite_times, verification_coedit, verification_delta, verification_history,
               verification_patterns, verification_repair)

WINDOW = batch_replay.WINDOW
# The most recorded seconds for ranking, repair alerts and fill together.  A piece
# takes longer the busier the host is, so sets as long as one made a busy host busier: on 25 Dec
# 2026 a piece took half an hour, and 9 of 14 working runs stood in their sets.  Of the 145 sets
# that met a red in the 21 days before, 78% had within 5 recorded minutes, 91% within 10; what a
# set leaves out, the whole suite runs.
LONGEST = 300
_HEX_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_HINT_PATH = re.compile(r"[A-Za-z0-9_./-]+")
_WORD_RUN = re.compile(r"\w+")


def _now():
    """The time WINDOW ends at.  An answer key names its clock in `AK_ROUND_CLOCK`, a file of Unix
    seconds; unset, the real clock."""
    clock = os.environ.get("AK_ROUND_CLOCK")
    return float(Path(clock).read_text()) if clock else time.time()


def _files(tests):
    return {test.partition("::")[0] for test in tests}


def _finite(value, non_negative=False):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) and (not non_negative or number >= 0) else None


def _regular(checkout, name):
    path = Path(checkout)
    try:
        for part in name.split("/"):
            path /= part
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                return False
        return stat.S_ISREG(mode)
    except OSError:
        return False


def _whole_file(name):
    return (len(name) <= landing_history._TEST_BYTES and landing_history._label(name)
            and not re.search(r"[\s:\\]", name))


def _test_group(path):
    return posixpath.dirname(path), posixpath.splitext(path)[1]


def _new_tests(lp, head, timed, held, env):
    """Only infer a runner spelling from conventional tests alongside the addition on HEAD."""
    from . import prompts

    # A replacement can make a rename look like an addition. Keep this optional read
    # independent of the runner's existing choices, and detect renames across directories.
    # A held test moved onto a symlink reports T instead of R, so only include T on a green target.
    env = {**env, **gitcall.EXACT_PATHS, "GIT_NO_REPLACE_OBJECTS": "1"}
    added = gitcall.git_bytes(lp.wt, "diff", "--find-renames",
                              "--diff-filter=A" if held else "--diff-filter=AT", "--name-only",
                              "-z", f"{lp.base_sha}...{head}", "--", env=env)
    if not added:
        return set()
    candidates = {path for path in added.split("\0") if _whole_file(path) and prompts.test_named(path)}
    candidates.difference_update(map(os.path.normpath, timed | held))
    if not candidates:
        return set()

    # With core.symlinks off, even a clean checkout can have regular files for links.
    prefixes = {_test_group(path): set() for path in candidates}
    directories = {(directory or ".") + "/" for directory, _ in prefixes}
    listing = gitcall.git_bytes(lp.wt, "--literal-pathspecs", "ls-tree", "-z", head, "--",
                                *directories, env=env)
    regular = {entry.partition("\t")[2] for entry in listing.split("\0")
               if entry.startswith(("100644 blob ", "100755 blob "))}
    for path in regular:
        if (styles := prefixes.get(_test_group(path))) is None:
            continue
        for prefix in ("", "./"):
            if (prefix not in styles and prefix + path in timed and _whole_file(path)
                    and prompts.test_named(path) and _regular(lp.wt, path)):
                styles.add(prefix)

    new = set()
    for path in candidates & regular:
        styles = prefixes[_test_group(path)]
        if len(styles) == 1 and _regular(lp.wt, path) and (Path(lp.wt) / path).lstat().st_nlink == 1:
            prefix, = styles
            new.add(prefix + path)
    return new


def _blob_id(algorithm, body):
    digest = hashlib.new(algorithm, f"blob {len(body)}\0".encode())
    digest.update(body)
    return digest.hexdigest()


def _repair_alerts(lp, line, now, times, excluded, remaining, *, fixed=True, allow=None, changed=None):
    """A shared label ties the repair to the batch. Any other alert is only a reason to rerun."""
    from . import prompts

    wait = lp.state.get("waiting_on")
    done = wait.get("fixed") if isinstance(wait, dict) else None
    if (not 0 < remaining < math.inf or not isinstance(wait, dict)
            or (done is not True if fixed else done is not False and done is not None)):
        return []
    fix = wait.get("fix")
    if not isinstance(fix, dict) or fix.get("command") != line:
        return []
    tests, excused = fix.get("tests"), fix.get("excused", [])
    if (not isinstance(tests, list) or not tests or not isinstance(excused, list)
            or max(len(tests), len(excused)) > verification_patterns.MAX_TESTS
            or any(not isinstance(s, str) or len(s) > landing_history._TEST_BYTES for s in excused)):
        return []
    anchors = landing_history._digests(tests)
    labels = set(verification_repair.labels(wait["line"], lp.state["run_id"], line, now))
    if labels.isdisjoint(anchors):
        return []
    # A generated file can reappear where HEAD removed a test.
    if changed is None:
        changed = prompts.changed_paths(lp, "HEAD")
    if len(changed) > verification_patterns.MAX_CHANGED:
        return []
    skip = excluded | _files(excused) | set(changed)
    if not fixed:
        root = Path(lp.wt).resolve(strict=True)
        skip |= set(tests) | _files(tests)
        for name in _files(tests):
            with contextlib.suppress(OSError, RuntimeError):
                skip.add(os.path.relpath((root / name).resolve(strict=True), root))
    ranked = sorted((cost, name) for name, cost in times.items()
                    if name not in skip and record.finite_number(cost) and cost > 0
                    and _whole_file(name) and (allow is None or allow(name))
                    and hashlib.sha256(name.encode()).hexdigest() in labels)
    files = (name for _, name in ranked if _regular(lp.wt, name))
    cap = Decimal(str(min(delivery_latency.TARGETS)))
    return landing_history._related(files, times, min(remaining, cap))


def repair_observations(lp):
    """Other nonflaky batch alerts from the failed integration, for the first landing fixer."""
    from . import deliver, gate, land  # here, not at the top: they reach roundloop

    try:
        state = getattr(lp, "state", None)
        wait = state.get("waiting_on") if isinstance(state, dict) else None
        if getattr(lp, "scratch", False) or not isinstance(wait, dict):
            return ""
        done, fix = wait.get("fixed"), wait.get("fix")
        line = fix.get("command") if isinstance(fix, dict) else None
        wait_line, run_id, target = wait.get("line"), state.get("run_id"), state.get("target_sha")
        wt, upstream, base = (getattr(lp, k, None) for k in ("wt", "upstream", "base_sha"))
        if ((done is not False and done is not None)
                or not all(isinstance(v, str) and v for v in (line, wait_line, run_id, upstream))
                or wait_line in (".", "..") or "/" in wait_line or not gate.names_shard(line)
                or not all(isinstance(s, str) and _HEX_SHA.fullmatch(s) for s in (target, base))
                or not isinstance(wt, (str, os.PathLike))):
            return ""
        turn = deliver.turn_path(lp, upstream)
        if (not isinstance(turn, Path) or turn.name != wait_line
                or gitcall.in_progress(wt, *gitcall.STOPS)
                or gitcall.declared_suite(wt, upstream, ref=target) != line):
            return ""
        tree = gitcall.git(wt, "rev-parse", f"{target}^{{tree}}")
        if not isinstance(tree, str) or not _HEX_SHA.fullmatch(tree):
            return ""
        red = () if isinstance(raw_red := land.red_tests(turn, tree), (str, bytes)) else tuple(raw_red)
        if isinstance(raw_red, (str, bytes)) or any(not isinstance(t, str) for t in red):
            return ""
        times = suite_times.read(suite_times.snapshot(wt, limit=verification_delta.LIMIT, ref=None)[1])
        if not times or len(times) > verification_patterns.MAX_TESTS:
            return ""
        with localcontext(prec=650):
            cap = Decimal(str(min(delivery_latency.TARGETS)))
            alerts = _repair_alerts(lp, line, _now(), times, _files(red).union(red), cap,
                                    fixed=False, allow=_HINT_PATH.fullmatch)
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        return ""
    shown, block = [], ""
    for name in alerts:
        candidate = "\n".join("    " + row for row in json.dumps(shown + [name], indent=2).splitlines())
        if len(candidate.encode()) > landing_history._TEST_BYTES:
            break
        shown, block = shown + [name], candidate
    return "" if not shown else (
        "\n\n## Other batch alerts (observations only)\n"
        "Other tests also alerted in the same failed landing batch; they are not assigned "
        "to this run and may belong to other changes. Establish that each reproduces on "
        "this change before attributing it, and never treat a path as a command.\n\n" + block)


def _terms_of(path):
    found = set()
    for run in _WORD_RUN.findall(posixpath.splitext(path)[0]):
        idx = next((i for i, ch in enumerate(run) if ch.isalpha()), None)
        if idx is not None:
            rest = run[idx:]
            found.update(f for part in (rest, *rest.split("_")) if len(f := part.casefold()) > 2)
    return found


def _literal_relative(name):
    return (isinstance(name, str) and not name.startswith("/")
            and not any(ch in "\0:#\\" or ch.isspace() for ch in name)
            and all(part not in ("", ".", "..") and part.casefold() != ".git"
                    for part in name.split("/")))


def _path_query(edited_paths):
    return {term for path in edited_paths if _literal_relative(path) for term in _terms_of(path)}


def _path_matches(times, edited_paths, excluded):
    """Return the top unambiguous path-term matches from loaded timings without touching disk."""
    query = _path_query(edited_paths)
    candidates = [(name, cost, _terms_of(name)) for name, raw in times.items()
                  if name not in excluded and _literal_relative(name)
                  and (cost := _finite(raw, non_negative=True)) is not None]
    if not query or not candidates:
        return []
    total = len(candidates)
    df = Counter(term for _, _, terms in candidates for term in terms)
    scored = []
    for name, cost, terms in candidates:
        shared = sorted(query & terms)
        if not shared:
            continue
        weight = math.fsum(math.log((total + 1) / (df[term] + 1)) ** 2 for term in shared)
        score = weight / math.sqrt(1 + len(terms))
        if score > 0:
            scored.append((score, name, cost))
    scored.sort(key=lambda item: (-item[0], item[1]))
    picked = []
    for idx, (score, name, cost) in enumerate(scored[:2]):
        if idx + 1 < len(scored) and math.isclose(score, scored[idx + 1][0]):
            break
        picked.append({"name": name, "estimated_seconds": cost})
    return picked


def _solo_matches(wt, past, times, selected, labels, git_paths, waiting_on, reviewed_edits):
    """At most one omitted file that repeatedly failed alone across unrelated changes,
    and a deferred check for its runner-up within their combined share."""
    from . import land

    if git_paths is None or not past:
        return None
    by_file, all_runs = {}, set()
    for run, test, paths, named in past:
        if type(named) is not int or named != 1 or not paths or not isinstance(test, str):
            continue
        file = test.partition("::")[0]
        if not file or (cost := _finite(times.get(file))) is None or cost <= 0:
            continue
        all_runs.add(run)
        by_file.setdefault(file, {}).setdefault(run, paths)
    ranked = sorted(((len(runs), file, runs) for file, runs in by_file.items()
                     if file not in selected), key=lambda item: item[0], reverse=True)
    if not ranked:
        return None

    def shared_paths(runs):
        sets = iter(runs.values())
        common = set(next(sets))
        for paths in sets:
            common.intersection_update(paths)
            if not common:
                return False
        return bool(common)

    count, leader, runs = ranked[0]
    second = ranked[1][0] if len(ranked) > 1 else 0
    if count < 2 or count < 2 * second or shared_paths(runs):
        return None
    budget = Fraction(str(min(delivery_latency.TARGETS)))
    if Fraction(str(times[leader])) > budget * count / len(all_runs):
        return None
    if not _whole_file(leader) or leader in git_paths or not _regular(wt, leader):
        return None
    if isinstance(waiting_on, dict) and (fix := waiting_on.get("fix")) is not None:
        if not isinstance(fix, dict):
            return None
        excused = fix.get("excused", ())
        if not isinstance(excused, (list, tuple)) or any(not isinstance(name, str) for name in excused):
            return None
    else:
        excused = ()
    if not (reviewed := reviewed_edits()):
        return None
    root = Path(wt).resolve(strict=True)
    blocked_paths = git_paths | reviewed.in_place | reviewed.unavailable
    blocked_labels = _files((*labels, *excused))

    @cache
    def resolved(path):
        try:
            return os.path.relpath(os.path.realpath(root / path), root)
        except (OSError, ValueError):
            return None

    def protected(target):
        # Literal Git paths can contain `::` or `#`, whereas test labels carry case/block suffixes.
        for path in blocked_paths:
            if path == target or resolved(path) == target:
                return False
        for name in blocked_labels:
            if os.path.normpath(land._file(name)) == target:
                return False
            while name:
                if resolved(name) == target:
                    return False
                name = name.rpartition("#")[0]
        return True

    if not protected(leader):
        return None

    def eligible(other):
        return (_whole_file(other) and other not in git_paths
                and _regular(wt, other) and protected(other))

    def runner_up():
        runner_up.omitted = None
        if len(ranked) < 2:
            return None
        next_count, other, next_runs = ranked[1]
        third = ranked[2][0] if len(ranked) > 2 else 0
        if next_count < 2 or next_count < 2 * third or shared_paths(next_runs):
            return None
        allowance = budget * len(runs.keys() | next_runs.keys()) / len(all_runs)
        if Fraction(str(times[leader])) + Fraction(str(times[other])) > allowance:
            runner_up.omitted = lambda: (other, allowance) if eligible(other) else None
            return None
        return [other] if eligible(other) else None

    runner_up.omitted = None
    return leader, runner_up


def _observed(read, *args):
    """What an optional observation finds, None where it fails: only a stop reaches the selection."""
    try:
        return read(*args)
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        return None


def _review(lp):
    """Capture the pending review before selection, if this round has one."""
    pending = lp.state["review_pending"]
    head_sha = pending["reviewed_commit"]["head_sha"]
    run_id, rnd, pending_rnd = lp.state["run_id"], lp.rnd, pending["round"]
    round_dir = os.fspath(lp.round_dir)
    if (not isinstance(head_sha, str) or not _HEX_SHA.fullmatch(head_sha)
            or not isinstance(run_id, str) or not run_id
            or type(rnd) is not int or rnd < 1
            or type(pending_rnd) is not int or pending_rnd != rnd
            or not isinstance(round_dir, str) or not round_dir):
        return
    return Path(round_dir) / f"selection-{head_sha}.json", run_id, rnd, head_sha


def _shadow_matcher(sources):
    stems = {word for path in sources
             for word in alike_tests.WORD.findall(Path(path).stem.encode("utf-8", "surrogateescape"))}
    # A test can discover a changed file by listing a directory without naming the file.
    directories = {part.encode("utf-8", "surrogateescape") for path in sources for part in Path(path).parts[:-1]}

    def matches(words, body):
        return (b"*." in body or not stems.isdisjoint(words)
                or bool(directories) and verification_patterns.quotes_any(body, directories))

    return matches


def _roster(proposals):
    seen, items = set(), []
    for name, reason, cost in proposals:
        if name not in seen:
            seen.add(name)
            items.append({"name": name, "reason": reason,
                          "estimated_seconds": _finite(cost, non_negative=True)})
    return items, seen


def _prepare_receipt(context, at, repository_id, line, items, seen, observe, shadow):
    from . import verification_selection

    _, run_id, rnd, head_sha = context
    payload = {
        "run_id": run_id, "round": rnd, "head_sha": head_sha, "decided_at": at,
        "repository_id": repository_id if isinstance(repository_id, str) and repository_id else None,
        "command_fingerprint": hashlib.sha256(line.encode()).hexdigest(),
        "budget_seconds": LONGEST, "tests": items,
    }

    def encode(fields, *, compact=True):
        text = json.dumps(fields, sort_keys=True, allow_nan=False, ensure_ascii=not compact,
                          separators=(",", ":") if compact else None)
        body = (text + "\n").encode("utf-8", "backslashreplace")
        return body if len(body) <= verification_selection.RECEIPT else None

    if not (roster := encode(payload)):
        return
    panels = {field: found for field, found in observe().items() if found}
    arguments = panels.pop("argument_matches", None)
    timed_second = panels.pop("timed_second_matches", None)
    assignments = panels.pop("assignment_matches", None)
    messages = panels.pop("message_matches", None)
    body = encode(payload | panels, compact=False)
    if not body and "solo_matches" in panels:
        added = not seen.isdisjoint(panels["solo_matches"])
        if added:
            body = encode(payload | panels)
            if not body and "second_matches" in panels:
                # The module rule still sees both failure matches as omitted readers.
                seen.difference_update(panels.pop("second_matches"))
                body = encode(payload | panels)
        if not body:
            seen.difference_update(panels.pop("solo_matches"))
            panels.pop("second_matches", None)
            body = encode(payload | panels, compact=added)
    if not body:
        panels.pop("second_matches", None)
        # Keep both observations for a selected module reader as long as they fit.
        if seen.isdisjoint(panels.get("module_matches", ())):
            panels.pop("module_matches", None)
        body = encode(payload | panels)
        if not body and "module_matches" in panels and len(panels) > 2:
            panels = {key: panels[key] for key in ("coedit_matches", "module_matches")}
            body = encode(payload | panels)
    if not body:
        panels, body = {}, roster
    # Append trials in priority order, keeping only those that fit.
    omissions = _observed(shadow, items) if shadow else None
    for key, value in (("shadow_omissions", omissions), ("argument_matches", arguments),
                       ("timed_second_matches", timed_second),
                       ("assignment_matches", assignments),
                       ("message_matches", messages)):
        if value is not None and (compact := _observed(encode, payload | panels | {key: value})):
            panels[key], body = value, compact
    return body, panels


def fits_receipt(context, repository_id, line, proposals, fields):
    """Can the writer keep every observation for any decision time and ranked omission set?"""
    def ranked(items):
        return [i for i, item in enumerate(items) if item["reason"] == "ranked"]

    # The longest finite JSON float and all ranked positions bound every retry.
    prepared = _observed(_prepare_receipt, context, -sys.float_info.max, repository_id, line,
                         *_roster(proposals), lambda: fields, ranked)
    if not prepared:
        return False
    _, kept = prepared
    return "shadow_omissions" in kept and all(key in kept for key, value in fields.items() if value)


def _publish(context, at, repository_id, line, proposals, observe, shadow):
    """Keep the first proposal unless a retry adds repair alerts missing from its receipt.
    Defer observations used only for reporting until a receipt is about to be written."""
    dest, _, _, head_sha = context
    items, seen = _roster(proposals)
    tmp = None
    try:
        if refresh := os.path.lexists(dest):
            alerts = [item for item in items if item["reason"] == "repair_batch_alert"]
            if not alerts:
                return
            previous = json.loads(config.read_regular(dest, verification_patterns.MAX_BYTES))
            if all(item in previous["tests"] for item in alerts):
                return
        prepared = _prepare_receipt(context, at, repository_id, line, items, seen, observe, shadow)
        if not prepared:
            return
        body, _ = prepared
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
                dir=dest.parent, prefix=f".selection-{head_sha}-", suffix=".tmp",
                mode="wb", delete=False) as fh:
            tmp = fh.name
            fh.write(body)
        if refresh:
            os.replace(tmp, dest)
        else:
            os.link(tmp, dest)
    except (OSError, TypeError, ValueError, KeyError, RecursionError):
        return
    finally:
        if tmp is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def _ranked(times, likeness, files, reds, past):
    def timed(test):
        return test if test in times else test.partition("::")[0]

    stops = {}
    for test, ids in reds.items():
        if (name := timed(test)) in times:
            stops.setdefault(name, set()).update(ids)

    counts = Counter(f for _, _, paths, _ in past for f in paths & files)
    rare = alike_tests.rarity(len(past), counts)
    shares = {}
    for run, test, paths, named in past:
        if (name := timed(test)) in times and (common := paths & files):
            share = math.fsum(rare[f] for f in common) / math.sqrt(1 + len(paths)) / named
            by_run = shares.setdefault(name, {})
            by_run[run] = max(by_run.get(run, 0), share)
    caught = {name: sum(sorted(runs.values())[-3:]) for name, runs in shares.items()}

    # Owner, 25 Dec 2026: "the longer a user uses AK with a repositories, like the better
    # it gets, like the system should learn what test to run". This replaces most landings
    # stopped first (4 Dec 2026, "Keep as built"). Runners still declare no quick checks.
    scores = Counter()
    for part in (likeness, caught, {name: len(ids) for name, ids in stops.items()}):
        if peak := max(part.values(), default=0):
            for name, value in part.items():
                scores[name] += value / peak
    return sorted(scores, key=lambda n: (-scores[n] / (1 + times[n]), times[n], n))


def _short_suite(raw, times, *, changed=False):
    """Which timed conventional paths have a whole-file price, {} over budget, None if unknown."""
    from . import prompts

    if len(raw) <= verification_patterns.MAX_CHANGE_BYTES:
        try:
            prices = json.loads(raw, object_pairs_hook=landing_history._unique)
        except (ValueError, RecursionError):
            return None
        if not isinstance(prices, dict) or len(times) != len(prices):
            return None

    # Charge each label as the selector does, even when both a file and its cases have times.
    # A later record proves neither the original total nor which files had whole-file prices.
    remaining = Fraction(LONGEST)
    for cost in times.values():
        if not record.finite_number(cost):
            return None
        if not changed:
            remaining -= Fraction(str(cost))
            if remaining < 0:
                return {}
    if len(raw) > verification_patterns.MAX_CHANGE_BYTES or len(times) > verification_patterns.MAX_TESTS:
        return None
    names = {verification_patterns._DOT.sub("", name) for name in times}
    paths = {path for path in _files(names) if _whole_file(path) and prompts.test_named(path)}
    return {path: not changed and path in names for path in paths}


class _Chosen(list):
    """Keep fill for the deal into groups and the selector's timing evidence for delivery."""

    def __init__(self, names, fill, timed):
        super().__init__(names)
        self.fill = fill
        self.timed = timed


def chosen(lp):
    """(the target's `tests:` line, the tests of it the round runs), or None where the round has
    none to run or does not answer for this change: it answers for a task run and for the review
    of a seat's own PR (`own_pr`) with a checkout of its own (`worktrees.checkout_removable`),
    never for scratch or another's PR, and for a `--no-worktree` task run, which leaves out nothing
    on a target origin has none of.  For a file added or edited in place, a record's
    `./tests/a.py` is git's `tests/a.py`; for a renamed file, the record's name and git's old
    path are compared as text."""
    from . import deliver, gate, land, worktrees    # here, not at the top: they reach roundloop
    context = _observed(_review, lp)
    own = worktrees.checkout_removable(lp.state)
    if lp.scratch or (lp.state.get("review_pr") and not (lp.state.get("own_pr") and own)):
        return None
    # A receipt moved during a retry must not be rebuilt from partial observations.
    fresh = context is not None and _observed(os.path.lexists, context[0]) is False
    env = gitcall.base_env(lp.wt)
    line = gitcall.declared_suite(lp.wt, lp.upstream, ref=lp.state.get("target_sha"), env=env)
    repository_id, raw_times = suite_times.snapshot(lp.wt, env=env, ref=None) if line else (None, "")
    times = suite_times.read(raw_times)
    if not times:
        return None
    origins = suite_times.origins(lp.wt, lp.base_sha)
    decided_at = _now()
    # History knows a project by the name its writer records, none for a folder with no UTF-8
    # spelling: such a one reads no history, never the rows of another recorded without a name.
    repo, since = history._repo_name(history.run_repo(lp.state)), decided_at - WINDOW
    audit = (history.round_audit(repo, since, lp.state.get("run_id"))
             if repo is not None else ({}, []))
    reds, past = audit
    audit_complete = getattr(audit, "complete", True)
    # A run in the repository itself may aim at a branch origin has none of, which the line holds
    # red on nothing: it holds a target red only by a tree origin has.  `show-ref --verify` reads
    # that exact ref, never a tag however named; a git that stopped raises all the same.
    commit = lp.state.get("target_sha") or gitcall.git(
        lp.wt, "show-ref", "--verify", "--hash", f"refs/remotes/{lp.upstream}", check=own, env=env)
    tree = commit and gitcall.git(lp.wt, "rev-parse", f"{commit}^{{tree}}", env=env)
    red = ()
    if tree:
        url = gitcall.git(lp.wt, "remote", "get-url", "origin", check=False, env=env) or str(lp.state["repo"])
        red = land.red_tests(deliver.merge_lock_path(url, lp.upstream), tree)
    red_files = _files(red)
    held = red_files.union(red)
    # Owner, 6 Dec 2026, asked whether the quick set should still run an edited test file the
    # target is red on now: "Leave it out".  No round can fix what the target already fails; the
    # change's own edits to it are checked by the whole suite.
    # Names are compared as the two records spell them: a red the line names otherwise than the
    # time record does (a `#` block of the file, `tests/a.sh` for `./tests/a.sh`) holds nothing
    # here and counts toward no stopper below.  Two builds that matched other spellings failed
    # review, on 4 and 7 Dec 2026, each fix opening another case (a `#` in a file's name, `..`,
    # links), and no project's records held such a name.  Owner, 8 Dec 2026, asked whether to
    # stop there: "Stop here".  ak's own records hold one since its `tests/smoke.sh` got a time
    # (9 Dec 2026, #4822): its blocks are red as `tests/smoke.sh#N`, which in the 14 days before
    # stopped 2 of 376 runs at landing and never held the target red.  A build that counted a
    # block for its timed script failed five review rounds on 10 Dec 2026, each on telling a
    # block from a file with a `#` in its name.  Owner, 11 Dec 2026, asked whether to stop there
    # for blocks among the stoppers too: "Stop here"; the whole suite at landing caught both.
    # A renamed file's old path is matched as git spells it, not normalized, for the same reason:
    # other spellings (`./`, `//`, `..`, links) left unhanded (owner's "Stop here").
    timed = _files(times)
    same = {new for new, old in origins.items() if old in (None, new)}
    renamed = {new: old for new, old in origins.items() if old not in (None, new)}
    moved = set(renamed.values())
    edited_in_place = {file for file in timed - held if os.path.normpath(file) in same}
    renamed_tests = {new for new, old in renamed.items() if old in timed}
    edited_renamed = {new for new in renamed_tests if renamed[new] not in held}
    head = context[-1] if context else "HEAD"
    edited_in_place.update(_observed(_new_tests, lp, head, timed, held, env) or ())
    remaining = Decimal(LONGEST)
    tests = sorted(filter(suite_times.runner_path, edited_in_place | edited_renamed))
    edited_tests = tuple(tests)
    proposals = [(name, "edited", None if name in edited_renamed else times.get(name))
                 for name in tests]

    changed = alike_tests.changed_files(lp.wt, lp.base_sha, env=env)
    files = changed or set()
    at = _finite(decided_at) if context else None
    sharded = at is not None and gate.names_shard(line)

    @cache
    def trees():
        # The target supplied the candidates. Compare their contents in the round's own commits.
        before = _observed(verification_history.root, lp.wt, lp.base_sha)
        return before, before and _observed(verification_history.root, lp.wt, context[-1])

    def path_of(name):
        return os.path.normpath(land._file(name))

    @cache
    def priced():
        return set(map(path_of, times))

    @cache
    def reviewed_edits():
        before, after = trees()
        # HEAD may already have reverted a reviewed edit.
        if after:
            return _observed(verification_coedit.edits, lp.wt, before, after)

    @cache
    def module_prices():
        # A # can also be part of the actual filename.
        return priced().union(map(os.path.normpath, timed))

    # Only a repair alert can refresh an existing receipt.
    observing = sharded and (fresh or lp.state.get("waiting_on"))
    select_reader = sharded and files and any(
        origins.get(path := os.path.normpath(name)) == path and record.finite_number(cost) and cost > 0
        for name, _, cost in proposals)
    readers = set() if observing and audit_complete else None
    winners, seen_peers, deferred = {}, None, None

    def scan_matchers():
        if len(times) > verification_patterns.MAX_TESTS or not (reviewed := reviewed_edits()):
            return None, None, {}
        before, after = trees()
        timed_paths = module_prices()

        @cache
        def read_edits():
            return _observed(verification_patterns._edit_blobs, lp.wt, before, after, reviewed.edited, timed_paths)

        scorers = {}
        if score := _observed(verification_patterns.argument_matcher,
                              lp.wt, before, after, reviewed.edited, timed_paths, read_edits):
            scorers["argument"] = score
        if all(_whole_file(name) and path_of(name) == name for name in times):
            if score := _observed(verification_patterns.message_matcher,
                                  lp.wt, before, after, reviewed.edited, timed_paths, read_edits):
                scorers["message"] = score
            elif score := _observed(verification_patterns.expanded_message_matcher, read_edits, timed_paths):
                scorers["expanded"] = score
        if not scorers:
            return None, None, {}
        peers = times.keys() - reviewed.in_place - reviewed.unavailable
        return dict.fromkeys(filter(_whole_file, peers)), verification_patterns._empty_tree(before).name, scorers

    def scan(sources, read, *, resume=False):
        nonlocal deferred, seen_peers
        if not sources and not resume:
            deferred = read
            return
        if resume:
            deferred = None
        matches = _observed(_shadow_matcher, sources) if readers is not None and sources else None
        seen, algorithm, scorers = _observed(scan_matchers) or (None, None, {})
        if not scorers and not sources:
            return
        tallies = {kind: Counter() for kind in scorers}

        def digest(path, body):
            seen[path] = _blob_id(algorithm, body)
            return True

        def note(path, words, body):
            nonlocal readers, seen
            if seen is not None and path in seen:
                if _observed(digest, path, body) is None:
                    seen = None
                    scorers.clear()
                else:
                    for kind, scorer in list(scorers.items()):
                        if kind == "argument" and words is None:
                            continue
                        if (points := _observed(scorer, body)) is None:
                            del scorers[kind]
                        elif points:
                            tallies[kind][path] = points
            if readers is None or not sources or words is None:
                return
            match = matches and _observed(matches, words, body)
            if match is None:
                readers = None
            elif match:
                readers.add(path)

        result = read(note)
        if result is not None and seen is not None:
            seen_peers = seen
            for kind in scorers:
                best = tallies[kind].most_common(2)
                if len(best) == 1 or (len(best) == 2 and best[0][1] > best[1][1]):
                    winners[kind] = best[0][0]
        return result

    likeness = alike_tests.scores(lp.wt, lp.base_sha, times, files, renamed_tests, env=env,
                                  scan=scan if observing or select_reader else None)
    taken = {}

    def take(names, reason="ranked"):
        nonlocal remaining
        for name in names:
            file = name.partition("::")[0]
            cost = Decimal(str(times[name]))
            # A compatibility symlink can leave a renamed file's old path on disk.
            if (cost <= remaining and name not in held and renamed.get(file) not in held
                    and file not in tests and file not in moved and suite_times.runner_path(name)
                    and os.path.isfile(os.path.join(lp.wt, file))):
                taken[name] = reason
                remaining -= cost

    # Keep exact fits and even the smallest fractional second spent before a long test.
    ranked = _ranked(times, likeness, files, reds, past)
    extra = []
    with localcontext(prec=650):
        take(ranked)
        if (changed is not None and lp.state.get("waiting_on") and gate.names_shard(line)
                and len(times) <= verification_patterns.MAX_TESTS):
            try:
                root = Path(lp.wt).resolve(strict=True)
                covered_paths = {os.path.relpath((root / name).resolve(strict=True), root)
                                 for name in _files(taken)}
                extra = _repair_alerts(lp, line, decided_at, times, held | covered_paths, remaining,
                                       changed=files)
            except (gitcall.Stopped, record.StopRequested):
                raise
            except Exception:
                pass
            take(extra, "repair_batch_alert")
        # A whole file can replace a scored part. It still owes proof the part ran.
        required = taken.keys() | _files(taken)
        take(sorted(set(times).difference(ranked, extra), key=lambda n: (times[n], n)))
    fill = taken.keys() - required

    def add(name, reason):
        tests.append(name)
        proposals.append((name, reason, times[name]))

    for name, reason in taken.items():
        if "::" not in name or name.partition("::")[0] not in taken:
            add(name, "fill" if name in fill else reason)
    if at is not None:
        excluded = held | moved | origins.keys() | set(tests) | _files(taken)

        def timed_edits(paths):
            return [name for name in paths if name not in held and record.finite_number(times.get(name))
                    and landing_history._label(name)]

        edited = timed_edits(name for name, old in origins.items() if old == name)

        # A retry needs fresh evidence even when the first proposal is already on disk.
        @cache
        def patterns():
            found = _observed(verification_patterns.matches,
                              lp.wt, tree, times, origins.keys(), held | moved) or {}
            references = found.get("references")

            def removed():
                if not references or not edited:
                    return
                readers = [name for name in references if name not in excluded and landing_history._label(name)]
                if not readers:
                    return
                before, after = trees()
                if after:
                    return verification_patterns.removed_references(lp.wt, before, after, edited, readers)

            return {"pattern_matches": found.get("patterns"), "reference_matches": references,
                    "removed_reference_matches": _observed(removed),
                    "basename_matches": found.get("basenames")}

        @cache
        def call_readers():
            readers = {}
            for name in patterns()["reference_matches"] or ():
                path = path_of(name)
                if landing_history._label(path):
                    readers.setdefault(path, name)
            return readers

        @cache
        def calls():
            if len(call_readers()) < 2 or not (reviewed := reviewed_edits()) or not reviewed.content:
                return
            readers = call_readers()
            # Already chosen readers still contribute calls and can tie the winner.
            peers = [path for path in readers if path not in reviewed.unavailable]
            found = _observed(verification_patterns.call_references,
                              lp.wt, *trees(), reviewed.content, priced(), peers)
            if found and len(found) == 1 and found[0] not in map(path_of, excluded):
                return [readers[found[0]]]

        @cache
        def path_matches():
            return _observed(_path_matches, times, origins.keys(), excluded)

        @cache
        def coedits():
            return _observed(verification_coedit.matches, lp.wt, lp.base_sha, times, files, excluded)

        @cache
        def modules():
            readers = {}
            for name in coedits() or ():
                if isinstance(name, str) and len(name) <= 4096:
                    path = verification_patterns._DOT.sub("", name)
                    if landing_history._label(path):
                        readers.setdefault(path, name)
            if not readers or not (reviewed := reviewed_edits()) or not reviewed.edited:
                return
            peers = [path for path in readers if path not in reviewed.in_place and path not in reviewed.unavailable]
            if not peers:
                return
            found = _observed(verification_patterns.module_references, lp.wt, *trees(),
                              reviewed.edited, module_prices().intersection(reviewed.edited), peers)
            if found and len(found) == 1:
                return [readers[found[0]]]

        def excused():
            wait = lp.state.get("waiting_on") or {}
            return (wait.get("fix") or {}).get("excused", [])

        def covered():
            # Each # might start a smoke block or belong to a path linking to the reader.
            for other in _files((*tests, *red, *excused())):
                while other:
                    yield other
                    other = other.rpartition("#")[0]

        def additional():
            def shortest(names):
                return min((times[name] for name in names if times[name] > 0), default=0)

            cap = min(LONGEST, shortest(edited))
            if not cap:
                return
            eligible = {name for name, cost in times.items()
                        if name not in excluded and 0 < cost <= cap and _whole_file(name)}
            if not eligible:
                return
            root = Path(lp.wt).resolve(strict=True)

            @cache
            def resolved(name):
                return os.path.relpath(os.path.realpath(root / name), root)

            eligible.difference_update(map(resolved, covered()))

            @cache
            def regular(name):
                return _regular(lp.wt, name)

            def candidates(names):
                return {name for name in names or () if name in eligible and regular(name)}

            if not any(map(regular, eligible)):
                return
            found = patterns()
            matches = found["removed_reference_matches"]
            if matches and len(matches) == 1 and matches[0] in candidates(found["reference_matches"]):
                return matches[0], "removed_reference"

            # A later checkout can revert the review's shortest edit. Both limits must hold.
            if not (reviewed := reviewed_edits()):
                return
            limit = shortest(timed_edits(reviewed.in_place))
            eligible.difference_update(reviewed.in_place, reviewed.unavailable)
            eligible = {name for name in eligible if times[name] <= limit}
            readers = candidates(call_readers().values())
            if readers and (matches := calls()) and matches[0] in readers:
                return matches[0], "call_reference"

            # Only walk history for a possible winner. All its peers still count towards a tie.
            eligible.difference_update(files, map(path_of, excluded))
            if not eligible:
                return
            spellings = verification_patterns._spellings(reviewed.edited)
            if module_prices().issuperset(spellings.values()):
                return
            eligible.difference_update(map(resolved, excluded))
            if not any(times[name] <= min(delivery_latency.TARGETS) and regular(name) for name in eligible):
                return
            readers = candidates(coedits())
            if readers and (matches := modules()) and matches[0] in readers:
                return matches[0], "module_reference"

        @cache
        def solo():
            # A retry may first need this panel for receipt fit, after later readers were added.
            selected = tests[:solo_count]
            return _observed(_solo_matches, lp.wt, past, times, _files(selected), (*selected, *red),
                             None if changed is None else moved | origins.keys() | changed,
                             lp.state.get("waiting_on"), reviewed_edits)

        second = omitted = None
        solo_count = None
        if sharded:
            if choice := _observed(additional):
                add(*choice)
                excluded.add(choice[0])
                solo_count = len(tests)
            elif matches := solo():
                # All panels describe the omissions before these additions.
                add(matches[0], "solo_failure")
                try:
                    second = matches[1]()
                except (gitcall.Stopped, record.StopRequested):
                    raise
                except Exception:
                    pass
                else:
                    if second:
                        add(second[0], "second_failure")
                    elif callable(check := getattr(matches[1], "omitted", None)):
                        omitted = matches[0], check

        @cache
        def timed_candidate():
            if omitted and (candidate := _observed(omitted[1])):
                return omitted[0], *candidate

        @cache
        def timed_second_offer():
            if not (candidate := timed_candidate()):
                return
            from . import verification_selection
            leader, other, allowance = candidate
            return _observed(
                verification_selection.timed_second,
                lp.wt, repo, repository_id, line, since, at, context[1], lp.state.get("change"),
                trees()[1], leader, other, Fraction(str(times[leader])), allowance)

        @cache
        def verified_peers():
            return _observed(verification_patterns.verified_reader, lp.wt, trees()[1], seen_peers)

        def is_verified(path):
            verified = verified_peers()
            return verified is True or (isinstance(verified, frozenset) and path in verified)

        def argument_match():
            if deferred:
                scan(None, deferred, resume=True)
            if not (path := winners.get("argument")):
                return
            target = os.path.realpath(os.path.join(lp.wt, path))
            if (0 < times[path] <= min(delivery_latency.TARGETS) and path not in map(path_of, (*tests, *held))
                    and all(os.path.realpath(os.path.join(lp.wt, other)) != target for other in covered())
                    and is_verified(path)):
                return path, seen_peers[path]

        def file_stats(*pairs):
            algorithm = verification_patterns._empty_tree(trees()[1]).name
            stats = {}
            for path, blob in pairs:
                if not isinstance(blob, str) or not suite_times.runner_path(path) or not _regular(lp.wt, path):
                    return None
                with config.open_regular(Path(lp.wt) / path, nofollow=True) as file:
                    st = os.fstat(file.fileno())
                    if st.st_size > verification_patterns.MAX_BYTES:
                        return None
                    body = file.read(st.st_size + 1)
                if len(body) != st.st_size or _blob_id(algorithm, body) != blob:
                    return None
                stats[path] = st
            return stats

        def head_matches():
            return gitcall.git(lp.wt, "show-ref", "--verify", "--hash", "HEAD", env=env) == context[-1]

        @cache
        def argument_offer():
            return _observed(argument_match)

        if select_reader and (offer := argument_offer()) and _observed(lambda: bool(file_stats(offer)) and head_matches()):
            # Both trials measure omissions before this reader counts as covered.
            if observing:
                solo()
            add(offer[0], "argument_reader")

        def distinct(path, target_stat=None, other_paths=()):
            if not (0 < times[path] <= min(delivery_latency.TARGETS)) or path in map(path_of, (*tests, *held)):
                return False
            target_path = os.path.join(lp.wt, path)
            target, target_stat = os.path.realpath(target_path), target_stat or os.stat(target_path)
            for other in dict.fromkeys((*edited_tests, *covered(), *other_paths)):
                other_path = os.path.join(lp.wt, other)
                if os.path.realpath(other_path) == target:
                    return False
                try:
                    if os.path.samestat(target_stat, os.stat(other_path)):
                        return False
                except OSError as exc:
                    if exc.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG):
                        raise
            return True

        def timed_second_choice():
            if not (candidate := timed_candidate()):
                return
            leader, other, _ = candidate
            if not distinct(other):
                return
            found = timed_second_offer()
            blobs = getattr(found, "blobs", None)
            if not (found and list(found) == [other] and isinstance(blobs, dict) and blobs.keys() == {leader, other}):
                return
            # Measure argument_matches before final validation and before this addition counts as covered.
            if observing:
                argument_offer()
            if (stats := file_stats((leader, blobs[leader]), (other, blobs[other]))) and distinct(other, stats[other]) and head_matches():
                return other

        if choice := _observed(timed_second_choice):
            add(choice, "timed_second_failure")

        def assignment_match():
            if not sharded:
                return
            cap, taken_paths = min(delivery_latency.TARGETS), set(map(path_of, (*tests, *held)))
            if not any(0 < cost <= cap and name not in taken_paths and _whole_file(name)
                       for name, cost in times.items()):
                return
            if not (reviewed := reviewed_edits()) or not (changed_tests := timed_edits(reviewed.content)):
                return
            if (not verification_patterns._has_assignment_change(lp.wt, *trees(), changed_tests)
                    or not (matches := patterns()["pattern_matches"])):
                return
            readers = list(dict.fromkeys(
                path for name in matches
                if isinstance(name, str) and len(name) <= 4096
                and landing_history._label(path := verification_patterns._DOT.sub("", name))))
            eligible = {path for path in readers
                        if path in times and 0 < times[path] <= cap
                        and path not in taken_paths and _whole_file(path)}
            peers = [path for path in readers
                     if path not in reviewed.in_place and path not in reviewed.unavailable]
            if not eligible or eligible.isdisjoint(peers):
                return
            found = verification_patterns.assignment_references(lp.wt, *trees(), changed_tests, peers)
            if found and len(found) == 1 and found[0] in eligible:
                return found

        @cache
        def inputs_match():
            # A local replacement can change which tests are held, added or renamed.
            target_tree = trees()[0] if commit == lp.base_sha else _observed(verification_history.root, lp.wt, commit)
            diff = _observed(verification_patterns._origins_diff, lp.wt, *trees())
            return target_tree == tree and diff is not None and suite_times._parse_origins(diff) == origins

        assignment_result = None

        def assignment_choice():
            nonlocal assignment_result
            assignment_result = ()
            if not (found := assignment_match()):
                return
            winner, body = found[0], getattr(found, "body", None)
            assignment_result = (winner,)
            if not isinstance(body, bytes):
                return
            if not inputs_match():
                return
            # Measure solo_matches before final validation and before this addition counts as covered.
            if observing:
                solo()
            blob = _blob_id(verification_patterns._empty_tree(trees()[1]).name, body)
            if stats := _observed(file_stats, (winner, blob)):
                ok = bool(_observed(distinct, winner, stats[winner]))
                assignment_result = [winner] if ok else ()
                if ok and _observed(head_matches):
                    return winner

        if select_reader and (choice := _observed(assignment_choice)):
            add(choice, "assignment_reader")

        def assignments():
            if isinstance(assignment_result, list):
                return assignment_result
            found = assignment_match() if assignment_result is None else assignment_result
            return [found[0]] if found and _regular(lp.wt, found[0]) and distinct(found[0]) else None

        def message_match(kind):
            if deferred:
                scan(None, deferred, resume=True)
            if ((path := winners.get(kind)) and _regular(lp.wt, path)
                    and distinct(path) and is_verified(path)):
                return path, seen_peers[path]

        @cache
        def message_offer():
            return _observed(message_match, "message")

        @cache
        def observe():
            found = solo()
            return {
                **patterns(),
                "call_matches": _observed(calls),
                "path_matches": path_matches(),
                "reintroduced_matches": _observed(verification_coedit.reintroduced,
                                                  lp.wt, lp.base_sha, context[-1], times, excluded),
                "coedit_matches": coedits(),
                "module_matches": _observed(modules),
                "solo_matches": [found[0]] if found else None,
                "second_matches": second,
                "timed_second_matches": [found[0]] if (found := timed_second_offer()) else None,
                "argument_matches": [offer[0]] if (offer := argument_offer()) else None,
                "assignment_matches": _observed(assignments),
                "message_matches": [offer[0]] if (offer := message_offer()) else None}

        def shadow():
            seen_names, rows = set(), []
            for name, reason, cost in proposals:
                if name in seen_names:
                    continue
                i = len(seen_names)
                seen_names.add(name)
                if (reason == "ranked" and (est := _finite(cost, non_negative=True))
                        and (score := _finite(likeness.get(name), non_negative=True))):
                    rows.append((i, name, est, score))
            if not rows:
                return []
            # No observed score lies between the middle two. Avoid rounding their midpoint.
            threshold = median_high(score for _, _, _, score in rows)
            protected = set(map(path_of, reds))
            protected.update(path_of(test) for _, test, _, _ in past)
            protected.update(readers)
            candidates = []
            with localcontext(prec=650):
                remaining = Decimal(str(min(delivery_latency.TARGETS)))
                for i, name, cost, score in rows:
                    if remaining <= 0 and score < threshold and name not in protected and _whole_file(name):
                        candidates.append((i, name))
                    remaining -= Decimal(str(cost))
            if not candidates:
                return []
            if (recent := history.recent_test_reds(repo, since, at, context[1])) is None:
                return None
            protected.update(map(path_of, recent))
            return [i for i, name in candidates if name not in protected]

        @cache
        def shadow_omissions():
            return _observed(shadow)

        publish = fresh or any(reason == "repair_batch_alert" for _, reason, _ in proposals)

        def final_choice(path, blob, reason, *, executable=None, other_paths=()):
            # Finish any receipt observations that _publish may run before validating and adding this reader.
            if publish:
                observe()
                if readers is not None:
                    shadow_omissions()
            if stats := file_stats((path, blob)):
                st = stats[path]
                if (st.st_nlink == 1 and (executable is None or executable == bool(st.st_mode & stat.S_IXUSR))
                        and distinct(path, st, other_paths) and head_matches()):
                    return path, reason

        @cache
        def unused():
            if not isinstance(excused(), (list, tuple)) or isinstance(red, (str, bytes)):
                return frozenset()
            skip, cap = excluded | files | set(map(os.path.normpath, covered())), min(delivery_latency.TARGETS)
            return frozenset(name for name, cost in times.items()
                             if name not in skip and 0 < cost <= cap and _whole_file(name))

        def reviewed_choice(path, reason):
            # Replacements can change any panel's inputs, including deletions absent from origins.
            reviewed = reviewed_edits()
            if not reviewed or files != reviewed.in_place | reviewed.unavailable or not inputs_match():
                return
            if entry := verification_patterns.text_file(lp.wt, trees()[1], path):
                blob, executable = entry
                proposed = [*proposals, (path, reason, times[path])]
                if fits_receipt(context, repository_id, line, proposed, observe()):
                    return final_choice(path, blob, reason, executable=executable, other_paths=files)

        def last_choice():
            if offer := message_offer():
                return final_choice(*offer, "message_reader")
            # Avoid both panels on retries with no possible unused match.
            query = _path_query(origins)
            if not query or all(query.isdisjoint(_terms_of(name)) for name in unused()):
                return
            if not (paths := path_matches()):
                return
            common = {row["name"] for row in paths}.intersection(coedits() or ())
            if len(common) != 1:
                return
            path, = common
            if path in unused():
                return reviewed_choice(path, "path_coedit")

        def method_choice():
            if not (reviewed := reviewed_edits()):
                return
            sources = timed_edits(path for path in reviewed.content if path.endswith(".py"))
            importers = {name for name in unused() if name.endswith(".py")}
            # Avoid the panel on retries with no possible match, then any file it does not name.
            if (not sources or not importers
                    or not (importers := importers.intersection(patterns()["reference_matches"] or ()))):
                return
            if found := verification_patterns.method_references(lp.wt, *trees(), sources, list(importers)):
                source, users = found
                path = min(users, key=lambda name: (times[name], name))
                if times[path] <= times[source]:
                    return reviewed_choice(path, "method_reader")

        def expanded_choice():
            if not (offer := message_match("expanded")):
                return
            # Recording this earlier could cost a path or method reader its receipt space.
            if publish:
                observe()["message_matches"] = [offer[0]]
            if select_reader:
                return final_choice(*offer, "message_reader")

        choice = select_reader and (_observed(last_choice) or _observed(method_choice))
        if not choice and (select_reader or (observing and publish)):
            choice = _observed(expanded_choice)
        if choice:
            add(*choice)

        if publish:
            _publish(context, at, repository_id, line, proposals, observe,
                     (lambda _items: shadow_omissions()) if readers is not None else None)
    return (line, _Chosen(tests, fill, _observed(_short_suite, raw_times, times))) if tests else None
