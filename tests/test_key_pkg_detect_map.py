"""Linux package manager detection, mapping, and installed/missing queries via tools/pkg.sh."""

import os, subprocess, tempfile, unittest
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "tools/pkg.sh"
MGRS = ("apt", "dnf", "pacman", "zypper")
MAPS = {
    "gh": ("gh", "gh", "github-cli", "gh"), "cron": ("cron", "cronie", "cronie", "cronie"),
    "bwrap": ("bubblewrap",) * 4, "nodejs": ("nodejs npm",) * 4, "docker": ("docker.io", "docker", "docker", "docker"),
    "python3": ("python3", "python3", "python", "python3"), "imagemagick": ("imagemagick", "ImageMagick", "imagemagick", "ImageMagick"),
    "ssh-client": ("openssh-client", "openssh-clients", "openssh", "openssh-clients"),
    "openssh-server": ("openssh-server", "openssh-server", "openssh", "openssh"),
    "xvfb": ("xvfb", "xorg-x11-server-Xvfb", "xorg-server-xvfb", "xorg-x11-server-extra"),
    "websockify": ("websockify", "python3-websockify", "python-websockify", "python3-websockify"),
    "fonts": ("fonts-dejavu fonts-noto-core fonts-noto-color-emoji",
              "dejavu-sans-fonts google-noto-sans-fonts google-noto-emoji-color-fonts",
              "ttf-dejavu noto-fonts noto-fonts-emoji", "dejavu-fonts noto-sans-fonts noto-coloremoji-fonts"),
}
STUBS = {
    "dpkg-query": '#!/bin/sh\n[ "$1" = -W ] && [ "$2" = \'-f=${Status}\' ] && [ "$3" = -- ] || exit 9\n'
                  'case "$4" in nodejs|-acme) printf "install ok installed" ;; acme-old) printf "deinstall ok config-files" ;; *) exit 1 ;; esac\n',
    **{k: f'#!/bin/sh\n[ "$1" = {f} ] && [ "$2" = -- ] || exit 9\ncase "$3" in nodejs|-acme) exit 0 ;; *) exit 1 ;; esac\n'
       for k, f in (("rpm", "-q"), ("pacman", "-Q"))},
}
BACKENDS = (("apt", "apt-get", "dpkg-query", "openssh-client\nopenssh-server\n"), ("dnf", "dnf", "rpm", "openssh-clients\nopenssh-server\n"),
            ("zypper", "zypper", "rpm", "openssh-clients\nopenssh\n"), ("pacman", "pacman", "pacman", "openssh\n"))


class PkgDetectAndMap(unittest.TestCase):
    def make_bin(self, files):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-pkg-"); self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, spec in files.items():
            body, mode = spec if isinstance(spec, tuple) else (spec, 0o755)
            p = root / name; p.write_text(body); p.chmod(mode)
        return root

    def cli(self, path, *args, cwd=None):
        return subprocess.run([str(PKG), *args], env={"PATH": str(path)}, cwd=cwd, capture_output=True, text=True, timeout=15)

    def src(self, path, code, *args, cwd=None):
        return subprocess.run(["/bin/bash", "-c", f'set -euo pipefail; source "{PKG}"; {code}', *args],
                              env={"PATH": str(path)}, cwd=cwd, capture_output=True, text=True, timeout=15)

    def test_detect_managers_precedence_stale_hash_and_non_regular(self):
        for cmd, want in (("apt-get", "apt"), ("dnf", "dnf"), ("pacman", "pacman"), ("zypper", "zypper")):
            b = self.make_bin({cmd: "#!/bin/sh\n"})
            for r in (self.cli(b, "detect"), self.src(b, "pkg_manager")):
                self.assertEqual((r.returncode, r.stdout), (0, f"{want}\n"), r.stderr)
        b = self.make_bin({"apt-get": ("#!/bin/sh\n", 0o644), "dnf": "#!/bin/sh\n"})
        self.assertEqual(((r := self.cli(b, "detect")).returncode, r.stdout), (0, "dnf\n"))
        self.assertEqual(self.cli(self.make_bin({"apt-get": "#!/bin/sh\n", "dnf": "#!/bin/sh\n"}), "detect").stdout, "apt\n")
        for files in ({"apt-get": ("#!/bin/sh\n", 0o644)}, {}):
            b = self.make_bin(files)
            self.assertEqual((self.cli(b, "detect").returncode, self.src(b, "pkg_manager").returncode), (1, 1))
        # Stale hash entry or executable FIFO earlier on PATH must not hide a valid manager later.
        early, late = self.make_bin({"apt-get": "#!/bin/sh\n"}), self.make_bin({"apt-get": "#!/bin/sh\n", "dnf": "#!/bin/sh\n"})
        both = f"{early}:{late}"
        r = self.src(both, 'hash apt-get; /bin/rm "$1"; pkg_manager', "acme", str(early / "apt-get"))
        self.assertEqual((r.returncode, r.stdout), (0, "apt\n"), r.stderr)
        os.mkfifo(early / "apt-get"); (early / "apt-get").chmod(0o755)
        self.assertEqual(((r := self.cli(both, "detect")).returncode, r.stdout), (0, "apt\n"), r.stderr)

    def test_map_passthrough_invalid_and_nocasematch(self):
        b = self.make_bin({"dnf": "#!/bin/sh\n", "rpm": STUBS["rpm"]})
        for logical, wants in {**MAPS, **{u: (u,) * 4 for u in ("acme", "-acme", "acme:bwrap")}}.items():
            for mgr, want in zip(MGRS, wants):
                r = self.cli(b, "map", mgr, logical)
                self.assertEqual((r.returncode, r.stdout), (0, f"{want}\n"), (mgr, logical, r.stderr))
        for args in (("map", "acme", "gh"), ("map", "", "gh"), ("map", "apt", ""), ("map", "apt")):
            self.assertEqual(self.cli(b, *args).returncode, 1, args)
        for cmd, want in (("pkg_map APT ssh-client", (1, "")), ("pkg_map apt BWRAP", (0, "BWRAP\n")),
                          ("pkg_map pacman GH", (0, "GH\n")), ("pkg_missing acme ACME", (0, "acme\nACME\n"))):
            r = self.src(b, f"shopt -s nocasematch; {cmd}")
            self.assertEqual((r.returncode, r.stdout), want, (cmd, r.stderr))

    def test_installed_missing_dedup_no_glob_and_cli_guard(self):
        empty, work = self.make_bin({}), self.make_bin({"acme-hit": ("", 0o644)})
        self.assertEqual((self.cli(empty, "installed", "acme").returncode, self.cli(empty, "missing", "acme").returncode), (1, 1))
        for args in ((), ("bogus",)):
            r = self.cli(empty, *args); self.assertEqual(r.returncode, 2); self.assertIn("usage:", r.stderr)
        r = subprocess.run(["/bin/bash", "-c", 'set -euo pipefail; source "$0"; declare -F pkg_manager >/dev/null', str(PKG)],
                           env={"PATH": str(empty)}, capture_output=True, text=True, timeout=15)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        for mgr, bin_name, query, want_ssh in BACKENDS:
            b = self.make_bin({bin_name: "#!/bin/sh\n", query: STUBS[query]})
            self.assertEqual([self.cli(b, "installed", p).returncode for p in ("nodejs", "-acme", "acme-old", "")], [0, 0, 1, 1], mgr)
            r = self.cli(b, "missing", "nodejs", "npm", "bwrap", "bubblewrap", "acme-*", cwd=work)
            self.assertEqual((r.returncode, r.stdout), (0, "npm\nbubblewrap\nacme-*\n"), (mgr, r.stderr))
            s = self.src(b, "pkg_installed -acme && ! pkg_installed acme-old && pkg_missing ssh-client openssh-server")
            self.assertEqual((s.returncode, s.stdout), (0, want_ssh), (mgr, s.stderr))


if __name__ == "__main__":
    unittest.main()
