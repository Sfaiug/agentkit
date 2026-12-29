"""install.sh makes a home ready for ak: private state, the owner's config kept, ak on PATH.

Every host is made by install.sh, and the menu's update runs it again, so a second run must
change nothing an owner wrote: the shipped config is copied only where there is none, the PATH
line goes in once, above the early return of a non-interactive bashrc (`ssh host ak` reads only
what is above it), and of the per-command links earlier versions left only ak's own go.  A HOME
not the account's own is a sandbox, where no package, harness login or cron is touched; a
client records the server it reaches.  Black-box: install.sh of the checkout `AK_BIN` names
runs from outside in a Home of tests/fixtures/akbin.py, the host's tools the refusing fakes of
tests/fixtures/installer.py.
"""

import os
import shutil
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import Home

BASHRC = ("# the owner's bashrc\ncase $- in\n    *i*) ;;\n      *) return;;\nesac\n"
          "alias ll='ls -l'\n")
HARNESSES = ("claude", "codex", "muse", "grok", "opencode", "agy")
SETUP = {"login", "auth", "install", "setup-token", "update"}


class FreshServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        installer.prepare(home)
        cls.ak_dir = home.path / ".agentkit"
        (cls.ak_dir / "config.toml").unlink()
        cls.ak_dir.chmod(0o755)
        home.write(".bashrc", BASHRC)
        cls.bin = home.path / ".local" / "bin"
        cls.bin.mkdir(parents=True)
        for script in ("tools/notify", "other/bin/ak", "other/bin/orch", ".local/bin/worker"):
            home.write(script, "#!/bin/sh\n")
        links = {"run": installer.CHECKOUT / "bin/run",           # ak's own
                 "usage": home.path / "old-checkout/bin/usage",    # dangling at */bin/usage
                 "orch": home.path / "other/bin/orch",             # in a bin/ that holds ak
                 "notify": home.path / "tools/notify"}             # the owner's own
        for name, target in links.items():
            (cls.bin / name).symlink_to(target)
        cls.before = int(time.time())
        cls.first = installer.run(home)
        cls.stamp = cls.ak_dir / "state" / "installed-at"
        cls.stamped = cls.stamp.read_text()
        cls.stamp.write_text("1000\n")         # what no second run's clock could write
        cls.shipped = (cls.ak_dir / "config.toml").read_text()
        cls.shipped_mode = (cls.ak_dir / "config.toml").stat().st_mode & 0o777
        (cls.ak_dir / "config.toml").write_text("# the owner's own\nmax_runs = 2\n")
        cls.second = installer.run(home)

    def test_both_runs_succeed(self):
        for done in (self.first, self.second):
            self.assertEqual(done.code, 0, done.out + done.err)

    def test_a_sandbox_home_installs_no_package_harness_login_or_cron(self):
        for tool in ("sudo", "apt-get", "brew", "npm", "dpkg", "curl", "tailscale", "crontab",
                     "systemctl", "launchctl", "gh"):
            self.assertEqual(self.home.calls(tool), [], tool)
        for harness in HARNESSES:
            asked = [call for call in self.home.calls(harness) if SETUP & set(call)]
            self.assertEqual(asked, [], harness)

    def test_ak_s_state_directories_are_private(self):
        for name in ("", "state", "secrets", "tmp", "env", "runs", "wt", "work"):
            with self.subTest(name or ".agentkit"):
                self.assertEqual((self.ak_dir / name).stat().st_mode & 0o777, 0o700)

    def test_the_shipped_config_is_copied_once_and_never_written_over(self):
        self.assertEqual(self.shipped, (installer.CHECKOUT / "config.default.toml").read_text())
        self.assertEqual(self.shipped_mode, 0o600)
        self.assertEqual((self.ak_dir / "config.toml").read_text(),
                         "# the owner's own\nmax_runs = 2\n")

    def test_ak_on_path_is_a_link_to_the_program(self):
        self.assertEqual(os.readlink(self.bin / "ak"), str(installer.CHECKOUT / "bin" / "ak"))

    def test_only_the_old_per_command_links_that_were_ak_s_go(self):
        self.assertEqual(sorted(path.name for path in self.bin.iterdir()),
                         ["ak", "notify", "worker"])
        self.assertEqual(os.readlink(self.bin / "notify"), str(self.home.path / "tools/notify"))

    @unittest.skipUnless(sys.platform.startswith("linux"), "a Mac's install writes zsh files")
    def test_the_path_line_sits_once_above_the_bashrc_s_early_return(self):
        text = (self.home.path / ".bashrc").read_text()
        lines = text.splitlines()
        exports = [i for i, line in enumerate(lines)
                   if line.startswith("export PATH=") and "$HOME/.local/bin" in line]
        self.assertEqual(len(exports), 1, text)
        self.assertLess(exports[0], lines.index("      *) return;;"))
        self.assertIn(BASHRC, text)
        # what `ssh host ak` gets: a shell that is not interactive and reads the bashrc
        found = self.home.run("bash", "-c", '. "$HOME/.bashrc"; command -v ak')
        self.assertEqual(found.out, f"{self.bin / 'ak'}\n", found.err)
        profile = (self.home.path / ".profile").read_text()
        self.assertEqual(profile.count("$HOME/.local/bin"), 1, profile)

    def test_an_install_from_a_named_account_s_seat_sets_up_the_usual_logins(self):
        with Home() as home:
            installer.prepare(home)
            done = home.run("bash", str(installer.INSTALL), "--server",
                            env={"AGENTKIT_ACCOUNT": "work"})
            self.assertEqual(done.code, 0, done.out + done.err)
            self.assertTrue((home.path / ".grok/hooks/agentkit.json").is_file())
            self.assertIn("auto_update = false", (home.path / ".grok/config.toml").read_text())
            self.assertEqual(list(home.path.glob(".*-work")), [])

    def test_a_server_records_when_it_was_installed(self):
        self.assertRegex(self.stamped, r"^\d+\n$")
        self.assertLessEqual(self.before, int(self.stamped))
        self.assertTrue((self.home.path / "code").is_dir())

    def test_a_second_install_leaves_the_stamp_as_it_was(self):
        self.assertEqual(self.stamp.read_text(), "1000\n")


class SpacedHome(unittest.TestCase):
    def test_a_home_whose_path_holds_a_space_gets_the_path_line(self):
        home = Home()
        self.addCleanup(home.close)
        installer.prepare(home)
        home.path = home.path.rename(home.root / "acme user")
        home.env["HOME"] = str(home.path)
        done = installer.run(home, "--server")
        self.assertEqual(done.code, 0, done.out + done.err)
        rc = ".zshrc" if sys.platform == "darwin" else ".bashrc"
        self.assertIn("agentkit PATH", (home.path / rc).read_text())


class Roles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        installer.prepare(cls.home)
        cls.server = cls.home.path / ".agentkit" / "state" / "server"

    def installed(self, *args):
        done = installer.run(self.home, *args)
        self.assertEqual(done.code, 0, done.out + done.err)
        return self.server.read_text() if self.server.exists() else None

    def test_a_client_records_the_alias_it_reaches_and_a_server_removes_it(self):
        self.assertEqual(self.installed("--client", "acme-box"), "acme-box\n")
        self.assertEqual(self.installed(), "acme-box\n")      # remembered
        self.assertEqual(self.installed("--client"), "agentkit\n")
        self.assertIsNone(self.installed("--server"))
        self.assertEqual(self.home.calls("crontab"), [])

    def test_an_unknown_option_or_a_phone_key_with_none_is_refused_with_exit_2(self):
        for args in (("--acme",), ("--phone-key",)):
            with self.subTest(args=args):
                done = installer.run(self.home, *args)
                self.assertEqual(done.code, 2, done.out + done.err)
                self.assertEqual(done.out, "")
                self.assertIn(args[0], done.err)


class RcWriteFailure(unittest.TestCase):
    def test_a_read_only_rc_fails_the_install_without_reporting_it_written(self):
        rc_name = ".zshrc" if sys.platform == "darwin" else ".bashrc"
        cases = (
            ("path", "# acme managed dotfile\n", "PATH line prepended to "),
            ("aliases", "# agentkit PATH (managed by acme)\n",
             "yolo: alias orch and MUSE_NO_AUTO_UPDATE=1 written to "),
        )
        for label, content, claim in cases:
            with self.subTest(step=label):
                with Home() as home:
                    installer.prepare(home)
                    rc = home.write(rc_name, content)
                    rc.chmod(0o444)
                    self.assertFalse(os.access(rc, os.W_OK))
                    done = installer.run(home, "--client", "acme-box")
                    self.assertNotEqual(done.code, 0, done.out + done.err)
                    self.assertNotIn(f"{claim}{rc}", done.out)
                    self.assertEqual(rc.read_text(), content)

    def test_a_short_write_fails_and_keeps_the_complete_staged_copy(self):
        rc_name = ".zshrc" if sys.platform == "darwin" else ".bashrc"
        real_cat = shutil.which("cat", path=os.defpath)
        body = "# acme shell preferences\nexport EDITOR=vim\n" + "# managed environment\n" * 10
        cases = (
            ("path", body, "PATH line prepended to "),
            ("aliases", "# agentkit PATH (managed by acme)\n" + body,
             "yolo: alias orch and MUSE_NO_AUTO_UPDATE=1 written to "),
        )
        for label, initial, claim in cases:
            with self.subTest(step=label):
                with Home() as home:
                    installer.prepare(home)
                    rc = home.write(rc_name, initial)
                    home.fake("cat", (
                        f"#!{sys.executable}\n"
                        "import os, resource, signal, sys\n"
                        f"if os.path.samestat(os.fstat(1), os.stat({str(rc)!r})):\n"
                        "    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)\n"
                        "    resource.setrlimit(resource.RLIMIT_FSIZE, (64, 64))\n"
                        f"os.execv({real_cat!r}, [{real_cat!r}, *sys.argv[1:]])\n"
                    ))
                    done = installer.run(home, "--client", "acme-box")
                    self.assertNotEqual(done.code, 0, done.out + done.err)
                    self.assertNotIn(f"{claim}{rc}", done.out)
                    staged = [p.read_bytes() for p in (home.root / "tmp").iterdir() if p.is_file()]
                    self.assertTrue(any(initial.encode() in copy for copy in staged),
                                    f"expected {initial!r} preserved in {staged!r}")

    def test_an_already_current_read_only_rc_still_succeeds(self):
        rc_name = ".zshrc" if sys.platform == "darwin" else ".bashrc"
        with Home() as home:
            installer.prepare(home)
            first = installer.run(home, "--client", "acme-box")
            self.assertEqual(first.code, 0, first.out + first.err)
            rc = home.path / rc_name
            before = rc.read_text()
            rc.chmod(0o444)
            second = installer.run(home, "--client", "acme-box")
            self.assertEqual(second.code, 0, second.out + second.err)
            self.assertIn(f"yolo: {rc} aliases already current", second.out)
            self.assertEqual(rc.read_text(), before)
            self.assertEqual(list((home.root / "tmp").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
