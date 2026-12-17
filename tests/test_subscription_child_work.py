"""Child StopFailure reports change only the work that child owns, leaving the parent turn intact.

Exercises Claude's registered hooks (`tests/fixtures/hookdrive.py`)."""

import json, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agentkit import watch
from fixtures.hookdrive import transcript
import test_subscription_child_parent as child_parent
from test_subscription_child_parent import CHILD_BILLING, PARENT_FAILED, PROMPT, summary
from test_subscription_stop_evidence import BILLING, MONITOR, SHELL, SUBAGENT

SHELL_A = {"id": "s1", "type": "shell", "status": "running", "description": "sleep 60"}
SHELL_B = {"id": "s2", "type": "shell", "status": "running", "description": "sleep 90"}


def child_body(who, tasks=None, key="background_tasks", **extra):
    return {**who, **({key: list(tasks)} if tasks is not None else {}), **extra}


class SubscriptionChildWork(unittest.TestCase):
    seat = child_parent.SubscriptionChildParent.seat
    fact = child_parent.SubscriptionChildParent.fact
    cut_off = child_parent.SubscriptionChildParent.cut_off

    @classmethod
    def setUpClass(cls):
        child_parent.SubscriptionChildParent.setUpClass.__func__(cls)
        cls.cmds = {
            "UserPromptSubmit": cls.hooks.commands("UserPromptSubmit")[0],
            "StopFailure": cls.fail_cmd,
            "Stop": next(c for c in cls.hooks.commands("Stop") if "orchestrator-stop.sh" in c),
        }

    def fire(self, event, payload, seat, clock, after=None):
        env = {"PYTHONPATH": self.pypath, "CLOCK": str(clock)}
        if after is not None:
            ev, clk, body = after
            env.update(INTERLEAVE_CMD=self.cmds[ev],
                       INTERLEAVE_STEPS=json.dumps([[clk, False, {"hook_event_name": ev, **body}]]))
        fired = self.hooks.fire(event, payload, seat=seat, env=env)
        self.assertEqual(fired.code, 0, fired.err)
        return self.fact(seat)

    def stop_body(self, seat, *tasks):
        return {"transcript_path": transcript(self.home, seat, "Ok."),
                "background_tasks": list(tasks)}

    def test_nonempty_child_protects_parent_turn_and_coexists_with_parent_monitor(self):
        c_sub = child_body({"agent_id": "a1"}, [SUBAGENT], **CHILD_BILLING)
        c_mon = child_body({"agentId": "a1"}, [MONITOR], "backgroundTasks", **CHILD_BILLING)
        cases = (
            ("prompt", "UserPromptSubmit", PROMPT, c_sub,
             ("UserPromptSubmit", "", 2000.0, "", None, ["subagent"], None),
             ("working", "UserPromptSubmit")),
            ("failure", "StopFailure", PARENT_FAILED, c_sub,
             ("StopFailure", "", 2000.0, BILLING, "billing_error", ["subagent"], None),
             ("at_prompt", "StopFailure")),
            ("monitor", "Stop", None, c_mon,
             ("Stop", "", None, "", None, ["monitor", "monitor"], None),
             ("at_prompt", "Stop")),
        )
        for order in ("parent-first", "child-first"):
            for label, event, payload, child, want, hook_state in cases:
                with self.subTest(f"{order}: {label}"):
                    seat = self.seat()
                    body = self.stop_body(seat, MONITOR) if payload is None else payload
                    if order == "parent-first":
                        self.fire(event, body, seat, 2000.0)
                        fact = self.fire("StopFailure", child, seat, 2001.0)
                    else:
                        fact = self.fire(event, body, seat, 2000.0, ("StopFailure", 2001.0, child))
                    at = fact["at"] if want[2] is None else want[2]
                    self.assertEqual(summary(fact), want[:2] + (at,) + want[3:])
                    self.assertTrue(2000.0 <= fact["at"] < 2001.0)
                    self.assertEqual(watch.hook_state("claude", fact)[:2], hook_state)

    def test_child_repeat_release_omitted_list_and_out_of_order_siblings(self):
        a1, a2 = {"agent_id": "a1"}, {"agent_id": "a2"}
        seat = self.seat()
        self.fire("Stop", self.stop_body(seat, MONITOR), seat, 2000.0)
        self.fire("StopFailure", child_body(a1, [SHELL]), seat, 2001.0)
        self.assertEqual(self.fire("StopFailure", child_body(a1, [SHELL]), seat, 2002.0)["holds"],
                         ["monitor", "shell"])
        # Omitted list releases nothing; sibling writing at 2004 cannot block a1's release at 2003.
        self.assertEqual(
            self.fire("StopFailure", child_body(a1, **CHILD_BILLING), seat, 2002.5)["holds"],
            ["monitor", "shell"])
        fact = self.fire("StopFailure", child_body(a1, [], "backgroundTasks"), seat, 2003.0,
                         ("StopFailure", 2004.0, child_body(a2, [MONITOR])))
        self.assertEqual(fact["holds"], ["monitor", "monitor"])
        self.assertEqual(self.fire("StopFailure", child_body(a2, []), seat, 2005.0)["holds"],
                         ["monitor"])
        # Older child update cannot undo a later release that wrote first.
        seat2 = self.seat()
        self.fire("UserPromptSubmit", PROMPT, seat2, 2000.0)
        fact = self.fire("StopFailure", child_body(a1, [SHELL]), seat2, 2001.0,
                         ("StopFailure", 2002.0, child_body(a1, [])))
        self.assertIsNone(fact.get("holds"))
        self.assertEqual(self.cut_off(seat2), ("turn", watch.MIDTURN_LINE))

    def test_parent_inventory_clears_earlier_retains_later_and_prompt_accepts_2002(self):
        a1, a2 = {"agent_id": "a1"}, {"agent_id": "a2"}
        seat = self.seat()
        self.fire("Stop", self.stop_body(seat, MONITOR), seat, 2001.0)
        fact = self.fire("StopFailure", child_body(a1, [SHELL]), seat, 2002.0,
                         ("UserPromptSubmit", 2003.0, PROMPT))
        self.assertEqual(summary(fact),
                         ("UserPromptSubmit", "", 2003.0, "", None, ["monitor", "shell"], None))
        line = f"{watch.MIDTURN_LINE} {watch.HELD_LINE.format('monitor, shell')}"
        self.assertEqual(self.cut_off(seat), ("turn", line))
        for event in ("Stop", "StopFailure"):
            with self.subTest(event=event):
                def parent(s):
                    return (self.stop_body(s) if event == "Stop"
                            else {**PARENT_FAILED, "background_tasks": []})
                seat = self.seat()
                late = self.fire("StopFailure", child_body(a1, [SHELL]), seat, 2001.0,
                                 (event, 2002.0, parent(seat)))
                self.assertEqual((late["event"], late.get("holds")), (event, None))
                self.assertEqual(self.cut_off(seat), (None, None))
                seat2 = self.seat()
                self.fire("StopFailure", child_body(a1, [MONITOR]), seat2, 2001.0)
                fact = self.fire(event, parent(seat2), seat2, 2002.0,
                                 ("StopFailure", 2003.0, child_body(a2, [SHELL])))
                self.assertEqual((fact["event"], fact.get("holds")), (event, ["shell"]))
                self.assertEqual(self.cut_off(seat2), ("work", watch.HELD_LINE.format("shell")))

    def test_anonymous_task_ids_type_only_clear_and_standalone_classification(self):
        seat = self.seat()
        self.fire("StopFailure", child_body({"agent_type": "worker"}, [SHELL_A], **CHILD_BILLING),
                  seat, 2001.0)
        self.fire("StopFailure", child_body({"agentType": "worker"}, [SHELL_A]), seat, 2002.0)
        b_body = child_body({"subagentType": "worker"}, [SHELL_B], "backgroundTasks")
        fact = self.fire("StopFailure", b_body, seat, 2003.0)
        self.assertEqual(summary(fact),
                         ("StopFailure", "background", 2003.0, "", None, ["shell", "shell"], "work"))
        self.assertEqual(watch.hook_state("claude", fact)[:2],
                         ("at_prompt", "StopFailure/background"))
        self.assertEqual(self.cut_off(seat), ("work", watch.HELD_LINE.format("shell, shell")))
        for i, marker in enumerate((child_body({"agent_type": "worker"}, []),
                                    child_body({"subagent_type": "worker"}, [], "backgroundTasks"))):
            self.assertEqual(self.fire("StopFailure", marker, seat, 2004.0 + i * 0.1).get("holds"),
                             ["shell", "shell"])
        fact = self.fire("Stop", self.stop_body(seat), seat, 2005.0)
        self.assertEqual((fact.get("holds"), self.cut_off(seat)), (None, (None, None)))
        for tasks, want in ((["job-17"], (True, None)), ([MONITOR, "job-17"], ("work", ["monitor"]))):
            s = self.seat()
            got = self.fire("StopFailure", child_body({"agent_type": "worker"}, tasks), s, 2001.0)
            self.assertEqual((got.get("child"), got.get("holds"), self.cut_off(s)), (*want, (None, None)))
        # Repeating a legacy type-only child list does not duplicate tasks.
        legacy = [{"type": "monitor", "status": "running"}, {"type": "shell", "status": "running"}]
        for event, marker in (("StopFailure", {"child": "work"}),
                              ("StopFailure", {"child": 2001.0}),
                              ("UserPromptSubmit", {"child_work_at": 2001.0})):
            with self.subTest(event=event, marker=marker):
                s = self.seat()
                self.home.write(f".agentkit/state/hook-{s}.json", {
                    "session": s, "event": event, "kind": "", "text": "",
                    "at": 2001.0 if marker == {"child": "work"} else 2002.0,
                    "holds": ["monitor", "shell"], **marker})
                got = self.fire("StopFailure", child_body({"agent_type": "worker"}, legacy),
                                s, 2003.0)
                owed = "turn" if event == "UserPromptSubmit" else "work"
                self.assertEqual((got.get("holds"), self.cut_off(s)[0]), (["monitor", "shell"], owed))


if __name__ == "__main__":
    unittest.main()
