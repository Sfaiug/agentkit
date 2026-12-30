"""How the files a merged batch's chosen tests named overlap the files its own suite alerted on.

`compare` checks the files proposed by `round_tests` against the independent `behind` alert.
`compare_omissions` uses measured runs with a recorded trial to count the test seconds and
alert files a shorter review would leave out. Both read existing evidence on demand.
Naming a file cannot prove a test would catch a failure or whose change caused it.
A run without a proven proposal stays unknown, never a miss.
"""

from contextlib import closing, contextmanager
from fractions import Fraction
import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
import zlib

from . import (batch_replay, config, delivery_latency, gitcall, history, land, landing_history,
               local_objects, record, round_tests, suite_maintenance, suite_times,
               verification_history, verification_result)

# What `round_tests.chosen` observes beside its choice. A receipt leaves out one that named nothing
# or could not look, so a panel's count is what it named, never what it missed.
PANELS = ("path_matches", "pattern_matches", "reference_matches", "removed_reference_matches",
          "call_matches", "basename_matches", "coedit_matches", "reintroduced_matches", "module_matches",
          "solo_matches", "second_matches", "timed_second_matches", "argument_matches")
# Together at most 64 MiB of receipts. The first 61 averaged 45 KiB, the largest of 3,745 was 86.
MEMBERS = 256       # runs read: any more of a batch stay unknown
RECEIPT = 1 << 18   # bytes
CHECKS = 64         # rows of one head in one round: groups and retries made at most 25
PAIR_RUNS = 64      # newest eligible prior merges read for a nominated pair
PAIR_SAMPLES = 19   # distinct changes & trees needed so the max bounds the 5% tail (1/20)


def compare(decision_id, *, measured=False, member=None):
    """Counts for one `verification_result.tip_reference`, None without it.

    `members` were owed the check and `observed` of them have a proven receipt. `alerts` are the
    distinct nonflaky files alerted, `selected` those some observed `tests` named, and `extra` how
    many of the rest each panel named by itself. `choices` counts a file once per receipt naming
    it and `distinct` once in all. `outcome` and `clean` are the check's own, as a failure that
    names no test has no alerts either. With `measured`, observe only proposals whose exact
    tests reported passing times in one complete chosen execution. Panels remain proposals.

    With a member run ID, compare just its proposal with the same whole check's alerts.
    A later review may have named a test an earlier one missed. Return None for a nonmember
    and keep an unproven member visible with observed=0."""
    tip = verification_result.tip_reference(decision_id)
    if tip is None:
        return None
    if member is not None:
        if type(member) is not str or member not in tip["members"]:
            return None
        tip = {**tip, "members": [member]}
    observed = choices = 0
    named = {key: set() for key in ("tests", *PANELS)}
    for receipt, _, _ in _receipts(tip, measured):
        observed += 1
        choices += len(receipt["tests"])
        for key, files in receipt.items():
            named[key].update(files)
    alerts = _alerts(tip)
    rest = alerts - named["tests"]
    return dict(outcome=tip["outcome"], clean=tip["clean"], members=len(tip["members"]), observed=observed,
                alerts=len(alerts), selected=len(alerts) - len(rest),
                extra={key: len(rest & named[key]) for key in PANELS},
                choices=choices, distinct=len(named["tests"]))


def compare_omissions(decision_id):
    """Compare measured rosters with their recorded omissions. Seconds measure test work.
    A file is exposed if any member loses it, even when another member retains it."""
    tip = verification_result.tip_reference(decision_id)
    if tip is None:
        return None
    alerts = _alerts(tip)
    selected, retained, exposed = set(), set(), set()
    seconds, omitted = [], []
    observed = 0
    for files, saved, times in _receipts(tip, measured=True):
        positions = _omissions(saved)
        if positions is None:
            continue
        observed += 1
        tests = saved["tests"]
        seconds.extend(times.values())
        omitted.extend(times[tests[i]["name"]] for i in positions)
        before = alerts.intersection(files["tests"])
        after = before
        if before and positions:
            kept = [test for i, test in enumerate(tests) if i not in positions]
            after = before.intersection(_files(kept, True))
        selected.update(before)
        retained.update(after)
        exposed.update(before - after)
    try:
        return dict(outcome=tip["outcome"], clean=tip["clean"], members=len(tip["members"]), observed=observed,
                    labels=len(seconds), omitted=len(omitted), seconds=math.fsum(seconds),
                    omitted_seconds=math.fsum(omitted), alerts=len(alerts), selected=len(selected),
                    retained=len(retained), exposed=len(exposed))
    except OverflowError:
        # Individually valid groups can still be impossible to total across the batch.
        return None


def _alerts(tip):
    flaky = set(tip["flaky"])
    return {tip["files"].get(label, label) for label in tip["labels"] if label not in flaky}


def _omissions(saved):
    positions = saved.get("shadow_omissions")
    if type(positions) is not list:
        return None
    tests = saved["tests"]
    previous = -1
    for i in positions:
        if type(i) is not int or not previous < i < len(tests):
            return None
        test = tests[i]
        price = test.get("estimated_seconds")
        if (test.get("reason") != "ranked" or not record.finite_number(price) or price <= 0
                or not round_tests._whole_file(test["name"])):
            return None
        previous = i
    return set(positions)


@contextmanager
def _snapshot(steps=50_000):
    with closing(history._connect(readonly=True)) as db:
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, verification_result.TEXT)
        if steps:
            # Return true in C. SQLite swallows even KeyboardInterrupt in a Python callback.
            db.set_progress_handler(True.__bool__, steps)
        db.execute("PRAGMA busy_timeout=0")
        db.execute("BEGIN")
        yield db


class _Timed(list):
    """Carry the reviewed tree's verified pair blobs alongside the matched runner-up."""

    def __init__(self, names, blobs):
        super().__init__(names)
        self.blobs = blobs


def timed_second(wt, repo, repository_id, command, since, at, current_run, current_change,
                 current_tree, leader, other, leader_price, allowance):
    """Offer `other` when the latest 19 distinct measured merges of these file versions fit `allowance`."""
    if (not repo or not isinstance(repository_id, str) or not repository_id
            or not isinstance(command, str) or not command or not local_objects._oid(current_tree)
            or leader == other or not all(map(suite_maintenance._file, (leader, other)))
            or not batch_replay._in_order(since, at)):
        return None
    width = len(current_tree)
    digest = (hashlib.sha1 if width == 40 else hashlib.sha256)(b"tree 0\0")
    if current_tree == (empty := digest.hexdigest()):
        return None
    suite = _sha256(json.dumps([command], separators=(",", ":")))
    seen_changes = {c for c in (current_run, current_change) if isinstance(c, str) and c}
    candidates = []
    try:
        # Scanning older repo history before LIMIT can exceed 50k VM steps; keep the cap for _receipt.
        with _snapshot(steps=None) as db:
            rows = db.execute(
                "SELECT run_id, CASE WHEN typeof(change)='text' AND change<>'' THEN change ELSE run_id END "
                "FROM runs WHERE repo=? AND suite_repository_id=? AND final_state='pass' "
                "AND typeof(merge_observed_at) IN ('integer', 'real') AND merge_observed_at>=? AND merge_observed_at<? "
                "AND (finished_at IS NULL OR (typeof(finished_at) IN ('integer', 'real') AND finished_at<?)) "
                f"AND run_id IS NOT ? AND {delivery_latency.GIT_ID.format('merge_sha')} "
                "ORDER BY merge_observed_at DESC, run_id DESC LIMIT ?",
                (repo, repository_id, since, at, at, current_run, PAIR_RUNS)).fetchall()
            db.set_progress_handler(True.__bool__, 50_000)
            for run, change in rows:
                if (type(run) is not str or not run or run in (".", "..") or any(ch in run for ch in "/\\\0")
                        or type(change) is not str or not change or change in seen_changes
                        or not (got := _receipt(db, run, suite, at, measured=True))):
                    continue
                _, saved, times = got
                head = saved["head_sha"]
                a, b = times.get(leader), times.get(other)
                if (saved.get("repository_id") == repository_id and local_objects._oid(head, width)
                        and type(a) in (int, float) and type(b) in (int, float)
                        and 0 < a < math.inf and 0 < b < math.inf):
                    candidates.append((change, head, a, b))
    except (OSError, sqlite3.Error):
        return None
    if len({c for c, *_ in candidates}) < PAIR_SAMPLES:
        return None
    roots = verification_history.recorded(wt, width, [], [head for _, head, _, _ in candidates])
    other_trees = list(dict.fromkeys(
        t for _, head, _, _ in candidates if roots and (t := roots.get(head)) and t not in (current_tree, empty)))
    if len(other_trees) < PAIR_SAMPLES:
        return None
    try:
        with local_objects.reader(wt, digest.name) as (git, matches_format):
            def run_git(*args, **kw):
                try:
                    return git(*args, **kw)
                except subprocess.TimeoutExpired as exc:
                    raise gitcall.Stopped(f"reading test blobs stopped in {wt}") from exc
            blobs = (suite_maintenance._blobs(run_git, empty, [current_tree, *other_trees], [leader, other])
                     if matches_format() else None)
    except (gitcall.Stopped, record.StopRequested):
        raise
    except subprocess.TimeoutExpired as exc:
        raise gitcall.Stopped(f"reading test blobs stopped in {wt}") from exc
    except (config.Error, OSError, RuntimeError, ValueError):
        return None
    if not blobs or set(current_blobs := blobs.get(current_tree) or {}) != {leader, other}:
        return None
    seen_trees = {current_tree}
    leader_max = leader_price if isinstance(leader_price, Fraction) else Fraction(str(leader_price))
    other_max, count = Fraction(0), 0
    for change, head, a, b in candidates:
        tree = roots.get(head)
        if not tree or tree in seen_trees or change in seen_changes or blobs.get(tree) != current_blobs:
            continue
        seen_changes.add(change)
        seen_trees.add(tree)
        leader_max, other_max, count = max(leader_max, Fraction(str(a))), max(other_max, Fraction(str(b))), count + 1
        if count == PAIR_SAMPLES:
            break
    return _Timed([other], current_blobs) if count == PAIR_SAMPLES and leader_max + other_max <= allowance else None


def _receipts(tip, measured):
    suite = json.loads(tip["seal"])["commands"]
    try:
        with _snapshot() as db:
            for run in tip["members"][:MEMBERS]:
                if receipt := _receipt(db, run, suite, tip["started_at"], measured):
                    yield receipt
    except (OSError, sqlite3.Error):
        return


def _receipt(db, run, suite, began, measured):
    """File digests by key, the approved proposal and its times if measured, or None unless it was
    decided, written, approved and merged in that order before `began`, and a chosen check of
    `suite` on the same round and head started after it and ended before the merge."""
    try:
        # A PASS with no approval time could be the last one, so it sorts first and proves nothing.
        (merged, number, head, approved), *others = db.execute(
            "SELECT DISTINCT merge_observed_at, round, reviewed_head_sha, approved_at "
            "FROM runs JOIN reviews USING (run_id) WHERE run_id=? AND reviews.verdict='PASS' "
            "AND (approved_at>merge_observed_at) IS NOT 1 "
            "ORDER BY approved_at IS NOT NULL, approved_at DESC LIMIT 2", (run,)).fetchall()
        if any(at == approved for *_, at in others) or not landing_history._oid(head):
            return None
        path = config.RUNS / run / f"round-{number}" / f"selection-{head}.json"
        with config.open_regular(path, nofollow=True) as file:
            raw, written = file.read(RECEIPT + 1), os.fstat(file.fileno()).st_mtime
        if len(raw) > RECEIPT:
            return None
        saved = json.loads(raw, object_pairs_hook=landing_history._unique)
        if (type(saved["round"]) is not int
                or (saved["run_id"], saved["round"], saved["head_sha"]) != (run, number, head)
                or not batch_replay._in_order(0, saved["decided_at"], written, approved, merged, began)):
            return None

        def matches(command):
            return (_sha256(command) == saved["command_fingerprint"]
                    and _sha256(json.dumps([command], separators=(",", ":"))) == suite)

        chosen = ("FROM checks INDEXED BY checks_run_id WHERE run_id=? AND kind='chosen' "
                  "AND round=? AND tree=? ")
        times = None
        if measured:
            # Filtering on success or time here could hide a second attempt.
            rows = db.execute(
                "SELECT command, split_id, rerun, exit, narrow, requested_at, started_at, finished_at, "
                "selected_times " + chosen + "LIMIT ?", (run, number, head, CHECKS + 1))
            times = _measured(rows, saved["tests"], matches, written, merged)
            if not times:
                return None
        else:
            commands = db.execute(
                "SELECT command " + chosen + "AND started_at>=? AND started_at<=finished_at AND finished_at<=? "
                "LIMIT ?", (run, number, head, written, merged, CHECKS))
            if not any(matches(command) for command, in commands):
                return None
        files = {key: _files(saved[key] if key == "tests" else saved.get(key, []),
                             key in ("tests", "path_matches"),
                             limit=1 if key in ("solo_matches", "second_matches",
                                                "timed_second_matches", "argument_matches") else None)
                 for key in ("tests", *PANELS)}
        reasons = {item.get("reason") for item in saved["tests"] if type(item) is dict}
        if (files["second_matches"] or files["timed_second_matches"]) and "solo_failure" not in reasons:
            return None
        if files["timed_second_matches"] and (files["second_matches"] or "second_failure" in reasons):
            return None
        return files, saved, times
    except (gitcall.Stopped, record.StopRequested):
        raise
    # Whatever cannot be read as such a receipt leaves only this run unknown.
    except Exception:
        return None


def _sha256(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _measured(rows, tests, matches, written, merged):
    """Consume each proposed label exactly once, before folding cases into files."""
    times = dict.fromkeys(test["name"] for test in tests)
    if not times or len(times) != len(tests):
        return None
    splits = set()
    packed = expanded = RECEIPT
    for command, split, rerun, code, narrow, requested, started, finished, blob in rows:
        if (len(splits) == CHECKS or split in splits or not matches(command)
                or any(type(value) is not int or value != 0 for value in (code, narrow))
                or type(rerun) is not int or rerun not in (0, 1)
                or not batch_replay._in_order(written, requested, started, finished, merged)
                or type(blob) is not bytes or len(blob) > packed):
            return None
        splits.add(split)
        packed -= len(blob)
        group, size = _group_times(blob, expanded)
        expanded -= size
        for name, seconds in group.items():
            if name not in times or times[name] is not None:
                return None
            times[name] = seconds
    if None in times.values():
        return None
    count = len(splits)
    if count == 1 and rerun:
        return None
    if None in splits:
        return times if splits == {None} else None
    token = next(iter(splits)).partition(":")[0]
    if (re.fullmatch("[0-9a-f]{24}", token)
            and splits == {f"{token}:{k}/{count}" for k in range(1, count + 1)}):
        return times
    return None


def _group_times(blob, remaining):
    """Read one complete stream as written by history._selected_times, within the member's budget."""
    stream = zlib.decompressobj()
    raw = stream.decompress(blob, remaining + 1)
    if len(raw) > remaining or not stream.eof or stream.unused_data:
        raise ValueError("invalid or oversized stream")
    times = json.loads(raw.decode(), object_pairs_hook=landing_history._unique, parse_constant=int)
    if type(times) is not dict:
        raise ValueError("expected test times")
    for name, seconds in times.items():
        if (not re.fullmatch(r"[^\s\0\ufffd]+", name)
                or type(seconds) not in (int, float) or seconds < 0):
            raise ValueError("invalid test time")
    suite_times._positive_total(times.values())
    return times, len(raw)


def _files(items, objects, *, limit=None):
    """Digests of the files `items` name, each spelled as recorded and folded as an alert's is."""
    if type(items) is not list or (limit is not None and len(items) > limit):
        raise ValueError("not a list of names")

    def file(name):
        # Folding a case can hide the only sign of a damaged or oversized label.
        if "\ufffd" in name or name.splitlines() != [name]:
            raise ValueError("invalid test name")
        path = land._file(name)
        if path != name:
            landing_history._digests([name])
        return path

    return landing_history._digests(file(item["name"] if objects else item) for item in items)
