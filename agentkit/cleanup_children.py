"""Run one cleanup in its own subreaper. Only an empty child list earns a report."""

import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

# Include clone children that don't send SIGCHLD.
WAIT_FLAGS = os.WNOHANG | 0x40000000  # Linux __WALL
CANCEL_SIGNAL = signal.SIGUSR1


def status(process):
    # Even the name of an unrelated process may contain arbitrary bytes.
    return dict(line.split(b":", 1) for line in (process / "status").read_bytes().split(b"\n")
                if b":" in line)


def stop_children():
    # /proc may show an outer namespace. PPid uses its numbering, kill uses ours.
    proc = Path("/proc")
    ours = status(proc / "self")[b"NSpid"].split()
    found = False
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            child = status(entry)
        except OSError:
            continue
        if child[b"PPid"].strip() == ours[0]:
            found = True
            pid = int(child[b"NSpid"].split()[len(ours) - 1])
            # A zombie leader may have live threads. Until we reap it the pid is ours.
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    if not found:
        raise RuntimeError("could not locate cleanup children")


def clear_signal_mask():
    signal.pthread_sigmask(signal.SIG_SETMASK, set())


def supervise(command, deadline, env):
    if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise RuntimeError("could not supervise cleanup children")

    # Keep cancellation blocked from startup through waiting so handoff cannot lose it.
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGCHLD, CANCEL_SIGNAL})
    cancelled = False

    def stop_requested(info=None):
        nonlocal cancelled
        if not cancelled:
            cancelled = (
                (info is not None and info.si_signo == CANCEL_SIGNAL)
                or signal.sigtimedwait({CANCEL_SIGNAL}, 0) is not None
            )
        return cancelled

    if stop_requested():
        return None
    shell = subprocess.Popen(
        ["bash", "-c", command],
        stdin=subprocess.DEVNULL,
        env=env,
        preexec_fn=clear_signal_mask,
    )
    while True:
        # ECHILD proves the list was already empty at this poll, even if reporting stalls.
        checked_at = time.monotonic()
        try:
            pid, status_code = os.waitpid(shell.pid if shell.returncode is None else -1, WAIT_FLAGS)
        except ChildProcessError:
            if shell.returncode is None:
                raise
            if stop_requested():
                return None
            return {"returncode": shell.returncode, "timed_out": checked_at >= deadline}
        if pid:
            if shell.returncode is None:
                shell.returncode = os.waitstatus_to_exitcode(status_code)
            continue
        remaining = deadline - time.monotonic()
        if stop_requested() or remaining <= 0:
            # Killing a parent can expose another generation of adopted children.
            stop_children()
            remaining = .05
        wait = {signal.SIGCHLD} if cancelled else {signal.SIGCHLD, CANCEL_SIGNAL}
        stop_requested(signal.sigtimedwait(wait, remaining))


if __name__ == "__main__":
    for sig in (signal.SIGCHLD, signal.SIGINT, signal.SIGTERM, signal.SIGHUP, CANCEL_SIGNAL):
        signal.signal(sig, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_SETMASK, {CANCEL_SIGNAL})
    command, deadline, report = sys.argv[1:]
    env = dict(pair.split(b"=", 1) for pair in sys.stdin.buffer.read().split(b"\0") if pair)
    result = supervise(command, float(deadline), env)
    if result is None:
        sys.exit(128 + CANCEL_SIGNAL)
    # No children remain; let a late cancellation terminate before publishing the report.
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {CANCEL_SIGNAL})
    os.write(int(report), json.dumps(result).encode())
