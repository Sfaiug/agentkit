"""`claude_worker_token` runs `claude setup-token` only where `adapters/claude.sh auth seat` exits 0."""

import os, shlex, subprocess, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import installer


class WorkerTokenGuard(unittest.TestCase):
    def test_auth_seat_gates_setup_token(self):
        with tempfile.TemporaryDirectory(prefix="ak-worker-token-") as td:
            root = Path(td)
            body = installer.INSTALL.read_text()
            start = body.index("claude_worker_token() {")
            fn = next(line for line in body.splitlines() if line.startswith("sign_in() ")) + "\n"
            fn += body[start:body.index("\n}\n", start) + 3]
            home, token = root / "home", root / "home/.agentkit/secrets/claude_oauth_token"
            token.parent.mkdir(parents=True)
            claude_log, auth_log, leftover, auth_rc = (root / n for n in ("c.log", "a.log", "left", "rc"))
            fakebin, fakerepo = root / "bin", root / "repo"
            fakebin.mkdir()
            (fakerepo / "adapters").mkdir(parents=True)
            for path, text in (
                (fakebin / "claude", f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> {shlex.quote(str(claude_log))}\n'),
                (fakerepo / "adapters/claude.sh",
                 f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> {shlex.quote(str(auth_log))}\n'
                 f'[ "$*" = "auth seat" ] || exit 2\nexit "$(cat {shlex.quote(str(auth_rc))})"\n'),
            ):
                path.write_text(text)
                path.chmod(0o755)
            script = root / "slice.sh"
            script.write_text(
                f'set -euo pipefail\nAK={shlex.quote(str(home / ".agentkit"))}\n'
                f'REPO={shlex.quote(str(fakerepo))}\nROLE=server SANDBOX=0 TTY=1\n'
                'have() { command -v "$1" >/dev/null 2>&1; }\nnote() { echo "note: $*" >&2; }\n' + fn +
                f'\nclaude_worker_token\nIFS= read -r rest || rest=""\n'
                f'printf "%s" "$rest" > {shlex.quote(str(leftover))}\n')
            env = {**os.environ, "HOME": str(home), "PATH": f"{fakebin}:{os.environ['PATH']}"}

            def run_fn(rc):
                for p in (claude_log, auth_log, leftover):
                    p.unlink(missing_ok=True)
                auth_rc.write_text(f"{rc}\n")
                return subprocess.run(["bash", str(script)], input="sk-ant-oat01-pasted\n",
                                      env=env, capture_output=True, encoding="utf-8", check=False, cwd=str(home))

            for rc in (1, 2):
                done = run_fn(rc)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(auth_log.read_text().splitlines() if auth_log.exists() else [], ["auth seat"])
                self.assertFalse(claude_log.exists())
                self.assertEqual(leftover.read_text(), "sk-ant-oat01-pasted")
                self.assertFalse(token.exists())
            done = run_fn(0)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(auth_log.read_text().splitlines(), ["auth seat"])
            self.assertEqual(claude_log.read_text().splitlines(), ["setup-token"])
            self.assertEqual((token.read_text(), oct(token.stat().st_mode)[-3:]), ("sk-ant-oat01-pasted\n", "600"))
            self.assertIn("claude_oauth_token written", done.stdout)
            done = run_fn(1)  # an existing file skips before asking the adapter
            self.assertEqual((done.returncode, auth_log.exists(), claude_log.exists()), (0, False, False))


if __name__ == "__main__":
    unittest.main()
