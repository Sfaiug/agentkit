"""Identify a measured suite cost, without implying coverage or predicting a future cost."""

from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path

from . import config, gitcall, retention


def _store(repo, env):
    # A pointer can change and change back during Git's checkout checks.
    pointer = retention.fingerprint(Path(env["GIT_DIR"]))
    own = gitcall.git_dir(repo, env=env).resolve(strict=True)
    directory = retention.fingerprint(own)
    shared = own / "commondir"
    link = retention.fingerprint(shared) if shared.exists() else None
    store = gitcall.common_dir(repo, env={**env, "GIT_DIR": str(own)}).resolve(strict=True)
    found = store.stat()
    return store, found.st_dev, found.st_ino, found.st_ctime_ns, pointer, directory, link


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
        # Compare the store on both sides of verification, including replacements at one path.
        clean = dict.fromkeys(k for k in gitcall.tool_env() if k.startswith("GIT_"))
        before = _store(repo, clean | gitcall._worktree_env(repo))
        if _store(repo, gitcall._checkout_env(repo)) != before:
            return None
    except gitcall.Stopped:
        raise
    except (config.Error, OSError, TypeError, ValueError):
        return None
    store, device, inode, *_ = before
    bound = [os.fsencode(store).hex(), device, inode, command, *exact]
    return hashlib.sha256(json.dumps(bound).encode()).hexdigest()
