"""A new terminal finds ak whatever the login shell $SHELL names, and a second install changes no file."""

from pathlib import Path
import shutil
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home


class LoginShellPath(unittest.TestCase):
    def install_twice(self, shell, files=()):
        """Install twice with SHELL=`shell`; check the second run leaves every file byte for byte."""
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        for rel, text in files:
            home.write(rel, text)
        if shell is None:
            home.env.pop("SHELL", None)
        else:
            home.env["SHELL"] = shell
        first = installer.run(home)
        self.assertEqual(first.code, 0, first.out + first.err)
        snapshot = home.tree()
        second = installer.run(home)
        self.assertEqual(second.code, 0, second.out + second.err)
        self.assertEqual(home.tree(), snapshot)
        return home

    def assert_sources_ak(self, home, rc):
        found = home.run("sh", "-c", f'. "$HOME/{rc}"; command -v ak', env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(found.code, 0, found.err)
        self.assertEqual(found.out, f"{home.path / '.local/bin/ak'}\n", found.err)

    def test_zsh_puts_ak_on_path_in_zshrc_and_zprofile(self):
        home = self.install_twice("/usr/bin/zsh")
        self.assert_sources_ak(home, ".zshrc")
        self.assert_sources_ak(home, ".zprofile")
        self.assertFalse((home.path / ".config/fish").exists())

    def test_bash_uses_existing_bash_profile_or_bash_login(self):
        home = self.install_twice(
            "/usr/bin/bash",
            [(".bash_profile", "# owner profile\n"), (".bash_login", "# owner login\n")],
        )
        self.assert_sources_ak(home, ".bashrc")
        self.assert_sources_ak(home, ".bash_profile")
        self.assertIn("# owner profile\n", (home.path / ".bash_profile").read_text())
        self.assertEqual((home.path / ".bash_login").read_text(), "# owner login\n")
        self.assertFalse((home.path / ".config/fish").exists())
        if sys.platform.startswith("linux"):
            self.assertFalse((home.path / ".zshrc").exists())

        login = self.install_twice("/bin/bash", [(".bash_login", "# owner login\n")])
        self.assert_sources_ak(login, ".bash_login")
        self.assertFalse((login.path / ".bash_profile").exists())

    def test_fish_writes_a_conf_d_file_putting_both_dirs_first_on_path(self):
        home = self.install_twice("/usr/bin/fish")
        files = sorted((home.path / ".config/fish/conf.d").glob("*.fish"))
        self.assertEqual(len(files), 1, files)
        cmds = [line.strip() for line in files[0].read_text().splitlines()
                if line.strip() and not line.lstrip().startswith("#")]
        matches = [line for line in cmds
                   if ".local/bin" in line and ".npm-global/bin" in line
                   and line.index(".local/bin") < line.index(".npm-global/bin")
                   and ("fish_add_path" in line or "PATH" in line)]
        self.assertEqual(len(matches), 1, cmds)
        if fish := shutil.which("fish"):
            env = {"PATH": "/usr/bin:/bin"}
            found = home.run(fish, "-c", "command -v ak", env=env)
            self.assertEqual(found.out, f"{home.path / '.local/bin/ak'}\n", found.err)
            nested = home.run(fish, "-c", "fish -c 'string join \\n -- $PATH'", env=env)
            entries = nested.out.splitlines()
            self.assertEqual(entries[0], str(home.path / ".local/bin"), entries)
            self.assertEqual(entries.count(str(home.path / ".local/bin")), 1, entries)
        if sys.platform.startswith("linux"):
            self.assertFalse((home.path / ".zshrc").exists())

    def test_other_or_empty_shell_writes_todays_files_only(self):
        for shell in ("", None, "/bin/tcsh"):
            with self.subTest(shell=shell):
                home = self.install_twice(shell)
                rcs = (".zshrc", ".zprofile") if sys.platform == "darwin" else (".bashrc", ".profile")
                for rc in rcs:
                    self.assert_sources_ak(home, rc)
                self.assertFalse((home.path / ".config/fish").exists())
                self.assertFalse((home.path / ".bash_profile").exists())
                if sys.platform.startswith("linux"):
                    self.assertFalse((home.path / ".zshrc").exists())


if __name__ == "__main__":
    unittest.main()
