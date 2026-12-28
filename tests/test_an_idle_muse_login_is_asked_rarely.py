"""An idle Muse login holds its reading up to three hours instead of spending a request every
ten minutes, while anything newer under Muse's shared session store (`muse.sessions()`), a
failed reading, or one whose meters have all reset refreshes after ten minutes as before.
`ak usage` and the menu date an older reading by its `measured_at`.

Offline: runs the real `adapters/muse.sh` and `bin/ak usage` against a loopback fake Meta
(`AK_MUSE_URL`), with injected clock (`AK_USAGE_CLOCK`) and session store file times."""

import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from agentkit import config, menu, terminal, usage
from agentkit.harness import muse_usage
from fixtures import akconfig, clock
from fixtures.akbin import Home

NOW = int(time.time()) // 86400 * 86400 + 3600  # 01:00 UTC today: +2h stays on the same UTC day
FUTURE = max(NOW, int(time.time()))


class Meta(http.server.BaseHTTPRequestHandler):
    """Loopback Meta endpoint (`AK_MUSE_URL`): logs each bearer token and answers from `server`."""

    def do_POST(self):
        self.rfile.read(int(self.headers["content-length"]))
        self.server.requests.append(self.headers.get("authorization", "").removeprefix("Bearer "))
        status, frame = self.server.answer()
        body = (f"data: {json.dumps(frame)}\n\n" if status == 200 else "service unavailable").encode()
        self.send_response(status)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class IdleMuseLogin(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.meta = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Meta)
        self.meta.requests, self.status = [], 200
        self.window = {"used_percent": 5, "resets_at": FUTURE + 5 * 3600, "window_duration_mins": 300}
        self.weekly = {"used_percent": 22, "resets_at": FUTURE + 7 * 86400}
        self.meta.answer = lambda: (self.status, {
            "type": "response.subscription_usage",
            "subscription": {"window": dict(self.window), "weekly": dict(self.weekly)},
        })
        threading.Thread(target=self.meta.serve_forever, daemon=True).start()
        self.addCleanup(self.meta.server_close)
        self.addCleanup(self.meta.shutdown)
        self.home.env["AK_MUSE_URL"] = f"http://127.0.0.1:{self.meta.server_address[1]}"
        self.home.write(".config/muse/auth.json", {"providers": {"meta": {"api_key": "key-default"}}})
        akconfig.write(self.home, ["spark"])
        self.sessions = self.home.path / ".local/share/muse/sessions"

    def ask(self, when, account="", **extra_env):
        clock.standing(self.home, "AK_USAGE_CLOCK", when)
        proc = subprocess.run([str(REPO / "adapters/muse.sh"), "usage"],
                              env={**self.home.env, "AGENTKIT_ACCOUNT": account, **extra_env},
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def touch(self, rel, mtime):
        path = self.sessions / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")
        os.utime(path, (mtime, mtime))

    def test_an_idle_login_holds_its_reading_for_three_hours_and_dates_it(self):
        first = self.ask(NOW)
        self.assertEqual((first["error"], first["measured_at"], len(self.meta.requests)),
                         (None, NOW, 1))
        # A file at the reading's own time is not newer, nor is a newer empty directory (e.g. gc).
        self.touch("2026/12/25/old/session.jsonl", NOW)
        empty = self.sessions / "2026/12/25/pruned"
        empty.mkdir(parents=True, exist_ok=True)
        os.utime(empty, (NOW + 100, NOW + 100))

        self.weekly["used_percent"] = 30
        for when in (NOW + muse_usage.CACHE_TTL, NOW + 2 * 3600, NOW + muse_usage.IDLE_TTL - 1):
            got = self.ask(when)
            self.assertEqual((got["measured_at"], [m["used"] for m in got["meters"]],
                              len(self.meta.requests)), (NOW, [5, 22], 1))

        # Both `ak usage` and the menu date an older idle reading by its `measured_at`.
        later = NOW + 2 * 3600
        clock.standing(self.home, "AK_USAGE_CLOCK", later)
        shown = self.home.ak("usage", env={"TZ": "UTC", "COLUMNS": "200"})
        self.assertEqual((shown.code, len(self.meta.requests)), (0, 1), shown.out + shown.err)
        self.assertIn("note: Muse as of 01:00", shown.out)
        with patch.object(config, "HOME", self.home.path / ".agentkit"), \
                patch.object(config, "STATE", self.home.path / ".agentkit/state"), \
                patch.object(usage.time, "localtime", side_effect=time.gmtime):
            cfg = config.load()
            self.assertIn("78% left", menu.usage_cells(cfg, now=later)[0][3])
            self.assertIn("as of 01:00", terminal.plain(menu.usage_detail(cfg, 1, 100, now=later)))

        # At three hours the idle reading expires and spends a new request.
        refreshed = self.ask(NOW + muse_usage.IDLE_TTL)
        self.assertEqual((refreshed["measured_at"], [m["used"] for m in refreshed["meters"]],
                          len(self.meta.requests)), (NOW + muse_usage.IDLE_TTL, [5, 30], 2))

    def test_activity_in_the_session_store_refreshes_after_ten_minutes(self):
        self.ask(NOW)
        self.touch("2026/12/25/run/session.jsonl", NOW + 1)
        # Inside ten minutes the reading answers as today despite newer work; at ten it refreshes.
        self.assertEqual((self.ask(NOW + muse_usage.CACHE_TTL - 1)["measured_at"],
                          len(self.meta.requests)), (NOW, 1))
        t2 = NOW + muse_usage.CACHE_TTL
        self.assertEqual((self.ask(t2)["measured_at"], len(self.meta.requests)), (t2, 2))
        # With nothing newer since the second reading (and symlink loops ignored), it is idle again.
        (self.sessions / "loop").symlink_to(self.sessions)
        self.assertEqual((self.ask(t2 + 3600)["measured_at"], len(self.meta.requests)), (t2, 2))
        # An unreadable session directory cannot prove idleness, so past ten minutes it asks again.
        if os.geteuid() != 0:
            locked = self.sessions / "locked"
            locked.mkdir()
            locked.chmod(0)
            self.addCleanup(locked.chmod, 0o700)
            self.assertEqual((self.ask(t2 + 3600)["measured_at"], len(self.meta.requests)),
                             (t2 + 3600, 3))

    def test_failed_and_all_reset_readings_refresh_after_ten_minutes(self):
        self.status = 503
        self.assertIn("HTTP 503", self.ask(NOW)["error"])
        self.assertIn("HTTP 503", self.ask(NOW + muse_usage.CACHE_TTL - 1)["error"])
        self.assertEqual(len(self.meta.requests), 1)
        # Failed reading refreshes at ten minutes even when the session store is absent.
        self.status, t2 = 200, NOW + muse_usage.CACHE_TTL
        self.window["resets_at"], self.weekly["resets_at"] = t2 + 15 * 60, t2 + 2 * 3600
        self.assertEqual((self.ask(t2)["error"], len(self.meta.requests)), (None, 2))
        # One meter reset while the weekly meter still stands: stays cached while idle.
        self.assertEqual((self.ask(t2 + 20 * 60)["measured_at"], len(self.meta.requests)), (t2, 2))
        # Once every meter in the reading has reset, the next ask past ten minutes refreshes.
        t3 = t2 + 2 * 3600
        self.window["resets_at"] = self.weekly["resets_at"] = t3 + 5 * 60
        self.assertEqual((self.ask(t3)["measured_at"], len(self.meta.requests)), (t3, 3))
        # Even when all meters have reset, the ten-minute floor still holds before ten minutes.
        self.assertEqual((self.ask(t3 + 6 * 60)["measured_at"], len(self.meta.requests)), (t3, 3))
        self.window["resets_at"], self.weekly["resets_at"] = t3 + 5 * 3600, t3 + 7 * 86400
        self.assertEqual((self.ask(t3 + muse_usage.CACHE_TTL)["measured_at"],
                          len(self.meta.requests)), (t3 + muse_usage.CACHE_TTL, 4))

    def test_shared_store_refreshes_every_login_and_a_refusal_overrides_at_once(self):
        self.home.write(".muse-second/muse/auth.json",
                        {"providers": {"meta": {"api_key": "key-second"}}})
        akconfig.write(self.home, ["spark"], providers={"meta": {
            "mode": "subscription", "usage_model": "spark", "usage_effort": "minimal",
            "accounts": ["default", "second"]}})
        self.assertEqual((self.ask(NOW)["measured_at"], self.ask(NOW, "second")["measured_at"],
                          self.meta.requests), (NOW, NOW, ["key-default", "key-second"]))
        # Both logins stay idle on the same store.
        self.assertEqual((self.ask(NOW + 3600)["measured_at"],
                          self.ask(NOW + 3600, "second")["measured_at"],
                          len(self.meta.requests)), (NOW, NOW, 2))
        # A refused run records its meter immediately without waiting for the idle window.
        quota = self.home.write(".agentkit/state/usage-meta.second.json", {"meters": [
            {"name": "quota", "used": 100, "resets_at": FUTURE + 5 * 3600, "window_secs": 18000}]})
        self.assertEqual((self.ask(NOW + 3600, "second")["meters"][0]["used"],
                          len(self.meta.requests)), (100, 2))
        quota.unlink()
        # Any newer file in the shared store has both logins refresh on their next ask.
        self.touch(".msp-view-v1/s2/HEAD.json", NOW + 3601)
        later = NOW + 3600 + muse_usage.CACHE_TTL
        self.assertEqual((self.ask(later)["measured_at"], self.ask(later, "second")["measured_at"],
                          self.meta.requests),
                         (later, later, ["key-default", "key-second", "key-default", "key-second"]))

    def test_a_changed_or_removed_login_refreshes_after_ten_minutes(self):
        self.home.write(".muse-second/muse/auth.json",
                        {"providers": {"meta": {"api_key": "key-second"}}})
        akconfig.write(self.home, ["spark"], providers={"meta": {
            "mode": "subscription", "usage_model": "spark", "usage_effort": "minimal",
            "accounts": ["default", "second"]}})
        self.weekly["used_percent"] = 100
        self.assertEqual((self.ask(NOW)["meters"][1]["used"],
                          self.ask(NOW, "second")["meters"][1]["used"]), (100, 100))

        # Replacing the default login refreshes only it past ten minutes; `second` stays idle.
        self.weekly["used_percent"] = 3
        self.home.write(".config/muse/auth.json", {"providers": {"meta": {"api_key": "key-new"}}})
        self.assertEqual((self.ask(NOW + muse_usage.CACHE_TTL - 1)["meters"][1]["used"],
                          len(self.meta.requests)), (100, 2))
        t2 = NOW + 1200
        self.assertEqual((self.ask(t2)["meters"][1]["used"],
                          self.ask(t2, "second")["meters"][1]["used"],
                          self.meta.requests), (3, 100, ["key-default", "key-second", "key-new"]))
        # The cache must never store the raw key in plaintext.
        self.assertNotIn("key-new", (self.home.path / ".agentkit/state/usage-meta-probe.json").read_text())

        # Replacing a named account refreshes it past ten minutes, and removing a login stops holding it.
        self.home.write(".muse-second/muse/auth.json",
                        {"providers": {"meta": {"api_key": "key-second-new"}}})
        (self.home.path / ".config/muse/auth.json").unlink()
        t3 = t2 + 1200
        removed = self.ask(t3)
        self.assertIn("not logged in", removed["error"])
        self.assertEqual((self.ask(t3, "second")["meters"][1]["used"], self.meta.requests),
                         (3, ["key-default", "key-second", "key-new", "key-second-new"]))

        # A login where there was none is asked at once, another META_API_KEY past ten minutes.
        self.assertEqual(self.ask(t3 + 1, META_API_KEY="key-env-1")["measured_at"], t3 + 1)
        self.assertEqual(self.ask(t3 + 2400, META_API_KEY="key-env-1")["measured_at"], t3 + 1)
        self.assertEqual(self.ask(t3 + 2400, META_API_KEY="key-env-2")["measured_at"], t3 + 2400)
        self.assertEqual(self.meta.requests[-2:], ["key-env-1", "key-env-2"])

    def test_an_exported_key_beside_an_unreadable_login_is_asked_once_in_ten_minutes(self):
        auth = self.home.path / ".config/muse/auth.json"
        auth.unlink()
        auth.symlink_to(auth)       # opened by nobody, root included
        for at in (NOW, NOW + 60, NOW + muse_usage.CACHE_TTL - 1):
            self.assertEqual(self.ask(at, META_API_KEY="key-env")["measured_at"], NOW)
        self.assertEqual(self.meta.requests, ["key-env"])

    def test_a_sign_in_in_ak_is_read_past_what_the_login_before_left(self):
        akconfig.write(self.home, ["spark"], providers={"meta": {
            "mode": "subscription", "usage_model": "spark", "usage_effort": "minimal",
            "accounts": ["default", "second"]}})
        spent = {"meters": [{"name": "quota", "used": 100, "resets_at": FUTURE + 5 * 86400,
                             "window_secs": 604800}]}
        state = self.home.path / ".agentkit/state"
        with patch.dict(os.environ, self.home.env, clear=True), \
                patch.object(config, "HOME", state.parent), patch.object(config, "STATE", state):
            cfg = config.load()
            # the login before: refused, another account's, one whose spent week a turn recorded;
            # and whether another screen has asked, and been told of it, since the sign-in ended
            for account, stem, status, quota, asked in (
                    ("default", "usage-meta", 401, None, False),
                    ("second", "usage-meta.second", 200, None, True),
                    ("default", "usage-meta", 200, spent, True)):
                with self.subTest(account=account, status=status, quota=quota, asked=asked):
                    for kept in state.glob("*meta*"):
                        kept.unlink()
                    self.status, self.weekly["used_percent"] = status, 90
                    path = ".muse-second" if account == "second" else ".config"
                    login = lambda key: self.home.write(
                        f"{path}/muse/auth.json", {"providers": {"meta": {"api_key": key}}})
                    login("key-before")
                    usage._probe_gently(cfg, "meta", account)
                    if quota:
                        self.home.write(f".agentkit/state/{stem}.json", quota)
                    login("key-after")
                    ended = time.time()
                    self.status, self.weekly["used_percent"] = 200, 10
                    if asked:
                        (state / f"meta.{account}-probe.lock").unlink()
                        usage._probe_gently(cfg, "meta", account)
                    self.assertEqual(self.meta.requests[-1], "key-before")
                    # read at once, and once: its own answer then stands, for whoever asks next
                    for _ in range(2):
                        got = usage.signed_in(cfg, "meta", account, ended)
                        self.assertEqual({m["name"]: m["used"] for m in got["meters"]},
                                         {"window": 5, "weekly": 10})
                    self.assertEqual(self.meta.requests[-2:], ["key-before", "key-after"])


if __name__ == "__main__":
    unittest.main()
