"""A fix run's regression check, captured as one command that runs the bytes read once.

Run again on another revision, it runs what the check held when captured, whatever has since
replaced the file or its folder: the command carries the bytes and reads no path.
"""

from contextlib import ExitStack
import copy
import hashlib
import os
from pathlib import Path
import shlex
import stat

from . import gitcall, hand_in, prompts, turns, verification_checkout

# Four characters a byte still fits one 128 KiB Linux argument (MAX_ARG_STRLEN).
LIMIT = 16 * 1024


def capture(run_dir, commands):
    """(command, lowercase sha256 of the check's bytes) when `commands` is only the loop's own
    `bash <run_dir>/regression/regression.sh`; otherwise None, as for a check that is empty, holds
    NUL, is not UTF-8, exceeds LIMIT, cannot be read, or is no regular file reached from an
    absolute run_dir down through no link.

    The command exits 125, running nothing, for whatever bash's default grammar refuses, and
    otherwise is bash running the bytes with `regression.sh` as $0.
    """
    # The spelling checked is the one opened: `run/` or `run/.` would follow a linked run.
    run_dir = Path(run_dir)
    path = run_dir / turns.REGRESSION
    if not path.is_absolute() or commands != [f"bash {shlex.quote(str(path))}"]:
        return None
    try:
        data = _read(run_dir)
        if data is None or not 0 < len(data) <= LIMIT or "\0" in data.decode():
            return None
    except (OSError, ValueError):     # ValueError: a NUL or unencodable path, or bytes not UTF-8
        return None
    # Every byte in octal: a single line in which no word of the check, AK_SHARD say, appears.
    # Positional, not a variable the environment could have exported to the check. Unexported,
    # what bash reads at start (options, posix mode, compatibility level, a file to source) leaves
    # its default grammar.
    value = "".join(f"\\{byte:03o}" for byte in data)
    return (f"set -- $'{value}'; "
            "export -n BASH_COMPAT BASH_ENV BASHOPTS POSIXLY_CORRECT SHELLOPTS; "
            "bash --noprofile --norc -n -c \"$1\" || exit 125; "
            "exec bash --noprofile --norc -c \"$1\" regression.sh", hashlib.sha256(data).hexdigest())


def _read(run_dir):
    """Up to LIMIT + 1 bytes of the check, None when it is no regular file. Each step is opened
    by the one before and follows no link; a pipe swapped in opens without waiting for a writer."""
    with ExitStack() as held:
        fd = None
        for name in (run_dir, *turns.REGRESSION.parts):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, dir_fd=fd)
            held.callback(os.close, fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with open(fd, "rb", closefd=False) as file:
            return file.read(LIMIT + 1)


def compare(lp, cmds, head):
    """Run one capture in two fresh checkouts. Return the receipt or None, and the gate log."""
    captured = capture(lp.run_dir, cmds)
    if not captured or cmds != lp.every:
        return None, "Maintenance requires a valid regression.sh as its only per-round check."
    command, digest = captured
    base = lp.base_sha
    private = copy.copy(lp)
    # The tree is already prepared. proof_on must never record checkout recovery for it.
    private.scratch = True
    for side, commit, expected, log in (
            ("head", head, 0, lp.round_dir / "donewhen.log"),
            ("base", base, 1, lp.run_dir / "regression-base.log")):
        with verification_checkout.opened(lp.wt, commit, lp.upstream) as checkout:
            if checkout is None:
                return None, f"Could not check out {side} {commit} for regression.sh."
            private.wt = checkout
            if side == "base":
                tests = prompts.changed_test_paths(private, head)
                if tests and tests != prompts.changed_paths(private, head):
                    # Only what base and head hold differently: git refuses the whole restore for
                    # a test both lack, as one removed on a base the branch did not start from.
                    differ = gitcall.git_bytes(checkout, "diff", "--name-only", "-z", "--no-renames",
                                               base, head, "--", *(f":(literal){path}" for path in tests))
                    if differ:
                        gitcall.git(checkout, "restore", f"--source={head}", "--staged", "--worktree",
                                    "--", *(f":(literal){path}" for path in differ.split("\0") if path))
            proof = prompts.proof_on(private, command, log, commit)
        if not proof or proof.get("killed") is not False or type(proof.get("returncode")) is not int:
            return None, f"regression.sh did not finish on {side} {commit}."
        if proof["returncode"] != expected:
            return None, (f"regression.sh must exit {expected} on {side} {commit}.\n"
                          + hand_in.proof_text(proof))
        if side == "head":
            text = f"$ {cmds[0]}\n" + hand_in.proof_text(proof)
    if lp.state.get("base_sha") != base or capture(lp.run_dir, cmds) != captured:
        return None, "The base commit or regression.sh changed during verification."
    return {"head_sha": head, "base_sha": base, "script_sha256": digest}, text
