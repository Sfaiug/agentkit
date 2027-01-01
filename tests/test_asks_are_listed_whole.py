"""`ak orch check SEAT` lists every ask of the owner's first, in a turn seeing only owner/,
conversation.md, sent/ and pictures/. The checking turn reads asks.md line by line.  While the seat
plans, `ak plan add` has that list written or brought up to date in the background, its last line
and `ak plan`'s name it, and a check waits for one being written.  Black-box: AK_BIN."""

import json
from pathlib import Path
import shlex
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_owner_answers_kept as cards
from fixtures import akbin, akconfig, fakeadapter
from fixtures.akbin import AK, Home
from fixtures.akseat import Seat
from fixtures.gitrig import Rig
from fixtures.hookdrive import conversation

FIRST = "Add a retry button to the upload page."
THIRD = "Show upload progress on every screen."
PIPE, DRAWING, EXPORT = "Run ps aux | grep x daily.", "Match the picked drawing.", "Add an export button."


def rows(*items):
    return "".join(json.dumps({**(
        {"type": "user", "message": {"role": "user", "content": r}} if isinstance(r, str) else r),
        "timestamp": f"2026-11-05T10:0{n}:00Z"}) + "\n" for n, r in enumerate(items))


def list_step(lines, *, begun=None, go=None, prompt=None, was=None):
    sh = [cmd for cond, cmd in (
        (prompt, f'cp "$1" {shlex.quote(str(prompt))}'),
        (was, f"cp asks.md {shlex.quote(str(was))}"),
        (begun, f"echo $$ >> {shlex.quote(str(begun))}"),
        (go, f"while [ ! -e {shlex.quote(str(go))} ]; do sleep 0.05; done"),
        (True, f"printf %s {shlex.quote(''.join(line + chr(10) for line in lines))} > asks.md"),
    ) if cond]
    return {"sh": "; ".join(sh), "final": "Listed.", "hand_in": [["done"]]}


class AsksAreListedWhole(unittest.TestCase):
    def test_asks_list_turn_refusals_reuse_update_and_gone_seat(self):
        with Home() as home:
            fake = fakeadapter.install(home, claude="pass")["claude"]
            d, put = fake.dir, lambda t: f"printf %s {shlex.quote(t)} > asks.md"
            akconfig.write(home, ["opus"])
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
            self.assertRegex(kept[2], r"^# 2 messages, 1 picture [0-9a-f]{64}$")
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
            self.assertIn("Update it from owner/3.md", (d / "p3").read_text())
            self.assertEqual((d / "c3").read_text(), updated)

            seat = Seat(home, "acme", alive=False, record={"conversation": "conv-fresh"})
            home.write(conversation(home, seat), rows("Build a dashboard.", "Export CSV."))
            fresh = "owner/1.md | Build a dashboard. | Dashboard\nowner/2.md | Export CSV. | CSV\n"
            fake.behave({"sh": f'cp "$1" {d}/pg; test ! -e asks.md && echo fresh > {d}/fresh; {put(fresh)}',
                         "final": "L", "hand_in": [["done"]]}, {"final": "C", "hand_in": [["done"]]}, asks=True)
            self.assertEqual(home.ak("orch", "check", "acme").code, 0)
            self.assertEqual((d / "fresh").read_text().strip(), "fresh")
            self.assertNotIn("Update it from owner/", (d / "pg").read_text())

    def test_plan_add_writes_updates_reuses_and_shares_the_asks_list(self):
        with Home(outside_tmp=True) as home:
            rig, fake = Rig(home, "acme"), fakeadapter.install(home, claude="pass")["claude"]
            akconfig.write(home, ["opus"])
            begun, go, p2, p3, was, refused, seen = (fake.dir / name for name in (
                "begun", "go", "p2", "p3", "was", "refused", "seen"))
            state = home.path / ".agentkit/state"

            def say(seat, *texts):
                home.write(conversation(home, seat), rows(*texts))

            def seat(name, *said):
                created = Seat(home, name, cwd=rig.path, alive=False, record={"repo": str(rig.path)})
                if said:
                    say(created, *said)
                return created

            def ak(name, *args):
                """The last line it prints."""
                done = home.ak(*args, env={"AGENTKIT_SESSION": name}, cwd=rig.path)
                self.assertEqual(done.code, 0, done.out + done.err)
                return done.out.splitlines()[-1]

            def add(name, tag):
                return ak(name, "plan", "add", tag, "--check", f"test -f {tag}.txt")

            def until(holds, what):
                for _ in range(1200):
                    if holds():
                        return
                    time.sleep(0.05)
                self.fail(f"never: {what}")

            def ended(turns):
                until(lambda: not akbin._strays(home.root, home.tmux_dir), "all ak left to itself ended")
                self.assertEqual(fake.n, turns)

            acme = seat("acme", PIPE, "Thanks.")
            l1, l2, l3 = (f"owner/1.md | {PIPE} | a cron job", "owner/2.md | nothing | just thanks",
                          f"owner/3.md | {DRAWING} | keep drawing")
            fake.behave(list_step([l1, l2], begun=begun, go=go),
                        list_step([l1, l2, l3], prompt=p2, was=was), asks=True)
            for tag in ("a", "b"):
                self.assertTrue(add("acme", tag).endswith("names the list of them once a model has written it."))
                until(begun.exists, "the first list turn begun")
            say(acme, PIPE, "Thanks.", DRAWING)     # said once the turn at work had read the rest
            add("acme", "c")
            go.touch()
            ended(2)
            self.assertIn("Update it from owner/3.md.", p2.read_text())
            self.assertEqual(was.read_text().splitlines(), [l1, l2])
            self.assertRegex(ak("acme", "plan"), r"in \S+/asks-acme\.md \(written \d{4}-\d\d-\d\d \d\d:\d\d; what came "
                                                 r"since follows\): plan each, or have your owner drop it\.$")
            ended(2)

            # one from before pictures counted; nothing new starts no turn
            kept = state / "asks-acme.md"
            kept.write_text(kept.read_text().replace(", 0 pictures", ""))
            self.assertIn("; what came since follows): ", add("acme", "d"))
            ended(2)

            # a picture only adds: a line it lost is refused
            (acme.cwd / "drawing.png").write_bytes(b"\x89PNG\r\n")
            ak("acme", "orch", "look", "drawing.png")
            part = f"owner/3.md | {DRAWING} | header bar"
            lost = list_step([l2, l3, part], prompt=p3)
            fake.behave({**lost, "sh": f"{lost['sh']}; {shlex.quote(AK)} hand-in done 2> {shlex.quote(str(refused))}; "
                                       f"printf '%s\\n' {shlex.quote(l1)} >> asks.md"}, asks=True)
            add("acme", "e")
            ended(3)
            self.assertIn("Update it from pictures/1.png.", p3.read_text())
            self.assertIn(f"put back, as they said nothing new: {l1}\n", refused.read_text())
            self.assertEqual(kept.read_text().splitlines()[:-1], [l2, l3, part, l1])

            # a done check waits for a list being written and makes none of its own
            say(acme, PIPE, "Thanks.", DRAWING, EXPORT)
            go.unlink()
            begun.unlink()
            l4 = f"owner/4.md | {EXPORT} | export button"
            fake.behave(
                list_step([l1, l2, l3, part, l4], begun=begun, go=go),
                {"sh": f"cp asks.md {shlex.quote(str(seen))}; "
                       f"{shlex.quote(AK)} hand-in finding asks.md:1 'no cron job' 'asked for'",
                 "final": "Checked.", "hand_in": [["done"]]}, asks=True)
            add("acme", "f")
            until(begun.exists, "the last list turn begun")
            proc = home.spawn("orch", "check", "acme")
            log = lambda s: home.log(f"spawn-{len(home._spawned)}.{s}").read_text()
            until(lambda: "waiting for the list of what acme's owner asked" in log("err"), "the check waits")
            go.touch()
            self.assertEqual(proc.wait(60), 1, log("out") + log("err"))
            self.assertTrue(f'the owner: "{PIPE}"' in log("out") and l4 in seen.read_text())
            ended(5)
            self.assertEqual([r["role"] for r in fake.runs()[-2:]], ["asks", "reviewer"])

            # one that failed is tried again by the next add; with nothing said, or no model, there is none
            beta = seat("beta", PIPE)
            fake.behave("silent", asks=True)
            add("beta", "a")
            ended(6)
            self.assertFalse((state / "asks-beta.md").exists())
            fake.behave(list_step([l1]), asks=True)
            add("beta", "b")
            ended(7)
            # said with no new plan line: a look at the plan brings the list up to date too
            say(beta, PIPE, EXPORT)
            l2 = f"owner/2.md | {EXPORT} | export button"
            fake.behave(list_step([l1, l2]), asks=True)
            self.assertIn("asks-beta.md", ak("beta", "plan"))
            ended(8)
            self.assertIn(l2, (state / "asks-beta.md").read_text())
            (state / "session-beta.json").unlink()      # the list of a seat that is gone is no one's
            self.assertNotIn("your owner asked", ak("beta", "plan"))
            seat("gamma")
            self.assertNotIn("your owner asked", add("gamma", "a") + ak("gamma", "plan"))
            seat("delta", PIPE)
            fake.answer("auth", "signed out", code=1)
            add("delta", "a")
            self.assertTrue(ak("delta", "plan").endswith("names the list of them once a model has written it."))
            ended(8)


if __name__ == "__main__":
    unittest.main()
