"""A popup menu's `plain` (`agentkit/popup_swap.py`): the whole screen, no border or mouse, and back."""

import fcntl, io, os, pty, re, shlex, shutil, signal, socket, struct, subprocess, sys, tempfile, termios, threading, time, unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]; sys.path[:0] = [str(REPO), str(REPO / "tests")]
from agentkit import config, guard, menu, orch, popup_swap, terminal, warm, watch
from test_warm_menu import Home, UNHURRIED

REAL_TMUX = shutil.which("tmux")
URL = "https://example.com/acme/" + "x" * 175
# the menu: its padding, whether it is the warm server's fork and whether what it runs, a login, opens the
# popup's terminal as /dev/tty, a press, then `plain` twice, a link drawn, the terminal opened and a press in each
MENU = f"URL = {URL!r}\n" + r"""import os, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
from agentkit import popup_swap, terminal, warm
assert warm.CLIENT_FD_ENV not in os.environ or os.environ.get("AK_WARM_COLD")
# its terminal the controlling one, its group in front: tcgetpgrp asks the caller's own alone
tty = lambda: subprocess.run([sys.executable, "-c", "import os, sys; os.close(os.open('/dev/tty', os.O_RDWR)); "
    "sys.exit(os.tcgetpgrp(0) != os.getpgrp())"], stderr=subprocess.DEVNULL).returncode
terminal.screens(popup=True)
for n in (1, 2, 3):
    print(f"menu{n}-pad{terminal._PAD}-{'cold' if os.environ.get('AK_WARM_COLD') else 'warm'}-tty{tty()}", flush=True); os.read(0, 64)
    if n < 3:
        with popup_swap.plain():
            print(URL, f"\033]8;;{URL}\033\\link\033]8;;\033\\", f"plain{n}-pad{terminal._PAD}-tty{tty()}", sep="\n", flush=True); os.read(0, 64)
"""
OFF, ON = b"\x1b[?1006l\x1b[?1000l\x1b[?1002l\x1b[?1003l", b"\x1b[?1006h\x1b[?1000h\x1b[?1002h"


def until(check, what):
    end = time.monotonic() + 20
    while not (got := check()):
        if time.monotonic() > end: raise AssertionError(f"never {what}")
        time.sleep(0.02)
    return got


@unittest.skipUnless(REAL_TMUX and orch.tmux_version() >= orch.FLOATS, "tmux >= 3.3 required")
class Swapped(unittest.TestCase):
    def swap(self, served):
        """`Ctrl-b m` pressed on a real client, its menu taken through `plain` twice and ended."""
        repo = Path(tempfile.mkdtemp(prefix="plain-")); self.addCleanup(shutil.rmtree, repo, True)
        shutil.copytree(REPO / "agentkit", repo / "agentkit", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(REPO / "config.default.toml", repo); (repo / "bin").mkdir(); (repo / "bin" / "ak").write_text(MENU)
        home = Home(self, stamped=False, repo=repo); (home.root / "tmp").mkdir()
        # the caller's PATH, not Home's failing tmux: a tmux shim on it finds the real one there
        env = {**home.env, "PATH": os.environ["PATH"], warm.CLIENT_FD_ENV: "99"}
        if served: home.serve()
        sock, key, unhurried = str(home.root / "t.sock"), home.root / "key.conf", home.root / "unhurried.py"
        unhurried.write_text(UNHURRIED)   # a file: one line binds the key
        tmux = lambda *a: subprocess.run([REAL_TMUX, "-S", sock, *a], env=env, capture_output=True, text=True).stdout.strip()
        tmux("-f", os.devnull, "new-session", "-d", "-s", "s1", "sleep 600"); self.addCleanup(tmux, "kill-server")
        tmux("set", "-g", "mouse", "on"); tmux("set", "-as", "terminal-features", ",*:hyperlinks")
        tmux("set", "-g", "default-shell", shutil.which("dash") or "/bin/sh")   # a shell that forks a lone command
        bare = lambda *a: "exec " + shlex.join([sys.executable, "-S", "-I", *a])   # as orch's popup commands
        with patch.dict(os.environ, env), patch.object(guard, "real", return_value=REAL_TMUX), \
                patch.multiple(config, HOME=home.root / ".agentkit", STATE=home.state, TMP=home.root / "tmp"), \
                patch.object(orch, "popup_command", return_value=bare(str(unhurried), str(home.warm), "attach", "--overlay")), \
                patch.object(orch, "reattach_command", return_value=bare(str(home.warm), "reattach")):
            key.write_text(next(l for l in orch.tmux_conf().read_text().splitlines() if l.startswith("bind-key m ")))
        tmux("source-file", str(key)); pane = tmux("list-panes", "-t", "s1", "-F", "#{pane_id}")
        master, slave = pty.openpty(); fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        out = bytearray()
        def drain():
            try:
                while chunk := os.read(master, 65536): out.extend(chunk)
            except OSError: pass
        threading.Thread(target=drain, daemon=True).start()
        client = subprocess.Popen([REAL_TMUX, "-S", sock, "attach", "-t", "s1"], stdin=slave, stdout=slave, stderr=slave, env=env,
                                  preexec_fn=lambda: (os.setsid(), fcntl.ioctl(0, termios.TIOCSCTTY, 0)))
        os.close(slave); self.addCleanup(os.close, master); self.addCleanup(lambda: (client.kill(), client.wait()))
        until(lambda: b"[s1]" in out, "drawn")   # a key typed before its first draw can be lost
        os.write(master, b"\x02m")
        mouse = lambda: (tmux("show-options", "-qv", "-t", "s1", "mouse"), tmux("show-options", "-qv", "-t", "s1", "@ak_mouse_off"))
        at = 0
        for n in (1, 2, 3):
            until(lambda: f"menu{n}-pad1-{'warm' if served else 'cold'}-tty0".encode() in out[at:], f"menu {n} with its padding")
            self.assertEqual(mouse(), ("", ""))
            if n > 1: self.assertIn(ON, out[at:])   # back from plain, the client reports the mouse again
            at = len(out); os.write(master, b"\r")
            if n == 3: break
            until(lambda: f"plain{n}-pad0-tty0".encode() in out[at:], f"plain {n} without padding")
            seen = bytes(out[at:]); self.assertEqual(mouse(), ("off", "1"))
            self.assertIn(OFF, seen); self.assertNotIn(b"\x1b[?1006h", seen)
            # the link in one run from the top-left cell: no border, no cursor moved within it
            self.assertRegex(seen, rb"\x1b\[H(\x1b\[[0-9;?]*[A-Za-z])*" + re.escape(URL.encode()))
            self.assertRegex(seen, rb"\x1b\]8;[^;]*;" + re.escape(URL.encode()) + rb"\x1b\\link")
            at = len(out); os.write(master, b"\r")
        until(lambda: not tmux("show-options", "-pqv", "-t", pane, "@ak_floats"), "the popup down")
        self.assertEqual(mouse(), ("", ""))

    def test_warm_menu_swaps_to_plain_and_back(self): self.swap(served=True)

    def test_cold_menu_swaps_to_plain_and_back(self): self.swap(served=False)


class Fallback(unittest.TestCase):
    def setUp(self):
        master, slave = os.openpty(); self.addCleanup(os.close, master)
        tty, keys = open(slave, "w"), open(os.dup(slave)); self.addCleanup(tty.close); self.addCleanup(keys.close)
        for p in (patch.object(sys, "stdout", tty), patch.object(sys, "stdin", keys), patch.object(terminal, "_POPUP", True), patch.object(warm, "_RELEASE_FD", None),
                  patch.object(warm, "_CLIENT_CONN", None), patch.dict(os.environ, {popup_swap.SWAP_ENV: "/nowhere"})):
            p.start(); self.addCleanup(p.stop)
        for key in ("TMUX", warm.RELEASE_ENV, terminal.PID_ENV): os.environ.pop(key, None)

    @unittest.skipUnless(REAL_TMUX, "tmux required")
    def test_a_popup_that_cannot_swap_holds_the_session_s_mouse_off(self):
        root = Path(tempfile.mkdtemp(prefix="plain-")); self.addCleanup(shutil.rmtree, root, True)
        base_env = dict(os.environ)
        tmux = lambda *a: subprocess.run([REAL_TMUX, "-S", str(root / "t.sock"), *a], env=base_env, capture_output=True, text=True).stdout.strip()
        tmux("-f", os.devnull, "new-session", "-d", "-s", "s1", "sleep 600"); self.addCleanup(tmux, "kill-server")
        tmux("new-session", "-d", "-s", "s2", "sleep 600")   # the newer: the session tmux finds with no client named
        for s in ("s1", "s2"): tmux("set", "-t", s, "mouse", "on")
        os.environ["TMUX"] = ",".join((str(root / "t.sock"), tmux("display-message", "-p", "#{pid}"), "0"))   # as in a popup
        mouse = lambda: (tmux("show-options", "-qv", "-t", "s1", "mouse"), tmux("show-options", "-qv", "-t", "s1", "@ak_mouse_off"))
        with patch.object(guard, "real", return_value=REAL_TMUX):
            with popup_swap.plain():
                with popup_swap.plain(): self.assertEqual((mouse(), tmux("show-options", "-qv", "-t", "s2", "mouse")), (("off", "1"), "on"))
            self.assertEqual(mouse(), ("on", ""))
            with self.assertRaises(KeyError), popup_swap.plain():
                self.assertEqual(mouse(), ("off", "1")); raise KeyError("acme")
            self.assertEqual(mouse(), ("on", ""))
            # the client ak's key hands the popup, moved to s2 by a seat picked in it: s2's mouse goes
            master, slave = os.openpty(); name = os.ttyname(slave); self.addCleanup(os.close, master)
            client = subprocess.Popen([REAL_TMUX, "-S", str(root / "t.sock"), "attach", "-t", "s1"], stdin=slave, stdout=slave, stderr=slave,
                                      env={"TERM": "xterm"}, preexec_fn=lambda: (os.setsid(), fcntl.ioctl(0, termios.TIOCSCTTY, 0)))
            os.close(slave); self.addCleanup(lambda: (client.kill(), client.wait()))
            until(lambda: tmux("list-clients", "-F", "#{client_pid}") == str(client.pid), "attached")
            tmux("switch-client", "-c", name, "-t", "s2"); os.environ[terminal.PID_ENV] = str(client.pid)
            with popup_swap.plain(): self.assertEqual((mouse(), tmux("show-options", "-qv", "-t", "s2", "mouse")), (("on", ""), "off"))
            self.assertEqual(tmux("show-options", "-qv", "-t", "s2", "mouse"), "on")
            # large inherited env past E2BIG still holds and restores mouse; SIGKILL restores via helper EOF
            os.environ.pop(terminal.PID_ENV, None)
            with patch.dict(os.environ, {f"BIG_{i}": "x" * 100_000 for i in range(25)}):
                with popup_swap.plain(): self.assertEqual(mouse(), ("off", "1"))
            self.assertEqual(mouse(), ("on", ""))
            m2, s2 = os.openpty(); self.addCleanup(os.close, m2)
            code = f"import sys,time;sys.path.insert(0,{str(REPO)!r});from agentkit import guard,popup_swap,terminal;terminal._POPUP=True;guard.real=lambda _:{REAL_TMUX!r}\nwith popup_swap.plain(): print('IN',flush=True); time.sleep(60)\n"
            kid = subprocess.Popen([sys.executable, "-c", code], stdin=s2, stdout=s2, stderr=subprocess.DEVNULL,
                                   env={k: os.environ[k] for k in ("TMUX", "PATH", "HOME") if k in os.environ})
            os.close(s2); self.addCleanup(lambda: (kid.poll() is None and kid.kill(), kid.wait())); buf = bytearray()
            until(lambda: (buf.extend(os.read(m2, 64)) or True) and b"IN" in buf, "child in plain")
            self.assertEqual(mouse(), ("off", "1")); os.kill(kid.pid, signal.SIGKILL); kid.wait()
            until(lambda: mouse() == ("on", ""), "mouse restored after SIGKILL")
            with patch.object(guard, "real", return_value=str(root / "no-tmux")), self.assertRaises(OSError):
                with popup_swap.plain(): self.fail("entered body after helper failure")

    def test_hand_popup_execve_strip_and_closed_terminal(self):
        r, w = os.pipe(); a, b = socket.socketpair()
        for f in (r, w): self.addCleanup(os.close, f)
        self.addCleanup(a.close); self.addCleanup(b.close)
        s2 = (f"import os,sys;sys.path.insert(0,{str(REPO)!r});from agentkit import warm;warm.claim_release();"
              "assert warm.RELEASE_ENV not in os.environ and warm.CLIENT_FD_ENV not in os.environ;"
              "assert not os.get_inheritable(warm._RELEASE_FD) and not os.get_inheritable(warm._CLIENT_CONN.fileno());"
              "warm.finish(7);warm.release_client()")
        s1 = (f"import os,socket,sys;sys.path.insert(0,{str(REPO)!r});from agentkit import warm;"
              f"warm._RELEASE_FD={w};warm._CLIENT_CONN=socket.socket(fileno={b.fileno()});"
              f"os.set_inheritable({w},False);os.set_inheritable({b.fileno()},False);"
              f"os.execve(sys.executable,[sys.executable,'-c',{s2!r}],{{**os.environ,**warm.hand_popup()}})")
        res = subprocess.run([sys.executable, "-c", s1], pass_fds=(w, b.fileno()))
        self.assertEqual((res.returncode, a.recv(1), os.read(r, 1)), (0, b"\x07", b"S"))
        with patch.dict(os.environ, {warm.CLIENT_FD_ENV: "9"}), patch.object(warm.os, "posix_spawn") as sp:
            warm._start(str(REPO))
            for env in (orch.tmux_env(), watch._tick_env(), sp.call_args.args[2]): self.assertNotIn(warm.CLIENT_FD_ENV, env)
        kb = terminal.Keyboard(); self.addCleanup(kb.close)
        with patch.object(popup_swap, "plain", side_effect=OSError("gone")), \
                patch.object(sys, "stdin", io.StringIO()), patch.object(sys, "stdout", io.StringIO()):
            with self.assertRaises(SystemExit) as ctx: menu._adapter_verbs(kb, "claude", ("login",), "Claude")
            self.assertEqual(ctx.exception.code, 1)
        with patch.object(popup_swap, "plain", side_effect=OSError("tty")), self.assertRaises(OSError):
            menu._adapter_verbs(kb, "claude", ("login",), "Claude")

    def test_a_request_the_popup_cannot_go_down_for_is_taken_back(self):
        swap = Path(tempfile.mkdtemp(prefix="swap-")) / "popup-swap-1"; self.addCleanup(shutil.rmtree, swap.parent, True)
        with patch.dict(os.environ, {popup_swap.SWAP_ENV: str(swap)}), patch.object(os, "dup2", side_effect=OSError("acme")), \
                patch.object(warm, "release_client") as release, self.assertRaises(OSError):
            popup_swap._handoff("plain", None, "/tmp/acme.sock", warm)
        release.assert_not_called(); self.assertEqual(list(swap.parent.iterdir()), [])

    def test_outside_tmux_or_a_popup_it_is_nothing(self):
        with patch.object(popup_swap, "_run") as run:
            with popup_swap.plain(): pass
            os.environ["TMUX"] = "/tmp/acme.sock,1,0"
            with patch.object(terminal, "_POPUP", False), popup_swap.plain(): pass
            with patch.object(sys, "stdin", io.StringIO()), patch.object(warm, "can_release", return_value=True), \
                    patch.object(popup_swap, "_handoff") as handoff, popup_swap.plain(): pass   # keys piped in stay the body's
        run.assert_not_called(); handoff.assert_not_called()


if __name__ == "__main__": unittest.main()
