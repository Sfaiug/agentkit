"""A login from `Ctrl-b m` runs in the borderless mouse-off popup, then returns cleanly."""

import fcntl, os, pty, re, struct, subprocess, sys, termios, threading, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, SOCKET, Home

URL = "https://example.com/acme/oauth/authorize?" + "x" * 165
MOUSE_OFF = (b"\x1b[?1000l", b"\x1b[?1002l", b"\x1b[?1003l", b"\x1b[?1006l")
MOUSE_ON = (b"\x1b[?1000h", b"\x1b[?1002h", b"\x1b[?1003h", b"\x1b[?1006h")


def until(check, what, bound=20):
    end = time.monotonic() + bound
    while not (got := check()):
        if time.monotonic() > end: raise AssertionError(f"never {what}")
        time.sleep(0.02)
    return got


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class LoginFromCtrlBMRunsPlainWithMouseOff(unittest.TestCase):
    def test_login_and_failed_login_from_ctrl_b_m(self):
        with Home() as home:
            fakes = fakeadapter.install(home, claude="pass"); d = fakes["claude"].dir
            fakes["claude"].script.write_text(
                f"#!/bin/sh\ncase \"$1\" in\n  interactive) echo 'sleep 600' ;;\n"
                f"  usage) echo '{{\"provider\":\"anthropic\",\"meters\":[]}}' ;;\n"
                f"  login-end) echo '{{\"email\":\"acme@example.com\",\"ends\":1}}' ;;\n"
                f"  auth) [ -f '{d}/arm' ] && {{ : >'{d}/auth_on'; while [ ! -f '{d}/auth_go' ]; do sleep 0.02; done; }}\n"
                f"    echo 'ok; logged in as acme@example.com' ;;\n"
                f"  login) if [ ! -f '{d}/done' ]; then printf '%s\\nPASTE_CODE:\\n' '{URL}'; read -r c; printf '%s' \"$c\" >'{d}/done'\n"
                f"    else echo 'LOGIN_FAILED_DETAIL'; exit 1; fi ;;\nesac\n")
            fakes["claude"].script.chmod(0o755); home.fake("claude", "#!/bin/sh\nexec sleep 600\n")
            akconfig.write(home, ["opus"], workers=["opus"])
            home.write(".agentkit/state/logins.json", {"anthropic": {"default": {"email": "acme@example.com", "ends": 1}}})
            done = home.ak("orch", "acme", "--model", "opus", "--workers", "opus", tty=True, env={"NO_COLOR": None})
            self.assertEqual(done.code, 0, done.err)
            pane = home.tmux("list-panes", "-t", "=acme", "-F", "#{pane_id}").out.strip()
            mouse = lambda: home.tmux("show-options", "-Av", "-t", "acme", "mouse").out.strip()
            master, slave = pty.openpty(); fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
            out = bytearray(); text = lambda a: re.sub(rb"\x1b\[[0-9;?]*[A-Za-z]", b"", bytes(out[a:]))
            def drain():
                try:
                    while chunk := os.read(master, 65536): out.extend(chunk)
                except OSError: pass
            threading.Thread(target=drain, daemon=True).start()
            env = {**home.env, "TERM": "xterm-256color"}; env.pop("NO_COLOR", None)
            client = subprocess.Popen([REAL_TMUX, "-L", SOCKET, "attach", "-t", "=acme"], stdin=slave, stdout=slave, stderr=slave,
                                      env=env, preexec_fn=lambda: (os.setsid(), fcntl.ioctl(0, termios.TIOCSCTTY, 0)))
            os.close(slave); self.addCleanup(os.close, master); self.addCleanup(lambda: (client.kill(), client.wait()))
            until(lambda: b"Ctrl-b m" in text(0), "seat status bar")
            at = len(out); os.write(master, b"\x02m")
            until(lambda: b"c config" in text(at) and b"esc leave" in text(at), "popup menu")
            at = len(out); os.write(master, b"c")
            until(lambda: b"Subscriptions" in text(at) and b"esc back" in text(at), "config screen")
            at = len(out); os.write(master, b"\x1b[B\x1b[B\r")
            until(lambda: b"config \xc2\xb7 subscriptions" in text(at) and b"log in again" in text(at), "subscriptions screen")
            # 1. Successful login: plain popup, mouse off during login and slow auth check, contiguous URL
            at = len(out); os.write(master, b"\r"); until(lambda: b"PASTE_CODE:" in text(at), "login prompt")
            seen = bytes(out[at:])
            self.assertTrue(all(s in seen for s in MOUSE_OFF) and mouse() == "off" and URL.encode() in seen)
            (d / "arm").touch(); at_auth = len(out); os.write(master, b"code-123\r")
            until(lambda: (d / "auth_on").exists() and b"checking the Claude Code login" in text(at_auth), "slow auth check")
            self.assertEqual(mouse(), "off"); self.assertFalse(any(s in bytes(out[at_auth:]) for s in MOUSE_ON))
            at_back = len(out); (d / "auth_go").touch()
            until(lambda: b"config \xc2\xb7 subscriptions" in text(at_back) and mouse() == "on", "return to subscriptions")
            self.assertEqual((d / "done").read_text().strip(), "code-123")
            self.assertTrue(all(s in bytes(out[at_back:]) for s in (b"\x1b[?1000h", b"\x1b[?1006h")))
            # 2. Failed login: pause() on plain popup, then return with failure note and mouse back on
            (d / "arm").unlink(); at = len(out); os.write(master, b"\r")
            until(lambda: b"LOGIN_FAILED_DETAIL" in text(at) and b"esc back" in text(at), "failed login pause")
            self.assertEqual(mouse(), "off"); at_back = len(out); os.write(master, b"\x1b")
            until(lambda: b"sign-in did not finish" in text(at_back) and mouse() == "on", "return after failed login")
            self.assertTrue(all(s in bytes(out[at_back:]) for s in (b"\x1b[?1000h", b"\x1b[?1006h")))
            # 3. Clean Esc close all the way out of the popup
            for expect, what in ((b"Subscriptions", "back to config"), (b"esc leave", "back to menu")):
                at = len(out); os.write(master, b"\x1b"); until(lambda e=expect, a=at: e in text(a), what)
            os.write(master, b"\x1b")
            until(lambda: not home.tmux("show-options", "-pqv", "-t", pane, "@ak_floats").out.strip(), "popup closed")
            self.assertEqual((mouse(), home.tmux("show-options", "-qv", "-t", "acme", "@ak_mouse_off").out.strip()), ("on", ""))


if __name__ == "__main__": unittest.main()
