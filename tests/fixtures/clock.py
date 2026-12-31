"""`time` as one module sees it, with only that module's own sleeps faked, or as a program a key
runs reads it (`standing`, `WallClock`)."""

import math
import os
import time


class Clock:
    """`time` as run.py sees it, with only run.py's own sleeps going to `sleep`.

    Patching `time.sleep` itself fakes every wait in the process. `subprocess` waits with
    a timeout by sleeping in small steps, under every timed git, gh or adapter call, and
    the waits that stop a box poll: they would spin, and a fake that records keeps every
    turn of the spin -- hundreds of tiny sleeps by host load, or gigabytes when a turn is
    stopped again and again.
    """

    def __init__(self, sleep):
        self.sleep = sleep

    def __getattr__(self, name):
        return getattr(time, name)


def standing(home, variable, at):
    """Stand at `at` Unix seconds the clock of every program the Home `home` runs whose module
    reads its time from the file `variable` names, as `AK_ROUND_CLOCK`: again, it moves it, the
    file swapped whole, which a program reading it meanwhile never reads part written."""
    new = home.write(f"clocks/{variable}.new", str(at))
    home.env[variable] = str(new.replace(new.with_suffix("")))


class WallClock:
    """Jump the Home's Python commands forward together, leaving monotonic timeouts alone."""

    def __init__(self, home, offset="clocks/offset"):
        self.offset = home.write(offset, "")
        hook = home.write("clocks/sitecustomize.py", f"""import os, time
real = time.time
time.time = lambda: real() + os.stat({str(self.offset)!r}).st_size
""")
        home.env["PYTHONPATH"] = str(hook.parent)

    def advance(self, seconds):
        os.truncate(self.offset, self.offset.stat().st_size + seconds)

    def advance_to(self, moment):
        os.truncate(self.offset, max(self.offset.stat().st_size, math.ceil(moment - time.time())))
