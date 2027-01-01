"""Telegram answers on loopback as its Bot API does: an offset forgets every older message."""

import json
import os
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from fixtures.sink import Sink
from agentkit import channels, config

TOKEN = "123456:acme-token"


def ok(result):
    return 200, {}, {"ok": True, "result": result}


def refused(code):
    return code, {}, {"ok": False, "error_code": code, "description": TOKEN}


def message(number, text="hello", chat=5, kind="private"):
    return {"update_id": number, "message": {"text": text, "chat": {"id": chat, "type": kind}}}


class Telegram(Sink):
    """A bot's waiting messages, once no scripted answer is left."""
    waiting = ()

    def _take(self, handler):
        scripted = bool(self._replies)
        answer = super()._take(handler)
        if scripted:
            return answer
        asked = self.requests[-1].json
        offset = asked.get("offset", 0)
        self.waiting = (self.waiting[offset:] if offset < 0 else
                        [update for update in self.waiting if update["update_id"] >= offset])
        return ok(self.waiting[:asked.get("limit", 100)])


class Connected(Sandbox):
    def setUp(self):
        super().setUp()
        self.env = os.environ
        self.api = Telegram(self, "")
        self.addCleanup(self.api.close)
        self.env["AK_NOTIFY_SINK"] = ""
        self.stack.enter_context(patch.object(channels, "TELEGRAM_API", self.api.url))
        self.path = config.SECRETS / "notify.json"

    def saved(self):
        return json.loads(self.path.read_text())

    def fails(self, said, call, *args):
        with self.assertRaisesRegex(config.Error, said) as caught:
            call(*args)
        self.assertNotIn(TOKEN, str(caught.exception))

    def test_a_token_gives_the_bot_s_name_or_what_is_wrong(self):
        self.api.script(ok({"username": "acme_bot"}), refused(401), refused(404), refused(500),
                        (200, {}, "<html>Sign in</html>"), ok({}))
        self.assertEqual(channels.telegram_bot(TOKEN), "acme_bot")
        for said in ["does not know this token"] * 2 + ["did not answer"] * 3:
            self.fails(said, channels.telegram_bot, TOKEN)
        with patch("urllib.request.urlopen", side_effect=OSError(f"/bot{TOKEN}/getMe")):
            self.fails("did not answer", channels.telegram_bot, TOKEN)
        asked = len(self.api.requests)
        for no_token in ("", "acme", f"{TOKEN}/../x", f"{TOKEN}\n"):
            self.fails("does not know this token", channels.telegram_bot, no_token)
        self.assertEqual(len(self.api.requests), asked)

    def test_only_the_private_start_with_this_code_is_the_chat(self):
        self.api.waiting = [message(1, "/start c0de", 6, "group"), message(2, "/start other"),
                            message(3, "/start"), message(4, "/start c0de2"),
                            message(5, "/start c0de", None), message(5, "/start c0de", True),
                            {"update_id": 5, "message": {"chat": {"id": 5, "type": "private"}}}]
        self.assertIsNone(channels.telegram_chat(TOKEN, "c0de"))
        self.assertFalse(self.path.exists())
        self.api.waiting = [message(6, "/start c0de", 2**51)]
        self.assertEqual(channels.telegram_chat(TOKEN, "c0de"), 2**51)
        self.assertEqual(self.saved(), {"on": "telegram", "telegram": {"token": TOKEN, "chat": 2**51}})
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(channels.configured(), channels.Telegram(TOKEN, 2**51))

    def test_it_is_found_with_hundreds_before_and_after_it(self):
        self.api.waiting = [message(n, "/start c0de" if n == 250 else "hello", n) for n in range(1, 500)]
        self.assertEqual(channels.telegram_chat(TOKEN, "c0de"), 250)
        self.assertEqual([r.json.get("offset") for r in self.api.requests], [None, 101, 201])

    def test_no_answer_and_another_reader_are_said(self):
        self.api.script(refused(409), refused(401), refused(502))
        for said in ("another program", "does not know this token"):
            self.fails(said, channels.telegram_chat, TOKEN, "c0de")
        self.assertIsNone(channels.telegram_chat(TOKEN, "c0de"))    # and may be asked again
        self.assertFalse(self.path.exists())

    def test_the_file_keeps_the_rest_and_is_written_anew_when_damaged(self):
        self.api.waiting = [message(1, "/start c0de")]
        login = {"token": TOKEN, "chat": 5}
        other = {"slack": {"hook": "x"}}
        phone = {"push": {"topic": "ak-7f3k-q2mv-x4hd"}}
        for before, after in (({"on": "discord"}, {}), ({"on": "push", **phone}, phone),
                              ({"on": "discord", "needs": False}, {"needs": False}),
                              ({"on": "discord", "needs": 0}, {}),
                              ({"on": "push", "push": {"topic": ""}}, {}), ({"on": "slack", **other}, other),
                              ({"on": "telegram", "telegram": {"token": "7:old", "chat": 9}, **other}, other),
                              ("{", {}), ("[]", {}),
                              ('{"on":"discord","slack":{"delay":NaN}}', {}),
                              ('{"on":"discord","slack":{"delay":1e999}}', {}), ('{"on":"discord","on":"discord"}', {})):
            with self.subTest(before):
                self.path.write_text(before if isinstance(before, str) else json.dumps(before))
                self.path.chmod(0o644)
                self.assertEqual(channels.telegram_chat(TOKEN, "c0de"), 5)
                self.assertEqual(self.saved(), {"on": "telegram", "telegram": login, **after})
                self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(channels.configured(), channels.Telegram(TOKEN, 5))

    def test_a_file_that_cannot_be_read_is_left_as_it_is(self):
        self.api.waiting = [message(1, "/start c0de")]
        before = {"on": "slack", "slack": {"hook": "x"}}
        self.path.write_text(json.dumps(before))
        with patch.object(config, "open_regular", side_effect=OSError(5, "Input/output error")):
            self.fails("cannot read notify.json", channels.telegram_chat, TOKEN, "c0de")
        self.assertEqual(self.saved(), before)
        self.assertEqual(channels.telegram_chat(TOKEN, "c0de"), 5)
        self.assertEqual(self.saved()["slack"], before["slack"])

    def test_a_link_is_replaced_and_what_it_names_is_left(self):
        self.api.waiting = [message(1, "/start c0de")]
        target = self.root / "elsewhere"
        target.write_text('{"on":"discord"}')
        self.path.symlink_to(target)
        self.assertEqual(channels.telegram_chat(TOKEN, "c0de"), 5)
        self.assertFalse(self.path.is_symlink())
        self.assertEqual(target.read_text(), '{"on":"discord"}')

    def test_a_link_put_there_during_a_read_is_never_followed(self):
        login = {"on": "telegram", "telegram": {"token": TOKEN, "chat": 9}}
        target, staged = self.root / "previous", self.root / "staged"
        for path in (self.path, target):
            path.write_text(json.dumps(login))
        staged.symlink_to(target)
        lstat = type(self.path).lstat

        def swapped(path):
            found = lstat(path)
            if path == self.path and staged.is_symlink():
                staged.replace(path)
            return found

        with patch.object(type(self.path), "lstat", swapped):
            self.fails("cannot read notify.json", channels.configured)
        self.assertTrue(self.path.is_symlink())

    def test_a_phone_s_first_topic_writes_nothing_once_another_process_was_first(self):
        self.api.waiting = [message(1, "/start c0de")]
        save = channels._save

        def connected():
            channels.telegram_chat(TOKEN, "c0de")
            self.assertEqual(channels.configured(), channels.Telegram(TOKEN, 5))
            return channels.configured()

        for first in (connected, channels.configured):
            self.path.write_text('{"on":"push"}')

            def after_another(change):
                with patch.object(channels, "_save", save):
                    self.chosen = first()
                with patch("os.replace", side_effect=OSError(28, "No space left on device")):
                    save(change)

            with patch.object(channels, "_save", after_another):
                self.assertEqual(channels.configured(), self.chosen)

    def test_a_write_that_fails_changes_nothing_and_can_be_asked_again(self):
        self.api.waiting = [message(n) for n in range(1, 101)] + [message(101, "/start c0de")]
        self.path.write_text('{"on":"discord"}')
        with patch("os.replace", side_effect=OSError(28, "No space left on device")):
            self.fails("cannot write notify.json: No space left", channels.telegram_chat, TOKEN, "c0de")
        self.assertEqual(self.saved(), {"on": "discord"})
        self.assertEqual(list(config.SECRETS.glob("*.tmp")), [])
        self.assertEqual(channels.telegram_chat(TOKEN, "c0de"), 5)


if __name__ == "__main__":
    unittest.main()
