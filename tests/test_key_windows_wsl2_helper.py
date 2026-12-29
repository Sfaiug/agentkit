"""tools/windows-machine.ps1 readies a Windows PC's WSL2 Debian for ak's server: its scripts under sh and bash, /etc
and /sbin in a path with a space, PATH only stand-ins; its PowerShell under a `pwsh` on PATH, with a UTF-16LE wsl.exe."""

import os, re, resource, shlex, shutil, signal, subprocess, sys, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "tools/windows-machine.ps1"
PROVISION = re.search(r"\$provision = @'\n(.*?)\n'@", SCRIPT.read_text(), re.S).group(1)
INSTALL = re.search(r"\$cmd = '(.*)'", SCRIPT.read_text()).group(1)
PWSH = shutil.which("pwsh")
AK = "ak:x:1000:1000::/home/ak:/bin/bash\n"
RULE = "ak ALL=(ALL:ALL) NOPASSWD: ALL\n"
# Each logs its words; accounts are files in passwd/; chmod first makes /etc's $RACE, a directory if it
# ends in /, as another publishing it meanwhile; curl downloads a script unless it fails with $CURL_RC.
STANDIN = """#!/bin/sh
echo "${0##*/} $*" >>"$ROOT/log"
case ${0##*/} in
id) [ -e "$ROOT/passwd/$2" ] ;;
getent) cat "$ROOT/passwd/$2" ;;
useradd) [ -z "$ARRIVAL" ] || printf '%s' "$ARRIVAL" >"$ROOT/passwd/$6"
  if [ -n "$REPLACE_RULE" ]; then rm "$ROOT/etc/sudoers.d/$6"; printf '%s' "$REPLACE_RULE" >"$ROOT/etc/sudoers.d/$6"; fi
  [ -z "$USERADD_RC" ] || exit "$USERADD_RC"; echo "$6:x:1000:1000::/home/$6:$3" >"$ROOT/passwd/$6" ;;
chmod) case $RACE in */) mkdir "$ROOT/etc/$RACE" ;; ?*) echo theirs >"$ROOT/etc/$RACE" ;; esac
  [ -z "$FAIL_CHMOD" ] || case $2 in *"$FAIL_CHMOD"*) exit 1 ;; esac; exec "$REAL_CHMOD" "$@" ;;
curl) [ -z "$CURL_RC" ] || exit "$CURL_RC"; echo 'echo installed >>"$ROOT/log"' ;;
esac
"""
# Its distros are `distros`' "NAME VERSION" lines; with none, its list fails as a new host's does.
WSL = """#!{python}
import os, shlex, sys
from pathlib import Path
words, fake, env = sys.argv[1:], Path(os.environ["FAKE"]), os.environ.get
with open(fake / "log", "a") as log: log.write(shlex.join(words) + "\\n")
rows = [["NAME", "VERSION"]] + [row.split() for row in (fake / "distros").read_text().splitlines()]
if words == ["--status"]: sys.exit(int(env("STATUS_RC", "0")))
if words == ["-l", "-v"] and len(rows) == 1 and not env("LIST_EMPTY"): sys.exit(print("none") or 255)
if words == ["-l", "-v"]: sys.stdout.buffer.write("".join(f"* {{n}}  Wird ausgeführt  {{v}}\\r\\n" for n, v in rows).encode("utf-16-le"))
if words == ["--install", "--help"]:
    if not env("HELP"): sys.exit(print("Try wsl.exe --help") or 255)
    sys.stdout.buffer.write(env("HELP").encode("utf-16-le"))
if words == ["--help"]:
    usage = "    --install [Options]\\r\\n        " + env("OPTIONS", "--name <Name>") + "\\r\\n    --mount <Disk>\\r\\n        --name <Name>\\r\\n"
    sys.stdout.buffer.write(usage.encode(env("ENC", "utf-16-le"))); sys.exit(255)
if words[:2] == ["--install", "-d"] and (v := env("INSTALL_VERSION", "2")):
    name = words[words.index("--name") + 1] if "--name" in words else words[2]
    with open(fake / "distros", "a") as out: out.write(f"{{name}} {{v}}\\n")
if words[0] == "--terminate": sys.exit(int(env("TERMINATE_RC", "0")))
if "--exec" in words: (fake / "stdin").write_bytes(sys.stdin.buffer.read())
"""
TASKS = """
function New-ScheduledTaskAction { "$args" }
function New-ScheduledTaskTrigger { "$args" }
function New-ScheduledTaskSettingsSet {}
function New-ScheduledTaskPrincipal { "$args" }
function Register-ScheduledTask($TaskName, $Action, $Trigger, $Settings, $Principal, [switch]$Force) {
    Write-Host "register $TaskName $Action $Trigger [$Principal]"
    if ($env:FAIL -eq 'register' -or ($env:FAIL -eq 'boot' -and $Trigger -contains '-AtStartup')) { Write-Error no }
}
function Start-ScheduledTask { Write-Host "start $args"; if ($env:FAIL -eq 'start') { Write-Error no } }
"""
LIST = ["--status", "-l -v"]
HELP = LIST + ["--install --help"]
CREATE = ["--set-default-version 2", "--install -d Debian --name ak --no-launch", "-l -v"]


def provision_calls(distro="ak", drive="c"):
    return [f"-d {distro} -u root --exec sh -e -s -- ak {drive}", f"--terminate {distro}"]


class WindowsMachine(unittest.TestCase):
    def provision(self, files=(), script=PROVISION, words=("/bin/sh", "-e", "-s", "--", "ak", "d"), **env):
        """`script` run as `words` where sudo, curl and systemctl are, /sbin/init not, and `files`, a "-> "
        text a link, its /etc and /sbin $ROOT's: its run, its stand-ins' words, the files and directories after."""
        self.root = root = Path(tempfile.mkdtemp(), "a machine"); self.addCleanup(shutil.rmtree, root.parent)
        for path in ("bin", "sbin", "etc/sudoers.d", "passwd"): (root / path).mkdir(parents=True)
        (root / "log").write_text(""); (root / "standin").write_text(STANDIN); (root / "standin").chmod(0o755)
        for name in ("sudo", "curl", "systemctl", "id", "getent", "useradd", "chmod", "apt-get"):
            (root / "bin" / name).symlink_to(root / "standin")
        for name in ("mktemp", "mv", "mkdir", "rm", "cat", "cmp", "sh", "awk"): (root / "bin" / name).symlink_to(shutil.which(name))
        for path, text in dict(files).items():
            if text == []: (root / path).mkdir()
            elif text.startswith("-> "): (root / path).symlink_to(text[3:])
            else: (root / path).write_text(text)
        ran = subprocess.run(words, input=script.replace("/etc/", "$ROOT/etc/").replace("/sbin/", "$ROOT/sbin/"), capture_output=True,
                             text=True, env={"PATH": str(root / "bin"), "ROOT": str(root), "REAL_CHMOD": shutil.which("chmod"), **env})
        return ran, (root / "log").read_text(), {str(p.relative_to(root)): "-> " + os.readlink(p) if p.is_symlink() else os.listdir(p)
            if p.is_dir() else p.read_bytes().decode() for part in ("etc", "passwd", "sbin") for p in (root / part).rglob("*") if p.name != "sudoers.d"}

    def test_a_new_debian_gets_systemd_its_account_and_wsl_conf(self):
        ran, log, files = self.provision()
        self.assertEqual((ran.returncode, files), (0, {"etc/sudoers.d/ak": RULE,
                                                       "etc/wsl.conf": "[boot]\nsystemd=true\n", "passwd/ak": AK, "etc/ak-host-drive": "/mnt/d\n"}), ran.stderr)
        self.assertEqual([oct((self.root / "etc" / p).stat().st_mode & 0o777) for p in ("sudoers.d/ak", "wsl.conf", "ak-host-drive")], ["0o440", "0o644", "0o644"])
        self.assertEqual([w in log for w in ("apt-get install -y sudo curl systemd-sysv", "useradd -m -s /bin/bash -G sudo ak")], [True] * 2)

    def test_existing_config_must_enable_systemd_and_only_the_drive_is_replaced(self):
        ready = {"passwd/ak": AK, "etc/sudoers.d/ak": "kept\n", "sbin/init": "", "etc/ak-host-drive": "/mnt/c\n"}
        for conf in ("[boot]\nsystemd=true\n[user]\ndefault=me\n", " [boot] # init\n; comment\n\n systemd = TrUe # yes\n",
                     *("[boot]\nsystemd=" + value for value in ("true\\\n", '"true"\\\n', "tr\\\nue\\\n", "true\\\n\n")),
                     "[boot]\r\ncommand=echo \\\r\nsystemd=true\r\n", "[boot]\r\nsystemd=tr\\\nue\r\n", "[boot]\rsystemd=true\r",
                     "[boot]\n[]\nsystemd=true\n", "[boot]\n[ user ]\nsystemd=true\n", "[boot]\n[boot-extra]\nsystemd=true\n",
                     '[BOOT]\nSystemd="TRUE"\n', "[boot]\nsystemd=tr\\\nue\n", "[boot]\nsystemd=true\nsystemd=false\n"):
            files = {**ready, "etc/wsl.conf": conf}
            ran, log, after = self.provision(files)
            self.assertEqual((ran.returncode, after), (0, {**files, "etc/ak-host-drive": "/mnt/d\n"}), ran.stderr)
            self.assertRegex(log, rf"\Aid -u ak\ngetent passwd ak\nchmod 0644 {re.escape(str(self.root))}/etc/\.ak-host-drive\.\w+\n\Z")
        for conf in ("", [], "-> elsewhere", "-> valid", "systemd=true\n[boot]\n", "[boot]\n#systemd=true\n; systemd=true",
                     "[boot]\r# disabled\rsystemd=true\r", "[boot] # disabled\rsystemd=true\n", "[boot]\rcommand=echo \\q\rsystemd=true\r",
                     "[boot]\n[user] ; copied\nsystemd=true\n", "[boot]\n[other_section]\nsystemd=true\n",
                     "[boot] ; init\nsystemd=true", "[boot]\nsystemd=true ; init", "[boot]\nsystemd=false\nsystemd=true",
                     "[boot]\ncommand=echo \\\nsystemd=true", '[boot]\nsystemd="true#no"', '[boot]\nsystemd="true "',
                     "[boot]\n[user]\nsystemd=true", "[boot]\nsystemd=false", "[boot]\nsystemd=trueish", "[boot]\nsystemd=true\\"):
            files = {"etc/wsl.conf": conf, "etc/valid": "[boot]\nsystemd=true\n"}
            ran, log, after = self.provision(files)
            self.assertEqual((ran.returncode, log, after), (1, "", files), conf)
            self.assertIn("[boot]\nsystemd=true", ran.stderr)
        for record, env in (("-> wsl.conf", {}), ("/mnt/c\n", {"FAIL_CHMOD": "ak-host-drive"})):
            files = {**ready, "etc/wsl.conf": "[boot]\nsystemd=true\n", "etc/ak-host-drive": record}
            ran, _, after = self.provision(files, **env)
            self.assertEqual((ran.returncode, after), (1, files), ran.stderr)

    def test_what_is_there_stays_and_what_fails_or_finds_its_name_taken_leaves_all_but_another_s_file_as_it_was(self):
        readme, mine, theirs, rule = {"etc/sudoers.d/README": "x\n"}, {"passwd/ak": AK}, "theirs\n", {"etc/sudoers.d/ak": RULE}
        arrival = AK.replace("1000", "1001")
        rest = {"etc/wsl.conf": "[boot]\nsystemd=true\n", "etc/ak-host-drive": "/mnt/d\n"}
        for files, env, failed, made, other in (
                # cut off between its rule and its account, the next run goes on
                (mine, {}, False, False, rest), (rule, {}, False, True, {**mine, **rest}),
                (readme, {"USERADD_RC": "1"}, True, True, {}), (rule, {"USERADD_RC": "1"}, True, True, {}),
                (readme, {"USERADD_RC": "9", "ARRIVAL": arrival}, True, True, {"passwd/ak": arrival}),
                (readme, {"USERADD_RC": "9", "ARRIVAL": arrival, "REPLACE_RULE": RULE}, True, True, {"passwd/ak": arrival, **rule}),
                (readme, {"USERADD_RC": "137"}, True, True, rule), (readme, {"FAIL_CHMOD": "sudoers.d"}, True, False, {}),
                (readme, {"RACE": "sudoers.d/ak"}, True, False, {"etc/sudoers.d/ak": theirs}), (readme, {"RACE": "sudoers.d/ak/"}, True, False, {"etc/sudoers.d/ak": []}),
                *(({"etc/sudoers.d/ak": text}, {}, True, False, {}) for text in (
                    "stale\n", "-> elsewhere", [], RULE.rstrip(), RULE + "\n", RULE.encode("utf-16le").decode("ascii"))),
                *(({"passwd/ak": f"ak:x:{entry}\n"}, {}, True, False, {}) for entry in (
                    "999:999::/var/lib/ak:/bin/bash", "60000:60000::/home/ak:/bin/sh", "1000:1000::/home/ak:/usr/sbin/nologin", "1000:1000::/home/ak:/bin/false")),
                (mine, {"FAIL_CHMOD": "wsl.conf"}, True, False, {}),
                (mine, {"RACE": "wsl.conf"}, True, False, {"etc/wsl.conf": theirs}), (mine, {"RACE": "wsl.conf/"}, True, False, {"etc/wsl.conf": []})):
            ran, log, after = self.provision(files, **env)
            self.assertEqual((ran.returncode != 0, after, "useradd" in log), (failed, {**files, **other}, made), (env, ran.stderr))
        bash, got = (shutil.which("bash"), "--noprofile", "-lc", INSTALL, "_", "https://acme.example/install"), "curl -fsSL https://acme.example/install\n"
        self.assertEqual([(ran.returncode, log) for ran, log, _ in (self.provision(script="", words=bash, **env) for env in ({}, {"CURL_RC": "22"}))],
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
        create = HELP + ["--help"] + CREATE
        made = create + provision_calls()
        debian = LIST + ["--set-default-version 2", "--install -d Debian --no-launch", "-l -v"] + provision_calls("Debian")
        # Windows PowerShell's process writer would start a piped script with this BOM; the caller keeps its encoding and input.
        bom = lambda call: f"[Console]::InputEncoding = [Text.Encoding]::UTF8; $a = [Console]::ReadLine(); try {{ {call} }} finally {{ [Console]::InputEncoding.GetPreamble().Length; $a; [Console]::ReadLine() }}"
        install = bom("Invoke-Wsl '--install --no-distribution' 'x'")
        for code, distros, env, code_said, calls, stdin in (
                ("Ensure-WslDistro", "", {"STATUS_RC": "1"}, (0, "reboot-needed"), ["--status", "--install --no-distribution"], None),
                ("Ensure-WslDistro", "", {}, (0, "ready"), made, PROVISION.encode()),
                ("Ensure-WslDistro", "", {"LIST_EMPTY": "1", "HELP": "--name <Name>"}, (0, "ready"), HELP + CREATE + provision_calls(), PROVISION.encode()),
                ("Ensure-WslDistro", "Debian 2\n", {"LOCALAPPDATA": r"D:\app", "USERPROFILE": r"C:\me", "ENC": "utf-8"},
                 (0, "ready"), create + provision_calls(drive="d"), PROVISION.encode()),
                ("Ensure-WslDistro", "Debian 2\n", {"HELP": "--no-launch"}, (1, "wsl --update"), HELP, None),
                ("Ensure-WslDistro", "Debian 2\n", {"OPTIONS": "--no-launch"}, (1, "wsl --update"), HELP + ["--help"], None),
                ("Ensure-WslDistro Debian", "", {"HELP": ""}, (0, "ready"), debian, None),
                ("Ensure-WslDistro kernel-missing", "Debian 1\nkernel-missing 2\n", {"LOCALAPPDATA": "bad", "USERPROFILE": r"F:\me"},
                 (0, "ready"), LIST + provision_calls("kernel-missing", "f"), None),
                ("Ensure-WslDistro NAME", "NAME 2\n", {}, (0, "ready"), LIST + provision_calls("NAME"), None),
                ("Ensure-WslDistro", "ak 1\n", {}, (1, "`wsl --set-version ak 2`"), LIST, None),
                ("Ensure-WslDistro", "", {"INSTALL_VERSION": "1"}, (1, "`wsl --set-version ak 2`"), create, None),
                ("Ensure-WslDistro", "", {"INSTALL_VERSION": ""}, (1, "registered no ak"), create, None),
                ("Ensure-WslDistro", "ak 2\n", {"TERMINATE_RC": "1"}, (1, "--terminate ak exited 1"), LIST + provision_calls(), None),
                (bom("Ensure-WslDistro"), "ak 2\n", {}, (0, "3\nacme\nacme-dev\n"), LIST + provision_calls(), PROVISION.encode()),
                (install, "", {"PATH": "/no wsl.exe"}, (1, "3\nacme\nacme-dev\n"), [], None),
                ("Install-AkInWsl", "", {}, (0, ""), [f"-d ak -u ak --exec bash -lc {shlex.quote(INSTALL)} _ https://agorsy.com/install"], b"acme\nacme-dev\n")):
            ran, log = self.ps(code, distros, **env)
            self.assertEqual((ran.returncode, code_said[1] in ran.stdout, log, stdin and (self.tmp / "stdin").read_bytes()),
                             (code_said[0], True, calls, stdin), ran.stdout)
        action = 'register agentkit-wsl-keepalive -Execute wsl.exe -Argument -d ak --exec sh -c "exec sleep infinity" '
        logon = r"-AtLogOn -User acme\me"
        for fail in ("", "boot"):
            ran, log = self.ps("Ensure-WslKeepAlive", FAIL=fail, USERDOMAIN="acme", USERNAME="me")
            self.assertEqual(log, [])
            lines = ran.stdout.splitlines()
            both = action + "-AtStartup " + logon + r" [-UserId acme\me -LogonType S4U]"
            self.assertEqual((ran.returncode, lines[0], lines[-1]), (0, both, "start agentkit-wsl-keepalive"), ran.stdout)
            self.assertEqual(len(lines), 4 if fail else 2)
            if fail:
                self.assertEqual(lines[1], action + logon + " []")
                self.assertIn("Administrator", lines[2])
        self.assertEqual([self.ps("Ensure-WslKeepAlive", FAIL=step)[0].returncode for step in ("register", "start")], [1, 1])


if __name__ == "__main__":
    unittest.main()
