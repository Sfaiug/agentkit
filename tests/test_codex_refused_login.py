"""A ChatGPT login the server refuses after codex renews is a logout until replaced; offline."""

import base64, hashlib, json, os, pty, subprocess, tempfile, time, unittest
from itertools import product
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ADAPTER = REPO / "adapters/codex.sh"
OK = {"rate_limit": {"secondary_window": {"used_percent": 25, "reset_at": 4102444800,
                                          "limit_window_seconds": 604800}}}

# Fake codex: logs args/CODEX_HOME; `debug models` copies `renew` over auth.json when present;
# `login` drops auth.json first (as codex 0.163) and writes `login` unless FAKE_CUT_SHORT is set.
FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
home, fake, args = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"), Path(os.environ["FAKE_DIR"]), sys.argv[1:]
open(fake / "codex.log", "a").write(json.dumps({"args": args, "home": os.environ.get("CODEX_HOME")}) + "\n")
if args[-2:] == ["debug", "models"] and (fake / "renew").is_file():
    (home / "auth.json").write_bytes((fake / "renew").read_bytes())
elif args[-2:] == ["login", "status"]:
    sys.exit(0 if (home / "auth.json").is_file() else 1)
elif args[-2:] == ["login", "--device-auth"]:
    (home / "auth.json").unlink(missing_ok=True)
    if not os.environ.get("FAKE_CUT_SHORT"):
        home.mkdir(parents=True, exist_ok=True); (home / "auth.json").write_bytes((fake / "login").read_bytes())
elif "logout" in args:
    (home / "auth.json").unlink(missing_ok=True)
'''

# Fake curl: logs Bearer token from `-H @file`, applies any `during.<tok>` in-flight login,
# and answers from `queue`, else `resp.<tok>`, else `resp`.
FAKE_CURL = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
fake, args = Path(os.environ["FAKE_DIR"]), sys.argv[1:]
tok = Path(next(a[1:] for a in args if a.startswith("@"))).read_text().split("Bearer ", 1)[1].splitlines()[0]
open(fake / "curl.log", "a").write(json.dumps({"token": tok}) + "\n")
if (fake / f"during.{tok}").is_file():
    (Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json").write_bytes((fake / f"during.{tok}").read_bytes())
if (fake / "queue").is_file():
    items = json.loads((fake / "queue").read_text()); spec = items.pop(0)
    (fake / "queue").write_text(json.dumps(items)) if items else (fake / "queue").unlink()
else:
    p = fake / f"resp.{tok}"; spec = json.loads((p if p.is_file() else fake / "resp").read_text())
if spec.get("code") is not None:
    body = spec.get("body", "")
    sys.stdout.write((body if isinstance(body, str) else json.dumps(body)) + f"\n{spec['code']}")
sys.exit(spec.get("exit", 0))
'''


def auth_doc(token, email="acme@example.test", **claims):
    body = base64.urlsafe_b64encode(json.dumps({"email": email, **claims}).encode()).decode().rstrip("=")
    return json.dumps({"auth_mode": "chatgpt", "last_refresh": "2026-10-28T17:36:12Z",
                       "tokens": {"access_token": token, "account_id": f"acct-{token}",
                                  "refresh_token": "fixture-refresh", "id_token": f"eyJhbGciOiJub25lIn0.{body}.sig"}})


sha256 = lambda token: hashlib.sha256(token.encode()).hexdigest()


class CodexAdapterCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="codex-refused-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.fake, self.state = self.home / "fake", self.home / ".agentkit/state"
        self.usual, self.second = self.home / ".codex", self.home / ".codex-second"
        for d in (self.fake / "bin", self.usual, self.second):
            d.mkdir(parents=True)
        for name, script in (("codex", FAKE_CODEX), ("curl", FAKE_CURL)):
            (self.fake / "bin" / name).write_text(script); (self.fake / "bin" / name).chmod(0o755)
        self.write_login(self.usual, "tok-usual"); self.write_login(self.second, "tok-second")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("AK_", "AGENTKIT_")) and k != "CODEX_HOME"}
        self.env.update(HOME=str(self.home), FAKE_DIR=str(self.fake),
                        PATH=f"{self.fake / 'bin'}:{os.environ['PATH']}")

    def write_login(self, home, token, email="acme@example.test", **claims):
        (home / "auth.json").write_text(auth_doc(token, email, **claims))

    def respond(self, code, body="", *, exit_code=0, token=None):
        (self.fake / (f"resp.{token}" if token else "resp")).write_text(
            json.dumps({"code": code, "body": body, "exit": exit_code}))

    def usage_ten_minutes_on(self, account=None):
        record = self.state / (f"codex-refused-{account}" if account else "codex-refused")
        os.utime(record, (time.time() - 601,) * 2)
        return self.run_adapter("usage", account=account)

    def run_adapter(self, *args, account=None, extra_env=None, tty=False):
        env = dict(self.env, **(extra_env or {}), **({"AGENTKIT_ACCOUNT": account} if account else {}))
        for name in ("codex.log", "curl.log"):
            (self.fake / name).unlink(missing_ok=True)
        fds = pty.openpty() if tty else None
        try:
            proc = subprocess.run(["bash", str(ADAPTER), *args], env=env,
                                  stdin=fds[1] if fds else subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=30)
        finally:
            if fds: os.close(fds[0]); os.close(fds[1])
        read = lambda n: [json.loads(l) for l in (self.fake / n).read_text().splitlines()] if (self.fake / n).exists() else []
        return proc, read("curl.log"), read("codex.log")


class CodexRefusedLogin(CodexAdapterCase):

    def test_refused_twice_marks_logout_skips_second_renewal_and_clears_on_200(self):
        refused = self.state / "codex-refused"
        for code in (401, 403):
            with self.subTest(code=code):
                refused.unlink(missing_ok=True)
                self.write_login(self.usual, "tok-revoked")
                self.respond(code, '{"code":"token_revoked"}')
                proc, curls, codex = self.run_adapter("usage")
                data = json.loads(proc.stdout)
                self.assertEqual((proc.returncode, data["meters"], bool(data["error"])), (0, [], True))
                self.assertEqual(([c["token"] for c in curls], [c["args"] for c in codex]),
                                 (["tok-revoked", "tok-revoked"], [["debug", "models"]]))
                self.assertEqual(refused.read_text().strip(), sha256("tok-revoked"))
                self.assertNotIn("tok-revoked", refused.read_text())
                for verb in (("auth",), ("auth", "seat")):
                    ap = self.run_adapter(*verb)[0]
                    lines = ap.stderr.strip().splitlines()
                    self.assertEqual((ap.returncode, ap.stdout, len(lines)), (1, "", 1), ap.stderr)
                    for part in ("ChatGPT refused", str(self.usual / "auth.json"), "codex login"):
                        self.assertIn(part, lines[0])
                proc, curls, codex = self.run_adapter("usage")    # recorded token: no second renewal
                self.assertTrue(json.loads(proc.stdout)["error"])
                self.assertEqual(([c["token"] for c in curls], codex), (["tok-revoked"], []))
                self.write_login(self.usual, "tok-new")           # new token ends logout by itself
                self.assertEqual([self.run_adapter(*v)[0].returncode for v in (("auth",), ("auth", "seat"))], [0, 0])
                self.respond(200, OK)
                self.assertIsNone(json.loads(self.run_adapter("usage")[0].stdout)["error"])
                self.assertFalse(refused.exists())

    def test_renewal_and_in_flight_signin(self):
        refused = self.state / "codex-refused"
        (self.fake / "renew").write_text(auth_doc("tok-renewed"))
        self.respond(401, '{"code":"expired"}', token="tok-usual")
        self.respond(200, OK, token="tok-renewed")
        proc, curls, codex = self.run_adapter("usage")
        self.assertIsNone(json.loads(proc.stdout)["error"])
        self.assertEqual(([c["token"] for c in curls], [c["args"] for c in codex], refused.exists()),
                         (["tok-usual", "tok-renewed"], [["debug", "models"]], False))
        # Renewed token refused while another login lands in flight: records the sent token only.
        self.write_login(self.usual, "tok-usual")
        self.respond(401, '{"code":"token_revoked"}', token="tok-renewed")
        (self.fake / "during.tok-renewed").write_text(auth_doc("tok-concurrent"))
        self.run_adapter("usage")
        self.assertEqual((refused.read_text().strip(), self.run_adapter("auth")[0].returncode),
                         (sha256("tok-renewed"), 0))
        self.write_login(self.usual, "tok-renewed")
        self.assertEqual(self.run_adapter("auth")[0].returncode, 1)

    def test_a_failed_renewal_is_a_logout_only_when_it_fails_again_and_a_good_login_comes_back(self):
        self.respond(401, '{"error":{"code":"token_expired"}}', token="tok-usual")
        self.respond(200, OK, token="tok-renewed")
        for again, answer in (0, 0), (1, 1):      # the sign-in server down once, then for longer
            with self.subTest(again=again):
                self.write_login(self.usual, "tok-usual"); (self.fake / "renew").unlink(missing_ok=True)
                self.assertEqual([len(self.run_adapter("usage")[2]) for _ in range(2)], [1, 0])
                self.assertEqual([len(self.usage_ten_minutes_on()[2]) for _ in range(again)], [1] * again)
                self.assertEqual(self.run_adapter("auth")[0].returncode, answer)
                (self.fake / "renew").write_text(auth_doc("tok-renewed"))
                self.assertIsNone(json.loads(self.usage_ten_minutes_on()[0].stdout)["error"])
                self.assertEqual(self.run_adapter("auth")[0].returncode, 0)
                self.assertFalse((self.state / "codex-refused").exists())

    def test_a_revocation_counts_at_once_whichever_answer_names_it(self):
        lapsed, revoked = ({"code": 401, "body": {"error": {"code": c}}} for c in ("token_expired", "token_revoked"))
        for label, answers in (("during the wait", [lapsed, lapsed, revoked]), ("before the renewal", [revoked, lapsed])):
            with self.subTest(label):
                (self.state / "codex-refused").unlink(missing_ok=True)
                (self.fake / "queue").write_text(json.dumps(answers))
                while (self.fake / "queue").exists():
                    self.run_adapter("usage")
                self.assertEqual([self.run_adapter(*v)[0].returncode for v in (("auth",), ("auth", "seat"))], [1, 1])
                # Being told again does not put off the next renewal.
                (self.fake / "queue").write_text(json.dumps([revoked] * 2))
                self.assertEqual(len(self.usage_ten_minutes_on()[2]), 1)
                self.assertFalse((self.state / "codex-lasted").exists())

    def test_login_signs_in_afresh_over_an_expired_token(self):
        # A padded expiry is no octal number, and a caller's errexit does not end the check.
        (self.fake / "login").write_text(auth_doc("tok-fresh"))
        for args, expiry, env in product((("login",), ("login", "again")), (1, "001780000000"), (
                {}, {"AGENTKIT_FORBID_EMAILS": "other@example.test\tmain"}, {"SHELLOPTS": "errexit"})):
            with self.subTest(args=args, expiry=expiry, env=env):
                doc = json.loads(auth_doc("tok-usual")); doc["tokens"]["expires_at"] = expiry
                (self.usual / "auth.json").write_text(json.dumps(doc))
                self.respond(401, '{"error":{"code":"token_expired"}}')
                self.run_adapter("usage")
                self.assertEqual(self.run_adapter(*args, tty=True, extra_env=env)[0].returncode, 0)
                self.assertEqual(self.run_adapter("auth", "seat")[0].returncode, 0)

    def test_curl_failure_and_500_record_nothing(self):
        refused = self.state / "codex-refused"
        for label, spec in (("curl empty", {"code": None, "exit": 7}), ("curl 000", {"code": "000", "exit": 7}),
                            ("http 500", {"code": 500, "body": "err"}), ("partial 200", {"code": 200, "body": OK, "exit": 18})):
            with self.subTest(case=label):
                refused.unlink(missing_ok=True)
                (self.fake / "resp").write_text(json.dumps(spec))
                proc, _, codex = self.run_adapter("usage")
                self.assertEqual((bool(json.loads(proc.stdout)["error"]), codex, refused.exists()), (True, [], False))
                self.state.mkdir(parents=True, exist_ok=True); refused.write_text(sha256("tok-usual") + "\n")
                self.run_adapter("usage")
                self.assertTrue(refused.exists())
        refused.unlink(missing_ok=True)
        (self.fake / "queue").write_text(json.dumps([{"code": 401, "body": "no"}, {"code": 500}]))
        self.run_adapter("usage")
        self.assertEqual((refused.exists(), self.run_adapter("auth")[0].returncode), (False, 0))

    def test_account_and_usual_refusals_stay_apart(self):
        self.respond(401, '{"code":"token_revoked"}')
        proc, _, codex = self.run_adapter("usage", account="second")
        self.assertTrue(json.loads(proc.stdout)["error"])
        self.assertEqual(codex, [{"args": ["-c", 'cli_auth_credentials_store="file"', "debug", "models"],
                                  "home": str(self.second)}])
        self.assertEqual((self.run_adapter("auth", account="second")[0].returncode,
                          self.run_adapter("auth")[0].returncode), (1, 0))
        self.respond(200, OK, token="tok-usual")
        self.assertIsNone(json.loads(self.run_adapter("usage")[0].stdout)["error"])
        self.assertEqual(self.run_adapter("auth", account="second")[0].returncode, 1)
        self.write_login(self.second, "tok-second-ok")
        self.respond(401, '{"code":"token_revoked"}', token="tok-usual"); self.respond(200, OK, token="tok-second-ok")
        self.run_adapter("usage")
        self.assertEqual((self.run_adapter("auth")[0].returncode,
                          self.run_adapter("auth", account="second")[0].returncode), (1, 0))
        self.run_adapter("usage", account="second")
        self.assertEqual(self.run_adapter("auth")[0].returncode, 1)

    def test_login_over_refusal_logout_and_forget(self):
        self.state.mkdir(parents=True, exist_ok=True)
        usual_ref, acct_ref = self.state / "codex-refused", self.state / "codex-refused-second"
        (self.fake / "login").write_text(auth_doc("tok-signed", "fresh@example.test"))
        for token, forbid in product(("tok-revoked", "   "), ("", "other@example.test\tmain")):
            with self.subTest(token=token, forbid=bool(forbid)):
                self.write_login(self.usual, token, "other@example.test")
                usual_ref.write_text(sha256(token) + "\n")
                env = {"AGENTKIT_FORBID_EMAILS": forbid} if forbid else None
                proc, _, codex = self.run_adapter("login", extra_env=env)
                self.assertEqual((proc.returncode, codex), (1, []))
                self.assertNotIn("already logged in", proc.stdout)
                proc, _, codex = self.run_adapter("login", extra_env=env, tty=True)
                self.assertEqual((proc.returncode, codex[0]["args"][-2:], usual_ref.exists(),
                                  self.run_adapter("auth")[0].returncode), (0, ["login", "--device-auth"], False, 0))
        self.write_login(self.usual, "tok-revoked"); usual_ref.write_text(sha256("tok-revoked") + "\n")
        (self.fake / "login").write_text(auth_doc("tok-revoked"))
        for env in ({"FAKE_CUT_SHORT": "1"}, {}):
            proc, _, codex = self.run_adapter("login", extra_env=env, tty=True)
            self.assertEqual(codex[0]["args"][-2:], ["login", "--device-auth"])
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(usual_ref.read_text().strip(), sha256("tok-revoked"))
            self.assertEqual(self.run_adapter("auth")[0].returncode, 1)
        acct_ref.write_text(sha256("tok-second") + "\n")
        self.assertEqual(self.run_adapter("logout")[0].returncode, 0)
        self.assertEqual((usual_ref.exists(), acct_ref.exists()), (False, True))
        self.assertEqual((self.run_adapter("logout", account="second")[0].returncode, acct_ref.exists()), (0, False))
        acct_ref.write_text(sha256("tok-second") + "\n")
        proc, _, codex = self.run_adapter("logout", account="second")   # absent auth.json still clears record
        self.assertEqual((proc.returncode, codex, acct_ref.exists()), (0, [], False))
        usual_ref.write_text(sha256("tok-usual") + "\n"); acct_ref.write_text(sha256("tok-second") + "\n")
        self.assertEqual(self.run_adapter("forget", account="second")[0].returncode, 0)
        self.assertEqual((self.second.exists(), acct_ref.exists(), usual_ref.exists()), (False, False, True))


if __name__ == "__main__":
    unittest.main()
