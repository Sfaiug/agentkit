"""Separate a helper piece's admission notice from its test output over ssh.

Hidden here: the opt-in `run` argv that asks tools/helper/mac.sh to write a one-use notice
token once on stdout right before starting the container and merge all test output onto stderr,
the prefix separating that opt-in from an ordinary `run`'s unused image argument, and the
argument-length budget covering both forms (`arg_bytes`).
"""

import os
import secrets

_PREFIX = "admit="
_TOKEN_BYTES = 8    # 16 hex chars: 64-bit one-use token, keeping observed argv <= ordinary argv


def _ordinary_slot(image):
    """Ensure an ordinary `run`'s unused image slot can never trigger the opt-in protocol."""
    text = str(image)
    return "_" + text[1:] if text.startswith(_PREFIX) else image


class Command(list):
    """A helper piece argv that works as a plain list and offers an opt-in `observed()` form."""

    def __init__(self, argv, line):
        super().__init__(argv)
        self._prefix = tuple(argv[:-1])
        self._line = line

    def observed(self):
        """Return `(argv, signal)` for merged-log callers that watch stdout for admission."""
        token = secrets.token_hex(_TOKEN_BYTES)
        return [*self._prefix, self._line(f"{_PREFIX}{token}")], f"{token}\n".encode("ascii")


def piece(remote, line, image):
    """Wrap `remote(slot)` so the ordinary argv works as before and `.observed()` opts in."""
    return Command(remote(_ordinary_slot(image)), line)


def arg_bytes(argv):
    """Longest ssh argument byte length for `argv`, including `.observed()` when supported."""
    size = len(os.fsencode(argv[-1]))
    if isinstance(argv, Command):
        size = max(size, len(os.fsencode(argv.observed()[0][-1])))
    return size
