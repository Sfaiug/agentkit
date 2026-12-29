"""An answer is looked for soon and often, and `ak notify` publishes its seat's word at once.

`notify.answer_written` waits for a prompt's own message in steps growing to 0.2 s, never past
its deadline.  `notify.shaped` publishes a live seat on ak's own server (`watch.announce_state`)
under the seat's lock, so no rename brings a retired name's record back, and decides any other
seat, or one whose publish fails, as before.  `watch.stop_nudge` answers a written reply before
it takes the seat's lock, then `announcing`: answering takes the state lock (`watch.forget`),
which a rename holds while it waits for the seat's lock.  The hook's look publishes what its
nudge began under the seat's lock, asking under it what the seat kept back.  Clocks are injected.
"""

from contextlib import contextmanager
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import config, notify, orch, watch

SEAT = "fix-api"


class AnswerWritten(unittest.TestCase):
    def sleeps(self, wait, clock):
        """The sleeps `answer_written` takes for a question nothing answers, reading `clock`."""
        conversation = (SimpleNamespace(reads_messages=True), None, None, True)
        with patch.object(notify, "last", return_value=None), \
                patch.object(notify, "dialog_answers", return_value=[]) as dialogs, \
                patch.object(watch, "seat_read", return_value={}), \
                patch.object(notify, "asked_at", return_value=100), \
                patch.object(notify, "conversation_of", return_value=conversation), \
                patch.object(notify, "owner_messages", return_value=[]), \
                patch.object(notify.time, "monotonic", side_effect=clock), \
                patch.object(notify.time, "sleep") as sleep:
            self.assertFalse(notify.answer_written(SEAT, wait=wait))
        self.assertEqual(dialogs.call_count, not wait)      # they take the whole conversation to read
        return [call.args[0] for call in sleep.call_args_list]

    def test_steps_grow_to_a_fifth_of_a_second_and_the_last_stops_at_the_deadline(self):
        clock = [0] * 8 + [1.875, 2.0]    # the deadline, seven looks, then 0.125 s left
        self.assertEqual(self.sleeps(2, clock),
                         [0.02, 0.03, 0.05, 0.08, 0.12, 0.2, 0.2, 0.125])

    def test_no_wait_never_sleeps(self):
        self.assertEqual(self.sleeps(0, [5.0, 5.0]), [])


class Shaped(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"AK_RUN_ROLE": "",
                                                         "AK_NOTIFY_SINK": "off"}))
        self.transition = self.stack.enter_context(
            patch.object(notify, "transition", return_value=0))

    def notify(self, seat, announce=None):
        """`ak notify needs` about SEAT from outside it, `orch.find` giving `seat` (or raising
        it) and `watch.announce_state` raising `announce` if it is given."""
        with patch.object(orch, "find", side_effect=[seat]) as found, \
                patch.object(watch, "announce_state", side_effect=announce,
                             return_value={"word": "needs you", "reason": "published"}) as announced, \
                patch.object(watch, "session_state",
                             return_value={"word": "needs you", "reason": "decided"}) as decided, \
                patch.object(notify.time, "time", return_value=50.0):
            self.assertEqual(notify.shaped("needs", "Which branch?", session=SEAT), 0)
        found.assert_called_once_with(SEAT)
        self.assertEqual(notify.last(SEAT)["text"], "Which branch?")
        self.assertEqual(self.transition.call_args.kwargs["now"], 50.0)
        return announced, decided, self.transition.call_args.kwargs["answer"]["reason"]

    def test_a_live_seat_on_aks_own_server_is_published_at_once(self):
        seat = {"name": SEAT}
        announced, decided, reason = self.notify(seat)
        announced.assert_called_once_with(seat, now=50.0)
        decided.assert_not_called()
        self.assertEqual(reason, "published")

    def test_a_rename_waits_for_the_publish_so_no_retired_record_comes_back(self):
        def rename():       # what `orch.rename` does to the old name's record, under its lock
            with notify.session_lock(SEAT):
                config.seat_state_path(SEAT).unlink(missing_ok=True)
        mover = threading.Thread(target=rename)

        def find(name):
            mover.start()   # begun while `ak notify` holds the seat's lock
            return {"name": name}

        def publish(seat, now):
            with notify.session_lock(SEAT, wait=False) as free:
                self.assertIsNone(free)     # nobody else can take the lock: the rename waits
            watch.seat_write(seat["name"], word="needs you")
            return {"word": "needs you", "reason": "published"}
        with patch.object(orch, "find", side_effect=find), \
                patch.object(watch, "announce_state", side_effect=publish):
            self.assertEqual(notify.shaped("needs", "Which branch?", session=SEAT), 0)
        mover.join()
        self.assertFalse(config.seat_state_path(SEAT).exists())

    def test_a_seat_not_live_here_or_a_failed_find_or_publish_is_decided_as_before(self):
        for seat, announce in (({"name": SEAT, "legacy": True}, None),
                               ({"name": SEAT, "exited": True}, None), (None, None),
                               (OSError("tmux"), None), ({"name": SEAT}, config.Error("bar"))):
            with self.subTest(seat=seat, announce=announce):
                announced, decided, reason = self.notify(seat, announce)
                self.assertEqual(announced.called, announce is not None)
                decided.assert_called_once_with(SEAT, now=50.0)
                self.assertEqual(reason, "decided")


class StopNudge(Sandbox):
    def nudge(self, dry_run, renamed=False):
        """What `stop_nudge` does, in order, for SEAT, renamed to fix-db where `renamed` says
        while a reply in its conversation is answered, in `orch.rename`'s order: the state lock,
        then the seat's."""
        done, publishing = [], watch.announcing

        def answer(name):
            with watch.state_lock(), notify.session_lock(name, wait=False) as free:
                self.assertIsNotNone(free)      # else answering's `forget` waits on the rename
                if renamed:
                    config.session_path(name).write_text(json.dumps({"renamed": "fix-db"}))
            done.append(("answered", name))

        @contextmanager
        def announcing(name):
            with notify.session_lock(name, wait=False) as free:
                self.assertIsNone(free)         # the seat's lock is taken first
            done.append(("announcing", name))
            with publishing(name):
                yield
        with patch.object(notify, "answer_written", side_effect=answer), \
                patch.object(watch, "announcing", announcing), \
                patch.object(watch, "_stop_nudge",
                             side_effect=lambda seat, *_: done.append(("look", seat["name"]))):
            watch.stop_nudge({"name": SEAT}, "claude", "", None, [], dry_run, print)
        return done

    def test_a_reply_is_answered_before_the_seats_lock_then_announcing(self):
        self.assertEqual(self.nudge(False), [("answered", SEAT), ("announcing", SEAT),
                                             ("look", SEAT)])

    def test_a_seat_renamed_meanwhile_is_left_to_a_look_under_its_new_name(self):
        # its pane and screen were read under the retired name, and may be another seat's
        self.assertEqual(self.nudge(False, renamed=True), [("answered", SEAT),
                                                           ("announcing", "fix-db")])

    def test_a_dry_run_only_looks(self):
        self.assertEqual(self.nudge(True), [("look", SEAT)])

    def test_a_nudged_seat_is_published_under_its_lock_and_still_asks_what_it_kept_back(self):
        def renamed_then_nudged(*_):
            # renamed, and the nudge's turn kept a question back
            config.session_path(SEAT).write_text(json.dumps({"renamed": "fix-db"}))
            watch.seat_write("fix-db", unasked={"text": "Which schema should acme use?"})
            return True

        def ask(name, **_):
            with notify.session_lock(name, wait=False) as free:
                asked.append((name, free is None))
        asked = []
        with patch.dict(os.environ, {"TMUX": "/tmp/acme,1,1", "TMUX_PANE": "%1"}), \
                patch.object(watch.owner, "mark"), \
                patch.object(orch, "listing", return_value=[{"name": SEAT}]), \
                patch.object(orch, "tmux_out", return_value=(0, f"/tmp/acme\t{SEAT}")), \
                patch.object(watch, "seat_model", return_value=("muse", "meta")), \
                patch.object(watch, "stop_enforced", return_value=True), \
                patch.object(watch, "pane_text", return_value=""), \
                patch.object(watch, "dismiss", return_value=set()), \
                patch.object(watch, "follow_model"), \
                patch.object(watch, "live_state", return_value={"state": "at_prompt"}), \
                patch.object(watch, "stop_nudge", side_effect=renamed_then_nudged), \
                patch.object(watch.statusbar, "redress"), \
                patch.object(watch.statusbar, "retell"), \
                patch.object(notify, "ask_kept", side_effect=ask):
            watch.hook_look(SEAT, records=[])
        # held: no rename retires the name between finding it and publishing under it
        self.assertEqual(asked, [("fix-db", True)])


if __name__ == "__main__":
    unittest.main()
