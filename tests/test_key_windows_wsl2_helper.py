"""tools/windows-machine.ps1 readies a Windows PC's WSL2 Debian for ak's server: its scripts under sh and bash, /etc
and /sbin in a path with a space, PATH only stand-ins; its PowerShell under a `pwsh` on PATH, with a UTF-16LE wsl.exe."""

import os, re, resource, shutil, signal, subprocess, sys, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "tools/windows-machine.ps1"
PROVISION = re.search(r"\$provision = @'\n(.*?)\n'@", SCRIPT.read_text(), re.S).group(1)
INSTALL = re.search(r"--exec bash -ls -- \$InstallUrl\" '(.*)'", SCRIPT.read_text()).group(1)
PWSH = shutil.which("pwsh")
AK = "ak:x:1000:1000::/home/ak:/bin/bash\n"
# Each logs its words; accounts are files in passwd/; chmod first makes /etc's $RACE, a directory if it
# ends in /, as another publishing it meanwhile; curl downloads a script unless it fails with $CURL_RC.
STANDIN = """#!/bin/sh
echo "${0##*/} $*" >>"$ROOT/log"
case ${0##*/} in
id) [ -e "$ROOT/passwd/$2" ] ;;
getent) cat "$ROOT/passwd/$2" ;;
useradd) echo "$4:x:1000:1000::/home/$4:$3" >"$ROOT/passwd/$4" ;;
usermod) exit "${USERMOD_RC:-0}" ;;
userdel) [ -z "$USERDEL_RC" ] || exit "$USERDEL_RC"; rm "$ROOT/passwd/$2" ;;
chmod) case $RACE in */) mkdir "$ROOT/etc/$RACE" ;; ?*) echo theirs >"$ROOT/etc/$RACE" ;; esac
  [ -z "$FAIL_CHMOD" ] || case $2 in *"$FAIL_CHMOD"*) exit 1 ;; esac; exec "$REAL_CHMOD" "$@" ;;
curl) [ -z "$CURL_RC" ] || exit "$CURL_RC"; echo 'echo installed >>"$ROOT/log"' ;;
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
if words[:2] == ["--install", "-d"] and (v := env("INSTALL_VERSION", "2")): (fake / "distros").write_text(f"{{words[2]}} {{v}}\\n")
if words[0] == "--terminate": sys.exit(int(env("TERMINATE_RC", "0")))
if "--exec" in words: (fake / "stdin").write_bytes(sys.stdin.buffer.read())
"""
TASKS = ("function New-ScheduledTaskAction { \"$args\" }; function New-ScheduledTaskTrigger {}; function New-ScheduledTaskSettingsSet {}; "
         "function Register-ScheduledTask { if ($env:FAIL -eq 'register') { Write-Error no }; Write-Host $args }; function Start-ScheduledTask { if ($env:FAIL -eq 'start') { Write-Error no } }; ")
MADE = ["--status", "-l -v", "--set-default-version 2", "--install -d Debian --no-launch", "-l -v", "-d Debian -u root --exec sh -e -s -- ak", "--terminate Debian"]


class WindowsMachine(unittest.TestCase):
    def provision(self, files=(), script=PROVISION, words=("/bin/sh", "-e", "-s", "--", "ak"), **env):
        """`script` run as `words` where sudo, curl and systemctl are, /sbin/init not, and `files`, a "-> "
        text a link, its /etc and /sbin $ROOT's: its run, its stand-ins' words, the files and directories after."""
        self.root = root = Path(tempfile.mkdtemp(), "a machine"); self.addCleanup(shutil.rmtree, root.parent)
        for path in ("bin", "sbin", "etc/sudoers.d", "passwd"): (root / path).mkdir(parents=True)
        (root / "log").write_text(""); (root / "standin").write_text(STANDIN); (root / "standin").chmod(0o755)
        for name in ("sudo", "curl", "systemctl", "id", "getent", "useradd", "usermod", "userdel", "chmod", "apt-get"):
            (root / "bin" / name).symlink_to(root / "standin")
        for name in ("mktemp", "mv", "mkdir", "rm", "cat", "sh"): (root / "bin" / name).symlink_to(shutil.which(name))
        for path, text in dict(files).items(): (root / path).symlink_to(text[3:]) if text.startswith("-> ") else (root / path).write_text(text)
        ran = subprocess.run(words, input=script.replace("/etc/", "$ROOT/etc/").replace("/sbin/", "$ROOT/sbin/"), capture_output=True,
                             text=True, env={"PATH": str(root / "bin"), "ROOT": str(root), "REAL_CHMOD": shutil.which("chmod"), **env})
        return ran, (root / "log").read_text(), {str(p.relative_to(root)): "-> " + os.readlink(p) if p.is_symlink() else os.listdir(p)
            if p.is_dir() else p.read_text() for part in ("etc", "passwd", "sbin") for p in (root / part).rglob("*") if p.name != "sudoers.d"}

    def test_a_new_debian_gets_systemd_its_account_and_wsl_conf(self):
        ran, log, files = self.provision()
        self.assertEqual((ran.returncode, files), (0, {"etc/sudoers.d/ak": "ak ALL=(ALL:ALL) NOPASSWD: ALL\n",
                                                       "etc/wsl.conf": "[boot]\nsystemd=true\n", "passwd/ak": AK}), ran.stderr)
        self.assertEqual([oct((self.root / "etc" / p).stat().st_mode & 0o777) for p in ("sudoers.d/ak", "wsl.conf")], ["0o440", "0o644"])
        self.assertEqual([w in log for w in ("apt-get install -y sudo curl systemd-sysv", "useradd -m -s /bin/bash ak", "usermod -aG sudo ak")], [True] * 3)

    def test_what_is_there_stays_and_what_fails_or_finds_its_name_taken_leaves_all_but_another_s_file_as_it_was(self):
        readme, mine, theirs = {"etc/sudoers.d/README": "x\n"}, {"passwd/ak": AK}, "theirs\n"
        kept = {**mine, "etc/sudoers.d/ak": "kept\n"}
        ran, log, after = self.provision(ready := {**kept, "etc/wsl.conf": "[boot]\nsystemd=true\n[user]\ndefault=me\n", "sbin/init": ""})
        self.assertEqual((ran.returncode, log, after), (0, "id -u ak\ngetent passwd ak\n", ready), ran.stderr)
        for files, env, failed, made, other in (
                ({**kept, "etc/wsl.conf": "-> elsewhere"}, {}, False, False, {}),
                (readme, {"USERMOD_RC": "1"}, True, True, {}), (readme, {"FAIL_CHMOD": "sudoers.d"}, True, True, {}),
                (readme, {"RACE": "sudoers.d/ak"}, True, True, {"etc/sudoers.d/ak": theirs}), (readme, {"RACE": "sudoers.d/ak/"}, True, True, {"etc/sudoers.d/ak": []}),
                ({"etc/sudoers.d/ak": "stale\n"}, {}, True, False, {}), ({"etc/sudoers.d/ak": "-> elsewhere"}, {}, True, False, {}),
                *(({"passwd/ak": f"ak:x:{entry}\n"}, {}, True, False, {}) for entry in (
                    "999:999::/var/lib/ak:/bin/bash", "60000:60000::/home/ak:/bin/sh", "1000:1000::/home/ak:/usr/sbin/nologin", "1000:1000::/home/ak:/bin/false")),
                (mine, {"FAIL_CHMOD": "wsl.conf"}, True, False, {}),
                (mine, {"RACE": "wsl.conf"}, True, False, {"etc/wsl.conf": theirs}), (mine, {"RACE": "wsl.conf/"}, True, False, {"etc/wsl.conf": []})):
            ran, log, after = self.provision(files, **env)   # a new account is undone whole
            self.assertEqual((ran.returncode != 0, after, "useradd" in log, "userdel -r ak" in log), (failed, {**files, **other}, made, made), (env, ran.stderr))
        self.assertIn("run userdel -r ak", self.provision(FAIL_CHMOD="sudoers.d", USERDEL_RC="1")[0].stderr)
        bash, got = (shutil.which("bash"), "--noprofile", "-ls", "--", "https://acme.example/install"), "curl -fsSL https://acme.example/install\n"
        self.assertEqual([(ran.returncode, log) for ran, log, _ in (self.provision(script=INSTALL, words=bash, **env) for env in ({}, {"CURL_RC": "22"}))],
                         [(0, got + "installed\n"), (22, got)])

    def ps(self, code, distros="", fsize=-1, **env):
        """`code` after dot-sourcing the helper, two lines on stdin, what it throws printed, files cut at `fsize` bytes: its run, wsl.exe's calls."""
        (self.tmp / "log").write_text(""); (self.tmp / "distros").write_text(distros)
        ran = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-Command",
             f". $env:HELPER; $PSNativeCommandUseErrorActionPreference = $true; {TASKS}try {{ {code} }} catch {{ $_.Exception.Message; exit 1 }}"],
            input="acme\nacme-dev\n", cwd=self.tmp, capture_output=True, text=True, preexec_fn=lambda: (
                signal.signal(signal.SIGXFSZ, signal.SIG_IGN), resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))),
            env={"PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.tmp), "FAKE": str(self.tmp), "HELPER": str(SCRIPT), **env})
        return ran, (self.tmp / "log").read_text().splitlines()

    def test_powershell(self):
        if not PWSH: self.skipTest("no pwsh on PATH to run the PowerShell with")
        self.tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, self.tmp); (self.tmp / "bin").mkdir()
        (self.tmp / "bin/wsl.exe").write_text(WSL.format(python=sys.executable)); (self.tmp / "bin/wsl.exe").chmod(0o755)
        cases = ((8, 2), (8, 7), (32, 8), (1, 0), (3, 2), (7, 3), (64, 24))
        bash = subprocess.run(["bash", "-c", '. "$0"; while [ $# -gt 0 ]; do linux_share "$1" "$2"; shift 2; done',
                               SCRIPT.with_name("linux-machine.sh"), *map(str, sum(cases, ()))], capture_output=True, text=True)
        shares = self.ps("; ".join(f"Get-LinuxShare {t} {f}" for t, f in cases))[0].stdout.split()
        self.assertEqual((shares[:3], shares), (["6", "4", "24"], bash.stdout.split()))
        (self.tmp / "my home").mkdir(); home, said = self.tmp / "my home", self.ps("Ensure-WslConfig 'my home' 6 4; Ensure-WslConfig 'my home' 9 9")[0].stdout
        self.assertEqual((said.split(), [p.name for p in home.iterdir()], (home / ".wslconfig").read_text()),
                         (["True", "False"], [".wslconfig"], "[wsl2]\nmemory=6GB\nprocessors=4\n"))
        # CoreCLR starts under a file size limit only without W^X, which maps a file of its own.
        (home / ".wslconfig").unlink(); ran = self.ps("Ensure-WslConfig 'my home' 6 4", fsize=10, DOTNET_EnableWriteXorExecute="0")[0]
        self.assertEqual((ran.returncode, list(home.iterdir())), (1, []), ran.stdout)
        bad = [f"Ensure-WslDistro {a}" for a in ('"Debian`n"', 'Debian "ak`n"', 'Debian "root`n"', "Debian root", "Debian nobody")] + [
            'Install-AkInWsl Debian ak "https://acme.example/`n"', 'Ensure-WslKeepAlive "Debian`n"']
        ran, log = self.ps("".join(f"try {{ {c}; 'taken' }} catch {{ 'refused' }}; " for c in bad))
        self.assertEqual((ran.stdout.split(), log), (["refused"] * len(bad), []))
        named = lambda distro: [m.replace("Debian", distro) for m in MADE[:2] + MADE[5:]]
        # Windows PowerShell's process writer would start Install-AkInWsl's script with this BOM; the caller keeps its encoding and input.
        install = "[Console]::InputEncoding = [Text.Encoding]::UTF8; $a = [Console]::ReadLine(); try { Install-AkInWsl } finally { [Console]::InputEncoding.GetPreamble().Length; $a; [Console]::ReadLine() }"
        for code, distros, env, code_said, calls, stdin in (
                ("Ensure-WslDistro", "", {"STATUS_RC": "1"}, (0, "reboot-needed"), ["--status", "--install --no-distribution"], None),
                ("Ensure-WslDistro", "", {}, (0, "ready"), MADE, PROVISION.encode()),
                ("Ensure-WslDistro", "", {"LIST_EMPTY": "1"}, (0, "ready"), MADE, PROVISION.encode()),
                ("Ensure-WslDistro kernel-missing", "Debian 1\nkernel-missing 2\n", {}, (0, "ready"), named("kernel-missing"), None),
                ("Ensure-WslDistro NAME", "NAME 2\n", {}, (0, "ready"), named("NAME"), None),
                ("Ensure-WslDistro", "Debian 1\n", {}, (1, "`wsl --set-version Debian 2`"), MADE[:2], None),
                ("Ensure-WslDistro", "", {"INSTALL_VERSION": "1"}, (1, "`wsl --set-version Debian 2`"), MADE[:5], None),
                ("Ensure-WslDistro", "", {"INSTALL_VERSION": ""}, (1, "registered no Debian"), MADE[:5], None),
                ("Ensure-WslDistro", "Debian 2\n", {"TERMINATE_RC": "1"}, (1, "--terminate Debian exited 1"), MADE[:2] + MADE[5:], None),
                (install, "", {}, (0, "3\nacme\nacme-dev\n"), ["-d Debian -u ak --exec bash -ls -- https://agorsy.com/install"], b'set -o pipefail; curl -fsSL "$1" | sh -s -- --server'),
                (install, "", {"PATH": "/no wsl.exe"}, (1, "3\nacme\nacme-dev\n"), [], None),
                ("Ensure-WslKeepAlive", "", {}, (0, '-d Debian --exec sh -c "exec sleep infinity"'), [], None)):
            ran, log = self.ps(code, distros, **env)
            self.assertEqual((ran.returncode, code_said[1] in ran.stdout, log, stdin and (self.tmp / "stdin").read_bytes()),
                             (code_said[0], True, calls, stdin), ran.stdout)
        self.assertEqual([self.ps("Ensure-WslKeepAlive", FAIL=step)[0].returncode for step in ("register", "start")], [1, 1])


if __name__ == "__main__":
    unittest.main()
