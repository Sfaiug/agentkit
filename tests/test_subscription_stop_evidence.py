"""A failed Claude turn keeps its own failure evidence even when background work is listed.

When Claude Code's `StopFailure` includes an explicit `background_tasks` (or `backgroundTasks`)
array, `hooks/seat-state.sh` writes its fact through `lifecycle.stop_fact` with its one
`heard_at` timestamp.  That fact keeps the parent's exact `last_assistant_message` as `text` and
its optional `error` type as `error`, without letting a child or ambiguous `agent_type` supply
evidence or letting a successful `Stop` change.  Black-box: Claude's registered hooks fired in a
temporary Home (`tests/fixtures/hookdrive.py`).
"""

import json
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agentkit import lifecycle, watch
from fixtures import akconfig
from fixtures.akbin import Home
from fixtures.hookdrive import Hooks, transcript

BILLING = ("Claude Code can't use your Claude subscription, usually because a payment is past "
           "due")
MONITOR = {"id": "b1", "type": "monitor", "status": "running", "description": "watch ci"}
SHELL = {"id": "b2", "type": "shell", "status": "running", "description": "sleep 60"}
SUBAGENT = {"id": "b3", "type": "subagent", "status": "running", "description": "Slow check"}
ESCAPED = 'API Error: "quota" \\ path\tline2\x00tail\n'

# Test-only sitecustomize: optional fixed host clock ($CLOCK) and an interleaved prompt fired
# immediately after StopFailure's first `config.heard_at` returns ($PROMPT_AFTER_HEARD).
SITECUSTOMIZE = """
import os, subprocess, time
if "CLOCK" in os.environ:
    time.time = lambda: float(os.environ["CLOCK"])
if os.environ.get("PROMPT_AFTER_HEARD"):
    from agentkit import config
    orig = config.heard_at
    def wrapped(name):
        at = orig(name)
        cmd = os.environ.pop("PROMPT_AFTER_HEARD", "")
        if cmd:
            env = {k: v for k, v in os.environ.items() if k != "PROMPT_AFTER_HEARD"}
            env["CLOCK"] = os.environ["PROMPT_CLOCK"]
            subprocess.run(["sh", "-c", cmd], input=os.environ["PROMPT_JSON"],
                           text=True, env=env, capture_output=True, check=True)
        return at
    config.heard_at = wrapped
"""


class SubscriptionStopEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        akconfig.write(cls.home, ["opus"])
        cls.hooks = Hooks(cls.home)
        cls.site = cls.home.root / "site"
        cls.site.mkdir()
        (cls.site / "sitecustomize.py").write_text(SITECUSTOMIZE)
        cls.pypath = f"{cls.site}:{ROOT}"

    def seat(self, name):
        self.home.write(f".agentkit/state/session-{name}.json",
                        {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["opus"]})
        for leaf in (f"hook-{name}.json", f"heard-{name}.json", f"stop-{name}.json"):
            (self.home.path / ".agentkit/state" / leaf).unlink(missing_ok=True)
        return name

    def fact(self, name):
        return json.loads((self.home.path / ".agentkit/state" / f"hook-{name}.json").read_text())

    def fire(self, event, payload, seat, env=None):
        fired = self.hooks.fire(event, payload, seat=seat, env=env)
        self.assertEqual(fired.code, 0, fired.err)
        return self.fact(seat)

    def test_empty_and_busy_lists_preserve_evidence_kind_and_holds(self):
        cases = (
            ("busy monitor and shell", "background_tasks", [MONITOR, SHELL], "",
             ["monitor", "shell"]),
            ("busy subagent waits", "background_tasks", [SUBAGENT], "background", ["subagent"]),
            ("empty background_tasks clears holds", "background_tasks", [], "", None),
            ("busy backgroundTasks", "backgroundTasks", [SHELL], "background", ["shell"]),
            ("empty backgroundTasks clears holds", "backgroundTasks", [], "", None),
        )
        for label, key, tasks, kind, holds in cases:
            with self.subTest(label):
                seat = self.seat("acme")
                if not tasks:
                    self.fire("Stop", {"transcript_path": transcript(self.home, "seed", "Started."),
                                       "background_tasks": [MONITOR]}, seat)
                fact = self.fire("StopFailure", {
                    key: tasks, "error": "billing_error", "last_assistant_message": BILLING,
                }, seat)
                self.assertEqual((fact["session"], fact["event"], fact["kind"], fact["text"],
                                  fact.get("error"), fact.get("holds")),
                                 (seat, "StopFailure", kind, BILLING, "billing_error", holds))
                state, named = watch.hook_state("claude", fact)[:2]
                self.assertEqual(state, "working" if kind == "background" else "at_prompt")
                self.assertIn(named, watch.marked_events("claude", "failed"))
                self.assertEqual(named in watch.marked_events("claude", "background"),
                                 kind == "background")

    def test_message_shapes_and_optional_error_type(self):
        cases = (
            ("missing message leaves text empty",
             {"error": "billing_error", "message": "ignore msg", "title": "ignore title"},
             "", "billing_error"),
            ("generic message does not hide type",
             {"error": "billing_error", "last_assistant_message": "API Error: Request failed"},
             "API Error: Request failed", "billing_error"),
            ("empty string does not hide type",
             {"error": "billing_error", "last_assistant_message": ""}, "", "billing_error"),
            ("blank whitespace does not hide type",
             {"error": "billing_error", "last_assistant_message": "   \n"},
             "   \n", "billing_error"),
            ("trailing newline preserved with type",
             {"error": "billing_error", "last_assistant_message": "API Error: 402\n"},
             "API Error: 402\n", "billing_error"),
            ("json escapes and embedded nul preserved",
             {"error": "billing_error", "last_assistant_message": ESCAPED,
              "background_tasks": [MONITOR]}, ESCAPED, "billing_error"),
            ("missing error omits error field",
             {"last_assistant_message": "Usage limit reached"}, "Usage limit reached", None),
            ("blank error omits error field",
             {"error": "  \n", "last_assistant_message": "Usage limit reached"},
             "Usage limit reached", None),
        )
        for label, extra, text, error in cases:
            with self.subTest(label):
                seat = self.seat("beta")
                payload = {"background_tasks": [], **extra}
                fact = self.fire("StopFailure", payload, seat)
                self.assertEqual((fact["event"], fact["text"]), ("StopFailure", text))
                if error is None:
                    self.assertNotIn("error", fact)
                else:
                    self.assertEqual(fact.get("error"), error)

    def test_child_and_ambiguous_agent_type_supply_no_evidence(self):
        cases = (
            ("child agent_id and agent_type", {"agent_id": "a1", "agent_type": "Explore"},
             [MONITOR], ["monitor"]),
            ("ambiguous agent_type alone", {"agent_type": "fix-api"}, [], None),
            ("camelCase subagentType", {"subagentType": "worker"}, [], None),
        )
        for label, marker, tasks, holds in cases:
            with self.subTest(label):
                seat = self.seat("gamma")
                fact = self.fire("StopFailure", {
                    **marker, "background_tasks": tasks, "error": "billing_error",
                    "last_assistant_message": BILLING, "message": "child msg",
                    "title": "child title",
                }, seat)
                self.assertEqual((fact["event"], fact["kind"], fact["text"], fact.get("holds")),
                                 ("StopFailure", "", "", holds))
                self.assertNotIn("error", fact)

    def test_successful_stop_stays_unchanged(self):
        for label, tasks, holds in (
            ("busy stop", [MONITOR], ["monitor"]),
            ("empty stop", [], None),
        ):
            with self.subTest(label):
                seat = self.seat("delta")
                said = transcript(self.home, f"ok-{len(tasks)}", "Started it.")
                fact = self.fire("Stop", {
                    "transcript_path": said, "background_tasks": tasks,
                    "last_assistant_message": "Started it.", "error": "billing_error",
                }, seat)
                self.assertEqual((fact["event"], fact["kind"], fact["text"], fact.get("holds")),
                                 ("Stop", "", "", holds))
                self.assertNotIn("error", fact)

    def test_hook_time_preserved_and_newer_prompt_after_heard_at_wins(self):
        seat = self.seat("epsilon")
        timed = self.fire("StopFailure", {
            "background_tasks": [MONITOR], "error": "billing_error",
            "last_assistant_message": BILLING,
        }, seat, env={"PYTHONPATH": self.pypath, "CLOCK": "1234.5"})
        self.assertEqual((timed["at"], timed["error"], timed["holds"]),
                         (1234.5, "billing_error", ["monitor"]))

        seat = self.seat("zeta")
        prompt_cmd = self.hooks.commands("UserPromptSubmit")[0]
        fact = self.fire("StopFailure", {
            "background_tasks": [MONITOR], "error": "billing_error",
            "last_assistant_message": BILLING,
        }, seat, env={
            "PYTHONPATH": self.pypath, "CLOCK": "2000.0", "PROMPT_CLOCK": "2001.0",
            "PROMPT_AFTER_HEARD": prompt_cmd,
            "PROMPT_JSON": json.dumps({"hook_event_name": "UserPromptSubmit",
                                       "prompt": "go", "session_id": "x"}),
        })
        self.assertEqual((fact["event"], fact["text"], fact["at"]),
                         ("UserPromptSubmit", "", 2001.0))
        self.assertNotIn("error", fact)

    def test_failure_fields_helper_is_reusable_without_task_list(self):
        self.assertEqual(
            lifecycle.failure_fields({"hook_event_name": "StopFailure",
                                      "error": "billing_error",
                                      "last_assistant_message": "Denied\n"}),
            {"text": "Denied\n", "error": "billing_error"})
        self.assertEqual(
            lifecycle.failure_fields({"hook_event_name": "StopFailure",
                                      "error": "billing_error",
                                      "last_assistant_message": "Denied"}, sub=True),
            {"text": ""})
        self.assertEqual(
            lifecycle.failure_fields({"hook_event_name": "Stop",
                                      "error": "billing_error",
                                      "last_assistant_message": "Done."}),
            {"text": ""})


if __name__ == "__main__":
    unittest.main()
