"""A delayed parent list can change what a login switch cuts off under a newer turn."""

import json
import unittest
from itertools import product

from fixtures.sandbox import Sandbox
from agentkit import config, lifecycle, watch
from test_subscription_stop_evidence import MONITOR, SHELL, SUBAGENT

SEAT = "fix-api"
PROMPT = {"session": SEAT, "event": "UserPromptSubmit", "kind": "", "text": "", "at": 2003}
EVENTS = ("Stop", "StopFailure")


def stop(event, at, *tasks, child=False, **extra):
    return lifecycle.stop_fact(SEAT, {"hook_event_name": event, "background_tasks": list(tasks),
                                      "error": "billing_error", "last_assistant_message": "Denied",
                                      **extra},
                               at, sub=child)


class ParentInventory(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {"cwd": str(self.root)})
        self.path = config.hook_facts_path(SEAT)

    def record(self, *facts):
        for fact in facts:
            config.record_hook_fact(SEAT, fact)

    def check(self, visible, work):
        fact = lifecycle.facts(SEAT)
        for key in ("session", "event", "kind", "at", "text", "error", "child"):
            self.assertEqual(fact.get(key), visible.get(key), key)
        self.assertEqual(fact.get("holds"), work or None)
        self.assertEqual(lifecycle.held_work(fact), work)
        if visible["event"] == "UserPromptSubmit":
            line = watch.MIDTURN_LINE
            if work:
                line += " " + watch.HELD_LINE.format(", ".join(work))
            self.assertEqual(watch.cut_off(self.cfg, SEAT), ("turn", line))

    def test_delayed_list_clears_replaces_or_starts_work_under_a_prompt(self):
        for event in EVENTS:
            for legacy in (False, True):
                for before, tasks, expected in (([MONITOR], [], []),
                                                ([MONITOR], [SHELL], ["shell"]),
                                                ([], [SHELL], ["shell"])):
                    with self.subTest(event=event, legacy=legacy, before=before, tasks=tasks):
                        if legacy:
                            carried = {"holds": ["monitor"]} if before else {}
                            self.path.write_text(json.dumps({**PROMPT, **carried}))
                        else:
                            self.path.unlink(missing_ok=True)
                            self.record(stop("Stop", 2001, *before), PROMPT)
                        self.record(stop(event, 2002, *tasks))
                        self.check(PROMPT, expected)
                        self.record(stop("StopFailure", 2001.5, SUBAGENT))
                        self.check(PROMPT, expected)

    def test_newer_list_or_clear_survives_a_prompt_and_an_older_list(self):
        for event in EVENTS:
            for tasks, expected in (([SHELL], ["shell"]), ([], [])):
                with self.subTest(event=event, tasks=tasks):
                    self.path.unlink(missing_ok=True)
                    self.record(stop("Stop", 2000, MONITOR), stop(event, 2002, *tasks),
                                PROMPT, stop("Stop", 2001, SUBAGENT))
                    self.check(PROMPT, expected)

    def test_a_prompt_carries_the_time_of_child_work_past_older_parent_lists(self):
        initial = stop("Stop", 2000, MONITOR)
        working = stop("StopFailure", 2002, SUBAGENT, child=True)
        bare = lifecycle.stop_fact(SEAT, {"hook_event_name": "StopFailure"}, 2002.5, sub=True)
        for before, after, event, tasks in product(
                ([], [initial]), ([], [bare]), EVENTS, ([], [SHELL])):
            with self.subTest(before=before, after=after, event=event, tasks=tasks):
                self.path.unlink(missing_ok=True)
                self.record(*before, working, *after, PROMPT, stop(event, 2001, *tasks))
                self.check(PROMPT, [*([t["type"] for t in tasks]), "subagent"])
                self.record(stop(event, 2002.25, MONITOR))
                self.check(PROMPT, ["monitor"])

    def test_a_parent_clear_still_blocks_older_lists_after_newer_child_work_ends(self):
        working = stop("StopFailure", 2003, SUBAGENT, child=True, agent_id="a1")
        carried = dict(PROMPT, at=2004)
        prompt = dict(PROMPT, at=2007)
        for newer, older in product(EVENTS, repeat=2):
            clear = stop(newer, 2002)
            for order in ((clear, working), (working, clear), (working, carried, clear)):
                with self.subTest(newer=newer, older=older, order=order):
                    self.path.unlink(missing_ok=True)
                    self.record(stop("Stop", 2000, MONITOR), *order)
                    self.check(carried if carried in order else clear, ["subagent"])
                    self.record(stop("StopFailure", 2005, SUBAGENT, child=True, agent_id="a1"),
                                stop("StopFailure", 2006, child=True, agent_id="a1"), prompt,
                                stop(older, 2001, SHELL))
                    self.check(prompt, [])

    def test_a_blank_child_yields_the_event_without_rolling_back_a_parent_clear(self):
        prompt = dict(PROMPT, at=2006)
        for clear, event, tasks in product(EVENTS, EVENTS, ([], [SHELL])):
            with self.subTest(clear=clear, event=event, tasks=tasks):
                self.path.unlink(missing_ok=True)
                blank = stop("StopFailure", 2005, child=True, agent_id="a1")
                self.record(stop(clear, 2002), PROMPT,
                            stop("StopFailure", 2004, SUBAGENT, child=True, agent_id="a1"), blank)
                self.check(PROMPT, [])
                self.record(stop(event, 2000, *tasks))
                self.check(PROMPT, [])
                self.record(prompt, stop(event, 2001, SHELL))
                self.check(prompt, [])

    def test_legacy_stop_and_unambiguous_background_list_date_the_work(self):
        for old, expected in ((stop("Stop", 2002, MONITOR), ["monitor"]),
                              (dict(PROMPT, event="Stop", at=2002), []),
                              (stop("StopFailure", 2002, SUBAGENT), ["subagent"])):
            with self.subTest(old=old):
                self.path.write_text(json.dumps(old))
                self.record(PROMPT, stop("StopFailure", 2001, SHELL))
                self.check(PROMPT, expected)

    def test_notice_and_bare_failure_carry_work_and_keep_their_own_evidence(self):
        notice = dict(PROMPT, event="Notification", kind="permission_prompt", text="Allow?")
        failure = lifecycle.stop_fact(SEAT, {"hook_event_name": "StopFailure", "error": "timeout",
                                             "last_assistant_message": "Too slow\n"}, 2004)
        self.record(stop("Stop", 2000, MONITOR), notice, stop("StopFailure", 2001, SHELL))
        self.check(notice, ["shell"])
        self.record(failure)
        self.check(failure, ["shell"])
        self.record(stop("StopFailure", 2002, SUBAGENT))
        self.check(failure, ["subagent"])
        self.record(dict(PROMPT, event="Stop", at=2005))
        self.check(dict(PROMPT, event="Stop", at=2005), [])

    def test_keep_vetoes_a_list(self):
        self.record(stop("Stop", 2001, MONITOR), PROMPT)
        for at in (2002, 2004):
            config.record_hook_fact(SEAT, stop("StopFailure", at), lambda standing: True)
        self.check(PROMPT, ["monitor"])


if __name__ == "__main__":
    unittest.main()
