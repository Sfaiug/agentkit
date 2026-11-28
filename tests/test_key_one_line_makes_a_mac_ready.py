"""tools/join.sh, piped into `bash -s -- KEY tailscale` on a Mac (`uname -s` says Darwin), does all
as the Mac's user: under sudo through `sudo -H -u "$SUDO_USER"`, run by the user as that user.  It
puts KEY on a line of its own in the user's authorized_keys, what it makes the user's alone; says
which of Apple's container, Apple's git and Remote Login the Mac lacks, and exits 2; else prints
USER@ADDRESS, by the first Tailscale that gives a name, else by the Mac's Bonjour name.  Run again
it changes nothing.  The key file is locked meanwhile, by lockf or, on a Mac without it, by perl:
a run at once with another adds the key once.  A read of the key file that fails stops it.  As root
with no user of its own, it changes nothing and exits 2.

Black-box: bubblewrap binds a directory of the test's over each Mac path the script may reach, and
PATH holds stand-ins, each logging its words, beside bash, mkdir, grep, tail, wc and jq: a process
is whoever USER says, as sudo sets it, lockf locks as flock does, and perl is the host's.
"""

from concurrent.futures import ThreadPoolExecutor
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REPO

JOIN = (REPO / "tools/join.sh").read_text()
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAcme ak@acme-home"
OTHER = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOther alice@acme-laptop"
TAILNET_NAME = "acme-macbook.tail1a2b3.ts.net"
LACKS = {"container": "Install Apple's container from https://github.com/apple/container/releases,"
                      " then run this line again.",
         "git": "Install Apple's Command Line Tools (xcode-select --install), then run this line"
                " again.",
         "remote-login": "Turn on Remote Login in System Settings, General, Sharing, then run this"
                         " line again."}
ROOT_REFUSED = "Run this as the Mac's user, not as root.\n"
# The Mac's programs, one under each name, in bash: the sandbox hides /usr/local/bin, where a
# Python may live.  The Mac's state is files beside bin/.
STANDIN = """#!/bin/bash
mac={mac} me=${{0##*/}}
{{ printf '%s\\037' "$me" "$@"; printf '\\036'; }} >>"$mac/log"
case $me in
  uname) echo Darwin ;;
  id) if [ "$1" = -un ]; then echo "$USER"; elif [ "$USER" = root ]; then echo 0; else echo 501
    fi ;;
  sudo) [ "$1 $2" = "-H -u" ] && USER=$3 HOME=/Users/$3 exec "${{@:4}}" ;;    # root: no password
  lockf) [ "$1" = -k ] && exec {flock} "${{@:2}}" ;;    # without -k, lockf removes the file after
  perl) exec {perl} "$@" ;;
  ssh-keyscan) [ ! -e "$mac/remote-login" ] ||
    echo "localhost ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMac" ;;
  scutil) [ "$*" = "--get LocalHostName" ] && echo Acme-MacBook ;;
  tailscale|Tailscale) if [ -e "$mac/$me.json" ]; then echo "$(<"$mac/$me.json")"; else
    echo "failed to connect to local Tailscale service" >&2; exit 1; fi ;;
  *) exit 1 ;;    # container, git, xcrun, xcode-select: never asked
esac
"""
# The test's directory for each Mac path, all made before a run.
BINDS = {"opt": "/opt", "usr-local-bin": "/usr/local/bin", "Library": "/Library",
         "Applications": "/Applications", "Users": "/Users"}
CONTAINER = ("opt/homebrew/bin/container", "usr-local-bin/container")
GIT = ("Library/Developer/CommandLineTools/usr/bin/git",
       "Applications/Xcode.app/Contents/Developer/usr/bin/git")
APP = "Applications/Tailscale.app/Contents/MacOS/Tailscale"
SUDO = {"USER": "root", "SUDO_USER": "alice", "HOME": "/var/root"}
LOCKS = ("lockf", "perl")    # what locks the key file: lockf, else perl, as Macs older than lockf
BWRAP = shutil.which("bwrap")


@unittest.skipUnless(BWRAP, "no bubblewrap here to bind the Mac's paths")
class OneLineMakesAMacReady(unittest.TestCase):
    def mac(self, container=CONTAINER[0], git=GIT[0], remote_login=True, lock="lockf"):
        """A Mac whose user alice has an empty home, with no Tailscale: `container` and Apple's
        git where named, Remote Login on or off, and lockf where `lock` names it."""
        mac = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, mac)
        for path in (*BINDS, "bin", "Users/alice"):
            (mac / path).mkdir(parents=True, exist_ok=True)
        standin = mac / "standin"
        standin.write_text(STANDIN.format(mac=mac, flock=shutil.which("flock"),
                                          perl=shutil.which("perl")))
        standin.chmod(0o755)
        for name in ("uname", "id", "sudo", "perl", "ssh-keyscan", "scutil", "git", "xcrun",
                     "xcode-select", *("lockf",) * (lock == "lockf")):
            (mac / "bin" / name).symlink_to(standin)
        for name in ("bash", "mkdir", "grep", "tail", "wc"):
            (mac / "bin" / name).symlink_to(shutil.which(name))
        shutil.copy(shutil.which("jq"), mac / "bin/jq")    # wherever the host keeps it
        for program in (container, git):
            if program:
                self.place(mac, program)
        if remote_login:
            (mac / "remote-login").touch()
        return mac

    def place(self, mac, path):
        (mac / path).parent.mkdir(parents=True, exist_ok=True)
        (mac / path).symlink_to(mac / "standin")

    def run_on(self, mac, env=SUDO):
        """join.sh piped into bash with `env`, on `mac`'s paths over the host's: its output, and
        the programs it ran."""
        (mac / "log").write_text("")
        host = []
        for entry in sorted(os.listdir("/")):
            path = "/" + entry
            if os.path.islink(path):
                host += ["--symlink", os.readlink(path), path]
            elif os.path.isdir(path):
                host += ["--ro-bind", path, path]
        ran = subprocess.run(
            [BWRAP, *host, "--dev-bind", "/dev", "/dev", "--bind", mac, mac,
             *(arg for mine, path in BINDS.items() for arg in ("--bind", mac / mine, path)),
             "--", "/bin/bash", "-s", "--", KEY, "tailscale"],
            input=JOIN, env={"PATH": str(mac / "bin"), **env}, umask=0o022, capture_output=True,
            text=True, timeout=60)
        return ran, self.runs(mac)

    def runs(self, mac):
        """The programs run on `mac` so far, each with its words."""
        log = mac / "log"
        return [record.split("\x1f")[:-1] for record in log.read_text().split("\x1e")[:-1]
                ] if log.exists() else []

    def state(self, mac):
        """Every file of the Mac, with its mode and what it holds or where it leads."""
        return {str(path.relative_to(mac)): os.readlink(path) if path.is_symlink() else
                (oct(path.stat().st_mode), path.read_bytes() if path.is_file() else None)
                for path in sorted(mac.rglob("*")) if path.name != "log"}

    def address(self, ran, runs):
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        self.assertEqual(ran.stderr, "")
        self.assertFalse({"git", "xcrun", "xcode-select", "container"} & {run[0] for run in runs})
        return ran.stdout

    def test_under_sudo_it_lets_the_key_in_as_the_user_and_prints_the_bonjour_name(self):
        for lock in LOCKS:
            with self.subTest(lock=lock):
                mac = self.mac(lock=lock)
                ran, runs = self.run_on(mac)
                self.assertEqual(self.address(ran, runs), "alice@Acme-MacBook.local\n")
                self.assertIn(["sudo", "-H", "-u", "alice"], [run[:4] for run in runs])
                self.assertIn(lock, [run[0] for run in runs])
                self.assertIn(["ssh-keyscan", "-T", "5", "localhost"], runs)
                ssh = mac / "Users/alice/.ssh"
                self.assertEqual((ssh / "authorized_keys").read_text(), KEY + "\n")
                self.assertEqual([oct(path.stat().st_mode & 0o777) for path in (
                    ssh, ssh / "authorized_keys")], ["0o700", "0o600"])

    def test_on_a_tailnet_it_prints_the_name_of_the_first_tailscale_that_gives_one(self):
        mac = self.mac()
        self.place(mac, "bin/tailscale")    # Homebrew's, whose daemon is not running
        self.place(mac, APP)
        (mac / "Tailscale.json").write_text(
            '{"BackendState": "Running", "Self": {"DNSName": "%s.", "PrimaryRoutes": null}}'
            % TAILNET_NAME)
        ran, runs = self.run_on(mac)
        self.assertEqual(self.address(ran, runs), f"alice@{TAILNET_NAME}\n")
        self.assertIn(["tailscale", "status", "--json"], runs)
        self.assertIn(["Tailscale", "status", "--json"], runs)
        self.assertNotIn("scutil", [run[0] for run in runs])

    def test_a_tailscale_logged_out_gives_no_name(self):
        mac = self.mac()
        self.place(mac, "bin/tailscale")
        (mac / "tailscale.json").write_text('{"BackendState": "NeedsLogin", "Self": null}')
        ran, runs = self.run_on(mac)
        self.assertEqual(self.address(ran, runs), "alice@Acme-MacBook.local\n")

    def test_run_by_its_user_it_asks_no_sudo_whatever_sudo_user_says(self):
        mac = self.mac()
        ran, runs = self.run_on(mac, {"USER": "alice", "SUDO_USER": "bob",
                                      "HOME": "/Users/alice"})
        self.assertEqual(self.address(ran, runs), "alice@Acme-MacBook.local\n")
        self.assertNotIn("sudo", [run[0] for run in runs])
        self.assertEqual((mac / "Users/alice/.ssh/authorized_keys").read_text(), KEY + "\n")

    def test_container_and_git_count_where_else_apple_puts_them(self):
        mac = self.mac(container=CONTAINER[1], git=GIT[1])
        ran, runs = self.run_on(mac)
        self.assertEqual(self.address(ran, runs), "alice@Acme-MacBook.local\n")

    def test_a_key_file_there_keeps_its_lines_and_modes_and_gets_the_key(self):
        for last in (OTHER.encode(), b"# acme\x00"):    # each a last line unended
            with self.subTest(last=last):
                mac = self.mac()
                ssh = mac / "Users/alice/.ssh"
                ssh.mkdir(mode=0o755)
                (ssh / "authorized_keys").write_bytes(last)
                (ssh / "authorized_keys").chmod(0o644)
                self.address(*self.run_on(mac))
                self.assertEqual((ssh / "authorized_keys").read_bytes(),
                                 last + b"\n" + KEY.encode() + b"\n")
                self.assertEqual([oct(path.stat().st_mode & 0o777) for path in (
                    ssh, ssh / "authorized_keys")], ["0o755", "0o644"])

    def test_a_read_of_the_key_file_that_fails_stops_it_unchanged(self):
        for failing in (*LOCKS, "grep", "tail"):
            with self.subTest(failing=failing):
                mac = self.mac(lock="perl" if failing == "perl" else "lockf")
                keys = mac / "Users/alice/.ssh/authorized_keys"
                keys.parent.mkdir()
                keys.write_text(OTHER)    # its last line unended
                if failing in LOCKS:      # the first to open it
                    keys.chmod(0o200)
                else:                     # the file unreadable once it was opened
                    (mac / "bin" / failing).unlink()
                    (mac / "bin" / failing).write_text(
                        "#!/bin/sh\necho \"$0: Input/output error\" >&2\nexit 2\n")
                    (mac / "bin" / failing).chmod(0o755)
                mode = keys.stat().st_mode
                ran, runs = self.run_on(mac)
                self.assertEqual(keys.stat().st_mode, mode)
                keys.chmod(0o600)
                self.assertNotEqual(ran.returncode, 0)
                self.assertEqual((ran.stdout, keys.read_text()), ("", OTHER))

    def test_a_key_file_it_cannot_write_that_holds_the_key_is_left_as_it_is(self):
        for lock in LOCKS:
            with self.subTest(lock=lock):
                mac = self.mac(lock=lock)
                keys = mac / "Users/alice/.ssh/authorized_keys"
                keys.parent.mkdir()
                keys.write_text(KEY + "\n")
                keys.chmod(0o400)
                self.assertEqual(self.address(*self.run_on(mac)), "alice@Acme-MacBook.local\n")
                self.assertEqual((oct(keys.stat().st_mode & 0o777), keys.read_text()),
                                 ("0o400", KEY + "\n"))

    def test_a_run_at_once_with_another_waits_for_it_and_adds_the_key_once(self):
        for lock in LOCKS:
            with self.subTest(lock=lock):
                mac = self.mac(lock=lock)
                keys = mac / "Users/alice/.ssh/authorized_keys"
                keys.parent.mkdir()
                with keys.open("a") as other, ThreadPoolExecutor(1) as pool:
                    fcntl.flock(other, fcntl.LOCK_EX)    # the other run, about to add the key
                    run = pool.submit(self.run_on, mac)
                    while lock not in [one[0] for one in self.runs(mac)] and not run.done():
                        time.sleep(0.01)
                    print(KEY, file=other, flush=True)
                    fcntl.flock(other, fcntl.LOCK_UN)
                    self.assertEqual(self.address(*run.result()), "alice@Acme-MacBook.local\n")
                self.assertEqual(keys.read_text(), KEY + "\n")

    def test_run_again_it_changes_nothing_and_prints_the_same_address(self):
        mac = self.mac()
        first = self.address(*self.run_on(mac))
        made = self.state(mac)
        self.assertEqual(self.address(*self.run_on(mac)), first)
        self.assertEqual(self.state(mac), made)

    def test_a_mac_lacking_any_has_the_key_hears_each_it_lacks_and_exits_2(self):
        for lacking in (["container"], ["git"], ["remote-login"], list(LACKS)):
            with self.subTest(lacking=lacking):
                mac = self.mac(container=None if "container" in lacking else CONTAINER[0],
                               git=None if "git" in lacking else GIT[0],
                               remote_login="remote-login" not in lacking)
                # Neither a file that cannot be run nor a folder is a program.
                if "container" in lacking:
                    (mac / CONTAINER[0]).parent.mkdir(parents=True)
                    (mac / CONTAINER[0]).write_text("")
                    (mac / CONTAINER[1]).mkdir()
                if "git" in lacking:
                    for path in GIT:
                        (mac / path).mkdir(parents=True)
                ran, runs = self.run_on(mac)
                self.assertEqual(ran.returncode, 2, ran.stdout + ran.stderr)
                self.assertEqual((ran.stdout, ran.stderr.splitlines()),
                                 ("", [LACKS[name] for name in lacking]))
                self.assertEqual((mac / "Users/alice/.ssh/authorized_keys").read_text(),
                                 KEY + "\n")
                self.assertFalse({"git", "xcrun", "xcode-select", "container"}
                                 & {run[0] for run in runs})

    def test_as_root_without_a_user_of_its_own_it_changes_nothing_and_exits_2(self):
        for env in ({"USER": "root", "HOME": "/var/root"}, {**SUDO, "SUDO_USER": "root"}):
            with self.subTest(env=env):
                mac = self.mac()
                before = self.state(mac)
                ran, runs = self.run_on(mac, env)
                self.assertEqual((ran.returncode, ran.stdout, ran.stderr),
                                 (2, "", ROOT_REFUSED))
                self.assertEqual(([run[0] for run in runs], self.state(mac)),
                                 (["uname", "id"], before))


if __name__ == "__main__":
    unittest.main()
