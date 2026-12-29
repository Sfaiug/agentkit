"""Both the bot and the webhook answer on loopback. Only their paths differ."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from fixtures.sink import Sink
from agentkit import alive, channels, config, gitcall, notify, orch, watch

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

    def test_a_pass_waits_for_one_post_nobody_answers(self):
        now = [0]

        def lost(*_args, **_kw):
            now[0] += 15
            raise TimeoutError
        for seat in ("acme-api", "acme-web"):
            with patch("urllib.request.urlopen", side_effect=TimeoutError):
                notify._send_card(seat, "done", {"episode": seat}, {"reason": "Merged."})
        with patch.object(notify.time, "time", return_value=10060), \
                patch.object(notify.time, "monotonic", lambda: now[0]), \
                patch("urllib.request.urlopen", side_effect=lost):
            notify.retry_pending()
        self.assertEqual(now, [15])
        self.api.script(OK, OK)
        with patch.object(notify.time, "time", return_value=10240):
            notify.retry_pending()
        self.assertEqual(len(self.api.requests), 2)

    def test_a_repeating_timeout_does_not_starve_other_overdue_events(self):
        now = [10000]
        sent = []

        def send(request, timeout):
            if now[0] < 10180 or b"acme-api" in request.data:
                now[0] += timeout
                raise TimeoutError
            sent.append(request.data)
            return io.BytesIO(b'{"ok": true, "result": true}')

        clock = lambda: now[0]
        with patch.object(notify.time, "time", clock), \
                patch.object(notify.time, "monotonic", clock), \
                patch("urllib.request.urlopen", side_effect=send):
            for seat in ("acme-api", "acme-web"):
                notify._send_card(seat, "done", {"episode": seat}, {"reason": "Merged."})
            notify.page("reboot", "server", "rebooted", happened=True)
            for i in range(1, 5):
                now[0] = 10000 + 180 * i
                notify.retry_pending()
        self.assertEqual(notify._read_event(notify._card_key("acme-web"))["status"], "delivered")
        self.assertEqual(notify._read_event(notify._page_id("reboot"))["status"], "delivered")
        self.assertEqual(notify._read_event(notify._card_key("acme-api"))["status"], "pending")
        self.assertTrue(any(b"acme-web" in body for body in sent))
        self.assertTrue(any(b"server" in body for body in sent))

    def test_a_pass_past_its_posting_budget_still_retires_ineligible_cards(self):
        now = [10000]
        sent = []

        def send(request, timeout):
            if now[0] < 10360:
                now[0] += timeout
                raise TimeoutError
            sent.append(request.data)
            return io.BytesIO(b'{"ok": true, "result": true}')

        clock = lambda: now[0]
        with patch.object(notify.time, "time", clock), \
                patch.object(notify.time, "monotonic", clock), \
                patch("urllib.request.urlopen", side_effect=send):
            for seat in ("acme-api", "acme-web"):
                notify._send_card(seat, "done", {"episode": seat}, {"reason": "Merged."})
            now[0] = 10090
            orch.mark_owner_closed("acme-web")
            watch.forget("acme-web")
            notify.forget_card("acme-web")
            now[0] = 10180
            notify.retry_pending()
            self.assertEqual(notify._read_event(notify._card_key("acme-web"))["status"], "disabled")
            now[0] = 10300
            watch.seat_write("acme-web", stopped_at=None, closed_by_owner=None)
            now[0] = 10540
            notify.retry_pending()
        self.assertTrue(any(b"acme-api" in body for body in sent))
        self.assertFalse(any(b"acme-web" in body for body in sent))

    def test_slow_successful_retries_do_not_cut_off_a_pass(self):
        now = [10000]
        sent = []
        seats = ("acme-api", "acme-web", "acme-app")

        def send(request, timeout):
            if now[0] < 10180:
                now[0] += 1
                raise ConnectionRefusedError
            now[0] += 8
            sent.append(request.data)
            return io.BytesIO(b'{"ok": true, "result": true}')

        clock = lambda: now[0]
        with patch.object(notify.time, "time", clock), \
                patch.object(notify.time, "monotonic", clock), \
                patch("urllib.request.urlopen", side_effect=send):
            for seat in seats:
                notify._send_card(seat, "done", {"episode": seat}, {"reason": "Merged."})
            now[0] = 10180
            notify.retry_pending()
        self.assertEqual([notify._read_event(notify._card_key(s))["status"] for s in seats],
                         ["delivered"] * len(seats))
        self.assertEqual(len(sent), len(seats))

    def test_a_pass_past_its_posting_budget_honors_off_webhook_but_keeps_missing_webhook(self):
        channels.choose("discord")
        hook = config.SECRETS / "discord_webhook"
        for mode in ("off", "missing"):
            with self.subTest(mode):
                for path in notify.outbox().glob("*.json"):
                    path.unlink()
                now = [10000]
                sent = []
                hook.write_text("http://127.0.0.1:9/old")

                def send(request, timeout):
                    if now[0] < 10180:
                        now[0] += 1
                        raise ConnectionRefusedError
                    if now[0] == 10180:
                        if mode == "off":
                            hook.write_text("off")
                        else:
                            hook.unlink()
                        now[0] += timeout
                        raise TimeoutError
                    sent.append(request.data)
                    return io.BytesIO(b'{"id": "1234"}')

                clock = lambda: now[0]
                with patch.dict(os.environ, {"AGENTKIT_DISCORD_WEBHOOK": ""}), \
                        patch.object(notify.time, "time", clock), \
                        patch.object(notify.time, "monotonic", clock), \
                        patch("urllib.request.urlopen", side_effect=send):
                    for seat in ("acme-web", "acme-api"):
                        notify._send_card(seat, "done", {"episode": seat}, {"reason": "Merged."})
                    now[0] = 10180
                    notify.retry_pending()
                    status = notify._read_event(notify._card_key("acme-api"))["status"]
                    self.assertEqual(status, "disabled" if mode == "off" else "pending")
                    hook.write_text("http://127.0.0.1:9/new")
                    now[0] = 10360
                    notify.retry_pending()
                self.assertEqual(any(b"acme-api" in body for body in sent), mode == "missing")
                self.assertTrue(any(b"acme-web" in body for body in sent))

    def test_a_damaged_outbox_record_does_not_block_other_retries(self):
        now = [10000]
        sent = []
        warnings = []

        def send(request, timeout):
            if now[0] < 10180:
                raise ConnectionRefusedError
            sent.append(request.data)
            return io.BytesIO(b'{"ok": true, "result": true}')

        clock = lambda: now[0]
        with patch.object(notify.time, "time", clock), \
                patch.object(notify.time, "monotonic", clock), \
                patch("urllib.request.urlopen", side_effect=send):
            for seat in ("acme-api", "acme-web"):
                notify._send_card(seat, "done", {"episode": seat}, {"reason": "Merged."})
            bad = notify.outbox() / f"{notify._card_key('acme-web')}.json"
            bad.write_bytes(bad.read_bytes().replace(b'"status":', b'"statuq":'))
            (notify.outbox() / "0000-list.json").write_text("[1, 2]\n")
            (notify.outbox() / "0001-nokind.json").write_text(
                json.dumps({"id": "0001-nokind", "status": "pending", "session": "acme-bad"}) + "\n")
            now[0] = 10180
            notify.retry_pending(log=warnings.append)
        self.assertTrue(any(b"acme-api" in body for body in sent))
        self.assertEqual(notify._read_event(notify._card_key("acme-api"))["status"], "delivered")
        self.assertEqual(len(warnings), 3)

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
