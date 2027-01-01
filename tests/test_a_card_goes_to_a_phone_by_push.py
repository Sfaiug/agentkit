"""One private ntfy topic per setup. All requests stay on loopback."""

import json
import unittest
from unittest.mock import patch

from test_a_card_goes_where_its_owner_chose import Cards
from agentkit import channels, notify, orch

TOPIC = "ak-7f3k-q2mv-x4hd"


class Phone(Cards):
    def setUp(self):
        super().setUp()
        self.path.write_text('{"on":"push"}')

    def topic(self):
        return json.loads(self.path.read_text())["push"]["topic"]

    def test_first_card_saves_one_topic_and_only_posts_the_line(self):
        self.assertEqual(self.send("needs"), 0)
        topic = self.topic()
        self.assertRegex(topic, r"^ak(-[a-hj-km-np-z2-9]{4}){3}$")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.send(), 0)
        self.assertEqual(self.topic(), topic)
        self.assertEqual([(r.method, r.path, r.query, r.body) for r in self.api.requests], [
            ("POST", "/" + topic, {}, line.encode())
            for line in ("🙋 Needs you · acme-api", "✅ Done · acme-api")])
        self.assert_private(topic)

    def test_check_sets_up_the_topic_and_only_asks_about_the_service(self):
        self.api.script((200, {}, {"healthy": True}), (200, {}, {"healthy": False}), 503)
        self.assertEqual(notify.main(["--check"]), 0)
        self.assertIn("phone subscription unknown", self.out.getvalue())
        topic = self.topic()
        self.assertEqual(notify.main(["--check"]), 1)
        self.assertEqual(notify.main(["--check"]), 1)
        self.assertEqual([(r.method, r.path) for r in self.api.requests], [("GET", "/v1/health")] * 3)
        self.assertEqual(self.topic(), topic)
        self.assert_private(topic)

    def test_switching_back_keeps_the_topic_and_marks(self):
        phone = channels.configured()
        channels.choose("discord")
        channels.choose("needs")
        channels.choose("push")
        self.assertEqual(channels.configured(), phone)
        self.assertFalse(channels.settings()["needs"])
        self.api.script(403)
        self.assertIn("403", channels.sample("push", "Needs you"))
        self.assertEqual(self.api.requests[0].path, "/" + phone.topic)
        self.assertEqual(self.err.getvalue(), "")

    def test_retry_after_then_outages_then_a_refusal_blocks_only_that_topic(self):
        topic = channels.configured().topic
        self.api.script((429, {"Retry-After": "900"}, {"retry_after": 10**400}),
                        408, 503, (403, {}, topic))
        self.send()
        self.assertEqual(self.event()["next_attempt"], 10900)
        notify.retry_pending()
        self.assertEqual(len(self.api.requests), 1)
        for _ in range(3):
            event = self.event()
            self.assertEqual(event["status"], "pending")
            with patch.object(notify.time, "time", return_value=event["next_attempt"]):
                notify.retry_pending()
        self.assertEqual(self.event()["status"], "blocked")
        notify.retry_pending()
        self.path.write_text('{"on":"push"}')
        notify.retry_pending()
        self.assertNotEqual(topic, self.topic())
        self.assertEqual([r.path for r in self.api.requests], ["/" + topic] * 4 + ["/" + self.topic()])
        self.assertEqual(self.event()["status"], "delivered")
        self.assert_private(topic)

    def test_no_answer_waits_without_printing_the_topic(self):
        self.path.write_text(json.dumps({"on": "push", "push": {"topic": TOPIC}}))
        with patch("urllib.request.OpenerDirector.open", side_effect=OSError("/" + TOPIC)):
            self.send()
            self.assertEqual(notify.main(["--check"]), 1)
        self.assertEqual(self.event()["status"], "pending")
        self.assert_private(TOPIC)

    def test_redirect_to_a_login_page_cannot_deliver_a_card(self):
        self.api.script((302, {"Location": "/login"}, ""))
        self.assertEqual(self.send(), 1)
        self.assertEqual(self.event()["status"], "blocked")
        self.assertEqual([r.method for r in self.api.requests], ["POST"])

    def test_never_page_an_unsaved_or_damaged_topic_or_fall_back_to_discord(self):
        with patch.object(orch, "replace_file", side_effect=OSError()):
            self.assertEqual(self.send(), 1)
        for value in (None, {}, {"topic": TOPIC + "/extra"}, {"topic": ""}):
            broken = json.dumps({"on": "push", "push": value})
            self.path.write_text(broken)
            notify.retry_pending()
            self.assertEqual(self.event()["status"], "blocked")
            self.assertEqual(self.path.read_text(), broken)
        self.assertEqual(self.api.requests, [])
        self.assert_private(TOPIC)

    def test_sink_diverts_cards_and_stops_checks(self):
        topic = channels.configured().topic
        self.env["AK_NOTIFY_SINK"] = self.api.url + "/sink"
        self.send()
        self.assertIn("Push", self.log.read_text())
        self.assertEqual(notify.main(["--check"]), 1)
        self.assertEqual([r.path for r in self.api.requests], ["/sink"])
        self.assert_private(topic)


if __name__ == "__main__":
    unittest.main()
