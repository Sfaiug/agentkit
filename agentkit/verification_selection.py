"""How the files a merged batch's chosen tests named overlap the files its own suite alerted on.

`compare` checks the files proposed by `round_tests` against the independent `behind` alert.
`compare_omissions` uses measured runs with a recorded trial to count the test seconds and
alert files a shorter review would leave out. Both read existing evidence on demand.
Naming a file cannot prove a test would catch a failure or whose change caused it.
A run without a proven proposal stays unknown, never a miss.
"""

from contextlib import closing
import hashlib
import json
import math
import os
import re
import sqlite3
import zlib

from . import (batch_replay, config, history, land, landing_history, record, round_tests, suite_times,
               verification_result)

# What `round_tests.chosen` observes beside its choice. A receipt leaves out one that named nothing
# or could not look, so a panel's count is what it named, never what it missed.
PANELS = ("path_matches", "pattern_matches", "reference_matches", "removed_reference_matches",
          "call_matches", "basename_matches", "coedit_matches", "reintroduced_matches", "module_matches",
          "solo_matches", "second_matches", "argument_matches")
# Together at most 64 MiB of receipts. The first 61 averaged 45 KiB, the largest of 3,745 was 86.
MEMBERS = 256       # runs read: any more of a batch stay unknown
RECEIPT = 1 << 18   # bytes
CHECKS = 64         # rows of one head in one round: groups and retries made at most 25


def compare(decision_id, *, measured=False):
    """Counts for one `verification_result.tip_reference`, None without it.

    `members` were owed the check and `observed` of them have a proven receipt. `alerts` are the
    distinct nonflaky files alerted, `selected` those some observed `tests` named, and `extra` how
    many of the rest each panel named by itself. `choices` counts a file once per receipt naming
    it and `distinct` once in all. `outcome` and `clean` are the check's own, as a failure that
    names no test has no alerts either. With `measured`, observe only proposals whose exact
    tests reported passing times in one complete chosen execution. Panels remain proposals."""
    tip = verification_result.tip_reference(decision_id)
    if tip is None:
        return None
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


def _receipts(tip, measured):
    suite = json.loads(tip["seal"])["commands"]
    try:
        with closing(history._connect(readonly=True)) as db:
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, verification_result.TEXT)
            # Return true in C. SQLite swallows even KeyboardInterrupt in a Python callback.
            db.set_progress_handler(True.__bool__, 50_000)
            db.execute("PRAGMA busy_timeout=0")
            db.execute("BEGIN")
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
                             limit=1 if key in ("solo_matches", "second_matches", "argument_matches") else None)
                 for key in ("tests", *PANELS)}
        if files["second_matches"] and not any(
                type(item) is dict and item.get("reason") == "solo_failure" for item in saved["tests"]):
            return None
        return files, saved, times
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
