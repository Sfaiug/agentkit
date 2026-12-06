"""A line ak typed itself, still in a seat's input field, does not make it read needs you."""

import json, time, unittest
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import FIXTURES
from fixtures.hookdrive import Hooks
from test_key_usage_return_resumes_every_harness import ACCOUNT_LINE, MODELS, parked, reading, resume_pane


@unittest.skipUnless(REAL_TMUX and boxable(), "needs tmux and a boxed watch tick")
class OwnLineHoldsNoNeedsYou(unittest.TestCase):
    def stage_usage(self, adapter, now, *, main_spent=False):
        ready = {**reading(now, 10), **({"meters": [{"name": "weekly_scoped", "scope": "Grok", "used": 100, "window_secs": 604800, "resets_at": now + 10800}]} if main_spent else {})}
        adapter.answer("usage", json.dumps(ready))
        self.home.write(".agentkit/state/usage.json", {"providers": {"xai": {**ready, "provider": "xai", "resets": 0, "probed_at": now}}, "fetched_at": now, "reset_checked_at": now})

    def setup_seat(self, text, *, fallback=False, receipts=(), conv=True):
        now = time.time()
        akconfig.write(self.home, {"grok": {}, "acme-fallback": "grokbuild"} if fallback else [MODELS["grokbuild"]])
        adapter, seat = fakeadapter.install(self.home, grokbuild="pass")["grokbuild"], parked(self.home, "grokbuild", now)
        prompt, extra = seat.screen, {**({"continue_with": {"orchestrator": ["acme-fallback"]}} if fallback else {}), **({} if conv else {"conversation": None, "id_source": None})}
        if extra:
            self.home.write(f".agentkit/state/session-{seat.name}.json", {**seat.record, **extra})
        if receipts:
            self.home.write(f".agentkit/state/input-{seat.name}.jsonl", "".join(json.dumps({
                "at": now - len(receipts) + idx, "text": line, "source": src, "harness": "grokbuild",
                "conversation": seat.record["conversation"] if conv else None, "after": 0, **({} if conv else {"launch": {"cwd": str(seat.cwd)}})}) + "\n" for idx, (line, src) in enumerate(receipts)))
        resume_pane(self.home, seat, "grokbuild", adapter)
        self.stage_usage(adapter, now)
        seat.show((FIXTURES / "grok-prompt-pane.txt").read_text(encoding="utf-8").replace("│ ❯" + " " * (len(text) + 1), f"│ ❯ {text}", 1))
        return seat, adapter, Hooks(self.home, "grokbuild"), prompt, now

    def published(self, seat, word):
        state, bar = json.loads((self.home.path / f".agentkit/state/seat-{seat.name}.json").read_text()), self.home.tmux("show-options", "-qv", "-t", f"={seat.name}:", "@ak_top")
        self.assertTrue(state["word"] == word and word in bar.out and ("needs you" in bar.out) == (word == "needs you"), (state, bar.out))
        return state["usage_wait"]

    def check_held(self, seat, adapter, before, word, hooks=None, *, typed=""):
        if hooks:
            fired = hooks.fire("StopFailure", {}, seat=seat.name, pane=seat, finished=True)
            self.assertEqual(fired.code, 0, fired.out + fired.err)
        wait, menu = self.published(seat, word), self.home.ak("--dry-run")
        self.assertEqual((adapter.calls("interactive"), seat.capture(), menu.code), ([], before, 0), menu.err)
        self.assertTrue(typed is None or seat.typed() == typed, repr(seat.typed()))
        (self.assertRegex if word == "needs you" else self.assertNotRegex)(menu.out, rf"{seat.name}[^\n]*needs you")
        return wait

    def test_rename_typed_by_ak_holds_no_needs_you_and_empty_field_relaunches_once(self):
        with Home() as self.home:
            line = "/rename fix-api-grokbuild"
            seat, adapter, hooks, prompt, now = self.setup_seat(line, fallback=True, receipts=((line, "ak"),))
            before = seat.capture()
            wait = self.check_held(seat, adapter, before, "out of usage", hooks)
            self.assertTrue("until" in wait and not wait.get("field_deferred"), wait)
            for main_spent in (False, True):
                if main_spent:
                    self.assertEqual(self.home.tmux("new-window", "-t", f"={seat.name}:", "sleep 120").code, 0)
                self.stage_usage(adapter, now, main_spent=main_spent)
                self.assertEqual((tick := self.home.tick()).code, 0, tick.out + tick.err)
                self.assertEqual(json.loads((self.home.path / f".agentkit/state/session-{seat.name}.json").read_text())["orchestrator"], "grok")
                self.check_held(seat, adapter, before, "out of usage", typed=None)
            self.assertEqual(self.home.tmux("kill-window", "-t", f"={seat.name}:").code, 0)
            self.stage_usage(adapter, now)
            seat.show(prompt)
            self.assertEqual((tick := self.home.tick()).code, 0, tick.out + tick.err)
            self.assertIsNone(self.published(seat, "working"))
            launch, = adapter.calls("interactive")
            self.assertTrue(seat.record["conversation"] in launch["argv"] and launch["env"]["AGENTKIT_FIRST_PROMPT"] == ACCOUNT_LINE, launch)

    def test_other_text_in_the_field_reads_needs_you(self):
        for label, text, receipts, conv in (
                ("owner draft", "Fix the login redirect", (), True), ("rename without receipt", "/rename fix-api-grokbuild", (), True),
                ("rename with owner text", "/rename fix-api-grokbuild extra", (("/rename fix-api-grokbuild", "ak"),), True),
                ("fixed line plus owner receipt", "continue Fix login", (("continue", "ak"), ("Fix login", "owner")), True),
                ("fixed line owner receipt", "continue", (("continue", "owner"),), True),
                ("fixed line owner receipt without conversation", "continue", (("continue", "owner"),), False),
                ("latest owner over older ak", "Fix login", (("Fix login", "ak"), ("Fix login", "owner")), True)):
            with self.subTest(case=label), Home() as self.home:
                seat, adapter, hooks, _, _ = self.setup_seat(text, receipts=receipts, conv=conv)
                wait = self.check_held(seat, adapter, seat.capture(), "needs you", hooks)
                self.assertTrue("until" not in wait and wait["field_deferred"] and "usage is back" in wait["reason"] and "empty the input field" in wait["reason"], wait)

if __name__ == "__main__":
    unittest.main()
