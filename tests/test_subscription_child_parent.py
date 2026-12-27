"""A child StopFailure leaves the parent turn intact and updates only the work that child owns.

A child `StopFailure` is marked `child` in `hook-<seat>.json` and yields the parent's event,
words, error, state, and timestamp under `config.record_hook_fact`'s lock, whether its task list
(`background_tasks` or `backgroundTasks`) is missing, empty, or nonempty.  Standing parent facts
(`UserPromptSubmit`, `Stop` with work, `StopFailure` with evidence or blank) keep their visible
fields in both write orders; standalone child reports stay marked `child`, while nonempty child
work merges only into holds.
Black-box: Claude's registered hooks in a temporary Home (`tests/fixtures/hookdrive.py`).
"""

import itertools, json, shutil, sys, unittest
from pathlib import Path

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

# Test-only sitecustomize: optional fixed clock ($CLOCK) and hooks run immediately before
# `config.record_hook_fact` acquires the lock ($INTERLEAVE_CMD / $INTERLEAVE_STEPS).
SITECUSTOMIZE = """
import json, os, subprocess, time
from pathlib import Path
if "CLOCK" in os.environ:
    time.time = lambda: float(os.environ["CLOCK"])
if os.environ.get("INTERLEAVE_CMD"):
    from agentkit import config
    orig = config.record_hook_fact
    def wrapped(name, fact, *args, **kwargs):
        cmd = os.environ.pop("INTERLEAVE_CMD", "")
        if cmd:
            base = {k: v for k, v in os.environ.items() if k != "INTERLEAVE_CMD"}
            for clock, broken, payload in json.loads(os.environ["INTERLEAVE_STEPS"]):
                bad = Path.home() / ".agentkit/config.toml" if broken else None
                saved = bad.read_bytes() if bad else None
                try:
                    if bad: bad.write_text("[models")
                    subprocess.run(["sh", "-c", cmd], input=json.dumps(payload), text=True,
                                   env={**base, "CLOCK": str(clock)}, capture_output=True,
                                   check=True)
                finally:
                    if bad: bad.write_bytes(saved)
        return orig(name, fact, *args, **kwargs)
    config.record_hook_fact = wrapped
"""

# A looker from before `child` marking (#5279): parses `said` directly with `failure_fields`.
PREV_LOOKER = """import json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import lifecycle
said, *text = sys.stdin.read().split("\\0")
fields = lifecycle.failure_fields(json.loads(said)) if said else {"text": text[0]}
open(os.path.expanduser("~/heard.json"), "w").write(json.dumps(fields))
"""


def summary(fact):
    return (fact["event"], fact["kind"], fact["at"], fact["text"],
            fact.get("error"), fact.get("holds"), fact.get("child"))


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

    def interleave(self, event, payload, seat, clock, steps):
        return self.fire(event, payload, seat, env={
            "PYTHONPATH": self.pypath, "CLOCK": str(clock), "INTERLEAVE_CMD": self.fail_cmd,
            "INTERLEAVE_STEPS": json.dumps([[c, b, {"hook_event_name": "StopFailure", **p}]
                                            for c, b, p in steps]),
        })

    def race(self, order, parent_event, parent_payload, child_payload, seat):
        if order == "parent-first":
            self.fire(parent_event, parent_payload, seat,
                      env={"PYTHONPATH": self.pypath, "CLOCK": "2000.0"})
            return self.fire("StopFailure", child_payload, seat,
                             env={"PYTHONPATH": self.pypath, "CLOCK": "2001.0"})
        return self.interleave(parent_event, parent_payload, seat, 2000.0,
                               [(2001.0, False, child_payload)])

    def test_parent_prompt_survives_child_failure_in_both_write_orders(self):
        children = (
            ("missing list, agent_id, billing", {"agent_id": "a1", **CHILD_BILLING}),
            ("empty background_tasks, agentId, blank", {"agentId": "a2", "background_tasks": []}),
            ("empty backgroundTasks, agent_type, billing",
             {"agent_type": "fix-api", "backgroundTasks": [], **CHILD_BILLING}),
            ("missing list, subagentType, blank", {"subagentType": "worker"}),
        )
        for order in ("parent-first", "child-first"):
            for label, child in children:
                with self.subTest(f"{order}: {label}"):
                    seat = self.seat()
                    fact = self.race(order, "UserPromptSubmit", PROMPT, child, seat)
                    self.assertEqual(summary(fact),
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
                        self.assertEqual(summary(fact), ("StopFailure", kind, 2000.0, BILLING,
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
                    parent = {"transcript_path": transcript(self.home, seat, "Running."),
                              "background_tasks": [MONITOR, SUBAGENT]}
                    fact = self.race(order, "Stop", parent, child, seat)
                    self.assertEqual((fact["event"], fact["kind"], fact["text"], fact.get("error"),
                                      fact.get("holds"), fact.get("child")),
                                     ("Stop", "background", "", None, ["monitor", "subagent"],
                                      None))
                    self.assertGreaterEqual(fact["at"], 2000.0)
                    self.assertLess(fact["at"], 2001.0)
                    self.assertEqual(self.cut_off(seat), ("turn", expected_line))

    def test_standalone_child_blank_parent_nonempty_work_and_looker(self):
        for label, payload in (
            ("missing list", {"agent_id": "a1", **CHILD_BILLING}),
            ("empty background_tasks", {"agentId": "a2", "background_tasks": [], **CHILD_BILLING}),
            ("empty backgroundTasks", {"agent_type": "fix-api", "backgroundTasks": [], **CHILD_BILLING}),
            ("type-only agentType", {"agentType": "worker", "background_tasks": [], **CHILD_BILLING}),
            ("type-only subagentType", {"subagentType": "worker", **CHILD_BILLING}),
            ("type-only subagent_type", {"subagent_type": "worker", "backgroundTasks": []}),
        ):
            with self.subTest(f"standalone: {label}"):
                seat = self.seat()
                fact = self.fire("StopFailure", payload, seat,
                                 env={"PYTHONPATH": self.pypath, "CLOCK": "2000.0"})
                self.assertEqual(summary(fact), ("StopFailure", "", 2000.0, "", None, None, True))
                files = {p.name for p in (self.home.path / ".agentkit/state").glob(f"*{seat}*")}
                self.assertEqual(files, {f"session-{seat}.json", f"hook-{seat}.json",
                                         f"heard-{seat}.json", f".hook-{seat}.lock",
                                         f".heard-{seat}.lock", f".session-{seat}.lock"})

        for label, blank_parent in (("bare blank", {}), ("empty blank", {"background_tasks": []})):
            with self.subTest(label):
                seat = self.seat()
                fact = self.race("child-first", "UserPromptSubmit", PROMPT, blank_parent, seat)
                self.assertEqual(summary(fact), ("StopFailure", "", 2001.0, "", None, None, None))
                after = self.fire("StopFailure", {"agent_id": "a1", "background_tasks": [],
                                                  **CHILD_BILLING}, seat,
                                  env={"PYTHONPATH": self.pypath, "CLOCK": "2002.0"})
                self.assertEqual(summary(after), summary(fact))

        working = {"agent_id": "a1", "background_tasks": [SUBAGENT], **CHILD_BILLING}
        finished = {"agent_id": "a1", "backgroundTasks": []}
        bare = {"agent_id": "a1"}
        for order in ("parent-first", "child-first"):
            with self.subTest(f"child work cleared: {order}"):
                seat = self.seat()
                fact = self.race(order, "StopFailure", working, finished, seat)
                self.assertEqual(summary(fact), ("StopFailure", "", 2001.0, "", None, None, True))
                self.assertEqual(self.cut_off(seat), (None, None))
        seat = self.seat()
        self.fire("StopFailure", working, seat, env={"PYTHONPATH": self.pypath, "CLOCK": "1999.0"})
        inherited = self.interleave("UserPromptSubmit", PROMPT, seat, 2000.0, [(2001.0, True, bare)])
        self.assertEqual((inherited["event"], inherited["at"], inherited.get("holds"),
                          inherited.get("child"), self.cut_off(seat)[0]),
                         ("UserPromptSubmit", 2000.0, ["subagent"], None, "turn"))
        seat = self.seat()
        kept = self.interleave("StopFailure", {**PARENT_FAILED, "background_tasks": []}, seat,
                               1999.0, [(2000.0, False, working), (2001.0, True, bare)])
        self.assertEqual(summary(kept),
                         ("StopFailure", "", 1999.0, BILLING, "billing_error", ["subagent"], None))
        self.assertEqual(self.cut_off(seat)[0], "work")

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
