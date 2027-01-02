"""A command that ends while the watchdog's checks run keeps its own exit.

Past the silence limit `worker.limited` asks whether a declared bound holds the command, and for
a turn on a machine that question goes over ssh, which can take longer than the command has left.
Stopping one that ended meanwhile would read its finished work as a silence kill.
"""

import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import gitcall, piece_activity, worker


class ACommandEndingDuringItsChecksKeepsItsExit(unittest.TestCase):
    def test_a_command_that_ends_while_its_bound_is_asked_for_is_not_stopped(self):
        with tempfile.TemporaryDirectory(prefix="checks-") as tmp:
            ended = Path(tmp, "ended")

            def declared(_pid):
                """No bound, said only once the command has ended."""
                while not ended.exists():
                    time.sleep(0.05)
                time.sleep(1)
                return False

            code, _, killed = worker.limited(["sh", "-c", f"sleep 0.5; touch '{ended}'"], None,
                                             silence=0.2, activity=Path(tmp, "events"),
                                             declared=declared)
        self.assertEqual((code, killed), (0, False))

    def test_deadline_during_admission_needs_both_exit_and_no_pipe_writers(self):
        timeout = (worker.TIMEOUT, "", True)
        for stage, action, expected in (
                ("display", "exit 0", (0, "", False)), ("display", "exit 7", (7, "", False)),
                ("write", "exit 7", (7, "", False)), ("reap", "exit 0", (0, "", False)),
                ("display", "exec >&- 2>&-; kill -STOP $$; exec sleep 15", timeout),
                ("display", "sleep 15 2>&- &", timeout), ("display", "sleep 15 >&- &", timeout)):
            with self.subTest(stage=stage, action=action), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp, "chosen.log")
                tail = r"""; printf '\0%s\n' "${slot#admit=}"; printf 'ok\0\n' >&2; """ + action
                cmd = piece_activity.Command(["bash", "-c", "slot=image" + tail], "slot=", tail)
                # Advance to the deadline only when the child is in the state under test.
                ready = threading.Barrier(2, timeout=10)
                monitors, admitted, reasons = [], [], []

                def clock():
                    if threading.current_thread() is threading.main_thread():
                        return 0
                    monitors.append(threading.current_thread())
                    ready.wait()
                    return 1

                def deadline(where):
                    if stage == where and threading.current_thread() is threading.main_thread():
                        ready.wait()
                        monitors[0].join(10)

                def display(pid):
                    status = os.waitid(os.P_PID, pid, os.WEXITED | os.WSTOPPED | os.WNOWAIT)
                    if status.si_code == os.CLD_STOPPED:
                        os.kill(pid, signal.SIGCONT)
                    deadline("display")
                    admitted.append(pid)
                    raise OSError("display unavailable")

                wait = subprocess.Popen.wait

                def reap(proc, *args, **kwargs):
                    deadline("reap")
                    return wait(proc, *args, **kwargs)

                def drain(chunk):
                    deadline("write")
                    return write(chunk)

                with (path.open("ab", buffering=0) as out,
                      patch.object(subprocess.Popen, "wait", reap),
                      patch.object(gitcall._RUN_CONTEXT, "check", create=True) as check):
                    write, out.write = out.write, drain
                    check.monotonic = clock
                    result = worker.limited(cmd, 1, activity=path, output=out, stderr=subprocess.STDOUT,
                                            on_child=display, on_timeout=lambda why, _pid: reasons.append(why))
                self.assertEqual(len(admitted), 1)
                self.assertEqual((result, reasons, path.read_bytes()),
                                 (expected, ["ceiling"] if expected == timeout else [], b"ok\0\n"))


if __name__ == "__main__":
    unittest.main()
