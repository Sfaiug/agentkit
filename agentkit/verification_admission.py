"""Identify a measured suite cost, without implying coverage or predicting a future cost."""

from fractions import Fraction
import hashlib
import json
import math
import os

from . import config, gitcall


def source(repo, command, seconds, cpus):
    """Bind the exact command and measurements to the Git store shared by linked worktrees.

    Separate stores can share the parent used for the gate's cost record. A move changes
    the path, and a replacement at that path changes the device or inode.
    """
    if not repo or type(command) is not str or not command:
        return None
    if not all(type(v) in (int, float) and 0 < v < math.inf for v in (seconds, cpus)):
        return None
    try:
        # Use the decimal written to JSON, so 2 and 2.0 agree without rounding large integers.
        exact = [str(Fraction(str(v))) for v in (seconds, cpus)]
        store = gitcall.common_dir(repo, env=gitcall._checkout_env(repo)).resolve(strict=True)
        found = store.stat()
    except gitcall.Stopped:
        raise
    except (config.Error, OSError, TypeError, ValueError):
        return None
    bound = [os.fsencode(store).hex(), found.st_dev, found.st_ino, command, *exact]
    return hashlib.sha256(json.dumps(bound).encode()).hexdigest()
