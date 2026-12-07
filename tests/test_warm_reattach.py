"""Warm popup reattach and client release (`agentkit/warm.py`)."""

import os, shutil, signal, socket, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from agentkit import warm
from test_warm_menu import Home, UNHURRIED, WARM

PY = [sys.executable, "-S", "-I"]


class WarmReattach(unittest.TestCase):
    def _bind(self, folder, name):
        srv, here = socket.socket(socket.AF_UNIX), os.open(".", os.O_RDONLY)
        try:
            os.chdir(folder)
            srv.bind(name)
            srv.listen(4)
            self.addCleanup(srv.close)
            return srv
        finally:
            os.fchdir(here)
            os.close(here)

    def _accept(self, srv):
        conn, _ = srv.accept()
        head, fds, _, _ = socket.recv_fds(conn, 4, 4)
        warm._exactly(conn, int.from_bytes(head + warm._exactly(conn, 4 - len(head)), "big"))
        return conn, fds

    def _until(self, fd, needle):
        buf = b""
        while needle not in buf:
            buf += os.read(fd, 4096)
        return buf

    def _spawn(self, cmd, env, cwd=None, pty=False):
        if pty:
            master, slave = os.openpty()
            proc = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True)
            os.close(slave)
            self.addCleanup(os.close, master)
        else:
            proc, master = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True), None
            self.addCleanup(proc.stdout.close)
        self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait()))
        return proc, master

    def test_reattach_paths_signals_rejection_and_finish(self):
        tmp = Path(tempfile.mkdtemp(prefix="reattach-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        sub, deep = tmp / "sub", tmp / "sub" / ("a" * 60) / ("b" * 60)
        deep.mkdir(parents=True)
        self.assertGreater(len(str(deep / "acme.sock")), 108)
        base = {"HOME": str(tmp), "PATH": os.defpath}
        target, _ = self._spawn([sys.executable, "-c",
            "import signal, time; signal.signal(signal.SIGWINCH, lambda *_: print('W', flush=True)); print('UP', flush=True); time.sleep(60)"], os.environ)
        self.assertEqual(target.stdout.readline(), b"UP\n")
        srvs = [self._bind(f, "acme.sock") for f in (tmp, sub, deep)]
        for srv, sock_arg, code in zip(srvs, ("acme.sock", "sub/acme.sock", str(deep / "acme.sock")), (0, 7, -signal.SIGTERM)):
            proc, _ = self._spawn([*PY, str(WARM), "reattach"], {**base, warm.POPUP_REATTACH_ENV: sock_arg}, cwd=tmp)
            conn, fds = self._accept(srv)
            self.assertEqual((len(fds), os.fstat(fds[3]).st_ino), (4, os.stat(tmp).st_ino))
            os.write(fds[1], b"HI")
            [os.close(fd) for fd in fds]
            conn.sendall(b"R" + target.pid.to_bytes(4, "big"))
            self.assertEqual(warm._exactly(conn, 1), b"G")
            if code == 0:
                proc.send_signal(signal.SIGWINCH)
                self.assertEqual(target.stdout.readline(), b"W\n")
            warm.set_client(conn)
            warm.release_client() if code == 0 else warm.finish(code)
            self.assertEqual((proc.wait(), proc.stdout.read()), ((code if code >= 0 else 128 - code) & 0xFF, b"HI"))
        for bad in (0, 1, "self"):
            proc, _ = self._spawn([*PY, str(WARM), "reattach"], {**base, warm.POPUP_REATTACH_ENV: "acme.sock"}, cwd=tmp)
            conn, fds = self._accept(srvs[0])
            [os.close(fd) for fd in fds]
            conn.sendall(b"R" + (proc.pid if bad == "self" else bad).to_bytes(4, "big"))
            self.assertEqual((conn.recv(1), proc.wait()), (b"", 1))
            conn.close()
        for extra in ({}, {warm.POPUP_REATTACH_ENV: str(tmp / "missing.sock")}):
            ran = subprocess.run([*PY, str(WARM), "reattach"], env={**base, **extra}, capture_output=True)
            self.assertEqual((ran.returncode, ran.stdout + ran.stderr), (1, b""))

    def test_warm_and_cold_release_keeps_menu_alive(self):
        repo = Path(tempfile.mkdtemp(prefix="warm-swap-"))
        self.addCleanup(shutil.rmtree, repo, True)
        shutil.copytree(REPO / "agentkit", repo / "agentkit", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(REPO / "config.default.toml", repo / "config.default.toml")
        (repo / "bin").mkdir()
        (repo / "bin" / "ak").write_text(
            f"import os, signal, sys\nsys.path.insert(0, {str(repo)!r})\nfrom agentkit import warm\n"
            "warm.claim_release(); assert warm.RELEASE_ENV not in os.environ\n"
            "assert warm._RELEASE_FD is not None and not os.get_inheritable(warm._RELEASE_FD)\n"
            "print('READY', os.getpid(), int(signal.SIGHUP in signal.pthread_sigmask(signal.SIG_BLOCK, ())), flush=True)\n"
            "for line in sys.stdin:\n"
            "    w = line.strip()\n    if w == 'swap': warm.release_client()\n"
            "    elif w == 'ping': print('PONG', flush=True)\n    elif w == 'quit': sys.exit(0)\n")
        mask_run = ("import runpy, signal, sys; signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGHUP});"
                    "sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')")
        for mode in ("warm", "cold"):
            home = Home(self, stamped=False, repo=repo)
            cmd = [*PY, "-c", UNHURRIED if mode == "warm" else mask_run, str(home.warm), "attach"]
            if mode == "warm":
                home.serve()
            client, master = self._spawn(cmd, {**home.env, warm.POPUP_SWAP_ENV: "1"}, pty=True)
            ready = self._until(master, b"\n").decode().split()
            self.assertEqual((ready[0], ready[2]), ("READY", "0" if mode == "warm" else "1"))
            self.addCleanup(subprocess.run, ["kill", "-9", ready[1]], stderr=subprocess.DEVNULL)
            if mode == "cold":
                client.send_signal(signal.SIGHUP)
            os.write(master, b"swap\n")
            self.assertEqual(client.wait(), 0)
            os.write(master, b"ping\n")
            self.assertIn(b"PONG", self._until(master, b"PONG"))
            os.write(master, b"quit\n")
        client, master = self._spawn([*PY, str(home.warm), "attach"], {**home.env, warm.POPUP_SWAP_ENV: "1"}, pty=True)
        self._until(master, b"READY")
        client.send_signal(signal.SIGTERM)
        self.assertEqual(client.wait(), 128 + signal.SIGTERM)
        env = {warm.POPUP_SWAP_ENV: "1", warm.POPUP_REATTACH_ENV: "x", warm.RELEASE_ENV: "9"}
        with patch.dict(os.environ, env), patch.object(warm.os, "posix_spawn") as sp:
            warm._start(str(repo))
        self.assertFalse(env.keys() & sp.call_args.args[2].keys())


if __name__ == "__main__":
    unittest.main()
