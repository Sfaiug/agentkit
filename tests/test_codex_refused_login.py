"""A ChatGPT login the server refuses after codex renews is a logout until replaced; offline."""

import base64, hashlib, json, os, pty, subprocess, tempfile, time, unittest
from contextlib import contextmanager
from itertools import product
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ADAPTER = REPO / "adapters/codex.sh"
RENEW = ["-c", 'cli_auth_credentials_store="file"', "app-server"]
OK = {"rate_limit": {"secondary_window": {"used_percent": 25, "reset_at": 4102444800,
                                          "limit_window_seconds": 604800}}}

# Fake codex: logs args/CODEX_HOME; `app-server` renews as `renew` says: a login document lands in
# auth.json, `down` leaves the old token, `lands` refuses as another sign-in lands, `early` lands a
# sign-in before an unavailable renewal, `silent` exits, `stall` renews only once `go` is there,
# `error` answers with a JSON-RPC error, and no file refuses.
# `login` drops auth.json first (as codex 0.163) and writes `login` unless FAKE_CUT_SHORT is set.
FAKE_CODEX = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
home, fake, args = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"), Path(os.environ["FAKE_DIR"]), sys.argv[1:]
open(fake / "codex.log", "a").write(json.dumps({"args": args, "home": os.environ.get("CODEX_HOME")}) + "\n")
if args[-1:] == ["app-server"]:
    renew = (fake / "renew").read_text() if (fake / "renew").is_file() else ""
    if renew == "silent":
        sys.exit(1)
    if renew.startswith("{"):
        (home / "auth.json").write_text(renew)
        if os.environ.get("FAKE_CUT_SHORT"):
            sys.exit(1)
    if renew == "early":
        (home / "auth.json").write_bytes((fake / "login").read_bytes())
    held = json.loads((home / "auth.json").read_text())["tokens"]["access_token"] if renew.startswith("{") or renew in ("down", "early") else None
    if renew == "lands":
        (home / "auth.json").write_bytes((fake / "login").read_bytes())
    for asked in map(json.loads, sys.stdin):
        if asked["method"] == "initialize" and renew == "stall":
            print(json.dumps({"id": asked["id"], "result": {}}), flush=True)
        elif asked["method"] == "getAuthStatus" and asked["params"] == {"includeToken": True, "refreshToken": True}:
            while renew == "stall" and fake.exists() and not (fake / "go").exists():
                time.sleep(.05)
            if renew == "stall":
                (home / "auth.json").write_bytes((fake / "login").read_bytes())
            reply = {"error": {"code": -32601}} if renew == "error" else {"result": {"authMethod": "chatgpt", "authToken": held}}
            print(json.dumps({"id": asked["id"], **reply}), flush=True)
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
tok = tok[:128]   # a token can be longer than a filename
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
                                 (["tok-revoked", "tok-revoked"], [RENEW]))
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
                         (["tok-usual", "tok-renewed"], [RENEW], False))
        # Renewed token refused while another login lands in flight: records the sent token only.
        self.write_login(self.usual, "tok-usual")
        self.respond(401, '{"code":"revoked"}', token="tok-renewed")
        (self.fake / "during.tok-renewed").write_text(auth_doc("tok-concurrent"))
        self.run_adapter("usage")
        self.assertEqual((refused.read_text().strip(), self.run_adapter("auth")[0].returncode),
                         (sha256("tok-renewed"), 0))
        self.write_login(self.usual, "tok-renewed")
        self.assertEqual(self.run_adapter("auth")[0].returncode, 1)
        # A refusal arriving after a fresh sign-in must not renew the replacement.
        self.write_login(self.usual, "tok-usual")
        (self.fake / "during.tok-usual").write_text(auth_doc("tok-fresh"))
        self.respond(200, OK, token="tok-fresh")
        _, curls, codex = self.run_adapter("usage")
        self.assertEqual(([c["token"] for c in curls], codex), (["tok-usual", "tok-fresh"], []))

    def test_only_a_renewal_that_was_made_or_refused_ends_a_login(self):
        lapsed, revoked = ({"code": 401, "body": {"error": {"code": c}}} for c in ("token_expired", "token_revoked"))
        (self.fake / "login").write_text(auth_doc("tok-other", sid="second", auth_time=1_700_000_000))
        for renew, answers, ended in (("", [lapsed] * 2, True), (auth_doc("tok-new"), [lapsed] * 2, True),
                                      (auth_doc("tok-new", sid="first", auth_time=1_700_000_000), [lapsed] * 2, True),
                                      ("silent", [lapsed] * 2, True), ("error", [lapsed] * 2, True),
                                      ("down", [lapsed] * 2, False), ("lands", [lapsed] * 2, False),
                                      ("early", [lapsed] * 2, False),
                                      ("down", [revoked, lapsed], True), ("down", [lapsed, revoked], True),
                                      ("down", [revoked, {"code": 503}], True)):
            with self.subTest(renew=renew[:6], answers=answers):
                (self.state / "codex-refused").unlink(missing_ok=True)
                (self.state / "codex-lasted").unlink(missing_ok=True)
                self.write_login(self.usual, "tok-usual", sid="first"); (self.fake / "renew").write_text(renew)
                (self.fake / "queue").write_text(json.dumps(answers))
                proc, curls, codex = self.run_adapter("usage")
                self.assertEqual((bool(json.loads(proc.stdout)["error"]), len(curls), len(codex)), (True, 2, 1))
                self.assertEqual([self.run_adapter(*v)[0].returncode for v in (("auth",), ("auth", "seat"))], [ended] * 2)
                if renew == "early":
                    self.assertFalse((self.state / "codex-lasted").exists())

    def test_only_a_complete_renewal_survives_a_lost_reply(self):
        auth = self.usual / "auth.json"
        original = auth.read_text()
        fresh = auth_doc("renewed").replace("fixture-refresh", "rotated")
        self.respond(401, {"error": {"code": "token_expired"}})
        self.respond(200, OK, token="renewed")
        for saved, expected in ((fresh, fresh), (fresh[:-1], original), (fresh.replace("rotated", ""), original)):
            with self.subTest(saved=saved):
                auth.write_text(original)
                (self.state / "codex-refused").unlink(missing_ok=True)
                (self.fake / "renew").write_text(saved)
                _, calls, _ = self.run_adapter("usage", extra_env={"FAKE_CUT_SHORT": "1"})
                self.assertEqual(auth.read_text(), expected)
                self.assertEqual([c["token"] for c in calls], ["tok-usual", json.loads(expected)["tokens"]["access_token"]])
                self.assertEqual(self.run_adapter("auth")[0].returncode, 0)

    def test_renewal_follows_a_link_to_another_volume(self):
        with tempfile.TemporaryDirectory(dir="/dev/shm" if os.access("/dev/shm", os.W_OK) else None) as other:
            auth, target = self.usual / "auth.json", Path(other) / "login"
            target.write_bytes(auth.read_bytes())
            auth.unlink()
            auth.symlink_to(target)
            (self.fake / "renew").write_text(auth_doc("renewed"))
            self.respond(401)
            self.respond(200, OK, token="renewed")
            _, calls, _ = self.run_adapter("usage")
            self.assertTrue(auth.is_symlink())
            self.assertEqual(target.read_text(), auth_doc("renewed"))
            self.assertEqual([c["token"] for c in calls], ["tok-usual", "renewed"])

    @unittest.skipIf(os.geteuid() == 0, "root writes even without permission")
    def test_renewal_retries_when_the_home_is_writable_again(self):
        self.respond(401, {"error": {"code": "token_expired"}})
        self.respond(200, OK, token="renewed")
        (self.fake / "renew").write_text(auth_doc("renewed"))
        self.usual.chmod(0o500)
        try:
            _, calls, codex = self.run_adapter("usage")
        finally:
            self.usual.chmod(0o700)
        self.assertEqual((len(calls), codex), (2, []))
        self.assertEqual(self.run_adapter("auth")[0].returncode, 0)
        _, calls, _ = self.run_adapter("usage")
        self.assertEqual([c["token"] for c in calls], ["tok-usual", "renewed"])

    @contextmanager
    def stalled_renewal(self, account=None):
        self.respond(401, {"error": {"code": "token_expired"}})
        (self.fake / "renew").write_text("stall")
        go, login = self.fake / "go", self.fake / "login"
        go.unlink(missing_ok=True)
        proc, curls, [codex] = self.run_adapter("usage", account=account)
        stage = Path(codex["home"])
        try:
            self.assertEqual((bool(json.loads(proc.stdout)["error"]), len(curls)), (True, 2))
            for verb in (("auth",), ("auth", "seat")):
                self.assertEqual(self.run_adapter(*verb, account=account)[0].returncode, 0)
            yield login
        finally:
            login.write_text(auth_doc("renewed"))
            go.touch()
            deadline = time.monotonic() + 30
            while stage.exists():
                self.assertLess(time.monotonic(), deadline, "renewal never finished")
                time.sleep(.05)

    def test_a_renewal_answered_after_ak_stopped_waiting_still_lands(self):
        auth = self.usual / "auth.json"
        with self.stalled_renewal():
            self.assertEqual(auth.read_text(), auth_doc("tok-usual"))
        self.assertEqual(auth.read_text(), auth_doc("renewed"))

    def test_a_late_renewal_lands_only_on_the_original_login(self):
        for action, expected in (((), "renewed"), (("login", "again"), "replacement"), (("logout",), None)):
            with self.subTest(action=action):
                self.write_login(self.second, "tok-second")
                with self.stalled_renewal("second") as login:
                    if action:
                        login.write_text(auth_doc("replacement", "new@example.test"))
                        changed = self.run_adapter(*action, account="second", tty=True)[0]
                        self.assertEqual(changed.returncode, 0, changed.stderr)
                    else:
                        _, curls, calls = self.run_adapter("usage", account="second")
                        self.assertEqual((len(curls), calls), (2, []))
                        self.assertEqual(self.run_adapter("auth", account="second")[0].returncode, 0)
                auth = self.second / "auth.json"
                self.assertEqual(json.loads(auth.read_text())["tokens"]["access_token"] if auth.exists() else None,
                                 expected)

    def test_a_refused_renewal_longer_than_a_pipe_read_still_ends_the_login(self):
        token = "n" * 70000
        (self.fake / "renew").write_text(auth_doc(token))
        self.respond(401)
        _, curls, _ = self.run_adapter("usage")
        self.assertEqual([c["token"] for c in curls], ["tok-usual", token])
        self.assertEqual(self.run_adapter("auth")[0].returncode, 1)

    def test_login_signs_in_afresh_over_an_expired_token(self):
        # A padded expiry is no octal number, and a caller's errexit does not end the check.
        (self.fake / "login").write_text(auth_doc("tok-fresh"))
        for args, expiry, env in product((("login",), ("login", "again")), (1, "001780000000"), (
                {}, {"AGENTKIT_FORBID_EMAILS": "other@example.test\tmain"}, {"SHELLOPTS": "errexit"})):
            with self.subTest(args=args, expiry=expiry, env=env):
                doc = json.loads(auth_doc("tok-usual")); doc["tokens"]["expires_at"] = expiry
                (self.usual / "auth.json").write_text(json.dumps(doc))
                self.assertEqual(self.run_adapter(*args, tty=True, extra_env=env)[0].returncode, 0)
                self.assertEqual(self.run_adapter("auth", "seat")[0].returncode, 0)
        for expiry in ("004102444800", "004102444800000"):
            with self.subTest(future_expiry=expiry):
                doc = json.loads(auth_doc("tok-usual")); doc["tokens"]["expires_at"] = expiry
                (self.usual / "auth.json").write_text(json.dumps(doc))
                proc, _, codex = self.run_adapter("login", tty=True)
                self.assertEqual((self.run_adapter("auth")[0].returncode, proc.returncode, codex), (0, 0, []))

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
        self.respond(401, "no")
        proc, _, codex = self.run_adapter("usage", account="second")
        self.assertTrue(json.loads(proc.stdout)["error"])
        self.assertEqual([(c["args"], Path(c["home"]).parent) for c in codex], [(RENEW, self.second)])
        self.assertEqual((self.run_adapter("auth", account="second")[0].returncode,
                          self.run_adapter("auth")[0].returncode), (1, 0))
        self.respond(200, OK, token="tok-usual")
        self.assertIsNone(json.loads(self.run_adapter("usage")[0].stdout)["error"])
        self.assertEqual(self.run_adapter("auth", account="second")[0].returncode, 1)
        self.write_login(self.second, "tok-second-ok")
        self.respond(401, "no", token="tok-usual"); self.respond(200, OK, token="tok-second-ok")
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
