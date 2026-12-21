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
# What bash reads at start: options, posix mode, compatibility level and a file to source.
STARTUP = ("BASH_COMPAT", "BASH_ENV", "BASHOPTS", "POSIXLY_CORRECT", "SHELLOPTS")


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
    # STARTUP leaves bash its default grammar.
    value = "".join(f"\\{byte:03o}" for byte in data)
    return (f"set -- $'{value}'; export -n {' '.join(STARTUP)}; "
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
    """(receipt or None, the gate's log) of one capture run on fresh checkouts, to exit 0 on `head`
    and 1 on base; the log holds the command's record as `run_done_when` writes one."""
    captured = capture(lp.run_dir, cmds)
    if not captured or cmds != lp.every:
        return None, "\n\n".join(f"$ {cmd}\n[not run: maintenance takes a valid regression.sh "
                                 "as its only per-round check]" for cmd in cmds or ["regression.sh"])
    command, digest = captured
    base, private, text = lp.base_sha, copy.copy(lp), f"$ {cmds[0]}\n"
    fails = "\n\n$ regression.sh must fail on base\n[exit 1]\n"     # as an ordinary run's gate says
    # The tree is already prepared. proof_on must never record checkout recovery for it.
    private.scratch = True
    # Read where the history is (a shallow clone's boundary stays there). With code, base takes
    # the changed tests as head has them, each the two hold differently at it or below it, as its
    # literal pathspec reaches: git refuses the whole restore for a test both lack, as one removed
    # on a base the branch did not start from. Listed by no pathspec an inherited setting reads,
    # from the stored commits and parents the checkouts open: a replace ref or graft (inherited
    # or in info/grafts) could show base already holding or descending from head's tests, and
    # base would run its own instead.
    stored = {**dict.fromkeys(k for k in gitcall.tool_env() if k.startswith("GIT_")),
              "GIT_DIR": str(Path(lp.wt).absolute() / ".git"), "GIT_TERMINAL_PROMPT": "0",
              "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
              "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1",
              "GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": os.devnull}
    changed = prompts.changed_paths(lp, head, env=stored)
    tests = prompts.changed_test_paths(lp, head, changed=changed)
    if tests != changed:
        differ = gitcall.git_bytes(lp.wt, "diff", "--name-only", "-z", "--no-renames", base,
                                   head, env=stored).split("\0")
        tests = [path for path in tests
                 if any(name == path or name.startswith(path + "/") for name in differ)]
    else:
        tests = []
    for side, commit, expected in (("head", head, 0), ("base", base, 1)):
        with verification_checkout.opened(lp.wt, commit, lp.upstream, head,
                                          tests if side == "base" else ()) as checkout:
            proof = None
            if checkout is not None:
                private.wt = checkout
                # Nothing inherited sends its git to another repository or runs before the bytes.
                fresh = dict.fromkeys([*gitcall.project_env(checkout), *STARTUP])
                proof = prompts.proof_on(private, command, lp.round_dir / f"regression-{side}.log",
                                         commit, env=fresh)
        shown = hand_in.proof_text(proof) if proof else f"[not run: no checkout of {commit}]\n"
        if not proof or proof["killed"] is not False or proof["returncode"] != expected:
            return None, text + (shown if side == "head" else f"{fails}On {base}:\n{shown}")
        if side == "head":
            text += shown
    if lp.state.get("base_sha") != base or capture(lp.run_dir, cmds) != captured:
        return None, f"{text}{fails}The base commit or regression.sh changed during verification."
    return {"head_sha": head, "base_sha": base, "script_sha256": digest}, text
