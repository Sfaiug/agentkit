"""An open native OpenCode `question` tool part reads `needs you` until submitted or dismissed."""

from contextlib import closing
import json, os, sqlite3, subprocess, unittest
from unittest.mock import patch

from fixtures.sandbox import REPO, Sandbox
from agentkit import config, notify, orch, record, watch
from agentkit.harness import opencode

SEAT, SESSION, OTHER = "fix-api", "ses_0fa1c2d3e4ffAcmeLive", "ses_0fa1c2d3e4ffAcmeOther"
CARD = "🙋 Needs you · " + SEAT
FIX = REPO / "tests/fixtures"
WORKING = (FIX / "opencode-working-pane.txt").read_text(encoding="utf-8")
PROMPT = (FIX / "opencode-prompt-pane.txt").read_text(encoding="utf-8")
CLIPPED = "  ┃  Questions\n  ┃\n  ┃  3. Use ╹▀▀▀ as the left edge.\n"
QUOTED_DRAFT = ("  ┃\n  ┃  Questions\n  ┃  3. Use ╹▀▀▀ as the left edge.\n  ┃\n"
                "  ┃  Build auto · mimo-v2.6-pro MiMo · high\n  ╹" + "▀" * 40 + "\n")
SCHEMA = ("CREATE TABLE session_v2 (id TEXT PRIMARY KEY, parent_id TEXT, time_updated INTEGER);"
          "CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, type TEXT NOT NULL,"
          " seq INTEGER NOT NULL, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL, data TEXT NOT NULL);")
PARTS = ("CREATE TABLE session_part (message_id TEXT NOT NULL, session_id TEXT NOT NULL, ordinal INTEGER NOT NULL,"
         " type TEXT NOT NULL, call_id TEXT, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL,"
         " data TEXT NOT NULL, PRIMARY KEY (message_id, ordinal));")


def tool_part(status="running", at_ms=10_005_000, question="Which color?", **extra):
    state = {"status": status, "input": {"questions": [{"header": "color", "question": question, "multiple": False,
        "options": [{"label": "Red", "description": "Choose Red"}, {"label": "Blue", "description": "Choose Blue"}]}]},
        "metadata": {}, **extra}
    timing = {"created": at_ms - 13, "ran": at_ms, **({"completed": at_ms + 500} if status != "running" else {})}
    return {"type": "tool", "id": "call_acme", "name": "question", "executed": status != "running", "state": state, "time": timing}


OPEN = [(SESSION, "user", 10_000_000, {"text": "Pick."}, ()),
        (SESSION, "assistant", 10_001_000, {"content": []}, (tool_part(),))]


class OpencodeLiveQuestions(Sandbox):
    def setUp(self):
        super().setUp()
        self.db = self.root / ".local/share/opencode/opencode.db"
        self.db.parent.mkdir(parents=True, exist_ok=True)
        self.posts, self.now = [], 10_000.0
        config.save_session(self.cfg, SEAT, "mimo", ["astra"],
                            {"cwd": str(self.root), "conversation": SESSION, "launched": 9990.0})

        def post(payload, _files, _message, receipt):
            self.posts.append(payload["content"])
            receipt.update(status="disabled", message_id=str(len(self.posts)), webhook="sink")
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

    def write_db(self, rows, *, with_parts=True):
        self.db.unlink(missing_ok=True)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executescript(SCHEMA + (PARTS if with_parts else ""))
            for seq, (sid, kind, at_ms, data, parts) in enumerate(rows):
                conn.execute("INSERT OR REPLACE INTO session_v2 VALUES (?, NULL, ?)", (sid, at_ms))
                mid = f"msg_{sid}_{seq}"
                conn.execute("INSERT INTO session_message VALUES (?, ?, ?, ?, ?, ?, ?)",
                             (mid, sid, kind, seq, at_ms, at_ms, json.dumps(data)))
                for ordinal, part in enumerate(parts):
                    conn.execute("INSERT INTO session_part VALUES (?, ?, ?, 'tool', 'call_acme', ?, ?, ?)",
                                 (mid, sid, ordinal, at_ms, at_ms, json.dumps(part)))

    def look(self, pane, *, attached=False, advance=1.0):
        self.now += advance
        seat = {"name": SEAT, "attached": attached}
        with patch.object(watch.time, "time", return_value=self.now), \
                patch.object(watch, "pane_text", return_value=pane), \
                patch.object(orch, "listing", return_value=[seat]):
            return watch.announce_state(seat, cfg=self.cfg, look=True, auth_out={}, gh_out={}, token_out={})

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
        self.assertEqual(self.look(CLIPPED)["word"], "needs you")
        quoted = finished.replace("or subscribe", "Use esc interrupt to stop an in-flight turn, or subscribe")
        self.assertNotEqual(quoted, finished)
        renamed = PROMPT.replace("fixture-workspace", "esc interrupt repro")
        self.assertNotEqual(renamed, PROMPT)
        for composer in (finished, quoted, PROMPT, renamed, QUOTED_DRAFT):
            for pane in (composer, "", "  "):
                self.assertEqual(self.look(pane)["word"], "working")
            self.assertEqual(watch.screen_state("opencode", composer)[0], "at_prompt")
            self.assertEqual(self.card_pass(), [])
            self.assertEqual(config.session_record(SEAT)["conversation"], SESSION)
            self.assertEqual(receipt.read_text(), SESSION)
            self.assertEqual(self.look(CLIPPED)["word"], "needs you")
        self.assertEqual(self.look(QUOTED_DRAFT + CLIPPED)["word"], "needs you")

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
