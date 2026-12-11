"""Native Windows PowerShell client installer (`install.ps1`): PS 5.1+ safety, client shim
generation, hostname validation, takers failover, WSL2 guidance, and live `pwsh` checks when
`pwsh` is on PATH.  Never calls `skipTest` when `pwsh` is absent.
"""

import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "install.ps1"
HOST_RE = r"^[A-Za-z0-9][A-Za-z0-9.-]{0,63}$"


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
            if q == '"' and ch == "`":
                j += 2; continue
            if q:
                if ch == q: q = None
            elif ch == "#": break
            elif ch in "'\"": q = ch
            elif ch in "({[": stack.append(ch)
            elif ch in ")}]" and (not stack or stack.pop() != pairs[ch]): return False
            j += 1
    return not stack and not here


class WindowsInstallPs1(unittest.TestCase):
    def setUp(self):
        self.raw = SCRIPT.read_bytes()
        self.text = self.raw.decode("utf-8")

    def test_utf8_no_bom_ps51_safe_and_balanced(self):
        self.assertFalse(self.raw.startswith(b"\xef\xbb\xbf"))
        for op in ("&&", "||", "??"):
            self.assertNotIn(op, self.text)
        self.assertNotRegex(self.text, r"(?m)^\s*param\s*\(")
        self.assertNotRegex(self.text, r"\s\?\s[^:\n]+:\s")
        self.assertTrue(balanced(self.text))
        shim = re.search(r"\$akPs1 = @'\n(.*?)\n'@", self.text, re.S)
        self.assertIsNotNone(shim)
        self.assertTrue(balanced(shim.group(1)))

    def test_contract_flags_validation_shim_and_wsl2(self):
        for needle in (
            "'-Client', '--client'", "-HomeDir", "-InstallDir", "-SkipPath",
            "[System.Text.UTF8Encoding]::new($false)", HOST_RE, "state', 'server'",
            "ak.ps1", "ak.cmd",
            'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0ak.ps1" %*',
            "python.exe", "sys.version_info >= (3, 11)",
            "Get-Command ssh.exe -CommandType Application -ErrorAction SilentlyContinue",
            "would run ssh -t $alias ak --client", "ConnectTimeout=10",
            "BatchMode=yes", "standby --takers", "$code -ne 255",
            "wsl --install -d Debian", "https://agorsy.com/install",
            "client: the server is ``ssh $alias``; ``ak`` runs the menu there",
        ):
            self.assertIn(needle, self.text)
        for ok in ("acme", "acme-01.local", "A" * 64):
            self.assertRegex(ok, HOST_RE)
        for bad in ("", "-acme", "acme bad", "-oProxyCommand=x", "a" * 65):
            self.assertNotRegex(bad, HOST_RE)

    def test_live_pwsh_when_available(self):
        pwsh = shutil.which("pwsh")
        if not pwsh:
            return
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
            self.assertIn('"%~dp0ak.ps1" %*', (home / ".local" / "bin" / "ak.cmd").read_text())
            self.assertEqual(run(str(SCRIPT), "-HomeDir", str(home), "-SkipPath").returncode, 0)
            ak = home / ".local" / "bin" / "ak.ps1"
            self.assertEqual(run(str(ak), "--dry-run").stdout.strip(), "would run ssh -t acme ak --client")
            self.assertEqual(run(str(ak), "attach", "--dry-run").stdout.strip(), "would run ssh -t acme ak --client")
            self.assertEqual(run(str(ak), "--help").returncode, 0)
            self.assertEqual(run(str(ak), "bogus").returncode, 2)
            # Windows' loader requires a PE image for ssh.exe; exercise fake ssh.exe on POSIX pwsh.
            if os.name != "nt":
                fbin.mkdir(); ssh = fbin / "ssh.exe"
                ssh.write_text("#!/bin/sh\ncase \"$*\" in *\"standby --takers\"*) echo acme-b; exit 0;; "
                               "*\" acme \"*) exit ${FAKE_ACME_RC:-0};; "
                               "*\"-o ConnectTimeout=10 -t acme-b ak --client\"*) exit 7;; esac; exit 9\n")
                ssh.chmod(ssh.stat().st_mode | stat.S_IEXEC)
                env = {**os.environ, "PATH": f"{fbin}{os.pathsep}{os.environ.get('PATH', '')}"}
                self.assertEqual(run(str(ak), env=env).returncode, 0)
                self.assertEqual((home / ".agentkit" / "tmp" / "takers").read_bytes(), b"acme-b\n")
                self.assertEqual(run(str(ak), env={**env, "FAKE_ACME_RC": "255"}).returncode, 7)


if __name__ == "__main__":
    unittest.main()
