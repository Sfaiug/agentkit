"""openSUSE's Xvfb package, RPM capabilities counted as installed, and Arch installs without partial upgrades via tools/pkg.sh."""

import subprocess, tempfile, unittest
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "tools/pkg.sh"


class PkgDistroFixes(unittest.TestCase):
    def run_pkg(self, bins, *args):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-pkg-"); self.addCleanup(tmp.cleanup); root = Path(tmp.name)
        for name, body in bins.items(): (root / name).write_text(body); (root / name).chmod(0o755)
        r = subprocess.run([str(PKG), *args], env={"PATH": str(root), "LOG": str(root / "log"), "AK_PKG_SUDO": ""}, capture_output=True, text=True, timeout=15)
        return r, (root / "log").read_text() if (root / "log").exists() else ""

    def test_zypper_xvfb_is_the_package_shipping_usr_bin_xvfb(self):
        self.assertEqual(self.run_pkg({}, "map", "zypper", "xvfb")[0].stdout, "xorg-x11-server-Xvfb\n")

    def test_rpm_capability_counts_as_installed(self):
        # python3-websockify exists only as a provide of another package: plain `rpm -q` exits 1 for it.
        rpm = '#!/bin/sh\n[ "$(printf "%s|" "$@")" = "-q|--whatprovides|--|python3-websockify|" ]\n'
        for mgr in ("dnf", "zypper"):
            r, _ = self.run_pkg({mgr: "#!/bin/sh\n", "rpm": rpm}, "missing", "websockify", "acme")
            self.assertEqual((r.returncode, r.stdout), (0, "acme\n"), (mgr, r.stderr))

    def test_pacman_install_upgrades_with_the_sync(self):
        r, log = self.run_pkg({"pacman": '#!/bin/sh\nprintf "%s|" "$@" >> "$LOG"\n'}, "install", "acme")
        self.assertEqual((r.returncode, log), (0, "-Syu|--noconfirm|--needed|--|acme|"), r.stderr)


if __name__ == "__main__":
    unittest.main()
