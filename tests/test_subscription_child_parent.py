"""A child StopFailure reporting no work leaves the parent turn and its background work intact.

A child `StopFailure` is marked `child` in `hook-<seat>.json`; only one with a missing or empty
background task list (`background_tasks` or `backgroundTasks`) yields to parent facts under the
hook record lock (`config.record_hook_fact`).  A standing parent fact -- a `UserPromptSubmit`, a
`Stop` holding background work, or a `StopFailure` with its own evidence or even blank -- keeps
ownership of its `event`, `kind`, `at`, `text`, `error`, and `holds` against such a child,
including when the parent was heard earlier and finishes writing after the child.  Without a
standing parent, the standalone blank child report stays, marked `child` so real blank parent
failures are not hidden.  Nonempty child work keeps its existing timestamp ordering.
Black-box: Claude's registered hooks fired in a temporary Home (`tests/fixtures/hookdrive.py`).
"""

import itertools
import json
import shutil
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agentkit import watch
from fixtures import akconfig
from fixtures.akbin import Home
from fixtures.hookdrive import Hooks, transcript
from test_subscription_stop_evidence import BILLING, MONITOR, SUBAGENT

PROMPT = {"prompt": "go", "session_id": "x"}
CHILD_BILLING = {"error": "billing_error", "last_assistant_message": "child billing refusal"}
PARENT_FAILED = {"error": "billing_error", "last_assistant_message": BILLING}

# Test-only sitecustomize: optional fixed clock ($CLOCK) and one hook run immediately before
# `config.record_hook_fact` acquires the lock ($INTERLEAVE_CMD), exercising child-before-parent
# write order after the parent already took its earlier `heard_at`.
SITECUSTOMIZE = """
import os, subprocess, time
if "CLOCK" in os.environ:
    time.time = lambda: float(os.environ["CLOCK"])
if os.environ.get("INTERLEAVE_CMD"):
    from pathlib import Path
    from agentkit import config
    orig = config.record_hook_fact
    def wrapped(name, fact, *args, **kwargs):
        cmd = os.environ.pop("INTERLEAVE_CMD", "")
        if cmd:
            env = {k: v for k, v in os.environ.items() if k != "INTERLEAVE_CMD"}
            env["CLOCK"] = os.environ["INTERLEAVE_CLOCK"]
            bad = Path.home() / ".agentkit/config.toml" if os.environ.get("BREAK_CONFIG") else None
            saved = bad.read_bytes() if bad else None
            try:
                if bad:
                    bad.write_text("[models")
                subprocess.run(["sh", "-c", cmd], input=os.environ["INTERLEAVE_JSON"],
                               text=True, env=env, capture_output=True, check=True)
            finally:
                if bad:
                    bad.write_bytes(saved)
        return orig(name, fact, *args, **kwargs)
    config.record_hook_fact = wrapped
"""

# A looker from before `child` marking (#5279): parses `said` as a StopFailure payload and passes
# it directly to `lifecycle.failure_fields`.
PREV_LOOKER = """import json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import lifecycle
said, *text = sys.stdin.read().split("\\0")
fields = lifecycle.failure_fields(json.loads(said)) if said else {"text": text[0]}
open(os.path.expanduser("~/heard.json"), "w").write(json.dumps(fields))
"""


class SubscriptionChildParent(unittest.TestCase):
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
        cls.fail_cmd = cls.hooks.commands("StopFailure")[0]

    def seat(self):
        name = next(self.names)
        self.home.write(f".agentkit/state/session-{name}.json",
                        {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["opus"]})
        return name

    def fact(self, seat):
        return json.loads((self.home.path / f".agentkit/state/hook-{seat}.json").read_text())

    def fire(self, event, payload, seat, env=None):
        fired = self.hooks.fire(event, payload, seat=seat, env=env)
        self.assertEqual(fired.code, 0, fired.err)
        return self.fact(seat)

    def cut_off(self, seat):
        done = self.home.run(
            sys.executable, "-c",
            "import json, sys; from agentkit import config, watch; "
            "print(json.dumps(watch.cut_off(config.load(), sys.argv[1])))",
            seat, env={"PYTHONPATH": str(ROOT)})
        self.assertEqual(done.code, 0, done.err)
        return tuple(json.loads(done.out))

    def race(self, order, parent_event, parent_payload, child_payload, seat):
        parent_env = {"PYTHONPATH": self.pypath, "CLOCK": "2000.0"}
        child_env = {"PYTHONPATH": self.pypath, "CLOCK": "2001.0"}
        if order == "parent-first":
            self.fire(parent_event, parent_payload, seat, env=parent_env)
            return self.fire("StopFailure", child_payload, seat, env=child_env)
        return self.fire(parent_event, parent_payload, seat, env={
            **parent_env, "INTERLEAVE_CMD": self.fail_cmd, "INTERLEAVE_CLOCK": "2001.0",
            "INTERLEAVE_JSON": json.dumps({"hook_event_name": "StopFailure", **child_payload}),
        })

    def test_parent_prompt_survives_child_failure_in_both_write_orders(self):
        children = (
            ("missing list, agent_id, billing", {"agent_id": "a1", **CHILD_BILLING}),
            ("empty background_tasks, agentId, blank",
             {"agentId": "a2", "background_tasks": []}),
            ("empty backgroundTasks, agent_type, billing",
             {"agent_type": "fix-api", "backgroundTasks": [], **CHILD_BILLING}),
            ("missing list, subagentType, blank", {"subagentType": "worker"}),
        )
        for order in ("parent-first", "child-first"):
            for label, child in children:
                with self.subTest(f"{order}: {label}"):
                    seat = self.seat()
                    fact = self.race(order, "UserPromptSubmit", PROMPT, child, seat)
                    self.assertEqual((fact["event"], fact["kind"], fact["at"], fact["text"],
                                      fact.get("error"), fact.get("holds"), fact.get("child")),
                                     ("UserPromptSubmit", "", 2000.0, "", None, None, None))
                    self.assertEqual(self.cut_off(seat), ("turn", watch.MIDTURN_LINE))

    def test_parent_failed_turn_keeps_evidence_and_holds_in_both_write_orders(self):
        parents = (
            ("with holds", {**PARENT_FAILED, "background_tasks": [MONITOR, SUBAGENT]},
             "background", ["monitor", "subagent"]),
            ("bare", PARENT_FAILED, "", None),
        )
        children = (
            ("empty background_tasks, agent_id, billing",
             {"agent_id": "a1", "background_tasks": [], **CHILD_BILLING}),
            ("empty backgroundTasks, agent_type, blank",
             {"agent_type": "fix-api", "backgroundTasks": []}),
            ("missing list, agentId, billing", {"agentId": "a2", **CHILD_BILLING}),
        )
        for order in ("parent-first", "child-first"):
            for plabel, parent, kind, holds in parents:
                for clabel, child in children:
                    with self.subTest(f"{order}: {plabel} vs {clabel}"):
                        seat = self.seat()
                        fact = self.race(order, "StopFailure", parent, child, seat)
                        self.assertEqual((fact["event"], fact["kind"], fact["at"], fact["text"],
                                          fact.get("error"), fact.get("holds"), fact.get("child")),
                                         ("StopFailure", kind, 2000.0, BILLING,
                                          "billing_error", holds, None))

    def test_parent_stop_with_work_keeps_holds_in_both_write_orders(self):
        children = (
            ("empty background_tasks, agent_id, billing",
             {"agent_id": "a1", "background_tasks": [], **CHILD_BILLING}),
            ("empty backgroundTasks, subagentType, blank",
             {"subagentType": "worker", "backgroundTasks": []}),
            ("missing list, agent_type, billing", {"agent_type": "fix-api", **CHILD_BILLING}),
        )
        expected_line = f"{watch.MIDTURN_LINE} {watch.HELD_LINE.format('monitor, subagent')}"
        for order in ("parent-first", "child-first"):
            for label, child in children:
                with self.subTest(f"{order}: {label}"):
                    seat = self.seat()
                    said = transcript(self.home, seat, "Running.")
                    parent = {"transcript_path": said, "background_tasks": [MONITOR, SUBAGENT]}
                    fact = self.race(order, "Stop", parent, child, seat)
                    self.assertEqual((fact["event"], fact["kind"], fact["text"],
                                      fact.get("error"), fact.get("holds"), fact.get("child")),
                                     ("Stop", "background", "", None, ["monitor", "subagent"],
                                      None))
                    self.assertGreaterEqual(fact["at"], 2000.0)
                    self.assertLess(fact["at"], 2001.0)
                    self.assertEqual(self.cut_off(seat), ("turn", expected_line))

    def test_standalone_child_blank_parent_and_looker_compatibility(self):
        for label, payload in (
            ("missing list", {"agent_id": "a1", **CHILD_BILLING}),
            ("empty background_tasks", {"agentId": "a2", "background_tasks": [], **CHILD_BILLING}),
            ("empty backgroundTasks",
             {"agent_type": "fix-api", "backgroundTasks": [], **CHILD_BILLING}),
            ("type-only agentType", {"agentType": "worker", "background_tasks": [],
                                     **CHILD_BILLING}),
            ("type-only subagentType", {"subagentType": "worker", **CHILD_BILLING}),
            ("type-only subagent_type", {"subagent_type": "worker", "backgroundTasks": []}),
        ):
            with self.subTest(f"standalone: {label}"):
                seat = self.seat()
                fact = self.fire("StopFailure", payload, seat,
                                 env={"PYTHONPATH": self.pypath, "CLOCK": "2000.0"})
                self.assertEqual((fact["event"], fact["kind"], fact["at"], fact["text"],
                                  fact.get("error"), fact.get("holds"), fact.get("child")),
                                 ("StopFailure", "", 2000.0, "", None, None, True))
                files = {p.name for p in (self.home.path / ".agentkit/state").glob(f"*{seat}*")}
                self.assertEqual(files, {f"session-{seat}.json", f"hook-{seat}.json",
                                         f"heard-{seat}.json", f".hook-{seat}.lock",
                                         f".heard-{seat}.lock"})

        for label, blank_parent in (("bare blank parent", {}),
                                    ("empty list blank parent", {"background_tasks": []})):
            with self.subTest(label):
                seat = self.seat()
                fact = self.race("child-first", "UserPromptSubmit", PROMPT, blank_parent, seat)
                self.assertEqual((fact["event"], fact["at"], fact["text"],
                                  fact.get("error"), fact.get("child")),
                                 ("StopFailure", 2001.0, "", None, None))
                after = self.fire("StopFailure", {"agent_id": "a1", "background_tasks": [],
                                                  **CHILD_BILLING}, seat,
                                  env={"PYTHONPATH": self.pypath, "CLOCK": "2002.0"})
                self.assertEqual(after, fact)

        working = {"agent_id": "a1", "background_tasks": [SUBAGENT], **CHILD_BILLING}
        finished = {"agent_id": "a1", "backgroundTasks": []}
        for order in ("parent-first", "child-first"):
            with self.subTest(f"child work cleared: {order}"):
                seat = self.seat()
                fact = self.race(order, "StopFailure", working, finished, seat)
                self.assertEqual((fact["event"], fact["kind"], fact["at"], fact["text"],
                                  fact.get("error"), fact.get("holds"), fact.get("child")),
                                 ("StopFailure", "", 2001.0, "", None, None, True))
                self.assertEqual(self.cut_off(seat), (None, None))
        seat = self.seat()
        self.fire("StopFailure", working, seat, env={"PYTHONPATH": self.pypath, "CLOCK": "1999.0"})
        inherited = self.fire("UserPromptSubmit", PROMPT, seat, env={
            "PYTHONPATH": self.pypath, "CLOCK": "2000.0", "INTERLEAVE_CMD": self.fail_cmd,
            "INTERLEAVE_CLOCK": "2001.0", "BREAK_CONFIG": "1",
            "INTERLEAVE_JSON": json.dumps({"hook_event_name": "StopFailure", "agent_id": "a1"}),
        })
        self.assertEqual((inherited["event"], inherited["at"], inherited.get("holds"),
                          inherited.get("child"), self.cut_off(seat)[0]),
                         ("UserPromptSubmit", 2000.0, ["subagent"], None, "turn"))

        prev = self.home.root / "prev"
        shutil.copytree(ROOT / "hooks", prev / "hooks")
        shutil.copytree(ROOT / "agentkit", prev / "agentkit")
        (prev / "agentkit/looker.py").write_text(PREV_LOOKER)
        heard = self.home.path / "heard.json"
        for label, payload, expected in (
            ("parent", PARENT_FAILED, {"text": BILLING, "error": "billing_error"}),
            ("child", {"agent_id": "a1", **CHILD_BILLING}, {"text": ""}),
        ):
            with self.subTest(f"prev looker: {label}"):
                heard.unlink(missing_ok=True)
                done = self.home.run(
                    "bash", str(prev / "hooks/seat-state.sh"),
                    input=json.dumps({"hook_event_name": "StopFailure", **payload}),
                    env={"AGENTKIT_SESSION": self.seat()})
                self.assertEqual((done.code, json.loads(heard.read_text())), (0, expected))


if __name__ == "__main__":
    unittest.main()
