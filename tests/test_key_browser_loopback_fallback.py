"""A server without Tailscale installs noVNC locally and reports its listening port."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REPO, Home
from test_key_browser_status import BOX, SECRETS, UNIT_DIR, UP, boxed, machine, said


@unittest.skipUnless(BOX and UNIT_DIR.is_dir(), "needs bubblewrap for isolated system units")
class Bootstrap(unittest.TestCase):
    def test_only_a_fresh_install_falls_back_when_tailscale_exits_nonzero(self):
        with Home() as home:
            passwd = home.write("passwd", f"acme:x:{os.getuid()}:{os.getgid()}::{home.path}:/bin/sh\n")
            home.fake("systemctl", '#!/bin/sh\n[ "$1" = show ] || exit 1\necho not-found\n')
            home.fake("sudo", "#!/bin/sh\nexit 0\n")
            home.fake("dpkg-query", "#!/bin/sh\necho 'install ok installed'\n")
            home.write(".local/share/browser-bridge/venv/bin/python", "#!/bin/sh\nexit 0\n").chmod(0o755)
            units = home.path / ".local/share/browser-bridge/rendered-units"
            units.mkdir()
            command = (BOX, "--dev-bind", "/", "/", "--unshare-net", "--ro-bind", str(passwd),
                       "/etc/passwd", "--bind", str(units), str(UNIT_DIR), sys.executable,
                       str(REPO / "browser/bootstrap.py"))
            home.fake("tailscale", "#!/bin/sh\necho 192.168.1.2\n")
            invalid = home.run(*command)
            self.assertEqual(invalid.code, 1, invalid.out + invalid.err)
            self.assertIn("expected an address in 100.64.0.0/10", invalid.err)
            self.assertEqual(list(units.iterdir()), [])

            home.refuse("tailscale")
            first = home.run(*command)
            self.assertEqual(first.code, 0, first.out + first.err)
            self.assertIn("http://127.0.0.1:6080/vnc.html", first.out)
            self.assertIn("Tailscale", first.out + first.err)
            unit = (units / "browser-bridge-novnc.service").read_text()
            self.assertIn(" 127.0.0.1:6080 127.0.0.1:5900\n", unit)

            def check_warning(expected):
                again = home.run(*command, env={"PATH": str(home.bin)})
                self.assertEqual(again.code, 0, again.out + again.err)
                self.assertIn(expected, again.err)
                self.assertIn("existing units and browser sessions left untouched", again.err)

            check_warning("Tailscale IPv4 is unavailable")
            tailscale = home.bin / "tailscale"
            tailscale.chmod(0o600)
            check_warning("[Errno 13] Permission denied: 'tailscale'")
            tailscale.unlink()
            check_warning("[Errno 2] No such file or directory: 'tailscale'")


@unittest.skipUnless(BOX and UNIT_DIR.is_dir(), "needs bubblewrap for isolated system units")
class Listener(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        machine(cls)
        cls.home.write(f"{SECRETS}/browser-bridge-vnc", "TestPassword1234\n")

    def test_login_and_status_use_the_local_listener_even_on_port_5900(self):
        (self.bare / "browser-bridge-novnc.service").write_text(
            "[Service]\nExecStart=/usr/bin/websockify --web=/usr/share/novnc "
            "127.0.0.1:5900 127.0.0.1:5999\n")
        url = "http://127.0.0.1:5900/vnc.html?autoconnect=1&resize=remote"
        login = boxed(self, "login", units=self.bare, installed=UP)
        self.assertEqual(login.code, 0, login.err)
        self.assertIn(url, login.out)
        self.assertIn("localhost", login.out)
        self.assertIn("SSH", login.out)
        self.assertIn("tailnet", login.out)
        self.assertNotIn("Only Tailscale reaches this address", login.out)
        status = boxed(self, "status", units=self.bare, installed=UP, pages=[])
        self.assertEqual(status.code, 0, status.out + status.err)
        self.assertEqual(said(status.out)[0]["novnc"], url)

    def test_tailnet_login_keeps_its_access_note(self):
        login = boxed(self, "login", installed=UP)
        self.assertEqual(login.code, 0, login.err)
        self.assertIn("Only Tailscale reaches this address", login.out)


if __name__ == "__main__":
    unittest.main()
