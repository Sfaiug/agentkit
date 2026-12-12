"""A seat the tick moves back onto a Codex main resumes the thread its `left` entry names.

Seats on acme-one (claude) between turns, their main beta-one (codex), moved off over an hour
ago, beta-one with usage.  One whose `left` names a Codex thread with its file in a seat
store's `sessions/`, opening in the seat's directory, resumes it with that store's remote and
`codex.conversation` proving it before Codex starts; archived, moved, removed, `~/.codex`,
another directory, `.forgotten`, removed directory, or unrecorded files open a new thread.
"""

import json, os, sys, time, unittest, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, REPO, Home, boxable
from fixtures.akseat import Seat

HOUR = 3600     # usage.DRY_FOR
NEGATIVES = ("archived", "moved", "removed", "shared", "other-cwd", "forgotten", "no-cwd", "no-file")


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class MovedBackOntoCodex(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {"beta-one": "codex", "acme-one": "claude"}, workers=["beta-one"])
        cls.codex = fakeadapter.install(home, codex="pass", claude="pass")["codex"]
        cls.codex.answer("interactive", "", 3, given=["new"])   # as codex: no id for a new one
        now, cls.left, cls.acme, cls.remote = time.time(), {}, {}, {}
        for name in cls.cases:
            cwd, thread, remote = home.path / f"code/{name}", str(uuid.uuid4()), uuid.uuid4().hex
            cls.left[name], cls.acme[name], cls.remote[name] = thread, str(uuid.uuid4()), remote
            tail = f"2026/12/10/rollout-2026-12-10T10-00-00-{thread}.jsonl"
            sub = "archived_sessions" if name in ("archived", "moved") else "sessions"
            rel = f".codex/sessions/{tail}" if name == "shared" else f".codex/agentkit-seats/{remote}/{sub}/{tail}"
            meta_cwd = home.path / "code/elsewhere" if name == "other-cwd" else cwd
            meta = {"type": "session_meta", "payload": {
                "id": thread, "cwd": str(meta_cwd.resolve()), "thread_source": "user"}}
            written = home.write(rel, json.dumps(meta) + "\n") if name != "removed" else home.path / rel
            recorded = (None if name == "no-file" else str(
                home.path / f".codex/agentkit-seats/{remote}/sessions/{tail}" if name == "moved" else written))
            if name == "forgotten":
                home.write(f".agentkit/state/codex-remote-{remote}.forgotten", "")
            entry = {"harness": "codex", "conversation": thread, "cwd": str(cwd),
                     **({"transcript": recorded} if recorded else {})}
            seat = Seat(home, name, model="acme-one", record={
                "conversation": cls.acme[name], "back_to": "beta-one",
                "auto_moved_at": now - HOUR - 60, "continue_with": {"orchestrator": ["acme-one"]},
                "left": [entry]})
            if name == "no-cwd":
                seat.cwd.rmdir()
            tty = home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip()
            os.utime(tty, (now - 600,) * 2)     # its terminal given no key for ten minutes
        meter = {"name": "weekly_all", "window_secs": 604800, "resets_at": now + 3 * 86400}
        home.write(".agentkit/state/usage.json", {"fetched_at": now, "reset_checked_at": now, "providers": {
            p: {"provider": p, "resets": 0, "meters": [{**meter, "used": 20}]} for p in ("anthropic", "openai")}})
        assert (done := home.tick()).code == 0, done.out + done.err

    def record(self, name):
        return json.loads((self.home.path / f".agentkit/state/session-{name}.json").read_text())

    def launched(self, name):
        return [call["argv"][2:] for call in self.codex.calls("interactive")
                if call["env"].get("AGENTKIT_SESSION") == name]


class ASeatMovedBackOntoCodexResumesItsConversation(MovedBackOntoCodex):
    cases = ("resumes", *NEGATIVES)

    def test_resumes_thread_in_seat_store_with_remote_and_proof_before_codex_starts(self):
        record = self.record("resumes")
        receipt = json.loads((self.home.path / f".agentkit/state/codex-launch-{record['codex_launch']}.json").read_text())
        self.assertEqual(self.launched("resumes"), [[self.left["resumes"]]])
        self.assertEqual((record["orchestrator"], record["conversation"]), ("beta-one", self.left["resumes"]))
        self.assertEqual([(was["harness"], was["conversation"]) for was in record["left"]],
                         [("codex", self.left["resumes"]), ("claude", self.acme["resumes"])])
        self.assertEqual((receipt["remote"], receipt["expected"]), (self.remote["resumes"], self.left["resumes"]))
        asked = self.home.run(
            sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
            "from agentkit import config; from agentkit.harness import codex; "
            "print(codex.conversation(config.session_records()[sys.argv[2]]))", str(REPO), "resumes")
        self.assertEqual((asked.code, asked.out.strip()), (0, self.left["resumes"]), asked.err)

    def test_unheld_archived_wrong_cwd_forgotten_or_unrecorded_opens_a_new_thread(self):
        for name in NEGATIVES:
            record = self.record(name)
            self.assertEqual(self.launched(name)[-1], [], name)
            self.assertNotIn([self.left[name]], self.launched(name), name)
            self.assertEqual((record["orchestrator"], record.get("conversation")), ("beta-one", None), name)


if __name__ == "__main__":
    unittest.main()
