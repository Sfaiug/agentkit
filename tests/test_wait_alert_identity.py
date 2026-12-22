"""A queued wait alert belongs only to its original wait through delivery."""

from contextlib import contextmanager
import json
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

        def post(url, payload, message, receipt, **_kw):
            if self.outage:
                receipt.update(status="pending", error="HTTP 503")
                return 1
            self.posts.append(payload["content"])
            receipt.update(status="delivered", message_id=str(len(self.posts)), webhook="sink")
            return 0

        self.stack.enter_context(patch.object(notify, "_post", side_effect=post))

    def reset_seat(self):
        for path in notify.outbox().glob("*.json"):
            path.unlink()
        for path in (config.card_path(SEAT), config.notify_path(SEAT), config.seat_state_path(SEAT)):
            path.rmdir() if path.is_dir() else path.unlink(missing_ok=True)
        config.save_session(self.cfg, SEAT, "fable", ["opus"], {"repo": self.repo, "cwd": self.repo})
        self.seats[SEAT]["exited"] = True
        self.posts.clear(), self.queued.clear()

    def queue_pending(self):
        self.reset_seat()
        self.outage = True
        self.fail_reopen()
        self.outage = False
        key = self.queued[-1]["id"]
        ev = notify._read_event(key)
        self.assertEqual((ev["status"], ev["attempts"]), ("pending", 1))
        self.now = ev["next_attempt"]
        return key

    def replace_same_target(self, seat=SEAT, at=START + 1):
        self.receipt(THEIRS, OTHER)
        with patch.object(watch.time, "time", return_value=at):
            self.assertEqual(self.wait(THEIRS, seat=seat)[0], 0)
        return watch.seat_read(seat).get("wait")

    def damage_wait_at(self):
        path = config.seat_state_path(SEAT)
        healthy = path.read_bytes()
        path.write_text(json.dumps({**json.loads(healthy), "wait": {**json.loads(healthy)["wait"],
                                                                    "at": str(ORIGIN["at"])}}))
        return path, healthy

    def restore_and_deliver(self, key, path, healthy):
        path.rmdir() if path.is_dir() else None
        path.write_bytes(healthy)
        notify.retry_pending(log=QUIET)
        self.assertEqual((notify._read_event(key)["status"], self.posts), ("delivered", [notify.title("needs", SEAT)]))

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
                key, target, captured = self.queue_pending(), SEAT, None
                if case == "same_target_later":
                    captured = self.replace_same_target()
                elif case == "cleared":
                    watch.seat_write(SEAT, wait=None)
                elif case == "missing_file":
                    config.seat_state_path(SEAT).unlink()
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
                                  saved["wait_origin"], watch.seat_read(target).get("wait"),
                                  self.posts), ("disabled", None, 1, ORIGIN, captured, []))
                if case == "renamed_replaced":
                    config.seat_state_path(renamed).unlink(missing_ok=True)
                    config.session_path(renamed).unlink(missing_ok=True)

    def test_wait_changes_while_saving_the_next_attempt(self):
        save = notify._write_event
        for case in ("retry", "recover", "unreadable"):
            with self.subTest(case=case):
                key = self.queue_pending()
                before = notify._read_event(key)
                if case == "recover":
                    notify._card_write(SEAT, dict(notify._card_read(SEAT), sent=False))
                mutate = self.damage_wait_at if case == "unreadable" else self.replace_same_target
                changed = []

                def write(event):
                    save(event)
                    if event["id"] == key and event["status"] == "pending" and event["attempts"] == 2:
                        changed.append(mutate())

                with patch.object(notify, "_write_event", side_effect=write):
                    if case == "recover":
                        notify.transition(SEAT, wait=0, log=QUIET)
                    else:
                        notify.retry_pending(log=QUIET)
                change, = changed
                saved = notify._read_event(key)
                self.assertEqual(self.posts, [])
                if case == "unreadable":
                    self.assertEqual(saved, before)
                    self.restore_and_deliver(key, *change)
                else:
                    self.assertEqual((saved["status"], saved["next_attempt"], saved["attempts"],
                                      saved["wait_origin"], watch.seat_read(SEAT)["wait"]),
                                     ("disabled", None, 1, ORIGIN, change))

    def test_unreadable_seat_keeps_event_pending_until_healthy_retry(self):
        path = config.seat_state_path(SEAT)
        cases = (("null", "null\n"), ("malformed", "{"), ("non_dict", "[]\n"),
                 ("read_error", None), ("bad_wait_type", '{"wait": "bad"}\n'),
                 ("bad_wait_at", json.dumps({"wait": {**ORIGIN, "at": str(ORIGIN["at"])}})),
                 ("bad_wait_overflow", json.dumps({"wait": {**ORIGIN, "at": 10 ** 310}})),
                 ("bad_wait_bool", json.dumps({"wait": {**ORIGIN, "at": True}})),
                 ("bad_wait_on", json.dumps({"wait": {**ORIGIN, "on": " "}})))
        for mode, raw in cases:
            with self.subTest(mode=mode):
                key, healthy = self.queue_pending(), path.read_bytes()
                (path.unlink(), path.mkdir()) if raw is None else path.write_text(raw)
                with self.tmux_unavailable():
                    notify.retry_pending(log=QUIET)
                ev = notify._read_event(key)
                self.assertEqual((ev["status"], ev["attempts"], self.posts), ("pending", 1, []))
                self.restore_and_deliver(key, path, healthy)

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
                ev = notify._read_event(notify._card_key(card["episode"]))
                self.assertEqual((card["sent"], self.queued, self.posts, ev["status"],
                                  ev["attempts"], ev["next_attempt"], ev["wait_origin"],
                                  watch.seat_read(SEAT).get("wait")),
                                 (True, [], [], "disabled", 0, None, ORIGIN, captured[0]))

        for mode in ("null", "bad_wait_at"):
            with self.subTest(fresh_unreadable=mode):
                self.reset_seat()
                repaired = []
                def corrupt(*_a, **_k):
                    path = config.seat_state_path(SEAT)
                    repaired.extend((path, path.read_bytes()) if mode == "null" else self.damage_wait_at())
                    if mode == "null":
                        path.write_text("null\n")
                    return "tmux exited"
                self.fail_reopen(revive=corrupt)
                card = notify._card_read(SEAT)
                key = notify._card_key(card["episode"])
                ev = notify._read_event(key)
                self.assertEqual((card["sent"], self.queued, self.posts, ev["status"],
                                  ev["attempts"]), (True, [], [], "pending", 0))
                self.restore_and_deliver(key, *repaired)

    def test_crash_recovery_drops_stale_wait_even_with_unreadable_webhook(self):
        def crash_pending():
            self.reset_seat()
            write_card = notify._card_write
            def crash(session, card):
                if card.get("sent"):
                    raise OSError("crash before sent")
                write_card(session, card)
            with patch.object(notify, "_card_write", side_effect=crash):
                self.fail_reopen()
            card = notify._card_read(SEAT)
            key = notify._card_key(card["episode"])
            self.assertEqual((card["sent"], notify._read_event(key)["status"], self.queued,
                              self.posts), (False, "pending", [], []))
            return key

        key = crash_pending()
        watch.seat_write(SEAT, wait=REPLACED)
        captured = watch.seat_read(SEAT).get("wait")
        with patch.object(notify, "webhook",
                          side_effect=config.Error("notify: cannot read the configured webhook")) as wh:
            self.assertEqual(notify.transition(SEAT, now=self.now, wait=0, log=QUIET), 0)
        wh.assert_not_called()
        saved = notify._read_event(key)
        self.assertEqual((notify._card_read(SEAT)["sent"], saved["status"], saved["attempts"],
                          saved["next_attempt"], saved["wait_origin"],
                          watch.seat_read(SEAT).get("wait"), self.queued, self.posts),
                         (True, "disabled", 0, None, ORIGIN, captured, [], []))
        self.assertNotEqual(saved.get("error"), notify.RETIRED_ERROR)
        key, (path, healthy) = crash_pending(), self.damage_wait_at()
        self.assertEqual(notify.transition(SEAT, now=self.now, wait=0, log=QUIET), 0)
        ev = notify._read_event(key)
        self.assertEqual((ev["status"], ev["attempts"], self.posts), ("pending", 0, []))
        self.restore_and_deliver(key, path, healthy)

    def test_interleaved_delivery_and_prelock_changes_are_never_overwritten(self):
        read = notify._read_event
        for case in ("delivered", "disabled", "held", "deleted"):
            with self.subTest(case=case):
                key, raced = self.queue_pending(), [False]
                def read_then_race(event_id):
                    snap = read(event_id)
                    if event_id == key and not raced[0] and snap and snap["status"] == "pending":
                        raced[0] = True
                        with patch.object(notify, "_read_event", new=read):
                            if case == "delivered":
                                notify.retry_pending(log=QUIET)
                            elif case == "disabled":
                                notify._write_event({**snap, "status": "disabled",
                                                     "error": "earlier drop", "next_attempt": None})
                            elif case == "held":
                                notify._write_event({**snap, "status": "held"})
                            else:
                                (notify.outbox() / f"{key}.json").unlink()
                        self.replace_same_target()
                    return snap
                with patch.object(notify, "_read_event", side_effect=read_then_race):
                    notify.retry_pending(log=QUIET)
                cur = read(key)
                expected = {"deleted": None, "held": "held",
                            "delivered": ("delivered", "1", [notify.title("needs", SEAT)]),
                            "disabled": ("disabled", "earlier drop")}[case]
                actual = (None if cur is None else cur["status"] if case == "held"
                          else (cur["status"], cur["receipt"]["message_id"], self.posts)
                          if case == "delivered" else (cur["status"], cur["error"]))
                self.assertEqual(actual, expected)

    def test_existing_drop_rules_run_before_listing(self):
        for case, expected in (("installed_at", "queued before the agentkit running now was installed"),
                               ("closed_by_owner", "its seat was closed by the owner")):
            with self.subTest(case=case):
                key = self.queue_pending()
                if case == "installed_at":
                    config.seat_state_path(SEAT).write_text("null\n")
                else:
                    watch.seat_write(SEAT, closed_by_owner=True)
                installed = self.now + 1 if case == "installed_at" else 0
                with patch.object(notify, "installed_at", return_value=installed), self.tmux_unavailable():
                    notify.retry_pending(log=QUIET)
                saved = notify._read_event(key)
                self.assertEqual((saved["status"], saved["error"], self.posts), ("disabled", expected, []))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(WaitAlertIdentity(n) for n in loader.getTestCaseNames(WaitAlertIdentity)
                              if n in vars(WaitAlertIdentity))


if __name__ == "__main__":
    unittest.main(verbosity=2)
