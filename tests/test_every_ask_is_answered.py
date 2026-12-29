"""`ak orch check SEAT` ends no checking turn while a line of its asks.md has neither an answer nor
a gap, asks a model of each of two labs, and shares more than 40 lines between turns at once.
Black-box: AK_BIN."""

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

    def check(self, message, asks, sh, weighs=False, **step):
        """`ak orch check acme` over `asks`, (their words, what has to hold) each, its owner's one
        message `message`; every checking turn runs `sh`."""
        self.home.write(conversation(self.home, self.seat), json.dumps(
            {"type": "user", "timestamp": "2026-11-05T10:00:00Z",
             "message": {"role": "user", "content": message}}) + "\n")
        (self.home.path / ".agentkit/state/asks-acme.md").unlink(missing_ok=True)   # list anew
        listed = self.dir / "listed"
        listed.write_text("".join(f"owner/1.md | {words} | {holds}\n" for words, holds in asks))
        self.fake.behave({"sh": f"cp {listed} asks.md", "events": USED, "hand_in": [["done"]]},
                         {"sh": TOLD + sh, **step}, asks=True, weighs=weighs)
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
            printf '1 | pressed it\\n2 | gap at line 1\\n' >> "$holds"
            {HAND_IN} done 2> {self.dir}/dangling; echo $? >> {self.dir}/codes
            printf '2 | gap at line 2\\n3 | gap at line 2\\n' >> "$holds"
            {HAND_IN} done; echo $? >> {self.dir}/codes""")
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertEqual(done.out, "acme: 2 things its owner asked not in its work\n"
                         f'- no email\n  no total\n  the owner: "{receipt}"\n  the owner: "{linked}"\n')
        refused = (self.dir / "refused").read_text()
        self.assertIn("asks.md:1", refused)
        self.assertIn("asks.md:3", refused)
        self.assertNotIn("asks.md:2", refused)
        self.assertIn("no answer for asks.md:2, asks.md:3\n", (self.dir / "dangling").read_text())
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

    def test_a_gap_stands_unless_the_model_shown_it_says_it_is_none(self):
        rig = Rig(self.home)
        self.home.write(".agentkit/runs/r1/run.json", {
            "run_id": "r1", "launched_session": "acme", "merged": True,
            "merge_sha": rig.commit({"app.txt": "as merged\n"}), "project": str(rig.path)})
        asks = [("Add a retry button.", "a button"), ("Email me a receipt.", "an email")]
        for weigh, gaps in (("exit", ["no  button", "not red", "no email", "no sender", "the page | is slow"]),
                            (f"""cat "$code/app.txt" > {self.dir}/code
                             {HAND_IN} finding asks.md:1 'one more' 'none of the gaps shown' && exit
                             printf '1 | no gap: they chose a link\n2 | No gap: never named\n' > "$3"
                             {HAND_IN} done 2> {self.dir}/refused
                             printf '3 | no gap to be sure of: no mail here\n' >> "$3"
                             printf '4 | gap at line 42 of mail.py\n5 | no gap: quick\n' >> "$3"
                             {HAND_IN} done""", ["no email", "no sender"])):
            (self.home.path / ".agentkit/state/answers-acme.json").unlink(missing_ok=True)   # look anew
            done = self.check(" ".join(words for words, _ in asks), asks, f"""
                code=$(sed -n 's|^  - \\(.*\\): {rig.path} at .*|\\1|p' "$1")
                set -- "$1" "$2" "$(sed -n 's/^Add a line for each to \\(.*\\): `N.*/\\1/p' "$1")"
                if [ "$3" ]; then cp "$1" {self.dir}/shown; {weigh}; exit; fi
                echo rebuilt > "$code/app.txt"
                echo '1 | gap at line 1' > "$holds"
                {HAND_IN} finding asks.md:1 'no  button' 'asked for'
                {HAND_IN} finding asks.md:1 'not red' 'asked for'
                {HAND_IN} finding asks.md:2 'no email' 'asked for'
                {HAND_IN} finding asks.md:2 'no sender' 'asked for'
                {HAND_IN} finding owner/1.md:1 'the page | is slow' 'I timed it' --quote 'Add a retry'
                {HAND_IN} done""", weighs=True, events=USED)
            self.assertEqual((done.code, [line[2:] for line in done.out.splitlines()[1:]
                                          if not line.startswith("  the owner:")]),
                             (1, gaps), done.out + done.err)
            self.assertEqual("could not check acme" in done.err, weigh == "exit", done.err)
        self.assertRegex((self.dir / "refused").read_text(), r"no answer for 3, 4, 5\nAdd a line for each to \S+, ")
        shown = (self.dir / "shown").read_text()
        for gap in ([1, "owner/1.md | Add a retry button. | a button", "no  button", "asked for"],
                    [5, "owner/1.md | Add a retry | that", "the page | is slow", "I timed it"]):
            self.assertIn(f"\n{json.dumps(gap)}\n", shown)
        self.assertEqual((self.dir / "code").read_text(), "as merged\n")       # not as the look left it
        kept = json.loads((self.home.path / ".agentkit/state/answers-acme.json").read_text())
        self.assertEqual([*kept["held"].values()], ["no gap: they chose a link\nNo gap: never named\n"
                                                    f"Seen in {rig.path.name} {rig.head()[:12]}"])
        with sqlite3.connect(self.home.path / ".agentkit/history.db") as db:
            self.assertEqual(db.execute("SELECT sum(event LIKE '%-second:%') FROM seat_usage").fetchone(), (2,))

    def test_another_lab_weighs_first_and_the_model_that_found_a_gap_last(self):
        opus, self.fake = self.fake, fakeadapter.install(self.home, codex="pass")["codex"]
        akconfig.write(self.home, {"opus": "claude", "astra": "codex", "sol": "codex", "again": {
            "harness": "codex", "model": "gpt-6-astra", "effort": "low"}})
        self.seat = Seat(self.home, "acme", alive=False, record={
            "reviewers": ["astra", "again", "sol", "opus"]})
        # astra finds a gap, and no turn that weighs it comes to anything
        asked = f"""grep -q '^# Which of these' "$1" && {{ echo %s >> {self.dir}/asked; exit; }}\n"""
        opus.behave({"sh": asked % "opus" + f"""{TOLD}echo '1 | ran it' > "$holds"; {HAND_IN} done"""},
                    weighs=True)
        done = self.check("Add a retry button.", [("Add a retry button.", "a button")],
                          asked % "codex" + f"""{HAND_IN} finding asks.md:1 'no button' 'asked for'
                          {HAND_IN} done""", weighs=True)
        self.assertEqual((done.code, "- no button" in done.out), (1, True), done.out + done.err)
        self.assertEqual((self.dir / "asked").read_text().split(), ["opus"] + ["codex"] * 3)
        # after the list and its own look
        self.assertEqual([call["argv"][0] for call in self.fake.runs()[2:]],
                         ["sol", "gpt-6-astra", "gpt-6-astra"])

    def again(self, sh):
        """The next check, its owner having said nothing more; what its turn was told."""
        self.fake.behave({"sh": f"cp $1 {self.dir}/told\n{TOLD}{sh}; {HAND_IN} done"}, asks=True)
        done = self.home.ak("orch", "check", "acme")
        return done, " ".join((self.dir / "told").read_text().split())

    def test_the_next_check_answers_what_this_one_found_missing(self):
        asks = [("Add a retry button.", "a button"), ("Email me a receipt.", "an email"),
                ("Print it too.", "a print")]
        said = " ".join(words for words, _ in asks)
        self.check(said, asks, f"""
            {HAND_IN} finding asks.md:2 'no email' 'asked for'
            {HAND_IN} finding owner/1.md:1 'the page | is blank' 'I opened it' --quote 'Print it'
            printf '1 | pressed it\\n3 | gap at line 2\\n4 | gap at line 2\\n' > "$holds"; {HAND_IN} done""")
        done, told = self.again(f"""
            printf '2 | sent it\\n3 | printed it\\n1 | gap at line 4\\n' > "$holds"
            {HAND_IN} done 2> {self.dir}/why
            {HAND_IN} finding asks.md:4 'still blank' 'its script is gone'""")
        self.assertIn("no answer for asks.md:1, asks.md:4\n", (self.dir / "why").read_text())
        self.assertEqual((done.code, done.out), (1, "acme: 2 things its owner asked not in its work\n"
                         '- still blank\n  the owner: "Print it", open since an earlier check\n'
                         '  the owner: "Add a retry button."\n'), done.err)
        self.assertIn("line by line, 2 to 4,", told)
        for gap in ("asks.md:2: no email asked for", "asks.md:3: no email asked for",
                    "asks.md:4: the page | is blank I opened it"):
            self.assertIn(gap, told)
        self.assertNotIn("asks.md:4: no email", told)       # no line of the list it was said of
        # what a change since undid is open again too
        done, told = self.again("printf '1 | pressed it\\n4 | no gap: it fills on load\\n' > \"$holds\"")
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertIn("line by line, 1, 4,", told)
        self.assertIn("asks.md:1: still blank its script is gone", told)
        kept = json.loads((self.home.path / ".agentkit/state/answers-acme.json").read_text())
        self.assertEqual([[*kept["held"].values()], kept["gaps"]],
                         [["pressed it", "sent it", "printed it", "no gap: it fills on load"], {}])
        # what held stays so, but for what a change since undid
        done, told = self.again("true")
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertRegex(told, "(?s)line by line, none open,.*Held in that check: 1 to 4[.]")
        self.again(f"{HAND_IN} finding asks.md:1 'no button' 'asked for'")
        # what the owner asks for since is looked at beside the gap, or alone once that is closed
        asks.append(("In blue.", "blue"))
        for more, listed, lines in ((" In blue.", asks, "1, 4"),
                                    (" In blue. No button.", [*asks[1:], ("No button.", "no")], "4")):
            self.check(said + more, listed, f"cp $1 {self.dir}/told", hand_in=[["done"]])
            self.assertIn(f"line by line, {lines},", (self.dir / "told").read_text())

    def test_unlisted_examples_keep_their_indentation(self):
        done = self.check("Add search. Show both examples:\nsend()\n    send()", [("Add search.", "search")], f"""
            echo '1 | searched' > "$holds"
            {HAND_IN} finding owner/1.md:2 'Missing line' 'Top level' --quote 'send()'
            {HAND_IN} finding owner/1.md:3 'Missing line' 'Nested' --quote '    send()'
            {HAND_IN} done""")
        self.assertEqual(done.out, "acme: 2 things its owner asked not in its work\n"
                         '- Missing line\n  the owner: "send()"\n  the owner: "    send()"\n', done.err)
        done, told = self.again(f"""echo '2 | top level' > "$holds"
            {HAND_IN} finding asks.md:3 'Missing line' 'Nested'""")
        self.assertIn("line by line, 2 to 3,", told)
        self.assertEqual(done.out, "acme: 1 thing its owner asked not in its work\n"
                         '- Missing line\n  the owner: "    send()", open since an earlier check\n', done.err)

    def test_mended_asks_sharing_a_line_stay_distinct_and_lock_failures_preserve_them(self):
        intro = "Email a receipt to:"
        done = self.check(f"Add search.\n{intro}\nBuyer\n{intro}\nSeller", [("Add search.", "search")], f"""
            echo '1 | searched' > "$holds"
            {HAND_IN} finding owner/1.md:2 'No receipt' 'Buyer missed' --quote '{intro}
Buyer'
            {HAND_IN} finding owner/1.md:4 'No receipt' 'Seller missed' --quote '{intro}
Seller'
            {HAND_IN} done""")
        self.assertEqual(done.code, 1, done.out + done.err)
        done, _ = self.again(f"""echo '2 | emailed buyer' > "$holds"
            {HAND_IN} finding asks.md:3 'No receipt' 'Seller missed'""")
        self.assertEqual(done.code, 1, done.out + done.err)
        done, _ = self.again(f"""echo '3 | gap at line 2' > "$holds"
            {HAND_IN} finding asks.md:2 'No receipt' 'Neither got mail'""")
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertEqual(done.out, "acme: 2 things its owner asked not in its work\n"
                         f'- No receipt\n  the owner: "{intro}"\n'
                         f'    owner/1.md | mended: No receipt ("{intro}\\nBuyer")\n'
                         f'    owner/1.md | mended: No receipt ("{intro}\\nSeller"), open since an earlier check\n',
                         done.err)
        state = self.home.path / ".agentkit/state"
        lock = state / ".session-acme.lock"
        lock.chmod(0o400)
        self.addCleanup(lock.chmod, 0o600)
        failed, _ = self.again("echo '1 | searched' > \"$holds\"")
        self.assertEqual(failed.code, 2, failed.out + failed.err)
        self.assertIn("Seller", (state / "answers-acme.json").read_text())
        self.assertFalse((state / "checked-acme.txt").exists())

    def test_a_failed_fetch_keeps_that_projects_last_commit(self):
        app, mail = Rig(self.home), Rig(self.home, "mail")
        for rig in (app, mail):
            self.home.write(f".agentkit/runs/{rig.name}/run.json", {
                "run_id": rig.name, "launched_session": "acme", "merged": True,
                "merge_sha": rig.head(), "project": str(rig.path)})
        first = app.head()
        gap = f"{HAND_IN} finding asks.md:2 'no email' 'asked for'"
        done = self.check("Retry. Email me.", [("Retry.", "a button"), ("Email me.", "an email")],
                          f"""echo '1 | pressed it' > "$holds"; {gap}; {HAND_IN} done""")
        self.assertEqual(done.code, 1, done.out + done.err)

        app.git("remote", "set-url", "origin", str(app.bare) + "-away")
        second = mail.commit({"mail.txt": "changed\n"})
        done, _ = self.again(gap)
        self.assertEqual(done.code, 1, done.out + done.err)
        kept = json.loads((self.home.path / ".agentkit/state/answers-acme.json").read_text())
        self.assertEqual(kept["gaps"]["owner/1.md | Email me. | an email"][0][2], kept["code"])

        app.git("remote", "set-url", "origin", str(app.bare))
        app.commit({"button.txt": "broken\n"})
        mail.commit({"mail.txt": "fixed\n"})
        done, told = self.again(f"""
            echo '2 | sent it' > "$holds"
            {HAND_IN} finding asks.md:1 'broken' 'retry'""")
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertIn(f"{app.path} at {first[:12]}", told)
        self.assertIn(f"{mail.path} at {second[:12]}", told)
        self.assertIn("line by line, 2,", told)

    def test_a_project_no_check_had_code_of_is_named_until_one_did(self):
        app, mail = Rig(self.home), Rig(self.home, "mail")
        for rig in (app, mail):
            self.home.write(f".agentkit/runs/{rig.name}/run.json", {
                "run_id": rig.name, "launched_session": "acme", "merged": True,
                "merge_sha": rig.head(), "project": str(rig.path)})
        app.git("remote", "set-url", "origin", str(app.bare) + "-away")
        done = self.check("Retry.", [("Retry.", "a button")],
                          f"""echo '1 | read it' > "$holds"; {HAND_IN} done""")
        self.assertEqual(done.code, 0, done.out + done.err)
        app.git("remote", "set-url", "origin", str(app.bare))
        unseen = f"{app.path}: no check had its code yet"
        for sh, code, named in (("exit", 2, True), ("true", 0, True), ("true", 0, False)):
            done, told = self.again(sh)
            self.assertEqual(done.code, code, done.out + done.err)
            self.assertIn("line by line, none open,", told)
            self.assertEqual(unseen in told, named, told)

    def test_a_line_holds_once_a_model_of_each_of_two_labs_says_so(self):
        akconfig.write(self.home, {"opus": "claude", "astra": "codex", "sol": "codex"},
                       orchestrator="opus", workers=["opus"])
        self.seat = Seat(self.home, "acme", alive=False, record={"reviewers": ["opus", "astra", "sol"]})
        opus, self.fake = self.fake, fakeadapter.install(self.home, codex="pass")["codex"]
        told = f"cp $1 {self.dir}/opus\n{TOLD}"
        opus.behave({"sh": f"""{told}{HAND_IN} finding asks.md:1 'no button' 'asked for'
            echo '2 | saw it' > "$holds"; {HAND_IN} done"""},
                    {"sh": f"""{told}{HAND_IN} finding asks.md:2 'still no email' 'asked for'
            echo '1 | ran it' > "$holds"; {HAND_IN} done"""},
                    {"sh": f"""{told}printf '1 | ran it\n2 | ran it\n' > "$holds"; {HAND_IN} done"""})
        # one of another lab than the orchestrator's lists, and what either finds missing is; a turn
        # that comes to nothing is the next one's of its lab
        done = self.check("Add a retry button. Email me a receipt.",
                          [("Add a retry button.", "a button"), ("Email me a receipt.", "an email")],
                          f"""mkdir {self.dir}/refused && exit
                          {HAND_IN} finding asks.md:2 'no email' 'asked for'
                          echo '1 | saw it' > "$holds"; {HAND_IN} done""")
        self.assertEqual(done.out, "acme: 2 things its owner asked not in its work\n"
                         '- no button\n  the owner: "Add a retry button."\n'
                         '- no email\n  the owner: "Email me a receipt."\n', done.err)
        # what opus found is weighed by the first of the other lab, also where that was refused a look
        self.assertEqual([call["argv"][0] for call in self.fake.calls("weigh")], ["gpt-6-astra"])
        self.assertEqual(len(opus.calls("weigh")), 1)
        # the next check has both lines open, each for both; with none left of a lab the other's word
        # stands, and so does what it leaves open
        for sh, code, lines in (('echo "1 | gap at line 2" > "$holds"; exit', 1, "1 to 2"),
                                ("""echo '2 | got email' > "$holds\"""", 0, "2")):
            done = self.again(sh)[0]
            self.assertEqual(done.code, code, done.out + done.err)
            for model in "astra", "sol":
                self.assertEqual(f"{model} could not check acme" in done.err, bool(code), done.err)
            for prompt in "opus", "told":
                self.assertIn(f"line by line, {lines},", (self.dir / prompt).read_text())
        kept = json.loads((self.home.path / ".agentkit/state/answers-acme.json").read_text())
        self.assertEqual(list(kept["held"].values()), ["ran it", "got email\nran it"])
        # with one lab signed out the other's looks alone
        self.fake.answer("auth", "not logged in", code=1)
        self.assertEqual((self.again("exit")[0].code, opus.n), (0, 4))
        with sqlite3.connect(self.home.path / ".agentkit/history.db") as db:
            self.assertEqual(db.execute("SELECT gaps, repeated, checker FROM done_checks").fetchall(), [
                (2, 0, "astra, opus, sol"), (1, 1, "astra, opus, sol"), (0, 0, "astra, opus"), (0, 0, "opus")])

    def test_two_labs_can_share_a_gap_and_two_asks_can_share_a_quote(self):
        akconfig.write(self.home, {"opus": "claude", "astra": "codex"}, orchestrator="opus", workers=["opus"])
        self.seat = Seat(self.home, "acme", alive=False, record={"reviewers": ["opus", "astra"]})
        opus, self.fake = self.fake, fakeadapter.install(self.home, codex="pass")["codex"]
        words = "Show Retry on both pages."
        upload = f"{HAND_IN} finding asks.md:1 'No Retry button' 'Missing on uploads'"
        opus.behave({"sh": f"""{TOLD}{upload}
            {HAND_IN} finding asks.md:1 'Retry is missing' 'No way to retry uploads'
            echo '2 | saw it' > "$holds"; {HAND_IN} done"""}, "pass")
        first = self.check(words, [(words, "Retry on uploads"), (words, "Retry on downloads")],
                           f"""{upload}; echo '2 | saw it' > "$holds"; {HAND_IN} done""")
        self.assertEqual(first.out, "acme: 1 thing its owner asked not in its work\n"
                         f'- No Retry button\n  Retry is missing\n  the owner: "{words}"\n', first.err)
        both = upload + f"; {HAND_IN} finding asks.md:2 'No Retry button' 'Missing on downloads'"
        note = ", open since an earlier check"
        for repeated in ("", note):
            done, told = self.again(both)
            self.assertEqual(told.count("asks.md:1: No Retry button Missing on uploads"), 1)
            self.assertEqual(done.out, "acme: 2 things its owner asked not in its work\n"
                             f'- No Retry button\n  the owner: "{words}"\n'
                             f"    owner/1.md | Retry on uploads{note}\n    owner/1.md | Retry on downloads{repeated}\n",
                             done.err)
        with sqlite3.connect(self.home.path / ".agentkit/history.db") as db:
            self.assertEqual(db.execute("SELECT gaps, repeated FROM done_checks ORDER BY rowid").fetchall(),
                             [(1, 0), (2, 1), (2, 2)])

    def test_a_turn_sees_no_others_answers_and_points_to_its_own_gap_alone(self):
        # outside /tmp, which a turn's box shows empty in any case
        self.home = Home(outside_tmp=True)
        self.addCleanup(self.home.close)
        akconfig.write(self.home, {"opus": "claude", "astra": "codex", "sol": "codex"},
                       orchestrator="opus", workers=["opus"])
        self.seat = Seat(self.home, "acme", alive=False, record={"reviewers": ["opus", "astra", "sol"]})
        opus, self.fake = fakeadapter.install(self.home, claude="pass", codex="pass").values()
        self.dir = self.fake.dir
        # astra answers and comes to nothing; then sol, standing in, and opus look for what it wrote
        look = f"""for _ in $(seq 300); do [ -e {self.dir}/left ] && break; sleep 0.1; done
            grep -rl 'seen by' .. >> {self.dir}/found; echo looked >> {self.dir}/found"""
        opus.behave({"sh": f"""{TOLD}{look}; {HAND_IN} finding asks.md:1 'no subject' 'asked for'
            echo '2 | printed' > "$holds"; {HAND_IN} done"""})
        done = self.check("Email a receipt. Print it.", [("Email a receipt.", "mail"), ("Print it.", "print")],
                          f"""mkdir {self.dir}/first && echo '1 | seen by astra' > "$holds" && touch {self.dir}/left && exit
                          {look}; {HAND_IN} finding asks.md:1 'no total' 'asked for'
                          echo '2 | gap at line 1' > "$holds"; {HAND_IN} done""")
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertEqual((self.dir / "found").read_text(), "looked\n" * 2)
        gaps = json.loads((self.home.path / ".agentkit/state/answers-acme.json").read_text())["gaps"]
        self.assertEqual([sorted(what for what, *_ in rows) for rows in gaps.values()],
                         [["no subject", "no total"], ["no total"]])

    def shared(self, sh, **step):
        """A check of 41 lines, `sh` run by each turn once two are there at the same moment."""
        asks = [(f"Ask {n}.", f"thing {n}") for n in range(1, 42)]
        (self.home.path / ".agentkit/state/answers-acme.json").unlink(missing_ok=True)   # look anew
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

        # With each line open again the first turn fails, the second finds a gap on a later commit.
        later = rig.commit({"app.txt": "changed\n"})
        kept = self.home.path / ".agentkit/state/answers-acme.json"
        kept.write_text(json.dumps({**json.loads(kept.read_text()), "held": {}}))
        done, _ = self.again(f"""
            [ "$2" = 1 ] && exit
            for n in $(seq "$2" 40); do echo "$n | changed" >> "$holds"; done
            {HAND_IN} finding asks.md:41 'no thing 41' 'asked for'""")
        self.assertEqual(done.code, 1, done.out + done.err)
        rig.commit({"app.txt": "fixed\n"})
        done, told = self.again('for n in $(seq 20) 41; do echo "$n | ran it" >> "$holds"; done')
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertIn("line by line, 1 to 20, 41,", told)
        self.assertIn(f"{rig.path} at {sha[:12]}", told)
        self.assertIn(f"{rig.path} at {later[:12]}", told)
        self.assertIn("Held in that check: 21 to 40. One of these", told)
        self.assertIn(rf'"changed\nSeen in {rig.path.name} {later[:12]}"', kept.read_text())
        # all held, yet no clean check where no turn came to anything
        self.assertEqual(self.again("exit")[0].code, 2)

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
        # completed turns' answers stay kept on exit 2, so the next check asks only for the failed slice
        done, told = self.again('for n in $(seq "$2" "$3"); do echo "$n | ran it" >> "$holds"; done')
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertIn("line by line, 1 to 20,", told)

    def test_a_login_can_end_before_a_turn_or_once_it_closed(self):
        akconfig.write(self.home, {"opus": "claude", "astra": "codex"},
                       orchestrator="opus", workers=["opus"])
        self.seat = Seat(self.home, "acme", alive=False, record={"reviewers": ["opus", "astra"]})
        self.fake = fakeadapter.install(self.home, codex="pass")["codex"]
        # one refused before its launch neither enters `checker` nor wipes the other lab's tokens; one
        # whose login ends after its `done` has given its answers
        usage = '{"type":"turn.completed","usage":{"input_tokens":30,"output_tokens":40}}\n'
        (self.home.path / ".agentkit/state/asks-acme.md").unlink(missing_ok=True)
        (self.home.path / ".agentkit/state/answers-acme.json").unlink(missing_ok=True)
        listed = self.dir / "one"
        listed.write_text("owner/1.md | Email me. | send\n")
        self.home.write(conversation(self.home, self.seat), json.dumps(
            {"type": "user", "timestamp": "2026-11-05T10:00:00Z",
             "message": {"role": "user", "content": "Email me."}}) + "\n")
        self.fake.behave(
            {"sh": f"""cp {listed} asks.md; echo '{{"auth":["signed out",1]}}' > {self.dir}/claude.answers""",
             "events": usage, "hand_in": [["done"]]},
            {"sh": f"""{TOLD}echo '1 | sent' > "$holds" """, "events": usage, "hand_in": [["done"]],
             "stderr": "Your access token could not be refreshed. Please log out and sign in again."},
            asks=True)
        done = self.home.ak("orch", "check", "acme")
        self.assertEqual(done.code, 0, done.out + done.err)
        with sqlite3.connect(self.home.path / ".agentkit/history.db") as db:
            self.assertEqual(db.execute(
                "SELECT checker, input, output FROM done_checks ORDER BY rowid DESC LIMIT 1"
            ).fetchone(), ("astra", 60, 80))


if __name__ == "__main__":
    unittest.main()
