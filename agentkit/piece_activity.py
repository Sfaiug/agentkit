"""Separate a helper piece's admission notice from its test output over ssh.

Hidden here: the opt-in `run` argv that asks tools/helper/mac.sh to write a one-use notice
token once on stdout right before starting the container and merge all test output onto stderr,
the prefix separating that opt-in from an ordinary `run`'s unused image argument, and the
argument-length budget covering both forms (`arg_bytes`). Both forms reuse the single remote
script snapshot already built for the piece so a later script update cannot grow an already
budgeted command past MAX_ARG_STRLEN.
"""

import os
import secrets
import shlex

_PREFIX = "admit="
_TOKEN_BYTES = 8    # 16 hex chars: 64-bit one-use token, keeping observed argv <= ordinary argv
_BUDGET_SLOT = f"{_PREFIX}{'0' * (2 * _TOKEN_BYTES)}"


def _ordinary_slot(image):
    """Ensure an ordinary `run`'s unused image slot can never trigger the opt-in protocol."""
    text = str(image)
    return "_" + text[1:] if text.startswith(_PREFIX) else image


def _split_slot(line, slot, tail):
    """Split a `_line` command around its `$3` slot without rereading helper scripts from disk."""
    suffix = f" {shlex.join(map(str, tail))}" if tail else ""
    needle = f" {shlex.quote(str(slot))}{suffix}"
    if line.endswith(needle):
        return f"{line[:-len(needle)]} ", suffix
    try:
        words = shlex.split(line)
    except ValueError:
        return None, None
    if len(words) < 7 or words[4] != "run":
        return None, None
    return f"{shlex.join(words[:6])} ", (f" {shlex.join(words[7:])}" if words[7:] else "")


class Command(list):
    """A helper piece argv that works as a plain list and offers an opt-in `observed()` form."""

    def __init__(self, argv, head, suffix):
        super().__init__(argv)
        self._prefix = tuple(argv[:-1])
        self._head = head
        self._suffix = suffix

    def _with_slot(self, slot):
        if self._head is None:
            return list(self)
        return [*self._prefix, f"{self._head}{shlex.quote(slot)}{self._suffix}"]

    def observed(self):
        """Return `(argv, signal)` for merged-log callers that watch stdout for admission."""
        token = secrets.token_hex(_TOKEN_BYTES)
        return self._with_slot(f"{_PREFIX}{token}"), f"{token}\n".encode("ascii")


def piece(remote, image, tail):
    """Wrap `remote(slot)` so the ordinary argv works as before and `.observed()` opts in."""
    slot = _ordinary_slot(image)
    argv = remote(slot)
    head, suffix = (_split_slot(argv[-1], slot, tail)
                    if argv and isinstance(argv[-1], str) else (None, None))
    return Command(argv, head, suffix)


def arg_bytes(argv):
    """Longest ssh argument byte length for `argv`, including `.observed()` when supported."""
    size = len(os.fsencode(argv[-1]))
    if isinstance(argv, Command):
        size = max(size, len(os.fsencode(argv._with_slot(_BUDGET_SLOT)[-1])))
    return size
