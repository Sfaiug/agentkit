"""Both the bot and the webhook answer on loopback. Only their paths differ."""

from base64 import b64decode, b64encode
from contextlib import redirect_stderr, redirect_stdout
from email import message_from_bytes, policy
import io
import json
import os
from pathlib import Path
from socketserver import StreamRequestHandler, ThreadingTCPServer
import threading
import time
import unittest
from unittest.mock import Mock, patch

from fixtures.sandbox import Sandbox
from fixtures.sink import Sink
from agentkit import alive, channels, config, gitcall, notify, watch

TOKEN = "123456:acme-token"
OK = (200, {}, {"ok": True, "result": True})
BOT = (200, {}, {"ok": True, "result": {"username": "acme_bot"}})
REFUSED = (200, {}, {"ok": False, "error_code": 403, "description": TOKEN})

ADDRESS, PASSWORD, HELLO = "Me@Acme.test", "acme app password", "EHLO [127.0.0.1]"
TO = "a.1_b!#$%&'*+/=?^`{|}~-@mail.acme-2.test"     # every plain character an address may have
LOGIN = "AUTH PLAIN " + b64encode(f"\0{ADDRESS}\0{PASSWORD}".encode()).decode()
REPLIES = {"HI": "220", "EHLO": "250-acme\r\n250 LOGIN", "AUTH": "235", "DATA": "354",
           "STARTTLS": "220\r\n250 slipped in before the encryption"}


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

    def test_outage_cards_carry_a_readable_time_off_discord(self):
        repo = Path("/x/acme")
        detail = "mismatch: expected `<t:1766745600:t>`, got `<t:1766832000:t>`"
        state = {"up": False, "said": detail, "now": 1_766_746_200}
        def clock(at):
            return time.strftime("%H:%M %Z", time.localtime(at)).strip()
        with (patch.object(config, "session_records", lambda: {"a": {"repo": str(repo)}}),
              patch.object(gitcall, "project_env", lambda _repo: {}),
              patch.object(gitcall, "git", lambda *_a, **_k: "c"),
              patch.object(gitcall, "declared_at", lambda *_a, **_k: "false"),
              patch.object(watch, "health_command", lambda *_a, **_k: (state["up"], state["said"])),
              patch.object(alive.time, "time", lambda: state["now"]),
              patch.object(alive, "DOWN", 0)):
            since = clock(state["now"])
            self.api.script(OK, OK)
            alive.tick({repo})
            state.update(up=True, now=state["now"] + 45 * 60)
            back = clock(state["now"])
            alive.tick({repo})
            self.assertEqual([r.json["text"] for r in self.api.requests], [
                f"🔴 acme is down since {since} · {detail}",
                f"acme is back since {back}, after 45 min",
            ])

            # Push formats only ak's outage time and preserves literal markup in the check output.
            self.path.write_text('{"on":"push"}')
            state.update(up=False, now=state["now"] + 60)
            since2 = clock(state["now"])
            alive.tick({repo})
            state.update(up=True, now=state["now"] + 10 * 60)
            back2 = clock(state["now"])
            alive.tick({repo})
            self.assertEqual([r.body.decode() for r in self.api.requests[2:]], [
                f"🔴 acme is down since {since2} · {detail}",
                f"acme is back since {back2}, after 10 min",
            ])

            # Discord keeps its native timestamp markup and owner mention, with no extra keys.
            self.path.write_text('{"on":"discord"}')
            state.update(up=False, now=state["now"] + 60)
            down_at = state["now"]
            alive.tick({repo})
            state.update(up=True, now=state["now"] + 5 * 60)
            back_at = state["now"]
            alive.tick({repo})
            self.assertEqual([r.json["content"] for r in self.api.requests[4:]], [
                f"🔴 acme is down since <t:{down_at}:t> · {detail} <@42>",
                f"acme is back since <t:{back_at}:t>, after 5 min",
            ])
            self.assertTrue(all("plain" not in r.json for r in self.api.requests[4:]))

            # With no webhook configured, stderr shows ak's readable time and keeps literal markup.
            self.env["AGENTKIT_DISCORD_WEBHOOK"] = ""
            state.update(up=False, now=state["now"] + 60)
            since3 = clock(state["now"])
            alive.tick({repo})
            question = "Should the parser keep `<t:1766745600:t>` or replace it with `10:40 UTC`?"
            notify._send_card("fix-parser", "needs", {"episode": "ask"}, {"reason": question})
            self.assertIn(f"🔴 acme is down since {since3} · {detail}", self.err.getvalue())
            self.assertIn(question, self.err.getvalue())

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
            self.assertIn("403", channels.sample(name, "Needs you"))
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


class Session(StreamRequestHandler):
    def handle(self):
        line, end = "HI", b".\r\n"       # the connection itself, and where a mail ends
        while line:
            reply = self.server.replies.get(line.split()[0], "250")
            self.wfile.write((reply and f"{reply}\r\n").encode())
            if reply[:1] in "45":
                break       # some servers hang up after a refusal, or without one
            if line == "DATA":
                self.server.mails.append(b"".join(iter(lambda: self.rfile.readline() or end, end)))
                line = "."
            elif line := self.rfile.readline().decode().strip():
                self.server.heard.append(line)


class Mailbox(Cards):
    def setUp(self):
        super().setUp()
        self.box = self.stack.enter_context(ThreadingTCPServer(("127.0.0.1", 0), Session))
        self.box.heard, self.box.mails, self.box.replies = [], [], REPLIES
        threading.Thread(target=self.box.serve_forever, daemon=True).start()
        self.addCleanup(self.box.shutdown)
        self.host, self.port = self.box.server_address
        self.stack.enter_context(patch.multiple(channels, MAIL_DIRECTORY=self.api.url, MAIL_EXCHANGERS=self.api.url))
        # Only the context that checks certificates is stood in for, as it is: any other fails here.
        self.stack.enter_context(patch("ssl.create_default_context")).return_value = Mock(
            spec_set=["wrap_socket"], wrap_socket=lambda sock, server_hostname: (
                self.box.heard.append(f"TLS {server_hostname}") or sock))
        self.path.write_text('{"on": "email", "telegram": {"token": "1:acme", "chat": 7}}')
        self.addCleanup(self.assert_private, PASSWORD)

    def entry(self, first="", **own):
        tags = {"hostname": self.host, "port": f"0{self.port}", "socketType": "SSL",
                "authentication": "OAuth2</authentication><authentication>password-cleartext"} | own
        own = "".join(f"<{tag}> {text}\n</{tag}>" for tag, text in tags.items())
        return 200, {}, f"<clientConfig>{first}<outgoingServer>{own}</outgoingServer></clientConfig>"

    def connect(self, *replies, password=PASSWORD, **kwargs):
        self.api.script(*replies)
        return channels.mail_login(ADDRESS, password, **kwargs)

    def refused(self, says, *replies, **kwargs):
        before = self.path.read_text()
        with self.assertRaisesRegex(config.Error, says) as caught:
            self.connect(*replies, **kwargs)
        self.assertEqual((self.path.read_text(), PASSWORD in str(caught.exception)), (before, False))

    def test_a_login_found_by_the_domain_sends_nothing_and_a_card_goes_to_the_address_named(self):
        self.path.unlink()
        self.connect(self.entry())
        self.assertFalse(self.path.exists())        # a login alone changes nothing
        two = self.entry(socketType="plain</socketType><socketType>STARTTLS", username="%EMAILADDRESS%")
        self.connect(two, to=TO).keep()
        self.box.replies = REPLIES | {"quit": ""}
        self.send()
        starttls = HELLO, "STARTTLS", *(login := (f"TLS {self.host}", HELLO, LOGIN))
        self.assertEqual(self.box.heard, [*login, "quit", *starttls, "quit", *starttls,
                                          f"MAIL FROM:<{ADDRESS}>", f"RCPT TO:<{TO}>", "DATA", "quit"])
        self.assertEqual((self.event()["status"], channels.sample("email", "Needs you"),
                          len(self.box.mails)), ("delivered", "", 2))
        hosts = [{"type": 15, "data": f"{each}.test."} for each in ("20 b.spare", "5 a_1.mx.Host", "1 acme")]
        self.connect(404, (200, {}, {"Status": 0, "Answer": hosts}), 404, 404, 404, self.entry(
            username="%EMAILLOCALPART%.%EMAILDOMAIN%"), password="üb!d\xa0efgh ijkl\xa0mnop")
        self.assertEqual([r.path + "".join(r.query.values()) for r in self.api.requests[-6:]], [
            "/acme.test", "/acme.testMX", "/mx.host.test", "/host.test", "/b.spare.test", "/spare.test"])
        self.assertEqual(b64decode(self.box.heard[-2][11:]), b"\0Me.acme.test\0\xc3\xbcb!defghijklmnop")

    def test_what_is_wrong_is_said_and_nothing_is_kept(self):
        self.assertRaisesRegex(config.Error, "cannot read notify.json", channels.configured)
        for unknown in {"Status": 3}, {"Status": 0, "Answer": [{"type": 15, "data": "0 ."}]}:
            self.assertFalse(self.connect((200, {}, "<html/>"), (200, {}, unknown)))
        useless = "".join(self.entry(**{tag: text})[2] for tag, text in (
            ("hostname", ""), ("port", 65536), ("socketType", "plain</socketType><username>SSL</username><socketType>"),
            ("authentication", "OAuth2</authentication><username>password-cleartext</username><authentication>")))
        self.refused("takes no password from a program", (200, {}, f"<a>{useless}</a>"))
        self.refused(r"no answer from \S+/acme\.test;", (302, {"Location": "/other"}), 404)
        self.refused(r"no answer from \S+/acme\.test;", (206, {}, "<html/>"))
        for dns in 503, 404, *((200, {}, each) for each in (
                "", [], {}, {"Status": False}, {"Status": 2}, {"Status": 0, "TC": 1}, {"Status": 0, "Answer": {}})):
            self.refused(r"no answer from \S+\?name=acme\.test&type=MX; try again", 404, dns)
        for typed in PASSWORD, *"a@b .a@b.c a.@b.c a..a@b.c ä@b.c a@-b.c a@b-.c a@b..c a@b.c.".split():
            self.refused("reads like name@example.com", to=typed)
        with patch.dict(self.env, AK_NOTIFY_SINK="dry-run"):
            self.refused("AK_NOTIFY_SINK is set", self.entry())
        with patch("ssl.create_default_context", side_effect=FileNotFoundError):    # a lost key log
            self.refused("no encrypted connection", self.entry())
        self.box.replies = REPLIES | {"AUTH": f"535 {PASSWORD}", "STARTTLS": "502"}
        self.refused(rf"{self.host}: it did not take the password; .* \(535\)$", self.entry(useless))
        self.refused(rf"{self.host}: it does not encrypt \(502\)$", self.entry(socketType="STARTTLS"))
        self.assertEqual(self.box.heard, [f"TLS {self.host}", HELLO, LOGIN, HELLO, "STARTTLS"])

    def test_a_named_server_is_logged_in_to_once_and_only_a_refusal_for_good_blocks(self):
        with patch.object(channels, "MAIL_PORTS", ((1, "SSL"), *[(self.port, "SSL")] * 2)):
            for step in "HI", "AUTH":       # once a connection stood, losing it tries no other port
                self.box.replies = REPLIES | {step: ""}
                self.refused("no encrypted connection", server=self.host)
            self.box.replies = REPLIES
            self.assertTrue(self.connect(server=self.host))
        self.assertEqual((self.box.heard.count(f"TLS {self.host}"), self.api.requests, channels.MAIL_PORTS),
                         (3, [], ((465, "SSL"), (587, "STARTTLS"))))
        self.connect(self.entry(socketType="STARTTLS")).keep()
        line, subject = "Done:\n  a  =?utf-8?q?line?=\u2028\n", "Done: a =?utf-8?q?line?="
        for status, *cases in (
                (None, "RCPT 251"),
                ("pending", "HI 421", "STARTTLS 502", "AUTH 454", "MAIL 450", "DATA ", ". "),
                ("blocked", "HI 554", "EHLO 251", "EHLO NO", "DATA 554", ". 552", "AUTH 234",
                 f"AUTH 250 {PASSWORD}")):      # what a server says is never repeated
            for case in cases:
                self.box.replies = REPLIES | dict([case.split(" ", 1)])
                answer = channels.configured().send(line)
                self.assertEqual((answer.get("status"), PASSWORD in str(answer)), (status, False), case)
        self.assertEqual((notify.main(["--check"]), self.send()), (1, 1))
        self.box.replies = REPLIES
        notify.retry_pending()
        self.assertEqual((self.event()["status"], notify.main(["--check"])), ("blocked", 0))
        self.connect(self.entry(), to=TO).keep()
        notify.retry_pending()
        a, _, _, b = [message_from_bytes(each, policy=policy.default) for each in self.box.mails]
        self.assertEqual((a["From"], a["Subject"], a.get_content()), (ADDRESS, subject, line))
        self.assertEqual((b["To"], b["Subject"], b.get_content()), (TO, *["✅ Done · acme-api"] * 2))
        self.assertEqual((self.event()["status"], "telegram" in channels._saved()), ("delivered", True))
        self.path.write_text(self.path.read_text().replace(TO, "a..b@acme.test"))
        self.assertRaisesRegex(config.Error, "cannot read notify.json", channels.configured)


if __name__ == "__main__":
    unittest.main()
