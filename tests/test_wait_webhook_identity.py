"""A wait must still own its card after webhook selection and at the HTTP request."""

import hashlib
import io
import json
import os
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from test_wait import SEAT
from test_wait_alert_identity import ORIGIN, QUIET, REPLACED
from agentkit import config, notify, watch

SINK = "https://sink.invalid/acme-token?thread_id=42"
OWNER = "https://discord.invalid/owner-token"


class WaitWebhookIdentity(Sandbox):
    def setUp(self):
        super().setUp()
        self.log = self.root / "diversions.log"
        self.stack.enter_context(patch.dict(os.environ, {
            notify.SINK_ENV: SINK, notify.WEBHOOK_ENV: OWNER, notify.SINK_LOG_ENV: str(self.log)}))
        self.stack.enter_context(patch.object(notify, "terminal_notice"))
        self.stack.enter_context(patch.object(watch, "session_state", return_value={"word": "needs you"}))
        self.key = notify._card_key("acme")
        self.path = config.seat_state_path(SEAT)
        watch.seat_write(SEAT, wait=ORIGIN)
        self.healthy = self.path.read_bytes()
        self.urlopen = self.stack.enter_context(patch("urllib.request.urlopen"))
        self.urlopen.side_effect = lambda *_a, **_kw: io.BytesIO(b'{"id":"123"}')

    def send_card(self):
        self.path.write_bytes(self.healthy)
        (notify.outbox() / f"{self.key}.json").unlink(missing_ok=True)
        self.urlopen.reset_mock()
        self.log.unlink(missing_ok=True)
        notify._send_card(SEAT, "needs", {"episode": "acme"},
                          {"reason": "Reopen?", "wait_origin": ORIGIN})

    def event(self):
        event = notify._read_event(self.key)
        for secret in ("acme-token", "owner-token"):
            self.assertNotIn(secret, json.dumps(event))
        return event

    def test_wait_changes_during_destination_lookup(self):
        for change in ("unreadable", "cleared", "replaced"):
            for url in ("off", "ftp://sink.invalid", "https://sink.invalid:bad", SINK, None):
                with self.subTest(change=change, url=url):
                    replacement = REPLACED if change == "replaced" else None

                    def choose(**_kw):
                        if change == "unreadable":
                            self.path.write_text("null\n")
                        else:
                            watch.seat_write(SEAT, wait=replacement)
                        if url is None:
                            raise config.Error("cannot read webhook")
                        return url

                    with patch.object(notify, "webhook", side_effect=choose):
                        self.send_card()
                    event = self.event()
                    pending = change == "unreadable"
                    self.assertEqual((event["status"], event["attempts"], event["next_attempt"],
                                      self.urlopen.call_count, self.log.exists()),
                                     ("pending" if pending else "disabled", 0,
                                      0 if pending else None, 0, False))
                    if not pending:
                        self.assertEqual(event["error"], "its wait was cleared or replaced")
                        self.assertEqual(watch.seat_read(SEAT).get("wait"), replacement)
                    self.path.write_bytes(self.healthy)
                    notify.retry_pending(log=QUIET)
                    event = self.event()
                    self.assertEqual((event["status"], event["attempts"], self.urlopen.call_count,
                                      self.log.exists()),
                                     ("delivered" if pending else "disabled", int(pending),
                                      int(pending), pending))

    def test_replaced_during_request_preparation(self):
        for invalid in (False, True):
            with self.subTest(invalid=invalid):
                def prepare(url):
                    watch.seat_write(SEAT, wait=REPLACED)
                    if invalid:
                        raise ValueError(url)
                    return url

                with patch.object(notify, "webhook_url", side_effect=prepare):
                    self.send_card()
                self.urlopen.assert_not_called()
                self.assertFalse(self.log.exists())
                self.assertEqual(watch.seat_read(SEAT)["wait"], REPLACED)
                event = self.event()
                self.assertEqual((event["status"], event["next_attempt"]), ("disabled", None))

    def test_attempt_uses_one_destination_and_reports_even_a_failed_call(self):
        def send(request, **_kw):
            self.assertEqual(request.full_url, SINK + "&wait=true")
            event = self.event()
            self.assertEqual((event["status"], event["attempts"]), ("pending", 1))
            self.assertGreater(event["next_attempt"], notify.time.time())
            self.assertEqual(event["webhook"], hashlib.sha256(SINK.encode()).hexdigest())
            self.assertFalse(self.log.exists())
            raise OSError(SINK)

        self.urlopen.side_effect = send
        with patch.object(notify, "webhook", wraps=notify.webhook) as choose:
            self.send_card()
        choose.assert_called_once()
        self.urlopen.assert_called_once()
        self.assertEqual(self.event()["status"], "pending")
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    def test_page_in_backoff_does_not_report_another_diversion(self):
        self.urlopen.side_effect = TimeoutError()
        with patch.object(notify, "_seat_read_strict") as read:
            for _ in range(2):
                self.assertEqual(notify.page("acme", "acme", "Which parser?"), 1)
        read.assert_not_called()
        self.urlopen.assert_called_once()
        self.assertEqual(len(self.log.read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
