"""OpenCode launches find the installer's binary without shadowing PATH overrides."""

from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]


class OpenCodeLaunch(unittest.TestCase):
    def test_a_seat_launches_the_installers_binary_or_the_paths_override(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "home with spaces"
            installed = home / ".opencode/bin"
            rulebook = Path(temp) / "rules.md"
            rulebook.write_text("Follow the owner's task.\n")
            env = {"HOME": str(home), "PATH": "/usr/bin:/bin",
                   "AGENTKIT_RULEBOOK": str(rulebook), "LC_ALL": "C"}
            for directory, label in ((installed, "installed"), (home / "chosen bin", "override"),
                                     (home / "café", "non_ascii"),
                                     (home / "tab\t'bin", "control_and_quote")):
                with self.subTest(label=label):
                    directory.mkdir(parents=True)
                    binary = directory / "opencode"
                    binary.write_text(f'#!/bin/sh\nprintf "%s\\n" {label} "$@"\n')
                    binary.chmod(0o755)
                    if directory != installed:
                        env["PATH"] = f"{directory}:{env['PATH']}"
                    command = subprocess.run(
                        [str(REPO / "adapters/opencode.sh"), "interactive", "acme/flash", "high"],
                        env=env, capture_output=True, text=True, timeout=10)
                    self.assertEqual(command.returncode, 0, command.stderr)
                    launched = subprocess.run(shlex.split(command.stdout), env=env,
                                              stdin=subprocess.DEVNULL, capture_output=True,
                                              text=True, timeout=10)
                    self.assertEqual(launched.returncode, 0, launched.stdout + launched.stderr)
                    self.assertEqual(launched.stdout.splitlines(), [label, "--standalone", "--auto"])

    def test_run_resolves_relative_path_inside_workspace_before_fallback(self):
        def plant(folder, label, mode=0o755):
            folder.mkdir(parents=True, exist_ok=True)
            fake = folder / "opencode"
            fake.write_text(
                f'#!/bin/sh\nprintf "%s\\n%s\\n" {label} "$PATH" > "$HOME/chosen"\n')
            fake.chmod(mode)

        cases = (
            ("workspace_beats_fallback", (("workspace", 0o755),), "workspace", "wsbin:/usr/bin:/bin"),
            ("caller_cwd_does_not_skip_fallback", (("caller", 0o755),), "fallback", None),
            ("non_executable_workspace_falls_back", (("workspace", 0o644),), "fallback", None),
            ("missing_workspace_entry_falls_back", (), "fallback", None),
        )
        for name, extras, expected, expected_path in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                workspace = root / "workspace"
                workspace.mkdir()
                plant(root / ".opencode/bin", "fallback")
                for where, mode in extras:
                    plant((workspace if where == "workspace" else root) / "wsbin", where, mode)
                prompt = root / "prompt"
                prompt.write_text("test prompt")
                env = {"HOME": str(root), "PATH": "wsbin:/usr/bin:/bin"}
                proc = subprocess.run(
                    [str(REPO / "adapters/opencode.sh"), "run", "acme/flash", "none",
                     str(workspace), str(prompt), str(root / "out")],
                    env=env, cwd=root, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=10)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                chosen, seen_path = (root / "chosen").read_text().splitlines()
                self.assertEqual(chosen, expected)
                if expected_path is not None:
                    self.assertEqual(seen_path, expected_path)


if __name__ == "__main__":
    unittest.main()
