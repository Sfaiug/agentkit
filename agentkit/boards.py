"""Stored board data still read by `spend` while token pricing remains, and effort ordering.

ak asks no board; `cached` reads whatever `state/boards.json` (or an older `state/matrix.json`)
already holds on disk, and `effort_rank` orders effort names weakest to strongest.
"""

import json

from . import config

BOARDS = ("artificialanalysis.ai", "arena.ai")
EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")


def effort_rank(effort):
    """Where an effort stands among the words ak knows, the highest last; a word ak does not
    know, or no effort, stands below them all."""
    return EFFORT_ORDER.index(effort) if effort in EFFORT_ORDER else -1


def cache_path():
    return config.STATE / "boards.json"


def cached():
    """`boards.json` as it is, or while there is none yet the boards as `state/matrix.json` held
    them beside the matrix until 20 Oct 2026; {} where the file is unreadable."""
    path = cache_path() if cache_path().exists() else config.STATE / "matrix.json"
    try:
        held = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return {board: held[board] for board in BOARDS if board in held}
