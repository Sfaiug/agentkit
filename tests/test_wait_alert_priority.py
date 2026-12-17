"""Wait reopen-failure alerts use watcher priority without hiding legacy question lists.

New `wait:` alerts join `auth:`, `stuck:` and `stall:` as watcher notices in both `_said` and
`_remember`, keeping their `wait:` source. Older standalone `wait:` notices written with
`watcher: False`, no `questions` field and no real question id normalize on read without editing
disk; every legacy `questions` list (including a one-item list left by partial answer or clear)
stays answerable.
"""

import json
import os
import unittest
from unittest.mock import patch

from test_wait import NOW, OTHER, SEAT, THEIRS, Wait
from agentkit import config, notify, questions, watch

QUESTION = "Which parser should win?"
SECOND = "20260101-1000-parser"
ALERT = (f"Its orchestrator session {SEAT} is gone and its wait is over: run {THEIRS} ended PASS, "
         "merged. agentkit tried to reopen the seat and could not: tmux exited. "
         "Press its number in the menu.")


class WaitAlertPriority(Wait):
    def ask(self, text, seat=SEAT):
        with patch.dict(os.environ, {config.SESSION_ENV: ""}):
            self.assertEqual(notify.shaped("needs", text, session=seat), 0)

    def fail_reopen(self, run_id=THEIRS, at=NOW, why="tmux exited"):
        self.receipt(run_id, OTHER)
        with patch.object(watch.time, "time", return_value=at):
            code, _, err = self.wait(run_id)
        self.assertEqual(code, 0, err)
        self.seats[SEAT]["exited"] = True
        self.ended(run_id)
        with patch.object(watch, "revive", return_value=why):
            self.assertEqual(self.tick(), [])
        self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])
        return notify.last(SEAT)

    def write_legacy(self, text, *, seat=SEAT, source=f"wait:{SEAT}:{NOW}", **extra):
        path = config.notify_path(seat)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"session": seat, "kind": "needs", "text": text, "time": NOW,
                   "source": source, "watcher": False, **extra}
        path.write_text(json.dumps(payload) + "\n")
        return path

    def test_failed_reopen_after_parser_question_keeps_only_the_question(self):
        self.ask(QUESTION)
        notice = self.fail_reopen()
        self.assertEqual(notice["text"], QUESTION)
        self.assertFalse(notice["watcher"])
        self.assertNotIn("questions", notice)
        self.assertEqual(questions.pending(SEAT), [QUESTION])

    def test_parser_question_after_failed_reopen_becomes_only_standing_question(self):
        alert = self.fail_reopen()
        self.assertEqual(alert["source"], f"wait:{SEAT}:{NOW}")
        self.assertTrue(alert["watcher"])
        self.assertFalse(watch.owner_question(alert))
        self.assertEqual(questions.pending(SEAT), [])
        self.ask(QUESTION)
        notice = notify.last(SEAT)
        self.assertEqual(notice["text"], QUESTION)
        self.assertFalse(notice["watcher"])
        self.assertNotIn("questions", notice)
        self.assertEqual(questions.pending(SEAT), [QUESTION])

    def test_two_new_wait_alerts_leave_only_the_later_one(self):
        first = self.fail_reopen(THEIRS, at=NOW, why="first error")
        self.assertEqual(first["source"], f"wait:{SEAT}:{NOW}")
        self.assertTrue(first["watcher"])
        second = self.fail_reopen(SECOND, at=NOW + 60, why="second error")
        self.assertEqual(second["source"], f"wait:{SEAT}:{NOW + 60}")
        self.assertTrue(second["watcher"])
        self.assertIn("second error", second["text"])
        self.assertNotIn("first error", second["text"])
        self.assertNotIn(notify.ALSO, second["text"])
        self.assertNotIn("questions", second)

    def test_remember_classifies_wait_source_as_watcher(self):
        event = {"session": OTHER, "kind": "needs", "text": ALERT, "created_at": NOW,
                 "receipt": {"message_id": "1", "webhook": "sink"}}
        for offset, source in enumerate((f"auth:{OTHER}:claude:{NOW}", f"stuck:{OTHER}:{NOW}",
                                         f"stall:{OTHER}:{NOW}", f"wait:{OTHER}:{NOW}")):
            with self.subTest(source=source):
                notify._remember({**event, "created_at": NOW + offset, "source": source})
                notice = notify.last(OTHER)
                self.assertEqual(notice["source"], source)
                self.assertTrue(notice["watcher"])
                self.assertFalse(watch.owner_question(notice))
        # A repeated _said with the same wait source keeps the remembered timestamp and receipt.
        with notify.session_lock(OTHER) as seat:
            notify._said(seat, "needs", ALERT, event_id=f"wait:{OTHER}:{NOW}", at=NOW + 60)
        repeated = notify.last(OTHER)
        self.assertEqual((repeated["source"], repeated["time"], repeated.get("message_id")),
                         (f"wait:{OTHER}:{NOW}", NOW + 3, "1"))
        notify._remember({**event, "created_at": NOW + 10, "source": None})
        self.assertIsNone(notify.last(OTHER)["source"])
        self.assertFalse(notify.last(OTHER)["watcher"])

    def test_legacy_standalone_wait_notice_normalizes_on_read_without_writing_disk(self):
        key = notify.question_key(ALERT)
        for qids in (None, {key: None}, {key: ""}, {}):
            with self.subTest(question_ids=qids):
                extra = {"asked_at": {key: NOW}, "question_times": {key: NOW}}
                if qids is not None:
                    extra["question_ids"] = qids
                path = self.write_legacy(ALERT, **extra)
                raw_before = path.read_bytes()
                notice = notify.last(SEAT)
                self.assertTrue(notice["watcher"])
                self.assertFalse(watch.owner_question(notice))
                self.assertEqual(questions.pending(SEAT), [])
                self.assertEqual(path.read_bytes(), raw_before)
                self.assertFalse(json.loads(path.read_text())["watcher"])
        # A parser question replaces a recovered standalone wait notice instead of joining it.
        self.ask(QUESTION)
        notice = notify.last(SEAT)
        self.assertEqual(notice["text"], QUESTION)
        self.assertNotIn("questions", notice)
        # A newer wait alert also replaces a recovered standalone wait notice instead of joining it.
        self.write_legacy(ALERT, question_ids={key: None})
        later = self.fail_reopen(SECOND, at=NOW + 60, why="second error")
        self.assertEqual(later["source"], f"wait:{SEAT}:{NOW + 60}")
        self.assertTrue(later["watcher"])
        self.assertIn("second error", later["text"])
        self.assertNotIn(notify.ALSO, later["text"])
        self.assertNotIn("questions", later)
        # A standalone wait-sourced notice with a real question id is not normalized.
        self.write_legacy(ALERT, question_ids={key: "req-1"})
        keep = notify.last(SEAT)
        self.assertFalse(keep["watcher"])
        self.assertTrue(watch.owner_question(keep))

    def test_legacy_questions_lists_stay_answerable_after_partial_clear_or_answer(self):
        quoting = f"Its orchestrator session {SEAT} is gone — reopen it?\n\nQuote:\n{ALERT}"
        k_alert, k_quoting = notify.question_key(ALERT), notify.question_key(quoting)
        self.write_legacy(f"{ALERT}{notify.ALSO}{quoting}", questions=[ALERT, quoting],
                          asked_at={k_alert: NOW, k_quoting: NOW},
                          question_times={k_alert: NOW, k_quoting: NOW},
                          question_ids={k_alert: None, k_quoting: None})
        self.assertFalse(notify.last(SEAT)["watcher"])
        self.assertEqual(questions.pending(SEAT), [ALERT, quoting])
        notify.clear(SEAT, prefix=f"Its orchestrator session {SEAT} is gone and its wait is over:")
        remaining = notify.last(SEAT)
        self.assertEqual(remaining["questions"], [quoting])
        self.assertEqual(remaining["source"], f"wait:{SEAT}:{NOW}")
        self.assertFalse(remaining["watcher"])
        self.assertEqual(questions.pending(SEAT), [quoting])
        self.assertTrue(notify.answered(SEAT, NOW + 10))
        self.assertIsNone(notify.last(SEAT))

        # Partial answer leaving a one-item list containing the alert itself stays answerable.
        k_q = notify.question_key(QUESTION)
        self.write_legacy(f"{ALERT}{notify.ALSO}{QUESTION}", questions=[ALERT, QUESTION],
                          asked_at={k_alert: NOW, k_q: NOW},
                          question_times={k_alert: NOW, k_q: NOW},
                          question_ids={k_alert: None, k_q: "req-1"})
        self.assertTrue(notify.answered(SEAT, NOW + 5, replies=["req-1"]))
        leftover = notify.last(SEAT)
        self.assertEqual(leftover["questions"], [ALERT])
        self.assertEqual(leftover["source"], f"wait:{SEAT}:{NOW}")
        self.assertFalse(leftover["watcher"])
        self.assertTrue(watch.owner_question(leftover))
        self.assertTrue(notify.answered(SEAT, NOW + 20))
        self.assertIsNone(notify.last(SEAT))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(WaitAlertPriority(n)
                              for n in loader.getTestCaseNames(WaitAlertPriority)
                              if n in vars(WaitAlertPriority))


if __name__ == "__main__":
    unittest.main(verbosity=2)
