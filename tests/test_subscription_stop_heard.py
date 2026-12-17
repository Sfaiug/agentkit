"""A judged Stop keeps its original heard timestamp when a prompt arrives during the decision.

For a Stop carrying a task list (even empty), `turn_end.judge` takes `config.heard_at` before
`unpark`, `held`, and `turn_ended`, passes it through to `written`, and publishes only after
deciding.  A prompt heard while deciding stays the current fact in `hook-<seat>.json` in both
registration orders, and a subsequent identical Stop still ends the new turn.  `PreToolUse`,
bare Stop, post-judgment look, and clock/fact-write failure behavior stay intact.
"""

import itertools, json, sys, unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agentkit import config, turn_end, watch
from fixtures import akconfig
from fixtures.akbin import Home
from fixtures.hookdrive import Hooks, _env, _fired, transcript
from fixtures.sandbox import Sandbox

PROMPT = {"prompt": "go", "session_id": "x"}
OWED = "- [ ] the parser parses · check: `false` · acme · written 2026-10-09 12:00\n"
SUBAGENT = {"id": "b1", "type": "subagent", "status": "running", "description": "Slow check"}
BLOCKED = [{"decision": "block", "reason": turn_end.REASON}]

# Test-only sitecustomize: fixed clock ($CLOCK), optional pre-decision snapshot ($SNAPSHOT_PATH),
# and an interleaved prompt fired during a turn_end phase ($INTERLEAVE_PHASE).
SITECUSTOMIZE = """
import os, subprocess, time
from pathlib import Path
if "CLOCK" in os.environ:
    time.time = lambda: float(os.environ["CLOCK"])
phase = os.environ.get("INTERLEAVE_PHASE")
if phase:
    from agentkit import turn_end
    orig = getattr(turn_end, phase)
    def wrapped(*args, **kwargs):
        snap = os.environ.pop("SNAPSHOT_PATH", "")
        if snap:
            fact = Path.home() / ".agentkit/state" / f"hook-{os.environ['AGENTKIT_SESSION']}.json"
            Path(snap).write_text(fact.read_text() if fact.exists() else "null")
        result = orig(*args, **kwargs) if phase == "held" else None
        cmd = os.environ.pop("INTERLEAVE_CMD", "")
        if cmd:
            env = {k: v for k, v in os.environ.items()
                   if k not in ("INTERLEAVE_PHASE", "INTERLEAVE_CMD", "SNAPSHOT_PATH")}
            env["CLOCK"] = os.environ["PROMPT_CLOCK"]
            subprocess.run(["sh", "-c", cmd], input=os.environ["PROMPT_JSON"],
                           text=True, env=env, capture_output=True, check=True)
        return result if phase == "held" else orig(*args, **kwargs)
    setattr(turn_end, phase, wrapped)
"""


class SubscriptionStopHeard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        akconfig.write(cls.home, ["opus"])
        cls.hooks = Hooks(cls.home)
        site = cls.home.root / "site"
        site.mkdir()
        (site / "sitecustomize.py").write_text(SITECUSTOMIZE)
        cls.pypath = f"{site}:{ROOT}"
        cls.names = (f"acme{n}" for n in itertools.count())
        cls.prompt_cmd = cls.hooks.commands("UserPromptSubmit")[0]
        cls.stop_cmds = cls.hooks.commands("Stop")

    def seat(self, owed=False):
        name = next(self.names)
        self.home.write(f".agentkit/state/session-{name}.json",
                        {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["opus"]})
        if owed:
            self.home.write(f".agentkit/state/plan-{name}.md", OWED)
        return name

    def state_json(self, kind, seat):
        return json.loads((self.home.path / f".agentkit/state/{kind}-{seat}.json").read_text())

    def cut_off(self, seat):
        done = self.home.run(
            sys.executable, "-c",
            "import json, sys; from agentkit import config, watch; "
            "print(json.dumps(watch.cut_off(config.load(), sys.argv[1])))",
            seat, env={"PYTHONPATH": str(ROOT)})
        self.assertEqual(done.code, 0, done.err)
        return tuple(json.loads(done.out))

    def fire_stop(self, order, payload, seat, env):
        cmds = self.stop_cmds if order == "seat-first" else list(reversed(self.stop_cmds))
        body = json.dumps({"hook_event_name": "Stop", **payload})
        fired = _fired([self.home.run("sh", "-c", cmd, input=body,
                                      env=_env(self.home, seat, None, env)) for cmd in cmds])
        self.assertEqual(fired.code, 0, fired.err)
        return fired

    def start_turn(self, seat, clock="2000.0"):
        fired = self.hooks.fire("UserPromptSubmit", PROMPT, seat=seat,
                                env={"PYTHONPATH": self.pypath, "CLOCK": clock})
        self.assertEqual(fired.code, 0, fired.err)

    def test_prompt_during_decision_stays_current_and_identical_stop_ends_new_turn(self):
        cases = (
            ("allowed during unpark", "unpark", False, "background_tasks", [], []),
            ("blocked during unpark", "unpark", True, "background_tasks", [], BLOCKED),
            ("allowed during held", "held", False, "background_tasks", [], []),
            ("blocked during held", "held", True, "background_tasks", [], BLOCKED),
            ("allowed during turn_ended", "turn_ended", False, "backgroundTasks", [], []),
            ("background work during held", "held", False, "background_tasks", [SUBAGENT], []),
        )
        prompt_json = json.dumps({"hook_event_name": "UserPromptSubmit", **PROMPT})
        for order in ("seat-first", "stop-first"):
            for label, phase, owed, key, tasks, expected_said in cases:
                with self.subTest(f"{order}: {label}"):
                    seat = self.seat(owed=owed)
                    self.start_turn(seat, "2000.0")
                    payload = {"transcript_path": transcript(self.home, seat, "Done."), key: tasks}
                    snap = self.home.root / f"snap-{seat}.json"
                    fired = self.fire_stop(order, payload, seat, env={
                        "PYTHONPATH": self.pypath, "CLOCK": "2001.0",
                        "INTERLEAVE_PHASE": phase, "INTERLEAVE_CMD": self.prompt_cmd,
                        "PROMPT_CLOCK": "2002.0", "PROMPT_JSON": prompt_json,
                        "SNAPSHOT_PATH": str(snap),
                    })
                    self.assertEqual(fired.said, expected_said)
                    before = json.loads(snap.read_text())
                    self.assertEqual((before["event"], before["at"]), ("UserPromptSubmit", 2000.0))
                    kept = self.state_json("hook", seat)
                    self.assertEqual((kept["event"], kept["kind"], kept["at"]),
                                     ("UserPromptSubmit", "", 2002.0))
                    self.assertGreaterEqual(self.state_json("heard", seat), 2002.0)
                    self.assertEqual(self.cut_off(seat), ("turn", watch.MIDTURN_LINE))

                    again = self.fire_stop(order, payload, seat,
                                           env={"PYTHONPATH": self.pypath, "CLOCK": "2003.0"})
                    self.assertEqual(again.said, expected_said)
                    ended = self.state_json("hook", seat)
                    kind = "held" if owed else "background" if tasks else ""
                    self.assertEqual((ended["event"], ended["kind"], ended.get("holds")),
                                     ("Stop", kind, ["subagent"] if tasks else None))
                    self.assertGreater(ended["at"], kept["at"])
                    self.assertGreaterEqual(ended["at"], 2003.0)
                    expected_cut = (
                        ("turn", watch.MIDTURN_LINE) if owed else
                        ("turn", f"{watch.MIDTURN_LINE} {watch.HELD_LINE.format('subagent')}")
                        if tasks else (None, None))
                    self.assertEqual(self.cut_off(seat), expected_cut)

    def test_stop_publishes_only_after_decision_with_pre_decision_timestamp(self):
        for order in ("seat-first", "stop-first"):
            for owed, expected_kind in ((False, ""), (True, "held")):
                with self.subTest(f"{order}: owed={owed}"):
                    seat = self.seat(owed=owed)
                    self.start_turn(seat, "2000.0")
                    payload = {"transcript_path": transcript(self.home, seat, "Done."),
                               "background_tasks": []}
                    snap = self.home.root / f"pub-{seat}.json"
                    self.fire_stop(order, payload, seat, env={
                        "PYTHONPATH": self.pypath, "CLOCK": "2001.0",
                        "INTERLEAVE_PHASE": "held", "SNAPSHOT_PATH": str(snap),
                    })
                    during = json.loads(snap.read_text())
                    self.assertEqual((during["event"], during["at"]), ("UserPromptSubmit", 2000.0))
                    after = self.state_json("hook", seat)
                    self.assertEqual((after["event"], after["kind"]), ("Stop", expected_kind))
                    self.assertGreaterEqual(after["at"], 2001.0)
                    self.assertLess(after["at"], 2002.0)


class TurnEndJudgeBehavior(Sandbox):
    def setUp(self):
        super().setUp()
        self.seat = "fix-api"
        self._reset_latch()
        self.transcript = self.root / "transcript.jsonl"
        self.transcript.write_text(json.dumps({
            "type": "assistant", "isSidechain": False,
            "message": {"role": "assistant", "content": [{"type": "text", "text": "Done."}]},
        }) + "\n")
        self.standing = {"session": self.seat, "event": "UserPromptSubmit",
                         "kind": "", "text": "", "at": 9000.0}
        config.record_hook_fact(self.seat, self.standing)

    def _reset_latch(self):
        config.write_latch(config.stop_path(self.seat),
                           {"session": self.seat, "turn": 9000.0, "blocks": 0})

    def _stop(self, **extra):
        return json.dumps({"hook_event_name": "Stop", "transcript_path": str(self.transcript),
                           **extra})

    def test_authoritative_timestamp_passed_to_written_and_look_runs_after(self):
        events, orig_written = [], turn_end.written

        def track_written(launched, payload, is_held, at=None):
            events.append(("written", at, is_held))
            return orig_written(launched, payload, is_held, at)

        with patch.object(config, "heard_at",
                          side_effect=lambda *a: (events.append(("heard",)), 2001.0)[1]), \
             patch.object(turn_end, "unpark", side_effect=lambda *a: events.append(("unpark",))), \
             patch.object(turn_end, "held", side_effect=lambda *a: (events.append(("held",)), "")[1]), \
             patch.object(turn_end, "turn_ended",
                          side_effect=lambda *a: events.append(("turn_ended",))), \
             patch.object(turn_end, "written", side_effect=track_written), \
             patch.object(turn_end, "start_look", side_effect=lambda *a: events.append(("look",))):
            out = turn_end.judge(self.seat, self._stop(background_tasks=[]))
        self.assertEqual(out, "")
        self.assertEqual(events, [("heard",), ("unpark",), ("held",), ("turn_ended",),
                                  ("written", 2001.0, False), ("look",)])

    def test_pretooluse_and_bare_stop_preserve_existing_behavior(self):
        with patch.object(config, "heard_at", side_effect=AssertionError("unexpected heard_at")), \
             patch.object(turn_end, "start_look") as look:
            pre = json.dumps({"hook_event_name": "PreToolUse", "background_tasks": [],
                              "tool_input": {"questions": [{"question": "Ship acme?"}]}})
            self.assertEqual(turn_end.judge("ask-seat", pre), "")
            kept = [q["text"] for q in watch.questions_kept(
                watch.seat_read("ask-seat").get("unasked"))]
            self.assertEqual(kept, ["Ship acme?"])
            with patch.object(turn_end, "question_refused", return_value="Plan is done."):
                denied = json.loads(turn_end.judge("ask-seat", pre))["hookSpecificOutput"]
            self.assertEqual((denied["permissionDecision"], denied["permissionDecisionReason"]),
                             ("deny", "Plan is done."))
            self.assertEqual(turn_end.judge(self.seat, self._stop()), "")
            (config.STATE / f"plan-{self.seat}.md").write_text(OWED)
            blocked = json.loads(turn_end.judge(self.seat, self._stop()))
        self.assertEqual(blocked, BLOCKED[0])
        self.assertEqual(look.call_count, 0)
        self.assertEqual(json.loads(config.hook_facts_path(self.seat).read_text()), self.standing)

    def test_clock_or_fact_write_failure_preserves_response_and_look(self):
        plan = config.STATE / f"plan-{self.seat}.md"
        for target in ("heard_at", "record_hook_fact"):
            for exc in (OSError("disk full"), config.Error("bad seat")):
                for owed in (False, True):
                    with self.subTest(f"{target} {type(exc).__name__} owed={owed}"):
                        self._reset_latch()
                        plan.write_text(OWED) if owed else plan.unlink(missing_ok=True)
                        with patch.object(config, target, side_effect=exc) as mocked, \
                             patch.object(turn_end, "start_look") as look:
                            out = turn_end.judge(self.seat, self._stop(background_tasks=[]))
                        self.assertEqual((mocked.call_count, look.call_count), (1, 1))
                        self.assertEqual(json.loads(out) if out else "", BLOCKED[0] if owed else "")
                        self.assertEqual(json.loads(config.hook_facts_path(self.seat).read_text()),
                                         self.standing)


if __name__ == "__main__":
    unittest.main()
