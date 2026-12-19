"""Identify a measured suite cost, without implying coverage or predicting a future cost."""

from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path

from . import config, gitcall, verification_inputs


def source(repo, command, seconds, cpus):
    """Bind the exact command and measurements to the store shared by linked worktrees."""
    if not repo or type(command) is not str or not command:
        return None
    if not all(type(v) in (int, float) and 0 < v < math.inf for v in (seconds, cpus)):
        return None
    try:
        # Use the decimal written to JSON, so 2 and 2.0 agree without rounding large integers.
        exact = [str(Fraction(str(v))) for v in (seconds, cpus)]
        try:
            env = gitcall._checkout_env(repo)
        except gitcall.Stopped:
            raise
        except config.Error:
            env = gitcall._checkout_env(repo)    # HEAD may have advanced between its two reads
        own = gitcall.git_dir(repo, env=env).resolve(strict=True)
        store = gitcall.common_dir(repo, env=env).resolve(strict=True)
        # Only linked worktrees use GIT_COMMON_DIR. Setting it for a main checkout
        # would bypass core.worktree and could validate another store at this path.
        with verification_inputs._opened(store, verification_inputs._DIR, None) as fd:
            found = os.fstat(fd)
            key = "GIT_DIR" if own == store else "GIT_COMMON_DIR"
            held = {**env, key: f"/proc/{os.getpid()}/fd/{fd}"}
            gitcall._git_stdout(repo, "show-ref", "--verify", "--quiet", "HEAD", env=held)
            expected = b"\n".join(map(os.fsencode, (store, Path(repo).resolve(), own)))
            for view in (env, held):
                named = gitcall._git_stdout(repo, "rev-parse", "--path-format=absolute",
                                            "--git-common-dir", "--show-toplevel",
                                            "--absolute-git-dir", "--verify", "HEAD^{commit}", env=view)
                if named.removesuffix(b"\n").rpartition(b"\n")[0] != expected:
                    return None
    except gitcall.Stopped:
        raise
    except (config.Error, OSError, TypeError, ValueError):
        return None
    bound = [os.fsencode(store).hex(), found.st_dev, found.st_ino, command, *exact]
    return hashlib.sha256(json.dumps(bound).encode()).hexdigest()
