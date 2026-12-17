"""The install workflow runs real client and server installs and the Linux sandbox checks."""

import json
from pathlib import Path
import re
from textwrap import dedent
import unittest

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/install.yml"


class InstallWorkflow(unittest.TestCase):
    def scalar(self, value, *, flow=False):
        if value.startswith('"'):
            return json.loads(value)
        if value.startswith("'"):
            self.assertRegex(value, r"^'(?:[^']|'')*'$")
            return value[1:-1].replace("''", "'")
        # Plain values can contain punctuation. Only YAML indicators have special meaning.
        self.assertTrue(value)
        self.assertNotIn(value[0], ",[]{}#&*!|>%@`")
        self.assertNotRegex(value, r"(?:^[-?]|:)(?:\s|$)")
        if flow:
            self.assertNotRegex(value, r"[\[\]{}]")
        return value

    def block(self, text):
        """Read the workflow's two-space mappings and step lists, keeping scripts opaque."""
        if text.startswith("- "):
            return [self.block(dedent("  " + step)) for step in text[2:].split("\n- ")]
        fields = {}
        for entry in re.split(r"\n(?=\S)", text):
            head, _, body = entry.partition("\n")
            # Keep quoted strings intact when dropping a trailing YAML comment.
            head = re.sub(r"""(: "(?:\\.|[^"\\])*"|: '(?:''|[^'])*')| +#.*""", r"\1", head)
            self.assertRegex(head, r"^[\w-]+:( \S.*)?$")
            key, value = head.split(":", 1)
            self.assertNotIn(key, fields)
            if body:
                self.assertIn(value, ("", " |"))
                self.assertRegex(body, r"^  \S")
                self.assertNotRegex(body, r"(?m)^ ?\S")
                fields[key] = dedent(body) if value else self.block(dedent(body))
            elif value.startswith(" ["):
                self.assertTrue(value.endswith("]"), head)
                fields[key] = [self.scalar(item.strip(), flow=True) for item in value[2:-1].split(",")]
            else:
                fields[key] = self.scalar(value.strip()) if value else ""
        return fields

    def setUp(self):
        text = WORKFLOW.read_text()
        # Reject YAML's non-printable characters and tabs before discarding comments or splitting lines.
        self.assertNotRegex(text, r"[\x00-\x09\x0b-\x1f\x7f-\x84\x86-\x9f\ufffe\uffff]")
        lines = [line for line in text.split("\n") if line.strip() and not line.lstrip().startswith("#")]
        self.workflow = self.block("\n".join(lines))
        self.assertIsInstance(self.workflow.get("name", ""), str)
        self.jobs = self.workflow["jobs"]

    def script(self, job):
        return "\n".join(step["run"] for step in self.jobs[job]["steps"] if "run" in step)

    def test_triggers_and_permissions(self):
        self.assertEqual(self.workflow["on"], {"push": "", "pull_request": "", "workflow_dispatch": ""})
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertEqual(self.workflow["env"]["EXPECTED"], "would run ssh -t acme ak --client")

    def test_jobs(self):
        runners = {"linux-distros": "ubuntu-latest", "linux-sandbox": "ubuntu-latest",
                   "linux-server": "ubuntu-latest", "macos-client": "macos-15",
                   "windows-client": "windows-latest"}
        self.assertEqual({name: job["runs-on"] for name, job in self.jobs.items()}, runners)
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                checkout = next(step for step in job["steps"] if step.get("uses") == "actions/checkout@v4")
                if name in ("linux-distros", "linux-server", "macos-client"):
                    self.assertEqual(checkout["with"]["fetch-depth"], "0")

    def test_unix_clients(self):
        for name in ("linux-distros", "macos-client"):
            with self.subTest(job=name):
                script = self.script(name)
                for command in ("git checkout --detach", "git branch -f main HEAD", "git branch -f live HEAD",
                                "AK_REF=main", "get.sh --client acme", "~/.local/bin/ak --help", "~/.local/bin/ak --dry-run"):
                    self.assertIn(command, script)

    def test_linux_images(self):
        images = self.jobs["linux-distros"]["strategy"]["matrix"]["image"]
        self.assertCountEqual(images, ["debian:trixie-slim", "ubuntu:24.04", "fedora:41",
                                       "archlinux:latest", "opensuse/tumbleweed"])
        docker = next(line for line in self.script("linux-distros").splitlines() if line.startswith("docker run "))
        self.assertIn("$PWD:/src:ro", docker)
        self.assertIn("${{ matrix.image }}", docker)

    def test_linux_sandbox(self):
        script = self.script("linux-sandbox")
        for command in ("bash tools/pkg.sh install bwrap", "box.check()", "test_key_windows_wsl2_helper.py",
                        "test_key_windows_wsl2_server.py"):
            self.assertIn(command, script)

    def test_linux_server(self):
        script = self.script("linux-server")
        for command in ("git checkout --detach", "git branch -f main HEAD", "git branch -f live HEAD",
                        "akserver", "AK_REPO_URL=/tmp/src-repo", "AK_REF=main",
                        "get.sh --server", "apparmor_parser -R",
                        "/home/akserver/.local/bin/ak --help", "box.check()",
                        "systemctl is-active --quiet cron",
                        "crontab -l | grep -Eq \"^[^#]*'/home/akserver/agentkit/bin/ak' watch [^#]*# agentkit watch$\"",
                        "test ! -e /home/akserver/.agentkit/state/server"):
            self.assertIn(command, script)

    def test_windows_clients(self):
        steps = self.jobs["windows-client"]["steps"]
        scripts = {step["shell"]: step["run"] for step in steps if "shell" in step}
        for command in ("install.ps1 --client acme",
                        r'if (!(Test-Path "$dir\.local\bin\ak.cmd" -PathType Leaf))',
                        r'if (!(Test-Path "$dir\.agentkit\ak.ps1" -PathType Leaf))',
                        r'if (Test-Path "$dir\.local\bin\ak.ps1")',
                        r'$env:PATH = "$dir\.local\bin;$env:PATH"',
                        "powershell.exe -NoProfile -ExecutionPolicy Restricted -Command '$global:LASTEXITCODE = 1; ak --dry-run; exit $LASTEXITCODE'",
                        'if ($LASTEXITCODE -or "$result" -cne $env:EXPECTED)'):
            self.assertIn(command, scripts["powershell"])
        self.assertIn("python bin/ak --dry-run", scripts["pwsh"])


if __name__ == "__main__":
    unittest.main()
