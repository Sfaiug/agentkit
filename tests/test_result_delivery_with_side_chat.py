"""A line ak sends a Codex seat is queued once on its main conversation, and no key goes to that seat."""
import fcntl
import json
import os
import socket
import unittest
from unittest.mock import patch

from fixtures.sandbox import REPO
from fixtures.seats import SEAT, Seats
from test_codex_main_result import MainResult, frame, unframe
from test_seat_error_record import codex_event, failed
from agentkit import config, handback, job as jobs, looker, notify, orch, record, watch
from agentkit.harness import codex

WAIT = {"kind": "pr", "on": "https://github.com/acme/api/pull/12", "at": 9900, "over": "PR #12 merged"}
QUIET = lambda *_args, **_kw: None


class SideChat(MainResult):
    def setUp(self):
        super().setUp()
        self.queued, self.turns, self.pane = [], [], (REPO / "tests/fixtures/codex-draft-pane.txt").read_text()
        self.status, self.lost, self.starts, self.after_read = "idle", False, True, QUIET
        self.overloaded, self.escaped, self.standing, self.cursor, self.after_list = False, False, [], None, QUIET
        self.goal, self.whole = "usageLimited", 0       # seconds a turn takes to read whole
        self.loaded = {}        # beside main: each thread's source, or the error its server answers of it
        self.seats, self.paths = [{"name": "acme", "created": 9000}], {"main": self.path}
        codex.time.time = watch.time.time
        os.utime(self.receipt, (9000, 9000))
        for owner, name, fake in (
                (watch.time, "monotonic", lambda: self.now),
                (watch.time, "sleep", lambda seconds: setattr(self, "now", self.now + seconds)),
                (orch, "sessions", lambda: [dict(seat) for seat in self.seats]),
                (watch, "pane_text", lambda *_a: self.pane)):
            self.enterContext(patch.object(owner, name, side_effect=fake))
        tmux = self.enterContext(patch.object(orch, "tmux_out", return_value=(0, "%7\t42")))
        self.addCleanup(lambda: self.assertNotIn("send-keys", [call.args[0] for call in tmux.call_args_list]))
        self.enterContext(patch.object(codex, "socket", AF_UNIX=socket.AF_UNIX, socket=self.connect))
        self.enterContext(patch.dict(os.environ, AK_RUN_ROLE="orchestrator"))    # a worker's tells nobody

    def connect(self, _family):
        own = []        # what it said and got: one asked meanwhile, for a look, has its own

        def sendall(data):
            self.sent, self.chunks, self.peer = own[:] or own.extend([self.sent, self.chunks, self.peer]) or own
            send(data)
            if not data.startswith(b"GET ") and (result := self.answer(**unframe(self.sent[-1]))):
                self.chunks.append(frame({"id": unframe(self.sent[-1])["id"], "result": result}))
        sock, codex.socket.socket = self.serve(self.listener), self.connect     # `serve` gives out one
        send, sock.sendall = sock.sendall, sendall
        return sock

    def answer(self, method, params=None, **_request):
        if method == "thread/loaded/list":
            return {"data": ["main", *self.loaded]}
        if method == "thread/read" and params["threadId"] in self.loaded:
            if isinstance(source := self.loaded[params["threadId"]], str):
                return {"thread": {"threadSource": source}}
            return self.chunks.append(frame({"id": unframe(self.sent[-1])["id"], "error": {"code": source, "message": ""}}))
        if method == "thread/read":
            self.after_read()
            return {"thread": {"id": params["threadId"], "ephemeral": False, "status": {"type": self.status},
                               "path": str(self.paths[params["threadId"]]), "updatedAt": 10000}}
        if method == "thread/queue/list":
            self.after_list()
            return {"data": self.standing, "nextCursor": self.cursor}
        if method == "thread/turns/list":
            self.now += self.whole if "itemsView" in params else 0
            return {"data": self.turns if self.starts else [], "nextCursor": None}
        if method.startswith("thread/goal/"):
            return {"goal": None if self.goal is None else {"status": self.goal}}
        if method == "thread/queue/add" and self.overloaded:
            error = {"code": -32001, "message": "Server overloaded; retry later."}
            return self.chunks.append(frame({"id": unframe(self.sent[-1])["id"], "error": error}))
        if method == "thread/queue/add":
            self.queued.append(params["threadId"])
            self.standing.append({"id": "queued", **params})
        if method == "thread/queue/start" or method == "thread/queue/add" and not self.escaped:
            begun = self.standing.pop()
            self.turns.append({"id": str(len(self.turns)), "startedAt": 10000, "items": [{
                "type": "userMessage", "clientId": begun["clientUserMessageId"], "content": begun["input"]}]})
        if method.startswith("thread/queue/"):
            return None if self.lost else {"queuedSubmission": {"id": "queued", **params}}

    # Each caller: its pass, the mark it keeps and whether its seat was told.
    def run_ending(self):
        directory = self.ended("20260101-0900-api", "acme")
        state = lambda: record.read_state(directory)
        return (lambda: handback.announce(state(), directory, QUIET, self.cfg),
                lambda: state().get("handback_typed"), lambda: "handed_back" in state())

    def interruption(self):
        directory = self.ended("20260101-0900-db", "acme", state="interrupted", finished_at=None, interrupted_at=9990)
        state = lambda: record.read_state(directory)
        return (lambda: handback.notify_recovery(directory, state()), lambda: state().get("handback_typed"),
                lambda: "recovery_notified" in state())

    def job_result(self):
        (directory := config.JOBS / "job-acme").mkdir(parents=True)
        jobs.save_job(directory, {"job_id": "job-acme", "seat": "acme", "tasks": [], "opts": {}, "pid": 1,
                                  "finished_at": 9990,      # longer than a composer shows whole
                                  "handback_pending": f"job job-acme: 1 failed:{' slow' * 200}. Result: /x"})
        of = lambda key: jobs.read_job(directory).get(key)
        return lambda: jobs.deliver_job_handbacks(QUIET), lambda: of("handback_typed"), lambda: not of("handback_pending")

    def wait_end(self, **marks):
        watch.seat_write("acme", wait=WAIT | marks)
        wait = lambda: watch.seat_read("acme")["wait"]
        return lambda: watch.wait_over(self.cfg, QUIET), lambda: wait().get("typed"), lambda: "told" in wait()

    def owed(self, **marks):
        watch.seat_write("acme", owed_lines=[{"id": "1", "line": "continue the API", **marks}])
        lines = lambda: watch.seat_read("acme").get("owed_lines")
        return lambda: watch.tell_owed("acme", QUIET), lambda: lines()[0].get("typed"), lambda: not lines()

    def parked(self, run="20260101-0900-ui"):
        directory = self.ended(run, "acme", state="running", finished_at=None, stalls=[{"step": "review"}] * 2)
        self.enterContext(patch.object(watch, "stall_clock", return_value=1))    # its first pass parks it
        state = lambda: record.read_state(directory)
        return (lambda: watch.recover_runs(self.cfg, log=QUIET), lambda: state().get("handback_typed"),
                lambda: bool(state().get("stalled_notified")))

    def told_once(self, send, mark, told, thread="main"):
        before = mark()
        for self.status, done in ("active", False), ("idle", True), ("idle", True):
            send()
            self.assertEqual((told(), self.queued, done or mark()), (done, [thread] * done, done or before))
        self.queued.clear()

    def test_told_once_main_is_idle(self):
        for caller in (self.run_ending, self.interruption, self.job_result, self.wait_end):
            self.told_once(*caller())

    def test_told_once_in_a_reopened_main_not_prompted_yet(self):
        self.reopened("main", self.root)
        self.pane = "Side chat\n\n› Ask Codex\n  Astra high · /acme"     # no draft holds a key back
        self.told_once(*self.wait_end())
        self.test_told_once_main_is_idle()

    def test_what_arrives_after_the_idle_read_holds_the_line(self):
        pause = lambda on: lambda: config.set_seat_paused("acme", on)
        card = lambda: looker.record("acme", "PermissionRequest", "Bash", "")
        newer = lambda: watch.seat_write("acme", wait=WAIT | {"at": 9950, "over": None})
        seat = lambda **facts: lambda: watch.seat_write("acme", **facts)
        for caller, change, undo in ((self.run_ending, pause(True), pause(False)), (self.wait_end, newer, QUIET),
                                     (self.job_result, seat(closed_by_owner=True), seat(closed_by_owner=None)),
                                     (self.owed, seat(unasked={"question": "Ship it?"}), seat(unasked=None)),
                                     (self.owed, card, config.hook_facts_path("acme").unlink)):
            (send, mark, told), self.after_read = caller(), change
            send()
            self.assertEqual((self.queued, mark(), told()), ([], None, False))
            undo()

    def test_a_line_its_owner_s_escape_leaves_standing_begins_once_where_it_may(self):
        self.escaped, theirs = True, {"clientUserMessageId": "theirs"}
        for caller in self.run_ending, self.interruption, self.job_result, self.wait_end, self.owed:
            self.told_once(*caller())
        self.standing, (send, _mark, told) = [theirs], self.wait_end()
        send()
        self.standing.remove(theirs)
        for where, bar in (config, "paused"), (watch, "seat_closed_by_owner"), (watch, "usage_out"), (watch, "hook_may_ask"):
            with patch.object(where, bar, return_value=True):
                send()
            self.assertEqual((told(), self.standing[0]["id"], self.queued), (False, "queued", ["main"]), bar)
        stands = lambda: (send(), self.assertEqual((told(), len(self.standing), self.queued), (False, 1, ["main"])))
        self.cursor = "more"        # what else waits is on the next page
        stands()
        self.cursor, sent = None, self.standing[0]["input"]
        self.standing[0]["input"] = [{"type": "text", "text": "edited by its owner"}]
        stands()
        self.standing[0]["input"] = sent
        watch.relaunched("acme", "codex", watch.MIDTURN_LINE, 10000, launched=False)    # its line goes first
        stands()
        watch.seat_write("acme", midturn=None)
        # its owner is at the queue while the permission check runs
        meanwhile = lambda change: patch.object(watch, "usage_out", lambda _name: change())
        with meanwhile(lambda: self.standing.append(theirs)):
            send()
        self.assertEqual((told(), self.standing.pop(), len(self.standing)), (False, theirs, 1))
        with meanwhile(lambda: self.standing[0].update(input=[{"type": "text", "text": "edited by its owner"}])):
            stands()
        self.standing[0]["input"] = sent
        kept = watch.seat_read("acme")["wait"]
        newer = lambda: watch.seat_write("acme", wait=WAIT | {"at": 10000, "over": None})
        for last, change, undo in (
                (2, newer, lambda: watch.seat_write("acme", wait=kept)),    # before the permission check
                (3, newer, lambda: watch.seat_write("acme", wait=kept)),    # after it, as the last read is answered
                (3, lambda: looker.record("acme", "PermissionRequest", "Bash", ""), config.hook_facts_path("acme").unlink),
                (3, lambda: config.set_seat_paused("acme", True), lambda: config.set_seat_paused("acme", False))):
            reads = []
            self.after_list = lambda: reads.append(1) or len(reads) == last and change()
            stands()
            self.assertEqual(len(reads), last)
            self.after_list = QUIET
            undo()
        send(), send()
        self.assertEqual((told(), self.standing, self.queued), (True, [], ["main"]))

    def test_a_look_that_takes_all_its_time_leaves_a_standing_line_its_own_to_begin(self):
        self.escaped, self.whole = True, 5.1
        self.after_list = lambda: setattr(self, "now", self.now + 1.6)      # three reads begin it: 4.8 s
        for caller in self.run_ending, self.interruption, self.job_result, self.wait_end, self.owed, self.parked:
            send, _mark, told = caller()
            for standing, done in (1, False), (0, False), (0, True):    # queued, begun, seen
                send()
                self.assertEqual((len(self.standing), told(), self.queued), (standing, done, ["main"]))
            self.queued.clear()

    def test_a_parked_run_s_notice_begins_after_its_owner_s_escape_too(self):
        card, self.escaped = self.enterContext(patch.object(notify, "shaped", return_value=0)), True
        self.told_once(*self.parked())
        said = "run 20260101-0900-ui stalled three times at loop gone; parked: ak run resume 20260101-0900-ui"
        heard = [turn["items"][0]["content"][0]["text"] for turn in self.turns]
        self.assertEqual((heard, self.standing, card.call_count), ([said], [], 0))

    def test_a_parked_run_s_notice_waiting_as_its_seat_moves_is_not_told_twice(self):
        (send, _mark, _told), self.status = self.parked(), "active"
        send()
        with patch.object(orch, "seat_plugin", return_value=orch.harness_plugin("claude")), \
                patch.object(watch, "type_into", side_effect=AssertionError("told a second way")):
            send()

    def test_a_parked_run_is_told_once_as_its_seat_closes_or_moves(self):
        card = self.enterContext(patch.object(notify, "shaped", return_value=0))
        typed = self.enterContext(patch.object(watch, "type_into", return_value=True))
        news = lambda: orch.prompt_news("acme", "main", "go on").count("parked: ak run resume")
        for prompt_first, moves in (True, False), (False, False), (True, True):
            with self.subTest(prompt_first=prompt_first, moves=moves):
                (send, _mark, told), self.status, seats = self.parked(f"{prompt_first}-{moves}"), "active", self.seats
                config.update_session("acme", orchestrator="astra")
                send()
                heard = news() if prompt_first else 0
                if moves:
                    config.update_session("acme", orchestrator="opus")
                else:
                    self.seats = []
                send()
                self.seats = seats
                heard += news()
                self.assertEqual((heard + card.call_count + typed.call_count, told()), (1, True))
                card.reset_mock(), typed.reset_mock()

    def test_a_parked_run_s_seat_renamed_as_it_is_found_hears_it_once(self):
        card, watching = self.enterContext(patch.object(notify, "shaped", return_value=0)), orch.watching
        (send, _mark, told), self.escaped = self.parked(), True

        def renamed(name):
            alive = watching(name)
            config.rename_session("acme", "beta")
            self.seats[0]["name"] = "beta"
            return alive
        with patch.object(orch, "watching", renamed):
            send()
        send(), send()
        self.assertEqual((card.call_count, len(self.turns), told()), (0, 1, True))

    def test_a_parked_run_waits_while_its_record_or_its_seat_s_cannot_be_read(self):
        card = self.enterContext(patch.object(notify, "shaped", return_value=0))
        page = self.enterContext(patch.object(notify, "page", return_value=0))
        load, tell, seats = config._load_json, watch.tell_parked, self.seats
        broken = OSError(5, "I/O error")

        def no_seat(path, *args, **kw):
            if path == config.session_path("acme"):
                raise broken
            return load(path, *args, **kw)

        def no_run(*args):
            with patch.object(record, "_state", side_effect=broken):
                return tell(*args)
        for run, owner, name, fake in ("seat", config, "_load_json", no_seat), ("run", watch, "tell_parked", no_run):
            with self.subTest(run=run):
                (send, _mark, told), self.status = self.parked(run), "active"
                send()
                self.seats = [] if run == "run" else seats
                with patch.object(owner, name, fake):
                    send()
                self.assertEqual((told(), card.call_count, page.call_count), (False, 0, 0))
                self.seats = seats
                self.assertEqual(orch.prompt_news("acme", "main", "go on").count("parked: ak run resume"), 1)
                send()
                self.assertEqual((told(), card.call_count, page.call_count), (True, 0, 0))

    def test_a_parked_run_is_handed_back_in_the_world_that_holds_its_seat(self):
        (send, _mark, told), seen = self.parked(), []
        away, hand = (lambda: orch.SOCKET_ENV in os.environ), handback.hand_back
        with patch.dict(os.environ, {orch.SOCKET_ENV: "suite"}), \
                patch.object(orch, "sessions", lambda: [] if away() else self.seats), \
                patch.object(handback, "hand_back", lambda *args: seen.append(away()) or hand(*args)):
            send()
        self.assertEqual((seen, told()), ([False], True))

    def test_a_parked_run_s_line_queued_as_its_seat_closes_makes_no_card(self):
        card, self.escaped, self.whole = self.enterContext(patch.object(notify, "shaped", return_value=0)), True, 5.1
        self.after_list = lambda: setattr(self, "now", self.now + 1.6)      # it stands for now
        send, mark, told = self.parked()
        send()
        self.assertTrue(mark())
        self.seats, seats = [], self.seats
        with patch.object(watch, "offer_arrived", return_value=None):
            send()
        self.assertEqual((told(), card.call_count), (False, 0))
        self.seats = seats
        send(), send()
        self.assertEqual((told(), len(self.turns), self.queued, card.call_count), (True, 1, ["main"], 0))

    def test_a_parked_run_s_seat_moving_here_as_its_pane_is_found_hears_it_once(self):
        card, pane = self.enterContext(patch.object(notify, "shaped", return_value=0)), orch.harness_pane

        def moved(name, server):
            config.update_session(name, orchestrator="astra")
            return pane(name, server)
        for status in "active", "idle":
            (send, _mark, told), self.status, self.escaped = self.parked(status), status, status == "idle"
            self.turns.clear()
            config.update_session("acme", orchestrator="opus")
            with patch.object(orch, "harness_pane", moved):
                send()
            self.status = "idle"
            send(), send()
            self.assertEqual((card.call_count, self.standing, len(self.turns), told()), (0, [], 1, True))

    def test_no_key_goes_to_a_seat_whose_server_opens_as_a_line_is_typed(self):
        self.pane = (REPO / "tests/fixtures/codex-prompt-pane.txt").read_text()
        opens = lambda *_a, **_kw: bool(self.connection.write_text(json.dumps(
            {"socket": self.sock, "launch": codex.read(config.session_record("acme"))["launch"]})))
        for caller in self.run_ending, self.interruption, self.job_result, self.wait_end, self.owed, self.parked:
            (send, mark, told), _receipt = caller(), codex.prepare("acme", self.root, "main")
            with patch.object(watch, "takes_line", opens):
                send()
            self.assertEqual((mark(), self.queued), (None, []))
            self.told_once(send, mark, told)

    def test_ak_s_editor_opens_on_no_draft_once_the_seat_s_server_is_up(self):
        (send, mark, told), _receipt = self.parked(), codex.prepare("acme", self.root, "main")
        (tty := self.root / "tty").touch(), os.utime(tty, (9000, 9000))

        def editor(*_a):
            self.connection.write_text(json.dumps(
                {"socket": self.sock, "launch": codex.read(config.session_record("acme"))["launch"]}))
            return dict(id="%7", keys=["C-g"], tty=tty, harness="codex")
        with patch.object(watch, "seat_editor", editor):
            send()      # `setUp` refuses any key
        self.assertEqual((mark(), self.queued), (None, []))
        self.told_once(send, mark, told)

    def test_a_lost_reply_is_only_looked_for(self):
        url, self.lost = "https://github.com/other/api/pull/3", True
        directory = self.ended("20260101-0900-api", "acme", pr=url, foreign=True)
        for self.starts, decision, told, sent in ((False, "changes", False, 1), (True, "changes", True, 1),
                                                  (False, "closed", False, 2), (False, "opened", False, 2),
                                                  (True, "opened", True, 3)):   # the turn seen is another line's
            self.assertIs(watch.say(False, QUIET, f"PR #3: {decision}", url, "acme"), told)
            mark = record.read_state(directory).get("decision_typed")
            self.assertEqual((len(self.queued), mark and (mark["seat"], mark["conversation"], mark["text"])),
                             (sent, None if told else (9000, "main", mark["line"])))

    def test_a_line_its_server_refused_goes_at_the_next_try(self):
        for self.overloaded in True, False:
            self.assertIs(bool(watch.type_into(self.seats[0], "continue the API", QUIET)), not self.overloaded)
        self.assertEqual(self.queued.pop(), "main")
        for caller in self.run_ending, self.interruption, self.job_result, self.wait_end, self.owed:
            (send, mark, told), self.overloaded = caller(), True
            send()
            self.assertEqual((told(), mark(), self.queued), (False, None, []))
            self.overloaded = False
            self.told_once(send, mark, told)

    def test_a_line_main_never_got_is_sent_once_more(self):
        for caller in self.run_ending, self.interruption, self.job_result, self.wait_end, self.owed, self.parked:
            watch.time.time.return_value, self.lost, self.starts = 10000, True, False
            send, _mark, told = caller()
            for watch.time.time.return_value, sent in (10000, 1), (10300, 1), (10301, 2), (10302, 2):
                send()
                self.assertEqual((told(), len(self.queued)), (False, sent))
            self.starts = True
            for _ in range(2):
                send()
                self.assertEqual((told(), len(self.queued)), (True, 2))
            self.queued.clear()
        # Turn started before closing is confirmed on a reopened unprompted seat; failed reopen keeps mark.
        for setup, failed_reopen in ((self.owed, False), (self.wait_end, True)):
            watch.time.time.return_value, self.starts = 10000, False
            send, _mark, told = setup()
            send()
            if not failed_reopen:
                self.starts, watch.time.time.return_value = True, 10400
                os.utime(self.reopened("main", self.root), (10001, 10001))
                send()
            else:
                self.seats, dies = [], [True, False]
                def ensure(*_a, **_k):
                    r, at = self.reopened("main", self.root), watch.time.time.return_value
                    os.utime(r, (at, at))
                    if not dies.pop(0):
                        codex.capture(r, self.event | {"source": "resume"})
                        self.starts, self.seats = True, [{"name": "acme", "created": int(at)}]
                    return "resumed"
                with patch.object(orch, "ensure", ensure):
                    for watch.time.time.return_value in (10100, 10101 + watch.DEAD_BACKOFF, 10161 + watch.DEAD_BACKOFF):
                        send()
            self.assertEqual((told(), len(self.queued)), (True, 1))
            self.queued.clear()

    def test_a_side_chat_s_turn_or_draft_holds_no_go_on_line(self):
        works = (REPO / "tests/fixtures/codex-covered-pane.txt").read_text()
        config.plan_path("acme").write_text("- [ ] it parses · check: `false` · acme · written 2026-01-01 12:00\n")
        self.enterContext(patch.object(notify, "shaped", return_value=0))   # a card taken reads as told
        self.goal = None
        for sent, self.pane in enumerate((works, works.split("\n")[0] + "\n" + self.pane), 1):
            for line, account in (watch.ACCOUNT_LINE, True), (watch.ASKED_LINE, False):
                watch.relaunched("acme", "codex", line, 9950, account=account, launched=False)
                watch.continue_turns(self.cfg, QUIET, accounts=account)
                self.assertIsNone(watch.seat_read("acme").get("midturn"))
            config.record_hook_fact("acme", {"event": "Stop", "at": 9960 + sent})
            watch.live_state(self.seats[0], "codex", self.pane, self.cfg)
            watch.stop_nudge(self.seats[0], "codex", self.pane, None, [], False, QUIET)
            self.assertEqual(self.queued, ["main"] * 3 * sent)

    def test_a_side_chat_does_not_restart_the_retry_or_the_hour_before_asking(self):
        self.goal = None
        top, rest = (REPO / "tests/fixtures/codex-covered-pane.txt").read_text().split("\n", 1)
        errors = iter(("unexpected status 503", "unexpected status 502", "Could not process your request"))

        def refused(at):
            config.record_hook_fact("acme", {"event": "Stop", "at": at})
            turn = failed("codex", "other", None, f"{next(errors)}, request id: req_{at}")
            with self.path.open("a") as out:
                out.writelines(json.dumps(entry | {"timestamp": at}) + "\n" for entry in turn)

        def answering(_session):
            # It moves even between the tick's first look and its check just before sending.
            return f"{top}\n• Part {watch.pane_text.call_count} of my answer.\n\n{rest}"

        refused(9960)
        watch.pane_text.side_effect = answering
        asked = self.enterContext(patch.object(notify, "shaped", return_value=0))
        with patch.multiple(watch, follow_title=QUIET, sync_title=QUIET, seat_account=QUIET, follow_model=QUIET,
                            poll_worker_token=QUIET, _announce_health=QUIET, _health_records=lambda _: []):
            for elapsed, retries in ((0, 0), (179, 0), (180, 1), (360, 1), (3540, 2), (3600, 2), (3780, 2)):
                watch.time.time.return_value = 10000 + elapsed
                state = watch.load_state()
                before = len(self.queued)
                watch.health(self.cfg, state, False, QUIET)
                watch._write_state(state)
                self.assertEqual(self.queued, ["main"] * retries, elapsed)
                self.assertEqual(asked.call_count, int(elapsed >= 3600), elapsed)
                if retries > before:
                    refused(10000 + elapsed + 5)
        self.assertEqual(self.turns[0]["items"][0]["content"][0]["text"], "continue")
        self.assertEqual(asked.call_args.args[0], "needs")

    def test_a_stop_is_answered_once_whatever_a_side_chat_shows(self):
        covered, alone = ((REPO / f"tests/fixtures/codex-{name}-pane.txt").read_text() for name in ("covered", "prompt"))
        beside, other = (covered.split("\n")[0] + words + alone for words in ("\n", "\n• That chat's own words.\n\n"))
        config.plan_path("acme").write_text("- [ ] it parses · check: `false` · acme · written 2026-01-01 12:00\n")
        self.enterContext(patch.object(notify, "shaped", return_value=0))   # a card taken reads as told
        asked, self.answer = [], lambda method, answer=self.answer, **kw: asked.append(method) or answer(method, **kw)
        for stop, sets, lines, *panes in ((None, 1, 0, beside, alone, other),       # reopened: no hook has reported yet
                                          (9960, 2, 0, beside, alone, other), (9970, 2, 1, alone.replace("See full", "Said now"), beside)):
            stop and config.record_hook_fact("acme", {"event": "Stop", "at": stop})
            for self.pane in panes:
                live = watch.live_state(self.seats[0], "codex", self.pane, self.cfg)
                back = watch.goes_back("acme", "codex", live, self.seats[0], {})
                watch.stop_nudge(self.seats[0], "codex", self.pane, None, [], False, QUIET)
                self.assertEqual((back, asked.count("thread/goal/set"), len(self.queued)), (self.pane is panes[0], sets, lines))
                panes[0] = None
        for stop, told, now, sets, self.pane in ((9970, None, 9970, 2, beside), (9980, 9970, 9980, 2, alone),   # an older ak's
                                                 (9980, 9970, 9985, 2, beside), (9985, 9970, 9985, 3, beside)):     # mark; it moved
            config.record_hook_fact("acme", {"event": "Stop", "at": stop}), watch.seat_write("acme", stop_nudged_at=told)
            watch.live_state(self.seats[0], "codex", beside, self.cfg), config.record_hook_fact("acme", {"event": "Stop", "at": now})
            watch.stop_nudge(self.seats[0], "codex", beside, None, [], False, QUIET)
            self.assertEqual((asked.count("thread/goal/set"), len(self.queued)), (sets, lines), (stop, now))
        paused = alone.rstrip() + "   Goal paused (/goal resume)\n"
        stopped = ("budgetLimited", beside), ("paused", beside), ("paused", paused)
        for lines, (self.goal, self.pane) in enumerate(stopped, 2):
            config.record_hook_fact("acme", {"event": "Stop", "at": 9985 + lines})
            for back in True, False:
                live = watch.live_state(self.seats[0], "codex", self.pane, self.cfg)
                self.assertIs(watch.goes_back("acme", "codex", live, self.seats[0], {}), back)
                watch.stop_nudge(self.seats[0], "codex", self.pane, None, [], False, QUIET)
                self.assertEqual((asked.count("thread/goal/set"), len(self.queued)), (3, lines), self.goal)
                self.assertEqual(self.turns[-1]["items"][0]["content"][0]["text"], "continue")
        for harness, told in (("claude", None), ("codex", 0)):      # no hook to tell stops apart: other words are another stop
            self.assertFalse(watch.stop_answered(harness, {"stop_nudged": "That.", "stop_nudged_at": told}, "This.", False))

    def test_a_line_after_a_refused_turn_asks_for_that_turn_too(self):
        said = lambda: self.turns[-1]["items"][0]["content"][0]["text"]
        for kind, on, self.goal, tail in (("cyber_policy", True, "blocked", watch.REFUSED_TOO),
                                          ("cyber_policy", True, "paused", ""),     # by its owner
                                          ("cyber_policy", False, "blocked", ""),
                                          ("cyber_policy", "yes", "blocked", ""),
                                          ("server_overloaded", True, "blocked", "")):
            with self.path.open("a") as out:
                out.writelines(json.dumps(entry) + "\n" for entry in failed("codex", kind, None, "Declined."))
            self.starts = False     # looked for by the line it was, once sent
            with patch.object(config, "load", return_value=self.cfg | {"continue_safety_pause": on}):
                send, _mark, told = self.owed()
                for self.starts in (False, True):
                    send()
            self.assertEqual((told(), said(), self.queued), (True, "continue the API" + tail, ["main"]))
            self.queued.clear()

    def test_a_side_chat_keeps_its_seat_while_its_server_has_it_loaded(self):
        covered = (REPO / "tests/fixtures/codex-covered-pane.txt").read_text()
        for self.loaded in {"gone": -32600, "named": "thread_title"}, {"an agent": -32603, "side": "tui_side_chat"}:
            self.assertIs(bool(orch.side_chat_kept("acme")), "side" in self.loaded)
        self.assertEqual(orch.side_chat_kept("acme", covered), "close its side chat first, then wait a minute")
        self.path.rename(self.root / "archived.jsonl")      # no matter which chat is its own
        self.assertTrue(orch.side_chat_kept("acme"))
        self.connection.unlink()        # no server to ask
        self.assertEqual(orch.side_chat_kept("acme"), "")
        self.assertEqual(orch.side_chat_kept("acme", covered), "close its side chat first")

    def test_a_decision_typed_with_that_sentence_is_known_by_its_mark(self):
        url, keyed = "https://github.com/other/api/pull/3", []
        directory = self.ended("20260101-0900-api", "acme", pr=url, foreign=True)
        config.update_session("acme", codex_queues=None)     # its lines go in as keys
        with self.path.open("a") as out:
            out.writelines(json.dumps(entry) + "\n" for entry in failed("codex", "cyber_policy", None, "Declined."))
        typing = lambda _seat, text, *_a, typed, **_kw: (typed(), keyed.append(text))[1]
        with patch.object(config, "load", return_value=self.cfg | {"continue_safety_pause": True}), \
             patch.multiple(watch, type_checked=typing, takes_line=lambda *_a, **_k: True,
                            _past_text=lambda *_a: None, pane_unread=lambda *_a: False,
                            composer_holds=lambda *_a, **_k: "empty",    # drawn late: no Enter yet
                            _unprompted=lambda *_a: watch.time.time()):
            for _ in range(2):
                self.assertFalse(watch.say(False, QUIET, "PR #3: changes", url, "acme"))
        self.assertEqual([line.endswith(watch.REFUSED_TOO) for line in keyed], [True])
        self.assertEqual(record.read_state(directory)["decision_typed"]["line"], keyed[0])

    def test_unsent_takes_back_the_mark_that_replaced_an_earlier_launch_s(self):
        send, mark, told = self.wait_end(typed={"line": watch.wake_line(WAIT["over"]), "seat": 9000, "pid": 41})
        keep = watch.wait_mark
        with patch.object(watch, "wait_mark", lambda *args, **marks: (self.peer.close(), keep(*args, **marks))[1]):
            send()
        self.assertEqual((mark(), self.queued), (None, []))
        self.told_once(send, mark, told)

    def test_a_mark_of_another_conversation_is_offered_again(self):
        left = {"line": "continue the API", "text": "continue the API", "seat": 9000, "at": 9950,
                "harness": "codex", "conversation": "left", "message_id": "1"}
        send, mark, told = self.owed(typed=left)
        finish = lambda: handback.finish_typed("acme", left, QUIET)
        for unsure in codex._locked_receipt(self.receipt), patch.object(watch, "seat_model", return_value=(None, None)):
            with unsure:
                send()
                self.assertEqual((finish(), mark(), self.queued), (False, left, []))
        self.assertEqual((finish(), self.queued), (True, []))       # nothing there to finish
        for damage in ({"message_id": None}, {"harness": "codex" * 60}, {"at": "torn"}):
            self.assertIsNone(watch.offer_arrived("acme", left | damage, self.cfg))
        self.told_once(send, mark, told)
        mark_main = left | {"conversation": "main", "at": 8950}
        os.utime(codex.prepare("acme", self.root, "main"), (9000, 9000))    # server not up yet
        self.assertFalse(handback.finish_typed("acme", mark_main, QUIET))
        receipt, watch.time.time.return_value = self.reopened("main", self.root), 10301
        for launched, sent in (10001, False), (10000, True):      # live reopened server, unprompted
            os.utime(receipt, (launched, launched))
            self.assertIs(handback.finish_typed("acme", mark_main, QUIET), sent)

    def goes_on_in(self, thread, cwd=None, edit=""):    # `/new`, or `/resume` back
        day, cwd = self.path.parent / "2026/12/17", str(cwd or self.root)
        day.mkdir(parents=True, exist_ok=True)
        path = (self.path if thread == "main" else
                day / f"rollout-2026-12-17T17-1{len(edit)}-00-{thread}{edit}.jsonl")
        header = json.loads(self.path.read_text().splitlines()[0])
        header["payload"] |= {"id": thread, "cwd": cwd}
        path.write_text(json.dumps(header) + "\n")
        os.utime(path, (10 + len(edit),) * 2)
        self.paths[thread] = path
        event = self.event | {"session_id": thread, "cwd": cwd, "transcript_path": str(path)}
        codex.capture(codex.path_for(config.session_record("acme")), event)
        with patch.object(orch, "owns_hook", return_value=True):
            codex.follow("acme", event, 1)
        return thread

    def reopened(self, thread, cwd):
        launch = codex.prepare("acme", cwd, thread)
        self.connection.write_text(json.dumps({"socket": self.sock, "launch": codex.read(
            config.session_record("acme"))["launch"]}))
        return launch

    def test_a_line_goes_to_the_conversation_the_seat_is_in(self):
        elsewhere = self.root / "elsewhere"
        self.told_once(*self.run_ending(), self.goes_on_in("next"))
        self.told_once(*self.job_result(), self.goes_on_in("main"))
        launch = self.reopened("main", elsewhere)
        codex.capture(launch, self.event | {"source": "resume", "cwd": str(elsewhere)})
        self.told_once(*self.wait_end())
        self.told_once(*self.interruption(), self.goes_on_in("after", elsewhere))

    def test_a_line_goes_to_one_opened_before_any_prompt_after_a_reopening_elsewhere(self):
        self.reopened("main", self.root / "elsewhere")
        self.told_once(*self.run_ending(), self.goes_on_in("next", self.root / "elsewhere"))

    def test_a_line_goes_back_to_a_conversation_its_owner_edited(self):
        self.goes_on_in("next")
        first = self.paths["next"]
        self.goes_on_in("main")
        self.told_once(*self.run_ending(), self.goes_on_in("next", edit="_edit"))   # its start names the edit
        self.assertEqual(config.session_record("acme")["transcript"], str(first.resolve()))

    def test_a_busy_seat_holds_up_no_other(self):
        self.start("beta", "beta-main")
        self.paths["beta-main"], self.seats = self.path, [*self.seats, {"name": "beta", "created": 9001}]
        flock, seat = fcntl.flock, lambda: watch.seat_lock("acme")
        never_waits = patch.object(fcntl, "flock", lambda fd, op: flock(fd, op | (op & fcntl.LOCK_EX and fcntl.LOCK_NB)))
        for call, lock in ((self.wait_end, lambda: config._record_lock(config.hook_facts_path("acme"))),
                           (self.wait_end, lambda: notify.name_lock("acme")), (self.wait_end, seat), (self.owed, seat)):
            send, mark, told = call()
            watch.seat_write("beta", wait=WAIT)
            with lock(), never_waits:
                send()
                watch.wait_over(self.cfg, QUIET)
            self.assertEqual((mark(), told(), self.queued), (None, False, ["beta-main"]))
            self.queued.clear()

    def test_a_go_on_line_reaches_main_once(self):
        self.pane, stall = (REPO / "tests/fixtures/codex-prompt-pane.txt").read_text(), {"since": 9000}
        config.plan_path("acme").write_text("- [ ] it parses · check: `false` · acme · written 2026-01-01 12:00\n")
        watch.seat_write("acme", state="at_prompt", turn_began=9000, stop_said_at=9500)
        self.enterContext(patch.object(notify, "shaped", return_value=0))   # a card taken reads as told
        with patch.multiple(watch, progress_output=lambda *_a: "Done so far.", _free=lambda *_a: True, STALL_WAIT=0,
                            stall_mark=lambda *_a, **_kw: stall.get("mark"), _same_pane=lambda _seat: True,
                            sync_title=QUIET, _announce_health=QUIET, seat_account=QUIET):
            self.told_once(lambda: watch.stop_nudge(self.seats[0], "codex", self.pane, None, [], False, QUIET),
                           QUIET, lambda: bool(watch.seat_read("acme").get("stop_nudged")))
            stall["mark"] = "at capacity"
            self.told_once(lambda: watch.health(self.cfg, {"stalls": {"acme": stall}}, False, QUIET),
                           QUIET, lambda: "nudged_at" in stall)
        self.assertTrue(watch.type_into(self.seats[0], "/goal resume", QUIET))      # its composer's command
        self.assertEqual((unframe(self.sent[-1])["method"], self.queued), ("thread/goal/set", []))

    def test_pausing_during_a_safety_server_retry_waits_for_resume(self):
        self.pane = "■ Declined.\n\n› Ask Codex\n  Astra high · /acme"
        with self.path.open("a") as out:
            out.writelines(json.dumps(entry) + "\n" for entry in failed("codex", "cyber_policy", None, "Declined."))
        cfg, original = self.cfg | {"continue_safety_pause": True}, codex.Client.call
        wire = lambda: [unframe(p).get("method") for p in getattr(self, "sent", ()) if not p.startswith(b"GET ")]
        for self.goal, expected_method in ((None, "thread/queue/add"), ("blocked", "thread/goal/set")):
            self.queued.clear()
            watch.seat_write("acme", safety_pause=None)
            paused, state = [], {"stalls": {}}

            def call(client, method, params=None, **kwargs):
                if method == "thread/goal/get" and not paused:
                    config.set_seat_paused("acme", True)
                    paused.append(True)
                return original(client, method, params, **kwargs)

            with patch.object(config, "load", return_value=cfg), patch.object(codex.Client, "call", call), \
                 patch.multiple(watch, sync_title=QUIET, _same_pane=lambda _: True, _announce_health=QUIET,
                                record_auth=QUIET, follow_model=QUIET, seat_account=QUIET):
                watch.health(cfg, state, False, QUIET)
                self.assertEqual((paused, self.queued, state["stalls"], watch.seat_read("acme").get("safety_pause")),
                                 ([True], [], {}, None))
                self.assertNotIn(expected_method, wire())
                self.sent.clear()
                watch.health(cfg, state, False, QUIET)      # still paused: no server call
                self.assertEqual(wire(), [])
                config.set_seat_paused("acme", False)
                watch.health(cfg, state, False, QUIET)      # resumed: continues at once
            self.assertIn(expected_method, wire())
            self.assertEqual(self.queued, ["main"] if self.goal is None else [])
            self.assertIsNotNone(watch.seat_read("acme").get("safety_pause"))

    def test_a_safety_retry_waits_for_the_line_a_relaunch_marked(self):
        with self.path.open("a") as out:
            out.writelines(json.dumps(entry) + "\n" for entry in failed("codex", "cyber_policy", None, "Declined."))
        self.reopened("main", self.root)
        cfg = self.cfg | {"continue_safety_pause": True}
        watch.seat_write("acme", midturn={"boot": watch.boot_id(), "at": 9990, "line": watch.ASKED_LINE})
        with patch.object(config, "load", return_value=cfg):
            for self.goal, heard in (None, False), ("blocked", False), (None, True):
                if heard:
                    config.stop_path("acme").write_text(json.dumps({"turn": 10000}))    # its prompt hook's stamp
                self.assertTrue(watch.safety_continued(cfg, self.seats[0], "codex", False, QUIET))
                self.assertEqual(self.queued, ["main"] * heard)
                self.assertNotIn("thread/goal/set", [unframe(sent).get("method") for sent in self.sent
                                                     if not sent.startswith(b"GET ")])
                self.assertEqual(watch.seat_read("acme").get("safety_pause") is not None, heard)

    def test_beside_a_goal_paused_before_the_refused_turn_the_line_is_queued(self):
        cfg, answer, asked = self.cfg.copy(), self.answer, []

        def write(*entries):
            with self.path.open("a") as out:
                out.writelines(json.dumps(entry) + "\n" for entry in entries)

        def refused(*turn, change=QUIET, ask=1):
            """What is queued once `turn` ended there, `change` coming before that ask for the goal is answered."""
            def meanwhile(method, **kw):
                asked.append(method)
                if method == "thread/goal/get" and asked.count(method) == ask:
                    change()
                return answer(method, **kw)

            self.goal, cfg["continue_safety_pause"] = "paused", True
            asked.clear()
            self.queued.clear()
            watch.seat_write("acme", safety_pause=None)
            write(*turn)
            with patch.object(self, "answer", meanwhile), patch.object(config, "load", return_value=cfg):
                self.assertTrue(watch.safety_continued(cfg, self.seats[0], "codex", False, QUIET))
            self.assertNotIn("thread/goal/set", asked)
            return self.queued

        pause = codex_event("thread_goal_updated", goal={"status": "paused"})   # after its message
        *message, refusal = failed("codex", "cyber_policy", None, "Declined.")
        for change in (lambda: write(pause), lambda: write(*message), lambda: setattr(self, "goal", "budgetLimited"),
                       lambda: cfg.update(continue_safety_pause=False)):
            for ask in 1, 2:
                self.assertEqual(refused(pause, *message, refusal, change=change, ask=ask), [])
        self.assertEqual(refused(*message, pause, refusal), [])     # paused in that very turn
        self.assertEqual(refused(*message, refusal), ["main"])      # as ak's own line, refused too
        self.goes_on_in("next")
        first = self.paths["next"]
        self.goes_on_in("main")
        self.goes_on_in("next", edit="_edit")
        first.unlink()      # archived: the seat's record names it still
        self.path = self.paths["next"]
        self.assertEqual(refused(pause, *message, refusal), ["next"])


class Keyboard(Seats):
    def test_a_cleared_wait_gets_no_line_and_no_second_enter(self):
        lock, tmux, enters = notify.session_lock, self.tmux, []
        clear = lambda: watch.seat_write(SEAT, wait=None)
        cleared = lambda *args, **kw: (clear(), lock(*args, **kw))[1]
        stays = lambda *args, **kw: (enters.append(clear()), (0, ""))[1] if args[-1] == "Enter" else tmux(*args, **kw)
        for owner, name, fake, sent in ((notify, "session_lock", cleared, 0), (orch, "tmux_out", stays, 1)):
            self.wait_line()
            with patch.object(owner, name, fake):
                self.tick()
            self.assertEqual((len(self.typed), len(enters)), (sent, sent))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(case(n) for case in (SideChat, Keyboard) for n in vars(case) if n.startswith("test_"))


if __name__ == "__main__":
    unittest.main()
