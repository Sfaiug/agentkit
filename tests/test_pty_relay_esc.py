"""A bare Esc stops run_cancellable's program and each group it had in the foreground, keys reaching it until then."""
import errno, io, os, pty, select, signal, subprocess, sys, tempfile, termios, time, unittest
from pathlib import Path
from unittest.mock import Mock, patch
from test_pty_lead import _kill, gone
sys.path.insert(0, str(REPO := Path(__file__).resolve().parents[1]))
from agentkit import menu, pty_relay
RUNNER = """import errno, os, signal, subprocess, sys; from agentkit import pty_relay
held, pipes, real_pipe, real_close, real_read = [], [], os.pipe, os.close, os.read; os.pipe = lambda: pipes.append(real_pipe()) or pipes[-1]
{}
try: said = pty_relay.run_cancellable(sys.argv[2:])
except BaseException as exc: said = getattr(exc, "errno", type(exc).__name__)
os.write(int(sys.argv[1]), repr((said, [os.path.exists(f"/proc/self/fd/{{fd}}") for fd in held])).encode())"""
# writes its pids, prints `ready`, under 4 KiB but `drain`; its job, a group logging its signals, ignores SIGHUP
ADAPTER = """import os, signal, sys, time, tty; os.chdir(sys.argv[1]); mode, pids = sys.argv[2], [os.getpid()]; tty.setcbreak(0)
if mode in ("early", "sigint", "delayed", "drain"):
    if (job := os.fork()) == 0:
        os.setpgid(0, 0); signal.signal(signal.SIGHUP, lambda *_: open("log", "a").write("HUP "))
        signal.signal(signal.SIGTERM, lambda *_: (open("log", "a").write("TERM "), os._exit(0)))
        while True: signal.pause()
    os.setpgid(job, job); pids.append(job); hand = lambda *_: (os.tcsetpgrp(0, job), print("handed", flush=True))
    {"early": hand, "drain": hand, "sigint": lambda: signal.signal(signal.SIGINT, hand),
     "delayed": lambda: signal.signal(signal.SIGHUP, lambda *_: (hand(), os._exit(0)))}[mode]()
if mode == "keys":
    if os.fork() == 0: os.setsid(); [os.close(fd) for fd in (0, 1, 2)]; open("browser", "w").write(str(os.getpid())); time.sleep(60); os._exit(0)
    signal.signal(signal.SIGINT, lambda *_: print("INT", flush=True))
    signal.signal(signal.SIGWINCH, lambda *_: print("WINCH", *os.get_terminal_size(), flush=True))
open("pids", "w").write(" ".join(map(str, pids))); print("ready", flush=True)
if mode == "drain": os.write(1, b"x" * 50000); time.sleep(0.3); os._exit(0)
while True: print(os.read(0, 100).hex(), flush=True) if mode == "keys" else signal.pause()"""

class Outer:    # `mode`'s ADAPTER under run_cancellable after `prelude`, in a process of its own on a terminal this test holds
    def __init__(self, test, mode, prelude="", out=None):
        self.dir, self.out, (self.master, slave), (self.said, w) = Path(test.enterContext(tempfile.TemporaryDirectory())), bytearray(), pty.openpty(), os.pipe()
        self.proc = subprocess.Popen([sys.executable, "-c", RUNNER.format(prelude), str(w), sys.executable, "-c", ADAPTER, self.dir, mode],
                                     stdin=slave, stdout=out or slave, stderr=slave, pass_fds=(w,), cwd=REPO, start_new_session=True)
        [os.close(fd) for fd in (slave, w)]; test.addCleanup(self.close)
    def expect(self, text):
        assert until(lambda: text in self.out or select.select([self.master], [], [], 0.1)[0] and self.out.extend(os.read(self.master, 65536))), text
    def ended(self): return until(lambda: all(gone(int(pid)) for pid in (self.dir / "pids").read_text().split()))
    def result(self):    # what run_cancellable said, in one write, and whether each number the runner held stayed open
        return eval(os.read(self.said, 4096) if select.select([self.said], [], [], 10)[0] else b"'silent'")
    def close(self):
        for path in (self.dir / "pids", self.dir / "browser"): [_kill(int(pid)) for pid in path.read_text().split()] if path.exists() else 0
        self.proc.kill(); self.proc.wait(); [os.close(fd) for fd in (self.master, self.said)]

def until(done): return any(done() or time.sleep(0.01) for _ in range(1000)) or done()    # for about ten seconds

class EscCancels(unittest.TestCase):
    def test_keys_paste_ctrl_c_and_resizes_reach_it_esc_stops_it_and_its_browser_lives(self):
        run = Outer(self, "keys"); run.expect(b"ready")
        for typed, seen in ((b"\x1b[A", b"1b5b41"), (b"\x1b[200~\x1b\x1b[201~", b"1b5b3230307e1b1b5b3230317e"), (b"\x03", b"INT")):
            os.write(run.master, typed); run.expect(seen)
        termios.tcsetwinsize(run.master, (30, 100)); run.proc.send_signal(signal.SIGWINCH); run.expect(b"WINCH 100 30")
        os.write(run.master, b"\x1b"); self.assertEqual(run.result(), ((-signal.SIGHUP, True), []))
        browser, lflag = int((run.dir / "browser").read_text()), termios.tcgetattr(run.master)[3]    # the terminal given back
        self.assertEqual((run.ended(), gone(browser), lflag & termios.ICANON), (True, False, termios.ICANON))
    def test_each_group_in_the_foreground_gets_each_signal_once_however_late_it_was_handed(self):
        for mode, keys in (("early", b""), ("sigint", b"\x03"), ("delayed", b"")):
            run = Outer(self, mode); run.expect(b"ready"); os.write(run.master, keys); run.expect(b"handed" if keys else b"ready"); os.write(run.master, b"\x1b")
            self.assertEqual((run.result()[0][1], run.ended(), (run.dir / "log").read_text()), (True, True, "HUP TERM "), mode)
    def test_esc_past_a_full_queue_and_select_s_descriptor_ceiling(self):
        run = Outer(self, "idle", "import resource as r; r.setrlimit(r.RLIMIT_NOFILE, (r.getrlimit(r.RLIMIT_NOFILE)[1],) * 2)\n"
                    "while os.open(os.devnull, os.O_RDONLY) < 1100: pass"); run.expect(b"ready")
        os.write(run.master, b"x" * (pty_relay.BUFFER_LIMIT + 4096) + b"\x1b"); self.assertEqual((run.result(), run.ended()), (((-signal.SIGHUP, True), []), True))
    def test_a_failed_write_out_stops_the_program_and_says_why(self):
        sink, closed = os.pipe(); os.close(sink)
        for out, code in ((closed, errno.EPIPE), (os.open("/dev/full", os.O_WRONLY), errno.ENOSPC)):
            run = Outer(self, "idle", out=out); os.close(out); self.assertEqual((run.result()[0], run.ended()), (code, True))
    def test_a_signal_right_after_env_closes_leaves_a_number_reused_since_alone(self):
        run = Outer(self, "idle", "signal.signal(signal.SIGTERM, lambda *_: None)\ndef close(fd):\n real_close(fd)\n"
                    " if len(pipes) > 2 and fd == pipes[2][1] and not held:\n  held.append(os.dup2(os.open(os.devnull, os.O_RDONLY), fd))\n"
                    "  os.kill(os.getpid(), signal.SIGTERM); raise KeyboardInterrupt\nos.close = close")
        self.assertEqual(run.result(), ("KeyboardInterrupt", [True]))
    def test_an_info_pipe_gone_before_env_is_written_starts_nothing(self):
        run = Outer(self, "idle", "popen = subprocess.Popen; subprocess.Popen = lambda *a, **kw: (popen(*a, **kw), real_close(pipes[1][0]))[0]\n"
                    "import time; stop = pty_relay._stop_pgrp; pty_relay._stop_pgrp = lambda *a, **kw: (time.sleep(0.5), stop(*a, **kw))[1]")    # time to start
        self.assertEqual((run.result()[0], (run.dir / "pids").exists()), (errno.EBADF, False))
    def test_an_info_read_error_ends_a_blocked_drain_and_stops_the_group_handed_the_terminal(self):
        run = Outer(self, "drain", "os.read = lambda fd, n: real_read(fd, n) if len(pipes) < 2 or fd != pipes[1][0] else "
                    "(_ for _ in ()).throw(OSError(errno.EIO, 'io'))")
        self.assertEqual((run.result()[0], run.ended(), (run.dir / "log").read_text()), (errno.EIO, True, "TERM "))
    def test_stop_pgrp_signals_each_group_once_a_stage_and_never_a_known_one(self):
        now, sent, live = [0.0], [], {10, 20, 30}
        def killpg(group, sig):
            if group not in live: raise ProcessLookupError
            if sig: sent.append((group, sig)); sig == signal.SIGKILL and live.discard(group)
        with patch.object(pty_relay.os, "killpg", killpg), patch.object(pty_relay.time, "monotonic", lambda: now[0]):
            self.assertTrue(pty_relay._stop_pgrp(Mock(), 10, signal.SIGHUP, lambda: now.__setitem__(0, now[0] + 0.05),
                                                 lambda: now[0] > 0.1 and signal.SIGTERM, lambda: {20, 30} if now[0] > 0.05 else (), {30}))
        self.assertEqual(sent, [(group, sig) for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGKILL) for group in (10, 20)])
    def test_menu_s_log_in_again_runs_cancellable_and_esc_says_nothing(self):
        master, slave = pty.openpty(); self.addCleanup(lambda: [os.close(fd) for fd in (master, slave)])
        self.assertEqual([menu._tty_fd(s) for s in (Mock(fileno=lambda: True), io.StringIO(), Mock(fileno=lambda: slave))], [None, None, slave])
        with patch.object(menu, "_adapter_verbs", return_value=menu._CANCELLED) as verbs, patch.object(menu.logins, "harness"), \
                patch.object(menu, "_renewed") as renewed:
            self.assertEqual((menu.sign_in({}, Mock(), ("acme", None, "Acme")), renewed.called, verbs.call_args.kwargs), ("", False, {"cancellable": True}))

if __name__ == "__main__":
    unittest.main(verbosity=2)
