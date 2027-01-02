"""Session-state transition cards: one latch, one episode, one delivery."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentkit import config, look, menu, notify, orch, record, transitions, watch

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
            # ... and after its own minute where ak has the seat's record, though it went before the install
            config.save_session(config.load(), "gone", "fable", ["opus"], {"exited_since": now - 7200})
            config.plan_path("gone").write_text(OWED)
            gone = {"name": "gone", "exited": True}
            notify.transition("gone", now=now - 300, seat=gone)
            self.assertEqual(notify.main(["needs", "Which one?", "--session", "gone"]), 0)
            self.assertEqual(len(self.posts), 2)
            for _ in range(2):
                notify.transition("gone", now=time.time() + notify.CARD_WAIT, seat=gone)
        self.assertEqual([post["content"] for post in self.posts],
                         ["🙋 Needs you · seat", "🙋 Needs you · fresh", "🙋 Needs you · gone"])

    def run_file(self, name, seat, *, field="launched_session", at=0, **state):
        """A run's record, ended `at` seconds after the ones a test starts from."""
        ended = self.began + at
        (config.RUNS / name).mkdir(exist_ok=True)
        (config.RUNS / name / "run.json").write_text(json.dumps({
            "run_id": name, field: seat, "title": name, "state": "exhausted",
            "repo": str(self.root / "acme"), "task": str(self.root / f"{name}.md"),
            "started_at": ended - 1, "finished_at": ended, **state}))

    def tick_decision(self, seat, read):
        """What the tick's card pass decides for that seat, its runs read by `read`: the word, the
        reason, and each run of its own with what replaced it."""
        config.card_path(seat).unlink(missing_ok=True)
        found, state = [], watch.session_state

        def decide(name, **facts):
            answer = state(name, **facts)
            index = transitions.supersession_index(facts["records"])
            found.append((answer["word"], answer["reason"], [
                (run_dir.name, transitions.superseded_by(run, index=index),
                 transitions.superseded_by(run, index=index, merged_only=True))
                for run_dir, run in watch.own_runs(name, facts["records"])]))
            return answer
        with patch.object(watch, "session_state", side_effect=decide), \
                patch.object(menu, "run_records", side_effect=read):
            self.assertEqual(notify.transition(seat, now=self.began + 100, seat={"name": seat}), 0)
        self.assertEqual(json.loads(config.card_path(seat).read_text())["word"], found[0][0])
        return found[0]

    def decided(self, seat="seat"):
        """(its word, its runs with what replaced each, the runs whose paths were checked), the
        same decision a read of every run comes to."""
        read = menu.run_records
        with patch.object(menu, "smoke_run", wraps=menu.smoke_run) as checked:
            word, reason, runs = self.tick_decision(seat, read)
        self.assertEqual(self.tick_decision(seat, lambda **_kw: read()), (word, reason, runs))
        return word, runs, [call.args[0]["run_id"] for call in checked.call_args_list]

    def test_a_tick_checks_the_paths_of_only_the_runs_that_decide_for_its_seat(self):
        self.began = time.time() - 200
        config.session_path("old").write_text(json.dumps({"renamed": "seat"}))
        self.run_file("fix-api", "old", field="session", branch="ak/fix-api")
        self.run_file("unrelated", "other", at=9, merged=True)
        (config.RUNS / "torn").mkdir()
        (config.RUNS / "torn" / "run.json").write_text("{")
        self.run_file("odd", 7, at=9, title=["fix-api"], repo=3, **{"from": {}})
        with patch.object(menu, "_RUN_RECORDS", None):
            self.tick_decision("seat", menu.run_records)
            self.assertIsNone(menu._RUN_RECORDS)      # no screen's census opened for a card
        self.assertEqual(self.decided(), ("needs you", [("fix-api", None, None)], ["fix-api"]))
        self.assertEqual(self.decided("other")[2], ["unrelated"])

        # another seat's relaunch from its branch, in another repository, then in its own
        self.run_file("again", "other", at=5, repo=str(self.root / "else"),
                      **{"from": "ak/fix-api"})
        self.assertEqual(self.decided(), ("needs you", [("fix-api", None, None)],
                                          ["again", "fix-api"]))
        self.run_file("again", "other", at=5, **{"from": "ak/fix-api"})
        self.assertEqual(self.decided()[1], [("fix-api", "again", None)])
        self.run_file("again", "other", at=5, merged=True, **{"from": "ak/fix-api"})
        self.assertEqual(self.decided()[1], [("fix-api", "again", "again")])
        (config.RUNS / "again" / "run.json").unlink()

        # another seat's merge of its title; one nobody attends to or the suite's replaces nothing
        for extra, by in (({}, "twin"), ({"unattended": True}, None),
                          ({"task": str(config.TMP / "smoke-1" / "acme")}, None)):
            with self.subTest(extra):
                self.run_file("twin", "other", at=6, title="fix-api", merged=True, **extra)
                self.assertEqual(self.decided()[:2], ("needs you" if by is None else "idle",
                                                      [("fix-api", by, by)]))

    def test_a_seat_later_in_a_tick_decides_on_what_its_runs_are_by_then(self):
        self.began = time.time() - 200
        link, smoke = self.root / "link", config.TMP / "smoke-1"
        smoke.mkdir()
        link.symlink_to(self.root)
        for seat in ("first", "second"):
            self.run_file(f"{seat}-run", seat, title="fix-api")
        self.run_file("twin", "other", at=5, title="fix-api", merged=True, task=str(link))
        self.assertEqual(self.decided("first")[1], [("first-run", "twin", "twin")])
        link.unlink()
        link.symlink_to(smoke)
        self.assertEqual(self.decided("second")[1], [("second-run", None, None)])
        link.unlink()
        link.symlink_to(self.root)
        self.assertEqual(self.decided("first")[1], [("first-run", "twin", "twin")])
        self.run_file("twin", "other", at=5, title="fix-api", state="fail", task=str(link))
        self.assertEqual(self.decided("second")[1], [("second-run", None, None)])

    def test_a_card_builds_paths_only_for_candidates(self):
        self.began = time.time() - 200
        self.run_file("fix-api", "seat", branch="ak/fix-api")
        self.run_file("again", "other", at=5, **{"from": "ak/fix-api"})
        for i in range(25):
            self.run_file(f"other-{i:02d}", "other", at=1, merged=True)

        real = menu.run_records

        def check(candidates, total):
            built, seen, got = [], [], []

            def make_path(*args, **kwargs):
                built.append(args[0])
                return Path(*args, **kwargs)

            def read(**kw):
                with patch.object(record, "Path", side_effect=make_path), \
                        patch.object(menu, "Path", side_effect=make_path), \
                        patch.object(record, "read_state", wraps=record.read_state) as reads:
                    found = real(**kw)
                seen.extend(call.args[0] for call in reads.call_args_list)
                got.extend(found)
                return found

            decision = self.tick_decision("seat", read)
            self.assertEqual(self.tick_decision("seat", lambda **_kw: real()), decision)
            expected = [config.RUNS / name for name in candidates]
            self.assertEqual(len(seen), total)
            self.assertTrue(all(type(d) is str for d in seen))
            self.assertEqual(built, [str(path) for path in expected])
            self.assertEqual([d for d, _ in got], expected)
            self.assertTrue(all(isinstance(d, Path) for d, _ in got))
            self.assertEqual(got, [(d, s) for d, s in real() if d in expected])
            return decision

        self.assertEqual(check(["again", "fix-api"], 27)[2], [("fix-api", "again", None)])
        # A fresh change on disk appears on the next card without scanning Paths for unrelated runs.
        self.run_file("fresh", "other", at=8, title="fix-api", merged=True)
        self.assertEqual(check(["again", "fix-api", "fresh"], 28)[2],
                         [("fix-api", "fresh", "fresh")])
        with look.one_look(), patch.object(record, "run_paths", wraps=record.run_paths) as scans:
            seat_rows = menu.run_records(seat="seat")
            all_rows = record.runs()
        self.assertEqual(scans.call_count, 1)
        self.assertTrue(all(isinstance(d, Path) for d, _ in seat_rows + all_rows))
        with patch.object(record, "run_dirs", return_value=[]):
            self.assertEqual(menu.run_records(seat="seat"), [])
            self.assertEqual(self.tick_decision("seat", menu.run_records)[2], [])


if __name__ == "__main__":
    unittest.main()
