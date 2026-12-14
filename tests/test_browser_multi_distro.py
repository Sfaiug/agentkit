"""Both installers check Arch's AUR files at the paths used by the noVNC unit."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
from agentkit import browser, config
from browser import bootstrap
from fixtures.akbin import Home
from test_key_browser_multi_distro import QUERY


class Packages(unittest.TestCase):
    def setUp(self):
        self.home = h = self.enterContext(Home())
        self.enterContext(patch.dict(os.environ, {**h.env, "PATH": str(h.bin)}, clear=True))
        self.enterContext(patch.object(browser, "setup_refusal", return_value=None))
        self.enterContext(patch.object(browser, "unit_states", return_value=None))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))

    def test_unsupported_even_with_apt_get_alone(self):
        self.home.fake("apt-get", QUERY)
        self.assertIsNone(browser.missing_packages())
        browser.install([])
        self.assertIn("packages  no supported package manager on this machine", self.output.getvalue())
        with self.assertRaisesRegex(ValueError, "no supported package manager"):
            bootstrap.ensure_packages()

    def test_arch(self):
        h = self.home
        h.fake("pacman", QUERY)
        html, binary, installed = (h.path / name for name in ("vnc.html", "websockify", "installed"))
        for module, install, error in ((browser, lambda: browser.install([]), config.Error),
                                       (bootstrap, bootstrap.ensure_packages, ValueError)):
            with self.subTest(module=module), patch.multiple(module, NOVNC_HTML=html, WEBSOCKIFY_BIN=binary):
                binary.touch()
                binary.chmod(0o755)
                for package in ("novnc", "python-websockify"):
                    self.assertEqual(module.missing_packages(), ["chromium", package])
                    with self.assertRaisesRegex(error, f"{package}.*AUR"):
                        install()
                    self.assertFalse(installed.exists())
                    html.touch()
                    binary.chmod(0o644)
                binary.chmod(0o755)
                h.fake("sudo", "#!/bin/sh\nexit 0\n")
                with self.assertRaisesRegex(error, "still missing"):
                    install()
                h.fake("sudo", '#!/bin/sh\necho "$*" > "$HOME/installed"\n')
                install()
                self.assertEqual(installed.read_text(), "-n pacman -Syu --noconfirm --needed -- chromium\n")
                self.assertEqual(module.missing_packages(), [])
                installed.unlink()
                html.unlink()


if __name__ == "__main__":
    unittest.main()
