"""Bind a measured suite cost to its Git store, without implying coverage or predicting future cost."""

from fractions import Fraction
import hashlib, json, math, os
from pathlib import Path

from . import config, gitcall, verification_inputs


def source(repo, command, seconds, cpus):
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
        # GIT_COMMON_DIR would bypass core.worktree for a main checkout.
        with verification_inputs._opened(store, verification_inputs._DIR, None) as fd:
            found = os.fstat(fd)
            key = "GIT_DIR" if own == store else "GIT_COMMON_DIR"
            held = {**env, key: f"/proc/{os.getpid()}/fd/{fd}"}
            paths = b"\n".join(map(os.fsencode, (store, Path(repo).resolve(), own)))
            for view in (env, held):
                head = gitcall.git_bytes(repo, "show-ref", "--verify", "--hash", "HEAD", env=view).strip()
                named = gitcall._git_stdout(repo, "rev-parse", "--path-format=absolute",
                                            "--git-common-dir", "--show-toplevel",
                                            "--absolute-git-dir", "--verify", f"{head}^{{commit}}", env=view)
                if named != paths + b"\n" + head.encode() + b"\n":
                    return None
    except gitcall.Stopped:
        raise
    except (config.Error, OSError, TypeError, ValueError):
        return None
    bound = [os.fsencode(store).hex(), found.st_dev, found.st_ino, command, *exact]
    return hashlib.sha256(json.dumps(bound).encode()).hexdigest()
