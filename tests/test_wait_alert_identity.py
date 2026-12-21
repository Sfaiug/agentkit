"""A queued wait alert belongs only to its original wait at send and retry entry."""

from contextlib import contextmanager
import unittest
from unittest.mock import patch

from test_wait import NOW, OTHER, SEAT, THEIRS
from test_wait_alert_origin import ORIGIN, START, WaitAlertOrigin
from agentkit import config, notify, orch, watch

REPLACED = {**ORIGIN, "at": START + 1, "kind": "run", "over": "ended"}
QUIET = lambda _line: None


class WaitAlertIdentity(WaitAlertOrigin):
    def setUp(self):
        super().setUp()
        self.now, self.outage = NOW + 600, False
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))

        def post(payload, files, message, receipt):
            if self.outage:
                receipt.update(status="pending", error="HTTP 503")
                return 1
            self.posts.append(payload["content"])
            receipt.update(status="delivered", message_id=str(len(self.posts)), webhook="sink")
            return 0

        self.stack.enter_context(patch.object(notify, "post", side_effect=post))

    def reset_seat(self):
        for path in notify.outbox().glob("*.json"):
            path.unlink()
        for path in (config.card_path(SEAT), config.notify_path(SEAT), config.seat_state_path(SEAT)):
            path.rmdir() if path.is_dir() else path.unlink(missing_ok=True)
        config.save_session(self.cfg, SEAT, "fable", ["opus"], {"repo": self.repo, "cwd": self.repo})
        self.seats[SEAT]["exited"] = True
        self.posts.clear()
        self.queued.clear()

    def queue_pending(self):
        self.reset_seat()
        self.outage = True
        self.fail_reopen()
        self.outage = False
        key = self.queued[-1]["id"]
        event = notify._read_event(key)
        self.assertEqual((event["status"], event["attempts"]), ("pending", 1))
        self.now = event["next_attempt"]
        return key

    def replace_same_target(self, seat=SEAT, at=START + 1):
        self.receipt(THEIRS, OTHER)
        with patch.object(watch.time, "time", return_value=at):
            self.assertEqual(self.wait(THEIRS, seat=seat)[0], 0)
        return watch.seat_read(seat).get("wait")

    @contextmanager
    def tmux_unavailable(self):
        def no_listing(*_a, **_k):
            raise AssertionError("listing must not run before drop rules")

        with patch.object(orch, "tmux_out", return_value=(1, "no server running")), \
                patch.object(orch, "listing", side_effect=no_listing), \
                patch.object(orch, "sessions", side_effect=no_listing):
            yield

    def test_retry_drops_replaced_or_cleared_wait_without_tmux(self):
        renamed = "acme-renamed"
        for case in ("same_target_later", "cleared", "missing_file", "renamed_replaced"):
            with self.subTest(case=case):
                key, target = self.queue_pending(), SEAT
                if case == "same_target_later":
                    captured = self.replace_same_target()
                elif case == "cleared":
                    watch.seat_write(SEAT, wait=None)
                    captured = None
                elif case == "missing_file":
                    config.seat_state_path(SEAT).unlink()
                    captured = None
                else:
                    target = renamed
                    config.save_session(self.cfg, renamed, "fable", ["opus"],
                                        {"repo": self.repo, "cwd": self.repo})
                    config._write_json(config.session_path(SEAT), {"renamed": renamed})
                    config.seat_state_path(SEAT).replace(config.seat_state_path(renamed))
                    captured = self.replace_same_target(seat=renamed)
                with self.tmux_unavailable():
                    notify.retry_pending(log=QUIET)
                saved = notify._read_event(key)
                self.assertEqual((saved["status"], saved["next_attempt"], saved["attempts"],
                                  saved["wait_origin"]), ("disabled", None, 1, ORIGIN))
                self.assertEqual((watch.seat_read(target).get("wait"), self.posts), (captured, []))
                if case == "renamed_replaced":
                    config.seat_state_path(renamed).unlink(missing_ok=True)
                    config.session_path(renamed).unlink(missing_ok=True)

    def test_unreadable_seat_keeps_event_pending_until_healthy_retry(self):
        path = config.seat_state_path(SEAT)
        for mode, raw in (("null", "null\n"), ("malformed", "{"),
                          ("non_dict", "[]\n"), ("read_error", None)):
            with self.subTest(mode=mode):
                key = self.queue_pending()
                healthy = path.read_bytes()
                if raw is None:
                    path.unlink()
                    path.mkdir()
                else:
                    path.write_text(raw)
                with self.tmux_unavailable():
                    notify.retry_pending(log=QUIET)
                pending = notify._read_event(key)
                self.assertEqual((pending["status"], pending["attempts"], self.posts),
                                 ("pending", 1, []))
                if path.is_dir():
                    path.rmdir()
                path.write_bytes(healthy)
                notify.retry_pending(log=QUIET)
                self.assertEqual((notify._read_event(key)["status"], self.posts),
                                 ("delivered", [notify.title("needs", SEAT)]))

    def test_fresh_replacement_and_unreadable_seat_skip_recipients(self):
        for mode in ("replaced", "cleared"):
            with self.subTest(mode=mode):
                self.reset_seat()
                captured = []

                def mutate(*_a, **_k):
                    watch.seat_write(SEAT, wait=REPLACED if mode == "replaced" else None)
                    captured.append(watch.seat_read(SEAT).get("wait"))
                    return "tmux exited"

                self.fail_reopen(revive=mutate)
                card = notify._card_read(SEAT)
                event = notify._read_event(notify._card_key(card["episode"]))
                self.assertTrue(card["sent"])
                self.assertEqual((self.queued, self.posts), ([], []))
                self.assertEqual((event["status"], event["attempts"], event["next_attempt"],
                                  event["wait_origin"]), ("disabled", 0, None, ORIGIN))
                self.assertEqual(watch.seat_read(SEAT).get("wait"), captured[0])

        self.reset_seat()
        path, healthy = config.seat_state_path(SEAT), []

        def corrupt(*_a, **_k):
            healthy.append(path.read_bytes())
            path.write_text("null\n")
            return "tmux exited"

        self.fail_reopen(revive=corrupt)
        card = notify._card_read(SEAT)
        key = notify._card_key(card["episode"])
        event = notify._read_event(key)
        self.assertTrue(card["sent"])
        self.assertEqual((self.queued, self.posts, event["status"], event["attempts"]),
                         ([], [], "pending", 0))
        path.write_bytes(healthy[0])
        notify.retry_pending(log=QUIET)
        self.assertEqual((notify._read_event(key)["status"], self.posts),
                         ("delivered", [notify.title("needs", SEAT)]))

    def test_crash_recovery_drops_stale_wait_even_with_unreadable_webhook(self):
        self.reset_seat()
        write_card = notify._card_write

        def crash_before_sent(session, card):
            if card.get("sent"):
                raise OSError("crash before sent")
            write_card(session, card)

        with patch.object(notify, "_card_write", side_effect=crash_before_sent):
            self.fail_reopen()
        card = notify._card_read(SEAT)
        key = notify._card_key(card["episode"])
        self.assertEqual((card["sent"], notify._read_event(key)["status"], self.queued, self.posts),
                         (False, "pending", [], []))
        watch.seat_write(SEAT, wait=REPLACED)
        captured = watch.seat_read(SEAT).get("wait")
        with patch.object(notify, "webhook",
                          side_effect=config.Error("notify: cannot read the configured webhook")) as wh:
            self.assertEqual(notify.transition(SEAT, now=self.now, wait=0, log=QUIET), 0)
        wh.assert_not_called()
        saved = notify._read_event(key)
        self.assertEqual((notify._card_read(SEAT)["sent"], saved["status"], saved["attempts"],
                          saved["next_attempt"], saved["wait_origin"]),
                         (True, "disabled", 0, None, ORIGIN))
        self.assertNotEqual(saved.get("error"), notify.RETIRED_ERROR)
        self.assertEqual((watch.seat_read(SEAT).get("wait"), self.queued, self.posts),
                         (captured, [], []))

    def test_interleaved_delivery_and_prelock_changes_are_never_overwritten(self):
        read = notify._read_event
        for case in ("delivered", "disabled", "held", "deleted"):
            with self.subTest(case=case):
                key, raced = self.queue_pending(), [False]

                def read_then_race(event_id):
                    snapshot = read(event_id)
                    if event_id == key and not raced[0] and snapshot and snapshot["status"] == "pending":
                        raced[0] = True
                        with patch.object(notify, "_read_event", new=read):
                            if case == "delivered":
                                notify.retry_pending(log=QUIET)
                            elif case == "disabled":
                                notify._write_event({**snapshot, "status": "disabled",
                                                     "error": "earlier drop", "next_attempt": None})
                            elif case == "held":
                                notify._write_event({**snapshot, "status": "held"})
                            else:
                                (notify.outbox() / f"{key}.json").unlink()
                        self.replace_same_target()
                    return snapshot

                with patch.object(notify, "_read_event", side_effect=read_then_race):
                    notify.retry_pending(log=QUIET)
                current = read(key)
                if case == "deleted":
                    self.assertIsNone(current)
                elif case == "delivered":
                    self.assertEqual((current["status"], current["receipt"]["message_id"], self.posts),
                                     ("delivered", "1", [notify.title("needs", SEAT)]))
                elif case == "disabled":
                    self.assertEqual((current["status"], current["error"]),
                                     ("disabled", "earlier drop"))
                else:
                    self.assertEqual(current["status"], "held")

    def test_existing_drop_rules_run_before_listing(self):
        for case in ("installed_at", "closed_by_owner"):
            with self.subTest(case=case):
                key = self.queue_pending()
                if case == "installed_at":
                    config.seat_state_path(SEAT).write_text("null\n")
                    ctx = patch.object(notify, "installed_at", return_value=self.now + 1)
                    expected = "queued before the agentkit running now was installed"
                else:
                    watch.seat_write(SEAT, closed_by_owner=True)
                    ctx = patch.object(notify, "installed_at", return_value=0)
                    expected = "its seat was closed by the owner"
                with ctx, self.tmux_unavailable():
                    notify.retry_pending(log=QUIET)
                saved = notify._read_event(key)
                self.assertEqual((saved["status"], saved["error"], self.posts),
                                 ("disabled", expected, []))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(WaitAlertIdentity(n)
                              for n in loader.getTestCaseNames(WaitAlertIdentity)
                              if n in vars(WaitAlertIdentity))


if __name__ == "__main__":
    unittest.main(verbosity=2)
