"""A failed Claude turn with no background list keeps its evidence, never over a newer prompt.

A bare `StopFailure` is heard where its fact is put down (`looker.record`): one moment, taken
once, so a prompt heard after it stays the seat's fact.  The fact keeps the parent's exact
`last_assistant_message` as `text` and its optional `error` type as `error`
(`lifecycle.failure_fields`, from the payload the hook hands over), a type alone leaving `text`
empty.  A child's or an ambiguous `agent_type`'s failure supplies neither, not even through its
message or title; it is heard as before, and cannot erase a parent's failure already down.  A
looker from before, swapped in under the hook by a checkout swap, still hears the failure.
Black-box: Claude's registered hooks fired in a temporary Home (`tests/fixtures/hookdrive.py`).
"""

import itertools
import json
import shutil
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import Home
from fixtures.hookdrive import Hooks
from test_subscription_stop_evidence import BILLING, ESCAPED, ROOT, SITECUSTOMIZE

PARENT = {"error": "billing_error", "last_assistant_message": BILLING}
NOTICE = {"message": "child msg", "title": "child title"}
CHILD = {"agent_id": "a1", "agent_type": "Explore", **NOTICE}
AMBIGUOUS = {"agent_type": "fix-api", **NOTICE}
# A looker from before failed turns handed their payload over: it hears an event's kind and one
# field after the owner's words, as for every event, and keeps that field as the fact's words.
OLD_LOOKER = """import os, sys
said, *text = sys.stdin.read().split("\\0")
def record(kind, text):
    open(os.path.expanduser("~/heard"), "w").write(text)
record(*sys.argv[4:], *text)
"""


class SubscriptionStopParent(unittest.TestCase):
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

    def seat(self):
        name = next(self.names)
        self.home.write(f".agentkit/state/session-{name}.json",
                        {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["opus"]})
        return name

    def fire(self, seat, payload, env=None):
        fired = self.hooks.fire("StopFailure", payload, seat=seat, env=env)
        self.assertEqual(fired.code, 0, fired.err)
        return json.loads((self.home.path / f".agentkit/state/hook-{seat}.json").read_text())

    def test_an_unopposed_failure_keeps_its_own_type_and_exact_words(self):
        for label, payload, text, error in (
            ("exact words, trailing newline and NUL, beside the type",
             {"error": "billing_error", "last_assistant_message": ESCAPED}, ESCAPED,
             "billing_error"),
            ("a type alone, notice words beside it, leaves text empty",
             {"error": "billing_error", **NOTICE}, "", "billing_error"),
            ("words with no type", {"last_assistant_message": "Usage limit reached"},
             "Usage limit reached", None),
            ("a child's supplies neither", {**PARENT, **CHILD}, "", None),
            ("an ambiguous agent_type's supplies neither", {**PARENT, **AMBIGUOUS}, "", None),
        ):
            with self.subTest(label):
                seat = self.seat()
                fact = self.fire(seat, payload)
                self.assertEqual((fact["session"], fact["event"], fact["kind"], fact["text"],
                                  fact.get("error"), fact.get("holds")),
                                 (seat, "StopFailure", "", text, error, None))

    def test_a_prompt_heard_after_the_failure_stays_current(self):
        prompt = self.hooks.commands("UserPromptSubmit")[0]
        for label, payload in (("parent", PARENT), ("child", {**PARENT, **CHILD}),
                               ("ambiguous", {**PARENT, **AMBIGUOUS})):
            with self.subTest(label):
                fact = self.fire(self.seat(), payload, env={
                    "PYTHONPATH": self.pypath, "CLOCK": "2000.0", "PROMPT_CLOCK": "2001.0",
                    "PROMPT_AFTER_HEARD": prompt,
                    "PROMPT_JSON": json.dumps({"hook_event_name": "UserPromptSubmit",
                                               "prompt": "go", "session_id": "x"})})
                self.assertEqual((fact["event"], fact["text"], fact["at"], fact.get("error")),
                                 ("UserPromptSubmit", "", 2001.0, None))

    def test_a_late_child_cannot_erase_a_completed_parent(self):
        for label, late in (("child", CHILD), ("ambiguous", AMBIGUOUS)):
            with self.subTest(label):
                seat = self.seat()
                self.fire(seat, PARENT)
                fact = self.fire(seat, {"error": "rate_limit", "last_assistant_message": "no",
                                        **late})
                self.assertEqual((fact["event"], fact["text"], fact.get("error")),
                                 ("StopFailure", BILLING, "billing_error"))

    def test_a_looker_from_before_swapped_in_still_hears_the_failure(self):
        old = self.home.root / "old"
        shutil.copytree(ROOT / "hooks", old / "hooks")
        (old / "agentkit").mkdir()
        (old / "agentkit/looker.py").write_text(OLD_LOOKER)
        heard = self.home.path / "heard"
        for label, payload, text in (("parent", PARENT, BILLING),
                                     ("child", {**PARENT, **CHILD}, "")):
            with self.subTest(label):
                heard.unlink(missing_ok=True)
                failed = json.dumps({"hook_event_name": "StopFailure", **payload})
                done = self.home.run("bash", str(old / "hooks/seat-state.sh"), input=failed,
                                     env={"AGENTKIT_SESSION": self.seat()})
                self.assertEqual((done.code, heard.read_text()), (0, text))


if __name__ == "__main__":
    unittest.main()
