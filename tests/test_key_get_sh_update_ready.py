"""A fresh install by get.sh is one ak updates: a clean main at origin/live's commit, its clone's
post-checkout hook told of a new checkout, and one cut off made whole on retry.
A Linux user without Git, sudo or a sudo that lets them in is told the line root runs to
install both and let them in, by their own login name, which keeps an administrator's own wheel
policy."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

GET = (Path(__file__).resolve().parents[1] / "get.sh").read_text()


def script(path, body):
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


class UpdateReady(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.dir = self.home / "agentkit"
        self.env = dict(HOME=str(self.home), PATH=os.environ["PATH"], AK_TTY="", GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_CONFIG_NOSYSTEM="1", AK_REPO_URL=str(self.home / "remote.git"))

    def git(self, *args):
        return subprocess.check_output(["git", *args], env=self.env, cwd=self.home, text=True).strip()

    def get(self, status=0, **env):
        result = subprocess.run(["/bin/sh", "-s"], input=GET, cwd=self.home, env={**self.env, **env},
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def remote(self, *branches):
        src = self.home / "src"
        self.git("init", "-q", "-b", branches[0], src)
        for branch in branches:
            self.git("-C", src, "checkout", "-qB", branch)
            script(src / "install.sh", f"echo {branch}")
            self.git("-C", src, "add", "install.sh")
            self.git("-C", src, "-c", "user.name=Acme", "-c", "user.email=acme@example.org", "commit", "-qm", branch)
        self.git("clone", "-q", "--bare", src, self.home / "remote.git")

    def assert_main_at_live(self):
        hooks = self.home / "hooks"
        hooks.mkdir()
        script(hooks / "post-checkout", 'echo "$@" >> "$HOME/checkouts"')
        cfg = self.home / ".gitconfig"
        cfg.write_text('[core]\n\tautocrlf = true\n[includeIf "gitdir:~/agentkit/"]\n\tpath = ~/.gitconfig-ak\n')
        (self.home / ".gitconfig-ak").write_text(f"[core]\n\tautocrlf = false\n\thooksPath = {hooks}\n")
        self.env["GIT_CONFIG_GLOBAL"] = str(cfg)
        self.assertEqual(self.get().stdout, "live\n")
        old, new, kind = (self.home / "checkouts").read_text().split()
        self.assertEqual((old, new, kind), ("0" * len(old), self.git("-C", self.dir, "rev-parse", "HEAD"), "1"))
        self.assertEqual(self.git("-C", self.dir, "for-each-ref", "--format=%(refname:short)", "refs/heads"), "main")
        self.assertEqual(self.git("-C", self.dir, "symbolic-ref", "--short", "HEAD"), "main")
        self.assertEqual(self.git("-C", self.dir, "rev-parse", "HEAD"), self.git("-C", self.dir, "rev-parse", "origin/live"))
        self.assertEqual(self.git("-C", self.dir, "status", "--porcelain", "--untracked-files=normal"), "")

    def test_main_and_live(self):
        self.remote("main", "live")
        self.assert_main_at_live()
        self.assertEqual(self.git("-C", self.dir, "rev-parse", "--abbrev-ref", "main@{upstream}"), "origin/main")

    def test_live_alone(self):
        self.remote("live")
        self.assert_main_at_live()

    def test_a_download_cut_off_is_made_again(self):
        self.remote("main", "live")
        git, path = shutil.which("git"), self.env["PATH"]
        for step in ("clone", "reset"):
            script(self.bin / "git", f'case " $* " in *" {step} "*) for to; do :; done\n'
                   f'[ {step} = reset ] || mkdir -p "$to/.git"; kill -9 "$PPID"; exit;; esac; exec {git} "$@"')
            self.get(status=-9, PATH=f"{self.bin}{os.pathsep}{path}")
            self.assertEqual(self.get().stdout, "live\n")
            shutil.rmtree(self.dir)

    def test_a_checkout_cut_off_leaves_whole_files_in_place_on_retry(self):
        self.remote("main", "live")
        hooks = self.home / "hooks"
        hooks.mkdir()
        script(hooks / "post-checkout", 'echo "# local" >> install.sh; exit 1')
        self.get(status=1, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.hooksPath", GIT_CONFIG_VALUE_0=str(hooks))
        self.assertEqual(self.get().stdout, "live\n")
        self.assertIn("# local", (self.dir / "install.sh").read_text())

    def test_a_directory_name_at_the_filesystem_limit(self):
        self.remote("main", "live")
        target = self.home / ("a" * os.pathconf(self.home, "PC_NAME_MAX"))
        self.assertEqual(self.get(AK_INSTALL_DIR=str(target)).stdout, "live\n")
        self.assertTrue((target / "install.sh").is_file())

    def test_another_download_finishing_first_stays_clean(self):
        self.remote("main", "live")
        (self.home / "get.sh").write_text(GET)
        script(self.bin / "mv", 'export PATH="$ORIGINAL"\nsh get.sh || exit 1\nexec mv "$@"')
        path = self.env["PATH"]
        self.assertEqual(self.get(status=1, PATH=f"{self.bin}:{path}", ORIGINAL=path).stdout, "live\n")
        self.assertEqual(self.git("-C", self.dir, "status", "--porcelain"), "")
        self.assertEqual(list(self.home.glob("agentkit*")), [self.dir])

    def test_a_named_ref_is_kept(self):
        self.remote("main", "live")
        self.assertEqual(self.get(AK_REF="live").stdout, "live\n")
        self.assertEqual(self.git("-C", self.dir, "symbolic-ref", "--short", "HEAD"), "live")

    def test_root_installs_sudo_and_git(self):
        sed = shutil.which("sed")
        (self.bin / "install").symlink_to(shutil.which("install"))
        self.env.update(PATH=str(self.bin), ACCOUNT="acme\\o'neil qa")
        script(self.bin / "uname", "echo Linux")
        script(self.bin / "id", 'case "$*" in -u) echo 1000;; -un) printf "%s\\n" "$ACCOUNT";; *) echo mallory;; esac')
        # root's /etc is this test's HOME
        script(self.bin / "su", '[ "$1 $2" = "-l -c" ] && exec /bin/sh -c "$(printf "%s\\n" "$3" | ' + sed + ' "s|/etc/|$HOME/|g")"')
        for name in ("apt-get", "dnf", "pacman", "zypper", "groupadd"):
            script(self.bin / name, 'printf "%s\\n" "${0##*/} $*" >> "$HOME/log"')
        script(self.bin / "usermod", 'printf "usermod %s %s %s <%s>\\n" "$@" >> "$HOME/log"')
        policy = self.home / "sudoers.d" / "wheel"
        policy.parent.mkdir()

        def state():
            if policy.is_symlink():
                return os.readlink(policy)
            return policy.exists() and (policy.read_text(), oct(policy.stat().st_mode & 0o777))
        wheel = ("Defaults:%wheel !targetpw\n%wheel ALL=(ALL:ALL) ALL\n", "0o440")
        for manager, commands, group, written in [
            ("apt-get", ["apt-get update", "apt-get install -y sudo git"], "sudo", False),
            ("dnf", ["dnf install -y sudo git"], "wheel", False),
            ("pacman", ["pacman -Syu --noconfirm --needed sudo git", "groupadd -f wheel"], "wheel", wheel),
            ("zypper", ["zypper --non-interactive install sudo git", "groupadd -f wheel"], "wheel", wheel),
        ]:
            expected = [*commands, f"usermod -aG {group} -- <acme\\o'neil qa>"]
            # an administrator's own policy, a file or a link whose target is away, stays as it is
            for sudo, kept in [(None, None), ("exit 1", "file"), ("exit 1", "link")]:
                with self.subTest(manager=manager, sudo=sudo, kept=kept):
                    if sudo:
                        script(self.bin / "sudo", sudo)
                    if kept == "file":
                        policy.write_text("%wheel ALL=(root) /usr/bin/true\n")
                    if kept == "link":
                        policy.symlink_to("site-policy")
                    before = state()
                    lines = self.get(status=1).stderr.splitlines()
                    self.assertFalse(self.dir.exists())
                    self.assertFalse((self.home / "log").exists())
                    self.assertEqual(lines[-1], "  curl -fsSL https://agorsy.com/install | sh")
                    su = [line.strip() for line in lines if line.startswith("  su -l -c '")]
                    self.assertEqual(len(su), 1, lines)
                    subprocess.run(["/bin/sh", "-c", su[0]], env=self.env, cwd=self.home, check=True)
                    self.assertEqual((self.home / "log").read_text().splitlines(), expected)
                    self.assertEqual(state(), before or written)
                    (self.home / "log").unlink()
                    policy.unlink(missing_ok=True)
                    (self.bin / "sudo").unlink(missing_ok=True)
            (self.bin / manager).unlink()


if __name__ == "__main__":
    unittest.main()
