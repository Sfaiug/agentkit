"""A done check takes the owner's words as proof. A scratch code review still takes commands."""

import json
import shlex
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation

ASK = "Email a receipt after each upload."
GAP = ["owner/1.md:1", "No receipt", "Needed for expenses"]


class OwnerProof(unittest.TestCase):
    def setUp(self):
        self.home = home = self.enterContext(Home())
        akconfig.write(home, ["opus"], extra='[done_check]\nmodel = "opus"')
        self.fake = fakeadapter.install(home, claude="pass")["claude"]
        seat = Seat(home, alive=False)
        home.write(conversation(home, seat), json.dumps(
            {"type": "user", "timestamp": "2026-11-05T10:00:00Z",
             "message": {"role": "user", "content": ASK}}) + "\n")

    def test_only_the_done_check_requires_a_quote_before_running_any_command(self):
        prompt = self.fake.dir / "prompt.md"
        ran = self.fake.dir / "ran"
        command = [*GAP, "--run", f"touch {shlex.quote(str(ran))} && false"]
        self.fake.behave({"sh": f'cp "$1" {shlex.quote(str(prompt))}',
                          "hand_in": [["finding", *command], ["follow-up", *command],
                                      ["finding", *GAP, "--quote", ASK], ["done"]]})
        done = self.home.ak("orch", "check", "acme")
        turn, = self.fake.runs()
        self.assertEqual([row["code"] for row in turn["hand_ins"]], [2, 2, 0, 0])
        for refused in turn["hand_ins"][:2]:
            self.assertIn("finding", refused["err"])
            self.assertIn("--quote", refused["err"])
            self.assertIn("owner", refused["err"])
        self.assertFalse(ran.exists())
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertIn(f'the owner: "{ASK}"', done.out)
        instructions = prompt.read_text()
        for words in ("ak hand-in finding owner/", "--quote", "ak hand-in done"):
            self.assertIn(words, instructions)
        for words in ("a quote never blocks", "--run", "ak hand-in follow-up"):
            self.assertNotIn(words, instructions)

        # Same model, file and task wording, without the done check's hand-in context.
        workspace = self.home.write("scratch/owner/1.md", ASK).parents[1]
        out = self.home.root / "review"
        self.fake.behave({"hand_in": [["finding", *command], ["follow-up", *GAP, "--run", "false"],
                                      ["done"]]})
        review = self.home.ak("worker", "opus", str(prompt), "--role", "reviewer-scratch",
                              "--workspace", str(workspace), "--out", str(out))
        self.assertEqual(review.code, 0, review.out + review.err)
        scratch = (out / "prompt.md").read_text()
        self.assertIn("a quote never blocks", scratch)
        self.assertIn("--run", scratch)
        self.assertEqual([row["code"] for row in self.fake.runs()[-1]["hand_ins"]], [0, 0, 0])
        self.assertTrue(ran.exists())

    def test_a_command_only_record_cannot_leave_a_clean_receipt(self):
        clean = self.home.ak("orch", "check", "acme")
        self.assertEqual(clean.code, 0, clean.out + clean.err)
        receipt = self.home.path / ".agentkit/state/checked-acme.txt"
        self.assertTrue(receipt.is_file())
        for kind in ("finding", "follow-up"):
            with self.subTest(kind=kind):
                row = {"kind": kind, "path": "owner/1.md", "line": 1, "what": "No receipt",
                       "why": "Needed for expenses",
                       "evidence": {"run": "false", "returncode": 1, "output": ""}}
                self.fake.behave({**fakeadapter.PASS,
                                  "sh": f'echo {shlex.quote(json.dumps(row))} >> "$AK_HAND_IN"'})
                done = self.home.ak("orch", "check", "acme")
                self.assertEqual(done.code, 2, done.out + done.err)
                self.assertIn("quote", done.err)
                self.assertFalse(receipt.exists())


if __name__ == "__main__":
    unittest.main()
