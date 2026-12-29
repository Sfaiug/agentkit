"""On a Mac, a server install puts ak's server in a Linux machine of its own and makes the Mac
its client.

ak's worker box, landing gate and limits exist only on Linux.  So a Mac's server install (no saved
server elsewhere, or `--server`) sets up a Linux machine once, sized from the Mac with a share left
to macOS, with the account's name and /home/<name>, of the Mac's folders only an empty, read-only
one of its own where Lima takes one, and the Mac's checkout at the same commit, its origin the
Mac's or none where the Mac has none; runs the Linux server install in it, with a terminal when it
has one; starts it with the Mac; and records it as the Mac's server, reached over a local ssh
alias.  A second install finds it and changes nothing already right; a client stays a client.
A machine made before its folder gets it as ak next starts it, Lima editing a stopped machine's
file only, and an install that finds it running without says how to bring that on.
Black-box: install.sh of the checkout `AK_BIN` names, or of a Mac's own copy of it, runs in an
answer-key Home that is the account's own (tests/fixtures/installer.py), on a Mac of fakes:
`uname`, `df`, `brew`, `fdesetup`, a `sysctl` whose boot time is `<root>/boot` and whose boot's
id `<root>/session`, a `launchctl` keeping what launchd has loaded in `<root>/launchd.json`, a
`pmset` keeping its settings in `<root>/pmset.json`, with a battery where they hold one, a `sudo`
that runs only `pmset`, `tee`, `chmod` and `launchctl`, as root, and a `limactl` whose machine is
a directory, `<root>/guest`, in the state `<root>/machine` names.
"""

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer
from fixtures.akbin import LOG, Home, rerun_on_tmpfs

GIB = 1024 ** 3
# The machine is a directory: `shell` runs its command in the home there, but for ak's own
# install, which it only records, with whether it had a terminal; `create` and `autostart` leave
# the files Lima leaves, and `create` refuses a folder that is no full path, as Lima 2.2.1 does
# `{{.Dir}}` in a store named relatively.  The machine's file holds each `--set` of its `create`
# and of each `edit` while it is not running, which exits `EDIT_EXIT`, else 0; Lima edits no
# running machine.  `<root>/machine` says Running once it starts, Stopped once it stops; a start
# clears a hang (`<root>/hung`), but not of one already running, and refuses a Broken one.
# `<root>/memory` holds its GiB, Lima's default 4 until a call's `--memory=` writes it, whatever
# the machine's state, and `list` reports it in bytes.
LIMACTL = """#!{python}
import json, os, subprocess, sys
from pathlib import Path
args, root = sys.argv[1:], Path({root!r})
with open(root / "logs/limactl.log", "a") as log:
    log.write(json.dumps(args) + "\\n")
machine = root / "machine"
memory = root / "memory"
status = machine.read_text() if machine.exists() else "Stopped"
lima = Path(os.environ.get("LIMA_HOME") or os.environ["HOME"] + "/.lima", "ak")
for arg in args:
    if arg.startswith("--memory="):
        memory.write_text(arg.split("=", 1)[1])
if args[:2] == ["autostart", "--help"]:
    sys.exit(0)
if args[0] == "create":
    if "{{{{.Dir}}}}" in args[args.index("--set") + 1] and not lima.is_absolute():
        sys.exit("field `mounts[0].location` must be an absolute path")
    lima.mkdir(parents=True)
    (lima / "lima.yaml").write_text(args[args.index("--set") + 1] + "\\n")
    (lima / "ssh.config").write_text("Host lima-ak\\n")
elif args[0] == "edit" and status == "Running":
    sys.exit("cannot edit a running instance")
elif args[0] == "edit":
    code = int(os.environ.get("EDIT_EXIT", "0"))
    if not code:
        with open(lima / "lima.yaml", "a") as file:
            file.write(args[args.index("--set") + 1] + "\\n")
    sys.exit(code)
elif args[0] == "list":
    words = [word for arg in args for word in arg.split("=", 1)]
    gib = int(memory.read_text()) if memory.exists() else 4
    print(words[words.index("--format") + 1].replace("{{{{.Status}}}}", status)
          .replace("{{{{.Memory}}}}", str(gib * 1024 ** 3)))
elif args[0] == "start" and status == "Broken":
    sys.exit("errors inspecting instance: failed to get Info from host agent")
elif args[0] == "start" and status != "Running":
    machine.write_text("Running")
    (root / "hung").unlink(missing_ok=True)
elif args[0] == "stop":
    machine.write_text("Stopped")
elif args[:2] == ["autostart", "enable"]:
    Path(os.environ["AK_LAUNCH_DAEMONS"], "io.lima-vm.daemon.ak.plist").write_text("")
elif args[0] == "shell":
    assert args[1] == "--workdir" and args[3] == "ak", args
    home, command = root / "guest" / args[2].lstrip("/"), args[4:]
    home.mkdir(parents=True, exist_ok=True)
    if command[:2] == ["bash", "agentkit/install.sh"]:
        with open(root / "logs/inside.log", "a") as log:
            log.write(json.dumps({{"args": command[2:], "tty": os.isatty(0)}}) + "\\n")
        sys.exit(int(os.environ.get("INSIDE_EXIT", "0")))
    sys.exit(subprocess.call(command, cwd=home, env={{**os.environ, "HOME": str(home)}}))
"""
BREW = LOG + '[ "$*" != "install lima" ] || cp -- {limactl} {bin}/limactl\n'
SYSCTL = ('#!/bin/sh\ncase "$2" in hw.ncpu) echo {cpus} ;; hw.memsize) echo {memory} ;;\n'
          '  kern.boottime) echo "{{ sec = $(cat {boot}), usec = 0 }} Mon Nov  9 08:00 2026" ;;\n'
          '  kern.bootsessionuuid) cat {session} ;;\n'
          '  *) exit 1 ;;\nesac\n')
DF = ("#!/bin/sh\necho 'Filesystem 1024-blocks Used Available Capacity Mounted on'\n"
      "echo '/dev/disk3s5 976490576 1 {free} 1% /System/Volumes/Data'\n")
# Each power source's settings, as `pmset -g custom` prints them, and a battery where one is a
# source, as `pmset -g batt` says on power; only root changes them, with `-a` for every source,
# `-c` on power, `-b` on battery.
PMSET = """#!{python}
import json, os, sys
from pathlib import Path
args, path = sys.argv[1:], Path({root!r}, "pmset.json")
with open(path.with_name("logs") / "pmset.log", "a") as log:
    log.write(json.dumps(args) + "\\n")
sources = json.loads(path.read_text())
if args == ["-g", "custom"]:
    for source, settings in sources.items():
        print(source + ":")
        for name, value in settings.items():
            print(f" {{name:<20}} {{value}}")
    sys.exit(0)
if args == ["-g", "batt"]:
    print("Now drawing from 'AC Power'")
    if "Battery Power" in sources:
        print(" -InternalBattery-0 (id=6488163)\\t82%; charging; 1:02 remaining present: true")
    sys.exit(0)
if "SUDO_USER" not in os.environ:
    sys.exit("pmset: this command requires root")
for source in {{"-a": list(sources), "-c": ["AC Power"], "-b": ["Battery Power"]}}[args[0]]:
    sources[source].update((name, int(value)) for name, value in zip(args[1::2], args[2::2]))
path.write_text(json.dumps(sources))
"""
# Root reads and writes every file; the account, whose files all are here, reads and writes one
# that root's command named only where that leaves others to read it, as for a file root owns.
SUDO = LOG + """case $1 in pmset|tee|chmod|launchctl) ;;
  *) echo "sudo: not scripted in this test" >&2; exit 1 ;;
esac
for arg; do [ ! -f "$arg" ] || chmod u+rw "$arg"; done
SUDO_USER=acme "$@"; code=$?
for arg; do [ ! -f "$arg" ] || [ -n "$(find "$arg" -perm -0004)" ] || chmod u-rw "$arg"; done
exit $code
"""
# launchd as launchctl shows it: `bootstrap DOMAIN PLIST` loads the service the plist labels,
# which must parse and not be loaded yet; `bootout DOMAIN/LABEL` or `bootout DOMAIN PLIST` unloads
# it; `print DOMAIN/LABEL` succeeds while it is loaded.
LAUNCHCTL = """#!{python}
import json, plistlib, sys
from pathlib import Path
(verb, *service), root = sys.argv[1:], Path({root!r})
with open(root / "logs/launchctl.log", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
path = root / "launchd.json"
loaded = set(json.loads(path.read_text())) if path.exists() else set()
if verb in ("bootstrap", "bootout") and len(service) == 2:
    service = [service[0] + "/" + plistlib.loads(Path(service[1]).read_bytes())["Label"]]
if verb == "bootstrap":
    if service[0] in loaded:
        sys.exit("Bootstrap failed: 5: Input/output error")
    loaded.add(service[0])
elif verb == "bootout":
    if service[0] not in loaded:
        sys.exit("Boot-out failed: 3: No such process")
    loaded.remove(service[0])
elif verb == "print":
    sys.exit(0 if service[0] in loaded else 113)
path.write_text(json.dumps(sorted(loaded)))
"""
FDESETUP = '#!/bin/sh\n[ "$1" = isactive ] && echo {on} && {on}\n'
# A Mac mini as it ships: it sleeps once its display does and stays off after a power cut.
MINI = {"AC Power": {"Sleep On Power Button": 1, "autorestart": 0, "disksleep": 10, "sleep": 1,
                     "displaysleep": 10}}


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True).stdout.strip()


class Mac:
    """A Mac of fakes in a Home that is the account's own, named acme."""

    def __init__(self, cpus=10, memory_gib=16, free_gib=500, power=MINI, filevault=False):
        self.home = home = Home()
        installer.prepare(home)
        installer.own_home(home)
        python = shlex.quote(sys.executable)
        staged = home.root / "limactl"
        staged.write_text(LIMACTL.format(python=sys.executable, root=str(home.root)))
        staged.chmod(0o755)
        home.fake("brew", BREW.format(python=python, log=shlex.quote(str(home.log("brew"))),
                                      limactl=shlex.quote(str(staged)),
                                      bin=shlex.quote(str(home.bin))))
        home.fake("uname", "#!/bin/sh\ncase $1 in -m) echo arm64 ;; *) echo Darwin ;; esac\n")
        home.fake("launchctl", LAUNCHCTL.format(python=sys.executable, root=str(home.root)))
        home.fake("sysctl", SYSCTL.format(cpus=cpus, memory=memory_gib * GIB,
                                          boot=shlex.quote(str(home.root / "boot")),
                                          session=shlex.quote(str(home.root / "session"))))
        home.fake("df", DF.format(free=free_gib * 1024 * 1024))
        home.fake("pmset", PMSET.format(python=sys.executable, root=str(home.root)))
        (home.root / "pmset.json").write_text(json.dumps(power))
        home.fake("sudo", SUDO.format(python=python, log=shlex.quote(str(home.log("sudo")))))
        home.fake("fdesetup", FDESETUP.format(on="true" if filevault else "false"))
        self.daemons = home.root / "LaunchDaemons"
        self.daemons.mkdir()
        home.env.update(USER="acme", AK_LAUNCH_DAEMONS=str(self.daemons))
        self.guest = home.root / "guest/home/acme"
        self.script = installer.INSTALL

    def own_checkout(self, origin=None):
        """Install from now on from a checkout of the Mac's own: what `AK_BIN`'s tracks and the
        program however it was built, in one commit, with `origin` its origin, else none."""
        checkout = self.home.root / "checkout"
        self.script = installer.copy(checkout)
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "the Mac's checkout"],
                     *([["remote", "add", "origin", origin]] if origin else [])):
            done = self.home.run("git", "-C", str(checkout), *args)
            assert done.code == 0, done.err

    def install(self, *args, tty=False, cwd=None):
        done = self.home.run("bash", str(self.script), *args, tty=tty, cwd=cwd)
        assert done.code == 0, done.out + done.err
        return done

    def lima(self):
        return self.home.calls("limactl")

    def inside(self):
        return self.home.calls("inside")

    def power(self):
        return json.loads((self.home.root / "pmset.json").read_text())

    def server(self):
        path = self.home.path / ".agentkit/state/server"
        return path.read_text() if path.exists() else None

    def close(self):
        self.home.close()


class FreshMac(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mac = mac = Mac()
        cls.addClassCleanup(mac.close)
        mac.install(tty=True)
        cls.first = mac.lima()
        cls.ssh_config = (mac.home.path / ".ssh/config").read_text()
        cls.second = mac.install()

    def created(self):
        return [call for call in self.first if call[0] == "create"]

    def test_lima_is_installed_and_one_machine_created_from_debian_with_no_mac_folder(self):
        self.assertIn(["install", "lima"], self.mac.home.calls("brew"))
        [create] = self.created()
        self.assertEqual(create[-1], "template:debian")
        self.assertIn("--name=ak", create)
        self.assertIn("--mount-none", create)

    def test_it_has_the_account_s_name_and_home(self):
        [create] = self.created()
        user = create[create.index("--set") + 1]
        self.assertIn('.user.name = "acme"', user)
        self.assertIn('.user.home = "/home/acme"', user)

    def test_it_names_a_read_only_folder_of_its_own_where_lima_takes_one(self):
        [create] = self.created()
        mounts = ('.mounts = [{"location": "{{.Dir}}/free-space", "mountPoint": '
                  '"/mnt/ak-free-space", "writable": false}]')
        self.assertIn(mounts, create[create.index("--set") + 1])
        mac = Mac()
        self.addCleanup(mac.close)
        mac.home.env["LIMA_HOME"] = "store"
        where = mac.home.root / "elsewhere"
        where.mkdir()
        mac.install(cwd=where)
        [create] = [call for call in mac.lima() if call[0] == "create"]
        self.assertNotIn(".mounts", create[create.index("--set") + 1])
        self.assertTrue((where / "store/ak/lima.yaml").is_file())

    def test_it_is_sized_from_the_mac_leaving_macos_its_share(self):
        [create] = self.created()
        # 10 cores keep 2, 16 GiB keep half, 500 GiB free keep a quarter
        for flag in ("--cpus=8", "--memory=8", "--disk=375"):
            self.assertIn(flag, create)

    def test_it_is_up_and_starts_with_the_mac(self):
        self.assertIn(["start", "--tty=false", "ak"], self.first)
        self.assertIn(["autostart", "enable", "--condition=boot", "ak"], self.first)

    def test_it_holds_the_mac_s_checkout_at_the_same_commit(self):
        copy = str(self.mac.guest / "agentkit")
        self.assertEqual(git("-C", copy, "rev-parse", "HEAD"),
                         git("-C", str(installer.CHECKOUT), "rev-parse", "HEAD"))
        self.assertEqual(git("-C", copy, "remote", "get-url", "origin"),
                         git("-C", str(installer.CHECKOUT), "remote", "get-url", "origin"))

    def test_the_server_install_runs_inside_with_the_terminal_it_had(self):
        self.assertEqual(self.mac.inside(), [{"args": ["--server"], "tty": True},
                                             {"args": ["--server"], "tty": False}])

    def test_the_mac_is_its_client_over_the_machine_s_local_alias(self):
        self.assertEqual(self.mac.server(), "lima-ak\n")
        include = f"Include {self.mac.home.path}/.lima/ak/ssh.config"
        self.assertEqual(self.ssh_config.splitlines()[0], include)
        done = self.mac.home.ak("--dry-run")
        self.assertEqual(done.out, "would run ssh -t lima-ak ak --client\n", done.err)
        self.assertFalse((self.mac.home.path / ".agentkit/runs").exists())
        self.assertEqual(self.mac.home.calls("crontab"), [])

    def test_a_second_install_finds_the_machine_and_changes_nothing_already_right(self):
        again = self.mac.lima()[len(self.first):]
        self.assertEqual([call for call in again if call[0] in ("create", "autostart")
                          and call[1] != "--help"], [])
        self.assertNotIn(["sh", "-c"], [call[4:6] for call in again if call[0] == "shell"])
        self.assertEqual(self.mac.home.calls("brew").count(["install", "lima"]), 1)
        self.assertEqual((self.mac.home.path / ".ssh/config").read_text(), self.ssh_config)
        self.assertEqual(self.mac.server(), "lima-ak\n")


class OwnCheckout(unittest.TestCase):
    """The clone install.sh copies in has the Mac's folder for its origin, which the machine
    does not mount."""

    def remotes(self, origin=None, name=None):
        """Each remote of the machine's copy, and its URL, from a Mac whose checkout's origin is
        `origin` and whose clone.defaultRemoteName is `name`."""
        mac = Mac()
        self.addCleanup(mac.close)
        if name:
            mac.home.run("git", "config", "--global", "clone.defaultRemoteName", name)
        mac.own_checkout(origin)
        mac.install()
        listed = mac.home.run("git", "-C", str(mac.guest / "agentkit"), "remote", "-v").out
        return {remote: url for remote, url, _ in map(str.split, listed.splitlines())}

    def test_a_mac_checkout_with_no_origin_gives_the_copy_no_remote(self):
        self.assertEqual(self.remotes(), {})

    def test_a_mac_naming_a_clone_s_remote_upstream_gives_the_copy_its_origin_or_none(self):
        for origin in (None, "https://github.com/acme/agentkit.git"):
            with self.subTest(origin=origin):
                self.assertEqual(self.remotes(origin, "upstream"),
                                 {"origin": origin} if origin else {})


class SmallMac(unittest.TestCase):
    def test_a_small_mac_still_lends_the_machine_half(self):
        mac = Mac(cpus=4, memory_gib=8, free_gib=100)
        self.addCleanup(mac.close)
        mac.install("--server")
        [create] = [call for call in mac.lima() if call[0] == "create"]
        for flag in ("--cpus=2", "--memory=4", "--disk=50"):
            self.assertIn(flag, create)


class CutOff(unittest.TestCase):
    def test_a_rename_can_finish_after_the_connection_drops(self):
        mac = Mac()
        self.addCleanup(mac.close)
        home = mac.home
        home.fake("limactl", f"""#!/bin/bash
lima={shlex.quote(str(home.root / "limactl"))}
if [[ $1 == shell && $5 == flock ]]; then
  printf '%q ' "$lima" "$@" > "$HOME/pending"
  exit 255
fi
exec "$lima" "$@"
""")
        self.assertNotEqual(installer.run(home, "--server").code, 0)
        self.assertEqual(home.run("bash", str(home.path / "pending")).code, 0)
        mac.install("--server")
        self.assertTrue((mac.guest / "agentkit/install.sh").is_file())

    def test_a_copy_cut_off_on_its_way_is_made_again(self):
        mac = Mac()
        self.addCleanup(mac.close)
        mac.own_checkout()
        cut, tar = mac.home.root / "cut", shlex.quote(shutil.which("tar"))      # once
        cut.touch()
        mac.home.fake("tar", f'#!/bin/bash\n[ ! -e {cut} ] || [[ " $* " != *" -cf "* ]] || '
                      f'{{ rm {cut}; {tar} "$@" | head -c 99999; exit 1; }}\nexec {tar} "$@"\n')
        copy = str(mac.guest / "agentkit")
        (mac.guest / "agentkit").mkdir(parents=True)
        (mac.guest / "agentkit/gone.txt").write_text("half of an older copy\n")
        notes = mac.guest / "agentkit.part/notes"
        notes.parent.mkdir()
        notes.write_text("keep me")
        self.assertNotEqual(mac.home.run("bash", str(mac.script), "--server").code, 0)
        self.assertEqual(mac.inside(), [])
        mac.install()
        self.assertEqual(notes.read_text(), "keep me")
        self.assertEqual(len([*mac.guest.glob("agentkit.*/agentkit/gone.txt")]), 1)
        self.assertEqual(git("-C", copy, "rev-parse", "HEAD"), git("-C", str(mac.script.parent), "rev-parse", "HEAD"))
        self.assertEqual(git("-C", copy, "status", "--porcelain"), "")

    def test_a_second_copy_cut_off_cannot_take_the_place_of_the_first(self):
        mac = Mac()
        self.addCleanup(mac.close)
        mac.own_checkout()
        tar = shlex.quote(shutil.which("tar"))
        mac.home.fake("limactl", f"""#!/bin/bash
{shlex.quote(str(mac.home.root / "limactl"))} "$@" || exit $?
if [[ ! $RETRY && $1 == shell && "$*" == *"tar -xf"* ]]; then
  RETRY=1 bash {shlex.quote(str(mac.script))} --server </dev/null && exit 1
fi
exit 0
""")
        mac.home.fake("tar", f"""#!/bin/bash
if [[ $RETRY && $3 == -cf ]]; then
  {tar} -C "$2" -cf - ./.git && touch "$HOME/cut"
  exit 1
fi
exec {tar} "$@"
""")
        mac.install("--server")
        self.assertTrue((mac.home.path / "cut").exists())
        self.assertTrue((mac.guest / "agentkit/install.sh").is_file())
        self.assertEqual(list(mac.guest.iterdir()), [mac.guest / "agentkit"])


class KeptMachine(unittest.TestCase):
    def setUp(self):
        mac = Mac()
        self.addCleanup(mac.close)
        version = mac.guest / "agentkit/.git"       # a worktree of ~/agentkit.git (versions.py)
        version.parent.mkdir(parents=True)
        version.write_text("gitdir: /home/acme/agentkit.git/worktrees/acme\n")
        self.mac, self.version = mac, version

    def test_a_checkout_that_cannot_be_searched_stays_in_place(self):
        checkout = self.version.parent
        checkout.chmod(0o600)
        try:
            done = installer.run(self.mac.home, "--server")
        finally:
            checkout.chmod(0o700)
        self.assertNotEqual(done.code, 0)
        self.assertTrue(self.version.is_file())

    def test_a_failed_or_outdated_check_cannot_displace_the_server_checkout(self):
        home = self.mac.home
        home.fake("limactl", f"""#!/bin/bash
if [[ $1 == shell && $5 == test && $7 == agentkit/.git ]]; then exit "$CHECK"; fi
exec {shlex.quote(str(home.root / "limactl"))} "$@"
""")
        for code in ("255", "1"):  # lost connection, then another copy finished since the check
            home.env["CHECK"] = code
            self.assertNotEqual(installer.run(home, "--server").code, 0)
            self.assertEqual(self.version.read_text(), "gitdir: /home/acme/agentkit.git/worktrees/acme\n")
            self.assertEqual(list(self.mac.guest.iterdir()), [self.version.parent])

    def test_a_version_it_swapped_in_stays_and_a_failed_server_install_records_no_server(self):
        self.mac.home.env["INSIDE_EXIT"] = "23"
        done = installer.run(self.mac.home)
        self.assertNotEqual(done.code, 0, done.out)
        self.assertEqual(self.version.read_text(), "gitdir: /home/acme/agentkit.git/worktrees/acme\n")
        self.assertIsNone(self.mac.server())


class MadeBefore(unittest.TestCase):
    """A machine made before its file named the free-space folder, by an earlier install or by
    hand, gets it as ak next starts it: Lima edits the file of a stopped machine only.  Till then
    an install that finds it running says so."""

    def install(self, status, file="", edit_exit=0):
        """The limactl calls of an install on a Mac whose machine is `status` with `file`, and
        the lines of what it said that name `limactl stop ak`."""
        mac = Mac()
        self.addCleanup(mac.close)
        lima = mac.home.path / ".lima/ak"
        lima.mkdir(parents=True)
        (lima / "lima.yaml").write_text(file)
        (lima / "ssh.config").write_text("Host lima-ak\n")
        shutil.copy(mac.home.root / "limactl", mac.home.bin / "limactl")
        (mac.home.root / "machine").write_text(status)
        mac.home.env["EDIT_EXIT"] = str(edit_exit)
        done = mac.install()
        self.assertEqual((mac.home.root / "machine").read_text(), "Running")
        return mac.lima(), [line for line in done.out.splitlines() if "limactl stop ak" in line]

    def test_a_stopped_one_gets_the_folder_as_it_starts_and_a_running_one_is_told_of(self):
        for edit_exit in (0, 1):
            with self.subTest(edit_exit=edit_exit):
                calls, _ = self.install("Stopped", edit_exit=edit_exit)
                started = [call for call in calls if call[0] in ("edit", "start")]
                self.assertEqual([call[0] for call in started], ["edit", "start"])
                edit = started[0]
                self.assertEqual(edit[-1], "ak")
                self.assertIn("/mnt/ak-free-space", edit[edit.index("--set") + 1])
        calls, said = self.install("Running")
        self.assertNotIn("edit", [call[0] for call in calls])
        self.assertEqual(len(said), 1, said)
        _, said = self.install("Running", file="mounts:\n- mountPoint: /mnt/ak-free-space\n")
        self.assertEqual(said, [])


class Client(unittest.TestCase):
    def test_a_client_or_a_server_elsewhere_gets_no_machine(self):
        for args, record, alias in ((("--client",), None, "agentkit\n"),
                                    ((), "acme-box\n", "acme-box\n")):
            with self.subTest(args=args, record=record):
                mac = Mac()
                self.addCleanup(mac.close)
                if record:
                    mac.home.write(".agentkit/state/server", record)
                mac.install(*args)
                self.assertNotIn(["install", "lima"], mac.home.calls("brew"))
                self.assertEqual(mac.lima(), [])
                self.assertEqual(mac.inside(), [])
                self.assertEqual(mac.server(), alias)


if __name__ == "__main__":
    rerun_on_tmpfs()
    unittest.main()
