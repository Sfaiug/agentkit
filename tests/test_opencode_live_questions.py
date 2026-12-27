"""An open native OpenCode `question` tool part reads `needs you` until submitted or dismissed."""

from contextlib import closing, nullcontext
import functools, json, os, sqlite3, subprocess, threading, unittest
from unittest.mock import patch

from fixtures.sandbox import REPO, Sandbox
from agentkit import config, harness, notify, orch, record, watch
from agentkit.harness import opencode

SEAT, SESSION, OTHER = "fix-api", "ses_0fa1c2d3e4ffAcmeLive", "ses_0fa1c2d3e4ffAcmeOther"
CARD = "🙋 Needs you · " + SEAT
FIX = REPO / "tests/fixtures"
WORKING = (FIX / "opencode-working-pane.txt").read_text(encoding="utf-8")
PROMPT = (FIX / "opencode-prompt-pane.txt").read_text(encoding="utf-8")
CLIPPED = "  ┃  Questions\n  ┃\n  ┃  3. Use ╹▀▀▀ as the left edge.\n"
QUESTION = ("  ┃\n  ┃  Questions\n  ┃\n  ┃  Which color?\n"
            "  ┃  1. Red   Choose Red\n  ┃  2. Blue  Choose Blue\n  ┃\n"
            "  ┃  ↑↓ select  enter confirm  esc dismiss\n  ╹" + "▀" * 40 + "\n")
QUOTED_DRAFT = ("  ┃\n  ┃  Questions\n  ┃  3. Use ╹▀▀▀ as the left edge.\n  ┃\n"
                "  ┃  Build auto · mimo-v2.6-pro MiMo · high\n  ╹" + "▀" * 40 + "\n")
SCHEMA = ("CREATE TABLE session_v2 (id TEXT PRIMARY KEY, parent_id TEXT, time_updated INTEGER);"
          "CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, type TEXT NOT NULL,"
          " seq INTEGER NOT NULL, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL, data TEXT NOT NULL);")
PARTS = ("CREATE TABLE session_part (message_id TEXT NOT NULL, session_id TEXT NOT NULL, ordinal INTEGER NOT NULL,"
         " type TEXT NOT NULL, call_id TEXT, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL,"
         " data TEXT NOT NULL, PRIMARY KEY (message_id, ordinal));")


def tool_part(status="running", at_ms=10_005_000, question="Which color?", *, call_id="call_acme", **extra):
    state = {"status": status, "input": {"questions": [{"header": "color", "question": question, "multiple": False,
        "options": [{"label": "Red", "description": "Choose Red"}, {"label": "Blue", "description": "Choose Blue"}]}]},
        "metadata": {}, **extra}
    timing = {"created": at_ms - 13, "ran": at_ms, **({"completed": at_ms + 500} if status != "running" else {})}
    return {"type": "tool", "id": call_id, "name": "question", "executed": status != "running", "state": state, "time": timing}


OPEN = [(SESSION, "user", 10_000_000, {"text": "Pick."}, ()),
        (SESSION, "assistant", 10_001_000, {"content": []}, (tool_part(),))]
# The real plugin on a fake OpenCode: each stdin line sets the clock and the open forms listed
# per session ("held" answers once a later line releases it), then ticks or sends an event.
# A config reload loads the plugin again in the same server while its first read is out.
FORMS = r"""
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";
const plugin = pathToFileURL(process.argv[1]).href;
let lists = {}, held, tick;
globalThis.setInterval = (fn) => { tick = fn; return { unref() {} }; };
console.log = () => {};
const ctx = { session: { get: async () => ({}), form: { list: async ({ sessionID }) =>
  lists[sessionID]?.[0] === null ? lists[sessionID].shift() :     // a leading null fails one read
  lists[sessionID] === "held" ? new Promise((resolve) => { held = resolve; }) : lists[sessionID] ?? [] } },
  event: { async *subscribe() {
    for await (const line of createInterface({ input: process.stdin })) {
      const step = JSON.parse(line);
      Date.now = () => step.now * 1000;
      lists = { ...lists, ...step.lists };
      if (step.release) held?.(step.release);
      if (step.tick) void tick();
      if (step.event) yield step.event;
      await new Promise(setImmediate);
      process.stdout.write("ok\n");
    }
  } } };
(await (await import(plugin)).default.setup({ session: { form: { list: () => new Promise((resolve) => { held = resolve; }) } },
  event: { async *subscribe() {} } }))();
await (await import(plugin + "?reload")).default.setup(ctx);
"""


def form(fid, question, sid=SESSION):
    """A question form as OpenCode 2.4.6's `ctx.session.form.list` gives it."""
    return {"id": fid, "sessionID": sid, "title": "Questions",
            "metadata": {"kind": "question", "tool": {"messageID": "msg_a", "id": "call_acme"}},
            "fields": [{"key": "q0", "title": "pick", "description": question, "type": "string",
                        "options": [{"label": "Red"}, {"label": "Blue"}]}]}


class OpencodeLiveQuestions(Sandbox):
    def setUp(self):
        super().setUp()
        self.db = self.root / ".local/share/opencode/opencode.db"
        self.db.parent.mkdir(parents=True, exist_ok=True)
        self.posts, self.now, self.status = [], 10_000.0, "disabled"
        config.save_session(self.cfg, SEAT, "mimo", ["astra"],
                            {"cwd": str(self.root), "conversation": SESSION, "launched": 9990.0})

        def post(payload, _files, _message, receipt):
            self.posts.append(payload["content"])
            receipt.update(status=self.status, message_id=str(len(self.posts)), webhook="sink")
            return 0

        self.stack.enter_context(patch.dict(os.environ, {
            "XDG_DATA_HOME": str(self.root / ".local/share"),
            "AGENTKIT_DISCORD_WEBHOOK": "off", "AK_NOTIFY_SINK": "off", "AK_RUN_ROLE": ""}))
        os.environ.pop("OPENCODE_DB", None)
        self.stack.enter_context(patch.object(notify, "post", side_effect=post))
        self.stack.enter_context(patch.object(notify, "terminal_notice"))
        self.stack.enter_context(patch.object(orch, "tmux_out", return_value=(0, "")))

    def write_hook(self, event, at=None, kind=""):
        path = config.hook_facts_path(SEAT)
        if event is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(json.dumps({"session": SEAT, "event": event, "kind": kind,
                                        "text": "", "at": self.now if at is None else at}))

    def write_db(self, rows, *, with_parts=True, path=None):
        target = self.db if path is None else path
        target.unlink(missing_ok=True)
        with closing(sqlite3.connect(target)) as conn, conn:
            conn.executescript(SCHEMA + (PARTS if with_parts else ""))
            for seq, (sid, kind, at_ms, data, parts) in enumerate(rows):
                conn.execute("INSERT OR REPLACE INTO session_v2 VALUES (?, NULL, ?)", (sid, at_ms))
                mid = f"msg_{sid}_{seq}"
                conn.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                             (mid, sid, kind, seq, at_ms, at_ms, json.dumps(data)))
                for ordinal, part in enumerate(parts):
                    call_id = part.get("id") if isinstance(part.get("id"), str) and part.get("id") else "call_acme"
                    conn.execute("INSERT INTO session_part VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                 (mid, sid, ordinal, part.get("type", "tool"), call_id, at_ms, at_ms, json.dumps(part)))

    def look(self, pane, *, attached=False, advance=1.0, looked=False):
        self.now += advance
        seat = {"name": SEAT, "attached": attached}
        with patch.object(watch.time, "time", return_value=self.now), \
                patch.object(watch, "pane_text", return_value=pane), \
                patch.object(orch, "listing", return_value=[seat]):
            return watch.announce_state(seat, cfg=self.cfg, look=True, looked=looked, auth_out={}, gh_out={}, token_out={})

    def card_pass(self, *, attached=False, advance=notify.CARD_WAIT):
        self.now += advance
        with patch.object(watch.time, "time", return_value=self.now):
            notify.transition(SEAT, now=self.now, seat={"name": SEAT, "attached": attached})
        return list(self.posts)

    def test_open_question_needs_you_with_clipped_dialog_runs_cards_and_releases(self):
        self.assertEqual(watch.screen_state("opencode", watch.pane_tail(CLIPPED))[:2], ("at_prompt", "prompt.composer"))
        self.write_hook("UserPromptSubmit", at=10_000.0)
        (config.RUNS / "acme-parser").mkdir(parents=True)
        record.save_state(config.RUNS / "acme-parser", {
            "run_id": "acme-parser", "state": "running", "launched_session": SEAT, "started_at": 9995.0, "finished_at": None})
        self.write_db(OPEN)
        for pane in (CLIPPED, WORKING, ""):
            got = self.look(pane, attached=True)
            self.assertEqual((got["word"], got["reason"]), ("needs you", "Which color?"))
            self.assertFalse(watch.at_prompt({"name": SEAT}, cfg=self.cfg, pane=pane))
        # A follow-on prompt queued behind the open dialog leaves the running question up.
        self.write_hook("UserPromptSubmit", at=10_006.5)
        self.assertEqual(self.look(CLIPPED, attached=True)["word"], "needs you")
        # Ordinary attachment and card rules: attached holds the alert; detaching alerts after CARD_WAIT.
        self.assertEqual(self.card_pass(attached=True, advance=notify.CARD_WAIT + 5), [])
        self.assertEqual(self.card_pass(attached=False, advance=1), [])
        self.assertEqual(self.card_pass(attached=False, advance=notify.CARD_WAIT), [CARD])
        # Completion releases to working under UserPromptSubmit, then idle once the run and turn finish.
        self.write_db([(SESSION, "user", 10_000_000, {"text": "Pick."}, ()),
                       (SESSION, "assistant", 10_001_000, {"content": []},
                        (tool_part("completed", 10_005_000, metadata={"answers": [["Red"]]}),))])
        self.assertEqual(self.look(WORKING)["word"], "working")
        self.write_hook("Stop", at=self.now + 1)
        record.save_state(config.RUNS / "acme-parser", {
            "run_id": "acme-parser", "state": "merged", "launched_session": SEAT, "started_at": 9995.0, "finished_at": self.now})
        self.assertEqual(self.look(PROMPT, advance=2)["word"], "idle")
        # Dismissal (status=error) also releases an active question.
        self.write_hook("UserPromptSubmit", at=self.now + 1)
        t_ms = int((self.now + 2) * 1000)
        self.now += 2
        for status, want, extra in (("running", "needs you", {}), ("error", "working", {"error": {"type": "aborted"}})):
            self.write_db([(SESSION, "user", t_ms, {"text": "Second."}, ()),
                           (SESSION, "assistant", t_ms + 100, {"content": []}, (tool_part(status, t_ms + 200, "Which size?", **extra),))])
            self.assertEqual(self.look(CLIPPED)["word"], want)

    def test_switching_tabs_hides_and_restores_the_live_question_without_following(self):
        opencode.launched(SEAT, self.root, SESSION)
        receipt = opencode.path_for(config.session_record(SEAT)) / "session"
        self.write_hook("UserPromptSubmit")
        self.write_db(OPEN)
        finished = (FIX / "opencode-cursor-prompt-pane.txt").read_text(encoding="utf-8")
        self.assertEqual(self.look(CLIPPED, advance=5)["word"], "needs you")
        quoted = finished.replace("or subscribe", "Use esc interrupt to stop an in-flight turn, or subscribe")
        self.assertNotEqual(quoted, finished)
        renamed = PROMPT.replace("fixture-workspace", "esc interrupt repro")
        self.assertNotEqual(renamed, PROMPT)
        for composer in (finished, quoted, PROMPT, renamed, QUOTED_DRAFT):
            for pane in (composer, "", "  "):
                self.assertEqual((self.look(pane)["word"], watch.seat_read(SEAT)["hooked"]), ("needs you", "working"))
            self.assertEqual(watch.screen_state("opencode", composer)[0], "at_prompt")
            self.assertEqual(self.card_pass(), [CARD])
            self.assertEqual(config.session_record(SEAT)["conversation"], SESSION)
            self.assertEqual(receipt.read_text(), SESSION)
            self.assertEqual((self.look(CLIPPED)["word"], watch.seat_read(SEAT)["state"]), ("needs you", "asking"))
        self.assertEqual((self.look(QUOTED_DRAFT + CLIPPED)["word"], watch.seat_read(SEAT)["state"]), ("needs you", "asking"))

    def test_legacy_tab_question(self):
        opencode.launched(SEAT, self.root, SESSION)
        finished = (FIX / "opencode-cursor-prompt-pane.txt").read_text(encoding="utf-8")
        state = lambda: watch.session_state(SEAT, now=self.now, session={"name": SEAT, "attached": False}, cfg=self.cfg, auth_out={}, gh_out={}, token_out={})
        card = lambda: opencode.card(config.session_record(SEAT), self.root, SESSION)
        put = lambda p, ms=10_005_000: self.write_db([(SESSION, "user", ms - 500, {"text": "Pick."}, ()), (SESSION, "assistant", ms, {"content": []}, (p,))])
        done = tool_part("completed", 10_005_000, metadata={"answers": [["Red"]]})
        self.write_hook("UserPromptSubmit", at=10_000.0)
        put(done)
        self.assertEqual((card(), self.look(CLIPPED)["word"], self.card_pass()), (None, "working", []))
        self.write_db(OPEN)
        self.assertEqual(card()["question_ids"], [json.dumps(["sqlite", SESSION, "call_acme"])])
        first = self.look(CLIPPED, attached=True)
        self.assertEqual((first["word"], first["reason"], self.card_pass(attached=True, advance=notify.CARD_WAIT + 5),
                          self.card_pass(attached=False, advance=1), self.card_pass(attached=False)),
                         ("needs you", "Which color?", [], [], [CARD]))
        for pane in (finished, "", CLIPPED):
            got = self.look(pane, looked=pane == finished)
            self.assertEqual((got["word"], got["reason"], got["since"], self.card_pass()), ("needs you", "Which color?", first["since"], [CARD]))
        # Closure on completion while away; parts without a nonempty string id get no handle.
        self.assertEqual(self.look(finished, looked=True)["word"], "needs you")
        put(done)
        self.assertEqual((card(), state()["word"], self.card_pass(), self.look(finished)["word"]), (None, "working", [CARD], "working"))
        t_ms = int((self.now + 1) * 1000)
        for bad in ({}, {"id": ""}, {"id": 7}):
            put({k: v for k, v in tool_part("running", t_ms, "No id?").items() if k != "id"} | bad, t_ms)
            self.assertNotIn("question_ids", card())
            self.assertEqual((self.look(CLIPPED)["word"], self.look(finished)["word"], self.card_pass()), ("needs you", "working", [CARD]))

    def test_locked_question(self):
        """The same current question found again after the database was locked posts again only
        where Discord never took its card; another one in the same words is news."""
        self.stack.enter_context(patch.object(sqlite3, "connect", functools.partial(sqlite3.connect, timeout=0)))
        self.write_hook("UserPromptSubmit", at=10_000.0)
        self.write_db(OPEN)
        sight = lambda word, posts: self.assertEqual((self.look(WORKING, advance=7)["word"], self.card_pass(), self.card_pass()),
                                                     (word, [CARD] * posts, [CARD] * posts))

        def again(posts, rows=OPEN):
            with closing(sqlite3.connect(self.db, isolation_level=None)) as lock:
                lock.execute("BEGIN EXCLUSIVE")
                sight("working", len(self.posts))
            self.write_db(rows)
            sight("needs you", posts)

        sight("needs you", 1)
        again(2)        # a disabled card is no proof it went out
        self.status = "delivered"
        again(3)
        again(3)
        again(4, [OPEN[0], (SESSION, "assistant", 10_006_000, {"content": []}, (tool_part(at_ms=10_006_000),))])

    def test_execution_fact(self):
        opencode.launched(SEAT, self.root, SESSION)
        finished = (FIX / "opencode-cursor-prompt-pane.txt").read_text(encoding="utf-8")
        forms = opencode.path_for(config.session_record(SEAT)) / "forms.json"
        state = lambda card=True: watch.session_state(SEAT, now=self.now, session={"name": SEAT, "attached": False}, cfg=self.cfg, auth_out={}, gh_out={}, token_out={}, card=card)
        put = lambda p, ms=10_005_000: self.write_db([(SESSION, "user", ms - 500, {"text": "Pick."}, ()), (SESSION, "assistant", ms, {"content": []}, (p,))])
        want = [json.dumps(["sqlite", SESSION, "call_acme"]), 10_005.0]
        self.write_hook("UserPromptSubmit", at=10_000.0)
        self.write_db(OPEN)
        self.assertEqual((self.look(QUESTION)["word"], "current_question" in watch.seat_read(SEAT)), ("needs you", False))
        with patch.object(watch, "seat_fact", wraps=watch.seat_fact) as reads:
            self.assertEqual(("current_question" in state(False), reads.call_count, state(True).get("current_question"), reads.call_count), (False, 0, want, 1))
        self.assertEqual((self.look(finished, looked=True)["word"], "current_question" in state(False), state(True).get("current_question")), ("needs you", False, want))
        self.assertEqual(self.look(QUESTION)["word"], "needs you")
        for part, ms in ((tool_part("running", 10_005_000, "Which size?"), 10_005_000), (tool_part("running", 10_006_000, "Which color?"), 10_006_000),
                         (tool_part("completed", 10_005_000, metadata={"answers": [["Red"]]}), 10_005_000)):
            put(part, ms)
            self.assertEqual(((got := state(True))["word"], "current_question" in got), ("needs you", False))
        put({k: v for k, v in tool_part().items() if k != "id"})
        self.assertEqual((self.look(QUESTION)["word"], "current_question" in state(True)), ("needs you", False))
        self.write_db(OPEN)
        color = {"id": "frm_1", "text": "Which color?", "at": 10_005.0}
        other = dict(color, id="frm_2")
        for pane in (QUESTION, finished):
            forms.write_text(json.dumps({SESSION: [color]}))
            got = self.look(pane, looked=pane == finished)
            self.assertEqual((got["word"], "question_ids" in got, "current_question" in state(True)), ("needs you", False, False))
            forms.write_text(json.dumps({SESSION: [color, other]}))
            partial = state(True)
            self.assertEqual(partial["question_ids"], ["frm_1"])
            self.assertTrue(partial["partial"])
            # Even identical words and first sight cannot identify a form this look never saw.
            forms.write_text(json.dumps({SESSION: [other]}))
            self.assertNotIn("question_ids", state(True))
        forms.unlink()
        put(tool_part("completed", 10_005_000, metadata={"answers": [["Red"]]}))
        self.write_hook("PermissionRequest", at=10_006.0)
        self.assertEqual(self.look("")["word"], "needs you")
        with patch.object(watch, "seat_fact", wraps=watch.seat_fact) as reads:
            self.assertEqual(("current_question" in state(True), reads.call_count), (False, 0))

    def test_execution_first_page(self):
        """A SQLite question closed or replaced between a look and a card pass pages nobody before a
        look releases it; one a card pass cannot read keeps its minute and pages once it is read again."""
        opencode.launched(SEAT, self.root, SESSION)
        self.write_hook("UserPromptSubmit", at=10_000.0)
        self.write_db(OPEN)
        self.assertEqual((self.look(WORKING, advance=8)["word"], self.card_pass(advance=0)), ("needs you", []))
        self.write_db([OPEN[0], (SESSION, "assistant", 10_001_000, {"content": []},
                                 (tool_part("completed", metadata={"answers": [["Red"]]}),))])
        self.assertEqual(self.card_pass(advance=61), [])
        # Nor does a native form drawn since, which no look has seen yet.
        forms = opencode.path_for(config.session_record(SEAT)) / "forms.json"
        forms.write_text(json.dumps({SESSION: [{"id": "frm_shape", "text": "Which shape?", "at": self.now}]}))
        self.assertEqual(self.card_pass(advance=61), [])
        forms.unlink()
        self.assertEqual((self.look(WORKING)["word"], self.card_pass()), ("working", []))
        t_ms = int((self.now + 1) * 1000)
        self.write_db([OPEN[0], (SESSION, "assistant", t_ms, {"content": []},
                                 (tool_part("running", t_ms, "Which size?", call_id="call_size"),))])
        self.assertEqual((self.look(WORKING, advance=8)["reason"], self.card_pass(advance=0)), ("Which size?", []))
        with patch.object(sqlite3, "connect", functools.partial(sqlite3.connect, timeout=0)), \
                closing(sqlite3.connect(self.db, isolation_level=None)) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            self.assertEqual(self.card_pass(advance=61), [])
        self.assertEqual(self.card_pass(advance=0), [CARD])

    def test_form_wait(self):
        opencode.launched(SEAT, self.root, SESSION)
        forms = opencode.path_for(config.session_record(SEAT)) / "forms.json"
        finished = (FIX / "opencode-cursor-prompt-pane.txt").read_text(encoding="utf-8")
        self.status = "delivered"
        self.write_hook("UserPromptSubmit")
        for key, advance in (("size", 1), ("shape", notify.CARD_WAIT - 1)):
            text = f"Which {key}?"
            forms.write_text(json.dumps({SESSION: [{"id": "frm_" + key, "text": text, "at": self.now + advance}]}))
            self.assertEqual(self.look(CLIPPED, advance=advance)["reason"], text)
            self.assertEqual(self.card_pass(advance=0), [])
        # Size's minute is up. Switching tabs leaves shape on its own clock.
        self.assertEqual(self.look(finished, looked=True)["reason"], "Which shape?")
        self.assertEqual(self.card_pass(advance=0), [])
        self.assertEqual(self.card_pass(advance=notify.CARD_WAIT - 2), [])
        self.assertEqual(self.card_pass(advance=1), [CARD])
        self.assertEqual(self.card_pass(), [CARD])

    def test_form_replacement(self):
        """A form wholly other than the one whose card went out waits its own minute, then pages once."""
        opencode.launched(SEAT, self.root, SESSION)
        forms = opencode.path_for(config.session_record(SEAT)) / "forms.json"
        self.status = "delivered"
        self.write_hook("UserPromptSubmit")
        # Shape replaces size with no working look between; a shared form, or none, is no news.
        for keys, held, out in ((("size",), 0, 1), (("shape",), 1, 2), (("shape", "edge"), 2, 2), (("shape",), 2, 2)):
            forms.write_text(json.dumps({SESSION: [{"id": "frm_" + k, "text": f"Which {k}?", "at": self.now} for k in keys]}))
            self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass(advance=0), self.card_pass()),
                             (f"Which {keys[0]}?", [CARD] * held, [CARD] * out))
        forms.unlink()
        self.write_db(OPEN)
        self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass()), ("Which color?", [CARD] * 2))

    def test_execution_replacement(self):
        """A distinct sole SQLite call on the same database and conversation gets its own minute
        after a delivered receipt; ambiguous, overlapping, cross-source or disabled inputs do not."""
        opencode.launched(SEAT, self.root, SESSION)
        self.status = "delivered"
        self.write_hook("UserPromptSubmit", at=10_000.0)
        msg_a = (SESSION, "assistant", 10_001_000, {"content": []}, (tool_part("running", 10_001_000, "Which color?", call_id="call_a"),))
        done_a = (SESSION, "assistant", 10_001_000, {"content": []}, (tool_part("completed", 10_001_000, "Which color?", call_id="call_a", metadata={"answers": [["Red"]]}),))
        self.write_db([OPEN[0], msg_a])
        self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass(advance=0),
                          self.card_pass(advance=notify.CARD_WAIT - 1), self.card_pass(advance=1)),
                         ("Which color?", [], [], [CARD]))
        # Next assistant message has a distinct sole call on the same db and conversation, with no working poll;
        # non-running reasoning (with state.reasoningField) or text parts beside it still replace cleanly.
        reasoning = {"type": "reasoning", "text": "Thinking.", "state": {"reasoningField": "reasoning_content"}}
        t_b = int((self.now + 1) * 1000)
        msg_b = (SESSION, "assistant", t_b, {"content": []}, (reasoning, tool_part("running", t_b, "Which size?", call_id="call_b")))
        self.write_db([OPEN[0], done_a, msg_b])
        self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass(advance=0),
                          self.card_pass(advance=notify.CARD_WAIT - 1), self.card_pass(advance=1)),
                         ("Which size?", [CARD], [CARD], [CARD, CARD]))
        # Same call id never pages again, even with a changing timestamp.
        self.assertEqual(self.card_pass(), [CARD, CARD])
        t_b2 = int((self.now + 1) * 1000)
        self.write_db([OPEN[0], done_a, (SESSION, "assistant", t_b2, {"content": []},
                                         (tool_part("running", t_b2, "Which size?", call_id="call_b"),))])
        self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass(advance=0), self.card_pass()),
                         ("Which size?", [CARD, CARD], [CARD, CARD]))
        # Competing, indeterminate or overlapping parts and missing ids stay on old policy.
        bash = {"type": "tool", "id": "call_sh", "name": "bash", "state": {"status": "running", "input": {}}}
        unknown = {"type": "tool", "id": "call_sh", "name": "bash", "state": {"input": {}}}
        conflict = {"type": "tool", "id": "call_sh", "name": "bash", "status": "running", "state": {"status": "completed"}}
        t_c = int((self.now + 1) * 1000)
        for content, parts in (
            ([], (tool_part("running", t_c, "Which shape?", call_id="call_c"),
                  tool_part("running", t_c + 100, "Which edge?", call_id="call_d"))),
            ([], (bash, tool_part("running", t_c, "Which shape?", call_id="call_c"))),
            ([], (unknown, tool_part("running", t_c, "Which shape?", call_id="call_c"))),
            ([], (conflict, tool_part("running", t_c, "Which shape?", call_id="call_c"))),
            ([tool_part("running", t_c, "Which shape?", call_id="call_c")],
             (tool_part("running", t_c, "Which edge?", call_id="call_d"),)),
            ([], ({k: v for k, v in tool_part("running", t_c, "No id?").items() if k != "id"},)),
        ):
            self.write_db([OPEN[0], (SESSION, "assistant", t_c, {"content": content}, parts)])
            self.assertEqual((self.look(CLIPPED)["word"], self.card_pass(advance=0), self.card_pass()),
                             ("needs you", [CARD, CARD], [CARD, CARD]))
        # A present but malformed forms.json never activates legacy SQLite replacement.
        forms = opencode.path_for(config.session_record(SEAT)) / "forms.json"
        for raw in ("{", json.dumps({SESSION: [{"id": "frm_1", "at": self.now}]})):
            forms.write_text(raw)
            t_f = int((self.now + 1) * 1000)
            self.write_db([OPEN[0], (SESSION, "assistant", t_f, {"content": []},
                                     (tool_part("running", t_f, "Which form?", call_id="call_form"),))])
            self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass(advance=0), self.card_pass()),
                             ("Which form?", [CARD, CARD], [CARD, CARD]))
        forms.unlink()
        # A different database source (e.g. login copy) or different conversation never replaces.
        alt_db = self.db.with_name("opencode-alt.db")
        t_alt = int((self.now + 1) * 1000)
        self.write_db([(SESSION, "user", t_alt - 500, {"text": "Pick."}, ()),
                       (SESSION, "assistant", t_alt, {"content": []},
                        (tool_part("running", t_alt, "Which login?", call_id="call_alt"),))], path=alt_db)
        self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass(advance=0), self.card_pass()),
                         ("Which login?", [CARD, CARD], [CARD, CARD]))
        alt_db.unlink()
        t_other = int((self.now + 1) * 1000)
        config.update_session(SEAT, conversation=OTHER)
        self.write_db([(OTHER, "user", t_other - 500, {"text": "Pick."}, ()),
                       (OTHER, "assistant", t_other, {"content": []},
                        (tool_part("running", t_other, "Which chat?", call_id="call_other"),))])
        self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass(advance=0), self.card_pass()),
                         ("Which chat?", [CARD, CARD], [CARD, CARD]))
        config.update_session(SEAT, conversation=SESSION)
        # A disabled no-webhook receipt or a non-sole question cannot be replaced.
        for status, first_parts in (("disabled", (tool_part("running", 1, "Which first?", call_id="call_e"),)),
                                    ("delivered", (bash, tool_part("running", 1, "Which first?", call_id="call_e")))):
            self.write_db([OPEN[0], done_a])
            self.assertEqual(self.look(WORKING)["word"], "working")
            self.card_pass(advance=0)
            self.status = status
            t1 = int((self.now + 1) * 1000)
            parts1 = tuple({**p, "time": {"created": t1 - 13, "ran": t1}} if p.get("name") == "question" else p for p in first_parts)
            self.write_db([OPEN[0], (SESSION, "assistant", t1, {"content": []}, parts1)])
            before = len(self.posts)
            self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass()), ("Which first?", [CARD] * (before + 1)))
            t2 = int((self.now + 1) * 1000)
            self.write_db([OPEN[0], (SESSION, "assistant", t2, {"content": []},
                                     (tool_part("running", t2, "Which second?", call_id="call_f"),))])
            self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass(advance=0), self.card_pass()),
                             ("Which second?", [CARD] * (before + 1), [CARD] * (before + 1)))
        # A database symlink retargeted around or during the read attributes to the file SQLite opened.
        self.write_db([OPEN[0], done_a])
        self.assertEqual(self.look(WORKING)["word"], "working")
        self.card_pass(advance=0)
        self.status = "delivered"
        t_s1, t_s2 = int((self.now + 1) * 1000), int((self.now + notify.CARD_WAIT + 2) * 1000)
        login_a, login_b = self.root / "login-a.sqlite", self.root / "login-b.sqlite"
        self.write_db([OPEN[0], (SESSION, "assistant", t_s1, {"content": []},
                                 (tool_part("running", t_s1, "Which swap?", call_id="call_g"),))], path=login_a)
        self.write_db([OPEN[0], (SESSION, "assistant", t_s2, {"content": []},
                                 (tool_part("running", t_s2, "Which next?", call_id="call_h"),))], path=login_b)
        def link(target):
            nxt = self.db.with_suffix(".next")
            nxt.symlink_to(target)
            os.replace(nxt, self.db)
        link(login_a)
        self.assertEqual(self.look(CLIPPED)["reason"], "Which swap?")
        link(login_b)
        before, real_rows, swapped = len(self.posts), harness.rows, []
        def retarget(path, sql, *args):
            if path != self.db or swapped:
                return real_rows(path, sql, *args)
            link(login_a)
            try:
                swapped.append(True)
                return real_rows(path, sql, *args)
            finally:
                link(login_b)
        with patch.object(harness, "rows", side_effect=retarget):
            self.assertEqual(self.card_pass(), [CARD] * (before + 1))
        self.assertEqual((swapped, self.look(CLIPPED)["reason"], self.card_pass(advance=0), self.card_pass()),
                         ([True], "Which next?", [CARD] * (before + 1), [CARD] * (before + 1)))
        # A non-UTF-8 database path still serves its SQLite question without replacing on unprovable source.
        self.db.unlink()
        raw_db = self.db.with_name(os.fsdecode(b"opencode-\xff.db"))
        t_raw = int((self.now + 1) * 1000)
        self.write_db([OPEN[0], (SESSION, "assistant", t_raw, {"content": []},
                                 (tool_part("running", t_raw, "Which byte?", call_id="call_raw"),))], path=raw_db)
        self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass(advance=0), self.card_pass()),
                         ("Which byte?", [CARD] * (before + 1), [CARD] * (before + 1)))
        raw_db.unlink()

    def test_form_retry(self):
        """A form card Discord has not taken goes out late only while one of its forms is listed:
        a wholly other form waits its own minute and pages once, whatever became of that card."""
        opencode.launched(SEAT, self.root, SESSION)
        forms = opencode.path_for(config.session_record(SEAT)) / "forms.json"
        seat = {"name": SEAT, "attached": False}

        def retry():
            self.now += notify.RETRY_BACKOFF[0]
            with patch.object(watch.time, "time", return_value=self.now), patch.object(orch, "listing", return_value=[seat]):
                notify.retry_pending(log=lambda _: None)
            return list(self.posts)

        self.status = "pending"
        self.write_hook("UserPromptSubmit")
        forms.write_text(json.dumps({SESSION: [{"id": "frm_size", "text": "Which size?", "at": self.now, "read": ""}]}))
        self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass()), ("Which size?", [CARD]))
        for key, sent, retired in (("color", True, False), ("shape", False, False), ("edge", True, True)):
            # An enqueue cut short leaves the event unmarked on the card; a carry whose card did not
            # save, or a retry dropping the event, leaves the card on a disabled one.
            card = {**notify._card_read(SEAT), "sent": sent}
            notify._card_write(SEAT, card)
            if retired:
                notify._retire(card)
            forms.write_text(json.dumps({SESSION: [{"id": "frm_" + key, "text": f"Which {key}?", "at": self.now}]}))
            had = [CARD] * len(self.posts)
            self.assertEqual((self.look(CLIPPED)["reason"], retry()), (f"Which {key}?", had))
            self.assertEqual((self.card_pass(advance=0), self.card_pass(advance=notify.CARD_WAIT - 1), self.card_pass(advance=1)),
                             (had, had, [*had, CARD]))
        # A list missing, or in no shape the plugin writes, leaves edge's card to a later retry
        # by either path, as SQLite asks on.
        listed = forms.read_text()
        self.write_db(OPEN)
        for unavailable in (forms.unlink, lambda: forms.write_text(json.dumps({SESSION: 1}))):
            notify._card_write(SEAT, {**notify._card_read(SEAT), "sent": False})
            unavailable()
            self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass(), retry()), ("Which color?", [CARD] * 4, [CARD] * 4))
        forms.write_text(listed)
        self.status = "delivered"
        self.assertEqual((retry(), retry()), ([CARD] * 5, [CARD] * 5))
        # One that cannot be read is no proof SQLite's leftover part asks anything.
        forms.unlink()
        forms.mkdir()
        self.assertEqual((self.look(CLIPPED)["word"], self.card_pass()), ("working", [CARD] * 5))

    def form_gap(self):
        plain = opencode._plain

        def unreadable(path):
            if path.name == "forms.json":
                raise OSError(f"{path}: busy")
            return plain(path)

        with patch.object(opencode, "_plain", unreadable):
            return self.look(CLIPPED)["word"], self.card_pass()

    def test_form_group_read_error(self):
        opencode.launched(SEAT, self.root, SESSION)
        forms = opencode.path_for(config.session_record(SEAT)) / "forms.json"
        self.write_hook("UserPromptSubmit")
        shape = {"id": "frm_shape", "text": "Which shape?", "at": self.now}
        color = {"id": "frm_color", "text": "Which color?", "at": self.now + 0.5}
        size = dict(color, id="frm_size")

        def check(posts, *listed, opened=None):
            forms.write_text(json.dumps({SESSION: listed}))
            self.assertEqual(self.look(CLIPPED)["reason"], listed[0]["text"])
            if opened:
                forms.write_text(json.dumps({SESSION: [*listed, opened]}))
            self.assertEqual(self.card_pass(), [CARD] * posts)
            self.assertEqual(self.form_gap(), ("working", [CARD] * posts))

        self.status = "pending"
        check(1, shape, color)
        self.status = "delivered"
        check(2, shape, color)
        check(2, shape, color)
        check(2, color, shape)
        check(2, color)
        check(3, shape, color, size)
        check(3, size, shape)
        check(4, shape, dict(size, at=self.now))
        check(5, color)    # only the last delivery counts
        check(6, color, opened=shape)
        check(6, color)    # the partial card still asked for the same sole form
        check(7, shape, color)
        # A form opening between look and send leaves a partial card, which asked for the forms it
        # names all the same. Only delivery supersedes the group.
        self.status = "pending"
        check(8, shape, color, opened=size)
        check(8, shape, color)
        self.status = "delivered"
        check(9, shape, color, opened=size)
        check(9, shape, color)
        check(10, shape, size)    # one new id in a group of the same size
        check(11, color)
        for posts, listed in ((12, (color, shape)), (13, (shape, color))):
            check(posts, *listed, opened=size)
            check(posts, color)

    def test_form_read_error(self):
        """A sole form Discord took, seen again after a read of its unchanged list failed, is no
        news; another id with the same text, the same id asked afresh, or a form read beside
        another, is.  A form's delivery leaves the SQLite question's on record."""
        opencode.launched(SEAT, self.root, SESSION)
        forms = opencode.path_for(config.session_record(SEAT)) / "forms.json"
        gap = self.form_gap
        self.write_hook("UserPromptSubmit")

        def put(*listed):
            forms.write_text(json.dumps({SESSION: [{"id": fid, "text": "Which size?", "at": when} for fid, when in listed]}))

        def ask(fid, at):
            put((fid, at))
            return self.look(CLIPPED)["word"], self.card_pass()

        self.status = "pending"
        at = self.now
        self.assertEqual((ask("frm_a", at), gap()), (("needs you", [CARD]), ("working", [CARD])))
        # Readable again, the card Discord did not take goes out once more; one it took, never.
        self.status = "delivered"
        for fid, when, sent in (("frm_a", at, 2), ("frm_b", at, 3), ("frm_b", at + 1, 4)):
            self.assertEqual((ask(fid, when), gap(), ask(fid, when), gap()),
                             (("needs you", [CARD] * sent), ("working", [CARD] * sent)) * 2)
        put(("frm_b", at + 1), ("frm_c", at))
        self.assertEqual(self.look(CLIPPED)["word"], "needs you")
        put(("frm_b", at + 1), ("frm_d", at))
        self.assertEqual(self.card_pass(), [CARD] * 5)
        # Read alone when its card went out, frm_e is a sole form, though the look saw frm_f too.
        self.assertEqual(gap(), ("working", [CARD] * 5))
        put(("frm_e", at), ("frm_f", at))
        self.assertEqual(self.look(CLIPPED)["word"], "needs you")
        put(("frm_e", at))
        self.assertEqual((self.card_pass(), gap(), ask("frm_e", at)),
                         ([CARD] * 6, ("working", [CARD] * 6), ("needs you", [CARD] * 6)))
        # A list in no shape the plugin writes falls back to SQLite's call, delivered before frm_g.
        self.write_db(OPEN)
        for listed, word, sent in (([], "working", 6), (1, "needs you", 7), ([], "working", 7),
                                   ([{"id": "frm_g", "text": "Which edge?", "at": at}], "needs you", 8),
                                   ([], "working", 8), (1, "needs you", 8)):
            forms.write_text(json.dumps({SESSION: listed}))
            self.assertEqual((self.look(CLIPPED)["word"], self.card_pass()), (word, [CARD] * sent))

    def test_a_form_unread_between_two_ticks_waits_its_minute_again(self):
        """One question past any gap, its list unread by the plugin (None) or a look (""), its alert
        waiting, refused (and then no sooner than its retry is due) or out."""
        opencode.launched(SEAT, self.root, SESSION)
        forms = opencode.path_for(config.session_record(SEAT)) / "forms.json"
        notify.terminal_notice.return_value = True
        self.write_hook("UserPromptSubmit")
        for at, read, sent in ((0, 0, 0), (30, "", 0), (31, 0, 0), (60, None, 0), (61, 61, 0), (120, 61, 0), (121, 61, 1),
                               (176, "", 1), (181, 61, 1), (240, 61, 1), (241, 61, 2), (300, 300, 2), (360, 300, 2),
                               (420, 300, 2), (421, 300, 3), (450, None, 3), (451, 451, 3), (900, 451, 3)):
            self.now, self.status = 10_000 + at, "delivered" if at == 421 else "pending"
            forms.write_text(json.dumps({SESSION: [dict(id="frm_a", text="Size?", at=10_000, read=read and 10_000 + read)]}))
            with patch.object(opencode, "_plain", side_effect=OSError) if read == "" else nullcontext():
                word = self.look(CLIPPED, advance=0)["word"]
            read == "" or self.card_pass(advance=0)
            with patch.object(watch.time, "time", return_value=self.now):
                notify.retry_pending()
            self.assertEqual((word, len(self.posts)), ("needs you" if isinstance(read, int) else "working", sent), at)
        notify.terminal_notice.assert_called_once()

    def test_a_form_past_a_gap_alerts_only_for_what_it_asks_anew(self):
        """Whoever could not read the list, over an ended turn too, or OpenCode's database asking on
        while it is torn, and Discord off or on: a question rings and posts once, a minute after it
        could be read; one beside it or asked afresh, again."""
        opencode.launched(SEAT, self.root, SESSION)
        forms = opencode.path_for(config.session_record(SEAT)) / "forms.json"
        notify.terminal_notice.return_value = True
        self.write_hook("Stop", at=9_999.0)
        self.write_db(OPEN)

        def step(advance, listed, alerts, gap=()):
            read = None if "plugin" in gap else self.read
            forms.write_text("" if "torn" in gap else json.dumps(
                {SESSION: [dict(form, read=max(form["at"], read) if read else read) for form in listed]}))
            for who, act in (("look", lambda: self.look(CLIPPED, advance=advance)), ("tick", lambda: self.card_pass(advance=0))):
                with patch.object(opencode, "_plain", side_effect=OSError) if who in gap else nullcontext():
                    act()
            self.assertEqual((len(self.posts), notify.terminal_notice.call_count), (alerts, alerts), (gap, listed))

        alerts = 0
        for self.status in ("disabled", "delivered"):
            for gap in (("plugin",), ("look",), ("tick",), ("look", "tick"), ("torn",)):
                self.read = self.now
                size = {"id": f"frm_{alerts}", "text": "Size?", "at": self.now}
                for asked in ([size], [size, dict(size, id="frm_beside")], [dict(size, at=self.now + 500)]):
                    for advance, failed, out in ((0, (), 0), (50, gap, 0), (10, (), 0), (59, (), 0), (1, (), 1),
                                                 (60, gap, 1), (10, (), 1), (60, (), 1), (1, gap, 1)):
                        step(advance, asked, alerts + out, failed)
                        if "plugin" in failed:
                            self.read = self.now + 10
                    alerts += 1

    def test_an_alert_past_a_gap_goes_on_as_it_was_for_the_forms_still_open(self):
        """One waiting for its webhook still does; a form opened beside those left is no news, and
        one that closed, asked afresh, is."""
        opencode.launched(SEAT, self.root, SESSION)
        forms = opencode.path_for(config.session_record(SEAT)) / "forms.json"
        self.write_hook("UserPromptSubmit")
        form = lambda key, at, read=None: {"id": "frm_" + key, "text": f"Which {key}?", "at": 10_000 + at, "read": read and 10_000 + read}
        size, color = form("size", 0, 0), form("color", 0, 0)
        unread, again, later = (form("color", 0, read) for read in (None, 140, 220))
        hook = "https://example.invalid/hook"
        for at, place, status, listed, posts in (
                (0, hook, "pending", [size, color], 0), (60, hook, "pending", [size, color], 1),
                (120, "", "disabled", [size, color], 1), (130, "", "disabled", [unread], 1), (140, "", "disabled", [again], 1),
                (200, "", "disabled", [again], 1), (201, hook, "delivered", [again], 2), (210, hook, "delivered", [unread], 2),
                (220, hook, "delivered", [later], 2), (280, hook, "delivered", [later], 2),
                (282, hook, "delivered", [later, form("edge", 281, 281)], 2), (290, hook, "delivered", [form("size", 290, 290)], 2),
                (349, hook, "delivered", [form("size", 290, 290)], 2), (350, hook, "delivered", [form("size", 290, 290)], 3)):
            self.now, self.status = 10_000 + at, status
            forms.write_text(json.dumps({SESSION: listed}))
            with patch.object(notify, "webhook", return_value=place):
                self.look(CLIPPED, advance=0)
                self.card_pass(advance=0)
                with patch.object(watch.time, "time", return_value=self.now):
                    notify.retry_pending()
            self.assertEqual(len(self.posts), posts, at)

    def test_sole_retry(self):
        """A sole SQLite question's card Discord has not taken goes out late, by either path, only
        while the card decision names that same question: not for another drawn in its place, nor while
        none can be read."""
        opencode.launched(SEAT, self.root, SESSION)
        seat = {"name": SEAT, "attached": False}

        def ask(key):
            self.write_db([OPEN[0], (SESSION, "assistant", 10_001_000, {"content": []},
                                     (tool_part("running", 10_001_000, f"Which {key}?", call_id="call_" + key),))])
            return self.look(CLIPPED)["reason"]

        def retry():        # long past any backoff
            self.now += notify.RETRY_BACKOFF[-1]
            with patch.object(watch.time, "time", return_value=self.now), patch.object(orch, "listing", return_value=[seat]):
                notify.retry_pending(log=lambda _: None)
            return list(self.posts)

        def resend(wait=notify.CARD_WAIT):       # an enqueue cut short before the card was marked sent
            notify._card_write(SEAT, {**notify._card_read(SEAT), "sent": False})
            self.now += notify.RETRY_BACKOFF[-1]
            with patch.object(watch.time, "time", return_value=self.now):
                notify.transition(SEAT, now=self.now, seat=seat, wait=wait)
            return list(self.posts)

        self.status = "pending"
        self.write_hook("UserPromptSubmit", at=10_000.0)
        self.assertEqual((ask("size"), self.card_pass(advance=0), self.card_pass()), ("Which size?", [], [CARD]))
        self.assertEqual((ask("color"), retry(), resend(wait=0)), ("Which color?", [CARD], [CARD]))
        self.assertEqual(ask("size"), "Which size?")
        with patch.object(sqlite3, "connect", functools.partial(sqlite3.connect, timeout=0)), \
                closing(sqlite3.connect(self.db, isolation_level=None)) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            self.assertEqual((retry(), resend()), ([CARD], [CARD]))
        self.assertEqual((retry(), resend()), ([CARD] * 2, [CARD] * 3))
        # A decision that fails outright holds back this card alone, and no rule dropping it:
        # the pass goes on, and an install since drops the card on that same pass, as it would any.
        with patch.object(watch, "session_state", side_effect=[RecursionError, TypeError]):
            self.assertEqual(retry(), [CARD] * 3)
            (config.STATE / "installed-at").write_text(str(self.now))
            self.assertEqual(retry(), [CARD] * 3)
        event = notify._read_event(notify._card_key(notify._card_read(SEAT)["episode"]))
        self.assertEqual((event["status"], event.get("error")), ("disabled", "queued before the agentkit running now was installed"))

    def test_sole_pending_replaced(self):
        """A new sole SQLite call in the current install replaces a pending, blocked or retired
        prior sole episode, retiring it and giving the new call its own wait and one page."""
        opencode.launched(SEAT, self.root, SESSION)
        seat = {"name": SEAT, "attached": False}

        def ask(key, at=None):
            t_ms = int((self.now + 1 if at is None else at) * 1000)
            self.write_db([OPEN[0], (SESSION, "assistant", t_ms, {"content": []},
                                     (tool_part("running", t_ms, f"Which {key}?", call_id="call_" + key),))])
            return self.look(CLIPPED)["reason"]

        def retry():
            self.now += notify.RETRY_BACKOFF[-1]
            with patch.object(watch.time, "time", return_value=self.now), patch.object(orch, "listing", return_value=[seat]):
                notify.retry_pending(log=lambda _: None)
            return list(self.posts)

        self.status = "pending"
        self.write_hook("UserPromptSubmit", at=10_000.0)
        self.assertEqual((ask("size", 10_001.0), self.card_pass(advance=0), self.card_pass()), ("Which size?", [], [CARD]))
        size_key = notify._card_key(notify._card_read(SEAT)["episode"])
        # Same call id is never a replacement, even with a newer timestamp.
        self.assertEqual((ask("size", self.now + 1), self.card_pass(advance=0), self.card_pass()),
                         ("Which size?", [CARD], [CARD]))
        self.assertEqual(notify._read_event(size_key)["status"], "pending")
        # Distinct sole call on the same DB and conversation retires Size and gets its own wait.
        self.assertEqual((ask("color"), retry()), ("Which color?", [CARD]))
        self.assertEqual(self.card_pass(advance=0), [CARD])
        self.assertEqual((notify._read_event(size_key)["status"], notify._read_event(size_key).get("error")),
                         ("disabled", notify.RETIRED_ERROR))
        self.assertEqual((self.card_pass(advance=notify.CARD_WAIT - 1), retry()), ([CARD], [CARD]))
        self.status = "delivered"
        self.assertEqual((self.card_pass(advance=1), self.card_pass(), retry()),
                         ([CARD, CARD], [CARD, CARD], [CARD, CARD]))
        # Blocked, interrupted-unsent and interrupted-after-retire episodes all replace cleanly.
        for key, status, sent, retired in (("shape", "blocked", True, False),
                                           ("edge", "pending", False, False),
                                           ("trim", "pending", True, True)):
            self.status = status
            had = len(self.posts)
            self.assertEqual((ask("pre_" + key), self.card_pass(advance=0), self.card_pass()),
                             (f"Which pre_{key}?", [CARD] * had, [CARD] * (had + 1)))
            card = notify._card_read(SEAT)
            prev_key = notify._card_key(card["episode"])
            if not sent:
                notify._card_write(SEAT, {**card, "sent": False})
            if retired:
                notify._retire(card)
            self.status = "delivered"
            self.assertEqual((ask(key), self.card_pass(advance=0),
                              self.card_pass(advance=notify.CARD_WAIT - 1), self.card_pass(advance=1), self.card_pass()),
                             (f"Which {key}?", [CARD] * (had + 1), [CARD] * (had + 1),
                              [CARD] * (had + 2), [CARD] * (had + 2)))
            self.assertEqual((notify._read_event(prev_key)["status"], notify._read_event(prev_key).get("error")),
                             ("disabled", notify.RETIRED_ERROR))
        # A question already standing before the current install is not new; one at/after it is.
        self.status = "pending"
        had = len(self.posts)
        self.assertEqual((ask("old_first"), self.card_pass(advance=0), self.card_pass()),
                         ("Which old_first?", [CARD] * had, [CARD] * (had + 1)))
        old_key = notify._card_key(notify._card_read(SEAT)["episode"])
        boundary = self.now + 10
        with patch.object(notify, "installed_at", return_value=boundary):
            self.assertEqual((ask("pre_install", boundary - 1), self.card_pass(advance=0), self.card_pass()),
                             ("Which pre_install?", [CARD] * (had + 1), [CARD] * (had + 1)))
            self.assertEqual(notify._read_event(old_key)["status"], "pending")
            self.status = "delivered"
            self.assertEqual((ask("post_install", boundary), self.card_pass(advance=0),
                              self.card_pass(advance=notify.CARD_WAIT - 1), self.card_pass(advance=1)),
                             ("Which post_install?", [CARD] * (had + 1), [CARD] * (had + 1), [CARD] * (had + 2)))
            self.assertEqual((notify._read_event(old_key)["status"], notify._read_event(old_key).get("error")),
                             ("disabled", notify.RETIRED_ERROR))
        # An upgrade-dropped event keeps its policy and is not replaced.
        self.status = "pending"
        had = len(self.posts)
        self.assertEqual((ask("pre_drop"), self.card_pass(advance=0), self.card_pass()),
                         ("Which pre_drop?", [CARD] * had, [CARD] * (had + 1)))
        drop_boundary = self.now + 10
        with patch.object(notify, "installed_at", return_value=drop_boundary):
            self.assertEqual(retry(), [CARD] * (had + 1))
            self.status = "delivered"
            self.assertEqual((ask("after_drop", drop_boundary + 1), self.card_pass(advance=0), self.card_pass()),
                             ("Which after_drop?", [CARD] * (had + 1), [CARD] * (had + 1)))
        # An explicit notify command leaves a pending sole episode alone and never pages early with wait=0.
        self.write_db([OPEN[0], (SESSION, "assistant", int((self.now + 1) * 1000), {"content": []},
                                 (tool_part("completed", int((self.now + 1) * 1000), "Done?", call_id="call_done",
                                            metadata={"answers": [["Red"]]}),))])
        self.assertEqual(self.look(WORKING)["word"], "working")
        self.card_pass(advance=0)
        self.status = "pending"
        had = len(self.posts)
        self.assertEqual((ask("cmd_old"), self.card_pass(advance=0), self.card_pass()),
                         ("Which cmd_old?", [CARD] * had, [CARD] * (had + 1)))
        old_card = notify._card_read(SEAT)
        old_key = notify._card_key(old_card["episode"])
        self.assertEqual(ask("cmd_new"), "Which cmd_new?")
        self.status = "delivered"
        with patch.object(watch.time, "time", return_value=self.now), \
                patch.object(orch, "listing", return_value=[seat]), \
                patch.object(orch, "find", return_value=seat), \
                patch.object(watch, "pane_text", return_value=CLIPPED):
            self.assertEqual(notify.main(["needs", "Can you check this?", "--session", SEAT]), 0)
        self.assertEqual((len(self.posts), notify._card_read(SEAT)["episode"],
                          notify._read_event(old_key)["status"]),
                         (had + 1, old_card["episode"], "pending"))
        self.assertEqual((self.card_pass(advance=0), self.card_pass(advance=notify.CARD_WAIT - 1),
                          self.card_pass(advance=1)),
                         ([CARD] * (had + 1), [CARD] * (had + 1), [CARD] * (had + 2)))
        self.assertEqual((notify._read_event(old_key)["status"], notify._read_event(old_key).get("error")),
                         ("disabled", notify.RETIRED_ERROR))

    def test_form_text(self):
        """Forms closing between the look and a due card pass leave the card to the first still open."""
        opencode.launched(SEAT, self.root, SESSION)
        forms = opencode.path_for(config.session_record(SEAT)) / "forms.json"
        set_forms = lambda *keys: forms.write_text(json.dumps({SESSION: [
            {"id": "frm_" + key, "text": f"Which {key}?", "at": self.now} for key in keys]}))
        self.write_hook("UserPromptSubmit")
        for closed in ((), ("brand",)):
            set_forms("size")
            self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass(advance=0)), ("Which size?", []))
            set_forms(*closed)
            self.assertEqual(self.card_pass(), [])
        set_forms("shape", "edge")
        self.assertEqual((self.look(CLIPPED)["reason"], self.card_pass(advance=0)), ("Which shape?", []))
        set_forms("edge")
        self.assertEqual(self.card_pass(), [CARD])
        card = notify._card_read(SEAT)
        self.assertEqual((notify._read_event(notify._card_key(card["episode"]))["text"], card["displayed"]["ids"]),
                         ("Which edge?", ["frm_edge"]))
        # A launch no longer publishing forms keeps the look's question while SQLite still asks one.
        forms.unlink()
        self.write_db(OPEN)
        self.assertEqual(watch.session_state(SEAT, now=self.now, session={"name": SEAT, "attached": False}, cfg=self.cfg,
                                             auth_out={}, gh_out={}, token_out={}, card=True)["word"], "needs you")

    def test_answerable_across_tabs(self):
        opencode.launched(SEAT, self.root, SESSION)
        forms = opencode.path_for(config.session_record(SEAT)) / "forms.json"
        finished = (FIX / "opencode-cursor-prompt-pane.txt").read_text(encoding="utf-8")
        set_forms = lambda *xs: forms.write_text(json.dumps({SESSION: [{"id": i, "text": t, "at": a} for i, t, a in xs]}))
        seat = {"name": SEAT, "attached": False}
        state = lambda card=False: watch.session_state(SEAT, now=self.now, session=seat, cfg=self.cfg,
                                                       auth_out={}, gh_out={}, token_out={}, card=card)
        self.write_hook("UserPromptSubmit", at=10_000.0)
        self.write_db(OPEN)
        set_forms(("frm_1", "Which color?", 10_000.5))
        first = self.look(CLIPPED, attached=True)
        self.assertEqual((first["word"], first["reason"]), ("needs you", "Which color?"))
        self.assertEqual(self.card_pass(attached=True, advance=notify.CARD_WAIT + 5), [])
        self.assertEqual(self.card_pass(attached=False, advance=1), [])
        self.assertEqual(self.card_pass(attached=False, advance=notify.CARD_WAIT), [CARD])
        for pane in (finished, "", CLIPPED):
            got = self.look(pane, looked=pane == finished)
            self.assertEqual((got["word"], got["reason"], got["since"]), ("needs you", "Which color?", first["since"]))
            if pane == finished:
                with patch.object(watch.time, "time", return_value=self.now):
                    self.assertEqual((watch.seat_read(SEAT)["state"], watch.at_prompt(seat, cfg=self.cfg, pane=finished),
                                      watch.asking(SEAT, "opencode", finished), watch.unseen(SEAT, "opencode", finished)),
                                     ("at_prompt", False, False, False))
            self.assertEqual(self.card_pass(), [CARD])
        set_forms()
        self.assertEqual((self.look(WORKING)["word"], self.card_pass()), ("working", [CARD]))
        # Closure while viewing the other composer ends the extra needs you at once.
        set_forms(("frm_2", "Which size?", self.now + 0.5))
        self.assertEqual((self.look(CLIPPED)["word"], self.look(finished, looked=True)["reason"]), ("needs you", "Which size?"))
        set_forms()
        self.assertEqual((watch.unseen(SEAT, "opencode", finished), state()["word"],
                          self.card_pass(), self.look(finished)["word"]), (True, "working", [CARD], "working"))
        # The leading form can close between the look and the card poll, in either tab.
        shape = ("frm_3", "Which shape?", self.now + 0.2)
        edge = ("frm_4", "Which edge?", self.now + 0.5)
        set_forms(("frm_first", "Which size?", self.now + 0.1), shape, edge)
        self.assertEqual(self.look(CLIPPED)["reason"], "Which size?")
        set_forms(shape, edge)
        self.assertEqual(state(True)["question_ids"], ["frm_3", "frm_4"])
        self.assertEqual(self.look(finished, looked=True)["reason"], "Which shape?")
        set_forms(("frm_new", "Which shade?", self.now + 0.7), edge)
        self.assertEqual(state(True)["question_ids"], ["frm_4"])
        self.assertEqual((watch.unseen(SEAT, "opencode", finished), state()["reason"], self.card_pass()),
                         (True, "Which edge?", [CARD, CARD]))
        self.assertEqual(notify._read_event(notify._card_key(notify._card_read(SEAT)["episode"]))["text"], "Which edge?")
        set_forms(edge)
        self.assertEqual(self.look("")["reason"], "Which edge?")
        saved = watch.seat_read(SEAT)
        self.assertEqual((saved["state"], saved["hooked"], watch._cut_line(self.cfg, SEAT)), ("asking", "asking", watch.ASKED_LINE))
        self.assertEqual((self.look(finished)["word"], watch.seat_read(SEAT)["reason"]), ("needs you", "Which edge?"))
        set_forms(("frm_5", "Which brand?", self.now + 0.5))
        self.assertEqual(state()["word"], "working")
        set_forms()
        self.assertEqual(self.look(finished)["word"], "working")

    def test_only_the_recorded_conversation_can_end_the_question(self):
        (self.root / ".agentkit").mkdir()
        (self.root / ".agentkit/state").symlink_to(config.STATE, target_is_directory=True)
        env = dict(os.environ, **opencode.launched(SEAT, self.root, SESSION), AGENTKIT_SESSION=SEAT, TMUX="")
        env.pop("PYTHONPATH", None)
        env["PYTHONSAFEPATH"] = "1"
        receipt = opencode.path_for(config.session_record(SEAT)) / "session"
        self.write_db(OPEN)
        driver = """
import {execFileSync} from "node:child_process";
const {seatFact} = await import(process.argv[1]);
const [hook, sessionID, end] = process.argv.slice(2);
const fact = seatFact({type: "session.execution." + end, data: {sessionID}});
if (fact) execFileSync(hook, [], {input: JSON.stringify(fact)});
"""
        command = ["node", "--input-type=module", "-e", driver,
                   REPO / "hooks/opencode-seat/index.js", REPO / "hooks/seat-state.sh"]
        for saved, end in ((SESSION, "succeeded"), (None, "succeeded"), (OTHER, "interrupted")):
            with self.subTest(receipt=saved, end=end):
                if saved:
                    receipt.write_text(saved)
                else:
                    receipt.unlink()
                self.write_hook("UserPromptSubmit")
                self.assertEqual(self.look(CLIPPED, advance=6)["word"], "needs you")
                for sid, event, word in ((OTHER, "succeeded", "needs you"), (SESSION, end, "idle")):
                    subprocess.run([*command, sid, event], env=env, check=True)
                    self.assertEqual(self.look(CLIPPED)["word"], word)

    def test_queued_after_ended(self):
        """The forms the launch's plugin lists are the whole answer: a prompt queued after an
        interrupt leaves opencode.db's question part running, and that asks nothing."""
        env = dict(os.environ, **opencode.launched(SEAT, self.root, SESSION))
        plugin = ["node", "--input-type=module", "-e", FORMS, str(REPO / "hooks/opencode-seat/index.js")]
        self.write_db(OPEN)
        self.write_hook("UserPromptSubmit")
        self.assertEqual(self.look(CLIPPED)["word"], "needs you")    # no list yet: opencode.db's part
        created = lambda fid, question, sid=SESSION: {"type": "form.created", "data": {"form": form(fid, question, sid)}}
        settled = lambda how, sid=SESSION: {"type": "form." + how, "data": {"sessionID": sid}}
        receipt = opencode.path_for(config.session_record(SEAT)) / "session"
        follow = lambda sid: (config.update_session(SEAT, conversation=sid), receipt.write_text(sid))
        with subprocess.Popen(plugin, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as node:
            watchdog = threading.Timer(60, node.kill)
            watchdog.start()
            self.addCleanup(watchdog.cancel)

            def step(**given):
                node.stdin.write(json.dumps({"now": self.now + 0.5, **given}) + "\n")
                node.stdin.flush()
                self.assertEqual(node.stdout.readline(), "ok\n")
                got, fact = self.look(CLIPPED), watch.seat_fact(SEAT, "opencode")
                return got["word"], fact["text"], fact.get("question_ids"), fact["at"]

            # The reloaded setup's read waits for the unloaded one's, late with a stale form: known empty.
            self.assertEqual(step(release=[form("frm_stale", "Which old?")])[:3], ("working", "", None))
            self.assertEqual(step(lists={SESSION: [form("frm_first", "Which color?")]},
                                  event=created("frm_first", "Which color?")),
                             ("needs you", "Which color?", ["frm_first"], self.now - 0.5))
            # Esc ends the turn, and a prompt queued behind it replaces that end fact.
            self.write_hook("Interrupt")
            self.assertEqual(step(lists={SESSION: []}, event=settled("cancelled"))[0], "idle")
            self.write_hook("UserPromptSubmit")
            self.assertEqual(self.look(CLIPPED)["word"], "working")
            second, third = form("frm_second", "Which size?"), form("frm_third", "Which shape?")
            self.assertEqual(step(lists={SESSION: [second]}, event=created("frm_second", "Which size?")),
                             ("needs you", "Which size?", ["frm_second"], asked := self.now - 0.5))
            self.assertEqual(step(lists={SESSION: [second, third]}, event=created("frm_third", "Which shape?")),
                             ("needs you", "Which size?", ["frm_second", "frm_third"], asked))
            mine = ("needs you", "Which shape?", ["frm_third"], self.now - 0.5)    # first seen just now
            self.assertEqual(step(lists={SESSION: [third]}, event=settled("replied")), mine)
            # Another conversation's form is not this seat's to answer.
            other = form("frm_other", "Which tab?", OTHER)
            self.assertEqual(step(lists={OTHER: [other]}, event=created("frm_other", "Which tab?", OTHER)), mine)
            # The seat follows OTHER, back, and OTHER again while SESSION's read is slow: that read lands
            # late, and OTHER's form keeps its first sight past failed reads of its list or its file.
            follow(OTHER)
            theirs = ("needs you", "Which tab?", ["frm_other"], self.now + 0.5)
            self.assertEqual(step(tick=True), theirs)
            follow(SESSION)
            self.assertEqual(step(lists={SESSION: "held"}, tick=True), mine)
            follow(OTHER)
            self.assertEqual(step(lists={OTHER: [None, other]}, tick=True), theirs)
            self.assertEqual(step(release=[]), theirs)
            self.assertEqual(step(lists={OTHER: {}}, tick=True)[:3], ("working", "", None))
            (receipt.parent / "forms.json").write_text("")
            self.assertEqual(step(lists={OTHER: [other]}, tick=True), theirs)
            self.assertEqual(watch.seat_fact(SEAT, "opencode")["forms"][0]["read"], self.now - 0.5)
            # Reads of one session land in order: a slow one that saw the form never follows the reply.
            step(lists={OTHER: "held"}, tick=True)
            step(lists={OTHER: []}, event=settled("replied", OTHER))
            self.assertEqual(step(release=[other])[:3], ("working", "", None))
            # A nested OpenCode inherits the receipt, never the claim.
            nested = subprocess.run(plugin, env=env, input=json.dumps({"now": self.now, "lists": {OTHER: [other]},
                                    "release": [], "tick": True}) + "\n", capture_output=True, text=True, timeout=30)
            self.assertEqual(nested.stdout, "ok\n", nested.stderr)
            self.assertEqual(self.look(CLIPPED)["word"], "working")

    def test_inline_parts_without_session_part_table_read_needs_you(self):
        self.write_hook("UserPromptSubmit", at=10_000.0)
        self.write_db([(SESSION, "user", 10_000_000, {"text": "Pick."}, ()),
                       (SESSION, "assistant", 10_001_000, {"content": [tool_part("running", 10_005_000)]}, ())], with_parts=False)
        self.assertEqual((self.look(CLIPPED)["word"], watch.seat_read(SEAT)["reason"]), ("needs you", "Which color?"))

    def test_other_session_stale_data_and_quoted_draft_never_alert(self):
        self.write_hook("UserPromptSubmit", at=10_000.0)
        for rows in (
            [(SESSION, "user", 10_000_000, {"text": "Run."}, ()), (OTHER, "assistant", 10_001_000, {"content": []}, (tool_part(),))],
            [*OPEN, (SESSION, "idle", 10_006_000, {"outcome": "succeeded"}, ())],
            [*OPEN, (SESSION, "assistant", 10_006_000, {"content": [{"type": "text", "text": "Done."}]}, ())],
        ):
            self.write_db(rows)
            self.assertEqual(self.look(CLIPPED)["word"], "working")
        self.write_db(OPEN)
        for event, kind, want in (("Stop", "background", "working"), ("Stop", "", "idle"), ("Interrupt", "", "idle")):
            self.write_hook(event, at=10_006.0, kind=kind)
            self.assertEqual(self.look(CLIPPED)["word"], want)
        self.write_hook(None)
        config.update_session(SEAT, launched=10_006.0)
        self.assertEqual(self.look(CLIPPED)["word"], "idle")
        self.write_db([(SESSION, "user", 10_000_000, {"text": "Draft."}, ())])
        for pane in (CLIPPED, QUOTED_DRAFT):
            self.assertEqual(self.look(pane)["word"], "idle")
            self.assertEqual(self.card_pass(attached=False), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
