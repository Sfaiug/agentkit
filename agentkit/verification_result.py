"""Whether supplied `checks` rows (`history.CHECKS_SCHEMA`) are exactly one whole split suite run.

It reads only the rows its caller hands it, so it describes that snapshot, never immutable
evidence: it proves a whole check only to a caller that supplies every row of one decision window.
"""

import hashlib
import json
import math
import re

PIECES = 1024       # a larger set is refused unread, so its caller abstains
TEXT = 1 << 16      # a longer command is refused unread
# One command, so no newline: a stored list holds one command a line.
_PIECE = re.compile(r"AK_SHARD=([0-9]+)/([0-9]+) ([^\n\0]+)")


def complete(rows, digest, began, ended):
    """(repository_id, split_id, N) where the list `rows` of tuples `(repository_id, split_id,
    command, exit, rerun, narrow, requested_at, started_at, finished_at)` is exactly the N >= 2
    pieces `AK_SHARD=k/N suite`, each k once, of one repository's one split: `digest` the
    lowercase SHA-256 of the JSON `[suite]`, each piece exited 0, neither rerun nor narrowed, and
    requested, started and finished in that order within began..ended.  None for anything else."""
    if not (type(rows) is list and 2 <= len(rows) <= PIECES and type(digest) is str
            and _moment(began) and _moment(ended)):
        return None
    wholes, shares = set(), set()
    for row in rows:
        if not (type(row) is tuple and len(row) == 9):
            return None
        repository, split, command, *codes, requested, started, finished = row
        piece = type(command) is str and len(command) <= TEXT and _PIECE.fullmatch(command)
        if not (piece and type(repository) is str and re.fullmatch("[0-9a-f]{12}", repository)
                and type(split) is str and re.fullmatch("[0-9a-f]{24}", split)
                and all(type(code) is int and code == 0 for code in codes)
                and all(map(_moment, (requested, started, finished)))
                and began <= requested <= started <= finished <= ended):
            return None
        share, count, suite = piece.groups()
        wholes.add((repository, split, count, suite))
        shares.add(share)
    (repository, split, count, suite), *others = wholes
    # Comparing with str(k) admits one spelling of each share and parses no number from text.
    if (others or count != str(len(rows)) or shares != {str(k) for k in range(1, len(rows) + 1)}
            or not suite.strip()      # a blank suite runs no command
            or hashlib.sha256(json.dumps([suite], separators=(",", ":")).encode()).hexdigest() != digest):
        return None
    return repository, split, len(rows)


def _moment(value):
    """Whether `value` is a positive time as SQLite gives one: an int, or a finite float."""
    return (type(value) is int or type(value) is float and math.isfinite(value)) and value > 0
