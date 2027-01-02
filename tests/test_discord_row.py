"""Notifications' steps for Discord name who a card pings and which webhook it goes to; its row on
`c`'s tab Settings says Discord. Offline.

The name is learned from Discord itself, with no bot: a delivered card's receipt, the created
message, carries the mentioned user in `mentions`. A local webhook answers the way Discord does,
and $AK_NOTIFY_SINK points at it, so nothing here can reach the owner's Discord; the configured
webhook is that same local one, so nothing is diverted either. A temporary HOME holds the config,
the secrets and the state.
"""

from contextlib import ExitStack, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import channels, config, menu, notify, terminal, update
from agentkit.terminal import Key

USER = "123456789012345678"


class DiscordRow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".discord-row-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.requests = []
        owner = self

        class Hook(BaseHTTPRequestHandler):
            """Discord's answer to `?wait=true`: the message, with the users it mentions."""

            def log_message(self, *args):
                pass

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                owner.requests.append((self.path, data))
                mentions = [{"id": found, "username": "acme-owner", "global_name": "Acme"}
                            for found in re.findall(f"<@({USER})>", data.get("content", ""))]
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"id": "77", "mentions": mentions}).encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Hook)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}/api/webhooks/42/"
        self.url = self.base + "tokena1B2c3"
        env = {key: value for key, value in os.environ.items()
               if key not in ("AGENTKIT_DISCORD_WEBHOOK", "AGENTKIT_DISCORD_USER_ID")}
        env.update({"HOME": str(self.home), notify.SINK_ENV: self.url, "NO_COLOR": "1",
                    "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"})
        self.stack.enter_context(patch.dict(os.environ, env, clear=True))
        self.stack.enter_context(patch.object(config, "HOME", self.home))
        for name in ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.home / name.lower()))
        self.stack.enter_context(patch.object(terminal, "width", return_value=100))
        self.stack.enter_context(patch.object(update, "agentkit_version", return_value="abc1234"))
        (self.home / "config.toml").write_text((REPO / "config.default.toml").read_text())
        config.ensure_dirs()
        for name, value in (("discord_webhook", self.url), ("discord_user_id", USER)):
            (config.SECRETS / name).write_text(value + "\n")

    def row(self):
        """The Notifications row's value, as the tab Settings draws it."""
        lines = []
        with patch.object(menu, "matrix_key", side_effect=lambda _title, body, *_a, **_kw: (
                lines.extend(body), ("back", None, None, 0))[1]):
            menu.settings_page.show(config.load())
        return next(re.fullmatch(r"  Notifications +(.*)", line).group(1) for line in lines
                    if line.startswith("  Notifications "))

    def page(self, *typed):
        keys = [Key("right")] * 3 + [Key("enter")] * (1 if self.row() == "not connected" else 2) + [
            key for text in typed for key in (*(Key("char", c) for c in text), Key("enter"))]
        out = io.StringIO()
        with patch.object(terminal, "read_key", side_effect=[*keys, Key("esc"), Key("esc")]), \
                redirect_stdout(out):
            menu.settings_page.notifications_page.show()
        return terminal.ANSI.sub("", out.getvalue())

    def deliver(self):
        receipt = {}
        self.assertEqual(notify.post(channels.card_payload(notify.title("needs", "seat")),
                                     notify.webhook(), "Merge?", receipt), 0)
        self.assertEqual(receipt["status"], "delivered")

    def test_the_name_is_learned_from_a_receipt_and_drawn_with_the_webhook_tail(self):
        self.assertEqual(self.row(), "Discord")
        self.assertEqual(channels.discord_shown(), ("id …5678", "…a1B2c3"))   # no card delivered yet
        self.deliver()
        self.assertEqual(self.requests[0][0], "/api/webhooks/42/tokena1B2c3?wait=true")
        self.assertEqual(self.requests[0][1]["content"], f"🙋 Needs you · seat <@{USER}>")
        self.assertEqual(channels.discord_shown(), ("@acme-owner", "…a1B2c3"))
        shown = self.page("", "")
        self.assertRegex(shown, "(?s)Paste its link\n     …a1B2c3\n.* Enter\n     @acme-owner\n")
        self.assertNotIn("tokena1B2c3", shown)
        state = "".join(path.read_text() for path in config.STATE.rglob("*") if path.is_file())
        self.assertIn("acme-owner", state)
        self.assertNotIn("a1B2c3", state)            # none of the URL is kept, not even its tail

    def test_changing_the_secrets_on_the_page_changes_what_it_names_at_once(self):
        self.deliver()
        # another user: not the one named; the page says so at once
        self.page("", "987654321098765432")
        self.assertRegex(self.page("", ""), "\n     …a1B2c3\n(?s:.*)\n     id …5432\n")
        self.assertEqual(channels.discord_shown(), ("id …5432", "…a1B2c3"))
        self.page(self.base + "tokenZ9y8x7", USER)    # the named user again, a new webhook
        self.assertEqual(channels.discord_shown(), ("@acme-owner", "…Z9y8x7"))
        for name in ("discord_webhook", "discord_user_id"):    # their owner's alone to read
            self.assertEqual(stat.S_IMODE((config.SECRETS / name).stat().st_mode), 0o600)
        self.page("", "")                             # Enter with nothing typed keeps both
        self.assertEqual(channels.discord_shown(), ("@acme-owner", "…Z9y8x7"))
        for no_id in "@acme-owner", "12a4", "12\t4":  # refused, as is what is no link: no message
            self.assertIn("a user id is only digits", self.page("", no_id))
        self.assertEqual((config.SECRETS / "discord_user_id").read_text(), USER + "\n")
        for no_link in ("acme", "https://.../a", f"https://{'a' * 64}.test/a", "https://a:99999/a",
                        "https://a:port/a", "ftp://a/a", "https://a/x y", "https://a/x\ty"):
            self.assertIn("a webhook's link reads like https://discord.com", self.page(no_link))
        self.assertRaises(config.Error, channels.keep_discord, "discord_webhook", f"https://a:{'9' * 5000}/a")
        self.assertEqual((*channels.discord_shown(), len(self.requests)), ("@acme-owner", "…Z9y8x7", 5))

    def test_a_field_opened_on_a_short_screen_stays_on_it(self):
        frames, rows = [], []

        def frame(title, body=(), keyline="esc back", **_kw):
            frames.append(list(body))
            return {}

        def field(prompt, hint, around=None, **_kw):
            rows.append(around("typed here"))
            return None
        with patch.object(terminal, "width", return_value=40), \
                patch.object(terminal, "height", return_value=8), \
                patch.object(terminal, "frame", side_effect=frame), \
                patch.object(terminal, "field", side_effect=field), \
                patch.object(terminal, "read_key",
                             side_effect=lambda *_a, **_kw: Key("esc" if rows else "enter")):
            menu.settings_page.notifications_page.show()
        keys = len(terminal.key_line(terminal.keys("esc back", enter="open")))
        for body in frames:
            self.assertLessEqual(2 + len(body) + 1 + keys, 8, body)
        opened = next(body for body in frames if "typed here" in body)
        self.assertEqual(rows, [3 + opened.index("typed here")])   # the cursor on its line
        self.assertEqual(opened[rows[0] - 4], "  2  Paste its link")

    def test_no_webhook_is_not_connected_and_no_user_id_names_no_one(self):
        (config.SECRETS / "discord_user_id").unlink()
        self.assertEqual((self.row(), *channels.discord_shown()), ("Discord", "", "…a1B2c3"))
        (config.SECRETS / "discord_webhook").unlink()
        self.assertEqual(self.row(), "not connected")
        (config.SECRETS / "notify.json").write_text('{"on": "push"}')
        self.assertIn("✓ sent", self.page(self.url, ""))    # typed under its step it is, and chosen
        self.assertEqual((self.row(), *channels.discord_shown(), self.requests[-1][1]["content"]),
                         ("Discord", "", "…a1B2c3", "🙋 Needs you · checkout-speed"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
