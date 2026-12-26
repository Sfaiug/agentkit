"""A Codex login that ran out by age gives the next one a day it ends; offline."""

import json, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_codex_refused_login import CodexAdapterCase, OK, auth_doc, sha256


class CodexLoginLasted(CodexAdapterCase):
    def login_end(self, account=None):
        proc = self.run_adapter("login-end", account=account)[0]
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def write_lasted(self, value, account=None):
        self.state.mkdir(parents=True, exist_ok=True)
        path = self.state / (f"codex-lasted-{account}" if account else "codex-lasted")
        path.write_text(value)
        return path

    def test_non_revoked_refusal_records_age_once_and_ignores_in_flight_replacement(self):
        refused, lasted = self.state / "codex-refused", self.state / "codex-lasted"
        for code, body in ((401, '{"error":{"code":"token_expired"}}'),
                           (403, '{"error":{"code":"session_expired"}}'),
                           (401, "unauthorized")):
            with self.subTest(code=code, body=body):
                refused.unlink(missing_ok=True); lasted.unlink(missing_ok=True)
                before = int(time.time())
                auth_time = before - 1_000_000
                self.write_login(self.usual, "tok-aged", auth_time=auth_time)
                self.respond(code, body)
                proc, curls, codex = self.run_adapter("usage")
                after = int(time.time())
                data = json.loads(proc.stdout)
                self.assertEqual((proc.returncode, data["meters"], bool(data["error"])), (0, [], True))
                self.assertEqual(([c["token"] for c in curls], [c["args"] for c in codex]),
                                 (["tok-aged", "tok-aged"], [["app-server"]]))
                self.assertEqual(refused.read_text().strip(), sha256("tok-aged"))
                recorded = int(lasted.read_text().strip())
                self.assertGreaterEqual(recorded, before - auth_time)
                self.assertLessEqual(recorded, after - auth_time)
                # Already-refused token skips renewal and leaves the recorded lifetime untouched.
                lasted.write_text("12345\n")
                self.run_adapter("usage")
                self.assertEqual(lasted.read_text().strip(), "12345")
        # In-flight sign-in during the second refusal records the sent token's age, not the new login's.
        refused.unlink(missing_ok=True); lasted.unlink(missing_ok=True)
        before = int(time.time())
        old_time = before - 500_000
        self.write_login(self.usual, "tok-old", auth_time=old_time)
        (self.fake / "renew").write_text(auth_doc("tok-renewed", auth_time=old_time))
        self.respond(401, '{"error":{"code":"token_expired"}}', token="tok-old")
        self.respond(401, '{"error":{"code":"token_expired"}}', token="tok-renewed")
        (self.fake / "during.tok-renewed").write_text(auth_doc("tok-fresh", auth_time=before - 10))
        self.run_adapter("usage")
        after = int(time.time())
        recorded = int(lasted.read_text().strip())
        self.assertGreaterEqual(recorded, before - old_time)
        self.assertLessEqual(recorded, after - old_time)

    def test_revoked_and_unusable_auth_time_teach_nothing(self):
        refused, lasted = self.state / "codex-refused", self.state / "codex-lasted"
        now = int(time.time())
        for body in ('{"error":{"code":"token_revoked"}}', '{"code":"token_revoked"}',
                     '{"detail":{"code":"token_revoked"}}'):
            with self.subTest(revoked_body=body):
                refused.unlink(missing_ok=True); lasted.unlink(missing_ok=True)
                self.write_login(self.usual, "tok-rev", auth_time=now - 1_000_000)
                self.respond(401, body)
                self.run_adapter("usage")
                self.assertEqual((refused.read_text().strip(), lasted.exists()), (sha256("tok-rev"), False))
                refused.unlink(); self.write_lasted("777777\n")
                self.run_adapter("usage")
                self.assertEqual((refused.read_text().strip(), lasted.read_text().strip()),
                                 (sha256("tok-rev"), "777777"))
        # `token_revoked` on the first answer alone still ends the login without teaching lasted.
        refused.unlink(missing_ok=True); lasted.unlink(missing_ok=True)
        self.write_login(self.usual, "tok-rev-first", auth_time=now - 1_000_000)
        (self.fake / "renew").write_text("down")
        (self.fake / "queue").write_text(json.dumps([
            {"code": 401, "body": {"error": {"code": "token_revoked"}}},
            {"code": 401, "body": {"error": {"code": "token_expired"}}},
        ]))
        self.run_adapter("usage")
        self.assertEqual((refused.read_text().strip(), lasted.exists()), (sha256("tok-rev-first"), False))
        (self.fake / "renew").unlink()
        for label, claims in (("missing", {}), ("string", {"auth_time": str(now - 1000)}),
                              ("null", {"auth_time": None}), ("bool", {"auth_time": True}),
                              ("zero", {"auth_time": 0}), ("future", {"auth_time": now + 3600})):
            with self.subTest(auth_time=label):
                refused.unlink(missing_ok=True); lasted.unlink(missing_ok=True)
                self.write_login(self.usual, "tok-bad-at", **claims)
                self.respond(401, '{"error":{"code":"token_expired"}}')
                self.run_adapter("usage")
                self.assertEqual((refused.read_text().strip(), lasted.exists()), (sha256("tok-bad-at"), False))
                refused.unlink(); self.write_lasted("777777\n")
                self.run_adapter("usage")
                self.assertEqual(lasted.read_text().strip(), "777777")

    def test_login_end_projects_ends_from_auth_time_and_valid_lasted(self):
        t = 1_750_000_000
        self.write_login(self.usual, "tok-fresh", auth_time=t,
                         **{"https://api.openai.com/auth": {"chatgpt_plan_type": "plus"}})
        self.assertEqual(self.login_end(), {"email": "acme@example.test", "ends": None, "plan": "plus"})
        self.write_lasted("1000000\n")
        self.assertEqual(self.login_end(), {"email": "acme@example.test", "ends": t + 1_000_000, "plan": "plus"})
        self.write_login(self.usual, "tok-float", auth_time=t + 0.9)
        self.assertEqual(self.login_end()["ends"], t + 1_000_000)
        for bad in ("0\n", "-5\n", "abc\n", "", "   \n", "100.5\n", "100\n200\n"):
            with self.subTest(lasted=bad):
                self.write_lasted(bad)
                self.assertIsNone(self.login_end()["ends"])
        self.write_lasted("1000000\n")
        for claims in ({}, {"auth_time": "1750000000"}, {"auth_time": None}):
            self.write_login(self.usual, "tok-no-at", **claims)
            self.assertIsNone(self.login_end()["ends"])
        (self.usual / "auth.json").unlink()
        self.assertEqual(self.login_end(), {"email": None, "ends": None, "plan": None})

    def test_usage_200_clears_lasted_only_after_login_outlives_it(self):
        now = int(time.time())
        lasted = self.write_lasted("1000000\n")
        self.write_login(self.usual, "tok-young", auth_time=now - 500)
        self.respond(200, OK)
        self.assertIsNone(json.loads(self.run_adapter("usage")[0].stdout)["error"])
        self.assertEqual(lasted.read_text().strip(), "1000000")
        self.write_login(self.usual, "tok-no-at")
        self.assertIsNone(json.loads(self.run_adapter("usage")[0].stdout)["error"])
        self.assertTrue(lasted.exists())
        self.write_login(self.usual, "tok-older", auth_time=now - 2_000_000)
        self.respond(200, OK, exit_code=18)
        self.assertTrue(json.loads(self.run_adapter("usage")[0].stdout)["error"])
        self.assertTrue(lasted.exists())
        self.respond(200, OK)
        self.assertIsNone(json.loads(self.run_adapter("usage")[0].stdout)["error"])
        self.assertFalse(lasted.exists())

    def test_account_isolation_logout_keeps_and_forget_removes(self):
        usual_last, acct_last = self.state / "codex-lasted", self.state / "codex-lasted-second"
        now = int(time.time())
        self.write_login(self.second, "tok-sec-aged", auth_time=now - 900_000)
        self.respond(401, '{"error":{"code":"token_expired"}}')
        before = int(time.time())
        self.run_adapter("usage", account="second")
        after = int(time.time())
        self.assertFalse(usual_last.exists())
        recorded = int(acct_last.read_text().strip())
        self.assertGreaterEqual(recorded, before - (now - 900_000))
        self.assertLessEqual(recorded, after - (now - 900_000))
        self.write_lasted("1000000\n"); self.write_lasted("2000000\n", account="second")
        self.write_login(self.usual, "tok-u", auth_time=1_750_000_000)
        self.write_login(self.second, "tok-s", auth_time=1_760_000_000)
        self.assertEqual((self.login_end()["ends"], self.login_end(account="second")["ends"]),
                         (1_751_000_000, 1_762_000_000))
        # Outliving on `second` removes only `second`'s file.
        self.write_login(self.second, "tok-s-old", auth_time=now - 3_000_000)
        self.respond(200, OK)
        self.run_adapter("usage", account="second")
        self.assertEqual((acct_last.exists(), usual_last.read_text().strip()), (False, "1000000"))
        # `logout` keeps the learned length for the next sign-in; `forget` removes it with the account.
        self.write_lasted("2000000\n", account="second")
        self.assertEqual(self.run_adapter("logout")[0].returncode, 0)
        self.assertEqual((usual_last.read_text().strip(), acct_last.read_text().strip()), ("1000000", "2000000"))
        self.assertEqual(self.run_adapter("logout", account="second")[0].returncode, 0)
        self.assertEqual(acct_last.read_text().strip(), "2000000")
        self.assertEqual(self.run_adapter("logout", account="second")[0].returncode, 0)  # absent auth.json
        self.assertEqual(acct_last.read_text().strip(), "2000000")
        self.assertEqual(self.run_adapter("forget", account="second")[0].returncode, 0)
        self.assertEqual((self.second.exists(), acct_last.exists(), usual_last.read_text().strip()),
                         (False, False, "1000000"))


if __name__ == "__main__":
    unittest.main()
