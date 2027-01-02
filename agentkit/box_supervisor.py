"""PID 1 supervisor for a boxed command, run standalone via `python3 -I -c`.

Runs the command in its own session, optionally drains its output, forwards SIGTERM, reaps
orphans, and writes the box process and resource report before exiting. Kept small and
standard-library-only next to agentkit/box.py so each box starts without compiling or
importing the launcher. The launcher retains this file's source at import time because the
checkout on disk can change under a running launcher.
"""

import json
import os
from pathlib import Path
import resource
import select
import signal
import subprocess
import sys
import threading
import time

# Seconds PID 1 waits on the command's process group after TERM: under worker.KILL_GRACE, the
# hard stop that would end PID 1 with its report unwritten.
TERM_WAIT = 4


def _state(entry):
    """The state byte of the process or thread at /proc's `entry`, read as host.proc_stat reads
    it, whose copy this is: the name before it is the program's own, any bytes, `)` among them."""
    with open(f"{entry}/stat", "rb") as file:
        return file.read().rsplit(b")", 1)[1].split(None, 1)[0]


def _needed():
    """Start counting the CPU seconds the box's processes but PID 1 asked for: once a second,
    each of their threads running or ready to run stands for the time since the look before.
    A process living 5 ms is seen by one look in 200, so 200 of them count as one second, where
    a thread's own count of its waits is lost once it ends between two reads.  Return what ends
    the count and gives what the processes needed from the seconds they spent: never less, and
    no more where the host shows no thread states.  Injected readings (`AK_HOST_READINGS`) give
    the seconds waited as `cpu_wait_seconds`, as they give the host's cores."""
    try:
        readings = json.loads(os.environ.get("AK_HOST_READINGS", ""))
    except ValueError:
        readings = None
    if isinstance(readings, dict):
        return lambda spent: spent + readings.get("cpu_wait_seconds", 0)
    asked, ended = 0, threading.Event()

    def ready():
        count = 0
        for pid in os.listdir("/proc"):
            if not pid.isdigit() or int(pid) == os.getpid():
                continue
            try:
                threads = os.listdir(f"/proc/{pid}/task")
            except OSError:
                continue
            for thread in threads:
                try:
                    count += _state(f"/proc/{pid}/task/{thread}") == b"R"
                except (OSError, IndexError):
                    continue
        return count

    def watch():
        nonlocal asked
        last = time.monotonic()
        while not ended.wait(1):
            now = time.monotonic()
            asked += (now - last) * ready()
            last = now
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()

    def end(spent):
        ended.set()
        watcher.join()
        return max(spent, asked)
    return end


def reaped(pid=-1, within=None):
    """Reap `pid`, by default any child, once it ends, or None where it runs on `within` seconds:
    its pid and exit status, and what it and every descendant it waited for used, from
    `os.wait4`: `cpu_seconds`, user plus system, and `peak_mb`, the largest resident memory any
    one of them reached (Linux counts it in KiB)."""
    if within is not None:
        fd = os.pidfd_open(pid)
        try:
            # poll, as select refuses a descriptor past its 1024 a busy watcher reaches
            ended = select.poll()
            ended.register(fd, select.POLLIN)
            if not ended.poll(within * 1000):
                return None
        finally:
            os.close(fd)
    pid, status, usage = os.wait4(pid, 0)
    return pid, status, {"cpu_seconds": usage.ru_utime + usage.ru_stime,
                         "peak_mb": usage.ru_maxrss / 1024}


def _supervise(report, argv, drain=False):
    Path(report).touch()    # the box is up: silence counts from here (`worker.limited`)
    if drain:
        # A check runs again and a killed piece is retried; a seat's conversation or a turn
        # cannot be. So wherever memory runs out, at the run's cap, in its slice or host-wide,
        # the kernel ends a check first. Children inherit the score; raising it takes no right.
        try:
            Path("/proc/self/oom_score_adj").write_text("1000")
        except OSError:
            pass
    try:
        proc = subprocess.Popen(argv, start_new_session=True, **(
            {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT} if drain else {}))
    except OSError as exc:
        # A command that never started proves no defect; keep the shell's launch codes.
        code = 127 if isinstance(exc, FileNotFoundError) else 126
        print(exc, file=sys.stderr)
        Path(report).write_text(json.dumps({"returncode": code, "processes": []}))
        return code

    needed = _needed()
    wait_until = 0

    def term(signum, _frame):
        # Outer bwrap cannot forward TERM; leave it alive while the harness saves
        # its session. The kernel still ends detached descendants with PID 1.
        nonlocal wait_until
        wait_until = time.monotonic() + TERM_WAIT
        try:
            os.killpg(proc.pid, signum)
        except ProcessLookupError:
            pass

    def group_runs():
        try:
            os.killpg(proc.pid, 0)
        except OSError:
            return False
        return True

    def reap():
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            pass

    signal.signal(signal.SIGTERM, term)
    reader = None
    if drain:
        # Checks have always waited for children holding their output pipe. Keep
        # PID 1 alive until EOF so those children still face the silence watchdog.
        def forward():
            with proc.stdout:
                for chunk in iter(lambda: proc.stdout.read1(64 * 1024), b""):
                    sys.stdout.buffer.write(chunk)
                    sys.stdout.buffer.flush()
        reader = threading.Thread(target=forward)
        reader.start()
    # PID 1 also inherits orphans. Reap them while waiting for the adapter, so a
    # long turn cannot accumulate zombies from double-forked commands.
    while True:
        pid, status, usage = reaped()
        if pid == proc.pid:
            code = proc.returncode = os.waitstatus_to_exitcode(status)
            break
    while reader is not None and reader.is_alive():
        # Whoever still holds the output may leave more orphans; reap them until EOF.
        reader.join(0.05)
        reap()
    while time.monotonic() < wait_until and group_runs():
        # TERM may end a shell adapter at once while the harness it started still saves.
        time.sleep(0.01)
        reap()
    left = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            if _state(entry) in (b"Z", b"X"):
                continue
            command = (entry / "cmdline").read_bytes().decode(errors="replace").replace("\0", " ").strip()
        except FileNotFoundError:
            continue
        except OSError:
            command = "command unavailable"
        left.append([int(entry.name), command])
    if os.getpid() == 1:
        # What PID 1's exit would end ends now and is reaped here, so every process's CPU,
        # a server's the command left running included, is in PID 1's children's, final.
        try:
            os.kill(-1, signal.SIGKILL)
            while True:
                os.waitpid(-1, 0)
        except (ProcessLookupError, ChildProcessError):
            pass
    spent = resource.getrusage(resource.RUSAGE_CHILDREN)
    box_cpu = spent.ru_utime + spent.ru_stime
    Path(report).write_text(json.dumps({"returncode": code, "processes": left,
                                        "cpu_seconds": needed(box_cpu),
                                        "used": {**usage, "box_cpu_seconds": box_cpu}}))
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    drain = sys.argv[2] == "--drain"
    sys.exit(_supervise(sys.argv[1], sys.argv[3:] if drain else sys.argv[2:], drain))
