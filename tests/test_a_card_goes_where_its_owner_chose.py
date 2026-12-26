"""Both the bot and the webhook answer on loopback. Only their paths differ."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from fixtures.sink import Sink
from agentkit import channels, config, notify

TOKEN = "123456:acme-token"
OK = (200, {}, {"ok": True, "result": True})
BOT = (200, {}, {"ok": True, "result": {"username": "acme_bot"}})
REFUSED = (200, {}, {"ok": False, "error_code": 403, "description": TOKEN})


class Cards(Sandbox):
    def setUp(self):
        super().setUp()
        self.env = os.environ
        self.api = Sink(self, "")
        self.addCleanup(self.api.close)
        self.stack.enter_context(patch.object(channels, "TELEGRAM_API", self.api.url))
        self.stack.enter_context(patch.object(channels, "NTFY_API", self.api.url))
        self.stack.enter_context(patch.object(notify, "terminal_notice"))
        self.log = self.root / "diverted"
        self.env.update(AK_NOTIFY_SINK="", AK_NOTIFY_SINK_LOG=str(self.log),
                        AGENTKIT_DISCORD_WEBHOOK=self.api.url + "/hook", AGENTKIT_DISCORD_USER_ID="42")
        self.out = self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.err = self.stack.enter_context(redirect_stderr(io.StringIO()))
        self.path = config.SECRETS / "notify.json"

    def assert_private(self, secret):
        for path in notify.outbox().glob("*.json"):
            self.assertNotIn(secret, path.read_text())
        self.assertNotIn(secret, self.out.getvalue() + self.err.getvalue())
        if self.log.exists():
            self.assertNotIn(secret, self.log.read_text())

    def send(self, kind="done"):
        return notify._send_card("acme-api", kind, {"episode": kind}, {"reason": "Which branch?"})

    def event(self):
        path, = notify.outbox().glob("*.json")
        return json.loads(path.read_text())


class Chosen(Cards):
    def setUp(self):
        super().setUp()
        self.choose()

    def tearDown(self):
        self.assert_private(TOKEN)

    def choose(self, chat=77, token=TOKEN):
        self.path.write_text(json.dumps({"on": "telegram", "telegram": {"chat": chat, "token": token}}))

    def test_changing_only_on_keeps_both_the_bot_and_the_subscription(self):
        def switch(on):
            data = json.loads(self.path.read_text())
            self.path.write_text(json.dumps({**data, "on": on}))
            return channels.configured()

        bot = channels.configured()
        phone = switch("push")
        self.assertEqual(switch("discord"), self.api.url + "/hook")
        self.assertEqual(switch("telegram"), bot)
        self.assertEqual(switch("push"), phone)

    def test_only_the_line_goes_to_the_bot_even_with_a_broken_config(self):
        (config.HOME / "config.toml").write_text("[")
        self.api.script(OK, OK)
        for kind in ("needs", "done"):
            self.assertEqual(self.send(kind), 0)
        self.assertEqual([(r.method, r.path, r.json) for r in self.api.requests], [
            ("POST", f"/bot{TOKEN}/sendMessage", {"chat_id": 77, "text": line})
            for line in ("🙋 Needs you · acme-api", "✅ Done · acme-api")])

    def test_only_the_chosen_bot_and_chat_are_blocked(self):
        self.api.script(REFUSED, REFUSED, REFUSED)
        with patch.object(channels, "configured", wraps=channels.configured) as chosen:
            self.assertEqual(self.send(), 1)
            chosen.assert_called_once_with()
        notify.retry_pending()
        self.assertEqual(len(self.api.requests), 1)
        self.choose(chat=88)
        notify.retry_pending()
        self.choose(chat=88, token="789:other")
        notify.retry_pending()
        self.path.write_text('{"on":"discord"}')
        notify.retry_pending()
        self.assertEqual([r.json.get("chat_id") for r in self.api.requests], [77, 88, 88, None])
        self.assertEqual(self.api.pages()[-1], "✅ Done · acme-api <@42>")
        self.assertEqual(self.event()["status"], "delivered")

    def test_marks_apply_to_new_cards_and_retries(self):
        channels.choose("needs")
        self.send("needs")
        notify.terminal_notice.assert_not_called()
        self.api.script(REFUSED)
        self.send("done")
        channels.choose("done")
        channels.choose("discord")
        notify.retry_pending()
        self.assertEqual([r.json["text"] for r in self.api.requests], ["✅ Done · acme-api"])

    def test_an_exception_quoting_the_bot_url_stays_private(self):
        with patch("urllib.request.urlopen", side_effect=OSError(f"/bot{TOKEN}/getMe")):
            self.assertEqual(notify.main(["--check"]), 1)
            self.send()
        self.assertEqual(self.event()["status"], "pending")

    def test_rate_limit_and_non_answers_wait_for_retry(self):
        self.api.script((400, {}, {"ok": False, "error_code": 429, "parameters": {"retry_after": 900}}),
                        (200, {}, "<html>Sign in</html>"), (200, {}, {"result": True}), OK)
        self.send()
        self.assertEqual(self.event()["next_attempt"], 10900)
        notify.retry_pending()
        self.assertEqual(len(self.api.requests), 1)
        for _ in range(3):
            event = self.event()
            self.assertEqual(event["status"], "pending")
            with patch.object(notify.time, "time", return_value=event["next_attempt"]):
                notify.retry_pending()
        self.assertEqual(self.event()["status"], "delivered")

    def test_a_broken_choice_keeps_the_card_until_repaired(self):
        self.choose(chat=True)
        self.assertEqual(self.send(), 1)
        notify.terminal_notice.assert_called_once()
        for bad in ("null", "{", "{}", '{"on":"telegram"}', '{"on":"other"}'):
            self.path.write_text(bad)
            notify.retry_pending()
            self.assertEqual(self.event()["status"], "blocked")
        self.assertEqual(self.api.requests, [])
        self.choose()
        self.api.script(OK)
        notify.retry_pending()
        self.assertEqual(self.event()["status"], "delivered")

    def test_a_sample_reports_failure_only_to_the_page(self):
        self.api.script(REFUSED, 403)
        for name in ("telegram", "discord"):
            self.assertIn("403", channels.sample(name))
        self.assertEqual(self.err.getvalue(), "")

    def test_check_proves_both_bot_and_chat_without_posting_a_card(self):
        self.api.script(BOT, OK, BOT, REFUSED)
        self.assertEqual(notify.main(["--check"]), 0)
        self.assertEqual(self.out.getvalue(), "notify: ok (@acme_bot)\n")
        self.assertEqual(notify.main(["--check"]), 1)
        self.assertRegex(self.err.getvalue(), r"notify: fail \(.*403")
        self.assertEqual([(r.path, r.json) for r in self.api.requests], [
            (f"/bot{TOKEN}/getMe", None),
            (f"/bot{TOKEN}/sendChatAction", {"chat_id": 77, "action": "typing"})] * 2)

    def test_sink_diverts_cards_and_stops_checks(self):
        os.environ["AK_NOTIFY_SINK"] = self.api.url + "/sink"
        self.send()
        self.assertIn("Telegram", self.log.read_text())
        self.assertIn(self.log.read_text(), self.err.getvalue())
        self.assertEqual(notify.main(["--check"]), 1)
        self.assertIn("notify: fail (AK_NOTIFY_SINK", self.err.getvalue())
        self.assertEqual([r.path for r in self.api.requests], ["/sink"])


if __name__ == "__main__":
    unittest.main()
