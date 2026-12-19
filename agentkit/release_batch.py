"""The still-delivering part of a verified default-branch batch, recognized from snapshots.

`land.note` keeps a fresh passing batch's members and trees, in tested stack order, on its tested
tree's entry: `prefix` takes that order as recorded, never groups rebuilt from merge times.  It
waits, gates, reads and releases nothing itself, and its hint is never approval or test credit.
"""

import re

from . import land, record

_ID = re.compile(r"(?!0+\Z)(?:[0-9a-f]{40}|[0-9a-f]{64})")   # a full lowercase Git ID, not zero
_RUN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}")         # a run directory: one component
_FIELDS = ("at", "leader", "checks", "code", "tested")


def _id(value, width=None):
    return type(value) is str and bool(_ID.fullmatch(value)) and width in (None, len(value))


def _run(value):
    return type(value) is str and bool(_RUN.fullmatch(value))


def _time(value):
    return record.finite_number(value) and value > 0


def prefix(tree, line, now, trees, read):
    """(one-based position, total, original check time) of `tree` in a proper prefix of the
    distinct batch its tested tree's entry in `trees` recorded, every batch entry agreeing on
    that check, while the batch's last member, read once by `read(name)` (a record or None),
    still waits in `line` to deliver exactly that batch on top of what is ahead of it; or None."""
    if not _id(tree):
        return None
    width = len(tree)
    entry = trees.get(tree)
    tested = entry.get("tested") if isinstance(entry, dict) else None
    final = trees.get(tested) if _id(tested, width) else None
    delivery = final.get("delivery") if isinstance(final, dict) else None
    if not isinstance(delivery, dict):
        return None
    members, batch = delivery.get("members"), delivery.get("trees")
    if not (type(members) is list and type(batch) is list
            and all(map(_run, members)) and all(_id(each, width) for each in batch)
            and len(members) == len(set(members)) == len(batch) == len(set(batch))
            and tree in batch[:-1] and batch[-1] == tested):
        return None
    entries = [trees.get(each) for each in batch]
    at, leader, checks, code = (final.get(key) for key in _FIELDS[:4])
    # A conflicted leader checked the batch from outside it, so it need not be a member.  JSON
    # true equals 1, so each entry's own time must be a number.
    if not (all(isinstance(each, dict) and each.keys() >= set(_FIELDS)
                and [each[key] for key in _FIELDS] == [final[key] for key in _FIELDS]
                and _time(each["at"]) for each in entries)
            and not any("delivery" in each for each in entries[:-1])
            and _time(now) and 0 <= now - at < land.KEEP and _run(leader)
            and type(checks) is list and checks and all(
                type(command) is str and command.strip() and "\0" not in command
                for command in checks)
            and _id(code)):
        return None
    state = read(members[-1])
    wait = state.get("waiting_on") if isinstance(state, dict) else None
    after = wait.get("after") if isinstance(wait, dict) else None
    # Waiting is asked first, so `land.member` judges no process; a stopped run waits no more.
    if (isinstance(after, dict) and state.get("state") == "waiting" and land.member(state)
            and land.green_delivery(wait) and state.get("run_id") == members[-1]
            and wait["line"] == line and wait["land"] == tested == wait.get("tested", tested)
            and all(_run(name) and name != members[-1] and _id(each, width)
                    for name, each in after.items())
            and list(after.items())[1 - len(batch):] == list(zip(members, batch))[:-1]):
        return batch.index(tree) + 1, len(batch), at
    return None
