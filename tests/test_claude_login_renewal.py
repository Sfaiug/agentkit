"""A Claude seat login that lapsed for lack of use is renewed by Claude Code before ak reads it.

Claude Code renews the seat login only when it runs on it, so a login no seat keeps open --
a second subscription's -- lapses after some eight hours and stays lapsed. `auth` and `usage`
give a lapsed login that still holds a refresh token the smallest Claude Code turn, one per
login at a time, and then answer as they would for a fresh one. The real
`adapters/claude.sh`, a fake `claude` that renews the login it runs on, a fake `curl`, and a
temporary HOME: no real login, and nothing that reaches a network.
"""

from contextlib import suppress
import fcntl
import json
import os
from pathlib import Path
import pty
import shutil
import subprocess
import tempfile
import time
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, worker

# A fake claude: one line per turn -- the login's directory, the token beside it, the prompt's first,
# and its arguments -- then, unless told to fail, a renewed pair written where Claude Code
# writes it. `FAKE_SLEEP` holds the turn open, `FAKE_HELD` until `go` is there.  `auth logout`
# removes the login of the directory it runs in, and `--version` says a version, which `usage`
# names itself by: neither is a turn.
FAKE_CLAUDE = r"""#!/usr/bin/env bash
dir=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
[ "$*" != "auth logout" ] || exec rm "$dir/.credentials.json"
if [ "$*" = "auth login" ]; then
  echo '{"oauthAccount":{"emailAddress":"new@acme.test"}}' >"$dir/.claude.json"
  echo '{"claudeAiOauth":{"accessToken":"new-login"}}' >"$dir/.credentials.json"
  exit $?
fi
[ "$*" != --version ] || exec echo "2.1.322 (Claude Code)"
printf '%s|%s|%s|%s\n' "$dir" "${CLAUDE_CODE_OAUTH_TOKEN-unset}" "$(head -n 1)" "$(printf '[%s]' "$@")" \
  >>"$FAKE/turns"
sleep "${FAKE_SLEEP:-0}"
until [ -z "${FAKE_HELD:-}" ] || [ -e "$FAKE/go" ]; do sleep .05; done
[ ! -e "$FAKE/fail" ] || { echo "OAuth token refresh failed" >&2; exit 1; }
printf '{"claudeAiOauth":{"accessToken":"renewed","refreshToken":"refresh-2","expiresAt":%s}}' \
  "$(( ($(date +%s) + 28800) * 1000 ))" >"$dir/.credentials.json" && touch "$FAKE/written"
echo Hello
"""

# A fake curl: the bearer token out of the `-H @file` header, one line per ask, and a 200.
FAKE_CURL = r"""#!/usr/bin/env bash
hf=""; prev=""
for a in "$@"; do [ "$prev" != -H ] || case "$a" in @*) hf=${a#@} ;; esac; prev=$a; done
grep '^Authorization:' "$hf" | cut -d' ' -f3 >>"$FAKE/asked"
printf '{"limits":[]}\n200\n'
"""

# with what every session ak starts runs with (adapters/claude.sh's PINS)
TURN = ("[-p][--model][haiku][--tools][][--no-session-persistence][--settings]"
        '[{"permissions":{"defaultMode":"bypassPermissions"},'
        '"skipDangerousModePermissionPrompt":true,"crossSessionInbound":"refuse",'
        '"switchModelsOnFlag":true}]')
LAPSED = 1_000_000_000_000        # 2001, in milliseconds
FRESH = 4_102_444_800_000         # 2100


class LoginRenewal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-claude-renewal-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.fake = self.root / "fake"
        bin = self.root / "bin"
        for d in (self.fake, bin, self.root / ".agentkit" / "secrets"):
            d.mkdir(parents=True)
        for name, text in (("claude", FAKE_CLAUDE), ("curl", FAKE_CURL),
                           # a Keychain without the login (44, not found): the login is the file
                           ("security", "#!/usr/bin/env bash\nexit 44\n")):
            (bin / name).write_text(text)
            (bin / name).chmod(0o755)
        for account in ("", "second"):
            (self.root / ".agentkit" / "secrets" /
             f"claude_oauth_token{'.' + account if account else ''}").write_text("worker\n")
        # What a worker on another subscription hands down: its account's directory and
        # token, which a renewal of the usual login must not take for that login's own.
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("AK_", "AGENTKIT_"))}
        self.env.update(HOME=str(self.root), PATH=f"{bin}{os.pathsep}{self.env.get('PATH', '')}",
                        FAKE=str(self.fake), CLAUDE_CODE_OAUTH_TOKEN="worker-env",
                        CLAUDE_CONFIG_DIR=str(self.root / ".claude-elsewhere"))

    # --- the fixture ------------------------------------------------------

    def directory(self, account):
        return self.root / (f".claude-{account}" if account else ".claude")

    def login(self, account, expires, refresh="refresh-1"):
        """The seat login of that account, as Claude Code last left it."""
        creds = self.directory(account) / ".credentials.json"
        creds.parent.mkdir(exist_ok=True)
        creds.write_text(json.dumps({"claudeAiOauth": {
            "accessToken": "seat", "refreshToken": refresh, "expiresAt": expires}}))
        for name in ("turns", "asked"):
            (self.fake / name).unlink(missing_ok=True)
        return creds

    def start(self, account, *argv, stdin=subprocess.DEVNULL, **env):
        return subprocess.Popen(["bash", str(REPO / "adapters" / "claude.sh"), *argv],
                                env={**self.env, "AGENTKIT_ACCOUNT": account, **env},
                                process_group=0, stdin=stdin, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, encoding="utf-8")

    def ask(self, account, *argv, **env):
        """The adapter's exit code and every line it said."""
        proc = self.start(account, *argv, **env)
        out, err = proc.communicate(timeout=60)
        return proc.returncode, (out + err).strip()

    def lines(self, name):
        try:
            return (self.fake / name).read_text().splitlines()
        except OSError:
            return []

    def turns(self):
        return [line.split("|") for line in self.lines("turns")]

    # --- the four cases ---------------------------------------------------

    def test_a_lapsed_login_is_renewed_once_and_then_passes(self):
        for account in ("second", ""):
            for verb in ("auth", "usage"):
                with self.subTest(account=account or "default", verb=verb):
                    self.login(account, LAPSED)
                    if verb == "auth":
                        code, said = self.ask(account, "auth", "seat")
                        self.assertEqual(code, 0, said)
                        self.assertEqual(said, "claude: the OAuth token in "
                                         f"{self.directory(account)}/.credentials.json "
                                         "is still valid")
                    else:
                        code, said = self.ask(account, "usage")
                        self.assertIsNone(json.loads(said)["error"], said)
                        # asked with the renewed seat login, never the worker token
                        self.assertEqual(self.lines("asked"), ["renewed"])
                    # One turn, the cheapest, on that login's own directory with no token
                    # standing in for it.
                    self.assertEqual(self.turns(),
                                     [[str(self.directory(account)), "unset", "hi", TURN]])
                    # Renewed, the login is fresh: the next ask renews nothing.
                    self.assertEqual(self.ask(account, "auth", "seat")[0], 0)
                    self.assertEqual(len(self.turns()), 1)

    def test_a_fresh_login_is_never_touched(self):
        creds = self.login("second", FRESH)
        before = (creds.read_bytes(), creds.stat().st_mtime_ns)
        self.assertEqual(self.ask("second", "auth", "seat")[0], 0)
        code, said = self.ask("second", "usage")
        self.assertIsNone(json.loads(said)["error"], said)
        self.assertEqual(self.lines("asked"), ["seat"])
        self.assertEqual(self.turns(), [])
        self.assertEqual((creds.read_bytes(), creds.stat().st_mtime_ns), before)
        # Nor is a lapsed one with nothing to renew it from: only /login brings that back.
        self.login("second", LAPSED, refresh="")
        self.assertEqual(self.ask("second", "auth", "seat")[0], 1)
        self.assertEqual(self.turns(), [])

    def test_a_login_ending_counts_as_lapsed_and_one_with_longer_left_does_not(self):
        self.login("second", int((time.time() + 240) * 1000))
        self.assertEqual(self.ask("second", "auth", "seat")[0], 0)
        self.assertEqual(len(self.turns()), 1)
        self.login("second", int((time.time() + 360) * 1000))
        self.assertEqual(self.ask("second", "auth", "seat")[0], 0)
        self.assertEqual(self.turns(), [])

    def test_a_turn_on_the_worker_token_renews_an_ending_login_first(self):
        cfg = {"models": {"w": {"harness": "claude", "model": "m-1", "effort": "high",
                                "provider": "anthropic"}}, "providers": {"anthropic": {}}}
        secrets = self.root / ".agentkit" / "secrets"
        file_only = {k: v for k, v in self.env.items() if k != "CLAUDE_CODE_OAUTH_TOKEN"}
        work = self.root / "acme"     # apart from HOME, as ~/.agentkit is walled from a turn
        work.mkdir()
        for name, account, env, left, tokens in (
                ("its file", "", file_only, 240, ["unset", "worker"]),
                ("a named account's", "second", file_only, 240, ["unset", "worker"]),
                ("the environment", "", self.env, 240, ["unset", "worker-env"]),
                ("longer left", "", file_only, 360, ["worker"])):
            with self.subTest(name), patch.dict(os.environ, env, clear=True), \
                    patch.object(config, "STATE", self.root / "state"):
                token = secrets / "claude_oauth_token"
                token.write_text("worker\n")
                if name == "the environment":
                    token.unlink()
                self.login(account, int((time.time() + left) * 1000))
                code = worker.call(cfg, "w", "fix the api", work, self.root / "out",
                                   env={config.ACCOUNT_ENV: account} if account else None,
                                   # where the fake claude's lines reach from inside the box
                                   places=[self.fake])[0]
                self.assertEqual(code, 0)
                self.assertEqual([turn[1] for turn in self.turns()], tokens)

    def test_logout_signs_out_its_own_login_and_worker_token_alone(self):
        usual, second = self.login("", FRESH), self.login("second", FRESH)
        secrets = self.root / ".agentkit" / "secrets"
        for _ in range(2):            # the second finds nothing left to sign out
            self.assertEqual(self.ask("second", "logout"), (0, ""))
            self.assertEqual([path.exists() for path in (
                second, secrets / "claude_oauth_token.second", usual,
                secrets / "claude_oauth_token")], [False, False, True, True])

    def test_logout_leaves_a_keychain_that_will_not_answer_to_claude_code(self):
        # 36, interaction not allowed, may hide the login: Claude Code's own sign-out runs, and
        # fails here, as the file it removes was never there
        (self.root / "bin" / "security").write_text("#!/usr/bin/env bash\nexit 36\n")
        self.assertEqual(self.ask("second", "logout")[0], 1)

    def test_a_failed_renewal_still_says_run_login(self):
        (self.fake / "fail").touch()
        creds = self.login("second", LAPSED)
        code, said = self.ask("second", "auth", "seat")
        self.assertEqual((code, said),
                         (1, f"claude: the OAuth token in {creds} expired; run /login"))
        self.assertEqual(len(self.turns()), 1)
        # ... and `usage` falls back to the worker token, as it always did.
        code, said = self.ask("second", "usage")
        self.assertIsNone(json.loads(said)["error"], said)
        self.assertEqual(self.lines("asked"), ["worker"])

    def until(self, true, what):
        deadline = time.monotonic() + 30
        while not true():
            self.assertLess(time.monotonic(), deadline, what)
            time.sleep(0.05)

    def end_during_renewal(self):
        creds = self.login("second", LAPSED)
        self.addCleanup((self.fake / "go").touch)
        call = self.start("second", "auth", "seat", FAKE_HELD="1")
        self.until(self.turns, "no turn began")
        config._end(call.pid)
        call.communicate(timeout=60)
        return creds

    def finish_renewal(self):
        (self.fake / "go").touch()
        self.until((self.fake / "written").exists, "the renewal was cut off")

    def test_a_renewal_outlives_the_call_ended_for_taking_too_long(self):
        creds = self.end_during_renewal()
        with open(self.root / ".agentkit/tmp/claude-login.second.lock") as lock, \
                self.assertRaises(BlockingIOError):         # nobody renews it a second time
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.finish_renewal()
        self.assertIn("renewed", creds.read_text())

    def change_during_renewal(self, *args):
        creds = self.end_during_renewal()
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        change = self.start("second", *args, stdin=slave, AGENTKIT_FORBID_EMAILS="\n")
        with suppress(subprocess.TimeoutExpired):
            change.wait(timeout=1)
        self.finish_renewal()
        out, err = change.communicate(timeout=30)
        self.assertEqual(change.returncode, 0, out + err)
        return creds

    def test_logout_wins_over_a_late_renewal(self):
        self.assertFalse(self.change_during_renewal("logout").exists())

    def test_login_again_wins_over_a_late_renewal(self):
        # File-based even on a host with a real Keychain.
        bin = self.root / "bin"
        (bin / "security").unlink()
        for tool in ("bash", "cat", "chmod", "date", "env", "head", "jq", "mkdir",
                     "mktemp", "python3", "rm", "sleep", "touch"):
            (bin / tool).symlink_to(shutil.which(tool))
        self.env["PATH"] = str(bin)
        creds = self.change_during_renewal("login", "again")
        self.assertEqual(json.loads(creds.read_text())["claudeAiOauth"]["accessToken"], "new-login")

    def test_two_asks_at_once_renew_only_once(self):
        self.login("second", LAPSED)
        first = self.start("second", "usage", FAKE_SLEEP="2")
        # The second ask comes while the first one's turn is still renewing the login.
        self.until(self.turns, "no turn began")
        self.assertEqual(len(self.turns()), 1)
        second = self.start("second", "auth", "seat", FAKE_SLEEP="2")
        out, err = second.communicate(timeout=60)
        self.assertEqual(second.returncode, 0, out + err)
        out, err = first.communicate(timeout=60)
        self.assertIsNone(json.loads(out)["error"], out + err)
        self.assertEqual(self.lines("asked"), ["renewed"])
        self.assertEqual(len(self.turns()), 1)


if __name__ == "__main__":
    unittest.main()
