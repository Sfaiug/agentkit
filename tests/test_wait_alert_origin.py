"""A failed reopen identifies the wait in the notice and the card's first outbox write."""

import unittest
from unittest.mock import patch

from test_wait import NOW, OTHER, SEAT, THEIRS, Wait
from agentkit import config, notify, orch, watch

NEXT = "20260101-1000-parser"
START = NOW + 0.25
ORIGIN = {"on": THEIRS, "at": START}


class WaitAlertOrigin(Wait):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(watch.time, "time", return_value=NOW + 600))
        self.seats[SEAT]["exited"] = True
        self.queued = []

        def terminal(session, text, **_kw):
            # The terminal is told just after queueing, before even the first attempt.
            key = notify._card_key(notify._card_read(session)["episode"])
            event = notify._read_event(key)
            self.assertEqual(event["attempts"], 0)
            self.assertEqual(text, event["message"])
            self.queued.append(event)

        self.stack.enter_context(patch.object(notify, "terminal_notice", side_effect=terminal))

    def fail_reopen(self, on=THEIRS, at=START, revive=None, show_wait=False):
        self.receipt(on, OTHER)
        with patch.object(watch.time, "time", return_value=at):
            self.assertEqual(self.wait(on)[0], 0)
        if show_wait:
            self.assertEqual(notify.transition(SEAT), 0)
        self.ended(on)
        with patch.object(watch, "revive", side_effect=revive, return_value="tmux exited"):
            self.assertEqual(self.tick(), [])
        return notify.last(SEAT)

    def test_saved_seat_cards_the_wait_under_the_generic_reopen_reason(self):
        self.seats.pop(SEAT)
        saved = orch.ghost(SEAT, config.session_records()[SEAT])
        with patch.object(orch, "listing", return_value=[saved]):
            notice = self.fail_reopen()
        event, = self.queued
        self.assertEqual(event["text"], "session closed: press 1 to reopen")
        self.assertEqual(self.posts, [notify.title("needs", SEAT)])
        self.assertEqual(notice["source"], f"wait:{SEAT}:{START}")
        self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])
        self.assertEqual(notice.get("wait_origin"), ORIGIN)
        self.assertEqual(event.get("wait_origin"), ORIGIN)

    def test_notice_rung_keeps_the_wait_reported_even_if_the_seat_replaced_it(self):
        def replaced(*_args, **_kw):
            self.seats[SEAT]["exited"] = False
            watch.seat_write(SEAT, wait={**ORIGIN, "kind": "run", "on": NEXT, "over": "ended"})
            return "tmux exited"

        notice = self.fail_reopen(revive=replaced)
        self.assertEqual((self.queued, self.posts), ([], []))
        event = notify._read_event(notify._card_key(notify._card_read(SEAT)["episode"]))
        self.assertEqual(event["status"], "disabled")
        self.assertEqual(event["text"], notice["text"])
        self.assertIn(THEIRS, event["text"])
        self.assertNotIn(str(START), event["message"])
        self.assertEqual(watch.seat_read(SEAT)["wait"]["on"], NEXT)
        self.assertEqual(notice.get("wait_origin"), ORIGIN)
        self.assertEqual(event.get("wait_origin"), ORIGIN)

    def test_replacing_the_notice_after_selection_cannot_rebind_the_card(self):
        send = notify._send_card

        def replaced(session, kind, card, answer, **kw):
            self.assertEqual(answer.get("wait_origin"), ORIGIN)
            notify.record(session, kind, answer["reason"], watcher=True,
                          source=f"wait:{session}:{START}", wait_origin={**ORIGIN, "on": NEXT})
            return send(session, kind, card, answer, **kw)

        with patch.object(notify, "_send_card", side_effect=replaced):
            self.fail_reopen()
        self.assertEqual(self.queued[0].get("wait_origin"), ORIGIN)

    def test_same_target_later_and_other_target_at_the_same_time_are_new_waits(self):
        for on, at in ((THEIRS, START), (THEIRS, START + 1), (NEXT, START + 1)):
            with self.subTest(on=on, at=at):
                notice = self.fail_reopen(on, at, show_wait=True)
                self.assertEqual(notice["source"], f"wait:{SEAT}:{at}")
                self.assertEqual(notice.get("wait_origin"), {"on": on, "at": at})
                self.assertEqual(self.queued[-1].get("wait_origin"), {"on": on, "at": at})

    def test_saved_wait_with_nan_timestamp_is_never_matched_or_told(self):
        wait = {"on": THEIRS, "at": float("nan"), "kind": "run", "over": "the run ended"}
        watch.seat_write(SEAT, wait=wait)
        with patch.object(watch, "revive", return_value="tmux exited") as reopen:
            self.tick()
        reopen.assert_not_called()
        self.assertNotIn("told", watch.seat_read(SEAT)["wait"])
        self.assertEqual(list(notify.outbox().glob("*.json")), [])

    def test_login_outranks_the_wait(self):
        with patch.object(watch, "load_state", return_value={"gh_out": {"at": NOW}}):
            notice = self.fail_reopen()
        self.assertIn("GitHub is logged out", self.queued[0]["text"])
        self.assertNotIn("wait_origin", self.queued[0])
        self.assertEqual(notice.get("wait_origin"), ORIGIN)

    def test_owner_question_keeps_the_closed_seats_card(self):
        notify.record(SEAT, "needs", "Which parser?", watcher=False)
        notice = self.fail_reopen()
        self.assertEqual(notice["text"], "Which parser?")
        self.assertNotIn("wait_origin", notice)
        self.assertNotIn("wait_origin", self.queued[0])

    def test_other_watcher_and_legacy_wait_notices_have_no_origin(self):
        for seat, source in ((SEAT, f"stall:{SEAT}:{START}"), (OTHER, f"wait:{OTHER}:{START}")):
            with self.subTest(source=source):
                wait = {**ORIGIN, "kind": "run", "over": "ended", "told": NOW + 1}
                watch.seat_write(seat, wait=wait)
                code = notify.shaped("needs", "Reopen?", session=seat, event_id=source)
                self.assertEqual(code, 0)
                self.assertEqual(self.queued[-1]["session"], seat)
                self.assertNotIn("wait_origin", notify.last(seat))
                self.assertNotIn("wait_origin", self.queued[-1])

    def test_existing_event_keeps_its_origin_or_lack_of_one(self):
        self.fail_reopen()
        key = self.queued[0]["id"]
        for origin in (ORIGIN, None):
            with self.subTest(origin=origin):
                # Resume after the event was queued but before its card was marked sent.
                event = dict(self.queued[0])
                if origin is None:
                    event.pop("wait_origin", None)
                notify._write_event(event)
                notify._card_write(SEAT, dict(notify._card_read(SEAT), sent=False))
                self.fail_reopen(NEXT, START + 1)
                saved = notify._read_event(key)
                self.assertEqual(saved["status"], "disabled" if origin is not None else "delivered")
                self.assertEqual("wait_origin" in saved, origin is not None)
                self.assertEqual(saved.get("wait_origin"), origin)
                self.assertEqual(len(self.queued), 1)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(WaitAlertOrigin(n)
                              for n in loader.getTestCaseNames(WaitAlertOrigin)
                              if n in vars(WaitAlertOrigin))


if __name__ == "__main__":
    unittest.main(verbosity=2)
