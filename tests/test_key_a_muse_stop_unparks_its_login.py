"""A Muse turn is dated by its last model call, so a login parked while it ran unparks on Stop.

Muse's PreLLMCall hook (`adapters/muse.sh call`) writes a report per session named by the moment
that hook began; `muse.last_request` reads that moment for `turn_end.unpark`.  A refusal made
after the prompt and before a PreLLMCall of the seat's session goes when Stop arrives; one made
after the PreLLMCall, or with only another session calling, stays.
"""

import json, math, sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal
from fixtures.unparking import LOGINS
from test_key_a_muse_prompt_stamps_its_turn import PROMPT, install_fake
from test_key_a_stop_unparks_on_a_nudged_harness import STOP, mark, parked, prepare, write_usage
from test_key_muse_hooks import FIXTURES, settings

SCHEMA = '{"hook_event": {"enum": ["stop", "notification", "preLLMCall", "userPromptSubmit"]}}'
SESSION = STOP["session_id"]
OTHER = "01a2237d-6f3f-7d43-b79c-30db444dc820"
CALL = {"session_id": SESSION, "model": "muse-spark-1.3-contributor",
        "options": {"meta.max_output_tokens": 128000, "meta.reasoning.effort": "xhigh"},
        "messages": [{"role": "user", "content": "say hi"}], "tools": []}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMuseStopUnparksItsLogin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home(); cls.addClassCleanup(home.close)
        install_fake(home, SCHEMA)
        (home.root / "question.txt").write_text((FIXTURES / "muse-prompt-pane.txt").read_text())
        prepare(home, "second")
        argv = home.root / "argv-acme.json"
        term = Terminal(home, "orch", "acme", "--model", "spark", "--workers", "spark", size=(120, 40))
        deadline = time.monotonic() + 60
        while not argv.exists() or not argv.read_text().endswith("]"):
            if time.monotonic() > deadline:
                raise AssertionError(f"no muse started:\n{term.screen()}")
            time.sleep(0.05)
        cls.hooks = settings(json.loads(argv.read_text()))
        for sid in (SESSION, OTHER):
            home.write(f".local/share/muse/sessions/2026/11/29/{sid}/session.jsonl", "")
        cls._fire(home, cls.hooks, "SessionStart",
                  {"hook_event_name": "SessionStart", "session_id": SESSION})

    @staticmethod
    def _fire(home, hooks, event, payload):
        for group in hooks[event]:
            for hook in group["hooks"]:
                done = home.run("sh", "-c", hook["command"], input=json.dumps(payload))
                assert (done.code, done.out, done.err) == (0, "", ""), done

    def setUp(self):
        self.state = self.home.path / ".agentkit/state"
        for report in self.state.glob("model-*.json"):
            report.unlink(missing_ok=True)

    def fire(self, event, payload):
        self._fire(self.home, self.hooks, event, payload)

    def called_at(self, session=SESSION):
        (report,) = sorted(self.state.glob(f"model-{session}.*.json"))
        return int(report.name.split(".")[1]) / 1_000_000

    def test_a_call_after_the_parking_unparks_its_login_alone(self):
        write_usage(self.home)
        self.fire("UserPromptSubmit", PROMPT)
        turn = json.loads((self.state / "stop-acme.json").read_text())["turn"]
        refused = math.nextafter(turn, math.inf)
        for login in LOGINS:
            mark(self.home, login, refused)
        self.assertEqual(parked(self.home), {"default": True, "second": True})
        self.fire("PreLLMCall", CALL)
        self.assertTrue(turn < refused < self.called_at(), (turn, refused, self.called_at()))
        self.fire("Stop", STOP)
        self.assertEqual(parked(self.home), {"default": True, "second": False})

    def test_a_parking_made_after_the_call_stays(self):
        write_usage(self.home)
        self.fire("UserPromptSubmit", PROMPT)
        self.fire("PreLLMCall", CALL)
        after = self.called_at() + 60
        for login in LOGINS:
            mark(self.home, login, after)
        self.assertEqual(parked(self.home), {"default": True, "second": True})
        self.fire("Stop", STOP)
        self.assertEqual(parked(self.home), {"default": True, "second": True})

    def test_a_call_of_another_session_leaves_it_parked(self):
        write_usage(self.home)
        self.fire("UserPromptSubmit", PROMPT)
        turn = json.loads((self.state / "stop-acme.json").read_text())["turn"]
        refused = math.nextafter(turn, math.inf)
        for login in LOGINS:
            mark(self.home, login, refused)
        self.fire("PreLLMCall", {**CALL, "session_id": OTHER})
        self.assertTrue(turn < refused < self.called_at(OTHER))
        self.fire("Stop", STOP)
        self.assertEqual(parked(self.home), {"default": True, "second": True})


if __name__ == "__main__":
    unittest.main()
