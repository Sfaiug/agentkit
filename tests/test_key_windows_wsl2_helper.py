"""tools/windows-machine.ps1 readies a Windows PC's WSL2 Debian for ak's server.  Its root script
runs under sh, /etc and /sbin in a test path holding a space, PATH only stand-ins; its PowerShell
under a `pwsh` on PATH, against a wsl.exe writing UTF-16LE as Windows' does, else unchecked."""

import os, re, resource, shutil, signal, subprocess, sys, tempfile, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "tools/windows-machine.ps1"
PROVISION = re.search(r"\$provision = @'\n(.*?)\n'@", SCRIPT.read_text(), re.S).group(1)
PWSH = shutil.which("pwsh")
# Each logs its words; accounts are files in passwd/; apt-get install brings the programs and init.
STANDIN = """#!/bin/sh
echo "${0##*/} $*" >>"$ROOT/log"
case ${0##*/} in
id) [ -e "$ROOT/passwd/$2" ] ;;
getent) cat "$ROOT/passwd/$2" ;;
useradd) echo "$4:x:1000:1000::/home/$4:$3" >"$ROOT/passwd/$4" ;;
usermod) exit "${USERMOD_RC:-0}" ;;
userdel) [ -z "$USERDEL_RC" ] || exit "$USERDEL_RC"; rm "$ROOT/passwd/$2" ;;
chmod) [ -z "$FAIL_CHMOD" ] || case $2 in *"$FAIL_CHMOD"*) exit 1 ;; esac; exec "$REAL_CHMOD" "$@" ;;
apt-get) [ "$1" != install ] || for p in bin/sudo bin/curl bin/systemctl sbin/init; do ln -sf "$0" "$ROOT/$p"; done ;;
esac
"""
# Its distros are `distros`' "NAME VERSION" lines; with none, its list fails as a new host's does.
WSL = """#!{python}
import os, sys
from pathlib import Path
words, fake, env = sys.argv[1:], Path(os.environ["FAKE"]), os.environ.get
with open(fake / "log", "a") as log: log.write(" ".join(words) + "\\n")
rows = [["NAME", "VERSION"]] + [row.split() for row in (fake / "distros").read_text().splitlines()]
if words == ["--status"]: sys.exit(int(env("STATUS_RC", "0")))
if words == ["-l", "-v"] and len(rows) == 1 and not env("LIST_EMPTY"): sys.exit(print("none") or 255)
if words == ["-l", "-v"]: sys.stdout.buffer.write("".join(f"* {{n}}  Wird ausgeführt  {{v}}\\r\\n" for n, v in rows).encode("utf-16-le"))
if words[:2] == ["--install", "-d"] and env("INSTALL_VERSION", "2"):
    with open(fake / "distros", "a") as f: f.write(f"{{words[2]}} {{env('INSTALL_VERSION', '2')}}\\n")
if words[0] == "--terminate": sys.exit(int(env("TERMINATE_RC", "0")))
if "--exec" in words: (fake / "stdin").write_bytes(sys.stdin.buffer.read())
"""
TASKS = ("function New-ScheduledTaskAction { \"$args\" }; function New-ScheduledTaskTrigger {}; function New-ScheduledTaskSettingsSet {}; "
         "function Register-ScheduledTask { if ($env:FAIL -eq 'register') { Write-Error no }; Write-Host $args }; "
         "function Start-ScheduledTask { if ($env:FAIL -eq 'start') { Write-Error no } }; ")
MADE = ["--status", "-l -v", "--set-default-version 2", "--install -d Debian --no-launch", "-l -v", "-d Debian -u root --exec sh -e -s -- ak", "--terminate Debian"]


class WindowsMachine(unittest.TestCase):
    def provision(self, present=("bin/sudo", "bin/curl", "bin/systemctl", "sbin/init"), passwd="", etc=(), **env):
        """The script where `present`, ak's `passwd` line and `etc` are: its run, words, and /etc's texts and modes."""
        root = Path(tempfile.mkdtemp(), "a machine"); self.addCleanup(shutil.rmtree, root.parent)
        for path in ("bin", "sbin", "etc/sudoers.d", "passwd"): (root / path).mkdir(parents=True)
        (root / "log").write_text(""); (root / "standin").write_text(STANDIN); (root / "standin").chmod(0o755)
        for path in present + tuple(f"bin/{n}" for n in ("id", "getent", "useradd", "usermod", "userdel", "chmod", "apt-get")):
            (root / path).symlink_to(root / "standin")
        for name in ("mktemp", "mv", "rm", "cat", "ln"): (root / "bin" / name).symlink_to(shutil.which(name))
        if passwd: (root / "passwd/ak").write_text(passwd)
        for path, text in dict(etc).items(): (root / "etc" / path).write_text(text)
        ran = subprocess.run(
            ["/bin/sh", "-e", "-s", "--", "ak"], capture_output=True, text=True,
            input=PROVISION.replace("/etc/", f"{root}/etc/").replace("/sbin/", f"{root}/sbin/"),
            env={"PATH": str(root / "bin"), "ROOT": str(root), "REAL_CHMOD": shutil.which("chmod"), **env})
        return ran, (root / "log").read_text(), {str(p.relative_to(root / "etc")): (p.read_text(), p.stat().st_mode & 0o777)
                                                  for p in (root / "etc").rglob("*") if p.is_file()}

    def test_a_new_debian_gets_systemd_its_account_and_wsl_conf_and_what_is_there_stays(self):
        ran, log, etc = self.provision(present=("bin/sudo", "bin/curl", "bin/systemctl"))
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual([w in log for w in ("apt-get install -y sudo curl systemd-sysv", "useradd -m -s /bin/bash ak", "usermod -aG sudo ak")], [True] * 3)
        self.assertEqual(etc, {"sudoers.d/ak": ("ak ALL=(ALL:ALL) NOPASSWD: ALL\n", 0o440),
                               "wsl.conf": ("[boot]\nsystemd=true\n", 0o644)})
        kept = {"wsl.conf": "[boot]\nsystemd=true\n[user]\ndefault=me\n", "sudoers.d/ak": "kept\n"}
        ran, log, etc = self.provision(passwd="ak:x:1000:1000::/home/ak:/bin/bash\n", etc=kept)
        self.assertEqual((log, {path: text for path, (text, _) in etc.items()}), ("id -u ak\ngetent passwd ak\n", kept))

    def test_what_fails_leaves_no_file_and_no_account_and_service_accounts_are_refused(self):
        for env in ({"USERMOD_RC": "1"}, {"FAIL_CHMOD": "sudoers.d"}, {"FAIL_CHMOD": "sudoers.d", "USERDEL_RC": "1"}):
            ran, log, etc = self.provision(etc={"sudoers.d/README": "x\n"}, **env)
            self.assertEqual((ran.returncode != 0, "userdel -r ak" in log, list(etc)), (True, True, ["sudoers.d/README"]))
        self.assertIn("run userdel -r ak", ran.stderr)
        ran, log, etc = self.provision(etc={"sudoers.d/ak": "stale\n"})
        self.assertEqual((ran.returncode != 0, "useradd" in log, list(etc)), (True, False, ["sudoers.d/ak"]))
        for line, env in (("999:999::/var/lib/ak:/bin/bash", {}), ("60000:60000::/home/ak:/bin/sh", {}),
                          ("1000:1000::/home/ak:/usr/sbin/nologin", {}), ("1000:1000::/home/ak:/bin/false", {}),
                          ("1000:1000::/home/ak:/bin/sh", {"FAIL_CHMOD": "wsl.conf"})):
            ran, log, etc = self.provision(passwd=f"ak:x:{line}\n", **env)
            self.assertEqual((ran.returncode != 0, etc), (True, {}))

    def ps(self, code, distros="", fsize=-1, **env):
        """`code` after dot-sourcing the helper, what it throws printed, files cut at `fsize` bytes: its run, wsl.exe's calls."""
        (self.tmp / "log").write_text(""); (self.tmp / "distros").write_text(distros)
        ran = subprocess.run(
            [PWSH, "-NoProfile", "-NonInteractive", "-Command", f". '{SCRIPT}'; {TASKS}try {{ {code} }} catch {{ $_.Exception.Message; exit 1 }}"],
            cwd=self.tmp, capture_output=True, text=True, preexec_fn=lambda: (
                signal.signal(signal.SIGXFSZ, signal.SIG_IGN), resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))),
            env={"PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.tmp), "FAKE": str(self.tmp), **env})
        return ran, (self.tmp / "log").read_text().splitlines()

    def test_live_pwsh_when_available(self):
        if not PWSH: return
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "my home").mkdir(); (self.tmp / "bin").mkdir()
        (self.tmp / "bin/wsl.exe").write_text(WSL.format(python=sys.executable)); (self.tmp / "bin/wsl.exe").chmod(0o755)
        cases = ((8, 2), (8, 7), (32, 8), (1, 0), (3, 2), (7, 3), (64, 24))
        bash = subprocess.run(["bash", "-c", '. "$0"; while [ $# -gt 0 ]; do linux_share "$1" "$2"; shift 2; done',
                               REPO / "tools/linux-machine.sh", *map(str, sum(cases, ()))], capture_output=True, text=True)
        shares = self.ps("; ".join(f"Get-LinuxShare {t} {f}" for t, f in cases))[0].stdout.split()
        self.assertEqual((shares[:3], shares), (["6", "4", "24"], bash.stdout.split()))
        home, said = self.tmp / "my home", self.ps("Ensure-WslConfig 'my home' 6 4; Ensure-WslConfig 'my home' 9 9")[0].stdout
        self.assertEqual((said.split(), [p.name for p in home.iterdir()], (home / ".wslconfig").read_text()),
                         (["True", "False"], [".wslconfig"], "[wsl2]\nmemory=6GB\nprocessors=4\n"))
        # CoreCLR starts under a file size limit only without W^X, which maps a file of its own.
        (home / ".wslconfig").unlink(); ran = self.ps("Ensure-WslConfig 'my home' 6 4", fsize=10, DOTNET_EnableWriteXorExecute="0")[0]
        self.assertEqual((ran.returncode, list(home.iterdir())), (1, []), ran.stdout)
        bad = [f"Ensure-WslDistro {a}" for a in ('"Debian`n"', 'Debian "ak`n"', 'Debian "root`n"', "Debian root", "Debian nobody")] + [
            'Install-AkInWsl Debian ak "https://acme.example/`n"', 'Ensure-WslKeepAlive "Debian`n"']
        ran, log = self.ps("".join(f"try {{ {c}; 'taken' }} catch {{ 'refused' }}; " for c in bad))
        self.assertEqual((ran.stdout.split(), log), (["refused"] * len(bad), []))
        kernel = [m.replace("Debian", "kernel-missing") for m in MADE[:2] + MADE[5:]]
        for code, distros, env, code_said, calls, stdin in (
                ("Ensure-WslDistro", "", {"STATUS_RC": "1"}, (0, "reboot-needed"), ["--status", "--install --no-distribution"], None),
                ("Ensure-WslDistro", "", {}, (0, "ready"), MADE, PROVISION.encode()),
                ("Ensure-WslDistro", "", {"LIST_EMPTY": "1"}, (0, "ready"), MADE, PROVISION.encode()),
                ("Ensure-WslDistro kernel-missing", "Debian 1\nkernel-missing 2\n", {}, (0, "ready"), kernel, None),
                ("Ensure-WslDistro", "Debian 1\n", {}, (1, "`wsl --set-version Debian 2`"), MADE[:2], None),
                ("Ensure-WslDistro", "", {"INSTALL_VERSION": "1"}, (1, "`wsl --set-version Debian 2`"), MADE[:5], None),
                ("Ensure-WslDistro", "", {"INSTALL_VERSION": ""}, (1, "registered no Debian"), MADE[:5], None),
                ("Ensure-WslDistro", "Debian 2\n", {"TERMINATE_RC": "1"}, (1, "--terminate Debian exited 1"), MADE[:2] + MADE[5:], None),
                ("Install-AkInWsl", "", {}, (0, ""), ["-d Debian -u ak --exec bash -ls -- https://agorsy.com/install"], b'curl -fsSL "$1" | sh'),
                ("Ensure-WslKeepAlive", "", {}, (0, '-d Debian --exec sh -c "exec sleep infinity"'), [], None)):
            ran, log = self.ps(code, distros, **env)
            self.assertEqual((ran.returncode, code_said[1] in ran.stdout, log, stdin and (self.tmp / "stdin").read_bytes()),
                             (code_said[0], True, calls, stdin), ran.stdout)
        self.assertEqual([self.ps("Ensure-WslKeepAlive", FAIL=step)[0].returncode for step in ("register", "start")], [1, 1])


if __name__ == "__main__":
    unittest.main()
