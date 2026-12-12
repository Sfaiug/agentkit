"""A seat moved back onto the conversation it left opens on what was said while that was closed.

Ticks move seats on beta-one (grokbuild), where their owner said one more thing, back onto their
main: acme-one (claude), or cody-one (codex), which takes no first prompt.  They are staged as
tests/test_key_a_seat_moved_back_resumes_the_conversation_it_left.py stages its seats, moved off it.
"""

import json, re, shlex, sys, time, unittest, uuid
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import FIXTURES, PANE, Seat
import test_key_a_seat_on_another_provider_s_model_restarts_back_between_turns as back

EARLIER = "## Its conversation on {}\n\n**user:** Add a retry button.\n\n"
MEANWHILE = "The receipts go to the harbour office."


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class AReopenedConversationOpensOnWhatWasSaidWhileItWasClosed(unittest.TestCase):
    read, tick, untouched, launched = map(vars(
        back.ASeatOnAnotherProvidersModelRestartsBackBetweenTurns).get, ("read", "tick", "untouched", "launched"))

    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {"acme-one": {"harness": "claude", "provider": "xai"}, "cody-one": {
            "harness": "codex", "provider": "xai"}, "beta-one": {"harness": "grokbuild", "provider": "anthropic"}})
        cls.fakes = fakeadapter.install(home, claude="pass", grokbuild="pass", codex="pass")
        cls.kept, now = home.path / ".agentkit/state", time.time()
        for name in ("between", "cut", "new", "codex"):
            cwd, left, beta = str(home.path / "code" / name), str(uuid.uuid4()), str(uuid.uuid4())
            main, harness, path = ("cody-one", "codex", f".codex/agentkit-seats/{uuid.uuid4().hex}/sessions/2026/"
                                   f"12/10/rollout-2026-12-10T10-00-00-{left}.jsonl") if name == "codex" else (
                "acme-one", "claude", f".claude/projects/{re.sub(r'[^A-Za-z0-9]', '-', cwd)}/{left}.jsonl")
            if name != "new":       # the conversation it left is gone
                home.write(path, json.dumps({"type": "session_meta", "payload": {
                    "id": left, "cwd": cwd, "thread_source": "user"}}) + "\n")
            home.write(cls.kept / f"handover-{name}.md", EARLIER.format(main))
            home.write(f".grok/sessions/{quote(cwd, safe='')}/{beta}/updates.jsonl", json.dumps({
                "method": "session/update", "timestamp": "2026-12-11T10:00:00Z", "params": {"sessionId": beta,
                    "update": {"sessionUpdate": "user_message_chunk", "_meta": {"promptIndex": 0},
                               "content": {"type": "text", "text": MEANWHILE}}}}) + "\n")
            seat = Seat(home, name, model="beta-one", screen="grok-prompt-pane.txt", record={
                "conversation": beta, "back_to": main, "continue_with": {"orchestrator": ["beta-one"]},
                "auto_moved_at": now if name == "cut" else now - 3660,      # only its cut turn moves it
                "left": [{"harness": harness, "conversation": left, "cwd": cwd, "transcript": str(home.path / path)}]})
            cls.untouched(seat)
            if name == "codex":
                cls.codex = seat
                cls.fakes[harness].answer("interactive", shlex.join([
                    sys.executable, str(PANE), str(FIXTURES / "codex-prompt-pane.txt"), str(seat.typed_file), "›"]))
        cls.read(20)
        cls.tick()
        home.write(cls.kept / "seat-cut.json", {"usage_wait": {
            "reason": "out of usage", "since": now - 600, "until": now + 86400, "continue": True}})
        cls.read(100)       # of anthropic's week, beta-one's provider here
        cls.tick()
        for name in ("between", "new"):     # relaunched with no move, no hook having reported a turn
            home.tmux("kill-session", "-t", f"={name}")
            home.ak("orch", name, tty=True)

    def marked(self, name):
        return (json.loads((self.kept / f"seat-{name}.json").read_text()).get("midturn") or {}).get("line")

    def test_one_reopened_opens_once_on_the_lines_that_hold_it_and_on_the_turn_cut(self):
        for name, then in (("between", "answer only"), ("cut", "continue the turn")):
            line, *again = self.launched(name)
            handed = self.kept / f"handover-{name}.md"
            first, last = re.search(rf" {handed}, lines (\d+) to (\d+): .* Then {then} ", line).groups()
            block = "".join(handed.read_text().splitlines(True)[int(first) - 1:int(last)])
            self.assertRegex(block, rf"(?s)\A## Its conversation on beta-one\n.*{MEANWHILE}")
            self.assertEqual(handed.read_text(), EARLIER.format("acme-one") + block)
            self.assertEqual((again, self.marked(name)), ([], line) if name == "cut" else ([""], None))

    def test_a_new_conversation_and_a_relaunch_open_on_no_line(self):
        self.assertEqual((self.launched("new"), self.marked("new")), (["", ""], None))

    def test_codex_is_typed_its_line_once(self):
        self.assertEqual((self.launched("codex", "codex"), self.marked("codex")), ([""], None))
        self.assertEqual(sum("handover-codex.md, lines " in line for line in self.codex.lines()), 1)
        self.assertIn(MEANWHILE, (self.kept / "handover-codex.md").read_text())


if __name__ == "__main__":
    unittest.main()
