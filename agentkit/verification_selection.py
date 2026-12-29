"""How the files a merged batch's chosen tests named overlap the files its own suite alerted on.

`compare` sets the proposals `round_tests` kept beside each review against the independent alert
of the `behind` decision that owed those merges a check. Everything is read on demand from what
exists. Naming a file is a proposal: it says neither that a test ran, caught anything or made a
merge safe, nor whose change broke it. A run without a proven proposal stays unknown, never a miss.
"""

from contextlib import closing
import hashlib
import json
import os
import sqlite3

from . import batch_replay, config, history, land, landing_history, verification_result

# What `round_tests.chosen` observes beside its choice. A receipt leaves out one that named nothing
# or could not look, so a panel's count is what it named, never what it missed.
PANELS = ("path_matches", "pattern_matches", "reference_matches", "removed_reference_matches",
          "basename_matches", "coedit_matches")
# Together at most 64 MiB of receipts. The first 61 averaged 45 KiB, the largest of 3,745 was 86.
MEMBERS = 256       # runs read: any more of a batch stay unknown
RECEIPT = 1 << 18   # bytes
CHECKS = 64         # rows of one head in one round: groups and retries made at most 25


def compare(decision_id):
    """Counts for one `verification_result.tip_reference`, None without it.

    `members` were owed the check and `observed` of them have a proven receipt. `alerts` are the
    distinct nonflaky files alerted, `selected` those some observed `tests` named, and `extra` how
    many of the rest each panel named by itself. `choices` counts a file once per receipt naming
    it and `distinct` once in all. `outcome` and `clean` are the check's own, as a failure that
    names no test has no alerts either."""
    tip = verification_result.tip_reference(decision_id)
    if tip is None:
        return None
    observed = choices = 0
    named = {key: set() for key in ("tests", *PANELS)}
    for receipt in _receipts(tip):
        observed += 1
        choices += len(receipt["tests"])
        for key, files in receipt.items():
            named[key].update(files)
    flaky = set(tip["flaky"])
    alerts = {tip["files"].get(label, label) for label in tip["labels"] if label not in flaky}
    rest = alerts - named["tests"]
    return dict(outcome=tip["outcome"], clean=tip["clean"], members=len(tip["members"]), observed=observed,
                alerts=len(alerts), selected=len(alerts) - len(rest),
                extra={key: len(rest & named[key]) for key in PANELS},
                choices=choices, distinct=len(named["tests"]))


def _receipts(tip):
    suite = json.loads(tip["seal"])["commands"]
    try:
        with closing(history._connect(readonly=True)) as db:
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, verification_result.TEXT)
            # Return true in C. SQLite swallows even KeyboardInterrupt in a Python callback.
            db.set_progress_handler(True.__bool__, 50_000)
            db.execute("PRAGMA busy_timeout=0")
            db.execute("BEGIN")
            for run in tip["members"][:MEMBERS]:
                if receipt := _receipt(db, run, suite, tip["started_at"]):
                    yield receipt
    except (OSError, sqlite3.Error):
        return


def _receipt(db, run, suite, began):
    """The file digests `run`'s last approved proposal named, by key, or None unless it was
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
        # SQLite orders every number before any text, so these bounds also refuse a time that is none.
        commands = db.execute(
            "SELECT command FROM checks INDEXED BY checks_run_id WHERE run_id=? AND kind='chosen' "
            "AND round=? AND tree=? AND started_at>=? AND started_at<=finished_at AND finished_at<=? "
            "LIMIT ?", (run, number, head, written, merged, CHECKS))
        if not any(_sha256(command) == saved["command_fingerprint"]
                   and _sha256(json.dumps([command], separators=(",", ":"))) == suite
                   for command, in commands):
            return None
        return {key: _files(saved[key] if key == "tests" else saved.get(key, []),
                            key in ("tests", "path_matches")) for key in ("tests", *PANELS)}
    # Whatever cannot be read as such a receipt leaves only this run unknown.
    except Exception:
        return None


def _sha256(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _files(items, objects):
    """Digests of the files `items` name, each spelled as recorded and folded as an alert's is."""
    if type(items) is not list:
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
