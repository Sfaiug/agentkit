"""`install.ps1 --server` readies WSL2 Debian through tools/windows-machine.ps1 and writes an `ak.ps1` that hands ak its
words as one Base64 word, which a python3 line with no space, double quote or backslash unpacks: Windows PowerShell
5.1's Legacy quoting, which drops "" and strips embedded double quotes, passes both whole.  That line and the Linux
installer's call run here always; install.ps1 and its shim under a `pwsh` on PATH, with a stand-in wsl.exe."""

import base64, json, os, pty, re, shlex, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "install.ps1"
LINE = re.search(r'--exec python3 -c "([^"]*)" \$b64', SCRIPT.read_text()).group(1)
INSTALL = re.search(r"\$cmd = '(.*)'", (ROOT / "tools/windows-machine.ps1").read_text()).group(1)
PWSH = shutil.which("pwsh")
WORDS = ([], [""], ["run", "", 'fix "menu"', ""])
AK = "#!{python}\nimport json, sys\nprint(json.dumps(sys.argv[1:]), flush=True)\nsys.exit(7)\n"
# curl's script prints the words sh hands it.
CURL = "#!/bin/sh\necho 'echo \"$@\"'\n"
# Logs its words; runs python3 as ak, whose home is linux/; has ak and Debian on WSL 2; --status exits $STATUS_RC; the distros
# running are $RUNNING's, and with none its list fails.
WSL = """#!{python}
import os, shlex, sys
w, env = sys.argv[1:], os.environ.get
with open(env("FAKE") + "/log", "a") as log: log.write(shlex.join(w) + "\\n")
if w[:6] == ["-d", "ak", "-u", "ak", "--exec", "python3"]: os.execve(sys.executable, ["python3", *w[6:]], {{**os.environ, "HOME": env("FAKE") + "/linux"}})
if "--exec" in w: sys.stdin.buffer.read()
if w == ["-l", "-v"]: sys.stdout.buffer.write("* Debian  Running  2\\r\\n  ak  Stopped  2\\r\\n".encode("utf-16-le"))
if w == ["-l", "--running", "-q"]: sys.stdout.buffer.write(env("RUNNING", "").encode("utf-16-le")); sys.exit(0 if env("RUNNING") else 1)
sys.exit(int(env("STATUS_RC", "0")) if w == ["--status"] else 0)
"""
# The helper but for what only Windows has: 32 GB of memory and Task Scheduler.
STUBS = """. $env:MACHINE
function Get-CimInstance {{ [pscustomobject]@{{ TotalPhysicalMemory = 32GB }} }}
function Ensure-WslKeepAlive($Distro) {{ Add-Content "$env:FAKE/log" "keep $Distro" }}
"""


class WindowsWsl2Server(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve(); self.addCleanup(shutil.rmtree, self.tmp)
        self.helper = self.tmp / "O’Brien/helper.ps1"   # PowerShell reads ’ as it does '
        for path, text in (("linux/.local/bin/ak", AK), ("bin/wsl.exe", WSL), ("bin/curl", CURL), ("O’Brien/helper.ps1", STUBS)):
            (self.tmp / path).parent.mkdir(parents=True, exist_ok=True); (self.tmp / path).write_text(text.format(python=sys.executable)); (self.tmp / path).chmod(0o755)

    def env(self, **extra):
        return {**os.environ, "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.tmp), "FAKE": str(self.tmp),
                "INSTALL": str(SCRIPT), "HELPER": str(self.helper), "MACHINE": str(ROOT / "tools/windows-machine.ps1"), **extra}

    def test_the_python3_line_hands_ak_every_word_whole(self):
        self.assertRegex(LINE, r'\A[^\s"\\]+\Z')
        for words in WORDS:
            b64 = base64.b64encode("\0".join(["~/.local/bin/ak", *words]).encode()).decode()
            ran = subprocess.run([sys.executable, "-c", LINE, b64], capture_output=True, text=True, env={**os.environ, "HOME": str(self.tmp / "linux")})
            self.assertEqual((ran.returncode, json.loads(ran.stdout)), (7, words), ran.stderr)

    def test_wsl_runs_the_linux_installer_as_a_server(self):
        ran = subprocess.run(["bash", "-c", INSTALL, "_", "https://acme.example/install"], capture_output=True, text=True, env=self.env())
        self.assertEqual((ran.returncode, ran.stdout), (0, "--server\n"), ran.stderr)

    def ps(self, code, cwd=None, **env):
        """`code` under PowerShell 7's strictest native-command settings: its run, and wsl.exe's calls."""
        if not PWSH: self.skipTest("no pwsh on PATH")
        (self.tmp / "log").write_text("")
        ran = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-Command", "$ErrorActionPreference = 'Stop'; $PSNativeCommandUseErrorActionPreference = $true; " + code],
                             cwd=cwd or self.tmp, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", env=self.env(**env))
        return ran, (self.tmp / "log").read_text().splitlines()

    def test_server_and_client_exclude_each_other(self):
        ran, log = self.ps("& $env:INSTALL --server --client acme -SkipPath; exit $LASTEXITCODE")
        self.assertEqual((ran.returncode, log), (2, []), ran.stderr)

    def test_a_reboot_exits_0_with_the_command_that_installs_the_same_again(self):
        home, kit = self.tmp / "O’Brien/home", self.tmp / "O’Brien/kit"
        ran, log = self.ps("& $env:INSTALL --server -HomeDir $env:H -InstallDir $env:I -MachineHelper $env:HELPER -SkipPath; exit $LASTEXITCODE",
                           STATUS_RC="1", H="O’Brien/home", I="O’Brien/kit")
        quote = lambda path: "'" + re.sub("['\u2018-\u201b]", r"\g<0>\g<0>", str(path)) + "'"
        again = f"& {quote(SCRIPT)} --server -HomeDir {quote(home)} -InstallDir {quote(kit)} -MachineHelper {quote(self.helper)} -SkipPath"
        self.assertEqual((ran.returncode, ran.stdout.splitlines()[-1], log, (home / ".agentkit/ak.ps1").exists()),
                         (0, "  " + again, ["--status", "--install --no-distribution"], False), ran.stderr)
        (self.tmp / "elsewhere").mkdir()   # PowerShell starts elsewhere after a reboot
        ran, _ = self.ps(again + "; exit $LASTEXITCODE", cwd=self.tmp / "elsewhere")
        self.assertEqual((ran.returncode, (home / ".agentkit/ak.ps1").is_file()), (0, True), ran.stderr)

    def test_input_ending_at_the_prompt_cancels_before_anything_starts(self):
        if not PWSH: self.skipTest("no pwsh on PATH")
        master, slave = pty.openpty(); self.addCleanup(os.close, master)
        ran = subprocess.Popen([PWSH, "-NoProfile", "-Command", "& $env:INSTALL -HomeDir home -SkipPath -MachineHelper $env:HELPER; exit $LASTEXITCODE"],
                               cwd=self.tmp, stdin=slave, stdout=slave, stderr=slave, env=self.env(), start_new_session=True)
        os.close(slave)
        # Ctrl+D ends a terminal's input as Ctrl+Z, Enter a Windows console's; sent until PowerShell, not the terminal, reads it.
        for _ in range(300):
            if ran.poll() is not None: break
            os.write(master, b"\x04"); time.sleep(0.2)
        else: ran.kill()
        self.assertEqual((ran.wait(), (self.tmp / "home").exists(), (self.tmp / "log").exists()), (2, False, False))

    def test_a_relative_home_holds_wslconfig_and_shims_whose_words_reach_ak_whole(self):
        (self.tmp / "elsewhere").mkdir(); home = self.tmp / "elsewhere/my home"
        (home / ".local/bin").mkdir(parents=True)
        (home / ".local/bin/ak.ps1").write_text("exit 1")
        # Set-Location moves PowerShell but not .NET's current directory, where a path .NET resolved would land.
        install = "Set-Location elsewhere; & $env:INSTALL --server -HomeDir 'my home' -SkipPath -MachineHelper $env:HELPER; exit $LASTEXITCODE"
        ran, log = self.ps(install, RUNNING="Debian\r\n", LOCALAPPDATA=r"D:\app")
        self.assertEqual((ran.returncode, sorted(str(p.relative_to(home)) for p in home.rglob("*") if p.is_file()), (self.tmp / "my home").exists()),
                         (0, [".agentkit/ak.ps1", ".local/bin/ak.cmd", ".wslconfig"], False), ran.stderr)
        self.assertEqual(log, ["--status", "-l -v", "-d ak -u root --exec sh -e -s -- ak d", "--terminate ak", "-l --running -q",
                               "keep ak", f"-d ak -u ak --exec bash -lc {shlex.quote(INSTALL)} _ https://agorsy.com/install"])
        self.assertEqual(((home / ".wslconfig").read_text().splitlines()[:2], "`wsl --shutdown` applies" in ran.stdout),
                         (["[wsl2]", "memory=16GB"], True))
        self.assertEqual((home / ".local/bin/ak.cmd").read_bytes(),
                         b'@echo off\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0..\\..\\.agentkit\\ak.ps1" %*\r\n')
        ak = home / ".agentkit/ak.ps1"
        self.assertFalse(ak.read_bytes().startswith(b"\xef\xbb\xbf"))
        ran, _ = self.ps(install.replace("my home", "new home"))   # nothing else running
        self.assertEqual((ran.returncode, "`wsl --shutdown` applies" in ran.stdout), (0, False), ran.stderr)
        for mode in ("Legacy", "Standard"):   # Legacy is Windows PowerShell 5.1's
            ran, _ = self.ps("$PSNativeCommandArgumentPassing = $env:MODE; foreach ($w in (ConvertFrom-Json $env:WORDS -NoEnumerate)) { & $env:AK @w; $LASTEXITCODE }; "
                             "& $env:AK \"a`0b\"; $LASTEXITCODE; $env:PATH = ''; & $env:AK run; $LASTEXITCODE", MODE=mode, WORDS=json.dumps(WORDS), AK=str(ak))
            self.assertEqual(ran.stdout.splitlines(), [line for words in WORDS for line in (json.dumps(words), "7")] + ["2", "1"], (mode, ran.stderr))


if __name__ == "__main__":
    unittest.main()
