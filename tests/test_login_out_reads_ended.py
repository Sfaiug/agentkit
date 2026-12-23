"""A subscription's login whose harness's `auth seat` refuses it reads as ended, whatever end
`login-end` wrote down.

A fake adapter answers both `login-end` and `auth seat` per account on a temporary HOME in UTC,
with a loopback notification sink so `logins.remind` runs the real outbox and daily dedup.
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, logins, menu

FAKE_ADAPTER = r"""#!/usr/bin/env bash
account=${AGENTKIT_ACCOUNT:-default}
case "$1" in
  login-end)
    echo "login-end:$account" >>"$FAKE/calls"
    [ ! -e "$FAKE/fail-end-$account" ] || exit 1
    cat "$FAKE/end-$account" ;;
  auth)
    [ "${2:-}" = seat ] || exit 2
    echo "auth-seat:${AGENTKIT_PROVIDER:-}:$account" >>"$FAKE/calls"
    state=$(cat "$FAKE/auth-$account" 2>/dev/null || echo none)
    case "$state" in
      yes) echo "codex: token valid" ;;
      no)  echo "codex: logged out" >&2; exit 1 ;;
      *)   exit 2 ;;
    esac ;;
  *) exit 2 ;;
esac
"""


class Sink(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.posts.append(body)
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_):
        pass


class LoginOutReadsEnded(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.fake, adapters = root / "fake", root / "adapters"
        self.fake.mkdir()
        adapters.mkdir()
        (adapters / "codex.sh").write_text(FAKE_ADAPTER)
        (adapters / "codex.sh").chmod(0o755)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK"):
            patcher = patch.object(config, name, root / name.lower())
            patcher.start()
            self.addCleanup(patcher.stop)
        sink = HTTPServer(("127.0.0.1", 0), Sink)
        sink.posts = self.posts = []
        threading.Thread(target=sink.serve_forever, daemon=True).start()
        self.addCleanup(sink.server_close)
        self.addCleanup(sink.shutdown)
        self.addCleanup(time.tzset)
        env = patch.dict(os.environ, {
            "FAKE": str(self.fake), config.ADAPTER_DIR_ENV: str(adapters), "TZ": "UTC",
            "AK_NOTIFY_SINK": f"http://127.0.0.1:{sink.server_port}/hook",
            "AGENTKIT_DISCORD_WEBHOOK": "", "AGENTKIT_DISCORD_USER_ID": ""})
        env.start()
        self.addCleanup(env.stop)
        time.tzset()
        self.first = time.mktime((2026, 12, 18, 9, 47, 0, 0, 0, -1))
        self.cfg = {"providers": {"openai": {}},
                    "models": {"codex": {"harness": "codex", "provider": "openai"}}}
        self.end("default", "owner@acme.test", None)
        self.auth("default", "yes")

    def end(self, account, email, ends):
        (self.fake / f"end-{account}").write_text(json.dumps({"email": email, "ends": ends}))

    def auth(self, account, state):
        (self.fake / f"auth-{account}").write_text(state)

    def calls(self):
        path = self.fake / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def outbox_texts(self):
        return [json.loads(p.read_text())["text"]
                for p in (config.STATE / "notification-outbox").glob("*.json")]

    def test_no_with_null_end_reads_ended_pages_once_and_offers_log_in_again(self):
        self.auth("default", "no")
        kept = logins.refresh(self.cfg, now=self.first)
        self.assertEqual(logins.ending(kept["openai"]["default"], self.first),
                         "ended Fri 18 Dec 09:47")
        # a later refresh keeps the first `no`'s moment, and whose login it was once signed out
        later = self.first + 1800
        self.end("default", None, None)
        kept = logins.refresh(self.cfg, now=later)
        self.assertEqual(logins.ending(kept["openai"]["default"], later),
                         "ended Fri 18 Dec 09:47")
        # remind pages once a local day with the full sentence
        logins.remind(self.cfg, now=self.first)
        logins.remind(self.cfg, now=later)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(
            self.outbox_texts(),
            ["ChatGPT login owner@acme.test ended Fri 18 Dec 09:47. Log in again from ak."])
        # menu.subscription_acts offers `log in again`
        rows = menu.usage_rows(self.cfg)
        (ends, email, _), = menu.login_notes(rows, now=later)
        self.assertEqual((ends, email), ("ended Fri 18 Dec 09:47", "owner@acme.test"))
        acts = menu.subscription_acts(self.cfg, None, rows[0], ends, lambda: None)
        self.assertIn(("login", None), acts)

    def test_a_login_naming_nobody_is_never_the_account_before_it_signed_in_or_out(self):
        logins.refresh(self.cfg, now=self.first)
        self.end("default", None, None)
        for hours, state in enumerate(("yes", "no", "no"), 1):
            self.auth("default", state)
            now = self.first + hours * logins.ASK_EVERY
            login = logins.refresh(self.cfg, now=now)["openai"]["default"]
            self.assertEqual(bool(logins.ending(login, now)), state == "no")
            self.assertIsNone(logins.whose("openai"), state)

    def test_no_with_end_a_month_ahead_reads_ended_too(self):
        self.end("default", "owner@acme.test", self.first + 30 * 86400)
        self.auth("default", "no")
        kept = logins.refresh(self.cfg, now=self.first)
        self.assertEqual(logins.ending(kept["openai"]["default"], self.first),
                         "ended Fri 18 Dec 09:47")

    def test_no_answer_keeps_both_a_standing_no_and_a_standing_yes(self):
        logins.refresh(self.cfg, now=self.first)
        self.auth("default", "none")
        kept = logins.refresh(self.cfg, now=self.first + 60)
        self.assertIsNone(logins.ending(kept["openai"]["default"], self.first + 60))

        self.auth("default", "no")
        logins.refresh(self.cfg, now=self.first + 120)
        self.auth("default", "none")
        kept = logins.refresh(self.cfg, now=self.first + 600)
        self.assertEqual(logins.ending(kept["openai"]["default"], self.first + 600),
                         "ended Fri 18 Dec 09:49")

    def test_yes_and_renewed_clear_a_standing_no(self):
        self.auth("default", "no")
        logins.refresh(self.cfg, now=self.first)
        self.auth("default", "yes")
        kept = logins.refresh(self.cfg, now=self.first + 60)
        self.assertIsNone(logins.ending(kept["openai"]["default"], self.first + 60))

        self.auth("default", "no")
        logins.refresh(self.cfg, now=self.first + 120)
        logins.renewed(self.cfg, "openai", "default", now=self.first + 180)
        self.assertIsNone(logins.ending(logins.read()["openai"]["default"], self.first + 180))

        # even an adapter whose `login-end` answers nothing clears a standing logout on renewal
        logins.refresh(self.cfg, now=self.first + 240)
        (self.fake / "fail-end-default").touch()
        logins.renewed(self.cfg, "openai", "default", now=self.first + 300)
        self.assertIsNone(logins.ending(logins.read()["openai"]["default"], self.first + 300))

    def test_a_second_accounts_no_leaves_the_first_untouched(self):
        self.cfg["providers"]["openai"]["accounts"] = ["default", "second"]
        self.end("second", "two@acme.test", None)
        self.auth("second", "no")
        kept = logins.refresh(self.cfg, now=self.first)
        self.assertIsNone(logins.ending(kept["openai"]["default"], self.first))
        self.assertEqual(logins.ending(kept["openai"]["second"], self.first),
                         "ended Fri 18 Dec 09:47")
        self.assertIn("auth-seat:openai:default", self.calls())
        self.assertIn("auth-seat:openai:second", self.calls())

    def test_a_login_asked_within_the_hour_is_still_asked_auth_seat(self):
        logins.refresh(self.cfg, now=self.first)
        self.auth("default", "no")
        kept = logins.refresh(self.cfg, now=self.first + 60)
        self.assertEqual(self.calls(), [
            "login-end:default", "auth-seat:openai:default",
            "auth-seat:openai:default"])
        self.assertEqual(logins.ending(kept["openai"]["default"], self.first + 60),
                         "ended Fri 18 Dec 09:48")

    def test_a_login_never_made_never_reads_as_ended_or_pages(self):
        self.end("default", None, None)
        self.auth("default", "no")
        logins.remind(self.cfg, now=self.first)
        self.assertIsNone(logins.ending(logins.read()["openai"]["default"], self.first))
        self.assertEqual(self.posts, [])
        # once it has been in (even with no owner or end recorded), a later `no` reads as ended
        self.auth("default", "yes")
        logins.refresh(self.cfg, now=self.first + 60)
        self.auth("default", "no")
        kept = logins.refresh(self.cfg, now=self.first + 120)
        self.assertEqual(logins.ending(kept["openai"]["default"], self.first + 120),
                         "ended Fri 18 Dec 09:49")


if __name__ == "__main__":
    unittest.main()
