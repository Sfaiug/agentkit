"""Confirm an automatic result reached a turn on the verified main thread."""
import json
import os
import socket
import unittest
from unittest.mock import call, patch

from test_codex_client_deadline import LocalPeer, frame, unframe
from test_codex_main_target import FreshStart
from agentkit import config, harness
from agentkit.harness import codex

LINE = 'AK result for "fix-api" — done'
MESSAGE = "01a15a00-0000-7000-8000-000000000001"
ITEM = {"type": "text", "text": LINE}
USER = {"id": "item-1", "type": "userMessage", "clientId": MESSAGE, "content": [ITEM]}
OTHER = {"id": "item-0", "type": "userMessage", "clientId": "other",
         "content": [{"type": "text", "text": "owner follow-up"}]}
TURN = {"id": "turn-1", "status": "inProgress", "items": [USER]}
NEWER = {"id": "turn-2", "status": "inProgress", "items": [OTHER]}
READ = {"id": 2, "method": "thread/read", "params": {"threadId": "main", "includeTurns": False}}
LIST = {"id": 3, "method": "thread/turns/list",
        "params": {"threadId": "main", "limit": 2, "deferImages": True}}
QUEUE = {"id": 4, "method": "thread/queue/list", "params": {"threadId": "main", "limit": 100}}
WHOLE = {"id": 5, "method": "thread/turns/list", "params": LIST["params"] | {"limit": 1, "itemsView": "full"}}


def turns(data, serial=3, **extra):
    return frame({"id": serial, "result": {"data": data, **extra}})


def older(serial, cursor):
    return LIST | {"id": serial, "params": LIST["params"] | {"cursor": cursor}}


class MainReceipt(LocalPeer, FreshStart):
    def setUp(self):
        super().setUp()
        self.seen = harness.load("codex").result_seen
        codex.time.time.return_value = 100 + codex.LOST_AFTER       # no offer here is older yet

    def check(self, expected, *replies, packets=None, status="active", deadline=112, at=None,
              tick=0, whole=False, **changes):
        sock = self.serve(self.listener)
        self.now, self.tick = 100, tick
        thread = {"id": "main", "ephemeral": False, "path": str(self.path),
                  "status": {"type": status}, **changes}
        self.chunks += [frame({"id": 2, "result": {"thread": thread}}), *replies]
        self.assertIs(self.seen("acme", "main", LINE, MESSAGE, deadline=deadline, offered_at=at),
                      expected)
        self.assertEqual(sock.fileno(), -1)
        # what no summary shows is asked of the queue, then for whole: said here only where that is the point
        got = [packet for packet in map(unframe, self.sent[3:]) if whole
               or "itemsView" not in packet["params"] and packet["method"] != QUEUE["method"]]
        self.assertEqual(got, [READ, LIST] if packets is None else packets)

    def test_no_connection(self):
        with patch.object(codex, "Client", main_target=codex.Client.main_target) as connect:
            self.assertIsNone(harness.load("claude").result_seen("acme", "main", LINE, MESSAGE))
            self.assertIsNone(self.seen("acme", "side", LINE, MESSAGE))
            self.assertIsNone(self.seen("acme", "main", LINE, MESSAGE, deadline=100))
            for line, message_id in (("", MESSAGE), ("   ", MESSAGE), (None, MESSAGE),
                                     (LINE, ""), (LINE, "   "), (LINE, None), (LINE, 1)):
                self.assertIsNone(self.seen("acme", "main", line, message_id))
            connect.assert_not_called()

    def test_positive_active_and_idle(self):
        with patch.object(codex.Client, "main_target", wraps=codex.Client.main_target) as observe:
            self.check(True, turns([TURN]), status="active")
        self.assertEqual(observe.call_args_list, [call("acme", "main", deadline=112)] * 4)
        idle_turn = {"id": "turn-1", "status": "completed", "items": [
            USER | {"content": [ITEM | {"text_elements": []}]},
            {"id": "item-2", "type": "agentMessage", "text": "Handled."}]}
        notice = frame({"method": "turn/started",
                        "params": {"threadId": "main", "turn": {"id": "turn-2"}}})
        self.check(True, notice, turns([idle_turn], nextCursor="older"), status="idle")
        for order, deadline in (([TURN, NEWER], 112), ([NEWER, TURN], None)):
            self.check(True, turns(order, nextCursor="older"), status="active", deadline=deadline)

    def test_behind_its_owner_s_message(self):
        """A turn's summary has its first message alone, the owner's where the line went in after.
        No turn is read whole unless the queue says that it does not hold the line."""
        joined = {"id": "turn-3", "items": [OTHER, USER], "startedAt": 100}
        other, held = ({"data": [{"clientUserMessageId": name}]} for name in ("other", MESSAGE))
        for reply, items, seen in (({"result": other}, [OTHER, USER], True), ({"result": other}, [OTHER], None),
                                   ({"result": held}, [OTHER, USER], None),
                                   ({"result": other | {"nextCursor": "more"}}, [OTHER, USER], None),
                                   ({"error": {"code": -32001, "message": "Server overloaded"}}, [OTHER, USER], None)):
            self.check(seen, turns([joined | {"items": [OTHER]}, NEWER]), frame({"id": 4, **reply}),
                       turns([joined | {"items": items}], 5), whole=True, at=100.5,
                       packets=[READ, LIST, QUEUE] + [WHOLE] * (reply == {"result": other}))

    def test_earlier_turn(self):
        """Offered at `at`, the result's turn started in that whole second or later: older pages
        are read only while every turn on the page did too, each cursor once, in the deadline."""
        def started(*seconds, items=(OTHER,)):
            return [{"id": f"turn-{at}", "items": list(items), "startedAt": at} for at in seconds]

        newer = turns(started(107, 106), nextCursor="older")
        result = started(105, items=[USER])     # queued behind the owner's running turn
        self.check(True, newer, turns(result + started(90), 4), at=100.5,
                   packets=[READ, LIST, older(4, "older")])
        self.check(True, turns(started(106, 104), nextCursor="older"),
                   turns(started(104, items=[USER]), 4), at=104.9,
                   packets=[READ, LIST, older(4, "older")])
        self.check(True, newer, turns(started(105, 104), 4, nextCursor="oldest"),
                   turns(result, 5), at=100.5,
                   packets=[READ, LIST, older(4, "older"), older(5, "oldest")])
        self.check(True, turns(result + started(99), nextCursor="older"), at=100.5)
        # a turn from before the offer's second ends the reading: the result would be newer
        self.check(None, turns(started(107, 99), nextCursor="older"), at=100.5)
        for at, deadline in ((None, 112), (100.5, None), (100.5, float("inf")), (True, 112),
                             ("100", 112), (float("nan"), 112), (float("-inf"), 112),
                             (10 ** 309, 112), (-(10 ** 309), 112), (0, 112), (-100.5, 112)):
            with self.subTest(at=at, deadline=deadline):
                self.check(None, newer, at=at, deadline=deadline)
        for page in (turns(started(107, 106)), turns(started(107, 106), nextCursor=None),
                     turns(started(107, 106), nextCursor=""),
                     turns(started(107, 106), nextCursor=1), turns([], nextCursor="older")):
            with self.subTest(page=page):
                self.check(None, page, at=100.5)
        for turn in [None, NEWER, {"items": [OTHER], "startedAt": 106},
                     *({"id": name, "items": [OTHER], "startedAt": 106}
                       for name in (None, "", "  ", "turn-107")),
                     *(NEWER | {"startedAt": value} for value in (None, 106.0, "106", True))]:
            with self.subTest(turn=turn):
                self.check(None, turns(started(107) + [turn], nextCursor="older"), at=100.5)
        miss = [USER | {"clientId": "other"}, USER | {"content": [ITEM | {"text": "done"}]}]
        for item in miss:
            with self.subTest(item=item):
                self.check(None, newer, turns(started(105, items=[item]), 4), at=100.5,
                           packets=[READ, LIST, older(4, "older")])
        # never the same cursor or turn twice
        for again in (turns(started(105, 104), 4, nextCursor="older"),
                      turns(started(107, 106), 4, nextCursor="oldest")):
            self.check(None, newer, again, at=100.5, packets=[READ, LIST, older(4, "older")])
        # a caller without a hint reaches a hook that knows none
        with patch.object(codex, "read_result_seen", lambda *args, deadline=None: True):
            for hint in ({}, {"offered_at": None}):
                self.assertIs(self.seen("acme", "main", LINE, MESSAGE, deadline=112, **hint), True)
        # the second page shares the read's one deadline
        for deadline, expected in ((114, True), (113, None)):
            self.check(expected, newer, turns(result, 4), at=100.5, deadline=deadline, tick=1,
                       packets=[READ, LIST, older(4, "older")])

    def _look_never(self, expected, *queued, moved=100, page=None, whole=None, then=(), full=None, **extra):
        """`whole` is the last turn read whole, `then` the steps after it, `full` the last reply's bytes."""
        data = {"data": [{"id": "turn-99", "items": [OTHER], "startedAt": 99}] if page is None else page}
        queue = {"data": [{"id": f"queued-{name}", "clientUserMessageId": name} for name in queued], **extra}
        steps = [(LIST, data), (QUEUE, queue), (READ, {"thread": {"id": "main", "updatedAt": moved}}),
                 *[(LIST, data)] * (moved == 100), (WHOLE, whole or data), *then]
        replies = [frame({"id": serial, "result": result}) for serial, (_, result) in enumerate(steps, 3)]
        asked = [request | {"id": serial} for serial, (request, _) in enumerate(steps, 3)]
        # the later replies stand ready, asked for or not
        last = 1 if expected else 2 if MESSAGE in queued or extra.get("nextCursor") else None
        self.check(expected, *replies[:-1], full or replies[-1], at=100.5, status="idle", whole=True,
                   packets=[READ, *asked[:last]])

    def test_never_arrived(self):
        """Offered longer than LOST_AFTER ago, in no queue and no turn since, and its launch and
        conversation as long still: False, after which alone it is offered again."""
        codex.time.time.return_value += 1
        os.utime(codex.path_for(config.session_record("acme")), (100, 100))
        before = [{"id": "turn-99", "items": [OTHER], "startedAt": 99}]
        too_large = b"\x81\x7f" + (17 << 20).to_bytes(8, "big")      # a frame no look reads
        closed, refused = b"\x88\x00", frame({"id": 7, "error": {"message": "failed to load rollout"}})
        # one begun since the offer may have the line behind its owner's message, one from before has not
        since = {"id": "turn-100", "items": [OTHER], "startedAt": 100}
        beyond = dict(page=[since, *before], whole={"data": [since], "nextCursor": "older"}, full=too_large,
                      then=[(WHOLE | {"params": WHOLE["params"] | {"cursor": "older"}}, None)])
        for exp, queued, kw in ((None, (), dict(page=[since, *before], full=too_large)), (False, (), beyond),
                                (False, (), dict(nextCursor=None)), (False, ("other",), dict(page=[])),
                                (False, (), dict(full=too_large)), (None, (MESSAGE,), dict(full=too_large)),
                                (None, (), dict(full=closed)), (None, (), dict(full=refused)),
                                (True, (), dict(page=[TURN | {"startedAt": 101}])),
                                (None, ("other", MESSAGE), {}), (None, (), dict(nextCursor="more")),
                                *( (None, (), dict(moved=m)) for m in (101, 0, None) ),
                                *( (None, (), dict(page=p)) for p in ([None], [before[0], None]) )):
            self._look_never(exp, *queued, **kw)
        os.utime(codex.path_for(config.session_record("acme")), (101, 101))
        self.check(None, turns(before, 3), at=100.5, status="idle")

    def test_never_arrived_on_a_seat_reopened_there(self):
        """A seat reopened on its conversation and unprompted still has its live server asked."""
        receipt = codex.prepare("acme", self.root, "main")
        os.utime(receipt, (100, 100))
        codex.time.time.return_value = 401
        look = lambda there: self.seen("acme", there, LINE, MESSAGE, deadline=112, offered_at=100.5)
        self.assertIsNone(look("main"))                             # server not up yet: never False
        self.connection.write_text(json.dumps({"socket": self.sock, "launch": json.loads(receipt.read_text())["launch"]}))
        self._look_never(True, page=[TURN | {"startedAt": 101}])    # already a turn before reopen
        self._look_never(False, nextCursor=None)
        for launched, now in (100, 400), (101, 401):
            os.utime(receipt, (launched, launched))
            codex.time.time.return_value = now
            self.check(None, turns([{"id": "turn-99", "items": [OTHER], "startedAt": 99}], 3), at=100.5, status="idle")
        self.assertEqual((look("left"), look(None)), (None, None))

    def test_only_known_main_thread(self):
        for change in ({"id": "side"}, {"ephemeral": True},
                       {"status": {"type": "notLoaded"}}, {"status": {}}):
            with self.subTest(change=change):
                self.check(None, turns([TURN]), packets=[READ], **change)

    def test_uncertain_replies(self):
        with patch.object(codex, "Client", side_effect=ConnectionRefusedError,
                          main_target=codex.Client.main_target):
            self.assertIsNone(self.seen("acme", "main", LINE, MESSAGE, deadline=112))
        self.check(None)
        raw_dup = (f'{{"id":3,"result":{{"data":[{{"id":"turn-1","items":[{{"type":"userMessage",'
                   f'"clientId":"other","clientId":{json.dumps(MESSAGE)},'
                   f'"content":[{json.dumps(ITEM)}]}}]}}]}}}}').encode()
        queued = {"id": "q1", "clientUserMessageId": MESSAGE, "clientId": MESSAGE,
                  "type": "userMessage", "input": [ITEM], "content": [ITEM]}
        bad = [None, frame(b"{"), frame(raw_dup),
               frame({"id": 3, "error": {"message": "failed"}}),
               frame({"id": 3, "result": {}}),
               frame({"id": 3, "result": {"data": None}}),
               frame({"id": 3, "result": {"data": {}}}),
               turns([]), turns([], queuedSubmissions=[queued]),
               turns([queued]), turns([None, "turn"]),
               turns([{"items": [USER]}]), turns([{"id": "", "items": [USER]}]),
               turns([{"id": "  ", "items": [USER]}]), turns([{"id": 1, "items": [USER]}]),
               turns([{"id": "turn-1"}]), turns([{"id": "turn-1", "items": None}]),
               turns([{"id": "turn-1", "items": USER}]),
               turns([{"id": "turn-1", "items": [None, "item"]}])]
        for reply in bad:
            with self.subTest(reply=reply):
                self.check(None, reply)

    def test_nonmatching_items(self):
        cases = [{k: v for k, v in USER.items() if k != "clientId"},
                 USER | {"clientId": None}, USER | {"clientId": "other"},
                 {k: v for k, v in USER.items() if k != "clientId"} | {"clientUserMessageId": MESSAGE},
                 USER | {"type": "agentMessage"}, USER | {"type": "assistantMessage"},
                 USER | {"type": "queuedSubmission"},
                 {k: v for k, v in USER.items() if k != "content"} | {"input": [ITEM]},
                 USER | {"content": []}, USER | {"content": ITEM},
                 USER | {"content": [ITEM, ITEM]},
                 USER | {"content": [ITEM, {"type": "image", "url": "https://example.com/a.png"}]},
                 USER | {"content": [ITEM | {"text": LINE + " "}]},
                 USER | {"content": [ITEM | {"type": "other"}]},
                 USER | {"content": [ITEM | {"extra": True}]},
                 USER | {"content": [ITEM | {"text_elements": [{}]}]},
                 USER | {"content": [ITEM | {"text_elements": None}]}]
        for item in cases:
            with self.subTest(item=item):
                self.check(None, turns([{"id": "turn-1", "items": [item]}]))

    def test_shared_budget_and_late_answer(self):
        def run(deadline, expected):
            sock = self.serve(self.listener)
            self.now, self.tick = 100, 1
            thread = {"id": "main", "ephemeral": False, "path": str(self.path),
                      "status": {"type": "active"}}
            self.chunks += [frame({"id": 2, "result": {"thread": thread}}), turns([TURN])]
            self.assertIs(self.seen("acme", "main", LINE, MESSAGE, deadline=deadline), expected)
            self.assertEqual(sock.fileno(), -1)

        run(112, True)
        self.assertEqual(self.exchanges[-2:], [("send", 3), ("recv", 2)])
        run(111, None)
        self.assertEqual(self.exchanges[-2:], [("send", 2), ("recv", 1)])
        run(110, None)
        self.assertEqual(self.exchanges[-1], ("send", 1))

    def new_launch(self):
        receipt = codex.prepare("acme", self.root, None)
        codex.capture(receipt, self.event)
        token = json.loads(receipt.read_text())["launch"]
        self.connection.write_text(json.dumps({"socket": self.sock, "launch": token}))

    def check_changed(self, stage, change, expected=None):
        read = codex.Client.thread_activity
        call_rpc = codex.Client.call
        close = codex.Client.close

        def after_read(client, thread, rollout):
            status = read(client, thread, rollout)
            change()
            return status

        def after_list(client, method, params=None, **kwargs):
            reply = call_rpc(client, method, params, **kwargs)
            if method == "thread/turns/list":
                change()
            return reply

        def during_close(client):
            change()
            close(client)

        target, replacement = {
            "before_read": ("thread_activity", after_read),
            "after_reply": ("call", after_list),
            "during_close": ("close", during_close),
        }[stage]
        with patch.object(codex.Client, target, replacement):
            self.check(expected, turns([TURN]),
                       packets=[READ] if stage == "before_read" and expected is None else [READ, LIST])

    def test_ordinary_updates(self):
        def edit():
            config.update_session("acme", title="Edited")
            config.update_session("acme", codex.reconcile)
            with self.path.open("a") as out:
                out.write("{}\n")

        self.check_changed("after_reply", edit, expected=True)

    def test_changed_identity_before_read_and_after_reply(self):
        for stage in ("before_read", "after_reply", "during_close"):
            seat, saved = self.seat.read_bytes(), self.receipt.read_bytes()
            header, conn = self.path.read_bytes(), self.connection.read_text()

            def restore():
                self.seat.write_bytes(seat)
                self.receipt.write_bytes(saved)
                self.path.write_bytes(header)
                self.connection.write_text(conn)
                self.now = 100

            def replace_socket():
                os.unlink(self.sock)
                self.listener = self.enterContext(socket.socket(socket.AF_UNIX))
                self.listener.bind(self.sock)
                self.listener.listen()

            def replace_rollout():
                self.path.unlink()
                self.path.write_bytes(header)

            changes = [
                ("switch", lambda: config.update_session("acme", conversation="side")),
                ("new_launch", self.new_launch),
                ("receipt_gone", self.receipt.unlink),
                ("rollout_replaced", replace_rollout),
                ("socket_replaced", replace_socket),
                ("expired", lambda: setattr(self, "now", 112)),
            ]
            for label, change in changes:
                with self.subTest(stage=stage, change=label):
                    self.check_changed(stage, change)
                    restore()


if __name__ == "__main__":
    unittest.main()
