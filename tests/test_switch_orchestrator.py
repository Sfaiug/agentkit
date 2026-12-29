"""An open session moves to another orchestrator from the menu, its runs untouched.

A model its harness takes no move to, picked in `c`'s orchestrator column, moves the seat to it at
once under the same name: the old harness process ends, the new one starts in the seat's
directory, and the runs, plan file and record stay, with the new orchestrator in the
record. The new seat's rulebook ends on `ak plan`, `ak run status` and the file the old
conversation is handed on in, and nothing is typed for it; a turn it was in is typed on by
the tick where its harness takes no first prompt. A model whose harness is not installed or
signed out is refused in one line with the seat as it was, as is a restart that fails; one
whose meter is spent is not.

Offline: a temporary HOME, fake harness adapters and binaries, a fake tmux, and no real
process signalled. The seat listing is faked live or gone; the session records, plan
file and run receipts are real files in the throwaway HOME.
"""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import sys
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from fixtures import pane
from fixtures.sandbox import Sandbox
from agentkit import config, menu, orch, run, stop, terminal, usage, watch
from agentkit import record as run_record
from agentkit.harness import codex as codex_plugin

CONVERSATION = "d6fae368-678c-444e-8032-9c5c5338c84e"
PROMPT = (REPO / "tests/fixtures/claude-prompt-pane.txt").read_text()   # what a capture shows
CODEX_PROMPT = (REPO / "tests/fixtures/codex-prompt-pane.txt").read_text()

ADAPTER = r'''#!/usr/bin/env bash
set -uo pipefail
H="__H__"
STATE="__STATE__"
case "${1:-}" in
interactive)
  if [ "${5:-}" = new ]; then
    case "$H" in codex|muse|opencode|antigravity)
      echo "$H.sh interactive: the TUI cannot be given a session id" >&2; exit 3 ;;
    esac
  fi
  printf %s "${AGENTKIT_FIRST_PROMPT:-}" > "$STATE/first-$H"
  echo "fake-tui-$H $2 $3 ${4:-} ${5:-}" ;;
auth)
  if [ -s "$STATE/logged-out-$H" ] || [ -s "$STATE/logged-out" ]; then
    echo "$H: not logged in; run login" >&2; exit 1
  fi
  echo "$H: the token is still valid" ;;
*) echo "fake adapter: no ${1:-}" >&2; exit 2 ;;
esac
'''

BINARIES = {"claude": "claude", "codex": "codex", "muse": "muse",
            "grokbuild": "grok", "opencode": "opencode", "antigravity": "agy"}


class Switch(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AGENTKIT_SESSION": "", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        self.fixture = self.root / "fixture"
        self.fixture.mkdir()
        self.adapters = self.root / "adapters"
        self.adapters.mkdir()
        for harness in {entry["harness"] for entry in self.cfg["models"].values()}:
            path = self.adapters / f"{harness}.sh"
            path.write_text(ADAPTER.replace("__STATE__", str(self.fixture)).replace(
                "__H__", harness))
            path.chmod(0o755)
        self.stack.enter_context(patch.dict(
            os.environ, {config.ADAPTER_DIR_ENV: str(self.adapters)}))
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for harness, program in BINARIES.items():
            path = self.bin / program
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
        self.stack.enter_context(patch.dict(
            os.environ, {"PATH": f"{self.bin}:{os.environ['PATH']}"}))
        self.calls, self.fail, self.composer, self.prompt = [], set(), "", PROMPT
        self.pid = None     # the pane's process, named
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.tmux))
        self.seat = {"name": "fix-api", "path": str(self.root), "created": 100,
                     "attached": False, "exited": False, "legacy": False}
        self.stack.enter_context(patch.object(orch, "sessions", return_value=[self.seat]))
        config.save_session(self.cfg, "fix-api", "opus", ["opus", "astra"],
                            {"reviewers": ["astra"], "cwd": str(self.root),
                             "created": 100, "conversation": CONVERSATION,
                             "id_source": orch.LAUNCHER})
        slug = re.sub(r"[^A-Za-z0-9]", "-", str(self.root))
        transcript = Path(os.environ["HOME"]) / ".claude/projects" / slug \
            / f"{CONVERSATION}.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text(
            '{"type":"user","message":{"role":"user","content":"what changed?"}}\n'
            '{"type":"assistant","message":{"role":"assistant",'
            '"content":[{"type":"text","text":"the endpoint"}]}}\n')
        self.transcript = str(transcript)
        config.plan_path("fix-api").write_text("- [ ] Finish the endpoint\n")
        going = config.RUNS / "going"
        going.mkdir()
        run_record.save_state(going, {"run_id": "going", "state": "running",
                               "launched_session": "fix-api"})
        ended = config.RUNS / "ended"
        ended.mkdir()
        run_record.save_state(ended, {"run_id": "ended", "state": "pass", "verdict": "PASS",
                               "launched_session": "fix-api", "reported": False,
                               "finished_at": 9990})

    def tmux(self, *args, **kwargs):
        self.calls.append(pane.resolved(args))
        if args[0] in self.fail:
            return 1, "boom"
        if args[-1] == "#{pane_id}":
            return 0, "%7"      # the session's pane, as tmux names it
        if self.pid and args[-1] == "#{pane_id}\t#{pane_pid}":
            return 0, f"%7\t{self.pid}"
        if args[0] == "respawn-pane" and "fake-tui-codex" in self.calls[-1][-1]:
            self.prompt = CODEX_PROMPT
        if args[0] == "send-keys":     # a typed line stands in the composer until its Enter
            self.composer = args[-1] if "-l" in args else ""
        if args[0] != "capture-pane":
            return 0, ""
        if self.prompt is CODEX_PROMPT:
            return 0, (self.prompt.replace("› Ask Codex to do anything", f"› {self.composer}")
                       if self.composer else self.prompt)
        return 0, self.prompt.replace("❯\xa0\n", f"❯\xa0{self.composer}\n")

    def rulebook(self, name="fix-api"):
        return config.rulebook_path(name).read_text()

    def handover(self, name="fix-api"):
        """The file its rulebook names for what was said before the move."""
        path = config.seat_file("handover", name)
        self.assertIn(str(path), self.rulebook(name))
        return path.read_text()

    def selected(self, name="fix-api"):
        record = config.load_session(self.cfg, name)
        found = {"orchestrator": record["orchestrator"], "workers": list(record["workers"])}
        if "reviewers" in record:
            found["reviewers"] = list(record["reviewers"])
        return found

    def test_switch_moves_the_seat_at_once_and_keeps_runs_plan_and_record(self):
        before = config.load_session(self.cfg, "fix-api")
        plan = config.plan_path("fix-api").read_bytes()
        going = run_record.read_state(config.RUNS / "going")
        ended = run_record.read_state(config.RUNS / "ended")
        state = watch.load_state()
        state["stalls"]["fix-api"] = {"status": "waiting"}
        watch.save_state(state)
        selected = self.selected()
        with patch.object(stop, "stop_owned_runs",
                          side_effect=AssertionError("runs are never stopped")):
            self.assertEqual(menu.session_mark(self.cfg, "fix-api", selected, "astra", 0, {}),
                             "")
        self.assertEqual(selected["orchestrator"], "astra")
        after = config.load_session(self.cfg, "fix-api")
        self.assertEqual(after["orchestrator"], "astra")
        for key in ("workers", "reviewers", "cwd", "created"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(config.plan_path("fix-api").read_bytes(), plan)
        self.assertEqual(run_record.read_state(config.RUNS / "going"), going)
        self.assertEqual(run_record.read_state(config.RUNS / "ended"), ended)
        self.assertNotIn("fix-api", watch.load_state()["stalls"])
        respawns = [args for args in self.calls if args[0] == "respawn-pane"]
        self.assertEqual(len(respawns), 1)
        self.assertIn("-k", respawns[0])           # the old harness process ends
        self.assertIn("fake-tui-codex", respawns[0][-1])
        self.assertEqual([args for args in self.calls if args[0] == "kill-session"], [])
        # nothing typed, now or by the tick: the handover is in the rulebook it opened on
        self.assertEqual([args for args in self.calls if args[0] == "send-keys"], [])
        self.assertIsNone(watch.seat_read("fix-api").get("midturn"))
        for part in ("ak plan", "ak run status"):
            self.assertIn(part, self.rulebook())
        self.assertIn("## Its conversation on opus\n\n**user:** what changed?\n\n"
                      "**opus:** the endpoint", self.handover())

    def test_a_seat_whose_orchestrators_model_was_removed_moves_to_another(self):
        self.cfg["defaults"]["orchestrator"] = "astra"
        config.remove_model(self.cfg, "opus")     # fix-api is still open on it
        selected = self.selected()                # its record reads, on the models left
        self.assertEqual(selected["orchestrator"], "opus")
        self.pid = 4207     # its pane runs claude, through which its empty field is read
        with patch.object(orch, "processes", return_value={self.pid: (1, ["claude"])}):
            self.assertEqual(menu.session_mark(self.cfg, "fix-api", selected, "astra", 0, {}),
                             "")
        self.assertEqual(config.load_session(self.cfg, "fix-api")["orchestrator"], "astra")
        respawns = [args for args in self.calls if args[0] == "respawn-pane"]
        self.assertEqual(len(respawns), 1)
        self.assertIn("fake-tui-codex", respawns[0][-1])
        handover = self.handover()
        self.assertIn("## Its conversation on opus", handover)
        self.assertIn("cannot be read here", handover)   # nothing says where the old one is kept
        self.assertNotIn(self.transcript, handover)

    def test_the_tick_types_a_turn_on_after_the_warmup_where_no_first_prompt_carries_it(self):
        watch.seat_write("fix-api", state="at_prompt")
        config.record_hook_fact("fix-api", {"session": "fix-api", "event": "UserPromptSubmit",
                                            "at": time.time(), "kind": "", "text": ""})
        selected = self.selected()
        # a harness that takes no first prompt has its line typed
        with patch.object(orch, "takes_line", return_value=False):
            self.assertEqual(menu.session_mark(self.cfg, "fix-api", selected, "astra", 0, {}),
                             "")
        line = watch.seat_read("fix-api")["midturn"]["line"]
        self.assertEqual(line, watch.MOVED_LINE)
        self.calls.clear()
        sleeps, logs = [], []
        with patch.object(watch.time, "sleep", side_effect=sleeps.append), \
                patch.object(watch, "look_at", return_value=("codex", {})):
            watch.continue_turns(self.cfg, logs.append)
        self.assertIn(watch.SENT_POLL, sleeps)       # prompt ready wait, not fixed INBOX_WARMUP
        self.assertLess(sum(sleeps), watch.INBOX_WARMUP)
        self.assertIn(watch.KEY_GAP, sleeps)         # ... text and Enter go separately
        sent = [args for args in self.calls if args[0] == "send-keys"]
        self.assertEqual([args[1:] for args in sent],
                         [("-t", "%7", "-l", line), ("-t", "%7", "Enter")])
        self.assertIsNone(watch.seat_read("fix-api").get("midturn"))
        self.assertTrue(any(line in entry for entry in logs), logs)

    def move_paused(self):
        config.save_session(self.cfg, "fix-api", "astra", ["opus"], {"cwd": str(self.root)})
        self.prompt = CODEX_PROMPT
        config.set_seat_paused("fix-api", True)
        watch.seat_write("fix-api", state="at_prompt", usage_wait={"since": 1, "continue": True})
        self.assertEqual(orch.switch_orchestrator(self.cfg, "fix-api", "opus", {}), "")
        self.assertEqual(self.selected()["orchestrator"], "opus")
        self.assertFalse((self.fixture / "first-claude").read_text())
        self.prompt = PROMPT

    def play(self, name):
        with patch.object(watch.time, "sleep"):
            watch.continue_turns(self.cfg, lambda _: None)
            self.assertEqual([a for a in self.calls if a[0] == "send-keys"], [])
            self.assertEqual(watch.marked_line(name), watch.MOVED_LINE)
            config.set_seat_paused(name, False)
            watch.continue_turns(self.cfg, lambda _: None)
            watch.continue_turns(self.cfg, lambda _: None)
        self.assertEqual([a[-1] for a in self.calls if a[0] == "send-keys"],
                         [watch.MOVED_LINE, "Enter"])

    def test_a_paused_seat_moves_at_once_and_continues_its_turn_on_play(self):
        self.move_paused()
        self.play("fix-api")

    def test_a_rename_before_play_keeps_the_turn(self):
        self.move_paused()
        self.seat["name"] = orch.rename("fix-api", "acme-api")
        self.play("acme-api")

    def test_a_reboot_before_the_first_prompt_keeps_the_turn(self):
        with patch.object(watch, "boot_id", return_value="before"):
            watch.resume_after_boot(self.cfg)
            self.move_paused()
        with patch.object(watch, "boot_id", return_value="after"):
            with patch.object(orch, "sessions", return_value=[]):
                watch.resume_after_boot(self.cfg, log=lambda _: None)
            self.assertFalse((self.fixture / "first-claude").read_text())
            self.play("fix-api")

    def test_a_seat_tmux_lost_starts_again_in_its_directory(self):
        with patch.object(orch, "sessions", return_value=[]):
            selected = self.selected()
            self.assertEqual(menu.session_mark(self.cfg, "fix-api", selected, "astra", 0,
                                               {}), "")
        self.assertEqual(config.load_session(self.cfg, "fix-api")["orchestrator"], "astra")
        started = [args for args in self.calls if "new-session" in args]
        self.assertEqual(len(started), 1)
        at = started[0].index("-c")
        self.assertEqual(started[0][at + 1], str(self.root))
        self.assertIn("fake-tui-codex", started[0][-1])
        self.assertEqual(config.plan_path("fix-api").read_text(),
                         "- [ ] Finish the endpoint\n")
        self.assertEqual([args for args in self.calls if args[0] == "send-keys"], [])
        self.assertIn("ak run status", self.rulebook())

    def test_a_seat_renamed_under_the_open_screen_moves_under_its_new_name(self):
        selected = self.selected()
        config.rename_session("fix-api", "ship-api")    # the screen keeps the name it opened on
        self.seat["name"] = "ship-api"
        self.assertEqual(menu.session_mark(self.cfg, "fix-api", selected, "astra", 0, {}),
                         "")
        self.assertEqual(config.load_session(self.cfg, "ship-api")["orchestrator"], "astra")
        # its pane, named under the new name, is the one respawned
        respawns = [args for args in self.calls if args[0] == "respawn-pane"
                    or args[0] == "display-message" and args[-1] == "#{pane_id}"]
        self.assertEqual([args[args.index("-t") + 1] for args in respawns], ["=ship-api:", "%7"])
        self.assertEqual([args for args in self.calls if "new-session" in args], [])
        self.assertIn("## Its conversation on opus", self.handover("ship-api"))

    def test_a_restart_that_fails_says_so_in_one_line_and_keeps_the_record(self):
        before = config.load_session(self.cfg, "fix-api")
        self.fail.add("respawn-pane")
        note = menu.session_mark(self.cfg, "fix-api", self.selected(), "astra", 0, {})
        self.assertTrue(note)
        self.assertNotIn("\n", note)
        self.assertEqual(config.load_session(self.cfg, "fix-api"), before)
        self.assertEqual(list(config.STATE.glob("codex-launch-*.json")), [])
        self.assertIsNone(watch.seat_read("fix-api").get("midturn"))
        self.fail.clear()
        with patch.object(orch, "fresh_command",
                          side_effect=config.Error("adapter boom\nsecond line")):
            note = menu.session_mark(self.cfg, "fix-api", self.selected(), "astra", 0, {})
        self.assertEqual(note, "adapter boom second line")
        self.assertEqual(config.load_session(self.cfg, "fix-api"), before)

    def test_a_harness_not_installed_or_logged_out_is_refused_in_one_line(self):
        selected = self.selected()
        before = config.load_session(self.cfg, "fix-api")
        with patch.object(config, "harness_binary", return_value=""):
            refused = [menu.session_mark(self.cfg, "fix-api", selected, "astra", 0, {})]
        self.assertIn("not installed", refused[0])
        (self.fixture / "logged-out-codex").write_text("yes\n")
        refused.append(menu.session_mark(self.cfg, "fix-api", selected, "astra", 0, {}))
        self.assertEqual(refused[1], "6 Astra: ChatGPT is signed out")
        for note in refused:
            self.assertTrue(note)
            self.assertNotIn("\n", note)
        self.assertEqual(selected["orchestrator"], "opus")
        self.assertEqual(config.load_session(self.cfg, "fix-api"), before)
        self.assertEqual([args for args in self.calls
                          if args[0] in ("respawn-pane", "new-session", "send-keys")], [])
        self.assertIsNone(watch.seat_read("fix-api").get("midturn"))
        self.assertEqual(menu.session_mark(self.cfg, "fix-api", selected, "opus", 0, {}), "")
        self.assertEqual(self.calls, [])

    def test_a_seat_gone_while_the_next_login_is_asked_is_refused(self):
        def asked(*_args):
            config.session_path("fix-api").unlink()
            return None, (True, "")
        with patch.object(orch, "listed_login", side_effect=asked):
            self.assertEqual(menu.session_mark(self.cfg, "fix-api", self.selected(), "astra", 0, {}),
                             "session: fix-api has no saved models")

    def test_a_spent_model_takes_the_move(self):
        spent = {"openai": {"meters": [{"name": "weekly_all", "used": 100,
                                        "resets_at": time.time() + 86400,
                                        "window_secs": 604800}]}}
        self.assertTrue(usage.spent_meter(self.cfg, "astra", spent))
        selected = self.selected()
        self.assertEqual(menu.session_mark(self.cfg, "fix-api", selected, "astra", 0, spent), "")
        self.assertEqual(config.load_session(self.cfg, "fix-api")["orchestrator"], "astra")
        self.assertEqual(len([args for args in self.calls if args[0] == "respawn-pane"]), 1)

    def test_a_removed_login_is_never_asked_even_where_no_listed_one_passes(self):
        self.cfg["providers"]["anthropic"]["accounts"] = ["second"]   # its usual login removed
        asked = []

        def auth(_harness, seat=False, account=None, **_kw):
            asked.append(account)
            return False, f"{account}: not logged in; run login"
        with patch("agentkit.worker.auth_ok", side_effect=auth):
            note = orch.switch_orchestrator(self.cfg, "fix-api", "fable", {})
        self.assertEqual((note, asked), ("Fable 5.1: Claude is signed out", ["second"]))

    def at_xhigh(self):
        """fix-api's record holding opus's orchestrator effort at xhigh: the record as it is."""
        config.change_efforts("fix-api", lambda data: {"opus": {"effort": "xhigh"}})
        return config.load_session(self.cfg, "fix-api")

    def test_a_seat_restarts_on_its_own_model_at_the_effort_given(self):
        self.at_xhigh()
        self.assertEqual(orch.switch_orchestrator(self.cfg, "fix-api", "opus", {},
                                                  effort="max"), "")
        respawns = [args for args in self.calls if args[0] == "respawn-pane"]
        self.assertEqual(len(respawns), 1)
        self.assertIn("fake-tui-claude", respawns[0][-1])
        self.assertIn("max", respawns[0][-1].split())
        self.assertIn(CONVERSATION, respawns[0][-1])     # its conversation goes on
        after = config.load_session(self.cfg, "fix-api")
        self.assertEqual(after["efforts"]["opus"]["effort"], "max")
        self.assertEqual(after["conversation"], CONVERSATION)

    def test_a_restart_at_an_effort_keeps_its_builds_and_reviews_where_they_stood(self):
        self.at_xhigh()       # its builds and reviews follow the effort
        self.assertEqual(orch.switch_orchestrator(self.cfg, "fix-api", "opus", {},
                                                  effort="max"), "")
        self.assertEqual(config.load_session(self.cfg, "fix-api")["efforts"]["opus"],
                         {"effort": "max", "exec_effort": "xhigh", "review_effort": "xhigh"})

    def test_a_restart_at_an_effort_whose_login_is_refused_writes_nothing(self):
        before = self.at_xhigh()
        (self.fixture / "logged-out-claude").write_text("yes\n")
        note = orch.switch_orchestrator(self.cfg, "fix-api", "opus", {}, effort="max")
        self.assertEqual(note, "Opus 5.5: Claude is signed out")
        self.assertEqual([args for args in self.calls
                          if args[0] in ("respawn-pane", "new-session")], [])
        self.assertEqual(config.load_session(self.cfg, "fix-api"), before)

    def test_a_move_in_place_within_the_provider_skips_auth_and_asks_nothing_of_usage(self):
        self.at_xhigh()
        (self.fixture / "logged-out-claude").write_text("yes\n")
        spent = {"anthropic": {"meters": [{"name": "weekly_all", "used": 100,
                                           "resets_at": time.time() + 86400,
                                           "window_secs": 604800}]}}
        dead = "0"

        def live_tmux(*args, **kwargs):
            if args[0] == "show-options":
                return 0, "%7"
            if args[0] == "display-message":
                return 0, dead if args[-1] == "#{pane_dead}" else "fix-api"
            return self.tmux(*args, **kwargs)

        with patch.object(orch, "tmux_out", side_effect=live_tmux), \
                patch.object(watch, "announce_state"):
            self.assertEqual(orch.switch_orchestrator(self.cfg, "fix-api", "opus", spent,
                                                      effort="max"), "")
            self.assertEqual(orch.switch_orchestrator(self.cfg, "fix-api", "fable", spent), "")
            self.assertEqual([owed["line"] for owed in watch.seat_read("fix-api")["owed_lines"]],
                             ["/effort max", "/model claude-fable-5-1", "/effort xhigh"])
            dead = "1"      # pane dead: restarts, so auth runs first
            self.assertEqual(orch.switch_orchestrator(self.cfg, "fix-api", "opus", spent),
                             "Opus 5.5: Claude is signed out")

    def test_a_restart_at_an_effort_that_fails_gives_the_effort_back(self):
        self.at_xhigh()
        def saved_then_failed(*_args, **_kw):     # a build effort saved while it launches
            config.change_efforts("fix-api", lambda data: {
                **data["efforts"], "opus": {**data["efforts"]["opus"], "exec_effort": "low"}})
            raise OSError("respawn failed")
        with patch.object(orch, "launch", side_effect=saved_then_failed):
            note = orch.switch_orchestrator(self.cfg, "fix-api", "opus", {}, effort="max")
        self.assertEqual(note, "respawn failed")
        self.assertEqual(config.load_session(self.cfg, "fix-api")["efforts"]["opus"],
                         {"effort": "xhigh", "exec_effort": "low", "review_effort": "xhigh"})

    def test_runs_that_end_later_report_to_the_new_seat(self):
        selected = self.selected()
        self.assertEqual(menu.session_mark(self.cfg, "fix-api", selected, "astra", 0, {}),
                         "")
        run_dir = config.RUNS / "going"
        state = run_record.read_state(run_dir)
        run_record.save_state(run_dir, {**state, "state": "pass", "verdict": "PASS",
                                 "finished_at": 10000})
        told = []
        with patch.object(watch, "type_at_prompt",
                          side_effect=lambda seat, line, *a, **k: told.append(
                              (seat["name"], line)) or True):
            run.announce(run_record.read_state(run_dir), run_dir, lambda _: None, cfg=self.cfg)
        self.assertEqual(len(told), 1)
        self.assertEqual(told[0][0], "fix-api")
        self.assertIn("going", told[0][1])
        self.assertEqual(config.load_session(self.cfg, "fix-api")["orchestrator"], "astra")
        self.assertTrue(run_record.read_state(run_dir)["handed_back"])

    def test_a_codex_seat_moved_on_drops_its_launch_receipt(self):
        path = self.fixture / "rollout.jsonl"
        path.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": "thread", "cwd": str(self.root)}}) + "\n")
        config.save_session(self.cfg, "codex-seat", "astra", ["opus"],
                            {"cwd": str(self.root), "created": 100})
        receipt = codex_plugin.prepare("codex-seat", self.root, None)
        codex_plugin.capture(receipt, {"hook_event_name": "SessionStart", "source": "startup",
                                       "session_id": "thread", "transcript_path": str(path),
                                       "cwd": str(self.root)})
        record = config.session_records()["codex-seat"]
        self.assertTrue(codex_plugin.path_for(record).exists())
        seat = dict(self.seat, name="codex-seat")
        with patch.object(orch, "sessions", return_value=[seat]):
            selected = self.selected("codex-seat")
            self.assertEqual(menu.session_mark(self.cfg, "codex-seat", selected, "opus", 0,
                                               {}), "")
        self.assertEqual(config.load_session(self.cfg, "codex-seat")["orchestrator"], "opus")
        self.assertFalse(codex_plugin.path_for(record).exists())

    def test_each_harness_says_where_its_transcript_is(self):
        record = config.load_session(self.cfg, "fix-api")
        from agentkit.harness import load as plugin
        self.assertEqual(plugin("claude").transcript(record, str(self.root), CONVERSATION),
                         self.transcript)
        Path(self.transcript).unlink()
        self.assertIsNone(plugin("claude").transcript(record, str(self.root), CONVERSATION))
        self.assertIsNone(plugin("claude").transcript(record, str(self.root), None))
        path = self.fixture / "rollout.jsonl"
        path.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": "thread", "cwd": str(self.root)}}) + "\n")
        config.save_session(self.cfg, "codex-seat", "astra", ["opus"],
                            {"cwd": str(self.root), "created": 100})
        receipt = codex_plugin.prepare("codex-seat", self.root, None)
        codex_plugin.capture(receipt, {"hook_event_name": "SessionStart", "source": "startup",
                                       "session_id": "thread", "transcript_path": str(path),
                                       "cwd": str(self.root)})
        stored = config.session_records()["codex-seat"]
        self.assertEqual(plugin("codex").transcript(stored, str(self.root), "thread"),
                         str(path))
        self.assertIsNone(plugin("codex").transcript(stored, str(self.root), None))
        grok = {"orchestrator": "grok", "cwd": str(self.root)}
        self.assertIsNone(plugin("grokbuild").transcript(grok, str(self.root), CONVERSATION))
        from agentkit.harness import grokbuild
        history = grokbuild.session_dir(str(self.root), CONVERSATION) / "chat_history.jsonl"
        history.parent.mkdir(parents=True)
        history.write_text("{}\n")
        self.assertEqual(plugin("grokbuild").transcript(grok, str(self.root), CONVERSATION),
                         str(history))
        self.assertIsNone(plugin("muse").transcript({}, None, None))
        self.assertIsNone(plugin("opencode").transcript({}, None, None))

    def test_the_config_screen_holds_the_orchestrator_and_a_dry_run_draws_it(self):
        with patch.object(terminal, "layout_width", return_value=100):
            lines, _ = menu.config_body(self.cfg, ("model", "opus"), 0,
                                        self.selected())
        self.assertEqual(lines[0].split(), ["orchestrates", "builds", "reviews"])
        rows = {re.split(r" [[●○■□]", terminal.plain(line).lstrip("› "))[0]: "".join(
            char for char in terminal.plain(line) if char in "●○■□") for line in lines
                if any(char in terminal.plain(line) for char in "●○■□")}
        self.assertEqual(rows["Opus 5.5"], "●■□")
        self.assertEqual(rows["6 Astra"], "○■■")
        with patch.object(menu.usage, "collect", return_value={}), \
                patch.object(terminal, "layout_width", return_value=100), \
                redirect_stdout(io.StringIO()) as out:
            menu.show_config(dry_run=True, session="fix-api")
        screen = out.getvalue()
        self.assertIn("orchestrates", screen)
        self.assertIn("builds", screen)
        self.assertIn("reviews", screen)
        with patch.object(terminal, "layout_width", return_value=40):
            lines, _ = menu.config_body(self.cfg, selected=self.selected())
        self.assertTrue(all(terminal.cells(line) <= 40 for line in lines))


if __name__ == "__main__":
    unittest.main(verbosity=2)
