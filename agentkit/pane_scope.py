"""Wait in the pane PID. tmux moves only that PID, leaving earlier forks with its server."""

from fnmatch import fnmatchcase
import os
import signal
import sys
import time

SCOPE = "tmux-spawn-?*.scope"


def _group():
    try:
        with open("/proc/self/cgroup", newline="") as groups:
            for line in groups:
                if line.startswith("0::/"):
                    return line[3:].rstrip("\n")
    except (OSError, UnicodeError):
        return None


def _restore_locale():
    # Even -IS can replace a C locale (or add LC_CTYPE) at interpreter startup.
    if sys.flags.utf8_mode and "LC_CTYPE" in os.environ and not os.environ.get("LC_ALL"):
        try:
            with open("/proc/self/environ", "rb") as initial:
                entries = initial.read().split(b"\0")
        except OSError:
            return
        for entry in entries:
            if entry.startswith(b"LC_CTYPE="):
                os.environb[b"LC_CTYPE"] = entry.partition(b"=")[2]
                return
        del os.environ["LC_CTYPE"]


def launch(command):
    # Python catches interrupts and ignores broken pipes and file size limits.
    for sig in (signal.SIGINT, signal.SIGPIPE, signal.SIGXFSZ):
        signal.signal(sig, signal.SIG_DFL)
    deadline = time.monotonic() + 1
    while (group := _group()) and not fnmatchcase(os.path.basename(group), SCOPE):
        left = deadline - time.monotonic()
        if left <= 0:
            break
        time.sleep(min(0.005, left))
    _restore_locale()
    # tmux puts its chosen shell in SHELL even for direct exec, and uses its basename as $0.
    shell = os.environ["SHELL"]
    os.execv(shell, [os.path.basename(shell), "-c", command])


if __name__ == "__main__":
    launch(sys.argv[1])
