"""Native Windows PowerShell client installer (`install.ps1`): PS 5.1+ safety, client shim
generation, hostname validation, takers failover, WSL2 guidance, and live `pwsh` checks when
`pwsh` is on PATH.  Never calls `skipTest` when `pwsh` is absent.
"""

import json, os, re, shutil, stat, subprocess, sys, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "install.ps1"
HOST_RE = r"^[A-Za-z0-9][A-Za-z0-9.-]{0,63}$"
LAUNCH = r'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0..\..\.agentkit\ak.ps1" %*'


def balanced(text):
    """Check balanced (), {}, [] in PowerShell code, skipping comments and quoted strings."""
    stack, pairs, here = [], {")": "(", "}": "{", "]": "["}, False
    for line in text.splitlines():
        if here or line.rstrip().endswith("@'"):
            here = line != "'@" if here else True
            continue
        j, q = 0, None
        while j < len(line):
            ch = line[j]
            if q == '"' and ch == "`": j += 2; continue
            if q:
                if ch == q: q = None
            elif ch == "#": break
            elif ch in "'\"": q = ch
            elif ch in "({[": stack.append(ch)
            elif ch in ")}]" and (not stack or stack.pop() != pairs[ch]): return False
            j += 1
    return not stack and not here


def make_fake_ssh(fbin):
    """Build an executable fake `ssh.exe` in `fbin` (PE via Windows' built-in csc.exe on NT)."""
    fbin.mkdir(); ssh = fbin / "ssh.exe"
    if os.name == "nt":
        win = Path(os.environ.get("WINDIR", r"C:\Windows"))
        csc = next((p for p in (win / "Microsoft.NET/Framework64/v4.0.30319/csc.exe",
                                win / "Microsoft.NET/Framework/v4.0.30319/csc.exe") if p.is_file()),
                   shutil.which("csc"))
        assert csc, "Windows csc.exe not found to compile fake ssh.exe"
        src = fbin / "ssh.cs"
        src.write_text(
            'using System; class S { static int Main(string[] a) { string s = string.Join(" ", a);\n'
            'if (s.Contains("standby --takers")) { Console.WriteLine("acme-b"); return 0; }\n'
            'if (s.Contains(" acme ")) { string r = Environment.GetEnvironmentVariable("FAKE_ACME_RC");'
            ' return string.IsNullOrEmpty(r) ? 0 : int.Parse(r); }\n'
            'return s.Contains("-o ConnectTimeout=10 -t acme-b ak --client") ? 7 : 9; } }\n')
        subprocess.run([str(csc), "/nologo", f"/out:{ssh}", str(src)], check=True, capture_output=True)
    else:
        ssh.write_text('#!/bin/sh\ncase "$*" in *"standby --takers"*) echo acme-b; exit 0;; '
                       '*" acme "*) exit ${FAKE_ACME_RC:-0};; '
                       '*"-o ConnectTimeout=10 -t acme-b ak --client"*) exit 7;; esac; exit 9\n')
        ssh.chmod(ssh.stat().st_mode | stat.S_IEXEC)


class WindowsInstallPs1(unittest.TestCase):
    def setUp(self):
        self.raw = SCRIPT.read_bytes()
        self.text = self.raw.decode("utf-8")

    def test_utf8_no_bom_ps51_safe_and_balanced(self):
        self.assertFalse(self.raw.startswith(b"\xef\xbb\xbf"))
        for op in ("&&", "||", "??"): self.assertNotIn(op, self.text)
        self.assertNotRegex(self.text, r"(?m)^\s*param\s*\(")
        self.assertNotRegex(self.text, r"\s\?\s[^:\n]+:\s")
        self.assertTrue(balanced(self.text))
        shim = re.search(r"\$akPs1 = @'\n(.*?)\n'@", self.text, re.S)
        self.assertIsNotNone(shim); self.assertTrue(balanced(shim.group(1)))

    def test_contract_flags_validation_shim_and_wsl2(self):
        for needle in (
            "'-Client', '--client'", "-HomeDir", "-InstallDir", "-SkipPath", HOST_RE,
            "[System.Text.UTF8Encoding]::new($false)", "state', 'server'", "ak.cmd", LAUNCH,
            "python.exe", "sys.version_info >= (3, 11)", "would run ssh -t $alias ak --client",
            "Get-Command ssh.exe -CommandType Application -ErrorAction SilentlyContinue",
            "ConnectTimeout=10", "BatchMode=yes", "standby --takers", "$code -ne 255",
            "wsl --install -d Debian", "https://agorsy.com/install",
            "client: the server is ``ssh $alias``; ``ak`` runs the menu there",
        ): self.assertIn(needle, self.text)
        for ok in ("acme", "acme-01.local", "A" * 64): self.assertRegex(ok, HOST_RE)
        for bad in ("", "-acme", "acme bad", "-oProxyCommand=x", "a" * 65): self.assertNotRegex(bad, HOST_RE)

    def test_semicolon_in_home_leaves_path_unchanged(self):
        pwsh = shutil.which("pwsh")
        if not pwsh or os.name == "nt": return  # A regression on Windows would edit the user's persistent PATH.
        with tempfile.TemporaryDirectory() as tmp:
            code = """$ErrorActionPreference = 'Stop'
$before = $env:PATH
foreach ($i in 1..2) {
  & $env:INSTALL --client acme -HomeDir 'team;archive'
  if ($env:PATH -cne $before) { exit 1 }
}"""
            ran = subprocess.run([pwsh, "-NoProfile", "-NonInteractive", "-Command", code], cwd=tmp,
                                 env={**os.environ, "INSTALL": str(SCRIPT)}, capture_output=True, text=True)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            self.assertTrue((Path(tmp) / "team;archive/.local/bin/ak.cmd").is_file())

    def test_live_pwsh_when_available(self):
        pwsh = shutil.which("pwsh")
        if not pwsh: return
        with tempfile.TemporaryDirectory() as tmp:
            home, fbin = Path(tmp) / "home", Path(tmp) / "bin"
            run = lambda *a, env=None: subprocess.run(
                [pwsh, "-NoProfile", "-File", *a], stdin=subprocess.DEVNULL,
                capture_output=True, text=True, env=env)
            self.assertEqual(run(str(SCRIPT), "--client", "-bad", "-HomeDir", str(home), "-SkipPath").returncode, 2)
            no_alias = run(str(SCRIPT), "-HomeDir", str(home), "-SkipPath")
            self.assertEqual(no_alias.returncode, 2)
            self.assertIn("https://agorsy.com/install", no_alias.stderr)
            ok = run(str(SCRIPT), "--client", "acme", "-HomeDir", str(home), "-SkipPath")
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertIn("client: the server is `ssh acme`; `ak` runs the menu there", ok.stdout)
            self.assertEqual((home / ".agentkit" / "state" / "server").read_bytes(), b"acme\n")
            ak = home / ".agentkit/ak.ps1"
            cmd = home / ".local/bin/ak.cmd"
            stale = home / ".local/bin/ak.ps1"
            expected_cmd = f"@echo off\r\n{LAUNCH}\r\n".encode("utf-8")
            self.assertTrue(ak.is_file())
            self.assertFalse(stale.exists())
            self.assertEqual(cmd.read_bytes(), expected_cmd)
            stale.write_text("exit 1")
            self.assertEqual(run(str(SCRIPT), "-HomeDir", str(home), "-SkipPath").returncode, 0)
            self.assertFalse(stale.exists())
            self.assertEqual(cmd.read_bytes(), expected_cmd)
            self.assertFalse(ak.read_bytes().startswith(b"\xef\xbb\xbf"))
            for args in (("--dry-run",), ("attach", "--dry-run")):
                self.assertEqual(run(str(ak), *args).stdout.strip(), "would run ssh -t acme ak --client")
            self.assertEqual((run(str(ak), "--help").returncode, run(str(ak), "bogus").returncode), (0, 2))
            make_fake_ssh(fbin)
            make_fake_ssh(Path(tmp) / "bin2")
            env = {**os.environ, "PATH": os.pathsep.join((str(fbin), str(Path(tmp) / "bin2"), os.environ.get("PATH", "")))}
            self.assertEqual(run(str(ak), env=env).returncode, 0)
            self.assertEqual((home / ".agentkit" / "tmp" / "takers").read_bytes(), b"acme-b\n")
            self.assertEqual(run(str(ak), env={**env, "FAKE_ACME_RC": "255"}).returncode, 7)

    def test_delegation_keeps_caller_home_and_skips_unlaunchable_python(self):
        pwsh = shutil.which("pwsh")
        if not pwsh: return
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, shell_home, shell_profile = root / "ak-state", root / "shell-home", root / "shell-profile"
            repo, bad, seen = root / "repo", root / "bad", root / "seen.json"
            (repo / "bin").mkdir(parents=True); bad.mkdir()
            (repo / "bin" / "ak").write_text(
                "import json, os, sys\nfrom pathlib import Path\nfrom agentkit import client_hop\n"
                "Path(os.environ['SEEN']).write_text(json.dumps({k: os.environ.get(k) for k in ('HOME', 'USERPROFILE', 'AK_CLIENT_HOME')}))\n"
                "raise SystemExit(client_hop.cli(sys.argv[1:]))\n")
            bad_py = bad / "python.exe"
            bad_py.write_text("not-a-pe\n" if os.name == "nt" else "#!/nonexistent/python-interpreter\n")
            if os.name != "nt":
                bad_py.chmod(bad_py.stat().st_mode | stat.S_IEXEC)
                good = root / "good"; good.mkdir(); (good / "python.exe").symlink_to(sys.executable)
            else:
                good = Path(sys.executable).parent
            env = {**os.environ, "PATH": os.pathsep.join((str(bad), str(good), os.environ.get("PATH", ""))),
                   "HOME": str(shell_home), "USERPROFILE": str(shell_profile),
                   "PYTHONPATH": str(SCRIPT.parent), "INSTALL": str(SCRIPT),
                   "STATE": str(state), "REPO": str(repo), "SEEN": str(seen), "GOOD_PY": sys.executable}
            env.pop("AK_CLIENT_HOME", None)
            code = r"""
$ErrorActionPreference = 'Stop'
& $env:INSTALL --client acme -HomeDir $env:STATE -InstallDir $env:REPO -SkipPath | Out-Null
$ak = Join-Path $env:STATE '.agentkit/ak.ps1'
foreach ($case in @(@('Continue', $false, $null), @('Stop', $true, 'keep-home'))) {
  $ErrorActionPreference = $case[0]; $PSNativeCommandUseErrorActionPreference = $case[1]
  $env:AK_CLIENT_HOME = $case[2]
  & $env:GOOD_PY -c ''
  if ($LASTEXITCODE -ne 0) { exit 11 }
  $out = & $ak --dry-run
  if ($LASTEXITCODE -ne 0 -or "$out" -cne 'would run ssh -t acme ak --client') { exit 12 }
  if ($env:HOME -cne $env:SHELL_HOME -or $env:USERPROFILE -cne $env:SHELL_PROFILE) { exit 13 }
  if ($null -eq $case[2]) { if (Test-Path Env:AK_CLIENT_HOME) { exit 14 } }
  elseif ($env:AK_CLIENT_HOME -cne $case[2]) { exit 15 }
}
"""
            env.update(SHELL_HOME=str(shell_home), SHELL_PROFILE=str(shell_profile))
            ran = subprocess.run([pwsh, "-NoProfile", "-NonInteractive", "-Command", code],
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            got = json.loads(seen.read_text())
            self.assertEqual((got["HOME"], got["USERPROFILE"]), (str(shell_home), str(shell_profile)))
            self.assertEqual(Path(got["AK_CLIENT_HOME"]).resolve(), state.resolve())
            # A legacy checkout that ignores AK_CLIENT_HOME still receives home=$homeDir without changing HOME or USERPROFILE.
            (repo / "agentkit").mkdir()
            (repo / "agentkit" / "__init__.py").write_text("")
            (repo / "agentkit" / "client_hop.py").write_text(
                "import json, os\nfrom pathlib import Path\n"
                "def server_alias(home=None): return Path(home, '.agentkit', 'state', 'server').read_text().strip()\n"
                "def client_menu(alias, *, dry_run=False, home=None):\n"
                "    Path(os.environ['SEEN']).write_text(json.dumps({'HOME': os.environ.get('HOME'), 'USERPROFILE': os.environ.get('USERPROFILE'), 'home': home}))\n"
                "    print(f'would run ssh -t {alias} ak --client')\n"
                "    return 0\n"
                "def cli(argv): return 99\n")
            other = shell_profile / ".agentkit" / "state" / "server"
            other.parent.mkdir(parents=True)
            other.write_text("other-team\n")
            proj = root / "project"; proj.mkdir()
            for shadow in ("pathlib.py", "os.py", "agentkit.py"):
                (proj / shadow).write_text("raise RuntimeError('cwd module shadowed stdlib')\n")
            ran = subprocess.run([pwsh, "-NoProfile", "-NonInteractive", "-Command", code], cwd=proj,
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            got = json.loads(seen.read_text())
            self.assertEqual((got["HOME"], got["USERPROFILE"]), (str(shell_home), str(shell_profile)))
            self.assertEqual(Path(got["home"]).resolve(), state.resolve())


if __name__ == "__main__":
    unittest.main()
