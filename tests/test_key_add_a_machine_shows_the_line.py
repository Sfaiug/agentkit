"""`+ add a machine` shows the line to paste on a new machine, and ak reaches one that ran it.

Owner, 29 Oct 2026: "The config screen's Machines page shows one line to paste on the new
machine."  With its field open, `+ add a machine` shows tools/join.sh's line, fetched from this
checkout's origin on its default branch, with the public half of a key pair ak makes the first
time and keeps in its secrets.  Copied off the screen as a terminal copies it, at 80 columns as at
200, it is one command, and pasted into bash it fetches that URL whatever a fork's branch is
named.  Every ssh to a machine config.toml names, the one asking a typed address and the tick's
check alike, offers the keys SSH's own config gives the address, in its order, then that key, as
the real ssh reads its words, and the first learns a host key it has not seen.
Black-box: AK_BIN runs under a terminal in a temporary HOME; ssh is a fake that reads a config
as the real ssh does, the test's (`CONFIG`), and else writes down each call's words and is
refused as ssh is refused a key; git, where a fork's branch is asked for, a fake naming it.
"""

import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import unittest
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, SYSTEM, Home, boxable
from fixtures.akterm import Terminal

REPO = Path(__file__).resolve().parents[1]
REAL_SSH = shutil.which("ssh", path="/usr/bin:/bin")
SSH = """#!{python}
import json, os, sys
if "-G" in sys.argv:
    os.execv({ssh!r}, [{ssh!r}, "-F", {config!r}, *sys.argv[1:]])
with open({asked!r}, "a") as asked:
    asked.write(json.dumps(sys.argv[1:]) + "\\n")
sys.stderr.write("Permission denied (publickey).\\n")
sys.exit(255)
"""
ADD = "+ add a machine"
LINE = re.compile(
    r"^ *(/bin/sh -c 's=\$\(curl -fsSL (?:--proto =https )?\"\$1\"\) && printf \"%s\\n\" \"\$s\" \| sudo bash -s -- \"\$2\" tailscale' _ (\S+) '([^']+)') *$",
    re.M,
)
TYPED = "ak@acme-new.example"
# A machine set up by hand names its own key, alone.
CONFIG = "Host acme-box\n  IdentityFile {key}\n  IdentitiesOnly yes\n"
# git, but origin is a GitHub fork whose default branch is named as git allows and a shell would cut short
FORK_ORIGIN = "https://github.com/acme/agentkit.git"
FORK = ('#!/bin/sh\ncase " $* " in\n'
        '  *" remote get-url origin "*) echo {origin}; exit;;\n'
        '  *" symbolic-ref "*" refs/remotes/origin/HEAD "*) echo {branch}; exit;;\n'
        'esac\nexec {git} "$@"\n')
# what a pasted line runs: curl writing down its words, sudo nothing
PASTED = {"curl": "#!/bin/sh\nprintf '%s\\n' \"$@\" >{asked}\n", "sudo": "#!/bin/sh\n"}


def git(*args):
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True,
                          text=True).stdout.strip()


def default_branch_path():
    branch = git("symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
    return urllib.parse.quote(branch.removeprefix("origin/") or "HEAD")


def raw(branch, origin):
    """The URL of tools/join.sh on the encoded branch path of `origin`."""
    origin = origin.strip()
    if scheme := re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*://", origin):
        authority, _, path = re.split(r"[?#]", origin[scheme.end():], maxsplit=1)[0].partition("/")
        hostport = authority.rpartition("@")[2]
        host = (hostport[1:].partition("]")[0] if hostport.startswith("[")
                else hostport.partition(":")[0])
    elif scp := re.fullmatch(r"(?:[^/]+@)?(\[[^\]]+\]|[^:/]+):(?!//)(.*)", origin):
        host, path = scp[1].strip("[]"), scp[2]
    else:
        host, path = "", origin
    parts = [part for part in path.rstrip("/").removesuffix(".git").split("/") if part]
    owner_name = "/".join(([host, *parts] if host else parts)[-2:]).lower()
    return f"https://raw.githubusercontent.com/{owner_name}/{branch}/tools/join.sh"


def expected_join_url(origin, branch):
    """The join URL expected for `origin` and its default `branch`."""
    try:
        parsed = urllib.parse.urlsplit(origin.strip())
        port = parsed.port
    except ValueError:
        parsed = None
    if (parsed and parsed.scheme == "https" and parsed.hostname
            and parsed.hostname.rstrip(".").lower() != "github.com"
            and posixpath.normpath("/" + urllib.parse.unquote(parsed.path).lstrip("/"))
                in ("/agentkit.git", "/agentkit")
            and not parsed.query and not parsed.fragment):
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        netloc = f"{host}:{port}" if port is not None else host
        return f"https://{netloc}/join"
    return raw(branch, origin)


def keygen(path):
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", path], check=True)


def settings(config, *words):
    """{setting: its values} the real ssh reads, given `words` and `config`."""
    shown = subprocess.run([REAL_SSH, "-G", "-F", config, *words], capture_output=True,
                           text=True, check=True).stdout
    read = {}
    for line in shown.splitlines():
        read.setdefault(line.partition(" ")[0], []).append(line.partition(" ")[2])
    return read


@unittest.skipUnless(REAL_TMUX and shutil.which("ssh-keygen"), "no tmux or ssh-keygen here")
class AddAMachineShowsTheLine(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass")
        akconfig.write(home, ["fable"], extra="\n[machines.acme-box]\n")
        self.ssh_log, self.config = home.path / "asked", home.path / "ssh_config"
        self.own_key = home.path / "acme-key"
        keygen(self.own_key)
        self.config.write_text(CONFIG.format(key=self.own_key))
        home.fake("ssh", SSH.format(python=sys.executable, ssh=REAL_SSH, config=str(self.config),
                                    asked=str(self.ssh_log)))
        self.term = Terminal(home, "attach", "--overlay", size=(80, 40), env={"NO_COLOR": "1"})
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait(lambda screen: "agentkit · config " in screen and "Machines" in screen)
        self.term.keys(*(["Down"] * 5))       # one model, then the fifth config row
        self.term.wait("› Machines")
        self.term.keys("Enter")
        self.term.wait(lambda screen: "config · machines" in screen and ADD in screen)
        self.term.keys("Down", "Down")        # past this one and acme-box
        self.term.wait(f"› {ADD}")

    def opened(self):
        """The line the open field shows as copied off the screen, its URL and its key."""
        self.term.keys("Enter")
        self.term.wait(lambda screen: LINE.search(self.term.screen(copied=True)))
        line, word, key = LINE.search(self.term.screen(copied=True)).groups()
        url, = shlex.split(word)
        return line, url, key

    def private_half(self, key):
        """The file of the Home's secrets whose public half is `key`."""
        halves = [path for path in (self.home.path / ".agentkit/secrets").iterdir()
                  if path.is_file() and subprocess.run(
                      ["ssh-keygen", "-y", "-f", path], stdin=subprocess.DEVNULL,
                      capture_output=True, text=True).stdout.split()[:2] == key.split()[:2]]
        self.assertEqual(len(halves), 1, key)
        return halves[0]

    def asked(self, address):
        """What the real ssh reads, by the test's config, of each ssh ak gave `address`."""
        calls = [words for words in map(json.loads, self.ssh_log.read_text().splitlines())
                 if address in words]
        self.assertTrue(calls, address)
        return [settings(self.config, *words[:words.index(address) + 1]) for words in calls]

    def leave(self):
        self.term.keys("Escape", "Escape", "Escape", "Escape")
        self.assertEqual(self.term.exit_code(), 0)

    def test_the_open_field_shows_the_line_with_origin_and_a_key_ak_keeps(self):
        _, url, key = self.opened()
        origin = git("remote", "get-url", "origin")
        self.assertEqual(url, expected_join_url(origin, default_branch_path()))
        self.assertIn("the address it prints", " ".join(self.term.screen().split()))
        self.assertRegex(key, r"^ssh-ed25519 \S+")
        self.assertEqual(self.private_half(key).stat().st_mode & 0o777, 0o600)
        self.assertNotIn("PRIVATE KEY", self.term.screen())
        self.term.keys("Escape")
        self.term.wait(lambda screen: "curl" not in screen)
        self.assertEqual(self.opened()[2], key)
        self.leave()

    def test_copied_at_80_columns_as_at_200_the_line_is_one_command(self):
        line = self.opened()[0]
        self.assertNotIn(line, self.term.screen())    # the terminal wraps it at 80 columns
        self.assertEqual(subprocess.run(["bash", "-n", "-c", line]).returncode, 0, line)
        self.term.resize(200, 40)
        self.term.wait(lambda screen: line[:min(len(line), 120)] in screen
                       and (found := LINE.search(self.term.screen(copied=True)))
                       and found[1] == line)
        self.term.resize(max(240, len(line) + 8), 40)
        self.term.wait(lambda screen: line in screen)
        self.assertEqual(LINE.search(self.term.screen(copied=True))[1], line)
        self.leave()

    def test_pasted_into_bash_the_line_fetches_a_forks_branch_whatever_it_is_named(self):
        branch = "release;next/{2.0}#123%23"
        self.home.fake("git", FORK.format(
            origin=shlex.quote(FORK_ORIGIN),
            branch=shlex.quote(f"origin/{branch}"),
            git=shlex.quote(shutil.which("git", path=os.pathsep.join(SYSTEM))),
        ))
        line, url, _ = self.opened()
        self.assertEqual(url, raw("release%3Bnext/%7B2.0%7D%23123%2523", FORK_ORIGIN))
        pasted = self.home.root / "pasted"
        pasted.mkdir()
        asked = pasted / "asked"
        for name, script in PASTED.items():
            (pasted / name).write_text(script.format(asked=shlex.quote(str(asked))))
            (pasted / name).chmod(0o755)
        done = subprocess.run([shutil.which("bash"), "-c", line], env={"PATH": str(pasted)},
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(asked.read_text().splitlines(), ["-fsSL", url], line + "\n" + done.stderr)
        self.leave()

    def test_pasted_line_fails_without_running_sudo_when_download_fails(self):
        line, _, key = self.opened()
        pasted = self.home.root / "pasted-fail"
        pasted.mkdir()
        sudo_called = pasted / "sudo-called"
        (pasted / "curl").write_text("#!/bin/sh\necho 'curl: download failed' >&2\nexit 22\n")
        (pasted / "curl").chmod(0o755)
        (pasted / "sudo").write_text(f"#!/bin/sh\ntouch {shlex.quote(str(sudo_called))}\nexec \"$@\"\n")
        (pasted / "sudo").chmod(0o755)
        env = {"PATH": os.pathsep.join([str(pasted), *SYSTEM])}
        shells = [s for s in (shutil.which("bash"), shutil.which("sh"), shutil.which("zsh"), shutil.which("fish")) if s]
        for shell in shells:
            with self.subTest(shell=shell):
                done = subprocess.run([shell, "-c", line], env=env,
                                      capture_output=True, text=True, timeout=30)
                self.assertEqual(done.returncode, 22, done.stderr)
                self.assertIn("curl: download failed", done.stderr)
                self.assertFalse(sudo_called.exists())
        (pasted / "curl").write_text("#!/bin/sh\nprintf 'printf \"%%s|%%s\\\\n\" \"$1\" \"$2\"\\n'\n")
        done = subprocess.run([shutil.which("bash"), "-c", line], env=env,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), f"{key}|tailscale")
        self.assertTrue(sudo_called.exists())
        (pasted / "curl").write_text("#!/bin/sh\nprintf 'exit 2\\n'\n")
        done = subprocess.run([shutil.which("bash"), "-c", line], env=env,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.leave()

    def test_pasted_line_handles_key_comments_with_backslashes_and_quotes(self):
        key_path = self.private_half(self.opened()[2])
        pub_path = key_path.with_name(f"{key_path.name}.pub")
        pasted = self.home.root / "pasted-quote"
        pasted.mkdir()
        (pasted / "curl").write_text("#!/bin/sh\nprintf 'printf \"%%s|%%s\\\\n\" \"$1\" \"$2\"\\n'\n")
        (pasted / "curl").chmod(0o755)
        (pasted / "sudo").write_text("#!/bin/sh\nexec \"$@\"\n")
        (pasted / "sudo").chmod(0o755)
        env = {"PATH": os.pathsep.join([str(pasted), *SYSTEM]), "HOME": str(self.home.path)}
        shells = [s for s in (shutil.which("bash"), shutil.which("sh"), shutil.which("zsh"), shutil.which("fish")) if s]
        line_re = re.compile(
            r"^ *(/bin/sh -c 's=\$\(curl -fsSL (?:--proto =https )?\"\$1\"\) && printf \"%s\\n\" \"\$s\" \| sudo bash -s -- \"\$2\" tailscale' _ (.+)) *$",
            re.M,
        )
        for comment in ("workstation C:\\Users\\acme\\.ssh\\", "it's \\\\share\\key\\"):
            with self.subTest(comment=comment):
                self.term.keys("Escape")
                self.term.wait(lambda screen: "curl" not in screen)
                key_path.unlink()
                pub_path.unlink()
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment,
                                "-f", key_path], check=True)
                want_key = pub_path.read_text().strip()
                self.term.keys("Enter")
                self.term.wait(lambda screen: line_re.search(self.term.screen(copied=True)))
                line, args_part = line_re.search(self.term.screen(copied=True)).groups()
                # Fish treats \' and \\ specially inside single quotes, so keep backslashes out.
                i, in_single = 0, False
                while i < len(args_part):
                    ch = args_part[i]
                    if in_single:
                        self.assertNotEqual(ch, "\\", line)
                        if ch == "'":
                            in_single = False
                    elif ch == "\\":
                        self.assertLess(i + 1, len(args_part), line)
                        i += 1
                    elif ch == "'":
                        in_single = True
                    i += 1
                self.assertFalse(in_single, line)
                for shell in shells:
                    with self.subTest(shell=shell):
                        done = subprocess.run([shell, "-c", line], env=env,
                                              capture_output=True, text=True, timeout=30)
                        self.assertEqual(done.returncode, 0, done.stderr)
                        self.assertEqual(done.stdout.strip(), f"{want_key}|tailscale")
        self.leave()

    @unittest.skipUnless(REAL_SSH and boxable(), "no ssh, or no bwrap boxing a tick")
    def test_the_ssh_asking_a_typed_address_and_the_ticks_check_offer_the_key(self):
        key = str(self.private_half(self.opened()[2]))
        self.term.type(TYPED)
        self.term.keys("Enter")
        self.term.wait(lambda screen: f"{TYPED} did not answer" in " ".join(screen.split()))
        own = settings(self.config, TYPED)["identityfile"]
        for read in self.asked(TYPED):  # ssh's defaults, each as ssh would offer it, then ak's
            self.assertEqual(read["identityfile"], [*own, key])
            self.assertEqual(read["stricthostkeychecking"], ["accept-new"])
        self.leave()
        done = self.home.tick()
        self.assertEqual(done.code, 0, done.out + done.err)
        for read in self.asked("acme-box"):     # its own key first, so it answers as before
            self.assertEqual(read["identityfile"], [str(self.own_key), key])
            self.assertEqual(read["identitiesonly"], ["yes"])

    def test_custom_mirror_origin_shows_site_join_url(self):
        origin_file = self.home.path / "origin"
        self.home.fake("git", (
            '#!/bin/sh\n'
            f'case " $* " in *" remote get-url origin "*) cat {shlex.quote(str(origin_file))}; exit;; esac\n'
            f'exec {shlex.quote(shutil.which("git", path=os.pathsep.join(SYSTEM)))} "$@"\n'
        ))
        branch = default_branch_path()
        cases = [
            ("https://agorsy.com/agentkit.git", "https://agorsy.com/join", True),
            ("https://mirror.example//agentkit.git", "https://mirror.example/join", True),
            ("https://mirror.example/./agentkit.git", "https://mirror.example/join", True),
            ("https://mirror.example/%61gentkit.git", "https://mirror.example/join", True),
            ("https://reader@mirror.example/agentkit.git", "https://mirror.example/join", True),
            ("https://reader:example-password@mirror.example/agentkit.git", "https://mirror.example/join", True),
            ("http://mirror.example/agentkit.git", raw(branch, "http://mirror.example/agentkit.git"), False),
            ("ssh://git@[git.example]/acme/agentkit.git", raw(branch, "ssh://git@[git.example]/acme/agentkit.git"), False),
            ("https://mirror.example/acme/agentkit.git", raw(branch, "https://mirror.example/acme/agentkit.git"), False),
            ("https://reader:example-password@code.example/ak-fork.git",
             f"https://raw.githubusercontent.com/code.example/ak-fork/{branch}/tools/join.sh", False),
            ("https://reader@code.example/ak-fork.git",
             f"https://raw.githubusercontent.com/code.example/ak-fork/{branch}/tools/join.sh", False),
            ("http://reader:example-password@mirror.example/agentkit.git",
             f"https://raw.githubusercontent.com/mirror.example/agentkit/{branch}/tools/join.sh", False),
            ("https://reader:example-password@code.example:8443/ak-fork.git?token=example-password#frag",
             f"https://raw.githubusercontent.com/code.example/ak-fork/{branch}/tools/join.sh", False),
            ("reader:example-password@code.example:ak-fork.git",
             f"https://raw.githubusercontent.com/code.example/ak-fork/{branch}/tools/join.sh", False),
        ]
        for origin, want, is_mirror in cases:
            with self.subTest(origin=origin):
                origin_file.write_text(origin + "\n")
                line, url, key = self.opened()
                self.assertEqual(url, want, line)
                self.assertTrue(url.startswith("https://"), line)
                self.assertNotIn("example-password", line)
                if is_mirror:
                    self.assertIn("--proto =https", line)
                self.assertRegex(key, r"^ssh-ed25519 \S+")
                self.term.keys("Escape")
                self.term.wait(lambda screen: "curl" not in screen)
        self.leave()


if __name__ == "__main__":
    unittest.main()
