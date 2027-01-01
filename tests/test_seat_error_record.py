"""A seat's provider error is read from its harness's own record of the conversation.

Claude writes a failed request into the transcript as an `isApiErrorMessage` entry, Codex ends a
failed turn in its rollout with a `task_complete` whose `error` says why; a model's answer is
never such an entry.  Where a seat's harness keeps that record, the tick's stall, account, auth
and health readers classify its text, so an error wrapped over two rows is still seen, and an
answer quoting a quota -- wrapped or not, coloured or not -- is no stall and parks nothing.
Entries have the shapes the harnesses write, under invented ids; HOME is temporary, and no
model, meter, pane or process is reached.
"""

from contextlib import ExitStack
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch
from urllib.parse import quote

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, orch, run, turns, usage, watch  # noqa: E402
from agentkit.harness import SAFETY_REFUSAL, claude, codex  # noqa: E402

MODELS = {"claude": ("opus", "anthropic"), "codex": ("astra", "openai")}
AT = "2026-10-01T06:00:00.000Z"
SUBSCRIPTION_REFUSAL = (
    "Claude Code can't use your Claude subscription, usually because your plan has ended or a payment "
    "is past due · Pay or renew at https://claude.ai/settings/billing (if you just paid, try again shortly)")
ENDED = ("oauth_org_not_allowed", 403, SUBSCRIPTION_REFUSAL, "oauth_not_allowed_for_organization")
# What each kind of error the two harnesses record reads as.  The Codex refusal names its own
# deadline; the Claude one ends in its epoch, which no reader dates.
CASES = (
    ("claude", "rate_limit", 429, "Claude AI usage limit reached|1800003600", "spent"),
    ("claude", "rate_limit", 429,
     'API Error: 429 {"type":"error","error":{"type":"rate_limit_error","message":"This '
     "request would exceed your account's rate limit. Please try again later.\"}}", "limited"),
    ("claude", "authentication_failed", None, "Login expired · Please run /login", "auth"),
    ("claude", "server_error", 529,
     "API Error: 529 Overloaded. This is a server-side issue, usually temporary — try again "
     "in a moment. If it persists, check status.claude.com.", "outage"),
    ("codex", "usage_limit_exceeded", None,
     "You've hit your usage limit. Visit https://chatgpt.com/codex/settings/usage to purchase "
     "more credits or try again at Oct 3rd, 2027 10:32 PM.", "spent"),
    ("codex", {"response_too_many_failed_attempts": {"http_status_code": 429}}, None,
     "exceeded retry limit, last status: 429 Too Many Requests", "limited"),
    ("codex", "other", None,
     "Your access token could not be refreshed because your refresh token has expired. "
     "Please log out and sign in again.", "auth"),
    ("codex", "server_overloaded", None,
     "Selected model is at capacity. Please try a different model.", "outage"),
    ("claude", "unknown", None, "The flux capacitor declined this request", "unknown"),
    ("codex", "other", None, "The flux capacitor declined this request", "unknown"),
)
DOT = "\x1b[38;5;231m\x1b[49m●\x1b[39m "
SAID = "Added handling for Usage limit reached."
# Answers quoting a quota, as each harness draws them: the reviewers' probes of
# tests/test_quota_words_bounded.py, the task's own, and rows a wrap could join into one.
ANSWERS = (
    ("claude", f"{DOT}{SAID}"), ("claude", f"{DOT}Done.\n  {SAID}"),
    ("claude", f"{DOT}Added handling for \x1b[38;5;153mUsage limit reached\x1b[39m."),
    ("claude", f"● {SAID}"), ("codex", f"• {SAID}"),
    ("codex", "• Done.\n  Added handling for usage limit reached."),
    ("claude", "● Usage limit reached is now retried."),
    ("claude", f"{DOT}Usage limit reached is now retried."),
    ("claude", "● Fixed it.\n  API Error: 429 Usage\n  limit reached is now retried."),
    ("claude", "\x1b[38;5;210m● API Error: 400 Usage limit reached\x1b[39m\n\n  Request succeeded"),
    ("claude", "  ⎿  API Error: 401 Please run /login\n     Retried successfully"),
    ("codex", "  └ usage limit: 100\n    current usage: 1"),
    ("codex", "• You've hit your usage\n  limit handling is now tested."),
)


def claude_entry(kind, **fields):
    return {"parentUuid": None, "isSidechain": False, "userType": "external",
            "cwd": "/srv/acme", "sessionId": "c0ffee00-0000-4000-8000-000000000001",
            "version": "2.1.286", "gitBranch": "fix-api", "type": kind,
            "uuid": "5e1f0c2a-0000-4000-8000-00000000000a", "timestamp": AT, **fields}


def prompt(text):
    return claude_entry("user", message={"role": "user", "content": text})


def answer(text):
    return claude_entry("assistant", requestId="req_011Acme", message={
        "id": "msg_011Acme", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
        "stop_sequence": None})


def api_error(kind, status, text, code=None):
    return claude_entry("assistant", requestId="req_011Acme", error=kind, isApiErrorMessage=True,
                        apiErrorStatus=status, apiErrorCode=code, message={
                            "id": "6d1c9a52-0000-4000-8000-00000000000b", "container": None,
                            "model": "<synthetic>", "role": "assistant", "stop_details": None,
                            "stop_reason": "stop_sequence", "stop_sequence": "",
                            "type": "message", "content": [{"type": "text", "text": text}]})


# what Claude writes beside a conversation, after an error as anywhere else
BOOKKEEPING = (claude_entry("system", subtype="turn_duration", durationMs=1840, isMeta=False),
               dict(prompt("Additional rules for this workspace."), isMeta=True),
               dict(prompt("Background log is available."), isVisibleInTranscriptOnly=True),
               {"type": "last-prompt", "lastPrompt": "Fix the API", "sessionId": "c0ffee00"})


def codex_event(kind, **payload):
    return {"timestamp": AT, "type": "event_msg", "payload": {"type": kind, **payload}}


def started(turn):
    return codex_event("task_started", turn_id=turn, started_at=1800000000,
                       model_context_window=258400, collaboration_mode_kind="default")


def item(role, text):
    return {"timestamp": AT, "type": "response_item", "payload": {
        "type": "message", "id": "msg_01acme", "role": role,
        "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}]}}


def completed(turn, last=None, error=None):
    return codex_event("task_complete", turn_id=turn, last_agent_message=last,
                       **({"error": error} if error else {}), started_at=1800000000,
                       completed_at=1800000060, duration_ms=60000)


def failed(harness, kind, status, text):
    """A turn that ended on that error, in its harness's own record."""
    if harness == "claude":
        return [prompt("Fix the API."), api_error(kind, status, text), *BOOKKEEPING]
    return [started("turn-1"), item("user", "Fix the API."),
            codex_event("item_completed", item={"type": "UserMessage", "id": "item-1", "content": [
                {"type": "text", "text": "Fix the API."}]}),
            completed("turn-1", error={"message": text, "codex_error_info": kind})]


def answered(harness, text):
    """A turn that ended on the model's answer, in its harness's own record."""
    if harness == "claude":
        return [prompt("Fix the API."), answer(text), *BOOKKEEPING]
    return [started("turn-1"), item("user", "Fix the API."), item("assistant", text),
            completed("turn-1", last=text)]


def wrapped(harness, text):
    """That error as a narrow pane draws it: over rows no screen reader joins."""
    rows = textwrap.wrap(text, 28)
    return ("⎿  " if harness == "claude" else "■ ") + "\n   ".join(rows)


class SeatErrorRecord(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ak-seat-error-record-")
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, root / key.lower()))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AK_", "AGENTKIT_"))
               and k not in ("CLAUDE_CONFIG_DIR", "CODEX_HOME")}
        env.update(HOME=str(root), AK_RUN_DEPTH="0", AK_MAX_RUNS="0",
                   AGENTKIT_DISCORD_WEBHOOK="off", AGENTKIT_TMUX_SOCKET="agentkit-test",
                   PYTHONDONTWRITEBYTECODE="1")
        self.stack.enter_context(patch.dict(os.environ, env, clear=True))
        config.ensure_dirs()
        self.cfg = config.load()
        self.work = root / "acme"
        self.work.mkdir()
        self.now, self.seats = 1_800_000_000, 0
        self.stack.enter_context(patch.object(watch.time, "time", lambda: self.now))
        self.seat = {"name": "fix-api"}
        self.stack.enter_context(patch.object(orch, "sessions", lambda: [self.seat]))
        # Health also types titles and publishes bars, beyond the mocked stall nudge.
        self.stack.enter_context(patch.object(orch, "tmux_out", return_value=(0, "")))
        self.stack.enter_context(patch.object(watch, "seat_model",
                                              lambda *_: (self.harness, self.provider)))
        self.stack.enter_context(patch.object(watch, "follow_model", return_value=None))
        self.stack.enter_context(patch.object(watch, "pane_text", lambda _: self.pane))
        self.stack.enter_context(patch.object(watch, "boot_id", return_value="boot"))
        self.typed, self.marked, self.lines = [], [], []
        self.stack.enter_context(patch.object(
            watch, "type_into", side_effect=lambda _, keys, *a, **k: self.typed.append(keys) or True))
        self.stack.enter_context(patch.object(
            usage, "mark_exhausted", side_effect=lambda cfg, provider, **kw: self.marked.append(
                (provider, kw.get("until")))))
        self.stack.enter_context(patch.object(watch.notify, "shaped", return_value=0))
        self.auth = self.stack.enter_context(patch.object(watch, "record_auth"))
        self.window = self.stack.enter_context(
            patch.object(watch, "window_ends", side_effect=lambda *_: self.now + 7200))

    def record(self, harness, entries, pane):
        """A new seat of that harness, its record holding those entries and its pane that."""
        self.seats += 1
        name = self.seat["name"] = f"fix-api-{self.seats}"
        thread = f"0d9b6c1e-5a2f-4c7e-9e1a-3f2b8c4d6a{self.seats:02d}"
        model, self.provider = MODELS[harness]
        self.harness, self.pane = harness, pane
        self.typed.clear()
        self.marked.clear()
        for mock in (self.auth, self.window):
            mock.reset_mock()
        lines = "".join(json.dumps(entry) + "\n" for entry in entries)
        if harness == "claude":
            config.save_session(self.cfg, name, model, [model], {
                "cwd": str(self.work), "conversation": thread, "id_source": orch.LAUNCHER})
            slug = re.sub(r"[^A-Za-z0-9]", "-", str(self.work))
            path = self.root / ".claude/projects" / slug / f"{thread}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(lines)
            return name
        config.save_session(self.cfg, name, model, [model], {"cwd": str(self.work)})
        path = self.root / f"rollout-{thread}.jsonl"
        path.write_text(json.dumps({"timestamp": AT, "type": "session_meta", "payload": {
            "session_id": thread, "id": thread, "cwd": str(self.work), "originator": "codex_cli_rs",
            "cli_version": "0.153.4"}}) + "\n" + lines)
        receipt = codex.prepare(name, self.work, None)
        codex.capture(receipt, {"hook_event_name": "SessionStart", "source": "startup",
                                "session_id": thread, "transcript_path": str(path),
                                "cwd": str(self.work)})
        return name

    def account(self, name):
        """Two passes of the account policy over that seat, a stall's wait apart."""
        collected = {self.provider: {"provider": self.provider, "meters": [], "resets": 0}}
        with patch.object(usage, "collect", return_value=collected):
            for _ in range(2):
                watch.seat_account(self.cfg, self.seat, self.harness, self.provider, self.pane,
                                   False, self.lines.append)
                self.now += watch.STALL_WAIT

    def health(self, name):
        """Two passes of the tick's stall reading over that seat, a stall's wait apart."""
        state = watch.load_state()
        for _ in range(2):
            watch.health({}, state, False, self.lines.append)
            self.now += watch.STALL_WAIT
        return state["stalls"].get(name, {})

    def test_each_recorded_error_reads_its_outcome_and_reset(self):
        for harness, kind, status, text, outcome in CASES:
            with self.subTest(harness=harness, kind=kind, outcome=outcome):
                name = self.record(harness, failed(harness, kind, status, text),
                                   wrapped(harness, text))
                # the record's own text, its reset with it, wrapped on the pane or not
                self.assertEqual(watch.recorded_error(harness, name), text)
                word = watch.stall_mark(harness, self.pane, name, self.lines.append)
                signature = watch.auth_expired_on(harness, self.pane, name)
                self.assertEqual(bool(signature), outcome == "auth")
                self.assertEqual(word is None, outcome == "auth")
                self.account(name)
                until = turns.try_again_at(text)
                self.assertEqual(self.marked,
                                 [(self.provider, until)] if outcome == "spent" else [])
                if outcome == "spent" and harness == "codex":
                    self.assertEqual(until, datetime(2027, 10, 3, 22, 32).timestamp())
                # a bare rate limit is retried in place
                self.assertEqual(self.typed, ["continue"] if outcome == "limited" else [])
                if outcome in ("spent", "limited"):
                    self.assertIn(word, watch.quotas(harness))
                    continue
                entry = self.health(name)
                if outcome == "auth":
                    # the login verb is asked, and a login it has not passed is never typed at
                    self.assertTrue(self.auth.call_args.kwargs["fresh"])
                    self.assertEqual((self.typed, entry.get("signature")), ([], None))
                else:
                    # an outage, or an error in words no list holds, is typed at, and waits on
                    # no window
                    self.assertEqual(entry["signature"], word)
                    self.assertEqual(self.typed, [watch.keystroke(harness, self.pane)])
                    self.window.assert_not_called()
        # while a spent window the tick reads waits on it, never typing
        name = self.record("codex", failed("codex", *CASES[4][1:4]), "❯")
        self.assertTrue(self.health(name)["status"].startswith("waiting until "))
        self.assertEqual(self.typed, [])

    def test_a_safety_checks_refusal_is_told_by_its_kind_whatever_it_says(self):
        for said in (*(text for *_, text, _ in CASES), "", None):
            with self.subTest(said=said):
                name = self.record("codex", failed("codex", "cyber_policy", None, said), wrapped("codex", said or ""))
                self.assertEqual(watch.recorded_error_at("codex", name),
                                 (SAFETY_REFUSAL, datetime.fromisoformat(AT).timestamp()))
                self.assertEqual(watch.stall_mark("codex", self.pane, name, self.lines.append), SAFETY_REFUSAL)
                self.assertIsNone(watch.auth_expired_on("codex", self.pane, name))
                self.account(name)      # no limit's, so its login stays in use and nothing is typed
                self.assertEqual((self.marked, self.typed), ([], []))

    def test_a_manifest_listing_no_safety_kinds_leaves_an_error_its_own_words(self):
        for entries, said in ((failed("codex", *CASES[4][1:4]), CASES[4][3]),
                              (failed("codex", *CASES[5][1:4]), CASES[5][3]),
                              (answered("codex", "Done."), "")):
            name = self.record("codex", entries, "❯")
            for manifest in ({}, {"stall": False}, {"stall": {}}, {"stall": {"safety_kinds": "cyber_policy"}},
                             {"stall": {"safety_kinds": [None]}}):
                with self.subTest(said=said, manifest=manifest), \
                        patch.object(config, "manifest", return_value=manifest):
                    self.assertEqual(watch.recorded_error("codex", name), said)

    def test_only_a_current_subscription_refusal_says_its_code(self):
        from test_owner_words import queued_prompt

        refusal = api_error(*ENDED)
        sidechain = dict(refusal, isSidechain=True)
        for entries, expected in (
                ([refusal, *BOOKKEEPING], "\n".join(ENDED[2:])),
                ([refusal, dict(answer("Done."), isSidechain=True)], "\n".join(ENDED[2:])),
                ([dict(refusal, apiError="server_error")], SUBSCRIPTION_REFUSAL + "\nserver_error"),
                ([api_error(None, None, "A payment is past due")], "A payment is past due"),
                ([dict(refusal, type="user")], ""),
                ([refusal, prompt("continue")], ""),
                ([refusal, queued_prompt(self.now, "Check the docs next.")], ""),
                ([answer(SUBSCRIPTION_REFUSAL), sidechain], ""),
                ([refusal, answer(SUBSCRIPTION_REFUSAL)], "")):
            with self.subTest(expected=expected, last=entries[-1]["type"]):
                name = self.record("claude", entries, "❯")
                self.assertEqual(watch.recorded_error("claude", name), expected)
                self.assertEqual(watch.recorded_error("claude", name, words=True),
                                 expected.split("\n")[0])

    def test_an_owner_interrupt_stops_the_subscription_handoff(self):
        refusal = api_error(*ENDED)
        for marker in claude.INTERRUPTS:
            with self.subTest(marker=marker):
                stopped = prompt([{"type": "text", "text": marker}])
                name = self.record("claude", [refusal, stopped], "❯")
                self.assertIsNotNone(watch.interrupted_at("claude", name))
                self.assertEqual(watch.recorded_error("claude", name), "")
                self.account(name)
                self.assertEqual((self.marked, self.typed), ([], []))

    def test_a_turn_claude_started_supersedes_a_subscription_refusal(self):
        from test_harness_started_turns import CLAUDE_TURNS

        refusal = api_error(*ENDED)
        for case, turn in CLAUDE_TURNS.items():
            with self.subTest(case=case):
                marks = turn.copy()
                newer = prompt(marks.pop("text")) | marks
                name = self.record("claude", [refusal, newer], "❯")
                self.assertEqual(watch.recorded_error("claude", name), "")
                self.account(name)
                self.assertEqual((self.marked, self.typed), ([], []))

    def test_a_recorded_error_followed_by_a_newer_prompt_is_no_stall(self):
        for harness, kind, status, text, _ in CASES:
            with self.subTest(harness=harness, kind=kind):
                newer = ([prompt("continue")] if harness == "claude"
                         else [started("turn-2"), item("user", "continue")])
                name = self.record(harness, failed(harness, kind, status, text) + newer,
                                   wrapped(harness, text))
                self.assertEqual(watch.recorded_error(harness, name), "")
                self.assertIsNone(watch.stalled_on(harness, self.pane, name, self.lines.append))
                self.assertIsNone(watch.auth_expired_on(harness, self.pane, name))
                self.account(name)
                self.assertEqual((self.marked, self.typed), ([], []))
                self.assertEqual(self.health(name), {})
                self.assertEqual(self.typed, [])
                self.auth.assert_not_called()

    def gave_up(self, name):
        """The tick's state once it has asked about an hour-old error there, just now."""
        since = self.now - watch.GIVE_UP
        watch.notify.record(name, "needs", "stalled", watcher=True, source=f"stall:{name}:{since}")
        state = watch.load_state()
        state["stalls"][name] = {"since": since, "told": self.now}
        watch.save_state(state)
        return state

    def test_a_stall_s_alert_is_over_once_a_turn_has_ended_since_on_no_error(self):
        """Each row: what came after the error, the hooks of it and how long after the alert, each
        looked at as it is heard."""
        said, idle = answered, ("Notification", "idle_prompt", 70)
        outage = {"claude": CASES[3][1:4], "codex": CASES[7][1:4]}
        for harness, later, hooks, over in (
                ("claude", said("claude", "Done."), [("Stop", "", 10), idle], True),
                ("claude", failed("claude", *outage["claude"]), [("StopFailure", "", 10), idle], False),
                ("claude", failed("claude", *CASES[2][1:4]), [("StopFailure", "", 10)], False),
                ("claude", [prompt("continue")], [("StopFailure", "", 10)], False),     # not on record yet
                ("claude", [prompt("continue")], [("StopFailure", "background", 10)], False),
                # another turn has begun before the tick looks
                ("claude", said("claude", "Done.") + [prompt("Next.")],
                 [("Stop", "", 10), ("UserPromptSubmit", "", 20)], True),
                ("codex", said("codex", "Done."), [("Stop", "", 10)], True),
                # its goal's next turn, which runs no hook as it begins nor where it fails
                ("codex", [started("turn-2")], [("Stop", "", -10)], False),
                ("codex", [started("turn-2")], [("UserPromptSubmit", "", 10)], False),      # it may fail too
                ("codex", said("codex", "Done.") + failed("codex", *outage["codex"]),
                 [("Stop", "", 10)], False)):
            with self.subTest(harness=harness, hooks=hooks, later=later[-1]), patch.object(watch, "sync_title"):
                name = self.record(harness, failed(harness, *outage[harness]) + later, "❯")
                state = self.gave_up(name)
                for event, kind, at in hooks:
                    config.record_hook_fact(name, {"event": event, "kind": kind, "at": self.now + at})
                    watch.live_state(self.seat, harness, pane=self.pane, cfg=self.cfg)
                self.now += 180
                watch.health({}, state, False, self.lines.append)
                self.assertEqual((watch.notify.last(name) is None, name in state["stalls"]),
                                 (over, not over))

    def test_a_good_turn_ends_a_stall_whose_alert_a_question_replaced_and_leaves_the_question(self):
        name = self.record("claude", failed("claude", *CASES[3][1:4]) + answered("claude", "Done."), "❯")
        state = self.gave_up(name)
        watch.notify.record(name, "needs", "Which target should I deploy?")
        config.record_hook_fact(name, {"event": "Stop", "at": self.now + 10})
        self.now += 180
        with patch.object(watch, "sync_title"):
            watch.health({}, state, False, self.lines.append)
        self.assertEqual(watch.notify.last(name)["text"], "Which target should I deploy?")
        self.assertNotIn(name, state["stalls"])

    def test_a_stall_where_no_record_is_kept_is_over_by_its_hook_or_by_its_screen(self):
        """Muse draws only its composer after a refusal, which its hook alone says; Antigravity has
        no hook for a turn's end, which its screen alone shows."""
        from test_antigravity_seat_states import pane as agy
        muse = (REPO / "tests/fixtures/muse-prompt-pane.txt").read_text()
        error = "⚠ UNAVAILABLE (code 503): overloaded\nError ID: a1234"
        for harness, model, provider, looks, over in (
                ("muse", "spark", "meta", [("StopFailure", muse)], False),
                ("muse", "spark", "meta", [("Stop", muse)], True),
                ("antigravity", "gemini", "google", [(None, agy("working")), (None, agy("prompt"))], True),
                ("antigravity", "gemini", "google", [(None, agy("working")), (None, error)], False),
                ("antigravity", "gemini", "google", [(None, agy("working"))], False),
                ("antigravity", "gemini", "google", [(None, agy("prompt"))], False)):    # no turn was seen
            with self.subTest(harness=harness, looks=len(looks), over=over), patch.object(watch, "sync_title"):
                self.seats += 1
                name = self.seat["name"] = f"fix-api-{self.seats}"
                self.harness, self.provider = harness, provider
                config.save_session(self.cfg, name, model, [model], {"cwd": str(self.work)})
                watch.live_state(self.seat, harness, pane=error, cfg=self.cfg)
                state = self.gave_up(name)
                for event, self.pane in looks:
                    self.now += 180
                    if event:
                        config.record_hook_fact(name, {"event": event, "at": self.now})
                    watch.health({}, state, False, self.lines.append)
                self.assertEqual((watch.notify.last(name) is None, name in state["stalls"]),
                                 (over, not over))

    def test_an_answer_quoting_a_quota_is_no_stall_and_parks_nothing(self):
        for harness, pane in ANSWERS:
            with self.subTest(harness=harness, pane=pane):
                text = " ".join(watch.strip_sgr(pane).split())
                name = self.record(harness, answered(harness, text), pane)
                self.assertEqual(watch.recorded_error(harness, name), "")
                self.assertIsNone(watch.stalled_on(harness, pane, name, self.lines.append))
                self.assertIsNone(watch.auth_expired_on(harness, pane, name))
                self.account(name)
                self.assertEqual((self.marked, self.typed), ([], []))
                self.assertEqual(self.health(name), {})
                self.assertEqual(self.typed, [])
                self.auth.assert_not_called()
                self.window.assert_not_called()

    def test_a_goal_stalled_on_a_recorded_error_is_resumed_by_its_own_command(self):
        # the record says why the turn failed, and the screen what starts the goal again
        for kind, text in ((CASES[5][1], CASES[5][3]),
                           ("usage_limit_exceeded", "You've hit your usage limit. Try again at "
                                                    "Jan 1st, 2027 10:32 PM.")):    # passed
            with self.subTest(text=text):
                name = self.record("codex", failed("codex", kind, None, text),
                                   f"{wrapped('codex', text)}\nGoal stalled")
                self.account(name)
                self.assertEqual((self.marked, self.typed), ([], ["/goal resume"]))

    def test_without_a_record_the_screen_is_read_as_before(self):
        # a seat whose harness has not written this conversation down yet
        name = self.record("claude", [], "⎿ API Error: 429 Usage limit reached")
        for path in (self.root / ".claude/projects").rglob("*.jsonl"):
            path.unlink()
        self.assertIsNone(watch.recorded_error("claude", name))
        self.assertEqual(watch.stalled_on("claude", self.pane, name, self.lines.append),
                         "Usage limit reached")
        self.account(name)
        self.assertEqual(self.marked, [("anthropic", None)])
        # one whose record cannot be read, not even where it is
        name = self.record("claude", failed("claude", *CASES[3][1:4]), self.pane)
        with patch.object(claude, "transcript", side_effect=PermissionError(13, "denied")):
            self.assertIsNone(watch.recorded_error("claude", name))
            self.assertEqual(watch.failed_on("claude", watch.content_lines("claude", self.pane),
                                             name), ("spent", "Usage limit reached"))
        # and a harness keeping a history but reading no error in it, whose screen still says
        self.harness, self.provider, self.seat["name"] = "grokbuild", "xai", "fix-api-grok"
        thread = "0d9b6c1e-5a2f-4c7e-9e1a-3f2b8c4d6aff"
        config.save_session(self.cfg, "fix-api-grok", "grok", ["grok"], {
            "cwd": str(self.work), "conversation": thread, "id_source": orch.LAUNCHER})
        history = (self.root / ".grok/sessions" / quote(str(self.work), safe="") / thread
                   / "chat_history.jsonl")
        history.parent.mkdir(parents=True)
        history.write_text(json.dumps({"role": "user", "content": "Fix the API."}) + "\n")
        record = config.session_records()["fix-api-grok"]
        self.assertEqual(orch.harness_plugin("grokbuild").transcript(record, None, thread),
                         str(history))
        self.assertIsNone(watch.recorded_error("grokbuild", "fix-api-grok"))
        pane = "Error: quota exceeded"
        self.assertEqual(watch.failed_on("grokbuild", watch.content_lines("grokbuild", pane),
                                         "fix-api-grok"), ("spent", "quota exceeded"))
        pane = "Session expired. Run `grok login` to re-authenticate."
        self.assertTrue(watch.auth_expired_on("grokbuild", pane, "fix-api-grok"))
        self.assertTrue(watch.stuck_on("grokbuild", pane, "fix-api-grok"))

    def test_codex_error_at_reads_timestamp_only_on_a_failing_last_turn(self):
        err = {"message": "You've hit your usage limit.", "codex_error_info": "usage_limit_exceeded"}
        self.assertEqual(watch.recorded_error_at(
            "codex", self.record("codex", failed("codex", "usage_limit_exceeded", None, err["message"]), "›")),
            (err["message"], datetime.fromisoformat(AT).timestamp()))
        for bad in (None, "soon", True, ...):
            done = completed("turn-1", error=err)
            done.pop("timestamp") if bad is ... else done.update(timestamp=bad)
            self.assertEqual(watch.recorded_error_at(
                "codex", self.record("codex", [started("turn-1"), done], "›")), (err["message"], None))
        for harness, entries, want in (
                ("codex", failed("codex", "usage_limit_exceeded", None, err["message"]) + [started("turn-2")], ("", None)),
                ("codex", answered("codex", "Done."), ("", None)),
                ("claude", failed("claude", *CASES[3][1:4]), (CASES[3][3], None))):
            self.assertEqual(watch.recorded_error_at(harness, self.record(harness, entries, "❯")), want)

    def test_codex_failed_since_never_pairs_one_turns_time_with_anothers_text(self):
        refusal, other, base = "You've hit your usage limit.", "Selected model is at capacity.", self.now
        def turn(n, text, ended=None):
            done = completed(f"turn-{n}", error={"message": text, "codex_error_info": "usage_limit_exceeded"})
            done.pop("timestamp") if ended is None else done.update(timestamp=ended)
            return [started(f"turn-{n}"), done]
        name = self.record("codex", turn(1, refusal, base + 10) + turn(2, refusal, base + 20), "›")
        rollout, = self.root.glob("rollout-*.jsonl")
        self.now = base + 50
        watch.seat_write(name, state="at_prompt", midturn={"account": True, "at": base + 11},
                         usage_refusal={"line": refusal, "at": base + 11, "handled": True})
        config.write_latch(config.stop_path(name), {"turn": base + 14})
        config.update_session(name, account="second")
        self.cfg["providers"]["openai"]["accounts"] = ["default", "second", "third"]
        meter = lambda u: {"provider": "openai", "meters": [
            {"name": "weekly_all", "used": u, "window_secs": 604800, "resets_at": base + 100}]}
        collected = {"openai": {"accounts": {"default": meter(100), "second": meter(10), "third": meter(20)}}}
        def add(rows):
            with rollout.open("a") as out:
                out.writelines(json.dumps(r) + "\n" for r in rows)
        def find(_):
            config.write_latch(config.stop_path(name), {"turn": base + 24})
            add(turn(3, other, base + 30))
            return self.seat
        prompted_at = watch.prompted_at
        def prompt(seat):
            if (at := prompted_at(seat)) == base + 24:
                config.write_latch(config.stop_path(seat), {"turn": base + 34})
                add(turn(4, refusal))
            return at
        with (patch.object(orch, "find", side_effect=find), patch.object(usage, "collect", return_value=collected),
              patch.object(type(orch.harness_plugin("codex")), "seat_auth", return_value=(True, "")),
              patch.object(watch, "_resume_on") as moved, patch.object(watch, "prompted_at", side_effect=prompt)):
            watch.seat_account(self.cfg, self.seat, "codex", "openai", self.pane, False, self.lines.append)
        self.assertEqual((self.marked, moved.called), ([], False))

    def test_antigravity_refused_at_reads_only_a_failed_last_refusal_step(self):
        from test_key_a_running_antigravity_turn_unparks_its_login import MODEL, USER, step
        from test_key_an_antigravity_refusal_on_the_login_moved_to_is_settled import ERROR, append_steps, row
        config.save_session(self.cfg, "fix-api-gem", "gemini", ["gemini"], {
            "cwd": str(self.root), "conversation": "conv-gem", "id_source": "launcher"})
        db = self.root / ".gemini/antigravity-cli/conversations/conv-gem.db"
        self.assertIsNone(watch.recorded_refusal_at("antigravity", "fix-api-gem"))
        self.assertIsNone(watch.recorded_refusal_at("claude", "fix-api-gem"))
        append_steps(db, row(USER, 100), row(ERROR, 110), row(USER, 200), row(ERROR, 210))
        self.assertEqual(watch.recorded_refusal_at("antigravity", "fix-api-gem"), (200.0, 210.0))
        for label, write in (
                ("status_not_3", lambda: append_steps(db, row(USER, 100), row(ERROR, 110, status=2))),
                ("model_last", lambda: append_steps(db, row(USER, 100), row(MODEL, 110))),
                ("no_user", lambda: append_steps(db, row(ERROR, 110))),
                ("null_meta", lambda: append_steps(db, (USER, 3, None, b""), row(ERROR, 110))),
                ("bad_stamp", lambda: append_steps(db, row(USER, 100), (ERROR, 3, step(ERROR, 1 << 64)[1], b""))),
                ("corrupt", lambda: db.write_bytes(b"not sqlite"))):
            with self.subTest(case=label):
                db.unlink(missing_ok=True)
                write()
                self.assertIsNone(watch.recorded_refusal_at("antigravity", "fix-api-gem"))


if __name__ == "__main__":
    unittest.main()
