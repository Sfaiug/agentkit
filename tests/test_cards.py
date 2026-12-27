"""Session-state transition cards: one latch, one episode, one delivery."""

from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentkit import config, notify, orch, watch
from agentkit.harness import antigravity, muse
from test_key_card_answers_antigravity import STEPS, card as step

FIXTURES = Path(__file__).parent / "fixtures"

# a line of a seat's plan it owes: a seat that went on its own is the owner's only while it
# owes work
OWED = "- [ ] the parser reads both schemas · check: `false` · acme · written 2026-10-14 09:00\n"


class Cards(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix=".cards-")
        self.root = Path(self.tmp.name)
        home = self.root / ".agentkit"
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.addCleanup(self.tmp.cleanup)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK"):
            self.stack.enter_context(patch.object(config, name,
                                                  home if name == "HOME" else home / name.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_SESSION": "seat", "AGENTKIT_DISCORD_WEBHOOK": "off",
            "AK_NOTIFY_SINK": "off", "AK_RUN_ROLE": ""}, clear=False))
        config.ensure_dirs()
        self.posts = []
        def post(payload, files, message, receipt):
            self.posts.append(payload)
            receipt.update(status="disabled", message_id=str(len(self.posts)), webhook="sink")
            return 0
        self.stack.enter_context(patch.object(notify, "post", side_effect=post))
        self.stack.enter_context(patch.object(orch, "tmux_out", return_value=(0, "")))

    def answer(self, word, since, reason="question"):
        return {"word": word, "since": since, "reason": reason}

    def transition(self, session, answer, **kwargs):
        with patch.object(watch, "session_state", return_value=answer):
            return notify.transition(session, answer, **kwargs)

    def test_needs_card_after_sixty_seconds_held(self):
        notify.record("seat", "needs", "Which branch?", time=100)
        self.transition("seat", self.answer("needs you", 100), now=159)
        self.assertEqual(self.posts, [])
        self.transition("seat", self.answer("needs you", 100), now=160)
        self.assertEqual(self.posts[0]["content"], "🙋 Needs you · seat")

    def test_no_card_while_an_attached_client_has_input_during_the_episode(self):
        notify.record("seat", "needs", "Which branch?", time=100)
        with patch.object(orch, "tmux_out", return_value=(0, "150")):
            self.transition("seat", self.answer("needs you", 100), now=200)
        self.assertEqual(self.posts, [])

    def test_needs_card_is_one_per_episode(self):
        notify.record("seat", "needs", "Which branch?", time=100)
        self.transition("seat", self.answer("needs you", 100), now=200)
        self.transition("seat", self.answer("needs you", 300), now=300)
        self.assertEqual(len(self.posts), 1)

    def tick(self, now, pane, last_key=0, cards=True):
        """One watch tick on a seat drawing `pane`: its look, then its card; the alerts out."""
        with (patch.object(time, "time", return_value=now),
              patch.object(watch, "pane_text", return_value=pane),
              patch.object(notify, "_last_input", return_value=last_key)):
            watch.announce_state({"name": "seat"}, look=True)
            if cards:
                self.assertEqual(notify.transition("seat", seat={"name": "seat"}), 0)
        return len(self.posts)

    def test_a_dialog_a_hook_dates_after_an_answered_one_gets_an_alert_of_its_own(self):
        """No tick saw the seat work between the two."""
        pane = (FIXTURES / "codex-question-up-pane.txt").read_text()
        config.save_session(config.load(), "seat", "astra", ["opus"], {"cwd": str(self.root)})
        for up, alerts in ((170, [0, 1, 1, 2, 2]), (100, [0, 1, 1, 1, 1]),
                           (130, [0, 1, 1, 1, 1])):       # one alert went out for both
            with self.subTest(up=up):
                config.card_path("seat").unlink(missing_ok=True)
                before, sent = len(self.posts), []
                for now, at in ((100, 100), (160, 100), (229, up), (230, up), (520, up)):
                    fact = {"session": "seat", "event": "PermissionRequest", "kind": "", "text": "",
                            "at": at}
                    with patch.object(watch, "hook_facts", return_value=fact):
                        sent.append(self.tick(now, pane) - before)
                self.assertEqual(sent, alerts)

    def test_a_muse_dialog_is_told_a_minute_after_it_went_up_and_never_once_answered(self):
        config.save_session(config.load(), "seat", "spark", ["opus"], {
            "cwd": str(self.root), "id_source": muse.SOURCE, "conversation": "acme"})
        log = self.root / ".local/share/muse/sessions/2026/12/01/acme/session.jsonl"
        log.parent.mkdir(parents=True)
        pane = (FIXTURES / "muse-question-pane.txt").read_text()

        def card(at, topic, answered=False):
            event = {"kind": "user_input_prompt_" + ("settled" if answered else "requested"),
                     "tool_name": "request_user_input", "prompt_id": topic,
                     "tool_call_id": "call-" + topic}
            event.update({"outcome": "answered", "answers": [{"id": topic, "selected_label": "Blue"}]}
                         if answered else {"questions": [{
                             "id": topic, "question": f"Which colour for the {topic}?",
                             "options": [{"label": "Red"}, {"label": "Blue"}]}]})
            with log.open("a") as out:
                print(json.dumps({
                    "schema_version": 1, "stream": {"kind": "session", "id": "acme"},
                    "record_type": "event", "recorded_at": at * 1000000,
                    "payload": {"kind": "run", "run_id": "acme-run", "event": event}}), file=out)

        card(100, "banner")
        self.assertEqual([self.tick(100, pane), self.tick(160, pane)], [0, 1])
        card(165, "banner", True)
        card(170, "header")
        self.assertEqual(self.tick(180, pane, 165), 1)
        card(185, "header", True)
        card(250, "footer")
        self.assertEqual([self.tick(251, pane, 185), self.tick(309, pane, 185),
                          self.tick(310, pane, 185)], [1, 1, 2])
        card(315, "footer", True)
        card(320, "title")
        self.tick(390, pane, 315, cards=False)
        card(395, "title", True)        # answered between a slow tick's look and its cards
        with (patch.object(time, "time", return_value=460),
              patch.object(notify, "_last_input", return_value=395)):
            self.assertEqual(notify.transition("seat", seat={"name": "seat"}), 0)
        self.assertEqual(len(self.posts), 2)

    def test_a_dialog_only_the_screen_tells_of_is_another_after_a_recorded_answer(self):
        """Antigravity draws the same controls for each, and dates only the answers."""
        config.save_session(config.load(), "seat", "gemini", ["opus"], {
            "cwd": str(self.root), "id_source": antigravity.SOURCE, "conversation": "acme"})
        db = antigravity.store("acme")
        db.parent.mkdir(parents=True)
        asking, working = ((FIXTURES / f"antigravity-{name}-pane.txt").read_text()
                           for name in ("question", "working"))

        def answered(index, at):
            with closing(sqlite3.connect(db)) as cn, cn:
                cn.execute("CREATE TABLE IF NOT EXISTS" + STEPS.removeprefix("CREATE TABLE"))
                cn.execute("INSERT INTO steps VALUES (?,?,3,?,?)",
                           (index, *step(("Red or blue?", ["Red", "Blue"]), at - 60, picked=2)))

        self.assertEqual([self.tick(100, asking), self.tick(160, asking)], [0, 1])
        answered(0, 165)
        self.assertEqual([self.tick(180, asking), self.tick(239, asking), self.tick(240, asking),
                          self.tick(520, asking)], [1, 1, 2, 2])
        # a look that saw the turn run between them: its minute still counts from its first look
        answered(1, 525)
        self.tick(597, working, cards=False)
        self.assertEqual([self.tick(600, asking), self.tick(659, asking), self.tick(660, asking)],
                         [2, 2, 3])
        answered(2, 665)
        self.tick(730, asking, cards=False)
        answered(3, 735)        # answered between a slow tick's look and its cards
        with patch.object(time, "time", return_value=800):
            self.assertEqual(notify.transition("seat", seat={"name": "seat"}), 0)
        self.assertEqual(len(self.posts), 3)

    def test_new_needs_episode_sends_again(self):
        notify.record("seat", "needs", "First", time=100)
        self.transition("seat", self.answer("needs you", 100), now=200)
        notify.answered("seat", 240)    # unanswered, it keeps its card through the turn
        self.transition("seat", self.answer("working", 250), now=250)
        notify.record("seat", "needs", "Second", time=300)
        self.transition("seat", self.answer("needs you", 300), now=360)
        self.assertEqual(len(self.posts), 2)

    def test_a_card_still_queued_waits_through_independent_work_for_the_stop(self):
        sent = []

        def post(payload, files, message, receipt):
            sent.append(message)
            receipt.update(status="pending" if len(sent) == 1 else "delivered")
            return 0
        clock, seat = [200], [self.answer("needs you", 100)]
        notify.record("seat", "needs", "First", time=100)
        with patch.object(notify, "post", side_effect=post), \
                patch.object(notify.time, "time", side_effect=lambda: clock[0]), \
                patch.object(watch, "session_state", side_effect=lambda *_a, **_k: seat[0]):
            notify.transition("seat", now=200)
            # its turn begins after the card pass, and the retry is due meanwhile
            clock[0], seat[0] = 1000, self.answer("working", 1000)
            notify.retry_pending()
            self.assertEqual(len(sent), 1)
            seat[0] = self.answer("needs you", 1100)
            notify.retry_pending()
        self.assertEqual(len(sent), 2)

    def test_notify_needs_records_and_sends_in_the_same_call(self):
        with patch.object(watch, "session_state", return_value=self.answer("needs you", 100)), \
                patch.object(notify.time, "time", return_value=200):
            self.assertEqual(notify.main(["needs", "Which branch?"]), 0)
        self.assertEqual(notify.last("seat", include_seen=True)["text"], "Which branch?")
        self.assertEqual(len(self.posts), 1)

    def test_tick_sends_a_word_that_changed_between_ticks(self):
        with patch.object(orch, "listing", return_value=[{"name": "seat"}]), \
                patch.object(watch, "session_state", side_effect=[
                    self.answer("working", 100), self.answer("needs you", 200, "Which branch?")]):
            notify.tick_cards()
            notify.record("seat", "needs", "Which branch?", time=200)
            notify.tick_cards()
        self.assertEqual(len(self.posts), 1)

    def test_worker_is_refused(self):
        with patch.dict(os.environ, {"AK_RUN_ROLE": "worker"}):
            self.assertEqual(notify.main(["needs", "Which branch?"]), 0)
        self.assertFalse(config.notify_path("seat").exists())

    def test_notify_needs_sends_through_the_real_session_state(self):
        watch.seat_write("seat", word="working", reason="", word_since=100)
        self.assertEqual(notify.main(["needs", "Which branch?"]), 0)
        self.assertEqual(len(self.posts), 1)
        self.assertTrue(json.loads(config.card_path("seat").read_text())["sent"])

    def test_episode_with_client_input_is_carded_once_he_has_left_it_a_minute(self):
        notify.record("seat", "needs", "Which branch?", time=100)
        with patch.object(orch, "tmux_out", return_value=(0, "150")):
            self.transition("seat", self.answer("needs you", 100), now=200)
            self.assertEqual(self.posts, [])
            self.transition("seat", self.answer("needs you", 100), now=210)
        self.assertNotIn("closed", json.loads(config.card_path("seat").read_text()))
        self.assertEqual(self.posts[0]["content"], "🙋 Needs you · seat")

    def test_legacy_seat_never_cards(self):
        seats = [{"name": "my-editor", "legacy": True}]
        with patch.object(orch, "listing", return_value=seats), \
                patch.object(notify, "terminal_notice") as toast, \
                patch.object(watch, "session_state", side_effect=[
                    self.answer("needs you", 100), self.answer("done", 100, "Finished"),
                    self.answer("needs you", 100), self.answer("done", 100, "Finished")]):
            notify.tick_cards()
            notify.tick_cards()
        self.assertEqual(self.posts, [])
        self.assertFalse(config.card_path("my-editor").exists())
        toast.assert_not_called()

    def test_attached_asks_the_seats_own_server(self):
        sockets = []
        def fake_tmux(*argv, socket=None, **kwargs):
            sockets.append(socket)
            return (0, "")
        seat = {"name": "my-editor", "legacy": True}
        with patch.object(orch, "find", return_value=seat), \
                patch.object(orch, "tmux_out", side_effect=fake_tmux), \
                patch.object(notify, "terminal_notice"):
            self.transition("my-editor", self.answer("needs you", 100), now=200)
        self.assertEqual(sockets, [orch.seat_socket(seat)])
        self.assertEqual(len(self.posts), 1)   # an explicit command still names its subject

    def test_no_card_for_a_seat_the_owner_closed(self):
        # `x`, `ak orch stop` or a pause script: the seat is gone on purpose, and nobody
        # in it is asking the owner anything, work owed or not.  A seat that went on its own
        # owing work is still carded.
        orch.mark_owner_closed("seat")
        for name in ("seat", "crashed"):
            config.plan_path(name).write_text(OWED)
            gone = {"name": name, "exited": True}
            notify.transition(name, now=time.time(), seat=gone)
            notify.transition(name, now=time.time() + notify.CARD_WAIT, seat=gone)
        self.assertEqual([post["content"] for post in self.posts],
                         ["🙋 Needs you · crashed"])
        # ... and the menu still shows it, idle, with the number that reopens it
        found = watch.session_state("seat", session={"name": "seat", "exited": True}, number=3)
        self.assertEqual(found["word"], "idle")
        self.assertEqual(found["reason"], "session closed by the owner: reopen it from past sessions")

    def test_resolved_questions_do_not_renew_an_old_episode(self):
        for resolution in ("clear", "progress"):
            for cached in (False, True):
                with self.subTest(resolution=resolution, cached=cached):
                    config.card_path("seat").unlink(missing_ok=True)
                    config.notify_path("seat").unlink(missing_ok=True)
                    self.posts.clear()
                    clock = [300.0]
                    with patch.object(notify.time, "time", side_effect=lambda: clock[0]), \
                            patch.object(notify, "installed_at", return_value=200.0), \
                            patch.object(notify, "terminal_notice"), \
                            patch.object(orch, "tmux_out", return_value=(1, "")):
                        seat = {"name": "seat"}
                        watch.seat_write("seat", state="at_prompt", began=100.0,
                                         word="needs you", word_since=100.0)
                        notify.record("seat", "needs", "Which schema?")
                        if resolution == "clear":
                            notify.clear("seat")
                        else:
                            clock[0] = 310.0
                            notify.opened("seat", lambda: "Original output")
                            clock[0] = 320.0
                            self.assertTrue(notify.progress(
                                "seat", lambda: "Fresh owner reply", None))
                        self.assertIsNone(notify.last("seat"))
                        clock[0] = 500.0
                        current = watch.session_state("seat", now=500.0, session=seat)
                        # answered, and nothing owed: it rests, a word begun now
                        self.assertEqual((current["word"], current["since"]), ("idle", 500.0))
                        self.assertEqual(notify.transition(
                            "seat", current if cached else None, now=500.0, seat=seat), 0)
                        self.assertEqual(self.posts, [])

    def test_a_new_question_after_an_answer_keeps_its_own_beginning(self):
        for publication in ("command", "tick"):
            for activity in (280, 350):
                with self.subTest(publication=publication, activity=activity):
                    config.card_path("seat").unlink(missing_ok=True)
                    config.notify_path("seat").unlink(missing_ok=True)
                    self.posts.clear()
                    clock = [100.0]
                    with patch.object(notify.time, "time", side_effect=lambda: clock[0]), \
                            patch.object(notify, "terminal_notice"):
                        watch.seat_write("seat", word="working", word_since=50)
                        notify.record("seat", "needs", "Which API route?")
                        self.assertEqual(notify.transition("seat", now=100), 0)
                        clock[0] = 150
                        notify.answered("seat", 150)
                        watch.seat_write("seat", word="working", word_since=150)
                        publish, queued = notify.transition, []
                        clock[0] = 200
                        with patch.object(notify, "transition", side_effect=(
                                lambda *a, **kw: queued.append((a, kw)) or 0)):
                            self.assertEqual(notify.shaped(
                                "needs", "Which schema?", session="seat"), 0)
                            clock[0] = 300
                            self.assertEqual(notify.shaped(
                                "needs", "Which export format?", session="seat"), 0)

                        def tmux(*args, **kwargs):
                            if args[:1] == ("display-message",):
                                return (0, str(activity))
                            return (1, "")

                        with patch.object(orch, "tmux_out", side_effect=tmux), \
                                patch.object(notify, "installed_at", return_value=275):
                            # The older callback's clock is 200, before this question.
                            args, kwargs = queued[0]
                            self.assertEqual(publish(*args, **kwargs), 0)
                            clock[0] = 359
                            self.assertEqual(publish("seat"), 0)
                            self.assertEqual(self.posts, [])
                            clock[0] = 360
                            if publication == "command":
                                args, kwargs = queued[1]
                                self.assertEqual(publish(*args, **kwargs), 0)
                            else:
                                self.assertEqual(publish("seat"), 0)
                            # input after the question holds it only while he is there
                            self.assertEqual(len(self.posts), 1 if activity < 300 else 0)
                            clock[0] = 500
                            self.assertEqual(publish("seat"), 0)
                        self.assertEqual(len(self.posts), 1)
                        if self.posts:
                            self.assertEqual(self.posts[0]["content"], "🙋 Needs you · seat")
                        # both stand unanswered, the one asked first first
                        self.assertEqual(notify.last("seat")["text"],
                                         "Which schema? Also: Which export format?")

    def test_an_install_finds_news_only_in_what_is_not_over(self):
        now = time.time()
        self.assertEqual(notify.installed_at(), 0)          # no install stamped this home
        (config.STATE / "installed-at").write_text(f"{now - 600}\n")
        self.assertGreaterEqual(notify.installed_at(), now - 600)
        cfg = config.load()
        with patch.object(notify, "installed_at", return_value=now - 600):
            # a question standing since before the install, first read by this version: still open
            notify.record("seat", "needs", "Which branch?", time=now - 3600)
            self.transition("seat", self.answer("needs you", now - 3600), now=now)
            # ... a pane that died before it, whichever tick first reads it gone, and a
            # seat tmux lost long before it
            config.save_session(cfg, "gone", "fable", ["opus"], {"exited_since": now - 7200})
            config.save_session(cfg, "lost", "fable", ["opus"], {"seen": now - 3 * 86400})
            # A seat last seen alive shortly before the install may have gone after it: its
            # record is renewed only every few minutes, so it is still news.
            config.save_session(cfg, "vanished", "fable", ["opus"], {"seen": now - 700})
            # ... unless its record says its pane died before it, which outlives the pane
            config.save_session(cfg, "dropped", "fable", ["opus"],
                                {"seen": now - 700, "exited_since": now - 690})
            for seat in ({"name": "gone", "exited": True}, {"name": "lost", "resumable": True},
                         {"name": "vanished", "resumable": True},
                         {"name": "dropped", "resumable": True}):
                # each owes work, so only when it went decides its card
                config.plan_path(seat["name"]).write_text(OWED)
                notify.transition(seat["name"], now=now, seat=seat)
                notify.transition(seat["name"], now=now + notify.CARD_WAIT, seat=seat)
            self.assertEqual([post["content"] for post in self.posts],
                             ["🙋 Needs you · seat", "🙋 Needs you · vanished"])
            # A word that begins after the install is news as ever.
            notify.answered("seat", now)
            self.transition("seat", self.answer("working", now), now=now)
            self.transition("seat", self.answer("needs you", now), now=now + notify.CARD_WAIT)
        self.assertEqual([post["content"] for post in self.posts],
                         [f"🙋 Needs you · {name}" for name in ("seat", "vanished", "seat")])

    def test_a_card_held_back_when_an_install_lands_goes_out_once(self):
        notify.record("seat", "needs", "Which branch?", time=0)
        asked, sent = {**self.answer("needs you", 0), "question": True}, []
        # he sits in the seat until a tick after the first install, and a second lands once told
        for now, here, landed in ((42, True, 0), (223, True, 62), (402, False, 62),
                                  (582, False, 62), (762, False, 600)):
            with patch.object(notify, "installed_at", return_value=landed):
                self.transition("seat", asked, now=now, seat={"name": "seat", "attached": here})
            sent.append(len(self.posts))
        self.assertEqual(sent, [0, 0, 0, 1, 1])

    def test_a_card_the_version_before_held_back_is_judged_by_when_it_was_over(self):
        # its card says when the episode `began` and nothing of whether it is old
        now, cfg = time.time(), config.load()
        landed, seats = now - 60, {"gone": now - 7200, "just-gone": now - 30, "open": None}
        for name, went in seats.items():
            config.save_session(cfg, name, "fable", ["opus"], {"exited_since": went} if went else {})
            config.plan_path(name).write_text(OWED)
            notify._card_write(name, {"word": "needs you", "since": now - 7200,
                                      "began": now - 7200, "episode": f"ep-{name}", "sent": False})
        notify._card_write("seat", {"word": "done", "since": now - 7200, "began": now - 7200,
                                    "episode": "ep-seat", "sent": False})
        # a later install changes no verdict
        for at, installed in ((now, landed), (now + 180, now + 100)):
            with patch.object(notify, "installed_at", return_value=installed):
                for name, went in seats.items():
                    seat = {"name": name, "exited": bool(went)}
                    if went:
                        notify.transition(name, now=at, seat=seat)
                    else:
                        self.transition(name, self.answer("needs you", now - 7200), now=at, seat=seat)
                with patch.object(notify, "_completion", return_value={"created": 1, "outcomes": [["x"]]}):
                    self.transition("seat", self.answer("done", now - 7200), now=at,
                                    seat={"name": "seat"})
        self.assertEqual([post["content"] for post in self.posts],
                         ["🙋 Needs you · just-gone", "🙋 Needs you · open"])

    def test_a_queued_card_is_not_sent_late_against_the_rules(self):
        # Discord was down: the retry is the card sent late, and the rules hold for it too.
        def down(payload, files, message, receipt):
            receipt.update(status="pending", error="down")
            return 0
        with patch.object(notify, "post", side_effect=down):
            self.assertEqual(notify.main(["needs", "Which branch?"]), 0)
            installed = time.time()
            for name in ("other", "third"):
                self.assertEqual(notify.main(["needs", "Which one?", "--session", name]), 0)
            self.assertEqual(notify.main(["needs", "Which one?", "--session", "paused"]), 0)
        orch.mark_owner_closed("other")
        orch.mark_owner_closed("paused")
        logs = []
        with patch.object(notify, "installed_at", return_value=installed), \
                patch.object(notify.time, "time", return_value=installed + 3600):
            notify.retry_pending(log=logs.append)
            notify.retry_pending(log=logs.append)
        self.assertEqual([post["content"] for post in self.posts],
                         ["🙋 Needs you · third"])
        events = {event["session"]: event for event in
                  (json.loads(path.read_text()) for path in notify.outbox().glob("*.json"))}
        self.assertEqual([events[name]["status"] for name in ("seat", "other", "paused")],
                         ["disabled"] * 3)
        self.assertEqual(len(logs), 3)

    def test_notify_is_news_even_where_the_standing_episode_is_history(self):
        # `ak notify` is the visible start of its episode, however long the word it lands
        # on has stood: an explicit needs keeps working as it did.
        now = time.time()
        watch.seat_write("seat", word="needs you", reason="waiting for you",
                         word_since=now - 3600)
        with patch.object(notify, "installed_at", return_value=now - 600):
            self.transition("seat", self.answer("needs you", now - 3600), now=now,
                            seat={"name": "seat", "exited": True})
            self.assertEqual(self.posts, [])
            self.assertEqual(notify.main(["needs", "Which branch?"]), 0)
            # ... and on a seat with no episode yet
            watch.seat_write("fresh", word="needs you", word_since=now - 3600)
            self.assertEqual(notify.main(["needs", "Which one?", "--session", "fresh"]), 0)
        self.assertEqual([post["content"] for post in self.posts],
                         ["🙋 Needs you · seat", "🙋 Needs you · fresh"])

if __name__ == "__main__":
    unittest.main()
