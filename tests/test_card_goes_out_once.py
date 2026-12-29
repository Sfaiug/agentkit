"""A card goes out once at most, and stays as it went.  A question over before Discord took its
card never goes out late: answered, cleared, the seat moved on, or the seat gone, though its card
was queued and never marked sent.  One that stands goes out late once; one asked after a cleared
one has its own.

Offline: temporary seat state and a local webhook.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import Sandbox
from agentkit import config, notify, orch, watch

SEAT = "fix-api"


class CardGoesOutOnce(Sandbox):
    def setUp(self):
        super().setUp()
        self.now, self.requests, self.down = 10000, [], False
        owner = self

        class Webhook(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                status = 503 if owner.down else 200
                owner.requests.append((self.command, body.get("content"), status))
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"id": str(len(owner.requests))}).encode())

            do_PATCH = do_POST

        server = ThreadingHTTPServer(("127.0.0.1", 0), Webhook)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.stack.enter_context(patch.dict(os.environ, {
            notify.SINK_ENV: f"http://127.0.0.1:{server.server_port}/hook",
            "AGENTKIT_DISCORD_USER_ID": "", "AK_RUN_ROLE": "", "AGENTKIT_SESSION": ""}))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))
        self.stack.enter_context(patch.object(notify, "terminal_notice"))
        self.stack.enter_context(patch.object(orch, "tmux_out", return_value=(0, "")))
        self.stack.enter_context(patch.object(watch, "session_state",
                                              side_effect=lambda *_a, **_k: dict(self.word)))
        config.save_session(self.cfg, SEAT, "opus", ["opus"], {"cwd": str(self.root)})

    def says(self, word, since, after=0):
        """A tick `after` seconds into the seat reading `word` since `since`."""
        self.now, self.word = since + after, {"word": word, "reason": "", "since": since}
        self.assertEqual(notify.transition(SEAT), 0)

    def asked_while_discord_was_down(self):
        self.down = True
        self.says("needs you", 10000, after=notify.CARD_WAIT)
        self.down, self.now = False, self.now + 100000      # and every retry is due

    def late(self):
        """The tick's card pass, then its retries, in the tick's own order: what Discord got."""
        wanted = ("card transitions", "notification retry")
        with patch.object(orch, "listing", return_value=[{"name": SEAT}]):
            for what, step, _ in watch.local_passes({}, False, lambda _line: None):
                if what in wanted:
                    step()
        return [request[2] for request in self.requests]

    def test_a_card_stays_as_it_went(self):
        """Answered, then the seat back at work: the card keeps its words and its mention."""
        self.says("needs you", 10000, after=notify.CARD_WAIT)
        notify.answered(SEAT, self.now)
        self.says("working", self.now)
        self.assertEqual([request[:2] for request in self.requests],
                         [("POST", notify.title("needs", SEAT))])

    def test_a_standing_question_goes_out_late_once(self):
        self.asked_while_discord_was_down()
        self.assertEqual(self.late(), [503, 200])
        self.assertEqual(self.late(), [503, 200])

    def test_a_repeated_page_of_what_happened_before_the_install_stays_unsent(self):
        self.down = True
        self.assertEqual(notify.page("boot", "Boot", "Boot completed", happened=True), 1)
        self.down, self.now = False, self.now + notify.RETRY_BACKOFF[0]
        with patch.object(notify, "installed_at", return_value=self.now):
            self.assertEqual(notify.page("boot", "Boot", "Boot completed", happened=True), 0)
            notify.retry_pending()
        self.assertEqual([request[2] for request in self.requests], [503])
        self.assertEqual(notify._read_event(notify._page_id("boot"))["status"], "disabled")

    def test_an_unreadable_seat_record_after_acceptance_never_resends_the_card(self):
        path = config.session_path(SEAT)
        saved, post = path.read_text(), notify.post

        def accepted(payload, files, message, receipt):
            result = post(payload, files, message, receipt)
            path.write_text("{")
            return result

        with patch.object(notify, "post", side_effect=accepted):
            self.says("needs you", 10000, after=notify.CARD_WAIT)
        event, = [json.loads(path.read_text()) for path in notify.outbox().glob("*.json")]
        self.assertEqual((event["status"], event["receipt"]["message_id"]), ("delivered", "1"))
        path.write_text(saved)
        self.now += notify.RETRY_BACKOFF[0]
        self.assertEqual(self.late(), [200])

    def test_an_answered_question_never_goes_out_late(self):
        self.asked_while_discord_was_down()
        notify.answered(SEAT, self.now)
        self.assertEqual(self.late(), [503])

    def test_a_question_the_seat_moved_on_from_never_goes_out_late(self):
        """A dialog granted between two ticks: the card pass reads it before any retry."""
        self.asked_while_discord_was_down()
        self.word = {"word": "working", "reason": "", "since": self.now}
        self.assertEqual(self.late(), [503])

    def interrupted_card(self):
        """`_send_card` queues the event, then marks the card sent: stopped between the two."""
        write = notify._card_write

        def interrupted(session, card):
            if card.get("sent"):
                raise OSError("interrupted")
            write(session, card)

        self.now, self.word = 10000 + notify.CARD_WAIT, {"word": "needs you", "reason": "", "since": 10000}
        with patch.object(notify, "_card_write", side_effect=interrupted):
            self.assertEqual(notify.transition(SEAT, log=lambda _line: None), 1)
        self.now += 100000

    def test_a_card_queued_and_never_marked_sent_never_goes_out_late(self):
        self.interrupted_card()
        self.word = {"word": "working", "reason": "", "since": self.now}
        self.assertEqual(self.late(), [])

    def test_explicit_notify_sends_an_interrupted_card_whatever_was_installed_since(self):
        self.interrupted_card()
        key = notify._card_key(notify._card_read(SEAT)["episode"])
        # A rollback can put a sender that uses the saved payload back in charge.
        self.assertEqual(notify._read_event(key)["payload"]["content"], notify.title("needs", SEAT))
        with patch.object(notify, "installed_at", return_value=self.now - 1), \
                patch.dict(os.environ, {"AGENTKIT_DISCORD_USER_ID": "73"}):
            self.assertEqual(notify.main(["needs", "Which branch?", "--session", SEAT]), 0)
        self.assertEqual(self.requests, [("POST", f"🙋 Needs you · {SEAT} <@73>", 200)])
        self.assertEqual(notify._read_event(key)["status"], "delivered")

    def test_a_question_asked_after_a_cleared_one_has_its_own_card(self):
        notify.record(SEAT, "needs", "Which branch?", time=10000)
        self.asked_while_discord_was_down()
        old = notify._read_event(notify._card_key(notify._card_read(SEAT)["episode"]))
        notify.clear(SEAT)
        notify.shaped("needs", "Which schema?", session=SEAT)
        self.assertEqual(self.late(), [503])
        self.now += 1000
        self.assertEqual(self.late(), [503, 200])
        cards = sorted((notify._read_event(path.stem) for path in notify.outbox().glob("*.json")),
                       key=lambda card: card["created_at"])
        self.assertEqual([card["status"] for card in cards], ["disabled", "delivered"])
        # Older versions left the answered episode pending beside the new one.
        notify._write_event(old)
        with patch.object(notify, "installed_at", return_value=self.now):
            self.assertEqual(self.late(), [503, 200])
        self.assertEqual(notify._read_event(old["id"])["status"], "disabled")

    def test_a_gone_seats_question_never_goes_out_late(self):
        self.asked_while_discord_was_down()
        notify.forget_card(SEAT)
        notify.retry_pending(log=lambda _line: None)
        self.assertEqual([request[2] for request in self.requests], [503])

    def test_a_stale_retry_keeps_a_delivered_or_retired_event_as_it_is(self):
        read = notify._read_event
        installed = [0]
        with patch.object(notify, "installed_at", side_effect=lambda: installed[0]):
            for case in ("install", "close", "retired", "deleted"):
                with self.subTest(case=case):
                    for path in notify.outbox().glob("*.json"):
                        path.unlink()
                    self.requests.clear()
                    installed[0], self.down, self.now = 0, True, 10000
                    config.save_session(self.cfg, SEAT, "opus", ["opus"], {"cwd": str(self.root)})
                    if case == "install":
                        key = notify._page_id("boot")
                        self.assertEqual(
                            notify.page("boot", "Boot", "Boot completed", happened=True), 1)
                    else:
                        episode = f"ep-{case}"
                        key = notify._card_key(episode)
                        kind = "done" if case == "close" else "needs"
                        with notify.session_lock(SEAT):
                            self.assertEqual(notify._send_card(
                                SEAT, kind, {"episode": episode, "word": "needs you"},
                                {"reason": "Checks completed"}), 0)
                    pending = read(key)
                    self.assertEqual(pending["status"], "pending")
                    self.down, self.now = False, pending["next_attempt"]

                    def read_then_race(event_id):
                        snapshot = read(event_id)
                        if event_id == key and snapshot and snapshot["status"] == "pending":
                            with patch.object(notify, "_read_event", new=read):
                                if case in ("install", "close"):
                                    notify.retry_pending()
                                elif case == "retired":
                                    with notify.session_lock(SEAT):
                                        notify._retire({"episode": f"ep-{case}",
                                                        "word": "needs you"})
                                else:
                                    (notify.outbox() / f"{key}.json").unlink()
                            if case == "install":
                                installed[0] = self.now
                            elif case in ("close", "retired"):
                                with notify.session_lock(SEAT):
                                    orch.mark_owner_closed(SEAT)
                        return snapshot

                    logs = []
                    with patch.object(notify, "_read_event", new=read_then_race):
                        notify.retry_pending(log=logs.append)
                    self.assertEqual(logs, [])
                    self.assertEqual([request[2] for request in self.requests],
                                     [503, 200] if case in ("install", "close") else [503])
                    current = read(key)
                    if case == "deleted":
                        self.assertIsNone(current)
                    elif case == "retired":
                        self.assertEqual((current["status"], current["error"]),
                                         ("disabled", "the question it asked is over"))
                    else:
                        self.assertEqual(current["status"], "delivered")
                        self.assertEqual(current["receipt"]["message_id"], "2")
                        if case == "install":
                            self.assertTrue(notify.paged("boot"))


if __name__ == "__main__":
    unittest.main()
