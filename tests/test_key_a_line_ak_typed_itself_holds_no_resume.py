"""A line ak typed itself, still in a seat's input field, does not make it read needs you."""

import json
import time
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import FIXTURES
from fixtures.hookdrive import Hooks
from test_key_usage_return_resumes_every_harness import ACCOUNT_LINE, MODELS, parked, reading, resume_pane


@unittest.skipUnless(REAL_TMUX and boxable(), "needs tmux and a boxed watch tick")
class OwnLineHoldsNoNeedsYou(unittest.TestCase):
    def setup_seat(self, text, *, fallback=False, receipts=()):
        now = time.time()
        akconfig.write(self.home, {"grok": {}, "acme-fallback": "grokbuild"} if fallback else [MODELS["grokbuild"]])
        adapter = fakeadapter.install(self.home, grokbuild="pass")["grokbuild"]
        seat = parked(self.home, "grokbuild", now)
        prompt = seat.screen
        if fallback:
            self.home.write(f".agentkit/state/session-{seat.name}.json", {**seat.record, "continue_with": {"orchestrator": ["acme-fallback"]}})
        if receipts:
            self.home.write(f".agentkit/state/input-{seat.name}.jsonl", "".join(
                json.dumps({"at": now - len(receipts) + idx, "text": line, "source": src, "harness": "grokbuild",
                            "conversation": seat.record["conversation"], "after": 0}) + "\n"
                for idx, (line, src) in enumerate(receipts)))
        resume_pane(self.home, seat, "grokbuild", adapter)
        ready = reading(now, 10)
        adapter.answer("usage", json.dumps(ready))
        self.home.write(".agentkit/state/usage.json", {"providers": {"xai": {**ready, "provider": "xai", "resets": 0, "probed_at": now}}, "fetched_at": now, "reset_checked_at": now})
        seat.show((FIXTURES / "grok-prompt-pane.txt").read_text(encoding="utf-8").replace("│ ❯" + " " * (len(text) + 1), f"│ ❯ {text}", 1))
        return seat, adapter, Hooks(self.home, "grokbuild"), prompt

    def published(self, seat, word):
        state = json.loads((self.home.path / f".agentkit/state/seat-{seat.name}.json").read_text())
        self.assertEqual(state["word"], word, state)
        bar = self.home.tmux("show-options", "-qv", "-t", f"={seat.name}:", "@ak_top")
        self.assertTrue(word in bar.out and ("needs you" in bar.out) == (word == "needs you"), bar.out)
        return state["usage_wait"]

    def check_held(self, seat, adapter, before, word, hooks=None, *, typed=""):
        if hooks:
            fired = hooks.fire("StopFailure", {}, seat=seat.name, pane=seat, finished=True)
            self.assertEqual(fired.code, 0, fired.out + fired.err)
        wait = self.published(seat, word)
        self.assertEqual((adapter.calls("interactive"), seat.capture()), ([], before))
        self.assertTrue(typed is None or seat.typed() == typed, repr(seat.typed()))
        menu = self.home.ak("--dry-run")
        self.assertEqual(menu.code, 0, menu.err)
        (self.assertRegex if word == "needs you" else self.assertNotRegex)(menu.out, rf"{seat.name}[^\n]*needs you")
        return wait

    def test_rename_typed_by_ak_holds_no_needs_you_and_empty_field_relaunches_once(self):
        with Home() as self.home:
            line = "/rename fix-api-grokbuild"
            seat, adapter, hooks, prompt = self.setup_seat(line, fallback=True, receipts=((line, "ak"),))
            before = seat.capture()
            wait = self.check_held(seat, adapter, before, "out of usage", hooks)
            self.assertTrue("until" in wait and not wait.get("field_deferred"), wait)
            waits = self.home.tick()
            self.assertEqual(waits.code, 0, waits.out + waits.err)
            self.assertEqual(json.loads((self.home.path / f".agentkit/state/session-{seat.name}.json").read_text())["orchestrator"], "grok")
            self.check_held(seat, adapter, before, "out of usage", typed=None)
            seat.show(prompt)
            tick = self.home.tick()
            self.assertEqual(tick.code, 0, tick.out + tick.err)
            self.assertIsNone(self.published(seat, "working"))
            launch, = adapter.calls("interactive")
            self.assertTrue(seat.record["conversation"] in launch["argv"] and launch["env"]["AGENTKIT_FIRST_PROMPT"] == ACCOUNT_LINE, launch)

    def test_other_text_in_the_field_reads_needs_you(self):
        for label, text, receipts in (
                ("owner draft", "Fix the login redirect", ()),
                ("rename without receipt", "/rename fix-api-grokbuild", ()),
                ("rename with owner text", "/rename fix-api-grokbuild extra", (("/rename fix-api-grokbuild", "ak"),)),
                ("fixed line plus owner receipt", "continue Fix login", (("continue", "ak"), ("Fix login", "owner"))),
                ("fixed line owner receipt", "continue", (("continue", "owner"),)),
                ("latest owner over older ak", "Fix login", (("Fix login", "ak"), ("Fix login", "owner")))):
            with self.subTest(case=label), Home() as self.home:
                seat, adapter, hooks, _ = self.setup_seat(text, receipts=receipts)
                wait = self.check_held(seat, adapter, seat.capture(), "needs you", hooks)
                self.assertTrue("until" not in wait and wait["field_deferred"] and "usage is back" in wait["reason"] and "empty the input field" in wait["reason"], wait)


if __name__ == "__main__":
    unittest.main()
