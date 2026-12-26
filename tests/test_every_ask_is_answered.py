"""`ak orch check SEAT` ends no checking turn while a line of its asks.md has neither an answer nor
a gap, and shares more than 40 lines between turns at once.  Black-box: AK_BIN."""

import json
from pathlib import Path
import shlex
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import AK, Home
from fixtures.akseat import Seat
from fixtures.gitrig import Rig
from fixtures.hookdrive import conversation

HAND_IN = f"{shlex.quote(AK)} hand-in"
# what a turn is told: its answers file, its first and last line, its checkout
TOLD = r"""holds=$(sed -n 's/.*`N | what you ran or saw` to \([^,]*\),.*/\1/p' "$1")
set -- "$1" $(sed -n 's/.*asks.md line by line, \([0-9]*\) to \([0-9]*\),.*/\1 \2/p' "$1")
"""
USED = json.dumps({"type": "result", "modelUsage": {"opus": {
    "inputTokens": 30, "cacheCreationInputTokens": 0, "cacheReadInputTokens": 0,
    "outputTokens": 40}}}) + "\n"


class EveryAskIsAnswered(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        self.fake = fakeadapter.install(home, claude="pass")["claude"]
        self.dir = self.fake.dir
        akconfig.write(home, ["opus"])
        self.seat = Seat(home, "acme", alive=False)

    def check(self, message, asks, sh, **step):
        """`ak orch check acme` over `asks`, (their words, what has to hold) each, its owner's one
        message `message`; every checking turn runs `sh`."""
        self.home.write(conversation(self.home, self.seat), json.dumps(
            {"type": "user", "timestamp": "2026-11-05T10:00:00Z",
             "message": {"role": "user", "content": message}}) + "\n")
        (self.home.path / ".agentkit/state/asks-acme.md").unlink(missing_ok=True)   # list anew
        listed = self.dir / "listed"
        listed.write_text("".join(f"owner/1.md | {words} | {holds}\n" for words, holds in asks))
        self.fake.behave({"sh": f"cp {listed} asks.md", "events": USED, "hand_in": [["done"]]},
                         {"sh": TOLD + sh, **step}, asks=True)
        return self.home.ak("orch", "check", "acme")

    def tokens(self):
        with sqlite3.connect(self.home.path / ".agentkit/history.db") as db:
            return db.execute("SELECT gaps, input, output FROM done_checks").fetchall()

    def test_done_waits_for_each_line_and_a_line_keeps_each_gap(self):
        retry, receipt, linked = "Add a retry button.", "Show Open | Closed on receipts.", "Log sends."
        log = "2026-11-05 upload failed\n" * 8000      # 200 KB: more than one variable holds
        done = self.check(f"{log}{retry} {receipt} {linked}",
                          [(retry, "a button"), (receipt, "shows Open | Closed"),
                           (linked, "logs retry | send")], f"""
            {HAND_IN} finding asks.md:2 'no email' 'asked for'
            {HAND_IN} finding asks.md:2 'no total' 'asked for'
            {HAND_IN} finding asks.md:4 'no such line' 'asked for' || echo $? > {self.dir}/beyond
            printf '1 | \\n3 | gap at line 1\\n' > "$holds"
            {HAND_IN} done 2> {self.dir}/refused; echo $? > {self.dir}/codes
            echo '1 | pressed it' >> "$holds"
            {HAND_IN} done 2> {self.dir}/dangling; echo $? >> {self.dir}/codes
            echo '3 | gap at line 2' >> "$holds"
            {HAND_IN} done; echo $? >> {self.dir}/codes""")
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertEqual(done.out, "acme: 2 things its owner asked not in its work\n"
                         + "".join(f'- {gap}\n  the owner: "{receipt}"\n'
                                   for gap in ("no email", "no total")))
        refused = (self.dir / "refused").read_text()
        self.assertIn("asks.md:1", refused)
        self.assertIn("asks.md:3", refused)
        self.assertNotIn("asks.md:2", refused)
        self.assertIn("asks.md:3", (self.dir / "dangling").read_text())
        self.assertEqual((self.dir / "codes").read_text().split(), ["2", "2", "0"])
        self.assertTrue((self.dir / "beyond").exists())

        self.home.write(conversation(self.home, self.seat), json.dumps(
            {"type": "user", "timestamp": "2026-11-05T10:00:00Z",
             "message": {"role": "user", "content": retry}}) + "\n")
        (self.home.path / ".agentkit/state/asks-acme.md").unlink(missing_ok=True)
        self.fake.behave({"sh": "ln -s assembled.md asks.md",
                          "write": {"assembled.md": f"owner/1.md | {retry} | a button\n"},
                          "hand_in": [["done"]]}, asks=True)
        linked_list = self.home.ak("orch", "check", "acme")
        self.assertEqual(linked_list.code, 2, linked_list.out + linked_list.err)
        self.assertIn("regular file", self.fake.runs()[-1]["hand_ins"][0]["err"])

    def shared(self, sh, **step):
        """A check of 41 lines, `sh` run by each turn once two are there at the same moment."""
        asks = [(f"Ask {n}.", f"thing {n}") for n in range(1, 42)]
        return self.check(" ".join(words for words, _ in asks), asks, f"""
            touch {self.dir}/here-$2
            for _ in $(seq 300); do
              [ $(ls {self.dir}/here-* | wc -l) = 2 ] && touch {self.dir}/met-$2 && break; sleep 0.1
            done
            {sh}""", **step)

    def test_41_lines_go_to_two_turns_at_once(self):
        rig = Rig(self.home)
        sha = rig.commit({"app.txt": "ok\n"})
        self.home.write(".agentkit/runs/r1/run.json", {
            "run_id": "r1", "launched_session": "acme", "merged": True, "merge_sha": sha,
            "project": str(rig.path)})
        done = self.shared(f"""
            seq $2 $3 >> {self.dir}/lines
            sed -n 's|^  - \\(.*\\): {rig.path} at .*|\\1|p' "$1" >> {self.dir}/trees
            for n in $(seq $2 $3); do echo "$n | ran it" >> "$holds"; done""",
            events=USED, hand_in=[["done"]])
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual(sorted(map(int, (self.dir / "lines").read_text().split())), [*range(1, 42)])
        self.assertEqual(len(list(self.dir.glob("met-*"))), 2)
        self.assertEqual(len(set((self.dir / "trees").read_text().split())), 2)
        self.assertEqual([turn["hand_ins"][0]["code"] for turn in self.fake.runs()], [0, 0, 0])
        self.assertEqual(self.tokens(), [(0, 90, 120)])

    def test_a_turn_without_its_done_leaves_the_others_gap(self):
        # the first turn ends with neither a done nor a count of its tokens
        given = f"""[ $2 = 1 ] && exit
            printf %s {shlex.quote(USED)} > "$(dirname "$AK_HAND_IN")/events.jsonl"
            for n in $(seq $2 $3); do echo "$n | ran it" >> "$holds"; done
            """
        done = self.shared(f"{given} {HAND_IN} finding asks.md:41 'no thing 41' 'asked for'; {HAND_IN} done")
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertIn("- no thing 41\n  the owner: \"Ask 41.\"\n", done.out)
        self.assertEqual(self.tokens(), [(1, None, None)])

        done = self.shared(f"{given} {HAND_IN} done")
        self.assertEqual(done.code, 2, done.out + done.err)
        self.assertEqual(len(self.tokens()), 1)

        # peer turns referencing each other's accepted findings can both close without deadlock
        done = self.shared(f"""
            if [ $2 = 1 ]; then
              for n in $(seq 3 $3); do echo "$n | ran it" >> "$holds"; done
              echo '2 | gap at line 41' >> "$holds"
              {HAND_IN} finding asks.md:1 'no thing 1' 'asked for' && touch {self.dir}/f1
            else
              for n in $(seq $2 39); do echo "$n | ran it" >> "$holds"; done
              echo '40 | gap at line 1' >> "$holds"
              {HAND_IN} finding asks.md:41 'no thing 41' 'asked for' && touch {self.dir}/f2
            fi
            for _ in $(seq 100); do [ -f {self.dir}/f1 ] && [ -f {self.dir}/f2 ] && break; sleep 0.1; done
            {HAND_IN} done""")
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertIn('- no thing 1\n  the owner: "Ask 1."\n', done.out)
        self.assertIn('- no thing 41\n  the owner: "Ask 41."\n', done.out)


if __name__ == "__main__":
    unittest.main()
