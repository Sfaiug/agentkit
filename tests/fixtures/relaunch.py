"""The task file a stopped run's `relaunch: ak run …` line hands ak, as Bash reads that line.

A test compares it with `os.fsencode` of the task file it expects, never with a copy of ak's
quoting: whatever words the line uses, Bash must give `ak` exactly `run` and those bytes.
"""

import os
import subprocess


def relaunched(result):
    """What an `ak` stub prints, in a Bash reading no startup file, for the relaunch line of
    `result` (result.md's text, its line ends read as Python reads them): its second argument
    when it got exactly `run` and that, else nothing."""
    line = result.partition("\nrelaunch: ")[2].partition("\n")[0]
    stub = 'ak() { test $# = 2 && test "$1" = run && printf %s "$2"; }; '
    return subprocess.run(["bash", "-c", stub + line], env={"PATH": os.environ.get("PATH", os.defpath)},
                          capture_output=True).stdout
