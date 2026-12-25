"""`ak orch check SEAT` lists every ask of the owner's first, in a turn seeing only owner/,
conversation.md and pictures/; the checking turn reads asks.md line by line.  Black-box: AK_BIN."""

import json
from pathlib import Path
import shlex
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_owner_answers_kept as cards
from fixtures import akconfig, fakeadapter
from fixtures.akbin import AK, Home
from fixtures.akseat import Seat
from fixtures.gitrig import Rig
from fixtures.hookdrive import conversation

FIRST = "Add a retry button to the upload page."
THIRD = "Show upload progress on every screen."


def rows(*items):
    return "".join(json.dumps({**(
        {"type": "user", "message": {"role": "user", "content": r}} if isinstance(r, str) else r),
        "timestamp": f"2026-11-05T10:0{n}:00Z"}) + "\n" for n, r in enumerate(items))


class AsksAreListedWhole(unittest.TestCase):
    def test_asks_list_turn_refusals_reuse_update_and_gone_seat(self):
        with Home() as home:
            fake = fakeadapter.install(home, claude="pass")["claude"]
            d, put = fake.dir, lambda t: f"printf %s {shlex.quote(t)} > asks.md"
            akconfig.write(home, ["opus"], extra='[done_check]\nmodel = "opus"')
            seat = Seat(home, "acme", alive=False)
            home.write(conversation(home, seat), rows(FIRST, *cards.card("toolu_1", cards.NOTE)))
            home.write(".agentkit/state/plan-acme.md", "- [x] Retry · check: `true`\n")
            rig = Rig(home)
            sha = rig.commit({"app.txt": "ok\n"})
            home.write(".agentkit/runs/r1/run.json", {"run_id": "r1", "launched_session": "acme",
                       "merged": True, "merge_sha": sha, "project": str(rig.path)})
            (seat.cwd / "shot.png").write_bytes(b"\x89PNG\r\n")
            self.assertEqual(home.ak("orch", "look", "shot.png", env={"AGENTKIT_SESSION": "acme"}, cwd=seat.cwd).code, 0)

            l1 = f"owner/1.md | {FIRST} | Upload page has retry button"
            l2_none = "owner/2.md | nothing | answered already"
            bad = [("form", "bad line\n", "line 1"), ("missing", f"{l1}\n", "owner/2.md"),
                   ("question", f"{l1}\nowner/2.md | {cards.QUESTION} | layout\n", "owner/2.md"),
                   ("choice", f"{l1}\nowner/2.md | Compact | compact\n", "owner/2.md")]
            sh = [f'cp "$1" {d}/p1', f"find . -type f | sort > {d}/f1",
                  *(f"{put(b)}; {shlex.quote(AK)} hand-in done 2> {d}/{t}.err; echo $? > {d}/{t}.code"
                    for t, b, _ in bad), put(f"{l1}\n{l2_none}\n")]
            ev = lambda i, o: json.dumps({"type": "result", "modelUsage": {"opus": {
                "inputTokens": i, "cacheCreationInputTokens": 0, "cacheReadInputTokens": 0, "outputTokens": o}}}) + "\n"
            fake.behave(
                {"sh": "; ".join(sh), "events": ev(10, 20), "final": "L", "hand_in": [["done"]]},
                {"sh": f'cp "$1" {d}/p2; cp asks.md {d}/a2', "events": ev(30, 40),
                 "final": "C", "hand_in": [["done"]]}, asks=True)
            self.assertEqual(home.ak("orch", "check", "acme").code, 0)
            self.assertEqual([r["role"] for r in fake.runs()], ["asks", "reviewer"])
            self.assertEqual((d / "f1").read_text().splitlines(),
                             ["./conversation.md", "./owner/1.md", "./owner/2.md", "./pictures/1.png"])
            self.assertNotIn(str(rig.path), (d / "p1").read_text())
            for tag, _, needle in bad:
                self.assertNotEqual((d / f"{tag}.code").read_text().strip(), "0")
                self.assertIn(needle, (d / f"{tag}.err").read_text())
            self.assertEqual((d / "a2").read_text(), f"{l1}\n")
            self.assertIn("Go through asks.md line by line", (d / "p2").read_text())
            kept = (home.path / ".agentkit/state/asks-acme.md").read_text().splitlines()
            self.assertEqual(kept[:2], [l1, l2_none])
            self.assertRegex(kept[2], r"^# 2 messages [0-9a-f]{64}$")
            with sqlite3.connect(home.path / ".agentkit/history.db") as db:
                self.assertEqual(db.execute("SELECT input, output FROM done_checks").fetchall(), [(40, 60)])

            self.assertEqual(home.ak("orch", "check", "acme").code, 0)
            self.assertEqual([r["role"] for r in fake.runs()], ["asks", "reviewer", "reviewer"])

            updated = f"{l1}\nowner/2.md | {cards.NOTE} | Search box\nowner/3.md | {THIRD} | Progress everywhere\n"
            home.write(conversation(home, seat), rows(FIRST, *cards.card("toolu_1", cards.NOTE), THIRD))
            fake.behave(
                {"sh": f'cp "$1" {d}/p3; cp asks.md {d}/before; {put(updated)}', "final": "U", "hand_in": [["done"]]},
                {"sh": f"cp asks.md {d}/c3", "final": "C", "hand_in": [["done"]]}, asks=True)
            self.assertEqual(home.ak("orch", "check", "acme").code, 0)
            self.assertEqual((d / "before").read_text(), f"{l1}\n{l2_none}\n")
            self.assertIn("asks.md there holds your list as it stood before owner/3.md", (d / "p3").read_text())
            self.assertEqual((d / "c3").read_text(), updated)

            seat = Seat(home, "acme", alive=False, record={"conversation": "conv-fresh"})
            home.write(conversation(home, seat), rows("Build a dashboard.", "Export CSV."))
            fresh = "owner/1.md | Build a dashboard. | Dashboard\nowner/2.md | Export CSV. | CSV\n"
            fake.behave({"sh": f'cp "$1" {d}/pg; test ! -e asks.md && echo fresh > {d}/fresh; {put(fresh)}',
                         "final": "L", "hand_in": [["done"]]}, {"final": "C", "hand_in": [["done"]]}, asks=True)
            self.assertEqual(home.ak("orch", "check", "acme").code, 0)
            self.assertEqual((d / "fresh").read_text().strip(), "fresh")
            self.assertNotIn("as it stood before owner/", (d / "pg").read_text())


if __name__ == "__main__":
    unittest.main()
