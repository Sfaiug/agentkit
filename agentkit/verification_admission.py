"""Identify a measured suite cost, without implying coverage or predicting a future cost."""

from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path

from . import config, gitcall, verification_inputs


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
        env = gitcall._checkout_env(repo)
        store = gitcall.common_dir(repo, env=env).resolve(strict=True)
        # Verify the checkout's selection and the actual directory we hash. Even an
        # ancestor can move away and back without changing the store's path or timestamps.
        with verification_inputs._opened(store, verification_inputs._DIR, None) as fd:
            found = os.fstat(fd)
            held = dict(env, GIT_COMMON_DIR=f"/proc/{os.getpid()}/fd/{fd}")
            head = gitcall._git_stdout(repo, "show-ref", "--verify", "--hash", "HEAD", env=held)
            expected = b"\n".join((os.fsencode(store), os.fsencode(Path(repo).resolve()), head))
            for view in (env, held):
                named = gitcall._git_stdout(repo, "rev-parse", "--path-format=absolute",
                                            "--git-common-dir", "--show-toplevel",
                                            "--verify", "HEAD^{commit}", env=view)
                if named != expected:
                    return None
    except gitcall.Stopped:
        raise
    except (config.Error, OSError, TypeError, ValueError):
        return None
    bound = [os.fsencode(store).hex(), found.st_dev, found.st_ino, command, *exact]
    return hashlib.sha256(json.dumps(bound).encode()).hexdigest()
