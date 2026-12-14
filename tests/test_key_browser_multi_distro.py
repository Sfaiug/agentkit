"""Exercise the real package helper with only the test's tools on PATH."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import AK, REPO, Home
from test_key_browser_status import BOX, UNIT_DIR

BOOT = REPO / "browser/bootstrap.py"
QUERY = """#!/bin/bash
echo "${0##*/} $*" >> "$HOME/log"
[[ ${!#} != chromium || -f "$HOME/installed" ]] || exit 1
echo 'install ok installed'
"""


@unittest.skipUnless(BOX and UNIT_DIR.is_dir(), "needs bubblewrap for isolated system units")
class BrowserPackages(unittest.TestCase):
    def setUp(self):
        home = self.home = self.enterContext(Home())
        home.write("browser.py", "")  # A project module on PYTHONPATH must not shadow the installer.
        passwd = home.write("passwd", f"acme:x:{os.getuid()}:{os.getgid()}::{home.path}:/bin/sh\n")
        self.root = home.path / ".local/share/browser-bridge"
        units = self.root / "rendered-units"
        units.mkdir(parents=True)
        self.chromium = units / "browser-bridge-chromium.service"
        self.log = home.path / "log"
        self.box = (BOX, "--dev-bind", "/", "/", "--unshare-net", "--ro-bind", passwd, "/etc/passwd",
                    "--bind", units, UNIT_DIR, "--tmpfs", "/usr/share")
        for path in ("/usr/bin/chromium", "/usr/bin/chromium-browser"):
            if os.path.isfile(path):
                self.box += ("--ro-bind", passwd, path)
        (home.bin / "python3").symlink_to(sys.executable)
        home.fake("chromium", "#!/bin/sh\nexit 1\n")
        home.fake("rpm", QUERY)
        home.fake("tailscale", "#!/bin/sh\necho 100.64.0.7\n")
        home.fake("systemctl", """#!/bin/sh
case "$1" in show) echo not-found ;; is-active) echo active ;; *) exit 1 ;; esac
""")
        home.fake("sudo", """#!/bin/sh
echo "sudo $*" >> "$HOME/log"
case "$2" in dnf|zypper|env) > "$HOME/installed" ;; esac
""")
        home.write(".local/share/browser-bridge/venv/bin/python", "#!/bin/sh\nexit 0\n").chmod(0o755)

    def check(self, *command, code=0):
        done = self.home.run(*self.box, *command, env={"PATH": str(self.home.bin), "PYTHONPATH": "."})
        self.assertEqual(done.code, code, done.out + done.err)
        return done.out + done.err

    def test_debian_preflight_and_chromium(self):
        self.home.fake("dpkg-query", QUERY)
        self.home.fake("dnf", QUERY)
        self.check(sys.executable, BOOT)
        log = self.log.read_text().splitlines()
        self.assertEqual(log[0], "sudo -n true")
        self.assertIn("sudo -n apt-get update", log)
        self.assertIn(b"\nExecStart=/usr/bin/chromium --", self.chromium.read_bytes())

    def test_fedora_fresh_then_repair_from_installed_copy(self):
        self.home.fake("dnf", QUERY)
        self.check(sys.executable, BOOT)
        self.assertEqual((self.root / "pkg.sh").stat().st_mode & 0o777, 0o755)
        self.assertIn(b"\nExecStart=/usr/bin/chromium-browser --", self.chromium.read_bytes())
        (self.home.path / "installed").unlink()
        self.assertIn("already installed", self.check(sys.executable, self.root / "bootstrap.py"))
        log = self.log.read_text()
        self.assertEqual(log.count("sudo -n dnf install -y -- chromium\n"), 2)
        self.assertEqual(log.count("rpm -q --whatprovides -- dejavu-sans-fonts\n"), 4)
        self.assertEqual(log.count("sudo -n systemctl restart"), 1)

    def test_opensuse(self):
        (self.home.bin / "systemctl").unlink()
        self.home.fake("zypper", QUERY)
        self.check(AK, "browser", "install")
        log = self.log.read_text()
        self.assertIn("sudo -n zypper --non-interactive install -- chromium\n", log)
        for package in ("xorg-x11-server-Xvfb", "python3-websockify", "ImageMagick"):
            self.assertEqual(log.count(f"rpm -q --whatprovides -- {package}\n"), 2)

    def test_arch_refuses_before_installing_anything(self):
        self.home.fake("pacman", QUERY)
        self.assertIn("AUR", self.check(sys.executable, BOOT, code=1))
        self.assertIn("AUR", self.check(AK, "browser", "install", code=2))
        log = self.log.read_text()
        self.assertEqual(log.count("pacman -Q -- xorg-server-xvfb\n"), 2)
        self.assertNotRegex(log, "novnc|websockify|pacman -S")


if __name__ == "__main__":
    unittest.main()
