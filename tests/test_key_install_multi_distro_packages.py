"""Run install.sh with one Linux package manager and only the tools this machine has."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import LOG, Home
from test_install_needs_sudo_and_python import OLD_PYTHON, PYTHONS

INSTALL = {"dnf": ["install", "-y", "--"], "zypper": ["--non-interactive", "install", "--"],
           "pacman": ["-Syu", "--noconfirm", "--needed", "--"]}
TOOLS = "tmux mosh git gh jq curl rsync crontab bwrap ssh chromium chromium-browser node npm".split()
# The default Python stays old on both RPM systems. On openSUSE even installing the
# first versioned pair leaves the npm wrapper without a working npm.
MANAGER = LOG + """
for pkg do
  case "$pkg" in
    mosh|chromium) [ "{name}" = pacman ] || exit 1 ;;
    python) ln -sf {python} "$HOME/../bin/python3" ;;
    python3.13|python313|python3.12|python312) exit 1 ;;
    python3.11|python311) ln -s {python} "$HOME/../bin/python3.11" ;;
    nodejs) [ "{name}" != pacman ] || echo v20.1.0 >"$HOME/version" ;;
    npm) [ "{name}" != pacman ] || touch "$HOME/npm-ready" ;;
    nodejs22) echo v22.1.0 >"$HOME/version" ;;
    nodejs20) echo v20.1.0 >"$HOME/version" ;;
    npm20) touch "$HOME/npm-ready" ;;
  esac
done
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class LinuxPackages(unittest.TestCase):
    def machine(self, manager, *gone):
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home)
        installer.without(home, "apt-get", *INSTALL, *gone)
        home.refuse(manager, MANAGER)
        home.fake("sudo", f'#!/bin/sh\n[ "$1" = -E ] && [ "$2" = {manager} ] || exit 1\nshift\nexec "$@"\n')
        return home

    def install(self, home, manager, role):
        done = installer.run(home, role)
        self.assertEqual(done.code, 0, done.out + done.err)
        flags = INSTALL[manager]
        calls = home.calls(manager)
        for call in calls:
            self.assertEqual(call[:len(flags)], flags, call)
        return [call[len(flags):] for call in calls], done.err

    def test_servers_install_missing_tools_and_check_the_runtimes_after_each_install(self):
        for manager in INSTALL:
            with self.subTest(manager):
                home = self.machine(manager, *TOOLS, *PYTHONS)
                home.env["AK_PKG_SUDO"] = "acme --tag"
                home.refuse("acme", LOG + f'[ "$2" = {manager} ] || exit 1\nshift\nexec "$@"\n')
                home.fake("python3", OLD_PYTHON)
                home.write("version", "v22.1.0" if manager == "zypper" else "v18.0.0")
                home.fake("node", '#!/bin/sh\ncat "$HOME/version"\n')
                home.refuse("npm", LOG + '[ -f "$HOME/npm-ready" ]\n')
                if manager == "dnf":
                    home.write("npm-ready", "")
                calls, err = self.install(home, manager, "--server")
                self.assertEqual(home.calls("acme"), [["--tag", manager, *c] for c in home.calls(manager)])
                common = "tmux mosh git jq curl rsync cronie bubblewrap chromium".split()
                if manager == "pacman":
                    self.assertEqual(len(calls), 1)
                    self.assertCountEqual(calls[0], common + ["github-cli", "python", "nodejs", "npm"])
                else:
                    self.assertRegex(err, r"note: .*mosh")
                    self.assertRegex(err, r"note: .*chromium")
                    self.assertEqual((home.path / ".local/bin/python3").readlink(), home.bin / "python3.11")
                    versions = (["python3.13", "python3.12", "python3.11"] if manager == "dnf"
                                else ["python313", "python312", "python311"])
                    self.assertEqual([c[0] for c in calls if c[0].startswith("python")], ["python3", *versions])
                    nodes = [["nodejs", "npm"], ["nodejs22", "npm22"]]
                    if manager == "zypper":
                        nodes.append(["nodejs20", "npm20"])
                    self.assertEqual([c for c in calls if c[0].startswith("nodejs")], nodes)
                    self.assertCountEqual(calls, [[p] for p in common + ["gh", "python3", *versions]] + nodes)
                self.assertIn(["--version"], home.calls("npm"))
                self.assertIn(["config", "set", "prefix", str(home.path / ".npm-global")], home.calls("npm"))

    def test_clients_get_only_client_tools_with_the_system_ssh_package(self):
        for manager in INSTALL:
            with self.subTest(manager):
                home = self.machine(manager, *TOOLS)
                calls, _ = self.install(home, manager, "--client")
                ssh = "openssh" if manager == "pacman" else "openssh-clients"
                self.assertCountEqual([p for call in calls for p in call], [ssh, "git", "mosh", "curl", "rsync"])

    def test_missing_mosh_does_not_prevent_an_arch_client_getting_rsync(self):
        home = self.machine("pacman", "mosh", "rsync")
        home.refuse("git")
        home.refuse("pacman", LOG + 'case " $* " in *" mosh "*) exit 1 ;; esac\n')
        calls, err = self.install(home, "pacman", "--client")
        self.assertIn(["rsync"], calls)
        self.assertEqual({p for call in calls for p in call}, {"mosh", "rsync"})
        self.assertRegex(err, r"note: .*mosh")

    def test_ready_server_skips_packages_and_still_gets_tailscale(self):
        home = self.machine("pacman", "tailscale", "chromium")
        for tool in ("git", "mosh", "rsync", "jq", "bwrap", "chromium-browser"):
            home.refuse(tool)
        home.fake("node", "#!/bin/sh\necho v20.0.0\n")
        calls, _ = self.install(home, "pacman", "--server")
        self.assertEqual(calls, [])
        self.assertIn(["-fsSL", "https://tailscale.com/install.sh"], home.calls("curl"))

    def test_unavailable_npm_does_not_run_prefix_setup_through_a_broken_wrapper(self):
        home = self.machine("zypper")
        home.env["AK_PKG_SUDO"] = ""
        home.refuse("sudo")
        home.fake("node", "#!/bin/sh\necho v22.0.0\n")
        home.refuse("npm")
        home.refuse("zypper")
        calls, err = self.install(home, "zypper", "--server")
        self.assertIn(["nodejs20", "npm20"], calls)
        self.assertRegex(err, r"note: .*npm")
        self.assertNotIn("config", [c[0] for c in home.calls("npm")])


if __name__ == "__main__":
    unittest.main()
