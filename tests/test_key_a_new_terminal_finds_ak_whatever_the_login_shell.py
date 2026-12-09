"""A new terminal finds ak whatever the login shell $SHELL names, and a second install changes no file."""

from pathlib import Path
import shutil, sys, unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home


class LoginShellPath(unittest.TestCase):
    def install_twice(self, shell, files=(), link=None):
        """Install twice with SHELL=`shell`; check the second run leaves every file byte for byte."""
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        for rel, text in files:
            home.write(rel, text)
        if link:
            (home.path / link[0]).parent.mkdir(parents=True, exist_ok=True)
            (home.path / link[0]).symlink_to(home.path / link[1])
        home.env["SHELL"] = shell
        first = installer.run(home)
        self.assertEqual(first.code, 0, first.out + first.err)
        snapshot = home.tree()
        second = installer.run(home)
        self.assertEqual(second.code, 0, second.out + second.err)
        self.assertEqual(home.tree(), snapshot)
        return home

    def assert_sources_ak(self, home, *rcs):
        for rc in rcs:
            found = home.run("sh", "-c", f'. "$HOME/{rc}"; command -v ak', env={"PATH": "/usr/bin:/bin"})
            self.assertEqual(found.code, 0, found.err)
            self.assertEqual(found.out, f"{home.path / '.local/bin/ak'}\n", found.err)

    def assert_absent(self, home, *rels):
        for rel in rels:
            self.assertFalse((home.path / rel).exists(), rel)

    def test_zsh_puts_ak_on_path_in_zshrc_and_zprofile(self):
        home = self.install_twice("/usr/bin/zsh")
        self.assert_sources_ak(home, ".zshrc", ".zprofile")
        self.assert_absent(home, ".config/fish")

    def test_bash_uses_existing_bash_profile_or_bash_login(self):
        home = self.install_twice(
            "/usr/bin/bash", [(".bash_profile", "# owner\n"), (".bash_login", "# login\n")])
        self.assert_sources_ak(home, ".bashrc", ".bash_profile")
        self.assertIn("# owner\n", (home.path / ".bash_profile").read_text())
        self.assertEqual((home.path / ".bash_login").read_text(), "# login\n")
        self.assert_absent(home, ".config/fish", *([".zshrc"] if sys.platform.startswith("linux") else []))
        login = self.install_twice("/bin/bash", [(".bash_login", "# login\n")])
        self.assert_sources_ak(login, ".bash_login")
        self.assert_absent(login, ".bash_profile")

    def test_fish_conf_d_sets_both_dirs_first_and_keeps_existing_file(self):
        home = self.install_twice("/usr/bin/fish")
        files = sorted((home.path / ".config/fish/conf.d").glob("*.fish"))
        self.assertEqual(len(files), 1, files)
        cmds = [line.strip() for line in files[0].read_text().splitlines()
                if line.strip() and not line.lstrip().startswith("#")]
        matches = [line for line in cmds if ".local/bin" in line and ".npm-global/bin" in line
                   and line.index(".local/bin") < line.index(".npm-global/bin") and "PATH" in line]
        self.assertEqual(len(matches), 1, cmds)
        if fish := shutil.which("fish"):
            env = {"PATH": "/usr/bin:/bin", "FISH": fish}
            found = home.run(fish, "-c", "command -v ak", env=env)
            self.assertEqual(found.out, f"{home.path / '.local/bin/ak'}\n", found.err)
            nested = home.run(fish, "-c", '"$FISH" -c \'printf "%s\\n" $PATH\'', env=env)
            self.assertEqual(nested.code, 0, nested.err)
            entries, ak_bin = nested.out.splitlines(), str(home.path / ".local/bin")
            self.assertEqual((entries[0], entries.count(ak_bin)), (ak_bin, 1), entries)
        if fish:
            self.assertEqual((entries[1], entries.count(str(home.path / ".npm-global/bin"))),
                             (str(home.path / ".npm-global/bin"), 1), entries)
        self.assert_absent(home, *([".zshrc"] if sys.platform.startswith("linux") else []))
        rel = ".config/fish/conf.d/agentkit.fish"
        for symlink in (False, True):
            kept = self.install_twice(
                "/usr/bin/fish", [(("dotfiles/ed.fish" if symlink else rel), "set -gx EDITOR vi\n")],
                link=(rel, "dotfiles/ed.fish") if symlink else None)
            self.assertEqual((kept.path / rel).is_symlink(), symlink)
            self.assertIn("set -gx EDITOR vi\n", (kept.path / rel).read_text())

    def test_other_or_empty_shell_writes_todays_files_only(self):
        rcs = (".zshrc", ".zprofile") if sys.platform == "darwin" else (".bashrc", ".profile")
        absent = (".config/fish", ".bash_profile", *([".zshrc"] if sys.platform.startswith("linux") else []))
        for shell in ("", None, "/bin/tcsh"):
            with self.subTest(shell=shell):
                home = self.install_twice(shell)
                self.assert_sources_ak(home, *rcs)
                self.assert_absent(home, *absent)


if __name__ == "__main__":
    unittest.main()
