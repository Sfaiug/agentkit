"""Real-PTY and unit tests for tools/pty_lead.py."""
import fcntl, importlib.util, os, pty, select, signal, socket, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest.mock import DEFAULT, MagicMock, patch

HELPER = Path(__file__).resolve().parents[1] / "tools" / "pty_lead.py"
_spec = importlib.util.spec_from_file_location("pty_lead", HELPER)
pty_lead = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(pty_lead)

def _kill(pid):
    if abs(pid) <= 1 or abs(pid) == os.getpgrp(): return
    try: os.kill(pid, signal.SIGKILL)
    except ProcessLookupError: pass
def gone(pid):    # whether `pid` ended: no process, or a zombie nobody reaped yet
    try: return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except OSError: return True

def run_lead(argv, env=None, popen_env=None, cwd=None):
    payload = pty_lead.encode_env({"PATH": os.environ.get("PATH", "/usr/bin:/bin")} if env is None else env)
    master, slave = pty.openpty(); info_r, info_w = os.pipe(); env_r, env_w = os.pipe()
    out, info, fds, proc = bytearray(), bytearray(), [master, info_r], None
    try:
        try:
            proc = subprocess.Popen(
                [sys.executable, "-I", "-S", str(HELPER), str(info_w), str(env_r), *argv],
                stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
                pass_fds=(info_w, env_r), env=popen_env, cwd=cwd)
        finally: [os.close(fd) for fd in (slave, info_w, env_r)]
        with os.fdopen(env_w, "wb") as f: env_w = None; f.write(payload)
        end = time.monotonic() + 5
        while fds and (ready := select.select(fds, [], [], max(0, end - time.monotonic()) if info_r in fds else 0.05)[0]):
            for fd in ready:
                try: chunk = os.read(fd, 65536)
                except OSError: chunk = b""
                if not chunk: fds.remove(fd)
                else: (out if fd == master else info).extend(chunk)
        if info_r in fds: raise TimeoutError("pty_lead timed out")
        _, st = os.waitpid(proc.pid, 0); proc.returncode = os.waitstatus_to_exitcode(st)
    finally:
        if env_w is not None: os.close(env_w)
        if proc is not None and proc.returncode is None:
            if b"\n" in info and (h := info.split(b"\n", 1)[0].strip()).isdigit(): _kill(-int(h))
            _kill(proc.pid); proc.returncode = os.waitstatus_to_exitcode(os.waitpid(proc.pid, 0)[1])
        [os.close(fd) for fd in (master, info_r)]
    lines = info.decode().splitlines(); code, fg = map(int, lines[1].split())
    return int(lines[0]), code, fg, out.decode("utf-8", "replace"), st, proc.pid

class PtyLeadTests(unittest.TestCase):
    def test_exact_env_and_encode_validation(self):
        pgid, code, fg, out, st, _ = run_lead(
            ["/bin/sh", "-c", 'printf "%s|%s\\n" "${LANG:-unset}" "${LC_CTYPE:-unset}"'],
            env={"LANG": "C"}, popen_env={"LANG": "C"})
        self.assertEqual((code, fg, os.waitstatus_to_exitcode(st)), (0, pgid, 0)); self.assertIn("C|unset", out.splitlines())
        for bad, msg in (({"A\x00B": "1"}, "embedded null"), ({"A": "1\x002"}, "embedded null"),
                         ({"": "1"}, "invalid environment key"), ({"A=B": "1"}, "invalid environment key")):
            with self.assertRaisesRegex(ValueError, msg): pty_lead.encode_env(bad)
        for bad_raw in (b"NOEQ\0", b"=v\0", b"A=1\0\0"):
            with self.assertRaises(ValueError): pty_lead.decode_env(bad_raw)

    def test_background_browser_survives_normal_exit(self):
        adapter = ("import os, signal, socket; r, w = os.pipe(); p = os.fork()\n"
                   "if p == 0:\n os.close(r); signal.signal(signal.SIGHUP, signal.SIG_DFL)\n"
                   " s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(1)\n"
                   " for fd in (0, 1, 2): os.close(fd)\n os.write(w, str(s.getsockname()[1]).encode()); os.close(w)\n"
                   " c, _ = s.accept(); c.sendall(b'alive'); c.close(); os._exit(0)\n"
                   "os.close(w); print(p, os.read(r, 32).decode(), flush=True)")
        pgid, code, fg, out, st, _ = run_lead([sys.executable, "-c", adapter])
        self.assertEqual((code, fg, os.waitstatus_to_exitcode(st)), (0, pgid, 0))
        bg_pid, port = map(int, out.strip().split()); self.addCleanup(_kill, bg_pid)
        with socket.create_connection(("127.0.0.1", port), timeout=2) as c: self.assertEqual(c.recv(16), b"alive")

    def test_sigabrt_reports_signal_without_leader_coredump(self):
        with tempfile.TemporaryDirectory() as tmp:
            pgid, code, fg, _, st, _ = run_lead([sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGABRT)"], cwd=tmp)
        self.assertEqual((code, fg), (-signal.SIGABRT, pgid))
        self.assertTrue(os.WIFEXITED(st) and os.WEXITSTATUS(st) == 0 and not os.WCOREDUMP(st))

    def test_sigterm_reported_under_blocked_caller_mask(self):
        old = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
        try:
            _, code, _, _, st, _ = run_lead([sys.executable, "-c",
                "import os, signal; signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM}); os.kill(os.getpid(), signal.SIGTERM)"])
        finally: signal.pthread_sigmask(signal.SIG_SETMASK, old)
        self.assertEqual((code, os.waitstatus_to_exitcode(st)), (-signal.SIGTERM, 0))

    def test_reports_child_job_fg_before_reclaiming(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid_path = Path(tmp) / "job"
            adapter = ("import os, signal, sys; r, w = os.pipe(); j = os.fork()\n"
                       "if j == 0: os.close(r); os.setpgid(0, 0); os.close(w); signal.pause()\n"
                       "os.close(w); os.read(r, 1); os.close(r); open(sys.argv[1], 'w').write(str(j)); os.tcsetpgrp(0, j)")
            pgid, code, fg, _, st, leader = run_lead([sys.executable, "-c", adapter, str(pid_path)])
            job = int(pid_path.read_text()); self.addCleanup(_kill, job)
            self.assertEqual((code, fg, os.waitstatus_to_exitcode(st)), (0, job, 0)); self.assertNotIn(fg, (pgid, leader))

    def test_lead_retries_interrupted_read_and_waitpid(self):
        writes, tc_ops, waited = [], [], iter((InterruptedError(), (777, 23 << 8)))
        wait = lambda p, f: (_ for _ in ()).throw(r) if isinstance(r := next(waited), BaseException) else r
        with patch.multiple(pty_lead.os, read=MagicMock(side_effect=[InterruptedError(), b"ACME=exact\0", b""]),
                close=DEFAULT, pipe=MagicMock(return_value=(20, 21)), fork=MagicMock(return_value=777), setpgid=DEFAULT,
                tcgetpgrp=lambda fd: tc_ops.append(("get", fd)) or 42, tcsetpgrp=lambda fd, p: tc_ops.append(("set", fd, p)),
                write=lambda fd, b: writes.append((fd, b)) or len(b), waitpid=wait, _exit=MagicMock(side_effect=sys.exit)), \
             patch.object(pty_lead.fcntl, "ioctl"), patch.object(pty_lead.signal, "signal"), \
             patch.object(pty_lead, "decode_env", wraps=pty_lead.decode_env) as spy_decode:
            with self.assertRaises(SystemExit) as cm: pty_lead.lead(10, 11, ["acme-cmd"])
        self.assertEqual((cm.exception.code, next(waited, None), writes), (0, None, [(10, b"777\n"), (21, b"G"), (10, b"23 42\n")]))
        self.assertEqual(tc_ops, [("set", 0, 777), ("get", 0), ("set", 0, os.getpid())])
        spy_decode.assert_called_once_with(b"ACME=exact\0")

    def test_a_lead_killed_before_its_go_never_starts_the_program(self):
        with tempfile.TemporaryDirectory() as tmp:
            (master, slave), (info_r, info_w), (env_r, env_w), mark = pty.openpty(), os.pipe(), os.pipe(), Path(tmp) / "ran"
            fcntl.fcntl(info_w, fcntl.F_SETPIPE_SZ, 4096); os.write(info_w, b"x" * 4096); os.close(env_w)    # it holds the leader
            ignore_hup = lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN)    # inherited: a child the leader's death leaves alive
            proc = subprocess.Popen([sys.executable, "-I", "-S", str(HELPER), str(info_w), str(env_r), sys.executable, "-c", f"open({str(mark)!r}, 'w')"],
                                    stdin=slave, stdout=slave, stderr=slave, start_new_session=True, pass_fds=(info_w, env_r), preexec_fn=ignore_hup)
            [os.close(fd) for fd in (slave, info_w, env_r)]; kids, end = Path(f"/proc/{proc.pid}/task/{proc.pid}/children"), time.monotonic() + 10
            while not (pids := kids.read_text().split()) and time.monotonic() < end: time.sleep(0.01)
            proc.kill(); proc.wait(); self.addCleanup(_kill, int(pids[0]))
            while not gone(int(pids[0])) and time.monotonic() < end: time.sleep(0.01)
            [os.close(fd) for fd in (master, info_r)]; self.assertEqual((gone(int(pids[0])), mark.exists()), (True, False))

if __name__ == "__main__": unittest.main(verbosity=2)
