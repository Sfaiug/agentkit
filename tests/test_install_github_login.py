"""A new user's GitHub login at install asks nothing but the one-time code.

A bare `gh auth login` asks host, protocol, git and browser-or-token before the code;
`gh auth login -p https -w` answers all four.  With a terminal, section (3) runs gh with
exactly those flags; without one, its note and the closing pending line name that command.

Offline: section (3) and the pending section of the real install.sh, with install.sh's own
GH_LOGIN line, run against a logged-out fake `gh` on a fixture PATH.
"""

import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
COMMAND = "gh auth login -p https -w"

# Logged out: `auth status` fails, anything else succeeds; each call's arguments logged.
FAKE_GH = """#!/bin/sh
printf '%s\\n' "$*" >>"$FAKE_GH_LOG"
[ "$1 $2" != "auth status" ]
"""


class InstallGithubLogin(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-install-gh-login-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bindir = self.root / "bin"
        self.bindir.mkdir()
        self.home = self.root / "home"
        (self.home / ".agentkit" / "secrets").mkdir(parents=True)
        (self.root / "repo" / "adapters").mkdir(parents=True)
        self.log = self.root / "gh.log"
        gh = self.bindir / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        # the pending section's expiry arithmetic and count; nothing else on PATH
        for tool in ("stat", "date", "grep"):
            (self.bindir / tool).symlink_to(shutil.which(tool))

    def run_slice(self, start, end, tty):
        source = (REPO / "install.sh").read_text()
        definitions = "".join(f"{line}\n" for line in source.splitlines() if line.startswith(
            ("GH_LOGIN=", "START_PATH=", "have() ", "program() ", "sign_in() ")))
        begin = source.index(start)
        block = source[begin:] if end is None else source[begin:source.index(end, begin + 1)]
        script = (
            "set -euo pipefail\n"
            f"REPO={shlex.quote(str(self.root / 'repo'))}\n"
            f"INSTALL_RERUN={shlex.quote(str(self.root / 'repo/install.sh'))}\n"
            f"AK={shlex.quote(str(self.home / '.agentkit'))}\n"
            f"ROLE=server\nSANDBOX=0\nALIAS=\nOS=Linux\nTTY={tty}\n"
            "note() { echo \"note: $*\" >&2; }\n"
            f"{definitions}{block}")
        proc = subprocess.run(
            [shutil.which("bash"), "-c", script], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, cwd=str(self.root),
            env={**os.environ, "HOME": str(self.home), "PATH": str(self.bindir),
                 "FAKE_GH_LOG": str(self.log),
                 "GIT_CONFIG_GLOBAL": str(self.home / ".gitconfig")})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc

    def harnesses(self, tty):
        return self.run_slice("# --- (3) the harnesses", "\n# --- (3b)", tty)

    def install_git(self, config=""):
        git = self.bindir / "git"   # a seat's own is a shim that needs its PATH
        git.write_text(f'#!/bin/sh\nPATH={shlex.quote(os.environ["PATH"])} exec git "$@"\n')
        git.chmod(0o755)
        if config:
            (self.home / ".gitconfig").write_text(config)

    def write_gh(self, *statuses):
        self.log.unlink(missing_ok=True)
        (self.home / "gh-status-queue").unlink(missing_ok=True)
        seq = shlex.quote(" ".join(str(s) for s in statuses))
        gh = self.bindir / "gh"
        gh.write_text(f"""#!/bin/sh
printf '%s\\n' "$*" >>"$FAKE_GH_LOG"
case "$1 $2" in
  "auth status")
    state="$HOME/gh-status-queue"
    [ -e "$state" ] || printf '%s\\n' {seq} >"$state"
    IFS=" " read -r code rest <"$state"
    [ -z "$rest" ] || printf '%s\\n' "$rest" >"$state"
    exit "${{code:-0}}" ;;
  "api user")
    case "$*" in *".login"*) echo octo ;; *".id"*) echo 42 ;; esac ;;
esac
""")
        gh.chmod(0o755)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def logins(self):
        return [call for call in self.calls()
                if call.startswith("auth login")]

    def test_a_terminal_runs_gh_with_every_question_answered(self):
        self.harnesses(tty=1)
        self.assertEqual(self.logins(), [COMMAND.removeprefix("gh ")])

    def test_no_terminal_names_the_same_command_in_the_note_and_the_pending_line(self):
        proc = self.harnesses(tty=0)
        self.assertEqual(self.logins(), [])
        self.assertIn(f"run `{COMMAND}` so runs can push", proc.stderr)
        proc = self.run_slice("# --- (i) what this run could not do", None, 0)
        self.assertIn(f"  gh login -- `{COMMAND}`, so runs can push", proc.stdout)

    def test_a_server_s_git_has_a_commit_on_the_disk_before_a_branch_names_it(self):
        self.install_git()
        settings = self.home / ".gitconfig"
        self.harnesses(tty=0)
        self.assertEqual(settings.read_text(), "[core]\n\tfsync = committed\n\tfsyncMethod = writeout-only\n")
        for own in ("fsync = none", "fsyncMethod = fsync"):
            settings.write_text(f"[core]\n\t{own}\n")
            self.harnesses(tty=0)
            self.assertEqual(settings.read_text(), f"[core]\n\t{own}\n")

    def test_authenticated_install_sets_up_git_after_one_status_and_probes_fresh_at_end(self):
        self.install_git()
        self.write_gh(0, 1)
        proc = self.harnesses(tty=0)
        self.assertEqual(
            self.calls(),
            ["auth status", "auth setup-git", "api user --jq .login", "api user --jq .id"])
        self.assertIn("gh is the credential helper", proc.stdout)
        self.assertIn("42+octo@users.noreply.github.com", (self.home / ".gitconfig").read_text())
        # Even if gh_authed stayed set from section (3), the closing summary probes fresh.
        with mock.patch.dict(os.environ, {"gh_authed": "1"}):
            closing = self.run_slice("# --- (i) what this run could not do", None, 0)
        self.assertEqual(self.calls()[-1], "auth status")
        self.assertIn(f"  gh login -- `{COMMAND}`, so runs can push", closing.stdout)

    def test_failed_first_status_still_reprobes_git_setup_when_git_is_available(self):
        # Interactive sign-in succeeds before the second probe.
        self.install_git("[user]\n\temail = someone@example.org\n")
        self.write_gh(1, 0)
        proc = self.harnesses(tty=1)
        self.assertEqual(self.calls(), ["auth status", COMMAND.removeprefix("gh "), "auth status", "auth setup-git"])
        self.assertIn("gh is the credential helper", proc.stdout)

        # Interactive sign-in still fails: skip git setup, ignoring any inherited gh_authed.
        self.write_gh(1, 1)
        with mock.patch.dict(os.environ, {"gh_authed": "1"}):
            self.harnesses(tty=1)
        self.assertEqual(self.calls(), ["auth status", COMMAND.removeprefix("gh "), "auth status"])

        # Transient failure without a terminal: note login, do not sign in, still re-probe.
        self.write_gh(1, 0)
        proc = self.harnesses(tty=0)
        self.assertEqual(self.calls(), ["auth status", "auth status", "auth setup-git"])
        self.assertIn("gh is not logged in", proc.stderr)

    def test_missing_git_or_gh_skips_extra_probes_cleanly(self):
        # Without git, a failed status without a terminal stops after the first probe.
        self.write_gh(1, 1)
        proc = self.harnesses(tty=0)
        self.assertEqual(self.calls(), ["auth status"])
        self.assertIn("gh is not logged in", proc.stderr)

        # Without gh, git setup skips gh entirely and fsync still lands.
        (self.bindir / "gh").unlink()
        self.install_git()
        self.harnesses(tty=0)
        self.assertIn("fsync = committed", (self.home / ".gitconfig").read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
