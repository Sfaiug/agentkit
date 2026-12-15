"""Exercise the piped installer with local Git repositories and a disposable HOME."""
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


class Bootstrap(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.dir = self.home / "agentkit"
        self.repo = self.home / "remote.git"
        self.env = dict(HOME=str(self.home), PATH=os.environ["PATH"], AK_TTY="", AK_REPO_URL=str(self.repo),
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def git(self, *args):
        return subprocess.check_output(["git", *args], env=self.env, cwd=self.home, text=True).strip()

    def fixture(self):
        self.git("init", "-q", "-b", "main", "src")
        src = self.home / "src"
        for branch in ("main", "live"):
            if branch == "live":
                self.git("-C", src, "checkout", "-qb", "live")
            script(src / "install.sh", f"echo {branch}\nprintf '<%s>\\n' \"$@\"")
            self.git("-C", src, "add", "install.sh")
            self.git("-C", src, "-c", "user.name=Acme", "-c", "user.email=acme@example.org",
                     "commit", "-qm", branch)
        self.git("clone", "-q", "--bare", src, self.repo)
        self.git("-C", self.repo, "symbolic-ref", "HEAD", "refs/heads/main")

    def pipe(self, *args, prefix=(), status=0, **env):
        result = subprocess.run([*prefix, "/bin/sh", "-s", "--", *args], input=GET, cwd=self.home,
                                env={**self.env, **env}, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr)
        if status:
            self.assertTrue(result.stderr)
        return result

    def test_selects_live_then_main_and_sets_origin(self):
        self.fixture()
        for branch in ("live", "main"):
            result = self.pipe("--client", "acme", GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="clone.defaultRemoteName",
                               GIT_CONFIG_VALUE_0="upstream")
            self.assertEqual(result.stdout, f"{branch}\n<--client>\n<acme>\n")
            self.assertEqual(self.git("-C", self.dir, "remote"), "origin")
            self.assertEqual(self.git("-C", self.dir, "symbolic-ref", "--short", "HEAD"), "main")
            if branch == "live":
                shutil.rmtree(self.dir)
                self.git("-C", self.repo, "update-ref", "-d", "refs/heads/live")

    def test_ref_and_fallback(self):
        self.fixture()
        self.git("-C", self.repo, "update-ref", "refs/heads/-dash", "HEAD")
        for ref in ("", "missing", "-dash", "bad..ref"):
            self.pipe(AK_REF=ref, status=1)
            self.assertFalse(self.dir.exists())
        self.assertTrue(self.pipe(AK_REPO_URL="missing", AK_FALLBACK_REPO_URL=str(self.repo),
                                  AK_REF="main").stdout.startswith("main\n"))
        self.assertNotIn("github.com", GET.lower())

    def test_empty_url_and_existing_paths(self):
        self.env["AK_REPO_URL"] = ""
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        script(self.bin / "git", 'echo called >> "$HOME/git-log"; exit 2')
        self.pipe(status=1)
        self.assertFalse(self.dir.exists())
        self.dir.mkdir()
        (self.dir / "keep").touch()
        self.pipe(status=1)
        (self.dir / ".git").mkdir()
        script(self.dir / "install.sh", "echo local")
        for target in ("", "/", ".", "..", "agentkit/./", "agentkit/..", "bad\nname"):
            self.pipe(AK_INSTALL_DIR=target, status=1)
        self.assertTrue((self.dir / "keep").is_file())
        self.assertEqual(self.pipe(AK_INSTALL_DIR="agentkit///").stdout, "local\n")
        self.assertFalse((self.home / "git-log").exists())

    def test_existing_checkout_and_terminal_input(self):
        self.fixture()
        self.pipe()
        script(self.dir / "install.sh", 'read -r line && printf "%s\\n" "$line"')
        tty = self.home / "tty"
        tty.write_text("terminal input\n")
        self.assertEqual(self.pipe(AK_TTY=str(tty)).stdout, tty.read_text())
        self.assertEqual(self.git("-C", self.dir, "status", "--porcelain"), "M install.sh")

    def test_fallback_requires_target_still_absent(self):
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        script(self.bin / "git", 'case $1 in check-ref-format) exit 0;; esac\n'
               'echo "$1" >> calls; ln -s missing "$HOME/agentkit"; exit 1')
        self.pipe(AK_REF="main", AK_FALLBACK_REPO_URL="backup", status=1)
        self.assertTrue(self.dir.is_symlink())
        self.pipe(status=1)
        self.assertEqual((self.home / "calls").read_text(), "clone\n")
        self.dir.unlink()
        script(self.bin / "git", 'case $1 in ls-remote) mkdir agentkit; printf "oid\\trefs/heads/main\\n";; '
               '*) : > agentkit/unexpected;; esac')
        self.pipe(status=1)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_linux_git_packages(self):
        script(self.home / "git", '[ "$#" = 2 ] && [ "$1" = check-ref-format ] && [ "$2" = refs/heads/main ]')
        self.env["PATH"] = str(self.bin)
        script(self.bin / "uname", "echo Linux")
        (self.dir / ".git").mkdir(parents=True)
        script(self.dir / "install.sh", "echo installed")
        log = self.home / "packages"
        for manager, commands, uid in [
            ("apt-get", ["update", "install -y git"], 123),
            ("dnf", ["install -y git"], 0),
            ("pacman", ["-Syu --noconfirm --needed git"], 123),
            ("zypper", ["--non-interactive install git"], 0),
        ]:
            with self.subTest(manager=manager):
                script(self.bin / "id", f'[ "$1" = -u ] && echo {uid}')
                script(self.bin / "sudo", 'echo "sudo $*" >> packages; exec "$@"')
                script(self.bin / manager, f'echo "{manager} $*" >> packages\n'
                       '[ "$1" = update ] || /bin/ln -s "$HOME/git" "$HOME/bin/git"')
                self.assertEqual(self.pipe(AK_REF="main").stdout, "installed\n")
                expected = [f"{manager} {args}" for args in commands]
                if uid:
                    expected = [entry for call in expected for entry in ("sudo " + call, call)]
                self.assertEqual(log.read_text().splitlines(), expected)
                log.unlink()
                (self.bin / "git").unlink()
                (self.bin / manager).unlink()
        self.pipe(status=1)

    def test_mac_system_git(self):
        self.env["PATH"] = str(self.bin)
        script(self.bin / "uname", "echo Darwin")
        script(self.bin / "xcode-select", '[ "$1" = -p ] && : > probed; exit 1')
        self.assertIn("xcode-select --install", self.pipe(status=1).stderr)
        script(self.home / "git", ": > ran-git; exit 1")
        box = [shutil.which("bwrap") or self.skipTest("no bubblewrap here to bind /usr/bin/git"), "--ro-bind", "/", "/",
               "--bind", self.home, self.home, "--dev", "/dev", "--ro-bind", self.home / "git", "/usr/bin/git", "--"]
        self.assertIn("xcode-select --install", self.pipe(prefix=box, PATH=f"{self.bin}:/usr/bin", status=1).stderr)
        self.assertTrue((self.home / "probed").is_file())
        self.assertFalse((self.home / "ran-git").exists())

    def test_partial_download(self):
        self.assertEqual(GET.splitlines()[-1], '{ main "$@"; }')
        marker = self.home / "early"

        def check(prefix):
            result = subprocess.run(["/bin/sh", "-x"], input=prefix, cwd=self.home, env=self.env,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.stdout, "")
            self.assertFalse(marker.exists())
            self.assertFalse(any(line.startswith("+") for line in result.stderr.splitlines()), result.stderr)
        check(GET[:GET.index("set -eu") + 3])
        for line in GET.splitlines():
            if line and line[0].isalpha() and "()" in line:
                check(GET[:GET.index(line) + line.index("(")])
        for end in range(GET.rindex("{ main"), GET.rindex("}") + 1):
            check(GET[:end])
        with self.assertRaises(AssertionError):
            check(": > early\n" + GET[:GET.rindex("}")])
        self.assertTrue(marker.exists())


if __name__ == "__main__":
    unittest.main()
