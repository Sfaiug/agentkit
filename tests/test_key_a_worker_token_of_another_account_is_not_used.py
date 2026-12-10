"""A worker turn runs on its login's worker token only when the API names the token's
organization as its sign-in's.

A login's sign-in and its worker token can belong to two accounts.  Where the sign-in names its
organization (`oauthAccount.organizationUuid` in its `.claude.json`), `adapters/claude.sh run`
asks Anthropic's models API with the token it would hand the turn, every turn, and keeps it only
when the final answer is a 200 whose `anthropic-organization-id` names that organization and no
other, case aside.  Anything else leaves the turn with no `CLAUDE_CODE_OAUTH_TOKEN` at all, so it
runs on its sign-in.  A sign-in naming no organization gets its token unasked.

Black-box: the shipped adapter runs with a temporary HOME, a stand-in `claude` that writes down
the token each turn was handed, and a stand-in models API on the loopback at
$ANTHROPIC_BASE_URL, answering each token as the case sets.
"""

import http.server
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import unittest

REPO = Path(__file__).resolve().parents[1]

ACME = "ac0e0000-0000-4000-8000-00000000a001"
OTHER = "07e40000-0000-4000-8000-00000000b002"
TOKEN = "sk-ant-oat01-acme-worker"
EXPORTED = "sk-ant-oat01-acme-exported"

# One line a turn: the token it was handed, `(none)` where it had none at all.
CLAUDE = """#!/bin/sh
cat >/dev/null
printf '%s\\n' "${CLAUDE_CODE_OAUTH_TOKEN-(none)}" >>"$TURNS"
"""


def naming(*orgs, status=200):
    """One response whose `anthropic-organization-id` headers name each of `orgs`."""
    return status, [("anthropic-organization-id", org) for org in orgs]


class API(http.server.BaseHTTPRequestHandler):
    """The models API: `server.answers` maps a token to the responses sent it, in order, each
    (status, headers); a token it does not hold gets a 401.  A last response under 200 is an
    answer cut off before its final one."""
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        self.server.asked.append(token)
        for status, headers in self.server.answers.get(token, [(401, [])]):
            self.send_response_only(status)
            for name, value in headers:
                self.send_header(name, value)
            if status >= 200:
                self.send_header("Content-Length", "2")
            self.end_headers()
            if status >= 200:
                self.wfile.write(b"{}")
        self.close_connection = True

    def log_message(self, *args):
        pass


class AWorkerTokenOfAnotherAccountIsNotUsed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".another-account-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home, self.turns, self.ws = self.root / "home", self.root / "turns", self.root / "ws"
        self.secrets = self.home / ".agentkit/secrets"
        for path in (self.root / "bin", self.secrets, self.ws):
            path.mkdir(parents=True)
        (self.root / "bin/claude").write_text(CLAUDE)
        (self.root / "bin/claude").chmod(0o755)
        (self.root / "prompt.md").write_text("Say hi.\n")
        (self.secrets / "claude_oauth_token.acme").write_text(TOKEN + "\n")
        self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), API)
        self.api.daemon_threads = True
        self.api.answers, self.api.asked = {TOKEN: [naming(ACME)]}, []
        threading.Thread(target=self.api.serve_forever, daemon=True).start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)
        self.env = {"HOME": str(self.home), "LANG": "C.UTF-8", "TURNS": str(self.turns),
                    "PATH": f"{self.root / 'bin'}:/usr/local/bin:/usr/bin:/bin",
                    "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{self.api.server_address[1]}"}

    def sign_in(self, org, account="acme", text=None):
        """The sign-in of login `account` (None: the usual one) names organization `org`
        (None: none), or its .claude.json holds `text`."""
        path = self.home / (f".claude-{account}" if account else "") / ".claude.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text or json.dumps({"oauthAccount": {
            "emailAddress": "dev@acme.test", **({"organizationUuid": org} if org else {})}}))

    def turn(self, account="acme", **env):
        """One turn on login `account` (None: the usual one): the token its claude was handed,
        None for none."""
        env = {**self.env, **env, **({"AGENTKIT_ACCOUNT": account} if account else {})}
        self.turns.unlink(missing_ok=True)       # so a turn that never ran claude reads as none
        proc = subprocess.run(
            ["bash", str(REPO / "adapters/claude.sh"), "run", "claude-acme-1", "low", str(self.ws),
             str(self.root / "prompt.md"), str(self.root / "out")],
            capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        [handed] = self.turns.read_text().splitlines()
        return None if handed == "(none)" else handed

    def test_a_token_of_its_sign_ins_organization_runs_the_turn(self):
        # either side in capitals, the API's blanks around it, and early hints naming another
        # before the final answer change nothing
        for signed, said in ((ACME, [naming(ACME)]), (ACME.upper(), [naming(ACME)]),
                             (ACME, [naming(ACME.upper())]), (ACME, [naming(f"  {ACME}\t")]),
                             (ACME, [naming(OTHER, status=103), naming(ACME)])):
            with self.subTest(signed=signed, said=said):
                self.sign_in(signed)
                self.api.answers[TOKEN] = said
                asked = len(self.api.asked)
                self.assertEqual(self.turn(), TOKEN)
                self.assertEqual(self.api.asked[asked:], [TOKEN])

    def test_a_sign_in_that_moves_stops_the_token_until_it_moves_back(self):
        token = self.secrets / "claude_oauth_token.acme"
        kept = token.stat()
        self.sign_in(ACME)
        self.assertEqual(self.turn(), TOKEN)
        self.sign_in(OTHER)
        self.assertIsNone(self.turn())
        self.sign_in(ACME)
        self.assertEqual(self.turn(), TOKEN)
        # asked afresh each turn, and the token file left as it was
        self.assertEqual(self.api.asked, [TOKEN] * 3)
        self.assertEqual((token.stat().st_ino, token.stat().st_mtime_ns, token.read_text()),
                         (kept.st_ino, kept.st_mtime_ns, TOKEN + "\n"))

    def test_one_request_goes_to_the_address_as_written(self):
        # a `[1-2]` that curl expanded would ask twice, and its last answer would decide
        self.sign_in(ACME)
        self.assertEqual(self.turn(ANTHROPIC_BASE_URL=self.env["ANTHROPIC_BASE_URL"] + "/a[1-2]"),
                         TOKEN)
        self.assertEqual(self.api.asked, [TOKEN])

    def test_a_sign_in_naming_no_organization_gets_its_token_unasked(self):
        self.api.answers = {}                    # were it asked, the token would be refused
        self.assertEqual(self.turn(), TOKEN)     # no .claude.json at all
        # None: a sign-in that names none; a number or a string that is no UUID names none
        # either, nor a file of two documents, which Claude Code cannot read
        for text in ("{}", "not json", None, '{"oauthAccount":{"organizationUuid":1234}}',
                     '{"oauthAccount":{"organizationUuid":"1234"}}',
                     json.dumps({"oauthAccount": {"organizationUuid": ACME}}) + "\n{}"):
            with self.subTest(text=text):
                self.sign_in(None, text=text)
                self.assertEqual(self.turn(), TOKEN)
        self.assertEqual(self.api.asked, [])

    def test_any_other_answer_runs_the_turn_on_its_sign_in(self):
        self.sign_in(ACME)
        with socket.socket() as closed:
            closed.bind(("127.0.0.1", 0))
            unreachable = f"http://127.0.0.1:{closed.getsockname()[1]}"
        with self.subTest("the API unreachable"):
            self.assertIsNone(self.turn(ANTHROPIC_BASE_URL=unreachable))
        for case, answers in (
                ("an error status", [naming(ACME, status=500)]),
                ("early hints cut off before the final answer", [naming(ACME, status=103)]),
                ("early hints naming it before a final answer naming another",
                 [naming(ACME, status=103), naming(OTHER)]),
                ("two organizations", [naming(ACME, OTHER)])):
            with self.subTest(case):
                self.api.answers[TOKEN] = answers
                asked = len(self.api.asked)
                self.assertIsNone(self.turn())
                self.assertEqual(self.api.asked[asked:], [TOKEN])

    def test_on_the_usual_login_a_refused_token_leaves_none_however_exported(self):
        self.sign_in(ACME, account=None)
        (self.secrets / "claude_oauth_token").write_text(TOKEN + "\n")
        self.api.answers = {TOKEN: [naming(OTHER)], EXPORTED: [naming(ACME)]}
        self.assertIsNone(self.turn(account=None))
        # the file's token is the one handed and refused; the caller's is never the fallback
        self.assertIsNone(self.turn(account=None, CLAUDE_CODE_OAUTH_TOKEN=EXPORTED))
        self.assertEqual(self.api.asked, [TOKEN, TOKEN])
        # with no file the caller's is the one handed, and checked as the file's would be
        (self.secrets / "claude_oauth_token").unlink()
        self.assertEqual(self.turn(account=None, CLAUDE_CODE_OAUTH_TOKEN=EXPORTED), EXPORTED)
        self.api.answers[EXPORTED] = [naming(OTHER)]
        self.assertIsNone(self.turn(account=None, CLAUDE_CODE_OAUTH_TOKEN=EXPORTED))
        self.assertEqual(self.api.asked[2:], [EXPORTED, EXPORTED])


if __name__ == "__main__":
    unittest.main()
