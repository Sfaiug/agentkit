"""A fresh Linux server install without sudo stops before writing anything, and no install exits 0 without Python 3.11+.

On a minimal Debian or Ubuntu machine, creating a non-root account and adding it to the sudo
group still leaves the sudo binary absent; without it every apt-get step fails, and without
Python 3.11+ the linked `ak` exits 127 or fails to import tomllib.  A fresh non-root server
install with no runnable `sudo` on PATH is refused before anything is written to HOME, exit 1;
an existing install (HOME holding .agentkit) or a client install goes on past that gate, skips
sudo without shell errors, and still refuses with exit 1 whenever Python 3.11+ cannot be found
or installed.  A fresh root install with no `sudo` still gets the root refusal first.
"""

import os
import shutil
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home
from test_key_a_refused_first_install_says_what_to_paste import INSTALL_LINE

PYTHONS = ("python3", "python3.11", "python3.12", "python3.13", "python3.14")
FALLBACK_DIRS = ("/usr/local/bin", "/opt/homebrew/bin")
OLD_PYTHON = "#!/bin/sh\n[ \"$1\" = --version ] && { echo 'Python 3.10.12'; exit 0; }\nexit 1\n"
ROOT_REFUSED = ("install.sh: ak installs as a user with sudo, not as root;"
                " make one and become it:\n"
                "  apt-get update && apt-get install -y sudo && useradd -m -s /bin/bash -G sudo ak"
                " && passwd ak && su - ak\n"
                "then, as it, paste ak's install line:\n"
                f"  {INSTALL_LINE}\n")
# own_home's account has no name: its `id -un` prints none (tests/fixtures/installer.py).
SUDO_REFUSED = (lambda p, s, os=__import__("os"), esc={
    7: r"\a", 8: r"\b", 9: r"\t", 10: r"\n", 11: r"\v", 12: r"\f", 13: r"\r",
    27: r"\E", 39: r"\'", 92: r"\\",
}: (
    "install.sh: ak needs sudo to install packages; get it with root's password:\n"
    "  su -l -c 'apt-get update && apt-get install -y sudo && usermod -aG sudo '\\'''\\'''\n"
    "then log out and in again, and run this again:\n  "
    + ("bash " if p.exists() and not os.access(p, os.X_OK) else "")
    + ("$'" + "".join(esc[b] if b in esc else chr(b) if 32 <= b <= 126 else f"\\{b:03o}"
                      for b in s.encode("utf-8", "surrogateescape")) + "'" if "\n" in s
       else s if s and all(c.isascii() and (c.isalnum() or c in "_@:,./-") for c in s)
       else "'" + s.replace("'", "'\\''") + "'") + " --server\n"
))(installer.INSTALL, str(installer.INSTALL))


def usable_python(home, path):
    """True if bash in `home` runs `path` as Python 3.11+, matching install.sh's pick_python()."""
    done = home.run(
        "bash", "-c",
        'cand=$(command -v "$1" 2>/dev/null) || exit 1; '
        '"$cand" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>/dev/null',
        "_", str(path),
    )
    return done.code == 0


def run_without_fallback_python(home, *args):
    """Run install.sh with pick_python()'s absolute fallback paths hidden if they hold Python 3.11+."""
    mask = []
    for folder in FALLBACK_DIRS:
        target = Path(folder)
        if not usable_python(home, target / "python3"):
            continue
        mask.extend(["--tmpfs", folder])
        for entry in target.iterdir():
            if entry.name == "python3":
                continue
            if entry.is_symlink():
                mask.extend(["--symlink", os.readlink(entry), str(entry)])
            elif entry.exists():
                mask.extend(["--ro-bind", str(entry), str(entry)])
    if mask:
        bwrap = shutil.which("bwrap")
        assert bwrap, "bwrap is required to hide a host fallback python3"
        return home.run(bwrap, "--dev-bind", "/", "/", *mask,
                        "--", "bash", str(installer.INSTALL), *args)
    return installer.run(home, *args)


@unittest.skipUnless(sys.platform.startswith("linux"), "a Linux host's install")
class SudoAndPython(unittest.TestCase):
    def fresh(self, *drop, uid=1000):
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        installer.own_home(home, uid)
        if drop:
            installer.without(home, *drop)
        shutil.rmtree(home.path)
        home.path.mkdir()
        return home

    def test_a_fresh_non_root_install_without_sudo_or_python_is_refused_with_home_untouched(self):
        home = self.fresh("sudo", *PYTHONS)
        done = installer.run(home, "--server")
        self.assertEqual((done.code, done.out, done.err), (1, "", SUDO_REFUSED))
        self.assertEqual(list(home.path.iterdir()), [])

    def test_a_non_executable_sudo_on_path_is_refused_even_with_python_present(self):
        home = self.fresh("sudo")
        (home.bin / "sudo").touch(mode=0o644)
        done = installer.run(home, "--server")
        self.assertEqual((done.code, done.out, done.err), (1, "", SUDO_REFUSED))
        self.assertEqual(list(home.path.iterdir()), [])

    def test_a_fresh_root_install_without_sudo_still_gets_the_root_refusal(self):
        home = self.fresh("sudo", *PYTHONS, uid=0)
        done = installer.run(home, "--server")
        self.assertEqual((done.code, done.out, done.err), (1, "", ROOT_REFUSED))
        self.assertEqual(list(home.path.iterdir()), [])

    def test_an_update_without_sudo_goes_on_when_python_is_ready(self):
        home = self.fresh("sudo")
        (home.path / ".agentkit").mkdir()
        done = installer.run(home, "--server")
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertIn("no sudo here; skipping packages", done.err)
        self.assertNotIn("sudo: command not found", done.err)
        self.assertEqual(home.run(str(home.path / ".local/bin/ak"), "--help").code, 0)

    def test_sudo_in_installer_added_path_dirs_is_accepted_for_a_fresh_server_install(self):
        for folder, custom_grok in (
            (".local/bin", False),
            (".npm-global/bin", False),
            (".opencode/bin", False),
            (".grok/bin", False),
            ("bin", True),
        ):
            with self.subTest(folder):
                home = self.fresh("sudo")
                sudo = home.write(f"{folder}/sudo", "#!/bin/sh\nexit 0\n")
                sudo.chmod(0o755)
                if custom_grok:
                    home.env["GROK_BIN_DIR"] = str(sudo.parent)
                done = installer.run(home, "--server")
                self.assertEqual(done.code, 0, done.out + done.err)
                self.assertEqual(home.run(str(home.path / ".local/bin/ak"), "--help").code, 0)

    def test_a_sandbox_install_preserves_local_python_files_and_links_and_refuses_when_unusable(self):
        for kind in ("file", "symlink", "shared"):
            with self.subTest(kind), Home() as home:
                installer.prepare(home)
                (home.bin / "python3.14").symlink_to(sys.executable)
                before = b'#!/bin/sh\nif [ "$1" = --version ]; then echo Python 3.10.12; exit 0; fi\nexit 127\n'
                if kind == "file":
                    python = home.write(".local/bin/python3", before.decode())
                    python.chmod(0o755)
                else:
                    original = home.fake("acme-python", before.decode())
                    local = home.path / ".local"
                    if kind == "shared":
                        shared_local = home.root / "shared-local"
                        shared_local.mkdir()
                        local.symlink_to(shared_local, target_is_directory=True)
                    bin_dir = local / "bin"
                    bin_dir.mkdir(parents=True)
                    python = bin_dir / "python3"
                    python.symlink_to(original)
                done = installer.run(home, "--client", "acme-box")
                self.assertEqual(done.code, 1, done.out + done.err)
                self.assertIn("install.sh: ak needs python 3.11 or newer; python3 here is Python 3.10.12",
                              done.err)
                if kind == "file":
                    self.assertFalse(python.is_symlink())
                    self.assertEqual(python.read_bytes(), before)
                else:
                    self.assertTrue(python.is_symlink())
                    self.assertEqual(python.readlink(), original)

    def test_a_failing_sudo_without_python_exits_nonzero_instead_of_leaving_unusable_ak(self):
        for label, fake_python, expected_ver in (
            ("missing", None, "missing"),
            ("older than 3.11", OLD_PYTHON, "Python 3.10.12"),
        ):
            with self.subTest(label):
                home = self.fresh(*PYTHONS)
                if fake_python is not None:
                    home.fake("python3", fake_python)
                done = run_without_fallback_python(home, "--server")
                self.assertEqual(done.code, 1, done.out + done.err)
                self.assertIn(
                    f"install.sh: ak needs python 3.11 or newer; python3 here is {expected_ver}",
                    done.err,
                )
                self.assertNotIn("summary: server;", done.out)

    def test_a_client_install_without_sudo_requires_python_3_11(self):
        with_py = self.fresh("sudo")
        ok = installer.run(with_py, "--client", "acme-box")
        self.assertEqual(ok.code, 0, ok.out + ok.err)
        self.assertEqual(with_py.run(str(with_py.path / ".local/bin/ak"), "--help").code, 0)

        without_py = self.fresh("sudo", *PYTHONS)
        bad = run_without_fallback_python(without_py, "--client", "acme-box")
        self.assertEqual(bad.code, 1, bad.out + bad.err)
        self.assertIn("install.sh: ak needs python 3.11 or newer; python3 here is missing", bad.err)


if __name__ == "__main__":
    unittest.main()
